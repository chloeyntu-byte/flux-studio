"""Command wrapper hook: lets a caller put a prefix (a lock, a queue, a sandbox) in front of every external EDA
command Flux starts, without Flux knowing what the prefix does.  The parsing and substitution is the shared
``edautil.command_wrapper``; this module only adds Flux's resource names.

    VCO_COMMAND_WRAPPER='my-lock run eda:{resource} --'     # environment, or
    python3 flux_cli.py flow --profile P --command-wrapper 'my-lock run eda:{resource} --'

Format: a shell-style string or a JSON array.  The prefix argv is put **verbatim** in front of the command; nothing
(no ``--``) is added, a caller who needs a separator writes it.  ``{resource}`` is replaced by the resource name of the
command (table below), ``{library}`` by the OA library (empty here).  Without a wrapper the argv is returned unchanged.
The wrapper is the outermost layer (outside runuser), so it runs as the invoking user, and in the invoking environment:
the native values of the command (Cadence's LD_LIBRARY_PATH, PATH, PYTHONHOME, ...) travel in ``TFGEN_NATIVE_*``
variables and the child script restores them just before the command (:func:`wrap_environment`, ``RESTORE_SHELL``).

Resource names: every solver stage (EMX, a solver profile, a server submission of the same solve) -> ``emx``; every Virtuoso
batch (SKILL run, source probe) -> ``virtuoso``; nport check Spectre -> ``spectre``; the strmout stream stage ->
``strmout``.

Entry points that call :func:`wrap_argv`: ``emx_adapter._native_command`` (EMX, strmout, the other solver and submission stages, source stages and
the GUI's EMX runs), ``cadence.run_skill`` and ``nport_checks.spectre_q``.  Short probes (``emx --version`` /
``--license``, tool-path hints) are not wrapped.  A wrapper that is itself a lock holder for the whole run must not be
combined with a per-command wrapper on the same resource (that would wait on itself).
"""
import os
import shlex
import time

import em_solver
import runtime_config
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


# The prefix is the caller's program (often a script with its own interpreter): Cadence libraries in LD_LIBRARY_PATH
# would break it.  HELD + key carries the command's own value past it: 'x' + value, or '-' when it is unset there.
HELD = 'TFGEN_NATIVE_'
RESTORE_SHELL = (
    'for TFGEN_K in ' + ' '.join(sorted(runtime_config.ENVIRONMENT_KEYS)) + '; do TFGEN_H=' + HELD + '$TFGEN_K; '
    'case "${!TFGEN_H-}" in x*) export "$TFGEN_K=${!TFGEN_H#x}";; '
    # bash started without PATH uses a built-in one and does not export it
    '-) unset "$TFGEN_K"; [ "$TFGEN_K" != PATH ] || PATH=/usr/local/bin:/usr/bin:/bin;; esac; '
    'unset "$TFGEN_H"; done; unset TFGEN_K TFGEN_H; ')
CHILD_SHELL = MARK_SHELL + RESTORE_SHELL            # first words of the child script of every wrapped command


def wrap_environment(environment, resource, library=None):
    """The environment to start the wrapped command with: a copy of ``environment`` (the command's own) when no wrapper
    is set, else the caller's values for the prefix and the command's in HELD variables for RESTORE_SHELL."""
    result = {key: value for key, value in environment.items() if not key.startswith(HELD)}
    if not prefix(resource, library):
        return result
    caller = runtime_config.caller_environment()
    for key in runtime_config.ENVIRONMENT_KEYS:
        native, own = result.pop(key, None), caller.get(key)
        if own is not None:
            result[key] = own
        if native != own:
            result[HELD + key] = '-' if native is None else 'x' + native
    return result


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


WAITING = {}                   # resource -> (wrapper text, time.monotonic() of the start) while a prefix holds a command back
QUEUE_LIMIT = 24 * 3600.0       # seconds a prefix may hold a command back (a lock, a queue) before Flux gives up


class StartClock:
    """When the time limit of a started child begins: at once without a wrapper, else when the wrapped command itself
    starts (its STARTED line in the log behind ``fd``, a descriptor open for reading).  Waiting in the wrapper's queue
    is not execution time."""

    def __init__(self, resource, fd):
        self.launched = time.monotonic()
        self.words = prefix(resource) if resource is not None else []
        self.started = None if self.words else self.launched
        self._fd, self._offset, self._tail = fd, 0, b''

    def running_for(self):
        """Seconds the command itself has run; None while the wrapper still holds it back."""
        while self.started is None:
            chunk = os.pread(self._fd, 1 << 16, self._offset)
            if not chunk:
                return None
            self._offset += len(chunk)
            text = self._tail + chunk
            if STARTED.encode() in text:
                self.started = time.monotonic()
            self._tail = text[-len(STARTED):]
        return time.monotonic() - self.started

    def expired(self, timeout):
        """'timed_out' when the command ran longer than ``timeout``, 'wrapper_timed_out' when the wrapper held it
        back longer than QUEUE_LIMIT, else None."""
        ran = self.running_for()
        if ran is None:
            return 'wrapper_timed_out' if time.monotonic() - self.launched >= QUEUE_LIMIT else None
        return 'timed_out' if timeout is not None and ran >= timeout else None

    def waited(self):
        """Seconds spent in the wrapper before the command started."""
        return (self.started if self.started is not None else time.monotonic()) - self.launched

    def queue_error(self):
        return WrapperError('The command wrapper did not start the command within %g s. Wrapper: %s'
                            % (QUEUE_LIMIT, ' '.join(shlex.quote(w) for w in self.words)))


def holding(resource, clock):
    """Note in WAITING whether the wrapper still holds the command of ``clock`` back (a window shows it)."""
    if clock.started is None and clock.waited() >= 1.0:
        WAITING[resource] = (' '.join(clock.words), clock.launched)
    else:
        WAITING.pop(resource, None)


def error_code(exc, default):
    """ERROR_CODE when ``exc`` or one of its causes is a wrapper failure, else ``default``."""
    while exc is not None:
        if isinstance(exc, WrapperError):
            return ERROR_CODE
        exc = exc.__cause__
    return default
