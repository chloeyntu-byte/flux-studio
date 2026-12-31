"""Checks attached to every assembly nport deliverable: passivity, causality and the fundamental-band Q error.

* passivity: min eigenvalue of I - S^H S per frequency (pass >= -1e-6), numpy.
* causality / passivity as the simulator sees it: Spectre reading the nport with its default settings
  (``interp=linear``, passivity check, causality=fmax) -- the reading every nport post-simulation uses (no bbspice);
  its passivity / causality messages are recorded.
* Q error: L / Q of a pin pair (other pins open, CT / TAP pins AC-grounded) from the nport directly vs from a Spectre
  AC on the same file with that default reading.

* trust: R(f) of the pair must rise monotonically over the band (``--mono-band``) and a companion
  few-port nport (``--companion`` or the one the metadata registers) must cover every band point with |dQ| <=
  ``--dq-max`` (3 %).  trust = trusted (exit 0) / untrusted (exit 1) / 'unverified (no companion)' (exit 3); errors
  (no comparable point, requested Spectre comparison without result) exit 2.  cond_1(I - S) is recorded for information only; it is no criterion (S3 port numerics raise it to
  500-1600 on accurate results).

Spectre missing (or failing to run): the causality and Q comparison are skipped and the report says so; an earlier
``spectre_default`` is replaced only after a run that succeeded and covers every requested frequency.

usage: python nport_checks.py DIR [--pair P N ...] [--ground PIN ...] --band GHZ [GHZ ...] [--no-spectre] [--out DIR]
DIR holds nport.json (Flux nport metadata) and its Touchstone file; writes nport_checks.json / nport_checks.md.
"""
import argparse
import json
from _vendor.vco_shared import edautil
import math
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import numpy as np

import emx_adapter

PASSIVITY_TOL = -1e-6
SPECTRE_DEFAULT = ''          # nport model parameters: none = Spectre defaults (interp=linear)


def load(directory):
    """Metadata, port names, the Touchstone file and the network.  With ``touchstone_sha256`` in the metadata the file
    used is the one with that hash (the metadata path or a same-name copy in DIR); none -> error."""
    directory = Path(directory).resolve()
    meta = json.loads((directory / 'nport.json').read_text())
    names = [p['name'] for p in meta['ports']]
    named = Path(meta['touchstone'])
    candidates = [named if named.is_absolute() else directory / named, directory / named.name]
    sha = meta.get('touchstone_sha256')
    snp = None
    for path in candidates:
        if path.is_file() and (sha is None or emx_adapter._hash(str(path)) == sha):
            snp = path.resolve()
            break
    if snp is None:
        raise ValueError('no Touchstone file matching the metadata (%s, sha256 %s)' % (meta['touchstone'], sha))
    # The solver adapter's own check (printed precision), so a file Flux accepted is accepted here.
    net = emx_adapter.read_touchstone(str(snp), len(names), meta.get('frequencies_hz'))
    return meta, names, snp, net


def default_ground(meta, pair):
    return [p['name'] for p in meta['ports'] if (p.get('leg') == 'CTAP' or p.get('role') == 'tap') and p['name'] not in pair]


def passivity(net):
    rows = []
    for row in net['rows']:
        s = np.array(row['s'], dtype=complex)
        rows.append((row['frequency_hz'], float(np.linalg.eigvalsh(np.eye(len(s)) - s.conj().T @ s).min())))
    bad = [(f, e) for f, e in rows if e < PASSIVITY_TOL]
    worst = min(rows, key=lambda r: r[1])
    return dict(criterion='min eig(I - S^H S) >= %g' % PASSIVITY_TOL, points=len(rows), violations=len(bad),
                worst=dict(f_ghz=worst[0] / 1e9, min_eig=worst[1]), violating_ghz=[round(f / 1e9, 3) for f, _ in bad])


def pair_z(s, z0, names, pair, ground):
    index = {n: i for i, n in enumerate(names)}
    if len(pair) != 2 or len(set(pair)) != 2 or set(pair) & set(ground):
        raise ValueError('A pair needs two distinct, ungrounded ports.')
    unknown = (set(pair) | set(ground)) - set(index)
    if unknown:
        raise ValueError('Unknown ports: %s.' % ', '.join(sorted(unknown)))
    eye = np.eye(len(s))
    z = z0 * (eye + s) @ np.linalg.inv(eye - s)
    g = [index[n] for n in ground]
    if g:
        keep = [i for i in range(len(z)) if i not in g]
        z = z[np.ix_(keep, keep)] - z[np.ix_(keep, g)] @ np.linalg.solve(z[np.ix_(g, g)], z[np.ix_(g, keep)])
        index = {names[k]: i for i, k in enumerate(keep)}
    a, b = index[pair[0]], index[pair[1]]
    return z[a, a] + z[b, b] - z[a, b] - z[b, a]


def direct_q(net, names, pair, ground, band_ghz, exact_frequencies=False):
    """L / Q per requested band frequency on the grid; a singular sample (ideal open / short) is skipped and
    marked; frequencies off the grid are listed in ``missing``."""
    freqs = np.array([r['frequency_hz'] for r in net['rows']])
    out, missing, singular = {}, [], []
    for f in band_ghz:
        key = f if exact_frequencies else round(f, 4)
        k = int(np.argmin(abs(freqs - f * 1e9)))
        if abs(freqs[k] - f * 1e9) > 1:
            missing.append(f)
            continue
        try:
            z = pair_z(np.array(net['rows'][k]['s'], dtype=complex), net['reference_ohms'], names, pair, ground)
        except np.linalg.LinAlgError as exc:
            singular.append(f)
            out[key] = dict(skipped='singular network at this point (%s)' % exc)
            continue
        if f <= 0 or z.real == 0 or not (math.isfinite(z.real) and math.isfinite(z.imag)):
            singular.append(f)
            out[key] = dict(skipped='no finite Q at this frequency')
            continue
        w = 2 * np.pi * freqs[k]
        out[key] = dict(L_nH=z.imag / w * 1e9, Q=z.imag / z.real, R_ohms=z.real)
    return out, missing, singular


def monotonic_r(net, names, pair, ground, lo_ghz, hi_ghz):
    """R(f) of the pair on every grid point in [lo, hi]: rising (non-decreasing within 1e-6 relative)?  cond_1(I - S)
    per point is recorded for information."""
    rows = []
    for row in net['rows']:
        f = row['frequency_hz'] / 1e9
        if not lo_ghz - 1e-9 <= f <= hi_ghz + 1e-9 or f <= 0:
            continue
        s = np.array(row['s'], dtype=complex)
        cond = float(np.linalg.cond(np.eye(len(s)) - s, 1))
        try:
            z = pair_z(s, net['reference_ohms'], names, pair, ground)
        except np.linalg.LinAlgError:
            rows.append(dict(f_ghz=f, skipped='singular', cond=cond))
            continue
        rows.append(dict(f_ghz=f, R=z.real, cond=cond))
    values = [r for r in rows if 'R' in r]
    drops = [dict(f_ghz=b['f_ghz'], dR_rel=(b['R'] - a['R']) / abs(a['R']))
             for a, b in zip(values, values[1:]) if a['R'] > 0 and b['R'] < a['R'] * (1 - 1e-6)]
    return dict(band_ghz=[lo_ghz, hi_ghz], points=len(values), monotonic=bool(values) and len(values) == len(rows)
                          and all(math.isfinite(r['R']) and r['R'] > 0 for r in values) and not drops, drops=drops,
                cond_info=dict(max=max((r['cond'] for r in rows), default=None), note='information only, no criterion'))


def companion_dq(directory, pair, ground, band_ghz, direct, limit, exact_frequencies=False):
    """|dQ| of the pair against a companion few-port nport (same pins present), at the band points."""
    meta, names, snp, net = load(directory)
    missing = [n for n in list(pair) + list(ground) if n not in names]
    if missing:
        return dict(directory=str(directory), error='companion lacks pins %s' % missing)
    ref, _missing, _singular = direct_q(net, names, pair, ground, band_ghz, exact_frequencies)
    rows = []
    for f, d in direct.items():
        r = ref.get(f)
        if 'Q' in d and r and r.get('Q') and r.get('L_nH'):
            rows.append(dict(f_ghz=f, Q=d['Q'], Q_companion=r['Q'], L_nH=d['L_nH'], L_companion_nH=r['L_nH'], dQ=(d['Q'] - r['Q']) / r['Q'],
                             dL=(d['L_nH'] - r['L_nH']) / r['L_nH']))
    worst = max((abs(r['dQ']) for r in rows), default=None)
    wanted = [f for f, d in direct.items() if 'Q' in d]
    uncovered = [f for f in wanted if f not in {r['f_ghz'] for r in rows}]
    passivity_report = passivity(net)
    out = dict(directory=str(directory), nport=str(snp), rows=rows, max_abs_dQ=worst, limit=limit,
               uncovered_ghz=uncovered, passivity=passivity_report,
               ok=worst is not None and worst <= limit and not uncovered and not passivity_report['violations'])
    if uncovered:
        out['error'] = 'companion does not cover the acceptance frequencies %s' % uncovered
    return out


def spectre_command():
    """(environment script or None, spectre executable) or None when Spectre is not available."""
    # Order: TFGEN_SPECTRE, a launcher wrapper in ../bin beside the Flux folder (it can run Spectre with its own
    # libraries; a bare SPECTRE/bin/spectre on PATH may pick the 32-bit binary against 64-bit libs), then PATH.
    exe = os.environ.get('TFGEN_SPECTRE')
    if not exe:
        candidate = Path(__file__).resolve().parent.parent / 'bin' / 'spectre'
        if candidate.is_file() and os.access(str(candidate), os.X_OK):
            exe = str(candidate)
    exe = exe or shutil.which('spectre')
    if not exe:                                      # not on PATH: an installation on this machine
        import site_detect
        exe = next((path for path, _source in site_detect.installations('spectre')), None)
    if not exe:
        return None
    return cadence_env(), exe


def spectre_environment():
    """The environment for a Spectre child.  Without a site setup the launcher picks its 32-bit binary, which needs
    libraries a 64-bit machine rarely has; an explicit choice wins."""
    environment = dict(os.environ)
    environment.setdefault('CDS_AUTO_64BIT', 'ALL')
    return environment


def spectre_problem():
    """Why Spectre does not run here ('' when it does, or when there is none and the check is skipped): one resistor is
    simulated, so that a missing library or licence shows before a long solve and not after it."""
    found = spectre_command()
    if found is None:
        return ''
    import tempfile
    import command_hook
    env, exe = found
    with tempfile.TemporaryDirectory(prefix='flux-spectre-') as folder:
        os.chmod(folder, 0o755)
        Path(folder, 'tb.scs').write_text('simulator lang=spectre\nV1 (a 0) vsource dc=1\nR1 (a 0) resistor r=1\nop1 dc\n')
        cmd = '%scd %s && %s tb.scs -format psfascii -raw psf +log spectre.log 2>&1' % (
            ('source %s >/dev/null 2>&1; ' % shlex.quote(str(env))) if env else '', shlex.quote(folder), shlex.quote(str(exe)))

        def attempt(argv, environment, timeout):
            try:
                done = subprocess.run(argv, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      timeout=timeout)
            except subprocess.TimeoutExpired:
                return 'no answer within %g s' % timeout
            lines = [line.strip() for line in done.stdout.decode('utf-8', 'replace').splitlines() if line.strip()]
            told = [line for line in lines if re.search(r'error|fatal|licen', line, re.I) and 'error found by spectre' not in line] or lines[-1:]
            return '' if done.returncode == 0 else 'exit %s%s' % (done.returncode, ': ' + told[0][:300] if told else '')
        problem = attempt(['bash', '-c', cmd], spectre_environment(), 180)
        if problem and command_hook.prefix('spectre'):          # it may run only where the wrapper takes it
            problem = attempt(command_hook.wrap_argv(['bash', '-c', command_hook.RESTORE_SHELL + cmd], 'spectre'),
                              command_hook.wrap_environment(spectre_environment(), 'spectre'), None)
    if not problem:
        return ''
    return 'Spectre does not run (%s; %s).%s' % (exe, problem, '' if env else
        ' No Cadence environment script was found: set TFGEN_CADENCE_ENV or flux_config.sh.')


def cadence_env():
    """The Cadence environment script for Spectre: the same discovery as the EMX / Virtuoso children
    (runtime_config.cadence_env_file: TFGEN_CADENCE_ENV, flux_config.sh) with a cadence_bridge_env.sh beside the Flux folder or on PATH as the
    default; None when none exists (Spectre then runs with the inherited environment and the report says so)."""
    import runtime_config
    return runtime_config.cadence_env_file(default=runtime_config.default_cadence_env())


def _parse_psf(path):
    body = path.read_text().split('VALUE', 1)[1]
    out = {'freq': []}
    for m in re.finditer(r'"([^"]+)"\s+(\(\s*[-0-9.eE+]+\s+[-0-9.eE+]+\s*\)|[-0-9.eE+]+)', body):
        key, val = m.group(1), m.group(2)
        if key == 'freq':
            out['freq'].append(float(val))
        elif val.startswith('('):
            re_, im = val.strip('()').split()
            out.setdefault(key, []).append(complex(float(re_), float(im)))
    return out


def spectre_q(snp, names, pair, ground, band_ghz, work, required=None):
    """Spectre AC with the default nport reading; returns (report, None) or (None, reason)."""
    found = spectre_command()
    if found is None:
        return None, 'Spectre not available (set TFGEN_SPECTRE, put a launcher at ../bin/spectre beside Flux, or add spectre to PATH): causality and Q comparison skipped'
    env, exe = found
    work = Path(work)
    work.mkdir(parents=True)                       # always a new directory (the caller's previous output stays)
    nodes = ['0 0' if n in ground else '%s 0' % n.lower() for n in names]
    text = ['simulator lang=spectre', 'global 0', 'X1 (%s) npmod' % ' '.join(nodes),
            'model npmod nport file="%s" %s' % (snp, SPECTRE_DEFAULT),
            'I1 (%s %s) isource dc=0 mag=1' % (pair[0].lower(), pair[1].lower()),
            'ac1 ac values=[%s]' % ' '.join('%gG' % f for f in band_ghz)]
    (work / 'tb.scs').write_text('\n'.join(text) + '\n')
    cmd = '%scd %s && %s tb.scs -format psfascii -raw psf +log spectre.log > spectre.out 2>&1' % (
        ('source %s >/dev/null 2>&1; ' % env) if env else '', work, exe)
    import command_hook
    words = command_hook.prefix('spectre')
    if words:
        cmd = command_hook.RESTORE_SHELL + cmd
    done = subprocess.run(command_hook.wrap_argv(['bash', '-c', cmd], 'spectre'), check=False,
                          env=command_hook.wrap_environment(spectre_environment(), 'spectre'),
                          stderr=subprocess.PIPE if words else None)
    code = done.returncode
    if words and code and not (work / 'spectre.out').exists():       # the redirect of cmd never ran
        return None, '%s (causality and Q comparison skipped)' % command_hook.failure(
            words, code, (done.stderr or b'').decode('utf-8', 'replace'))
    log = (work / 'spectre.log').read_text(errors='replace') if (work / 'spectre.log').exists() else ''
    messages = [line.strip() for line in log.splitlines()
                if re.search(r'passiv|causal|violat|enforce|warning|error', line, re.I) and 'Reading file' not in line]
    psf = work / 'psf' / 'ac1.ac'
    if code != 0 or not psf.exists():
        hint = '' if env else ('; no Cadence environment script was found (set TFGEN_CADENCE_ENV or flux_config.sh, or '
                               'put cadence_bridge_env.sh beside the Flux folder) -- a license error is likely')
        return None, 'Spectre failed (exit %s, see %s): causality and Q comparison skipped%s' % (code, work / 'spectre.out', hint)
    values = _parse_psf(psf)
    covered = {round(f / 1e9, 4) for f in values['freq']}
    wanted = {round(f, 4) for f in (required if required is not None else band_ghz)}
    if not wanted <= covered:
        return None, 'Spectre PSF does not cover every requested frequency (missing %s): comparison skipped' % sorted(
            wanted - covered)
    q = {}
    for k, f in enumerate(values['freq']):
        z = -(values[pair[0].lower()][k] - values[pair[1].lower()][k])
        w = 2 * np.pi * f
        q[round(f / 1e9, 4)] = dict(L_nH=z.imag / w * 1e9, Q=z.imag / z.real)
    return dict(reading='Spectre default (interp=linear)', Q=q, messages=messages[:40], environment=env,
                causality_messages=[m for m in messages if re.search(r'causal', m, re.I)][:20]), None


def _write(path, text):
    edautil.atomic_write_text(str(path), text)


def run(directory, pair, band_ghz, ground=None, spectre=True, out=None, mono_band=None, companion=None, dq_max=0.03,
        exact_frequencies=False):
    """All checks; the report (passivity always) is written even when the comparison cannot be made.  ``errors``
    lists what makes the run fail (no requested frequency on the grid ...)."""
    directory = Path(directory).resolve()
    meta, names, snp, net = load(directory)
    snp = Path(snp).resolve()
    ground = default_ground(meta, pair) if ground is None else list(ground)
    out = Path(out).resolve() if out else directory
    out.mkdir(parents=True, exist_ok=True)
    freqs = [r['frequency_hz'] for r in net['rows']]
    report = dict(nport=str(snp), ports=len(names), points=len(freqs), f_min_ghz=min(freqs) / 1e9, f_max_ghz=max(freqs) / 1e9,
                  pair=list(pair), ground=ground, passivity=passivity(net), errors=[])
    if not band_ghz or any(not math.isfinite(f) or f <= 0 for f in band_ghz):
        raise ValueError('The acceptance band needs positive finite frequencies.')
    direct, missing, singular = direct_q(net, names, pair, ground, band_ghz, exact_frequencies)
    report.update(direct=direct, off_grid_ghz=missing, singular_ghz=singular)
    usable = [f for f, d in direct.items() if 'Q' in d]
    lo, hi = mono_band or (min(band_ghz), max(band_ghz))
    report['r_monotonic'] = monotonic_r(net, names, pair, ground, lo, hi)
    if companion is None and isinstance(meta.get('companion'), dict) and meta['companion'].get('directory'):
        companion = meta['companion']['directory']
        if not Path(companion).is_absolute():
            companion = directory / companion
    report['companion'] = companion_dq(Path(companion).resolve(), pair, ground, band_ghz, direct, dq_max,
                                       exact_frequencies) if companion else None
    # without a companion the result is not 'trusted' but 'unverified' (R(f) alone is not enough).
    if report['passivity']['violations'] or not report['r_monotonic']['monotonic']:
        report['trust'] = 'untrusted'
    elif missing or singular:
        report['trust'] = 'untrusted'
    elif report['companion'] is None:
        report['trust'] = 'unverified (no companion)'
    else:
        report['trust'] = 'trusted' if report['companion'].get('ok') else 'untrusted'
    report['trusted'] = report['trust'] == 'trusted'
    if not usable:
        report['errors'].append('no requested band frequency gives a comparison (off grid: %s; singular: %s)'
                                % (missing or 'none', singular or 'none'))
    sim, why = None, 'Spectre comparison not requested (--no-spectre)'
    if spectre and usable and spectre_command() is None:
        why = 'Spectre not available (set TFGEN_SPECTRE, put a launcher at ../bin/spectre beside Flux, or add spectre to PATH): causality and Q comparison skipped'
    elif spectre and usable:
        import tempfile
        work = Path(tempfile.mkdtemp(prefix='spectre_default.', dir=str(out)))
        os.chmod(str(work), 0o755)
        try:
            sim, why = spectre_q(snp, names, pair, ground, usable, work / 'run', required=band_ghz)
        except Exception as exc:                 # the passivity report is written whatever Spectre does
            sim, why = None, 'Spectre comparison failed: %s' % exc
        if sim:
            final = out / 'spectre_default'
            if final.exists():
                shutil.rmtree(str(final))       # replaced only after a successful run
            os.replace(str(work / 'run'), str(final))
            shutil.rmtree(str(work), ignore_errors=True)
            sim['work'] = str(final)
            # Spectre wrote its messages while it ran in the temporary directory: name the final one.
            for key in ('messages', 'causality_messages'):
                sim[key] = [m.replace(str(work / 'run'), str(final)) for m in sim.get(key) or []]
        else:
            why = '%s (work kept in %s)' % (why, work)
    elif spectre:
        why = 'Spectre comparison skipped: no usable band frequency'
    if spectre and not sim and spectre_command() is not None:
        # Explicitly requested and available but nothing compared (failed run, partial PSF ...): a failed check.
        report['errors'].append('Spectre comparison requested but no comparable point: %s' % why)
    if sim:
        errs = []
        for f in usable:
            d, s = direct[f], sim['Q'].get(round(f, 4))
            if s and d['Q'] and d['L_nH']:
                errs.append(dict(f_ghz=f, dQ=(s['Q'] - d['Q']) / d['Q'], dL=(s['L_nH'] - d['L_nH']) / d['L_nH']))
        sim['Q_rel_err'] = errs
        sim['max_abs_dQ'] = max((abs(e['dQ']) for e in errs), default=None)
        sim['max_abs_dL'] = max((abs(e['dL']) for e in errs), default=None)
        report['spectre'] = sim
        if not errs:
            report['errors'].append('Spectre ran but gave no comparable point')
    else:
        report['spectre'] = None
        report['spectre_skipped'] = why
    _write(out / 'nport_checks.json', json.dumps(report, indent=1, default=str))
    _write(out / 'nport_checks.md', markdown(report))
    return report


def markdown(report):
    p = report['passivity']
    lines = ['# nport checks: %s' % Path(report['nport']).name, '',
             '- grid: %d points, %.1f-%.1f GHz, %d ports' % (report['points'], report['f_min_ghz'], report['f_max_ghz'], report['ports']),
             '- passivity (numpy, %s): %d violating points; worst %.3g at %.2f GHz' % (
                 p['criterion'], p['violations'], p['worst']['min_eig'], p['worst']['f_ghz']),
             '- Q pair: %s - %s, AC ground %s, other ports open' % (report['pair'][0], report['pair'][1], report['ground'] or 'none'),
             '- R(f) monotonic over %.2f-%.2f GHz: %s (%d points%s); cond_1(I - S) max %s (information only)' % (
                 report['r_monotonic']['band_ghz'][0], report['r_monotonic']['band_ghz'][1], report['r_monotonic']['monotonic'],
                 report['r_monotonic']['points'], '; drops at %s GHz' % [round(d['f_ghz'], 3) for d in report['r_monotonic']['drops']]
                 if report['r_monotonic']['drops'] else '', '%.3g' % report['r_monotonic']['cond_info']['max']
                 if report['r_monotonic']['cond_info']['max'] is not None else 'n/a'),
             '- companion |dQ|: %s' % ('none' if not report.get('companion') else report['companion'].get('error') or
                                       '%.2f %% (limit %.0f %%, %s)' % (100 * (report['companion']['max_abs_dQ'] or 0),
                                                                      100 * report['companion']['limit'], report['companion']['directory'])),
             '- trust: %s' % report['trust']]
    sim = report.get('spectre')
    if not sim:
        lines += ['- Spectre: %s' % report.get('spectre_skipped'), '', '| f (GHz) | L direct (nH) | Q direct |', '|---|---|---|']
        lines += ['| %.2f | %.4f | %.2f |' % (f, d['L_nH'], d['Q']) if 'Q' in d else '| %.2f | %s | |' % (f, d['skipped'])
                  for f, d in report['direct'].items()]
        lines += [''] + ['**error**: %s' % e for e in report.get('errors') or []]
        return '\n'.join(lines) + '\n'
    lines += ['- Spectre reading: %s; max |dQ| %s, max |dL| %s' % (
        sim['reading'], 'n/a' if sim['max_abs_dQ'] is None else '%.2f %%' % (100 * sim['max_abs_dQ']),
        'n/a' if sim['max_abs_dL'] is None else '%.2f %%' % (100 * sim['max_abs_dL'])),
        '- Spectre passivity / causality messages: %s' % ('; '.join(sim['messages'][:6]) or 'none'), '',
        '| f (GHz) | L direct (nH) | Q direct | Q Spectre | dQ |', '|---|---|---|---|---|']
    for f, d in report['direct'].items():
        if 'Q' not in d:
            lines.append('| %.2f | %s | | | |' % (f, d['skipped']))
            continue
        s = sim['Q'].get(round(f, 4))
        lines.append('| %.2f | %.4f | %.2f | %s | %s |' % (f, d['L_nH'], d['Q'], '%.2f' % s['Q'] if s else 'n/a',
                                                         '%+.2f %%' % (100 * (s['Q'] - d['Q']) / d['Q']) if s else 'n/a'))
    return '\n'.join(lines) + '\n'


def run_pairs(directory, band_ghz, pairs=None, ground=None, spectre=True, out=None, mono_band=None,
              companion=None, dq_max=0.03, exact_frequencies=False):
    """Check explicit pairs or the winding-role pairs recorded in nport.json."""
    directory = Path(directory).resolve()
    out = Path(out).resolve() if out else directory / 'checks'
    out.mkdir(parents=True, exist_ok=True)
    if pairs is None:
        pairs = json.loads((directory / 'nport.json').read_text()).get('q_pairs')
    if not pairs:
        raise ValueError('No complete winding pairs in nport metadata; supply --pair P N.')
    reports = []
    for index, check in enumerate(pairs, 1):
        pair_ground = ground if ground is not None else check.get('ground')
        report = run(directory, check['pair'], band_ghz, pair_ground, spectre, out / ('pair-%02d' % index),
                     mono_band, companion, dq_max, exact_frequencies)
        reports.append(dict(report, **{k: check[k] for k in ('magnet', 'winding') if k in check}))
    errors = [error for report in reports for error in report['errors']]
    states = {report['trust'] for report in reports}
    trust = ('untrusted' if 'untrusted' in states else 'trusted' if states == {'trusted'}
             else 'unverified (no companion)')
    summary = dict(trust=trust, trusted=trust == 'trusted', passivity=reports[0]['passivity'],
                   errors=errors, pairs=reports)
    _write(out / 'nport_checks.json', json.dumps(summary, indent=1, default=str))
    _write(out / 'nport_checks.md', pair_markdown(summary))
    return summary


def pair_markdown(summary):
    sections = ['# Winding checks', '', '- trust: ' + summary['trust'], '']
    for report in summary['pairs']:
        sections.append('## ' + ' / '.join(report['pair']))
        sections.append('')
        sections.append(markdown(report))
    return '\n'.join(sections)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('directory')
    parser.add_argument('--pair', nargs=2, action='append',
                        help='P N (repeat for multiple pairs; defaults to the recorded winding roles)')
    parser.add_argument('--ground', nargs='*', default=None, help='AC-grounded pins (default: CT / TAP pins)')
    parser.add_argument('--band', nargs='+', type=float, required=True, help='fundamental band frequencies, GHz')
    parser.add_argument('--no-spectre', action='store_true')
    parser.add_argument('--out')
    parser.add_argument('--mono-band', nargs=2, type=float, help='GHz range of the R(f) monotonic check (default: --band span)')
    parser.add_argument('--companion', help='companion few-port nport directory (default: the one nport.json registers)')
    parser.add_argument('--dq-max', type=float, default=0.03)
    args = parser.parse_args(argv)
    try:
        kwargs = dict(ground=args.ground, spectre=not args.no_spectre, out=args.out,
                      mono_band=tuple(args.mono_band) if args.mono_band else None,
                      companion=args.companion, dq_max=args.dq_max)
        single = args.pair and len(args.pair) == 1
        if single:
            report = run(args.directory, args.pair[0], args.band, **kwargs)
        else:
            pairs = [dict(pair=pair) for pair in args.pair] if args.pair else None
            report = run_pairs(args.directory, args.band, pairs, **kwargs)
    except ValueError as exc:
        print('nport_checks: %s' % exc)
        return 2
    print(markdown(report) if single else pair_markdown(report))
    if report['errors']:
        print('nport_checks: ' + '; '.join(report['errors']))
        return 2
    if report['passivity']['violations'] or report['trust'] == 'untrusted':
        return 1
    return 0 if report['trust'] == 'trusted' else 3        # 3: trust unverified (no companion)


if __name__ == '__main__':
    raise SystemExit(main())
