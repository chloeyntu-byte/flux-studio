"""Optional data of an installation: edition_data.json beside this file, {} without it.

It holds values that depend on particular processes (name patterns, default rules).  Code reads what is there and
has a neutral behaviour for what is not.
"""
import json
from pathlib import Path

DATA_FILE = Path(__file__).resolve().parent / 'edition_data.json'


def get(key):
    """A copy of one entry, or None without the file or the entry."""
    try:
        data = json.loads(DATA_FILE.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    return data.get(key)
