import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import ao_verify as verify


class Acceptance(unittest.TestCase):
    def test_live_identity_and_contents_must_survive_both_cycles(self):
        for change in (None, 'description', 'live_id', 'fresh_context', 'database'):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as tmp:
                events = []
                def browser(mode):
                    events.append(mode)
                    result = dict(identifier='AO-P1-SYNTH-001', description='Synthetic persistence sample, no personal or production data.', live_id='id1', fresh_context=True)
                    if events.count('read') == 2 and change:
                        result[change] = 'changed'
                    return result
                def sql(query):
                    if 'current_database' in query:
                        return 'ao_local'
                    if 'import' not in events:
                        return ''
                    key = 'id2' if change == 'database' and events.count('up') == 2 else 'id1'
                    return key + '|AO-P1-SYNTH-001|AO-P1-SYNTH-001|Synthetic persistence sample, no personal or production data.'
                with patch.object(verify, 'Stack', autospec=True) as stack:
                    app = stack.return_value
                    app.lifecycle.side_effect = events.append
                    app.sql.side_effect = sql
                    if change:
                        with self.assertRaises(ValueError):
                            verify.exercise(app, browser)
                    else:
                        verify.exercise(app, browser)
                        self.assertEqual(events, ['up','given','import','restart','read','down','up','read'])

    def test_local_playwright_pair_skips_install_and_checks_version(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(verify.subprocess, 'run') as run:
            base = Path(tmp)
            app = type('App', (), dict(root=base, login={}, port=19344))
            (base/'scripts').mkdir()
            modules = base/'installed'
            for package in ('playwright', 'playwright-core'):
                (modules/package).mkdir(parents=True)
                (modules/package/'package.json').write_text('{"version":"1.58.2"}')
            browser = verify.prepare_browser(app, modules, base)
            run.assert_not_called()
            browser('given')
            self.assertEqual(run.call_args.kwargs['env']['PLAYWRIGHT_BROWSERS_PATH'], str(base))
            (base/'scripts/node_modules').unlink()
            (modules/'playwright/package.json').write_text('{"version":"1.57.0"}')
            with self.assertRaises(ValueError):
                verify.prepare_browser(app, modules, base)

    @patch.dict('os.environ', {'PATH': '/usr/bin'}, clear=True)
    def test_cleanup_only_removes_owned_volume_and_tag(self):
        app = verify.Stack(Path('/unused'), 'ao-test-'+'a'*32, 19234, 'a'*40, 'b'*64)
        for owned in (True, False):
            removed = []
            def docker(*cmd):
                if cmd[0] == 'volume' and cmd[1] == 'ls' and not removed:
                    return app.volume if owned else 'foreign'
                if cmd[:2] == ('image', 'ls') and cmd[-1] == app.image:
                    return 'image'
                if cmd[:2] == ('image', 'inspect'):
                    return app.digest if owned else 'foreign'
                if 'rm' in cmd:
                    removed.append(cmd[-1])
                return ''
            with patch.object(app, 'docker', side_effect=docker):
                if owned:
                    app.cleanup()
                    self.assertEqual(removed, [app.volume, app.image])
                else:
                    with self.assertRaises(ValueError):
                        app.cleanup()
                    self.assertFalse(removed)

    @patch.dict('os.environ', {'PATH': '/usr/bin'}, clear=True)
    def test_partial_start_cleanup_and_collision(self):
        for collision in (False, True):
            with (patch.object(verify, 'Stack', autospec=True) as stack,
                  patch.object(verify, 'prepare_browser'), patch.object(verify, 'materialize'),
                  patch.object(verify, 'archive', return_value=b'fixture'),
                  patch.object(verify, 'free_port', return_value=19344)):
                app = stack.return_value
                if collision:
                    app.preflight.side_effect = ValueError('hidden-sample')
                app.lifecycle.side_effect = RuntimeError('hidden-sample')
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    self.assertEqual(verify.main(['--revision', 'a'*40]), 1)
                self.assertNotIn('hidden-sample', out.getvalue())
                self.assertEqual(json.loads(out.getvalue())['cleanup'], not collision)
                self.assertEqual(app.cleanup.called, not collision)
                self.assertEqual(app.lifecycle.called, not collision)
