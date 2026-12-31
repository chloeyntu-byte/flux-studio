"""Metals of a design that names none for its underpass or its TAP.

The library default is taken wherever the design draws with it.  Where a via landing or the wires on it find no room, the
other metals of the stack are tried from the top down, and the first ones that draw take its place (warnings
``crossing_layer_auto`` / ``tap_layer_auto``: the default metal, what it lacks, the metal used).  A metal the design names
is never replaced.  One role is changed where that is enough -- first the one the error is about, then the other: a TAP
stack may be in the way of the underpass metal -- both only when no single change draws.  So a design with both metals
automatic draws where it would with one of them named.  When nothing draws, the errors say what was tried.

A candidate has a via chain from the winding metal and carries no other role the design uses; everything else (metals
that must differ, spacings, shorts) is decided by the generator itself, which draws the design with the candidate.
Choices no better than a failed one are left out (_Search.hopeless), so that a refusal does not take long.
"""
import re

import geometry as common

ROLES = ('crossing', 'tap')                     # the roles that may be automatic
WARNINGS = {'crossing': 'crossing_layer_auto', 'tap': 'tap_layer_auto'}
NAMES = {'crossing': 'Underpass metal', 'tap': 'TAP metal'}
# Rule findings that make a candidate second choice when the design may be drawn with findings (rule_policy warn).
FINDINGS = {'metal_width', 'metal_spacing', 'same_net_spacing', 'tap_spacing', 'via_spacing', 'cut_spacing'}

# Errors about the landings of a crossover; they are the underpass metal's where they name no metal role.
CROSSOVER = {'symmetric_crossover_room', 'paired_crossover_room', 'crossover_room', 'top_bridge_room', 'inner_leg_position'}
# Errors about the via landing on the winding: a metal whose landing is no smaller cannot answer them.
LANDING = CROSSOVER | {'terminal_slot_room', 'tap_contact_room', 'via_width'}
# Errors about a TAP stack beside other shapes.  Those depend on both metals: their landings, and which stack passes the
# metal of the other (the deeper one of two on the same side of the winding).
STACK = {'tap_midpoint_blocked', 'tap_contact_notch'}
TRIES = 8                       # drawn at most: designs that no metal answers must not take long
# Advice to take another metal, void once the other metals were tried.
ADVICE = re.compile(r'(?P<last>, (?!\d)(?:(?!, | or |\. ).)*)?,? or choose (?:an?other (?:crossing|tap|TAP|underpass) metal|a (?:TAP|underpass) metal with a smaller via|'
                    r'\S+ as the (?:TAP|underpass) metal(?: \(smaller via\))?)(?=[.;]|$)')


def without_metal_advice(message):
    """``message`` without the advice to take another metal; "a, b or choose ..." becomes "a or b"."""
    return ADVICE.sub(lambda found: (' or ' + found.group('last')[2:]) if found.group('last') else '', message)


def concerns(errors, role):
    """The errors another metal for ``role`` may answer."""
    found = []
    for error in errors or []:
        roles = {error.get('part')} | set(error.get('fields') or ())
        if role in roles or (role == 'crossing' and error.get('code') in CROSSOVER and not roles & set(ROLES)):
            found.append(error)
    return found


def candidates(role, parameters, layers, technology, used=None):
    """Metals that may replace layers[role], highest first.  ``used``: the roles the design uses (None: all).  The metal
    of the ground ring stays a choice: the ring lies outside the coil, and leads change metal to pass it."""
    taken = {metal for other, metal in layers.items() if (other == role or used is None or other in used) and
             other != 'ring' and common.shielding_role_active(other, parameters)}
    stack = sorted(technology.get('layers', []), key=lambda item: item.get('order') or 0, reverse=True)
    return [item['name'] for item in stack if item['name'] not in taken and
            common._chain(technology, layers.get('body'), item['name'])]


def landing(name, parameters, layers, technology):
    """Sizes of the via landing between the winding metal and ``name``, one pair per winding width; None: no landing."""
    sizes = []
    for key in ('width', 'primary_width', 'secondary_width'):
        if isinstance(parameters.get(key), (int, float)):
            builder = common.GeometryBuilder(parameters, dict(layers, tap=name), technology)
            size = builder.landing_size(layers['body'], name, float(parameters[key]))
            if size is None or builder.errors:
                return None
            sizes += [float(value) for value in size[:2]]
    return sizes


class _Search(object):
    """The choices of metals for the automatic roles, best first, without those that a failed one rules out."""

    def __init__(self, parameters, layers, technology, roles, used):
        self.parameters, self.layers, self.technology, self.roles, self.used = parameters, layers, technology, roles, used
        self.drawn = []                         # (layers, errors) of the failed choices, the defaults first
        self.failed = []                        # what they rule out: (role or None for both metals, sizes, relation)
        self.sizes, self.left_out = {}, 0

    def size(self, role, layers):
        """What a role takes up around its via: the landing sizes and the spacing on its metal; None: unknown, (): the
        design does not use the role."""
        name = layers.get(role)
        if self.used is not None and role not in self.used or not name:
            return ()
        if name not in self.sizes:
            found = landing(name, self.parameters, layers, self.technology)
            rule = next((item for item in self.technology.get('layers', []) if item['name'] == name), {})
            self.sizes[name] = found and found + [float(rule.get('min_spacing') or 0)] or None
        return self.sizes[name]

    @staticmethod
    def smaller(new, old):
        """A smaller landing, or a spacing smaller by an amount that counts beside the landing (a fifth of it)."""
        return bool(new) and (any(a < b - 1e-9 for a, b in zip(new[:-1], old[:-1])) or new[-1] < old[-1] - 0.2 * min(old[:-1]))

    def relation(self, layers):
        """Which of the two stacks passes the metal of the other role."""
        under, tap = ({metal for via in common._chain(self.technology, layers['body'], layers.get(role)) or ()
                       for metal in (via['lower'], via['upper'])} if self.size(role, layers) else set() for role in ROLES)
        return layers.get('tap') in under, layers.get('crossing') in tap

    def fail(self, layers, errors):
        self.drawn.append((layers, errors))
        for error in errors or []:
            for role in ROLES:
                if concerns([error], role):
                    if error.get('code') in STACK:
                        self.rule_out_like(layers)
                    elif error.get('code') in LANDING and self.size(role, layers):
                        self.failed.append((role, [self.size(role, layers)], None))
                    elif error.get('code') in LANDING or role == 'crossing':
                        self.failed.append((role, layers[role], None))

    def rule_out_like(self, layers):
        """No choice whose stacks lie the same way and are no smaller."""
        self.failed.append((None, [self.size(item, layers) for item in ROLES], self.relation(layers)))

    def hopeless(self, layers):
        """A failed choice was no worse."""
        for role, before, relation in self.failed:
            if isinstance(before, str):
                if layers[role] == before:
                    return True
                continue
            if relation is not None and relation != self.relation(layers):
                continue
            now = [self.size(item, layers) for item in (ROLES if role is None else (role,))]
            if None not in now + before and not any(self.smaller(new, old) for new, old in zip(now, before)):
                return True
        return False

    def choices(self, first):
        """Layers with one role changed (those of ``first`` before the other), then with both."""
        others = {role: candidates(role, self.parameters, {key: metal for key, metal in self.layers.items() if
                                                          key == role or key not in self.roles}, self.technology, self.used)
                  for role in self.roles}
        for role in sorted(self.roles, key=lambda role: role not in first):
            for name in others[role]:
                yield dict(self.layers, **{role: name})
        if len(self.roles) == 2:
            for under in others['crossing']:
                for tap in others['tap']:
                    yield dict(self.layers, crossing=under, tap=tap)

    def next_choices(self, first):
        for trial in self.choices(first):
            if trial.get('crossing') == trial.get('tap') and set(ROLES) <= (self.used or set(ROLES)):
                continue
            if self.hopeless(trial):
                self.left_out += 1
            else:
                yield trial


def settle(draw, parameters, layers, technology, roles=('tap',), result=None, used=None):
    """(layers, result, notes) of a design whose metals of ``roles`` are the library defaults.

    ``draw(layers)`` generates the design; ``result``: what it gave for ``layers`` when that is known already; ``used``:
    the roles the design uses.  ``notes`` (the warnings, one per changed role) is empty where the defaults stay: the
    design draws, the problem is not these metals', or no metal draws (the errors then say what was tried)."""
    result = draw(layers) if result is None else result
    roles = [role for role in ROLES if role in roles and layers.get(role)]
    first = [] if result.get('ok') else [role for role in roles if concerns(result.get('errors'), role)]
    if not first:
        return layers, result, []
    search = _Search(parameters, layers, technology, roles, used)
    search.fail(layers, result['errors'])
    second, more, elsewhere, tries = None, False, False, 0
    for trial in search.next_choices(first):
        changed = [role for role in roles if trial[role] != layers[role]]
        if second and changed != second[3]:
            break                               # a choice without findings is looked for among the like only
        if tries == TRIES:
            more = True
            break
        tries += 1
        drawn = draw(trial)
        if drawn.get('ok'):
            found = trial, drawn, _notes(search, changed, trial), changed
            if clean(drawn):
                return found[:3]
            second = second or found
            search.rule_out_like(trial)         # its findings come with the landings
        else:
            search.fail(trial, drawn.get('errors'))
            if not any(concerns(drawn.get('errors'), role) for role in ROLES):
                if elsewhere:
                    break                       # what is left is no matter of the metals
                elsewhere = True                # another landing may move it: only the like is ruled out
                search.rule_out_like(trial)
    if second:
        return second[:3]
    return layers, _refused(search, result, roles, more), []


def _refused(search, result, roles, more):
    """The result on the defaults; its errors about the automatic metals say what was tried instead."""
    tried = [dict({role: layers[role] for role in roles}, reason=(errors or [{}])[0].get('code')) for layers, errors in search.drawn[1:]]
    names = {'crossing': 'underpass', 'tap': 'TAP'}
    text = ', '.join('%s (%s)' % (' with '.join('%s %s' % (names[role], item[role]) for role in roles), item['reason']) for item in tried)
    text = ' Tried instead, none draws: %s.' % text if tried else ' No other metal has a smaller landing.'
    if more:
        text += ' Other metals were not tried.'
    elif tried and search.left_out:
        text += ' The remaining metals need no less room.'
    errors, about = [], False
    for error in result['errors']:
        if any(concerns([error], role) for role in roles):
            message = without_metal_advice(error['message'])
            error = dict(error, message=message if about else message + ('' if message.endswith('.') else '.') + text, tried=tried)
            about = True
        errors.append(error)
    return dict(result, errors=errors)


def _notes(search, changed, trial):
    """The warnings of the roles changed: why the default could not stay beside the other metal chosen."""
    notes = []
    for role in changed:
        other = ROLES[1 - ROLES.index(role)]
        if trial.get(other) == search.layers[role] and not concerns(search.drawn[0][1], role):
            notes.append(_note(role, search.layers, trial, None, other))
            continue
        beside = dict(trial, **{role: search.layers[role]})
        errors = next((errors for layers, errors in search.drawn if layers == beside and errors), search.drawn[0][1])
        notes.append(_note(role, search.layers, trial, errors))
    return notes


def clean(result):
    """No finding another metal could avoid: a winding drawn too thin gives width findings with every metal."""
    found = [warning for warning in result.get('warnings') or [] if warning.get('code') in FINDINGS]
    thin = any(warning['code'] == 'metal_width' and warning.get('part') == 'body' for warning in found)
    return not {warning['code'] for warning in found} - ({'metal_width'} if thin else set())


def _note(role, before, after, errors, taken_by=None):
    default, used, name = before[role], after[role], NAMES[role]
    note = {'part': role, 'code': WARNINGS[role], 'fields': [role], 'default_layer': default, 'used_layer': used}
    advice = ' Name the %s yourself to keep it.' % (name if name.startswith('TAP') else name.lower())
    if taken_by:
        note.update(reason='same_layer', message='%s %s (the library default) now carries the %s, %s is used instead.%s' % (
            name, default, 'underpass' if taken_by == 'crossing' else 'TAP', used, advice))
        return note
    error = (concerns(errors, role) or errors)[0]
    # what is wrong, without the advice that follows it
    problem = re.split(r'; (?=increase|reduce|choose|switch|inner_diameter|no inner)|: increase|, or choose|\. (?=Increase|Reduce|Choose|Change)',
                       error['message'])[0].rstrip('. ')
    if error.get('short_um') is not None:
        problem += ' (%.3f um short)' % error['short_um']
        note['short_um'] = error['short_um']
    note.update(reason=error.get('code'), message='%s %s (the library default) finds no room, %s is used instead. On %s: %s.%s' % (
        name, default, used, default, problem, advice))
    return note
