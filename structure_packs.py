"""Structure packs: the winding structures Flux draws, registered at start-up.

The core (structures.py, geometry.py, leg_gaps.py, flux_form.py, flux_api.py, ...) holds the workflow and the
shared engine; every structure is registered by a *structure pack*: a Python package or file that defines
``register(flux)`` and hands the core its model definition, geometry builder, passive-registry data and structure
rules (structure_rules.py).

Built-in packs come first, in the order of ``builtin_packs.ORDER``: the differential inductor (differential_pack.py,
part of every tree) and the packs installed in builtin_packs/ (pack_store.py installs and removes them).  The order is
the catalog order (flux_api.catalog, catalog_sha256), so it never depends on the file system.

External packs follow: every entry of ``FLUX_PACKS`` (``os.pathsep``-separated; a pack file, a pack package
directory, or a directory of packs).  ``FLUX_PACKS_DISABLE=1`` skips the external packs (the built-in ones always
load).  An external pack that fails to load is reported and skipped; models it managed to register before failing
are removed again.  A built-in pack that fails to load is an installation error and raises.

Packs load once per process, on the first read of a model registry or rule table (structure_rules.packs_ready).
"""
import hashlib
import importlib
import importlib.util
import os
from pathlib import Path
import re
import sys
import threading
import traceback

API_VERSION = 2
SUPPORTED_API_VERSIONS = (1, 2)
PACK_DIR = Path(__file__).resolve().parent / 'packs'     # packs installed into the Flux folder
BUILTIN_PACKAGE = 'builtin_packs'
_LOCK = threading.RLock()
_STATE = {'loaded': False, 'packs': []}


# Module attributes and sys.modules entries added by external packs (API 2), so reset() can take them back.
_EXTENSIONS = []   # (module, name)
_MODULES = []      # names added to sys.modules
_BUILTIN_MODELS = []


class PackAPI(object):
    """The object handed to a pack's ``register(flux)``.

    API 1: ``register_model(definition, builder)`` -- a complete model with its own builder
    (``builder(parameters, layers, technology, variant)``, backend.register_model).
    API 2 adds ``register_structure(definition, builder, registry=None)`` -- a structure drawn after the shared
    parameter screening and TAP-lead resolution (``builder(result, layers, technology, model)``), optionally with
    its passive-class registry data -- plus ``extend(module, names)`` and ``provide_module(name, module)`` for
    names that existing callers look up on core modules, and ``register_rules(model, rules)`` for the structure
    rules the core dispatches to (structure_rules.py).
    """
    api_version = API_VERSION

    def __init__(self, path, builtin=False):
        import geometry
        import structures
        import technology
        self.screen_parameters = structures.screen_parameters
        self.builtin_definitions = structures.MODEL_DEFINITIONS
        self.build_builtin = structures.generate_model
        self.pack_path = Path(path)
        self.builtin = builtin
        self.geometry = geometry
        self.technology = technology
        self.registered = []

    def register_model(self, definition, builder):
        import backend
        backend.register_model(definition, builder)
        self.registered.append(definition['id'])

    def register_structure(self, definition, builder, registry=None):
        import passive_registry
        import structures
        if not self.builtin:
            import backend
            backend.validate_definition(definition)
        structures.register_structure(definition, builder)
        self.registered.append(definition['id'])
        if registry is not None:
            passive_registry.register_structure_data(definition['id'], registry)

    def register_rules(self, model, rules):
        import structure_rules
        if model not in self.registered:
            raise ValueError('Register the structure %r before its rules.' % (model,))
        structure_rules.register(model, rules)

    def extend(self, module, names):
        target = sys.modules.get(module) or importlib.import_module(module)
        for name, value in names.items():
            if name in target.__dict__:
                continue          # an earlier pack (or the core) already provides it
            if not self.builtin:
                _EXTENSIONS.append((target, name))
            setattr(target, name, value)

    def provide_module(self, name, module):
        if name not in sys.modules:
            sys.modules[name] = module
            if not self.builtin:
                _MODULES.append(name)


def builtin_order():
    """Names of the built-in packs in catalog order."""
    import builtin_packs
    return tuple(builtin_packs.ORDER)


def search_paths(environ=None):
    environ = os.environ if environ is None else environ
    paths = [Path(item).expanduser() for item in environ.get('FLUX_PACKS', '').split(os.pathsep) if item.strip()]
    paths.append(PACK_DIR)
    return paths


def _is_package(path):
    return path.is_dir() and (path / '__init__.py').is_file()


def discover(environ=None, problems=None):
    """External pack locations (files or package directories), de-duplicated.

    An unreadable search location is skipped; when ``problems`` is a list a report entry is appended for it.
    """
    found, seen = [], set()
    for root in search_paths(environ):
        try:
            if root.is_file() and root.suffix == '.py':
                candidates = [root]
            elif _is_package(root):
                candidates = [root]
            elif root.is_dir():
                candidates = sorted(item for item in root.iterdir()
                                    if not item.name.startswith(('_', '.')) and
                                    ((item.is_file() and item.suffix == '.py') or _is_package(item)))
                # a root shared with other tools (<root>/<kind>/<name>/): only the kind Flux loads
                shared = root / 'passive'
                if shared.is_dir() and not _is_package(shared):
                    candidates += sorted(item for item in shared.iterdir() if _is_package(item))
            else:
                continue
        except OSError as exc:
            if problems is not None:
                problems.append({'name': root.name or str(root), 'source': root.name, 'version': None,
                                 'models': [], 'builtin': False,
                                 'error': _public_error('%s: %s' % (type(exc).__name__, exc)),
                                 'error_detail': '%s: %s' % (type(exc).__name__, exc)})
            continue
        for item in candidates:
            key = item.resolve()
            if key not in seen:
                seen.add(key)
                found.append(item)
    return found


_PATH = re.compile(r'(?<![\w.])(?:[A-Za-z]:)?(?:[\\/][^\\/\s\'"]+){2,}[\\/]?')


def _public_error(text):
    """Error text for reports: absolute paths are reduced to their last part."""
    def short(match):
        parts = [part for part in re.split(r'[\\/]', match.group(0)) if part]
        return '.../' + parts[-1] if parts else '...'
    return _PATH.sub(short, str(text))


def _module_name(path):
    slug = re.sub(r'\W', '_', path.stem if path.is_file() else path.name)
    digest = hashlib.sha1(str(path.resolve()).encode('utf-8')).hexdigest()[:8]
    return 'flux_pack_%s_%s' % (slug, digest)


def _register(module, api, entry):
    entry['name'] = str(getattr(module, 'PACK_NAME', entry['name']))
    entry['version'] = getattr(module, 'PACK_VERSION', None)
    required = getattr(module, 'FLUX_PACK_API', 1)
    if required not in SUPPORTED_API_VERSIONS:
        raise ImportError('Pack needs structure-pack API %r; this Flux provides %r.' % (required, API_VERSION))
    register = getattr(module, 'register', None)
    if not callable(register):
        raise ImportError('Pack does not define register(flux).')
    register(api)
    if not api.registered:
        raise ValueError('Pack registered no models.')
    entry['models'] = list(api.registered)


def _unmet(folder):
    """What the manifest of a pack folder requires and this tree does not have, as a text ('' for nothing)."""
    import pack_store
    if not (Path(folder) / pack_store.MANIFEST).is_file():
        return ''
    missing = pack_store.unmet(pack_store.read_manifest(folder), pack_store.versions(pack_store.installed(problems=[])))
    return 'needs ' + '; '.join(missing) if missing else ''


def load_builtin(name):
    """Import a built-in pack and run its ``register(flux)``: errors raise, but a pack that needs another one which is
    not installed is reported and passed over, so that the rest of Flux works."""
    missing = '' if name == 'differential_inductor' else _unmet(Path(__file__).resolve().parent / BUILTIN_PACKAGE / name)
    if missing:
        return {'name': name, 'source': '%s/%s' % (BUILTIN_PACKAGE, name), 'version': None, 'models': [],
                'error': missing, 'builtin': True}
    module = importlib.import_module('differential_pack' if name == 'differential_inductor' else
                                     '%s.%s' % (BUILTIN_PACKAGE, name))
    entry = {'name': name, 'source': '%s/%s' % (BUILTIN_PACKAGE, name), 'version': None, 'models': [],
             'error': None, 'builtin': True}
    api = PackAPI(Path(module.__file__).parent, builtin=True)
    _register(module, api, entry)
    _BUILTIN_MODELS.extend(api.registered)
    return entry


def load_pack(path):
    """Import one external pack and run its ``register(flux)``; returns a report dict (never raises)."""
    path = Path(path)
    entry = {'name': path.stem if path.is_file() else path.name, 'source': path.name,
             'version': None, 'models': [], 'error': None, 'builtin': False}
    api = None
    name = _module_name(path)
    try:
        missing = _unmet(path)
        if missing:
            raise ImportError(missing)
        if path.is_file():
            spec = importlib.util.spec_from_file_location(name, str(path))
        else:
            spec = importlib.util.spec_from_file_location(name, str(path / '__init__.py'),
                                                          submodule_search_locations=[str(path)])
        if spec is None or spec.loader is None:
            raise ImportError('Not an importable Python pack.')
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        api = PackAPI(path)
        _register(module, api, entry)
    except Exception as exc:
        for model in (api.registered if api else []):
            _unregister(model)
        sys.modules.pop(name, None)
        entry['error_detail'] = '%s: %s' % (type(exc).__name__, exc)
        entry['error'] = _public_error(entry['error_detail'])
        entry['traceback'] = traceback.format_exc(limit=4)
        entry['models'] = []
    return entry


def _unregister(model):
    import backend
    import passive_registry
    import structure_rules
    import structures
    if model in _BUILTIN_MODELS:
        return
    structure_rules.unregister(model)
    backend.unregister_model(model)
    structures.unregister_structure(model)
    passive_registry.unregister_structure_data(model)


def ensure_loaded(environ=None):
    """Load the built-in packs (fixed order), then every external pack, exactly once per process."""
    with _LOCK:
        if _STATE['loaded']:
            return _STATE['packs']
        _STATE['loaded'] = True
        try:
            for name in builtin_order():
                if not any(entry.get('builtin') and entry['name'] == name for entry in _STATE['packs']):
                    _STATE['packs'].append(load_builtin(name))
        except Exception:
            _STATE['loaded'] = False
            raise
        environ = os.environ if environ is None else environ
        if environ.get('FLUX_PACKS_DISABLE', '').strip() not in ('', '0'):
            return _STATE['packs']
        problems = []
        for path in discover(environ, problems):
            _STATE['packs'].append(load_pack(path))
        _STATE['packs'].extend(problems)
        return _STATE['packs']


def report(builtin=False):
    """Public summary of the external packs (no tracebacks, no absolute paths) and of a built-in one that could not be
    loaded.  ``builtin=True`` lists all built-in packs and marks every entry with ``builtin``."""
    keys = ('name', 'source', 'version', 'models', 'error') + (('builtin',) if builtin else ())
    return [{key: entry[key] for key in keys} for entry in _STATE['packs']
            if builtin or entry['error'] or not entry.get('builtin')]


def reset():
    """Forget the external packs and their models (used by tests); the built-in packs stay registered."""
    with _LOCK:
        for entry in _STATE['packs']:
            if entry.get('builtin'):
                continue
            for model in entry.get('models', []):
                _unregister(model)
        while _EXTENSIONS:
            target, name = _EXTENSIONS.pop()
            if name in target.__dict__:
                delattr(target, name)
        while _MODULES:
            sys.modules.pop(_MODULES.pop(), None)
        _STATE['packs'] = [entry for entry in _STATE['packs'] if entry.get('builtin')]
        _STATE['loaded'] = False
