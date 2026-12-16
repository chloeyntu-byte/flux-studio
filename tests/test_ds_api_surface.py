"""The flux_api functions VCO Design Studio calls: present, callable, with the frozen signatures."""
import inspect
import unittest

import flux_api

# Frozen interface shared with VCO Design Studio: name -> signature.
DS_API = {
    'catalog': '()',
    'passive_registry': '(technology=None, tap_capable=False, offsets=True)',
    'passive_space': '(cls, prior=None, layout=None)',
    'check': '(design, technology=None, stored=False)',
    'sketch': '(design, technology=None, include_vias=True)',
    'version': '()',
    'form_rules': '(structure_id)',
    'eval_rule': '(expr, values, defaults=None, types=None, structure=None)',
    'form_values': '(structure_id, values)',
    'tap_capability': '(technology=None, structures=None, design=None, offsets=True)',
    'extent': '(design, technology=None)',
    'feasible_layouts': '(active, structures=None)',
    'compat': '()',
    'switch_structure': "(magnet, new_structure, technology=None, mode='footprint', iface=None, memory=True, overrides=None, max_extent=None, tap_reach=None, leg_targets=None, layout=None)",
    'design_digest': '(design, stored=False)',
    'canonical_design': '(design, stored=False)',
    'default_layers': '(model, technology, parameters=None, layers=None)',
    'generate': '(design, technology, include_geometry=True, stored=False, extend_legs=False, recorded_tap_landings=None)',
    'pins': '(geometry)',
    'quick_model': '(design, technology=None, f_hz=None, f0_hz=None, legs=None, elements=True, name=None, gate=None, pack=None)',
}


class DesignStudioApiSurfaceTests(unittest.TestCase):
    def test_all_twenty_functions_exist(self):
        self.assertEqual(len(DS_API), 20)
        missing = [name for name in DS_API if not callable(getattr(flux_api, name, None))]
        self.assertEqual(missing, [])

    def test_signatures_are_unchanged(self):
        for name, expected in DS_API.items():
            self.assertEqual(str(inspect.signature(getattr(flux_api, name))), expected, name)

    def test_hand_off_names_are_the_frozen_ones(self):
        import ds_handoff
        self.assertEqual(ds_handoff.HANDOFF_SCHEMA, 'ds.flux_handoff.v1')
        self.assertEqual(ds_handoff.REPORT_SCHEMA, 'flux.import_report.v1')


if __name__ == '__main__':
    unittest.main()
