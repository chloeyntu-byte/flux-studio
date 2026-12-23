"""Built-in structure pack of the differential inductor (mirror-symmetric serial winding, optional true midpoint TAP).

It lives beside the core so a tree without builtin_packs/ still has this one structure (structure_packs.builtin_order).
"""
PACK_NAME = 'differential_inductor'
FLUX_PACK_API = 2
MODELS = ['differential_inductor']


def definition():
    import structures
    declared = structures._definition('differential_inductor', 'Differential inductor · Symmetric / optional TAP',
                                  'Mirror-symmetric serial winding, alternating crossovers, optional true midpoint TAP.',
                                  structures._DIFFERENTIAL_SCHEMA, ['body', 'crossing', 'tap'])
    declared['emx_metrics'] = ['L', 'Q']
    return declared


def registry_data():
    import edition_data
    from passive_registry import _INDUCTOR_ALIASES, _INDUCTOR_CANDIDATES
    return dict(
        symbol_shape='inductor_symmetric',
        model_pack=edition_data.get('differential_model_pack') or dict(id=None, status='fmp_unavailable', covers=''),
        aliases=_INDUCTOR_ALIASES,
        variables={'turns': 'integer', 'inner_diameter': 'continuous', 'width': 'grid', 'spacing': 'grid'},
        leg_fields=['terminal_gap', 'leg_length'],
        size=dict(kind='spiral', turns='turns', width='width', spacing='spacing'),
        port_layouts=[dict(id='same_side', ports={'P': ['bottom', -1], 'N': ['bottom', 1]}, when=[], set={})],
        layer_sets=[{'body': -2, 'crossing': -3, 'tap': -4}],
        switch_candidates=_INDUCTOR_CANDIDATES)


def build(result, layers, technology, model):
    from passive_symmetric import generate_differential
    return generate_differential(result['parameters'], layers, technology)


def register(flux):
    flux.register_structure(definition(), build, registry=registry_data())
