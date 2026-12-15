"""Native AO acceptance. Run only in a new GitHub-hosted Linux job."""
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from ao import EVENTS, STAMP, lifecycle, require, sanitized_logs, settings

SERVICES = {'postgres', 'auto-ontology', 'auto-ontology-frontend', 'ingestion-service', 'auto-ontology-migrate', 'frontend-migrate'}
SCENARIOS = ['import-restart-read', 'down-retain-up-read', 'loopback-health', 'isolated-database']
NEGATIVE = 'refs/heads/ao-native-v1-negative'
CONTROL_IMAGE = 'docker.io/pgvector/pgvector:pg17@sha256:b513c48566e4777cd3370451400000c78eda6a08131d68f4c31d4a76f27bd8fd'
TERM = 'AO-P1-SYNTH-001'
DESCRIPTION = 'Synthetic persistence sample, no personal or production data.'


def identity(env):
    head, run, attempt = (env[k] for k in ('AO_HEAD', 'GITHUB_RUN_ID', 'GITHUB_RUN_ATTEMPT'))
    require(re.fullmatch('[0-9a-f]{40}', head) and all(re.fullmatch('[1-9][0-9]*', v) for v in (run, attempt)))
    require(env['GITHUB_EVENT_NAME'] in ('push', 'pull_request'))
    negative = env['GITHUB_EVENT_NAME'] == 'push' and env['GITHUB_REF'] == NEGATIVE
    return dict(event=env['GITHUB_EVENT_NAME'], head=head, run=run, attempt=attempt, scenario='post-import-assertion' if negative else 'positive')


STAGES = ('setup', 'startup', 'browser-import', 'post-import-assertion', 'restart-read', 'down-retain-up-read', 'service-isolation', 'database-isolation', 'complete')


def interface_ipv4():
    import ipaddress
    interfaces = json.loads(subprocess.check_output(['ip', '-j', '-4', 'addr', 'show', 'up', 'scope', 'global']))
    addresses = [ipaddress.IPv4Address(addr['local']) for iface in interfaces for addr in iface['addr_info'] if addr['scope'] == 'global']
    require(addresses and not any(addr.is_loopback or addr.is_unspecified for addr in addresses))
    return [str(addr) for addr in addresses]


def validate(report, expected, status):
    require(set(report) <= {'identity', 'exit', 'state', 'logs', 'stage', 'service', 'passed',
                            'cleanup', 'assertion', 'imported_term'})
    require(report.get('imported_term', TERM) == TERM)
    if expected['scenario'] == 'positive':
        require(report['assertion'] is None)
    require(type(report['exit']) is int and report['identity'] == expected and report['exit'] == status and 0 <= status <= 255)
    rows = report['state']
    require(rows and set(rows) <= SERVICES and all(re.fullmatch(r'(running|exited|created|restarting|dead|paused|removing):[0-9]+', v) for v in rows.values()))
    logs = report['logs']
    require(isinstance(report['passed'], list) and isinstance(logs, dict))
    require(all(isinstance(entries, list) and all(isinstance(pair, list) and len(pair) == 2 for pair in entries)
                for entries in logs.values()))
    require(set(logs) == set(rows) and any(event != 'other' for entries in logs.values() for _, event in entries) and report['stage'] in STAGES)
    require(all(re.fullmatch(STAMP, ts) and event in EVENTS for entries in logs.values() for ts,event in entries))
    require(report['service'] in SERVICES | {'browser', 'project', 'control'})
    require(all(v in SCENARIOS for v in report['passed']) and report['cleanup'] is True)
    if not status or expected['scenario'] == 'post-import-assertion':
        require(report['imported_term'] == TERM and set(rows) == SERVICES)
        require(all(value == ('exited:0' if name.endswith('-migrate') else 'running:0')
                    for name, value in rows.items()))
    if not status:
        require(expected['scenario'] == 'positive' and report['stage'] == 'complete' and report['passed'] == SCENARIOS)
    if expected['scenario'] == 'post-import-assertion':
        require(report['service'] == 'postgres' and status == 47 and report['stage'] == expected['scenario'] and report['assertion'] == 'AO_EXPECT_EMPTY_AFTER_IMPORT' and report['passed'] == [])


def main():
    ident = identity(os.environ)
    require(os.getenv('GITHUB_ACTIONS') == 'true' and os.getenv('RUNNER_ENVIRONMENT') == 'github-hosted')
    root = Path.cwd()
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=root, stderr=subprocess.DEVNULL)
    require(git('rev-parse','HEAD').decode().strip() == ident['head'])
    publish = Path(os.environ['RUNNER_TEMP']) / 'ao-checked'
    output_file = os.environ['GITHUB_OUTPUT']
    require(output_file)
    require(not os.path.lexists(publish))
    with tempfile.TemporaryDirectory(dir=publish.parent) as tmp:
        work = Path(tmp)
        copy = work/'source'
        copy.mkdir()
        # Export tracked bytes, not working files or an ignored deploy/.env.
        archive = git('archive', 'HEAD')
        subprocess.run(['tar','-x','-C',copy], input=archive, check=True)
        require(not (copy/'deploy/.env').exists())
        project = 'ao-ci-'+secrets.token_hex(12)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0)); port = sock.getsockname()[1]
        url = f'http://127.0.0.1:{port}'
        passwords = {k:secrets.token_hex(32) for k in ('POSTGRES_PASSWORD','AUTH_SECRET','AUTO_ONTOLOGY_ADMIN_PASSWORD')}
        config = work/'env'
        config.touch(mode=0o600)
        login = dict(passwords, AUTO_ONTOLOGY_ADMIN_EMAIL='ci@example.invalid')
        config.write_text(''.join(f'{k}={v}\n' for k,v in login.items()))
        env = dict(PATH=os.environ['PATH'], HOME=str(work))
        product = settings(copy, project+':ci', ident['head'], port)
        def run(*args, extra=None):
            return subprocess.check_output(args, cwd=copy, env=env | (extra or {}), stderr=subprocess.DEVNULL, timeout=900).decode().strip()
        def docker(*args): return run('docker',*args)
        def compose(*args):
            return run('docker', 'compose', '--env-file', str(config), '-p', project,
                       '-f', 'deploy/compose.yml', *args, extra=product | login)
        def sql(query): return compose('exec','-T','postgres','psql','-U','ao_local','-d','ao_local','-At','-v','ON_ERROR_STOP=1','-c',query)
        def inspect(cid, template): return docker('inspect','--format',template,cid)
        def ids(): return docker('ps','-aq','--filter','label=com.docker.compose.project='+project).split()
        def volumes(): return docker('volume','ls','-q','--filter','label=com.docker.compose.project='+project).split()
        def networks(): return docker('network','ls','-q','--filter','label=com.docker.compose.project='+project).split()
        def browser(mode):
            run('node', 'scripts/browser.mjs', mode, extra={
                'AO_PRIVATE': tmp, 'AO_BASE_URL': url,
                **{k:v for k,v in login.items() if k.startswith('AUTO_ONTOLOGY_ADMIN_')},
            })
        def volume():
            name = inspect(compose('ps','-q','postgres'),'{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Name}}{{end}}{{end}}')
            require(name == project+'_postgres_data' and volumes()==[name]); return name
        def dbrow(): return sql("SELECT id || '|' || imported_id || '|' || name || '|' || description FROM term WHERE imported_id='AO-P1-SYNTH-001'")
        def controlsql(query): return docker('exec',control,'psql','-U','control','-d','control','-At','-v','ON_ERROR_STOP=1','-c',query)
        def state():
            rows = {}
            for cid in ids():
                service = inspect(cid,'{{index .Config.Labels "com.docker.compose.service"}}'); require(service in SERVICES and service not in rows)
                rows[service] = inspect(cid,'{{.State.Status}}:{{.State.ExitCode}}')
            return rows
        require(not ids() and not volumes() and not networks() and not docker('volume','ls','-q','--filter','name=^'+project+'_postgres_data$'))
        report = dict(identity=ident,passed=[],assertion=None,cleanup=False,stage='setup',service='project')
        status = 1; control = None
        try:
            run('npm','install','--prefix','scripts','--no-audit','--no-fund','--ignore-scripts','playwright@1.58.2')
            run('node','scripts/node_modules/playwright/cli.js','install','chromium')
            control = run('docker','run','-d','--network','none','--label','ao.owner='+project,'-e','POSTGRES_USER=control','-e','POSTGRES_DB=control','-e','POSTGRES_PASSWORD',CONTROL_IMAGE, extra={'POSTGRES_PASSWORD':secrets.token_hex(32)})
            require(re.fullmatch('[a-f0-9]{64}',control))
            for _ in range(60):
                try:
                    if docker('exec', control, 'sh', '-c',
                              'PGPASSWORD=$POSTGRES_PASSWORD psql -h 127.0.0.1 -U control -d control -Atc \"SELECT 1\"') == '1':
                        break
                except subprocess.CalledProcessError: time.sleep(1)
            else:
                raise TimeoutError
            controlsql("CREATE TABLE sentinel(id text); INSERT INTO sentinel VALUES ('ci-sentinel')")
            require(controlsql('TABLE sentinel')=='ci-sentinel')
            report['stage'] = 'startup'
            lifecycle('up', compose, docker, product)
            original = volume()
            require(sql('SELECT current_database()') == 'ao_local')
            report['stage'] = 'browser-import'
            report['service'] = 'browser'
            require(dbrow() == '')
            browser('given'); browser('import'); before = dbrow()
            seen = json.loads((work/'import.json').read_text())
            require((work/'import.png').stat().st_size > 0)
            require(seen['identifier'] == TERM and seen['description'] == DESCRIPTION and seen['fresh_context'] is True)
            require(seen['live_id'] and before == '|'.join([seen['live_id'], TERM, TERM, DESCRIPTION]))
            report['imported_term'] = seen['identifier']
            if ident['scenario']=='post-import-assertion':
                report['stage'] = ident['scenario']
                report['service'] = 'postgres'
                if before:
                    report['assertion']='AO_EXPECT_EMPTY_AFTER_IMPORT'; raise SystemExit(47)
                raise ValueError('import did not persist')
            for action, scenario in [('restart', 'import-restart-read'), ('down', 'down-retain-up-read')]:
                report['stage'] = 'restart-read' if action == 'restart' else scenario
                report['service'] = 'project'
                lifecycle(action, compose, docker, product)
                if action == 'down':
                    require(not ids() and volumes() == [original])
                    lifecycle('up', compose, docker, product)
                lifecycle('status', compose, docker, product)
                require(config.read_text() == ''.join(f'{k}={v}\n' for k,v in login.items()))
                require(volume() == original and dbrow() == before)
                report['service'] = 'browser'
                browser('read')
                require((work/'read.png').stat().st_size > 0)
                require(json.loads((work/'read.json').read_text()) == seen and dbrow() == before)
                for suffix in ('json', 'png'):
                    (work/f'read.{suffix}').rename(work/f'{action}.{suffix}')
                report['passed'].append(scenario)
            report['stage'] = 'service-isolation'
            rows=state(); require(set(rows)==SERVICES)
            for service, value in rows.items():
                report['service'] = service
                expected = 'exited:0' if service.endswith('-migrate') else 'running:0'; require(value==expected)
                bindings=json.loads(inspect(compose('ps','-a','-q',service),'{{json .NetworkSettings.Ports}}')) or {}
                published=[(p,b['HostIp'],b['HostPort']) for p,bs in bindings.items() for b in bs or []]
                require(published == ([('3000/tcp','127.0.0.1',str(port))] if service=='auto-ontology-frontend' else []))
            for addr in interface_ipv4():
                report['service'] = 'auto-ontology-frontend'
                with socket.socket() as probe:
                    probe.settimeout(5); require(probe.connect_ex((addr,port))!=0)
            for service,path in [('auto-ontology','3001/api/health'),('ingestion-service','3002/health')]:
                report['service'] = service
                compose('exec','-T',service,'python','-c',f"import urllib.request;assert urllib.request.urlopen('http://127.0.0.1:{path}',timeout=10).status==200")
            report['stage'] = 'database-isolation'
            report['service'] = 'control'
            report['passed'].append('loopback-health'); require(controlsql('TABLE sentinel')=='ci-sentinel')
            (copy/'deploy/.env').touch(mode=0o600, exist_ok=False)
            shutil.copyfile(config,copy/'deploy/.env')
            (work/'Contextfile').write_text('FROM scratch\nCOPY . /context/\n')
            docker('build','--no-cache','--output','type=local,dest='+str(work/'export'),'-f',str(work/'Contextfile'),'.')
            filtered=work/'export/context'; require(sorted(p.name for p in filtered.iterdir())==['.dockerignore','Dockerfile'])
            for raw in git('ls-tree','-rz','--name-only','HEAD').split(b'\0'):
                if raw:
                    data=(copy/os.fsdecode(raw)).read_bytes(); require(not any(s.encode() in data for s in passwords.values()) and not re.search(rb'-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:sk-proj-|nvapi-)[A-Za-z0-9_-]{32,}',data))
            report['passed'].append('isolated-database'); report['stage']='complete'; status=0
        except SystemExit as e: status=int(e.code)
        except subprocess.CalledProcessError as e: status=e.returncode if 0 < e.returncode < 256 else 1
        except Exception: status=1
        def capture():
            rows = state()
            logs = {}
            for name in rows:
                cid = compose('ps','-a','-q',name)
                text = subprocess.check_output(['docker','logs','--timestamps','--tail','50',cid],env=env,stderr=subprocess.STDOUT,timeout=30)
                logs[name] = sanitized_logs(text.decode(),list(passwords.values()))
            report.update(exit=status,state=rows,logs=logs)
        def cleanup():
            try:
                if ids() or volumes() or networks(): compose('down','--volumes')
                require(not ids() and not volumes() and not networks())
            finally:
                if control:
                    require(inspect(control,'{{index .Config.Labels "ao.owner"}}')==project); docker('rm','-fv',control)
        return finish(report, ident, status, capture, cleanup, work, publish, output_file)


def finish(report, ident, status, capture, cleanup, private, publish, output_file=None):
    try:
        try:
            capture()
        finally:
            cleanup()
        report['cleanup'] = True
        require(not os.path.lexists(publish))
        validate(report, ident, status)
        staged = private/'checked'
        staged.mkdir()
        (staged/'report.json').write_text(json.dumps(report))
        staged.rename(publish)
        if output_file:
            with open(output_file, 'a') as output:
                print('checked=true', file=output)
    except Exception:
        return status or 1
    return status


if __name__=='__main__':
    try: sys.exit(main())
    except Exception: sys.exit('AO setup, capture or cleanup failed; evidence withheld')
