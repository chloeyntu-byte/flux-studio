"""A stopped Cadence batch leaves nothing of its session behind, also when only its leader ends at SIGTERM."""
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cadence


class StopGroup(unittest.TestCase):
    def test_child_that_ignores_term_is_ended(self):
        code = "trap '' TERM; echo $$; while :; do sleep .1; done"
        proc = subprocess.Popen(['/bin/bash', '-c', "/bin/bash -c \"$1\" & wait", 'leader', code],
                                stdout=subprocess.PIPE, start_new_session=True)
        child = int(proc.stdout.readline())
        cadence._stop_group(proc, grace=.5)
        proc.stdout.close()
        self.assertIsNotNone(proc.poll())
        for _ in range(40):                                   # an orphan is reaped by init
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                return
            time.sleep(.05)
        self.fail('process %d is still there' % child)


if __name__ == '__main__':
    unittest.main()
