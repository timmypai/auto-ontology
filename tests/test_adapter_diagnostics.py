"""Exercise local commands with synthetic process and HTTP boundaries."""
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import ao


class Local(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root/'deploy').mkdir()
        self.path = self.root/'deploy/.env'
        self.commands = []
        self.image = 'sha256:frontend'
        self.revision = 'a'*40
        self.host = '127.0.0.1'
        self.db_ports = {}
        self.failure = None
        self.volume = ''

    def process(self, args, *, env, **kwargs):
        self.commands.append(args)
        if 'ambient' in env.values():
            self.fail('ambient configuration leaked')
        if args[0] == 'git':
            return b'a'*40
        if args[1] == 'volume':
            return self.volume.encode()
        if args[1] == 'compose':
            self.assertEqual(args[2:8], ('--env-file', str(self.path), '-p', 'auto-ontology-local', '-f', 'deploy/compose.yml'))
            self.assertEqual(env['POSTGRES_DATABASE'], 'ao_local')
            self.assertEqual(env['AO_PORT'], '18101')
            if args[8] == 'ps':
                return args[-1].encode()
            return b''
        if args[1] == 'image':
            return b'sha256:frontend' if args[4] == '{{.Id}}' else self.revision.encode()
        if args[1] == 'inspect':
            if '.Mounts' in args[3]:
                return (self.volume or 'auto-ontology-local_postgres_data').encode()
            if args[3] == '{{.Image}}':
                return self.image.encode()
            ports = {'3000/tcp': [{'HostIp': self.host, 'HostPort': '18101'}]}
            return json.dumps(ports if args[-1] == 'auto-ontology-frontend' else self.db_ports).encode()
        self.assertEqual(args[1], 'logs')
        if args[-1] == 'auto-ontology-frontend' and self.failure == 'collect':
            raise subprocess.CalledProcessError(1, args, output=b'private-partial')
        if self.failure == 'malformed':
            return b'private-partial'
        return ('2026-12-14T01:02:03Z connection refused '+env['AUTH_SECRET']+' private-partial').encode()

    def invoke(self, action='up', status=200):
        out, err = StringIO(), StringIO()
        ambient = dict(POSTGRES_PASSWORD='ambient', NVIDIA_API_KEY='ambient', DATABASE_URL='ambient',
                       AO_PORT='ambient', COMPOSE_PROFILES='ambient', DOCKER_HOST='ambient')
        with patch.dict(os.environ, ambient), patch.object(ao, '__file__', str(self.root/'scripts/ao.py')), \
             patch.object(sys, 'argv', ['ao.py', action]), patch.object(ao.time, 'sleep'), \
             patch.object(ao.http.client, 'HTTPConnection') as http, \
             patch.object(subprocess, 'check_output', side_effect=self.process), \
             redirect_stdout(out), redirect_stderr(err):
            http.return_value.getresponse.return_value.status = status
            result = ao.main()
            if not result and action != 'down':
                http.assert_called_with('127.0.0.1', 18101, timeout=5)
                http.return_value.request.assert_called_with('GET', '/api/health')
        self.assertNotIn('private-partial', out.getvalue()+err.getvalue())
        if result:
            self.assertFalse(out.getvalue())
        return result, out.getvalue(), err.getvalue()

    def test_lifecycle_preserves_private_credentials_and_volume(self):
        self.assertEqual(self.invoke(), (0, 'Ready: http://127.0.0.1:18101\n', ''))
        original = self.path.read_bytes()
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(b'ambient', original)
        values = dict(line.split('=') for line in original.decode().splitlines())
        self.assertEqual(len({values[key] for key in ao.KEYS}), 3)
        self.assertTrue(all(len(values[key]) >= 48 for key in ao.KEYS))
        self.volume = 'auto-ontology-local_postgres_data'
        for action in ['status', 'restart', 'down', 'up']:
            self.assertEqual(self.invoke(action)[0], 0)
            self.assertEqual(self.path.read_bytes(), original)
        effects = [cmd[8:] for cmd in self.commands if cmd[1]=='compose' and cmd[8]!='ps']
        self.assertEqual(effects, [('up','-d','--build'), ('restart','--no-deps','postgres','auto-ontology','ingestion-service','auto-ontology-frontend'), ('down',), ('up','-d','--build')])
        self.volume = 'unrelated'
        self.assertEqual(self.invoke('status')[0], 1)
        self.assertFalse(any('logs' in cmd for cmd in self.commands))

    def test_first_runs_have_distinct_secrets(self):
        self.assertEqual(self.invoke()[0], 0)
        first = self.path.read_bytes()
        self.path.rename(self.path.with_suffix('.saved'))
        self.assertEqual(self.invoke()[0], 0)
        self.assertNotEqual(first, self.path.read_bytes())

    def test_no_reseed_or_unsafe_env(self):
        for action in ['status', 'restart', 'down']:
            self.assertEqual(self.invoke(action)[0], 1)
            self.assertFalse(self.path.exists())
        self.volume = 'auto-ontology-local_postgres_data'
        self.assertEqual(self.invoke()[0], 1)
        self.assertFalse(self.path.exists())
        self.volume = ''
        target = self.root/'private'
        target.touch(mode=0o600)
        self.path.symlink_to(target)
        self.assertEqual(self.invoke()[0], 1)
        self.path.unlink()
        self.path.touch(mode=0o600)
        self.assertEqual(self.invoke()[0], 1)
        self.path.write_text('DATABASE_URL=private-partial')
        self.assertEqual(self.invoke()[0], 1)
        self.assertFalse(any(cmd[1]=='compose' for cmd in self.commands))

    def test_timeout_names_frontend_url_and_safe_events(self):
        for status in (503, 204, 302):
            code, _, err = self.invoke(status=status)
            self.assertEqual(code, 1)
            self.assertIn('auto-ontology-frontend failed its health check at http://127.0.0.1:18101/api/health', err)
            self.assertIn('2026-12-14T01:02:03Z', err)
            self.assertIn('connection refused', err)
            for line in self.path.read_text().splitlines():
                self.assertNotIn(line.split('=')[1], err)

    def test_collection_or_mask_failure_withholds_all_logs(self):
        for failure in ('collect', 'malformed'):
            self.failure = failure
            code, _, err = self.invoke(status=503)
            self.assertEqual(code, 1)
            self.assertIn('auto-ontology-frontend failed its health check at http://127.0.0.1:18101/api/health', err)
            self.assertIn('Diagnostics withheld', err)
            self.assertNotIn('connection refused', err)

    def test_rejects_wrong_image_revision_host_and_published_database(self):
        for key, bad in [('image','other'), ('revision','b'*40), ('host','0.0.0.0'),
                         ('db_ports', {'5432/tcp':[{'HostIp':'127.0.0.1','HostPort':'5432'}]})]:
            with self.subTest(key=key), patch.object(self, key, bad):
                self.assertEqual(self.invoke()[0], 1)
        self.assertFalse(any('logs' in cmd for cmd in self.commands))
