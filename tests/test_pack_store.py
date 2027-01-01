"""Installing, removing, zipping and verifying packs (pack_store.py, `flux_cli.py packs ...`) on a copy of this tree."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import pack_store
from pack_store import PackError
from _vendor.vco_shared import packkit

STRUCTURE = '''
PACK_NAME = 'probe'
PACK_VERSION = '0.3'
FLUX_PACK_API = 2


def register(flux):
    import differential_pack
    %s
    definition = differential_pack.definition()
    definition.update(id='%s', title='Probe', description='test pack')
    flux.register_structure(definition, lambda result, layers, technology, model: result)
'''
SOLVER = '''
import em_solver
from solver_profiles.external import PROFILE as _BASE


class Probe(type(_BASE)):
    name = 'probesolver'


PROFILE = Probe()
'''
FOLDERS = ('builtin_packs', 'packs', 'solver_profiles', '_vendor', 'presets', 'scripts')


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob('*')
            if p.is_file() and '__pycache__' not in p.parts}


class PackStore(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.holder = tempfile.TemporaryDirectory(prefix='flux-pack-store-')
        cls.addClassCleanup(cls.holder.cleanup)
        cls.clean = Path(cls.holder.name).resolve() / 'clean'
        cls.clean.mkdir()
        for path in ROOT.iterdir():
            if path.is_file() and path.suffix in ('.py', '.json'):
                shutil.copy2(str(path), str(cls.clean / path.name))
        for name in FOLDERS:
            if (ROOT / name).is_dir():
                shutil.copytree(str(ROOT / name), str(cls.clean / name), ignore=shutil.ignore_patterns('__pycache__', 'golden'))

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir=self.holder.name))
        self.tree = self.dir / 'flux'
        shutil.copytree(str(self.clean), str(self.tree))
        self.before = snapshot(self.tree)
        self.saved = {key: os.environ.pop(key) for key in ('FLUX_PACKS', 'FLUX_PACKS_DISABLE') if key in os.environ}
        self.addCleanup(os.environ.update, self.saved)

    def builtin(self, name, order=70, extra='', needs=(), **manifest):
        """A pack folder as in builtin_packs/ of another tree, zipped there."""
        folder = self.dir / 'source' / 'builtin_packs' / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / '__init__.py').write_text(STRUCTURE % (extra or 'pass', name))
        (folder / 'presets').mkdir(exist_ok=True)
        (folder / 'presets' / (name + '.json')).write_text('{}\n')
        data = dict(schema='vco.pack.v2', id=name + '.passive', kind='passive', family=name, version='1.0', order=order,
                    name=dict(en=name), summary=dict(en='test pack'), license='MIT', plugin=dict(folder='builtin_packs'),
                    provides=dict(structures=[name]))
        if needs:
            data['requires'] = [dict(id=id, version=version) for id, version in needs]
        data.update(manifest)
        (folder / 'pack.json').write_text(json.dumps(data))
        return self.zipped(name)

    def zipped(self, name, **options):
        return Path(pack_store.build_zip(name, self.dir / (name + '.zip'), root=self.dir / 'source', **options)['zip'])

    def rules(self, version='1.0', name='probe_rules'):
        """A pack without a structure that others need."""
        out = self.builtin(name, order=5, version=version, provides=dict(structures=[]))
        folder = self.dir / 'source' / 'builtin_packs' / name
        (folder / '__init__.py').write_text('VALUE = 1\n')
        return self.zipped(name) if out else None

    def install(self, path, **options):
        return pack_store.install(path, root=self.tree, **dict(dict(trust_code=True), **options))

    def ask(self, code):
        done = subprocess.run([sys.executable, '-B', '-c', code], cwd=str(self.tree), universal_newlines=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout.strip().splitlines()[-1])

    def structures(self):
        return self.ask('import json, flux_api; print(json.dumps([s["id"] for s in flux_api.catalog()["structures"]]))')

    def rezip(self, path, change):
        """The same zip with changed members and right checksums."""
        with zipfile.ZipFile(str(path)) as archive:
            members = {name: archive.read(name) for name in archive.namelist() if name != pack_store.SUMS}
        change(members)
        sums = ''.join('%s  %s\n' % (pack_store._sha(data), name) for name, data in members.items())
        with zipfile.ZipFile(str(path), 'w') as archive:
            archive.writestr(pack_store.SUMS, sums)
            for name, data in members.items():
                archive.writestr(name, data)

    def test_an_installed_pack_is_zipped_by_its_id_or_name(self):
        source = self.dir / 'source'
        by_name = self.builtin('tiny_coil').read_bytes()
        for target in ('tiny_coil.passive', source / 'builtin_packs' / 'tiny_coil'):
            done = pack_store.build_zip(target, self.dir / 'other.zip', root=source)
            self.assertEqual((done['id'], done['packs']), ('tiny_coil.passive', ['tiny_coil.passive']))
            self.assertEqual(Path(done['zip']).read_bytes(), by_name)             # the same input gives the same bytes
        with zipfile.ZipFile(str(self.dir / 'other.zip')) as archive:
            self.assertEqual(sorted(archive.namelist()), ['PACK_SHA256SUMS', 'passive/tiny_coil/__init__.py',
                                                          'passive/tiny_coil/pack.json', 'passive/tiny_coil/presets/tiny_coil.json'])
        with self.assertRaisesRegex(PackError, 'does not exist'):
            pack_store.build_zip('no_such_pack', self.dir / 'none.zip', root=source)

    def test_install_and_remove_restore_the_tree(self):
        had = self.structures()
        result = self.install(self.builtin('probe_early', order=1))
        self.assertEqual((result['id'], result['folder'], result['replaced']), ('probe_early.passive', 'builtin_packs/probe_early', None))
        self.assertEqual(self.structures(), ['probe_early'] + had)                # the manifest gives the catalog position
        self.assertIn('probe_early', self.ask('import json, backend; print(json.dumps([p["name"] for p in backend.preset_list()]))'))
        report = pack_store.verify('probe_early', root=self.tree)
        self.assertEqual((report['ok'], report['packs'][0]['checksums']), (True, 'checked'))
        pack_store.remove('probe_early.passive', root=self.tree)
        self.assertEqual(snapshot(self.tree), self.before)
        self.assertEqual(self.structures(), had)

    def test_needed_packs(self):
        """A pack that needs another: refused alone, installed from one zip, and the needed one goes last."""
        self.rules()
        needs = [('probe_rules.passive', '>=1.0,<2')]
        alone = self.builtin('probe_a', needs=needs, extra='import builtin_packs.probe_rules')
        self.refused(alone, r'Pack probe_a.passive needs probe_rules.passive \(>=1.0,<2\), which is not installed')
        both = self.zipped('probe_a', with_requires=True)
        self.assertEqual({row['id'] for row in self.install(both)['installed']}, {'probe_a.passive', 'probe_rules.passive'})
        self.builtin('probe_b', needs=needs)
        done = self.install(self.zipped('probe_b', with_requires=True))
        self.assertEqual((done['id'], done['kept']), ('probe_b.passive', ['probe_rules.passive']))
        self.assertTrue(pack_store.verify(root=self.tree)['ok'])
        with self.assertRaisesRegex(PackError, 'needed by probe_a.passive, probe_b.passive'):
            pack_store.remove('probe_rules', root=self.tree)
        with self.assertRaisesRegex(PackError, 'but version 2.0 is installed'):    # a replacement the others cannot use
            self.install(self.rules('2.0'), force=True)
        shutil.rmtree(str(self.tree / 'builtin_packs' / 'probe_rules'))            # deleted by hand: named, the rest works
        self.assertEqual([row['ok'] for row in pack_store.verify(root=self.tree)['packs'] if row['id'].startswith('probe_')], [False, False])
        self.assertIn('differential_inductor', self.structures())
        self.assertNotIn('probe_a', self.structures())
        error = self.ask('import json, flux_api; print(json.dumps(flux_api.check(dict(model="probe_a", parameters={}))["errors"][0]["message"]))')
        self.assertIn('needs probe_rules.passive', error)
        for name in ('probe_a', 'probe_b'):
            pack_store.remove(name, root=self.tree)
        self.assertEqual(snapshot(self.tree), self.before)

    def test_any_other_structure_pack(self):
        single = self.dir / 'my_probe.py'
        single.write_text(STRUCTURE % ('pass', 'my_probe'))
        done = pack_store.build_zip(single, self.dir / 'p.zip')
        self.assertEqual((done['id'], done['version']), ('my_probe.passive', '0.3'))
        self.assertEqual(self.install(done['zip'])['folder'], 'packs/my_probe')
        self.assertEqual(self.structures()[-1], 'my_probe')
        pack_store.remove('my_probe', root=self.tree)
        self.assertEqual(snapshot(self.tree), self.before)

    def solver(self):
        folder = self.dir / 'probe_solver'
        folder.mkdir()
        (folder / '__init__.py').write_text(SOLVER)
        (folder / 'config_keys.sh').write_text('tfgen_config_keys+=(PROBE_KEY)\n')
        (folder / 'pack.json').write_text(json.dumps(dict(
            schema='vco.pack.v2', id='probe_solver.solver', kind='solver', family='probe_solver', version='1', order=1, license='MIT',
            name=dict(en='Probe'), summary=dict(en='test'), provides={})))
        return pack_store.build_zip(folder, self.dir / 's.zip')['zip']

    def test_solver_pack(self):
        self.install(self.solver())
        ask = 'import json, em_solver; print(json.dumps(list(em_solver.solvers())))'
        self.assertIn('probesolver', self.ask(ask))
        (self.dir / 'flux_config.sh').write_text("PROBE_KEY='7'\n")
        script = 'source "$1"; tfgen_load_config "$2" || exit 9; echo "$PROBE_KEY"'
        done = subprocess.run(['bash', '-c', script, 'x', str(self.tree / 'scripts' / 'select_python.sh'), str(self.dir)],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        self.assertEqual(done.returncode, 0, done.stdout)
        pack_store.remove('probe_solver.solver', root=self.tree)
        self.assertNotIn('probesolver', self.ask(ask))

    def foreign(self, name='other_tool'):
        """A pack of a kind another tool loads."""
        folder = self.dir / 'shared' / 'layout' / name
        folder.mkdir(parents=True)
        (folder / 'data.json').write_text('{}')
        (folder / 'pack.json').write_text(json.dumps(dict(
            schema='vco.pack.v2', id=name + '.layout', kind='layout', family=name, version='1', order=1, license='MIT',
            name=dict(en='Other'), summary=dict(en='test'), provides={}, files_sha256=packkit.file_manifest(folder))))
        return folder

    def test_packs_of_other_tools_are_listed_and_left_alone(self):
        self.builtin('probe_a')
        zipped = packkit.build_zip([self.foreign()], self.dir / 'foreign.zip')['zip']
        self.refused(zipped, 'no pack for Flux: other_tool.layout')
        with zipfile.ZipFile(str(self.dir / 'probe_a.zip')) as archive:            # passive/probe_a/...
            archive.extractall(str(self.dir / 'shared'))
        both = packkit.build_zip([self.dir / 'shared' / 'layout' / 'other_tool', self.dir / 'shared' / 'passive' / 'probe_a'], self.dir / 'both.zip')['zip']
        self.assertEqual(self.install(both)['other_kinds'], ['other_tool.layout'])
        pack_store.remove('probe_a', root=self.tree)
        shown = pack_store.summary(self.tree, dict(FLUX_PACKS=str(self.dir / 'shared')))      # a root shared with other tools
        rows = {row['id']: row for row in shown['packs']}
        self.assertEqual((rows['other_tool.layout']['kind'], rows['other_tool.layout']['errors'], shown['errors']), ('layout', [], []))
        self.assertEqual(rows['probe_a.passive']['provides'], dict(structures=['probe_a']))
        os.environ['FLUX_PACKS'] = str(self.dir / 'shared')
        self.addCleanup(os.environ.pop, 'FLUX_PACKS', None)
        self.assertIn('probe_a', self.structures())

    def test_the_rows_of_the_list(self):
        self.rules()
        self.builtin('probe_a', needs=[('probe_rules.passive', '>=1.0')])
        self.install(self.zipped('probe_a', with_requires=True))
        (self.tree / 'packs' / 'broken').mkdir(parents=True)
        (self.tree / 'packs' / 'broken' / 'pack.json').write_text('{')
        shown = pack_store.summary(self.tree, {})
        self.assertEqual([len(shown['errors']), shown['errors'][0]['path']], [1, 'packs/broken'])
        for row in shown['packs']:
            self.assertLessEqual({'id', 'kind', 'block', 'version', 'root', 'source', 'provides', 'requires', 'code', 'license', 'errors'}, set(row))
        rows = {row['id']: row for row in shown['packs']}
        self.assertEqual(rows['probe_a.passive']['requires'], [dict(id='probe_rules.passive', version='>=1.0', ok=True)])
        self.assertEqual((rows['probe_a.passive']['block'], rows['probe_a.passive']['code'], rows['probe_a.passive']['license']), ('vco', True, 'MIT'))
        self.assertEqual(rows['differential_inductor.passive']['source'], 'core')

    def refused(self, path, words, **options):
        with self.assertRaisesRegex(PackError, words):
            self.install(path, **options)
        self.assertEqual(snapshot(self.tree), self.before)

    def test_files_stay_in_the_folder_of_the_pack(self):
        # whatever reads the zip, the install itself checks where each file would end up
        outside = self.dir / 'outside'
        outside.mkdir()
        for name in (str(outside / 'x'), '../other/x', 'a/../../x', '..', '', '.'):
            with self.subTest(name=name), mock.patch.object(pack_store, 'read_zip', return_value=([(self.probe_manifest(), {name: b'x'})], [])):
                self.refused(self.dir / 'any.zip', 'not allowed')
        (self.tree / 'builtin_packs').rename(outside / 'real')
        (self.tree / 'builtin_packs').symlink_to(outside / 'real')
        with mock.patch.object(pack_store, 'read_zip', return_value=([(self.probe_manifest(), {'x.txt': b'x'})], [])):
            with self.assertRaisesRegex(PackError, 'symbolic link'):
                self.install(self.dir / 'any.zip')
        self.assertFalse((outside / 'real' / 'probe_a').exists())
        self.assertEqual(sorted(p.name for p in outside.iterdir()), ['real'])

    def probe_manifest(self):
        return pack_store.read_zip(self.builtin('probe_a'))[0][0][0]

    def test_refusals_leave_the_tree_unchanged(self):
        path = self.builtin('probe_a')
        self.refused(path, 'trust-code', trust_code=False)
        good = path.read_bytes()

        def tampered(change, words):
            path.write_bytes(good)
            self.rezip(path, change)
            self.refused(path, words)
        tampered(lambda m: m.update({'../evil.py': b'x'}), '(?i)unsafe')
        tampered(lambda m: m.update({'/etc/evil': b'x'}), '(?i)unsafe')
        outside = self.dir / 'outside'
        for name in ('passive/probe_a/%s' % (outside / 'x'), 'passive/probe_a//x', 'passive/./probe_a/x', 'passive/probe_a/./x'):
            tampered(lambda m, name=name: m.update({name: b'x'}), '(?i)unsafe')
        self.assertFalse(outside.exists())
        manifest = 'passive/probe_a/pack.json'

        def rewrite(**fields):
            return lambda m: m.update({manifest: json.dumps(dict(json.loads(m[manifest].decode()), **fields)).encode()})
        tampered(rewrite(plugin=dict(folder='..')), 'does not belong')
        tampered(rewrite(plugin=dict(folder='solver_profiles')), 'does not belong')
        tampered(rewrite(plugin=dict(api='flux.structure_packs', version='>=9')), 'needs flux.structure_packs >=9, this is 2')
        tampered(rewrite(license=None), 'license')
        path.write_bytes(good)
        with zipfile.ZipFile(str(path)) as archive:
            members = {name: archive.read(name) for name in archive.namelist()}
        members['passive/probe_a/__init__.py'] += b'#'
        with zipfile.ZipFile(str(path), 'w') as archive:
            for name, data in members.items():
                archive.writestr(name, data)
        self.refused(path, 'does not match: sha256 mismatch')
        path.write_bytes(b'no zip')
        self.refused(path, 'not a readable zip')

    def former_zip(self, name, extra=None, rules=True):
        """A ``flux.pack.v1`` zip: files under their place in the Flux tree, shared rules and presets beside the pack."""
        code = STRUCTURE % ('from builtin_packs._rules import common' if rules else 'pass', name)
        members = {'builtin_packs/%s/__init__.py' % name: code, 'presets/%s.json' % name: '{}\n',
                   'builtin_packs/%s/pack.json' % name: json.dumps(dict(schema='flux.pack.v1', id=name, kind='structure', version='1.0',
                                                                         order=70, files=['presets/%s.json' % name], shared=['builtin_packs/_rules/']))}
        if rules:
            members.update({'builtin_packs/_rules/__init__.py': '', 'builtin_packs/_rules/common.py': 'VALUE = 1\n'})
        members.update(extra or {})
        members = {key: text.encode() for key, text in members.items()}
        path = self.dir / (name + '-v1.zip')
        with zipfile.ZipFile(str(path), 'w') as archive:
            archive.writestr(pack_store.SUMS, ''.join('%s  %s\n' % (pack_store._sha(data), key) for key, data in members.items()))
            for key, data in members.items():
                archive.writestr(key, data)
        return path

    def test_zips_of_the_former_format(self):
        for id in reversed(list(pack_store.installed(self.tree))):                 # a tree without packs
            pack_store.remove(id, root=self.tree)
        self.before = snapshot(self.tree)
        done = self.install(self.former_zip('probe_old'))
        self.assertEqual([row['id'] for row in done['installed']], ['probe_old.passive', 'winding_rules.passive'])
        self.assertTrue((self.tree / 'builtin_packs' / 'probe_old' / 'presets' / 'probe_old.json').is_file())
        self.assertIn('probe_old', self.structures())
        self.assertTrue(pack_store.verify(root=self.tree)['ok'])
        pack_store.remove('probe_old', root=self.tree)
        pack_store.remove('winding_rules', root=self.tree)
        self.assertEqual(snapshot(self.tree), self.before)

    def test_a_former_zip_may_not_touch_other_files(self):
        self.refused(self.former_zip('probe_old', extra={'flux_api.py': 'x'}, rules=False), 'outside its folder: flux_api.py')
        outside = self.dir / 'outside.py'
        for name in ('builtin_packs/probe_old/%s' % outside, 'builtin_packs/probe_old/../../outside.py', 'builtin_packs/probe_old/./x.py',
                     'builtin_packs/probe_old//x.py', str(outside), 'builtin_packs\\probe_old\\x.py'):
            with self.subTest(name=name):
                self.refused(self.former_zip('probe_old', extra={name: 'x'}, rules=False), '(?i)unsafe|not allowed')
                self.assertFalse(outside.exists())
        done = self.install(self.former_zip('probe_old', rules=False))
        self.assertEqual([row['id'] for row in done['installed']], ['probe_old.passive'])

    def test_a_pack_that_does_not_load_is_taken_back(self):
        self.refused(self.builtin('probe_bad', extra='raise ValueError("broken pack")'), 'does not load: .*broken pack')

    def test_replacing_and_changed_files(self):
        self.install(self.builtin('probe_a'))
        newer = self.builtin('probe_a', version='2.0')
        with self.assertRaisesRegex(PackError, 'already installed'):
            self.install(newer)
        self.assertEqual(self.install(newer, force=True)['replaced'], '1.0')
        code = self.tree / 'builtin_packs' / 'probe_a' / '__init__.py'
        code.write_text(code.read_text() + '# mine\n')
        report = pack_store.verify('probe_a', root=self.tree)
        self.assertEqual((len(report['packs'][0]['errors']), '__init__.py' in report['packs'][0]['errors'][0]), (1, True))
        with self.assertRaisesRegex(PackError, 'changed after'):
            pack_store.remove('probe_a', root=self.tree)
        pack_store.remove('probe_a', force=True, root=self.tree)
        self.assertEqual(snapshot(self.tree), self.before)

    def test_the_core_structure_cannot_be_removed(self):
        for name in ('differential_inductor', 'differential_inductor.passive'):
            with self.assertRaisesRegex(PackError, 'part of Flux'):
                pack_store.remove(name, root=self.tree)
        with self.assertRaisesRegex(PackError, 'not installed'):
            pack_store.remove('nothing', root=self.tree)

    def test_command_line(self):
        def cli(*args):
            done = subprocess.run([sys.executable, '-B', str(self.tree / 'flux_cli.py'), 'packs'] + [str(a) for a in args],
                                  cwd=str(self.dir), stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
            return done.returncode, done.stdout, done.stderr
        self.assertEqual(cli()[:2], (0, '[]\n'))                                 # as before: the external packs as JSON
        zipped = self.builtin('probe_a')
        code, _out, err = cli('install', zipped)
        self.assertEqual((code, '--trust-code' in err), (2, True))
        code, out, err = cli('install', zipped, '--trust-code')
        self.assertEqual(code, 0, err)
        self.assertIn('Installed probe_a.passive 1.0', out)
        self.assertIn('probe_a.passive', cli('list')[1])
        self.assertIn('probe_a.passive', [row['id'] for row in json.loads(cli('list', '--json')[1])['packs']])
        self.assertTrue(json.loads(cli('verify', '--json')[1])['ok'])
        self.assertEqual(cli('remove', 'probe_a')[0], 0)
        code, out, _err = cli('remove', 'probe_a', '--json')
        self.assertEqual((code, json.loads(out)['errors'][0]['code']), (2, 'pack_failed'))
        self.assertEqual(snapshot(self.tree), self.before)


if __name__ == '__main__':
    unittest.main()
