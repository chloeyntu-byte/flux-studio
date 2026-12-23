"""The public core without any structure pack computes nothing for the structures the packs provide.

For each pack structure (octagonal inductor, coplanar and stacked transformers) the catalog, form rules, rule
evaluation, option checks, TAP capability, extent, check and sketch give a structured refusal or an empty result:
no combination rows, no constraints, no TAP rules, no symmetry tag, no port layouts.  A stored design of the former
implicit 1:1 transformer (and a coplanar design file) reports that the coplanar transformer pack is needed.
Uses only the fictional example technology.
"""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import backend
import flux_api
import flux_ds
import flux_form
import leg_gaps
import passive_registry
import structure_rules
import structures
from pack_support import isolate_packs
from core_only import setUpModule  # noqa: F401,E402

TECH = json.loads((ROOT / 'examples' / 'generic_technology.json').read_text())
PACK_STRUCTURES = ('octagonal_inductor', 'coplanar_transformer', 'stacked_transformer')
TWO_WINDING = dict(primary_turns=2, secondary_turns=1, winding_style='symmetric_interwoven',
                   leg_placement='same_side_nested', primary_center_tap=True, secondary_center_tap=True,
                   tap_side='opposite_side', tap_lead='routed', crossing_style='direct')
PARAMETERS = {'octagonal_inductor': dict(turns=2.5, center_tap=True),
              'coplanar_transformer': TWO_WINDING, 'stacked_transformer': TWO_WINDING}


class CoreWithoutPacksTests(unittest.TestCase):
    def setUp(self):
        isolate_packs(self, disable=True)
        backend.models()

    def test_nothing_is_registered(self):
        self.assertEqual([item['id'] for item in backend.models()], ['differential_inductor'])
        self.assertEqual(structure_rules.registered(), [])
        self.assertEqual(sorted(passive_registry.STRUCTURE_DATA), ['differential_inductor'])

    def test_catalog_has_no_pack_structure_facts(self):
        catalog = flux_api.catalog()
        self.assertEqual([entry['id'] for entry in catalog['structures']], ['differential_inductor'])
        self.assertEqual(catalog['reason_precedence'], ['leg_gap_infeasible'])
        self.assertEqual(set(catalog['reason_codes']), {'leg_gap_infeasible'})
        self.assertEqual(catalog['reason_codes_zh'], {})
        self.assertEqual(catalog['semantics']['inconsistencies'], [])
        self.assertNotIn('placement', catalog['semantics'])
        self.assertNotIn('tap_side', catalog['semantics'])
        entry = catalog['structures'][0]
        self.assertNotIn('options', entry)
        self.assertEqual(len(entry['combinations']), 1)
        names = {item['name'] for item in entry['parameters']}
        self.assertFalse(names & {'winding_style', 'leg_placement', 'primary_turns', 'tap_side'})
        for item in entry['parameters']:
            self.assertEqual(item['requires'], [])
            self.assertEqual(item['excludes'], [])

    def test_combination_helpers_are_not_in_the_core(self):
        for name in ('coplanar_combination', 'combination_matrix', 'combination_styles', 'turn_class', 'TURN_CLASSES',
                     'infer_leg_placement', 'WINDING_STYLES', 'LEG_PLACEMENTS', 'CROSSING_STYLES',
                     '_TRANSFORMER_SCHEMA', '_STACKED_SCHEMA', '_INDUCTOR_SCHEMA', 'IMPLICIT_DEFAULTS',
                     'secondary_tap_required'):
            self.assertFalse(hasattr(structures, name), name)
        for name in ('combination_issue', 'gaps_equal', 'effective', 'requested', 'tap_side', 'TAP_SIDES',
                     'GAP_FIELDS', 'axis_layout', 'axis_tap_plan', 'paired_exit_sign'):
            self.assertFalse(hasattr(leg_gaps, name), name)

    def test_rules_give_no_answer_for_pack_structures(self):
        for model in PACK_STRUCTURES:
            p = PARAMETERS[model]
            self.assertIsNone(structures.option_issue(model, p), model)
            self.assertIsNone(structures.symmetry_tag(model, p), model)
            self.assertEqual(structures.inferred_values(model, p), {}, model)
            # TAP metal: only the generic rule (a centre TAP switched on), none of the structure's own rules
            off = dict(p, center_tap=False, primary_center_tap=False, secondary_center_tap=False)
            self.assertFalse(structures.tap_layer_required(model, off), model)      # coplanar |dN| = 1 hop: pack rule
            self.assertFalse(structures.role_required(model, 'tap', off), model)
            for role in ('secondary_tap', 'lead'):
                self.assertFalse(structures.role_required(model, role, p), (model, role))
            self.assertEqual(flux_form.constraints(model), [], model)
            self.assertIsNone(flux_form.first_violation(model, p), model)
            self.assertEqual(flux_form.port_layouts(model), [], model)
            self.assertIsNone(flux_form.port_layout_of(model, p), model)
            self.assertNotIn(model, flux_form.STRUCTURE_SEMANTICS)
            self.assertFalse(any(key[0] == model for key in flux_form.MODEL_TEXT_ZH))
            self.assertFalse(flux_ds._off_axis_tap(model, p), model)
            # with every TAP switched on: still no TAP metal and no exit side for a structure whose pack is missing
            on = dict(p, center_tap=True, primary_center_tap=True, secondary_center_tap=True)
            self.assertFalse(structures.tap_layer_required(model, on), model)
            self.assertFalse(structures.role_required(model, 'tap', on), model)
            self.assertEqual(flux_ds._routed_sides(model, on, ['CTAP', 'PCT', 'SCT']), set(), model)
            self.assertNotIn(model, flux_ds.OFFSET_PARAM)
            self.assertNotIn(model, flux_ds.STRUCTURE_COMPAT)
        self.assertNotIn('transformer', flux_ds.TAP_CASES)
        self.assertEqual(passive_registry.STYLE_FIELDS, ('leg_quantization',))
        # field_applies reads missing keys from the differential defaults only (no two-winding styles)
        self.assertNotIn('winding_style', structures.style_defaults())
        self.assertNotIn('leg_placement', structures.style_defaults())

    def test_form_rules_and_eval_rule_refuse_pack_structures(self):
        for model in PACK_STRUCTURES:
            with self.assertRaisesRegex(ValueError, 'unknown structure'):
                flux_api.form_rules(model)
            with self.assertRaisesRegex(ValueError, 'unknown structure'):
                flux_api.eval_rule({'param': 'tap_lead', 'eq': 'auto'}, {}, structure=model)
            with self.assertRaisesRegex(ValueError, 'unknown structure'):
                flux_api.form_values(model, PARAMETERS[model])
        # the evaluator itself stays generic
        self.assertTrue(flux_api.eval_rule({'param': 'primary_turns', 'gt': 1}, {'primary_turns': 2}))

    def test_check_generate_extent_sketch_are_structured_refusals(self):
        for model in PACK_STRUCTURES:
            design = {'model': model, 'parameters': dict(PARAMETERS[model])}
            for out in (flux_api.check(design), flux_api.check(design, stored=True),
                        flux_api.generate(design, TECH), flux_api.sketch(design)):
                self.assertFalse(out['ok'], model)
                error = out['errors'][0]
                self.assertEqual(error['code'], 'invalid_design', (model, out['errors']))
                self.assertEqual(set(error), {'part', 'code', 'message', 'fields'})
                self.assertIn('needs the %s structure pack' % model, error['message'])
                self.assertNotIn('structure_options', out)
            out = flux_api.extent(design, TECH)
            self.assertFalse(out['ok'])
            self.assertIn('needs the %s structure pack' % model, out['errors'][0]['message'])
            self.assertNotIn('coil_bounds', out)

    def test_tap_capability_lists_only_the_built_in_structure(self):
        out = flux_api.tap_capability(TECH, offsets=False)
        self.assertEqual(sorted(out['structures']), ['differential_inductor'])
        self.assertEqual(sorted(out['structures']['differential_inductor']), ['CT'])
        design = {'model': 'stacked_transformer', 'parameters': {}}
        out = flux_api.tap_capability(TECH, design=design, offsets=False)
        self.assertEqual(out['structures'], {})
        self.assertEqual(out['errors'][0]['code'], 'invalid_design')

    def test_stored_implicit_and_coplanar_files_need_the_coplanar_pack(self):
        implicit_v1 = {'parameters': {'inner_diameter': 110, 'inner_width': 10, 'outer_width': 10, 'gap': 8}}
        implicit = dict(implicit_v1, model='transformer_implicit', structure='layout_v2')
        coplanar = {'model': 'coplanar_transformer', 'parameters': {'primary_turns': 1, 'secondary_turns': 1}}
        for design in (implicit_v1, implicit, coplanar):
            self.assertEqual(structures.migrate_design(json.loads(json.dumps(design))), design)
            self.assertEqual(structures.apply_import_defaults(json.loads(json.dumps(design))), design)
            for stored in (True, False):
                out = flux_api.check(json.loads(json.dumps(design)), stored=stored)
                self.assertFalse(out['ok'])
                error = out['errors'][0]
                self.assertEqual(error['code'], 'invalid_design', error)
                self.assertIn('coplanar_transformer structure pack (coplanar transformer)', error['message'])
                self.assertTrue(error['message'].startswith(('Structure pack required', 'Unsupported body model')))
            with self.assertRaises(structures.PackRequired) as caught:
                backend.normalize_design(json.loads(json.dumps(design)))
            self.assertEqual(caught.exception.structure, 'coplanar_transformer')
            with self.assertRaisesRegex(ValueError, 'coplanar_transformer.*structure pack'):
                flux_api.design_digest(json.loads(json.dumps(design)), stored=True)

    def test_differential_inductor_still_works(self):
        design = {'model': 'differential_inductor', 'parameters': dict(turns=2, center_tap=True, pgs_enabled=False,
                                                                       ring_enabled=False)}
        self.assertTrue(flux_api.check(design)['ok'])
        out = flux_api.generate(design, TECH)
        self.assertTrue(out['ok'], out['errors'])
        self.assertEqual(out['structure_options']['symmetry_intent'], 'self')
        self.assertTrue(structures.tap_layer_required('differential_inductor', {'center_tap': True}))
        self.assertTrue(flux_api.extent(design, TECH)['ok'])


if __name__ == '__main__':
    unittest.main()
