"""Command wrapper hook: lets a caller put a prefix (a lock, a queue, a sandbox) in front of every external EDA
command Flux starts, without Flux knowing what the prefix does.  The parsing and substitution is the shared
``edautil.command_wrapper``; this module only adds Flux's resource names.

    VCO_COMMAND_WRAPPER='my-lock run eda:{resource} --'     # environment, or
    python3 flux_cli.py flow --profile P --command-wrapper 'my-lock run eda:{resource} --'

Format: a shell-style string or a JSON array.  The prefix argv is put **verbatim** in front of the command; nothing
(no ``--``) is added, a caller who needs a separator writes it.  ``{resource}`` is replaced by the resource name of the
command (table below), ``{library}`` by the OA library (empty here).  Without a wrapper the argv is returned unchanged.
The wrapper is the outermost layer (outside runuser), so it runs as the invoking user.

Resource names: every solver stage (EMX, a solver profile, a server submission of the same solve) -> ``emx``; every Virtuoso
batch (SKILL run, source probe) -> ``virtuoso``; nport check Spectre -> ``spectre``; the strmout stream stage ->
``strmout``.

Entry points that call :func:`wrap_argv`: ``emx_adapter._native_command`` (EMX, strmout, the other solver and submission stages, source stages and
the GUI's EMX runs), ``cadence.run_skill`` and ``nport_checks.spectre_q``.  Short probes (``emx --version`` /
``--license``, tool-path hints) are not wrapped.  A wrapper that is itself a lock holder for the whole run must not be
combined with a per-command wrapper on the same resource (that would wait on itself).
"""
import shlex

import em_solver
from _vendor.vco_shared.edautil import command_wrapper as _cw

ENV = _cw.ENV
RESOURCES = {'emx': 'EMX solve (emx; the other solver and submission stages use it too)',
             'virtuoso': 'Virtuoso batch (SKILL / OCEAN run)',
             'spectre': 'Spectre run of the nport checks',
             'strmout': 'strmout stream-out stage'}
STAGE_RESOURCE = {'stream': 'strmout', 'source': 'virtuoso'}


def resource_of(stage):
    """Resource name of an emx_adapter stage (``source-retryN`` is a Virtuoso run); None for stages not wrapped."""
    if stage.startswith('source'):
        return 'virtuoso'
    if stage in em_solver.stages():
        return 'emx'
    return STAGE_RESOURCE.get(stage)


def configure(value):
    """Set the wrapper of this process: a string / JSON text, an argv list, '' (none, ignore the environment) or None
    (use the environment).  Returns the previous setting."""
    previous = _cw._configured
    _cw.configure(value)
    return previous


def current():
    """The explicit setting (what :func:`configure` returned / was given), None when the environment decides."""
    return _cw._configured


def prefix(resource='', library=None):
    """The prefix argv with placeholders filled (``[]`` when none); a malformed wrapper raises ValueError."""
    return _cw.prefix(resource, library)


def active():
    return bool(prefix())


def wrap_argv(argv, resource, library=None):
    """``argv`` (list) behind the wrapper; unchanged (a new list) when none is set."""
    return _cw.wrap([str(a) for a in argv], resource, library)


# A failing wrapper (lock service refuses, queue rejects) must not be reported as a failing tool.  The child shell
# scripts print STARTED when MARK_ENV is set, so a non-zero exit without that line never reached the command.
MARK_ENV = 'TFGEN_WRAPPER_MARK'
STARTED = 'FLUX_WRAPPED_COMMAND_STARTED'
MARK_SHELL = '[ -z "${TFGEN_WRAPPER_MARK-}" ] || echo ' + STARTED + '; '
ERROR_CODE = 'command_wrapper_failed'


class WrapperError(RuntimeError):
    pass


def mark_environment(environment, resource):
    """Ask the child script of a wrapped command for the STARTED line."""
    environment.pop(MARK_ENV, None)
    if resource is not None and prefix(resource):
        environment[MARK_ENV] = '1'


def failure(words, returncode, output):
    lines = [line.strip() for line in (output or '').splitlines() if line.strip()]
    return WrapperError('The command wrapper failed, the wrapped command did not start (exit %s). Wrapper: %s ; its last '
                        'output line: %s' % (returncode, ' '.join(shlex.quote(w) for w in words),
                                             lines[-1][:600] if lines else '(none)'))


def check_started(resource, returncode, output):
    """Raise WrapperError when a wrapped command ended non-zero before its child script ran."""
    words = prefix(resource) if resource is not None else []
    if words and returncode and STARTED not in (output or ''):
        raise failure(words, returncode, output)


def error_code(exc, default):
    """ERROR_CODE when ``exc`` or one of its causes is a wrapper failure, else ``default``."""
    while exc is not None:
        if isinstance(exc, WrapperError):
            return ERROR_CODE
        exc = exc.__cause__
    return default
