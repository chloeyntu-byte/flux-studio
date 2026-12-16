"""import a minimal optimized-parameter JSON and run one EMX point of the applied layout."""
import copy
import json
import os
from pathlib import Path
import queue
import tempfile
import unittest
from unittest.mock import patch

import emx_campaign

try:
    from test_ui_passive_models import passive_ui
    from test_campaign_metadata import diff_inductor_source, run_mocked
except ImportError:
    from tests.test_ui_passive_models import passive_ui
    from tests.test_campaign_metadata import diff_inductor_source, run_mocked


def identity(value):
    return copy.deepcopy(value)


class MinimalImportTests(unittest.TestCase):
    def controller(self):
        controller = passive_ui('differential_inductor')
        controller.vars['library'].set('ExampleDesign')
        return controller

    def test_minimal_json_uses_current_library_and_leaves_cell_to_user(self):
        controller = self.controller()
        source = {'model': 'differential_inductor', 'parameters': {'inner_diameter': 120.5, 'width': 6, 'turns': 3},
                  'layers': {'body': 'M4', 'crossing': 'M3'}}
        with patch('backend.normalize_design', side_effect=identity):
            design = controller.validate_imported(source)
        self.assertEqual(design['library'], 'ExampleDesign')
        self.assertEqual(design['cell'], '')
        self.assertEqual((design['parameters']['inner_diameter'], design['parameters']['width'], design['parameters']['turns']),
                         (120.5, 6, 3))
        self.assertIs(design['parameters']['center_tap'], False)
        self.assertIn('Defaults used for:', controller.import_notice)
        self.assertIn('center_tap', controller.import_notice)
        self.assertIn('Enter a cell name', controller.import_notice)
        self.assertNotIn('library', source)

    def test_apply_minimal_json_fills_draft_without_cell(self):
        controller = self.controller()
        controller.vars['cell'].set('previous_cell')
        source = {'model': 'differential_inductor', 'parameters': {'width': 7.5, 'turns': 4}, 'layers': {}}
        with patch('backend.normalize_design', side_effect=identity), \
                patch.object(controller, 'switch_model'), patch.object(controller, '_save_body_draft'), \
                patch.object(controller, 'invalidate'):
            controller.apply_design(source)
        self.assertEqual(controller.vars['width'].get(), 7.5)
        self.assertEqual(controller.vars['turns'].get(), 4)
        self.assertEqual(controller.vars['cell'].get(), '')

    def test_explicit_cell_and_library_are_kept(self):
        controller = self.controller()
        source = {'model': 'differential_inductor', 'parameters': {'width': 7}, 'layers': {},
                  'library': 'ExampleDesign', 'cell': 'L_opt'}
        with patch('backend.normalize_design', side_effect=identity):
            design = controller.validate_imported(source)
        self.assertEqual((design['library'], design['cell']), ('ExampleDesign', 'L_opt'))
        self.assertNotIn('Enter a cell name', controller.import_notice)

    def test_unknown_parameters_and_layers_are_listed(self):
        controller = self.controller()
        with self.assertRaisesRegex(ValueError, r'Unknown parameters for differential_inductor: bogus, zeta'):
            controller.validate_imported({'model': 'differential_inductor', 'parameters': {'zeta': 1, 'width': 2, 'bogus': 3}})
        with self.assertRaisesRegex(ValueError, 'Unknown layer roles'):
            controller.validate_imported({'model': 'differential_inductor', 'parameters': {}, 'layers': {'secondary': 'M2'}})
        with self.assertRaisesRegex(ValueError, 'not available'):
            controller.validate_imported({'model': 'no_such_model', 'parameters': {}})
        with self.assertRaisesRegex(ValueError, 'not loaded'):
            controller.validate_imported({'model': 'differential_inductor', 'parameters': {}, 'library': 'Elsewhere'})

    def test_missing_library_selection_is_reported(self):
        controller = self.controller()
        controller.vars['library'].set('')
        with self.assertRaisesRegex(ValueError, 'Select a target library'):
            controller.validate_imported({'model': 'differential_inductor', 'parameters': {'width': 2}})

    def test_schema_files_keep_strict_behavior(self):
        controller = self.controller()
        design = controller.collect_design()
        design['parameters'].pop('turns')
        with patch('backend.normalize_design', side_effect=identity), self.assertRaisesRegex(ValueError, 'turns'):
            controller.validate_imported(dict(schema='tfgen.design.v2', design=design))


class SingleEMXCampaignTests(unittest.TestCase):
    def test_no_axis_sweep_is_one_candidate_with_full_campaign_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            campaign, rows = run_mocked(tmp, diff_inductor_source(), [])
            self.assertEqual(campaign.space.size, 1)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['status'], 'completed')
            directory = Path(tmp)
            meta = json.loads((directory / 'campaign.json').read_text())
            self.assertEqual(meta['space'], dict(mode='sweep', axes=[], dimensions=0, size=1))
            self.assertEqual(len(json.loads((directory / 'index.json').read_text())), 1)
            self.assertEqual(json.loads((directory / 'completion.json').read_text())['status'], 'completed')
            manifest = json.loads((directory / 'results' / 'manifest.json').read_text())
            self.assertEqual(len(manifest['records']), 1)
            self.assertTrue((directory / 'results' / manifest['records'][0]['file']).is_file())
            self.assertEqual(manifest['records'][0]['file'].rsplit('.', 1)[1], 's3p')


@unittest.skipUnless(os.environ.get('DISPLAY'), 'requires private Tk display')
class SingleEMXButtonTests(unittest.TestCase):
    def test_run_single_starts_a_no_axis_sweep_and_keeps_page_axes(self):
        import tkinter as tk
        from emx_page import EMXPage
        root = tk.Tk()
        try:
            current = dict(design=dict(model='ind', library='work', cell='base'),
                           fields=[dict(name='width', label='Width', type='float', current=2, min=1, max=10)])
            page = EMXPage(root, lambda: copy.deepcopy(current))
            page.pack(fill='both', expand=True)
            root.update()
            self.assertEqual(page.single_btn.cget('text'), 'Run single EMX')
            page.v['output'].set(tempfile.gettempdir())
            page.mode.set('optimize')
            page.axes = {'width': dict(name='width', sampling='linear', minimum=1, maximum=3, count=3)}
            page.objectives.delete('1.0', 'end')               # optimize mode without objectives
            page.opt['population'].set('')                      # and unusable optimizer inputs
            page.opt['seed'].set('')

            class FakeCampaign:
                run_id = 'single'
                is_running = False

                def __init__(self, source, config):
                    self.source, self.config, self.events = source, config, queue.Queue()

                def start(self):
                    self.is_running = True
            with patch('emx_campaign.Campaign', FakeCampaign):
                page.run_single()
            self.assertEqual(page.campaign.config['axes'], [])
            self.assertEqual(page.campaign.config['mode'], 'sweep')
            self.assertIn('width', page.axes)
            self.assertEqual(page.mode.get(), 'optimize')
            page.campaign.is_running = False
            page.progress.stop()
            page.destroy()
        finally:
            root.destroy()


if __name__ == '__main__':
    unittest.main()
