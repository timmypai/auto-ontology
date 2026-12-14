"""Offline behavior at the native result, publication and cleanup boundaries."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import ao_ci as ao
import a2_negative as a2


class Evidence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.private = Path(self.tmp.name)
        self.pub = self.private/'published'
        self.env = dict(AO_HEAD='1'*40,GITHUB_RUN_ID='15',GITHUB_RUN_ATTEMPT='1',GITHUB_EVENT_NAME='push',GITHUB_REF=ao.NEGATIVE)
        self.identity = ao.identity(self.env)
        self.events=[['2026-12-14T00:00:00.123456789Z','connection refused']]
        states = {s: 'exited:0' if s.endswith('-migrate') else 'running:0' for s in ao.SERVICES}
        self.report = dict(imported_term=ao.TERM,identity=self.identity.copy(), assertion='AO_EXPECT_EMPTY_AFTER_IMPORT',stage='post-import-assertion',service='postgres',passed=[],exit=47,state=states,logs={s:self.events for s in states})

    def test_partial_live_state_cannot_prove_injected_failure(self):
        del self.report['state']['auto-ontology-frontend']
        del self.report['logs']['auto-ontology-frontend']
        self.assertEqual(self.finish(), 47)
        self.assertFalse(self.pub.exists())

    def test_unchecked_fields_stay_private(self):
        self.report['raw'] = 'synthetic private diagnostic'
        self.assertEqual(self.finish(), 47)
        self.assertFalse(self.pub.exists())

    def finish(self, status=47, capture=lambda:None, cleanup=lambda:None):
        return ao.finish(self.report,self.identity,status,capture,cleanup,self.private,self.pub)

    def test_only_negative_push_selects_assertion(self):
        for event, ref, expected in [('push',ao.NEGATIVE,'post-import-assertion'),('pull_request',ao.NEGATIVE,'positive'),('push','refs/heads/main','positive')]:
            self.assertEqual(ao.identity(self.env|dict(GITHUB_EVENT_NAME=event,GITHUB_REF=ref))['scenario'],expected)

    def test_evidence_retains_live_observation_and_red_exit(self):
        live=self.private/'service'; live.touch()
        def capture(): self.assertTrue(live.exists()); self.assertFalse(self.pub.exists())
        self.assertEqual(self.finish(capture=capture,cleanup=live.unlink),47)
        self.assertFalse(live.exists()); self.assertEqual(json.loads((self.pub/'report.json').read_text()), self.report)

    def test_wrong_identity_and_original_exit_withheld(self):
        for key in self.identity:
            with self.subTest(key=key):
                self.report['identity']=self.identity|{key:'other'}
                self.assertEqual(self.finish(),47); self.assertFalse(self.pub.exists())
        self.report['identity']=self.identity; self.report['exit']=0
        self.assertEqual(self.finish(),47); self.assertFalse(self.pub.exists())

    def test_setup_failure_cannot_prove_post_import_assertion(self):
        self.report.update(exit=1,assertion=None)
        self.assertEqual(self.finish(1),1); self.assertFalse(self.pub.exists())

    def test_incomplete_positive_proof_is_red(self):
        self.identity['scenario']='positive'; self.report.update(identity=self.identity,exit=0,assertion=None)
        self.assertNotEqual(self.finish(0),0); self.assertFalse(self.pub.exists())
        self.report.update(passed=ao.SCENARIOS,stage='complete',state={s:'exited:0' if s.endswith('-migrate') else 'running:0' for s in ao.SERVICES},logs={s:self.events for s in ao.SERVICES})
        self.assertEqual(self.finish(0),0); self.assertTrue(self.pub.is_dir())

    def test_mask_failure_still_cleans_up_and_withholds(self):
        live=self.private/'service'; live.touch()
        self.assertEqual(self.finish(capture=lambda:ao.sanitized_logs('private',[]),cleanup=live.unlink),47)
        self.assertFalse(live.exists()); self.assertFalse(self.pub.exists())

    def test_cleanup_error_withholds_evidence(self):
        def fail(): raise OSError('synthetic cleanup failure')
        self.assertEqual(self.finish(cleanup=fail),47); self.assertFalse(self.pub.exists())

    def test_logs_contain_no_free_text(self):
        token='X'*48
        stamp=self.events[0][0]
        self.assertEqual(ao.sanitized_logs(stamp+' connection refused '+token+'\n'+stamp+' Authorization: Bearer synthetic',[token,'a'*32,'b'*32]),self.events+[[stamp,'other']])
        with self.assertRaises(ValueError): ao.sanitized_logs('untimestamped raw text',[token,'a'*32,'b'*32])
        with self.assertRaises(ValueError): ao.sanitized_logs('',[token]*3)

    def test_a2_proof_rejects_replaced_or_private_diagnostics(self):
        root=self.private; (root/'logs').mkdir(); (root/'.attempt').write_text('receipt')
        masks=['a'*48,'b'*48,'c'*64]; project='ci-auto-ontology-test'
        rows=[dict(service=s,state=dict(Status='running',ExitCode=0)) for s in sorted(ao.SERVICES)]
        (root/'state.jsonl').write_text('\n'.join(map(json.dumps,rows)))
        (root/'manifest.json').write_text(json.dumps(dict(git_sha=self.identity['head'],project=project,verify_exit=1,containers=len(rows),captured_at='2026-12-14T00:00:00Z')))
        for row in rows:
            (root/'logs'/(row['service']+'-123456789abc.log')).write_text(self.events[0][0]+' connection refused at private-host\n')
        def check(stamp): return a2.proof(root,stamp,self.identity,project,1,masks)
        stamp=a2.snapshot(root); result=check(stamp)
        self.assertEqual(result['logs']['postgres'],self.events); self.assertNotIn('private-host',json.dumps(result))
        (root/'health-body.txt').write_text(masks[1]); self.assertRaises(ValueError,check,stamp)
        self.assertRaises(ValueError,check,a2.snapshot(root))

    def test_discovery_rejects_missing_empty_failed_and_skipped(self):
        # Isolate discovery from this process's already imported test modules.
        cmd=[sys.executable,'-B','-c',f'import sys;sys.path.insert(0,{str(SCRIPTS)!r});import offline;from pathlib import Path;sys.exit(offline.check(Path.cwd()))']
        def code(): return subprocess.run(cmd,cwd=self.private,capture_output=True).returncode
        self.assertNotEqual(code(),0)
        for module,n in [('test_install_contract',9),('test_adapter_diagnostics',9),('test_ao_ci',1)]:
            (self.private/(module+'.py')).write_text('import unittest\nclass Cases(unittest.TestCase):\n'+''.join(f' def test_{i}(self): pass\n' for i in range(n)))
        self.assertEqual(code(),0)
        extra=self.private/'test_extra.py'; extra.write_text(''); self.assertNotEqual(code(),0)
        for body in ["self.skipTest('fixture')",'self.fail()']:
            extra.write_text('import unittest\nclass More(unittest.TestCase):\n def test_case(self): '+body+'\n'); self.assertNotEqual(code(),0)
