#!/usr/bin/env python3
"""Run every test module of a folder in a process of its own.

    python3 scripts/run_tests.py [FOLDER ...] [-j N]

Without a folder: tests and tests_snpfit.  Each module gets a fresh interpreter, so windows and threads of one
module cannot reach the next.  Exit status 1 when a module fails, stops early or does not end in time.
"""
import argparse
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIMIT_S = 900


def run(job):
    folder, module = job
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONPATH=os.pathsep.join(['.', folder]))
    started = time.time()
    try:
        done = subprocess.run([sys.executable, '-B', '-m', 'unittest', module], cwd=str(ROOT), env=env, timeout=LIMIT_S,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, errors='replace')
        code, output = done.returncode, done.stdout
    except subprocess.TimeoutExpired as error:
        code, output = 'no end after %d s' % LIMIT_S, str(error.stdout or '')
    found = re.search(r'^Ran (\d+) test', output, re.M)
    skipped = re.search(r'skipped=(\d+)', output)
    if code == 5 and found and 'NO TESTS RAN' in output:      # Python 3.12: a module whose tests are all skipped
        code = 0
    return dict(name='%s/%s' % (folder, module), ok=code == 0 and bool(found), code=code, output=output,
                tests=int(found.group(1)) if found else 0, skipped=int(skipped.group(1)) if skipped else 0,
                seconds=time.time() - started)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('folders', nargs='*', metavar='FOLDER')
    parser.add_argument('-j', '--jobs', type=int, default=1, help='modules at the same time (default: 1)')
    args = parser.parse_args(argv)
    jobs = [(folder, path.stem) for folder in args.folders or ['tests', 'tests_snpfit']
            for path in sorted((ROOT / folder).glob('test_*.py'))]
    if not jobs:
        parser.error('no test modules found')
    failed, tests, skipped = [], 0, 0
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        for result in pool.map(run, jobs):
            print('%-4s %6.1f s  %s (%d tests)' % ('ok' if result['ok'] else 'FAIL', result['seconds'], result['name'], result['tests']),
                  flush=True)
            tests, skipped = tests + result['tests'], skipped + result['skipped']
            if not result['ok']:
                failed.append(result['name'])
                print('exit: %s\n%s' % (result['code'], result['output'][-8000:]), flush=True)
    print('%d modules, %d tests, %d skipped, %d failed' % (len(jobs), tests, skipped, len(failed)))
    for name in failed:
        print('failed: ' + name)
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
