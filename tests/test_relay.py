import contextlib
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
FILE = REPO_ROOT / 'execution' / 'relay.py'
spec = importlib.util.spec_from_file_location('relay', FILE)
relay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(relay)


def git(p: Path, *args: str) -> str:
    env = dict(os.environ, GIT_OPTIONAL_LOCKS='0', GIT_TERMINAL_PROMPT='0')
    res = subprocess.run(
        ['git', '-C', str(p), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        env=env,
    )
    return res.stdout.rstrip('\r\n')


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class _BaseRelayTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = Path(self.tmp.name)
        self.admin = p / 'admin'
        self.app = p / 'app'
        for repo in (self.admin, self.app):
            repo.mkdir()
            git(repo, 'init', '-q', '-b', 'main')
            git(repo, 'config', 'user.email', 'test@example.invalid')
            git(repo, 'config', 'user.name', 'Synthetic Test')
            (repo / 'README.md').write_text('test\n', encoding='utf-8')
            git(repo, 'add', '.')
            git(repo, 'commit', '-qm', 'initial')
        self.app_head = git(self.app, 'rev-parse', 'HEAD')
        self.admin_initial = git(self.admin, 'rev-parse', 'HEAD')
        git(self.app, 'update-ref', 'refs/remotes/origin/main', self.app_head)
        git(self.admin, 'update-ref', 'refs/remotes/origin/main', self.admin_initial)
        (self.admin / 'docs/agent').mkdir(parents=True)
        (self.admin / relay.SHARED).write_text(
            '# PORTAL LK-FEB — shared engineering checkpoint\n\n'
            'Updated: 2026-12-01 WIB\n'
            'Task: G0-01\n'
            'Status: BLOCKED\n'
            'Owner / active writer: Synthetic\n\n'
            '## Public references\n'
            f'- LK-FEB admin main inspected: {self.admin_initial}.\n'
            f'- Portal app main inspected: {self.app_head}.\n',
            encoding='utf-8',
        )
        (self.admin / '.gitignore').write_text(
            relay.DRAFT + '\n' + relay.HISTORY_DIR + '/\n' + relay.PRIVATE_TMP_DIR + '/\n',
            encoding='utf-8',
        )
        git(self.admin, 'add', '.')
        git(self.admin, 'commit', '-qm', 'relay fixture')

    def run_cmd(self, *args: str, root: Path | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = relay.main(list(args), root=root or self.admin)
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 1
        return code, out.getvalue(), err.getvalue()

    def checkpoint(
        self,
        *args: str,
        agent: str = 'AgentA',
        task: str = 'G0-01',
        status: str = 'paused',
        nxt: str = 'Check evidence',
    ) -> tuple[int, str, str]:
        return self.run_cmd(
            'checkpoint',
            '--app',
            str(self.app),
            '--agent',
            agent,
            '--task',
            task,
            '--status',
            status,
            '--next',
            nxt,
            *args,
        )


class RelayUnitTests(_BaseRelayTestCase):
    """Deterministic cross-platform unit & regression tests (zero OS-privilege skips)."""

    def test_resume_clean_and_strict_passes(self) -> None:
        code, out, err = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 0, err)
        self.assertIn('G0-01', out)
        self.assertIn(self.app_head, out)
        self.assertIn('\n## Current app\n', out)
        self.assertNotIn(' ## Current app', out)
        self.assertIn('Recent commits:', out)
        self.assertIn('Admin ancestry vs shared ref: VERIFIED', out)
        self.assertIn('App ancestry vs shared ref: VERIFIED', out)
        self.assertIn('Worktree content fingerprint: sha256:', out)

    def test_resume_displays_existing_local_draft(self) -> None:
        code, _, err = self.checkpoint('--completed', 'Step one')
        self.assertEqual(code, 0, err)
        code, out, err = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 0, err)
        self.assertIn('--- LOCAL DRAFT', out)
        self.assertIn('Step one', out)
        self.assertIn('Checkpoint revision: 1', out)

    def test_porcelain_whitespace_preserved_for_unstaged_mod(self) -> None:
        (self.app / 'README.md').write_text('dirty\n', encoding='utf-8')
        code, _, err = self.checkpoint('--test', 'NOT RUN: synthetic checkpoint')
        self.assertEqual(code, 0, err)
        text = (self.admin / relay.DRAFT).read_text(encoding='utf-8')
        self.assertIn('```text\n M README.md\n```', text)
        self.assertIn('NOT RUN', text)
        self.assertEqual(git(self.admin, 'status', '--porcelain'), '')

    def test_utf8_non_ascii_and_emdash_roundtrip(self) -> None:
        utf8_name = 'Catatan_Rapat_—_BEM_é.md'
        (self.app / utf8_name).write_text('halo — dunia\n', encoding='utf-8')
        code, _, err = self.checkpoint('--completed', 'Verifikasi — UTF-8')
        self.assertEqual(code, 0, err)
        text = (self.admin / relay.DRAFT).read_text(encoding='utf-8')
        self.assertIn('# PRIVATE LOCAL CHECKPOINT — NOT PUBLISHED', text)
        self.assertIn(utf8_name, text)
        self.assertIn('Verifikasi — UTF-8', text)

    def test_git_readonly_env_timeout_and_index_untouched(self) -> None:
        app_index = self.app / '.git' / 'index'
        admin_index = self.admin / '.git' / 'index'
        app_idx_before = sha256_file(app_index)
        admin_idx_before = sha256_file(admin_index)

        real_run = subprocess.run
        seen_calls: list[dict] = []

        def spy_run(*args, **kwargs):
            seen_calls.append(kwargs)
            return real_run(*args, **kwargs)

        with mock.patch.object(relay.subprocess, 'run', side_effect=spy_run):
            code, _, err = self.checkpoint('--completed', 'Read-only check')
        self.assertEqual(code, 0, err)
        self.assertGreater(len(seen_calls), 0)
        for kw in seen_calls:
            self.assertEqual(kw['env'].get('GIT_OPTIONAL_LOCKS'), '0')
            self.assertEqual(kw['env'].get('GIT_TERMINAL_PROMPT'), '0')
            self.assertEqual(kw.get('timeout'), relay.GIT_TIMEOUT_SECONDS)

        self.assertEqual(sha256_file(app_index), app_idx_before)
        self.assertEqual(sha256_file(admin_index), admin_idx_before)

    def test_no_app_changes_or_commit(self) -> None:
        sha = git(self.app, 'rev-parse', 'HEAD')
        code, _, err = self.checkpoint()
        self.assertEqual(code, 0, err)
        self.assertEqual(git(self.app, 'rev-parse', 'HEAD'), sha)
        self.assertEqual(git(self.app, 'status', '--porcelain'), '')

    def test_blocked_and_done_validation(self) -> None:
        code, _, _ = self.checkpoint(status='blocked')
        self.assertEqual(code, 2)
        self.assertFalse((self.admin / relay.DRAFT).exists())

        code, _, _ = self.checkpoint(status='done')
        self.assertEqual(code, 2)
        self.assertFalse((self.admin / relay.DRAFT).exists())

        code, _, err = self.checkpoint('--blocker', 'Missing SHA', status='blocked')
        self.assertEqual(code, 0, err)
        code, _, err = self.checkpoint('--expected-revision', '1', '--test', 'unit PASS', status='done')
        self.assertEqual(code, 0, err)

    def test_repo_root_and_detached_head_edges(self) -> None:
        code, _, _ = self.run_cmd('resume', '--app', str(self.admin))
        self.assertEqual(code, 2)

        sub = self.app / 'nested'
        sub.mkdir()
        code, _, _ = self.run_cmd('resume', '--app', str(sub))
        self.assertEqual(code, 2)

        non_git = Path(self.tmp.name) / 'not_a_repo'
        non_git.mkdir()
        code, _, _ = self.run_cmd('resume', '--app', str(non_git))
        self.assertEqual(code, 2)

        git(self.app, 'checkout', '--detach', '-q', self.app_head)
        code, out, _ = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 3)
        self.assertIn('Branch: DETACHED', out)

    def test_ignore_and_tracked_protection(self) -> None:
        # Missing all ignore rules
        (self.admin / '.gitignore').write_text('', encoding='utf-8')
        code, _, _ = self.checkpoint()
        self.assertEqual(code, 2)

        # Draft ignored, but PRIVATE_TMP_DIR NOT ignored -> refused (QC2-05)
        (self.admin / '.gitignore').write_text(relay.DRAFT + '\n' + relay.HISTORY_DIR + '/\n', encoding='utf-8')
        code, _, err = self.checkpoint()
        self.assertEqual(code, 2)
        self.assertIn('not ignored', err)

        # Draft + TMP ignored, but HISTORY_DIR NOT ignored -> second checkpoint refused
        (self.admin / '.gitignore').write_text(relay.DRAFT + '\n' + relay.PRIVATE_TMP_DIR + '/\n', encoding='utf-8')
        code, _, err = self.checkpoint()
        self.assertEqual(code, 0, err)
        code, _, err = self.checkpoint('--expected-revision', '1')
        self.assertEqual(code, 2)
        self.assertIn('not ignored', err)

        # Restore full gitignore and verify tracked draft refused
        (self.admin / '.gitignore').write_text(
            relay.DRAFT + '\n' + relay.HISTORY_DIR + '/\n' + relay.PRIVATE_TMP_DIR + '/\n',
            encoding='utf-8',
        )
        p = self.admin / relay.DRAFT
        p.write_text('tracked', encoding='utf-8')
        git(self.admin, 'add', '-f', relay.DRAFT)
        code, _, _ = self.checkpoint('--expected-revision', '1')
        self.assertEqual(code, 2)
        self.assertEqual(p.read_text(encoding='utf-8'), 'tracked')

    def test_missing_shared_checkpoint(self) -> None:
        (self.admin / relay.SHARED).unlink()
        code, _, _ = self.checkpoint()
        self.assertEqual(code, 2)

    def test_narrow_helper_symlink_junction_reparse_and_traversal_refused(self) -> None:
        """QC2-04: Mock narrow filesystem helpers on relay, never global os.name."""
        # 1. Narrow draft symlink helper
        with mock.patch.object(relay, '_is_symlink_path', side_effect=lambda p: p.name == 'PORTAL_HANDOFF.draft.md'):
            code, _, err = self.checkpoint()
            self.assertEqual(code, 2)
            self.assertIn('symlink/junction/reparse', err)
            self.assertFalse((self.admin / relay.DRAFT).exists())

        # 2. Narrow .agent parent symlink helper
        with mock.patch.object(relay, '_is_symlink_path', side_effect=lambda p: p.name == '.agent'):
            code, _, err = self.checkpoint()
            self.assertEqual(code, 2)
            self.assertIn('symlink/junction/reparse', err)

        # 3. Narrow junction helper on private tmp dir
        with mock.patch.object(relay, '_is_junction_path', side_effect=lambda p: p.name == 'PORTAL_HANDOFF.tmp'):
            code, _, err = self.checkpoint()
            self.assertEqual(code, 2)
            self.assertIn('symlink/junction/reparse', err)

        # 4. Narrow Windows reparse helper test (zero global os.name mutation!)
        fake_stat = mock.MagicMock()
        fake_stat.st_file_attributes = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x0400)
        real_lstat = os.lstat

        def fake_lstat(path: Path):
            if path.name == '.agent':
                return fake_stat
            return real_lstat(path)

        (self.admin / '.agent').mkdir(exist_ok=True)
        with (
            mock.patch.object(relay, '_is_nt_platform', return_value=True),
            mock.patch.object(relay, '_lstat_path', side_effect=fake_lstat),
        ):
            self.assertTrue(relay._has_windows_reparse_attr(self.admin / '.agent'))
            code, _, err = self.checkpoint()
            self.assertEqual(code, 2)
            self.assertIn('symlink/junction/reparse', err)

        # 5. Path traversal & Windows drive-relative path refusal
        with self.assertRaises(ValueError):
            relay.assert_contained_safe_path(self.admin, '../escape.md')
        with self.assertRaises(ValueError):
            relay.assert_contained_safe_path(self.admin, str(Path(self.tmp.name) / 'abs.md'))
        with self.assertRaises(ValueError):
            relay.assert_contained_safe_path(self.admin, 'C:drive_relative.md')

    # --- QC2-01: Atomic concurrency, required expected-revision, legacy draft handling ---

    def test_modern_checkpoint_requires_expected_revision_and_preserves_history(self) -> None:
        code, out1, err1 = self.checkpoint('--completed', 'First slice')
        self.assertEqual(code, 0, err1)
        self.assertIn('rev 1', out1)
        rev1_text = (self.admin / relay.DRAFT).read_text(encoding='utf-8')

        # Omitting --expected-revision when replacing an existing modern checkpoint is REFUSED
        code, _, err = self.checkpoint('--completed', 'Missing rev')
        self.assertEqual(code, 2)
        self.assertIn('requires --expected-revision 1', err)
        self.assertEqual((self.admin / relay.DRAFT).read_text(encoding='utf-8'), rev1_text)

        # Wrong expected revision is REFUSED
        code, _, err = self.checkpoint('--expected-revision', '99', '--completed', 'Bad rev')
        self.assertEqual(code, 2)
        self.assertIn('revision mismatch', err.lower())
        self.assertEqual((self.admin / relay.DRAFT).read_text(encoding='utf-8'), rev1_text)

        # Matching expected revision succeeds and archives rev 1
        code, out2, err2 = self.checkpoint('--expected-revision', '1', '--completed', 'Second slice')
        self.assertEqual(code, 0, err2)
        self.assertIn('rev 2', out2)
        self.assertIn('previous draft preserved at', out2)

        backups = list((self.admin / relay.HISTORY_DIR).glob('PORTAL_HANDOFF.draft.rev1.*.md'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding='utf-8'), rev1_text)
        self.assertEqual(git(self.admin, 'status', '--porcelain'), '')

    def test_legacy_draft_explicit_upgrade_and_malformed_revision_refused(self) -> None:
        draft_p = self.admin / relay.DRAFT
        draft_p.parent.mkdir(exist_ok=True)
        legacy_content = (
            '# PRIVATE LOCAL CHECKPOINT — NOT PUBLISHED\n\n'
            'Updated: 2026-11-30T23:00:00+00:00\n'
            'Agent: AgentA\n'
            'Task: G0-01\n'
            'Status: blocked\n'
        )
        draft_p.write_text(legacy_content, encoding='utf-8')

        # Implicit replacement of legacy draft is refused
        code, _, err = self.checkpoint('--completed', 'Implicit upgrade', agent='AgentA')
        self.assertEqual(code, 2)
        self.assertIn('legacy checkpoint', err.lower())
        self.assertEqual(draft_p.read_text(encoding='utf-8'), legacy_content)

        # Wrong expected-revision for legacy draft is refused
        code, _, err = self.checkpoint('--expected-revision', '1', '--completed', 'Wrong rev', agent='AgentA')
        self.assertEqual(code, 2)
        self.assertIn('legacy', err.lower())

        # Explicit --upgrade-legacy succeeds and archives legacy draft cleanly
        code, out, err = self.checkpoint('--upgrade-legacy', '--completed', 'Explicit upgrade', agent='AgentA')
        self.assertEqual(code, 0, err)
        self.assertIn('rev 1', out)
        backups = list((self.admin / relay.HISTORY_DIR).glob('PORTAL_HANDOFF.draft.legacy.*.md'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding='utf-8'), legacy_content)

        # Malformed Checkpoint revision fails closed
        draft_p.write_text('Checkpoint revision: not-a-number\nAgent: AgentA\n', encoding='utf-8')
        code, _, err = self.checkpoint('--expected-revision', '1', agent='AgentA')
        self.assertEqual(code, 2)
        self.assertIn('malformed', err.lower())

    def test_conflicting_agent_ownership_detection(self) -> None:
        code, _, err = self.checkpoint('--completed', 'Owned by AgentA', agent='AgentA')
        self.assertEqual(code, 0, err)
        rev1_text = (self.admin / relay.DRAFT).read_text(encoding='utf-8')

        code, _, err = self.checkpoint('--expected-revision', '1', '--completed', 'Hijack attempt', agent='AgentB')
        self.assertEqual(code, 2)
        self.assertIn('Conflicting local draft owner', err)
        self.assertIn('does not provide distributed locking across computers', err)
        self.assertEqual((self.admin / relay.DRAFT).read_text(encoding='utf-8'), rev1_text)

        code, out, err = self.checkpoint(
            '--expected-revision', '1', '--confirm-handover', '--completed', 'Approved handover', agent='AgentB'
        )
        self.assertEqual(code, 0, err)
        self.assertIn('rev 2', out)
        draft_now = (self.admin / relay.DRAFT).read_text(encoding='utf-8')
        self.assertIn('Agent: AgentB', draft_now)
        self.assertIn('does not provide distributed locking across computers', draft_now)
        backups = list((self.admin / relay.HISTORY_DIR).glob('PORTAL_HANDOFF.draft.rev1.*.md'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding='utf-8'), rev1_text)

    def test_concurrent_writers_atomic_lock_one_wins_one_rejected(self) -> None:
        """QC2-01: Two real OS subprocesses race on --expected-revision 1; exactly one succeeds."""
        code, _, err = self.checkpoint('--completed', 'Base rev 1', agent='AgentA')
        self.assertEqual(code, 0, err)
        rev1_text = (self.admin / relay.DRAFT).read_text(encoding='utf-8')

        gate_file = Path(self.tmp.name) / 'go.signal'
        worker_code = (
            'import importlib.util, pathlib, sys, time\n'
            'file_p, admin_p, app_p, gate_p, label = sys.argv[1:6]\n'
            'spec = importlib.util.spec_from_file_location("relay", file_p)\n'
            'mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)\n'
            'gate = pathlib.Path(gate_p)\n'
            'while not gate.exists():\n'
            '    time.sleep(0.01)\n'
            'rc = mod.main([\n'
            '    "checkpoint", "--app", app_p, "--agent", "AgentA", "--task", "G0-01",\n'
            '    "--status", "paused", "--next", "Next " + label,\n'
            '    "--expected-revision", "1", "--completed", "Writer " + label\n'
            '], root=pathlib.Path(admin_p))\n'
            'raise SystemExit(rc)\n'
        )
        p1 = subprocess.Popen(
            [sys.executable, '-B', '-c', worker_code, str(FILE), str(self.admin), str(self.app), str(gate_file), 'W1'],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
        )
        p2 = subprocess.Popen(
            [sys.executable, '-B', '-c', worker_code, str(FILE), str(self.admin), str(self.app), str(gate_file), 'W2'],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
        )
        time.sleep(0.15)
        gate_file.write_text('go', encoding='utf-8')
        out1, err1 = p1.communicate(timeout=30)
        out2, err2 = p2.communicate(timeout=30)

        results = sorted([(p1.returncode, out1, err1), (p2.returncode, out2, err2)], key=lambda r: r[0])
        # Exactly one winner (exit 0) and one rejected conflicting writer (exit 2)
        self.assertEqual([r[0] for r in results], [0, 2], f'Unexpected race results: {results}')
        self.assertIn('rev 2', results[0][1])
        self.assertIn('revision mismatch', results[1][2].lower())

        final_draft = (self.admin / relay.DRAFT).read_text(encoding='utf-8')
        self.assertIn('Checkpoint revision: 2', final_draft)
        backups = list((self.admin / relay.HISTORY_DIR).glob('PORTAL_HANDOFF.draft.rev1.*.md'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding='utf-8'), rev1_text)
        # Lock file and temp dir remain completely gitignored
        self.assertEqual(git(self.admin, 'status', '--porcelain'), '')

    def test_lock_timeout_when_held_by_another_process(self) -> None:
        """QC2-01: Holding the interprocess lock blocks a second process until clean timeout."""
        with relay.local_checkpoint_lock(self.admin):
            worker_code = (
                'import importlib.util, pathlib, sys\n'
                'file_p, admin_p, app_p = sys.argv[1:4]\n'
                'spec = importlib.util.spec_from_file_location("relay", file_p)\n'
                'mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)\n'
                'mod.LOCK_TIMEOUT_SECONDS = 0.15\n'
                'rc = mod.main([\n'
                '    "checkpoint", "--app", app_p, "--agent", "AgentA", "--task", "G0-01",\n'
                '    "--status", "paused", "--next", "Blocked by lock"\n'
                '], root=pathlib.Path(admin_p))\n'
                'raise SystemExit(rc)\n'
            )
            res = subprocess.run(
                [sys.executable, '-B', '-c', worker_code, str(FILE), str(self.admin), str(self.app)],
                capture_output=True,
                text=True,
                encoding='utf-8',
                timeout=15,
                check=False,
            )
        self.assertEqual(res.returncode, 2)
        self.assertIn('Timed out waiting for local checkpoint lock', res.stderr)
        self.assertIn('does not provide distributed locking across computers', res.stderr)

    # --- QC2-02: Content-level stale detection ---

    def test_content_level_stale_dirty_tracked_file_modified_twice(self) -> None:
        (self.app / 'README.md').write_text('secret-body-v1\n', encoding='utf-8')
        code, _, err = self.checkpoint('--completed', 'Captured dirty v1')
        self.assertEqual(code, 0, err)
        draft_text = (self.admin / relay.DRAFT).read_text(encoding='utf-8')
        self.assertIn('Worktree content fingerprint: sha256:', draft_text)
        self.assertNotIn('secret-body-v1', draft_text)
        self.assertNotIn('@@', draft_text)

        # Verified clean immediately after checkpoint
        code, _, err = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 0, err)

        # Modify the SAME already-dirty tracked file again -> porcelain stays " M README.md"
        (self.app / 'README.md').write_text('secret-body-v2\n', encoding='utf-8')
        self.assertEqual(git(self.app, 'status', '--short'), ' M README.md')
        code, out, _ = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 3)
        self.assertIn('application working-tree file contents changed', out)

    def test_content_level_stale_existing_untracked_file_modified(self) -> None:
        note = self.app / 'notes_local.txt'
        note.write_text('untracked-payload-1\n', encoding='utf-8')
        code, _, err = self.checkpoint('--completed', 'Captured untracked v1')
        self.assertEqual(code, 0, err)
        draft_text = (self.admin / relay.DRAFT).read_text(encoding='utf-8')
        self.assertNotIn('untracked-payload-1', draft_text)

        code, _, err = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 0, err)

        # Change contents of the EXISTING untracked file -> porcelain stays "?? notes_local.txt"
        note.write_text('untracked-payload-2\n', encoding='utf-8')
        self.assertEqual(git(self.app, 'status', '--short'), '?? notes_local.txt')
        code, out, _ = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 3)
        self.assertIn('application working-tree file contents changed', out)

    def test_content_level_stale_staged_file_modified_twice(self) -> None:
        (self.app / 'README.md').write_text('staged-1\n', encoding='utf-8')
        git(self.app, 'add', 'README.md')
        code, _, err = self.checkpoint('--completed', 'Captured staged v1')
        self.assertEqual(code, 0, err)
        code, _, err = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 0, err)

        (self.app / 'README.md').write_text('staged-2\n', encoding='utf-8')
        git(self.app, 'add', 'README.md')
        self.assertEqual(git(self.app, 'status', '--short'), 'M  README.md')
        code, out, _ = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 3)
        self.assertIn('application working-tree file contents changed', out)

    def test_unreadable_or_unverifiable_file_fails_closed(self) -> None:
        (self.app / 'locked_note.txt').write_text('private\n', encoding='utf-8')
        with mock.patch.object(relay, '_hash_file_bytes', side_effect=PermissionError('access denied')):
            code, out, _ = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 3)
        self.assertIn('UNVERIFIABLE', out)
        self.assertIn('unreadable or unverifiable untracked file(s)', out)
        self.assertNotIn('private', out)

    # --- QC2-03: Fail-closed verification & 3-state ancestry ---

    def test_fail_closed_missing_and_malformed_required_refs(self) -> None:
        shared_p = self.admin / relay.SHARED
        orig = shared_p.read_text(encoding='utf-8')

        # 1. Malformed short SHA -> fails closed under --strict
        shared_p.write_text(orig.replace(self.app_head, self.app_head[:7]), encoding='utf-8')
        git(self.admin, 'add', relay.SHARED)
        git(self.admin, 'commit', '-qm', 'malformed app sha')
        code, out, _ = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 3)
        self.assertIn('malformed Portal app inspected commit SHA', out)

        # 2. Missing admin inspected ref -> fails closed under --strict
        no_admin_ref = '\n'.join(l for l in orig.splitlines() if 'LK-FEB admin' not in l) + '\n'
        shared_p.write_text(no_admin_ref, encoding='utf-8')
        git(self.admin, 'add', relay.SHARED)
        git(self.admin, 'commit', '-qm', 'missing admin sha')
        code, out, _ = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 3)
        self.assertIn('missing required LK-FEB admin inspected commit SHA', out)

        # 3. Missing refs/remotes/origin/main -> fails closed under --strict
        shared_p.write_text(orig, encoding='utf-8')
        git(self.admin, 'add', relay.SHARED)
        git(self.admin, 'commit', '-qm', 'restore valid refs')
        git(self.app, 'update-ref', '-d', 'refs/remotes/origin/main')
        code, out, _ = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 3)
        self.assertIn('refs/remotes/origin/main is missing', out)

    def test_fail_closed_distinguishes_verified_diverged_and_unknown_ancestry(self) -> None:
        # 1. Verified ancestry
        self.assertEqual(relay.check_ancestry(self.admin, self.admin_initial, 'HEAD'), 'verified')

        # 2. Diverged ancestry (real orphan commit in local object DB)
        git(self.admin, 'checkout', '--orphan', 'diverged-side')
        (self.admin / 'side.txt').write_text('side\n', encoding='utf-8')
        git(self.admin, 'add', 'side.txt')
        git(self.admin, 'commit', '-qm', 'diverged root')
        diverged_sha = git(self.admin, 'rev-parse', 'HEAD')
        git(self.admin, 'checkout', '-q', 'main')

        self.assertEqual(relay.check_ancestry(self.admin, diverged_sha, 'HEAD'), 'diverged')
        shared_p = self.admin / relay.SHARED
        orig = shared_p.read_text(encoding='utf-8')
        shared_p.write_text(orig.replace(self.admin_initial, diverged_sha), encoding='utf-8')
        git(self.admin, 'add', relay.SHARED)
        git(self.admin, 'commit', '-qm', 'point to diverged')
        code, out, _ = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 3)
        self.assertIn('Admin ancestry vs shared ref: DIVERGED', out)
        self.assertIn('DIVERGED: Admin HEAD', out)

        # 3. Unknown ancestry (40-char SHA absent from local Git object DB) -> fail closed!
        missing_sha = 'f' * 40
        self.assertEqual(relay.check_ancestry(self.admin, missing_sha, 'HEAD'), 'unknown')
        shared_p.write_text(orig.replace(self.admin_initial, missing_sha), encoding='utf-8')
        git(self.admin, 'add', relay.SHARED)
        git(self.admin, 'commit', '-qm', 'point to unknown sha')
        code, out, _ = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 3)
        self.assertIn('Admin ancestry vs shared ref: UNKNOWN', out)
        self.assertIn('UNKNOWN ANCESTRY', out)

    def test_stale_detection_app_head_draft_shared_edit_and_upstream_behind(self) -> None:
        code, _, err = self.checkpoint()
        self.assertEqual(code, 0, err)

        # Advance app HEAD
        (self.app / 'README.md').write_text('v2\n', encoding='utf-8')
        git(self.app, 'add', 'README.md')
        git(self.app, 'commit', '-qm', 'advance app')
        code, out, _ = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 3)
        self.assertIn('differs from shared checkpoint app ref', out)
        self.assertIn('Local draft is STALE: recorded application HEAD', out)

        # Uncommitted shared checkpoint edit
        shared_p = self.admin / relay.SHARED
        shared_p.write_text(shared_p.read_text(encoding='utf-8') + '\nExtra note.\n', encoding='utf-8')
        code, out, _ = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 3)
        self.assertIn('uncommitted local changes', out)
        self.assertIn('docs/agent/PORTAL_HANDOFF.md content changed', out)

    def test_stale_detection_behind_local_tracking_ref(self) -> None:
        bare = Path(self.tmp.name) / 'app_origin.git'
        git(self.app, 'clone', '--bare', '-q', str(self.app), str(bare))
        git(self.app, 'remote', 'add', 'origin', str(bare))
        git(self.app, 'fetch', '-q', 'origin')
        git(self.app, 'branch', '--set-upstream-to=origin/main', 'main')

        other = Path(self.tmp.name) / 'other_app'
        git(self.app, 'clone', '-q', str(bare), str(other))
        git(other, 'config', 'user.email', 'test@example.invalid')
        git(other, 'config', 'user.name', 'Synthetic Test')
        (other / 'README.md').write_text('remote update\n', encoding='utf-8')
        git(other, 'add', 'README.md')
        git(other, 'commit', '-qm', 'remote commit')
        git(other, 'push', '-q', 'origin', 'main')
        git(self.app, 'fetch', '-q', 'origin')

        code, out, _ = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 3)
        self.assertIn('is behind origin/main by 1 commit(s)', out)

    # --- QC2-05: Private temp directory & interrupted write preservation ---

    def test_interrupted_write_and_replace_preserves_checkpoint_and_git_clean(self) -> None:
        code, _, err = self.checkpoint('--completed', 'Stable rev 1')
        self.assertEqual(code, 0, err)
        rev1_text = (self.admin / relay.DRAFT).read_text(encoding='utf-8')

        # 1. Interrupted during fsync/write -> existing rev 1 preserved, zero stray temp files, git clean
        with mock.patch.object(relay.os, 'fsync', side_effect=OSError('simulated disk interruption')):
            code, _, _ = self.checkpoint('--expected-revision', '1', '--completed', 'Failed rev 2')
        self.assertEqual(code, 2)
        self.assertEqual((self.admin / relay.DRAFT).read_text(encoding='utf-8'), rev1_text)
        self.assertEqual(list((self.admin / relay.PRIVATE_TMP_DIR).glob('ckpt_*.tmp')), [])
        self.assertEqual(git(self.admin, 'status', '--porcelain'), '')

        # 2. Interrupted during final os.replace on draft -> rev 1 preserved, git clean
        real_replace = os.replace

        def fail_on_draft(src, dst):
            if Path(dst).name == 'PORTAL_HANDOFF.draft.md':
                raise OSError('simulated replace interruption')
            return real_replace(src, dst)

        with mock.patch.object(relay.os, 'replace', side_effect=fail_on_draft):
            code, _, _ = self.checkpoint('--expected-revision', '1', '--completed', 'Failed replace')
        self.assertEqual(code, 2)
        self.assertEqual((self.admin / relay.DRAFT).read_text(encoding='utf-8'), rev1_text)
        self.assertEqual(list((self.admin / relay.PRIVATE_TMP_DIR).glob('ckpt_*.tmp')), [])
        self.assertEqual(git(self.admin, 'status', '--porcelain'), '')

        # 3. Even if a hard crash leaves a temp artifact in PRIVATE_TMP_DIR, it stays strictly gitignored
        orphan = self.admin / relay.PRIVATE_TMP_DIR / 'ckpt_crash_recovery.tmp'
        orphan.write_text('partial private checkpoint\n', encoding='utf-8')
        self.assertEqual(git(self.admin, 'status', '--porcelain'), '')

    # --- Privacy lint & administrative workflow preservation ---

    def test_lint_shared_clean_on_real_repo_docs(self) -> None:
        for rel in ('docs/agent/PORTAL_HANDOFF.md', 'docs/agent/PORTAL_SPEC_INDEX.md'):
            code, out, err = self.run_cmd('lint-shared', '--file', rel, root=REPO_ROOT)
            self.assertEqual(code, 0, f'{rel} failed lint:\n{out}\n{err}')
            self.assertIn('does NOT replace human privacy review', out)
            self.assertIn('PASS: 0 heuristic findings', out)

    def test_lint_shared_detects_sensitive_data_without_echoing_secrets(self) -> None:
        priv_hdr = '-----BEGIN ' + 'PRIVATE KEY-----'
        secret_tok = 'ghp_' + '0123456789abcdef' * 2
        fake_jwt = 'eyJhbGciOiJIUzI1NiJ9.' + 'eyJzdWIiOiIwIn0.' + 'syntheticSig1234567890'
        fake_bearer = 'Bearer ' + 'syntheticBearerToken123456'
        fake_db = 'postgresql://' + 'synth_user:SynthPass99@db.example.invalid:5432/test'
        dirty_doc = self.admin / 'docs/agent/PORTAL_HANDOFF.md'
        dirty_doc.write_text(
            f'{priv_hdr}\n'
            f'token={secret_tok}\n'
            f'jwt={fake_jwt}\n'
            f'Authorization: {fake_bearer}\n'
            f'DSN: {fake_db}\n'
            'Contact: synthetic.tester@demo-org.test\n'
            'Phone: 0800-0000-0000\n'
            'NIM: 999999999\n'
            'Path: C:\\Users\\Synthetic\\secret.txt and ~/private/notes.md\n'
            'Drive: https://drive.google.com/file/d/00000000000000000000000000/view\n'
            'DB: https://syntheticprojid00.supabase.co\n'
            'PRIVATE LOCAL CHECKPOINT\n',
            encoding='utf-8',
        )
        code, out, err = self.run_cmd('lint-shared')
        self.assertEqual(code, 2, err)
        self.assertIn('does NOT replace human privacy review', out)
        for expected_rule in (
            'PRIVATE_KEY_HEADER',
            'TOKEN_OR_SECRET_PREFIX',
            'JWT_TOKEN',
            'AUTH_HEADER_TOKEN',
            'DB_CONNECTION_STRING',
            'EMAIL_ADDRESS',
            'PHONE_OR_WHATSAPP',
            'LABELED_NIM_OR_BANK_OR_NIK',
            'LOCAL_ABSOLUTE_PATH',
            'GOOGLE_WORKSPACE_ID',
            'SUPABASE_PROJECT_URL',
            'PRIVATE_MARKER',
        ):
            self.assertIn(expected_rule, out)
        self.assertNotIn(secret_tok, out)
        self.assertNotIn(fake_jwt, out)
        self.assertNotIn('SynthPass99', out)

        code, _, _ = self.run_cmd('lint-shared', '--file', '../outside.md')
        self.assertEqual(code, 2)
        code, _, _ = self.run_cmd('lint-shared', '--file', 'C:relative.md')
        self.assertEqual(code, 2)

    def test_adapters_preserve_admin_and_reference_portal_lane(self) -> None:
        for rel in (
            'AGENTS.md',
            'CLAUDE.md',
            'GEMINI.md',
            '.github/copilot-instructions.md',
            '.agents/rules/bem-sekretaris-rules.md',
        ):
            text = (REPO_ROOT / rel).read_text(encoding='utf-8')
            self.assertIn('docs/agent/AI_RELAY.md', text, rel)
            self.assertIn('docs/agent/PORTAL_HANDOFF.md', text, rel)
            self.assertIn('docs/agent/PORTAL_SPEC_INDEX.md', text, rel)
            self.assertIn('CURRENT_TASK.md', text, rel)

    def test_existing_admin_task_cli_preserved(self) -> None:
        task_file = Path(self.tmp.name) / 'CURRENT_TASK.md'
        queue_file = Path(self.tmp.name) / 'OPEN_TASKS.md'
        queue_file.write_text('# Queue\n\n- [READY] Sample admin task\n', encoding='utf-8')
        env = dict(
            os.environ,
            AGENT_TASK_FILE=str(task_file),
            AGENT_TASK_QUEUE=str(queue_file),
        )
        res = subprocess.run(
            [sys.executable, str(REPO_ROOT / 'task'), 'next'],
            capture_output=True,
            text=True,
            encoding='utf-8',
            env=env,
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('Sample admin task', res.stdout)
        res_done = subprocess.run(
            [sys.executable, str(REPO_ROOT / 'task'), 'done'],
            capture_output=True,
            text=True,
            encoding='utf-8',
            env=env,
            check=False,
        )
        self.assertEqual(res_done.returncode, 0, res_done.stderr)
        self.assertIn('- [DONE] Sample admin task', queue_file.read_text(encoding='utf-8'))


class RelayFilesystemIntegrationTests(_BaseRelayTestCase):
    """Real OS filesystem symlink & Windows NTFS junction integration tests."""

    def test_real_windows_ntfs_junction_refused(self) -> None:
        if os.name != 'nt':
            self.skipTest('Windows NTFS junction test runs only on Windows')
        outside = Path(self.tmp.name) / 'outside_junction_target'
        outside.mkdir()
        link = self.admin / '.agent'
        res = subprocess.run(
            ['cmd', '/c', 'mklink', '/J', str(link), str(outside)],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            self.skipTest(f'Unable to create NTFS junction in this environment: {res.stderr.strip()}')
        try:
            code, _, err = self.checkpoint()
            self.assertEqual(code, 2)
            self.assertIn('symlink/junction/reparse', err)
            self.assertEqual(list(outside.iterdir()), [])
        finally:
            subprocess.run(['cmd', '/c', 'rmdir', str(link)], capture_output=True, check=False)

    def test_real_os_symlink_file_refused(self) -> None:
        p = self.admin / relay.DRAFT
        p.parent.mkdir()
        target = Path(self.tmp.name) / 'target_file'
        target.write_text('unchanged', encoding='utf-8')
        try:
            p.symlink_to(target)
        except OSError as exc:
            if getattr(exc, 'winerror', None) == 1314:
                self.skipTest(
                    'Windows account lacks SeCreateSymbolicLinkPrivilege (WinError 1314); '
                    'symlink refusal is deterministically verified in RelayUnitTests'
                )
            raise
        code, _, err = self.checkpoint()
        self.assertEqual(code, 2)
        self.assertIn('symlink/junction/reparse', err)
        self.assertEqual(target.read_text(encoding='utf-8'), 'unchanged')

    def test_real_os_symlink_parent_dir_refused(self) -> None:
        outside = Path(self.tmp.name) / 'outside_symlink_dir'
        outside.mkdir()
        link = self.admin / '.agent'
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, 'winerror', None) == 1314:
                self.skipTest(
                    'Windows account lacks SeCreateSymbolicLinkPrivilege (WinError 1314); '
                    'parent symlink refusal is deterministically verified in RelayUnitTests'
                )
            raise
        code, _, err = self.checkpoint()
        self.assertEqual(code, 2)
        self.assertIn('symlink/junction/reparse', err)
        self.assertEqual(list(outside.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
