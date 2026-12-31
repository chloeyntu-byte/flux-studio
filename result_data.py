"""Read campaign display metrics from the retained Touchstone artifact."""
import copy
import json
import math
from _vendor.vco_shared import edautil
from pathlib import Path


# winding inductance metric -> the table column of its self-resonance
SRF_KEYS = {'L': 'SRF', 'Lp': 'SRFp', 'Ls': 'SRFs'}


def self_resonance(metrics):
    """{'SRF' | 'SRFp' | 'SRFs': (kind, frequency_hz)} of every winding with a measured inductance.

    The self-resonance is the first frequency at which the reactance of the winding's differential input impedance
    (2 pi f L) goes from positive to negative, interpolated between the solved points.  kind 'at': found there;
    'above': no crossing up to the highest solved frequency; 'below': already capacitive at the lowest one."""
    result = {}
    for key, name in SRF_KEYS.items():
        points = []
        for sample in metrics or []:
            frequency = sample.get('reported_frequency_hz', sample.get('frequency_hz'))
            value = sample.get(key)
            if all(isinstance(v, (int, float)) and math.isfinite(v) for v in (frequency, value)) and frequency > 0:
                points.append((float(frequency), float(frequency) * value))
        if not points:
            continue
        points.sort()
        for (f0, x0), (f1, x1) in zip(points, points[1:]):
            if x0 > 0 >= x1:
                result[name] = ('at', f0 + (f1 - f0) * x0 / (x0 - x1))
                break
        else:
            result[name] = ('below', points[0][0]) if points[-1][1] <= 0 else ('above', points[-1][0])
    return result


def srf_text(entry):
    """A self_resonance() entry in GHz: '12.35', '> 65' or '< 1'."""
    if not entry:
        return '—'
    kind, hz = entry
    return {'at': '', 'above': '> ', 'below': '< '}[kind] + '%.4g' % (hz / 1e9)


def hydrate_row(row, metric_specs=None):
    """``metric_specs`` adds pin-assigned metrics (see emx_search.metric_specs)."""
    result = copy.deepcopy(row)
    if result.get('status') != 'completed':
        result['metrics'] = []
        return result
    result['metrics'] = []
    try:
        path = Path(result['snp_path'])
        network = result.get('network') or {}
        if not network.get('ports') or not network.get('frequencies_hz'):
            with (Path(result['job_dir']) / 'job.json').open(encoding='utf-8') as stream:
                job = json.load(stream)
            network = dict(ports=job['ports'], frequencies_hz=job['frequencies_hz'], snp_sha256=network.get('snp_sha256'))
        before = path.stat()
        digest = edautil.sha256_file(path)
        expected = network.get('snp_sha256')
        if expected and digest.lower() != str(expected).lower():
            raise ValueError('SNP SHA-256 differs from the campaign record')
        from emx_adapter import read_touchstone, summarize_network, touchstone_ports
        from emx_campaign import _metrics
        ports = network['ports']
        if path.suffix.lower() != '.s%dp' % touchstone_ports(ports):
            # copied under a wrong port count by an earlier version: the solver's own file, same content (digest below)
            with (Path(result['job_dir']) / 'job.json').open(encoding='utf-8') as stream:
                path = Path(json.load(stream)['outputs']['touchstone'])
            if edautil.sha256_file(path) != digest:
                raise ValueError('the port count in the file name is wrong and the solver file differs')
            result['snp_path'] = str(path)
            before = path.stat()
        parsed = read_touchstone(path, touchstone_ports(ports), network['frequencies_hz'])
        summary = summarize_network(parsed, ports, metric_specs)
        result['metrics'] = _metrics(summary)
        if summary.get('pin_metric_errors'):
            result['pin_metric_errors'] = summary['pin_metric_errors']
        after = path.stat()
        if (before.st_ino, before.st_size, getattr(before, 'st_mtime_ns', before.st_mtime)) != (after.st_ino, after.st_size, getattr(after, 'st_mtime_ns', after.st_mtime)):
            raise ValueError('SNP changed while reading')
        result.pop('data_error', None)
    except Exception as exc:
        result['metrics'] = []
        result['data_error'] = 'SNP data unavailable: %s' % exc
    return result


def _structure_axis(design):
    """(new axis name, value mapping) of the ``structure`` axis of a campaign stored under a former model id, as the
    pack of the structure that draws it now declares it (hook legacy_structure_axis); None otherwise."""
    import structure_rules
    from structures import LEGACY_MODEL, LEGACY_MODELS
    model = design.get('model') or LEGACY_MODEL
    rule = structure_rules.hook(LEGACY_MODELS.get(model), 'legacy_structure_axis') if model in LEGACY_MODELS else None
    return rule() if rule else None


def _migrate_structure_axis(design, config, fields, rows, axis_rule):
    """A former campaign swept ``structure`` (a routing variant): the axis becomes the option its structure pack
    names, as the migrated designs of its rows.  Returns
    whether it was renamed."""
    if axis_rule is None:
        return False
    name, mapping = axis_rule
    renamed = False
    for axis in config.get('axes') or []:
        if axis.get('name') == 'structure':
            axis['name'] = name
            if isinstance(axis.get('values'), list):
                axis['values'] = [mapping.get(v, v) if isinstance(v, str) else v for v in axis['values']]
            renamed = True
    for field in fields:
        if field['name'] == 'structure':
            field.update(name=name, type='string')
    return renamed


def attach_current(source, current_source):
    """Give stored results the runtime and port definition of the open layout when it is the same library and model."""
    from structures import apply_import_defaults
    current_source = current_source if isinstance(current_source, dict) else {}
    identity = source.get('identity') or {}
    current_id = current_source.get('identity') or {}
    keys = ('workspace', 'cds_lib', 'library', 'technology', 'library_path')
    matches = all(identity.get(k) and identity.get(k) == current_id.get(k) for k in keys)
    # Compare the migrated model ids: the current source never names
    # transformer_implicit any more.
    current_design = apply_import_defaults(copy.deepcopy(current_source.get('design') or {}))
    matches = matches and (source.get('design') or {}).get('model') == current_design.get('model')
    if matches:
        source['runtime'] = copy.deepcopy(current_source.get('runtime') or {})
        source['definition'] = copy.deepcopy(current_source.get('definition') or source.get('definition') or {})
    return source


def load_campaign(directory, current_source=None):
    """Read public campaign metadata and row index; never read OA or cached metrics."""
    directory = Path(directory)
    with (directory / 'campaign.json').open(encoding='utf-8') as stream:
        meta = json.load(stream)
    with (directory / 'index.json').open(encoding='utf-8') as stream:
        rows = json.load(stream)
    if not isinstance(meta, dict) or meta.get('schema') != 'flux.emx.campaign.v1':
        raise ValueError('Unsupported or missing campaign schema.')
    identity = meta.get('identity'); design = meta.get('design'); config = meta.get('config')
    if not isinstance(identity, dict) or not isinstance(design, dict) or not isinstance(config, dict):
        raise ValueError('Campaign identity, design or configuration is missing.')
    if not isinstance(rows, list) or any(not isinstance(row, dict) or row.get('id') is None for row in rows):
        raise ValueError('Campaign result index must be a list of identified rows.')
    ids = [str(row['id']) for row in rows]
    if len(ids) != len(set(ids)):
        raise ValueError('Campaign result index contains duplicate candidate IDs.')
    fields = []
    for axis in config.get('axes') or []:
        if not isinstance(axis, dict) or not isinstance(axis.get('name'), str):
            raise ValueError('Invalid campaign axis.')
        choices = axis.get('values') or []
        nonnull = [x for x in choices if x is not None]
        kind = 'bool' if nonnull and all(isinstance(x, bool) for x in nonnull) else 'string' if any(isinstance(x, str) for x in nonnull) else 'float'
        fields.append(dict(name=axis['name'], type=kind, optional=None in choices))
    from structures import apply_import_defaults
    # Campaigns written before a parameter existed keep its implied value; a
    # campaign of a former model id becomes the structure that draws it now.
    migrated = apply_import_defaults(copy.deepcopy(design))
    config = copy.deepcopy(config)
    axis_rule = _structure_axis(design)
    renamed = _migrate_structure_axis(design, config, fields, rows, axis_rule)
    source = dict(identity=copy.deepcopy(identity), design=migrated, fields=fields,
                  offline=bool(meta.get('synthetic_example')))   # no library behind these results
    attach_current(source, current_source)
    result = copy.deepcopy(rows)
    for row in result:
        # a campaign that ships with its SNP files names them relative to its own folder
        if row.get('snp_path') and not Path(row['snp_path']).is_absolute():
            row['snp_path'] = str((directory / row['snp_path']).resolve())
        if renamed and isinstance(row.get('values'), dict) and 'structure' in row['values']:
            value = row['values'].pop('structure')
            row['values'][axis_rule[0]] = axis_rule[1].get(value, value)
        apply_import_defaults(row.get('design'))
        row['metrics'] = []
        row['objective_values'] = []
        row['objectives'] = []
        row['feasible'] = None
        row['violation'] = None
        row.pop('data_error', None)
        row.pop('_data_pending', None)
    return dict(source=source, config=config, rows=result, original_run_id=meta.get('run_id'))
