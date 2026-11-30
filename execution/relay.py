#!/usr/bin/env python3
"""Read-only Git inspection; write only a local, ignored handoff draft."""
import argparse
import datetime as dt
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
DRAFT = '.agent/PORTAL_HANDOFF.draft.md'
SHARED = 'docs/agent/PORTAL_HANDOFF.md'


def git(root, *args):
    result = subprocess.run(['git', '-C', str(root), *args], capture_output=True, text=True)
    if result.returncode:
        raise ValueError('Git inspection failed: ' + ' '.join(args))
    return result.stdout.strip()


def inspect(root):
    root = Path(root).resolve()
    if Path(git(root, 'rev-parse', '--show-toplevel')).resolve() != root:
        raise ValueError('Provide the repository root, not a nested directory')
    return {'head': git(root, 'rev-parse', 'HEAD'),
            'branch': git(root, 'branch', '--show-current') or 'DETACHED',
            'status': git(root, 'status', '--short', '--untracked-files=normal') or '(clean)'}


def fmt(label, snapshot):
    return f"## {label}\nHEAD: {snapshot['head']}\nBranch: {snapshot['branch']}\n\nLocal status (not for public sharing):\n\n```text\n{snapshot['status']}\n```\n"


def main(argv=None, root=ROOT):
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='cmd', required=True)
    for name in ('resume', 'checkpoint'):
        s = sub.add_parser(name)
        s.add_argument('--app', type=Path, required=True, help='Root of application repository')
        if name == 'checkpoint':
            s.add_argument('--agent', required=True)
            s.add_argument('--task', required=True)
            s.add_argument('--status', required=True, choices=['ready','in_progress','paused','blocked','done'])
            s.add_argument('--next', required=True)
            for name in ('test','blocker','completed','approval','wip'):
                s.add_argument('--'+name, action='append', default=[])
    a = p.parse_args(argv)
    root = Path(root).resolve()
    try:
        if a.app.resolve() == root:
            raise ValueError('Application and administrative repository must be distinct')
        admin, app = inspect(root), inspect(a.app)
        shared = root / SHARED
        if not shared.is_file():
            raise ValueError('Shared checkpoint missing; read latest authorized GitHub ref')
        draft = root / DRAFT
        if a.cmd == 'resume':
            print('LOCAL VIEW ONLY. Verify latest remote ref and active writer before work.\n')
            print(shared.read_text(encoding='utf-8'))
            if draft.exists():
                print('\n--- LOCAL DRAFT (may be stale; never automatically published) ---\n')
                print(draft.read_text(encoding='utf-8'))
            print(fmt('Current admin',admin),fmt('Current app',app))
            return 0
        if a.status == 'blocked' and not a.blocker:
            raise ValueError('Blocked checkpoint requires --blocker')
        if a.status == 'done' and not a.test:
            raise ValueError('Done checkpoint requires actual test evidence or explicit NOT RUN justification')
        # Never create a draft that Git would track, or follow a symlink out of the local directory.
        if draft.is_symlink() or draft.parent.is_symlink():
            raise ValueError('Refusing symlink draft path')
        if git(root,'ls-files','--',DRAFT):
            raise ValueError('Draft is tracked; stop and fix configuration')
        check = subprocess.run(['git','-C',str(root),'check-ignore','-q','--',DRAFT])
        if check.returncode != 0:
            raise ValueError('Draft path not ignored; install .gitignore rule first')
        lines = ['# PRIVATE LOCAL CHECKPOINT — NOT PUBLISHED', '',
                 'Updated: '+dt.datetime.now(dt.timezone.utc).isoformat(),
                 'Agent: '+a.agent, 'Task: '+a.task, 'Status: '+a.status,
                 'Next action: '+a.next, '', 'Shared checkpoint base: '+admin['head'], '']
        for heading, vals in [('Completed',a.completed),('Tests',a.test),('Blockers',a.blocker),('Approvals',a.approval),('WIP references',a.wip)]:
            lines += ['## '+heading]+['- '+v for v in (vals or ['Not recorded'])]+['']
        lines += [fmt('Admin worktree',admin),fmt('Application worktree',app),
                  'Review actual diff locally. Redact before preparing a shared checkpoint. No commit/push/deploy performed.\n']
        draft.parent.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=draft.parent,delete=False) as f:
            tmp=Path(f.name); f.write('\n'.join(lines))
        try:
            os.replace(tmp,draft)
        finally:
            tmp.unlink(missing_ok=True)
        print('Saved local checkpoint:', DRAFT, '(not published)')
        return 0
    except (ValueError,OSError) as exc:
        p.exit(2, str(exc)+'\n')

if __name__ == '__main__':
    raise SystemExit(main())
