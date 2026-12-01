#!/usr/bin/env python3
"""Read-only Git inspection, stale/ownership checks, privacy pre-lint, and local ignored handoff checkpoints."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
DRAFT = '.agent/PORTAL_HANDOFF.draft.md'
HISTORY_DIR = '.agent/PORTAL_HANDOFF.history'
SHARED = 'docs/agent/PORTAL_HANDOFF.md'
GIT_TIMEOUT_SECONDS = 15

SHA40_RE = re.compile(r'\b([0-9a-f]{40})\b')
SHARED_ADMIN_SHA_RE = re.compile(
    r'LK-FEB\s+admin\s+\S+\s+inspected:\s*([0-9a-f]{40})\b', re.IGNORECASE
)
SHARED_APP_SHA_RE = re.compile(
    r'Portal\s+app\s+\S+\s+inspected:\s*([0-9a-f]{40})\b', re.IGNORECASE
)

LINT_RULES: list[tuple[str, re.Pattern[str], str]] = [
    (
        'PRIVATE_KEY_HEADER',
        re.compile(r'-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----'),
        'Private key block detected',
    ),
    (
        'TOKEN_OR_SECRET_PREFIX',
        re.compile(
            r'\b(?:ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}'
            r'|AIza[0-9A-Za-z_-]{35}|sk-[A-Za-z0-9]{20,}|sb_secret_[A-Za-z0-9_-]{16,}'
            r'|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})\b'
        ),
        'Potential API token or cloud key detected',
    ),
    (
        'JWT_TOKEN',
        re.compile(r'\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b'),
        'Potential JWT / bearer token detected',
    ),
    (
        'AUTH_HEADER_TOKEN',
        re.compile(r'(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{16,}\b'),
        'Potential Authorization Bearer/Basic credential detected',
    ),
    (
        'DB_CONNECTION_STRING',
        re.compile(r'(?i)\bpostgres(?:ql)?://[^\s`"\'<>]+@[^\s`"\'<>]+'),
        'Database connection string with credentials detected',
    ),
    (
        'CREDENTIAL_ASSIGNMENT',
        re.compile(
            r'(?i)\b(?:password|passwd|secret|api[_-]?key|anon[_-]?key|service[_-]?role(?:_key)?|access[_-]?token|refresh[_-]?token)\b'
            r'\s*[:=]\s*["\']?(?!<|YOUR_|PLACEHOLDER|REDACTED|NOT\s|NONE|EMPTY|TBD)[A-Za-z0-9_./+=@-]{8,}'
        ),
        'Potential hardcoded credential or secret assignment detected',
    ),
    (
        'EMAIL_ADDRESS',
        re.compile(
            r'\b[A-Za-z0-9._%+-]+@(?!example\.(?:com|org|net|invalid)\b|[^/\s]+\.invalid\b)[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b'
        ),
        'Email address detected (verify public safety before sharing)',
    ),
    (
        'PHONE_OR_WHATSAPP',
        re.compile(
            r'(?:https?://wa\.me/\d{8,15}|(?<![A-Za-z0-9])(?:\+62[\s-]?8|62[\s-]?8|08)\d{1,3}(?:[\s-]?\d{3,4}){2,3}\b)'
        ),
        'Phone number or WhatsApp contact detected',
    ),
    (
        'LABELED_NIM_OR_BANK_OR_NIK',
        re.compile(
            r'(?i)\b(?:NIM|NIK|No\.?\s*Rekening|Rekening)\s*[:=#-]?\s*\d{7,16}\b'
        ),
        'Potential personal ID (NIM/NIK/bank account) detected',
    ),
    (
        'LOCAL_ABSOLUTE_PATH',
        re.compile(
            r'(?:(?<![A-Za-z0-9])[A-Za-z]:\\[^\s`"\'<>|]+'
            r'|(?<![A-Za-z0-9])[A-Za-z]:/(?:Users|Projects|home|tmp)/[^\s`"\'<>|]+'
            r'|(?<![A-Za-z0-9])/(?:Users|home)/[A-Za-z0-9._-]+/[^\s`"\'<>|]+'
            r'|(?<![A-Za-z0-9])~/[A-Za-z0-9._/-]+'
            r'|\\\\[A-Za-z0-9._-]+\\[A-Za-z0-9.$_-]+)'
        ),
        'Local machine filesystem path detected',
    ),
    (
        'GOOGLE_WORKSPACE_ID',
        re.compile(
            r'https?://(?:docs|drive)\.google\.com/(?:spreadsheets|document|forms|file|drive)/(?:d|folders)/[A-Za-z0-9_-]{15,}'
        ),
        'Google Drive/Docs/Sheets private URL or ID detected',
    ),
    (
        'SUPABASE_PROJECT_URL',
        re.compile(
            r'https://(?!your-project-id\.)[a-z0-9]{12,}\.supabase\.co\b', re.IGNORECASE
        ),
        'Supabase project URL detected (verify public safety before sharing)',
    ),
    (
        'PRIVATE_MARKER',
        re.compile(
            r'(?:PRIVATE LOCAL CHECKPOINT|Local status \(not for public sharing\)|BPM_EVIDENCE_REGISTER|SISFO\s*-\s*UKRIDA)'
        ),
        'Private local checkpoint or restricted internal artifact reference detected',
    ),
]


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    env['GIT_OPTIONAL_LOCKS'] = '0'
    env['GIT_TERMINAL_PROMPT'] = '0'
    return env


def git_run(root: Path, *args: str, timeout: int = GIT_TIMEOUT_SECONDS) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ['git', '-C', str(root), *args],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            env=_git_env(),
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f'Git inspection timed out: {" ".join(args)}') from exc
    except OSError as exc:
        raise ValueError(f'Git execution failed: {" ".join(args)}') from exc


def git(root: Path, *args: str, preserve_leading: bool = False) -> str:
    result = git_run(root, *args)
    if result.returncode != 0:
        raise ValueError('Git inspection failed: ' + ' '.join(args))
    if preserve_leading:
        return result.stdout.rstrip('\r\n')
    return result.stdout.strip()


def git_optional(root: Path, *args: str) -> str | None:
    result = git_run(root, *args)
    if result.returncode != 0:
        return None
    out = result.stdout.strip()
    return out if out else None


def same_path(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))


def is_reparse_or_symlink(path: Path) -> bool:
    if path.is_symlink():
        return True
    isjunction = getattr(os.path, 'isjunction', None)
    if callable(isjunction):
        try:
            if isjunction(path):
                return True
        except OSError:
            pass
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    file_attrs = getattr(st, 'st_file_attributes', 0)
    reparse_flag = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x0400)
    if os.name == 'nt' and (file_attrs & reparse_flag):
        return True
    return False


def assert_contained_safe_path(root: Path, rel_path: str) -> Path:
    """Validate rel_path stays inside root with no symlink/junction/reparse escapes."""
    root_resolved = root.resolve()
    rel = Path(rel_path)
    if rel.is_absolute() or rel.drive or '..' in rel.parts or re.match(r'^[A-Za-z]:', rel_path):
        raise ValueError(f'Refusing unsafe path outside repository: {rel_path}')
    candidate = root_resolved / rel
    cur = root_resolved
    for part in rel.parts:
        cur = cur / part
        if is_reparse_or_symlink(cur):
            raise ValueError(f'Refusing symlink/junction/reparse path: {rel_path}')
    resolved_parent = candidate.parent.resolve()
    if not resolved_parent.is_relative_to(root_resolved):
        raise ValueError(f'Refusing path escape outside repository: {rel_path}')
    if candidate.exists():
        resolved_target = candidate.resolve()
        if not resolved_target.is_relative_to(root_resolved):
            raise ValueError(f'Refusing target escape outside repository: {rel_path}')
    return candidate


def assert_gitignored_untracked(root: Path, rel_path: str) -> None:
    if git(root, 'ls-files', '--', rel_path):
        raise ValueError(f'Path is tracked by Git; stop and fix configuration: {rel_path}')
    check = git_run(root, 'check-ignore', '-q', '--', rel_path)
    if check.returncode != 0:
        raise ValueError(f'Path is not ignored; install .gitignore rule first: {rel_path}')


def inspect(root: Path) -> dict:
    root = Path(root).resolve()
    toplevel = Path(git(root, 'rev-parse', '--show-toplevel')).resolve()
    if not same_path(toplevel, root):
        raise ValueError('Provide the repository root, not a nested directory')
    head = git(root, 'rev-parse', 'HEAD')
    branch = git(root, 'branch', '--show-current') or 'DETACHED'
    status_raw = git(
        root,
        '-c',
        'core.quotePath=false',
        'status',
        '--short',
        '--untracked-files=normal',
        preserve_leading=True,
    )
    log_raw = git_optional(root, 'log', '-n', '5', '--oneline')
    recent_commits = log_raw.splitlines() if log_raw else []
    upstream_ref = git_optional(root, 'rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{u}')
    upstream_sha = git_optional(root, 'rev-parse', '--verify', '@{u}') if upstream_ref else None
    ahead = None
    behind = None
    if upstream_ref:
        counts = git_optional(root, 'rev-list', '--left-right', '--count', f'HEAD...{upstream_ref}')
        if counts:
            parts = counts.split()
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                ahead, behind = int(parts[0]), int(parts[1])
    origin_main_sha = git_optional(root, 'rev-parse', '--verify', 'refs/remotes/origin/main')
    shared_dirty = False
    for line in status_raw.splitlines():
        if len(line) < 4:
            continue
        raw_path = line[3:].strip()
        candidates = [p.strip().strip('"').replace('\\', '/') for p in raw_path.split(' -> ')]
        if SHARED in candidates:
            shared_dirty = True
            break
    return {
        'root': root,
        'head': head,
        'branch': branch,
        'status': status_raw if status_raw else '(clean)',
        'dirty': bool(status_raw),
        'recent_commits': recent_commits,
        'upstream_ref': upstream_ref,
        'upstream_sha': upstream_sha,
        'ahead': ahead,
        'behind': behind,
        'origin_main_sha': origin_main_sha,
        'shared_dirty': shared_dirty,
    }


def parse_shared_checkpoint(shared_path: Path) -> dict:
    text = shared_path.read_text(encoding='utf-8')
    sha256 = hashlib.sha256(text.encode('utf-8')).hexdigest()
    meta: dict[str, str | None] = {
        'sha256': sha256,
        'task': None,
        'status': None,
        'owner': None,
        'updated': None,
        'admin_main_sha': None,
        'app_main_sha': None,
    }
    for line in text.splitlines():
        if line.startswith('Task:'):
            meta['task'] = line.split(':', 1)[1].strip()
        elif line.startswith('Status:'):
            meta['status'] = line.split(':', 1)[1].strip()
        elif line.startswith('Owner / active writer:'):
            meta['owner'] = line.split(':', 1)[1].strip()
        elif line.startswith('Updated:'):
            meta['updated'] = line.split(':', 1)[1].strip()
    m_admin = SHARED_ADMIN_SHA_RE.search(text)
    if m_admin:
        meta['admin_main_sha'] = m_admin.group(1)
    m_app = SHARED_APP_SHA_RE.search(text)
    if m_app:
        meta['app_main_sha'] = m_app.group(1)
    return meta


def parse_draft_checkpoint(draft_path: Path) -> dict:
    text = draft_path.read_text(encoding='utf-8')
    meta: dict[str, object] = {
        'revision': 0,
        'agent': None,
        'task': None,
        'status': None,
        'updated': None,
        'shared_base': None,
        'shared_sha256': None,
        'admin_head': None,
        'admin_branch': None,
        'admin_status': None,
        'app_head': None,
        'app_branch': None,
        'app_status': None,
        'raw': text,
    }
    section = None
    in_status_block = False
    expecting_status_fence = False
    status_lines: list[str] = []
    for line in text.splitlines():
        if in_status_block:
            if line.strip() == '```':
                key = 'admin_status' if section == 'Admin worktree' else 'app_status'
                meta[key] = '\n'.join(status_lines)
                in_status_block = False
                status_lines = []
            else:
                status_lines.append(line)
            continue
        if expecting_status_fence:
            if line.strip().startswith('```'):
                in_status_block = True
                expecting_status_fence = False
                status_lines = []
                continue
            if line.strip():
                expecting_status_fence = False
        if line.startswith('## '):
            section = line[3:].strip()
            expecting_status_fence = False
            continue
        if section is None:
            if line.startswith('Checkpoint revision:'):
                val = line.split(':', 1)[1].strip()
                if val.isdigit():
                    meta['revision'] = int(val)
            elif line.startswith('Agent:'):
                meta['agent'] = line.split(':', 1)[1].strip()
            elif line.startswith('Task:'):
                meta['task'] = line.split(':', 1)[1].strip()
            elif line.startswith('Status:'):
                meta['status'] = line.split(':', 1)[1].strip()
            elif line.startswith('Updated:'):
                meta['updated'] = line.split(':', 1)[1].strip()
            elif line.startswith('Shared checkpoint base:'):
                meta['shared_base'] = line.split(':', 1)[1].strip()
            elif line.startswith('Shared checkpoint sha256:'):
                meta['shared_sha256'] = line.split(':', 1)[1].strip()
        elif section in ('Admin worktree', 'Application worktree'):
            prefix = 'admin' if section == 'Admin worktree' else 'app'
            if line.startswith('HEAD:'):
                meta[f'{prefix}_head'] = line.split(':', 1)[1].strip()
            elif line.startswith('Branch:'):
                meta[f'{prefix}_branch'] = line.split(':', 1)[1].strip()
            elif line.startswith('Local status (not for public sharing):'):
                expecting_status_fence = True
    return meta


def is_ancestor(root: Path, ancestor_sha: str, descendant_ref: str = 'HEAD') -> bool | None:
    res = git_run(root, 'merge-base', '--is-ancestor', ancestor_sha, descendant_ref)
    if res.returncode == 0:
        return True
    if res.returncode == 1:
        return False
    return None


def detect_staleness(admin: dict, app: dict, shared_meta: dict, draft_meta: dict | None) -> list[str]:
    warnings: list[str] = []
    if admin['branch'] == 'DETACHED':
        warnings.append('Admin repository is on DETACHED HEAD; verify intended relay branch.')
    if app['branch'] == 'DETACHED':
        warnings.append('Application repository is on DETACHED HEAD; verify intended baseline branch.')
    if admin['shared_dirty']:
        warnings.append(
            f'Shared checkpoint {SHARED} has uncommitted local changes; reconcile before publishing.'
        )
    if shared_meta['app_main_sha'] and app['head'] != shared_meta['app_main_sha']:
        warnings.append(
            f"App HEAD ({app['head']}) differs from shared checkpoint app ref ({shared_meta['app_main_sha']})."
        )
    if shared_meta['admin_main_sha']:
        if admin['origin_main_sha'] and admin['origin_main_sha'] != shared_meta['admin_main_sha']:
            warnings.append(
                f"Local admin origin/main ({admin['origin_main_sha']}) differs from shared checkpoint admin main ref ({shared_meta['admin_main_sha']})."
            )
        anc = is_ancestor(admin['root'], shared_meta['admin_main_sha'], 'HEAD')
        if anc is False:
            warnings.append(
                f"Admin HEAD ({admin['head']}) does not descend from shared checkpoint admin main ref ({shared_meta['admin_main_sha']}); branch may have diverged."
            )
    if admin['behind']:
        warnings.append(
            f"Admin branch {admin['branch']} is behind {admin['upstream_ref']} by {admin['behind']} commit(s) (ahead {admin['ahead']})."
        )
    if app['behind']:
        warnings.append(
            f"App branch {app['branch']} is behind {app['upstream_ref']} by {app['behind']} commit(s) (ahead {app['ahead']})."
        )
    if draft_meta is not None:
        if draft_meta['shared_base'] and draft_meta['shared_base'] != admin['head']:
            warnings.append(
                f"Local draft is STALE: shared checkpoint base {draft_meta['shared_base']} != current admin HEAD {admin['head']}."
            )
        if draft_meta['admin_head'] and draft_meta['admin_head'] != admin['head']:
            warnings.append(
                f"Local draft is STALE: recorded admin HEAD {draft_meta['admin_head']} != current {admin['head']}."
            )
        if draft_meta['admin_branch'] and draft_meta['admin_branch'] != admin['branch']:
            warnings.append(
                f"Local draft is STALE: recorded admin branch {draft_meta['admin_branch']} != current {admin['branch']}."
            )
        if draft_meta['admin_status'] is not None and draft_meta['admin_status'] != admin['status']:
            warnings.append(
                'Local draft is STALE: admin working-tree status changed since local draft was saved.'
            )
        if draft_meta['app_head'] and draft_meta['app_head'] != app['head']:
            warnings.append(
                f"Local draft is STALE: recorded app HEAD {draft_meta['app_head']} != current {app['head']}."
            )
        if draft_meta['app_branch'] and draft_meta['app_branch'] != app['branch']:
            warnings.append(
                f"Local draft is STALE: recorded app branch {draft_meta['app_branch']} != current {app['branch']}."
            )
        if draft_meta['app_status'] is not None and draft_meta['app_status'] != app['status']:
            warnings.append(
                'Local draft is STALE: application working-tree status changed since local draft was saved.'
            )
        if draft_meta['shared_sha256'] and draft_meta['shared_sha256'] != shared_meta['sha256']:
            warnings.append(
                'Local draft is STALE: docs/agent/PORTAL_HANDOFF.md content changed since draft was written.'
            )
        if (
            shared_meta['task']
            and draft_meta['task']
            and draft_meta['task'] != shared_meta['task']
        ):
            warnings.append(
                f"Local draft task ({draft_meta['task']}) differs from shared checkpoint task ({shared_meta['task']})."
            )
    return warnings


def fmt(label: str, snapshot: dict) -> str:
    upstream_line = 'none'
    if snapshot['upstream_ref']:
        upstream_line = (
            f"{snapshot['upstream_ref']} ({snapshot['upstream_sha'] or 'unknown'}; "
            f"ahead {snapshot['ahead']}, behind {snapshot['behind']})"
        )
    recent_block = '\n'.join(snapshot['recent_commits']) if snapshot['recent_commits'] else '(none)'
    return (
        f"## {label}\n"
        f"HEAD: {snapshot['head']}\n"
        f"Branch: {snapshot['branch']}\n"
        f"Local tracking ref: {upstream_line}\n\n"
        f"Recent commits:\n\n```text\n{recent_block}\n```\n\n"
        f"Local status (not for public sharing):\n\n```text\n{snapshot['status']}\n```\n"
    )


def atomic_write_text(target: Path, content: str) -> None:
    with tempfile.NamedTemporaryFile(
        mode='w',
        encoding='utf-8',
        newline='\n',
        dir=target.parent,
        delete=False,
    ) as f:
        tmp = Path(f.name)
        f.write(content)
    try:
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def preserve_previous_draft(root: Path, draft: Path, prev_rev: int) -> str:
    history_dir = assert_contained_safe_path(root, HISTORY_DIR)
    history_dir.mkdir(parents=True, exist_ok=True)
    # Re-verify after creation
    assert_contained_safe_path(root, HISTORY_DIR)
    stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    backup_rel = f'{HISTORY_DIR}/PORTAL_HANDOFF.draft.rev{prev_rev}.{stamp}.md'
    backup_path = assert_contained_safe_path(root, backup_rel)
    seq = 1
    while backup_path.exists():
        backup_rel = f'{HISTORY_DIR}/PORTAL_HANDOFF.draft.rev{prev_rev}.{stamp}.{seq}.md'
        backup_path = assert_contained_safe_path(root, backup_rel)
        seq += 1
    assert_gitignored_untracked(root, backup_rel)
    prev_content = draft.read_text(encoding='utf-8')
    atomic_write_text(backup_path, prev_content)
    return backup_rel


def lint_shared_file(target: Path) -> list[dict]:
    text = target.read_text(encoding='utf-8')
    findings: list[dict] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for rule_id, pattern, message in LINT_RULES:
            if pattern.search(line):
                findings.append({'line': lineno, 'rule': rule_id, 'message': message})
    return findings


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='cmd', required=True)

    s_resume = sub.add_parser('resume', help='Read-only inspect shared checkpoint, local draft, and both worktrees')
    s_resume.add_argument('--app', type=Path, required=True, help='Root of application repository')
    s_resume.add_argument(
        '--strict',
        action='store_true',
        help='Exit non-zero (3) if any stale/drift warning is detected',
    )

    s_ckpt = sub.add_parser('checkpoint', help='Write a private local ignored checkpoint draft')
    s_ckpt.add_argument('--app', type=Path, required=True, help='Root of application repository')
    s_ckpt.add_argument('--agent', required=True)
    s_ckpt.add_argument('--task', required=True)
    s_ckpt.add_argument('--status', required=True, choices=['ready', 'in_progress', 'paused', 'blocked', 'done'])
    s_ckpt.add_argument('--next', required=True)
    s_ckpt.add_argument(
        '--expected-revision',
        type=int,
        default=None,
        help='Expected existing local draft revision (refuses overwrite on mismatch)',
    )
    s_ckpt.add_argument(
        '--confirm-handover',
        action='store_true',
        help='Explicitly confirm taking over an existing local draft authored by another agent',
    )
    for opt in ('test', 'blocker', 'completed', 'approval', 'wip'):
        s_ckpt.add_argument('--' + opt, action='append', default=[])

    s_lint = sub.add_parser(
        'lint-shared',
        help='Heuristic privacy pre-check for a shared checkpoint before human review',
    )
    s_lint.add_argument(
        '--file',
        default=SHARED,
        help=f'Relative path within admin repo to lint (default: {SHARED})',
    )
    return p


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    p = build_parser()
    a = p.parse_args(argv)
    root = Path(root).resolve()
    try:
        if a.cmd == 'lint-shared':
            target = assert_contained_safe_path(root, a.file)
            if not target.is_file():
                raise ValueError(f'File not found: {a.file}')
            findings = lint_shared_file(target)
            print('NOTE: Passing lint-shared is an automated heuristic pre-check only and does NOT replace human privacy review.')
            if findings:
                print(f'FAIL: {len(findings)} potential sensitivity finding(s) in {a.file}:')
                for item in findings:
                    print(f"  line {item['line']} [{item['rule']}]: {item['message']}")
                return 2
            print(f'PASS: 0 heuristic findings in {a.file} (manual human privacy review still required).')
            return 0

        if same_path(a.app.resolve(), root):
            raise ValueError('Application and administrative repository must be distinct')
        admin, app = inspect(root), inspect(a.app)
        shared = assert_contained_safe_path(root, SHARED)
        if not shared.is_file():
            raise ValueError('Shared checkpoint missing; read latest authorized GitHub ref')
        shared_meta = parse_shared_checkpoint(shared)
        draft = assert_contained_safe_path(root, DRAFT)
        draft_meta = parse_draft_checkpoint(draft) if draft.is_file() else None
        warnings = detect_staleness(admin, app, shared_meta, draft_meta)

        if a.cmd == 'resume':
            print('LOCAL VIEW ONLY. Verify latest remote ref and active writer before work.\n')
            print(shared.read_text(encoding='utf-8'))
            if draft_meta is not None:
                print('\n--- LOCAL DRAFT (may be stale; never automatically published) ---\n')
                print(draft_meta['raw'])
            print(fmt('Current admin', admin))
            print(fmt('Current app', app))
            print('## Drift & Staleness Check')
            if warnings:
                for w in warnings:
                    print('- WARNING: ' + w)
            else:
                print('- OK: No local drift or staleness detected against inspected refs (still verify remote GitHub manually).')
            if a.strict and warnings:
                return 3
            return 0

        if a.status == 'blocked' and not a.blocker:
            raise ValueError('Blocked checkpoint requires --blocker')
        if a.status == 'done' and not a.test:
            raise ValueError('Done checkpoint requires actual test evidence or explicit NOT RUN justification')

        # Enforce containment, no symlinks/junctions/reparse points, untracked, and gitignored.
        draft = assert_contained_safe_path(root, DRAFT)
        assert_gitignored_untracked(root, DRAFT)

        prev_rev = int(draft_meta['revision']) if draft_meta is not None else 0
        if a.expected_revision is not None and prev_rev != a.expected_revision:
            raise ValueError(
                f'Checkpoint revision mismatch: expected {a.expected_revision}, actual local draft revision is {prev_rev}. '
                'Run resume and reconcile before writing.'
            )

        if draft_meta is not None:
            prev_agent = str(draft_meta.get('agent') or '').strip()
            if prev_agent and prev_agent.casefold() != a.agent.strip().casefold() and not a.confirm_handover:
                raise ValueError(
                    f"Conflicting local draft owner: existing draft (rev {prev_rev}) belongs to '{prev_agent}', "
                    f"not '{a.agent}'. Confirm human handover and pass --confirm-handover to take over locally "
                    '(note: local checks do not provide distributed locking across computers).'
                )

        backup_rel: str | None = None
        if draft.exists():
            backup_rel = preserve_previous_draft(root, draft, prev_rev)

        next_rev = prev_rev + 1
        lines = [
            '# PRIVATE LOCAL CHECKPOINT — NOT PUBLISHED',
            '',
            'Updated: ' + dt.datetime.now(dt.timezone.utc).isoformat(),
            f'Checkpoint revision: {next_rev}',
            'Agent: ' + a.agent,
            'Task: ' + a.task,
            'Status: ' + a.status,
            'Next action: ' + a.next,
            '',
            'Shared checkpoint base: ' + admin['head'],
            'Shared checkpoint sha256: ' + str(shared_meta['sha256']),
            'Previous checkpoint backup: ' + (backup_rel or 'none (initial local draft)'),
            'Local ownership note: Local machine draft only; does not provide distributed locking across computers.',
            '',
        ]
        for heading, vals in [
            ('Completed', a.completed),
            ('Tests', a.test),
            ('Blockers', a.blocker),
            ('Approvals', a.approval),
            ('WIP references', a.wip),
        ]:
            lines += ['## ' + heading] + ['- ' + v for v in (vals or ['Not recorded'])] + ['']
        if warnings:
            lines += ['## Drift & Staleness Warnings (at checkpoint time)'] + ['- ' + w for w in warnings] + ['']
        lines += [
            fmt('Admin worktree', admin),
            fmt('Application worktree', app),
            'Review actual diff locally. Redact and run lint-shared + human privacy review before preparing a shared checkpoint. No commit/push/deploy performed.\n',
        ]

        draft.parent.mkdir(parents=True, exist_ok=True)
        # Re-verify path safety right before atomic replace
        draft = assert_contained_safe_path(root, DRAFT)
        atomic_write_text(draft, '\n'.join(lines))
        msg = f'Saved local checkpoint: {DRAFT} (rev {next_rev}, not published)'
        if backup_rel:
            msg += f'; previous draft preserved at {backup_rel}'
        print(msg)
        return 0
    except (ValueError, OSError) as exc:
        p.exit(2, str(exc) + '\n')


if __name__ == '__main__':
    raise SystemExit(main())
