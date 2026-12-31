"""Create a reviewed, clean portable payload from the current project."""
import argparse
import hashlib
import json
import re
import shutil
import stat
import subprocess
from pathlib import Path

# Records and tools of the development tree; everything else is packaged.
LEFT_OUT = ('.git/', '.github/', 'runtime/', 'site_records/', 'presentation/', 'ui_validation/', 'delivery_tools/')


def package_files(source):
    """Files of the package: what git tracks in the source's own repository, else every file of the folder."""
    source = Path(source)
    if (source / '.git').exists():
        out = subprocess.check_output(['git', 'ls-files', '-z'], cwd=str(source)).decode('utf-8')
        names = [name for name in out.split('\0') if name]
    else:
        names = [path.relative_to(source).as_posix() for path in sorted(source.rglob('*')) if not path.is_dir()]
    return tuple(name for name in names if not name.startswith(LEFT_OUT) and '__pycache__/' not in name
                 and not name.endswith('.pyc') and '.bak' not in name and name != 'VERSION')


INSTALL = '''# Installing Flux Studio

Use an existing Linux desktop with a working licensed Virtuoso and installed PDK.
Python 3.7 or later with Tkinter/Tk must already be available. Layout and command line use
only Python's standard library; EMX runs also need NumPy, circuit fitting NumPy and Matplotlib.

## Normal installation

1. Extract the delivered tar archive into the workspace where you start Virtuoso.
   Rename the extracted folder to `flux-studio`. The result should be `workspace/flux-studio`, beside the workspace's
   `cds.lib`. Extract the tar archive on Linux to preserve executable permissions.
   Keep the application directory writable by the desktop user.
2. Add this single line to that workspace's `.cdsinit`, or evaluate it in the CIW:

   ```skill
   load(strcat(getWorkingDir() "/flux-studio/cadence/flux_layout_menu.il"))
   ```

3. Open a new layout window and choose **Flux Studio > Open RF Layout Generator**.
   Its current library and attached PDK are detected automatically. Check the
   displayed source/library, choose a structure, edit parameters, and click **Generate
   layout** with a new cell name.

For a standalone window, run `bash ./flux-studio/launch.sh` from the
workspace. **Load library** also accepts another existing workspace and mapping.
The shipped desktop shortcut locates the project beside itself; keep it in the
application folder. A desktop manager may separately require marking a shortcut
as trusted. The menu and shell entry do not need the desktop shortcut.

## Optional fallback configuration

Normally no `TFGEN_*` variables are needed. The clean interpreter is probed first;
missing ELF or Tcl/Tk data dependencies are discovered from bounded installation
candidates and verified. GUI-only dependencies never become native child values.
No persistent discovery cache or machine-specific configuration is delivered. If automatic discovery reports a
missing installation, copy `examples/flux_config.sh` to `flux_config.sh` beside
`launch.sh`. Uncomment only the field you need, for example:

```bash
export TFGEN_PYTHON='./.venv/bin/python'
export TFGEN_VIRTUOSO='virtuoso'
export TFGEN_WORKSPACE='..'
export TFGEN_CDS_LIB='../cds.lib'
export TFGEN_LIBRARY='MyDesignLib'
```

All path values in this local file are relative to the application directory;
absolute destination paths also work. A bare Python/Virtuoso command uses `PATH`.
Relative values inherited from the launching terminal use its original directory.
The manual **Load library** dialog and Python backend APIs resolve a relative
mapping file against the selected workspace. An optional `TFGEN_CADENCE_ENV`
can name an existing environment script if native child processes need it.
Already-set launch environment variables take priority. Reopen the UI after edits.

Read [docs/PORTABILITY.md](docs/PORTABILITY.md) for discovery and fallback details, startup
diagnostics and interpreter-only dependencies, or run `bash launch.sh --diagnose` without opening the UI.
A headless check is available with `python3 flux_doctor.py` using the intended
interpreter. It reports Tk display as untested until you check from the desktop.
Native executables, licenses, and an attached PDK require the destination's
licensed installations. The doctor checks local candidates without starting EDA.

Optimization video export uses the bundled APNG encoder and in-app player on
demand. The Python runtime needs its zlib module, and playback uses Tk photo
support. MP4 and WebM are optional formats for compatible existing FFmpeg
and GStreamer installations.

## Verify the received files and the destination

From inside the application folder, run `python3 verify_package.py` with any
existing Python 3.7 or later to check the received file hashes. On a normal Linux
filesystem, `python3 verify_package.py --modes` also verifies saved modes. Shared
host filesystems can present different permission bits; prefer extracting the tar
archive on the destination Linux filesystem.

For local regression tests, use a Python interpreter with Tkinter and NumPy on a machine with a display (`DISPLAY`) and run:

```bash
python3 -m unittest discover -s tests
```

Missing numeric metal rules are warnings. Identified metals remain selectable; Apply and Generate use user dimensions for unavailable checks. The warning dialog appears once per loaded library/source and warnings remain in results. Known PDK constraints, genuine shorts/disconnections and missing usable native via geometry still block invalid designs. Unknown manufacturing grid and physical order are explicitly reported; they are never presented as verified foundry rules. Run foundry DRC on new PDKs.

The four sanitized fixtures in `tests/fixtures` are offline regression data only.
They never supply generation rules: generation always probes the real attached
PDK. Presets contain logical library/layer choices; review those choices after
selecting a different technology. First generate one fresh test cell and inspect
its saved OA verification. New PDKs and Cadence versions need local verification.

Copying the package does not move design libraries, Cadence installations,
licenses or foundry files. Those external dependencies belong to the destination
workspace. Full foundry DRC and RF electromagnetic validation remain separate.

## Rollback

Close Flux. Remove only the load line you added and restart that Virtuoso session.
Remove the copied application folder if desired. Generated cells are independent;
remove only specifically selected test cells through Library Manager. Source
layouts and PDK installations are not changed by copying or loading the package.
'''
VERIFY = '''#!/usr/bin/env python3
"""Verify this portable package without invoking Cadence or importing the app."""
import argparse
import hashlib
import json
import stat
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--modes', action='store_true', help='also check Linux modes')
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    try:
        manifest = json.loads((root / 'MANIFEST.json').read_text(encoding='utf-8'))
        if (manifest.get('schema') != 'flux.release.manifest.v1' or
                not isinstance(manifest.get('files'), dict) or not manifest['files']):
            raise ValueError('invalid or unsupported manifest')
    except (AttributeError, OSError, ValueError) as error:
        print('FAILED: ' + str(error))
        return 1
    problems = []
    count = 0
    for relative, expected in manifest['files'].items():
        path = root / relative
        try:
            path.resolve().relative_to(root)
            actual = path.lstat()
            if expected['type'] == 'file':
                if not stat.S_ISREG(actual.st_mode):
                    raise ValueError('expected a regular file')
                if actual.st_size != expected['size']:
                    raise ValueError('content size mismatch')
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                if digest != expected['sha256']:
                    raise ValueError('content checksum mismatch')
                count += 1
            elif expected['type'] == 'directory':
                if not stat.S_ISDIR(actual.st_mode):
                    raise ValueError('expected a directory')
            else:
                raise ValueError('unsupported manifest entry')
            if args.modes and stat.S_IMODE(actual.st_mode) != expected['mode']:
                raise ValueError('permission mode mismatch')
        except (KeyError, OSError, RuntimeError, TypeError, ValueError) as error:
            problems.append(relative + ': ' + str(error))
    if problems:
        print('FAILED\\n' + '\\n'.join(problems))
        return 1
    print('VERIFIED: ' + str(count) + ' files' + (' and Linux modes' if args.modes else ''))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
'''

def source_version(source, release):
    """VERSION content: flux_version.version_file of the source (its own git checkout only, else commit null)."""
    import importlib.util
    import sys
    spec = importlib.util.spec_from_file_location('flux_version_of_source', str(Path(source) / 'flux_version.py'))
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(Path(source)))             # flux_version imports the vendored library (_vendor)
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(Path(source)))
    return module.version_file(source, release)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--version', help='release version (defaults to the README heading)')
    args = parser.parse_args()
    source = args.source.resolve()
    destination = args.destination.absolute()
    if destination.exists():
        parser.error('destination already exists; refusing to replace it')
    files = package_files(source)
    for relative in files:
        path = source / relative
        if not path.is_file() or path.resolve() != path:
            parser.error('expected regular, non-symlinked source file: ' + relative)
    heading = (source / 'README.md').read_text(encoding='utf-8').splitlines()[0]
    match = re.search(r'\bFlux Studio v(\d+(?:\.\d+)+)\b', heading)
    version = args.version or (match.group(1) if match else None)
    if not version or not re.fullmatch(r'\d+(?:\.\d+)+', version):
        parser.error('use a numeric release version such as --version 2.7.1')

    destination.mkdir(parents=True)
    destination.chmod(0o755)
    for relative in files:
        original = source / relative
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original, target)
        target.chmod(0o755 if original.stat().st_mode & 0o111 else 0o644)
    (destination / 'INSTALL.md').write_text(INSTALL, encoding='utf-8')
    (destination / 'INSTALL.md').chmod(0o644)
    (destination / 'verify_package.py').write_text(VERIFY, encoding='utf-8')
    (destination / 'verify_package.py').chmod(0o755)
    # flux_api.version() of a copy without git: the source commit, whether it had local changes, the release.
    (destination / 'VERSION').write_text(json.dumps(source_version(source, version), indent=2) + '\n',
                                         encoding='utf-8')
    (destination / 'VERSION').chmod(0o644)

    manifest = {}
    for path in sorted(destination.rglob('*')):
        if path.is_dir():
            path.chmod(0o755)
            entry = dict(type='directory')
        else:
            entry = dict(type='file', size=path.stat().st_size,
                         sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        entry['mode'] = stat.S_IMODE(path.stat().st_mode)
        manifest[path.relative_to(destination).as_posix()] = entry
    manifest_path = destination / 'MANIFEST.json'
    manifest_path.write_text(json.dumps(dict(schema='flux.release.manifest.v1',
                                             version=version, files=manifest), indent=2) + '\n',
                             encoding='utf-8')
    manifest_path.chmod(0o644)
    print('STAGED {} source files; {}'.format(len(files), destination))


if __name__ == '__main__':
    main()
