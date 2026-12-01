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
            relay.DRAFT + '\n' + relay.HISTORY_DIR + '/\n',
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
    """Deterministic unit & regression tests (zero OS-privilege skips)."""

    def test_resume_clean_and_strict_passes(self) -> None:
        code, out, err = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 0, err)
        self.assertIn('G0-01', out)
        self.assertIn(self.app_head, out)
        self.assertIn('\n## Current app\n', out)
        self.assertNotIn(' ## Current app', out)
        self.assertIn('Recent commits:', out)
        self.assertIn('## Drift & Staleness Check', out)

    def test_resume_displays_existing_local_draft(self) -> None:
        code, _, err = self.checkpoint('--completed', 'Step one')
        self.assertEqual(code, 0, err)
        code, out, err = self.run_cmd('resume', '--app', str(self.app))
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
            self.assertEqual(kw.get('encoding'), 'utf-8')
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
        code, _, err = self.checkpoint('--test', 'unit 10/10 PASS', status='done')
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
        code, out, err = self.run_cmd('resume', '--app', str(self.app))
        self.assertEqual(code, 0, err)
        self.assertIn('Branch: DETACHED', out)

    def test_ignore_and_tracked_protection(self) -> None:
        (self.admin / '.gitignore').write_text('', encoding='utf-8')
        code, _, _ = self.checkpoint()
        self.assertEqual(code, 2)

        (self.admin / '.gitignore').write_text(relay.DRAFT + '\n', encoding='utf-8')
        code, _, err = self.checkpoint()
        self.assertEqual(code, 0, err)
        # Second checkpoint needs history dir ignored too
        code, _, err = self.checkpoint()
        self.assertEqual(code, 2)
        self.assertIn('not ignored', err)

        # Restore gitignore and verify tracked draft refused
        (self.admin / '.gitignore').write_text(
            relay.DRAFT + '\n' + relay.HISTORY_DIR + '/\n', encoding='utf-8'
        )
        p = self.admin / relay.DRAFT
        p.write_text('tracked', encoding='utf-8')
        git(self.admin, 'add', '-f', relay.DRAFT)
        code, _, _ = self.checkpoint()
        self.assertEqual(code, 2)
        self.assertEqual(p.read_text(encoding='utf-8'), 'tracked')

    def test_missing_shared_checkpoint(self) -> None:
        (self.admin / relay.SHARED).unlink()
        code, _, _ = self.checkpoint()
        self.assertEqual(code, 2)

    def test_mocked_symlink_junction_reparse_and_traversal_refused(self) -> None:
        # 1. Mocked draft symlink
        with mock.patch.object(Path, 'is_symlink', autospec=True) as m_sym:
            m_sym.side_effect = lambda self_p: self_p.name == 'PORTAL_HANDOFF.draft.md'
            code, _, err = self.checkpoint()
            self.assertEqual(code, 2)
            self.assertIn('symlink/junction/reparse', err)
            self.assertFalse((self.admin / relay.DRAFT).exists())

        # 2. Mocked .agent parent symlink
        with mock.patch.object(Path, 'is_symlink', autospec=True) as m_sym:
            m_sym.side_effect = lambda self_p: self_p.name == '.agent'
            code, _, err = self.checkpoint()
            self.assertEqual(code, 2)
            self.assertIn('symlink/junction/reparse', err)

        # 3. Mocked NTFS junction (os.path.isjunction)
        with mock.patch.object(os.path, 'isjunction', create=True, side_effect=lambda p: Path(p).name == '.agent'):
            code, _, err = self.checkpoint()
            self.assertEqual(code, 2)
            self.assertIn('symlink/junction/reparse', err)

        # 4. Mocked Windows FILE_ATTRIBUTE_REPARSE_POINT via os.lstat
        fake_stat = mock.MagicMock()
        fake_stat.st_file_attributes = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x0400)
        real_lstat = os.lstat

        def fake_lstat(path):
            if Path(path).name == '.agent':
                return fake_stat
            return real_lstat(path)

        (self.admin / '.agent').mkdir(exist_ok=True)
        with mock.patch.object(relay.os, 'name', 'nt'), mock.patch.object(relay.os, 'lstat', side_effect=fake_lstat):
            code, _, err = self.checkpoint()
            self.assertEqual(code, 2)
            self.assertIn('symlink/junction/reparse', err)

        # 5. Path traversal & Windows drive-relative path refusal in assert_contained_safe_path
        with self.assertRaises(ValueError):
            relay.assert_contained_safe_path(self.admin, '../escape.md')
        with self.assertRaises(ValueError):
            relay.assert_contained_safe_path(self.admin, str(Path(self.tmp.name) / 'abs.md'))
        with self.assertRaises(ValueError):
            relay.assert_contained_safe_path(self.admin, 'C:drive_relative.md')

    def test_stale_checkpoint_detection_app_head_draft_and_shared_edit(self) -> None:
        code, _, err = self.checkpoint()
        self.assertEqual(code, 0, err)

        # Uncommitted dirty edit in app after draft -> detected as working-tree drift
        (self.app / 'README.md').write_text('uncommitted\n', encoding='utf-8')
        code, out, _ = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 3)
        self.assertIn('application working-tree status changed', out)

        # Advance app HEAD -> both shared checkpoint AND local draft become stale
        (self.app / 'README.md').write_text('v2\n', encoding='utf-8')
        git(self.app, 'add', 'README.md')
        git(self.app, 'commit', '-qm', 'advance app')
        code, out, _ = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 3)
        self.assertIn('differs from shared checkpoint app ref', out)
        self.assertIn('Local draft is STALE: recorded app HEAD', out)

        # Detached HEAD also flagged by --strict
        git(self.app, 'checkout', '--detach', '-q', git(self.app, 'rev-parse', 'HEAD'))
        code, out, _ = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 3)
        self.assertIn('Application repository is on DETACHED HEAD', out)

        # Modify docs/agent/PORTAL_HANDOFF.md uncommitted -> detected as dirty & stale
        shared_p = self.admin / relay.SHARED
        shared_p.write_text(shared_p.read_text(encoding='utf-8') + '\nExtra note.\n', encoding='utf-8')
        code, out, _ = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 3)
        self.assertIn('uncommitted local changes', out)
        self.assertIn('docs/agent/PORTAL_HANDOFF.md content changed', out)

    def test_stale_detection_diverged_admin_ancestor(self) -> None:
        # Create an orphan/diverged commit whose SHA is placed in shared checkpoint, simulating diverged admin branch
        git(self.admin, 'checkout', '--orphan', 'diverged-side')
        (self.admin / 'side.txt').write_text('side\n', encoding='utf-8')
        git(self.admin, 'add', 'side.txt')
        git(self.admin, 'commit', '-qm', 'diverged root')
        diverged_sha = git(self.admin, 'rev-parse', 'HEAD')
        git(self.admin, 'checkout', '-q', 'main')

        shared_p = self.admin / relay.SHARED
        shared_p.write_text(
            shared_p.read_text(encoding='utf-8').replace(self.admin_initial, diverged_sha),
            encoding='utf-8',
        )
        git(self.admin, 'add', relay.SHARED)
        git(self.admin, 'commit', '-qm', 'point shared ref to diverged commit')

        code, out, _ = self.run_cmd('resume', '--app', str(self.app), '--strict')
        self.assertEqual(code, 3)
        self.assertIn('does not descend from shared checkpoint admin main ref', out)

    def test_stale_detection_behind_local_tracking_ref(self) -> None:
        bare = Path(self.tmp.name) / 'app_origin.git'
        git(self.app, 'clone', '--bare', '-q', str(self.app), str(bare))
        git(self.app, 'remote', 'add', 'origin', str(bare))
        git(self.app, 'fetch', '-q', 'origin')
        git(self.app, 'branch', '--set-upstream-to=origin/main', 'main')

        # Advance bare origin via a second clone, then fetch locally (without pulling)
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

    def test_prevent_silent_overwrite_revision_and_backup_history(self) -> None:
        code, out1, err1 = self.checkpoint('--completed', 'First slice')
        self.assertEqual(code, 0, err1)
        self.assertIn('rev 1', out1)
        rev1_text = (self.admin / relay.DRAFT).read_text(encoding='utf-8')

        # Expected revision mismatch refuses overwrite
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
        # Admin repo stays completely clean (both draft and history are gitignored)
        self.assertEqual(git(self.admin, 'status', '--porcelain'), '')

    def test_legacy_v1_draft_preserved_without_silent_loss(self) -> None:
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

        code, out, err = self.checkpoint('--completed', 'Upgraded to v1.1', agent='AgentA')
        self.assertEqual(code, 0, err)
        self.assertIn('rev 1', out)
        backups = list((self.admin / relay.HISTORY_DIR).glob('PORTAL_HANDOFF.draft.rev0.*.md'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding='utf-8'), legacy_content)

    def test_conflicting_agent_ownership_detection(self) -> None:
        code, _, err = self.checkpoint('--completed', 'Owned by AgentA', agent='AgentA')
        self.assertEqual(code, 0, err)
        rev1_text = (self.admin / relay.DRAFT).read_text(encoding='utf-8')

        # Different agent refused without --confirm-handover
        code, _, err = self.checkpoint('--completed', 'Hijack attempt', agent='AgentB')
        self.assertEqual(code, 2)
        self.assertIn('Conflicting local draft owner', err)
        self.assertIn('do not provide distributed locking across computers', err)
        self.assertEqual((self.admin / relay.DRAFT).read_text(encoding='utf-8'), rev1_text)

        # With explicit --confirm-handover, AgentB takes over and AgentA's draft is archived
        code, out, err = self.checkpoint(
            '--confirm-handover', '--completed', 'Approved handover', agent='AgentB'
        )
        self.assertEqual(code, 0, err)
        self.assertIn('rev 2', out)
        draft_now = (self.admin / relay.DRAFT).read_text(encoding='utf-8')
        self.assertIn('Agent: AgentB', draft_now)
        self.assertIn('does not provide distributed locking across computers', draft_now)
        backups = list((self.admin / relay.HISTORY_DIR).glob('PORTAL_HANDOFF.draft.rev1.*.md'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding='utf-8'), rev1_text)

    def test_lint_shared_clean_on_real_repo_docs(self) -> None:
        for rel in ('docs/agent/PORTAL_HANDOFF.md', 'docs/agent/PORTAL_SPEC_INDEX.md'):
            code, out, err = self.run_cmd('lint-shared', '--file', rel, root=REPO_ROOT)
            self.assertEqual(code, 0, f'{rel} failed lint:\n{out}\n{err}')
            self.assertIn('does NOT replace human privacy review', out)
            self.assertIn('PASS: 0 heuristic findings', out)

    def test_lint_shared_detects_sensitive_data_without_echoing_secrets(self) -> None:
        # Build synthetic secret-like fixtures dynamically so no literal token/key pattern sits in source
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
        # Never echo actual secrets verbatim in lint output
        self.assertNotIn(secret_tok, out)
        self.assertNotIn(fake_jwt, out)
        self.assertNotIn('SynthPass99', out)

        # Path escape & drive-relative path refused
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
            # Remove junction safely without deleting target contents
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
