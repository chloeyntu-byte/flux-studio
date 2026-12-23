"""Hash rule and shared-ground form of the interface files, used where the vendored package of them is absent.

Section hash: sha256 of the canonical JSON of a section, with ``revision`` / ``hash`` dropped at its top level and
every float on the 0.005 um grid.
"""
import hashlib
import json

GRID = 0.005


def snap_tree(value):
    """Every float on the grid (3 decimals, no negative zero), recursively; ints, bools, strings and None unchanged,
    tuples become lists.  NaN and infinities raise."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float):
        return round(round(value / GRID) * GRID, 3) + 0.0
    if isinstance(value, dict):
        return {k: snap_tree(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [snap_tree(v) for v in value]
    return value


def canonical_tree(value):
    """The object that is serialised."""
    if isinstance(value, dict):
        value = {k: v for k, v in value.items() if k not in ('revision', 'hash')}
    return snap_tree(value)


def canonical(value):
    """Canonical JSON text of a section (the string that is hashed)."""
    return json.dumps(canonical_tree(value), sort_keys=True, separators=(',', ':'), default=str)


def section_hash(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def normalize_shared(groups):
    """None -> []; a list of lists of non-empty net names, each group deduplicated and sorted with at least two
    distinct names, groups sorted and deduplicated; anything else raises ValueError."""
    if groups is None:
        return []
    if not isinstance(groups, list):
        raise ValueError('shared ground conductors must be a list of net-name lists')
    out = set()
    for group in groups:
        if not isinstance(group, list) or not all(isinstance(n, str) and n for n in group):
            raise ValueError('shared ground conductor group %r must be a list of net names' % (group,))
        names = tuple(sorted(set(group)))
        if len(names) < 2:
            raise ValueError('shared ground conductor group %r needs at least two distinct nets' % (group,))
        out.add(names)
    return [list(g) for g in sorted(out)]
