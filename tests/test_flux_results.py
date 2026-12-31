import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys
import flux_results as results


class ResultServiceTests(unittest.TestCase):
    def setup_row(self,root,frequency=(1e9,20e9)):
        snp=root/'response.s4p';snp.write_text('fixture for transport contract')
        workspace=root/'workspace';workspace.mkdir();mapping=workspace/'alternate.lib';mapping.write_text('')
        lib=workspace/'DesignLib';lib.mkdir()
        identity=dict(library='DesignLib',cell='SelectedCandidate',technology='AttachedTech',workspace=str(workspace),cds_lib=str(mapping),library_path=str(lib))
        signals=['P1','S1','P2','S2'];terminals=[]
        for winding in ('P','S'):
            for endpoint,suffix in [('positive','1'),('negative','2')]:terminals.append(dict(name=winding+suffix,winding=winding,endpoint=endpoint,kind='signal'))
        network=dict(ports=dict(signals=signals,terminals=terminals,grounds=[]),frequencies_hz=list(frequency),snp_sha256=hashlib.sha256(snp.read_bytes()).hexdigest())
        row=dict(id='candidate',status='completed',snp_path=str(snp),source=identity,design=dict(model='transformer_implicit',parameters={},library='DesignLib',cell='SelectedCandidate'),network=network,metrics=[dict(frequency_hz=f,Lp=.3,Qp=20) for f in frequency])
        source=dict(identity=dict(identity,cell='OtherCell'),runtime=dict(workspace=str(workspace),cds_lib=str(mapping),environment={},user='root'))
        return row,source

    def test_request_maps_actual_interleaved_signal_order(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);row,source=self.setup_row(root)
            with patch('result_data.hydrate_row',side_effect=copy.deepcopy):
                selected,request=results._request(row,source,root/'out')
            self.assertEqual(request['port_order'],[1,3,2,4])
            self.assertEqual(request['cell'],'SelectedCandidate')
            self.assertTrue(request['overwrite'])
            self.assertEqual(request['l_pct'],5);self.assertEqual(request['q_pct'],20)
            self.assertEqual(request['fmin_ghz'],1);self.assertEqual(request['fmax_ghz'],20)
            self.assertEqual(row['source']['cell'],'SelectedCandidate')

    def test_single_point_refuses_fit_but_allows_external_view(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);row,source=self.setup_row(root,[20e9])
            with patch('result_data.hydrate_row',side_effect=copy.deepcopy):
                with self.assertRaisesRegex(ValueError,'at least two actual simulated frequencies'):results._request(row,source,root/'out')
                selected,request=results._request(row,source,root/'out',require_fit=False)
                self.assertEqual(request['source_path'],row['snp_path'])

    def test_durable_network_requires_no_old_job_or_layout(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);row,source=self.setup_row(root);row['job_dir']='/missing/removed/transient'
            with patch('result_data.hydrate_row',side_effect=copy.deepcopy):
                selected,request=results._request(row,source,root/'out')
            self.assertEqual(request['source_sha256'],row['network']['snp_sha256'])
            self.assertFalse((Path(row['source']['library_path'])/'SelectedCandidate').exists())

    def test_missing_or_corrupt_source_never_uses_cached_metrics(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);row,source=self.setup_row(root)
            with patch('result_data.hydrate_row',return_value=dict(row,data_error='hash changed',metrics=[])):
                with self.assertRaisesRegex(ValueError,'hash changed'):results._selected(row,source)

    def test_sibling_discovery_supports_spaces_and_explicit_override(self):
        with tempfile.TemporaryDirectory(prefix='Flux API space ') as d:
            root=Path(d);flux=root/'flux tool';flux.mkdir();snp=root/'snpfit_studio_20261101';(snp/'snpfit').mkdir(parents=True)
            (snp/'launch').touch();(snp/'snpfit/integration_api.py').touch()
            with patch.object(results,'ROOT',flux),patch.dict(os.environ,{},clear=True),patch('edition_data.get',return_value=None):self.assertEqual(results.discover_snpfit(),snp)
            other=root/'custom fit';(other/'snpfit').mkdir(parents=True);(other/'launch').touch();(other/'snpfit/integration_api.py').touch()
            with patch.object(results,'ROOT',flux),patch.dict(os.environ,{'TFGEN_SNPFIT_ROOT':str(other)}):self.assertEqual(results.discover_snpfit(),other)

    def test_dc_point_is_not_part_of_the_fitted_band(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);row,source=self.setup_row(root,(0.,1e9,20e9))
            with patch('result_data.hydrate_row',side_effect=copy.deepcopy):
                selected,request=results._request(row,source,root/'out')
                self.assertEqual((request['fmin_ghz'],request['fmax_ghz']),(1,20))
                row['metrics']=[dict(frequency_hz=f,Lp=.3,Qp=20) for f in (0.,20e9)]
                with self.assertRaisesRegex(ValueError,'above 0 Hz'):results._request(row,source,root/'out')

    def test_transformer_with_tap_opens_without_a_model_and_is_not_fitted(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);row,source=self.setup_row(root);ports=row['network']['ports']
            ports['signals'].append('CTAP');ports['terminals'].append(dict(name='CTAP',winding='P',endpoint=None,kind='tap'))
            with patch('result_data.hydrate_row',side_effect=copy.deepcopy):
                with self.assertRaisesRegex(ValueError,'no schematic can be fitted'):results._request(row,source,root/'out')
                selected,request=results._request(row,source,root/'out',require_fit=False)
            self.assertNotIn('model_id',request);self.assertNotIn('port_order',request)
            self.assertEqual(request['source_path'],row['snp_path']);self.assertEqual((request['fmin_ghz'],request['fmax_ghz']),(1,20))

    def test_native_environment_asks_for_64_bit_cadence_unless_the_session_said_otherwise(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);row,source=self.setup_row(root);identity=row['source']
            with patch.dict(os.environ,{},clear=True):
                self.assertEqual(results._runtime(source,identity)['environment']['CDS_AUTO_64BIT'],'ALL')
                self.assertNotIn('CDS_AUTO_64BIT',source['runtime']['environment'])        # the campaign's record is not edited
                source['runtime']['environment']['CDS_AUTO_64BIT']='NONE'
                self.assertEqual(results._runtime(source,identity)['environment']['CDS_AUTO_64BIT'],'NONE')

    def test_rejected_fit_is_explained_in_words(self):
        text=results._rejection(dict(status='TARGETS_NOT_MET',metrics=dict(l_error_pct=8.756,l_limit_pct=5.,q_error_pct=20.28,q_limit_pct=20.)))
        self.assertIn('L error 8.8 % (limit 5 %)',text);self.assertIn('Q error 20.3 % (limit 20 %)',text)
        self.assertIn('No schematic was written',text);self.assertNotIn('{',text)
        self.assertIn('NATIVE_NOT_ACCEPTED',results._rejection(dict(status='NATIVE_NOT_ACCEPTED')))

    def test_bundled_launcher_runs_under_the_interpreter_of_flux(self):
        with patch.object(results,'discover_snpfit',return_value=(results.ROOT/'snpfit_launcher').resolve()):
            self.assertEqual(results._snpfit_command()[:2],[sys.executable,'-B'])
        with patch.object(results,'discover_snpfit',return_value=Path('/elsewhere/studio')):
            self.assertEqual(results._snpfit_command(),['/elsewhere/studio/launch'])

    def test_studio_that_exits_at_once_is_reported_with_its_reason(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);row,source=self.setup_row(root);studio=root/'studio';studio.mkdir()
            (studio/'launch').write_text('#!/bin/sh\necho "no usable Python" >&2\nexit 2\n');(studio/'launch').chmod(0o700)
            with patch('result_data.hydrate_row',side_effect=copy.deepcopy),patch.object(results,'discover_snpfit',return_value=studio):
                with self.assertRaisesRegex(RuntimeError,'no usable Python'):results.open_snpfit(row,source,str(root/'out'))
                with self.assertRaisesRegex(RuntimeError,'exit 2.*no usable Python'):results.fit_schematic(row,source,str(root/'out'))

    def test_private_request_does_not_overwrite_and_has_private_mode(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'request.json';results._private_json(p,{'data':1})
            self.assertEqual(p.stat().st_mode&0o777,0o600)
            with self.assertRaises(FileExistsError):results._private_json(p,{'data':2})
            self.assertEqual(json.loads(p.read_text()),{'data':1})
