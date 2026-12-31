"""Small nested coils drawn straight from crossover.plan_window (no structure pack): test and documentation cases."""
import math

import crossover
import geometry as common

OFF = dict(pgs_enabled=False, ring_enabled=False, pgs_connect_ring=False)


def nested(technology, layers, inner_diameter, width, gap, big_turns=2):
    """L (big_turns) interleaved with M (big_turns - 1), rings 1.. from outside in, odd rings L; no legs.

    X of L number c joins rings 2c-1 and 2c+1, X of M number c rings 2c and 2c+2, both on the same axis, axes
    alternate.  The last X of L crosses M's innermost ring, which passes on the tap metal.
    Returns (builder, {axis: WindowPlan}); builder.errors holds what does not fit.
    """
    builder = common.GeometryBuilder(dict(OFF), layers, technology)
    grid, total = builder.grid, 2 * big_turns - 1
    pitch = builder.grid_ceil(width + gap)
    first = builder.grid_ceil(inner_diameter / 2.0 + width / 2.0)
    rings = {g: crossover.Ring.octagon(first + (total - g) * pitch, width, grid) for g in range(1, total + 1)}
    owner = {g: 'P' if g % 2 else 'S' for g in rings}
    pads = crossover.Pads(builder, layers['body'], layers['crossing'], width)
    hop = crossover.Pads(builder, layers['body'], layers['tap'], width)
    if not (pads.ok and hop.ok):
        return builder, {}
    spacing = {m: common._spacing(builder.rules[m], max(width, min(pads.options()[0][:2])), 2 * rings[1].top, True)
               for m in pads.metals | hop.metals}
    plans = {}
    for c in range(big_turns - 1, 0, -1):                       # innermost window first: it has the least room
        axis = 'top' if c % 2 else 'bottom'
        frame = crossover.Frame(axis)
        crosses = [crossover.Cross('P%d' % c, 2 * c - 1, 2 * c + 1, width, pads)]
        hops = []
        if c < big_turns - 1:
            crosses.append(crossover.Cross('S%d' % c, 2 * c, 2 * c + 2, width, pads))
        else:
            hops.append(crossover.Hop('S', 2 * c, hop))
        room = max(max(size[:2]) for size in pads.options()) + max(spacing.values())
        limited, blocks = {}, []
        for g, ring in rings.items():
            used = [plan.split(g) for other, plan in plans.items() if plan.split(g) is not None]
            limited[g] = ring.with_span(high=ring.length - max([ring.flat] + [t + room for t in used]))
        for plan in plans.values():
            blocks += plan.blocks(max(spacing.values()) + 2 * grid, frame)
        plan = crossover.plan_window(limited, crosses, hops, spacing, frame, blocks)
        if not plan.ok:
            builder.errors.append(dict(code='room', message='%s %.3f %s' % (plan.where, plan.short, plan.blocker)))
            return builder, plans
        # Two windows on one axis (every other c) would need merging; these cases stop at two axes.
        plans[axis] = plan
    split = lambda g, axis: (plans[axis].split(g) if axis in plans else None) or 0.0
    for g, ring in rings.items():
        for side in (1, -1):
            builder.add_path(ring.arc(split(g, 'top'), ring.length - split(g, 'bottom'), side), width, layers['body'],
                             'body', owner[g], feature='half_ring', whole=True)
    for plan in plans.values():
        for x in plan.crosses.values():
            net = owner[x.cross.outer]
            builder.add_path(x.under, width, layers['crossing'], 'crossing', net, feature='underpass', whole=True)
            builder.add_path(x.over, width, layers['body'], 'crossing', net, feature='bridge', whole=True)
            x.outer.draw(builder, 'crossing', net)
            x.inner.draw(builder, 'crossing', net)
        for h in plan.hops.values():
            net = owner[h.hop.ring]
            builder.add_path(h.line, width, layers['tap'], 'body', net, feature='hop', whole=True)
            h.landing.draw(builder, 'crossing', net, 1)
            h.landing.draw(builder, 'crossing', net, -1)
    builder.geometry['metrics']['windows'] = {axis: plan.record() for axis, plan in plans.items()}
    return builder, plans
