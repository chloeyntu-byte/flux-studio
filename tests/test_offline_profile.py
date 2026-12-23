"""A technology file works without any native tool, and never writes a layout cell."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import backend
from technology import load_profile

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples' / 'generic_technology.json'


def design(library, model='differential_inductor'):
    definition = next(item for item in backend.models() if item['id'] == model)
    return dict(model=model, library=library, cell='offline_example', structure='layout',
                parameters=dict(definition['defaults']),
                layers=dict(backend.LIBRARIES[library]['model_default_layers'][model]))


class OfflineProfileTests(unittest.TestCase):
    def tearDown(self):
        backend.LIBRARIES.pop('generic_a', None)

    def test_example_previews_without_native_calls_and_cannot_write_oa(self):
        with patch('cadence.run_skill', side_effect=AssertionError('native call forbidden')):
            entry = backend.load_technology_file(EXAMPLE)
            self.assertTrue(entry['offline'])
            for item in backend.models():
                result = backend.preview(design(entry['name'], item['id']))
                self.assertTrue(result['ok'], (item['id'], result['errors']))
                self.assertTrue(result['geometry']['polygons'])
            with self.assertRaisesRegex(ValueError, 'JSON geometry export only'):
                backend.generate(design(entry['name']))
            with self.assertRaisesRegex(ValueError, 'needs a Cadence library'):
                backend.capture_generation_context(design(entry['name']))

    def test_a_loaded_cadence_library_is_not_replaced(self):
        backend.LIBRARIES['generic_a'] = dict(name='generic_a', available=True)
        with self.assertRaisesRegex(ValueError, 'already loaded'):
            backend.load_technology_file(EXAMPLE)

    def test_synthetic_campaign_hydrates_from_retained_relative_snps(self):
        from result_data import load_campaign, hydrate_row
        snapshot = load_campaign(ROOT/'examples/campaign')
        self.assertTrue(snapshot['source']['offline'])
        self.assertEqual(len(snapshot['rows']), 9)
        for row in snapshot['rows']:
            actual = hydrate_row(row)
            self.assertNotIn('data_error', actual)
            self.assertEqual(len(actual['metrics']), 41)
            self.assertGreater(actual['metrics'][0]['Qp'], 0)

    def test_invalid_via_is_rejected_before_geometry(self):
        data = json.loads(EXAMPLE.read_text())
        data['vias'][0]['upper'] = 'UNKNOWN'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'technology.json'
            path.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, 'configured metals'):
                load_profile(path)


@unittest.skipUnless(os.environ.get('DISPLAY'), 'requires private Tk display')
class OfflineWindowTests(unittest.TestCase):
    def test_example_draws_and_generate_saves_json(self):
        import tkinter as tk
        import app
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'XDG_CONFIG_HOME': tmp}), \
                patch('backend.load_context', side_effect=ValueError(app.runtime_config.NO_WORKSPACE)):
            root = tk.Tk()
            ui = app.TransformerApp(root, technology='example')
            try:
                for _ in range(400):
                    root.update()
                    if ui.preview_ok and not ui.preview_busy:
                        break
                    root.after(20)
                self.assertTrue(ui.preview_ok, ui.preview_errors)
                self.assertEqual(ui.library['name'], 'generic_a')
                self.assertEqual(ui.generate_button.cget('text'), 'Save geometry…')
                target = Path(tmp) / 'layout.json'
                with patch('app.filedialog.asksaveasfilename', return_value=str(target)):
                    ui.generate()
                self.assertTrue(json.loads(target.read_text())['geometry']['polygons'])
                self.assertFalse((Path(tmp) / 'flux').exists())        # a file is not a workspace to remember
            finally:
                ui.close()
                backend.LIBRARIES.pop('generic_a', None)


if __name__ == '__main__':
    unittest.main()
