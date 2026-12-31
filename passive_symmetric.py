"""Generic symmetric serial inductor with optional physical midpoint tap.

The topology is independent of any one foundry. All via stacks come from the
supplied technology and same-net contacts are screened for accidental bypass.
"""
import math
import crossover
import geometry as common

DEFAULTS = dict(inner_diameter=100, width=8, spacing=8, turns=2,
                leg_length=45, terminal_gap=12, center_tap=False, rule_policy='warn')


def _error(part, code, message, fields=()):
    return dict(part=part, code=code, message=message, fields=list(fields))


def _below_minimum(b, layers, role, w):
    """via_width: a wire narrower than its own metal allows has no legal native landing."""
    short = [(b.rules[layers[name]].get('min_width') or 0, layers[name]) for name in ('body', role)]
    least, metal = max(short)
    if w < least - 1e-9:
        b.errors.append(_error('crossing' if role == 'crossing' else 'tap', 'via_width',
            'Winding width %.3f um is below the %.3f um minimum width of %s, so no native-via landing can be drawn; '
            'increase width to at least %.3f um.' % (w, least, metal, b.grid_ceil(least + 2 * b.grid)), ['width']))
        return True
    return False


def _side_of(k):
    """Axis of the k-th X from the outermost turn inwards."""
    return 'top' if k % 2 == 0 else 'bottom'


def _plan_crossovers(b, layers, radii, w, pads, spacing, blocked, joint):
    """Windows of every X of the inductor: ({axis: WindowPlan}, rings, None) or (.., failed WindowPlan).

    ``blocked(axis, frame, radii)``: further obstacles (TAP stack and lead, ground link) in the window's frame.
    The window with the innermost X goes first (it has the least room); a turn that carries an X at both ends
    shares its circumference between the two windows, evenly if the first choice leaves too little.
    ``joint(rings)``: arc position, from its own axis, up to which the innermost turn belongs to the centre join.
    """
    n, grid = len(radii), b.grid
    rings = {i: crossover.Ring.octagon(r, w, grid) for i, r in enumerate(radii)}
    joins = {axis: [crossover.Cross('X%d' % (n - 1 - k), n - 1 - k, n - 2 - k, w, pads)
                    for k in range(n - 1) if _side_of(k) == axis] for axis in ('top', 'bottom')}
    first = _side_of(n - 2)
    order = [axis for axis in (first, 'bottom' if first == 'top' else 'top') if joins[axis]]
    reach = max(max(size[:2]) for size in pads.options()) + max(spacing.values()) + 2 * grid
    failed = None
    taken = joint(rings[0]) + reach
    for share in (False, True):
        plans = {}
        for axis in order:
            frame = crossover.Frame(axis)
            limited = {}
            for i, ring in rings.items():
                high = ring.length - ring.flat
                if i == 0:
                    high = min(high, ring.length - taken)
                if share and 0 < i < n - 1:
                    high = min(high, (ring.length - reach) / 2)
                for other in plans.values():
                    if other.split(i) is not None:
                        high = min(high, ring.length - other.split(i) - reach)
                limited[i] = ring.with_span(high=high)
            obstacles = list(blocked(axis, frame, radii))
            for other in plans.values():
                obstacles += other.blocks(max(spacing.values()) + 2 * grid, frame)
            plan = crossover.plan_window(limited, joins[axis], spacing=spacing, frame=frame, obstacles=obstacles)
            if not plan.ok:
                failed = plan
                break
            plans[axis] = plan
        else:
            return plans, rings, None
    return None, rings, failed


def generate_differential(parameters, layers, technology):
    p = dict(DEFAULTS)
    p.update(parameters or {})
    result = dict(ok=False, errors=[], warnings=[], parameters=p,
                  geometry=dict(polygons=[], vias=[], ports=[], bounds=[[0, 0], [0, 0]], metrics={}))
    for key, low, high in [('inner_diameter',30,1000),('width',.1,100),('spacing',.1,100),
                           ('turns',1,8),('leg_length',5,500),('terminal_gap',.1,200)]:
        try:
            if isinstance(p[key], bool): raise ValueError()
            v = float(p[key])
            if not math.isfinite(v) or not low <= v <= high or (key == 'turns' and v != int(v)):
                raise ValueError()
            p[key] = int(v) if key == 'turns' else v
        except (TypeError, ValueError, OverflowError):
            result['errors'].append(_error('body','parameter_range', '%s must be within %s..%s%s.' % (key,low,high,' integer turns' if key=='turns' else ' um'),[key]))
    if not isinstance(p['center_tap'], bool):
        result['errors'].append(_error('body','parameter_type','center_tap must be true or false.',['center_tap']))
    if p.get('rule_policy') not in ('warn', 'strict'):
        result['errors'].append(_error('body','invalid_option','rule_policy must be warn or strict.',['rule_policy']))
    layers = dict(layers or {})
    rules = {r['name']: r for r in technology.get('layers', [])}
    shields=[role for role in ('pgs','ring') if common.shielding_role_active(role,p)]
    for role in ['body','crossing'] + shields + (['tap'] if p.get('center_tap') is True else []):
        if layers.get(role) not in rules:
            result['errors'].append(_error(role,'unknown_layer','Select a verified PDK metal for %s.' % role,[role]))
    if layers.get('body') == layers.get('crossing'):
        result['errors'].append(_error('crossing','same_underpass_layer','Crossing metal must differ from body.',['body','crossing']))
    if p.get('center_tap') is True and layers.get('tap') in (layers.get('body'),layers.get('crossing')):
        result['errors'].append(_error('tap','same_tap_layer','Tap metal must differ from body and crossing.',['tap','body','crossing']))
    if result['errors']: return result
    b = common.GeometryBuilder(p, layers, technology, result)
    p = b.parameters
    g = b.geometry
    grid=b.grid
    w=p['width']; n=p['turns']; pitch=w+p['spacing']; factor=math.sqrt(2)-1
    radii=[p['inner_diameter']/2+w/2+i*pitch for i in range(n)]
    extent=radii[-1]+w/2
    length=2*extent+2*p['leg_length']
    clearance=max(common._spacing(rules[layers[x]],w,length,True) for x in ('body','crossing'))
    if p['spacing'] < clearance+2*grid:
        b.rule_issue('body','turn_spacing','Turn spacing must be at least %.4f um.'%(clearance+2*grid),['spacing'])
    if p['terminal_gap'] < clearance+2*grid:
        b.rule_issue('legs','terminal_spacing','Terminal gap must be at least %.4f um.'%(clearance+2*grid),['terminal_gap'])
    pad=(w,w)
    tap_pad=None
    if n>1:
        pad=b.landing_size(layers['body'],layers['crossing'],w,winding=True)
        if pad and max(pad)>w+1e-8: _below_minimum(b,layers,'crossing',w)
    if p['center_tap']:
        tap_pad=b.landing_size(layers['body'],layers['tap'],w,winding=True)
        if tap_pad and max(tap_pad)>w+1e-8: _below_minimum(b,layers,'tap',w)
    if b.errors or pad is None: return result
    drop=pitch
    corner=max((pad[0]+pad[1])/2,w/2)
    def needed(space):
        return math.ceil((max(drop/2+pad[0]/2+clearance+2*grid,
                              corner-drop/2+math.sqrt(2)*(w/2+space+4*grid))-1e-9)/grid)*grid
    safe, preferred=needed(clearance),needed(max(p['spacing'],clearance))
    cap=math.floor((factor*radii[0]-w*factor/2-2*grid)/grid)*grid
    # Legs: exact terminal_gap, rounded up to the grid (never down).  They
    # leave the outermost turn, so its flat edge bounds them (n = 1: the only
    # turn; n >= 2 no crossover lies on the outermost turn's leg side).
    import leg_gaps
    legacy=leg_gaps.legacy_quantization(p)
    hp=(p['terminal_gap']+w)/2 if legacy else leg_gaps.pair_centre(p['terminal_gap'],w,grid)
    hw=leg_gaps.drawn_half(w,grid); pin_half=leg_gaps.pin_half(w,grid,legacy)
    leg_cap=math.floor((factor*radii[-1]-w*factor/2-2*grid)/grid+1e-9)*grid
    h=min(preferred,cap) if n>1 else min(hp,cap)
    # The centred X on the straight edge is kept wherever it fits; otherwise crossover.py folds the underpass
    # around the turn and may use pads wider than the wire.
    planned = n>1 and (max(pad)>w+1e-8 or cap < safe-1e-8)
    plans=rings=None
    end='top' if n%2 else 'bottom'; sign=1 if end=='top' else -1
    tap_site=None
    if p['center_tap'] and tap_pad and max(tap_pad)>w+1e-8:
        tap_spec=crossover.Pads(b,layers['body'],layers['tap'],w)
        tap_need=max(common._spacing(b.rules[m],max(w,min(tap_pad)),length,True) for m in tap_spec.metals)+2*grid
        free=p['spacing']-tap_need if n>1 else radii[0]
        inward=2*radii[0]-w-tap_need
        tap_site=crossover.biased_pad(tap_spec,[0,sign*radii[0]],False,*((inward,free) if sign>0 else (free,inward)))
        if 'short' in tap_site:
            b.errors.append(_error('tap','via_width','The centre-tap landing is %.3f um wider than the space beside the %.3f um wire; '
                                   'increase spacing to at least %.3f um or width to at least %.3f um.'
                                   %(tap_site['short'],w,p['spacing']+tap_site['short'],tap_pad[1]),['width','spacing']))
            return result
    if n==1 and tap_site:
        # A single turn whose tap pad is wider than the wire: same drawing path, without an X.
        planned,plans,rings=True,{},{0:crossover.Ring.octagon(radii[0],w,grid)}
    def joint(ring):
        """Where the centre join ends: clear of the tap landing, so that landing touches the join only."""
        if not p['center_tap']: return ring.snap(ring.flat/2)
        px,py=tap_pad
        shift=sign*(tap_site['origin'][1]-sign*radii[0]) if tap_site else 0
        tap_metals={m for via in common._chain(technology,layers['body'],layers['tap']) for m in (via['lower'],via['upper'])}
        keep=max(common._spacing(b.rules[m],max(w,min(px,py)),length,True) for m in tap_metals)+2*grid
        box=[-px/2,ring.top+shift-py/2,px/2,ring.top+shift+py/2]
        found=crossover.clear_joint(ring,box,keep,ring.length/2,ring.flat/2)
        return ring.snap(ring.flat/2) if found is None else found
    longest=max(pad+(tap_pad or (0,)))
    if planned and n>1:
        spec=crossover.Pads(b,layers['body'],layers['crossing'],w)
        spacing={m:common._spacing(b.rules[m],max(w,max(min(size[:2]) for size in spec.options())),length,True) for m in spec.metals}
        ground=[item for side in ('top','right') for item in b.ground_link_obstacles(side)]
        def blocked(axis,frame,radii_):
            out=[crossover.box_shape(metals,frame.local_box(box),max(spacing.values())+2*grid,'ground link') for metals,box in ground]
            if p['center_tap']:
                px,py=(tap_pad if tap_pad else (w,w))
                y=sign*radii_[0]; centre=y+(tap_site['origin'][1]-sign*radii[0] if tap_site else 0)
                metals={m for via in common._chain(technology,layers['body'],layers['tap']) for m in (via['lower'],via['upper'])}
                out.append(crossover.box_shape(metals,frame.local_box([-px/2,centre-py/2,px/2,centre+py/2]),max(spacing.values())+2*grid,'centre tap'))
                if layers['tap'] in spec.metals and p.get('tap_lead') not in ('none','lateral'):
                    out.append(crossover.box_shape([layers['tap']],frame.local_box([-w/2,y,w/2,2*radii_[-1]]),spacing[layers['tap']]+2*grid,'centre tap'))
            return out
        plans,rings,failed=_plan_crossovers(b,layers,radii,w,spec,spacing,blocked,joint)
        if plans is None:
            def fits(diameter):
                trial=[diameter/2+w/2+i*pitch for i in range(n)]
                return _plan_crossovers(b,layers,trial,w,spec,spacing,blocked,joint)[0] is not None
            least=crossover.smallest_that_fits(fits,p['inner_diameter'],1000,max(1.,2*grid),8)
            b.errors.append(_error('body','crossover_room','The crossover landing of %s (%s end) lacks %.3f um along the turn (%s)%s'
                %(failed.where[0],failed.where[1],failed.short,failed.blocker or 'end of the turn',
                  '; increase inner_diameter to at least %.1f um.'%least if least else '; reduce width or the number of turns.'),
                ['inner_diameter','spacing','width','terminal_gap']))
            return result
    records={'L':leg_gaps.record('L','terminal_gap',p['terminal_gap'],'terminal_gap',round(2*hp-2*hw,9),
                                 2*leg_cap-2*hw,grid,clearance+2*grid)}
    leg_gaps.store(g,records)
    if leg_gaps.check(b,records): return result
    if n>1 and not planned and h+1e-8<preferred:
        b.warnings.append(_error('crossing','target_gap_clamped','Crossover span was reduced to fit the available flat; PDK clearance is still required.',['inner_diameter','spacing']))
    # Keep same-net sections independent for the additional shortcut screen.
    sections=[]
    route_lengths=[]
    series_graph=[]
    def add(points,layer,part,feature,nodes,**metadata):
        before=len(g['polygons'])
        b.add_path(points,w,layer,part,'L',feature=feature,whole=planned,**metadata)
        created = g['polygons'][before:]
        if created and created[0].get('centerline'):
            line = created[0]['centerline']
            distance = sum(math.hypot(q[0]-a[0],q[1]-a[1]) for a,q in zip(line[:-1],line[1:]))
            route_lengths.append((feature, metadata, distance))
            if len(nodes) == 2:
                series_graph.append(dict(source=nodes[0], target=nodes[1], length=distance, feature=feature, layer=layer))
            elif len(nodes) == 3 and feature == 'center_join':
                for endpoint in nodes[:2]:
                    series_graph.append(dict(source=endpoint, target=nodes[2], length=distance/2, feature=feature, layer=layer))
        for poly in created:
            poly['section_nodes'] = list(nodes)
            sections.append((poly,frozenset(nodes),feature))
    def via(point,lower,upper,nodes,feature,landing=None):
        before=len(g['polygons'])
        count=len(g['vias'])
        tap=feature=='tap_mid'
        if tap:
            from structures import TAP_SHARE_GRIDS, record_tap_stack
        # The CTAP contact stack shares a misaligned array only at the contact itself (structures.TAP_SHARE_GRIDS).
        if landing is not None: landing.draw(b,'crossing','L')
        else: b.add_via_stack(point,lower,upper,w,'crossing','L',share_limit=(TAP_SHARE_GRIDS*grid) if tap else None)
        if tap:
            record_tap_stack(b,g,'CTAP',lower,upper,w,w,list(b.last_stack_vias),count)
        for poly in g['polygons'][before:]:
            poly.update(section=feature)
            sections.append((poly,frozenset(nodes),feature))
    def node(i,side,end): return '%d:%d:%s'%(i,side,end)
    if planned:
        radii=[rings[i].top for i in range(n)]
        join_half=joint(rings[0])
        terminal=b.snap(hp-leg_gaps.drawn_half(w,grid))
        def split(i,axis):
            t=plans[axis].split(i) if axis in plans else None
            if t is not None: return t
            return terminal if i==n-1 and axis=='bottom' else join_half
        for i,ring in rings.items():
            for side in (-1,1):
                points=ring.arc(split(i,'top'),ring.length-split(i,'bottom'),side)[::-1]
                add(points,layers['body'],'body','symmetric_half_turn',[node(i,side,'bottom'),node(i,side,'top')],turn_index=i,side='left' if side<0 else 'right')
        for k,i in enumerate(range(n-1,0,-1)):
            axis=_side_of(k); x=plans[axis].crosses['X%d'%i]
            for side,layer,points in [(-1,layers['body'],x.over),(1,layers['crossing'],x.under)]:
                ns=[node(i,side,axis),node(i-1,-side,axis)]
                add(points,layer,'crossing','symmetric_crossover',ns,outer_turn=i,bridge_layer=layer)
                if layer==layers['crossing']:
                    via(None,layers['body'],layer,[ns[0]],'cross_%d_outer'%i,x.outer)
                    via(None,layers['body'],layer,[ns[1]],'cross_%d_inner'%i,x.inner)
        if n>1: g['metrics']['crossover_plan']=[plans[_side_of(k)].crosses['X%d'%i].record() for k,i in enumerate(range(n-1,0,-1))]
        h=join_half
    for i,r in enumerate(radii if not planned else []):
        a=factor*r
        for side in (-1,1):
            points=[[side*h,-r],[side*a,-r],[side*r,-a],[side*r,a],[side*a,r],[side*h,r]]
            add(points,layers['body'],'body','symmetric_half_turn',[node(i,side,'bottom'),node(i,side,'top')],turn_index=i,side='left' if side<0 else 'right')
    for k,i in enumerate(range(n-1,0,-1) if not planned else []):
        top=(k%2==0); sign=1 if top else -1; end='top' if top else 'bottom'; outer=radii[i]; inner=radii[i-1]
        # Body route is left outer to right inner; underpass is the other diagonal.
        for side,layer in [(-1,layers['body']),(1,layers['crossing'])]:
            points=[[side*h,sign*outer],[side*drop/2,sign*outer],[-side*drop/2,sign*inner],[-side*h,sign*inner]]
            ns=[node(i,side,end),node(i-1,-side,end)]
            add(points,layer,'crossing','symmetric_crossover',ns,outer_turn=i,bridge_layer=layer)
            if layer==layers['crossing']:
                via(points[0],layers['body'],layer,[ns[0]],'cross_%d_outer'%i)
                via(points[-1],layers['body'],layer,[ns[1]],'cross_%d_inner'%i)
    end='top' if n%2 else 'bottom'; sign=1 if end=='top' else -1
    mid=[0,sign*radii[0]]
    half=rings[0].arc(0,join_half) if planned else None
    line=[[-x,sign*y] for x,y in half[:0:-1]]+[[x,sign*y] for x,y in half] if planned else [[-h,mid[1]],[h,mid[1]]]
    if planned: line=crossover._clean(line)
    add(line,layers['body'],'body','center_join',[node(0,-1,end),node(0,1,end),'mid'])
    leg_end=-(extent+p['leg_length']); port_depth=min(w,5.)
    for side,name,endpoint in [(-1,'L1','positive'),(1,'L2','negative')]:
        ns=[node(n-1,side,'bottom'),'port_'+name]
        add(([[side*h,-radii[-1]]] if not planned else [])+[[side*hp,-radii[-1]],[side*hp,leg_end]],layers['body'],'legs','signal_lead',ns,terminal_route=name)
        g['ports'].append(dict(name=name,layer=layers['body'],bbox=[[b.snap(side*hp-pin_half),b.snap(leg_end)],[b.snap(side*hp+pin_half),b.snap(leg_end+port_depth)]],net='L',part='legs',kind='signal',winding='L',endpoint=endpoint,access_direction='bottom'))
    if p['center_tap'] and p.get('tap_lead')=='none':
        # Pin directly on the TAP stack (no lead): rectangle inside the via enclosure on the TAP metal.
        from structures import tap_pin_rect
        via(tap_site['origin'] if tap_site else mid,layers['body'],layers['tap'],['mid'],'tap_mid')
        box=tap_pin_rect(b,layers['tap'],mid,w,list(b.last_stack_vias))
        if b.ground_conflict([box[0][0],box[0][1],box[1][0],box[1][1]],layers['tap'],w,'top'):
            b.errors.append(dict(_error('tap','tap_ground_conflict','The CTAP landing would touch the PGS-to-ring ground link or its centre via stack.',['tap','ground_route','pgs_connect_ring']),tap_shape='stack'))
        g['ports'].append(dict(name='CTAP',layer=layers['tap'],bbox=box,net='L',part='tap',kind='tap',winding='L',endpoint='center',access_direction='internal'))
    elif p['center_tap'] and p.get('tap_lead')=='lateral':
        # Lateral lead (user sketch): stub to the horizontal axis, out to both sides, same-name pin at each end.
        import tap_lateral
        before=len(g['polygons'])
        via(tap_site['origin'] if tap_site else mid,layers['body'],layers['tap'],['mid'],'tap_mid')
        own=g['polygons'][before:]
        tap_spacing=common._spacing(rules[layers['tap']],w,length,True)
        virtual=b.ground_link_obstacles('top')
        tap_lateral.place(b,g,layers,technology,layers['tap'],[dict(name='CTAP',net='L',midpoint=mid,width=w,own=own,
                          record=dict(path_fraction=.5))],tap_spacing+2*grid,1.5*grid+1e-8,virtual,
                          lambda layer,width:common._spacing(rules[layer],width,length,True))
    elif p['center_tap']:
        if p.get('tap_lead')=='auto':
            # Legs only at the bottom: auto leaves vertically at the top (the former CTAP lead).
            g['metrics']['tap_lead_resolved']={'CTAP':dict(lead='vertical',side='top',reason='the only side without legs')}
        via(tap_site['origin'] if tap_site else mid,layers['body'],layers['tap'],['mid'],'tap_mid')
        from structures import tap_lead_end
        top=tap_lead_end(p,extent+p['leg_length'],b,extent)
        exit_x=b.tap_exit_x(mid,w,reserve_axis=abs(mid[0])<b.grid/2,span=(mid[1],top))
        add([mid,[exit_x,mid[1]],[exit_x,top]],layers['tap'],'tap','tap_route',['mid','port_CTAP'])
        g['ports'].append(dict(name='CTAP',layer=layers['tap'],bbox=[[b.snap(exit_x-w/2),b.snap(top-port_depth)],[b.snap(exit_x+w/2),b.snap(top)]],net='L',part='tap',kind='tap',winding='L',endpoint='center',access_direction='top'))
    # No unrelated conductive section may touch, even on the same net. Sections
    # sharing an explicit graph endpoint are the only allowed contacts.
    seen=set()
    for idx,(poly,nodes,feature) in enumerate(sections):
        if not poly.get('points'): continue
        for other,onodes,ofeature in sections[:idx]:
            if poly['layer']!=other['layer'] or nodes & onodes or not other.get('points'): continue
            if common.polygons_touch(poly['points'],other['points']):
                key=tuple(sorted((feature,ofeature)))
                if key not in seen:
                    seen.add(key)
                    b.errors.append(_error('body','same_net_shortcut','Unintended contact between %s and %s on %s.'%(feature,ofeature,poly['layer']),['spacing','width','inner_diameter']))
    # A shared endpoint does not license a contact elsewhere on the same
    # half-turn. Check its remaining straight segments independently.
    for arc, anodes, af in sections:
        if af != 'symmetric_half_turn' or not arc.get('centerline'): continue
        centerline = arc['centerline']
        for other, onodes, of in sections:
            shared = anodes & onodes
            if not shared or of == af or arc['layer'] != other['layer'] or not other.get('points'): continue
            segments = list(zip(centerline[:-1],centerline[1:]))
            if planned:
                # The joint may lie anywhere on the turn: everything beyond the pad at the shared end is checked.
                ends=[w+longest if any(x.endswith(e) for x in shared) else 0
                      for e in (':bottom',':top')]
                total=sum(math.hypot(q[0]-a[0],q[1]-a[1]) for a,q in segments)
                rest=crossover.part_of(centerline,ends[0],total-ends[1],grid) if total-sum(ends)>grid else []
                segments=list(zip(rest[:-1],rest[1:]))
            else:
                if any(x.endswith(':bottom') for x in shared): segments = segments[2:]
                if any(x.endswith(':top') for x in shared): segments = segments[:-2]
            for start,stop in segments:
                if common.polygon_distance(common._stroke([start,stop],w),other['points']) <= 1e-8:
                    key=('endpoint_bypass',af,of)
                    if key not in seen:
                        seen.add(key)
                        b.errors.append(_error('body','endpoint_shortcut','A connected section also touches a non-endpoint portion of a half-turn.',['spacing','width','inner_diameter']))
                    break
    # Arc and X routes are mirror counterparts: total length on each side is
    # equal by construction, including equal-width endpoint leads.
    adjacency = {}
    for edge in series_graph:
        if edge['feature'] == 'tap_route': continue
        adjacency.setdefault(edge['source'], []).append((edge['target'], edge['length']))
        adjacency.setdefault(edge['target'], []).append((edge['source'], edge['length']))
    def midpoint_distance(start):
        pending=[(start,None,0.)]
        while pending:
            current,previous,distance=pending.pop()
            if current == 'mid': return distance
            pending.extend((nxt,current,distance+span) for nxt,span in adjacency.get(current,[]) if nxt != previous)
        return None
    left_length, right_length = midpoint_distance('port_L1'), midpoint_distance('port_L2')
    equal_lengths = left_length is not None and right_length is not None and abs(left_length-right_length) <= 4*grid
    if not equal_lengths:
        b.errors.append(_error('body','midpoint_balance','The actual serial paths to the differential midpoint are not balanced.',['inner_diameter','terminal_gap']))
    g['metrics'].update(model='differential_inductor',body_extent=extent,octagonal_center=[0,0],
        turn_centerline_radii={'L':radii},tap_midpoint=mid,leg_bottom=leg_end,
        terminal_directions={'L':'bottom'},symmetric_half_count=2*n,
        symmetric_arm_lengths_equal=equal_lengths,half_path_lengths={'L1_to_midpoint': left_length, 'L2_to_midpoint': right_length},
        series_graph=series_graph,crossover_count=max(0,n-1),center_join_side=end)
    if b.errors: return result
    final = common.postprocess_geometry(result,layers,technology,body_extent=extent,expected_windings=['L'])
    for port in final['geometry']['ports']:
        if port.get('net') == 'GND':
            port.setdefault('kind','ground')
    return final
