"""Smooth UI fonts: many Python builds ship a Tk without Xft (bitmap fonts only), while the Tcl/Tk of the Cadence
installation has it.  Prints a JSON object with the environment the UI process needs, or {} when nothing is needed or
usable.  Every candidate is tried in a child process first, so an unusable library never reaches the UI.

FLUX_SMOOTH_FONTS=no switches this off; FLUX_TK_LIB_DIR names a folder with libtcl8.6.so and libtk8.6.so.
"""
import json
import os
import subprocess
import sys

# fontconfig (Xft) lists family names as written ('DejaVu Sans'), the X core fonts are lower case ('dejavu sans')
PROBE = ('import tkinter as tk; from tkinter import font, ttk; r = tk.Tk(); r.withdraw(); ttk.Button(r, text="x").pack(); '
         'r.update_idletasks(); names = font.families(r); '
         'print("fontsystem=" + ("xft" if any(n != n.lower() for n in names) else "x11")); r.destroy()')


def font_system(extra=None):
    """'xft', 'x11', ... of this interpreter's Tk ('' when it does not start)."""
    try:
        run = subprocess.run([sys.executable, '-c', PROBE], env=dict(os.environ, **(extra or {})), stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return ''
    text = run.stdout.decode('utf-8', 'replace')
    return text.partition('fontsystem=')[2].strip() if run.returncode == 0 else ''


def installation_roots(environ):
    """Cadence roots named by the environment, then the one of the virtuoso on the PATH."""
    for key in ('CDSHOME', 'IC_HOME', 'CDS_ROOT', 'CDS_INST_DIR'):
        if environ.get(key):
            yield environ[key]
    programs = [environ.get('TFGEN_VIRTUOSO', '')] + [os.path.join(folder, 'virtuoso') for folder in environ.get('PATH', '').split(os.pathsep)]
    for program in programs:
        if os.path.isabs(program) and os.path.isfile(program):
            head, mark, _ = os.path.realpath(program).partition('/tools')
            if mark:
                yield head


def candidates(environ):
    """(libtcl, libtk, tcl scripts, tk scripts) that exist."""
    folders = [(environ['FLUX_TK_LIB_DIR'], None)] if environ.get('FLUX_TK_LIB_DIR') else []
    for root in installation_roots(environ):
        folders += [(os.path.join(root, tools, 'lib', '64bit'), os.path.join(root, tools, 'TPtools', 'tcltk')) for tools in ('tools.lnx86', 'tools')]
    seen = set()
    for folder, scripts in folders:
        libraries = [os.path.join(folder, name) for name in ('libtcl8.6.so', 'libtk8.6.so')]
        homes = [(os.path.join(base, 'tcl8.6', 'library'), os.path.join(base, 'tk8.6', 'library')) for base in (scripts,) if base]
        homes += [(os.path.join(folder, 'tcl8.6'), os.path.join(folder, 'tk8.6'))]
        for tcl, tk in homes:
            entry = tuple(libraries) + (tcl, tk)
            if entry not in seen and all(map(os.path.isfile, libraries + [os.path.join(tcl, 'init.tcl'), os.path.join(tk, 'tk.tcl')])):
                seen.add(entry)
                yield entry


def smooth_environment(environ=None):
    environ = os.environ if environ is None else environ
    if environ.get('FLUX_SMOOTH_FONTS', 'yes').lower() in ('0', 'no', 'off', 'false') or environ.get('LD_PRELOAD'):
        return {}
    options = list(candidates(environ))
    if not options or font_system() != 'x11':
        return {}
    for libtcl, libtk, tcl, tk in options:
        extra = dict(LD_PRELOAD=libtcl + ':' + libtk, TCL_LIBRARY=tcl, TK_LIBRARY=tk)
        if font_system(extra) == 'xft':
            # what the UI process puts back once its Tk runs, so that no child process inherits the libraries
            return dict(extra, FLUX_TK_RESTORE=json.dumps({key: environ.get(key) for key in extra}))
    return {}


if __name__ == '__main__':
    for key, value in smooth_environment().items():
        sys.stdout.write(key + '=' + value + '\0')
