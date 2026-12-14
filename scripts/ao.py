"""Local Auto Ontology commands and shared Compose lifecycle."""
import argparse
from datetime import datetime
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time

PROJECT = 'auto-ontology-local'
FRONT = 'auto-ontology-frontend'
RUNNING = ('postgres', 'auto-ontology', 'ingestion-service', FRONT)
KEYS = ('POSTGRES_PASSWORD', 'AUTH_SECRET', 'AUTO_ONTOLOGY_ADMIN_PASSWORD')
STAMP = r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?Z'
EVENTS = ('ready to accept connections', 'connection refused', 'connection reset',
          'permission denied', 'migration', 'listening', 'health', 'fatal', 'error',
          'warning', 'startup', 'other')


def require(condition):
    if not condition:
        raise ValueError('AO acceptance condition not met')


def sanitized_logs(text, masks):
    require(len(masks) == len(set(masks)) == 3 and all(len(s) >= 32 for s in masks))
    for secret in masks:
        text = text.replace(secret, '<masked>')
    events = []
    for line in text.splitlines():
        match = re.fullmatch(f'({STAMP}) (.*)', line)
        require(match)
        datetime.strptime(match[1][:19], '%Y-%m-%dT%H:%M:%S')
        events.append([match[1], next((e for e in EVENTS if e in match[2].lower()), 'other')])
    return events


def credentials(path, create, docker):
    if create and not os.path.lexists(path):
        require(not docker('volume', 'ls', '-q', '--filter', 'name=^'+PROJECT+'_postgres_data$'))
        with tempfile.NamedTemporaryFile('w', dir=path.parent) as tmp:
            for key in KEYS:
                tmp.write(f'{key}={secrets.token_hex(32)}\n')
            tmp.write('AUTO_ONTOLOGY_ADMIN_EMAIL=local-admin@example.invalid\n')
            tmp.flush()
            os.link(tmp.name, path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as file:
        info = os.fstat(file.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid())
        require(stat.S_IMODE(info.st_mode) == 0o600)
        lines = file.read().splitlines()
    values = dict(line.split('=', 1) for line in lines)
    require(len(lines) == len(values) == 4 and values['AUTO_ONTOLOGY_ADMIN_EMAIL'] == 'local-admin@example.invalid')
    require(all(re.fullmatch('[0-9a-f]{48,64}', values[k]) for k in KEYS))
    require(len({values[k] for k in KEYS}) == 3)
    return values


def settings(root, image, revision, port):
    return dict(AO_ROOT=str(root), AO_IMAGE=image, AO_SOURCE_SHA=revision, AO_PORT=str(port),
                POSTGRES_USER='ao_local', POSTGRES_DATABASE='ao_local', POSTGRES_PORT='5432',
                PGADMIN_EMAIL='disabled@example.invalid', PGADMIN_PASSWORD='disabled')


def healthy(port):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    try:
        conn.request('GET', '/api/health')
        return conn.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def lifecycle(action, compose, docker, config):
    if action == 'down':
        compose('down')
        return
    if action == 'up':
        compose('up', '-d', '--build')
    elif action == 'restart':
        compose('restart', '--no-deps', *RUNNING)
    else:
        require(action == 'status')
    port = config['AO_PORT']
    image = docker('image', 'inspect', '--format', '{{.Id}}', config['AO_IMAGE'])
    require(image and docker('image', 'inspect', '--format',
            '{{index .Config.Labels "org.opencontainers.image.revision"}}', image) == config['AO_SOURCE_SHA'])
    for service in RUNNING:
        cid = compose('ps', '-q', service)
        require(cid and len(cid.split()) == 1)
        if service == FRONT:
            require(docker('inspect', '--format', '{{.Image}}', cid) == image)
        bindings = json.loads(docker('inspect', '--format', '{{json .NetworkSettings.Ports}}', cid)) or {}
        published = [(key, b['HostIp'], b['HostPort']) for key, entries in bindings.items() for b in entries or []]
        require(published == ([('3000/tcp', '127.0.0.1', port)] if service == FRONT else []))
    for _ in range(1 if action == 'status' else 120):
        if healthy(int(port)):
            return
        if action != 'status':
            time.sleep(2)
    raise TimeoutError


def local(action, root):
    env = {k: os.environ[k] for k in ('HOME', 'PATH')}
    env['DOCKER_HOST'] = 'unix:///var/run/docker.sock'
    def run(*args):
        stderr = subprocess.STDOUT if args[:2] == ('docker', 'logs') else subprocess.DEVNULL
        return subprocess.check_output(args, env=env, cwd=root, stderr=stderr, timeout=900).decode().strip()
    def docker(*args):
        return run('docker', *args)
    def compose(*args):
        return docker('compose', '--env-file', str(path), '-p', PROJECT, '-f', 'deploy/compose.yml', *args)

    revision = run('git', 'rev-parse', 'HEAD')
    require(re.fullmatch('[0-9a-f]{40}', revision))
    path = root/'deploy/.env'
    values = credentials(path, action == 'up', docker)
    env.update(values)
    env.update(settings(root, PROJECT+':1.3.0', revision, 18101))
    url = 'http://127.0.0.1:18101'
    try:
        lifecycle(action, compose, docker, env)
        if action != 'down':
            mount = '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Name}}{{end}}{{end}}'
            require(docker('inspect', '--format', mount, compose('ps', '-q', 'postgres')) == PROJECT+'_postgres_data')
    except TimeoutError:
        print(f'{FRONT} failed its health check at {url}/api/health', file=sys.stderr)
        try:
            events = {}
            for service in RUNNING:
                cid = compose('ps', '-a', '-q', service)
                require(cid and len(cid.split()) == 1)
                raw = docker('logs', '--timestamps', '--tail', '80', cid)
                events[service] = sanitized_logs(raw, [values[k] for k in KEYS])
            require(any(e != 'other' for entries in events.values() for _, e in entries))
            print(json.dumps(events), file=sys.stderr)
        except Exception:
            print('Diagnostics withheld', file=sys.stderr)
        return 1
    print('Stopped. Data retained.' if action == 'down' else 'Ready: '+url)
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['up', 'status', 'restart', 'down'])
    action = parser.parse_args().action
    try:
        return local(action, Path(__file__).resolve().parents[1])
    except Exception:
        print('Auto Ontology command failed. Check private configuration, Docker, image revision and port bindings.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
