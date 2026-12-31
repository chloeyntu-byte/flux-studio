"""Structure packs written for this Flux (structure_packs.py, structure-pack API 2).

Each subfolder is a pack.  A structure pack registers one structure: its model definition, geometry builder,
passive-registry data and the structure rules the core dispatches to (structure_rules.py); a pack whose manifest names no
structure only holds what others need (``requires``).  Installed ones load on first use, always, in ``ORDER``:
the ``order`` of their manifests (pack.json) is the catalog order (flux_api.catalog / catalog_sha256 depend on it);
external packs (packs/, FLUX_PACKS) follow.  The differential inductor is part of every tree (differential_pack.py) and
has its place in the same order.  ``flux_cli.py packs install`` / ``remove`` add and remove them (pack_store.py).
"""
import json
from pathlib import Path

CORE_ORDER = {'differential_inductor': 20}


def _order():
    rows = [(order, name) for name, order in CORE_ORDER.items()]
    for manifest in Path(__file__).resolve().parent.glob('*/pack.json'):
        data = json.loads(manifest.read_text(encoding='utf-8'))
        if (data.get('provides') or {}).get('structures', [manifest.parent.name]):
            rows.append((int(data.get('order', 1000)), manifest.parent.name))
    return tuple(name for _order_, name in sorted(rows))


ORDER = _order()
