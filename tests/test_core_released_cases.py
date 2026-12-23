"""Cases of released tests whose mainline module of the same name covers the full edition."""
import os
import unittest
from unittest.mock import patch

from core_only import setUpModule  # noqa: F401
import emx_campaign


class ReleasedCampaignTests(unittest.TestCase):
    def test_variant_structure_and_selected_axes_are_retained(self):
        source = {'fields':[{'name':'structure','part':'body'}, {'name':'inner_diameter','part':'body'}]}
        row = {'id':'c00002_abc123', 'values':{'inner_diameter':120}, 'design':{'model':'example_tapped_inductor',
                    'structure':'wide', 'parameters':{'inner_diameter':120, 'width':8}}}
        name = emx_campaign._snp_name(source, row, 4)
        self.assertIn('example_tapped_inductor_wide_inner_diameter120', name)
        self.assertNotIn('width8', name)
        self.assertTrue(name.endswith('_c00002_abc123.s4p'))

    def test_process_key_comes_from_the_environment_only(self):
        # this edition has no built-in process guess: FLUX_FMP_PROCESS names the key, else there is none
        with patch.dict(os.environ, {'FLUX_FMP_PROCESS': ''}):
            for technology in ('generic_a', 'reference', '', None):
                self.assertIsNone(emx_campaign.guess_process(technology), technology)
        with patch.dict(os.environ, {'FLUX_FMP_PROCESS': 'proc_x'}):
            self.assertEqual(emx_campaign.guess_process('generic_a'), 'proc_x')


if __name__ == '__main__':
    unittest.main()
