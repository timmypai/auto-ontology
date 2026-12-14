"""Offline checks for the public installation and build-context contract."""

import argparse
import ast
import fnmatch
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parents[1]
UPSTREAM = "f6a21107b6da9522f470114262e692e54c0c796a"


class InstallationContract(unittest.TestCase):
    def run_startup(self, *, status="503", logs_exit=0, redact_fails=False,
                    image="synthetic-image", revision="synthetic-revision",
                    binding="127.0.0.1:18101"):
        """Exercise the real CLI with external process doubles, never a host daemon."""
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / ".devflow").mkdir()
            (root / "bin").mkdir()
            (root / "private").mkdir()
            for name in ["up.sh", "config.env", "redact.py"]:
                shutil.copyfile(ROOT / ".devflow" / name, root / ".devflow" / name)
            env_file = root / "synthetic.env"
            env_file.write_text("POSTGRES_PASSWORD=synthetic-db-password\n"
                                "AUTO_ONTOLOGY_ADMIN_PASSWORD=synthetic-admin-password\n"
                                "AUTH_SECRET=synthetic-auth-secret\nDEVFLOW_PORT=18101\n")
            calls = root / "calls.jsonl"
            docker = f"""#!{sys.executable}
import json, pathlib, sys
args = sys.argv[1:]
with pathlib.Path({str(calls)!r}).open('a') as output:
    output.write(json.dumps(args) + '\\n')
if 'logs' in args:
    print('frontend | database connection refused; literal synthetic-db-password')
    print('backend | Authorization: Bearer synthetic-bearer-token', file=sys.stderr)
    print('backend | postgresql://user:synthetic-url-password@postgres/db')
    sys.exit({logs_exit})
elif 'port' in args:
    print({binding!r})
elif 'ps' in args:
    print('synthetic-container')
elif 'inspect' in args:
    if 'org.opencontainers.image.revision' in ' '.join(args):
        print({revision!r})
    elif args[0] == 'image':
        print('synthetic-image')
    else:
        print({image!r})
"""
            commands = {
                "docker": docker,
                "git": "#!/bin/sh\necho synthetic-revision\n",
                "curl": f"#!/bin/sh\nprintf '%s' '{status}'\n",
                "sleep": "#!/bin/sh\nexit 0\n",
                "python3": ("#!/bin/sh\n" +
                            ("if [ \"$1\" = .devflow/redact.py ]; then\n"
                             "  echo synthetic-db-password\n"
                             "  echo synthetic-admin-password >&2\n  exit 1\nfi\n"
                             if redact_fails else "") +
                            f'exec "{sys.executable}" "$@"\n'),
            }
            for name, content in commands.items():
                path = root / "bin" / name
                path.write_text(content)
                path.chmod(0o700)
            result = subprocess.run(["bash", str(root / ".devflow/up.sh")],
                                    env={"PATH": f"{root / 'bin'}:{os.defpath}",
                                         "HOME": str(root), "TMPDIR": str(root / "private"),
                                         "GITHUB_ACTIONS": "true", "AO_ENV_FILE": str(env_file),
                                         "DEVFLOW_UP_PORT": "18101"},
                                    capture_output=True, text=True, timeout=20)
            invoked = [json.loads(line) for line in calls.read_text().splitlines()]
            self.assertEqual(list((root / "private").iterdir()), [], "private logs must be removed")
            return result, invoked

    def test_health_timeout_reports_redacted_service_logs_and_url(self):
        result, calls = self.run_startup()
        self.assertEqual(result.returncode, 1)
        self.assertIn("frontend | database connection refused", result.stderr)
        self.assertIn("backend | Authorization: <REDACTED>", result.stderr)
        self.assertIn("postgresql://<REDACTED>@postgres/db", result.stderr)
        self.assertIn("::error::devflow: auto-ontology-frontend failed its health check at "
                      "http://127.0.0.1:18101/api/health", result.stderr)
        for secret in ["synthetic-db-password", "synthetic-bearer-token", "synthetic-url-password"]:
            self.assertNotIn(secret, result.stdout + result.stderr)
        self.assertNotIn("DEVFLOW_BASE_URL=", result.stdout)
        self.assertTrue(any(call[-3:] == ["logs", "--tail", "80"] for call in calls))
        print("Health timeout stderr (redacted):\n" + result.stderr)

    def test_health_timeout_withholds_partial_logs_when_collection_fails(self):
        result, calls = self.run_startup(logs_exit=1)
        self.assertEqual(result.returncode, 1)
        self.assertIn("service log collection failed", result.stderr)
        self.assertIn("::error::devflow: auto-ontology-frontend failed its health check at "
                      "http://127.0.0.1:18101/api/health", result.stderr)
        self.assertNotIn("frontend |", result.stdout + result.stderr)
        self.assertNotIn("synthetic-db-password", result.stdout + result.stderr)
        self.assertNotIn("synthetic-bearer-token", result.stdout + result.stderr)
        self.assertTrue(any("logs" in call for call in calls))

    def test_health_timeout_withholds_output_when_redaction_fails(self):
        result, _ = self.run_startup(redact_fails=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("::error::devflow: health check failed", result.stderr)
        self.assertIn("diagnostics withheld because redaction failed", result.stderr)
        self.assertNotIn("frontend |", result.stdout + result.stderr)
        for secret in ["synthetic-db-password", "synthetic-admin-password", "synthetic-bearer-token"]:
            self.assertNotIn(secret, result.stdout + result.stderr)
        self.assertNotIn("DEVFLOW_BASE_URL=", result.stdout)

    def test_healthy_startup_publishes_url_without_collecting_logs(self):
        result, calls = self.run_startup(status="200")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("DEVFLOW_BASE_URL=http://127.0.0.1:18101\n", result.stdout)
        self.assertIn("Ready: http://127.0.0.1:18101", result.stderr)
        self.assertNotIn("::error::", result.stderr)
        self.assertFalse(any("logs" in call for call in calls))
        print("Healthy startup stderr:\n" + result.stderr)

    def test_startup_still_rejects_non_200_health(self):
        for status in ["204", "302"]:
            with self.subTest(status=status):
                result, _ = self.run_startup(status=status)
                self.assertEqual(result.returncode, 1)
                self.assertIn("failed its health check", result.stderr)
                self.assertNotIn("DEVFLOW_BASE_URL=", result.stdout)

    def test_startup_still_rejects_image_revision_and_binding_mismatches(self):
        for options, error in [({"image": "other-image"}, "service image/revision mismatch"),
                               ({"revision": "other-revision"}, "service image/revision mismatch"),
                               ({"binding": "0.0.0.0:18101"}, "expected loopback binding")]:
            with self.subTest(options=options):
                result, calls = self.run_startup(status="200", **options)
                self.assertEqual(result.returncode, 1)
                self.assertIn(error, result.stderr)
                self.assertNotIn("DEVFLOW_BASE_URL=", result.stdout)
                self.assertFalse(any("logs" in call for call in calls))

    def test_compose_pins_release_and_keeps_database_private(self):
        compose = (ROOT / "deploy/compose.yml").read_text()
        overlay = (ROOT / "deploy/compose.local.yml").read_text()
        self.assertIn("nvcr.io/nvidia/auto-ontology:1.4.0@sha256:"
                      "b0e6fb80a03f82cb01f38c8222d6f09b6785ee547d5c513f0188bb74ea44080c", overlay)
        for service in ("frontend-migrate", "auto-ontology-frontend"):
            with self.subTest(service=service):
                block = re.search(rf"^  {service}: *\n((?:    .*\n?| *\n| *#.*\n)*)", overlay, re.M)
                self.assertIsNotNone(block, f"missing service {service}")
                self.assertIn("    image: ${DEVFLOW_IMAGE:-auto-ontology-local:1.4.0}",
                              block.group(1).splitlines())
        self.assertIn(f"#{UPSTREAM}:docker-compose.yml", compose)
        self.assertIn("127.0.0.1:${DEVFLOW_PORT:-18101}:3000", overlay)
        self.assertEqual(overlay.count("ports: !reset []"), 4)
        self.assertEqual(overlay.count("container_name: !reset null"), 7)
        self.assertIn("profiles: [disabled]", overlay)
        self.assertNotIn("external: true", overlay)
        self.assertNotIn("DATABASE_URL", overlay)
        self.assertIn('CONNECTION_STRINGS: ""', overlay)

    def test_image_preserves_upstream_and_does_not_copy_private_files(self):
        dockerfile = (ROOT / "Dockerfile").read_text()
        self.assertIn("FROM nvcr.io/nvidia/auto-ontology-frontend:1.4.0@sha256:"
                      "87f3213516b3d77928136523ee92afe1044567ffae0e8573efc894e6f7e494dc", dockerfile.splitlines())
        self.assertIn("org.opencontainers.image.revision", dockerfile)
        self.assertNotIn("COPY .", dockerfile)
        patterns = (ROOT / ".dockerignore").read_text().splitlines()
        self.assertEqual(patterns[0], "**")
        # Docker uses last-match wins. Synthetic secret paths must stay excluded.
        for path in ["deploy/.env", ".git/config", ".aws/credentials", "dump.sql", "private/key.pem"]:
            included = True
            for pattern in patterns:
                if pattern and not pattern.startswith("#"):
                    negated = pattern.startswith("!")
                    if fnmatch.fnmatch(path, pattern.lstrip("!")):
                        included = negated
            self.assertFalse(included, path)

    def test_example_contains_no_usable_credentials_or_remote_database(self):
        values = dict(line.split("=", 1) for line in
                      (ROOT / "deploy/.env.example").read_text().splitlines()
                      if line and not line.startswith("#"))
        for key in ["POSTGRES_PASSWORD", "AUTO_ONTOLOGY_ADMIN_PASSWORD", "AUTH_SECRET"]:
            self.assertEqual(values[key], "", key)
        self.assertNotIn("DATABASE_URL", values)
        self.assertNotIn("CONNECTION_STRINGS", values)
        self.assertFalse(any("API_KEY" in key for key in values))


def lint():
    for path in ROOT.rglob("*.py"):
        if ".git" not in path.parts:
            ast.parse(path.read_text(), filename=str(path))
    for path in (ROOT / ".devflow").glob("*.sh"):
        subprocess.run(["bash", "-n", str(path)], check=True)
    print("PASS Python syntax and Bash syntax")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--lint", action="store_true")
    parser.add_argument("--junit")
    args = parser.parse_args()
    if args.lint:
        lint()
        return
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(InstallationContract)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if args.junit:
        report = ET.Element("testsuite", tests=str(result.testsRun),
                            failures=str(len(result.failures)), errors=str(len(result.errors)))
        failed = dict(result.failures + result.errors)
        for name in unittest.defaultTestLoader.getTestCaseNames(InstallationContract):
            case = InstallationContract(name)
            node = ET.SubElement(report, "testcase", name=name, classname=type(case).__name__)
            if case in failed:
                ET.SubElement(node, "failure").text = failed[case]
        ET.ElementTree(report).write(args.junit, encoding="unicode", xml_declaration=True)
    sys.exit(not result.wasSuccessful())


if __name__ == "__main__":
    main()
