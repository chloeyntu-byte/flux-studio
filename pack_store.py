"""Install, remove, zip and verify packs: structures (structure_packs.py) and site solvers (em_solver.py).

A pack is a folder with a manifest ``pack.json`` (``vco.pack.v2``; the rules every tool shares are packkit's, contract
v1.6).  The folder has the pack's name, the pack id adds the kind: ``octagon`` -> ``octagon.passive``.

    builtin_packs/<name>/    kind passive, written for this Flux, loaded in the order of their manifests
    packs/<name>/            kind passive, any other structure pack
    solver_profiles/<name>/  kind solver: solver or submission profiles of a site (private to Flux)

What Flux reads beyond the shared fields:

    plugin.folder        where the pack goes in this tree (default: packs/, solver_profiles/ for a solver)
    provides.structures  the structure ids it registers; pack ids and structure ids are different things: designs,
                         campaigns and interface files name structures, never packs
    requires             packs it needs, e.g. the drawing rules several structures share
    api                  ``flux.structure_packs``: the structure-pack API it is written for

Install checks everything first, writes, then loads the pack in a fresh interpreter; when that fails the tree is put
back as it was.  Packs contain Python that runs inside Flux, so install asks for ``trust_code``.  Zips are packkit's;
a zip in the former format (``flux.pack.v1``) is converted while it is read.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

from _vendor.vco_shared import packkit

ROOT = Path(__file__).resolve().parent
SCHEMA, SCHEMA_V1 = packkit.SCHEMA, 'flux.pack.v1'
MANIFEST, SUMS = packkit.MANIFEST, packkit.SUMS
KINDS = ('passive', 'solver')                     # the kinds Flux loads
FOLDERS = dict(builtin_packs='passive', packs='passive', solver_profiles='solver')
DEFAULT_FOLDER = dict(passive='packs', solver='solver_profiles')
CORE = ('differential_inductor',)                 # part of every tree (differential_pack.py)
APIS = {'flux.structure_packs': '2.1', 'flux.solver_profiles': '1'}
MAX_BYTES = 64 * 1024 * 1024
PackError = packkit.PackError
_sha = packkit._sha


# ------------------------------------------------------------------------------------------------ what is installed
def read_manifest(folder):
    folder = Path(folder)
    try:
        data = json.loads((folder / MANIFEST).read_text(encoding='utf-8'))
    except FileNotFoundError:
        raise PackError('%s has no %s.' % (folder.name, MANIFEST))
    except ValueError as exc:
        raise PackError('%s/%s is not valid JSON: %s' % (folder.name, MANIFEST, exc))
    errors = _problems(data, folder)
    if errors:
        raise PackError('%s/%s: %s.' % (folder.name, MANIFEST, '; '.join(errors)))
    return data


def _problems(data, folder=None):
    """Problems of the manifest of a pack Flux loads, as texts."""
    errors = packkit.validate(data, folder)
    if errors:
        return errors
    if data['kind'] not in KINDS:
        return ['a pack of kind %s is not for Flux' % data['kind']]
    plugin = data.get('plugin') or {}
    home = plugin.get('folder', DEFAULT_FOLDER[data['kind']]) if isinstance(plugin, dict) else None
    if FOLDERS.get(home) != data['kind']:
        errors.append('a %s pack does not belong in %s/' % (data['kind'], home))
    structures = data['provides'].get('structures', [])
    if not isinstance(structures, list) or not all(isinstance(row, str) and row for row in structures):
        errors.append('provides.structures must be a list of structure ids')
    if isinstance(plugin, dict) and plugin.get('api') and plugin['api'] not in APIS:
        errors.append('written for %s, which this Flux does not have' % plugin['api'])
    elif isinstance(plugin, dict) and plugin.get('api') and not packkit.version_ok(APIS[plugin['api']], plugin.get('version')):
        errors.append('needs %s %s, this is %s' % (plugin['api'], plugin['version'], APIS[plugin['api']]))
    return errors + packkit.api_errors(data, APIS)


def _home(manifest):
    return '%s/%s' % ((manifest.get('plugin') or {}).get('folder', DEFAULT_FOLDER[manifest['kind']]), manifest['family'])


def installed(root=ROOT, problems=None):
    """{pack id: (folder relative to root, manifest)} of the packs with a manifest, structures in catalog order first.
    A broken manifest raises, or is reported in the list ``problems`` ({path, errors}) and passed over."""
    root, found = Path(root), []
    for parent in FOLDERS:
        for path in sorted((root / parent).glob('*/' + MANIFEST)):
            try:
                data = read_manifest(path.parent)
                if FOLDERS[parent] != data['kind']:
                    raise PackError('%s: a %s pack does not belong in %s/.' % (path.parent.name, data['kind'], parent))
            except PackError as exc:
                if problems is None:
                    raise
                problems.append(dict(path='%s/%s' % (parent, path.parent.name), errors=[str(exc)]))
                continue
            found.append((parent != 'builtin_packs', data['order'], data['id'], '%s/%s' % (parent, data['family']), data))
    result = {}
    for _late, _order, id, folder, data in sorted(found, key=lambda row: row[:3]):
        if id in result:
            raise PackError('Pack %s is installed twice: %s and %s.' % (id, result[id][0], folder))
        result[id] = (folder, data)
    return result


def versions(present):
    return {id: data['version'] for id, (_folder, data) in present.items()}


def unmet(manifest, have):
    """Texts for the ``requires`` rows that ``have`` ({pack id: version}) does not satisfy."""
    out = []
    for row in manifest.get('requires') or ():
        if row['id'] not in have:
            out.append('%s%s, which is not installed' % (row['id'], ' (%s)' % row['version'] if row.get('version') else ''))
        elif not packkit.version_ok(have[row['id']], row.get('version')):
            out.append('%s %s, but version %s is installed' % (row['id'], row['version'], have[row['id']]))
    return out


def _find(name, present):
    """The pack id for a pack id or a pack name."""
    if name in present:
        return name
    hits = [id for id, (_folder, data) in present.items() if data['family'] == name]
    if len(hits) > 1:
        raise PackError('%s is the name of several packs: %s.' % (name, ', '.join(hits)))
    if not hits:
        raise PackError('Pack %s is not installed. Installed: %s.' % (name, ', '.join(present) or 'none'))
    return hits[0]


def _is_core(name):
    return packkit.split_id(name)[0] in CORE


def structure_hint(structure, root=ROOT):
    """Why a structure is not there, in words for the user: the pack it needs and how to get it."""
    present = installed(root, [])
    for id, (_folder, data) in present.items():
        if structure in data['provides'].get('structures', ()):
            missing = unmet(data, versions(present))
            return ('Pack %s needs %s.' % (id, '; '.join(missing)) if missing else
                    'Pack %s is installed but did not load; see `flux_cli.py packs verify %s`.' % (id, id))
    if not re.match(r'[A-Za-z][A-Za-z0-9_]{0,63}\Z', str(structure)):
        return 'It is not the name of a structure.'
    return 'Pack %s is not installed; add it with `flux_cli.py packs install ZIP --trust-code`.' % packkit.pack_id(structure, 'passive')


# ------------------------------------------------------------------------------------------------ build
def _manifest_for(path):
    """The manifest of a pack without one: a single ``.py`` file or a package, installed into packs/<name>/."""
    source = path if path.is_file() else path / '__init__.py'
    if not source.is_file():
        raise PackError('%s is not a pack: a folder with %s or __init__.py, or a .py file.' % (path, MANIFEST))
    text = source.read_text(encoding='utf-8')
    name = re.sub(r'\W', '_', path.stem if path.is_file() else path.name)
    if not packkit._NAME.match(name):
        raise PackError('Rename %s: a pack name starts with a letter and has only letters, digits and _.' % path.name)
    version = re.search(r'^PACK_VERSION\s*=\s*[\'"]([^\'"]+)', text, re.M)
    return _new_manifest(name, 'passive', version.group(1) if version else '0', name)


def _new_manifest(name, kind, version, title, order=1000, folder=None, structures=None, requires=None):
    data = dict(schema=SCHEMA, id=packkit.pack_id(name, kind), kind=kind, family=name, name=dict(en=title), summary=dict(en=title),
                version=version, order=order, license='LicenseRef-unstated',
                provides={} if structures is None else dict(structures=structures))
    if folder:
        data['plugin'] = dict(folder=folder)
    if requires:
        data['requires'] = requires
    return data


def build_zip(target, out=None, with_requires=False, root=ROOT):
    """Zip a pack folder, a single-file structure pack or an installed pack by its id or name.  The same input gives the
    same bytes.  ``with_requires``: the installed packs it needs go into the same zip."""
    path, root = Path(target).expanduser().resolve(), Path(root).resolve()
    present = installed(root)
    if not path.exists():
        try:
            path = root / present[_find(str(target), present)][0]
        except PackError:
            raise PackError('%s does not exist and is not an installed pack.' % target)
    manifest = read_manifest(path) if (path / MANIFEST).is_file() else _manifest_for(path)
    rows, todo = [(path, manifest)], [manifest] if with_requires else []
    while todo:
        for need in todo.pop().get('requires') or ():
            if need['id'] not in present:
                raise PackError('%s is not installed, so it cannot go into the zip.' % need['id'])
            folder, data = present[need['id']]
            if all(data['id'] != other['id'] for _path, other in rows):
                rows.append((root / folder, data))
                todo.append(data)
    out = Path(out).expanduser() if out else Path.cwd() / ('%s-%s.zip' % (manifest['id'], manifest['version']))
    with tempfile.TemporaryDirectory(prefix='flux-pack-') as holder:
        folders = []
        for source, data in rows:
            copy = Path(holder) / data['kind'] / data['family']
            if source.is_file():
                copy.mkdir(parents=True)
                shutil.copyfile(str(source), str(copy / '__init__.py'))
            else:
                shutil.copytree(str(source), str(copy), ignore=shutil.ignore_patterns('__pycache__', '*.pyc', packkit.SUPPLEMENT))
            data = dict(data, files_sha256=packkit.file_manifest(copy))
            (copy / MANIFEST).write_text(json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + '\n', encoding='utf-8')
            folders.append(copy)
        done = packkit.build_zip(folders, out)
    return dict(done, ok=True, id=manifest['id'], version=manifest['version'], packs=[data['id'] for _path, data in rows])


# ------------------------------------------------------------------------------------------------ read a zip
def read_zip(path):
    """(packs, other packs): [(manifest, {path in the pack: bytes})] of the packs Flux loads, ids of the others."""
    path = Path(path).expanduser()
    try:
        with zipfile.ZipFile(str(path)) as archive:
            if sum(info.file_size for info in archive.infolist()) > MAX_BYTES:
                raise PackError('The pack is larger than %d MB.' % (MAX_BYTES // 1024 ** 2))
            former = [name for name in archive.namelist() if name.count('/') == 2 and name.endswith('/' + MANIFEST)
                      and name.split('/')[0] in FOLDERS]
        if former:
            return _convert_v1(path, former), []
        found = packkit.read_zip(path)
    except FileNotFoundError:
        raise PackError('%s does not exist.' % path)
    except zipfile.BadZipFile as exc:
        raise PackError('%s is not a readable zip: %s' % (path.name, exc))
    except PackError as exc:
        raise PackError('%s: %s' % (path.name, exc))
    packs, others = [], []
    for row in found:
        manifest = row['manifest'] if isinstance(row['manifest'], dict) else {}
        if not row['errors'] and manifest['kind'] not in KINDS:
            others.append(manifest['id'])
            continue
        errors = row['errors'] or _problems(manifest)
        if errors:
            raise PackError('Pack %s refused: %s.' % (manifest.get('id') or row['prefix'], '; '.join(errors)))
        if _is_core(manifest['id']):
            raise PackError('%s is part of Flux itself.' % manifest['id'])
        packs.append((manifest, row['files']))
    if not packs:
        raise PackError('%s has no pack for Flux: %s.' % (path.name, ', '.join(others)))
    return packs, others


FORMER_RULES = 'builtin_packs/_rules/'            # flux.pack.v1: carried by every zip that used it; now a pack
RULES_PACK = 'winding_rules'


def _convert_v1(path, places):
    """The packs of a ``flux.pack.v1`` zip in today's form.  There the files lay under their place in the Flux tree."""
    with zipfile.ZipFile(str(path)) as archive:
        infos = [info for info in archive.infolist() if not info.filename.endswith('/')]
        names = [info.filename for info in infos]
        if len(set(names)) != len(names) or not all(packkit._safe(name) for name in names) or \
                any((info.external_attr >> 28) == 0o12 for info in infos):
            raise PackError('%s: unsafe member in the zip.' % path.name)
        data = {name: archive.read(name) for name in names}
    if SUMS not in data:
        raise PackError('%s has no %s.' % (path.name, SUMS))
    wanted = dict(reversed(line.split('  ', 1)) for line in data.pop(SUMS).decode('utf-8', 'replace').splitlines() if '  ' in line)
    wrong = packkit.compare_files(wanted, {name: _sha(content) for name, content in data.items()})
    if wrong:
        raise PackError('%s does not match its checksums: %s' % (path.name, '; '.join(wrong[:5])))
    if len(places) != 1:
        raise PackError('%s must hold one pack.' % path.name)
    home, name = places[0].split('/')[:2]
    try:
        old = json.loads(data.pop(places[0]).decode('utf-8'))
        if old.get('schema') != SCHEMA_V1 or old['id'] != name:
            raise ValueError('not a %s manifest of %s' % (SCHEMA_V1, name))
        kind = dict(structure='passive', solver='solver')[old['kind']]
        order, version = int(old.get('order', 1000)), str(old['version'])
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise PackError('%s: %s is not valid: %s' % (path.name, places[0], exc))
    own, rules, stray = {}, {}, []
    for member, content in data.items():
        if member.startswith('%s/%s/' % (home, name)):
            own[member.split('/', 2)[2]] = content
        elif member.startswith(FORMER_RULES):
            rules[member[len(FORMER_RULES):]] = content
        elif re.match(r'presets/[^/]+\.json\Z', member):
            own[member] = content
        elif re.match(r'[a-z_]+\.py\Z', member) and b'sys.modules[__name__] = _module' in content or member.startswith(('tests/', 'docs/')):
            continue                              # a forwarding module of the former import path; tests and maintainer texts
        else:
            stray.append(member)
    if stray:
        raise PackError('Pack %s refused: files outside its folder: %s.' % (name, ', '.join(sorted(stray)[:5])))

    def renamed(files):
        return {member: content.replace(b'builtin_packs._rules', b'builtin_packs.' + RULES_PACK.encode()) if member.endswith('.py') else content
                for member, content in files.items()}
    title = str(old.get('title') or name)
    packs = [(_new_manifest(name, kind, version, title, order, home, [name] if kind == 'passive' else None,
                            [dict(id=packkit.pack_id(RULES_PACK, 'passive'))] if rules else None), renamed(own))]
    if rules:
        packs.append((_new_manifest(RULES_PACK, 'passive', '1.0.0', 'Winding rules', 0, home, []), renamed(rules)))
    for manifest, files in packs:
        errors = _problems(manifest)
        if errors or _is_core(manifest['id']):
            raise PackError('Pack %s refused: %s.' % (name, '; '.join(errors) or 'it is part of Flux itself'))
        manifest['files_sha256'] = {member: _sha(content) for member, content in sorted(files.items())}
        files[MANIFEST] = (json.dumps(manifest, indent=1, sort_keys=True, ensure_ascii=False) + '\n').encode('utf-8')
    return packs


# ------------------------------------------------------------------------------------------------ load check, file work
def _load_check(root):
    """Load every pack and profile in a fresh interpreter: {folder name: error or None}."""
    code = ('import json, sys; sys.path.insert(0, sys.argv[1])\n'
            'import em_solver, structure_packs\n'
            'out = {}\n'
            'try:\n'
            '    structure_packs.ensure_loaded()\n'
            '    out["folders"] = {p["source"].split("/")[-1]: p["error"] for p in structure_packs.report(builtin=True)}\n'
            'except Exception as exc: out["error"] = "%s: %s" % (type(exc).__name__, exc)\n'
            'try: out["solvers"] = list(em_solver.solvers())\n'
            'except Exception as exc: out["error"] = "%s: %s" % (type(exc).__name__, exc)\n'
            'print("\\n" + json.dumps(out))\n')
    done = subprocess.run([sys.executable, '-B', '-c', code, str(root)], cwd=str(root), universal_newlines=True, timeout=300,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'))
    try:
        return json.loads(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return dict(error=(done.stderr.strip().splitlines() or ['Flux did not start'])[-1])


def _load_problem(folder, manifest, report):
    """Why an installed pack does not load, or None (``report``: _load_check)."""
    if report.get('error'):
        return report['error']
    if manifest['kind'] == 'solver' or manifest['provides'].get('structures') == []:
        return None                                # nothing of its own to register
    if folder.startswith('packs/') and os.environ.get('FLUX_PACKS_DISABLE', '').strip() not in ('', '0'):
        return None                                # external packs are switched off here
    name = folder.split('/')[1]
    if name not in report.get('folders', {}):
        return 'the pack was not found by the loader'
    return report['folders'][name]


def _writable(root, names):
    for name in names:
        folder = (Path(root) / name).parent
        while not folder.exists():
            folder = folder.parent
        if not os.access(str(folder), os.W_OK | os.X_OK):
            raise PackError('No permission to write in %s. Run this as the account that owns the Flux folder.' % folder)


def _check_places(root, folder, names):
    """Every file of a pack must end up inside its own folder: the last check before anything is read or written there.
    It looks at the real place on disk, so a link on the way out of the folder is refused too."""
    base = Path(os.path.realpath(str(Path(root) / folder)))
    if base != Path(os.path.realpath(str(root))) / folder:
        raise PackError('%s/ is reached through a symbolic link; remove it first.' % folder)
    for name in names:
        place = Path(os.path.realpath(str(Path(root) / ('%s/%s' % (folder, name)))))
        if name.startswith('/') or '..' in name.split('/') or base not in place.parents:
            raise PackError('The pack has a file name that is not allowed: %r.' % name)


def _write(root, files):
    for name, data in files.items():
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix='.pack-', dir=str(path.parent))
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
        os.chmod(temporary, 0o644)
        os.replace(temporary, str(path))


def _delete(root, names):
    """Delete files and the folders they leave empty (never the pack folders themselves nor root)."""
    keep = {Path(root)} | {Path(root) / name for name in FOLDERS}
    for name in names:
        path = Path(root) / name
        if path.is_file() or path.is_symlink():
            path.unlink()
        folder = path.parent
        while folder not in keep and folder.is_dir():
            shutil.rmtree(str(folder / '__pycache__'), ignore_errors=True)
            if any(folder.iterdir()):
                break
            folder.rmdir()
            folder = folder.parent


def _files(root, folder):
    """Every file below a pack folder, relative to root."""
    base = Path(root) / folder
    return [path.relative_to(root).as_posix() for path in sorted(base.rglob('*'))
            if (path.is_file() or path.is_symlink()) and '__pycache__' not in path.parts and path.suffix != '.pyc']


def _changed(root, folder, manifest):
    """Differences to the checksums recorded at installation (nothing recorded, as in the development tree: none)."""
    return packkit.check_files(Path(root) / folder, manifest) if manifest.get('files_sha256') else []


# ------------------------------------------------------------------------------------------------ install, remove, verify
def install(path, trust_code=False, force=False, root=ROOT):
    """Install the packs of a zip.  In a zip of several, one that is already there in a version that fits is kept."""
    root = Path(root).resolve()
    packs, others = read_zip(path)
    if not trust_code and any(name.endswith(('.py', '.sh', '.il')) for _manifest, files in packs for name in files):
        raise PackError('%s contains program code that will run inside Flux. If you trust its source, repeat with --trust-code.' % Path(path).name)
    present = installed(root)
    have, kept, todo = versions(present), [], []
    for manifest, files in packs:
        id, folder = manifest['id'], _home(manifest)
        old = present.get(id)
        if old and not force:
            if len(packs) > 1:
                kept.append(id)
                continue
            raise PackError('Pack %s %s is already installed. Use --force to replace it.' % (id, old[1]['version']))
        if old and old[0] != folder:
            raise PackError('Pack %s is installed in %s; remove it first.' % (id, old[0]))
        if not old and (root / folder).is_symlink() or not old and (root / folder).exists() and _files(root, folder):
            raise PackError('%s/ exists and is not an installed pack.' % folder)
        _check_places(root, folder, files)
        todo.append((manifest, folder, files))
        have[id] = manifest['version']
    if not todo:
        raise PackError('Already installed: %s. Use --force to replace them.' % ', '.join(kept))
    new = {manifest['id']: (folder, manifest) for manifest, folder, _files_ in todo}
    for id, (_folder, manifest) in dict(present, **new).items():
        missing = unmet(manifest, have)
        if missing and (id in new or not unmet(manifest, versions(present))):
            raise PackError('Pack %s needs %s.%s' % (id, '; '.join(missing), ' Install it first, or both from one zip.' if id in new else ''))
    files = {'%s/%s' % (folder, name): content for _manifest, folder, members in todo for name, content in members.items()}
    old_files = [name for _manifest, folder, _members in todo for name in _files(root, folder)]
    links = [name for name in old_files if (root / name).is_symlink()]
    if links:
        raise PackError('%s is a symbolic link; remove it first.' % links[0])
    gone = sorted(set(old_files) - set(files))
    _writable(root, list(files) + gone)
    before = {name: (root / name).read_bytes() for name in old_files}
    try:
        _write(root, files)
        _delete(root, gone)
        report = _load_check(root)
        for manifest, folder, _members in todo:
            problem = _load_problem(folder, manifest, report)
            if problem:
                raise PackError('Pack %s does not load: %s' % (manifest['id'], problem))
    except BaseException:
        _delete(root, [name for name in files if name not in before])
        _write(root, before)
        raise
    rows = [dict(id=manifest['id'], version=manifest['version'], kind=manifest['kind'], folder=folder, files=len(members),
                 replaced=present[manifest['id']][1]['version'] if manifest['id'] in present else None)
            for manifest, folder, members in todo]
    return dict(rows[0], ok=True, installed=rows, kept=kept, other_kinds=others)


def remove(name, force=False, root=ROOT):
    root = Path(root).resolve()
    if _is_core(name):
        raise PackError('%s is part of Flux and cannot be removed.' % name)
    present = installed(root)
    id = _find(name, present)
    folder, manifest = present[id]
    users = [other for other, (_folder, data) in present.items() if other != id and any(row['id'] == id for row in data.get('requires') or ())]
    if users:
        raise PackError('Pack %s is needed by %s: remove %s first.' % (id, ', '.join(users), 'it' if len(users) == 1 else 'them'))
    changed = _changed(root, folder, manifest)
    if changed and not force:
        raise PackError('Pack %s was changed after it was installed (%s). Use --force to delete it.' % (id, '; '.join(changed[:5])))
    names = _files(root, folder)
    _writable(root, names)
    _delete(root, names)
    return dict(ok=True, id=id, version=manifest['version'], folder=folder, files=len(names))


def verify(name=None, root=ROOT):
    """Check installed packs: manifest, files against their recorded checksums, needed packs, loading."""
    root = Path(root).resolve()
    present = installed(root)
    wanted = _find(name, present) if name is not None else None
    report, rows = _load_check(root) if present else {}, []
    for id, (folder, manifest) in present.items():
        if wanted not in (None, id):
            continue
        errors = _changed(root, folder, manifest) + ['needs ' + text for text in unmet(manifest, versions(present))]
        problem = _load_problem(folder, manifest, report)
        if problem:
            errors.append('does not load: ' + problem)
        rows.append(dict(id=id, version=manifest['version'], kind=manifest['kind'], folder=folder, ok=not errors, errors=errors,
                         checksums='checked' if manifest.get('files_sha256') else 'not recorded'))
    return dict(ok=all(row['ok'] for row in rows), packs=rows)


def pack_roots(environ=None):
    """[(source, folder)]: pack roots shared with other tools (``<root>/<kind>/<name>/``) named by FLUX_PACKS."""
    environ = os.environ if environ is None else environ
    return [('FLUX_PACKS', str(Path(item).expanduser())) for item in environ.get('FLUX_PACKS', '').split(os.pathsep)
            if item.strip() and Path(item).expanduser().is_dir()]


def summary(root=ROOT, environ=None):
    """The packs Flux knows, for ``packs list``: rows of the contract's shape (packkit.list_row).  First the structure that
    is part of Flux, then the installed packs, then the packs of shared roots; other tools' kinds are only listed."""
    root = Path(root).resolve()
    problems = []
    present = installed(root, problems)
    shared = packkit.scan(pack_roots(environ), KINDS)
    have = dict(versions(present), **{row['id']: row['manifest'].get('version') for row in shared['packs'] if row['id'] not in present})
    rows = [dict(id=packkit.pack_id(name, 'passive'), kind='passive', block=packkit.DEFAULT_BLOCK, version=None, root=None,
                 source='core', provides=dict(structures=[name]), requires=[], code=True, license='MIT', errors=[]) for name in CORE]
    for id, (folder, data) in present.items():
        row = dict(id=id, kind=data['kind'], source='installed', root=str(root / folder.split('/')[0]), dir=str(root / folder), manifest=data)
        rows.append(packkit.list_row(row, have, ['needs ' + text for text in unmet(data, have)]))
    for row in shared['packs']:
        if row['id'] in present:
            continue
        rows.append(packkit.list_row(row, have, [] if row['foreign'] else ['needs ' + text for text in unmet(row['manifest'], have)]))
    return dict(ok=True, packs=rows, errors=problems + shared['errors'])
