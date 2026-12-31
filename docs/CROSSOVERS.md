# Crossovers: folded underpasses, landing sites, wide pads

`crossover.py` plans every X (two rings of one winding joined on a symmetry axis) whose underpass has no room on the
straight edge at the axis. It is used by the differential inductor and is available to structure packs. A builder
keeps its own straight-edge construction and asks for a plan only when that does not fit, so designs that could be
drawn before keep their exact shapes.

## What a plan may do

1. **Fold.** The crossing metal follows the ring's own centreline past the corner and lands further down: first on the
   straight edges (the one at the axis, then the next horizontal or vertical one), then on a 45-degree edge. The body
   metal of the ring starts at the landing, so both metals never run side by side.
2. **Slide the diagonal.** The 45-degree part may sit anywhere from the inner ring's edge up to the line of the inner
   ring's own 45-degree edge. If the outer edge is too short for it, the bridge first leaves radially.
3. **Pads of their own size.** A pad may be wider than the wire (centred, or moved to the free side) or shorter than the
   wire is wide, down to the two-cut minimum of the native via rules; a long pad may lie across the wire.

The two bridges of an X are mirror images and change metal at the same position, so the two arms keep equal lengths.

Guaranteed by the planner: every point is on the drawing grid; pads keep the given spacing to the other bridge, the
other rings, other landings and to the caller's obstacles, on every metal of the via stack; a pad leaves no notch
below the spacing next to a turn of its own wire; no wire end lies inside the mitre of a turn; a landing lies beyond every bridge
that crosses its ring.

## Objects

| Object | Meaning |
|---|---|
| `Frame(axis, mirror)` | window at `'top'`, `'bottom'`, `'left'` or `'right'`; `mirror=-1` exchanges the sides of the body bridge and the underpass |
| `Ring.octagon(r, w, grid)`, `Ring.square(...)`, `Ring(points, w, grid)` | half ring from the axis outwards. `with_span(low, high)`: arc positions a landing centre may use; `mirror_width`: width of the -x half when another winding owns it; `snap(t)`: position of the nearest grid point |
| `Pads(builder, lower, upper, w)` | landing sizes of a native via stack |
| `Cross(name, outer, inner, w, pads, over_width=None)` | one X; `name` is a string; `pads` may be `(outer pads, inner pads)` when the two rings differ in width; `over_width`: body bridge width when it differs from the underpass `w` |
| `Hop(name, ring, pads)` | a ring of another winding that passes the window on `pads.upper` |
| `box_shape`, `path_shape`, `polygon_shape` | obstacles, in local coordinates (`frame.local_box`, `frame.local`) |
| `plan_window(rings, crosses, hops, spacing, frame, obstacles)` | the plan of one window |
| `find_landing(path, start, stop, base, pads, shapes, spacing, frame, grid, ..., wire_widths=None)` | one landing anywhere on a wire between two arc positions: `(Landing or None, um missing, what is in the way)`; `wire_widths=(before, after)` when the wires on the two sides of the pad differ in width (a window passes underpass and ring width itself) |
| `biased_pad(pads, point, vertical, low, high)` | one pad on a straight wire with limited room on each side |
| `clear_joint(ring, box, spacing, limit)` | where to end the wire under a pad on the ring (a centre tap), so the next polygon keeps the spacing to that pad |
| `smallest_that_fits(fits, start, limit, step, most=14)` | a checked parameter value that can be drawn, close to the smallest one, for error messages; at most `most` trials |

Result: `plan.ok`; `plan.crosses[name]` with `under`, `over` (centrelines in drawing coordinates, outer landing to inner
landing), `outer`, `inner` (`Landing`: `draw(builder, part, net)`, `world_origin`, `world_box`, `t`, `direction`);
`plan.hops[name]` with `line` and `landing` (draw it with `side=1` and `side=-1`); `plan.arc(ring, side, to=t)` =
what is left of a half ring on the body metal; `plan.split(ring)` = arc position where a ring changes metal;
`plan.blocks(spacing, frame)` = its landings as obstacles for the next window; `plan.record()` for `metrics`.
When `plan.ok` is false: `plan.short` (um), `plan.where` = (X or hop, `'outer'|'inner'|'hop'|'bridges'`), `plan.blocker`.

In local coordinates the underpass runs from the outer ring at +x to the inner ring at -x. With `Frame('top')` that is
right to left; with `Frame('top', -1)` left to right.

## Example: nested 2:1

Rings 1 and 3 belong to L, ring 2 to M. The X of L joins rings 1 and 3; M stays closed and passes on the tap metal.

```python
rings = {1: Ring.octagon(r1, w, grid), 2: Ring.octagon(r2, w, grid), 3: Ring.octagon(r3, w, grid)}
pads = crossover.Pads(builder, layers['body'], layers['crossing'], w)
hop = crossover.Pads(builder, layers['body'], layers['tap'], w)
spacing = {metal: required_spacing(metal, w) for metal in pads.metals | hop.metals}
plan = crossover.plan_window(rings, [crossover.Cross('L', 1, 3, w, pads)], [crossover.Hop('M', 2, hop)],
                             spacing, crossover.Frame('top'))
if not plan.ok:
    ...                                 # error with plan.short / plan.where; smallest_that_fits for the remedy
x, m = plan.crosses['L'], plan.hops['M']
builder.add_path(x.under, w, layers['crossing'], 'crossing', 'L', whole=True)
builder.add_path(x.over, w, layers['body'], 'crossing', 'L', whole=True)
x.outer.draw(builder, 'crossing', 'L')
x.inner.draw(builder, 'crossing', 'L')
builder.add_path(m.line, w, layers['tap'], 'body', 'M', whole=True)
for side in (1, -1):
    m.landing.draw(builder, 'crossing', 'M', side)
    for ring, net in ((1, 'L'), (2, 'M'), (3, 'L')):
        builder.add_path(plan.arc(ring, side), w, layers['body'], 'body', net, whole=True)
```

`whole=True` keeps a wire that ends shortly after a turn in one polygon.

`tests/crossover_cases.py` draws this and the 3:2 coil completely.

## Two X in one window, other rings, two windows

* X whose radial ranges overlap go into one call, outermost first: `[Cross('L', 1, 3, ...), Cross('M', 2, 4, ...)]`.
  Their diagonals are kept parallel at the required spacing; body bridges of both leave on the same side.
* Every ring that passes the window belongs in `rings`, also without an X: it is an obstacle for wide pads. A ring that lies
  between the two rings of an X must have an X or a `Hop` itself.
* A ring that carries an X at two axes: plan the tighter window first, then limit the other one with
  `ring.with_span(high=ring.length - plan.split(key) - pad length - spacing)` and pass `plan.blocks(...)` as obstacles. For axes
  90 degrees apart (side and top) use `ring.length / 2` instead of `ring.length`; the wire between them is
  `ring.arc(t_top, ring.length / 2 - t_side)`.
* TAP leads, legs and ground links are obstacles too when their metal is one of `pads.metals`.

## Records

The differential inductor writes `metrics.crossover_plan` when a plan was used: per X the `mode` (`flat`, `folded`, with
`_wide_pad` when a pad is wider than the wire), and per landing the edge, direction, position along the ring, pad size and offset.
