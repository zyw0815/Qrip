"""Discover backend regressions independently of their source-module location."""
import os
from pathlib import Path
import sys
import unittest
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def main():
    # Fixture HTTP children import the same local backend and patched streamrip.
    # Propagate these paths without depending on the invoking shell's PYTHONPATH.
    sources = [str(ROOT / 'python'), str(ROOT)]
    sys.path[:0] = sources
    os.environ['PYTHONPATH'] = os.pathsep.join(sources + ([os.environ['PYTHONPATH']] if os.environ.get('PYTHONPATH') else []))
    suite = unittest.defaultTestLoader.discover(str(ROOT / 'tests/backend'), pattern='test_*.py')
    if not suite.countTestCases():
        raise SystemExit('No backend tests discovered')
    return 0 if unittest.TextTestRunner().run(suite).wasSuccessful() else 1


if __name__ == '__main__':
    # Isolate lifecycle writes before discovery imports the app. Otherwise
    # the Windows installer smoke test sees an existing profile (#160).
    with TemporaryDirectory(prefix='qrip-test-profile-') as profile:
        if not os.environ.get('QRIP_DATA_DIR'):
            os.environ['QRIP_DATA_DIR'] = profile
        raise SystemExit(main())
