"""Run all offline suites and reject missing, empty or skipped coverage."""
from pathlib import Path
import sys
import unittest

REQUIRED = {'test_install_contract': 9, 'test_adapter_diagnostics': 9, 'test_ao_ci': 1}


def cases(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from cases(item)
        else:
            yield item


def check(directory):
    suite = unittest.defaultTestLoader.discover(str(directory))
    tests = list(cases(suite))
    counts = {p.stem: 0 for p in directory.glob('test*.py')}
    for test in tests:
        name = test.__class__.__module__
        counts[name] = counts.get(name, 0) + 1
    if not tests or not all(counts.values()) or any(counts.get(m, 0) < n for m,n in REQUIRED.items()):
        print('Missing required offline coverage', file=sys.stderr); return 1
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return int(not result.wasSuccessful() or bool(result.skipped or result.expectedFailures) or result.testsRun != len(tests))


if __name__ == '__main__':
    sys.exit(check(Path(__file__).resolve().parents[1] / 'tests'))
