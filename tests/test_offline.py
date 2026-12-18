"""Run discovery in separate interpreters so module caches cannot hide omissions."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]/'scripts'
sys.path.insert(0, str(SCRIPTS))
import offline


class Discovery(unittest.TestCase):
    def test_required_identities_present(self):
        suite = unittest.TestLoader().discover(str(SCRIPTS.parent/'tests'))
        self.assertTrue(offline.covered(SCRIPTS.parent/'tests', list(offline.cases(suite))))

    def test_rejects_missing_release_and_verify_cases(self):
        directory = SCRIPTS.parent/'tests'
        tests = list(offline.cases(unittest.TestLoader().discover(str(directory))))
        for case in tests:
            if case.__class__.__module__ in ('test_ao_release', 'test_ao_verify'):
                with self.subTest(missing=case.id()):
                    remaining = [other for other in tests if other is not case]
                    self.assertFalse(offline.covered(directory, remaining))

    def test_discovery_rejects_missing_empty_failed_and_skipped(self):
        cmd = [sys.executable, '-B', '-c', f'import sys;sys.path.insert(0,{str(SCRIPTS)!r});import offline;from pathlib import Path;sys.exit(offline.check(Path.cwd()))']
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def code():
                return subprocess.run(cmd, cwd=root, capture_output=True, timeout=20).returncode
            self.assertNotEqual(code(), 0)
            for name in sorted(offline.REQUIRED):
                module, cls, method = name.split('.')
                path = root/(module+'.py')
                with path.open('a') as f:
                    if not path.stat().st_size:
                        f.write(f'import unittest\nclass {cls}(unittest.TestCase):\n')
                    f.write(f' def {method}(self): pass\n')
            self.assertEqual(code(), 0)
            original = path.read_text()
            for change in [original.replace(method, 'test_substitute'), '',
                           original.replace('pass', "self.skipTest('synthetic')"),
                           original.replace('pass', 'self.fail()')]:
                path.write_text(change)
                self.assertNotEqual(code(), 0)
            path.write_text(original)
            (root/'test_extra.py').touch()
            self.assertNotEqual(code(), 0)
            path.unlink()
            self.assertNotEqual(code(), 0)
