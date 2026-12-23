import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('tk_fonts', str(ROOT / 'scripts' / 'tk_fonts.py'))
tk_fonts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tk_fonts)


def installation(root):
    files = ['tools.lnx86/lib/64bit/libtcl8.6.so', 'tools.lnx86/lib/64bit/libtk8.6.so', 'tools.lnx86/dfII/bin/virtuoso',
             'tools.lnx86/TPtools/tcltk/tcl8.6/library/init.tcl', 'tools.lnx86/TPtools/tcltk/tk8.6/library/tk.tcl']
    for name in files:
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('')


class SmoothFonts(unittest.TestCase):
    def test_the_installation_is_found_from_the_environment_or_the_path(self):
        with tempfile.TemporaryDirectory() as base:
            base = os.path.realpath(base)
            installation(base)
            for environ in ({'CDSHOME': base}, {'PATH': base + '/tools.lnx86/dfII/bin'}):
                with self.subTest(environ=environ):
                    found = list(tk_fonts.candidates(environ))
                    self.assertEqual(len(found), 1)
                    self.assertTrue(found[0][1].startswith(base) and found[0][1].endswith('libtk8.6.so'))
        self.assertEqual(list(tk_fonts.candidates({'PATH': '/nonexistent'})), [])

    def test_only_a_tk_without_smooth_fonts_borrows_a_library_that_works(self):
        with tempfile.TemporaryDirectory() as base:
            installation(base)
            environ = {'CDSHOME': base, 'TCL_LIBRARY': '/own/tcl'}
            for own, borrowed, used in (('xft', 'xft', False), ('x11', 'xft', True), ('x11', '', False), ('', 'xft', False)):
                with self.subTest(own=own, borrowed=borrowed), \
                        mock.patch.object(tk_fonts, 'font_system', side_effect=lambda extra=None: borrowed if extra else own):
                    extra = tk_fonts.smooth_environment(environ)
                    self.assertEqual(bool(extra), used)
                    if used:
                        self.assertEqual(json.loads(extra['FLUX_TK_RESTORE']), {'LD_PRELOAD': None, 'TCL_LIBRARY': '/own/tcl', 'TK_LIBRARY': None})
            with mock.patch.object(tk_fonts, 'font_system', side_effect=AssertionError('not probed')):
                self.assertEqual(tk_fonts.smooth_environment(dict(environ, FLUX_SMOOTH_FONTS='no')), {})
                self.assertEqual(tk_fonts.smooth_environment(dict(environ, LD_PRELOAD='/x.so')), {})

    def test_child_processes_get_the_original_environment_back(self):
        import app
        environ = {'LD_PRELOAD': 'a:b', 'TCL_LIBRARY': '/cds/tcl', 'TK_LIBRARY': '/cds/tk', 'PATH': '/bin',
                   'FLUX_TK_RESTORE': json.dumps({'LD_PRELOAD': None, 'TCL_LIBRARY': '/own/tcl', 'TK_LIBRARY': None})}
        app.restore_font_environment(environ)
        self.assertEqual(environ, {'TCL_LIBRARY': '/own/tcl', 'PATH': '/bin'})
        app.restore_font_environment(environ)
        self.assertEqual(environ, {'TCL_LIBRARY': '/own/tcl', 'PATH': '/bin'})


if __name__ == '__main__':
    unittest.main()
