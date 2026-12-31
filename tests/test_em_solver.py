"""External EM solver and server submission beside EMX: command templates, ports, result location, run.sh, fake-tool
end to end, page switching, site file, and the core without the optional profiles.

Everything native is a fake shell script; no real solver, scheduler or EMX is started.  The EMX command lines below
were recorded from the code before a second solver was added and must stay byte-identical.
"""
import copy
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import em_solver
import emx_adapter as emx
from solver_profiles import external
import test_emx_adapter as base

GOLDEN_DEFAULT = [
    "<ROOT>/software prefix/emx",
    "<ROOT>/private job/layout.gds",
    "Fixture",
    "<ROOT>/software prefix/stack.proc",
    "--cadence-pins=1",
    "--port=P000=L1",
    "--port=P001=L2",
    "--port=P002=TAP",
    "--port=P003=GND_PGS",
    "--port=P004=GND_RING",
    "--include=P000",
    "--include=P001",
    "--include=P002",
    "--parallel=2",
    "-e",
    "0.5",
    "-t",
    "0.5",
    "-v",
    "0.5",
    "--3d=-*",
    "--no-flexnet-queue",
    "--format=touchstone",
    "--s-file=<ROOT>/private job/response.s3p",
    "1000000000",
    "2000000000"
]

GOLDEN_CUSTOM = [
    "<ROOT>/software prefix/emx",
    "<ROOT>/private job/layout.gds",
    "Fixture",
    "<ROOT>/software prefix/stack.proc",
    "--cadence-pins=1",
    "--port=P000=L1",
    "--port=P001=L2",
    "--port=P002=TAP",
    "--port=P003=GND_PGS",
    "--port=P004=GND_RING",
    "--include=P000",
    "--include=P001",
    "--include=P002",
    "--parallel=4",
    "-e",
    "0.25",
    "-t",
    "0.3",
    "-v",
    "0.7",
    "--3d=M9",
    "--max-memory=2048M",
    "--verbose=1",
    "--internal=*,2",
    "--mode=+P000-P001",
    "--edge-width=m9,0.25",
    "--no-flexnet-queue",
    "--format=touchstone",
    "--s-file=<ROOT>/private job/response.s3p",
    "1000000000",
    "2500000000"
]

GOLDEN_STREAM = [
    "<ROOT>/software prefix/strmout",
    "-library",
    "Design",
    "-topCell",
    "Fixture",
    "-view",
    "layout",
    "-strmFile",
    "<ROOT>/private job/layout.gds",
    "-layerMap",
    "<ROOT>/software prefix/stack.layermap",
    "-case",
    "preserve",
    "-labelCase",
    "preserve",
    "-convertPin",
    "geometry",
    "-convertPcellPin",
    "geometry",
    "-pinAttNum",
    "1",
    "-logFile",
    "<ROOT>/private job/logs/stream.log",
    "-summaryFile",
    "<ROOT>/private job/logs/stream-summary.txt"
]

ROOT = Path(__file__).resolve().parents[1]
TECH = '/srv/solver/tech/process_typical.cfg'      # placeholder path; Flux ships no technology file
LABELS = ['1_1', '1_2', '1_3', '2_1', '2_2', '2_3', 'AGND', 'N1', 'N2', 'P1', 'P2']
ANSI = r"sed -r 's/\x1B[[0-9;]*m//g'"
# A template in the style of a typical command-line EM tool (fictitious option names).
TEMPLATE = ('{exe} --batch --gds={gds} --top={top} --tech={tech} {ports} {include} --sweep={sweep},{fstart}:{fstep}:{fstop} '
            '--edge={edge} --thickness={thickness} --via={via} {equal_current} --parallel={parallel} --out={name} {corners} '
            '{temperatures} --key={key} {options} |' + ANSI)
FORMATS = dict(port_format='-p {name}={label}', include_format='-i {name}', corner_format='--corner={corner}',
               temperature_format='--temperature={temperature}', equal_current_flag='--uniform')
SUBMIT = '{exe} --account {account} --queue {queue} --resources cpu={cpu},mem={mem} --wait {script}'


def own(**extra):
    out = dict(FORMATS, command=TEMPLATE, tech_file=TECH, key='k123')
    out.update(extra)
    return out


class Fx(unittest.TestCase):
    """The adapter fixture of test_emx_adapter without its tests."""
    setUp = base.EMXAdapterTests.setUp
    tearDown = base.EMXAdapterTests.tearDown
    config = base.EMXAdapterTests.config
    job = base.EMXAdapterTests.job


class OfferedChoices(unittest.TestCase):
    """The page lists what the site has; the generic solver appears when it is configured or in use."""

    def test_generic_entries_yield_to_specific_ones(self):
        tool = mock.Mock(environment={})
        external, server = em_solver.profiles()['external'], em_solver.submissions()['server']
        both = {'tool': tool, 'external': external}
        with mock.patch.object(em_solver, 'profiles', return_value=both), mock.patch.object(em_solver, 'submissions', return_value={'grid': tool, 'server': server}), \
                mock.patch.object(em_solver, 'site_values', return_value={}):
            self.assertEqual(em_solver.offered_solvers(environment={}), ('emx', 'tool'))
            self.assertEqual(em_solver.offered_run_modes(environment={}), ('local', 'grid'))
            self.assertEqual(em_solver.offered_solvers('external', environment={}), ('emx', 'tool', 'external'))
            self.assertEqual(em_solver.offered_solvers(environment={'FLUX_EXTERNAL_SOLVER_COMMAND': 'x {gds}'}), ('emx', 'tool', 'external'))
        with mock.patch.object(em_solver, 'profiles', return_value={'external': external}), mock.patch.object(em_solver, 'submissions', return_value={'server': server}):
            self.assertEqual(em_solver.offered_solvers(environment={}), ('emx',))
            self.assertEqual(em_solver.offered_solvers(environment={'FLUX_EXTERNAL_SOLVER_COMMAND': 'x {gds}'}), ('emx', 'external'))
            self.assertEqual(em_solver.offered_run_modes(environment={}), ('local', 'server'))


class EMXUnchanged(Fx):
    """EMX command lines are byte-identical to the recorded ones (the inherited adapter tests are not re-run here)."""

    def _sub(self, argv):
        return [a.replace('<ROOT>', str(self.root)) for a in argv]

    def test_default_and_custom_emx_commands_and_stream_command(self):
        job = self.job(frequencies_hz=[2e9, 1e9])
        self.assertEqual(job['emx_argv'], self._sub(GOLDEN_DEFAULT))
        self.assertEqual(job['stream_argv'], self._sub(GOLDEN_STREAM))
        job = self.job(frequencies_hz=[1e9, 2.5e9], parallel=4, edge_um=.25, thickness_um=.3, via_merge_um=.7, memory_mb=2048,
                       options_text='--3d=M9 --verbose=1', mode_pairs=[['L1', 'L2']], edge_width={'m9': .25}, internal_region_um=2.0)
        self.assertEqual(job['emx_argv'], self._sub(GOLDEN_CUSTOM))

    def test_emx_record_gets_solver_and_command_line_only(self):
        job = self.job()
        self.assertEqual(job['solver'], 'emx')
        self.assertEqual(job['execution'], {'mode': 'local'})
        self.assertEqual(job['command_line'], em_solver.shell_line(job['emx_argv']))
        self.assertNotIn('solver_argv', job)

    def test_equal_current_checkbox_maps_to_uniform_sources_for_emx(self):
        self.assertNotIn('--uniform-sources', self.job()['emx_argv'])
        self.assertEqual(self.job(equal_current=True)['emx_argv'].count('--uniform-sources'), 1)


def user_settings(**extra):
    template = own(**extra.pop('external', {}))
    return external.resolve_external(dict(solver='external', equal_current=True, external=template, **extra))


def user_ports():
    return [('P%03d' % i, l) for i, l in enumerate(LABELS)], ['P%03d' % i for i in range(11)]


class ExternalCommand(unittest.TestCase):
    def test_template_is_filled_item_by_item(self):
        ports, included = user_ports()
        line = external.build_external_command(user_settings(), '/opt/tool/bin/solver', 'CELL_A.gds', 'CELL_A', 'CELL_A', ports, included)
        expected = ("/opt/tool/bin/solver --batch --gds=CELL_A.gds --top=CELL_A --tech=%s " % TECH +
                    ' '.join('-p P%03d=%s' % (i, l) for i, l in enumerate(LABELS)) + ' ' +
                    ' '.join('-i P%03d' % i for i in range(11)) +
                    " --sweep=linear,1:1:100 --edge=1 --thickness=1 --via=1 --uniform --parallel=20 --out=CELL_A "
                    "--corner=typical --temperature=25.0 --key=k123 |" + ANSI)
        self.assertEqual(line, expected)
        self.assertEqual(em_solver.command_argv(line)[:3], ['/opt/tool/bin/solver', '--batch', '--gds=CELL_A.gds'])

    def test_values_are_shell_quoted(self):
        s = user_settings(external=dict(tech_file="/srv/a b/it's.cfg"))
        line = external.build_external_command(s, 'solver', 'g.gds', 'C', 'C', [('P000', 'a b')], ['P000'])
        words = em_solver.command_argv(line)
        self.assertIn("--tech=/srv/a b/it's.cfg", words)
        self.assertIn('P000=a b', words)

    def test_equal_current_off_by_default_blank_key_and_frequency_list(self):
        s = external.resolve_external(dict(external=own(key='', freq_format='{ghz}', command='{exe} {freqs} --key={key} {equal_current}',
                                                         start_ghz=1, step_ghz=.5, stop_ghz=2)))
        self.assertEqual(external.build_external_command(s, 'x', 'g.gds', 'C', 'C', [('P000', 'a')], ['P000']), 'x 1 1.5 2 --key=')

    def test_editable_values_and_options(self):
        s = external.resolve_external(dict(solver='external', edge_um=2, thickness_um='0.5', via_merge_um=3, parallel=8, temperature_c='36.6',
                                            external=own(start_ghz=2, step_ghz='0.5', stop_ghz=10, options='--mode=2 --extraFlag value', corners='fast')))
        words = em_solver.command_argv(external.build_external_command(s, 'solver', 'g.gds', 'C', 'C', [('P000', 'a')], ['P000']))
        for token in ('--sweep=linear,2:0.5:10', '--via=3', '--parallel=8', '--corner=fast', '--temperature=36.6', '--key=k123',
                      '--mode=2', '--extraFlag', 'value', '--edge=2', '--thickness=0.5'):
            self.assertIn(token, words)
        self.assertNotIn('--uniform', words)

    def test_unknown_placeholders_and_bad_templates_are_rejected(self):
        for bad in (dict(command=''), dict(command='{exe} {nonsense}'), dict(command='{exe} {gds!r}'), dict(command='{exe} "open'),
                    dict(port_format='{name}={pin}'), dict(result_pattern='{name}.snp'), dict(result_pattern='sub/{name}.s{nports}p'),
                    dict(options='"open')):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                external.resolve_external(dict(external=own(**bad)))

    def test_missing_tech_file_only_matters_when_used_and_bad_numbers_are_rejected(self):
        with mock.patch.object(em_solver, 'SITE_FILE', ROOT / 'no such site file'), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('FLUX_EXTERNAL_SOLVER_TECH', None)
            with self.assertRaisesRegex(ValueError, 'technology file|Tech / config file'):
                external.resolve_external(dict(external=own(tech_file=None)))
            self.assertEqual(external.resolve_external(dict(external=own(tech_file=None, command='{exe} {gds}')))['tech_file'], '')
        for bad in (dict(edge_um=0), dict(parallel=1.5), dict(temperature_c='hot')):
            with self.assertRaises(ValueError):
                external.resolve_external(dict(bad, external=own()))

    def test_frequency_grid_in_hz(self):
        self.assertEqual(external.external_grid_hz(1, 1, 100)[:3], [1e9, 2e9, 3e9])
        self.assertEqual(len(external.external_grid_hz(1, 1, 100)), 100)
        self.assertEqual(external.external_grid_hz(1, .1, 1.3), [1e9, 1.1e9, 1.2e9, 1.3e9])

    def test_label_is_configurable(self):
        self.assertEqual(external.external_label(None, {}), 'External solver')
        self.assertEqual(external.external_label(None, {'FLUX_EXTERNAL_SOLVER_LABEL': 'My solver'}), 'My solver')
        self.assertEqual(em_solver.solver_label('external', dict(external=dict(label='Field tool'))), 'Field tool')
        self.assertEqual(em_solver.solver_label('emx'), 'EMX')


class ExternalPorts(Fx):
    def test_ports_follow_the_emx_contract_numbering_and_labels(self):
        contract = emx.port_contract(base.geometry())
        ports, included = em_solver.solver_ports(contract)
        self.assertEqual(ports, [(r['solver_name'], r['label']) for r in contract['definitions']])
        self.assertEqual([n for n, _ in ports], ['P000', 'P001', 'P002', 'P003', 'P004'])
        self.assertEqual([l for _, l in ports], ['L1', 'L2', 'TAP', 'GND_PGS', 'GND_RING'])
        self.assertEqual(included, ['P000', 'P001', 'P002', 'P003', 'P004'])           # every port is in the output
        ports, included = em_solver.solver_ports(contract, include_grounds=False)
        self.assertEqual(included, ['P000', 'P001', 'P002'])                          # the EMX --include rule

    def external_job(self, **updates):
        tool = self.root / 'fake-solver'
        tool.write_text('#!/bin/sh\nexit 0\n')
        tool.chmod(0o755)
        emx_config = dict(solver='external', external_executable=str(tool), external=own(), frequencies_hz=[1e9, 2e9])
        emx_config.update(updates)
        return emx.prepare_job(self.source, base.geometry(), self.config(**emx_config), self.root / 'external job')

    def test_prepared_external_job_record(self):
        job = self.external_job()
        self.assertEqual(job['solver'], 'external')
        self.assertNotIn('emx_argv', job)
        self.assertEqual(job['solver_argv'][0], str(self.root / 'fake-solver'))
        for token in ('--gds=layout.gds', '--top=Fixture', '--out=Fixture', '-p'):
            self.assertIn(token, job['solver_argv'])
        self.assertEqual(job['ports']['included'], ['P000', 'P001', 'P002', 'P003', 'P004'])
        self.assertEqual(emx_snp_order(job), ['L1', 'L2', 'TAP', 'GND_PGS', 'GND_RING'])
        self.assertTrue(job['command_line'].endswith('|' + ANSI))
        self.assertTrue(job['outputs']['touchstone'].endswith('Fixture.s5p'))
        self.assertEqual(job['execution'], {'mode': 'local'})
        self.assertNotIn('process_file', job['inputs'])
        self.assertNotIn('emx_executable', job['inputs'])
        self.assertEqual(job['external']['label'], 'External solver')

    def test_without_executable_fails_locally_but_a_server_run_may_name_it(self):
        with self.assertRaisesRegex(ValueError, 'executable is unavailable'):
            emx.prepare_job(self.source, base.geometry(), self.config(solver='external', external=own(), frequencies_hz=[1e9]), self.root / 'a')
        run = dict(mode='server', command='sub --account {account} --queue {queue} --cpu {cpu} --mem {mem} --wait {script}',
                   account='acct', queue='q', cpu=4, mem=1000)
        job = emx.prepare_job(self.source, base.geometry(), self.config(solver='external', external=own(), frequencies_hz=[1e9],
                                                                        external_executable='solver-on-server', run=run), self.root / 'b')
        self.assertEqual(job['solver_argv'][0], 'solver-on-server')
        self.assertTrue(any('server environment must provide it' in w for w in job['warnings']))
        self.assertEqual(job['execution']['submit_argv'], ['sub', '--account', 'acct', '--queue', 'q', '--cpu', '4', '--mem', '1000', '--wait', './run.sh'])
        job = emx.prepare_job(self.source, base.geometry(), self.config(solver='external', external=own(command='/opt/x/solve {gds} {ports}'),
                                                                        frequencies_hz=[1e9]), self.root / 'c')
        self.assertEqual(job['solver_argv'][:2], ['/opt/x/solve', 'layout.gds'])

    def test_parallel_larger_than_cpu_gives_a_hint(self):
        run = dict(mode='server', command=SUBMIT.replace('{exe}', 'sub'), account='acct', queue='q', cpu=10, mem=1000)
        job = self.external_job(run=run)
        self.assertTrue(any('parallel (20) is larger than the server cpu request (10)' in w for w in job['warnings']))
        job = self.external_job(parallel=4, run=run)
        self.assertFalse(any('larger than the server cpu' in w for w in job['warnings']))

    def test_external_job_refuses_emx_only_frequency_batches_and_companions(self):
        job = self.external_job()
        with self.assertRaisesRegex(ValueError, 'EMX only'):
            emx.run_frequency_segments(job, self.runtime, 2)
        with self.assertRaisesRegex(ValueError, 'EMX only'):
            emx.prepare_companion(job, ['L1'], self.root / 'c')


def emx_snp_order(job):
    import emx_campaign
    return emx_campaign.snp_port_order(job['ports'])


class SubmitCommand(unittest.TestCase):
    RUN = dict(mode='server', command=SUBMIT.replace('{exe}', 'sub'), account='prj.x', queue='big', cpu=10, mem=150000)

    def test_argv_line_and_defaults(self):
        run = em_solver.resolve_run(dict(run=self.RUN), {})
        self.assertEqual(em_solver.submit_argv(run), ['sub', '--account', 'prj.x', '--queue', 'big', '--resources', 'cpu=10,mem=150000', '--wait', './run.sh'])
        self.assertEqual(em_solver.submit_line(run), 'sub --account prj.x --queue big --resources cpu=10,mem=150000 --wait ./run.sh 2>&1 |tee run.log &')
        self.assertEqual(em_solver.submit_argv(run, '/abs/sub')[0], '/abs/sub')
        self.assertEqual(em_solver.resolve_run({}), {'mode': 'local'})

    def test_environment_supplies_the_template_and_values(self):
        env = dict(FLUX_SUBMIT_COMMAND='q -A {account} -n {cpu} {script}', FLUX_SUBMIT_ACCOUNT='a.b', FLUX_SUBMIT_QUEUE='fast',
                   FLUX_SUBMIT_CPU='3', FLUX_SUBMIT_MEM='99')
        self.assertEqual(em_solver.resolve_run(dict(run=dict(mode='server')), env),
                         dict(mode='server', command='q -A {account} -n {cpu} {script}', account='a.b', queue='fast', cpu=3, mem=99))
        self.assertEqual(em_solver.user_default('external_tech_file', {'FLUX_EXTERNAL_SOLVER_TECH': '/x.cfg'}), '/x.cfg')

    def test_unused_fields_may_be_blank(self):
        run = em_solver.resolve_run(dict(run=dict(mode='server', command='q {script}')), {})
        self.assertEqual((run['account'], run['cpu']), ('', None))
        self.assertEqual(em_solver.submit_argv(run), ['q', './run.sh'])

    def test_invalid_fields(self):
        for run in (dict(account='a b'), dict(cpu=0), dict(mem='x'), dict(mode='batch'), dict(command=''), dict(command='q {account}'),
                    dict(command='q {script} {host}'), dict(command='q "open {script}')):
            with self.subTest(run=run), self.assertRaises(ValueError):
                em_solver.resolve_run(dict(run=dict(dict(self.RUN), **run)), {})

    def test_run_script_is_the_command_line_only(self):
        self.assertEqual(em_solver.run_script_text('solver --x |sed y'), '#!/bin/bash\nset -o pipefail\nsolver --x |sed y\n')

    def test_find_tool_explicit_environment_path(self):
        with tempfile.TemporaryDirectory() as d:
            tool = Path(d) / 'sub'
            tool.write_text('#!/bin/sh\n')
            tool.chmod(0o755)
            self.assertEqual(em_solver.find_tool('sub', None, None, d), str(tool))
            self.assertEqual(em_solver.find_tool('sub', str(tool), None, ''), str(tool))
            self.assertEqual(em_solver.find_tool('sub', None, str(tool), ''), str(tool))
            self.assertIsNone(em_solver.find_tool('sub', None, None, '/nonexistent'))
            self.assertIsNone(em_solver.find_tool('', None, None, d))
            with self.assertRaisesRegex(ValueError, 'unavailable'):
                em_solver.find_tool('sub', d + '/missing', None, d)


class Locate(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)

    def touch(self, name):
        (self.dir / name).write_text('x')

    def test_single_combination(self):
        self.touch('CELL_typical_25.0_0.s11p')
        found = em_solver.locate_sparam(self.dir, 'CELL', 11)
        self.assertEqual(Path(found['path']).name, 'CELL_typical_25.0_0.s11p')
        self.assertEqual([(r['corner'], r['temperature_c'], r['n'], r['ports']) for r in found['results']], [('typical', 25.0, 0, 11)])

    def test_temperature_is_compared_as_a_number(self):
        for spelling in ('25', '25.0', '25.00'):
            with self.subTest(spelling=spelling):
                shutil.rmtree(str(self.dir))
                self.dir.mkdir()
                self.touch('CELL_typical_%s_0.s4p' % spelling)
                self.assertEqual(em_solver.locate_sparam(self.dir, 'CELL', 4, ['typical'], [25.0])['results'][0]['temperature_c'], 25.0)
                self.assertEqual(em_solver.locate_sparam(self.dir, 'CELL', 4, ['typical'], [25])['results'][0]['n'], 0)

    def test_several_corners_and_temperatures_n_ascending_and_primary_is_n0(self):
        names = ['CELL_fast_25_2.s3p', 'CELL_typical_85.00_1.s3p', 'CELL_typical_25.0_0.s3p', 'CELL_fast_85_3.s3p', 'CELL_slow_25_4.s3p',
                 'CELL_typical_25.0_0.s1p.bak', 'notes.txt']
        for n in names:
            self.touch(n)
        found = em_solver.locate_sparam(self.dir, 'CELL', 3, ['typical', 'fast'], [25.0, 85.0])
        self.assertEqual([(r['corner'], r['temperature_c'], r['n']) for r in found['results']],
                         [('typical', 25.0, 0), ('typical', 85.0, 1), ('fast', 25.0, 2), ('fast', 85.0, 3)])
        self.assertEqual(Path(found['path']).name, 'CELL_typical_25.0_0.s3p')
        self.assertEqual(len(found['others']), 3)

    def test_corner_names_with_case_and_name_prefix_does_not_confuse(self):
        self.touch('CELL2_typical_25.0_0.s2p')
        self.touch('CELL_Typical_25.0_0.s2p')
        found = em_solver.locate_sparam(self.dir, 'CELL', 2)
        self.assertEqual([Path(r['path']).name for r in found['results']], ['CELL_Typical_25.0_0.s2p'])

    def test_custom_patterns(self):
        self.touch('out-CELL-T85.s2p')
        self.touch('out-CELL-T25.s2p')
        found = em_solver.locate_sparam(self.dir, 'CELL', 2, ['typical'], [85.0], pattern='out-{name}-T{temperature}.s{nports}p')
        self.assertEqual([(Path(r['path']).name, r['corner'], r['temperature_c']) for r in found['results']], [('out-CELL-T85.s2p', None, 85.0)])
        self.touch('CELL.result.v2.s4p')
        found = em_solver.locate_sparam(self.dir, 'CELL', 4, pattern='{name}.*.s{nports}p')
        self.assertEqual((Path(found['path']).name, found['ports'], found['how']), ('CELL.result.v2.s4p', 4, 'pattern'))

    def test_fallback_names_and_report_of_what_is_there(self):
        self.touch('CELL.s2p')
        self.assertEqual(em_solver.locate_sparam(self.dir, 'CELL')['how'], 'exact')
        (self.dir / 'CELL.s2p').unlink()
        self.touch('CELL_extra.s2p')
        self.assertEqual(em_solver.locate_sparam(self.dir, 'CELL')['how'], 'prefix')
        (self.dir / 'CELL_extra.s2p').unlink()
        self.touch('other.s2p')
        (self.dir / 'logs').mkdir()
        (self.dir / 'logs' / 'solver.log').write_text('x')
        with self.assertRaises(FileNotFoundError) as caught:
            em_solver.locate_sparam(self.dir, 'CELL', 2, ['typical'], [25.0])
        message = str(caught.exception)
        self.assertIn('other.s2p', message)
        self.assertIn(os.path.join('logs', 'solver.log'), message)
        self.assertIn('CELL_<corner>_<temperature>_<n>', message)

    def test_temperature_not_requested_is_not_a_match(self):
        self.touch('CELL_typical_125.0_0.s2p')
        with self.assertRaises(FileNotFoundError):
            em_solver.locate_sparam(self.dir, 'CELL', 2, ['typical'], [25.0])


FAKE_SOLVER = r'''#!/bin/bash
# fake external solver: writes NAME_<corner>_<temperature>_<n>.sNp for every corner x temperature of its command line
printf '%s\n' "$@" > solver-args.txt
name=""; corners=(); temps=(); ports=0; sweep=""
while [ $# -gt 0 ]; do
  case "$1" in
    --out=*) name="${1#--out=}";;
    --corner=*) corners+=("${1#--corner=}");;
    --temperature=*) temps+=("${1#--temperature=}");;
    --sweep=*) sweep="${1#--sweep=*,}";;
    -i) ports=$((ports+1)); shift;;
    -p) shift;;
  esac
  shift
done
IFS=: read start step stop <<< "$sweep"
n=0
printf '\033[32mfake solver running\033[0m\n'
for c in "${corners[@]}"; do for t in "${temps[@]}"; do
  tag="$t"; [ -n "$FAKE_TEMP_SPELLING" ] && tag=$(printf '%.2f' "$t")
  out="${name}_${c}_${tag}_${n}.s${ports}p"
  awk -v p=$ports -v a=$start -v s=$step -v b=$stop -v n=$n 'BEGIN{print "! fake"; print "# GHz S RI R 50";
    for(f=a; f<=b+1e-9; f+=s){ line=sprintf("%g", f); for(i=0;i<p*p;i++){ line=line sprintf(" %g %g", 0.01*(i%p==int(i/p)?1:0)+0.001*n, 0) } print line } }' > "$out"
  n=$((n+1))
done; done
'''

FAKE_SUBMIT = r'''#!/bin/bash
# fake blocking submission: records its arguments, then runs the script like the server would, and returns its status
printf '%s\n' "$@" > submit-args.txt
script=""
while [ $# -gt 0 ]; do
  case "$1" in --wait) script="$2"; shift;; esac
  shift
done
echo "submit: job submitted"
bash "$script"
status=$?
echo "submit: job finished $status"
exit $status
'''


RUN_JOB = emx.run_job


class FakeFlow(Fx):
    """generate -> run.sh -> submission -> .sNp -> import, with fake tools."""

    def tool(self, name, text):
        path = self.root / name
        path.write_text(text)
        path.chmod(0o755)
        return str(path)

    def server(self, submit, **extra):
        return dict(dict(mode='server', command=SUBMIT.replace('{exe}', shlex.quote(submit)), account='a', queue='q', cpu=2, mem=10), **extra)

    def exported(self, **updates):
        config = dict(solver='external', external_executable=self.tool('solver', FAKE_SOLVER),
                      external=own(start_ghz=1, step_ghz=1, stop_ghz=3), frequencies_hz=[1e9, 2e9, 3e9])
        config.update(updates)
        job = emx.prepare_job(self.source, base.geometry(), self.config(**config), self.root / 'flow')
        directory = Path(job['run_dir'])
        directory.mkdir()
        layout = Path(job['outputs']['gds'])
        layout.write_bytes(b'exported layout')
        job.update(status='exported', gds_audit={'sha256': emx._hash(layout)})
        return job

    def run_it(self, job):
        with mock.patch.object(emx, '_native_command', side_effect=lambda argv, _runtime, **kw: (argv, dict(os.environ))):
            return emx.run_job(job, self.runtime)

    def test_local_external_run_writes_run_sh_and_imports_the_touchstone(self):
        job = self.run_it(self.exported())
        directory = Path(job['run_dir'])
        script = directory / 'run.sh'
        self.assertEqual(stat.S_IMODE(script.stat().st_mode), 0o755)
        self.assertEqual(script.read_text(), '#!/bin/bash\nset -o pipefail\n' + job['command_line'] + '\n')
        self.assertEqual(job['status'], 'completed')
        self.assertEqual([s['stage'] for s in job['stages']], ['external'])
        self.assertEqual(Path(job['outputs']['touchstone']).name, 'Fixture_typical_25.0_0.s5p')
        self.assertEqual(job['frequencies_hz'], [1e9, 2e9, 3e9])
        self.assertEqual(len(job['network_summary']['samples']), 3)
        self.assertEqual(len(job['external_results']), 1)
        args = (directory / 'solver-args.txt').read_text().split('\n')
        self.assertIn('--gds=layout.gds', args)
        self.assertNotIn('\x1b', (directory / 'logs' / 'solver.log').read_text())      # the sed filter removed the colour codes

    def campaign_row(self, job):
        """The campaign's own result handling of one candidate, and what the page reads back from it."""
        import emx_campaign
        import result_data
        import threading
        from types import SimpleNamespace
        out = self.root / 'campaign'
        (out / 'results').mkdir(parents=True)
        run = SimpleNamespace(cancel_event=threading.Event(), output_dir=str(out), config={}, source=dict(fields=[], runtime=self.runtime),
                              runlog=mock.Mock(), _event=lambda *a, **k: None)
        row = dict(id='c00001', design=dict(model='coil'), values={}, warnings=[], log_path=None)
        with mock.patch.object(emx, 'run_job', side_effect=lambda job, *_a: self.run_it_real(job)):
            row = emx_campaign.Campaign._solve(run, row, job, 0.0)
        self.assertEqual((row['status'], row.get('error')), ('completed', None))
        return row, result_data.hydrate_row(row)

    def run_it_real(self, job):
        with mock.patch.object(emx, 'run_job', RUN_JOB):
            return self.run_it(job)

    def test_ground_ports_in_the_result_reach_the_page(self):
        job = self.exported()
        self.assertEqual((len(job['ports']['signals']), len(job['ports']['included'])), (3, 5))
        row, shown = self.campaign_row(job)
        self.assertTrue(row['snp_path'].endswith('_c00001.s5p'), row['snp_path'])     # the port count of the file, not of the signals
        self.assertNotIn('data_error', shown)
        self.assertTrue(shown['metrics'])
        self.assertEqual(row['network']['snp_port_order'], ['L1', 'L2', 'TAP', 'GND_PGS', 'GND_RING'])
        # a campaign of a version that named the copy after the signals: the solver's own file is shown
        old = Path(row['snp_path']).with_suffix('.s3p')
        os.rename(row['snp_path'], str(old))
        import result_data
        shown = result_data.hydrate_row(dict(row, snp_path=str(old), job_dir=job['run_dir']))
        self.assertNotIn('data_error', shown)
        self.assertEqual(shown['snp_path'], job['outputs']['touchstone'])

    def test_signals_only_results_keep_their_name(self):
        row, shown = self.campaign_row(self.exported(external=own(start_ghz=1, step_ghz=1, stop_ghz=3, include_grounds=False)))
        self.assertTrue(row['snp_path'].endswith('.s3p'))
        self.assertNotIn('data_error', shown)

    def test_ground_ports_are_shorted_for_the_metrics(self):
        import numpy as np
        y = np.random.RandomState(1).rand(4, 4) * (.01 + .02j) + np.eye(4) * (.05 - .03j)
        s_of = lambda m: np.linalg.solve(np.eye(len(m)) + 50 * m, np.eye(len(m)) - 50 * m)
        network = dict(port_count=4, reference_ohms=50.0, rows=[dict(frequency_hz=1e9, s=s_of(y).tolist())])
        reduced = emx._ground_extra_ports(network, 2)
        np.testing.assert_allclose(np.array(reduced['rows'][0]['s']), s_of(y[:2, :2]), atol=1e-12)       # V = 0 at the grounds
        self.assertIs(emx._ground_extra_ports(network, 4), network)

    def test_server_mode_runs_the_submission_in_the_job_directory_and_logs_to_run_log(self):
        submit = self.tool('submit', FAKE_SUBMIT)
        config = self.config(solver='external', external_executable=self.tool('solver', FAKE_SOLVER), external=own(stop_ghz=2),
                             frequencies_hz=[1e9, 2e9], run=self.server(submit, account='prj.t', queue='qq', cpu=6, mem=4000))
        self.assertEqual(config['submit_executable'], submit)
        job = emx.prepare_job(self.source, base.geometry(), config, self.root / 'server flow')
        directory = Path(job['run_dir'])
        directory.mkdir()
        layout = Path(job['outputs']['gds'])
        layout.write_bytes(b'exported layout')
        job.update(status='exported', gds_audit={'sha256': emx._hash(layout)})
        job = self.run_it(job)
        self.assertEqual(job['status'], 'completed')
        self.assertEqual([s['stage'] for s in job['stages']], ['submit'])
        self.assertEqual(job['stages'][0]['argv'], [submit, '--account', 'prj.t', '--queue', 'qq', '--resources', 'cpu=6,mem=4000', '--wait', './run.sh'])
        self.assertEqual(job['stages'][0]['cwd'], str(directory))
        self.assertEqual((directory / 'submit-args.txt').read_text().split('\n')[:-1], job['stages'][0]['argv'][1:])
        log = (directory / 'logs' / 'solver.log').read_text()
        self.assertIn('submit: job submitted', log)
        self.assertIn('submit: job finished 0', log)
        self.assertEqual(stat.S_IMODE((directory / 'run.sh').stat().st_mode), 0o755)
        self.assertEqual(job['execution']['submit_command'],
                         shlex.quote(submit) + ' --account prj.t --queue qq --resources cpu=6,mem=4000 --wait ./run.sh 2>&1 |tee logs/solver.log &')
        self.assertEqual(job['solver'], 'external')
        self.assertEqual(Path(job['outputs']['touchstone']).name, 'Fixture_typical_25.0_0.s5p')
        self.assertEqual(len(job['network_summary']['samples']), 2)

    def test_server_mode_for_emx_writes_the_emx_command_into_run_sh(self):
        submit = self.tool('submit', FAKE_SUBMIT)
        fake_emx = self.tool('emx-run', '#!/bin/bash\nout=""\nfor a in "$@"; do case "$a" in --s-file=*) out="${a#--s-file=}";; esac; done\n'
                             'python3 - "$out" <<EOF\nimport sys\nopen(sys.argv[1],"w").write("# Hz S RI R 50\\n1e9 "+" ".join(["0.1 0"]*9)+"\\n")\nEOF\n')
        job = self.job(run=self.server(submit), frequencies_hz=[1e9])
        job['emx_argv'][0] = fake_emx
        job['command_line'] = em_solver.shell_line(job['emx_argv'])
        directory = Path(job['run_dir'])
        directory.mkdir()
        layout = Path(job['outputs']['gds'])
        layout.write_bytes(b'exported layout')
        job.update(status='exported', gds_audit={'sha256': emx._hash(layout)})
        job['inputs']['emx_executable'] = dict(path=fake_emx, sha256=emx._hash(fake_emx))
        job = self.run_it(job)
        self.assertEqual(job['status'], 'completed')
        self.assertEqual([s['stage'] for s in job['stages']], ['submit'])
        text = (directory / 'run.sh').read_text()
        self.assertEqual(text, '#!/bin/bash\nset -o pipefail\n' + em_solver.shell_line(job['emx_argv']) + '\n')
        self.assertIn('--port=P000=L1', text)

    def test_several_corners_and_temperatures_all_imported_n0_is_primary(self):
        job = self.run_it(self.exported(temperature_c='25 85', external=own(corners='typical fast', stop_ghz=2), frequencies_hz=[1e9, 2e9]))
        names = [(r['corner'], r['temperature_c'], r['n']) for r in job['external_results']]
        self.assertEqual(names, [('typical', 25.0, 0), ('typical', 85.0, 1), ('fast', 25.0, 2), ('fast', 85.0, 3)])
        self.assertEqual(Path(job['outputs']['touchstone']).name, 'Fixture_typical_25.0_0.s5p')
        self.assertTrue(all(r['sha256'] for r in job['external_results']))
        args = (Path(job['run_dir']) / 'solver-args.txt').read_text().split('\n')
        self.assertEqual([a for a in args if a.startswith('--corner')], ['--corner=typical', '--corner=fast'])
        self.assertEqual([a for a in args if a.startswith('--temperature')], ['--temperature=25.0', '--temperature=85.0'])

    def test_temperature_spelled_differently_in_the_file_name(self):
        with mock.patch.dict(os.environ, {'FAKE_TEMP_SPELLING': '1'}):
            job = self.run_it(self.exported())
        self.assertEqual(Path(job['outputs']['touchstone']).name, 'Fixture_typical_25.00_0.s5p')
        self.assertEqual(job['status'], 'completed')

    def test_no_output_names_the_files_in_the_work_dir(self):
        job = self.exported(external_executable=self.tool('solver-none', '#!/bin/bash\ntouch unrelated.s5p readme.txt\n'))
        with self.assertRaisesRegex(FileNotFoundError, r'unrelated\.s5p.*readme\.txt|readme\.txt.*unrelated\.s5p'):
            self.run_it(job)
        self.assertEqual(job['status'], 'failed')

    def test_wrong_port_count_is_reported(self):
        job = self.exported(external_executable=self.tool('solver-bad', '#!/bin/bash\nprintf "# GHz S RI R 50\\n1 0 0\\n" > Fixture_typical_25.0_0.s1p\n'))
        with self.assertRaisesRegex(ValueError, '1 ports.*defines 5'):
            self.run_it(job)

    def test_solver_failure_is_not_hidden_by_a_piped_filter(self):
        job = self.exported(external_executable=self.tool('solver-fail', '#!/bin/bash\necho boom\nexit 7\n'))
        with self.assertRaisesRegex(RuntimeError, 'external failed; exit 7'):
            self.run_it(job)

    def test_external_and_submission_children_pass_the_run_identity_check(self):
        # one identity rule for every native child; neither stage may start when it refuses.
        submit = self.tool('submit', FAKE_SUBMIT)
        for label, make in (('external', lambda: self.exported()), ('submit', lambda: self.exported(run=self.server(submit)))):
            job = make()
            with self.subTest(stage=label), mock.patch.object(emx, 'native_identity_blocker', return_value='identity refused'), \
                    mock.patch.object(emx.subprocess, 'Popen', side_effect=AssertionError('must not start')):
                with self.assertRaises(emx.NativeIdentityError):
                    emx.run_job(job, self.runtime)
            self.assertFalse((Path(job['run_dir']) / 'solver-args.txt').exists())
            shutil.rmtree(job['run_dir'])

    def test_failing_submission_is_a_failed_job(self):
        submit = self.tool('submit-bad', '#!/bin/bash\necho no queue >&2\nexit 3\n')
        job = self.exported(run=self.server(submit))
        with self.assertRaisesRegex(RuntimeError, 'submit failed; exit 3'):
            self.run_it(job)
        self.assertIn('no queue', (Path(job['run_dir']) / 'logs' / 'solver.log').read_text())

    def test_server_run_can_be_cancelled_and_timed_out(self):
        submit = self.tool('submit-slow', '#!/bin/bash\nsleep 30\n')
        job = self.exported(run=self.server(submit), timeout_seconds=1)
        with self.assertRaisesRegex(RuntimeError, 'timed_out'):
            self.run_it(job)
        self.assertEqual(job['status'], 'timed_out')


class SiteValues(unittest.TestCase):
    def site(self, text):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / 'flux_site.json'
        path.write_text(text)
        patch = mock.patch.object(em_solver, 'SITE_FILE', path)
        patch.start()
        self.addCleanup(patch.stop)

    def test_environment_then_site_file_then_empty(self):
        with mock.patch.object(em_solver, 'SITE_FILE', ROOT / 'no such site file'):
            for name in em_solver.environment_names():
                self.assertEqual(em_solver.user_default(name, {}), '')
        self.site('{"submit_queue": "site", "submit_cpu": 4, "unknown": "x"}')
        self.assertEqual(em_solver.user_default('submit_queue', {}), 'site')
        self.assertEqual(em_solver.user_default('submit_cpu', {}), '4')
        self.assertEqual(em_solver.user_default('submit_queue', {'FLUX_SUBMIT_QUEUE': 'env'}), 'env')
        self.assertEqual(em_solver.user_default('external_key', {}), '')

    def test_a_broken_site_file_is_reported_and_ignored(self):
        self.site('{not json')
        with self.assertLogs('em_solver', 'WARNING'):
            self.assertEqual(em_solver.user_default('submit_queue', {}), '')

    @unittest.skipUnless((ROOT / 'flux_site.json').is_file(), 'no site file in this edition')
    def test_values_of_the_site_file_are_in_no_other_file(self):
        values = json.loads((ROOT / 'flux_site.json').read_text())
        markers = []
        for name, value in values.items():
            value = str(value)
            if name.endswith('_account'):
                markers += [value] + [part for part in value.split('.') if len(part) >= 6]
            elif name.endswith(('_techfile', '_tech_file')) and value.count('/') > 3:
                parts = value.split('/')
                markers += [value, '/'.join(parts[:3]), parts[3], parts[3][:6]]
            elif name.endswith('_key') and value:
                markers += ['--key=' + value, "key='%s'" % value, "_key=%s" % value]
        offenders = []
        for path in sorted(ROOT.rglob('*')):
            if path.suffix not in ('.py', '.md', '.sh', '.example', '.txt', '.json') or '.git' in path.parts or path.name == 'flux_site.json':
                continue
            try:
                content = path.read_text()
            except (UnicodeDecodeError, OSError):
                continue
            offenders += [(str(path.relative_to(ROOT)), index) for index, marker in enumerate(markers) if marker and marker in content]
        self.assertEqual(offenders, [])

    @unittest.skipUnless('FLUX_SUBMIT_COMMAND' in (ROOT / 'scripts' / 'select_python.sh').read_text(),
                         'the launcher does not list the external-solver keys of flux_config.sh yet')
    def test_flux_config_passes_templates_unchanged(self):
        import subprocess
        with tempfile.TemporaryDirectory(prefix='flux_config_') as tmp:
            project = Path(tmp) / 'project'
            project.mkdir()
            (project / 'flux_config.sh').write_text(
                "export FLUX_SUBMIT_COMMAND='sub -A {account} --wait {script}'\nexport FLUX_SUBMIT_ACCOUNT='prj.x'\n"
                "export FLUX_EXTERNAL_SOLVER_COMMAND='{exe} {gds} {ports}'\nexport FLUX_EXTERNAL_SOLVER_TECH='tech.cfg'\n")
            names = ['FLUX_SUBMIT_COMMAND', 'FLUX_SUBMIT_ACCOUNT', 'FLUX_EXTERNAL_SOLVER_COMMAND', 'FLUX_EXTERNAL_SOLVER_TECH']
            script = 'source "$1"; shift; tfgen_load_config "$1" || exit 9; shift; for n in "$@"; do printf "%s=%s\\n" "$n" "${!n-<unset>}"; done'
            env = {k: v for k, v in os.environ.items() if not k.startswith(('TFGEN_', 'FLUX_'))}
            result = subprocess.run(['bash', '-c', script, 'load', str(ROOT / 'scripts' / 'select_python.sh'), str(project)] + names, cwd=tmp,
                                    env=env, universal_newlines=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            values = dict(line.split('=', 1) for line in result.stdout.splitlines())
        self.assertEqual(values['FLUX_SUBMIT_COMMAND'], 'sub -A {account} --wait {script}')
        self.assertEqual(values['FLUX_SUBMIT_ACCOUNT'], 'prj.x')
        self.assertEqual(values['FLUX_EXTERNAL_SOLVER_COMMAND'], '{exe} {gds} {ports}')
        self.assertEqual(values['FLUX_EXTERNAL_SOLVER_TECH'], str(project / 'tech.cfg'))


class CoreAlone(unittest.TestCase):
    """The core works when the optional profile files and the site file are absent."""

    def test_without_the_optional_files(self):
        with tempfile.TemporaryDirectory() as folder:
            copy_root = Path(folder) / 'core'
            (copy_root / 'solver_profiles').mkdir(parents=True)
            for path in ROOT.glob('*.py'):
                shutil.copy(str(path), str(copy_root))
            for name in [n for n in ('_vendor', 'builtin_packs') if (ROOT / n).is_dir()]:
                shutil.copytree(str(ROOT / name), str(copy_root / name))
            for name in ('__init__.py', 'external.py'):
                shutil.copy(str(ROOT / 'solver_profiles' / name), str(copy_root / 'solver_profiles'))
            code = ('import em_solver, emx_adapter, emx_campaign, emx_page, run_log, command_hook\n'
                    'assert em_solver.solvers() == ("emx", "external"), em_solver.solvers()\n'
                    'assert em_solver.run_modes() == ("local", "server"), em_solver.run_modes()\n'
                    'assert emx_adapter.resolve_run_settings({})\n'
                    'assert command_hook.resource_of("submit") == "emx"\n'
                    'assert all(em_solver.user_default(n, {}) == "" for n in em_solver.environment_names())\n')
            if os.environ.get('DISPLAY'):
                code += ('import tkinter as tk\n'
                         'root = tk.Tk()\n'
                         'page = emx_page.EMXPage(root, lambda: {})\n'
                         'assert sorted(page.solver_buttons) == ["emx", "external"]\n'
                         'page._set_solver("external"); page.run_mode.set("server"); root.update()\n'
                         'root.destroy()\n')
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
            env.pop('PYTHONPATH', None)
            done = subprocess.run([sys.executable, '-B', '-c', code], cwd=str(copy_root), env=env, universal_newlines=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)


@unittest.skipUnless(os.environ.get('DISPLAY'), 'requires private Tk display')
class PageSwitching(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        from emx_page import EMXPage
        self.root = tk.Tk()
        self.root.geometry('1100x800')
        self.current = dict(design=dict(model='ind', library='work', cell='base'), pins=['L1', 'L2'],
                            fields=[dict(name='width', label='Width', type='float', current=2, min=1, max=10)])
        self.page = EMXPage(self.root, lambda: copy.deepcopy(self.current))
        self.page.pack(fill='both', expand=True)
        self.root.update()

    def tearDown(self):
        self.page.destroy()
        self.root.destroy()

    def fill_template(self):
        page = self.page
        page.v['ext_command'].set(TEMPLATE)
        for key, field in (('ext_port', 'port_format'), ('ext_include', 'include_format'), ('ext_corner', 'corner_format'),
                           ('ext_temperature', 'temperature_format'), ('ext_equal', 'equal_current_flag')):
            page.v[key].set(FORMATS[field])
        page.v['techfile'].set(TECH)

    def test_shared_fields_are_the_same_widgets_with_each_solvers_values(self):
        page = self.page
        self.assertEqual((page.v['edge'].get(), page.v['parallel'].get(), page.v['timeout'].get()), ('0.5', '2', '1800'))
        self.assertEqual(str(page.solver_buttons['external'].cget('textvariable')), str(page.v['ext_label']))
        self.assertEqual(page.v['ext_label'].get(), 'External solver')
        page.v['edge'].set('0.25')
        page._set_solver('external')
        self.root.update()
        self.assertEqual((page.v['edge'].get(), page.v['thickness'].get(), page.v['via'].get(), page.v['parallel'].get()), ('1', '1', '1', '20'))
        self.assertEqual((page.v['freq_mode'].get(), page.v['freq_start'].get(), page.v['freq_amount'].get(), page.v['freq_stop'].get()), ('linear', '1', '1', '100'))
        self.assertEqual(page.v['extra'].get(), '')
        self.assertEqual(page.v['techfile'].get(), em_solver.user_default('external_tech_file'))
        self.assertEqual(str(page.path_entries[1].cget('textvariable')), str(page.v['techfile']))
        self.assertIn('Tech / config file', page.path_labels[1].cget('text'))
        self.assertTrue(page.conditions.winfo_manager())
        self.assertTrue(page.external_box.winfo_manager())
        self.assertFalse(page.list_row.winfo_manager())
        self.assertEqual(str(page.memory_entry.cget('state')), 'disabled')
        page._set_solver('emx')
        self.root.update()
        self.assertEqual(page.v['edge'].get(), '0.25')
        self.assertEqual(page.v['extra'].get(), '--3d=-*')
        self.assertFalse(page.conditions.winfo_manager())
        self.assertFalse(page.external_box.winfo_manager())
        page.v['freq_mode'].set('list')
        self.assertTrue(page.list_row.winfo_manager())
        self.assertIn('Process file', page.path_labels[1].cget('text'))

    def test_the_solver_row_appears_with_a_choice(self):
        page = self.page
        with mock.patch.object(em_solver, 'offered_solvers', return_value=('emx',)):
            page._offer_choices()
            self.assertFalse(page.solver_row.winfo_manager())
        with mock.patch.object(em_solver, 'offered_solvers', return_value=('emx', 'external')):
            page._offer_choices()
            self.assertTrue(page.solver_row.winfo_manager())
            self.assertIs(page.settings_tabs.master.pack_slaves()[0], page.solver_row)

    def test_browse_for_the_tech_file_uses_a_file_dialog(self):
        self.page._set_solver('external')
        with mock.patch('emx_page.filedialog.askopenfilename', return_value='/picked/tech.cfg') as ask:
            self.page._browse_path(self.page._path_keys()[1])
        self.assertEqual(self.page.v['techfile'].get(), '/picked/tech.cfg')
        self.assertEqual(ask.call_args[1]['title'], 'Choose external solver technology file')
        with mock.patch('emx_page.filedialog.askopenfilename', return_value=''):
            self.page._browse_path('techfile')
        self.assertEqual(self.page.v['techfile'].get(), '/picked/tech.cfg')

    def test_external_config_and_run_mode_reach_the_campaign_config(self):
        import emx_campaign
        page = self.page
        page.refresh_source()
        page._set_solver('external')
        self.fill_template()
        page.v['temperature'].set('25 85')
        page.v['corner'].set('typical, fast')
        page.equal_current.set(True)
        page.run_mode.set('server')
        page.v['submit_command'].set(SUBMIT.replace('{exe}', 'sub'))
        for key, value in (('submit_account', 'acct'), ('submit_queue', 'q'), ('submit_cpu', '4'), ('submit_mem', '1000')):
            page.v[key].set(value)
        config = page.config(single=True)['emx']
        self.assertEqual(config['solver'], 'external')
        self.assertEqual(config['run'], dict(mode='server', command=SUBMIT.replace('{exe}', 'sub'), account='acct', queue='q', cpu='4', mem='1000'))
        self.assertEqual(config['frequencies_hz'][:2], [1e9, 2e9])
        self.assertEqual(len(config['frequencies_hz']), 100)
        self.assertTrue(config['equal_current'])
        self.assertEqual(config['external']['corners'], 'typical, fast')
        self.assertEqual(config['external']['command'], TEMPLATE)
        settings = external.resolve_external(config)
        self.assertEqual((settings['corners'], settings['temperatures_c']), (['typical', 'fast'], [25.0, 85.0]))
        self.root.update()
        self.assertIn('larger than the server cpu request 4', page.run_hint.get())
        self.assertTrue(page.run_preview.get().startswith('sub --account acct '))
        source = dict(fields=[dict(name='width', type='float', current=1, min=1, max=30)], design=dict(model='inductor'),
                      definition=dict(emx_metrics=['L', 'Q']), identity={}, runtime={})
        campaign = emx_campaign.Campaign(source, page.config(single=True))
        self.assertEqual((campaign.solver, campaign.run_mode), ('external', 'server'))

    def test_emx_config_has_no_new_keys_by_default_and_equal_current_only_when_checked(self):
        page = self.page
        page.refresh_source()
        self.assertEqual(set(page.config(single=True)['emx']), {'edge_um', 'thickness_um', 'via_merge_um', 'three_d', 'frequencies_hz',
                                                                'extra_options', 'options_text', 'emx_executable', 'process_file',
                                                                'parallel', 'memory_mb', 'timeout_seconds'})
        page.equal_current.set(True)
        page.run_mode.set('server')
        config = page.config(single=True)['emx']
        self.assertTrue(config['equal_current'])
        self.assertEqual(config['run']['mode'], 'server')

    def test_save_and_load_settings_keep_both_solvers(self):
        page = self.page
        page.refresh_source()
        page.v['edge'].set('0.3')
        page._set_solver('external')
        self.fill_template()
        page.v['edge'].set('2')
        page.run_mode.set('server')
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, 's.json')
            with mock.patch('emx_page.filedialog.asksaveasfilename', return_value=target):
                page.save_settings()
            page._set_solver('emx')
            page.run_mode.set('local')
            page.v['edge'].set('9')
            page.v['ext_command'].set('')
            with mock.patch('emx_page.filedialog.askopenfilename', return_value=target):
                page.load_settings()
        self.assertEqual(page._active_solver, 'external')
        self.assertEqual(page.v['edge'].get(), '2')
        self.assertEqual(page.v['ext_command'].get(), TEMPLATE)
        self.assertEqual(page.run_mode.get(), 'server')
        page._set_solver('emx')
        self.assertEqual(page.v['edge'].get(), '0.3')


if __name__ == '__main__':
    unittest.main()
