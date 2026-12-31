"""What the Flux tests compare against, without depending on another repository.

* ``shared_hier()``: the vendored ``vcoif`` copy under ``_vendor`` (section hash, EM freshness comparison) in the call
  shape of the former design-tool ``layout.hier`` (``flux`` = callable iface -> em_dependency result).
* ``fixture(name)``: a data file copied under ``tests/fixtures/ds`` (see its PROVENANCE.md).
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES_DS = ROOT / 'tests' / 'fixtures' / 'ds'

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from _vendor.vco_shared import vcoif  # noqa: E402


def fixture(*parts):
    return FIXTURES_DS.joinpath(*parts)


def load_fixture(*parts):
    return json.loads(fixture(*parts).read_text())


class _SharedHier(object):
    """vcoif behind the former ``hier`` call shape."""
    section_hash = staticmethod(vcoif.section_hash)

    @staticmethod
    def em_stale_sections(iface, flux=None):
        """Names of what makes the EM result not current; a record with em_dep_hash is judged by 'em_dep' (contract 18)."""
        return vcoif.em_stale_sections(iface, flux)

    @staticmethod
    def em_status(iface, flux=None):
        return vcoif.em_status(iface, flux)


def shared_hier():
    return _SharedHier
