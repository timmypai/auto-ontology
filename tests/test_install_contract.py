"""Offline checks for the public installation and build-context contract."""

import argparse
import ast
import fnmatch
import pathlib
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parents[1]
UPSTREAM = "25318762ed36b717b4d87a6826e09ea42fccef3f"


class InstallationContract(unittest.TestCase):
    def test_compose_pins_release_and_keeps_database_private(self):
        compose = (ROOT / "deploy/compose.yml").read_text()
        overlay = (ROOT / "deploy/compose.local.yml").read_text()
        self.assertIn(f"#{UPSTREAM}:docker-compose.yml", compose)
        self.assertIn("127.0.0.1:${DEVFLOW_PORT:-18101}:3000", overlay)
        self.assertEqual(overlay.count("ports: !reset []"), 3)
        self.assertEqual(overlay.count("container_name: !reset null"), 7)
        self.assertIn("profiles: [disabled]", overlay)
        self.assertNotIn("external: true", overlay)
        self.assertNotIn("DATABASE_URL", overlay)
        self.assertIn('CONNECTION_STRINGS: ""', overlay)

    def test_image_preserves_upstream_and_does_not_copy_private_files(self):
        dockerfile = (ROOT / "Dockerfile").read_text()
        self.assertIn("nvcr.io/nvidia/auto-ontology-frontend:1.3.0@sha256:", dockerfile)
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
