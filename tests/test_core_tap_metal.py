"""tap_metal: which metals take the place of library default underpass / TAP metals that find no room (generic stacks)."""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
import tap_metal

GENERIC = {name: json.loads((ROOT / 'tests' / 'fixtures' / ('generic_%s.json' % name)).read_text()) for name in 'abcd'}
OFF = dict(pgs_enabled=False, ring_enabled=False)
WIDE = dict(OFF, width=3)
BOTH = ('crossing', 'tap')


def stack(technology):
    return [item['name'] for item in sorted(technology['layers'], key=lambda item: -item['order'])]


def closer(technology, metal):
    """The highest metal with a spacing rule at least 1 um smaller than that of ``metal``."""
    rule = {item['name']: item['min_spacing'] for item in technology['layers']}
    return next(name for name in stack(technology) if rule[name] <= rule[metal] - 1)


class Bench(object):
    """A generator that draws with the metals in ``fits`` only (per role; a role without entry fits always)."""

    def __init__(self, warn=(), other=(), code='tap_contact_room', part='tap', **fits):
        self.fits, self.warn, self.other, self.code, self.part, self.drawn = fits, warn, other, code, part, []

    def __call__(self, layers):
        self.drawn.append((layers['crossing'], layers['tap']))
        errors = []
        for role in BOTH:
            if role in self.fits and layers[role] not in self.fits[role]:
                errors = [dict(part=role, code=self.code, fields=[role], short_um=1.25,
                               message='The contact needs 6 um; increase the gap or choose X.')]
                break
        if set(self.other) & {layers['crossing'], layers['tap']}:
            errors = [dict(part='body', code='turn_spacing', fields=['spacing'], message='Too close.')]
        found = set(self.warn) & {layers['crossing'], layers['tap']}
        return dict(ok=not errors, errors=errors,
                    warnings=[dict(part=self.part, code='metal_width', message='', fields=[])] if found else [])


class SettleTests(unittest.TestCase):
    def settle(self, bench, tech='a', parameters=OFF, roles=('tap',), used=None, **layers):
        names = stack(GENERIC[tech])
        chosen = dict(body=names[1], crossing=names[2], tap=names[0], pgs=names[-1], ring=names[3], ground_route=names[-2])
        self.layers = dict(chosen, **layers)
        return names, tap_metal.settle(bench, parameters, self.layers, GENERIC[tech], roles, used=used)

    def taps(self, bench):
        return [tap for unused, tap in bench.drawn]

    def test_highest_free_metal_that_draws(self):
        for tech in 'abcd':
            with self.subTest(tech=tech):
                names = stack(GENERIC[tech])
                unused, (layers, result, (note,)) = self.settle(Bench(tap=names[3:]), tech)
                self.assertEqual((layers['tap'], note['default_layer'], note['used_layer']), (names[3], names[0], names[3]))
                self.assertEqual((note['code'], note['short_um'], note['reason'], note['fields']),
                                 ('tap_layer_auto', 1.25, 'tap_contact_room', ['tap']))
                self.assertIn('The contact needs 6 um (1.250 um short).', note['message'])
                self.assertNotIn('choose X', note['message'])

    def test_the_underpass_alone(self):
        names = stack(GENERIC['a'])
        bench = Bench(crossing=names[4:])
        unused, (layers, result, (note,)) = self.settle(bench, roles=BOTH)
        self.assertEqual((layers['crossing'], layers['tap']), (names[4], names[0]))
        self.assertEqual((note['code'], note['part'], note['default_layer'], note['used_layer']),
                         ('crossing_layer_auto', 'crossing', names[2], names[4]))
        self.assertTrue(note['message'].startswith('Underpass metal %s ' % names[2]))
        # the TAP metal in use is no candidate, and is one when the design uses none
        self.assertNotIn(names[0], [crossing for crossing, tap in bench.drawn])
        bench = Bench(crossing=[names[0]])
        self.assertEqual(self.settle(bench, roles=('crossing',), used={'body', 'crossing'})[1][0]['crossing'], names[0])

    def test_one_role_before_both(self):
        names = stack(GENERIC['a'])
        unused, (layers, result, notes) = self.settle(Bench(tap=names[3:]), roles=BOTH)
        self.assertEqual((layers['crossing'], layers['tap'], len(notes)), (names[2], names[3], 1))

    def test_both_roles(self):
        names = stack(GENERIC['a'])
        bench = Bench(crossing=names[3:], tap=names[4:])
        unused, (layers, result, notes) = self.settle(bench, roles=BOTH)
        self.assertEqual((layers['crossing'], layers['tap']), (names[3], names[4]))
        self.assertEqual([note['code'] for note in notes], ['crossing_layer_auto', 'tap_layer_auto'])
        # The only metal that fits the underpass is the TAP's default: the TAP moves away.
        unused, (layers, result, notes) = self.settle(Bench(crossing=[names[3]]), roles=BOTH, tap=names[3])
        self.assertEqual((layers['crossing'], layers['tap']), (names[3], names[0]))
        self.assertEqual([note['reason'] for note in notes], ['tap_contact_room', 'same_layer'])
        # Not where the design names it.
        unused, (layers, result, notes) = self.settle(Bench(crossing=[names[3]]), roles=('crossing',), tap=names[3])
        self.assertEqual((layers, result['ok'], notes), (self.layers, False, []))

    def test_number_of_tries(self):
        for fits in (dict(crossing=[]), dict(tap=[]), dict(crossing=['M7'], tap=[]), dict(crossing=[], tap=[])):
            with self.subTest(fits=fits):
                bench = Bench(**fits)
                self.assertFalse(self.settle(bench, roles=BOTH)[1][2])
                self.assertLessEqual(len(bench.drawn), 1 + tap_metal.TRIES)

    def test_a_crossover_error_without_a_metal_is_the_underpass_metals(self):
        error = dict(part='body', code='crossover_room', fields=['inner_diameter'], message='')
        self.assertEqual([len(tap_metal.concerns([error], role)) for role in BOTH], [1, 0])
        error['fields'] = ['tap', 'inner_diameter']
        self.assertEqual([len(tap_metal.concerns([error], role)) for role in BOTH], [0, 1])

    def test_the_defaults_stay_when_they_draw(self):
        bench = Bench()
        names, (layers, result, notes) = self.settle(bench, roles=BOTH)
        self.assertEqual((layers, notes, len(bench.drawn)), (self.layers, [], 1))

    def test_a_known_result_is_not_drawn_again(self):
        bench = Bench(tap=[])
        names = stack(GENERIC['a'])
        layers = dict(body=names[1], crossing=names[2], tap=names[0])
        tap_metal.settle(bench, OFF, layers, GENERIC['a'], result=Bench(tap=[])(layers))
        self.assertEqual(self.taps(bench), names[3:3 + tap_metal.TRIES])      # and not more metals than that

    def test_metals_of_active_roles_are_left_out(self):
        names = stack(GENERIC['a'])
        bench = Bench(tap=names[3:])
        unused, (layers, result, notes) = self.settle(bench, parameters=dict(pgs_enabled=False, ring_enabled=True))
        self.assertEqual(layers['tap'], names[3])                        # the ring's: outside the coil, leads pass it
        self.assertFalse({names[1], names[2]} & set(self.taps(bench)))

    def test_a_metal_with_rule_findings_is_second_choice(self):
        names = stack(GENERIC['a'])
        self.assertEqual(self.settle(Bench(tap=names[3:], warn=names[3:5]))[1][0]['tap'], names[5])
        self.assertEqual(self.settle(Bench(tap=names[3:5], warn=names[3:5]))[1][0]['tap'], names[3])
        bench = Bench(tap=names[3:], warn=names, part='body')            # a thin winding: every metal has the finding
        self.assertEqual(self.settle(bench)[1][0]['tap'], names[3])
        self.assertEqual(self.taps(bench), [names[0], names[3]])

    def test_nothing_draws(self):
        names, (layers, result, notes) = self.settle(Bench(tap=[]))
        self.assertEqual((layers['tap'], result['ok'], notes), (names[0], False, []))
        error, = result['errors']
        self.assertEqual(error['tried'][0], dict(tap=names[3], reason='tap_contact_room'))
        self.assertIn('Tried instead, none draws: TAP %s (tap_contact_room), ' % names[3], error['message'])

    def test_advice_to_take_another_metal_goes_once_they_were_tried(self):
        for text, left in (('Reduce the width, change coupling_gap or choose another tap metal.', 'Reduce the width or change coupling_gap.'),
                           ('Change the diameter, reduce the width, or choose another tap metal.', 'Change the diameter or reduce the width.'),
                           ('Increase the gap to 3.515 um or the width to 4.030 um, or choose another crossing metal.',
                            'Increase the gap to 3.515 um or the width to 4.030 um.'),
                           ('increase the gap, the width or choose M7 as the TAP metal (smaller via).', 'increase the gap or the width.'),
                           ('increase the gap by 1.250 um, or choose a underpass metal with a smaller via', 'increase the gap by 1.250 um')):
            with self.subTest(text=text):
                self.assertEqual(tap_metal.without_metal_advice(text), left)

    def test_the_other_role_for_a_blocked_tap(self):
        """No TAP metal draws beside the default underpass, any does beside another."""
        names = stack(GENERIC['a'])
        bench = Bench(tap=[], code='tap_midpoint_blocked')
        layers = dict(body=names[1], crossing=names[0], tap=names[3])
        draw = lambda metals: bench(metals) if metals['crossing'] == names[0] else dict(ok=True, errors=[], warnings=[])
        chosen, result, (note,) = tap_metal.settle(draw, WIDE, layers, GENERIC['a'], BOTH)
        self.assertEqual((chosen['crossing'], chosen['tap']), (names[2], names[3]))
        self.assertEqual((note['code'], note['reason']), ('crossing_layer_auto', 'tap_midpoint_blocked'))
        self.assertLess(len(bench.drawn), 4)

    def test_a_landing_that_is_no_smaller_is_not_tried(self):
        names = stack(GENERIC['a'])
        close = closer(GENERIC['a'], names[3])                           # same landing, a much smaller spacing rule
        size = {name: tap_metal.landing(name, WIDE, dict(body=names[1]), GENERIC['a']) for name in names if name != names[1]}
        self.assertLess(size[names[3]][0], size[names[0]][0])
        self.assertGreaterEqual(size[names[4]][0], size[names[3]][0])
        bench = Bench(tap=[])
        self.assertEqual(self.settle(bench, parameters=WIDE)[1][2], [])
        self.assertEqual(self.taps(bench), [names[0], names[3], close])
        bench = Bench(tap=[], code='tap_lateral_blocked')                # a wire on the metal: its landing says nothing
        self.settle(bench, parameters=WIDE)
        self.assertEqual(self.taps(bench), [names[0]] + names[3:3 + tap_metal.TRIES])

    def test_a_stack_past_other_metals_is_tried(self):
        close = closer(GENERIC['a'], stack(GENERIC['a'])[3])
        names = stack(GENERIC['a'])                                      # names[3] passes names[2], names[0] does not
        bench = Bench(tap=[names[0]], code='tap_midpoint_blocked')
        self.assertEqual(self.settle(bench, parameters=WIDE, tap=names[3])[1][0]['tap'], names[0])
        bench = Bench(tap=[], code='tap_midpoint_blocked')
        self.settle(bench, parameters=WIDE, tap=names[3])
        self.assertEqual(self.taps(bench), [names[3], names[0], close])  # the others pass the same metals

    def test_other_errors_are_no_matter_of_these_metals(self):
        names = stack(GENERIC['a'])
        bench = Bench(tap=[], other=[names[0]])
        self.assertEqual(self.settle(bench, roles=BOTH)[1][2], [])
        self.assertEqual(self.taps(bench), [names[0]])
        bench = Bench(tap=[], other=names[3:])                           # ... nor of the next two
        self.assertEqual(self.settle(bench)[1][2], [])
        self.assertEqual(self.taps(bench), [names[0], names[3], names[4]])
        bench = Bench(tap=names[4:], other=[names[3]])                   # one alone may come with its landing
        self.assertEqual(self.settle(bench)[1][0]['tap'], names[4])

    def test_a_stack_without_vias_offers_nothing(self):
        technology = dict(GENERIC['a'], vias=[])
        self.assertEqual(tap_metal.candidates('tap', OFF, dict(body='M9', crossing='M8', tap='AP'), technology), [])


if __name__ == '__main__':
    unittest.main()
