"""Rules of the structures that structure packs register: hooks per model and additions to core tables.

The core holds no structure of its own: the structures Flux ships are structure packs (the built-in ones, loaded in
a fixed order on first use) and an external pack (FLUX_PACKS) adds more the same way.  Everything a structure needs beyond its
geometry builder -- option combination checks, inferred parameters, TAP metal use, symmetry, catalog facts, form
text, port layouts, exit sides of TAP leads, default metals -- is registered here by its pack
(``PackAPI.register_rules(model, rules)``) and removed again with the model (structure_packs.reset(), external
packs only).

``rules`` is a dict with two optional keys:

* ``hooks``: {name: value} looked up per model by the core (``hook(model, name)``); the names the core asks for
  are listed in docs/STRUCTURE_PACKS.md.  A model without a hook gets the core's neutral answer.
* ``tables``: {'module.ATTRIBUTE': addition} merged into a core table while the model is registered.  A dict is
  updated with the addition (``{'before': key, 'items': {...}}``: the items go in front of the core key ``key``,
  so a catalog keeps its key order); a list or tuple gets the addition's items first, then the core items it does not
  already hold (an addition ``{'rank': n, 'items': [...]}`` orders the additions of several packs by rank, else
  rank 0 in registration order).  Every touched table is rebuilt from its core content whenever the registered
  set changes.
"""
import copy
import importlib
import sys

_RULES = {}          # model -> {'hooks': {...}, 'tables': {...}} in registration order
_BASE = {}           # 'module.ATTRIBUTE' -> core content (deep copy taken the first time a pack touches it)


def _resolve(key):
    module, attribute = key.rsplit('.', 1)
    return sys.modules.get(module) or importlib.import_module(module), attribute


def _placed(item):
    """(items, anchor) of a dict addition: ``{'before': key, 'items': {...}}`` puts its items in front of the core
    key ``key`` (the catalog keeps its key order); any other dict is appended (``anchor`` None)."""
    if isinstance(item, dict) and set(item) == {'before', 'items'} and isinstance(item['items'], dict):
        return item['items'], item['before']
    return item, None


def _merged(base, additions):
    if isinstance(base, dict):
        out = copy.deepcopy(base)
        for addition in additions:
            items, anchor = _placed(addition)
            if anchor in out:
                rebuilt = {}
                for key, value in out.items():
                    if key == anchor:
                        rebuilt.update(copy.deepcopy(items))
                    if key not in items:
                        rebuilt[key] = value
                out = rebuilt
            else:
                out.update(copy.deepcopy(items))
        return out
    items = []
    ranked = [(addition.get('rank', 0), index, addition['items']) if isinstance(addition, dict) else (0, index, addition)
              for index, addition in enumerate(additions)]
    for unused, unused_index, item in sorted(ranked, key=lambda entry: entry[:2]):
        items += [copy.deepcopy(value) for value in item if value not in items]
    items += [copy.deepcopy(value) for value in base if value not in items]
    return tuple(items) if isinstance(base, tuple) else items


def _rebuild():
    for key in sorted(set(_BASE) | {name for rules in _RULES.values() for name in rules.get('tables', {})}):
        module, attribute = _resolve(key)
        if key not in _BASE:
            _BASE[key] = copy.deepcopy(getattr(module, attribute))
        merged = _merged(_BASE[key], [rules['tables'][key] for rules in _RULES.values() if key in rules.get('tables', {})])
        current = getattr(module, attribute)
        if isinstance(current, dict) and isinstance(merged, dict):
            current.clear()
            current.update(merged)          # same object: callers holding a reference see the change
        elif isinstance(current, list) and isinstance(merged, list):
            current[:] = merged
        else:
            setattr(module, attribute, merged)


def register(model, rules):
    """Add the rules of a pack structure (replaces earlier rules of the same model)."""
    rules = dict(rules or {})
    unknown = set(rules) - {'hooks', 'tables'}
    if unknown:
        raise ValueError('Unknown rule sections: %s.' % ', '.join(sorted(unknown)))
    _RULES[model] = {'hooks': dict(rules.get('hooks') or {}), 'tables': dict(rules.get('tables') or {})}
    _rebuild()


def unregister(model):
    if _RULES.pop(model, None) is not None:
        _rebuild()


def registered():
    return list(_RULES)


def packs_ready():
    """Load the structure packs once, before any model registry or rule table is read (cheap after the first call;
    re-entrant while the packs are loading).  Every read of the core registries goes through here."""
    import structure_packs
    if not structure_packs._STATE['loaded']:
        structure_packs.ensure_loaded()


class LazyDict(dict):
    """A core registry / rule table: the first read loads the structure packs, so a rule asked for before the model
    list (a preset loaded first, an import, a migration) gets the same answer as later."""

    def __getitem__(self, key):
        packs_ready()
        return dict.__getitem__(self, key)

    def get(self, key, default=None):
        packs_ready()
        return dict.get(self, key, default)

    def __contains__(self, key):
        packs_ready()
        return dict.__contains__(self, key)

    def __iter__(self):
        packs_ready()
        return dict.__iter__(self)

    def __len__(self):
        packs_ready()
        return dict.__len__(self)

    def keys(self):
        packs_ready()
        return dict.keys(self)

    def values(self):
        packs_ready()
        return dict.values(self)

    def items(self):
        packs_ready()
        return dict.items(self)

    def copy(self):
        packs_ready()
        return dict(dict.items(self))


class LazyList(list):
    """The list counterpart of LazyDict (the model definitions)."""

    def __add__(self, other):
        packs_ready()
        return list(list.__iter__(self)) + list(other)

    def __radd__(self, other):
        packs_ready()
        return list(other) + list(list.__iter__(self))

    def __getitem__(self, index):
        packs_ready()
        return list.__getitem__(self, index)

    def __iter__(self):
        packs_ready()
        return list.__iter__(self)

    def __len__(self):
        packs_ready()
        return list.__len__(self)

    def __contains__(self, item):
        packs_ready()
        return list.__contains__(self, item)

    def __reversed__(self):
        packs_ready()
        return list.__reversed__(self)

    def index(self, *args):
        packs_ready()
        return list.index(self, *args)

    def copy(self):
        packs_ready()
        return list(list.__iter__(self))


def _ensure_packs():
    """Structure packs load on first use (structure_packs.ensure_loaded; a no-op once done or when disabled)."""
    import structure_packs
    structure_packs.ensure_loaded()


def _registered_model(model):
    """Registered now (no pack loading): a structure (structures._MODELS) or an API 1 model (backend.EXTRA_MODELS)."""
    import structures
    if dict.__contains__(structures._MODELS, model):
        return True
    backend = sys.modules.get('backend')
    return backend is not None and any(item.get('id') == model for item in backend.EXTRA_MODELS)


def known(model):
    """Whether ``model`` is a registered structure (built in, or added by a loaded pack): the low-level rule helpers
    answer nothing (False / empty) for any other id, like the public API's invalid_design."""
    if not isinstance(model, str):
        return False
    packs_ready()
    return _registered_model(model)


def hook(model, name, default=None):
    """The rule ``name`` a pack registered for ``model`` (``default`` when there is none).

    A model that is not registered yet makes the packs be discovered first (if that has not happened), so a rule
    asked for before the model list gets the same answer as later; a registered model without rules never loads
    anything."""
    if not isinstance(model, str):
        return default
    if model not in _RULES and not _registered_model(model):
        _ensure_packs()
    rules = _RULES.get(model)
    return rules['hooks'].get(name, default) if rules else default


def hooks(name):
    """[(model, value)] of every registered model that provides the rule ``name``."""
    _ensure_packs()
    return [(model, rules['hooks'][name]) for model, rules in _RULES.items() if name in rules['hooks']]


def lazy_extension(module_name, name):
    """Module ``__getattr__`` of a core module that structure packs extend: a name a pack installs there is
    found even before the packs were loaded by another call (the packs are discovered, then the name is looked
    up again).  Raises AttributeError when no loaded pack provides it."""
    if not name.startswith('__'):
        _ensure_packs()
        module = sys.modules.get(module_name)
        if module is not None and name in module.__dict__:
            return module.__dict__[name]
    raise AttributeError('module %r has no attribute %r' % (module_name, name))
