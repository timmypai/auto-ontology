"""Build and verify local Git releases. Only deploy creates persistent resources."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile

import ao
from ao import require

# A1 accepts only the reviewed lifecycle and pinned build inputs, including on older commits.
FILES = {
    '.dockerignore': 'dff903861d9f0c39b4b107cf206243154443e801c48042429b6eaeaa311c9f64',
    'Dockerfile': 'e309b711a122c65feb8a3cd31f586fdf1da3a873499d39d47046f38aa879d004',
    'deploy/compose.yml': '628bcec755ed54b7a0955aee59044aba69474955d93e6aa9f7004df0ca9b98a0',
    'deploy/compose.local.yml': '207595cc6d0a552694ae2066fb05445bb2b7fcfd0ccb46f3d13f4540cb03edfe',
    'scripts/ao.py': '865fceeb69e63c8f61eb7c8e3a0862679ab4782ab4be0095d77121b5d0b637a5',
    'scripts/browser.mjs': '8970b5558d74b37c9e20b185078897a252cbbe842d2941775e07f79987bf9e27',
    'scripts/model.yaml': 'bf5ab76602bac77451bd2b6dcab3827003d72ac469ecaba17598ce6ffbad0ecc',
}
PROJECT_LABEL = 'com.docker.compose.project'
DIGEST_LABEL = 'ao.artifact.sha256'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def contents(data):
    files = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as tar:
        for entry in tar:
            if entry.isdir() and entry.name in ('scripts', 'deploy'):
                continue
            require(entry.isfile() and entry.name in FILES and entry.name not in files)
            payload = tar.extractfile(entry).read()
            require(sha(payload) == FILES[entry.name])
            files[entry.name] = payload
    require(files.keys() == FILES.keys())
    return files


def archive(revision):
    require(re.fullmatch('[0-9a-f]{40}', revision))
    env = dict(PATH=os.environ['PATH'], GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
               GIT_NO_REPLACE_OBJECTS='1', GIT_ALLOW_PROTOCOL='')
    def git(*args):
        return subprocess.check_output(['git', '-c', 'tar.umask=0022', *args], env=env,
                                       stderr=subprocess.DEVNULL, timeout=60)
    require(git('cat-file', '-t', revision) == b'commit\n')
    data = git('archive', '--format=tar', revision, '--', *FILES)
    require(subprocess.check_output(['git', 'get-tar-commit-id'], input=data, env=env,
                                    stderr=subprocess.DEVNULL).decode().strip() == revision)
    contents(data)
    return data


def materialize(data, root):
    for name, payload in contents(data).items():
        path = root/name
        path.parent.mkdir(exist_ok=True)
        with path.open('xb') as stream:
            stream.write(payload)
    (root/'empty.env').touch(exist_ok=False)
    with (root/'Dockerfile').open('a') as stream:
        stream.write(f'\nLABEL {DIGEST_LABEL}="{sha(data)}"\n')


def free_port(port=0):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', port))
        return sock.getsockname()[1]


def clean_environment():
    prefixes = ('DOCKER_', 'COMPOSE_', 'AO_', 'POSTGRES_', 'AUTO_ONTOLOGY_', 'BUILDX_', 'BUILDKIT_')
    require(not any(k.startswith(prefixes) or k in ('AUTH_SECRET', 'DATABASE_URL', 'CONNECTION_STRINGS')
                    for k in os.environ))


class Stack:
    def __init__(self, root, project, port, revision, digest):
        clean_environment()
        self.root = root
        self.project = project
        self.port = port
        self.digest = digest
        self.image = project + ':' + digest
        self.volume = project + '_postgres_data'
        self.login = {key: secrets.token_hex(32) for key in ao.KEYS}
        self.login['AUTO_ONTOLOGY_ADMIN_EMAIL'] = 'local-admin@example.invalid'
        self.config = ao.settings(root, self.image, revision, port)

    def docker(self, *args):
        env = dict(PATH=os.environ['PATH'], HOME=str(self.root), DOCKER_HOST='unix:///var/run/docker.sock',
                   COMPOSE_DISABLE_ENV_FILE='1', **self.config, **self.login)
        return subprocess.check_output(['docker', *args], cwd=self.root, env=env,
                                       timeout=900, stderr=subprocess.DEVNULL).decode().strip()

    def compose(self, *args):
        return self.docker('compose', '--env-file', str(self.root/'empty.env'), '-p', self.project,
                           '-f', 'deploy/compose.yml', *args)

    def resources(self, *command):
        return self.docker(*command, '--filter', f'label={PROJECT_LABEL}={self.project}').split()

    def vacant(self):
        for cmd in [('ps', '-aq'), ('volume', 'ls', '-q'), ('network', 'ls', '-q')]:
            require(not self.resources(*cmd))
            require(not self.docker(*cmd, '--filter', 'name=^/?'+self.project+'([_-]|$)'))
        require(not self.docker('image', 'ls', '-aq', '--filter', 'reference='+self.project+':*'))

    def preflight(self):
        self.vacant()
        require(not self.resources('image', 'ls', '-aq'))
        require(not self.docker('ps', '-aq', '--filter', f'publish={self.port}'))
        free_port(self.port)

    def retained(self):
        require(not self.resources('ps', '-aq'))
        require(self.resources('volume', 'ls', '-q') == [self.volume])

    def lifecycle(self, action):
        ao.lifecycle(action, self.compose, self.docker, self.config)
        if action == 'down':
            self.retained()
            return
        label = '{{index .Config.Labels "' + DIGEST_LABEL + '"}}'
        cid = self.compose('ps', '-q', ao.FRONT)
        image = self.docker('inspect', '--format', '{{.Image}}', cid)
        require(self.docker('image', 'inspect', '--format', label, image) == self.digest)
        mount = '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Name}}{{end}}{{end}}'
        require(self.docker('inspect', '--format', mount, self.compose('ps', '-q', 'postgres')) == self.volume)
        require(self.resources('volume', 'ls', '-q') == [self.volume])
        require(self.sql('SELECT current_database()') == 'ao_local')

    def sql(self, query):
        return self.compose('exec', '-T', 'postgres', 'psql', '-U', 'ao_local', '-d', 'ao_local',
                            '-At', '-v', 'ON_ERROR_STOP=1', '-c', query)

    def cleanup(self):
        require(re.fullmatch('ao-test-[0-9a-f]{32}', self.project))
        try:
            self.compose('down')
            if self.volume in self.resources('volume', 'ls', '-q'):
                self.docker('volume', 'rm', self.volume)
        finally:
            if self.docker('image', 'ls', '-q', self.image):
                label = '{{index .Config.Labels "' + DIGEST_LABEL + '"}}'
                require(self.docker('image', 'inspect', '--format', label, self.image) == self.digest)
                self.docker('image', 'rm', self.image)
        self.vacant()


def release(args):
    require(re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_.-]*[.]tar', args.artifact))
    path = Path(args.artifact)
    data = archive(args.revision)
    digest = sha(data)
    result = dict(revision=args.revision, sha256=digest)
    if args.action == 'package':
        with path.open('xb') as out:
            out.write(data)
        return result
    require(args.sha256 == digest)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and stream.read(len(data)+1) == data)
    if args.action == 'verify':
        return result
    require(re.fullmatch('ao-release-[a-z][a-z0-9]{0,23}', args.project))
    require(1024 <= args.port <= 65535 and args.port != 18101)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        materialize(data, root)
        stack = Stack(root, args.project, args.port, args.revision, digest)
        if args.action == 'deploy':
            stack.preflight()
            home = Path.home()
            require(home.is_absolute() and home.resolve(strict=True) == home)
            login = home / ('.'+args.project+'.login')
            require(Path.cwd() not in login.parents)
            with os.fdopen(os.open(login, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as out:
                for key, value in stack.login.items():
                    out.write(f'{key}={value}\n')
            stack.lifecycle('up')
        stack.lifecycle('status')
    return dict(result, project=args.project, url=f'http://127.0.0.1:{args.port}', healthy=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(required=True, dest='action')
    for action in ('package', 'verify', 'deploy', 'status'):
        cmd = subs.add_parser(action, allow_abbrev=False)
        cmd.add_argument('--revision', required=True)
        cmd.add_argument('--artifact', required=True)
        if action != 'package':
            cmd.add_argument('--sha256', required=True)
        if action in ('deploy', 'status'):
            cmd.add_argument('--project', required=True)
            cmd.add_argument('--port', type=int, required=True)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(release(args)))
        return 0
    except Exception:
        print(json.dumps(dict(failed=args.action)), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
