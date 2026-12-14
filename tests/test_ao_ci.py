"""Offline behavior at the native result, publication and cleanup boundaries."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import ao_ci as ao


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
        output = self.private/'output'
        code = ao.finish(self.report,self.identity,status,capture,cleanup,self.private,self.pub,output)
        if (self.pub/'report.json').exists():
            self.assertEqual(output.read_text(), 'checked=true\n')
        else:
            self.assertFalse(output.exists())
        return code

    def test_only_negative_push_selects_assertion(self):
        negative = 'refs/heads/ao-native-v1-negative'
        for event, ref, expected in [('push',negative,'post-import-assertion'),('pull_request',negative,'positive'),('push','refs/heads/main','positive'),('push',negative+'-extra','positive')]:
            identity = ao.identity(self.env|dict(GITHUB_EVENT_NAME=event,GITHUB_REF=ref))
            self.assertEqual((identity['event'], identity['scenario']), (event, expected))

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
        self.report.update(passed=['import-restart-read', 'down-retain-up-read', 'loopback-health', 'isolated-database'],stage='complete',state={s:'exited:0' if s.endswith('-migrate') else 'running:0' for s in ao.SERVICES},logs={s:self.events for s in ao.SERVICES})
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

    def test_meaningless_or_private_events_withheld(self):
        for event in ['other', 'private-host']:
            self.events[0][1] = event
            self.assertEqual(self.finish(), 47)
            self.assertFalse(self.pub.exists())

    def test_failed_service_cannot_prove_import(self):
        self.report['state']['postgres'] = 'exited:19'
        self.assertEqual(self.finish(), 47)
        self.assertFalse(self.pub.exists())

    def test_stale_publication_is_not_reused(self):
        self.pub.mkdir()
        self.identity['scenario'] = 'positive'
        self.report.update(identity=self.identity, exit=0, assertion=None, stage='complete', passed=ao.SCENARIOS)
        self.assertNotEqual(self.finish(0), 0)
        self.assertFalse((self.pub/'report.json').exists())

    def test_failure_retains_observed_service_exit(self):
        self.identity['scenario'] = 'positive'
        self.report.update(identity=self.identity, exit=19, assertion=None, stage='startup')
        self.report['state']['postgres'] = 'exited:19'
        self.assertEqual(self.finish(19), 19)
        self.assertEqual(json.loads((self.pub/'report.json').read_text())['state']['postgres'], 'exited:19')
