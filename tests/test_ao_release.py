import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
import ao_release as release


class Package(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)
        self.enter_env = patch.dict(os.environ, {'PATH': os.environ['PATH'], 'HOME': tmp.name}, clear=True)
        self.enter_env.start()
        self.addCleanup(self.enter_env.stop)
        self.git('init', '-q')
        for name in release.FILES:
            path = Path(name)
            path.parent.mkdir(exist_ok=True)
            path.write_bytes((ROOT/path).read_bytes())
        Path('private').write_text('hidden-sample')
        self.git('add', '-f', '.')
        self.git('commit', '-qm', 'fixture')
        self.rev = self.git('rev-parse', 'HEAD')
        self.args = ['--revision', self.rev, '--artifact', 'one.tar']
        self.target = ['--project', 'ao-release-demo', '--port', '19234']

    def git(self, *args):
        return subprocess.check_output(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', *args]).decode().strip()

    def run_cli(self, *args, code=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertEqual(release.main(list(args)), code)
        self.assertNotIn('hidden-sample', out.getvalue())
        return json.loads(out.getvalue())

    def test_deterministic_committed_files_only(self):
        first = self.run_cli('package', *self.args)
        Path('Dockerfile').write_text('hidden-sample')
        self.run_cli('package', *self.args[:-1], 'two.tar')
        data = Path('one.tar').read_bytes()
        self.assertEqual(data, Path('two.tar').read_bytes())
        self.assertNotIn(b'hidden-sample', data)
        self.assertEqual(hashlib.sha256(data).hexdigest(), first['sha256'])
        with tarfile.open('one.tar') as archive:
            self.assertEqual({m.name for m in archive if m.isfile()}, set(release.FILES))
        self.run_cli('verify', *self.args, '--sha256', first['sha256'])

    def test_invalid_inputs_never_reach_docker(self):
        digest = self.run_cli('package', *self.args)['sha256']
        args = self.args + ['--sha256', digest] + self.target
        with patch.object(release.Stack, 'docker') as docker:
            for i, bad in [(1, 'HEAD'), (1, 'a'*40), (3, '../one.tar'), (5, '0'*64),
                           (7, 'auto-ontology-local'), (7, 'ao-test-xyz'), (9, '18101'), (9, '65536')]:
                self.run_cli('deploy', *args[:i], bad, *args[i+1:], code=1)
            with patch.dict(os.environ, {'COMPOSE_FILE': 'hidden-sample'}):
                self.run_cli('deploy', *args, code=1)
            Path('one.tar').write_bytes(b'junk')
            self.run_cli('deploy', *args, code=1)
            self.run_cli('deploy', *self.args, '--sha256', hashlib.sha256(b'junk').hexdigest(), *self.target, code=1)
            docker.assert_not_called()

    def test_symlinks_and_overwrites_rejected(self):
        Path('one.tar').symlink_to('private')
        self.run_cli('package', *self.args, code=1)
        self.assertEqual(Path('private').read_text(), 'hidden-sample')
        Path('Dockerfile').unlink()
        Path('Dockerfile').symlink_to('private')
        self.git('commit', '-qam', 'link')
        self.run_cli('package', '--revision', self.git('rev-parse', 'HEAD'), '--artifact', 'two.tar', code=1)
        self.assertFalse(Path('two.tar').exists())

    def test_collision_and_failed_deploy_do_not_roll_back(self):
        digest = self.run_cli('package', *self.args)['sha256']
        args = self.args + ['--sha256', digest] + self.target
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {'HOME': home}), \
                patch.object(release, 'free_port'), patch.object(release.Stack, 'docker') as docker:
            for resource in ('volume', 'network', 'image', 'ps'):
                docker.side_effect = lambda *cmd: 'exists' if cmd[0] == resource else ''
                self.run_cli('deploy', *args, code=1)
                self.assertFalse(list(Path(home).iterdir()))
            calls = []
            def partial(*cmd):
                if cmd[0] == 'compose':
                    calls.append(cmd)
                    raise RuntimeError('hidden-sample')
                return ''
            docker.side_effect = partial
            self.run_cli('deploy', *args, code=1)
            self.run_cli('deploy', *args, code=1)
            self.assertEqual(len(calls), 1)
            self.assertIn('up', calls[0])
            login = Path(home)/'.ao-release-demo.login'
            self.assertEqual(login.stat().st_mode & 0o777, 0o600)

    def test_status_requires_actual_running_release_and_private_database(self):
        digest = self.run_cli('package', *self.args)['sha256']
        args = self.args + ['--sha256', digest] + self.target
        volume = 'ao-release-demo_postgres_data'
        def docker(*cmd):
            if cmd[0] == 'compose':
                if 'ps' in cmd:
                    return cmd[-1]
                if 'exec' in cmd:
                    return 'ao_local'
            if cmd[0] == 'volume':
                return volume
            if 'inspect' in cmd:
                template = cmd[-2]
                if 'revision' in template:
                    return self.rev if fault != 'revision' else 'b'*40
                if 'sha256' in template:
                    return digest if fault != 'digest' else 'c'*64
                if 'Mounts' in template:
                    return volume if fault != 'volume' else 'old'
                if 'Ports' in template:
                    if cmd[-1] == 'auto-ontology-frontend':
                        return json.dumps({'3000/tcp': [{'HostIp':'127.0.0.1', 'HostPort':'19234' if fault != 'port' else '18101'}]})
                    return '{}' if fault != 'published' else '{"5432/tcp":[{"HostIp":"0.0.0.0","HostPort":"5432"}]}'
                return 'old' if fault == 'image' and template == '{{.Image}}' else 'running-image'
            raise AssertionError(cmd)
        with patch.object(release.Stack, 'docker', side_effect=docker), patch.object(release.ao, 'healthy') as health:
            for fault in (None, 'digest', 'revision', 'image', 'port', 'volume', 'published', 'health'):
                with self.subTest(fault=fault):
                    health.return_value = fault != 'health'
                    result = self.run_cli('status', *args, code=int(bool(fault)))
                    if not fault:
                        self.assertTrue(result['healthy'])
                        self.assertEqual(result['url'], 'http://127.0.0.1:19234')
