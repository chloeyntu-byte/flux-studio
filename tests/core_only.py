"""For tests of the core alone: ``from core_only import setUpModule`` skips the module when structure packs are installed."""
from pathlib import Path
import unittest


def setUpModule():
    if any((Path(__file__).resolve().parents[1] / 'builtin_packs').glob('*/pack.json')):
        raise unittest.SkipTest('for a tree without installed structure packs (tests/test_editions.py runs it)')
