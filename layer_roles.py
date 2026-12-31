"""PDK layer roles for the Flux contract layer (the roles files of a layout generator).

The layout generator keeps one roles file per PDK in the design system repository, ``data/layout_rules/<pdk>.roles.json``
(schema ``vco.layout_roles.v1``).  Its ``functional`` table names the layer uses; the entries that carry a
``flux_name`` are the Flux contract uses, and Flux uses exactly these names:

    top_thick  crossing  tap  ring  pgs  ground_route  leg_layers  leg_keepout_below

plus ``em_dep_keepout_margin_um`` (per layer role) and ``dielectrics``.  The layout generator also resolves them into the
top-level ``layer_rules`` block of interface.json (outside every hashed section)::

    {"pdk": "<pdk>", "roles_file": "data/layout_rules/<pdk>.roles.json", "roles_sha256": "...",
     "uses": {"top_thick": "M9", "crossing": "M8", "tap": "M7", "ring": "AP", "pgs": "M1", "ground_route": "M2",
              "leg_layers": "M9", "leg_keepout_below": ["M1", ..., "M7"]},
     "leg_keepout_below": ["M1", ..., "M7"],
     "em_dep_keepout_margin_um": {"M1": 1.0, ..., "M9": 3.0, "default": 2.0},
     "drc_overrides": []}

What Flux takes from it:

* assembly constraints (contract 13.2): legs on ``uses.leg_layers``, Passive keeps out of ``leg_keepout_below``
  under a leg footprint (``contract_constraints``);
* the EM-dependency keep-out margins (``keepout_margins``);
* the layer defaults of an anchored technology (``technology_with_roles``: body = top_thick, crossing, tap, ring,
  pgs, ground_route).

Without a ``layer_rules`` block / roles file every caller keeps its former constants (a 9-metal stack), so an old interface
gives exactly the former assembly, geometry and hashes.  For that stack the roles file resolves to the same values as
those constants, so its interface with the block hashes bit for bit as one without it.
"""
import copy
import hashlib
import json
import os
from pathlib import Path

ROLES_SCHEMA = 'vco.layout_roles.v1'
# The Flux contract uses (the generator's functional[*].flux_name), in this order.
USES = ('top_thick', 'crossing', 'tap', 'ring', 'pgs', 'ground_route', 'leg_layers', 'leg_keepout_below')
# Flux design layer roles fed by the uses (design['layers'] keys); top_thick is the winding body.
DESIGN_ROLES = {'top_thick': 'body', 'crossing': 'crossing', 'tap': 'tap', 'ring': 'ring', 'pgs': 'pgs',
                'ground_route': 'ground_route'}
# Environment variable naming the VCO design system checkout (roles_file paths are relative to it).
DS_ROOT_ENV = 'FLUX_DS_ROOT'


class LayerRolesError(ValueError):
    pass


# ------------------------------------------------------------------ roles file
def load(path):
    """A roles file (``vco.layout_roles.v1``) as a dict, with ``_path`` and ``_sha256`` of the bytes read."""
    data = Path(path).read_bytes()
    roles = json.loads(data.decode('utf-8'))
    if not isinstance(roles, dict) or roles.get('schema') != ROLES_SCHEMA:
        raise LayerRolesError('%s is not a %s roles file.' % (path, ROLES_SCHEMA))
    roles['_path'] = str(path)
    roles['_sha256'] = hashlib.sha256(data).hexdigest()
    return roles


def _val(field):
    return field.get('value') if isinstance(field, dict) and 'value' in field else field


def _metal_count(roles):
    return int(_val(roles['metal_count']))


def _canonical_role(roles, role):
    n = _metal_count(roles)
    if role == 'top':
        return 'metal%d' % n
    if isinstance(role, str) and role.startswith('top-') and role[4:].isdigit():
        return 'metal%d' % (n - int(role[4:]))
    ent = (roles.get('layers') or {}).get(role)
    if isinstance(ent, dict) and ent.get('alias_of'):
        return _canonical_role(roles, ent['alias_of'])
    return role


def _name(roles, role):
    """Layer name of a stack role (metalK, top, top-K, pad, aliases); None when the PDK has no such layer."""
    ent = (roles.get('layers') or {}).get(_canonical_role(roles, role))
    if not isinstance(ent, dict) or ent.get('absent') or not ent.get('name'):
        return None
    return ent['name']


def _metals(roles):
    """Metal names bottom -> top, the pad metal last when the PDK has one."""
    out = [_name(roles, 'metal%d' % k) for k in range(1, _metal_count(roles) + 1)]
    pad = _name(roles, 'pad')
    return out + ([pad] if pad else [])


def _resolve_one(roles, role, use):
    name = _name(roles, role)
    if name is None:
        raise LayerRolesError('%s roles: use %s -> role %s is not a layer of the PDK.' % (roles.get('pdk'), use, role))
    return name


def resolve(roles):
    """The Flux view of a roles file, in the form of interface.json ``layer_rules`` (without roles_file / sha):
    ``{pdk, uses, leg_keepout_below, em_dep_keepout_margin_um}``.  Ranged uses (leg_keepout_below) run over the
    metal stack from role[0] to role[1] without the layers of ``exclude_uses`` (as the generator's range rule does)."""
    functional = roles.get('functional') or {}
    metals = _metals(roles)
    uses = {}
    for use, ent in functional.items():
        if use.startswith('_') or not isinstance(ent, dict) or not ent.get('flux_name'):
            continue
        role = ent.get('role')
        if role is None:
            uses[ent['flux_name']] = None
        elif ent.get('range'):
            lo, hi = role
            a, b = metals.index(_resolve_one(roles, lo, use)), metals.index(_resolve_one(roles, hi, use))
            drop = set()
            for other in ent.get('exclude_uses') or ():
                r = (functional.get(other) or {}).get('role') if isinstance(functional.get(other), dict) else functional.get(other)
                if r is not None and not isinstance(r, list):
                    drop.add(_resolve_one(roles, r, other))
            uses[ent['flux_name']] = [m for m in metals[min(a, b):max(a, b) + 1] if m not in drop]
        elif isinstance(role, list):
            uses[ent['flux_name']] = [_resolve_one(roles, r, use) for r in role]
        else:
            uses[ent['flux_name']] = _resolve_one(roles, role, use)
    margin = None
    table = _val(roles.get('em_dep_keepout_margin_um'))
    if isinstance(table, dict):
        margin = {(role if role == 'default' else _resolve_one(roles, role, 'em_dep_keepout_margin_um')): float(um)
                  for role, um in table.items()}
    keepout = uses.get('leg_keepout_below')
    return {'pdk': roles.get('pdk'), 'uses': uses,
            'leg_keepout_below': list(keepout) if isinstance(keepout, list) else keepout,
            'em_dep_keepout_margin_um': margin}


def roles_path(layer_rules, ds_root=None):
    """Path of the roles file an interface ``layer_rules`` block names: ``roles_file`` under ``ds_root`` (else the
    FLUX_DS_ROOT environment variable); None when neither gives a root or the block names no file."""
    rel = (layer_rules or {}).get('roles_file')
    root = ds_root or os.environ.get(DS_ROOT_ENV)
    if not rel or not root:
        return None
    return Path(root) / rel


def roles_for_interface(iface, ds_root=None, check_sha=True):
    """The roles file of an interface (its top-level ``layer_rules.roles_file`` under the DS root), or None when the
    file has no layer_rules / no root is known.  ``check_sha``: the file must match ``layer_rules.roles_sha256``."""
    block = (iface or {}).get('layer_rules')
    path = roles_path(block, ds_root)
    if path is None:
        return None
    roles = load(path)
    want = (block or {}).get('roles_sha256')
    if check_sha and want and want != roles['_sha256']:
        raise LayerRolesError('Roles file %s changed since the layout generator wrote the interface (sha256 %s, interface %s).'
                              % (path, roles['_sha256'][:12], want[:12]))
    return roles


# ------------------------------------------------------------------ contract values
def _as_list(value):
    if value is None:
        return None
    return [value] if isinstance(value, str) else list(value)


def contract_constraints(layer_rules):
    """Assembly constraints (contract 13.2) from an interface ``layer_rules`` block (or a resolved roles file):
    ``{leg_layers, leg_shadow_layers}``; empty without a block, so the caller falls back to the technology contract_roles."""
    if not isinstance(layer_rules, dict):
        return {}
    out = {}
    legs = _as_list((layer_rules.get('uses') or {}).get('leg_layers'))
    if legs:
        out['leg_layers'] = legs
    below = layer_rules.get('leg_keepout_below')
    if below is None:
        below = (layer_rules.get('uses') or {}).get('leg_keepout_below')
    if below is not None:
        out['leg_shadow_layers'] = _as_list(below)
    return out


def technology_constraints(tech):
    """``{leg_layers, leg_shadow_layers}`` from a technology's ``contract_roles`` (``leg_layers`` / ``leg_keepout_below``);
    empty when it declares none."""
    roles = (tech or {}).get('contract_roles') if isinstance(tech, dict) else None
    return contract_constraints({'uses': roles}) if isinstance(roles, dict) else {}


def keepout_margins(layer_rules, table, default):
    """``(table, default)`` of the EM-dependency keep-out margin: the block's ``em_dep_keepout_margin_um`` (its
    ``default`` entry, else ``default``) when the block has one, else the given ``table`` / ``default`` (the former
    constants).  The returned table has no ``default`` key."""
    given = (layer_rules or {}).get('em_dep_keepout_margin_um') if isinstance(layer_rules, dict) else None
    if not isinstance(given, dict) or not given:
        return table, default
    rows = {k: float(v) for k, v in given.items() if k != 'default'}
    return rows, float(given.get('default', default))


def ground_route(layer_rules, fallback='M2'):
    """The ground-route metal (PGS_GND lead) of the block, else ``fallback``."""
    value = ((layer_rules or {}).get('uses') or {}).get('ground_route') if isinstance(layer_rules, dict) else None
    return value or fallback


# ------------------------------------------------------------------ technology
def technology_with_roles(tech, roles):
    """A copy of ``tech`` whose ``contract_roles`` (top_thick, crossing, tap, ring, pgs, ground_route, leg_layers,
    leg_keepout_below; the first six feed the layer defaults) come from a roles file (path, loaded file or resolved ``layer_rules`` block), replacing any the technology file carries.

    ``contract_anchor`` (the thick winding metal) is set to top_thick when the technology has none and the plain
    stack would not put the windings there (e.g. a six-metal stack whose top metal M6 is the thick one); a stack whose plain
    convention already has top_thick second from the top (M9 under AP) stays on the plain defaults.  A technology file's own
    ``contract_anchor`` / ``contract_roles`` stay the fallback when no roles file is given."""
    if isinstance(roles, (str, Path)):
        roles = load(roles)
    block = resolve(roles) if isinstance(roles, dict) and roles.get('schema') == ROLES_SCHEMA else roles
    uses = (block or {}).get('uses') or {}
    out = copy.deepcopy(tech)
    contract = {use: uses[use] for use in DESIGN_ROLES if isinstance(uses.get(use), str)}
    check = dict(contract)
    for use in ('leg_layers', 'leg_keepout_below'):
        if uses.get(use) is not None:
            contract[use] = copy.deepcopy(uses[use])
    if not contract.get('top_thick'):
        raise LayerRolesError('The roles give no top_thick layer.')
    names = [item['name'] for item in sorted(out.get('layers') or [], key=lambda item: item.get('order', 0))]
    missing = sorted({v for v in check.values() if v not in names})
    if missing:
        raise LayerRolesError('Roles layers %s are not in the technology (%s).' % (', '.join(missing), ', '.join(names)))
    out['contract_roles'] = contract
    if not out.get('contract_anchor'):
        plain_body = names[-min(2, len(names))] if names else None
        if plain_body != contract['top_thick']:
            out['contract_anchor'] = contract['top_thick']
    return out
