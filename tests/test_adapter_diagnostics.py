"""Exercise the CI step boundary with disposable services and runner env files."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PROJECT = 'ci-auto-ontology-fixture'
SECRET = 'fixture-literal-987654'


class AdapterDiagnostics(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.flow = self.root / '.devflow'
        self.flow.mkdir()
        for name in ('up.sh', 'verify.sh', 'capture.sh', 'config.env', 'redact.py', 'acceptance.py'):
            shutil.copy(ROOT / '.devflow' / name, self.flow)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.source = self.root / 'fixture.env'
        self.source.write_text(f'AUTH_SECRET={SECRET}\nPOSTGRES_PASSWORD={SECRET}\n'
                               f'AUTO_ONTOLOGY_ADMIN_PASSWORD={SECRET}\nDEVFLOW_PORT=18222\n')
        self.source.chmod(0o600)
        self.out = self.flow / 'diagnostics/ci'
        self.env = dict(PATH=f'{self.bin}:{os.defpath}', HOME=str(self.root),
                        GITHUB_ACTIONS='true', GITHUB_RUN_ID='111', GITHUB_RUN_ATTEMPT='1',
                        GITHUB_ENV=str(self.root / 'runner.env'), DEVFLOW_KIND='pr',
                        DEVFLOW_HEAD_SHA='abc123', AO_PROJECT=PROJECT, AO_ENV_FILE=str(self.source))
        self.command('git', 'echo abc123')
        self.command('curl', '''case "$*" in
          *'%{http_code}'*'/dev/null'*) printf 200;;
          *' -o /dev/null '*) printf 200;;
          *health-body*) while [ "$1" != -o ]; do shift; done; printf 'body fixture-literal-987654' > "$2"; printf 200;;
          *) echo 'unhealthy fixture-literal-987654' >&2; exit 22;; esac''')
        self.command('docker', '''case "$*" in
          compose*' up '*) touch "$HOME/live";;
          compose*' down '*) rm "$HOME/live";;
          compose*' port '*) echo 127.0.0.1:18222;;
          compose*' ps '*) echo 123abc;;
          'inspect --type'*|'image inspect'*'{{.Id}}') echo image;;
          'image inspect'*) echo abc123;;
          'rm -fv '*) touch "$HOME/removed-control";;
          ps*) case "$*" in *"project=ci-auto-ontology-fixture"*) ;; *) exit 0;; esac
               test -f "$HOME/live" || exit 0
               case "$2" in -aq) echo 123abc; test ! -f "$HOME/ids-fail";;
                 *) echo 'ps fixture-literal-987654'; echo 'warning fixture-literal-987654' >&2; test ! -f "$HOME/ps-fail";; esac;;
          inspect*) case "$*" in *'.State'*) echo '{"ExitCode":19,"Error":"fixture-literal-987654"}'; test ! -f "$HOME/state-fail";; *) echo frontend;; esac;;
          logs*) echo 'service unavailable fixture-literal-987654'; test ! -f "$HOME/logs-fail";;
          *) exit 91;; esac''')
        self.command('python3', f'''if [ "$1 $2" = '.devflow/acceptance.py gate' ]; then exit "${{GATE_STATUS:-47}}"; fi
if [ "$1" = .devflow/redact.py ] && [ -f "$HOME/require-snapshot" ]; then
    test "$2" != "$AO_ENV_FILE" && cmp -s "$2" "$AO_ENV_FILE" || exit 12
    test "$(stat -c %a "$(dirname "$2")")" = 700 || exit 12
fi
if [ "$1" = .devflow/redact.py ] && [ -f "$HOME/mask-fails" ]; then
    if [ -d .devflow/diagnostics/ci ]; then touch "$HOME/published-early"; fi
    echo 'partial fixture-literal-987654' >&2; exit 12
fi
exec "{sys.executable}" "$@"''')

    def command(self, name, body):
        path = self.bin / name
        path.write_text('#!/bin/sh\n' + body + '\n')
        path.chmod(0o700)

    def step(self, name, *args):
        for command in ('docker', 'curl', 'git', 'python3'):
            self.assertEqual(shutil.which(command, path=self.env['PATH']), str(self.bin / command),
                             'process doubles require an executable TMPDIR')
        runner = Path(self.env['GITHUB_ENV'])
        runner.write_text('')
        result = subprocess.run(['bash', f'.devflow/{name}.sh', *args], cwd=self.root,
                                env=self.env, capture_output=True, text=True, timeout=10)
        self.env.update(line.split('=', 1) for line in runner.read_text().splitlines())
        return result

    def verify(self, status):
        self.env['GATE_STATUS'] = str(status)
        up = self.step('up')
        self.assertEqual(up.returncode, 0, up.stderr)
        result = self.step('verify')
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        self.assertFalse((self.root / 'live').exists())
        self.assertFalse(self.source.exists())
        self.assertTrue((self.root / 'removed-control').exists())
        return result

    def snapshot(self):
        return {p.relative_to(self.out).as_posix(): p.read_text()
                for p in self.out.rglob('*') if p.is_file()}

    def fallback(self):
        return self.step('capture', 'ci-auto-ontology', 'ci')

    def test_failure_survives_workflow_recapture(self):
        self.verify(47)
        first = self.snapshot()
        self.assertIn('manifest.json', first, 'post-start failure had no pre-cleanup manifest')
        manifest = json.loads(first['manifest.json'])
        self.assertEqual((manifest['project'], manifest['containers'], manifest['verify_exit']),
                         (PROJECT, 1, 47))
        self.assertEqual(json.loads(first['state.jsonl'])['ExitCode'], 19)
        for name in ('ps.jsonl', 'state.jsonl', 'logs/frontend-123abc.log', 'health-body.txt', 'errors.txt'):
            self.assertIn('<REDACTED>', first[name])
        self.assertNotIn(SECRET, ''.join(first.values()))
        self.assertEqual(self.fallback().returncode, 0)
        self.assertEqual(self.snapshot(), first)

    def test_mask_failure_withholds_all_capture_output(self):
        (self.root / 'mask-fails').touch()
        result = self.verify(47)
        self.assertNotIn(SECRET, result.stdout + result.stderr)
        self.assertFalse((self.root / 'published-early').exists())
        self.fallback()
        self.assertFalse(self.snapshot())

    def test_private_mask_input_for_health_and_capture(self):
        (self.root / 'require-snapshot').touch()
        self.verify(47)
        health = self.flow / 'evidence/logs/health.txt'
        self.assertTrue(health.is_file(), 'no health evidence from a private mask input')
        self.assertIn('<REDACTED>', health.read_text())
        files = self.snapshot()
        self.assertIn('<REDACTED>', files['ps.jsonl'])
        for content in files.values():
            self.assertNotIn('POSTGRES_PASSWORD=', content)
            self.assertNotIn(SECRET, content)

    def test_non_ci_partial_collection(self):
        (self.root / 'deploy').mkdir()
        shutil.copy(self.source, self.root / 'deploy/.env')
        (self.root / 'live').touch()
        log = 'logs/frontend-123abc.log'
        for label, failure, omitted in [
            ('repro', 'logs-fail', {log}),
            ('deploy-failed', 'state-fail', {'state.jsonl'}),
            ('deploy-failed', 'ps-fail', {'ps.jsonl'}),
            ('repro', 'ids-fail', {'state.jsonl', log}),
        ]:
            with self.subTest(label=label, failure=failure):
                self.out = self.flow / 'diagnostics' / label
                marker = self.root / failure
                marker.touch()
                result = self.step('capture', PROJECT, label)
                marker.unlink()
                self.assertEqual(result.returncode, 0)
                files = self.snapshot()
                self.assertIn('manifest.json', files)
                manifest = json.loads(files['manifest.json'])
                self.assertEqual(manifest['label'], label)
                self.assertEqual(manifest['containers'], None if failure == 'ids-fail' else 1)
                self.assertTrue(omitted.isdisjoint(files))
                for name in {'ps.jsonl', 'state.jsonl', log, 'health-body.txt'} - omitted:
                    self.assertIn('<REDACTED>', files[name])
                self.assertNotIn(SECRET, ''.join(files.values()) + result.stdout + result.stderr)

        (self.root / 'mask-fails').touch()
        result = self.step('capture', PROJECT, label)
        self.assertEqual(result.returncode, 0)
        self.assertNotIn(SECRET, result.stdout + result.stderr)
        self.assertFalse(self.out.exists())

    def test_non_ci_partial_capture_requires_mask_input(self):
        (self.root / 'live').touch()
        (self.root / 'logs-fail').touch()
        source = self.root / 'deploy/.env'
        source.parent.mkdir()
        self.out = self.flow / 'diagnostics/repro'
        for case in ('missing', 'empty'):
            with self.subTest(source=case):
                if case == 'empty':
                    source.touch()
                result = self.step('capture', PROJECT, 'repro')
                self.assertEqual(result.returncode, 0)
                self.assertNotIn(SECRET, result.stdout + result.stderr)
                self.assertFalse(self.out.exists())

    def test_partial_logs_are_not_published(self):
        (self.root / 'logs-fail').touch()
        self.verify(47)
        self.assertFalse(self.snapshot())

    def test_missing_ci_source_withholds_output(self):
        self.source.unlink()
        (self.root / 'live').touch()
        self.env['DEVFLOW_BASE_URL'] = 'http://127.0.0.1:18222'
        self.step('capture', PROJECT, 'ci')
        self.assertFalse(self.snapshot())

    def test_next_attempt_and_other_project_cannot_reuse_capture(self):
        for key, value in [('GITHUB_RUN_ATTEMPT', '2'), ('AO_PROJECT', PROJECT + '-other')]:
            with self.subTest(key=key):
                self.verify(47)
                original = self.env[key]
                self.env[key] = value
                self.fallback()
                self.assertFalse(self.snapshot())
                self.env[key] = original

    def test_success_clears_stale_capture(self):
        self.out.mkdir(parents=True)
        (self.out / 'old.log').write_text('old')
        self.verify(0)
        self.assertFalse(self.snapshot())
