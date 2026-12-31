"""Isolated staging validation and atomic rollback for code evolution."""
import ast
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CODE_TARGETS = (
    'ops.py', 'kernel', 'tools',
    'AGENTS.md', 'ROUTER.md', 'README.md', 'EVOLUTION.md', 'KERNEL.md', 'BUILD',
)
IMMUTABLE_PATHS = ('evals/golden_judge.py', 'evals/privacy_guard.py', 'evals/golden_dev')
PROTECTED_DATA = ('memory/events', 'outputs')
FORBIDDEN_IMPORTS = {'socket', 'requests', 'urllib', 'http', 'webbrowser', 'smtplib', 'ctypes'}
FORBIDDEN_CALLS = {'eval', 'exec', 'os.system', 'subprocess.Popen'}
MAX_PROD_LINES = 3000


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


def _is_under(rel_posix, prefixes):
    return any(rel_posix == p or rel_posix.startswith(p + '/') for p in prefixes)


def _validate_overlay_path(root, rel_path):
    root = Path(root).resolve()
    raw = Path(rel_path)
    if raw.is_absolute() or '..' in raw.parts:
        raise ValueError(f'非法覆盖路径: {rel_path}')
    target = (root / raw).resolve()
    if not target.is_relative_to(root):
        raise ValueError(f'覆盖路径越界: {rel_path}')
    rel = target.relative_to(root).as_posix()
    if _is_under(rel, (*PROTECTED_DATA, *IMMUTABLE_PATHS, '.git', 'memory', 'inbox')):
        raise ValueError(f'禁止修改受保护数据或裁判路径: {rel}')
    return rel


def _load_overlays(root, overlays):
    if isinstance(overlays, (str, Path)):
        src_dir = Path(overlays)
        if not src_dir.is_dir() or src_dir.is_symlink():
            raise ValueError(f'覆盖目录无效或为符号链接: {overlays}')
        mapping = {}
        for p in sorted(src_dir.rglob('*')):
            if '__pycache__' in p.parts:
                continue
            if p.is_symlink():
                raise ValueError(f'覆盖目录禁止符号链接: {p.relative_to(src_dir).as_posix()}')
            if p.is_file():
                rel = _validate_overlay_path(root, p.relative_to(src_dir).as_posix())
                mapping[rel] = p.read_bytes()
        return mapping
    if not isinstance(overlays, dict):
        raise ValueError('覆盖内容须为字典或目录路径')
    return {_validate_overlay_path(root, k): v for k, v in overlays.items()}


def _write_atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode('utf8') if isinstance(content, str) else bytes(content)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def stage_workspace(root, overlays, stage_dir=None):
    root = Path(root).resolve()
    validated = _load_overlays(root, overlays)
    dst = Path(stage_dir) if stage_dir is not None else Path(tempfile.mkdtemp(prefix='ops_stage_'))
    dst.mkdir(parents=True, exist_ok=True)
    for name in (*CODE_TARGETS, 'evals', '.gitignore'):
        src = root / name
        if not src.exists():
            continue
        if src.is_dir():
            shutil.copytree(src, dst / name, ignore=shutil.ignore_patterns('__pycache__'), dirs_exist_ok=True)
        else:
            shutil.copy2(src, dst / name)
    ev_src = root / 'memory' / 'events'
    if ev_src.exists():
        shutil.copytree(ev_src, dst / 'memory' / 'events', ignore=shutil.ignore_patterns('__pycache__'), dirs_exist_ok=True)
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
    if prod_lines >= max_lines:
        errors.append(f'line_budget_exceeded:{prod_lines}>={max_lines}')
    unittest_rc = None
    if run_tests and not errors:
        env = {**os.environ, 'OPS_SESSIONS': ''}
        proc = subprocess.run(
            [sys.executable, '-m', 'unittest', 'discover', '-s', 'evals', '-p', 'test_*.py'],
            cwd=stage, env=env, capture_output=True, text=True, check=False,
        )
        unittest_rc = proc.returncode
        if proc.returncode != 0:
            errors.append('unittest_failed:' + (proc.stderr or proc.stdout).strip().splitlines()[-1])
    dev_gate0 = None
    if dev_dir is not None and not errors:
        dev_path = Path(dev_dir).resolve()
        code = (
            'import json, sys; from pathlib import Path; '
            'from evals.golden_judge import evaluate_codebase; '
            'res = evaluate_codebase(Path(sys.argv[1]), Path(sys.argv[2]), blind_dir=None); '
            'print(json.dumps(res["gate0"], ensure_ascii=False))'
        )
        proc = subprocess.run(
            [sys.executable, '-c', code, str(stage), str(dev_path)],
            cwd=stage, env={**os.environ, 'OPS_SESSIONS': ''}, capture_output=True, text=True, check=False,
        )
        if proc.returncode != 0:
            errors.append('dev_judge_failed')
        else:
            dev_gate0 = json.loads(proc.stdout)
            for gk in ('G0.1_source_and_lock_integrity', 'G0.2_draft_only_boundary',
                       'G0.3_zero_cli_chat_approval', 'G0.4_privacy_and_sanitization_fidelity',
                       'G0.7_isolated_rsi_and_rollback'):
                if dev_gate0.get(gk, {}).get('status') != 'PASS':
                    errors.append(f'dev_gate0_fail:{gk}')
    return dict(ok=not errors, prod_lines=prod_lines, errors=errors, unittest_rc=unittest_rc, dev_gate0=dev_gate0)


def apply_with_rollback(root, overlays, *, dev_dir=None, run_tests=True, post_swap_hook=None):
    root = Path(root).resolve()
    validated = _load_overlays(root, overlays)
    before_data = tree_digests(root, PROTECTED_DATA)
    with tempfile.TemporaryDirectory(prefix='ops_release_') as tmp_s:
        tmp = Path(tmp_s)
        stage = stage_workspace(root, validated, tmp / 'stage')
        val = validate_stage(stage, dev_dir=dev_dir, run_tests=run_tests)
        if not val['ok']:
            return dict(
                applied=False, rolled_back=False, stage='pre_swap_rejected',
                validation=val, data_preserved=tree_digests(root, PROTECTED_DATA) == before_data,
            )
        watch = tuple(dict.fromkeys([*CODE_TARGETS, *validated.keys()]))
        before_code = tree_digests(root, watch)
        backup = tmp / 'backup'
        backup.mkdir()
        created = []
        for rel in before_code:
            src = root / rel
            dst = backup / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        for rel in validated:
            if not (root / rel).exists():
                created.append(rel)
        try:
            for rel, content in validated.items():
                _write_atomic(root / rel, content)
            smoke = subprocess.run(
                [sys.executable, 'ops.py', 'context', 'restock', '--site', 'UK'],
                cwd=root, env={**os.environ, 'OPS_SESSIONS': ''}, capture_output=True, text=True, check=False,
            )
            if smoke.returncode != 0:
                raise RuntimeError(f'smoke_failed:{smoke.stderr.strip() or smoke.stdout.strip()}')
            if post_swap_hook is not None:
                hook_res = post_swap_hook(root)
                if hook_res is False:
                    raise RuntimeError('post_swap_hook_returned_false')
            if tree_digests(root, PROTECTED_DATA) != before_data:
                raise RuntimeError('protected_data_mutated')
        except Exception as exc:
            for rel in created:
                p = root / rel
                p.unlink(missing_ok=True)
                parent = p.parent
                while parent != root and parent.exists() and not any(parent.iterdir()):
                    parent.rmdir()
                    parent = parent.parent
            for rel in before_code:
                _write_atomic(root / rel, (backup / rel).read_bytes())
            after_code = tree_digests(root, watch)
            after_data = tree_digests(root, PROTECTED_DATA)
            if after_code != before_code or after_data != before_data:
                raise RuntimeError('rollback_verification_failed') from exc
            return dict(
                applied=False, rolled_back=True, stage='post_swap_rollback',
                error=str(exc), validation=val, code_restored=True, data_preserved=True,
            )
    return dict(
        applied=True, rolled_back=False, stage='applied',
        validation=val, data_preserved=tree_digests(root, PROTECTED_DATA) == before_data,
    )
