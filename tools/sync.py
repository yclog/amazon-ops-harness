"""One Windows/Mac sync path. Only newly issued journal records may be auto-committed."""
import subprocess
from kernel import journal as j
from tools.review import review


def git(root, *args):
    return subprocess.check_output(['git', *args], cwd=root, encoding='utf8').strip()


def commit_events(root):
    j.check(not git(root, 'diff', '--cached', '--name-only'), '有手动暂存的内容，停止自动提交')
    j.check(not git(root, 'diff', '--name-only'), '有修改或删除，须维护者核对')
    j.replay(j.records(root))
    tracked = set(git(root, 'ls-files', '--', 'memory/events').splitlines())
    pending = {}
    for receipt in (root/j.LOCAL/'receipts').glob('*.json'):
        j.check((root/j.EVENTS/receipt.name).is_file(), '本机经验缺失，核对后再同步')
    for path in (root/j.EVENTS).glob('*.json'):
        name = path.relative_to(root).as_posix()
        if name in tracked:
            continue
        receipt = root/j.LOCAL/'receipts'/path.name
        check_hash = j.digest(j.dump(j.read(path)).encode())
        j.check(receipt.exists() and j.read(receipt) == check_hash, '发现未核验的经验文件')
        pending[name] = check_hash
    unknown = set(git(root, 'ls-files', '--others', '--exclude-standard').splitlines()) - pending.keys()
    j.check(not unknown, '发现其他新文件，停止自动提交')
    if pending:
        names = sorted(pending)
        for i in range(0, len(names), 80):
            git(root, 'add', '--', *names[i:i+80])
        j.check(set(git(root, 'diff', '--cached', '--name-only').splitlines()) == pending.keys(), '暂存不完整')
        for name, expected in pending.items():
            j.check(j.digest(git(root, 'show', ':'+name).encode()) == expected, '暂存内容已变')
        git(root, 'commit', '-m', '同步已核验的经验')
    j.check(not git(root, 'status', '--porcelain'), '工作区有变动，请重试')


def _incoming(root, base, tip):
    additions = {}
    for rev in git(root, 'rev-list', '--reverse', base+'..'+tip).splitlines():
        parents = git(root, 'rev-list', '--parents', '-n', '1', rev).split()
        j.check(len(parents) == 2, '远端合并须人工审查')
        changes = git(root, 'diff-tree', '--no-commit-id', '--no-renames', '-r', '--name-status', rev)
        for line in changes.splitlines():
            status, name = line.split('\t')
            j.check(status == 'A' and name.startswith('memory/events/') and name not in additions, '远端含未审查变更')
            obj = rev+':'+name
            j.check(git(root, 'ls-tree', rev, '--', name).startswith('100644 blob ')
                    and int(git(root, 'cat-file', '-s', obj)) < 4096, '远端记录属性异常')
            body = git(root, 'show', obj)
            event = j.validate(j.loads(body))
            j.check(name == 'memory/events/'+event['id']+'.json' and j.dump(event) == body
                    and len((body+'\n').encode()) == int(git(root, 'cat-file', '-s', obj)), '远端记录不规范')
            additions[name] = event
    diff = git(root, 'diff', '--no-renames', '--name-status', base, tip)
    j.check(set(diff.splitlines()) == {'A\t'+name for name in additions}, '远端包含代码、删除或未审查路径')
    j.replay([*j.records(root), *additions.values()])


def sync(root):
    lock = root/j.LOCAL/'sync.lock'
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.touch(exist_ok=False)
    try:
        info = review(root)
        j.check(not info['sessions']['drift'], '会话格式有变化，需检查')
        commit_events(root)
        branch = git(root, 'symbolic-ref', '--short', 'HEAD')
        j.check(git(root, 'rev-parse', '--abbrev-ref', '@{u}') == 'origin/'+branch, '未绑定同名远端分支')
        git(root, 'fetch', 'origin')
        tip = git(root, 'rev-parse', '@{u}')
        base = git(root, 'merge-base', 'HEAD', tip)
        # Inspect every outgoing commit, even files added then removed.
        for rev in git(root, 'rev-list', base+'..HEAD').splitlines():
            paths = git(root, 'diff-tree', '--no-commit-id', '-r', '--name-status', rev).splitlines()
            j.check(paths, '需维护者检查合并记录')
            for change in paths:
                status, name = change.split('\t')
                receipt = root/j.LOCAL/'receipts'/name.split('/')[-1]
                j.check(status == 'A' and name.startswith('memory/events/') and receipt.is_file()
                        and j.digest(git(root,'show',rev+':'+name).encode()) == j.read(receipt), '本地有未审核提交')
        _incoming(root, base, tip)
        try:
            git(root, 'rebase', tip)
        except subprocess.CalledProcessError:
            if any((root/'.git'/d).exists() for d in ('rebase-merge','rebase-apply')):
                git(root, 'rebase', '--abort')
            raise
        report = review(root)
        j.check(not report['sessions']['drift'] and not git(root, 'status', '--porcelain'), '同步期间有新增内容，请重试')
        git(root, 'push', 'origin', 'HEAD:refs/heads/'+branch)
        j.check(git(root, 'rev-parse', 'HEAD') == git(root, 'rev-parse', '@{u}') and
                not git(root, 'status', '--porcelain'), '远端与本地尚未一致')
        return report
    finally:
        lock.unlink()
