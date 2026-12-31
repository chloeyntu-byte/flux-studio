"""Fitting metadata in campaign.json / index rows / results/manifest.json (FLUX_REQUESTS R1-R7, R9).

All native work (preview, OA generation, stream export, EMX) is mocked.
"""
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import backend
import emx_campaign
import result_data

RULES = {'fab_a': 'faba', 'fab_b': 'fabb'}          # invented name patterns in the form of edition_data.json


def diff_inductor_source(center_tap=True, extra_fields=()):
    definition = next(item for item in backend.models() if item['id'] == 'differential_inductor')
    design = backend.normalize_design(dict(model='differential_inductor', library='LIB', cell='base',
                                           parameters=dict(center_tap=center_tap),
                                           layers=dict(body='M3', crossing='M2', tap='M1')))
    fields = []
    for field in copy.deepcopy(definition['parameter_schema']) + list(extra_fields):
        kind = field.get('type') or ('int' if field.get('integer') else 'enum' if field.get('options') else
                                     'bool' if isinstance(design['parameters'].get(field['name']), bool) else 'float')
        field['type'] = {'boolean': 'bool'}.get(kind, kind)
        field['current'] = copy.deepcopy(design['parameters'].get(field['name'], field.get('default')))
        fields.append(field)
    fields.append(dict(name='layers.body', label='Body metal', part='layers', type='enum', options=['M1', 'M2', 'M3'], current='M3'))
    # Old snapshots may lack switches; candidates must still write them explicitly.
    design['parameters'].pop('pgs_enabled'); design['parameters'].pop('ring_enabled')
    tech = dict(layers=[dict(name='M3', order=3), dict(name='M1', order=1), dict(name='M2', order=2)],
                library_path='/private/lib')
    return dict(schema='flux.emx.source.v1', design=design, fields=fields, definition=dict(emx_metrics=['L', 'Q']),
                identity=dict(library='LIB', technology='faba180', workspace='/private/ws', cds_lib='/private/cds.lib',
                              library_path='/private/lib'),
                library=dict(name='LIB', available=True, layers=tech['layers'], _tech=tech),
                runtime=dict(user='nobody', environment={'SECRET': 'x'}))


PORTS = dict(signals=['L1', 'L2', 'CTAP'], grounds=['GND_PGS', 'GND_RING'], protocol='fixed_ground_pins',
             definitions=[dict(solver_name='P000', pin='L1', label='L1', driven=True),
                          dict(solver_name='P001', pin='L2', label='L2', driven=True),
                          dict(solver_name='P002', pin='CTAP', label='CTAP', driven=True),
                          dict(solver_name='P003', pin='GND_PGS', label='GND_PGS', driven=False),
                          dict(solver_name='P004', pin='GND_RING', label='GND_RING', driven=False)],
             included=['P000', 'P001', 'P002'])


def run_mocked(tmp, source, axes, cleanup=None, reject=(), timeout=(), snp_text='! fake\n'):
    config = dict(mode='sweep', axes=axes, emx={'frequencies_hz': [1e9, 2e9], 'process_file': ''},
                  output_dir=tmp, concurrency=1)
    if cleanup is not None:
        config['cleanup_intermediates'] = cleanup
    campaign = emx_campaign.Campaign(source, config)
    proc = Path(tmp) / 'tech.proc'
    proc.write_text('proc')

    def open_output():
        campaign.output_dir = tmp
        (Path(tmp) / 'results').mkdir()
        campaign._campaign_meta = campaign._campaign_metadata()
        campaign._write_campaign()

    def preview(design, context):
        if design['parameters'].get('width') in reject:
            return {'ok': False, 'errors': [{'part': 'body', 'code': 'metal_spacing', 'message': 'too close', 'fields': ['width']}]}
        return {'ok': True, 'geometry': {'metrics': {'body_extent': 40.0 + design['parameters'].get('width', 0)}}}

    def prepare(generated, overrides=None, run_dir=None, source_context=None):
        return {'source': dict(library='LIB', cell=generated['cell'], view='layout', technology='faba180',
                               workspace='W', cds_lib='D', library_path='P'),
                'inputs': {'process_file': {'path': str(proc), 'sha256': 'abc'}}, 'ports': copy.deepcopy(PORTS),
                'effective_settings': {}, 'stream_argv': [], 'emx_argv': [], 'frequencies_hz': [1e9, 2e9],
                'outputs': {'touchstone': str(Path(run_dir) / 'response.s3p')}, 'run_dir': str(run_dir),
                'width': generated['width'], 'stages': []}

    def export(job, *args):
        Path(job['run_dir']).mkdir()
        Path(job['outputs']['touchstone']).write_text(snp_text)
        (Path(job['run_dir']) / 'emx.log').write_text('log')

    def run_job(job, *args):
        if job['width'] in timeout:
            raise RuntimeError('EMX solver timed out after 300 s.')
        job['network_summary'] = {'samples': []}

    with patch.object(campaign, '_open_output', open_output), \
         patch('emx_campaign.backend.preview_in_context', side_effect=preview), \
         patch('emx_campaign.backend.generate_in_context',
               side_effect=lambda design, ctx: {'ok': True, 'cell': design['cell'], 'width': design['parameters'].get('width')}), \
         patch('emx_campaign.backend.prepare_emx_job', side_effect=prepare), \
         patch('emx_campaign.emx_adapter.export_layout', side_effect=export), \
         patch('emx_campaign.emx_adapter.run_job', side_effect=run_job), \
         patch('emx_campaign.cell_lifecycle.prepare', return_value={'handle': 1}), \
         patch('emx_campaign.cell_lifecycle.delete', return_value='deleted'):
        rows = campaign.run()
    return campaign, rows


class CampaignMetadataTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / 'camp'
        self.dir.mkdir()
        axes = [dict(name='width', sampling='step', minimum=5, maximum=8, step=1)]
        patcher = patch.object(emx_campaign.edition_data, 'get', return_value=dict(RULES))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.campaign, self.rows = run_mocked(str(self.dir), diff_inductor_source(), axes, reject=(7,), timeout=(8,))
        self.meta = json.loads((self.dir / 'campaign.json').read_text())
        self.index = json.loads((self.dir / 'index.json').read_text())

    def test_campaign_json_new_keys_and_old_keys_kept(self):
        meta = self.meta
        self.assertEqual(meta['schema'], 'flux.emx.campaign.v1')
        self.assertEqual(meta['config']['axes'][0]['name'], 'width')
        self.assertIn('effective_settings', meta)
        self.assertEqual(meta['units'], {'length': 'um'})
        schema = {f['name']: f for f in meta['parameter_schema']}
        self.assertEqual(schema['width']['unit'], 'um')
        self.assertEqual(schema['width']['part'], 'body')
        self.assertIn('min', schema['width']); self.assertIn('max', schema['width'])
        self.assertEqual(schema['center_tap']['type'], 'boolean')
        self.assertEqual(schema['pgs_shape']['options'], ['octagon', 'square', 'circle'])
        self.assertEqual(schema['layers.body']['part'], 'layers')
        self.assertNotIn('current', schema['width'])
        process = meta['process']
        self.assertEqual((process['technology'], process['library'], process['id']), ('faba180', 'LIB', 'fab_a'))
        self.assertEqual(process['layer_stack'], ['M1', 'M2', 'M3'])
        self.assertEqual(process['emx_proc'], str(self.dir / 'tech.proc'))
        self.assertEqual(process['proc_sha256'], 'abc')
        self.assertEqual(meta['space']['size'], 4)
        self.assertEqual(meta['space']['axes'], [dict(name='width', values=[5.0, 6.0, 7.0, 8.0], dimension=0, count=4)])
        text = (self.dir / 'campaign.json').read_text()
        self.assertNotIn('SECRET', text)
        self.assertNotIn('nobody', text)

    def test_rows_have_full_parameters_options_ports_and_failures(self):
        by_width = {row['design']['parameters']['width']: row for row in self.index}
        ok = by_width[5.0]
        self.assertEqual(ok['status'], 'completed')
        names = {f['name'] for f in self.campaign.source['fields'] if not f['name'].startswith('layers.')}
        self.assertTrue(names <= set(ok['design']['parameters']))
        self.assertIs(ok['design']['parameters']['pgs_enabled'], True)
        self.assertIs(ok['design']['parameters']['ring_enabled'], True)
        self.assertIs(ok['design']['parameters']['center_tap'], True)
        self.assertEqual(ok['options'], dict(pgs=True, ring=True, center_tap=True, pgs_connect_ring=False))
        self.assertEqual(ok['network']['ports'], PORTS)
        self.assertEqual(ok['network']['snp_port_order'], ['L1', 'L2', 'CTAP'])
        self.assertEqual(ok['network']['snp_port_roles'], ['P', 'N', 'CT'])
        self.assertEqual((ok['technology'], ok['library']), ('faba180', 'LIB'))
        self.assertIsNone(ok['failure'])
        self.assertEqual(by_width[7.0]['status'], 'rejected')
        self.assertEqual(by_width[7.0]['failure'], dict(stage='preview', code='metal_spacing'))
        self.assertEqual(by_width[8.0]['status'], 'failed')
        self.assertEqual(by_width[8.0]['failure'], dict(stage='solver', code='timeout'))
        candidate = json.loads((self.dir / (ok['id'] + '-candidate.json')).read_text())
        self.assertEqual(candidate.pop('schema'), 'flux.emx.candidate.v1')
        self.assertEqual(candidate, ok)
        self.assertEqual(candidate['options'], ok['options'])
        self.assertEqual(candidate['network']['snp_port_order'], ['L1', 'L2', 'CTAP'])
        self.assertIn('options', (self.dir / 'index.csv').read_text().splitlines()[0])

    def test_campaign_names_the_flux_that_ran_it(self):
        import flux_version
        meta = json.loads((self.dir / 'campaign.json').read_text())
        self.assertEqual(sorted(meta['producer']), ['commit', 'dirty', 'tool', 'version'])
        self.assertEqual(meta['producer'], flux_version.producer())
        # a folder updated under a running process does not rename what that process runs
        with patch.object(flux_version, 'identity', return_value=dict(commit='f' * 40, dirty=False, source='git')):
            self.assertEqual(flux_version.producer(), meta['producer'])
            with patch.object(flux_version, '_PRODUCER', None):
                self.assertEqual(flux_version.producer(), dict(tool='flux', version='f' * 40, commit='f' * 40, dirty=False))

    def test_rows_record_the_coil_body_extent(self):
        by_width = {row['design']['parameters']['width']: row for row in self.index}
        self.assertEqual(by_width[5.0]['geometry'], {'metrics': {'body_extent': 45.0, 'pgs_extent': 55.0, 'ring_extent': 75.0}})
        self.assertNotIn('geometry', by_width[7.0])          # rejected at preview: no geometry
        self.assertIn('geometry', (self.dir / 'index.csv').read_text().splitlines()[0])

    def test_manifest_lists_each_success_with_all_parameters(self):
        manifest = json.loads((self.dir / 'results' / 'manifest.json').read_text())
        self.assertEqual(manifest['schema'], 'flux.emx.manifest.v1')
        self.assertEqual(manifest['units'], {'length': 'um'})
        records = manifest['records']
        self.assertEqual(len(records), 2)
        completed = [row for row in self.index if row['status'] == 'completed']
        for record, row in zip(records, completed):
            self.assertTrue((self.dir / 'results' / record['file']).is_file())
            self.assertEqual(record['id'], row['id'])
            self.assertEqual((record['model'], record['structure']), ('differential_inductor', 'layout'))
            sizes = row['geometry']['metrics']                  # blank ones as the numbers drawn
            drawn = dict(row['design']['parameters'], pgs_extent=sizes['pgs_extent'], ring_extent=sizes['ring_extent'])
            for name, value in drawn.items():
                self.assertEqual(record[name], value)
            self.assertEqual(record['ports'], ['L1', 'L2', 'CTAP'])
            self.assertEqual((record['technology'], record['library']), ('faba180', 'LIB'))
        self.assertFalse(list((self.dir / 'results').glob('manifest.json.tmp-*')))

    def test_job_dirs_kept_by_default(self):
        for row in self.rows:
            if row.get('job_dir'):
                self.assertTrue(Path(row['job_dir']).is_dir())

    def test_cleanup_intermediates_removes_only_successful_job_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            axes = [dict(name='width', sampling='step', minimum=5, maximum=6, step=1)]
            _, rows = run_mocked(tmp, diff_inductor_source(), axes, cleanup=True, timeout=(6,))
            ok, bad = rows
            self.assertEqual(ok['intermediates'], 'removed')
            self.assertFalse(Path(ok['job_dir']).exists())
            self.assertTrue(Path(ok['snp_path']).is_file())
            self.assertTrue(Path(bad['job_dir']).is_dir())
            self.assertEqual(len(json.loads((Path(tmp) / 'results' / 'manifest.json').read_text())['records']), 1)


class OptionTests(unittest.TestCase):
    def test_any_boolean_center_tap_parameter_is_an_option(self):
        fields = [dict(name='primary_center_tap', type='boolean', default=False),
                  dict(name='secondary_center_tap', type='bool', default=False),
                  dict(name='pgs_enabled', type='boolean'), dict(name='ring_enabled', type='boolean'),
                  dict(name='width', type='float', current=3)]
        design = emx_campaign.complete_parameters(dict(parameters=dict(secondary_center_tap=True, ring_enabled=False)), fields)
        self.assertEqual(design['parameters'], dict(primary_center_tap=False, secondary_center_tap=True, pgs_enabled=True,
                                                    ring_enabled=False, width=3, center_tap=False))
        options = emx_campaign.design_options(design['parameters'], fields)
        self.assertEqual(options, dict(pgs=True, ring=False, center_tap=False, pgs_connect_ring=False,
                                       primary_center_tap=False, secondary_center_tap=True))

    def test_port_order_roles_and_fallbacks(self):
        self.assertEqual(emx_campaign.snp_port_order(PORTS), ['L1', 'L2', 'CTAP'])
        self.assertEqual(emx_campaign.snp_port_order({'signals': ['P1', 'P2', 'S1', 'S2']}), ['P1', 'P2', 'S1', 'S2'])
        local = dict(definitions=[dict(solver_name='P000', label='L1:GND_RING', driven=True)], included=['P000'])
        self.assertEqual(emx_campaign.snp_port_order(local), ['L1:GND_RING'])
        self.assertEqual([emx_campaign.port_role(x) for x in ('L1:GND_RING', 'L2', 'CTAP', 'P1', 'PCT', 'SCT')],
                         ['P', 'N', 'CT', 'P1', 'PCT', 'SCT'])

    def test_process_guess_is_only_given_when_unambiguous(self):
        with patch.object(emx_campaign.edition_data, 'get', return_value=dict(RULES)):
            for technology, expected in (('faba180', 'fab_a'), ('FAB-A_180', 'fab_a'), ('fabb65', 'fab_b'),
                                         ('faba_fabb', None), ('other28', None), ('', None), (None, None)):
                self.assertEqual(emx_campaign.guess_process(technology), expected, technology)
        with patch.object(emx_campaign.edition_data, 'get', return_value=None):
            with patch.dict(os.environ, {'FLUX_FMP_PROCESS': 'named'}):
                self.assertEqual(emx_campaign.guess_process('faba180'), 'named')
            with patch.dict(os.environ, {}, clear=True):
                self.assertIsNone(emx_campaign.guess_process('faba180'))

    def test_failure_classification(self):
        self.assertEqual(emx_campaign.classify_failure('generate', 'x', [{'code': 'via_array_fit'}]),
                         dict(stage='generate', code='via_array_fit'))
        self.assertEqual(emx_campaign.classify_failure('export', 'Cadence batch timed out.'), dict(stage='export', code='timeout'))
        self.assertEqual(emx_campaign.classify_failure('solver', 'boom'), dict(stage='solver', code='solver_failed'))


class LegacyCampaignTests(unittest.TestCase):
    def test_old_campaign_without_new_keys_still_loads(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / 'results').mkdir()
            (directory / 'campaign.json').write_text(json.dumps(dict(
                schema='flux.emx.campaign.v1', run_id='old', identity=dict(library='L', technology='faba65'),
                design=dict(model='differential_inductor', parameters=dict(width=5)),
                config=dict(mode='sweep', axes=[dict(name='width', sampling='linear', minimum=5, maximum=6, count=2)]),
                effective_settings={})))
            (directory / 'index.json').write_text(json.dumps([
                dict(id='c00001_aaaaaaaaaa', status='completed', values=dict(width=5),
                     design=dict(model='differential_inductor', parameters=dict(width=5)),
                     snp_path=str(directory / 'results' / 'a.s2p'))]))
            snapshot = result_data.load_campaign(directory)
            self.assertEqual(len(snapshot['rows']), 1)
            self.assertNotIn('options', snapshot['rows'][0])
            manifest = emx_campaign._manifest(snapshot['rows'], dict(technology='faba65'))
            self.assertEqual(manifest['records'][0]['ports'], [])
            self.assertEqual(manifest['records'][0]['options']['pgs'], True)


if __name__ == '__main__':
    unittest.main()
