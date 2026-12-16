"""flux_api.quick_model: quick parametric model of one Flux design (docs/FLUX_API.md 12.2).

The model fitter itself is a separate tool and is not part of this edition.  ``quick_model`` checks the design,
computes its digest and reports ``status = 'fmp_unavailable'`` (never raises): callers can rely on the result shape
and fall back to an EMX run.  No OA, no disk writes.
"""
import copy

QUICK_SCHEMA = 'flux.quick_model.v1'
FMP_SCHEMA = 'fmp.quick_model.v1'
FMP_STATUSES = ('ok', 'fit_gate_failed', 'out_of_domain', 'unsupported_structure', 'invalid_input')
ROLE_ORDER = {'inductor': ['P', 'N', 'CT'], 'transformer': ['P1', 'P2', 'S1', 'S2', 'PCT', 'SCT']}
SIBLINGS = ()          # no folder beside Flux is searched in this edition
UNAVAILABLE = 'The quick-model fitter is not part of this edition of Flux Studio.'


def quick_model(design, technology=None, f_hz=None, f0_hz=None, legs=None, elements=True, name=None, gate=None,
                pack=None):
    import flux_api
    import flux_version
    import passive_registry as reg
    ident = flux_version.identity(flux_api.ROOT, flux_api.VERSION_FILE)
    out = dict(schema=QUICK_SCHEMA, status='ok', structure=None, reasons=[], errors=[], warnings=[],
               flux={k: ident.get(k) for k in ('commit', 'dirty', 'source')})
    issues, unused = flux_api._input_issues(design)
    if issues:
        out.update(status='invalid_input', errors=issues, reasons=[e['message'] for e in issues])
        return out
    try:
        canonical = flux_api.canonical_design(design)
        out['design_sha256'] = flux_api.design_digest(design)
    except ValueError as exc:
        out.update(status='invalid_input', reasons=[str(exc)], errors=[dict(code='invalid_design', message=str(exc))])
        return out
    structure = canonical['model']
    out['structure'] = structure
    out['class'] = reg.structure_class(structure) if structure in reg.STRUCTURE_DATA else None
    out['parameters'] = copy.deepcopy(canonical['parameters'])
    out.update(status='fmp_unavailable', reasons=[UNAVAILABLE],
               errors=[dict(code='fmp_unavailable', message=UNAVAILABLE)])
    return out
