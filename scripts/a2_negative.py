"""Hosted negative-ref exercise of the unmodified A2 verify and fallback capture."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess as sp
import sys
import tempfile
import time

from ao_ci import SERVICES, identity, require, sanitized_logs

AC = 't_e386dd29/AC-3.S1'


def snapshot(root):
    require((root/'manifest.json').is_file() and (root/'.attempt').is_file())
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob('*') if p.is_file()}


def proof(root, stamp, expected, project, status, masks):
    require(snapshot(root) == stamp and status > 0 and not (root/'errors.txt').exists())
    manifest = json.loads((root/'manifest.json').read_text())
    require(manifest['git_sha'] == expected['head'] and manifest['project'] == project and manifest['verify_exit'] == status)
    states, logs = {}, {}
    for line in (root/'state.jsonl').read_text().splitlines():
        row = json.loads(line); svc = row['service']; state = row['state']
        require(svc in SERVICES and svc not in states and state['Status'] in ('running','exited') and type(state['ExitCode']) is int)
        states[svc] = [state['Status'], state['ExitCode']]
        files = list((root/'logs').glob(svc+'-????????????.log')); require(len(files) == 1)
        logs[svc] = sanitized_logs(files[0].read_text(), masks)
    require(set(states) == SERVICES and manifest['containers'] == len(states) and any(logs.values()))
    require(re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z', manifest['captured_at']))
    require(all(secret.encode() not in (root/p).read_bytes() for secret in masks for p in stamp))
    return dict(identity=expected|{'scenario':AC}, stage='then', assertion='control sentinel changed', exit=status,
                state=states, logs=logs, service='control', captured_at=manifest['captured_at'], recapture_sha256=hashlib.sha256(json.dumps(stamp,sort_keys=True).encode()).hexdigest())


def main():
    ident = identity(os.environ)
    require(ident['scenario']=='post-import-assertion' and os.getenv('GITHUB_ACTIONS')=='true' and os.getenv('RUNNER_ENVIRONMENT')=='github-hosted')
    require(sp.check_output(['git','rev-parse','HEAD']).decode().strip()==ident['head'])
    temp = Path(os.environ['RUNNER_TEMP']); publish=temp/'a2-checked'; require(not publish.exists())
    with tempfile.TemporaryDirectory(dir=temp) as tmp:
        work=Path(tmp); copy=work/'checkout'; project='ci-auto-ontology-'+secrets.token_hex(16)
        sp.run(['git','clone','--local','--quiet','--no-checkout','.',copy],check=True)
        sp.run(['git','checkout','--quiet','--detach',ident['head']],cwd=copy,check=True)
        require(not (copy/'deploy/.env').exists())
        env=dict(PATH=os.environ['PATH'],HOME=tmp,GITHUB_ACTIONS='true',GITHUB_SHA=ident['head'],DEVFLOW_HEAD_SHA=ident['head'],GITHUB_RUN_ID=ident['run'],GITHUB_RUN_ATTEMPT=ident['attempt'],DEVFLOW_KIND='push',AO_PROJECT=project,AO_ENV_FILE=str(work/'private.env'),GITHUB_ENV=str(work/'startup'),DEVFLOW_DIAGNOSTICS=str(work/'diagnostics'),DEVFLOW_EVIDENCE=str(work/'evidence'))
        def run(*args):
            return sp.check_output(args,cwd=copy,env=env,stderr=sp.DEVNULL).decode().strip()
        def empty():
            filt='label=com.docker.compose.project='+project
            return not any((run('docker','ps','-aq','--filter',filt),run('docker','volume','ls','-q','--filter',filt),run('docker','network','ls','-q','--filter',filt),run('docker','ps','-aq','--filter','name=^/'+project+'-control$'),run('docker','volume','ls','-q','--filter','name=^'+project+'_postgres_data$')))
        require(empty())
        run('bash','.devflow/up.sh')
        startup=dict(line.split('=',1) for line in (work/'startup').read_text().splitlines())
        require(startup['AO_PROJECT']==project and startup['AO_ENV_FILE']==env['AO_ENV_FILE'])
        env.update(startup)
        masks=[v for k,v in (line.split('=',1) for line in (work/'private.env').read_text().splitlines()) if k in ('AUTH_SECRET','POSTGRES_PASSWORD','AUTO_ONTOLOGY_ADMIN_PASSWORD')]
        events=work/'evidence/scenario-events.jsonl'
        def records(): return [json.loads(line) for line in events.read_text().splitlines() if line.endswith('}')]
        changed=False
        with sp.Popen(['bash','.devflow/verify.sh'],cwd=copy,env=env,stdout=sp.DEVNULL,stderr=sp.DEVNULL) as verify:
            while verify.poll() is None:
                if not changed and events.exists() and any(e['id']==AC and e['phase']=='given' and e['status']=='passed' for e in records()):
                    require(run('docker','exec',project+'-control','psql','-U','control','-d','control','-At','-v','ON_ERROR_STOP=1','-c',"UPDATE sentinel SET content='negative fixture' WHERE id='control-001' RETURNING content").splitlines()==['negative fixture','UPDATE 1'])
                    changed=True
                time.sleep(.2)
        status=verify.returncode
        try:
            require(changed and status>0 and empty() and not (work/'private.env').exists())
            run('git','diff','--exit-code','HEAD','--')
            acceptance=json.loads((work/'evidence/acceptance.json').read_text())
            require(acceptance['kind']=='push' and acceptance['health']=='passed' and not acceptance['problems'])
            require(acceptance['identity']['head_sha']==ident['head'] and [(s['id'],s['failed_phase']) for s in acceptance['scenarios'] if s['status']!='passed']==[(AC,'then')])
            expected={(f't_e386dd29/AC-{n}.S1',phase):('failed' if n==3 and phase=='then' else 'passed') for n in range(1,4) for phase in ('given','when','then')}
            require({(e['id'],e['phase']):e['status'] for e in records()}==expected)
            require('control.before' in (work/'evidence/logs/t_e386dd29__AC-3.S1.then.txt').read_text())
            root=work/'diagnostics/ci'; stamp=snapshot(root)
            receipt=hashlib.sha256(('\0'.join([ident['run'],ident['attempt'],project,env['AO_ENV_FILE']])+'\0').encode()).hexdigest()
            require((root/'.attempt').read_text().split()==[receipt,'-'])
            run('bash','.devflow/capture.sh','ci-auto-ontology','ci')
            report=proof(root,stamp,ident,project,status,masks)
            staged=work/'checked'; staged.mkdir(); (staged/'report.json').write_text(json.dumps(report)); staged.rename(publish)
        except Exception:
            print('A2 recapture proof invalid; artifact withheld', file=sys.stderr)
        return status or 1


if __name__=='__main__':
    try: sys.exit(main())
    except Exception: sys.exit('A2 proof unavailable; no unchecked evidence published')
