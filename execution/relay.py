#!/usr/bin/env python3
"""Read-only Git inspection, fail-closed stale/content verification, local interprocess locking, privacy pre-lint, and private ignored handoff checkpoints."""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
DRAFT = '.agent/PORTAL_HANDOFF.draft.md'
HISTORY_DIR = '.agent/PORTAL_HANDOFF.history'
PRIVATE_TMP_DIR = '.agent/PORTAL_HANDOFF.tmp'
LOCK_FILE = f'{PRIVATE_TMP_DIR}/checkpoint.lock'
SHARED = 'docs/agent/PORTAL_HANDOFF.md'
GIT_TIMEOUT_SECONDS = 15
LOCK_TIMEOUT_SECONDS = 10.0

SHA40_EXACT_RE = re.compile(r'^[0-9a-f]{40}$')
SHARED_ADMIN_LINE_RE = re.compile(
    r'^\s*[-*]?\s*LK-FEB\s+admin\s+(\S+)\s+inspected:\s*(.*)$', re.IGNORECASE
)
SHARED_APP_LINE_RE = re.compile(
    r'^\s*[-*]?\s*Portal\s+app\s+(\S+)\s+inspected:\s*(.*)$', re.IGNORECASE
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


def git_run_bytes(root: Path, *args: str, timeout: int = GIT_TIMEOUT_SECONDS) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            ['git', '-C', str(root), *args],
            capture_output=True,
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


def _is_nt_platform() -> bool:
    return os.name == 'nt'


def _is_symlink_path(path: Path) -> bool:
    return path.is_symlink()


def _is_junction_path(path: Path) -> bool:
    isjunction = getattr(os.path, 'isjunction', None)
    if callable(isjunction):
        try:
            return bool(isjunction(path))
        except OSError:
            return False
    return False


def _lstat_path(path: Path):
    return os.lstat(path)


def _has_windows_reparse_attr(path: Path) -> bool:
    if not _is_nt_platform():
        return False
    try:
        st = _lstat_path(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    file_attrs = getattr(st, 'st_file_attributes', 0)
    reparse_flag = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x0400)
    return bool(file_attrs & reparse_flag)


def is_reparse_or_symlink(path: Path) -> bool:
    if _is_symlink_path(path):
        return True
    if _is_junction_path(path):
        return True
    if _has_windows_reparse_attr(path):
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


def ensure_private_tmp_dir(root: Path) -> Path:
    """Validate and ensure the gitignored private temp/lock directory exists safely."""
    tmp_dir = assert_contained_safe_path(root, PRIVATE_TMP_DIR)
    assert_gitignored_untracked(root, f'{PRIVATE_TMP_DIR}/probe.tmp')
    tmp_dir.mkdir(parents=True, exist_ok=True)
    # Re-verify after creation
    assert_contained_safe_path(root, PRIVATE_TMP_DIR)
    assert_gitignored_untracked(root, f'{PRIVATE_TMP_DIR}/probe.tmp')
    return tmp_dir


@contextlib.contextmanager
def local_checkpoint_lock(root: Path, timeout_seconds: float = LOCK_TIMEOUT_SECONDS):
    """Cross-platform local interprocess lock (NOT a distributed lock across computers)."""
    tmp_dir = ensure_private_tmp_dir(root)
    lock_path = assert_contained_safe_path(root, LOCK_FILE)
    assert_gitignored_untracked(root, LOCK_FILE)
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, 'O_NOFOLLOW'):
        flags |= os.O_NOFOLLOW
    fd = os.open(str(lock_path), flags, 0o600)
    locked = False
    try:
        deadline = time.monotonic() + timeout_seconds
        while True:
            try:
                if os.name == 'nt':
                    import msvcrt

                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except (OSError, BlockingIOError):
                if time.monotonic() >= deadline:
                    raise ValueError(
                        'Timed out waiting for local checkpoint lock; another local process may be writing '
                        '(note: local locking does not provide distributed locking across computers).'
                    )
                time.sleep(0.02)
        yield tmp_dir
    finally:
        if locked:
            try:
                if os.name == 'nt':
                    import msvcrt

                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def _hash_file_bytes(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def compute_worktree_fingerprint(root: Path, status_raw: str) -> dict:
    """Compute a deterministic content fingerprint without storing diffs or file contents."""
    reasons: list[str] = []

    try:
        staged_res = git_run_bytes(root, 'diff', '--cached', '--binary', '--no-ext-diff', '--no-textconv')
    except ValueError:
        staged_res = None
    if staged_res is None or staged_res.returncode != 0:
        reasons.append('staged diff unverifiable')
        staged_digest = ''
    else:
        staged_digest = hashlib.sha256(staged_res.stdout).hexdigest()

    try:
        unstaged_res = git_run_bytes(root, 'diff', '--binary', '--no-ext-diff', '--no-textconv')
    except ValueError:
        unstaged_res = None
    if unstaged_res is None or unstaged_res.returncode != 0:
        reasons.append('unstaged diff unverifiable')
        unstaged_digest = ''
    else:
        unstaged_digest = hashlib.sha256(unstaged_res.stdout).hexdigest()

    try:
        untracked_res = git_run_bytes(root, 'ls-files', '--others', '--exclude-standard', '-z')
    except ValueError:
        untracked_res = None
    untracked_hasher = hashlib.sha256()
    unreadable_count = 0
    if untracked_res is None or untracked_res.returncode != 0:
        reasons.append('untracked file list unverifiable')
    else:
        rel_items = sorted(p for p in untracked_res.stdout.split(b'\x00') if p)
        root_resolved = root.resolve()
        for rel_bytes in rel_items:
            rel_str = rel_bytes.decode('utf-8', errors='surrogateescape')
            try:
                target = root_resolved / rel_str
                if is_reparse_or_symlink(target):
                    try:
                        link_target = os.readlink(target)
                        untracked_hasher.update(
                            b'LINK:' + rel_bytes + b'\x00' + link_target.encode('utf-8', errors='surrogateescape') + b'\n'
                        )
                    except OSError:
                        unreadable_count += 1
                else:
                    if not target.resolve().is_relative_to(root_resolved):
                        unreadable_count += 1
                        continue
                    file_digest = _hash_file_bytes(target)
                    untracked_hasher.update(b'FILE:' + rel_bytes + b'\x00' + file_digest.encode('ascii') + b'\n')
            except OSError:
                unreadable_count += 1

    if unreadable_count > 0:
        reasons.append(f'{unreadable_count} unreadable or unverifiable untracked file(s)')

    if reasons:
        reason_text = '; '.join(reasons)
        return {
            'verifiable': False,
            'value': f'UNVERIFIABLE ({reason_text})',
            'reason': reason_text,
        }

    combined = hashlib.sha256()
    combined.update(b'STATUS:\n' + status_raw.encode('utf-8', errors='replace') + b'\n')
    combined.update(b'STAGED:' + staged_digest.encode('ascii') + b'\n')
    combined.update(b'UNSTAGED:' + unstaged_digest.encode('ascii') + b'\n')
    combined.update(b'UNTRACKED:' + untracked_hasher.hexdigest().encode('ascii') + b'\n')
    return {
        'verifiable': True,
        'value': f'sha256:{combined.hexdigest()}',
        'reason': None,
    }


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
    fingerprint = compute_worktree_fingerprint(root, status_raw)
    return {
        'root': root,
        'head': head,
        'branch': branch,
        'status': status_raw if status_raw else '(clean)',
        'dirty': bool(status_raw),
        'fingerprint': fingerprint,
        'recent_commits': recent_commits,
        'upstream_ref': upstream_ref,
        'upstream_sha': upstream_sha,
        'ahead': ahead,
        'behind': behind,
        'origin_main_sha': origin_main_sha,
        'shared_dirty': shared_dirty,
    }


def _parse_ref_field(raw_val: str) -> tuple[str, str | None]:
    cleaned = raw_val.strip().rstrip('.').strip()
    if SHA40_EXACT_RE.fullmatch(cleaned):
        return 'valid', cleaned
    return 'malformed', None


def parse_shared_checkpoint(shared_path: Path) -> dict:
    text = shared_path.read_text(encoding='utf-8')
    sha256 = hashlib.sha256(text.encode('utf-8')).hexdigest()
    meta: dict[str, str | None] = {
        'sha256': sha256,
        'task': None,
        'status': None,
        'owner': None,
        'updated': None,
        'admin_ref_state': 'missing',
        'admin_main_sha': None,
        'app_ref_state': 'missing',
        'app_main_sha': None,
    }
    for line in text.splitlines():
        if line.startswith('Task:'):
            val = line.split(':', 1)[1].strip()
            meta['task'] = val if val else None
        elif line.startswith('Status:'):
            meta['status'] = line.split(':', 1)[1].strip()
        elif line.startswith('Owner / active writer:'):
            meta['owner'] = line.split(':', 1)[1].strip()
        elif line.startswith('Updated:'):
            meta['updated'] = line.split(':', 1)[1].strip()
        else:
            m_admin = SHARED_ADMIN_LINE_RE.match(line)
            if m_admin:
                state, sha = _parse_ref_field(m_admin.group(2))
                if meta['admin_ref_state'] == 'missing':
                    meta['admin_ref_state'] = state
                    meta['admin_main_sha'] = sha
                elif meta['admin_main_sha'] != sha:
                    meta['admin_ref_state'] = 'malformed'
                    meta['admin_main_sha'] = None
            m_app = SHARED_APP_LINE_RE.match(line)
            if m_app:
                state, sha = _parse_ref_field(m_app.group(2))
                if meta['app_ref_state'] == 'missing':
                    meta['app_ref_state'] = state
                    meta['app_main_sha'] = sha
                elif meta['app_main_sha'] != sha:
                    meta['app_ref_state'] = 'malformed'
                    meta['app_main_sha'] = None
    return meta


def parse_draft_checkpoint(draft_path: Path) -> dict:
    text = draft_path.read_text(encoding='utf-8')
    meta: dict[str, object] = {
        'has_revision': False,
        'malformed_revision': False,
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
        'admin_fingerprint': None,
        'app_head': None,
        'app_branch': None,
        'app_status': None,
        'app_fingerprint': None,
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
                meta['has_revision'] = True
                val = line.split(':', 1)[1].strip()
                if val.isdigit() and int(val) >= 1:
                    meta['revision'] = int(val)
                else:
                    meta['malformed_revision'] = True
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
            elif line.startswith('Worktree content fingerprint:'):
                meta[f'{prefix}_fingerprint'] = line.split(':', 1)[1].strip()
            elif line.startswith('Local status (not for public sharing):'):
                expecting_status_fence = True
    return meta


def check_ancestry(root: Path, ancestor_sha: str | None, descendant_ref: str = 'HEAD') -> str:
    """Return 'verified', 'diverged', or 'unknown' (fail-closed)."""
    if not ancestor_sha or not SHA40_EXACT_RE.fullmatch(ancestor_sha):
        return 'unknown'
    obj_type = git_optional(root, 'cat-file', '-t', ancestor_sha)
    if obj_type != 'commit':
        return 'unknown'
    res = git_run(root, 'merge-base', '--is-ancestor', ancestor_sha, descendant_ref)
    if res.returncode == 0:
        return 'verified'
    if res.returncode == 1:
        return 'diverged'
    return 'unknown'


def detect_staleness(admin: dict, app: dict, shared_meta: dict, draft_meta: dict | None) -> tuple[list[str], dict[str, str]]:
    warnings: list[str] = []
    summary = {
        'admin_ancestry': 'unknown',
        'app_ancestry': 'unknown',
        'admin_fingerprint': admin['fingerprint']['value'],
        'app_fingerprint': app['fingerprint']['value'],
    }

    if not shared_meta['task']:
        warnings.append('VERIFICATION FAILED: Shared checkpoint is missing required Task field.')

    if admin['branch'] == 'DETACHED':
        warnings.append('Admin repository is on DETACHED HEAD; verify intended relay branch.')
    if app['branch'] == 'DETACHED':
        warnings.append('Application repository is on DETACHED HEAD; verify intended baseline branch.')
    if admin['shared_dirty']:
        warnings.append(
            f'Shared checkpoint {SHARED} has uncommitted local changes; reconcile before publishing.'
        )

    # Admin required commit reference (fail-closed)
    if shared_meta['admin_ref_state'] == 'missing':
        warnings.append(
            'VERIFICATION FAILED: Shared checkpoint is missing required LK-FEB admin inspected commit SHA.'
        )
    elif shared_meta['admin_ref_state'] == 'malformed':
        warnings.append(
            'VERIFICATION FAILED: Shared checkpoint has malformed LK-FEB admin inspected commit SHA.'
        )
    else:
        admin_sha = shared_meta['admin_main_sha']
        anc = check_ancestry(admin['root'], admin_sha, 'HEAD')
        summary['admin_ancestry'] = anc
        if anc == 'diverged':
            warnings.append(
                f"DIVERGED: Admin HEAD ({admin['head']}) does not descend from shared checkpoint admin ref ({admin_sha})."
            )
        elif anc == 'unknown':
            warnings.append(
                f'VERIFICATION FAILED (UNKNOWN ANCESTRY): Shared checkpoint admin ref ({admin_sha}) is not verifiable in local admin repository.'
            )
        if not admin['origin_main_sha']:
            warnings.append(
                'VERIFICATION FAILED: Local admin tracking ref refs/remotes/origin/main is missing; cannot verify admin main parity.'
            )
        elif admin['origin_main_sha'] != admin_sha:
            warnings.append(
                f"Local admin origin/main ({admin['origin_main_sha']}) differs from shared checkpoint admin main ref ({admin_sha})."
            )

    # App required commit reference (fail-closed)
    if shared_meta['app_ref_state'] == 'missing':
        warnings.append(
            'VERIFICATION FAILED: Shared checkpoint is missing required Portal app inspected commit SHA.'
        )
    elif shared_meta['app_ref_state'] == 'malformed':
        warnings.append(
            'VERIFICATION FAILED: Shared checkpoint has malformed Portal app inspected commit SHA.'
        )
    else:
        app_sha = shared_meta['app_main_sha']
        anc = check_ancestry(app['root'], app_sha, 'HEAD')
        summary['app_ancestry'] = anc
        if anc == 'unknown':
            warnings.append(
                f'VERIFICATION FAILED (UNKNOWN ANCESTRY): Shared checkpoint app ref ({app_sha}) is not verifiable in local application repository.'
            )
        elif anc == 'diverged':
            warnings.append(
                f"DIVERGED: App HEAD ({app['head']}) does not descend from shared checkpoint app ref ({app_sha})."
            )
        elif app['head'] != app_sha:
            warnings.append(
                f"App HEAD ({app['head']}) differs from shared checkpoint app ref ({app_sha}) (ancestry: verified)."
            )
        if not app['origin_main_sha']:
            warnings.append(
                'VERIFICATION FAILED: Local application tracking ref refs/remotes/origin/main is missing; cannot verify app main parity.'
            )
        elif app['origin_main_sha'] != app_sha:
            warnings.append(
                f"Local application origin/main ({app['origin_main_sha']}) differs from shared checkpoint app ref ({app_sha})."
            )

    if admin['upstream_ref'] and (admin['upstream_sha'] is None or admin['behind'] is None):
        warnings.append(
            f"VERIFICATION FAILED: Admin tracking ref {admin['upstream_ref']} is configured but unverifiable."
        )
    elif admin['behind']:
        warnings.append(
            f"Admin branch {admin['branch']} is behind {admin['upstream_ref']} by {admin['behind']} commit(s) (ahead {admin['ahead']})."
        )
    if app['upstream_ref'] and (app['upstream_sha'] is None or app['behind'] is None):
        warnings.append(
            f"VERIFICATION FAILED: Application tracking ref {app['upstream_ref']} is configured but unverifiable."
        )
    elif app['behind']:
        warnings.append(
            f"App branch {app['branch']} is behind {app['upstream_ref']} by {app['behind']} commit(s) (ahead {app['ahead']})."
        )

    # Content-level worktree verifiability (fail-closed)
    if not admin['fingerprint']['verifiable']:
        warnings.append(
            f"VERIFICATION FAILED: Admin worktree content fingerprint is UNVERIFIABLE ({admin['fingerprint']['reason']})."
        )
    if not app['fingerprint']['verifiable']:
        warnings.append(
            f"VERIFICATION FAILED: Application worktree content fingerprint is UNVERIFIABLE ({app['fingerprint']['reason']})."
        )

    # Local draft checks (fail-closed when draft exists)
    if draft_meta is not None:
        if draft_meta['malformed_revision']:
            warnings.append('VERIFICATION FAILED: Local draft has malformed Checkpoint revision.')
        elif not draft_meta['has_revision']:
            warnings.append(
                'Local draft is LEGACY (no Checkpoint revision metadata); refresh with --expected-revision 0 or --upgrade-legacy.'
            )
        if not draft_meta['shared_base'] or not SHA40_EXACT_RE.fullmatch(str(draft_meta['shared_base'])):
            warnings.append('VERIFICATION FAILED: Local draft is missing or has malformed Shared checkpoint base SHA.')
        elif draft_meta['shared_base'] != admin['head']:
            warnings.append(
                f"Local draft is STALE: shared checkpoint base {draft_meta['shared_base']} != current admin HEAD {admin['head']}."
            )
        if not draft_meta['shared_sha256']:
            warnings.append('VERIFICATION FAILED: Local draft is missing Shared checkpoint sha256.')
        elif draft_meta['shared_sha256'] != shared_meta['sha256']:
            warnings.append(
                'Local draft is STALE: docs/agent/PORTAL_HANDOFF.md content changed since draft was written.'
            )

        for label, key_prefix, snap in (
            ('admin', 'admin', admin),
            ('application', 'app', app),
        ):
            rec_head = draft_meta[f'{key_prefix}_head']
            rec_branch = draft_meta[f'{key_prefix}_branch']
            rec_status = draft_meta[f'{key_prefix}_status']
            rec_fp = draft_meta[f'{key_prefix}_fingerprint']
            if not rec_head or not SHA40_EXACT_RE.fullmatch(str(rec_head)):
                warnings.append(f'VERIFICATION FAILED: Local draft is missing or has malformed {label} HEAD.')
            elif rec_head != snap['head']:
                warnings.append(
                    f"Local draft is STALE: recorded {label} HEAD {rec_head} != current {snap['head']}."
                )
            if not rec_branch:
                warnings.append(f'VERIFICATION FAILED: Local draft is missing {label} branch.')
            elif rec_branch != snap['branch']:
                warnings.append(
                    f"Local draft is STALE: recorded {label} branch {rec_branch} != current {snap['branch']}."
                )
            if rec_status is not None and rec_status != snap['status']:
                warnings.append(
                    f'Local draft is STALE: {label} working-tree status changed since local draft was saved.'
                )
            if not rec_fp:
                warnings.append(
                    f'VERIFICATION FAILED: Local draft is missing {label} worktree content fingerprint (pre-v1.2 draft).'
                )
            elif str(rec_fp).startswith('UNVERIFIABLE'):
                warnings.append(
                    f'VERIFICATION FAILED: Local draft recorded an UNVERIFIABLE {label} worktree content fingerprint.'
                )
            elif snap['fingerprint']['verifiable'] and rec_fp != snap['fingerprint']['value']:
                warnings.append(
                    f'Local draft is STALE: {label} working-tree file contents changed since local draft was saved.'
                )

        if shared_meta['task'] and draft_meta['task'] and draft_meta['task'] != shared_meta['task']:
            warnings.append(
                f"Local draft task ({draft_meta['task']}) differs from shared checkpoint task ({shared_meta['task']})."
            )
    return warnings, summary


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
        f"Local tracking ref: {upstream_line}\n"
        f"Worktree content fingerprint: {snapshot['fingerprint']['value']}\n\n"
        f"Recent commits:\n\n```text\n{recent_block}\n```\n\n"
        f"Local status (not for public sharing):\n\n```text\n{snapshot['status']}\n```\n"
    )


def atomic_write_text(target: Path, content: str, tmp_dir: Path) -> None:
    """Write atomically using a temporary file inside the validated gitignored tmp_dir."""
    tmp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='w',
            encoding='utf-8',
            newline='\n',
            prefix='ckpt_',
            suffix='.tmp',
            dir=tmp_dir,
            delete=False,
        ) as f:
            tmp = Path(f.name)
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
        tmp = None
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def preserve_previous_draft(root: Path, draft: Path, prev_label: str, tmp_dir: Path) -> str:
    history_dir = assert_contained_safe_path(root, HISTORY_DIR)
    history_dir.mkdir(parents=True, exist_ok=True)
    assert_contained_safe_path(root, HISTORY_DIR)
    stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ')
    backup_rel = f'{HISTORY_DIR}/PORTAL_HANDOFF.draft.{prev_label}.{stamp}.md'
    backup_path = assert_contained_safe_path(root, backup_rel)
    seq = 1
    while backup_path.exists():
        backup_rel = f'{HISTORY_DIR}/PORTAL_HANDOFF.draft.{prev_label}.{stamp}.{seq}.md'
        backup_path = assert_contained_safe_path(root, backup_rel)
        seq += 1
    assert_gitignored_untracked(root, backup_rel)
    prev_content = draft.read_text(encoding='utf-8')
    atomic_write_text(backup_path, prev_content, tmp_dir)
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
        help='Exit non-zero (3) if any verification failure, staleness, or drift warning is detected',
    )

    s_ckpt = sub.add_parser('checkpoint', help='Write a private local ignored checkpoint draft under local lock')
    s_ckpt.add_argument('--app', type=Path, required=True, help='Root of application repository')
    s_ckpt.add_argument('--agent', required=True)
    s_ckpt.add_argument('--task', required=True)
    s_ckpt.add_argument('--status', required=True, choices=['ready', 'in_progress', 'paused', 'blocked', 'done'])
    s_ckpt.add_argument('--next', required=True)
    s_ckpt.add_argument(
        '--expected-revision',
        type=int,
        default=None,
        help='Required when replacing an existing modern checkpoint; pass 0 (or --upgrade-legacy) for a legacy v1 draft',
    )
    s_ckpt.add_argument(
        '--upgrade-legacy',
        action='store_true',
        help='Explicitly upgrade an existing legacy draft (without Checkpoint revision metadata) to rev 1',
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

        shared = assert_contained_safe_path(root, SHARED)
        if not shared.is_file():
            raise ValueError('Shared checkpoint missing; read latest authorized GitHub ref')

        if a.cmd == 'resume':
            admin, app = inspect(root), inspect(a.app)
            shared_meta = parse_shared_checkpoint(shared)
            draft = assert_contained_safe_path(root, DRAFT)
            draft_meta = parse_draft_checkpoint(draft) if draft.is_file() else None
            warnings, summary = detect_staleness(admin, app, shared_meta, draft_meta)

            print('LOCAL VIEW ONLY. Verify latest remote ref and active writer before work.\n')
            print(shared.read_text(encoding='utf-8'))
            if draft_meta is not None:
                print('\n--- LOCAL DRAFT (may be stale; never automatically published) ---\n')
                print(draft_meta['raw'])
            print(fmt('Current admin', admin))
            print(fmt('Current app', app))
            print('## Verification & Staleness Check')
            print(f"- Admin ancestry vs shared ref: {summary['admin_ancestry'].upper()}")
            print(f"- App ancestry vs shared ref: {summary['app_ancestry'].upper()}")
            print(f"- Admin content fingerprint: {summary['admin_fingerprint']}")
            print(f"- App content fingerprint: {summary['app_fingerprint']}")
            if warnings:
                for w in warnings:
                    print('- WARNING: ' + w)
            else:
                print('- OK: All local refs, ancestry, and content fingerprints verified (still verify remote GitHub manually).')
            if a.strict and warnings:
                return 3
            return 0

        if a.status == 'blocked' and not a.blocker:
            raise ValueError('Blocked checkpoint requires --blocker')
        if a.status == 'done' and not a.test:
            raise ValueError('Done checkpoint requires actual test evidence or explicit NOT RUN justification')

        # Pre-validate draft path & gitignore before acquiring lock
        assert_contained_safe_path(root, DRAFT)
        assert_gitignored_untracked(root, DRAFT)

        with local_checkpoint_lock(root) as tmp_dir:
            draft = assert_contained_safe_path(root, DRAFT)
            assert_gitignored_untracked(root, DRAFT)

            draft_meta = parse_draft_checkpoint(draft) if draft.is_file() else None
            prev_label: str | None = None
            prev_rev = 0

            if draft_meta is None:
                if a.expected_revision is not None and a.expected_revision != 0:
                    raise ValueError(
                        f'Checkpoint revision mismatch: expected {a.expected_revision}, but no local draft exists (rev 0).'
                    )
                next_rev = 1
            else:
                if draft_meta['malformed_revision']:
                    raise ValueError(
                        'Existing local draft has malformed Checkpoint revision metadata; inspect and reconcile manually.'
                    )
                if draft_meta['has_revision']:
                    prev_rev = int(draft_meta['revision'])
                    if a.expected_revision is None:
                        raise ValueError(
                            f'Replacing existing local checkpoint (rev {prev_rev}) requires --expected-revision {prev_rev}. '
                            'Run resume to verify current revision first.'
                        )
                    if a.expected_revision != prev_rev:
                        raise ValueError(
                            f'Checkpoint revision mismatch: expected {a.expected_revision}, actual local draft revision is {prev_rev}. '
                            'Run resume and reconcile before writing.'
                        )
                    prev_label = f'rev{prev_rev}'
                    next_rev = prev_rev + 1
                else:
                    # Explicit legacy v1 draft handling
                    if a.expected_revision is not None and a.expected_revision != 0:
                        raise ValueError(
                            f'Legacy local draft has no revision (rev 0); --expected-revision {a.expected_revision} does not match.'
                        )
                    if not a.upgrade_legacy and a.expected_revision != 0:
                        raise ValueError(
                            'Existing local draft is a legacy checkpoint without revision metadata; '
                            'pass --expected-revision 0 or --upgrade-legacy to archive it and upgrade to rev 1.'
                        )
                    prev_rev = 0
                    prev_label = 'legacy'
                    next_rev = 1

                prev_agent = str(draft_meta.get('agent') or '').strip()
                if prev_agent and prev_agent.casefold() != a.agent.strip().casefold() and not a.confirm_handover:
                    raise ValueError(
                        f"Conflicting local draft owner: existing draft ({prev_label}) belongs to '{prev_agent}', "
                        f"not '{a.agent}'. Confirm human handover and pass --confirm-handover to take over locally "
                        '(note: local locking does not provide distributed locking across computers).'
                    )

            # Inspect inside lock so recorded snapshot matches locked transaction state
            admin, app = inspect(root), inspect(a.app)
            shared_meta = parse_shared_checkpoint(shared)
            warnings, _ = detect_staleness(admin, app, shared_meta, draft_meta)

            backup_rel: str | None = None
            if draft.exists() and prev_label is not None:
                backup_rel = preserve_previous_draft(root, draft, prev_label, tmp_dir)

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
                'Local ownership note: Local machine interprocess lock only; does not provide distributed locking across computers.',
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
                lines += ['## Drift & Verification Warnings (at checkpoint time)'] + ['- ' + w for w in warnings] + ['']
            lines += [
                fmt('Admin worktree', admin),
                fmt('Application worktree', app),
                'Review actual diff locally. Redact and run lint-shared + human privacy review before preparing a shared checkpoint. No commit/push/deploy performed.\n',
            ]

            draft.parent.mkdir(parents=True, exist_ok=True)
            draft = assert_contained_safe_path(root, DRAFT)
            atomic_write_text(draft, '\n'.join(lines), tmp_dir)
            msg = f'Saved local checkpoint: {DRAFT} (rev {next_rev}, not published)'
            if backup_rel:
                msg += f'; previous draft preserved at {backup_rel}'
            print(msg)
            return 0
    except (ValueError, OSError) as exc:
        p.exit(2, str(exc) + '\n')


if __name__ == '__main__':
    raise SystemExit(main())
