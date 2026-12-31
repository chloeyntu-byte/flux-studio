"""Files of one passive for the next tool ("Export…" in the window): which exist, what they are for, copying them.

Nothing here computes anything: a file is copied as Flux wrote it, so the checksums recorded elsewhere stay valid.
``package(...)`` gives rows ``{id, title, detail, tools, files: [(source path or content as bytes, file name)]}``; a row without files
says in ``detail`` why.  The rows are the window's part of the table in docs/FLUX_API.md 15.8.
"""
import json
import os
from pathlib import Path
import shutil
import tempfile


def design_file(design, source_context=None):
    """A design file (tfgen.design.v2)."""
    return (json.dumps({'schema': 'tfgen.design.v2', 'design': design, 'source_context': source_context}, ensure_ascii=False,
                       indent=2, allow_nan=False) + '\n').encode('utf-8')


def _row(id, title, tools, files=(), detail=''):
    return dict(id=id, title=title, tools=list(tools), files=[(source, name) for source, name in files], detail=detail)


def design_row(design, problem=None, source_context=None):
    tools = ('ds',)
    if problem:
        return _row('design', 'Design', tools, detail=problem)
    cell = design['cell']
    return _row('design', 'Design', tools, [(design_file(design, source_context), cell + '.design.json')], 'Parameters and metals of ' + cell)


def candidate_row(row, campaign_dir):
    """S-parameters of one EM result with its port description (the result's own JSON: ports in Touchstone order,
    parameters, solver settings)."""
    title, tools = 'EM result: S-parameters and ports', ('ds', 'fmp')
    if not row:
        return _row('result', title, tools, detail='Select a completed result on the EM simulation page.')
    if row.get('status') != 'completed' or not row.get('snp_path') or not os.path.isfile(str(row['snp_path'])):
        return _row('result', title, tools, detail='Result %s has no S-parameter file.' % row.get('id'))
    snp = str(row['snp_path'])
    record = os.path.join(str(campaign_dir or ''), '%s-candidate.json' % row.get('id'))
    files = [(snp, os.path.basename(snp))]
    if not os.path.isfile(record):
        return _row('result', title, tools, detail='The record of result %s is not in the results folder.' % row.get('id'))
    order = (row.get('network') or {}).get('snp_port_order') or []
    return _row('result', title, tools, files + [(record, os.path.basename(record))],
                'Result %s%s' % (row.get('id'), ', ports ' + ' '.join(order) if order else ''))


def read_flow(run_dir):
    """flow.json of a Passive_TOP run with absolute artifact paths (None: not a finished run)."""
    run_dir = Path(run_dir)
    try:
        flow = json.loads((run_dir / 'flow.json').read_text(encoding='utf-8'))
        if flow.get('schema') != 'flux.flow.result.v1':
            return None
        flow['artifacts'] = {key: str(run_dir / value) if isinstance(value, str) else value
                             for key, value in (flow.get('artifacts') or {}).items()}
        return flow
    except (AttributeError, OSError, ValueError):
        return None


def passive_rows(run_dir):
    """The Passive_TOP rows of a run folder (flux_flow): interface, S-parameters with the port table, GDS."""
    flow = read_flow(run_dir) if run_dir else None
    found = {key: value for key, value in ((flow or {}).get('artifacts') or {}).items() if isinstance(value, str) and os.path.isfile(value)}
    missing = 'No finished Passive_TOP run.' if flow is None else None
    cell = (((flow or {}).get('artifacts') or {}).get('passive_cell') or {}).get('cell') or 'passive'
    state = {'fresh': 'EM result up to date', 'not_solved': 'drawn, not simulated'}.get((flow or {}).get('em_status'), 'EM result not usable')
    rows = []
    tools = ('layout-gen', 'ds', 'rc-annot', 'lrcopt')
    if 'interface' in found:
        rows.append(_row('interface', 'Passive_TOP: updated interface', tools, [(found['interface'], os.path.basename(found['interface']))], state))
    else:
        rows.append(_row('interface', 'Passive_TOP: updated interface', tools, detail=missing or 'The run wrote no interface.'))
    title, tools = 'Passive_TOP: S-parameters and ports', ('ds', 'fmp', 'lrcopt')
    ports = Path(run_dir) / 'emx' / 'nport.json' if run_dir else None
    if 'snp' in found and ports.is_file():
        rows.append(_row('nport', title, tools, [(found['snp'], cell + Path(found['snp']).suffix), (str(ports), cell + '.nport.json')], state))
    else:
        rows.append(_row('nport', title, tools, detail=missing or 'The run was not simulated.'))
    title, tools = 'Passive_TOP: GDS and report', ('layout-gen', 'user')
    if 'gds' in found:
        rows.append(_row('gds', title, tools, [(found['gds'], cell + '.gds')] + (
            [(found['assembly'], cell + '.report.json')] if 'assembly' in found else []), 'Cell ' + cell))
    else:
        rows.append(_row('gds', title, tools, detail=missing or 'The run wrote no GDS (check only).'))
    return rows


def existing(rows, folder):
    """Names of the files in ``folder`` an export of ``rows`` would replace."""
    return [name for row in rows for _source, name in row['files'] if (Path(folder) / name).exists()]


def export(rows, folder):
    """Copy the files of ``rows`` into ``folder`` (created when missing), each one complete or not at all."""
    folder = Path(folder).expanduser()
    names = [name for row in rows for _source, name in row['files']]
    twice = sorted({name for name in names if names.count(name) > 1})
    if twice:
        raise ValueError('Two files would have the same name: %s.' % ', '.join(twice))
    folder.mkdir(parents=True, exist_ok=True)
    done = []
    for row in rows:
        for source, name in row['files']:
            target = folder / name
            if not isinstance(source, bytes) and target.exists() and os.path.samefile(source, str(target)):
                done.append(str(target))
                continue
            fd, temporary = tempfile.mkstemp(prefix='.export-', dir=str(folder))
            os.close(fd)
            try:
                if isinstance(source, bytes):
                    Path(temporary).write_bytes(source)
                else:
                    shutil.copyfile(source, temporary)
                os.chmod(temporary, 0o644)
                os.replace(temporary, str(target))
            except BaseException:
                os.unlink(temporary)
                raise
            done.append(str(target))
    return done
