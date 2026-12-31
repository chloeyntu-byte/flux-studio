"""The portable payload runs on its own.

Builds the package with delivery_tools/build_portable.py into a temporary
directory, then, from that directory only (no PYTHONPATH, no project tree on
sys.path), runs the CLI catalog/check/generate/leg-gap-range and imports the
GUI and API modules without opening a window.  A static check also finds every
locally imported module in the package.
"""
import ast
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'delivery_tools'))
try:
    import build_portable  # noqa: E402
except ImportError:                      # an unpacked release has no delivery_tools
    raise unittest.SkipTest('delivery_tools is not part of the package')

ENTRY_POINTS = ('app', 'flux_cli', 'flux_api', 'backend', 'flux_feasibility', 'flux_doctor')


def import_closure():
    local = {path.stem for path in ROOT.glob('*.py')}
    seen, todo = set(), list(ENTRY_POINTS)
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        for node in ast.walk(ast.parse((ROOT / (name + '.py')).read_text())):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names = [node.module]
            todo.extend(item.split('.')[0] for item in names if item.split('.')[0] in local)
    return seen


class PortablePackageTests(unittest.TestCase):
    def test_files_cover_every_imported_module(self):
        files = set(build_portable.package_files(ROOT))
        missing = sorted(name + '.py' for name in import_closure() if name + '.py' not in files)
        self.assertEqual(missing, [])
        # the built-in structure packs load by package name (structure_packs), not by a top-level import
        packs = sorted(str(path.relative_to(ROOT)) for path in (ROOT / 'builtin_packs').rglob('*.py'))
        self.assertEqual([name for name in packs if name not in files], [])

    def test_unpacked_package_runs_cli_and_imports_gui(self):
        with tempfile.TemporaryDirectory() as folder:
            package = Path(folder) / 'transformer_generator'
            subprocess.run([sys.executable, '-B', str(ROOT / 'delivery_tools' / 'build_portable.py'), str(ROOT),
                            str(package), '--version', '9.9.9'], check=True, capture_output=True, text=True)
            env = {key: value for key, value in os.environ.items() if not key.startswith('PYTHON')}

            def run(*argv, stdin=None):
                return subprocess.run([sys.executable, '-B', '-s', '-E'] + list(argv), cwd=str(package), env=env,
                                      input=stdin, capture_output=True, text=True, timeout=300)
            catalog = run('flux_cli.py', 'catalog', '--json')
            self.assertEqual(catalog.returncode, 0, catalog.stderr)
            self.assertIn('differential_inductor', [item['id'] for item in json.loads(catalog.stdout)['structures']])
            design = json.dumps(dict(model='differential_inductor', parameters=dict(primary_turns=2)))
            snapshot = 'examples/generic_technology.json'
            for command in (['check'], ['generate', '--no-geometry'], ['leg-gap-range']):
                with self.subTest(command=command[0]):
                    out = run('flux_cli.py', *command, '--json', '--design', '-', '--snapshot', snapshot, stdin=design)
                    self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
                    self.assertTrue(json.loads(out.stdout)['ok'])
            probe = ('import sys; sys.path[:0] = ["."]; import app, flux_api, backend, leg_gaps, symmetry, leg_pins; '
                     'assert all(m.__file__.startswith(%r) for m in (app, flux_api, backend, leg_gaps)); print("ok")'
                     % str(package))
            imported = run('-c', probe)
            self.assertEqual(imported.returncode, 0, imported.stderr)
            self.assertEqual(imported.stdout.strip(), 'ok')

    def test_packager_ignores_a_parent_repository(self):
        packager, module = ROOT / 'delivery_tools' / 'build_portable.py', build_portable
        with tempfile.TemporaryDirectory(prefix='flux_parent_') as tmp:
            parent = Path(tmp) / 'design_studio'
            flux = parent / 'flux'
            for relative in module.package_files(ROOT):
                target = flux / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(str(ROOT / relative), str(target))
            env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
            git = ['git', '-c', 'user.name=t', '-c', 'user.email=t@t']
            for args in (['init', '-q'], ['add', '-A'], ['commit', '-q', '-m', 'ds']):
                subprocess.run(git + args, cwd=str(parent), env=env, check=True, stdout=subprocess.DEVNULL)
            head = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=str(parent), env=env, check=True,
                                  stdout=subprocess.PIPE).stdout.decode().strip()
            self.assertEqual(len(head), 40)
            content = module.source_version(flux, '9.9.9')
            self.assertIsNone(content['commit'])
            self.assertEqual(content['source'], 'unknown')
            out = Path(tmp) / 'pkg'
            subprocess.run([sys.executable, '-B', str(packager), str(flux), str(out), '--version', '9.9.9'],
                           cwd=tmp, env=env, check=True, stdout=subprocess.DEVNULL)
            text = (out / 'VERSION').read_text()
            self.assertNotIn(head, text)
            self.assertIsNone(json.loads(text)['commit'])
            import flux_version
            self.assertEqual(flux_version.identity(flux)['source'], 'unknown')       # runtime: same rule
            self.assertEqual(flux_version.identity(out)['source'], 'unknown')
            # the Flux checkout itself still reports its own commit
            if (ROOT / '.git').exists():
                self.assertEqual(module.source_version(ROOT, '1')['source'], 'git')


if __name__ == '__main__':
    unittest.main()
