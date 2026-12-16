"""Form metadata for external UIs (VCO Design Studio): Chinese labels, groups, rule expressions, semantics.

Everything here is data derived from the existing schema (``applies``), the shielding switches
(geometry.shielding_parameter_active), the TAP switches (structures.tap_enabled) and the option rules a structure
pack registers (constraints, texts, semantics and port layouts of its structure: structure_rules.py).  ``eval_rule``
is the reference evaluator of the rule expressions; docs/FLUX_API.md section 11 is the normative description.  No
GUI, no OA, no disk access.
"""
import copy
import math

FORM_RULES_SCHEMA = 'flux.form_rules.v1'
EXPRESSION_SCHEMA = 'flux.rule_expr.v1'

GROUPS = [
    dict(id='body', order=1, label_zh='线圈本体', help_zh='绕组形状、线宽、匝数与间距'),
    dict(id='legs', order=2, label_zh='引脚（腿）', help_zh='主端口引出腿的位置、长度与间距'),
    dict(id='tap', order=3, label_zh='中心抽头', help_zh='中心抽头开关及其引线方式'),
    dict(id='pgs', order=4, label_zh='图形化地屏蔽（PGS）', help_zh='线圈下方的图形化接地屏蔽'),
    dict(id='ring', order=5, label_zh='GND 环', help_zh='线圈外围的接地保护环及 PGS 接环走线'),
    dict(id='advanced', order=6, label_zh='高级', help_zh='规则处理与兼容旧设计的选项，一般保持默认'),
]
GROUP_ORDER = [g['id'] for g in GROUPS]

GROUP_OF = {
    'inner_diameter': 'body', 'width': 'body', 'turns': 'body', 'spacing': 'body',
    'leg_length': 'legs', 'terminal_gap': 'legs',
    'center_tap': 'tap', 'tap_lead': 'tap', 'tap_lead_end': 'tap',
    'pgs_enabled': 'pgs', 'pgs_extent': 'pgs', 'pgs_width': 'pgs', 'pgs_spine_width': 'pgs', 'pgs_spacing': 'pgs',
    'pgs_shape': 'pgs', 'pgs_connect_ring': 'pgs',
    'ring_enabled': 'ring', 'ring_extent': 'ring', 'ring_width': 'ring', 'ring_shape': 'ring',
    'ground_route_width': 'ring',
    'rule_policy': 'advanced', 'leg_quantization': 'advanced',
}

# (label_zh, help_zh) by parameter name; MODEL_TEXT_ZH overrides per structure where the same name means
# something else (semantics.parameter_differences lists those).
TEXT_ZH = {
    'inner_diameter': ('内径', '最内圈八边形开口的对边距离（µm）'),
    'width': ('线宽', '绕组金属线宽（µm）'),
    'turns': ('匝数', '绕组匝数'),
    'spacing': ('匝间距', '相邻两匝金属边到边的距离（µm）'),
    'leg_length': ('引出腿长度', '主端口腿从线圈外沿向外引出的长度（µm）'),
    'terminal_gap': ('端口间距', '同一绕组两条腿内边到内边的距离（µm）'),
    'center_tap': ('中心抽头', '在绕组电气中点引出抽头 CTAP（偏置 / 供电用）'),
    'tap_lead': ('抽头引线', 'auto 自动选择；routed 引到 cell 边缘；lateral 沿水平轴向两侧引出；none 不引线，pin 在抽头通孔上'),
    'tap_lead_end': ('抽头引线终点', 'routed 抽头引线终点到线圈中心的距离（µm）；留空 = 与腿端齐平'),
    'rule_policy': ('工艺规则冲突处理', 'warn 只告警继续出图；strict 遇到规则冲突即报错'),
    'leg_quantization': ('腿位置取整（旧设计）', '旧文件的取整方式，界面不提供；新设计保持 exact'),
    'pgs_enabled': ('PGS 开关', '是否在线圈下方画图形化地屏蔽（降低衬底损耗，提高 Q）'),
    'pgs_extent': ('PGS 范围', 'PGS 外形的物理尺寸（µm）'),
    'pgs_width': ('PGS 条宽', 'PGS 梳状条的线宽（µm）'),
    'pgs_spine_width': ('PGS 主干宽度', 'PGS 中心主干线宽（µm）；留空 = 与条宽相同'),
    'pgs_spacing': ('PGS 条间距', '相邻 PGS 条边到边距离（µm）'),
    'pgs_shape': ('PGS 外形', '八边形 / 方形 / 圆形'),
    'pgs_connect_ring': ('PGS 接 GND 环', '用接地走线把 PGS 连到 GND 环（需同时打开 PGS 与 GND 环）'),
    'ring_enabled': ('GND 环开关', '是否在线圈外围画接地保护环'),
    'ring_extent': ('GND 环内尺寸', 'GND 环内边的尺寸（µm）'),
    'ring_width': ('GND 环线宽', 'GND 环金属线宽（µm）'),
    'ring_shape': ('GND 环外形', '方形 / 八边形'),
    'ground_route_width': ('接地走线宽度', 'PGS 接 GND 环的走线宽度（µm），仅在 PGS 接环时使用'),
}
MODEL_TEXT_ZH = {}

OPTION_TEXT_ZH = {
    'tap_lead': {'auto': '自动', 'routed': '引到边缘', 'lateral': '水平两侧引出', 'none': '不引线（pin 在通孔上）'},
    'rule_policy': {'warn': '告警', 'strict': '严格'},
    'leg_quantization': {'exact': '精确', 'legacy': '旧版取整'},
    'pgs_shape': {'octagon': '八边形', 'square': '方形', 'circle': '圆形'},
    'ring_shape': {'square': '方形', 'octagon': '八边形'},
}

# ---------------------------------------------------------------------------------------------------------------------
# Rule expressions (flux.rule_expr.v1).  docs/FLUX_API.md section 11.3 is the normative grammar.

EXPRESSION_SYNTAX = {
    'schema': EXPRESSION_SCHEMA,
    'grammar': [
        'Expr    := true | false | {"all": [Expr, ...]} | {"any": [Expr, ...]} | {"not": Expr} | Compare',
        'Compare := {"param": NAME, OP: Operand} | {"term": Term, OP: Operand}     (exactly one OP key)',
        'OP      := "eq" | "ne" | "lt" | "le" | "gt" | "ge" | "in" | "not_in"',
        'Operand := Literal | Term-object | [Literal, ...] (list only for in / not_in)',
        'Term    := Literal | {"param": NAME} | {"abs": Term} | {"sub": [Term, Term]} | {"min": [Term, ...]} | '
        '{"max": [Term, ...]} | {"mod": [Term, Term]}',
        'Literal := null | true | false | number | string',
    ],
    'values': 'Every parameter of the structure; the catalog default (form_rules().defaults) only where the design '
              'has no value (a hidden field keeps the value it has).  Before evaluation each value is normalized by '
              'its parameter type (form_rules().types) as check() reads it: an empty string is null; for int / '
              'float parameters a numeric string or number becomes a number ("2" -> 2, "8.5" -> 8.5; int: '
              'integral -> integer); booleans and values that do not convert stay as they are.',
    'evaluation': [
        'all of an empty list is true; any of an empty list is false; not negates.',
        'eq / ne: null equals only null; booleans equal only booleans; numbers compare as reals (2 == 2.0); '
        'strings compare exactly; values of different kinds are unequal.',
        'lt / le / gt / ge: true only when both sides are numbers (booleans are not numbers); else false.',
        'in / not_in: the right side is a literal list; membership uses eq.',
        'abs, sub, min, max, mod: numbers only (mod: Python / floored remainder, mod(x, 2) is 0 or 1 for an integer '
        'x >= 0); any non-number argument makes the term null.',
        'An unknown key, a second OP key or a malformed node is an error (the evaluator raises ValueError); it never '
        'silently evaluates to true or false.',
    ],
    'example': {'all': [{'param': 'pgs_enabled', 'eq': True}, {'param': 'ring_enabled', 'eq': True}]},
}

_OPS = ('eq', 'ne', 'lt', 'le', 'gt', 'ge', 'in', 'not_in')
_TERM_FUNCS = ('abs', 'sub', 'min', 'max', 'mod')


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _literal(value):
    return value is None or isinstance(value, (bool, int, float, str))


def _term(node, values):
    if _literal(node):
        return node
    if not isinstance(node, dict) or len(node) != 1:
        raise ValueError('malformed term: %r' % (node,))
    (key, arg), = node.items()
    if key == 'param':
        if not isinstance(arg, str):
            raise ValueError('param must name a parameter: %r' % (node,))
        value = values.get(arg)
        return None if value == '' else value
    if key == 'abs':
        x = _term(arg, values)
        return abs(x) if _is_number(x) else None
    if key in ('sub', 'mod', 'min', 'max'):
        if not isinstance(arg, list) or not arg or (key in ('sub', 'mod') and len(arg) != 2):
            raise ValueError('%s needs a list of terms: %r' % (key, node))
        xs = [_term(item, values) for item in arg]
        if not all(_is_number(x) for x in xs):
            return None
        if key == 'sub':
            return xs[0] - xs[1]
        if key == 'mod':
            return None if xs[1] == 0 else xs[0] % xs[1]
        return min(xs) if key == 'min' else max(xs)
    raise ValueError('unknown term %r' % key)


def _eq(a, b):
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if _is_number(a) and _is_number(b):
        return float(a) == float(b)
    if isinstance(a, str) and isinstance(b, str):
        return a == b
    return False


def normalize_value(value, kind):
    """A form value as check() reads it (structures.validate_parameters): '' -> null; for ``int`` / ``float``
    parameters a numeric string or number -> float, an integral one -> int for ``int``.  Booleans and values that
    do not convert stay as they are (check() reports them as parameter_type / parameter_range)."""
    if value == '':
        return None
    if kind not in ('int', 'float') or isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return value
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return value
    if not math.isfinite(number):
        return value
    if kind == 'int':
        return int(number) if number == int(number) else number
    return number


def form_values(values, defaults=None, types=None):
    """``defaults`` completed with ``values`` (a value present in ``values`` is kept, also null / hidden fields),
    each normalized by its parameter type (``types``: {name: 'int' | 'float' | 'bool' | 'enum'})."""
    merged = dict(defaults or {})
    merged.update(values or {})
    types = types or {}
    return {name: normalize_value(value, types.get(name)) for name, value in merged.items()}


def eval_rule(expr, values, defaults=None, types=None):
    """Reference evaluator of a flux.rule_expr.v1 expression (True / False; ValueError when malformed).

    ``values``: {parameter: value}; ``defaults`` fill only the parameters missing from it; ``types`` normalizes
    numbers as check() does (form_values).
    """
    return _eval(expr, form_values(values, defaults, types))


def _eval(expr, values):
    if isinstance(expr, bool):
        return expr
    if not isinstance(expr, dict):
        raise ValueError('malformed expression: %r' % (expr,))
    if set(expr) == {'all'} or set(expr) == {'any'}:
        items = expr.get('all', expr.get('any'))
        if not isinstance(items, list):
            raise ValueError('all / any need a list: %r' % (expr,))
        results = [_eval(item, values) for item in items]        # evaluate all: malformed nodes always raise
        return all(results) if 'all' in expr else any(results)
    if set(expr) == {'not'}:
        return not _eval(expr['not'], values)
    ops = [key for key in expr if key in _OPS]
    lhs_keys = [key for key in expr if key in ('param', 'term')]
    if len(ops) != 1 or len(lhs_keys) != 1 or len(expr) != 2:
        raise ValueError('a comparison has one of param / term and exactly one operator: %r' % (expr,))
    op = ops[0]
    left = _term({'param': expr['param']} if 'param' in expr else expr['term'], values)
    right = expr[op]
    if op in ('in', 'not_in'):
        if not isinstance(right, list) or not all(_literal(item) for item in right):
            raise ValueError('%s needs a list of literals: %r' % (op, expr))
        found = any(_eq(left, item) for item in right)
        return found if op == 'in' else not found
    right = _term(right, values)
    if op == 'eq':
        return _eq(left, right)
    if op == 'ne':
        return not _eq(left, right)
    if not (_is_number(left) and _is_number(right)):
        return False
    return {'lt': left < right, 'le': left <= right, 'gt': left > right, 'ge': left >= right}[op]


# ---------------------------------------------------------------------------------------------------------------------
# Translation of the existing rules.

def _p(name):
    return {'param': name}


def _cmp(name, op, value):
    return {'param': name, op: value}


def _all(*items):
    items = [item for item in items if item is not True]
    if any(item is False for item in items):
        return False
    return items[0] if len(items) == 1 else {'all': list(items)} if items else True


def _any(*items):
    return items[0] if len(items) == 1 else {'any': list(items)}


def _applies_expr(field, names, style_defaults):
    """The schema ``applies`` rule as an expression (structures.field_applies)."""
    rule = field.get('applies') or {}
    parts = []
    for key, allowed in rule.items():
        if key not in names:
            # field_applies reads a missing key from the style defaults: a constant for this structure.
            parts.append(style_defaults.get(key) in allowed)
        else:
            parts.append(_cmp(key, 'in', list(allowed)))
    return _all(*parts) if parts else True


def _tap_on(names):
    switches = [name for name in ('center_tap', 'primary_center_tap', 'secondary_center_tap') if name in names]
    return _any(*[_cmp(name, 'eq', True) for name in switches]) if switches else False


def _shield_expr(name):
    """geometry.shielding_parameter_active as an expression."""
    pgs, ring = _cmp('pgs_enabled', 'eq', True), _cmp('ring_enabled', 'eq', True)
    if name in ('pgs_enabled', 'ring_enabled'):
        return True
    if name == 'pgs_connect_ring':
        return _all(pgs, ring)
    if name.startswith('pgs_'):
        return pgs
    if name.startswith('ring_'):
        return ring
    if name.startswith('ground_route'):
        return _all(pgs, ring, _cmp('pgs_connect_ring', 'eq', True))
    return True


TAP_DETAIL_FIELDS = ('tap_side', 'tap_lead', 'tap_lead_end', 'lateral_tap_spacing')


def enabled_when(model, field, names, style_defaults):
    """When the field is used (shown) for this structure: schema applies + shielding + TAP switches."""
    name = field['name']
    parts = [_applies_expr(field, names, style_defaults), _shield_expr(name)]
    if name in TAP_DETAIL_FIELDS:
        parts.append(_tap_on(names))
    return _all(*parts)


def constraints(model):
    """The option rules of a structure as constraints, in reason precedence (hook ``constraints`` of a pack
    structure; none for the differential inductor)."""
    import structure_rules
    rule = structure_rules.hook(model, 'constraints')
    return copy.deepcopy(rule()) if rule else []


def violated(constraint, values, defaults=None):
    if not eval_rule(constraint['when'], values, defaults):
        return False
    return 'require' not in constraint or not eval_rule(constraint['require'], values, defaults)


def first_violation(model, values, defaults=None):
    """Code of the first violated constraint (check()'s combination code), or None."""
    for constraint in constraints(model):
        if violated(constraint, values, defaults):
            return constraint['code']
    return None


def _text(model, name, field):
    label, help_ = MODEL_TEXT_ZH.get((model, name)) or TEXT_ZH.get(name) or (None, None)
    return label, help_


def field_form(model, field, names, style_defaults, reasons, reasons_zh):
    """label_zh, help_zh, group, enabled_when, requires, excludes of one catalog parameter."""
    name = field['name']
    label, help_ = _text(model, name, field)
    out = dict(label_zh=label, help_zh=help_, group=GROUP_OF.get(name, 'advanced'),
               enabled_when=copy.deepcopy(enabled_when(model, field, names, style_defaults)), requires=[], excludes=[])
    if name in OPTION_TEXT_ZH and field.get('options'):
        out['options_zh'] = {option: OPTION_TEXT_ZH[name].get(option, option) for option in field['options']}
    for constraint in constraints(model):
        if name in constraint['fields']:
            entry = dict(copy.deepcopy(constraint), message=reasons.get(constraint['code']),
                         message_zh=reasons_zh.get(constraint['code']))
            (out['requires'] if 'require' in constraint else out['excludes']).append(entry)
    return out


REASONS_ZH = {}      # zh texts of the reason codes structure packs add


# ---------------------------------------------------------------------------------------------------------------------
# Semantics shared by all structures (catalog()['semantics']; structure packs add sections); per-structure
# exceptions in STRUCTURE_SEMANTICS (catalog structures[].semantics).  Port positions come from passive_registry port_layouts.

SEMANTICS = {
    'coordinates': {
        'unit': 'um', 'origin': 'coil centre (centre of the innermost octagon); every structure is drawn around (0, 0)',
        'axes': '+x right, +y up, as in the Virtuoso layout of the cell at orientation R0',
        'orientations': {'R0': 'as drawn', 'MX': 'mirror about the x axis (y -> -y)',
                         'MY': 'mirror about the y axis (x -> -x)', 'R180': 'rotation by 180 degrees'},
        'zh': '单位 µm；原点为线圈中心；R0 时 +x 向右、+y 向上，与 Virtuoso 中 cell 的 R0 摆放一致',
    },
    'leg_direction': {
        'R0': 'main legs leave the coil downwards (-y, pin access_direction bottom) unless a structure entry says '
              'otherwise; a leg on the top side leaves upwards (+y, access_direction top)',
        'port_order': 'structures[].semantics.port_layouts give each main port [side, order] under a condition '
                      '(when, a rule expression): side top / bottom, the sign of order is the x side (negative = '
                      'left of the axis), its magnitude the rank outwards (1 = next to the axis)',
        'zh': 'R0 时主端口腿默认向下（-y）引出；例外按条件列在各结构的 port_layouts（对边时次级腿向上；八边形电感半匝、'
              '共面嵌套较小匝数为偶数时有腿在上）'
    },
    'tap_lead': {
        'values': {'auto': 'per TAP: off-axis contact -> none; else vertical on the side without legs; else '
                           'lateral; else routed (metrics.tap_lead_resolved names the choice)',
                   'routed': 'lead on the TAP metal to the cell edge, pin at its end',
                   'lateral': 'lead along the horizontal axis to both sides, a same-name pin at each end',
                   'none': 'no lead, the pin sits on the TAP via stack (access_direction internal)'},
        'applies': 'every structure with a centre TAP (center_tap, primary_center_tap, secondary_center_tap)',
        'zh': '抽头引线方式四种结构通用；auto 的实际选择见 metrics.tap_lead_resolved',
    },
    'shielding': {
        'pgs': {'switch': 'pgs_enabled (default true)', 'pin': 'GND_PGS', 'drawn': 'below the coil on the pgs metal',
                'parameters': 'pgs_* (used only while pgs_enabled)'},
        'ring': {'switch': 'ring_enabled (default true)', 'pin': 'GND_RING',
                 'drawn': 'around the coil on the ring metal', 'parameters': 'ring_* (used only while ring_enabled)'},
        'link': 'pgs_connect_ring (needs both on) adds the ground route (ground_route_width, ground_route metal); '
                'otherwise GND_PGS and GND_RING are separate conductors joined in the parent',
        'ownership': 'PGS and ring drawn by these switches belong to the magnet cell (same parameters for every '
                     'structure; class level: passive_registry shared pgs / ring).  The rings of a Passive_TOP '
                     'interface (top_assembly gnd / vdd rings, ground ring fitted by the layout generator) belong to '
                     'the TOP and are never part of the magnet or of Passive_TOP',
        'zh': 'PGS / GND 环由 pgs_enabled / ring_enabled 控制，属于磁件 cell 本身（四种结构同名同义）；'
              'Passive_TOP 接口里的 GND/VDD 环属于 TOP，不属于磁件',
    },
}

STRUCTURE_SEMANTICS = {
    'differential_inductor': dict(
        leg_direction='both legs at the bottom', ports='P = L1 at -x (left), N = L2 at +x (right)',
        title_zh='对称差分电感', description_zh='中心对称的差分电感，可选中心抽头 CTAP',
        exceptions_zh=['L1 在左下，与八边形电感相反', '没有 tap_side 参数', 'CTAP 在竖轴上：tap_lead auto 取顶部竖直引线'],
        exceptions=['L1 is on the left, unlike the octagonal inductor', 'no tap_side',
                    'CTAP on the vertical axis: tap_lead auto -> vertical lead at the top'],
    ),
}

# Same parameter name, different meaning between inductors / transformers (reported, behaviour unchanged).
INCONSISTENCIES = []      # structure packs add theirs


def semantics():
    out = copy.deepcopy(SEMANTICS)
    out['inconsistencies'] = copy.deepcopy(INCONSISTENCIES)
    return out


# ---------------------------------------------------------------------------------------------------------------------
# Port layouts at R0 with their conditions (flux.rule_expr.v1 ``when``), checked against the drawn pins for every
# turn parity (tests/test_ds_ui_api.py).  ports: std port -> [side, order]; side top / bottom, the sign of order is
# the x side (negative = left), its magnitude the rank outwards from the vertical axis.  ``registry_layout`` names
# the passive_registry port layout with the same ports (null: the registry has none; see INCONSISTENCIES).

PORT_LAYOUTS = {
    'differential_inductor': [
        dict(id='same_side', when=True, ports={'P': ['bottom', -1], 'N': ['bottom', 1]}, registry_layout='same_side',
             note='every turn count: L1 bottom left, L2 bottom right'),
    ],
}


GROUND_SIDES = {'GND_PGS': ['center', 0], 'GND_RING': ['top', 0]}
GROUND_NOTE = ('GND (optional, pgs_enabled or ring_enabled): GND_PGS at the coil centre on the PGS metal (internal '
               'pin, only with pgs_enabled), GND_RING on the ring\'s top edge on the vertical axis (access top, only '
               'with ring_enabled), in every layout')


def port_layouts(model):
    """The R0 port layouts of a structure; exactly one ``when`` holds for an allowed design.  ``ground``: where the
    GND pins are (the same in every layout)."""
    return [dict(copy.deepcopy(layout), ground=copy.deepcopy(GROUND_SIDES), ground_note=GROUND_NOTE)
            for layout in PORT_LAYOUTS.get(model, [])]


def port_layout_of(model, values):
    """The id of the layout whose ``when`` holds for these form values (form_values), or None."""
    hits = [layout['id'] for layout in PORT_LAYOUTS.get(model, []) if eval_rule(layout['when'], values)]
    return hits[0] if len(hits) == 1 else None


# Tables structure packs extend: their first read loads the packs (structure_rules.LazyDict / LazyList), so a
# caller that reads them before the model list gets the same content as later.
import structure_rules as _structure_rules  # noqa: E402
GROUP_OF = _structure_rules.LazyDict(GROUP_OF)
INCONSISTENCIES = _structure_rules.LazyList(INCONSISTENCIES)
MODEL_TEXT_ZH = _structure_rules.LazyDict(MODEL_TEXT_ZH)
OPTION_TEXT_ZH = _structure_rules.LazyDict(OPTION_TEXT_ZH)
PORT_LAYOUTS = _structure_rules.LazyDict(PORT_LAYOUTS)
REASONS_ZH = _structure_rules.LazyDict(REASONS_ZH)
SEMANTICS = _structure_rules.LazyDict(SEMANTICS)
STRUCTURE_SEMANTICS = _structure_rules.LazyDict(STRUCTURE_SEMANTICS)
TEXT_ZH = _structure_rules.LazyDict(TEXT_ZH)
