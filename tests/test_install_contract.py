"""Offline checks for the public installation and build-context contract."""
import fnmatch
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
UPSTREAM = "25318762ed36b717b4d87a6826e09ea42fccef3f"


class InstallationContract(unittest.TestCase):
    def test_compose_pins_release_and_keeps_database_private(self):
        compose = (ROOT / "deploy/compose.yml").read_text()
        overlay = (ROOT / "deploy/compose.local.yml").read_text()
        self.assertIn(f"#{UPSTREAM}:docker-compose.yml", compose)
        self.assertIn("127.0.0.1:${AO_PORT:-18101}:3000", overlay)
        self.assertEqual(overlay.count("ports: !reset []"), 4)
        self.assertEqual(overlay.count("container_name: !reset null"), 7)
        self.assertIn('psql -h 127.0.0.1 -U ao_local -d ao_local', overlay)
        self.assertIn('pg17@sha256:b513c48566e4777cd3370451400000c78eda6a08131d68f4c31d4a76f27bd8fd', overlay)
        self.assertIn('1.3.0@sha256:20e1a20758b99aa51901aefb64e48191368d3d263ec067e5021c8ba5ff907c65', overlay)
        self.assertIn("profiles: [disabled]", overlay)
        self.assertNotIn("external: true", overlay)
        self.assertNotIn("DATABASE_URL", overlay)
        self.assertIn('CONNECTION_STRINGS: ""', overlay)

    def test_image_preserves_upstream_and_does_not_copy_private_files(self):
        dockerfile = (ROOT / "Dockerfile").read_text()
        self.assertIn("nvcr.io/nvidia/auto-ontology-frontend:1.3.0@sha256:9ccfccdcc52d8b20c2e6b27ec5af481d40efef4938f79de505705e2c8ee42247", dockerfile)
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
