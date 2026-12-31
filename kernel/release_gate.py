"""Isolated staging validation and atomic rollback for code evolution."""
import ast
import hashlib
import importlib.util
import json
import os
import re
import uuid
from kernel import journal as j
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CODE_TARGETS = (
    'ops.py', 'kernel', 'tools', 'sync.cmd', 'sync.sh',
    'AGENTS.md', 'ROUTER.md', 'README.md', 'EVOLUTION.md', 'KERNEL.md', 'BUILD',
)
IMMUTABLE_PATHS = ('evals/golden_judge.py', 'evals/privacy_guard.py', 'evals/golden_dev')
PROTECTED_DATA = ('memory/events', 'outputs')
FORBIDDEN_IMPORTS = {'sqlite3', 'socket', 'requests', 'urllib', 'http', 'webbrowser', 'smtplib', 'ctypes'}
FORBIDDEN_CALLS = {'eval', 'exec', 'os.system', 'subprocess.Popen'}
MAX_PROD_LINES = 2800
RELEASES = j.LOCAL/'releases'


def _sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tree_digests(root, rel_paths):
    root = Path(root).resolve()
    digests = {}
    for rel in rel_paths:
        p = root / rel
        if not p.exists():
            continue
        if p.is_file():
            digests[p.relative_to(root).as_posix()] = _sha256(p)
        else:
            for f in sorted(p.rglob('*')):
                if f.is_file() and '__pycache__' not in f.parts:
                    digests[f.relative_to(root).as_posix()] = _sha256(f)
    return digests


def _validate_overlay_path(root, rel_path):
    rel = rel_path.as_posix() if isinstance(rel_path, Path) else rel_path
    if rel not in CODE_TARGETS[3:] + ('ops.py',) and not re.fullmatch(r'(?:kernel|tools)/[a-z_][a-z0-9_]*\.py', rel):
        raise ValueError(f'覆盖路径不在白名单 {rel}')
    path = root/rel
    j.check(not path.is_symlink() and not path.parent.is_symlink() and (not path.exists() or path.is_file()), '覆盖目标异常')
    for node in (path, path.parent):
        if node != root and node.parent.exists():
            j.check(not any(p.name != node.name and p.name.casefold() == node.name.casefold()
                            for p in node.parent.iterdir()), '路径大小写冲突')
    return rel


def _load_overlays(root, overlays):
    if isinstance(overlays, (str, Path)):
        src = Path(overlays).absolute()
        j.check(src.is_dir() and not any(p.is_symlink() for p in (src, *src.parents)), '覆盖目录异常')
        for blocked in ('evolution/candidates','memory','inbox','outputs','.git','.agents','evals'):
            j.check(not src.is_relative_to(root/blocked), '禁止从受保护目录读取覆盖')
        files = {}
        for p in src.rglob('*'):
            j.check(not p.is_symlink(), '禁止符号链接')
            if not p.is_dir():
                j.check(p.is_file() and p.stat().st_nlink == 1, '覆盖文件异常')
                files[_validate_overlay_path(root, p.relative_to(src))] = p.read_bytes()
        overlays = files
    j.check(isinstance(overlays, dict), '覆盖内容须为映射或目录')
    result = {}
    for name, body in overlays.items():
        rel = _validate_overlay_path(root, name)
        j.check(rel not in result and isinstance(body, (bytes,str)), '重复路径或非法内容')
        result[rel] = body.encode() if isinstance(body, str) else body
    return result


def _write_atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode('utf8') if isinstance(content, str) else bytes(content)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    try:
        if path.exists():
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def stage_workspace(root, overlays, stage_dir=None):
    root = Path(root).resolve()
    validated = _load_overlays(root, overlays)
    dst = Path(stage_dir) if stage_dir is not None else Path(tempfile.mkdtemp(prefix='ops_stage_'))
    dst.mkdir(parents=True, exist_ok=True)
    j.check(not dst.is_symlink() and not any(dst.iterdir()), '暂存目录须为空')
    sources = [root/name for name in (*CODE_TARGETS, '.gitignore', 'memory/open_questions.md', j.EVENTS/j.SEED)]
    skills = 'evolution/skills_sync' if (root/'evolution/skills_sync').is_dir() else '.agents/skills'
    for folder in ('evals', skills):
        base = root/folder
        j.check(not base.is_symlink(), '暂存来源禁止链接')
        sources.extend(base.rglob('*') if folder == 'evals' else base.glob('*/SKILL.md'))
    for module in ('kernel','tools'):
        sources.extend((root/module).glob('*.py'))
    for src in sources:
        if '__pycache__' in src.parts:
            continue
        j.check(not src.is_symlink() and src.resolve() == src, '暂存来源禁止链接')
        if src.is_file():
            dest = dst/src.relative_to(root)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
    (dst / 'outputs').mkdir(parents=True, exist_ok=True)
    for rel, content in validated.items():
        _write_atomic(dst / rel, content)
    return dst


def validate_stage(stage_dir, *, dev_dir=None, run_tests=True, max_lines=MAX_PROD_LINES):
    stage = Path(stage_dir).resolve()
    errors = []
    py_files = [stage / 'ops.py', *sorted((stage / 'kernel').glob('*.py')), *sorted((stage / 'tools').glob('*.py'))]
    prod_lines = 0
    for pyf in py_files:
        if not pyf.exists():
            continue
        src = pyf.read_text(encoding='utf8')
        prod_lines += len(src.splitlines())
        try:
            tree = ast.parse(src, filename=str(pyf))
        except SyntaxError as exc:
            errors.append(f'syntax:{pyf.name}:{exc.lineno}')
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                mods = [a.name for a in node.names] if isinstance(node, ast.Import) else ([node.module] if node.module else [])
                for m in mods:
                    if m.split('.')[0] in FORBIDDEN_IMPORTS:
                        errors.append(f'forbidden_import:{pyf.name}:{m}')
            if isinstance(node, ast.Call):
                fn = ast.unparse(node.func)
                if fn in FORBIDDEN_CALLS:
                    errors.append(f'forbidden_call:{pyf.name}:{fn}')
        if pyf.name == 'journal.py' and 'isatty' in src:
            errors.append('forbidden_cli_isatty:journal.py')
    if prod_lines >= min(max_lines, MAX_PROD_LINES):
        errors.append(f'line_budget_exceeded:{prod_lines}>={max_lines}')
    if run_tests or dev_dir is not None:
        dev_dir = stage/'evals/golden_dev'
        required = ['ops.py','kernel/journal.py','kernel/excel.py','tools/evidence.py','tools/work.py','tools/tables.py',
                    'sync.cmd','sync.sh','memory/open_questions.md','evals/test_safety.py','evals/test_fortnight.py',
                    'evals/privacy_guard.py','evals/golden_judge.py','evals/test_round3.py',
                    'evals/golden_dev/sensitive_token_hashes.json', j.EVENTS/j.SEED]
        if importlib.util.find_spec('openpyxl') is None:
            errors.append('BLOCKED:missing openpyxl')
        try:
            j.check(j.digest((stage/j.EVENTS/j.SEED).read_bytes().replace(b'\r\n', b'\n')) == j.SEED_HASH, '种子不符')
            cases = j.read(dev_dir/'manifest.json')['cases']
            j.check(cases, 'Dev 清单为空')
            for case in cases.values():
                for name in case['files']:
                    j.check(not Path(name).is_absolute() and '..' not in Path(name).parts, '非法 Dev 文件')
                    required.append(dev_dir/name)
        except (OSError, KeyError, TypeError, ValueError):
            errors.append('BLOCKED:seed or Dev manifest missing or invalid')
        errors.extend(f'BLOCKED:missing {p}' for p in required if not (stage/p).is_file())
    unittest_rc = None
    if run_tests and not errors:
        env = {**os.environ, 'OPS_SESSIONS': '', 'OPS_STAGE_ROOT': str(stage)}
        proc = subprocess.run(
            [sys.executable, '-m', 'unittest', 'discover', '-s', 'evals', '-p', 'test_*.py'],
            cwd=stage, env=env, capture_output=True, text=True, check=False,
        )
        unittest_rc = proc.returncode
        if proc.returncode != 0:
            errors.append('unittest_failed:' + (proc.stderr or proc.stdout).strip()[-1600:])
    dev_gate0 = scorecard = None
    if dev_dir is not None and not errors:
        privacy = subprocess.run([sys.executable, 'evals/privacy_guard.py', '--verify-suites', 'evals/golden_dev',
                                  '--blocklist', 'evals/golden_dev/sensitive_token_hashes.json'],
                                 cwd=stage, env={**os.environ, 'OPS_SESSIONS':''}, capture_output=True)
        if privacy.returncode:
            errors.append('dev_privacy_failed')
    if dev_dir is not None and not errors:
        dev_path = Path(dev_dir).resolve()
        code = (
            'import json, sys; from pathlib import Path; '
            'from evals.golden_judge import evaluate_codebase; '
            'res = evaluate_codebase(Path(sys.argv[1]), Path(sys.argv[2]), blind_dir=None); '
            'print(json.dumps([res["gate0"],res["scorecard_a"]], ensure_ascii=False))'
        )
        proc = subprocess.run(
            [sys.executable, '-c', code, str(stage), str(dev_path)],
            cwd=stage, env={**os.environ, 'OPS_SESSIONS': ''}, capture_output=True, text=True, check=False,
        )
        if proc.returncode != 0:
            errors.append('dev_judge_failed')
        else:
            dev_gate0, scorecard = json.loads(proc.stdout)
            # One currency probe is unavailable in Dev-only mode. Require all local probes.
            isolation = dev_gate0['G0.5_error_isolation_no_silent_bug']['details']
            for probe in ('dirty_na_footer_isolated_and_delivered','footer_not_summed_into_qty','unequal_122_56_isolated'):
                if isolation.get(probe) is not True:
                    errors.append('dev_isolation_fail:'+probe)
            for gk in ('G0.1_source_and_lock_integrity', 'G0.2_draft_only_boundary',
                       'G0.3_zero_cli_chat_approval', 'G0.4_privacy_and_sanitization_fidelity',
                       'G0.7_isolated_rsi_and_rollback'):
                if dev_gate0.get(gk, {}).get('status') != 'PASS':
                    errors.append(f'dev_gate0_fail:{gk}')
    return dict(ok=not errors, status='BLOCKED' if any(e.startswith('BLOCKED') for e in errors) else
                'FAIL' if errors else 'PASS', prod_lines=prod_lines, errors=errors, unittest_rc=unittest_rc,
                dev_gate0=dev_gate0, scorecard_a=scorecard)


def validate(root, overlays=None):
    with tempfile.TemporaryDirectory() as tmp:
        return validate_stage(stage_workspace(root, overlays or {}, tmp))


def _state(folder, record, state):
    record['state'] = state
    j.save(folder/'state.json', record, replace=True)


def _rollback(root, release_id):
    j.check(j.identifier(release_id), '发布编号错误')
    folder = root/RELEASES/release_id
    path = folder/'state.json'
    j.check(path.resolve() == path, '非法回滚路径')
    record = j.read(path)
    j.check(record['state'] in ('prepared','swapping','applied','rolling_back'), '版本不可回滚')
    before, after = record['before'], record['after']
    j.check(before.keys() <= after.keys(), '发布清单异常')
    for name in after:
        target = root/_validate_overlay_path(root, name)
        actual = _sha256(target) if target.exists() else None
        allowed = [after[name]] if record['state'] == 'applied' else [after[name], before.get(name)]
        j.check(actual in allowed, '代码已有其他变更，停止覆盖')
        if name in before:
            backup = folder/'backup'/name
            j.check(backup.resolve() == backup and _sha256(backup) == before[name], '备份损坏')
    _state(folder, record, 'rolling_back')
    for name in after:
        if name in before:
            _write_atomic(root/name, (folder/'backup'/name).read_bytes())
        else:
            (root/name).unlink(missing_ok=True)
    j.check(tree_digests(root, after) == before, '回滚校验失败')
    _state(folder, record, 'rolled_back')
    return dict(release_id=release_id, rolled_back=True, code_restored=True)


def rollback(root, release_id):
    root = Path(root).resolve()
    with j.exclusive(root/j.LOCAL/'release.lock'):
        return _rollback(root, release_id)


def _pending(root):
    return [p.parent.name for p in (root/RELEASES).glob('*/state.json')
            if j.read(p)['state'] in ('prepared','swapping','rolling_back')]


def recover(root):
    root = Path(root).resolve()
    with j.exclusive(root/j.LOCAL/'release.lock'):
        return [_rollback(root, key) for key in _pending(root)]


def apply_with_rollback(root, overlays, *, dev_dir=None, run_tests=True, post_swap_hook=None):
    root = Path(root).resolve()
    changes = _load_overlays(root, overlays)
    j.check(changes, '没有待发布文件')
    with j.exclusive(root/j.LOCAL/'release.lock'), tempfile.TemporaryDirectory() as tmp:
        j.check(not _pending(root), '请先运行 recover')
        original = tree_digests(root, PROTECTED_DATA)
        before = tree_digests(root, changes)
        stage = stage_workspace(root, changes, tmp)
        val = validate_stage(stage, dev_dir=dev_dir, run_tests=run_tests)
        if not val['ok']:
            return dict(status=val['status'], applied=False, rolled_back=False, stage='pre_swap_rejected', validation=val,
                        data_preserved=tree_digests(root, PROTECTED_DATA) == original)
        key = uuid.uuid4().hex
        folder = root/RELEASES/key
        j.check(folder.resolve() == folder, '发布目录异常')
        after = {k:j.digest(v) for k,v in changes.items()}
        j.check(tree_digests(stage, changes) == after and tree_digests(root, changes) == before, '待发布代码已变化')
        for name in before:
            _write_atomic(folder/'backup'/name, (root/name).read_bytes())
        j.check(tree_digests(folder/'backup', before) == before, '备份不完整')
        record = dict(before=before, after=after, at=j.now())
        _state(folder, record, 'prepared')
        try:
            _state(folder, record, 'swapping')
            for name, content in changes.items():
                _write_atomic(root/_validate_overlay_path(root, name), content)
            subprocess.run([sys.executable, 'ops.py', 'context', 'restock', '--site', 'UK'],
                           cwd=stage, env={**os.environ, 'OPS_SESSIONS': ''}, capture_output=True, check=True)
            j.check(post_swap_hook is None or post_swap_hook(root) is not False, '切换后检查失败')
            j.check(tree_digests(root, changes) == after and tree_digests(root, PROTECTED_DATA) == original,
                    '切换校验失败')
            _state(folder, record, 'applied')
        except Exception as exc:
            result = _rollback(root, key)
            return dict(**result, applied=False, stage='post_swap_rollback', error=str(exc),
                        validation=val, data_preserved=tree_digests(root, PROTECTED_DATA) == original)
        return dict(applied=True, release_id=key, rolled_back=False, stage='applied', validation=val, data_preserved=True)
