"""Disposable local acceptance of one trusted, pinned Git commit."""
import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile

from ao import require
from ao_release import Stack, archive, clean_environment, free_port, materialize, sha

VERSION = '1.58.2'
TERM = 'AO-P1-SYNTH-001'
DESCRIPTION = 'Synthetic persistence sample, no personal or production data.'
QUERY = "SELECT id || '|' || imported_id || '|' || name || '|' || description FROM term WHERE imported_id='AO-P1-SYNTH-001'"


def prepare_browser(app, modules, browsers):
    root = app.root
    env = dict(PATH=os.environ['PATH'], HOME=str(root), TMPDIR=str(root),
               PLAYWRIGHT_BROWSERS_PATH=str(browsers or root/'browsers'))
    def run(*args):
        subprocess.run(args, cwd=root, env=env, check=True, timeout=900,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    target = root/'scripts/node_modules'
    if modules is not None or browsers is not None:
        require(modules and browsers and all(p.is_absolute() and p.is_dir() for p in (modules, browsers)))
        target.symlink_to(modules, target_is_directory=True)
    else:
        run('npm', 'install', '--prefix', 'scripts', '--no-audit', '--no-fund', '--ignore-scripts', 'playwright@'+VERSION)
        run('node', 'scripts/node_modules/playwright/cli.js', 'install', 'chromium')
    for package in ('playwright', 'playwright-core'):
        require(json.loads((target/package/'package.json').read_text())['version'] == VERSION)
    env.update({k: v for k, v in app.login.items() if k.startswith('AUTO_ONTOLOGY_ADMIN_')})
    env['AO_BASE_URL'] = f'http://127.0.0.1:{app.port}'

    def browser(mode):
        with tempfile.TemporaryDirectory(dir=root) as private:
            env['AO_PRIVATE'] = private
            run('node', 'scripts/browser.mjs', mode)
            if mode != 'given':
                require((Path(private)/(mode+'.png')).stat().st_size > 0)
                return json.loads((Path(private)/(mode+'.json')).read_text())
    return browser


def exercise(app, browser):
    app.lifecycle('up')
    require(not app.sql(QUERY))
    browser('given')
    live_id = None
    for actions in ((), ('restart',), ('down', 'up')):
        for action in actions:
            app.lifecycle(action)
        seen = browser('read' if actions else 'import')
        if not actions:
            live_id = seen['live_id']
            require(isinstance(live_id, str) and live_id.strip())
        require(seen['fresh_context'] is True and seen['identifier'] == TERM
                and seen['description'] == DESCRIPTION and seen['live_id'] == live_id)
        require(app.sql(QUERY) == '|'.join([live_id, TERM, TERM, DESCRIPTION]))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--node-modules', type=Path)
    parser.add_argument('--browsers', type=Path)
    args = parser.parse_args(argv)
    report = dict(stage='source', cleanup=False, passed=False)
    try:
        clean_environment()
        data = archive(args.revision)
        project = 'ao-test-'+secrets.token_hex(16)
        report.update(revision=args.revision, project=project, stage='browser-setup')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            materialize(data, root)
            port = free_port()
            require(port != 18101)
            app = Stack(root, project, port, args.revision, sha(data))
            browser = prepare_browser(app, args.node_modules, args.browsers)
            report.update(stage='preflight', port=port)
            app.preflight()
            report['stage'] = 'persistence'
            try:
                exercise(app, browser)
            finally:
                stage = report['stage']
                report['stage'] = 'cleanup'
                app.cleanup()
                report.update(cleanup=True, stage=stage)
        report.update(stage='complete', passed=True)
    except (Exception, KeyboardInterrupt):
        print(json.dumps(report), file=sys.stderr)
        return 1
    print(json.dumps(report))
    return 0


if __name__ == '__main__':
    sys.exit(main())
