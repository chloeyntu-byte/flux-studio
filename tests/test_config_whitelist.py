"""flux_config.sh: every variable docs/PORTABILITY.md tells users to set there reaches the launched process."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SELECT = ROOT / 'scripts' / 'select_python.sh'


def documented_variables():
    text = (ROOT / 'docs' / 'PORTABILITY.md').read_text(encoding='utf-8')
    section = text[text.index('## Only if discovery needs help'):text.index('## Destination validation')]
    return sorted(set(re.findall(r'`(TFGEN_[A-Z_]+)`', section)))


@unittest.skipUnless((ROOT / 'docs' / 'PORTABILITY.md').is_file(), 'this edition has no docs/PORTABILITY.md')
class ConfigWhitelistTests(unittest.TestCase):
    def load(self, config_text, names):
        with tempfile.TemporaryDirectory(prefix='flux_config_') as tmp:
            project = Path(tmp) / 'project'
            project.mkdir()
            (project / 'flux_config.sh').write_text(config_text)
            script = 'source "$1"; shift; tfgen_load_config "$1" || exit 9; shift; ' \
                     'for name in "$@"; do printf "%s=%s\\n" "$name" "${!name-<unset>}"; done'
            env = {k: v for k, v in os.environ.items() if not k.startswith('TFGEN_')}
            result = subprocess.run(['bash', '-c', script, 'load', str(SELECT), str(project)] + names, cwd=tmp,
                                    env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            return dict(line.split('=', 1) for line in result.stdout.splitlines()), project

    def test_job_root_from_flux_config_is_exported(self):
        values, unused = self.load('export TFGEN_JOB_ROOT=/var/tmp/flux-jobs\n', ['TFGEN_JOB_ROOT'])
        self.assertEqual(values['TFGEN_JOB_ROOT'], '/var/tmp/flux-jobs')

    def test_every_documented_variable_is_whitelisted(self):
        names = documented_variables()
        self.assertIn('TFGEN_JOB_ROOT', names)
        text = SELECT.read_text()
        keys = re.search(r'tfgen_config_keys=\(([^)]*)\)', text).group(1).split()
        self.assertEqual([name for name in names if name not in keys], [])


if __name__ == '__main__':
    unittest.main()
