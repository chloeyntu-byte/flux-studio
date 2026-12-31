"""Design Studio requests on the external UI API (GND port, PGS / ring overrides, preferred layout, TAP capability,
compat, extent, layouts for an Active signature, zh titles, store_as)."""
import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
import flux_api
import flux_form
import passive_registry as reg
from test_ds_ui_api import _port_cases
from test_passive_generic import tank_magnet

XFMR = {'name': 'L_XFMR', 'role': 'transformer', 'origin': [0, 0], 'orientation': 'R0',
        'port_map': {p: p for p in ('P1', 'P2', 'S1', 'S2')},
        'design': {'model': 'coplanar_transformer',
                   'parameters': {'winding_style': 'symmetric_interwoven', 'leg_placement': 'opposite',
                                  'inner_diameter': 100.0, 'primary_width': 8.0, 'secondary_width': 8.0,
                                  'primary_turns': 2, 'secondary_turns': 2, 'spacing': 3.0, 'coupling_gap': 3.0,
                                  'leg_length': 5.0, 'terminal_gap': 40.0, 'pgs_enabled': True, 'pgs_extent': 91.0,
                                  'ring_enabled': False},
                   'layers': {'body': 'M9', 'crossing': 'M8', 'tap': 'M7', 'pgs': 'M1', 'ground_route': 'M2',
                              'ring': 'AP'}}}


def _shielded(model, params):
    """The case with PGS and ring on, the ring just outside the drawn body (nominal stack)."""
    bare = flux_api.generate({'model': model, 'parameters': dict(params, pgs_enabled=False, ring_enabled=False)},
                             flux_api._nominal_technology(), include_geometry=False)
    body = bare['metrics']['body_extent']
    return dict(params, pgs_enabled=True, ring_enabled=True, pgs_extent=round(body, 1),
                ring_extent=round(body + 15, 1))


class GroundPortTests(unittest.TestCase):
    def test_registry_ground_port(self):
        registry = flux_api.passive_registry()
        for cls in ('inductor', 'transformer'):
            self.assertEqual(registry['classes'][cls]['ground'], ['GND'])
            self.assertNotIn('GND', registry['classes'][cls]['ports'])         # signal ports unchanged
        for entry in registry['structures']:
            gnd = entry['ground_ports']['GND']
            self.assertEqual(gnd['pins'], ['GND_PGS', 'GND_RING'])
            self.assertTrue(gnd['optional'])
            self.assertEqual(gnd['switch_any'], ['pgs_enabled', 'ring_enabled'])
            for layout in entry['port_layouts']:
                self.assertEqual(layout['ground'], {'GND_PGS': ['center', 0], 'GND_RING': ['top', 0]})
            self.assertNotIn('GND', reg.port_table(entry['id']))
        for entry in flux_api.catalog()['structures']:
            for layout in entry['semantics']['port_layouts']:
                self.assertEqual(layout['ground'], {'GND_PGS': ['center', 0], 'GND_RING': ['top', 0]})
        rule = reg.GROUND['GND']['enabled_when']
        for pgs in (True, False):
            for ring in (True, False):
                values = {'pgs_enabled': pgs, 'ring_enabled': ring}
                self.assertEqual(flux_api.eval_rule(rule, values), pgs or ring)
                self.assertEqual(reg.ground_present(values), pgs or ring)

STACK = ROOT / 'tests' / 'fixtures' / 'generic_d.json'


class TapCapabilityTests(unittest.TestCase):
    def test_a_technology_without_tap_metal_room_is_not_capable(self):
        tech = json.loads(STACK.read_text())
        tech['layers'] = [l for l in tech['layers'] if l['name'] in ('M1', 'M2')]
        tech['vias'] = [v for v in tech['vias'] if {v.get('lower'), v.get('upper')} <= {'M1', 'M2'}]
        caps = flux_api.tap_capability(tech, ['differential_inductor'])['structures']['differential_inductor']
        self.assertIsNone(caps['CT']['capable'])
        self.assertTrue(caps['CT']['codes'])


# STACK fixture, stacked defaults (2:2, width 8, spacing 8, inner 100; build 24 um): the smallest coupling_gap that
# draws (flux_ds.min_offset, grid 0.005 um) per registry layer set and TAP case (docs/FLUX_API.md 11.9 table)
# (0 on every layer set since a TAP stack finds its place beside the other winding; 11.08 .. 27.08 um before)
STACKED_G_MIN = {index: {'PCT': 0.0, 'SCT': 0.0, 'PCT+SCT': 0.0} for index in range(4)}
# DS e3 / e3n (LVS and CDL replay PASS): stacked 1:2 nested, both TAPs, coupling_gap 13.5, layer set 0 metals
E3 = {'model': 'stacked_transformer',
      'parameters': {'tap_lead': 'none', 'inner_diameter': 115.0, 'primary_width': 6.0, 'secondary_width': 6.0,
                     'primary_turns': 1, 'secondary_turns': 2, 'spacing': 3.0, 'leg_length': 5.0, 'terminal_gap': 36.0,
                     'primary_center_tap': True, 'secondary_center_tap': True, 'primary_terminal_gap': 17.0,
                     'leg_placement': 'same_side_nested', 'nested_outer': 'secondary', 'coupling_gap': 13.5,
                     'secondary_terminal_gap': 35.0, 'pgs_enabled': True, 'pgs_extent': 86.0, 'pgs_width': 1.0,
                     'pgs_spacing': 3.0, 'pgs_shape': 'octagon', 'pgs_connect_ring': False, 'ring_enabled': False},
      'layers': {'body': 'M9', 'secondary': 'M8', 'crossing': 'M7', 'tap': 'M6', 'secondary_tap': 'M6', 'lead': 'M9',
                 'pgs': 'M1', 'ring': 'AP', 'ground_route': 'M2'}}


class ReviewTapTests(unittest.TestCase):
    def test_rule_sized_probes_and_null_when_exhausted(self):
        tech = json.loads((ROOT / 'tests' / 'fixtures' / 'generic_d.json').read_text())
        for layer in tech['layers']:
            layer['min_width'] = 9.0
        caps = flux_api.tap_capability(tech, ['differential_inductor'])['structures']['differential_inductor']['CT']
        self.assertIs(caps['capable'], True)
        self.assertGreaterEqual(caps['probe']['parameters']['width'], 9.0)
        self.assertFalse(caps['at_defaults'])
        # the caller's own parameters
        own = {'model': 'differential_inductor', 'parameters': {'width': 12, 'inner_diameter': 150,
                                                                'pgs_enabled': False, 'ring_enabled': False}}
        checked = flux_api.tap_capability(tech, design=own)['structures']['differential_inductor']['CT']
        self.assertEqual(checked['design_check'], {'ok': True, 'codes': []})
        too_thin = dict(own, parameters=dict(own['parameters'], width=8))
        checked = flux_api.tap_capability(tech, design=too_thin)['structures']['differential_inductor']['CT']
        self.assertFalse(checked['design_check']['ok'])
        self.assertIs(checked['capable'], True)            # the probes still found an example
        # no metal room at all: never "false", null with the reason
        tiny = json.loads(STACK.read_text())
        tiny['layers'] = [l for l in tiny['layers'] if l['name'] in ('M1', 'M2')]
        tiny['vias'] = [v for v in tiny['vias'] if {v.get('lower'), v.get('upper')} <= {'M1', 'M2'}]
        caps = flux_api.tap_capability(tiny, ['differential_inductor'])['structures']['differential_inductor']['CT']
        self.assertIsNone(caps['capable'])
        self.assertEqual(caps['reason'], 'no_feasible_probe_found')
        self.assertTrue(caps['codes'])
        bad = flux_api.tap_capability(None, design={'model': 'nope'})
        self.assertEqual(bad['errors'][0]['code'], 'invalid_design')

    def test_probe_layer_set_is_the_registry_index(self):
        nominal = flux_api._nominal_technology()
        four = dict(copy.deepcopy(nominal), name='four_metals', technology='four_metals', nominal=False)
        keep = {'NM1', 'NM2', 'NM3', 'NM4'}
        four['layers'] = [l for l in four['layers'] if l['name'] in keep]
        four['vias'] = [v for v in four['vias'] if {v.get('lower'), v.get('upper')} <= keep]
        for tech in (four, nominal, str(STACK)):
            stack = reg._stack(tech)
            caps = flux_api.tap_capability(tech, offsets=False)
            for structure, cases in caps['structures'].items():
                for case, item in cases.items():
                    probe = item['probe']
                    if not probe or probe['layer_set'] is None:
                        continue
                    expected = reg._layer_set(reg.STRUCTURE_DATA[structure]['layer_sets'][probe['layer_set']], stack, {})
                    self.assertIsNotNone(expected, (structure, case, probe))
                    self.assertEqual({k: probe['layers'][k] for k in expected}, expected, (structure, case))

class CompatTests(unittest.TestCase):
    def test_commits_match_the_git_history(self):
        if not (ROOT / '.git').exists():
            self.skipTest('no git history (archive / package)')
        import subprocess
        import flux_ds

        def git(*args):
            done = subprocess.run(('git',) + args, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            return done.returncode, done.stdout.decode('utf-8', 'replace')
        if not flux_ds.REFERENCE:
            self.skipTest('no reference commit in this installation')
        if git('cat-file', '-e', flux_ds.REFERENCE + '^{commit}')[0] != 0:
            self.skipTest('reference commit not in this clone')
        self.assertEqual(git('merge-base', '--is-ancestor', flux_ds.REFERENCE, 'HEAD')[0], 0)
        records = list(flux_ds.STRUCTURE_COMPAT.values()) + list(flux_ds.LAYOUT_COMPAT.values()) + \
            list(flux_ds.FEATURES.values())
        for record in records:
            commit = record['since']
            if commit is None:
                code, text = git('show', '%s:%s' % (flux_ds.REFERENCE, record['file']))
                self.assertNotIn(record['marker'], text if code == 0 else '', record)
                continue
            code, text = git('show', '%s:%s' % (commit, record['file']))
            self.assertEqual(code, 0, record)
            self.assertIn(record['marker'], text, record)
            parents = git('rev-list', '--parents', '-n', '1', commit)[1].split()[1:]
            for parent in parents:
                code, text = git('show', '%s:%s' % (parent, record['file']))
                self.assertNotIn(record['marker'], text if code == 0 else '', record)
            in_ref = git('merge-base', '--is-ancestor', commit, flux_ds.REFERENCE)[0] == 0
            self.assertEqual(flux_ds.IN_REFERENCE[commit], in_ref, record)


def _extent_matrix():
    """Validation cases of extent(): every port layout, wide windings, half turns, long legs, long TAP leads,
    large PGS / ring and every tap_lead / tap_side."""
    tap = {'octagonal_inductor': {'center_tap': True}, 'differential_inductor': {'center_tap': True},
           'coplanar_transformer': {'primary_center_tap': True, 'secondary_center_tap': True},
           'stacked_transformer': {'primary_center_tap': True, 'coupling_gap': 28.8}}
    off = dict(pgs_enabled=False, ring_enabled=False)
    cases = [(m, dict(p, **off)) for m, p in _port_cases()]
    for m in tap:
        wide = {'width': 30, 'spacing': 3} if 'inductor' in m else \
            {'primary_width': 24, 'secondary_width': 24, 'spacing': 3, 'coupling_gap': 3}
        cases += [(m, dict(off, **wide)), (m, dict(off, leg_length=300)),
                  (m, dict(off, pgs_enabled=True, pgs_extent=300)),
                  (m, dict(off, ring_enabled=True, ring_extent=400, ring_width=20))]
        for lead in ('auto', 'routed', 'lateral', 'none'):
            cases.append((m, dict(off, tap_lead=lead, **tap[m])))
            if lead in ('auto', 'routed'):
                cases.append((m, dict(off, tap_lead=lead, tap_lead_end=300, **tap[m])))
            cases.append((m, dict(off, tap_lead=lead, leg_length=200, **tap[m])))
    cases += [('octagonal_inductor', dict(off, turns=2.5, width=20, center_tap=True)),
              ('octagonal_inductor', dict(off, turns=1, center_tap=True, tap_lead='lateral', leg_length=250))]
    for ts in ('leg_side', 'opposite_side'):
        for b in ({}, {'leg_placement': 'same_side_paired', 'primary_turns': 1, 'secondary_turns': 1},
                  {'leg_placement': 'same_side_nested', 'primary_turns': 1, 'secondary_turns': 2, 'inner_diameter': 200},
                  {'leg_placement': 'same_side_nested', 'primary_turns': 2, 'secondary_turns': 3, 'inner_diameter': 200}):
            for tp in ({'primary_center_tap': True}, {'secondary_center_tap': True}):
                for lead in ('auto', 'routed'):
                    cases.append(('coplanar_transformer', dict(b, tap_side=ts, tap_lead=lead, tap_lead_end=250,
                                                               **dict(off, **tp))))
    for t in (1.5, 2, 2.5):
        for lead in ('auto', 'routed', 'lateral'):
            cases.append(('octagonal_inductor', dict(off, turns=t, center_tap=True, tap_lead=lead, tap_lead_end=260)))
    for lead in ('auto', 'routed', 'lateral'):
        cases.append(('coplanar_transformer', dict(off, winding_style='legacy_spiral', primary_center_tap=True,
                                                   secondary_center_tap=True, tap_lead=lead)))
        cases.append(('stacked_transformer', dict(off, leg_placement='same_side_paired', coupling_gap=28.8,
                                                  primary_center_tap=True, tap_lead=lead, tap_lead_end=280)))
    cases += [('coplanar_transformer', dict(pgs_enabled=True, pgs_extent=250, pgs_shape='circle', ring_enabled=False)),
              ('stacked_transformer', dict(pgs_enabled=True, pgs_extent=120, ring_enabled=True, ring_extent=180,
                                           ring_shape='octagon'))]
    return cases


class FeasibleLayoutTests(unittest.TestCase):
    def test_every_registry_layout_finds_itself(self):
        for structure, data in reg.STRUCTURE_DATA.items():
            cls = reg.structure_class(structure)
            for layout in data['port_layouts']:
                legs = [dict(port=port, side=side, order=order) for port, (side, order) in layout['ports'].items()]
                out = flux_api.feasible_layouts({'class': cls, 'legs': legs})
                self.assertTrue(out['ok'], out['errors'])
                hits = [(o['structure'], o['layout'], o['move']) for o in out['layouts']]
                self.assertIn((structure, layout['id'], 'R0'), hits)
                for o in out['layouts']:
                    source = reg.STRUCTURE_DATA[o['structure']]['port_layouts'] if o['set'] is not None else \
                        flux_form.port_layouts(o['structure'])
                    ports = next(l for l in source if l['id'] == o['layout'])['ports']
                    self.assertEqual(reg.signature(ports, o['move']), out['signature'])

class ZhAndStoreAsTests(unittest.TestCase):
    def test_titles_and_exceptions_in_chinese(self):
        for entry in flux_api.catalog()['structures']:
            self.assertRegex(entry['title_zh'], r'[\u4e00-\u9fff]')
            self.assertRegex(entry['description_zh'], r'[\u4e00-\u9fff]')
            sem = entry['semantics']
            self.assertEqual(len(sem['exceptions_zh']), len(sem['exceptions']))
            self.assertEqual(flux_api.form_rules(entry['id'])['title_zh'], entry['title_zh'])

    def test_store_as_matches_registry_shared(self):
        for structure in reg.STRUCTURE_DATA:
            fields = {f['name']: f for f in flux_api.form_rules(structure)['fields']}
            for group, mapping in reg.SHARED.items():
                for key, name in mapping.items():
                    self.assertEqual(fields[name]['store_as'], dict(group=group, key=key, path='%s.%s' % (group, key)))
            self.assertFalse([n for n, f in fields.items() if 'store_as' in f and
                              n not in {v for m in reg.SHARED.values() for v in m.values()}])


if __name__ == '__main__':
    unittest.main()
