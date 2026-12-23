"""For tests of the core alone: ``from core_only import setUpModule`` skips the module when the packs are built in."""
from pathlib import Path
import unittest


def setUpModule():
    if (Path(__file__).resolve().parents[1] / 'builtin_packs').is_dir():
        raise unittest.SkipTest('for a tree without the built-in structure packs (tests/test_editions.py runs it)')
