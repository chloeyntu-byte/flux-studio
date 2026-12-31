"""Which SNPFit Flux uses, and the menu item that opens it."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import flux_results

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'select_python.sh'


class SNPFitConfigTests(unittest.TestCase):
    def test_config_and_inherited_paths_are_anchored_and_inherited_wins(self):
        with tempfile.TemporaryDirectory(prefix='flux config ') as tmp:
            root = Path(tmp) / 'project directory'; root.mkdir()
            launch = Path(tmp) / 'launch directory'; launch.mkdir()
            (root / 'flux_config.sh').write_text('export TFGEN_SNPFIT_ROOT="../studio configured"\n', encoding='utf-8')
            env = {k: v for k, v in os.environ.items() if not k.startswith('TFGEN_')}
            cmd = ['bash', '-c', 'source "$1"; tfgen_load_config "$2" || exit; printf "%s" "$TFGEN_SNPFIT_ROOT"',
                   'config-test', str(SCRIPT), str(root)]
            local = subprocess.run(cmd, cwd=str(launch), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True)
            self.assertEqual(Path(local.stdout).resolve(), (root / '../studio configured').resolve())
            env['TFGEN_SNPFIT_ROOT'] = '../studio inherited'
            inherited = subprocess.run(cmd, cwd=str(launch), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True)
            self.assertEqual(Path(inherited.stdout).resolve(), (launch / '../studio inherited').resolve())


def copy_of_snpfit(folder):
    (folder / 'snpfit').mkdir(parents=True)
    (folder / 'launch').touch()
    (folder / 'snpfit' / 'integration_api.py').touch()
    return folder.resolve()


class SNPFitDiscoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='flux snpfit ')
        self.addCleanup(temporary.cleanup)
        self.top = Path(temporary.name).resolve()
        self.flux = self.top / 'flux'
        self.flux.mkdir()
        self.settings = {}
        for patcher in (patch.object(flux_results, 'ROOT', self.flux), patch.dict(os.environ),
                        patch('edition_data.get', lambda key: self.settings.get(key))):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop('TFGEN_SNPFIT_ROOT', None)

    def test_order_variable_setting_bundled_sibling(self):
        with self.assertRaisesRegex(ValueError, 'not found'):
            flux_results.discover_snpfit()
        sibling = copy_of_snpfit(self.top / 'snpfit_studio_1')
        self.assertEqual(flux_results.discover_snpfit(), sibling)
        (self.flux / 'snpfit_launcher').mkdir()
        (self.flux / 'snpfit_launcher' / 'launch').touch()
        (self.flux / 'snpfit').mkdir()
        (self.flux / 'snpfit' / 'integration_api.py').touch()
        self.assertEqual(flux_results.discover_snpfit(), self.flux / 'snpfit_launcher')
        configured = copy_of_snpfit(self.top / 'configured')
        self.settings['snpfit_root'] = str(configured)
        self.assertEqual(flux_results.discover_snpfit(), configured)
        override = copy_of_snpfit(self.top / 'override')
        os.environ['TFGEN_SNPFIT_ROOT'] = str(override)
        self.assertEqual(flux_results.discover_snpfit(), override)

    def test_unusable_setting_is_skipped_but_unusable_variable_is_an_error(self):
        sibling = copy_of_snpfit(self.top / 'snpfit_studio')
        self.settings['snpfit_root'] = str(self.top / 'gone')
        self.assertEqual(flux_results.discover_snpfit(), sibling)
        os.environ['TFGEN_SNPFIT_ROOT'] = str(self.top / 'gone')
        with self.assertRaises(ValueError):
            flux_results.discover_snpfit()

    def test_studio_is_started_with_the_launcher_found(self):
        configured = copy_of_snpfit(self.top / 'configured')
        self.settings['snpfit_root'] = str(configured)
        with patch('subprocess.Popen') as popen, tempfile.TemporaryFile() as output:
            flux_results.start_snpfit_studio(output)
        self.assertEqual(popen.call_args[0][0], [str(configured / 'launch'), 'gui'])
        self.assertIn('SNPFIT_NATIVE_ENV_JSON', popen.call_args[1]['env'])


class SNPFitImportTests(unittest.TestCase):
    def test_flux_starts_without_loading_snpfit(self):
        root = Path(__file__).resolve().parents[1]
        code = 'import sys; sys.path.insert(0, sys.argv[1]); import app, flux_results; print("snpfit" in sys.modules)'
        result = subprocess.run([sys.executable, '-B', '-c', code, str(root)], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(result.stdout.strip(), 'False', result.stderr)


@unittest.skipUnless(os.environ.get('DISPLAY'), 'requires a private X display')
class SNPFitMenuTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        from app import TransformerApp
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        with patch.object(TransformerApp, 'startup_library', lambda self: None):
            self.app = TransformerApp(self.root)
        self.root.update()

    def click(self):
        menu = self.app.more_menu
        labels = {menu.entrycget(i, 'label'): i for i in range(menu.index('end') + 1) if menu.type(i) == 'command'}
        self.assertIn('Open SNPFit Studio', labels)
        menu.invoke(labels['Open SNPFit Studio'])

    def test_nothing_found_is_explained(self):
        with patch('flux_results.discover_snpfit', side_effect=ValueError('no SNPFit here')), \
                patch('tkinter.messagebox.showerror') as show:
            self.click()
        self.assertEqual(show.call_args[0], ('SNPFit Studio', 'no SNPFit here'))

    def test_failed_start_shows_its_messages(self):
        def start(output):
            return subprocess.Popen([sys.executable, '-c', 'raise SystemExit("no usable interpreter")'],
                                    stdout=output, stderr=subprocess.STDOUT)
        with patch('flux_results.start_snpfit_studio', start), patch('tkinter.messagebox.showerror') as show:
            self.click()
            for unused in range(100):
                if show.called:
                    break
                self.root.after(100)
                self.root.update()
        self.assertIn('no usable interpreter', show.call_args[0][1])


if __name__ == '__main__':
    unittest.main()
