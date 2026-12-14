import sys
from pathlib import Path
from tkinter import font as tkfont, ttk

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import gui
from cache import MetadataCache
from credentials import CredentialStore, MIN_SCRYPT_N
from genres import GenreCatalog


def test_linux_system_theme_detection(tmp_path):
    # 1. Freedesktop Portal dark
    assert gui.detect_system_theme(
        run_cmd=lambda cmd, timeout=0.7: (0, "(<uint32 1>,)") if cmd[0] == 'gdbus' else (-1, ''),
        platform_name='linux',
    ) == 'dark'
    # 2. Freedesktop Portal light
    assert gui.detect_system_theme(
        run_cmd=lambda cmd, timeout=0.7: (0, "(<uint32 2>,)") if cmd[0] == 'gdbus' else (-1, ''),
        platform_name='linux',
    ) == 'light'
    # 3. GNOME gsettings prefer-dark
    assert gui.detect_system_theme(
        run_cmd=lambda cmd, timeout=0.7: (0, "'prefer-dark'") if cmd[0] == 'gsettings' else (-1, ''),
        platform_name='linux',
    ) == 'dark'
    # 4. KDE Plasma kdeglobals ColorScheme fallback
    kde = tmp_path / '.config' / 'kdeglobals'
    kde.parent.mkdir(parents=True)
    kde.write_text('[General]\nColorScheme=BreezeDark\n', 'utf-8')
    assert gui.detect_system_theme(
        run_cmd=lambda cmd, timeout=0.7: (-1, ''), home=tmp_path, platform_name='linux',
    ) == 'dark'
    # 5. XFCE dark theme
    assert gui.detect_system_theme(
        run_cmd=lambda cmd, timeout=0.7: (0, 'Adwaita-dark') if cmd[0] == 'xfconf-query' else (-1, ''),
        home=tmp_path / 'empty', platform_name='linux',
    ) == 'dark'
    # 6. Fallback to light when nothing available
    assert gui.detect_system_theme(
        run_cmd=lambda cmd, timeout=0.7: (-1, ''), home=tmp_path / 'empty', platform_name='linux',
    ) == 'light'
    # 7. macOS dark
    assert gui.detect_system_theme(
        run_cmd=lambda cmd, timeout=0.7: (0, 'Dark') if cmd[0] == 'defaults' else (-1, ''),
        platform_name='darwin',
    ) == 'dark'


def test_geometry_clamping_and_scroll_units():
    # Off-screen position clamped inside 1024x768
    g = gui.clamp_geometry('1400x900+3000+2000', 1024, 768)
    w, h = [int(x) for x in g.split('+')[0].split('x')]
    x, y = [int(v) for v in g.split('+')[1:]]
    assert w <= 1024 and h <= 768 and x >= 0 and y >= 0 and x + w <= 1024 and y + h <= 768

    # Scroll normalization (Windows high-res accumulator + Linux Button-4/5)
    class E:
        def __init__(self, delta=0, num=None):
            self.delta, self.num = delta, num
    acc = [0]
    assert gui._scroll_units_from_event(E(num=4), acc) == -3
    assert gui._scroll_units_from_event(E(num=5), acc) == 3
    if sys.platform != 'darwin':
        assert gui._scroll_units_from_event(E(delta=60), acc) == 0
        assert gui._scroll_units_from_event(E(delta=60), acc) == -3


def _run_treeview_and_theme_checks(tmp_path):
    cat = GenreCatalog(tmp_path / 'genres.json')
    store = CredentialStore(tmp_path, mode='session', scrypt_n=MIN_SCRYPT_N)
    cache = MetadataCache(tmp_path / 'cache')
    app = gui.App(catalog=cat, cred_store=store, cache=cache, skip_wizard=True)
    orig_font = tkfont.nametofont('TkDefaultFont')
    orig_size = orig_font.cget('size')
    orig_scaling = float(app.tk.call('tk', 'scaling'))
    try:
        style = ttk.Style(app)
        # 1. Verify Treeview rowheight tracks actual font metrics across 10, 12, 16, 22pt and scaling 1.0..2.0
        for scale in (1.0, 1.25, 1.5, 2.0):
            app.tk.call('tk', 'scaling', scale)
            for pt in (10, 12, 16, 22):
                orig_font.configure(size=pt)
                app.apply_theme()
                app.update_idletasks()
                ls = orig_font.metrics('linespace')
                rh = int(style.lookup('Treeview', 'rowheight'))
                assert rh >= ls + 6, f'scale={scale} pt={pt} ls={ls} rh={rh}'

        # Reset font/scaling before checking themes & layout
        orig_font.configure(size=orig_size)
        app.tk.call('tk', 'scaling', orig_scaling)

        # 2. Repeated Dark <-> Light switching leaves ZERO stale dark colors in Light mode
        for _ in range(3):
            app.settings['theme'] = 'dark'
            app.apply_theme()
            assert style.theme_use() == 'epub-dark'
            assert style.lookup('TButton', 'background') == gui.THEMES['dark']['btn_bg']
            assert style.lookup('Treeview', 'background') == gui.THEMES['dark']['field_bg']

            app.settings['theme'] = 'light'
            app.apply_theme()
            assert style.theme_use() == 'epub-light'
            assert style.lookup('TButton', 'background') == gui.THEMES['light']['btn_bg']
            assert style.lookup('Treeview', 'background') == gui.THEMES['light']['field_bg']

        # 3. Responsive toolbar wraps cleanly at 1024x768, 1280x720, 1366x768, 1920x1080
        for w, h in ((1024, 768), (1280, 720), (1366, 768), (1920, 1080)):
            app.toolbar._relayout(w - 16)
            app.update_idletasks()
            # Every button must sit on a valid row and total width per row <= available width
            rows = {}
            for b in app.toolbar.buttons:
                info = b.grid_info()
                r = int(info['row'])
                rows[r] = rows.get(r, 0) + b.winfo_reqwidth() + 4
            assert all(rw <= w for rw in rows.values()), f'Toolbar overflow at {w}x{h}: {rows}'

        # 4. Scoped mouse-wheel: NO global bind_all('<MouseWheel>') bindings!
        assert not app.bind_all('<MouseWheel>')
        assert not app.bind_all('<Button-4>')
    finally:
        orig_font.configure(size=orig_size)
        app.tk.call('tk', 'scaling', orig_scaling)
        app.closing.set()
        app.destroy()


def test_treeview_rowheight_themes_toolbar_and_scoped_wheel(tmp_path):
    if sys.platform == 'win32':
        # Isolate Windows Tcl/Tk 8.6 interpreter per test process to avoid Tcl_CreateInterp
        # init.tcl/auto.tcl corruption after an earlier Tk() root was destroyed in the same process.
        import subprocess
        code = (
            'import sys; from pathlib import Path; '
            f'sys.path.insert(0, {str(Path(__file__).resolve().parent)!r}); '
            'import test_v201_gui as m; '
            f'm._run_treeview_and_theme_checks(Path({str(tmp_path)!r}))'
        )
        proc = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, f'Isolated GUI check failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}'
    else:
        _run_treeview_and_theme_checks(tmp_path)
