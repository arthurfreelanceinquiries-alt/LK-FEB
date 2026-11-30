import contextlib
import importlib.util
import io
from pathlib import Path
import subprocess
import tempfile
import unittest

FILE=Path(__file__).resolve().parents[1]/'execution'/'relay.py'
spec=importlib.util.spec_from_file_location('relay',FILE); relay=importlib.util.module_from_spec(spec);spec.loader.exec_module(relay)

def git(p,*args):
    return subprocess.run(['git','-C',str(p),*args],check=True,capture_output=True,text=True).stdout.strip()

class RelayTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        p=Path(self.tmp.name);self.admin=p/'admin';self.app=p/'app'
        for repo in (self.admin,self.app):
            repo.mkdir();git(repo,'init','-q');git(repo,'config','user.email','test@example.invalid');git(repo,'config','user.name','Synthetic Test')
            (repo/'README.md').write_text('test');git(repo,'add','.');git(repo,'commit','-qm','initial')
        (self.admin/'docs/agent').mkdir(parents=True)
        (self.admin/relay.SHARED).write_text('Task: G0-01\nStatus: BLOCKED\n')
        (self.admin/'.gitignore').write_text(relay.DRAFT+'\n')
        git(self.admin,'add','.');git(self.admin,'commit','-qm','relay fixture')
    def run_cmd(self,*args):
        with contextlib.redirect_stdout(io.StringIO()) as out,contextlib.redirect_stderr(io.StringIO()):
            relay.main(list(args),root=self.admin)
        return out.getvalue()
    def checkpoint(self,*args):
        return self.run_cmd('checkpoint','--app',str(self.app),'--agent','Test','--task','G0-01','--status','paused','--next','Check evidence',*args)
    def test_resume(self):
        output=self.run_cmd('resume','--app',str(self.app));self.assertIn('G0-01',output);self.assertIn(git(self.app,'rev-parse','HEAD'),output)
    def test_checkpoint_and_dirty_files(self):
        (self.app/'README.md').write_text('dirty'); self.checkpoint('--test','NOT RUN: synthetic checkpoint')
        text=(self.admin/relay.DRAFT).read_text();self.assertIn('README.md',text);self.assertIn('NOT RUN',text);self.assertEqual(git(self.admin,'status','--porcelain'),'')
    def test_no_app_changes_or_commit(self):
        sha=git(self.app,'rev-parse','HEAD'); self.checkpoint();self.assertEqual(git(self.app,'rev-parse','HEAD'),sha);self.assertEqual(git(self.app,'status','--porcelain'),'')
    def test_blocked_requires_reason(self):
        with self.assertRaises(SystemExit):self.run_cmd('checkpoint','--app',str(self.app),'--agent','Test','--task','G0','--status','blocked','--next','x')
        self.assertFalse((self.admin/relay.DRAFT).exists())
    def test_done_requires_evidence(self):
        with self.assertRaises(SystemExit):self.run_cmd('checkpoint','--app',str(self.app),'--agent','Test','--task','G0','--status','done','--next','x')
    def test_same_repo_refused(self):
        with self.assertRaises(SystemExit):self.run_cmd('resume','--app',str(self.admin))
    def test_ignore_required(self):
        (self.admin/'.gitignore').write_text('')
        with self.assertRaises(SystemExit):self.checkpoint()
    def test_tracked_draft_refused(self):
        p=self.admin/relay.DRAFT;p.parent.mkdir();p.write_text('tracked');git(self.admin,'add','-f',relay.DRAFT)
        with self.assertRaises(SystemExit):self.checkpoint()
        self.assertEqual(p.read_text(),'tracked')
    def test_symlink_refused(self):
        p=self.admin/relay.DRAFT;p.parent.mkdir();target=Path(self.tmp.name)/'target';target.write_text('unchanged');p.symlink_to(target)
        with self.assertRaises(SystemExit):self.checkpoint()
        self.assertEqual(target.read_text(),'unchanged')
    def test_missing_shared_checkpoint(self):
        (self.admin/relay.SHARED).unlink()
        with self.assertRaises(SystemExit):self.checkpoint()

if __name__=='__main__': unittest.main()
