"""Tkinter GUI for EPUB MetaManager. Core logic lives in epub_metadata, batch, genres, providers, credentials, cache, renamer, dialogs."""
import copy, ctypes, io, itertools, logging, os, platform, queue, re, subprocess, sys, threading, time, webbrowser
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, font as tkfont, messagebox, simpledialog, ttk

import mutations
import app_info, batch, dialogs, documents, epub_metadata as em, renamer
from cache import MetadataCache
from credentials import (CorruptCredentialsError, CredentialError, CredentialStore, ENCRYPTED_MODES,
                         InvalidSecretError, MODE_RANK, password_guidance, validate_password, validate_pin)
from epub_metadata import (ADV, APP_NAME, APP_VERSION, BASIC, DEFAULT_METADATA_POLICIES, KEYS, LISTS, Book,
                           EpubError, ExternalChange, active_config_mode, app_base_dir, cache_dir, clear_unchecked,
                           find_epubs, load_settings, resource_base_dir, save_settings, strip_html)
from genres import GenreCatalog
from providers import (CoverError, LookupCancelled, POLICY_FIELDS, POLICY_MODES, POLICY_PRESETS, PROVIDER_GUIDES,
                       PROVIDER_LABELS, ProviderError, ProviderManager, TAG_POLICY_MODES, download_cover,
                       extract_isbns, plan_metadata_updates)

_LOG = logging.getLogger('epub_editor.gui')

COVER_BOX = (130, 185)
BOOK_FILTERS = (
    'All books', 'EPUB only', 'PDF only', 'FB2 only', 'CBZ only', 'CBT only',
    'CB7 / CBR (read-only)', 'Missing genres', 'Missing ISBN',
    'Missing author sort', 'Missing title sort',
    'Missing description', 'Missing cover', 'Modified books', 'Lookup failed', 'Ambiguous lookup',
    'Possible duplicates',
)
THEMES = {
    'light': {
        'bg': '#f4f5f7', 'fg': '#1a1a1a', 'field_bg': '#ffffff', 'field_fg': '#1a1a1a',
        'btn_bg': '#e6e8ec', 'btn_active': '#d5d9e2', 'btn_disabled_fg': '#8a9099',
        'tab_bg': '#e2e5ea', 'tab_sel': '#f4f5f7', 'head_bg': '#e4e7ec',
        'sel_bg': '#1e6fd9', 'sel_fg': '#ffffff', 'border': '#c5cad3',
        'muted': '#555555', 'accent': '#1e6fd9', 'warn_fg': '#9a6700', 'err_fg': '#c0392b', 'ok_fg': '#1b7a3d',
        'canvas': '#f7f7f7', 'readonly_bg': '#efefef',
        'auto_bg': '#e8f5e9', 'sugg_bg': '#fff3cd',
        'btn_unsel_bg': '#ffffff', 'btn_unsel_fg': '#1a1a1a',
        'btn_sel_bg': '#1e6fd9', 'btn_sel_fg': '#ffffff',
        'btn_sug_bg': '#f5b041', 'btn_sug_fg': '#1a1a1a',
    },
    'dark': {
        'bg': '#202225', 'fg': '#eceff4', 'field_bg': '#2b2f36', 'field_fg': '#eceff4',
        'btn_bg': '#323741', 'btn_active': '#3f4654', 'btn_disabled_fg': '#7a8290',
        'tab_bg': '#2c313c', 'tab_sel': '#202225', 'head_bg': '#2c313c',
        'sel_bg': '#2b7de9', 'sel_fg': '#ffffff', 'border': '#3e4451',
        'muted': '#a0a8b8', 'accent': '#58a6ff', 'warn_fg': '#e3b341', 'err_fg': '#f87171', 'ok_fg': '#4ade80',
        'canvas': '#262930', 'readonly_bg': '#2a2d34',
        'auto_bg': '#1f3a29', 'sugg_bg': '#4a3b14',
        'btn_unsel_bg': '#323741', 'btn_unsel_fg': '#eceff4',
        'btn_sel_bg': '#1d65c1', 'btn_sel_fg': '#ffffff',
        'btn_sug_bg': '#d98a1c', 'btn_sug_fg': '#111111',
    },
}


def _load_win32_hicons(ico_path):
    """Load native DPI-appropriate small (title bar) and large (taskbar/Alt+Tab) HICONs from .ico."""
    if sys.platform != 'win32' or not ico_path:
        return (None, None)
    try:
        user32 = ctypes.windll.user32
        IMAGE_ICON, LR_LOADFROMFILE = 1, 0x0010
        SM_CXICON, SM_CYICON, SM_CXSMICON, SM_CYSMICON = 11, 12, 49, 50
        user32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        user32.LoadImageW.restype = ctypes.c_void_p
        cx_sm = user32.GetSystemMetrics(SM_CXSMICON) or 16
        cy_sm = user32.GetSystemMetrics(SM_CYSMICON) or 16
        cx_lg = user32.GetSystemMetrics(SM_CXICON) or 32
        cy_lg = user32.GetSystemMetrics(SM_CYICON) or 32
        h_sm = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, cx_sm, cy_sm, LR_LOADFROMFILE)
        h_lg = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, cx_lg, cy_lg, LR_LOADFROMFILE)
        return (h_sm or None, h_lg or None)
    except Exception:
        return (None, None)


def _apply_win32_window_icons(win, h_sm, h_lg):
    """Apply ICON_SMALL and ICON_BIG via WM_SETICON and class longs to outer Win32 frame + inner Tk HWNDs."""
    if sys.platform != 'win32' or (not h_sm and not h_lg):
        return False
    try:
        win.update_idletasks()
        user32 = ctypes.windll.user32
        WM_SETICON, ICON_SMALL, ICON_BIG = 0x0080, 0, 1
        GCLP_HICON, GCLP_HICONSM = -14, -34
        user32.GetParent.argtypes = [ctypes.c_void_p]
        user32.GetParent.restype = ctypes.c_void_p
        user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_void_p]
        user32.SendMessageW.restype = ctypes.c_void_p
        set_cls = getattr(user32, 'SetClassLongPtrW', None) or user32.SetClassLongW
        set_cls.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        set_cls.restype = ctypes.c_void_p
        inner = win.winfo_id()
        outer = user32.GetParent(inner)
        hwnds = [h for h in (outer, inner) if h]
        for h in hwnds:
            if h_sm:
                user32.SendMessageW(h, WM_SETICON, ICON_SMALL, h_sm)
                set_cls(h, GCLP_HICONSM, h_sm)
            if h_lg:
                user32.SendMessageW(h, WM_SETICON, ICON_BIG, h_lg)
                set_cls(h, GCLP_HICON, h_lg)
        return bool(hwnds)
    except Exception:
        return False


def _destroy_win32_hicons(h_sm, h_lg):
    if sys.platform != 'win32':
        return
    try:
        user32 = ctypes.windll.user32
        user32.DestroyIcon.argtypes = [ctypes.c_void_p]
        for h in (h_sm, h_lg):
            if h:
                user32.DestroyIcon(h)
    except Exception:
        pass


def _apply_windows_dark_titlebar(win, dark):
    """Best-effort Windows 10/11 DWM immersive dark title bar for a Tk/Toplevel window (per-window only)."""
    if sys.platform != 'win32':
        return False
    try:
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
        if not hwnd:
            return False
        val = ctypes.c_int(1 if dark else 0)
        dwm = ctypes.windll.dwmapi.DwmSetWindowAttribute
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (Win11/Win10 20H1+, fallback 1903)
            res = dwm(ctypes.c_void_p(hwnd), ctypes.c_uint(attr), ctypes.byref(val), ctypes.sizeof(val))
            if res == 0:
                return True
    except Exception:
        pass
    return False


def compute_sash_position(pw_width, saved_sash=0, dpi_scale=1.0):
    """Compute a safe, DPI-aware book-list sash position (~30% default; recovers from invalid saved values)."""
    w = max(400, int(pw_width or 0))
    scale = max(1.0, float(dpi_scale or 1.0))
    min_left = min(int(w * 0.45), max(220, int(round(240 * (0.75 + 0.25 * scale)))))
    min_right = min(int(w * 0.65), max(360, int(round(420 * (0.75 + 0.25 * scale)))))
    max_left = max(min_left, w - min_right)
    default_pos = max(min_left, min(max_left, int(round(w * 0.30))))
    if isinstance(saved_sash, int) and not isinstance(saved_sash, bool):
        if 160 <= saved_sash <= (w - 120):
            return max(min_left, min(max_left, saved_sash))
    return default_pos


# ---- Cross-platform theme detection, font metrics, geometry clamping, and scoped scrolling
def _run_probe(cmd, timeout=0.7):
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return proc.returncode, (proc.stdout or '').strip()
    except (OSError, subprocess.SubprocessError):
        return -1, ''


def detect_system_theme(run_cmd=None, env=None, home=None, platform_name=None):
    """Best-effort, non-blocking system light/dark detection across Windows, macOS, and Linux DEs."""
    plat = platform_name or sys.platform
    runner = run_cmd or _run_probe
    if plat == 'win32':
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize') as k:
                val, _ = winreg.QueryValueEx(k, 'AppsUseLightTheme')
                return 'light' if val else 'dark'
        except Exception:
            return 'light'
    if plat == 'darwin':
        rc, out = runner(['defaults', 'read', '-g', 'AppleInterfaceStyle'], timeout=0.6)
        return 'dark' if rc == 0 and 'dark' in out.lower() else 'light'

    # Linux: 1) Freedesktop XDG Desktop Portal color-scheme (1 = prefer-dark, 2 = prefer-light)
    rc, out = runner([
        'gdbus', 'call', '--session', '--dest', 'org.freedesktop.portal.Desktop',
        '--object-path', '/org/freedesktop/portal/desktop',
        '--method', 'org.freedesktop.portal.Settings.Read',
        'org.freedesktop.appearance', 'color-scheme',
    ], timeout=0.7)
    if rc == 0 and out:
        if re.search(r'uint32\s+1\b|<\s*1\s*>', out):
            return 'dark'
        if re.search(r'uint32\s+[02]\b|<\s*[02]\s*>', out):
            return 'light'

    # 2) GNOME / Cinnamon via gsettings
    rc, out = runner(['gsettings', 'get', 'org.gnome.desktop.interface', 'color-scheme'], timeout=0.6)
    if rc == 0 and out:
        if 'dark' in out.lower():
            return 'dark'
        if 'light' in out.lower():
            return 'light'
    rc, out = runner(['gsettings', 'get', 'org.gnome.desktop.interface', 'gtk-theme'], timeout=0.6)
    if rc == 0 and 'dark' in out.lower():
        return 'dark'

    # 3) KDE Plasma via kreadconfig6/5 or ~/.config/kdeglobals
    for cmd_name in ('kreadconfig6', 'kreadconfig5'):
        rc, out = runner([cmd_name, '--file', 'kdeglobals', '--group', 'General', '--key', 'ColorScheme'], timeout=0.6)
        if rc == 0 and out:
            return 'dark' if 'dark' in out.lower() else 'light'
    kde_cfg = Path(home or Path.home()) / '.config' / 'kdeglobals'
    try:
        if kde_cfg.exists():
            txt = kde_cfg.read_text('utf-8', errors='ignore')
            m_cs = re.search(r'(?im)^\s*ColorScheme\s*=\s*(.+)$', txt)
            if m_cs and 'dark' in m_cs.group(1).lower():
                return 'dark'
            m_bg = re.search(r'(?im)^\s*BackgroundNormal\s*=\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)', txt)
            if m_bg:
                r, g, b = (int(m_bg.group(i)) for i in (1, 2, 3))
                lum = 0.299 * r + 0.587 * g + 0.114 * b
                return 'dark' if lum < 128 else 'light'
    except OSError:
        pass

    # 4) XFCE via xfconf-query
    rc, out = runner(['xfconf-query', '-c', 'xsettings', '-p', '/Net/ThemeName'], timeout=0.6)
    if rc == 0 and 'dark' in out.lower():
        return 'dark'
    return 'light'


def clamp_geometry(geom_str, screen_w, screen_h, min_w=780, min_h=520):
    """Ensure restored window geometry fits within the current screen and is never off-screen."""
    sw = max(min_w, int(screen_w or 1280))
    sh = max(min_h, int(screen_h or 800))
    max_w, max_h = max(min_w, sw - 40), max(min_h, sh - 80)
    m = re.match(r'^(\d{3,5})x(\d{3,5})(?:([+-]\d+)([+-]\d+))?$', str(geom_str or '').strip())
    if not m:
        w, h = min(1200, max_w), min(760, max_h)
        return f'{w}x{h}'
    w = max(min_w, min(int(m.group(1)), max_w))
    h = max(min_h, min(int(m.group(2)), max_h))
    if m.group(3) is not None and m.group(4) is not None:
        x = max(0, min(int(m.group(3)), max(0, sw - w)))
        y = max(0, min(int(m.group(4)), max(0, sh - h)))
        return f'{w}x{h}+{x}+{y}'
    return f'{w}x{h}'


def make_tk_photo(master, pil_image):
    """Create a Tk PhotoImage from a Pillow Image reliably across Windows, Linux, and macOS.

    Normalizes exotic color modes (CMYK, P, LA, 1, etc.) to RGB/RGBA, applies EXIF
    orientation, and prefers Tk 8.6's native PNG PhotoImage decoder to avoid
    PIL._imagingtk / libtk C-ABI crashes on Linux (e.g. Ubuntu 22.04 Tcl/Tk 8.6.12
    and frozen Linux builds), falling back to ImageTk.PhotoImage only if native
    PNG decoding is unavailable.
    """
    from PIL import ImageOps
    im = ImageOps.exif_transpose(pil_image)
    if im.mode not in ('RGB', 'RGBA'):
        has_alpha = 'A' in im.getbands() or (im.mode == 'P' and 'transparency' in im.info)
        im = im.convert('RGBA' if has_alpha else 'RGB')
    try:
        buf = io.BytesIO()
        im.save(buf, format='PNG')
        return tk.PhotoImage(master=master, data=buf.getvalue())
    except Exception as exc:
        _LOG.debug('Native Tk PNG PhotoImage unavailable (%s); falling back to ImageTk.PhotoImage', exc)
        from PIL import ImageTk
        return ImageTk.PhotoImage(im, master=master)


def fit_dialog_geometry(win, desired_w=None, desired_h=None, parent=None):
    """Size and position a dialog cleanly using font/DPI scaling, required content size, and screen bounds."""
    win.update_idletasks()
    sw = win.winfo_screenwidth() or 1280
    sh = win.winfo_screenheight() or 800
    max_w = max(420, sw - 60)
    max_h = max(320, sh - 90)
    try:
        linespace = tkfont.nametofont('TkDefaultFont').metrics('linespace') or 16
        scale = max(1.0, min(1.5, linespace / 16.0))
    except Exception:
        scale = 1.0
    req_w = (win.winfo_reqwidth() or 0) + 24
    req_h = (win.winfo_reqheight() or 0) + 24
    base_w = int(round((desired_w or 0) * scale)) if desired_w else 0
    base_h = int(round((desired_h or 0) * scale)) if desired_h else 0
    w = min(max_w, max(base_w, req_w, 340))
    h = min(max_h, max(base_h, req_h, 180))
    min_w = min(w, max(320, int(w * 0.72)))
    min_h = min(h, max(160, int(h * 0.72)))
    try:
        win.minsize(min_w, min_h)
    except tk.TclError:
        pass
    # Center relative to parent window while clamping strictly within visible screen bounds
    if parent is not None and parent.winfo_exists():
        px = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
        py = parent.winfo_rooty() + (parent.winfo_height() - h) // 2
    else:
        px = (sw - w) // 2
        py = (sh - h) // 2
    x = max(0, min(px, max(0, sw - w)))
    y = max(0, min(py, max(0, sh - h)))
    win.geometry(f'{w}x{h}+{x}+{y}')


def resolve_treeview_font(root, style_name='Treeview'):
    """Resolve the actual tkfont.Font used by a Treeview style, falling back to TkDefaultFont."""
    style = ttk.Style(root)
    fspec = style.lookup(style_name, 'font') or 'TkDefaultFont'
    try:
        return tkfont.nametofont(fspec)
    except tk.TclError:
        try:
            return tkfont.Font(root=root, font=fspec)
        except tk.TclError:
            return tkfont.nametofont('TkDefaultFont')


def compute_treeview_metrics(root, style_name='Treeview'):
    """Compute DPI- and font-aware Treeview rowheight and heading padding from real font metrics."""
    tf = resolve_treeview_font(root, style_name)
    linespace = max(12, int(tf.metrics('linespace')))
    pad = max(6, round(linespace * 0.35))
    row_height = linespace + pad
    head_pad = (6, max(4, round(linespace * 0.25)))
    return {'font': tf, 'linespace': linespace, 'rowheight': row_height, 'head_pad': head_pad}


def _light_theme_parent(platform_name, existing_themes):
    """Return the base ttk theme for epub-light.

    macOS Aqua forces dark native surfaces when the OS is in Dark Mode and ignores
    custom light backgrounds, so macOS derives epub-light from clam as well.
    """
    existing = set(existing_themes or ())
    if platform_name == 'win32' and 'vista' in existing:
        return 'vista'
    return 'clam'


def _genre_chip_uses_ttk(theme_parent):
    """Use styled ttk.Button chips on clam-backed themes (including macOS/Linux/Win dark).

    Windows Vista ignores custom ttk.Button background fills, so tk.Button is kept there.
    """
    return theme_parent != 'vista'


def _genre_chip_colors(pal, state, change_state=None):
    is_dark = pal.get('bg', '#ffffff').lower() not in ('#ffffff', '#f5f6f8', '#f0f0f0')
    if change_state == 'pending_added':
        return dict(bg='#b45309' if is_dark else '#fef3c7', fg='#ffffff' if is_dark else '#78350f',
                    activebackground='#d97706' if is_dark else '#fde68a', activeforeground='#ffffff' if is_dark else '#78350f')
    if change_state == 'saved_added':
        return dict(bg='#166534' if is_dark else '#dcfce7', fg='#ffffff' if is_dark else '#14532d',
                    activebackground='#15803d' if is_dark else '#bbf7d0', activeforeground='#ffffff' if is_dark else '#14532d')
    if change_state in ('pending_removed', 'saved_removed'):
        return dict(bg='#5c1d24' if is_dark else '#fee2e2', fg='#fecaca' if is_dark else '#991b1b',
                    activebackground='#7f1d1d' if is_dark else '#fecaca', activeforeground='#ffffff' if is_dark else '#991b1b')
    if state == 'selected':
        return dict(bg=pal['btn_sel_bg'], fg=pal['btn_sel_fg'],
                    activebackground=pal['btn_sel_bg'], activeforeground=pal['btn_sel_fg'])
    if state == 'suggested':
        return dict(bg=pal['btn_sug_bg'], fg=pal['btn_sug_fg'],
                    activebackground=pal['btn_sug_bg'], activeforeground=pal['btn_sug_fg'])
    return dict(bg=pal['btn_unsel_bg'], fg=pal['btn_unsel_fg'],
                activebackground=pal['btn_active'], activeforeground=pal['btn_unsel_fg'])


_GENRE_STYLE_SPECS = (
    ('GenreUnsel.TButton', 'unselected', None),
    ('GenreSel.TButton', 'selected', None),
    ('GenreSug.TButton', 'suggested', None),
    ('GenrePendAdd.TButton', 'unselected', 'pending_added'),
    ('GenreSavedAdd.TButton', 'unselected', 'saved_added'),
    ('GenrePendRem.TButton', 'unselected', 'pending_removed'),
    ('GenreSavedRem.TButton', 'unselected', 'saved_removed'),
)


def _genre_style_name(state, change_state=None):
    if change_state == 'pending_added':
        return 'GenrePendAdd.TButton'
    if change_state == 'saved_added':
        return 'GenreSavedAdd.TButton'
    if change_state == 'pending_removed':
        return 'GenrePendRem.TButton'
    if change_state == 'saved_removed':
        return 'GenreSavedRem.TButton'
    if state == 'selected':
        return 'GenreSel.TButton'
    if state == 'suggested':
        return 'GenreSug.TButton'
    return 'GenreUnsel.TButton'


def _configure_genre_styles(style, pal):
    for sname, st, chg in _GENRE_STYLE_SPECS:
        c = _genre_chip_colors(pal, st, chg)
        style.configure(
            sname,
            background=c['bg'], foreground=c['fg'],
            bordercolor=pal['sel_bg'] if st == 'selected' else pal['border'],
            lightcolor=c['bg'], darkcolor=pal['border'],
            focuscolor=pal['sel_bg'],
            relief='raised', borderwidth=1, padding=(6, 2),
            font='TkDefaultFont',
        )
        style.map(
            sname,
            background=[('disabled', pal['bg']), ('pressed', c['activebackground']),
                        ('active', c['activebackground']), ('!disabled', c['bg'])],
            foreground=[('disabled', pal['btn_disabled_fg']), ('pressed', c['activeforeground']),
                        ('active', c['activeforeground']), ('!disabled', c['fg'])],
        )


def _configure_theme_styles(style, pal, metrics):
    style.configure('.', background=pal['bg'], foreground=pal['fg'], fieldbackground=pal['field_bg'],
                    bordercolor=pal['border'], troughcolor=pal['bg'], focuscolor=pal['sel_bg'])
    style.configure('TFrame', background=pal['bg'])
    style.configure('TLabelframe', background=pal['bg'], foreground=pal['fg'], bordercolor=pal['border'])
    style.configure('TLabelframe.Label', background=pal['bg'], foreground=pal['fg'])
    style.configure('TLabel', background=pal['bg'], foreground=pal['fg'])
    style.configure('Muted.TLabel', background=pal['bg'], foreground=pal['muted'])
    style.configure('Accent.TLabel', background=pal['bg'], foreground=pal['accent'])
    style.configure('Warn.TLabel', background=pal['bg'], foreground=pal['warn_fg'])
    style.configure('Err.TLabel', background=pal['bg'], foreground=pal['err_fg'])
    style.configure('TButton', background=pal['btn_bg'], foreground=pal['fg'], bordercolor=pal['border'], padding=(6, 3))
    style.map('TButton',
              background=[('disabled', pal['bg']), ('active', pal['btn_active']), ('pressed', pal['btn_active'])],
              foreground=[('disabled', pal['btn_disabled_fg']), ('active', pal['fg'])])
    style.configure('TCheckbutton', background=pal['bg'], foreground=pal['fg'],
                    indicatorbackground=pal['field_bg'], indicatorforeground=pal['sel_fg'])
    style.map('TCheckbutton',
              background=[('active', pal['bg'])],
              foreground=[('disabled', pal['btn_disabled_fg'])],
              indicatorcolor=[('selected', pal['sel_bg']), ('!selected', pal['field_bg'])])
    style.configure('TRadiobutton', background=pal['bg'], foreground=pal['fg'],
                    indicatorbackground=pal['field_bg'], indicatorforeground=pal['sel_fg'])
    style.map('TRadiobutton',
              background=[('active', pal['bg'])],
              foreground=[('disabled', pal['btn_disabled_fg'])],
              indicatorcolor=[('selected', pal['sel_bg']), ('!selected', pal['field_bg'])])
    style.configure('TEntry', fieldbackground=pal['field_bg'], foreground=pal['field_fg'],
                    insertcolor=pal['field_fg'], bordercolor=pal['border'], lightcolor=pal['border'], darkcolor=pal['border'])
    style.map('TEntry', fieldbackground=[('disabled', pal['readonly_bg'])], foreground=[('disabled', pal['btn_disabled_fg'])])
    style.configure('TCombobox', fieldbackground=pal['field_bg'], foreground=pal['field_fg'],
                    background=pal['btn_bg'], arrowcolor=pal['fg'], bordercolor=pal['border'])
    style.map('TCombobox',
              fieldbackground=[('readonly', pal['field_bg']), ('disabled', pal['readonly_bg'])],
              foreground=[('readonly', pal['field_fg']), ('disabled', pal['btn_disabled_fg'])],
              background=[('active', pal['btn_active'])])
    style.configure('Treeview', background=pal['field_bg'], fieldbackground=pal['field_bg'],
                    foreground=pal['field_fg'], bordercolor=pal['border'], rowheight=metrics['rowheight'], font=metrics['font'])
    style.map('Treeview', background=[('selected', pal['sel_bg'])], foreground=[('selected', pal['sel_fg'])])
    style.configure('Treeview.Heading', background=pal['head_bg'], foreground=pal['fg'],
                    bordercolor=pal['border'], padding=metrics['head_pad'], font=metrics['font'])
    style.map('Treeview.Heading', background=[('active', pal['btn_active'])])
    style.configure('TNotebook', background=pal['bg'], bordercolor=pal['border'])
    style.configure('TNotebook.Tab', background=pal['tab_bg'], foreground=pal['fg'], padding=(8, 4))
    style.map('TNotebook.Tab', background=[('selected', pal['tab_sel'])], foreground=[('selected', pal['fg'])])
    style.configure('TPanedwindow', background=pal['bg'])
    style.configure('Sash', sashthickness=5, gripcount=0)
    style.configure('TScrollbar', background=pal['btn_bg'], troughcolor=pal['bg'],
                    arrowcolor=pal['fg'], bordercolor=pal['border'], darkcolor=pal['border'], lightcolor=pal['btn_bg'])
    style.map('TScrollbar', background=[('active', pal['btn_active'])])
    style.configure('TProgressbar', background=pal['sel_bg'], troughcolor=pal['field_bg'], bordercolor=pal['border'])
    style.configure('TSeparator', background=pal['border'])
    try:
        style.layout('Menubar.TMenubutton', [
            ('Menubutton.padding', {'children': [('Menubutton.label', {'sticky': 'nswe'})], 'sticky': 'nswe'}),
        ])
    except tk.TclError:
        pass
    style.configure('Menubar.TFrame', background=pal['bg'])
    style.configure('Menubar.TMenubutton', background=pal['bg'], foreground=pal['fg'],
                    padding=(8, 3), relief='flat', borderwidth=0)
    style.map('Menubar.TMenubutton',
              background=[('active', pal['btn_active']), ('pressed', pal['sel_bg']), ('disabled', pal['bg'])],
              foreground=[('active', pal['fg']), ('pressed', pal['sel_fg']), ('disabled', pal['btn_disabled_fg'])])
    _configure_genre_styles(style, pal)


_THEME_PARENTS = {}


def ensure_app_themes(root):
    """Create isolated 'epub-light' and 'epub-dark' derived ttk themes once so switching never leaks stale styles."""
    style = ttk.Style(root)
    existing = set(style.theme_names())
    light_parent = _light_theme_parent(sys.platform, existing)
    if 'epub-light' not in existing:
        style.theme_create('epub-light', parent=light_parent)
    if 'epub-dark' not in existing:
        style.theme_create('epub-dark', parent='clam')
    _THEME_PARENTS['epub-light'] = light_parent
    _THEME_PARENTS['epub-dark'] = 'clam'
    return style


def apply_widget_palette(widget, pal):
    """Recursively update non-ttk widgets (Toplevel, Text, Canvas, Listbox, Menu, Frame, Label) to match active theme."""
    try:
        if isinstance(widget, (tk.Tk, tk.Toplevel)):
            widget.configure(background=pal['bg'])
        elif isinstance(widget, tk.Menu):
            widget.configure(background=pal['field_bg'], foreground=pal['field_fg'],
                             activebackground=pal['sel_bg'], activeforeground=pal['sel_fg'],
                             disabledforeground=pal['btn_disabled_fg'])
        elif isinstance(widget, tk.Text):
            is_ro = str(widget.cget('state')) == 'disabled'
            widget.configure(background=pal['readonly_bg'] if is_ro else pal['field_bg'],
                             foreground=pal['field_fg'], insertbackground=pal['field_fg'],
                             selectbackground=pal['sel_bg'], selectforeground=pal['sel_fg'],
                             highlightbackground=pal['border'], highlightcolor=pal['sel_bg'])
        elif isinstance(widget, tk.Listbox):
            widget.configure(background=pal['field_bg'], foreground=pal['field_fg'],
                             selectbackground=pal['sel_bg'], selectforeground=pal['sel_fg'],
                             highlightbackground=pal['border'], highlightcolor=pal['sel_bg'])
        elif isinstance(widget, tk.Canvas):
            widget.configure(background=pal['canvas'] if getattr(widget, '_is_pill_canvas', False) else pal['bg'])
        elif isinstance(widget, tk.Label) and getattr(widget, '_is_drop_overlay', False):
            widget.configure(background=pal['field_bg'], foreground=pal['muted'])
        elif isinstance(widget, tk.Frame) and not getattr(widget, '_custom_bg', False):
            widget.configure(background=pal['canvas'] if getattr(widget, '_is_pill_inner', False) else pal['bg'])
    except tk.TclError:
        pass
    for ch in widget.winfo_children():
        apply_widget_palette(ch, pal)


# ---- Scoped mouse-wheel router (no bind_all / unbind_all)
def _can_scroll_y(w):
    try:
        lo, hi = w.yview()
        return (hi - lo) < 0.999
    except Exception:
        return False


def _scroll_units_from_event(event, acc_box):
    """Normalize mouse-wheel event delta across Windows (including high-res), macOS, and Linux."""
    num = getattr(event, 'num', None)
    if num == 4:
        return -3
    if num == 5:
        return 3
    delta = getattr(event, 'delta', 0) or 0
    if sys.platform == 'darwin':
        return -int(delta) if delta else 0
    acc_box[0] += delta
    steps = int(acc_box[0] / 120)
    if steps:
        acc_box[0] -= steps * 120
        return -steps * 3
    return 0


def attach_scoped_wheel(toplevel):
    """Install a single local mouse-wheel router on a Tk/Toplevel window (never uses bind_all)."""
    if getattr(toplevel, '_wheel_router_installed', False):
        return
    toplevel._wheel_router_installed = True
    acc = [0]

    def on_wheel(event):
        w = event.widget
        # Walk up from target widget; if a native scrollable has overflow, let it handle scrolling natively
        cur = w
        while cur is not None:
            if isinstance(cur, (tk.Text, ttk.Treeview, tk.Listbox)):
                if _can_scroll_y(cur):
                    return  # native widget scrolls itself
            if isinstance(cur, ScrollableFrame):
                if _can_scroll_y(cur.canvas):
                    units = _scroll_units_from_event(event, acc)
                    if units:
                        cur.canvas.yview_scroll(units, 'units')
                    return 'break'
            if isinstance(cur, GenreSelector):
                if _can_scroll_y(cur.canvas):
                    units = _scroll_units_from_event(event, acc)
                    if units:
                        cur.canvas.yview_scroll(units, 'units')
                    return 'break'
            if cur is toplevel:
                break
            cur = getattr(cur, 'master', None)

    toplevel.bind('<MouseWheel>', on_wheel, add='+')
    toplevel.bind('<Button-4>', on_wheel, add='+')
    toplevel.bind('<Button-5>', on_wheel, add='+')


class ScrollableFrame(ttk.Frame):
    """Vertically scrollable frame using scoped wheel routing (never uses bind_all/unbind_all)."""
    def __init__(self, parent):
        super().__init__(parent)
        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0)
        sb = ttk.Scrollbar(self, orient='vertical', command=self.canvas.yview)
        self.inner = ttk.Frame(self.canvas)
        self._win = self.canvas.create_window((0, 0), window=self.inner, anchor='nw')
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y')
        self.canvas.pack(side='left', fill='both', expand=True)
        self.inner.bind('<Configure>', lambda e: self.canvas.configure(scrollregion=self.canvas.bbox('all')))
        self.canvas.bind('<Configure>', lambda e: self.canvas.itemconfigure(self._win, width=e.width))
        attach_scoped_wheel(self.winfo_toplevel())


def _relayout_row_widgets(widgets, avail_w, prefix=None):
    """Place widgets in horizontal rows using measured pixel positions (zero shared-column inflation)."""
    container = widgets[0].master if widgets else (prefix.master if prefix is not None else None)
    max_w = max(int(avail_w or 0) - 4, 160)
    gap_x, gap_y = 4, 4
    items = []
    if prefix is not None:
        items.append((prefix, True))
    for w in widgets:
        if getattr(w, '_wrap_visible', True):
            items.append((w, False))
        else:
            w.place_forget()
            w.grid_forget()
    x, y, row_h = 2, 2, 0
    for w, is_prefix in items:
        w.grid_forget()
        try:
            if isinstance(w, ttk.Label) and not is_prefix and len(str(w.cget('text'))) > 28:
                w.configure(wraplength=max(140, max_w - 8))
        except tk.TclError:
            pass
        ww = max(1, w.winfo_reqwidth())
        wh = max(1, w.winfo_reqheight())
        if x > 2 and x + ww > max_w:
            x = 2
            y += row_h + gap_y
            row_h = 0
        w.place(x=x, y=y)
        x += ww + gap_x
        row_h = max(row_h, wh)
    total_h = (y + row_h + 2) if items else 0
    if container is not None and total_h > 0:
        try:
            container.configure(height=total_h)
        except tk.TclError:
            pass
    return total_h


class FlowBar(ttk.Frame):
    """Self-sizing wrapping container using measured .place() coordinates (never inflates via shared grid columns)."""
    def __init__(self, parent, widgets=None, prefix=None):
        super().__init__(parent, height=28)
        self.prefix_lbl = prefix
        self.buttons = list(widgets or [])
        self._last_w = 0
        self._relayout_pending = False
        self.bind('<Configure>', self._on_configure)

    def set_items(self, widgets, prefix=None):
        self.buttons = list(widgets)
        if prefix is not None:
            self.prefix_lbl = prefix
        self.reflow()

    def _on_configure(self, event):
        if abs(event.width - self._last_w) > 2:
            self._last_w = event.width
            self._relayout(event.width)

    def _relayout(self, avail_w):
        if avail_w and avail_w > 20:
            self._last_w = avail_w
        _relayout_row_widgets(self.buttons, avail_w or self.winfo_width() or 600, prefix=self.prefix_lbl)

    def reflow(self):
        w = self.winfo_width()
        self._relayout(w if w > 20 else (self._last_w or 600))


class WrapToolbar(ttk.Frame):
    """Responsive toolbar that wraps buttons cleanly into multiple rows on narrow/high-DPI screens."""
    def __init__(self, parent, items, prefix_text=None):
        super().__init__(parent)
        self.prefix_lbl = ttk.Label(self, text=prefix_text) if prefix_text else None
        self.buttons = [ttk.Button(self, text=t, command=c) for t, c in items]
        self._last_w = 0
        self.bind('<Configure>', self._on_configure)
        self._relayout(1000)

    def _on_configure(self, event):
        if abs(event.width - self._last_w) > 4:
            self._last_w = event.width
            self._relayout(event.width)

    def _relayout(self, avail_w):
        prefix = getattr(self, 'prefix_lbl', None)
        max_w = max(int(avail_w or 0) - 4, 180)
        if prefix is not None:
            prefix.grid_forget()
        for b in self.buttons:
            b.grid_forget()
        # Collect widgets and measured widths (+6 safety margin covers padx=2 on both sides).
        items = []
        if prefix is not None:
            items.append((prefix, max(1, prefix.winfo_reqwidth()) + 6))
        for b in self.buttons:
            items.append((b, max(1, b.winfo_reqwidth()) + 6))
        if not items:
            return
        # Fixed-point column-width loop: ensures shared Tk grid column maxima never overflow max_w
        # regardless of button width ordering across wrapped rows.
        min_col_w = {}
        placed = []
        for _ in range(len(items) + 2):
            placed = []
            row, col, used_col_max = 0, 0, {}
            for w, bw in items:
                cand_w = max(used_col_max.get(col, 0), min_col_w.get(col, 0), bw)
                projected = sum(
                    max(used_col_max.get(k, 0), min_col_w.get(k, 0))
                    for k in used_col_max if k != col
                ) + cand_w
                if col > 0 and projected > max_w:
                    row += 1
                    col = 0
                used_col_max[col] = max(used_col_max.get(col, 0), bw)
                placed.append((w, row, col, bw))
                col += 1
            actual_cols = {}
            for _w, _r, cc, bw in placed:
                if bw > actual_cols.get(cc, 0):
                    actual_cols[cc] = bw
            if len(actual_cols) <= 1 or sum(actual_cols.values()) <= max_w:
                break
            widened = False
            for cc, aw in actual_cols.items():
                if aw > min_col_w.get(cc, 0) and any(_r > 0 and _c == cc and _bw == aw for _w, _r, _c, _bw in placed):
                    min_col_w[cc] = aw
                    widened = True
            if not widened:
                for cc, aw in actual_cols.items():
                    if aw > min_col_w.get(cc, 0):
                        min_col_w[cc] = aw
                        widened = True
                        break
            if not widened:
                break
        for w, r, c, _ in placed:
            w.grid(row=r, column=c, padx=2, pady=2, sticky='w')


def _norm_change_val(val):
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    return str(val or '').strip()


def compute_field_change_state(session_orig, saved_val, staged_val):
    """Return semantic change state from 3 session states (original at load, current saved, current staged)."""
    s0 = _norm_change_val(session_orig)
    sv = _norm_change_val(saved_val)
    st = _norm_change_val(staged_val)
    if st != sv:
        if not st and sv:
            return 'pending_removed'
        return 'pending_modified'
    if sv == s0:
        return 'unchanged'
    if not sv and s0:
        return 'saved_removed'
    return 'saved_modified'


def compute_genre_change_states(session_orig_tags, saved_tags, staged_tags):
    """Return per-genre semantic change map (casefolded key -> state) without altering unchanged blue/neutral styling."""
    s0 = {str(x).strip().casefold() for x in (session_orig_tags or []) if str(x).strip()}
    sv = {str(x).strip().casefold() for x in (saved_tags or []) if str(x).strip()}
    st = {str(x).strip().casefold() for x in (staged_tags or []) if str(x).strip()}
    out = {}
    for g in (s0 | sv | st):
        in_s0, in_sv, in_st = g in s0, g in sv, g in st
        if in_st and not in_sv:
            out[g] = 'pending_added'
        elif in_st and in_sv and not in_s0:
            out[g] = 'saved_added'
        elif (not in_st) and in_sv:
            out[g] = 'pending_removed'
        elif (not in_st) and (not in_sv) and in_s0:
            out[g] = 'saved_removed'
    return out


def _make_vresize_grip(parent, on_delta, on_reset=None, on_commit=None):
    """Compact, keyboard-accessible vertical resize handle for Genre and Description panels."""
    grip = tk.Frame(parent, height=7, cursor='sb_v_double_arrow', takefocus=True, relief='flat', bd=0)
    bar = tk.Frame(grip, height=2, width=44, bg='#9ca3af')
    bar.place(relx=0.5, rely=0.5, anchor='center')
    state = {'y': 0}

    def _press(ev):
        state['y'] = ev.y_root
        grip.focus_set()

    def _drag(ev):
        dy = ev.y_root - state['y']
        if dy:
            state['y'] = ev.y_root
            on_delta(dy)

    def _release(_ev):
        if on_commit:
            on_commit()

    def _key(ev, step):
        on_delta(step)
        if on_commit:
            on_commit()
        return 'break'

    for w in (grip, bar):
        w.bind('<ButtonPress-1>', _press)
        w.bind('<B1-Motion>', _drag)
        w.bind('<ButtonRelease-1>', _release)
        if on_reset:
            w.bind('<Double-Button-1>', lambda _e: (on_reset(), on_commit() if on_commit else None))
    grip.bind('<Up>', lambda e: _key(e, -16))
    grip.bind('<Down>', lambda e: _key(e, 16))
    return grip


class GenreSelector(ttk.Frame):
    """Wrapping, scrollable toggle-button genre selector with search, grouped/alphabetical view, favorites, and online suggestions."""

    def __init__(self, parent, catalog, on_change, on_suggest, on_accept_all, on_dismiss,
                 on_add_unmatched, on_map_unmatched=None, on_ignore_unmatched=None, get_auto_parents=None,
                 on_context_action=None):
        super().__init__(parent)
        self.catalog = catalog
        self.on_change = on_change
        self.on_add_unmatched = on_add_unmatched
        self.on_map_unmatched = on_map_unmatched
        self.on_ignore_unmatched = on_ignore_unmatched
        self.get_auto_parents = get_auto_parents or (lambda: False)
        self.on_context_action = on_context_action
        self.selected = []
        self.extra_known = []
        self.suggested = []
        self.unmatched = []
        self.change_states = {}  # casefold(genre) -> 'pending_added'|'saved_added'|'pending_removed'|'saved_removed'
        self._buttons = []
        self._last_width = 0
        self._palette = THEMES['light']

        # Top controls: responsive wrapping FlowBar (filter + view mode + Clear Selection + Suggest Genres)
        top = FlowBar(self)
        top.pack(fill='x', pady=(0, 2))
        self._top_bar = top
        self._top_filter_grp = ttk.Frame(top)
        ttk.Label(self._top_filter_grp, text='Filter:').pack(side='left')
        self.filter_var = tk.StringVar()
        self.filter_var.trace_add('write', lambda *_: self.render())
        ttk.Entry(self._top_filter_grp, textvariable=self.filter_var, width=12).pack(side='left', padx=(2, 2))
        self.view_var = tk.StringVar(value='Alphabetical')
        vcb = ttk.Combobox(top, textvariable=self.view_var, values=('Alphabetical', 'Grouped'), state='readonly', width=12)
        vcb.bind('<<ComboboxSelected>>', lambda e: self.render())
        self.clear_btn = ttk.Button(top, text='Clear Selection', command=self.clear_selection)
        self.suggest_btn = ttk.Button(top, text='Suggest Genres', command=on_suggest)
        self._top_items = [self._top_filter_grp, vcb, self.clear_btn, self.suggest_btn]
        top.set_items(self._top_items)

        # Suggestion status & actions bar (responsive wrapping FlowBar)
        self.sugg_bar = FlowBar(self)
        self.status_lbl = ttk.Label(self.sugg_bar, text='', style='Muted.TLabel')
        self.accept_btn = ttk.Button(self.sugg_bar, text='Accept All Suggestions', command=on_accept_all)
        self.dismiss_btn = ttk.Button(self.sugg_bar, text='Dismiss Suggestions', command=on_dismiss)
        self._sugg_items = [self.status_lbl, self.accept_btn, self.dismiss_btn]
        self.sugg_bar.set_items(self._sugg_items)

        # Scrollable wrapping pill area
        wrap = ttk.Frame(self, relief='sunken', borderwidth=1)
        wrap.pack(fill='both', expand=True)
        self.canvas = tk.Canvas(wrap, height=120, highlightthickness=0, background='#f7f7f7')
        self.canvas._is_pill_canvas = True
        sb = ttk.Scrollbar(wrap, orient='vertical', command=self.canvas.yview)
        self.inner = tk.Frame(self.canvas, background='#f7f7f7')
        self.inner._is_pill_inner = True
        self._win = self.canvas.create_window((0, 0), window=self.inner, anchor='nw')
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y')
        self.canvas.pack(side='left', fill='both', expand=True)
        self.canvas.bind('<Configure>', self._on_resize)
        self._on_height_commit = None

        def _resize_genre(dy):
            cur = self.get_canvas_height()
            self.set_canvas_height(cur + dy)

        self.resize_grip = _make_vresize_grip(
            self, _resize_genre, on_reset=lambda: self.set_canvas_height(120),
            on_commit=lambda: self._on_height_commit(self.get_canvas_height()) if self._on_height_commit else None,
        )
        self.resize_grip.pack(fill='x', pady=(1, 1))

        # Unmatched subjects bar (Add to Catalog, Map to Existing Genre, Ignore Permanently)
        self.unm_bar = ttk.Frame(self)
        ttk.Label(self.unm_bar, text='Unmatched:').pack(side='left')
        self.unm_var = tk.StringVar()
        self.unm_cb = ttk.Combobox(self.unm_bar, textvariable=self.unm_var, state='readonly', width=24)
        self.unm_cb.pack(side='left', padx=3)
        ttk.Button(self.unm_bar, text='Add to Catalog', command=self._add_unmatched).pack(side='left', padx=2)
        ttk.Button(self.unm_bar, text='Map to Genre…', command=self._map_unmatched).pack(side='left', padx=2)
        ttk.Button(self.unm_bar, text='Ignore', command=self._ignore_unmatched).pack(side='left', padx=2)

        # Custom genre entry
        bot = ttk.Frame(self)
        bot.pack(fill='x', pady=(3, 0))
        ttk.Label(bot, text='Add custom genre:').pack(side='left')
        self.add_var = tk.StringVar()
        ent = ttk.Entry(bot, textvariable=self.add_var)
        ent.pack(side='left', fill='x', expand=True, padx=4)
        ent.bind('<Return>', lambda e: self.add_custom())
        ttk.Button(bot, text='Add', width=6, command=self.add_custom).pack(side='left')

    def get_canvas_height(self):
        try:
            return max(64, min(480, int(float(self.canvas.cget('height')))))
        except Exception:
            return 120

    def set_canvas_height(self, px):
        h = max(64, min(480, int(round(px))))
        try:
            self.canvas.configure(height=h)
        except Exception:
            pass
        return h

    def _on_top_configure(self, event):
        self._top_bar._relayout(event.width)

    def _on_sugg_configure(self, event):
        self.sugg_bar._relayout(event.width)

    def reflow_bars(self):
        self._top_bar.reflow()
        if self.sugg_bar.winfo_ismapped():
            self.sugg_bar.reflow()

    def _uses_ttk_chips(self):
        try:
            active_theme = ttk.Style(self).theme_use()
        except tk.TclError:
            active_theme = ''
        parent_theme = _THEME_PARENTS.get(active_theme, active_theme or 'clam')
        return _genre_chip_uses_ttk(parent_theme)

    def apply_palette(self, pal):
        self._palette = pal
        self.canvas.configure(background=pal['canvas'])
        self.inner.configure(background=pal['canvas'])
        self.render()

    def _btn_style(self, state, change_state=None):
        return _genre_chip_colors(self._palette, state, change_state)

    def _open_genre_menu(self, genre_name, ev=None):
        if not self.on_context_action:
            return
        in_catalog = self.catalog.resolve(genre_name) is not None and genre_name.casefold() in {g.casefold() for g in self.catalog.genres}
        is_sel = genre_name.casefold() in {s.casefold() for s in self.selected}
        pal = self._palette
        m = tk.Menu(self, tearoff=0, bg=pal.get('bg', '#ffffff'), fg=pal.get('fg', '#111111'))
        if is_sel:
            m.add_command(label='Remove from current book', command=lambda: self.on_context_action('remove_book', genre_name))
        else:
            m.add_command(label='Add to current book', command=lambda: self.on_context_action('add_book', genre_name))
        m.add_command(label='Copy genre name', command=lambda: self.on_context_action('copy', genre_name))
        m.add_separator()
        m.add_command(label='Rename genre (catalog)…', state='normal' if in_catalog else 'disabled',
                      command=lambda: self.on_context_action('rename', genre_name))
        m.add_command(label='Merge with another genre (catalog)…', state='normal' if in_catalog else 'disabled',
                      command=lambda: self.on_context_action('merge', genre_name))
        m.add_command(label='Change parent genre (catalog)…', state='normal' if in_catalog else 'disabled',
                      command=lambda: self.on_context_action('parent', genre_name))
        m.add_separator()
        m.add_command(label='Delete from genre catalog…', state='normal' if in_catalog else 'disabled',
                      command=lambda: self.on_context_action('delete', genre_name))
        try:
            rx = ev.x_root if ev is not None and getattr(ev, 'x_root', 0) else self.winfo_pointerx()
            ry = ev.y_root if ev is not None and getattr(ev, 'y_root', 0) else self.winfo_pointery()
            m.tk_popup(rx, ry)
        finally:
            try:
                m.grab_release()
            except Exception:
                pass

    def set_state(self, selected, extra_known=None, suggested=None, unmatched=None, status='', busy=False):
        self.selected = list(selected or [])
        self.extra_known = list(extra_known or [])
        self.suggested = list(suggested or [])
        self.unmatched = list(unmatched or [])
        self.suggest_btn.config(state='disabled' if busy else 'normal')
        self._update_bars(status)
        self.render()

    def _update_bars(self, status):
        if status or self.suggested or self.unmatched:
            self.status_lbl.config(text=status)
            self.status_lbl._wrap_visible = bool(status)
            self.accept_btn._wrap_visible = bool(self.suggested)
            self.dismiss_btn._wrap_visible = bool(self.suggested or self.unmatched)
            if not self.sugg_bar.winfo_ismapped():
                self.sugg_bar.pack(fill='x', pady=(0, 2), before=self.canvas.master)
            _relayout_row_widgets(self._sugg_items, self.sugg_bar.winfo_width() or self.winfo_width() or 480)
        else:
            self.sugg_bar.pack_forget()
        if self.unmatched:
            self.unm_cb.config(values=self.unmatched)
            if self.unm_var.get() not in self.unmatched:
                self.unm_var.set(self.unmatched[0])
            if not self.unm_bar.winfo_ismapped():
                self.unm_bar.pack(fill='x', pady=(3, 0), after=self.canvas.master)
        else:
            self.unm_bar.pack_forget()

    def _all_genres(self):
        seen, out = set(), []
        for g in list(self.catalog.genres) + list(self.extra_known) + list(self.selected) + list(self.suggested):
            s = g.strip()
            if s and s.casefold() not in seen:
                seen.add(s.casefold())
                out.append(s)
        return sorted(out, key=lambda x: x.casefold())

    def _ordered_genres(self, genres):
        if self.view_var.get() != 'Grouped':
            return genres
        favs = [g for g in genres if self.catalog.is_favorite(g)]
        fav_cf = {g.casefold() for g in favs}
        roots = [g for g in genres if g.casefold() not in fav_cf and not self.catalog.get_parents(g)]
        children_by_parent = {}
        for g in genres:
            if g.casefold() in fav_cf:
                continue
            ps = self.catalog.get_parents(g)
            if ps:
                children_by_parent.setdefault(ps[0].casefold(), []).append(g)
        out, seen = [], set()
        for g in favs:
            out.append(g); seen.add(g.casefold())
        for r in roots:
            if r.casefold() not in seen:
                out.append(r); seen.add(r.casefold())
            for ch in children_by_parent.get(r.casefold(), []):
                if ch.casefold() not in seen:
                    out.append(ch); seen.add(ch.casefold())
        for g in genres:
            if g.casefold() not in seen:
                out.append(g); seen.add(g.casefold())
        return out

    def render(self):
        focused_genre = None
        try:
            cur_f = self.focus_get()
            if cur_f is not None and str(cur_f).startswith(str(self.inner)):
                focused_genre = getattr(cur_f, '_genre_name', None)
        except Exception:
            pass
        for w in self.inner.winfo_children():
            w.destroy()
        self._buttons = []
        flt = self.filter_var.get().strip().casefold()
        sel_cf = {s.casefold() for s in self.selected}
        sug_cf = {s.casefold() for s in self.suggested}
        items = self._ordered_genres(self._all_genres())
        use_ttk = self._uses_ttk_chips()
        restore_btn = None
        for g in items:
            if flt and flt not in g.casefold():
                continue
            gcf = g.casefold()
            state = 'selected' if gcf in sel_cf else 'suggested' if gcf in sug_cf else 'unselected'
            chg = self.change_states.get(gcf)
            chg_sym = {'pending_added': '● ', 'saved_added': '✓ ', 'pending_removed': '− ', 'saved_removed': '✕ '}.get(chg, '')
            prefix = chg_sym + ('★ ' if self.catalog.is_favorite(g) else ('↳ ' if self.view_var.get() == 'Grouped' and self.catalog.get_parents(g) else ''))
            if use_ttk:
                btn = ttk.Button(
                    self.inner, text=prefix + g, cursor='hand2',
                    style=_genre_style_name(state, chg),
                    command=lambda name=g: self._toggle(name),
                )
            else:
                btn = tk.Button(self.inner, text=prefix + g, relief='raised', borderwidth=1, padx=6, pady=1, cursor='hand2',
                                font='TkDefaultFont', command=lambda name=g: self._toggle(name), **self._btn_style(state, chg))
            btn._genre_name = g
            btn._genre_state = state
            btn._genre_change_state = chg

            def _on_ret(_e, w=btn):
                try:
                    is_dis = ('disabled' in w.state()) if isinstance(w, ttk.Button) else (str(w.cget('state')) == 'disabled')
                except tk.TclError:
                    is_dis = True
                if not is_dis:
                    w.invoke()
                return 'break'

            def _on_ctx(e, name=g):
                self._open_genre_menu(name, e)
                return 'break'

            btn.bind('<Return>', _on_ret)
            btn.bind('<Button-3>', _on_ctx)
            if sys.platform == 'darwin':
                btn.bind('<Button-2>', _on_ctx)
                btn.bind('<Control-Button-1>', _on_ctx)
            btn.bind('<Menu>', _on_ctx)
            btn.bind('<Shift-F10>', _on_ctx)
            self._buttons.append(btn)
            if focused_genre and g.casefold() == focused_genre.casefold():
                restore_btn = btn
        self._layout_buttons(self.canvas.winfo_width() or 480)
        if restore_btn is not None and restore_btn.winfo_exists():
            restore_btn.focus_set()

    def _on_resize(self, e):
        if abs(e.width - self._last_width) > 4:
            self._last_width = e.width
            self._layout_buttons(e.width)

    def _layout_buttons(self, width):
        max_w = max(width - 10, 160)
        x, y, row_h = 4, 4, 0
        for btn in self._buttons:
            bw, bh = btn.winfo_reqwidth() + 4, btn.winfo_reqheight() + 4
            if x > 4 and x + bw > max_w:
                x, y, row_h = 4, y + row_h + 2, 0
            btn.place(x=x, y=y)
            x += bw
            row_h = max(row_h, bh)
        total_h = y + row_h + 6 if self._buttons else 30
        self.inner.configure(width=max_w, height=total_h)
        self.canvas.itemconfigure(self._win, width=max_w, height=total_h)
        self.canvas.configure(scrollregion=(0, 0, max_w, total_h))

    def _toggle(self, name):
        cf = name.casefold()
        if any(s.casefold() == cf for s in self.selected):
            self.selected = [s for s in self.selected if s.casefold() != cf]
        else:
            self.selected.append(name)
            self.catalog.mark_recent(name)
            if self.get_auto_parents():
                self.selected = self.catalog.expand_with_parents(self.selected)
            sel_cf = {s.casefold() for s in self.selected}
            self.suggested = [s for s in self.suggested if s.casefold() not in sel_cf]
        self.on_change(list(self.selected), list(self.suggested))

    def clear_selection(self):
        if self.selected:
            self.selected = []
            self.on_change([], list(self.suggested))

    def add_custom(self):
        val = self.add_var.get().strip()
        if not val:
            return
        try:
            canon, _ = self.catalog.add_genre(val)
        except (ValueError, OSError) as e:
            messagebox.showerror('Genre error', str(e))
            return
        self.add_var.set('')
        if not any(s.casefold() == canon.casefold() for s in self.selected):
            self.selected.append(canon)
        self.catalog.mark_recent(canon)
        if self.get_auto_parents():
            self.selected = self.catalog.expand_with_parents(self.selected)
        self.suggested = [s for s in self.suggested if s.casefold() != canon.casefold()]
        self.on_change(list(self.selected), list(self.suggested))

    def _add_unmatched(self):
        val = self.unm_var.get().strip()
        if val:
            self.on_add_unmatched(val)

    def _map_unmatched(self):
        val = self.unm_var.get().strip()
        if val and self.on_map_unmatched:
            self.on_map_unmatched(val)

    def _ignore_unmatched(self):
        val = self.unm_var.get().strip()
        if val and self.on_ignore_unmatched:
            self.on_ignore_unmatched(val)


class App(tk.Tk):
    def __init__(self, catalog=None, cred_store=None, cache=None, skip_wizard=False):
        super().__init__()
        # Keep window hidden while menus, theme, and icons are attached so Windows Shell
        # maps the final TkTopLevel HWND with our custom icon instead of the default Tk feather.
        self.withdraw()
        self.title(f'{APP_NAME} {APP_VERSION}')
        self.settings = load_settings()
        self.catalog = catalog or GenreCatalog()
        self.cred_store = cred_store or CredentialStore(mode=self.settings.get('credential_mode', 'session'))
        if self.cred_store.migrate_legacy_settings(self.settings):
            save_settings(self.settings)
        self.settings['credential_mode'] = self.cred_store.mode
        self.cache = cache if cache is not None else MetadataCache(cache_dir())
        self.provider = ProviderManager(self.settings, cred_store=self.cred_store, cache=self.cache)
        self.history = batch.HistoryStack(limit=60)
        self.clipboard_meta = None
        self.closing = threading.Event()
        self.auth_cancel = threading.Event()
        self._ui_q = queue.Queue()
        self._failed_unlocks = 0
        self._icon_photo = None
        self._icon_ico_path = None
        self._win_hicon_sm = None
        self._win_hicon_lg = None
        self._open_dialogs = []
        self._layout_initialized = False
        self._user_moved_sash = False
        self._aux_controls = {}
        self._op_busy = False
        self._op_cancel = threading.Event()
        self._op_label = ''
        self._op_total = 0
        self._op_indeterminate = False
        self.minsize(780, 520)
        self.geometry(clamp_geometry(self.settings['geometry'], self.winfo_screenwidth(), self.winfo_screenheight()))
        self.books, self.book_order, self.cur = {}, [], None
        self.loading, self.undo_snap, self.photo = False, None, None
        self.sugg = {}
        self.ids = itertools.count()
        self.keep = {k: tk.BooleanVar(value=self.settings['keep'].get(k, True)) for k in KEYS}
        self.vars, self.widgets, self.kinds, self.shown, self.prov_lbls = {}, {}, {}, {}, {}
        self.field_lbls, self._default_field_labels, self._field_rows = {}, {}, {}
        self.change_badges = {}
        self.desc_mode = tk.StringVar(value='Plain Text')
        self.book_filter = tk.StringVar(value=BOOK_FILTERS[0])
        self.search_var = tk.StringVar()
        self.status_var = tk.StringVar(value='Ready')
        self.custom_filter_books = None
        self.custom_filter_label = ''
        self.sort_col = self.settings.get('sort_col')
        self.sort_rev = bool(self.settings.get('sort_rev', False))
        self._dup_cache = set()
        self._theme_logged_once = False
        self._mac_post_map_theme_synced = False
        self._mac_appearance_after = None
        self._bootstrap_ttk_theme()
        self.build_menus()
        self.build()
        self._bind_shortcuts()
        self._update_empty_overlay()
        attach_scoped_wheel(self)
        self.apply_theme()
        if sys.platform == 'darwin':
            def _on_mac_appearance(_ev=None):
                if getattr(self, '_mac_appearance_after', None) is not None or not self._ui_alive():
                    return
                def _reapply():
                    self._mac_appearance_after = None
                    if self._ui_alive():
                        self.apply_theme(force_reapply=True)
                self._mac_appearance_after = self.after_idle(_reapply)
            self.bind('<<LightAqua>>', _on_mac_appearance, add='+')
            self.bind('<<DarkAqua>>', _on_mac_appearance, add='+')
        self._load_icon()
        self.deiconify()
        if self.settings.get('window_maximized'):
            try:
                if sys.platform == 'win32':
                    self.state('zoomed')
                else:
                    self.attributes('-zoomed', True)
            except tk.TclError:
                pass
        self._sync_win32_icons(self)
        if sys.platform == 'win32':
            _apply_windows_dark_titlebar(self, self._resolved_theme() == 'dark')

        def _on_root_map(ev):
            if ev.widget is not self:
                return
            if sys.platform == 'win32':
                self._sync_win32_icons(self)
                _apply_windows_dark_titlebar(self, self._resolved_theme() == 'dark')
            elif sys.platform == 'darwin' and not getattr(self, '_mac_post_map_theme_synced', False):
                self._mac_post_map_theme_synced = True
                self.after_idle(lambda: self.apply_theme(force_reapply=True) if self._ui_alive() else None)
            if not self._layout_initialized:
                self._restore_layout_prefs()

        self.bind('<Map>', _on_root_map, add='+')
        self.after_idle(lambda: self._sync_win32_icons(self))
        self.after_idle(self._restore_layout_prefs)
        self.after(120, self._restore_layout_prefs)
        self.protocol('WM_DELETE_WINDOW', self.on_close)
        self._drain_after_id = self.after(30, self._drain_queue)
        if self.catalog.corrupt:
            self.after(200, lambda: messagebox.showwarning('Genre catalog warning', self.catalog.error))
        if not skip_wizard:
            if self.settings.get('credential_unlock') == 'on_startup' and self.cred_store.is_locked:
                self.after(250, lambda: self.prompt_unlock(reason='Unlock stored API credentials on startup.'))
            elif not self.settings.get('setup_wizard_seen'):
                self.after(300, self.setup_wizard_dialog)

    def _load_icon(self):
        bases = [resource_base_dir() / 'assets', app_base_dir() / 'assets', Path(__file__).resolve().parent / 'assets']
        for base in bases:
            ico, png = base / 'app_icon.ico', base / 'app_icon.png'
            if sys.platform == 'win32' and ico.exists() and self._icon_ico_path is None:
                try:
                    self._icon_ico_path = str(ico)
                    self._win_hicon_sm, self._win_hicon_lg = _load_win32_hicons(self._icon_ico_path)
                    self.iconbitmap(self._icon_ico_path)
                    self.iconbitmap(default=self._icon_ico_path)
                    _apply_win32_window_icons(self, self._win_hicon_sm, self._win_hicon_lg)
                except Exception as e:
                    _LOG.warning('Could not load ICO window icon (%s): %s', ico, e)
            if png.exists() and self._icon_photo is None:
                try:
                    self._icon_photo = tk.PhotoImage(file=str(png))
                    if sys.platform != 'win32' or self._icon_ico_path is None:
                        self.iconphoto(True, self._icon_photo)
                except Exception as e:
                    _LOG.warning('Could not load PNG window icon (%s): %s', png, e)

    def _sync_win32_icons(self, win):
        if sys.platform == 'win32' and (self._win_hicon_sm or self._win_hicon_lg):
            try:
                if win.winfo_exists():
                    _apply_win32_window_icons(win, self._win_hicon_sm, self._win_hicon_lg)
            except tk.TclError:
                pass

    def _apply_window_icon(self, win):
        if sys.platform == 'win32' and self._icon_ico_path:
            try:
                win.iconbitmap(self._icon_ico_path)
                self._sync_win32_icons(win)
                return
            except tk.TclError:
                pass
        if self._icon_photo is not None:
            try:
                win.iconphoto(False, self._icon_photo)
            except tk.TclError:
                pass

    def create_dialog(self, title, w=None, h=None, parent=None, modal=False, resizable=True):
        """Centralized themed Toplevel factory ensuring consistent light/dark palette, icon, and DWM title bar."""
        owner = parent or self
        d = tk.Toplevel(owner)
        d.title(title)
        if w is not None and h is not None:
            fit_dialog_geometry(d, w, h)
        d.transient(owner)
        if not resizable:
            d.resizable(False, False)
        pal = getattr(self, '_palette', THEMES['light'])
        d.configure(background=pal['bg'])
        self._apply_window_icon(d)
        attach_scoped_wheel(d)
        self._open_dialogs.append(d)

        def _cleanup(ev, win=d):
            if ev.widget is win and win in self._open_dialogs:
                self._open_dialogs.remove(win)
        d.bind('<Destroy>', _cleanup, add='+')

        def _sync_theme():
            if d.winfo_exists():
                cur_pal = getattr(self, '_palette', THEMES['light'])
                apply_widget_palette(d, cur_pal)
                if not getattr(d, '_skip_auto_fit', False):
                    fit_dialog_geometry(d, w, h, parent=owner)
                if sys.platform == 'win32':
                    _apply_windows_dark_titlebar(d, self._resolved_theme() == 'dark')
                    self._sync_win32_icons(d)
        d.after_idle(_sync_theme)
        if modal:
            d.grab_set()
        return d

    def _bind_shortcuts(self):
        mod = 'Command' if sys.platform == 'darwin' else 'Control'
        self.bind(f'<{mod}-o>', lambda e: self.add_files())
        self.bind(f'<{mod}-s>', lambda e: self.save_current())
        self.bind(f'<{mod}-S>', lambda e: self.save_all())
        self.bind(f'<{mod}-f>', lambda e: self.focus_search())
        self.bind(f'<{mod}-Left>', lambda e: self.nav(-1))
        self.bind(f'<{mod}-Right>', lambda e: self.nav(1))
        self.bind('<Alt-Left>', lambda e: self.nav(-1))
        self.bind('<Alt-Right>', lambda e: self.nav(1))
        # Only intercept Undo/Redo when focus is not inside an editable Entry/Text widget
        def _maybe_undo(e):
            if not isinstance(self.focus_get(), (tk.Entry, ttk.Entry, tk.Text)):
                self.undo_action()
                return 'break'
        def _maybe_redo(e):
            if not isinstance(self.focus_get(), (tk.Entry, ttk.Entry, tk.Text)):
                self.redo_action()
                return 'break'
        self.bind(f'<{mod}-z>', _maybe_undo)
        self.bind(f'<{mod}-Z>', _maybe_redo)
        if sys.platform != 'darwin':
            self.bind('<Control-y>', _maybe_redo)

    def _update_empty_overlay(self):
        lbl = getattr(self, 'empty_lbl', None)
        if lbl is None:
            return
        if not self.books:
            lbl.config(text='No books loaded.\n\nClick Add Files or Add Folder to get started.')
            lbl.place(relx=0.5, rely=0.5, anchor='center', relwidth=0.88, relheight=0.45)
        else:
            lbl.place_forget()

    def focus_search(self):
        self.search_entry.focus_set()
        self.search_entry.select_range(0, 'end')

    def undo_action(self):
        lbl = self.history.undo()
        if lbl:
            self.refresh_all()
            self.status_var.set(f'Undid: {lbl}')

    def redo_action(self):
        lbl = self.history.redo()
        if lbl:
            self.refresh_all()
            self.status_var.set(f'Redid: {lbl}')

    def _dpi_scale(self):
        try:
            # Tk default scaling is 96/72 = 1.3333 at 100% DPI
            return max(1.0, float(self.tk.call('tk', 'scaling')) / (96.0 / 72.0))
        except Exception:
            return 1.0

    def _on_pw_configure(self, event=None):
        if not self._layout_initialized and not self._user_moved_sash:
            pw_w = (event.width if event is not None else 0) or (self.pw.winfo_width() if hasattr(self, 'pw') else 0)
            if pw_w >= 400:
                self._apply_sash_position(pw_w, saved_sash=self.settings.get('pane_sash', 0))
                self._layout_initialized = True

    def _apply_sash_position(self, pw_w, saved_sash=0):
        pos = compute_sash_position(pw_w, saved_sash=saved_sash, dpi_scale=self._dpi_scale())
        try:
            self.pw.sashpos(0, pos)
        except tk.TclError:
            pass
        return pos

    def _restore_layout_prefs(self):
        if not self._ui_alive() or not hasattr(self, 'pw') or self._user_moved_sash or getattr(self, '_restoring_layout', False):
            return
        self._restoring_layout = True
        try:
            self.update_idletasks()
            pw_w = self.pw.winfo_width()
            if pw_w < 400:
                pw_w = max(self.winfo_width() - 12, 780)
            self._apply_sash_position(pw_w, saved_sash=self.settings.get('pane_sash', 0))
            if self.pw.winfo_width() >= 400:
                self._layout_initialized = True
        finally:
            self._restoring_layout = False

    def reset_layout(self):
        """Restore sensible default book-list sash width, column widths, and sorting."""
        self._user_moved_sash = False
        self._layout_initialized = True
        self.settings['pane_sash'] = 0
        self.settings['tree_col_widths'] = {'mod': 26, 'fmt': 46, 'title': 175, 'author': 125}
        self.settings['genre_height'] = 120
        self.settings['desc_height'] = 5
        if hasattr(self, 'genre_sel'):
            self.genre_sel.set_canvas_height(120)
        if 'description' in getattr(self, 'widgets', {}):
            try:
                self.widgets['description'].configure(height=5)
            except tk.TclError:
                pass
        em.save_settings(self.settings)
        self.sort_col = None
        self.sort_rev = False
        for c, dw in (('mod', 26), ('fmt', 46), ('title', 175), ('author', 125)):
            try:
                self.tree.column(c, width=dw)
            except tk.TclError:
                pass
        pw_w = self.pw.winfo_width() if hasattr(self, 'pw') else 0
        if pw_w < 400:
            pw_w = max(self.winfo_width() - 12, 780)
        self._apply_sash_position(pw_w, saved_sash=0)
        self.status_var.set('Layout reset to defaults.')

    def _resolved_theme(self):
        pref = self.settings.get('theme', 'system')
        if pref in ('light', 'dark'):
            return pref
        return detect_system_theme()

    def _activate_ttk_theme(self, style, theme_name, *, force_reapply=False):
        try:
            current = style.theme_use()
        except tk.TclError as exc:
            _LOG.warning('Could not query active ttk theme before switching to %s: %s', theme_name, exc)
            current = ''
        need_bounce = bool(force_reapply) or (sys.platform == 'darwin' and current == theme_name)
        if need_bounce and 'clam' in style.theme_names():
            try:
                style.theme_use('clam')
            except tk.TclError as exc:
                _LOG.warning('Could not transition ttk theme via clam before %s: %s', theme_name, exc)
        try:
            style.theme_use(theme_name)
        except tk.TclError as exc:
            _LOG.warning('Could not activate ttk theme %s (%s); falling back to clam', theme_name, exc)
            try:
                style.theme_use('clam')
            except tk.TclError as fallback_exc:
                _LOG.warning('Fallback ttk theme clam also failed: %s', fallback_exc)
        try:
            return style.theme_use()
        except tk.TclError:
            return ''

    def _bootstrap_ttk_theme(self):
        """Activate app ttk theme before any widget is constructed so macOS widgets never start under aqua."""
        mode = self._resolved_theme()
        pal = THEMES[mode]
        self._palette = pal
        style = ensure_app_themes(self)
        theme_name = 'epub-dark' if mode == 'dark' else 'epub-light'
        self._activate_ttk_theme(style, theme_name, force_reapply=False)
        try:
            metrics = compute_treeview_metrics(self, 'Treeview')
            _configure_theme_styles(style, pal, metrics)
        except tk.TclError as exc:
            _LOG.warning('Could not pre-configure ttk theme styles for %s: %s', theme_name, exc)

    def apply_theme(self, *, force_reapply=False):
        mode = self._resolved_theme()
        pal = THEMES[mode]
        self._palette = pal
        style = ensure_app_themes(self)
        theme_name = 'epub-dark' if mode == 'dark' else 'epub-light'
        active_ttk = self._activate_ttk_theme(style, theme_name, force_reapply=force_reapply)
        parent = _THEME_PARENTS.get(active_ttk, _THEME_PARENTS.get(theme_name, 'unknown'))
        pref = self.settings.get('theme', 'system')
        if not getattr(self, '_theme_logged_once', False):
            self._theme_logged_once = True
            _LOG.info('Active theme: mode=%s pref=%s ttk=%s parent=%s', mode, pref, active_ttk or 'unknown', parent)
        else:
            _LOG.debug('Active theme: mode=%s pref=%s ttk=%s parent=%s', mode, pref, active_ttk or 'unknown', parent)
        metrics = compute_treeview_metrics(self, 'Treeview')
        _configure_theme_styles(style, pal, metrics)
        # Ensure Combobox dropdown listboxes inherit light/dark theme colors
        self.option_add('*TCombobox*Listbox.background', pal['field_bg'])
        self.option_add('*TCombobox*Listbox.foreground', pal['field_fg'])
        self.option_add('*TCombobox*Listbox.selectBackground', pal['sel_bg'])
        self.option_add('*TCombobox*Listbox.selectForeground', pal['sel_fg'])
        apply_widget_palette(self, pal)
        for m in getattr(self, '_menu_widgets', ()):
            apply_widget_palette(m, pal)
        _apply_windows_dark_titlebar(self, mode == 'dark')
        for dlg in list(getattr(self, '_open_dialogs', ())):
            try:
                if dlg.winfo_exists():
                    apply_widget_palette(dlg, pal)
                    _apply_windows_dark_titlebar(dlg, mode == 'dark')
            except tk.TclError:
                pass
        if hasattr(self, 'mode_lbl'):
            try:
                self.mode_lbl.configure(foreground=pal['muted'])
            except tk.TclError:
                pass
        if hasattr(self, 'custom_flt_lbl'):
            try:
                self.custom_flt_lbl.configure(foreground=pal['accent'])
            except tk.TclError:
                pass
        if hasattr(self, 'fmt_banner'):
            try:
                self.fmt_banner.configure(foreground=pal['warn_fg'])
            except tk.TclError:
                pass
        if hasattr(self, 'empty_lbl'):
            try:
                self.empty_lbl.configure(background=pal['field_bg'], foreground=pal['muted'])
            except tk.TclError:
                pass
        if hasattr(self, 'genre_sel'):
            self.genre_sel.apply_palette(pal)
            self.genre_sel.reflow_bars()
        for bar_attr in ('_actions_bar', '_author_sort_bar'):
            bar = getattr(self, bar_attr, None)
            if bar is not None and hasattr(bar, 'reflow'):
                bar.reflow()
        if hasattr(self, 'change_badges'):
            self._update_change_indicators()
        if self.cur:
            self._update_provenance(self.cur)

    def build_menus(self):
        acc = 'Cmd' if sys.platform == 'darwin' else 'Ctrl'
        use_themed_bar = (sys.platform == 'win32')
        if use_themed_bar:
            self.menubar_frame = ttk.Frame(self, style='Menubar.TFrame')
            self.menubar_frame.pack(side='top', fill='x')
            self.menubar_sep = ttk.Separator(self, orient='horizontal')
            self.menubar_sep.pack(side='top', fill='x')
            self._menu_buttons = []
            parent_for_menus = self.menubar_frame
        else:
            mb = tk.Menu(self)
            self.config(menu=mb)
            self.menubar_frame = None
            self._menu_buttons = []
            parent_for_menus = mb

        m_file = tk.Menu(parent_for_menus, tearoff=0)
        m_file.add_command(label='Add Files (EPUB / PDF / FB2 / CBZ / CBT / CB7 / CBR)…', accelerator=f'{acc}+O', command=self.add_files)
        m_file.add_command(label='Add Folder…', command=self.add_folder)
        self.recent_menu = tk.Menu(m_file, tearoff=0)
        m_file.add_cascade(label='Recent Folders', menu=self.recent_menu)
        m_file.add_command(label='Remove Selected', command=self.remove_sel)
        m_file.add_separator()
        m_file.add_command(label='Save Current', accelerator=f'{acc}+S', command=self.save_current)
        m_file.add_command(label='Save All', accelerator=f'{acc}+Shift+S', command=self.save_all)
        m_file.add_command(label='Save As (Convert Copy)…', command=lambda: dialogs.open_convert_archive_dialog(self, [self.cur] if self.cur else None, save_as_mode=True))
        m_file.add_command(label='Review All Staged Changes…', command=lambda: dialogs.open_review_all_changes(self))
        m_file.add_separator()
        m_file.add_command(label='Settings…', command=self.settings_dialog)
        m_file.add_command(label='Configure EPUBCheck…', command=lambda: dialogs.open_epubcheck_setup(self))
        m_file.add_command(label='Export / Import Settings…', command=lambda: dialogs.open_export_import_settings(self))
        m_file.add_separator()
        m_file.add_command(label='Lock Credentials', command=self.lock_credentials)
        m_file.add_command(label='Unlock Credentials…', command=self.prompt_unlock)
        m_file.add_separator()
        m_file.add_command(label='Quit', command=self.on_close)

        m_edit = tk.Menu(parent_for_menus, tearoff=0)
        m_edit.add_command(label='Undo', accelerator=f'{acc}+Z', command=self.undo_action)
        m_edit.add_command(label='Redo', accelerator=f'{acc}+Shift+Z', command=self.redo_action)
        m_edit.add_separator()
        m_edit.add_command(label='Copy Metadata…', command=lambda: dialogs.open_copy_metadata(self))
        m_edit.add_command(label='Paste Metadata…', command=lambda: dialogs.open_paste_metadata(self))
        m_edit.add_separator()
        m_edit.add_command(label='Reset Current Book Changes', command=self.reset_cur)

        m_meta = tk.Menu(parent_for_menus, tearoff=0)
        m_meta.add_command(label='Fetch Metadata (Current Book)', command=self.fetch_metadata)
        m_meta.add_command(label='Suggest Genres (Current Book)', command=self.suggest_genres)
        m_meta.add_command(label='Manual Search…', command=lambda: dialogs.open_manual_search(self, self.cur) if self.cur else None)
        m_meta.add_command(label='Review Online Changes…', command=lambda: dialogs.open_review_online(self, self.cur) if self.cur else None)
        m_meta.add_separator()
        m_meta.add_command(label='Find Covers (Cover Browser)…', command=lambda: dialogs.open_cover_browser(self, self.cur) if self.cur else None)
        m_meta.add_command(label='Batch Metadata Lookup…', command=lambda: dialogs.open_extended_batch_lookup(self))
        m_meta.add_separator()
        m_meta.add_command(label='Metadata Audit…', command=lambda: dialogs.open_audit_dialog(self))
        m_meta.add_command(label='Normalize Metadata…', command=lambda: dialogs.open_normalize_metadata(self))
        m_meta.add_command(label='Collection Consistency Analysis…', command=lambda: dialogs.open_collection_consistency(self))
        m_meta.add_command(label='Detect Duplicate Books…', command=lambda: dialogs.open_duplicates_dialog(self))
        m_meta.add_separator()
        m_meta.add_command(label='Cleanup Profiles…', command=lambda: dialogs.open_cleanup_profiles(self))

        m_doc = tk.Menu(parent_for_menus, tearoff=0)
        m_doc.add_command(label='Document Preview…', command=lambda: __import__('preview_widget').open_document_preview(self, self.cur) if self.cur else None)
        m_doc.add_separator()
        m_doc.add_command(label='Appearance Editor (EPUB)…', command=lambda: __import__('appearance_dialog').open_appearance_editor(self, self.cur) if self.cur else None)
        m_doc.add_command(label='Advanced Content Editor (EPUB)…', command=lambda: __import__('workspace_dialogs').open_content_editor_dialog(self, self.cur) if self.cur else None)
        m_doc.add_command(label='Content Cleanup (EPUB)…', command=lambda: dialogs.open_content_cleanup(self))
        m_doc.add_separator()
        m_doc.add_command(label='Validate Documents…', command=lambda: dialogs.open_validate_documents(self))
        m_doc.add_command(label='EPUB Repair…', command=lambda: __import__('workspace_dialogs').open_epub_repair_dialog(self, self.cur) if self.cur else None)
        m_doc.add_command(label='Optimize Images & Resources (EPUB)…', command=lambda: __import__('workspace_dialogs').open_image_optimizer_dialog(self, self.cur) if self.cur else None)
        m_doc.add_command(label='Modernize EPUB 2 to EPUB 3…', command=lambda: __import__('workspace_dialogs').open_epub_modernizer_dialog(self, self.cur) if self.cur else None)
        m_doc.add_separator()
        m_doc.add_command(label='Convert Archive (CBZ / CBT)…', command=lambda: dialogs.open_convert_archive_dialog(self))
        m_doc.add_command(label='Restore Backup…', command=lambda: dialogs.open_restore_backup(self))

        m_batch = tk.Menu(parent_for_menus, tearoff=0)
        m_batch.add_command(label='Batch Processing Profiles…', command=lambda: __import__('batch_profile_dialog').open_batch_profiles_dialog(self))
        m_batch.add_command(label='Batch Edit Rules…', command=self.batch_dialog)
        m_batch.add_command(label='Smart Batch Workflows…', command=lambda: dialogs.open_smart_batch_dialog(self))
        m_batch.add_command(label='Rename Files…', command=self.rename_dialog)

        m_view = tk.Menu(parent_for_menus, tearoff=0)
        for th, lbl in (('system', 'System Theme'), ('light', 'Light Mode'), ('dark', 'Dark Mode')):
            m_view.add_command(label=lbl, command=lambda t=th: (self.settings.__setitem__('theme', t), self.apply_theme()))
        m_view.add_separator()
        m_view.add_command(label='Reset Layout', command=self.reset_layout)

        m_help = tk.Menu(parent_for_menus, tearoff=0)
        for topic in dialogs.HELP_TOPICS:
            m_help.add_command(label=topic, command=lambda t=topic: dialogs.open_help_topic(self, t))
        m_help.add_separator()
        m_help.add_command(label='Provider Setup Wizard…', command=self.setup_wizard_dialog)
        m_help.add_command(label='Check for Updates…', command=lambda: dialogs.open_check_updates(self))
        m_help.add_command(label='Diagnostics…', command=lambda: dialogs.open_diagnostics(self))
        m_help.add_command(label=f'About {APP_NAME}…', command=lambda: dialogs.open_about(self))

        top_menus = [
            ('File', 'f', m_file), ('Edit', 'e', m_edit), ('Metadata', 'm', m_meta),
            ('Document', 'd', m_doc), ('Batch', 'b', m_batch), ('View', 'v', m_view), ('Help', 'h', m_help),
        ]
        self._top_menu_specs = list(top_menus)
        self._menu_widgets = [m for _, _, m in top_menus] + [self.recent_menu]
        self._refresh_recent_menu()
        self._menubar_open_idx = None
        self._menubar_hover_after = None
        self._themed_popup = None
        self._themed_sub_popup = None
        if use_themed_bar:
            def _cancel_hover_open():
                if self._menubar_hover_after is not None:
                    try:
                        self.after_cancel(self._menubar_hover_after)
                    except Exception:
                        pass
                    self._menubar_hover_after = None

            def _destroy_sub_popup():
                sub = self._themed_sub_popup
                self._themed_sub_popup = None
                if sub is not None:
                    try:
                        if sub.winfo_exists():
                            sub.destroy()
                    except tk.TclError:
                        pass

            def _close_themed_menu(_ev=None):
                _cancel_hover_open()
                _destroy_sub_popup()
                pop = self._themed_popup
                self._themed_popup = None
                self._menubar_open_idx = None
                if pop is not None:
                    try:
                        if pop.winfo_exists():
                            pop.destroy()
                    except tk.TclError:
                        pass
                for b in self._menu_buttons:
                    try:
                        b.state(['!pressed', '!active'])
                    except tk.TclError:
                        pass

            def _monitor_work_area(px, py):
                """Return (left, top, right, bottom) of the monitor containing (px, py) for multi-monitor support."""
                sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
                if sys.platform == 'win32':
                    try:
                        class _POINT(ctypes.Structure):
                            _fields_ = [('x', ctypes.c_long), ('y', ctypes.c_long)]
                        class _RECT(ctypes.Structure):
                            _fields_ = [('left', ctypes.c_long), ('top', ctypes.c_long),
                                        ('right', ctypes.c_long), ('bottom', ctypes.c_long)]
                        class _MONITORINFO(ctypes.Structure):
                            _fields_ = [('cbSize', ctypes.c_ulong), ('rcMonitor', _RECT),
                                        ('rcWork', _RECT), ('dwFlags', ctypes.c_ulong)]
                        u32 = ctypes.windll.user32
                        hmon = u32.MonitorFromPoint(_POINT(int(px), int(py)), 2)  # MONITOR_DEFAULTTONEAREST
                        if hmon:
                            mi = _MONITORINFO()
                            mi.cbSize = ctypes.sizeof(_MONITORINFO)
                            if u32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                                r = mi.rcWork
                                if r.right > r.left and r.bottom > r.top:
                                    return (r.left, r.top, r.right, r.bottom)
                    except Exception:
                        pass
                return (0, 0, sw, sh)

            def _build_menu_popup(menu, px, py, is_sub=False):
                pal = getattr(self, '_palette', THEMES['light'])
                pop = tk.Toplevel(self)
                pop.withdraw()
                pop.overrideredirect(True)
                try:
                    pop.transient(self)
                    pop.attributes('-topmost', True)
                except tk.TclError:
                    pass
                pop.configure(bg=pal['border'])
                inner = tk.Frame(pop, bg=pal['field_bg'], padx=1, pady=2)
                inner.pack(fill='both', expand=True, padx=1, pady=1)

                rows = []
                active_row = [-1]
                fired = [False]

                def _set_active(r_idx):
                    for i, r in enumerate(rows):
                        is_act = (i == r_idx and not r['disabled'])
                        bg = pal['sel_bg'] if is_act else pal['field_bg']
                        fg = pal['sel_fg'] if is_act else (pal['btn_disabled_fg'] if r['disabled'] else pal['field_fg'])
                        acc_fg = pal['sel_fg'] if is_act else pal['muted']
                        try:
                            r['frame'].configure(bg=bg)
                            r['lbl'].configure(bg=bg, fg=fg)
                            if r['acc'] is not None:
                                r['acc'].configure(bg=bg, fg=acc_fg)
                        except tk.TclError:
                            pass
                    active_row[0] = r_idx

                def _invoke_row(r):
                    if fired[0] or r['disabled']:
                        return 'break'
                    if r['type'] == 'cascade':
                        _open_cascade(r)
                        return 'break'
                    fired[0] = True
                    m_obj, m_idx = r['menu'], r['menu_idx']
                    _close_themed_menu()
                    self.after_idle(lambda m=m_obj, i=m_idx: m.invoke(i))
                    return 'break'

                def _open_cascade(r):
                    _destroy_sub_popup()
                    try:
                        sub_name = r['menu'].entrycget(r['menu_idx'], 'menu')
                        sub_menu = self.nametowidget(sub_name)
                    except Exception:
                        return
                    rf = r['frame']
                    sx = rf.winfo_rootx() + rf.winfo_width() - 2
                    sy = rf.winfo_rooty() - 2
                    self._themed_sub_popup = _build_menu_popup(sub_menu, sx, sy, is_sub=True)

                end_i = menu.index('end')
                if end_i is not None:
                    for mi in range(end_i + 1):
                        mtype = menu.type(mi)
                        if mtype == 'separator':
                            sep = tk.Frame(inner, height=1, bg=pal['border'])
                            sep.pack(fill='x', padx=6, pady=3)
                            continue
                        if mtype not in ('command', 'cascade', 'checkbutton', 'radiobutton'):
                            continue
                        def _entry_opt(m, i, opt, default=''):
                            try:
                                return m.entrycget(i, opt)
                            except tk.TclError:
                                return default
                        lbl_txt = str(_entry_opt(menu, mi, 'label') or '')
                        acc_txt = '▸' if mtype == 'cascade' else str(_entry_opt(menu, mi, 'accelerator') or '')
                        disabled = (str(_entry_opt(menu, mi, 'state')) == 'disabled')
                        rf = tk.Frame(inner, bg=pal['field_bg'], cursor='' if disabled else 'hand2')
                        rf.pack(fill='x', padx=2, pady=0)
                        fg0 = pal['btn_disabled_fg'] if disabled else pal['field_fg']
                        l_lbl = tk.Label(rf, text=lbl_txt, anchor='w', bg=pal['field_bg'], fg=fg0,
                                         font='TkDefaultFont', padx=10, pady=3)
                        l_lbl.pack(side='left', fill='x', expand=True)
                        a_lbl = None
                        if acc_txt:
                            a_lbl = tk.Label(rf, text=acc_txt, anchor='e', bg=pal['field_bg'], fg=pal['muted'],
                                             font='TkDefaultFont', padx=10, pady=3)
                            a_lbl.pack(side='right')
                        rec = {'frame': rf, 'lbl': l_lbl, 'acc': a_lbl, 'disabled': disabled,
                               'type': mtype, 'menu': menu, 'menu_idx': mi}
                        r_pos = len(rows)
                        rows.append(rec)

                        def _on_enter(_e, pos=r_pos, r=rec):
                            _set_active(pos)
                            if not is_sub:
                                if r['type'] == 'cascade' and not r['disabled']:
                                    _open_cascade(r)
                                else:
                                    _destroy_sub_popup()

                        for w in (rf, l_lbl, a_lbl):
                            if w is not None:
                                w.bind('<Enter>', _on_enter)
                                w.bind('<Button-1>', lambda _e, r=rec: _invoke_row(r))
                                w.bind('<ButtonRelease-1>', lambda _e, r=rec: _invoke_row(r))

                def _move_sel(step):
                    if not rows:
                        return 'break'
                    cur = active_row[0]
                    for _ in range(len(rows)):
                        cur = (cur + step) % len(rows)
                        if not rows[cur]['disabled']:
                            _set_active(cur)
                            break
                    return 'break'

                def _activate_sel(_e=None):
                    if 0 <= active_row[0] < len(rows):
                        _invoke_row(rows[active_row[0]])
                    return 'break'

                def _open_right(_e=None):
                    if not is_sub and 0 <= active_row[0] < len(rows) and rows[active_row[0]]['type'] == 'cascade':
                        _open_cascade(rows[active_row[0]])
                    else:
                        _on_arrow(1)
                    return 'break'

                pop._move_sel = _move_sel
                pop._activate_sel = _activate_sel
                pop._open_right = _open_right
                pop._rows = rows

                pop.bind('<Escape>', lambda _e: (_close_themed_menu(), 'break')[1])
                pop.bind('<Up>', lambda _e: _move_sel(-1))
                pop.bind('<Down>', lambda _e: _move_sel(1))
                pop.bind('<Return>', _activate_sel)
                pop.bind('<space>', _activate_sel)
                if not is_sub:
                    pop.bind('<Left>', lambda _e: _on_arrow(-1))
                    pop.bind('<Right>', _open_right)
                else:
                    pop.bind('<Left>', lambda _e: (_destroy_sub_popup(), 'break')[1])

                pop.update_idletasks()
                pw = max(160, pop.winfo_reqwidth())
                ph = pop.winfo_reqheight()
                ml, mt, mr, mb_y = _monitor_work_area(px, py)
                x = max(ml, min(int(px), max(ml, mr - pw)))
                y = max(mt, min(int(py), max(mt, mb_y - ph)))
                pop.geometry(f'{pw}x{ph}+{x}+{y}')
                pop.deiconify()
                pop.lift()
                return pop

            def _active_popup():
                if self._themed_sub_popup is not None and self._themed_sub_popup.winfo_exists():
                    return self._themed_sub_popup
                if self._themed_popup is not None and self._themed_popup.winfo_exists():
                    return self._themed_popup
                return None

            def _open_themed_menu(idx):
                _cancel_hover_open()
                if idx < 0 or idx >= len(top_menus):
                    return 'break'
                _destroy_sub_popup()
                if self._themed_popup is not None:
                    try:
                        if self._themed_popup.winfo_exists():
                            self._themed_popup.destroy()
                    except tk.TclError:
                        pass
                    self._themed_popup = None
                btn = self._menu_buttons[idx]
                menu = top_menus[idx][2]
                self._menubar_open_idx = idx
                for i, b in enumerate(self._menu_buttons):
                    try:
                        b.state(['pressed'] if i == idx else ['!pressed', '!active'])
                    except tk.TclError:
                        pass
                try:
                    self._themed_popup = _build_menu_popup(menu, btn.winfo_rootx(), btn.winfo_rooty() + btn.winfo_height())
                except tk.TclError:
                    self._menubar_open_idx = None
                return 'break'

            def _on_btn_click(idx):
                if self._menubar_open_idx == idx:
                    _close_themed_menu()
                else:
                    _open_themed_menu(idx)
                return 'break'

            def _on_btn_enter(idx):
                if self._menubar_open_idx is not None and self._menubar_open_idx != idx:
                    _open_themed_menu(idx)
                elif self._menubar_open_idx is None and self.settings.get('menu_hover_open', False):
                    _cancel_hover_open()
                    self._menubar_hover_after = self.after(220, lambda i=idx: _open_themed_menu(i))

            def _on_btn_leave(_ev=None):
                _cancel_hover_open()

            def _on_root_click(ev):
                if self._menubar_open_idx is None:
                    return
                w = ev.widget
                if w in self._menu_buttons or w is self.menubar_frame:
                    return
                try:
                    top = w.winfo_toplevel()
                    if top in (self._themed_popup, self._themed_sub_popup):
                        return
                except Exception:
                    pass
                _close_themed_menu()

            def _on_arrow(delta):
                if self._menubar_open_idx is not None:
                    _open_themed_menu((self._menubar_open_idx + delta) % len(top_menus))
                    return 'break'

            def _on_root_key(action):
                if self._menubar_open_idx is None:
                    return None
                pop = _active_popup()
                if pop is None:
                    return None
                if action == 'up':
                    return pop._move_sel(-1)
                if action == 'down':
                    return pop._move_sel(1)
                if action == 'return':
                    return pop._activate_sel()
                if action == 'left':
                    if pop is self._themed_sub_popup:
                        _destroy_sub_popup()
                        return 'break'
                    return _on_arrow(-1)
                if action == 'right':
                    return pop._open_right()
                return None

            def _on_app_focus_out(ev):
                if ev.widget is not self or self._menubar_open_idx is None:
                    return
                def _verify():
                    try:
                        if self._menubar_open_idx is not None and self.focus_displayof() is None:
                            _close_themed_menu()
                    except tk.TclError:
                        pass
                self.after(60, _verify)

            for idx, (lbl, key, menu) in enumerate(top_menus):
                btn = ttk.Menubutton(self.menubar_frame, text=lbl, underline=0, style='Menubar.TMenubutton')
                btn.pack(side='left', padx=(0, 1))
                self._menu_buttons.append(btn)
                btn.bind('<Button-1>', lambda _e, i=idx: _on_btn_click(i))
                btn.bind('<Enter>', lambda _e, i=idx: _on_btn_enter(i))
                btn.bind('<Leave>', _on_btn_leave)
                self.bind(f'<Alt-{key}>', lambda _e, i=idx: _open_themed_menu(i), add='+')
                self.bind(f'<Alt-{key.upper()}>', lambda _e, i=idx: _open_themed_menu(i), add='+')
            self.bind('<Escape>', lambda _e: (_close_themed_menu(), 'break')[1] if self._menubar_open_idx is not None else None, add='+')
            self.bind('<Up>', lambda _e: _on_root_key('up'), add='+')
            self.bind('<Down>', lambda _e: _on_root_key('down'), add='+')
            self.bind('<Left>', lambda _e: _on_root_key('left'), add='+')
            self.bind('<Right>', lambda _e: _on_root_key('right'), add='+')
            self.bind('<Return>', lambda _e: _on_root_key('return'), add='+')
            self.bind('<Button-1>', _on_root_click, add='+')
            self.bind('<Configure>', lambda ev: _close_themed_menu() if (ev.widget is self and self._menubar_open_idx is not None) else None, add='+')
            self.bind('<FocusOut>', _on_app_focus_out, add='+')
            self._open_themed_menu = _open_themed_menu
            self._close_themed_menu = _close_themed_menu
            self._monitor_work_area = _monitor_work_area
        else:
            for lbl, _key, menu in top_menus:
                mb.add_cascade(label=lbl, menu=menu, underline=0)

    # ---------- layout
    def build(self):
        self.toolbar = WrapToolbar(self, [
            ('Add Files', self.add_files), ('Add Folder', self.add_folder),
            ('Save', self.save_current), ('Save All', self.save_all),
            ('Fetch', self.fetch_metadata),
            ('Batch Lookup', lambda: dialogs.open_extended_batch_lookup(self)),
            ('Review', lambda: dialogs.open_review_all_changes(self)),
            ('Rename', self.rename_dialog),
            ('Settings', self.settings_dialog),
        ])
        self.toolbar.pack(fill='x', padx=4, pady=(2, 0))
        self.pw = pw = ttk.PanedWindow(self, orient='horizontal')
        pw.pack(fill='both', expand=True, padx=4, pady=2)
        pw.bind('<Configure>', self._on_pw_configure)
        pw.bind('<ButtonRelease-1>', lambda _e: setattr(self, '_user_moved_sash', True))
        self.left_pane = left = ttk.Frame(pw, width=350)
        pw.add(left, weight=1)
        sbar = ttk.Frame(left)
        sbar.pack(fill='x', pady=(0, 2))
        ttk.Label(sbar, text='Search:').pack(side='left', padx=(0, 2))
        self.search_entry = ttk.Entry(sbar, textvariable=self.search_var)
        self.search_entry.pack(side='left', fill='x', expand=True)
        self.search_var.trace_add('write', lambda *_: self.apply_book_filter())
        fbar = ttk.Frame(left)
        fbar.pack(fill='x', pady=(0, 2))
        ttk.Label(fbar, text='Filter:').pack(side='left', padx=(0, 2))
        fcb = ttk.Combobox(fbar, textvariable=self.book_filter, values=BOOK_FILTERS, state='readonly', width=22)
        fcb.pack(side='left', fill='x', expand=True)
        fcb.bind('<<ComboboxSelected>>', lambda e: (self.set_custom_book_filter(None, None), self.apply_book_filter()))
        self.count_lbl = ttk.Label(fbar, text='0/0', width=8, anchor='e')
        self.count_lbl.pack(side='right', padx=(4, 0))
        self.custom_flt_bar = ttk.Frame(left)
        self.custom_flt_lbl = ttk.Label(self.custom_flt_bar, text='', style='Accent.TLabel')
        self.custom_flt_lbl.pack(side='left')
        ttk.Button(self.custom_flt_bar, text='×', width=3,
                   command=lambda: self.set_custom_book_filter(None, None)).pack(side='right')
        col_w = self.settings.get('tree_col_widths') or {}
        tree_wrap = ttk.Frame(left)
        self.tree = ttk.Treeview(tree_wrap, columns=('mod', 'fmt', 'title', 'author'), show='headings', selectmode='extended')
        for c, t, dw in (('mod', '●', 26), ('fmt', 'Fmt', 46), ('title', 'Title', 165), ('author', 'Author', 120)):
            self.tree.heading(c, text=t, command=lambda col=c: self.sort_books(col))
            self.tree.column(c, width=int(col_w.get(c, dw)), stretch=(c not in ('mod', 'fmt')), minwidth=24)
        sb = ttk.Scrollbar(tree_wrap, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        nav = ttk.Frame(left)
        nav.pack(side='bottom', fill='x')
        ttk.Button(nav, text='◀ Previous', command=lambda: self.nav(-1)).pack(side='left', expand=True, fill='x')
        ttk.Button(nav, text='Next ▶', command=lambda: self.nav(1)).pack(side='left', expand=True, fill='x')
        tree_wrap.pack(fill='both', expand=True)
        sb.pack(side='right', fill='y')
        self.tree.pack(fill='both', expand=True)
        self.empty_lbl = tk.Label(
            tree_wrap, text='No books loaded.\n\nClick Add Files or Add Folder to get started.',
            justify='center', relief='flat', borderwidth=0, font='TkDefaultFont', padx=12, pady=12,
        )
        self.empty_lbl._is_drop_overlay = True
        self.tree.bind('<<TreeviewSelect>>', self.on_select)
        self.tree.bind('<Button-3>', self._show_book_context_menu)

        right = ttk.Frame(pw)
        pw.add(right, weight=3)
        top = ttk.Frame(right)
        top.pack(fill='x', pady=2)
        cf = ttk.LabelFrame(top, text='Cover')
        cf.pack(side='left', padx=4)
        self.cover_lbl = ttk.Label(cf, anchor='center', width=18)
        self.cover_lbl.pack(padx=3, pady=2)
        row = ttk.Frame(cf)
        row.pack(fill='x')
        self.replace_cov_btn = ttk.Button(row, text='Replace…', command=self.replace_cover)
        self.replace_cov_btn.pack(side='left', padx=2, pady=2)
        self.find_cov_btn = ttk.Button(row, text='Find Covers…',
                                       command=lambda: dialogs.open_cover_browser(self, self.cur) if self.cur else None)
        self.find_cov_btn.pack(side='left', padx=2, pady=2)
        # Clear unchecked never removes a document resource.
        inf = ttk.LabelFrame(top, text='Info')
        inf.pack(side='left', fill='both', expand=True, padx=4)
        inf.columnconfigure(1, weight=1)
        inf.columnconfigure(3, weight=1)
        self.info = {}
        pairs = [('Format / Version', 0, 0), ('Modified', 0, 2), ('Primary identifier', 1, 0), ('UUID', 1, 2)]
        for name, rr, cc in pairs:
            ttk.Label(inf, text=name + ':').grid(row=rr, column=cc, sticky='w', padx=(4, 2), pady=1)
            self.info[name] = ttk.Label(inf, text='—', wraplength=210)
            self.info[name].grid(row=rr, column=cc + 1, sticky='w', padx=(0, 8), pady=1)
        ttk.Label(inf, text='Protection:').grid(row=2, column=0, sticky='w', padx=(4, 2), pady=1)
        self.info['Protection'] = ttk.Label(inf, text='—', wraplength=440)
        self.info['Protection'].grid(row=2, column=1, columnspan=3, sticky='w', padx=(0, 8), pady=1)
        self.fmt_banner = ttk.Label(right, text='', style='Warn.TLabel', wraplength=680)
        self.change_legend = ttk.Label(
            right, style='Muted.TLabel', font=('TkDefaultFont', 8),
            text='Change indicators:  ● Unsaved edit   ✓ Saved in session   − Pending removal   ✕ Saved removal',
        )
        action_items = (
            ('Review Online…', lambda: dialogs.open_review_online(self, self.cur) if self.cur else None),
            ('Manual Search…', lambda: dialogs.open_manual_search(self, self.cur) if self.cur else None),
            ('Select all', lambda: self.set_keep(True)), ('Deselect all', lambda: self.set_keep(False)),
            ('Profiles…', lambda: dialogs.open_cleanup_profiles(self)),
            ('Clear unchecked…', self.clear_unchecked), ('Reset current', self.reset_cur),
        )
        self._actions_bar = cl = FlowBar(right)
        cl_prefix = ttk.Label(cl, text='Actions:')
        cl_btns = [ttk.Button(cl, text=t, command=c) for t, c in action_items]
        cl.set_items(cl_btns, prefix=cl_prefix)
        cl.pack(fill='x', pady=2)
        nb = ttk.Notebook(right)
        nb.pack(fill='both', expand=True)
        basic_sf, adv_sf = ScrollableFrame(nb), ScrollableFrame(nb)
        self._scroll_frames = [basic_sf, adv_sf]
        nb.add(basic_sf, text='Basic')
        nb.add(adv_sf, text='Advanced')
        self.form(basic_sf.inner, BASIC)
        self.form(adv_sf.inner, ADV)
        r = len(ADV)
        ttk.Label(adv_sf.inner, text='Custom / unknown\n(read-only)').grid(row=r, column=0, sticky='nw', padx=4, pady=2)
        self.unk = tk.Text(adv_sf.inner, height=8, wrap='word', state='disabled', background='#f2f2f2', font='TkDefaultFont')
        self.unk.grid(row=r, column=1, sticky='nsew', pady=2)
        self.remove_unk_btn = ttk.Button(adv_sf.inner, text='Remove unrecognized…', command=self.remove_unknown)
        self.remove_unk_btn.grid(row=r, column=2, padx=4, sticky='n')

        # Bottom status bar with integrated reusable progress indicator
        mode, _ = active_config_mode()
        self.status_bar = sfoot = ttk.Frame(self)
        sfoot.pack(fill='x', padx=6, pady=(0, 3))
        ttk.Label(sfoot, textvariable=self.status_var).pack(side='left')
        os_sum = app_info.get_os_info().get('summary', '')
        os_prefix = f'{os_sum}  |  ' if os_sum else ''
        self.mode_lbl = ttk.Label(
            sfoot, text=f'{os_prefix}Mode: {mode.title()}  |  v{APP_VERSION}', style='Muted.TLabel',
        )
        self.mode_lbl.pack(side='right')
        self.cancel_op_btn = ttk.Button(sfoot, text='Cancel', width=7, command=self.cancel_active_operation)
        self.progress_bar = ttk.Progressbar(sfoot, length=160, mode='determinate')

    # ---------- integrated status-bar progress & busy lock
    def _ready_status(self):
        n = len(self.books)
        return f'Ready · {n} book{"s" if n != 1 else ""} loaded' if n else 'Ready'

    def _set_busy_controls(self, busy):
        state = 'disabled' if busy else 'normal'
        lock_labels = {'Add Files', 'Add Folder', 'Save', 'Save All', 'Rename'}
        tb = getattr(self, 'toolbar', None)
        if tb is not None:
            for btn in getattr(tb, 'buttons', []):
                try:
                    if btn.cget('text') in lock_labels:
                        btn.config(state=state)
                except tk.TclError:
                    pass

    def start_progress(self, label, total=0, cancellable=False, lock_ops=False):
        """Show integrated status-bar progress (determinate when total > 0, else indeterminate)."""
        if not self._ui_alive():
            return
        self._op_cancel.clear()
        self._op_label = label
        self._op_total = max(0, int(total or 0))
        if lock_ops:
            self._op_busy = True
            self._set_busy_controls(True)
        try:
            self.progress_bar.stop()
        except tk.TclError:
            pass
        if self._op_total > 0:
            self._op_indeterminate = False
            self.progress_bar.configure(mode='determinate', maximum=self._op_total, value=0)
            self.status_var.set(f'{label} 0 of {self._op_total}')
        else:
            self._op_indeterminate = True
            self.progress_bar.configure(mode='indeterminate', maximum=100, value=0)
            self.progress_bar.start(12)
            self.status_var.set(label)
        self.cancel_op_btn.pack_forget()
        self.progress_bar.pack_forget()
        if cancellable:
            self.cancel_op_btn.config(state='normal')
            self.cancel_op_btn.pack(side='right', padx=(0, 8), before=self.mode_lbl)
        self.progress_bar.pack(side='right', padx=(8, 6), before=self.cancel_op_btn if cancellable else self.mode_lbl)

    def update_progress(self, done, total=None, label=None):
        """Update integrated progress bar and percentage/count label on the GUI thread."""
        if not self._ui_alive():
            return
        if label is not None:
            self._op_label = label
        if total is not None:
            self._op_total = max(0, int(total))
        if self._op_total > 0:
            if self._op_indeterminate:
                self._op_indeterminate = False
                try:
                    self.progress_bar.stop()
                except tk.TclError:
                    pass
                self.progress_bar.configure(mode='determinate', maximum=self._op_total)
            else:
                self.progress_bar.configure(maximum=self._op_total)
            val = max(0, min(int(done), self._op_total))
            self.progress_bar.configure(value=val)
            pct = int((val * 100) / self._op_total)
            if self._op_total >= 10:
                self.status_var.set(f'{self._op_label} {val} of {self._op_total} ({pct}%)')
            else:
                self.status_var.set(f'{self._op_label} {val} of {self._op_total}')
        else:
            self.status_var.set(self._op_label)

    def cancel_active_operation(self):
        """Request safe cancellation between files (never interrupts an active atomic write)."""
        self._op_cancel.set()
        try:
            self.cancel_op_btn.config(state='disabled')
        except tk.TclError:
            pass
        self.status_var.set('Cancelling… (finishing current file safely)')

    def finish_progress(self, summary=None):
        """Reset and hide the status-bar progress indicator and release any operation lock."""
        self._op_busy = False
        self._op_indeterminate = False
        self._op_total = 0
        if not self._ui_alive():
            return
        try:
            self.progress_bar.stop()
            self.progress_bar.configure(mode='determinate', value=0)
            self.progress_bar.pack_forget()
            self.cancel_op_btn.pack_forget()
        except tk.TclError:
            pass
        self._set_busy_controls(False)
        self.status_var.set(summary if summary else self._ready_status())

    def form(self, parent, spec):
        parent.columnconfigure(1, weight=1)
        for r, (k, label, kind) in enumerate(spec):
            lf = ttk.Frame(parent)
            lf.grid(row=r, column=0, sticky='nw', padx=4, pady=2)
            lbl_row = ttk.Frame(lf)
            lbl_row.pack(anchor='w')
            lbl_w = ttk.Label(lbl_row, text=label)
            lbl_w.pack(side='left')
            self.field_lbls[k] = lbl_w
            self._default_field_labels[k] = label
            cbdg = tk.Label(lbl_row, text='', font=('TkDefaultFont', 8), padx=4, pady=0, bd=0)
            # Only packed when non-empty to prevent stray boxes beside unchanged labels.
            self.change_badges[k] = cbdg
            pl = ttk.Label(lf, text='', style='Accent.TLabel', font=('TkDefaultFont', 8))
            pl.pack(anchor='w')
            self.prov_lbls[k] = pl
            self.kinds[k] = kind
            if k == 'tags':
                self.kinds[k] = 'genres'
                self.genre_sel = GenreSelector(
                    parent, self.catalog, self.on_genres_changed, self.suggest_genres,
                    self.accept_all_suggestions, self.dismiss_suggestions, self.add_unmatched_subject,
                    on_map_unmatched=self.map_unmatched_subject, on_ignore_unmatched=self.ignore_unmatched_subject,
                    get_auto_parents=lambda: self.settings.get('auto_select_parent_genres', False),
                    on_context_action=self.on_genre_context_action,
                )
                self.genre_sel.set_canvas_height(self.settings.get('genre_height', 120))
                self.genre_sel._on_height_commit = self._save_genre_height
                self.genre_sel.view_var.set('Grouped' if self.settings.get('genre_display_mode') == 'grouped' else 'Alphabetical')
                w = self.genre_sel
            elif k == 'description':
                w = ttk.Frame(parent)
                dbar = ttk.Frame(w)
                dbar.pack(fill='x', pady=(0, 2))
                ttk.Label(dbar, text='Mode:').pack(side='left')
                for m in ('Plain Text', 'Raw HTML'):
                    ttk.Radiobutton(dbar, text=m, value=m, variable=self.desc_mode,
                                    command=self.on_desc_mode).pack(side='left', padx=4)
                ttk.Button(dbar, text='Strip HTML', command=self.strip_desc_html).pack(side='right')
                dbox = ttk.Frame(w)
                dbox.pack(fill='both', expand=True)
                dh = max(3, min(24, int(self.settings.get('desc_height', 5))))
                txt = tk.Text(dbox, height=dh, wrap='word', width=40, undo=True, font='TkDefaultFont')
                dsb = ttk.Scrollbar(dbox, orient='vertical', command=txt.yview)
                txt.configure(yscrollcommand=dsb.set)
                txt.pack(side='left', fill='both', expand=True)
                dsb.pack(side='right', fill='y')
                txt.bind('<KeyRelease>', self.changed)
                txt.bind('<Tab>', lambda e: (e.widget.tk_focusNext().focus(), 'break')[1])
                self.widgets[k] = txt
                self._desc_drag_accum = 0.0

                def _resize_desc(dy):
                    self._desc_drag_accum += dy
                    step = max(14, int(self._scaled_px(18)))
                    if abs(self._desc_drag_accum) >= step:
                        dlines = int(self._desc_drag_accum / step)
                        self._desc_drag_accum -= dlines * step
                        cur_h = max(3, min(24, int(txt.cget('height')) + dlines))
                        txt.configure(height=cur_h)

                def _reset_desc():
                    self._desc_drag_accum = 0.0
                    txt.configure(height=5)

                self.desc_resize_grip = _make_vresize_grip(
                    w, _resize_desc, on_reset=_reset_desc,
                    on_commit=lambda: self._save_desc_height(int(txt.cget('height'))),
                )
                self.desc_resize_grip.pack(fill='x', pady=(1, 1))
            elif kind == 'line':
                v = self.vars[k] = tk.StringVar()
                v.trace_add('write', self.changed)
                if k == 'title_sort':
                    w = ttk.Frame(parent)
                    w.columnconfigure(0, weight=1)
                    ent_ts = ttk.Entry(w, textvariable=v)
                    btn_ts = ttk.Button(w, text='Generate Title Sort', command=self.gen_title_sort)
                    _ts_last = [0]

                    def _relayout_ts(ev=None, _w=w, _e=ent_ts, _b=btn_ts, _last=_ts_last):
                        aw = ev.width if ev is not None else (_w.winfo_width() or 420)
                        if ev is not None and abs(aw - _last[0]) <= 4:
                            return
                        _last[0] = aw
                        bw = max(1, _b.winfo_reqwidth()) + 8
                        _e.grid_forget()
                        _b.grid_forget()
                        if aw >= bw + 180:
                            _e.grid(row=0, column=0, sticky='ew')
                            _b.grid(row=0, column=1, padx=(4, 0), sticky='e')
                        else:
                            _e.grid(row=0, column=0, sticky='ew')
                            _b.grid(row=1, column=0, pady=(2, 0), sticky='w')

                    w.bind('<Configure>', _relayout_ts)
                    _relayout_ts()
                    self._aux_controls[k] = [ent_ts, btn_ts]
                    self._title_sort_bar = w
                elif k == 'author_sort':
                    w = ttk.Frame(parent)
                    w.columnconfigure(0, weight=1)
                    ent_as = ttk.Entry(w, textvariable=v)
                    ent_as.grid(row=0, column=0, sticky='ew')
                    ctrl_as = FlowBar(w)
                    ctrl_as.grid(row=1, column=0, sticky='ew', pady=(2, 0))
                    btn_sw = ttk.Button(ctrl_as, text='Swap', width=6, command=self.swap_sort)
                    self.fmt = ttk.Combobox(ctrl_as, values=batch.FORMATS, state='readonly', width=18)
                    self.fmt.current(0)
                    btn_gs = ttk.Button(ctrl_as, text='Generate', command=self.gen_sort)
                    ctrl_as.set_items([btn_sw, self.fmt, btn_gs])
                    self._aux_controls[k] = [ent_as, btn_sw, self.fmt, btn_gs]
                    self._author_sort_bar = ctrl_as
                else:
                    w = ttk.Entry(parent, textvariable=v)
            else:
                w = tk.Text(parent, height=3, wrap='word', width=40, undo=True, font='TkDefaultFont')
                w.bind('<KeyRelease>', self.changed)
                w.bind('<Tab>', lambda e: (e.widget.tk_focusNext().focus(), 'break')[1])
            if k not in self.widgets:
                self.widgets[k] = w
            w.grid(row=r, column=1, sticky='nsew' if kind != 'line' else 'ew', pady=2)
            kcb = ttk.Checkbutton(parent, text='Keep', variable=self.keep[k])
            kcb.grid(row=r, column=2, padx=4, sticky='n')
            self._field_rows[k] = (lf, w, kcb)

    def _save_genre_height(self, px):
        self.settings['genre_height'] = max(64, min(480, int(px)))
        em.save_settings(self.settings)

    def _save_desc_height(self, lines):
        self.settings['desc_height'] = max(3, min(24, int(lines)))
        em.save_settings(self.settings)

    # ---------- widget <-> fields
    def _sugg_state(self, b):
        return self.sugg.setdefault(b, {
            'suggested': [], 'unmatched': [], 'status': '', 'busy': False, 'auto_done': False, 'req_id': 0,
            'pending_fields': {}, 'auto_applied': {}, 'manual_fields': set(), 'diagnostics': [], 'lookup_state': '',
        })

    def _update_provenance(self, b):
        st = self._sugg_state(b)
        pal = getattr(self, '_palette', THEMES['light'])
        pending = st.get('pending_fields') or {}
        auto_app = st.get('auto_applied') or {}
        for k, lbl in self.prov_lbls.items():
            txt, bg = '', pal['field_bg']
            if k in pending:
                src = pending[k].get('source', 'Online')
                txt = f'[suggested: {src}]'
                bg = pal['sugg_bg']
            elif k in auto_app and b.fields.get(k) == auto_app[k].get('applied'):
                src = auto_app[k].get('source', 'Online')
                txt = f'[auto: {src}]'
                bg = pal['auto_bg']
            elif b.fields.get(k) != b.orig.get(k):
                txt = '[edited]'
            lbl.config(text=txt)
            w = self.widgets.get(k)
            if isinstance(w, tk.Text):
                w.configure(background=bg)

    def read_w(self, k):
        kind = self.kinds[k]
        if kind == 'genres':
            return list(self.genre_sel.selected)
        if kind == 'line':
            return self.vars[k].get().strip()
        s = self.widgets[k].get('1.0', 'end').strip()
        return [x.strip() for x in s.splitlines() if x.strip()] if kind == 'lines' else s

    def write_w(self, k, val):
        kind = self.kinds[k]
        if kind == 'genres':
            return
        if kind == 'line':
            self.vars[k].set(val)
        else:
            self.widgets[k].delete('1.0', 'end')
            self.widgets[k].insert('1.0', '\n'.join(val) if isinstance(val, list) else val)

    def _desc_display(self, raw):
        return strip_html(raw) if self.desc_mode.get() == 'Plain Text' else raw

    def on_desc_mode(self):
        if not self.cur:
            return
        self.loading = True
        disp = self._desc_display(self.cur.fields['description'])
        self.write_w('description', disp)
        self.shown['description'] = self.read_w('description')
        self.loading = False

    def strip_desc_html(self):
        if not self.cur:
            return
        clean = strip_html(self.cur.fields['description'])
        if clean != self.cur.fields['description']:
            before = self.history.snapshot([self.cur])
            self.cur.fields['description'] = clean
            self._sugg_state(self.cur)['manual_fields'].add('description')
            self.history.push('Strip HTML', before, self.history.snapshot([self.cur]))
            self.loading = True
            self.write_w('description', clean)
            self.shown['description'] = self.read_w('description')
            self.loading = False
            self._update_provenance(self.cur)
            self.refresh_row(self.cur)

    def _ensure_session_orig(self, b):
        if b is not None and not hasattr(b, '_session_orig'):
            b._session_orig = copy.deepcopy(b.orig)
        return getattr(b, '_session_orig', {}) if b is not None else {}

    def _update_change_indicators(self, b=None):
        """Update subtle theme-aware semantic change badges and genre accents (unchanged stays neutral)."""
        b = b if b is not None else self.cur
        enabled = bool(self.settings.get('show_change_indicators', True))
        pal = getattr(self, '_palette', THEMES['light'])
        is_dark = pal.get('bg', '#ffffff').lower() not in ('#ffffff', '#f5f6f8', '#f0f0f0')
        bg_neutral = pal.get('bg', '#ffffff')

        if hasattr(self, 'change_legend'):
            if enabled and b is not None:
                if not self.change_legend.winfo_ismapped():
                    self.change_legend.pack(fill='x', padx=6, pady=(0, 2), before=self._actions_bar)
            else:
                self.change_legend.pack_forget()

        if not enabled or b is None:
            for cbdg in self.change_badges.values():
                try:
                    cbdg.config(text='', bg=bg_neutral, fg=pal.get('muted', '#666666'))
                    cbdg.pack_forget()
                except tk.TclError:
                    pass
            if hasattr(self, 'genre_sel') and self.genre_sel.change_states:
                self.genre_sel.change_states = {}
                self.genre_sel.render()
            return

        s_orig = self._ensure_session_orig(b)
        caps = getattr(b, 'capabilities', documents.EPUB_CAPS)
        style_map = {
            'pending_modified': ('● Unsaved', '#5c4514' if is_dark else '#fef3c7', '#fde68a' if is_dark else '#92400e'),
            'saved_modified': ('✓ Saved', '#14532d' if is_dark else '#dcfce7', '#bbf7d0' if is_dark else '#166534'),
            'pending_removed': ('− Removed (unsaved)', '#5c1d24' if is_dark else '#fee2e2', '#fecaca' if is_dark else '#991b1b'),
            'saved_removed': ('✕ Removed (saved)', '#4c1d24' if is_dark else '#fee2e2', '#fca5a5' if is_dark else '#7f1d1d'),
        }
        for k, cbdg in self.change_badges.items():
            if k not in caps.writable_fields:
                cbdg.config(text='', bg=bg_neutral, fg=pal.get('muted', '#666666'))
                cbdg.pack_forget()
                continue
            st_code = compute_field_change_state(s_orig.get(k), b.orig.get(k), b.fields.get(k))
            if st_code in style_map:
                txt, bgc, fgc = style_map[st_code]
                cbdg.config(text=txt, bg=bgc, fg=fgc)
                if not cbdg.winfo_ismapped():
                    cbdg.pack(side='left', padx=(4, 0))
            else:
                cbdg.config(text='', bg=bg_neutral, fg=pal.get('muted', '#666666'))
                cbdg.pack_forget()

        if hasattr(self, 'genre_sel'):
            new_gstates = compute_genre_change_states(
                s_orig.get('tags'), b.orig.get('tags'), b.fields.get('tags'),
            )
            if new_gstates != self.genre_sel.change_states:
                self.genre_sel.change_states = new_gstates
                self.genre_sel.render()

    def on_genre_context_action(self, action, genre_name):
        """Handle right-click / keyboard context menu actions on a genre/tag pill."""
        if action == 'copy':
            self.clipboard_clear()
            self.clipboard_append(genre_name)
            self.status_var.set(f'Copied "{genre_name}" to clipboard.')
            return
        if action in ('add_book', 'remove_book'):
            if not self.cur:
                return
            sel = list(self.cur.fields.get('tags') or [])
            cf = genre_name.casefold()
            if action == 'add_book':
                if cf not in {x.casefold() for x in sel}:
                    sel.append(genre_name)
            else:
                sel = [x for x in sel if x.casefold() != cf]
            self.on_genres_changed(sel, self._sugg_state(self.cur).get('suggested') or [])
            return
        try:
            if action == 'rename':
                new_n = simpledialog.askstring(
                    'Rename Genre (Catalog Only)',
                    f'Rename catalog genre "{genre_name}" to:\n(Does not modify existing books.)',
                    initialvalue=genre_name, parent=self,
                )
                if not new_n or not new_n.strip() or new_n.strip() == genre_name:
                    return
                self.catalog.rename_genre(genre_name, new_n.strip())
                self.status_var.set(f'Renamed catalog genre "{genre_name}" → "{new_n.strip()}".')
            elif action == 'merge':
                targets = [g for g in self.catalog.genres if g.casefold() != genre_name.casefold()]
                if not targets:
                    messagebox.showinfo('Merge Genre', 'No other catalog genres available to merge into.', parent=self)
                    return
                dst = simpledialog.askstring(
                    'Merge Genre (Catalog Only)',
                    f'Merge "{genre_name}" into which existing catalog genre?\n(Creates alias "{genre_name}" → target; does not modify existing books.)',
                    parent=self,
                )
                if not dst or not dst.strip():
                    return
                if not messagebox.askyesno(
                    'Confirm Genre Merge',
                    f'Merge "{genre_name}" into "{dst.strip()}" in genres.json?\n\n'
                    'Existing book metadata will NOT be modified automatically.',
                    parent=self,
                ):
                    return
                self.catalog.merge_genre(genre_name, dst.strip(), add_alias=True)
                self.status_var.set(f'Merged catalog genre "{genre_name}" into "{dst.strip()}".')
            elif action == 'parent':
                cur_p = ', '.join(self.catalog.get_parents(genre_name))
                np = simpledialog.askstring(
                    'Change Parent Genre (Catalog Only)',
                    f'Parent genre for "{genre_name}" (leave blank to clear parent):',
                    initialvalue=cur_p, parent=self,
                )
                if np is None:
                    return
                self.catalog.set_parent(genre_name, np.strip())
                self.status_var.set(f'Updated parent for "{genre_name}".')
            elif action == 'delete':
                if not messagebox.askyesno(
                    'Confirm Delete Genre',
                    f'Delete "{genre_name}" from the local genre catalog (genres.json)?\n\n'
                    'Existing book metadata will NOT be modified.',
                    parent=self,
                ):
                    return
                self.catalog.delete_genre(genre_name)
                self.status_var.set(f'Deleted "{genre_name}" from genre catalog.')
        except (ValueError, PermissionError, OSError) as exc:
            messagebox.showerror('Genre Catalog Error', str(exc), parent=self)
            return
        if self.cur:
            self._refresh_genre_widget(self.cur)
            self._update_change_indicators(self.cur)
        else:
            self.genre_sel.render()

    def on_genres_changed(self, selected, suggested):
        if self.loading or not self.cur:
            return
        if getattr(getattr(self.cur, 'capabilities', None), 'is_read_only', False):
            self._refresh_genre_widget(self.cur)
            return
        before = self.history.snapshot([self.cur])
        self.cur.fields['tags'] = list(selected)
        self.shown['tags'] = list(selected)
        st = self._sugg_state(self.cur)
        st['suggested'] = list(suggested)
        st['manual_fields'].add('tags')
        self.history.push('Edit genres', before, self.history.snapshot([self.cur]))
        self._refresh_genre_widget(self.cur)
        self._update_provenance(self.cur)
        self._update_change_indicators(self.cur)
        self.refresh_row(self.cur)
        self.apply_book_filter(keep_active=True)

    def _refresh_genre_widget(self, b):
        st = self._sugg_state(b)
        sel_cf = {s.casefold() for s in b.fields['tags']}
        st['suggested'] = [s for s in st['suggested'] if s.casefold() not in sel_cf]
        s_orig_tags = self._ensure_session_orig(b).get('tags') or []
        extra = list(b.orig.get('tags') or []) + list(s_orig_tags)
        self.genre_sel.set_state(b.fields['tags'], extra, st['suggested'],
                                 st['unmatched'], st['status'],
                                 st['busy'] or getattr(getattr(b, 'capabilities', None), 'is_read_only', False))

    def changed(self, *_):
        if self.loading or not self.cur:
            return
        if getattr(getattr(self.cur, 'capabilities', None), 'is_read_only', False):
            return
        st = self._sugg_state(self.cur)
        before = None
        for k in KEYS:
            if k == 'tags':
                continue
            v = self.read_w(k)
            if v != self.shown[k]:
                if before is None:
                    before = self.history.snapshot([self.cur])
                self.cur.fields[k] = self.shown[k] = v
                st['manual_fields'].add(k)
        if before is not None:
            self.history.push('Edit metadata', before, self.history.snapshot([self.cur]))
            self._update_provenance(self.cur)
            self._update_change_indicators(self.cur)
            self.refresh_row(self.cur)
            self.apply_book_filter(keep_active=True)

    def _format_family(self, b):
        fid = getattr(b, 'format_id', 'epub')
        if fid in ('cbz', 'cbt', 'cb7', 'cbr'):
            return 'comic'
        if fid in ('fb2', 'pdf', 'epub'):
            return fid
        return 'epub'

    def _is_field_visible(self, b, k):
        caps = getattr(b, 'capabilities', documents.EPUB_CAPS)
        fam = self._format_family(b)
        fv = self.settings.get('field_visibility') or {}
        fmap = fv.get(fam)
        if k not in caps.writable_fields:
            # Never show unsupported fields when an explicit format visibility profile is configured
            return fmap is None
        if not fmap:
            return True
        return bool(fmap.get(k, True))

    def _apply_field_visibility(self, b):
        for k, widgets in self._field_rows.items():
            show = self._is_field_visible(b, k) if b is not None else True
            for w in widgets:
                try:
                    if show:
                        w.grid()
                    else:
                        w.grid_remove()
                except tk.TclError:
                    pass

    def _apply_format_capabilities(self, b):
        caps = getattr(b, 'capabilities', documents.EPUB_CAPS)
        pal = getattr(self, '_palette', THEMES['light'])
        fmt_lbl = getattr(b, 'format_label', 'EPUB')
        for k in KEYS:
            if k == 'tags':
                continue
            editable = k in caps.writable_fields
            w = self.widgets.get(k)
            if k in self._aux_controls:
                for ctrl in self._aux_controls[k]:
                    try:
                        if isinstance(ctrl, ttk.Combobox):
                            ctrl.config(state='readonly' if editable else 'disabled')
                        else:
                            ctrl.config(state='normal' if editable else 'disabled')
                    except tk.TclError:
                        pass
            elif isinstance(w, ttk.Entry):
                w.config(state='normal' if editable else 'disabled')
            elif isinstance(w, tk.Text):
                w.config(state='normal' if editable else 'disabled',
                         background=pal['field_bg'] if editable else pal['readonly_bg'])
            if not editable and k in self.prov_lbls:
                self.prov_lbls[k].config(text=f'[n/a for {fmt_lbl}]')
        self.replace_cov_btn.config(state='normal' if getattr(caps, 'supports_cover_replace', caps.supports_cover) else 'disabled')
        self.find_cov_btn.config(state='normal' if getattr(caps, 'supports_cover_replace', caps.supports_cover) else 'disabled')
        self.remove_unk_btn.config(state='normal' if caps.supports_unknown_strip else 'disabled')
        comic_labels = {
            'authors': 'Writer(s)',
            'contributors': 'Penciller(s)',
            'series_index': 'Issue Number',
            'format': 'Volume (integer)',
            'description': 'Summary',
        } if fmt_lbl in ('CBZ', 'CBT', 'CB7', 'CBR') else {}
        for k, lbl_w in self.field_lbls.items():
            try:
                lbl_w.config(text=comic_labels.get(k, self._default_field_labels.get(k, k)))
            except tk.TclError:
                pass
        notes = []
        if fmt_lbl == 'PDF':
            notes.append('PDF mode: edits synchronize Document Info + XMP metadata. Cover editing and EPUB-only fields are disabled.')
        elif fmt_lbl in ('FB2', 'FB2.ZIP', 'FBZ', 'FB2.GZ', 'FB2.BZ2', 'FB2.XZ'):
            notes.append(f'{fmt_lbl} mode: edits FictionBook title-info, publish-info, and cover image while preserving book body and unrelated XML.')
        elif fmt_lbl in ('CBZ', 'CBT'):
            notes.append(f'{fmt_lbl} mode: edits ComicInfo.xml metadata while preserving all comic pages byte-for-byte. Cover preview is read-only (first page).')
        elif fmt_lbl in ('CB7', 'CBR'):
            notes.append(f'{fmt_lbl} mode (Read-only): convert losslessly to CBZ or CBT via Tools -> Convert Archive (or File -> Save As) to edit ComicInfo.xml.')
        if getattr(b, 'is_signed', False):
            notes.append('⚠ Digitally signed PDF: saving metadata changes will invalidate existing digital signatures.')
        else:
            prot = getattr(b, 'protection', None)
            if prot is not None and getattr(prot, 'status', '') == 'font_obfuscation':
                notes.append('Standard EPUB font obfuscation detected (not DRM); obfuscated fonts are preserved unchanged.')
            elif prot is not None and getattr(prot, 'status', '') == 'inconclusive':
                notes.append(prot.summary)
        if notes:
            self.fmt_banner.config(text='  '.join(notes))
            if not self.fmt_banner.winfo_ismapped():
                self.fmt_banner.pack(fill='x', padx=6, pady=(0, 2), before=self._actions_bar)
        else:
            self.fmt_banner.pack_forget()
        self._apply_field_visibility(b)

    def populate(self, b):
        self.loading = True
        # Re-enable text widgets transiently so write_w can populate them cleanly
        for k in KEYS:
            w = self.widgets.get(k)
            if isinstance(w, tk.Text):
                w.config(state='normal')
        for k in KEYS:
            if k == 'tags':
                self.shown[k] = list(b.fields[k])
            elif k == 'description':
                self.write_w(k, self._desc_display(b.fields[k]))
                self.shown[k] = self.read_w(k)
            else:
                self.write_w(k, b.fields[k])
                self.shown[k] = self.read_w(k)
        self._refresh_genre_widget(b)
        self.loading = False
        self._update_provenance(b)
        self._apply_format_capabilities(b)
        self._update_change_indicators(b)
        fmt_lbl = getattr(b, 'format_label', 'EPUB')
        ver_str = f'{fmt_lbl} {b.version}' + (' (Signed)' if getattr(b, 'is_signed', False) else '')
        for n, v in zip(('Format / Version', 'Modified', 'Primary identifier', 'UUID'),
                        (ver_str, b.info['modified'], b.info['primary'], b.info['uuid'])):
            self.info[n].config(text=v or '—')
        prot = getattr(b, 'protection', None)
        if 'Protection' in self.info:
            self.info['Protection'].config(text=(prot.summary if prot is not None else '—'))
        lines = [('• ' if rem else '• [protected] ') + lab for lab, rem in b.unknown] or ['(none)']
        if b.strip:
            lines.insert(0, '>> Removal of unrecognized metadata is staged for the next save <<')
        self.unk.config(state='normal')
        self.unk.delete('1.0', 'end')
        self.unk.insert('1.0', '\n'.join(lines))
        self.unk.config(state='disabled')
        self.show_cover(b)

    def show_cover(self, b):
        self.photo = None
        caps = getattr(b, 'capabilities', documents.EPUB_CAPS)
        if not caps.supports_cover:
            self.cover_lbl.config(image='', text=f'{getattr(b, "format_label", "File")}\n(no cover\nmetadata)')
            return
        try:
            from PIL import Image
            data = b.cover_bytes()
            if not data:
                self.cover_lbl.config(image='', text='No cover')
                return
            with Image.open(io.BytesIO(data)) as raw_im:
                if raw_im.width * raw_im.height > em.MAX_COVER_PIXELS:
                    raise EpubError('Cover exceeds safe pixel limit')
                raw_im.load()
                im = raw_im.copy()
            im.thumbnail(COVER_BOX)
            self.photo = make_tk_photo(self, im)
            self.cover_lbl.config(image=self.photo, text='')
        except Exception as exc:
            _LOG.warning('Could not render cover image (%s)', type(exc).__name__)
            self.cover_lbl.config(image='', text='No cover')

    # ---------- online genre suggestions & full metadata enrichment
    def _show_book_context_menu(self, event):
        iid = self.tree.identify_row(event.y)
        if iid:
            if iid not in self.tree.selection():
                self.tree.selection_set(iid)
                self.on_select()
        book = self.cur
        if not book:
            return
        fmt = str(getattr(book, 'format_id', '') or '').lower()
        is_epub = (fmt == 'epub')
        is_comic = fmt in ('cbz', 'cbt', 'cb7', 'cbr')
        epub_state = 'normal' if is_epub else 'disabled'
        comic_state = 'normal' if is_comic else 'disabled'
        m = tk.Menu(self, tearoff=0)
        m.add_command(
            label='Preview Document…',
            command=lambda: __import__('preview_widget').open_document_preview(self, book),
        )
        m.add_command(
            label='Validate Document…',
            command=lambda: dialogs.open_validate_documents(self, initial_scope='current'),
        )
        m.add_separator()
        m.add_command(
            label='Appearance Editor (EPUB only)…' if not is_epub else 'Appearance Editor…',
            state=epub_state,
            command=lambda: __import__('appearance_dialog').open_appearance_editor(self, book),
        )
        m.add_command(
            label='Advanced Content Editor (EPUB only)…' if not is_epub else 'Advanced Content Editor…',
            state=epub_state,
            command=lambda: __import__('workspace_dialogs').open_content_editor_dialog(self, book),
        )
        m.add_command(
            label='Content Cleanup (EPUB only)…' if not is_epub else 'Content Cleanup…',
            state=epub_state,
            command=lambda: dialogs.open_content_cleanup(self),
        )
        m.add_command(
            label='EPUB Repair (EPUB only)…' if not is_epub else 'EPUB Repair…',
            state=epub_state,
            command=lambda: __import__('workspace_dialogs').open_epub_repair_dialog(self, book),
        )
        m.add_command(
            label='Optimize Images (EPUB only)…' if not is_epub else 'Optimize Images…',
            state=epub_state,
            command=lambda: __import__('workspace_dialogs').open_image_optimizer_dialog(self, book),
        )
        m.add_command(
            label='Modernize EPUB 2 → 3 (EPUB only)…' if not is_epub else 'Modernize EPUB 2 → 3…',
            state=epub_state,
            command=lambda: __import__('workspace_dialogs').open_epub_modernizer_dialog(self, book),
        )
        m.add_command(
            label='Convert Archive (comics only)…' if not is_comic else 'Convert Archive (CBZ / CBT)…',
            state=comic_state,
            command=lambda: dialogs.open_convert_archive_dialog(self, [book]),
        )
        m.add_separator()
        m.add_command(label='Save Current', command=self.save_current)
        m.add_command(label='Rename Selected…', command=self.rename_dialog)
        m.add_command(label='Restore Backup…', command=lambda: dialogs.open_restore_backup(self))
        m.add_command(label='Remove Selected', command=self.remove_sel)
        try:
            m.tk_popup(event.x_root, event.y_root)
        finally:
            m.grab_release()

    def _ui_alive(self):
        return not self.closing.is_set() and bool(self.winfo_exists())

    def _post(self, fn):
        if not self.closing.is_set():
            self._ui_q.put(fn)

    def _drain_queue(self):
        if not self._ui_alive():
            return
        while True:
            try:
                fn = self._ui_q.get_nowait()
            except queue.Empty:
                break
            try:
                if self._ui_alive():
                    fn()
            except tk.TclError:
                return
        if self._ui_alive():
            self._drain_after_id = self.after(30, self._drain_queue)

    def suggest_genres(self, book=None, automatic=False):
        self.fetch_metadata(book=book, automatic=automatic, genres_only=True)

    def fetch_metadata(self, book=None, automatic=False, genres_only=False, custom_query=None, force_refresh=False):
        b = book or self.cur
        if not b or self.closing.is_set():
            return
        if getattr(getattr(b, 'capabilities', None), 'is_read_only', False):
            if not automatic:
                messagebox.showinfo(
                    'Read-only format',
                    f'{getattr(b, "format_label", "This format")} is read-only.\n\n'
                    'Convert it losslessly to CBZ or CBT (Tools -> Convert Archive) before editing metadata.',
                )
            return
        if not automatic and self.provider.needs_unlock():
            self.prompt_unlock(reason='Unlock stored credentials to use authenticated providers (Cancel to use Open Library only).')
        st = self._sugg_state(b)
        if st['busy']:
            return
        st['busy'] = True
        st['req_id'] += 1
        req_id = st['req_id']
        st['request_base'] = (b.snapshot, copy.deepcopy(b.fields), self.cache.epoch)
        st['status'] = 'Looking up genres…' if genres_only else 'Fetching metadata…'
        if not self._op_busy:
            self.start_progress(st['status'], total=0, cancellable=False, lock_ops=False)
        else:
            self.status_var.set(f'{st["status"]} ({b.fields["title"] or b.path.name})')
        if self.cur is b:
            self._refresh_genre_widget(b)
        if custom_query is not None:
            title, authors, isbns = custom_query
        else:
            title = b.fields['title']
            authors = list(b.fields['authors'])
            isbns = extract_isbns(b.fields, b.info)
        auth_ev = self.auth_cancel
        strategy = self.settings.get('lookup_strategy', 'preferred_fallback')
        use_extra = self.settings.get('use_additional_providers', True)
        if not use_extra:
            strategy = 'first_useful'

        def worker():
            try:
                res = self.provider.lookup(
                    title, authors, isbns, cancel_event=self._combined_cancel(auth_ev),
                    catalog=self.catalog, strategy=strategy, force_refresh=force_refresh,
                )
            except LookupCancelled:
                self._post(lambda: self._on_lookup_cancelled(b, req_id))
                return
            except ProviderError as e:
                self._post(lambda err=str(e): self._on_lookup_error(b, req_id, err))
                return
            self._post(lambda r=res: self._on_lookup_done(b, req_id, r, automatic, genres_only))

        threading.Thread(target=worker, daemon=True).start()

    def _combined_cancel(self, other):
        class _Both:
            def is_set(s):
                return self.closing.is_set() or (other is not None and other.is_set())
        return _Both()

    def _on_lookup_cancelled(self, b, req_id):
        if not self._ui_alive() or b not in self.books.values():
            return
        st = self._sugg_state(b)
        if st['req_id'] == req_id:
            st['busy'] = False
            st['status'] = 'Lookup cancelled.'
            if not self._op_busy:
                self.finish_progress('Lookup cancelled.')
            if self.cur is b:
                self._refresh_genre_widget(b)

    def _on_lookup_error(self, b, req_id, err):
        if not self._ui_alive() or b not in self.books.values():
            return
        st = self._sugg_state(b)
        if st['req_id'] != req_id:
            return
        st['busy'] = False
        st['lookup_state'] = 'failed'
        st['status'] = err
        if not self._op_busy:
            self.finish_progress(f'Lookup error: {err}')
        else:
            self.status_var.set(f'Lookup error: {err}')
        if self.cur is b:
            self._refresh_genre_widget(b)

    def _on_lookup_done(self, b, req_id, res, automatic, genres_only=False):
        if not self._ui_alive() or b not in self.books.values():
            return
        st = self._sugg_state(b)
        if st['req_id'] != req_id:
            return
        if st.get('request_base') != (b.snapshot, b.fields, self.cache.epoch):
            self._on_lookup_cancelled(b, req_id)
            return
        st['busy'] = False
        st['diagnostics'] = list(res.diagnostics or [])
        if not self._op_busy:
            self.finish_progress(self.status_var.get())
        if res.status == 'ok':
            st['lookup_state'] = 'ok'
            if genres_only or res.record is None:
                self._apply_lookup_subjects(b, res.source, res.message, res.subjects)
            else:
                self._apply_full_record(b, res.source, res.message, res.record)
        elif res.status == 'ambiguous' and res.candidates:
            st['lookup_state'] = 'ambiguous'
            st['status'] = f'{res.source}: {res.message}'
            self.status_var.set(st['status'])
            if self.cur is b:
                self._refresh_genre_widget(b)
            if not automatic and self.cur is b and not self.settings.get('skip_ambiguous', False):
                picked = self._choose_candidate(res.source, res.message, res.candidates)
                if picked is not None:
                    self._fetch_candidate_record(b, picked, genres_only)
            elif not automatic and self.cur is b:
                picked = self._choose_candidate(res.source, res.message, res.candidates)
                if picked is not None:
                    self._fetch_candidate_record(b, picked, genres_only)
        else:
            st['lookup_state'] = 'failed'
            st['suggested'], st['unmatched'] = [], []
            st['status'] = f'{res.source}: {res.message or "No match found."}'
            self.status_var.set(st['status'])
            if self.cur is b:
                self._refresh_genre_widget(b)

    def _fetch_candidate_record(self, b, cand, genres_only=False):
        st = self._sugg_state(b)
        st['busy'] = True
        st['req_id'] += 1
        req_id = st['req_id']
        st['request_base'] = (b.snapshot, copy.deepcopy(b.fields), self.cache.epoch)
        st['status'] = f'{cand.source or "Provider"}: Fetching metadata…'
        if self.cur is b:
            self._refresh_genre_widget(b)

        def worker():
            try:
                rec = self.provider.fetch_record(cand, cancel_event=self.closing)
            except LookupCancelled:
                return
            except ProviderError as e:
                self._post(lambda err=str(e): self._on_lookup_error(b, req_id, err))
                return
            self._post(lambda r=rec: self._finish_candidate(b, req_id, cand, r, genres_only))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_candidate(self, b, req_id, cand, rec, genres_only=False):
        if not self._ui_alive() or b not in self.books.values():
            return
        st = self._sugg_state(b)
        if st['req_id'] != req_id:
            return
        if st.get('request_base') != (b.snapshot, b.fields, self.cache.epoch):
            self._on_lookup_cancelled(b, req_id)
            return
        st['busy'] = False
        st['lookup_state'] = 'ok'
        if genres_only:
            self._apply_lookup_subjects(b, cand.source or 'Provider', f'Matched "{cand.title}"', rec.subjects)
        else:
            self._apply_full_record(b, cand.source or 'Provider', f'Matched "{cand.title}"', rec)

    def _apply_full_record(self, b, source, msg, rec):
        st = self._sugg_state(b)
        plan = plan_metadata_updates(
            b.fields, rec, self.catalog,
            policies=self.settings.get('metadata_policies'),
            options=self.settings,
            manual_fields=st.get('manual_fields'),
        )
        caps = getattr(b, 'capabilities', documents.EPUB_CAPS)
        writable = caps.writable_fields
        plan_auto = {k: v for k, v in plan['auto'].items() if k in writable}
        plan_suggest = {k: v for k, v in plan['suggest'].items() if k in writable}
        sel_cf = {s.casefold() for s in b.fields['tags']}
        st['suggested'] = [g for g in plan['matched_genres'] if g.casefold() not in sel_cf]
        st['unmatched'] = plan['unmatched_subjects']
        st['pending_fields'] = dict(plan_suggest)

        if plan_auto:
            before = self.history.snapshot([b])
            for k, val in plan_auto.items():
                prev = copy.deepcopy(b.fields[k])
                b.fields[k] = copy.deepcopy(val)
                src = plan['sources'].get(k, (source, 'work'))[0]
                st['auto_applied'][k] = {'prev': prev, 'applied': copy.deepcopy(val), 'source': src}
                if k == 'tags':
                    st['suggested'] = []
            self.history.push(f'Online metadata ({source})', before, self.history.snapshot([b]))

        # Optional automatic missing-cover retrieval per cover_policy
        cpol = self.settings.get('cover_policy', 'fill')
        can_rep_cov = getattr(caps, 'supports_cover_replace', caps.supports_cover)
        need_cov = can_rep_cov and ((cpol == 'fill' and not (b.cover_new or b.cover_path)) or (cpol == 'replace'))
        if need_cov and rec.cover_url and self.settings.get('auto_apply_metadata', False) and not self.settings.get('require_manual_approval', True):
            ticket = (b.snapshot, b.cover_new, b.cover_path, self.cache.epoch, object())
            b._cover_ticket = ticket
            def cov_worker():
                try:
                    raw = download_cover(rec.cover_url, cache=self.cache)[0]
                    self._post(lambda: self._apply_auto_cover(b, raw, ticket))
                except CoverError:
                    pass
            threading.Thread(target=cov_worker, daemon=True).start()

        n_auto, n_sug = len(plan_auto), len(plan_suggest)
        st['status'] = f'{source}: {msg} — {n_auto} applied, {n_sug} awaiting review'
        self.status_var.set(st['status'])
        self.refresh_row(b)
        if self.cur is b:
            self.populate(b)

    def _apply_auto_cover(self, b, raw, ticket=None):
        if (ticket is None or getattr(b, '_cover_ticket', None) is not ticket
                or ticket[:4] != (b.snapshot, b.cover_new, b.cover_path, self.cache.epoch)):
            return
        b._cover_ticket = None
        if not self._ui_alive() or b not in self.books.values():
            return
        try:
            before = self.history.snapshot([b])
            b.set_cover(raw)
            self.history.push('Auto-fetch cover', before, self.history.snapshot([b]))
            self.refresh_row(b)
            if self.cur is b:
                self.show_cover(b)
        except Exception:
            pass

    def _apply_lookup_subjects(self, b, source, msg, subjects):
        st = self._sugg_state(b)
        cls, matched, unmatched = self.catalog.classify_subjects(subjects)
        sel_cf = {s.casefold() for s in b.fields['tags']}
        st['suggested'] = [g for g in matched if g.casefold() not in sel_cf]
        st['unmatched'] = unmatched
        if st['suggested']:
            st['status'] = f'{source}: {msg} — {len(st["suggested"])} suggestion(s)'
        elif matched:
            st['status'] = f'{source}: {msg} — all recognized genres already selected'
        elif cls == 'generic_only':
            st['status'] = f'{source}: {msg} — generic subjects only ({len(unmatched)})'
        elif unmatched:
            st['status'] = f'{source}: {msg} — {len(unmatched)} unmatched subject(s)'
        else:
            st['status'] = f'{source}: {msg} — no subjects listed'
        self.status_var.set(st['status'])
        if self.cur is b:
            self._refresh_genre_widget(b)

    def _choose_candidate(self, source, msg, candidates):
        d = self.create_dialog(f'{source} — Select matching book', modal=True)
        ttk.Label(d, text=msg, wraplength=480).pack(padx=10, pady=6)
        lb = tk.Listbox(d, width=72, height=min(8, max(3, len(candidates))))
        for c in candidates:
            lb.insert('end', c.label())
        lb.selection_set(0)
        lb.pack(padx=10, pady=4, fill='both', expand=True)
        picked = []

        def ok(_=None):
            sel = lb.curselection()
            if sel:
                picked.append(candidates[sel[0]])
            d.destroy()
        lb.bind('<Double-Button-1>', ok)
        bt = ttk.Frame(d)
        bt.pack(pady=6)
        ttk.Button(bt, text='Select', command=ok).pack(side='left', padx=4)
        ttk.Button(bt, text='Cancel', command=d.destroy).pack(side='left')
        d.bind('<Escape>', lambda e: d.destroy())
        self.wait_window(d)
        return picked[0] if picked else None

    def accept_all_suggestions(self):
        if not self.cur:
            return
        st = self._sugg_state(self.cur)
        if not st['suggested']:
            return
        before = self.history.snapshot([self.cur])
        sel_cf = {s.casefold() for s in self.cur.fields['tags']}
        for g in st['suggested']:
            if g.casefold() not in sel_cf:
                self.cur.fields['tags'].append(g)
                sel_cf.add(g.casefold())
        if self.settings.get('auto_select_parent_genres'):
            self.cur.fields['tags'] = self.catalog.expand_with_parents(self.cur.fields['tags'])
        st['suggested'] = []
        st['pending_fields'].pop('tags', None)
        self.history.push('Accept genre suggestions', before, self.history.snapshot([self.cur]))
        self.shown['tags'] = list(self.cur.fields['tags'])
        self._refresh_genre_widget(self.cur)
        self._update_provenance(self.cur)
        self._update_change_indicators(self.cur)
        self.refresh_row(self.cur)
        self.apply_book_filter(keep_active=True)

    def dismiss_suggestions(self):
        if not self.cur:
            return
        st = self._sugg_state(self.cur)
        st['suggested'], st['unmatched'], st['status'] = [], [], ''
        st['pending_fields'].pop('tags', None)
        self._refresh_genre_widget(self.cur)
        self._update_provenance(self.cur)

    def add_unmatched_subject(self, subject):
        if not self.cur:
            return
        try:
            canon, _ = self.catalog.add_genre(subject)
        except (ValueError, OSError) as e:
            messagebox.showerror('Genre error', str(e))
            return
        before = self.history.snapshot([self.cur])
        if not any(s.casefold() == canon.casefold() for s in self.cur.fields['tags']):
            self.cur.fields['tags'].append(canon)
        st = self._sugg_state(self.cur)
        st['unmatched'] = [u for u in st['unmatched'] if u.casefold() != subject.casefold()]
        self.history.push('Add unmatched genre', before, self.history.snapshot([self.cur]))
        self.shown['tags'] = list(self.cur.fields['tags'])
        self._refresh_genre_widget(self.cur)
        self._update_change_indicators(self.cur)
        self.refresh_row(self.cur)
        self.apply_book_filter(keep_active=True)

    def map_unmatched_subject(self, subject):
        if not self.cur or not self.catalog.genres:
            return
        d = self.create_dialog('Map Subject to Catalog Genre', modal=True)
        ttk.Label(d, text=f'Map "{subject}" permanently to:').pack(padx=12, pady=(10, 4))
        v = tk.StringVar(value=self.catalog.genres[0])
        ttk.Combobox(d, textvariable=v, values=self.catalog.genres, state='readonly', width=28).pack(padx=12, pady=4)
        def ok():
            target = v.get()
            self.catalog.map_category(subject, [target])
            before = self.history.snapshot([self.cur])
            if not any(s.casefold() == target.casefold() for s in self.cur.fields['tags']):
                self.cur.fields['tags'].append(target)
            st = self._sugg_state(self.cur)
            st['unmatched'] = [u for u in st['unmatched'] if u.casefold() != subject.casefold()]
            self.history.push('Map genre', before, self.history.snapshot([self.cur]))
            self.shown['tags'] = list(self.cur.fields['tags'])
            self._refresh_genre_widget(self.cur)
            self._update_change_indicators(self.cur)
            self.refresh_row(self.cur)
            d.destroy()
        bt = ttk.Frame(d); bt.pack(pady=8)
        ttk.Button(bt, text='Map & Select', command=ok).pack(side='left', padx=4)
        ttk.Button(bt, text='Cancel', command=d.destroy).pack(side='left')

    def ignore_unmatched_subject(self, subject):
        if not self.cur:
            return
        self.catalog.ignore_subject(subject)
        st = self._sugg_state(self.cur)
        st['unmatched'] = [u for u in st['unmatched'] if u.casefold() != subject.casefold()]
        self._refresh_genre_widget(self.cur)

    # ---------- list handling, search, sorting & filtering
    def row_values(self, b):
        return (
            '●' if b.dirty else '',
            getattr(b, 'format_label', 'EPUB'),
            b.fields['title'] or Path(b.path).stem,
            ' & '.join(b.fields['authors']),
        )

    def replace_loaded_book(self, old_book, new_book):
        """Swap an on-disk reloaded document into the loaded book list in place."""
        for iid, x in list(self.books.items()):
            if x is old_book:
                if hasattr(old_book, '_session_orig'):
                    new_book._session_orig = copy.deepcopy(old_book._session_orig)
                self.books[iid] = new_book
                self.sugg.pop(old_book, None)
                if self.cur is old_book:
                    self.cur = new_book
                self.tree.item(iid, values=self.row_values(new_book))
                break
        self.refresh_all()

    def set_custom_book_filter(self, label, books_set):
        self.custom_filter_label = label or ''
        self.custom_filter_books = books_set
        if label and books_set is not None:
            self.custom_flt_lbl.config(text=label)
            if not self.custom_flt_bar.winfo_ismapped():
                self.custom_flt_bar.pack(fill='x', before=self.tree.master)
        else:
            self.custom_flt_bar.pack_forget()
        self.apply_book_filter()

    def sort_books(self, col):
        if self.sort_col == col:
            self.sort_rev = not self.sort_rev
        else:
            self.sort_col, self.sort_rev = col, False
        def key_fn(iid):
            b = self.books[iid]
            if col == 'mod':
                return (0 if b.dirty else 1, (b.fields['title'] or '').casefold())
            if col == 'fmt':
                return (getattr(b, 'format_label', 'EPUB'), (b.fields['title'] or '').casefold())
            if col == 'author':
                return (' & '.join(b.fields['authors']).casefold(), (b.fields['title'] or '').casefold())
            return ((b.fields['title'] or b.path.stem).casefold(),)
        self.book_order.sort(key=key_fn, reverse=self.sort_rev)
        self.apply_book_filter()

    def _matches_filter(self, b):
        q = self.search_var.get().strip().casefold()
        if q:
            hay = ' '.join([b.fields['title'], ' '.join(b.fields['authors']), b.fields['series'],
                            ' '.join(b.fields['tags']), b.fields['isbn'], b.path.name,
                            getattr(b, 'format_label', 'EPUB')]).casefold()
            if q not in hay:
                return False
        if self.custom_filter_books is not None:
            return b in self.custom_filter_books
        f = self.book_filter.get()
        caps = getattr(b, 'capabilities', documents.EPUB_CAPS)
        if f == 'EPUB only':
            return getattr(b, 'format_id', 'epub') == 'epub'
        if f == 'PDF only':
            return getattr(b, 'format_id', 'epub') == 'pdf'
        if f == 'FB2 only':
            return getattr(b, 'format_id', 'epub') == 'fb2'
        if f == 'CBZ only':
            return getattr(b, 'format_id', 'epub') == 'cbz'
        if f == 'CBT only':
            return getattr(b, 'format_id', 'epub') == 'cbt'
        if f == 'CB7 / CBR (read-only)':
            return getattr(b, 'format_id', 'epub') in ('cb7', 'cbr')
        if f == 'Missing genres':
            return not b.fields['tags']
        if f == 'Missing ISBN':
            return 'isbn' in caps.writable_fields and not b.fields['isbn'].strip()
        if f == 'Missing author sort':
            return 'author_sort' in caps.writable_fields and not b.fields['author_sort'].strip()
        if f == 'Missing title sort':
            return 'title_sort' in caps.writable_fields and not b.fields['title_sort'].strip()
        if f == 'Missing description':
            return not b.fields['description'].strip()
        if f == 'Missing cover':
            return caps.supports_cover and not (b.cover_new or b.cover_path)
        if f == 'Modified books':
            return b.dirty
        if f == 'Lookup failed':
            return self._sugg_state(b).get('lookup_state') == 'failed'
        if f == 'Ambiguous lookup':
            return self._sugg_state(b).get('lookup_state') == 'ambiguous'
        if f == 'Possible duplicates':
            return b in self._dup_cache
        return True

    def apply_book_filter(self, keep_active=False):
        if self.book_filter.get() == 'Possible duplicates':
            self._dup_cache = {bk for g in batch.detect_duplicates(list(self.books.values())) for bk in g['books']}
        vis = 0
        for iid in self.book_order:
            b = self.books[iid]
            if self._matches_filter(b) or (keep_active and b is self.cur):
                self.tree.move(iid, '', vis)
                vis += 1
            else:
                self.tree.detach(iid)
        self.count_lbl.config(text=f'{vis}/{len(self.books)}')
        self._update_empty_overlay()

    def refresh_row(self, b):
        for iid, x in self.books.items():
            if x is b:
                self.tree.item(iid, values=self.row_values(b))

    def refresh_all(self):
        for b in self.books.values():
            self.refresh_row(b)
        self.apply_book_filter(keep_active=True)
        if self.cur:
            self.populate(self.cur)

    def on_select(self, _=None):
        sel = self.tree.selection()
        prev = self.cur
        self.cur = self.books[sel[0]] if sel else None
        if prev is not None and prev is not self.cur:
            self.apply_book_filter(keep_active=False)
        if self.cur:
            self.populate(self.cur)
            st = self._sugg_state(self.cur)
            if not st['auto_done']:
                if self.settings.get('auto_fetch_metadata'):
                    st['auto_done'] = True
                    self.fetch_metadata(self.cur, automatic=True, genres_only=False)
                elif self.settings.get('auto_suggest'):
                    st['auto_done'] = True
                    self.suggest_genres(self.cur, automatic=True)

    def nav(self, d):
        items = self.tree.get_children()
        if not items:
            return
        f = self.tree.focus()
        i = max(0, min(len(items) - 1, (items.index(f) if f in items else -1) + d))
        self.tree.selection_set(items[i])
        self.tree.focus(items[i])
        self.tree.see(items[i])

    def scope_books(self, scope):
        if scope == 'all':
            return list(self.books.values())
        if scope == 'selected':
            return [self.books[i] for i in self.tree.selection()]
        return [self.cur] if self.cur else []

    def ask_scope(self, title, text, preview=None, default='current'):
        d = self.create_dialog(title, modal=True)
        var, res = tk.StringVar(value=default), []
        ttk.Label(d, text=text, wraplength=460, justify='left').pack(padx=10, pady=8)
        box = None
        if preview:
            box = tk.Text(d, height=12, width=70, wrap='word')
            box.pack(side='bottom', padx=10, pady=4, fill='both', expand=True)

        def refresh():
            if box:
                box.config(state='normal'); box.delete('1.0', 'end')
                box.insert('1.0', preview(self.scope_books(var.get()))); box.config(state='disabled')
        for v, l in (('current', 'Current book'), ('selected', 'Selected books'), ('all', 'All loaded books')):
            ttk.Radiobutton(d, text=l, value=v, variable=var, command=refresh).pack(anchor='w', padx=20)
        refresh()
        bt = ttk.Frame(d)
        bt.pack(side='bottom', pady=6)
        ttk.Button(bt, text='OK', command=lambda: (res.append(var.get()), d.destroy())).pack(side='left', padx=4)
        ttk.Button(bt, text='Cancel', command=d.destroy).pack(side='left')
        self.wait_window(d)
        return res[0] if res else None

    # ---------- loading / removing
    def _insert_book_row(self, b):
        self._ensure_session_orig(b)
        iid = str(next(self.ids))
        self.books[iid] = b
        self.book_order.append(iid)
        self.tree.insert('', 'end', iid, values=self.row_values(b))
        return iid

    def add_files(self):
        if self._op_busy:
            self.status_var.set('Please wait for the current file operation to finish.')
            return
        ps = filedialog.askopenfilenames(
            initialdir=self._initial_dir_for('last_file_dir'),
            filetypes=[
                (
                    'Supported Ebooks (EPUB, PDF, FB2, CBZ, CBT, CB7, CBR)',
                    '*.epub *.pdf *.fb2 *.fb2.zip *.fbz *.fb2.gz *.fb2.bz2 *.fb2.xz *.cbz *.cbt *.cb7 *.cbr',
                ),
                ('EPUB files', '*.epub'),
                ('PDF files', '*.pdf'),
                (
                    'FictionBook files (FB2 / ZIP / FBZ / GZ / BZ2 / XZ)',
                    '*.fb2 *.fb2.zip *.fbz *.fb2.gz *.fb2.bz2 *.fb2.xz',
                ),
                ('Comic Book archives (CBZ / CBT / CB7 / CBR)', '*.cbz *.cbt *.cb7 *.cbr'),
                ('All files', '*.*'),
            ],
        )
        if ps:
            parent_dir = str(Path(ps[0]).parent)
            self.settings['last_file_dir'] = parent_dir
            self.settings['last_dir'] = parent_dir
            self._record_recent_dir(parent_dir)
            save_settings(self.settings)
            self.load_paths(ps)

    def _initial_dir_for(self, key):
        for cand in (self.settings.get(key), self.settings.get('last_dir')):
            if cand and Path(cand).is_dir():
                return cand
        return None

    def _record_recent_dir(self, folder_path):
        p = str(Path(folder_path).resolve()) if folder_path else ''
        if not p or not Path(p).is_dir():
            return
        cur = [x for x in (self.settings.get('recent_dirs') or []) if isinstance(x, str) and x != p]
        self.settings['recent_dirs'] = ([p] + cur)[:10]
        self._refresh_recent_menu()

    def _refresh_recent_menu(self):
        rm = getattr(self, 'recent_menu', None)
        if rm is None:
            return
        try:
            rm.delete(0, 'end')
        except tk.TclError:
            return
        recents = [p for p in (self.settings.get('recent_dirs') or []) if isinstance(p, str) and p.strip()]
        if not recents:
            rm.add_command(label='(No recent folders)', state='disabled')
        else:
            for folder in recents[:10]:
                exists = Path(folder).is_dir()
                lbl = folder if len(folder) <= 68 else ('…' + folder[-67:])
                rm.add_command(
                    label=lbl + ('' if exists else ' (missing)'),
                    state='normal' if exists else 'disabled',
                    command=lambda d=folder: self._open_recent_folder(d),
                )
            rm.add_separator()
            rm.add_command(label='Clear Recent Locations', command=self.clear_recent_locations)

    def clear_recent_locations(self):
        self.settings['recent_dirs'] = []
        self.settings['last_file_dir'] = ''
        self.settings['last_folder_dir'] = ''
        self.settings['last_dir'] = ''
        save_settings(self.settings)
        self._refresh_recent_menu()
        self.status_var.set('Recent folder history cleared.')

    def _open_recent_folder(self, folder_path):
        if not Path(folder_path).is_dir():
            messagebox.showwarning('Folder not found', f'Folder no longer exists:\n{folder_path}', parent=self)
            self._refresh_recent_menu()
            return
        self.settings['last_folder_dir'] = folder_path
        self.settings['last_dir'] = folder_path
        self._record_recent_dir(folder_path)
        save_settings(self.settings)
        self._scan_and_load_folder(folder_path)

    def add_folder(self):
        if self._op_busy:
            self.status_var.set('Please wait for the current file operation to finish.')
            return
        d = filedialog.askdirectory(initialdir=self._initial_dir_for('last_folder_dir'))
        if not d:
            return
        self.settings['last_folder_dir'] = d
        self.settings['last_dir'] = d
        self._record_recent_dir(d)
        save_settings(self.settings)
        self._scan_and_load_folder(d)

    def _scan_and_load_folder(self, d):
        if self._op_busy:
            self.status_var.set('Please wait for the current file operation to finish.')
            return
        sub = self.settings['subfolders']
        self.start_progress('Scanning folder…', total=0, cancellable=True, lock_ops=True)
        existing = {b.path for b in self.books.values()}

        def worker():
            try:
                found = documents.find_documents(d, sub)
            except OSError as e:
                self._post(lambda err=str(e): (self.finish_progress('Folder scan failed.'),
                                               messagebox.showerror('Add folder', err, parent=self)))
                return
            if self._op_cancel.is_set() or self.closing.is_set():
                self._post(lambda: self.finish_progress('Folder scan cancelled.'))
                return
            self._load_paths_worker(found, existing)

        threading.Thread(target=worker, daemon=True).start()

    def _load_paths_worker(self, paths, existing_paths):
        total = len(paths)
        if total == 0:
            self._post(lambda: self.finish_progress('No supported ebook files found (EPUB, PDF, FB2, FBZ, CBZ, CBT).'))
            return
        self._post(lambda t=total: self.update_progress(0, total=t, label='Loading books…'))
        have = set(existing_paths)
        errors, loaded = [], 0
        for i, p in enumerate(paths, 1):
            if self._op_cancel.is_set() or self.closing.is_set():
                break
            try:
                b = documents.open_document(p)
            except (EpubError, OSError) as e:
                errors.append(f'{Path(p).name}: {e}')
                self._post(lambda idx=i, tot=total: self.update_progress(idx, tot, 'Loading books…'))
                continue
            if b.path in have:
                self._post(lambda idx=i, tot=total: self.update_progress(idx, tot, 'Loading books…'))
                continue
            have.add(b.path)
            loaded += 1

            def _add_one(book=b, idx=i, tot=total):
                if book.path not in {x.path for x in self.books.values()}:
                    self._insert_book_row(book)
                    self.apply_book_filter(keep_active=True)
                    if not self.tree.selection():
                        self.nav(1)
                self.update_progress(idx, tot, 'Loading books…')

            self._post(_add_one)

        cancelled = self._op_cancel.is_set()

        def _done():
            self.apply_book_filter()
            if loaded and not self.tree.selection():
                self.nav(1)
            if cancelled:
                summary = f'Loading cancelled · {loaded} loaded' + (f' · {len(errors)} failed' if errors else '')
            elif errors:
                summary = f'Loaded {loaded} book{"s" if loaded != 1 else ""} · {len(errors)} failed'
            else:
                summary = self._ready_status()
            self.finish_progress(summary)
            if errors:
                messagebox.showwarning(
                    'Some files were not loaded',
                    f'Loaded {loaded}, failed {len(errors)}:\n\n' + '\n'.join(errors[:15]) + ('\n…' if len(errors) > 15 else ''),
                    parent=self,
                )

        self._post(_done)

    def load_paths(self, paths, async_load=None):
        paths = list(paths)
        if not paths:
            return
        if self._op_busy:
            self.status_var.set('Please wait for the current file operation to finish.')
            return
        use_async = (len(paths) > 5) if async_load is None else bool(async_load)
        if use_async:
            existing = {b.path for b in self.books.values()}
            self.start_progress('Loading books…', total=len(paths), cancellable=True, lock_ops=True)
            threading.Thread(target=self._load_paths_worker, args=(paths, existing), daemon=True).start()
            return
        have, errors, n = {b.path for b in self.books.values()}, [], 0
        self.start_progress('Loading books…', total=len(paths), cancellable=False, lock_ops=True)
        try:
            for i, p in enumerate(paths, 1):
                try:
                    b = documents.open_document(p)
                except (EpubError, OSError) as e:
                    errors.append(f'{Path(p).name}: {e}')
                    self.update_progress(i, len(paths), 'Loading books…')
                    continue
                if b.path not in have:
                    have.add(b.path)
                    self._insert_book_row(b)
                    n += 1
                self.update_progress(i, len(paths), 'Loading books…')
            self.apply_book_filter()
            if n and not self.tree.selection():
                self.nav(1)
        finally:
            summary = f'Loaded {n} book{"s" if n != 1 else ""} · {len(errors)} failed' if errors else self._ready_status()
            self.finish_progress(summary)
        if errors:
            messagebox.showwarning('Some files were not loaded', f'Loaded {n}, failed {len(errors)}:\n\n' +
                                   '\n'.join(errors[:15]) + ('\n…' if len(errors) > 15 else ''))

    def remove_sel(self):
        if self._op_busy:
            self.status_var.set('Cannot remove books while a file operation is in progress.')
            return
        sel = self.tree.selection()
        if not sel:
            return
        if any(self.books[i].dirty for i in sel) and not messagebox.askyesno(
                'Unsaved changes', 'Some selected books have unsaved changes. Remove them anyway?'):
            return
        for i in sel:
            b = self.books[i]
            self.tree.delete(i)
            self.book_order.remove(i)
            self.sugg.pop(b, None)
            if b is self.cur:
                self.cur = None
            del self.books[i]
        self.apply_book_filter()
        self.status_var.set(self._ready_status())

    # ---------- saving
    def save_current(self):
        if self.cur:
            caps = getattr(self.cur, 'capabilities', None)
            if getattr(caps, 'is_read_only', False):
                ans = messagebox.askyesno(
                    'Read-only archive',
                    f'{self.cur.format_label} archives are read-only and cannot be saved directly.\n\n'
                    'Would you like to convert it losslessly to CBZ or CBT now?',
                )
                if ans:
                    dialogs.open_convert_archive_dialog(self, [self.cur], save_as_mode=True)
                return
            saved = self.save_books([self.cur])
            if saved and self.settings.get('auto_next_after_save'):
                self.nav(1)

    def save_all(self):
        self.save_books(list(self.books.values()))

    def _ask_rename_collision(self, old_path, target_path):
        ans = messagebox.askyesno(
            'Filename collision',
            f'"{target_path.name}" already exists.\n\nClick Yes to append a numeric suffix (e.g. (2)), or No to skip renaming.',
        )
        return 'disambiguate' if ans else 'skip'

    def save_books(self, books):
        if self._op_busy:
            self.status_var.set('Another file operation is already in progress.')
            return False
        dirty_books = [b for b in books if b.dirty]
        if not dirty_books:
            self.status_var.set('Nothing to save.')
            messagebox.showinfo('Save', 'Nothing to save.')
            return False
        # Capture the user's save command before Tk can service another callback.
        approved = {}
        ok, failed, skipped, ren_notes = [], [], [], []
        for book in dirty_books:
            try:
                approved[book] = mutations.approval(book)
            except EpubError as exc:
                skipped.append(f'{book.path.name}: {exc}')
        auto_ren = bool(self.settings.get('auto_rename_on_save', False))
        total = len(dirty_books)
        cancelled = False
        self.start_progress('Saving books…', total=total, cancellable=(total > 1), lock_ops=True)
        try:
            for idx, b in enumerate(dirty_books, 1):
                if b not in approved:
                    continue
                # Cancellation is checked ONLY between books — never mid-atomic-save
                if self._op_cancel.is_set() or self.closing.is_set():
                    cancelled = True
                    skipped.append(f'{b.path.name}: Cancelled before saving')
                    continue
                self.update_progress(idx - 1, total, 'Saving books…')
                try:
                    self.update()
                except tk.TclError:
                    break
                name = b.path.name
                try:
                    if getattr(b, 'is_signed', False):
                        if not messagebox.askyesno(
                            'Digitally Signed PDF',
                            f'"{name}" is digitally signed.\n\n'
                            'Saving metadata changes will invalidate its digital signature(s). '
                            'A backup will be created if backups are enabled.\n\nProceed with saving?',
                            parent=self,
                        ):
                            skipped.append(f'{name}: Skipped digitally signed PDF')
                            continue
                        b.save(self.settings['backup'], allow_signed=True, approved=approved[b])
                    else:
                        b.save(self.settings['backup'], approved=approved[b])
                    if b.last_commit.warning:
                        ren_notes.append(f'{name}: {b.last_commit.warning}')
                    if b.needs_reload:
                        ok.append(name)
                        continue
                    st = self._sugg_state(b)
                    st['manual_fields'].clear()
                    st['auto_applied'].clear()
                    ok.append(name)
                    if auto_ren:
                        rst, rmsg = renamer.rename_after_save(b, self.settings, ask_callback=self._ask_rename_collision)
                        if rst == 'renamed':
                            ren_notes.append(f'Renamed: {rmsg}')
                        elif rst in ('skipped', 'failed'):
                            ren_notes.append(f'Saved, rename {rst} ({name}): {rmsg}')
                except ExternalChange as e:
                    skipped.append(f'{name}: {e}')
                except Exception as e:
                    failed.append(f'{name}: {e}')
                self.update_progress(idx, total, 'Saving books…')
        finally:
            self.refresh_all()
            sfx = ' (cancelled)' if cancelled else ''
            summary = f'Saved {len(ok)} book{"s" if len(ok) != 1 else ""}' + (f' · {len(failed)} failed' if failed else '') + sfx
            self.finish_progress(summary)
        if failed or skipped or ren_notes or len(books) > 1:
            msg = f'Saved: {len(ok)}   Failed: {len(failed)}   Skipped: {len(skipped)}'
            for t, lst in (('Save and rename notices', ren_notes), ('Failed (unsaved changes kept)', failed),
                           ('Skipped (unsaved changes kept)', skipped)):
                if lst:
                    msg += f'\n\n{t}:\n' + '\n'.join(lst[:15])
            (messagebox.showwarning if failed or skipped else messagebox.showinfo)('Save summary', msg)
        return bool(ok)

    # ---------- editing helpers
    def gen_title_sort(self):
        if not self.cur:
            return
        self.vars['title_sort'].set(batch.generate_title_sort(
            self.cur.fields['title'], self.cur.fields['language'], self.settings.get('title_sort_articles')))

    def swap_sort(self):
        if not self.cur:
            return
        v = self.vars['author_sort'].get()
        new, why = batch.swap_sort(v)
        if new is None:
            messagebox.showinfo('Swap skipped', f'Not swapped ({why}):\n{v}')
        else:
            self.vars['author_sort'].set(new)

    def gen_sort(self):
        if not self.cur:
            return
        new, flagged = batch.generate_sort(self.cur.fields['authors'], self.fmt.get())
        if flagged:
            messagebox.showwarning('Manual review needed', 'Ambiguous or complex names:\n' + '\n'.join(flagged))
        elif new:
            self.vars['author_sort'].set(new)

    def replace_cover(self):
        if not self.cur:
            return
        caps = getattr(self.cur, 'capabilities', documents.EPUB_CAPS)
        if not getattr(caps, 'supports_cover_replace', caps.supports_cover):
            messagebox.showinfo('Cover replacement unavailable',
                                f'Cover replacement is not supported for {getattr(self.cur, "format_label", "this")} files.',
                                parent=self)
            return
        p = filedialog.askopenfilename(filetypes=[('Images', '*.jpg *.jpeg *.png')])
        if not p:
            return
        try:
            with Path(p).open('rb') as cover:
                self.cur.set_cover(cover.read(em.MAX_COVER_BYTES + 1))
        except (EpubError, OSError) as e:
            messagebox.showerror('Cover not replaced', str(e))
            return
        self.show_cover(self.cur)
        self.refresh_row(self.cur)

    def set_keep(self, val):
        for v in self.keep.values():
            v.set(val)

    def keep_map(self):
        return {k: v.get() for k, v in self.keep.items()}

    def clear_unchecked(self):
        def prev(books):
            km = self.keep_map()
            return '\n'.join(f'{b.fields["title"]}: {", ".join(k for k in KEYS if not km[k] and k not in ("title", "language") and b.fields[k]) or "nothing to clear"}'
                             for b in books)
        sc = self.ask_scope('Clear unchecked fields',
                            'Stages removal of optional fields whose Keep box is unchecked. Title, language and the primary identifier are protected. '
                            'Unchecked ISBN, ASIN and other secondary identifiers can be removed. Nothing is written until you save.', prev)
        if sc:
            km = self.keep_map()
            skipped_ro = []
            for b in self.scope_books(sc):
                if getattr(getattr(b, 'capabilities', None), 'is_read_only', False):
                    skipped_ro.append(b.path.name)
                    continue
                clear_unchecked(b, km)
            self.refresh_all()
            if skipped_ro:
                self.status_var.set(f'Skipped {len(skipped_ro)} read-only document(s).')

    def reset_cur(self):
        if self.cur and self.cur.dirty:
            self.cur.reset()
            self.refresh_all()

    def remove_unknown(self):
        def prev(books):
            out = []
            for b in books[:30]:
                rem = [lab for lab, r in b.unknown if r]
                out.append(f'{b.fields["title"]}: {len(rem)} item(s)' + ''.join('\n   - ' + x for x in rem))
            return '\n'.join(out)
        sc = self.ask_scope('Remove unrecognized metadata',
                            'WARNING: stages removal of unrecognized descriptive metadata (extra dc: elements and custom '
                            'meta entries, such as Calibre extras). Structural, required and technical metadata is never removed.',
                            prev)
        if sc:
            for b in self.scope_books(sc):
                b.strip = any(r for _, r in b.unknown)
            self.refresh_all()

    # ---------- batch dialog
    def batch_dialog(self):
        if not self.books:
            return
        d = self.create_dialog('Batch edit', 780, 520)
        rules = []
        scope = tk.StringVar(value='selected' if len(self.tree.selection()) > 1 else 'all')
        top = ttk.Frame(d)
        top.pack(fill='x', padx=8, pady=6)
        ttk.Label(top, text='Apply to:').pack(side='left')
        for v, l in (('selected', 'Selected books'), ('all', 'All loaded books')):
            ttk.Radiobutton(top, text=l, value=v, variable=scope).pack(side='left', padx=6)
        lab2key = {l: k for k, l in batch.LABELS.items()}
        op2key = {l: k for k, l in batch.OPS.items()}
        ed = ttk.LabelFrame(d, text='New rule')
        ed.pack(fill='x', padx=8)
        fld = ttk.Combobox(ed, values=list(lab2key), state='readonly', width=18)
        fld.current(0)
        op = ttk.Combobox(ed, values=list(op2key), state='readonly', width=32)
        op.current(0)
        a, b, opt = tk.StringVar(), tk.StringVar(), tk.StringVar()
        cells = [(fld, 'Field'), (op, 'Operation'), (ttk.Entry(ed, textvariable=a, width=18), 'Value / find'),
                 (ttk.Entry(ed, textvariable=b, width=18), 'Replace with')]
        for i, (w, t) in enumerate(cells):
            ttk.Label(ed, text=t).grid(row=0, column=i, sticky='w', padx=4)
            w.grid(row=1, column=i, padx=4, pady=2)
        oc = ttk.Combobox(ed, textvariable=opt, state='disabled', width=22)
        ttk.Label(ed, text='Option').grid(row=2, column=0, sticky='w', padx=4)
        oc.grid(row=2, column=1, sticky='w', padx=4, pady=2)

        def on_op(_=None):
            k = op2key[op.get()]
            vals = {'copy': list(lab2key), 'case': batch.CASES, 'gen_sort': batch.FORMATS}.get(k)
            oc.config(values=vals or [], state='readonly' if vals else 'disabled')
            opt.set(vals[0] if vals else '')
        op.bind('<<ComboboxSelected>>', on_op)
        on_op()
        lst = ttk.Treeview(d, columns=('f', 'o', 'a', 'b'), show='headings', height=7)
        for c, t in zip('foab', ('Field', 'Operation', 'Value / option', 'Replace with')):
            lst.heading(c, text=t)
        lst.pack(fill='both', expand=True, padx=8, pady=6)

        def redraw():
            lst.delete(*lst.get_children())
            for i, r in enumerate(rules):
                lst.insert('', 'end', i, values=(batch.LABELS[r['field']], batch.OPS[r['op']],
                                                 batch.LABELS.get(r['a'], r['a']) if r['op'] == 'copy' else r['a'], r['b']))

        def add():
            k = op2key[op.get()]
            val = opt.get() if k in ('copy', 'case', 'gen_sort') else a.get()
            if k == 'copy':
                val = lab2key[val]
            rules.append({'field': lab2key[fld.get()], 'op': k, 'a': val, 'b': b.get()})
            redraw()

        def delete():
            for i in sorted((int(x) for x in lst.selection()), reverse=True):
                del rules[i]
            redraw()

        def target():
            return self.scope_books(scope.get())

        def do_preview():
            books = target()
            if not rules or not books:
                messagebox.showinfo('Batch edit', 'Add at least one rule and select books.', parent=d)
                return
            self.preview_window(d, books, list(rules))

        def do_undo():
            if self.undo_snap:
                conflicts = batch.undo(self.undo_snap)
                if conflicts:
                    messagebox.showwarning('Undo batch', f'Kept {len(conflicts)} later edits.', parent=d)
                self.undo_snap = None
                self.refresh_all()
            else:
                messagebox.showinfo('Undo', 'Nothing to undo.', parent=d)

        def presets(action):
            try:
                if action == 'save':
                    n = simpledialog.askstring('Save preset', 'Preset name:', parent=d)
                    if n:
                        self.settings['presets'][n] = batch.validate_rules(rules)
                        pc.config(values=list(self.settings['presets']))
                elif action == 'load' and pc.get() in self.settings['presets']:
                    rules[:] = batch.validate_rules(self.settings['presets'][pc.get()])
                elif action == 'export':
                    p = filedialog.asksaveasfilename(defaultextension='.json', filetypes=[('JSON', '*.json')])
                    if p:
                        batch.save_rules(p, rules)
                elif action == 'import':
                    p = filedialog.askopenfilename(filetypes=[('JSON', '*.json')])
                    if p:
                        rules[:] = batch.load_rules(p)
            except (ValueError, OSError) as e:
                messagebox.showerror('Preset error', str(e), parent=d)
            redraw()

        r1 = ttk.Frame(d)
        r1.pack(fill='x', padx=8)
        for t, c in (('Add rule', add), ('Remove rule', delete), ('Preview & apply…', do_preview), ('Undo last batch', do_undo)):
            ttk.Button(r1, text=t, command=c).pack(side='left', padx=2)
        r2 = ttk.Frame(d)
        r2.pack(fill='x', padx=8, pady=6)
        ttk.Label(r2, text='Presets:').pack(side='left')
        pc = ttk.Combobox(r2, values=list(self.settings['presets']), width=18)
        pc.pack(side='left', padx=2)
        for t, c in (('Load', 'load'), ('Save', 'save'), ('Import file…', 'import'), ('Export file…', 'export')):
            ttk.Button(r2, text=t, command=lambda c=c: presets(c)).pack(side='left', padx=2)
        ttk.Button(r2, text='Close', command=d.destroy).pack(side='right')

    def preview_window(self, parent, books, rules):
        res = batch.preview(books, rules)
        w = self.create_dialog('Batch preview', 900, 520, parent=parent)
        tv = ttk.Treeview(w, columns=('b', 'f', 'o', 'n'), show='headings')
        for c, t, wd in (('b', 'Book', 200), ('f', 'Field', 110), ('o', 'Before', 270), ('n', 'After', 270)):
            tv.heading(c, text=t)
            tv.column(c, width=wd)
        tv.pack(fill='both', expand=True, padx=6, pady=6)
        fmt = lambda k, v: (batch.join_values(k, v) if k in LISTS else v)[:120].replace('\n', ' ')
        changed, notes = 0, []
        for bk, ch, nt in res:
            changed += bool(ch)
            blbl = f'[{getattr(bk, "format_label", "EPUB")}] {bk.fields["title"] or bk.path.name}'
            for k, (o, n) in ch.items():
                tv.insert('', 'end', values=(blbl, batch.LABELS[k], fmt(k, o), fmt(k, n)))
            notes += [f'{blbl}: {x}' for x in nt]
        if notes:
            nb = tk.Text(w, height=6, wrap='word')
            nb.insert('1.0', 'Notes / skipped:\n' + '\n'.join(notes))
            nb.config(state='disabled')
            nb.pack(fill='x', padx=6)

        def apply():
            if batch.preview(books, rules) != res:
                messagebox.showwarning('Batch edit', 'Values changed. Preview the batch again.', parent=w)
                return
            self.undo_snap = batch.apply(books, rules)
            self.refresh_all()
            w.destroy()
            messagebox.showinfo('Batch edit', f'Staged changes for {changed} book(s). Save to write them.', parent=parent)
        bt = ttk.Frame(w)
        bt.pack(pady=6)
        ttk.Label(bt, text=f'{changed} of {len(books)} book(s) change.  ').pack(side='left')
        ttk.Button(bt, text='Apply (stage in memory)', command=apply, state='normal' if changed else 'disabled').pack(side='left', padx=4)
        ttk.Button(bt, text='Cancel', command=w.destroy).pack(side='left')

    # ---------- batch lookup & safe file renaming
    def batch_lookup_dialog(self):
        if not self.books:
            return
        if self.provider.needs_unlock():
            self.prompt_unlock(reason='Unlock stored credentials for authenticated providers (Cancel to continue without them).')
        d = self.create_dialog('Batch online genre lookup', 840, 500)
        scope = tk.StringVar(value='selected' if len(self.tree.selection()) > 1 else 'all')
        only_missing = tk.BooleanVar(value=True)
        cancel_ev = threading.Event()
        staged_map = {}  # Book -> list of new matched genres

        top = ttk.Frame(d)
        top.pack(fill='x', padx=8, pady=6)
        ttk.Label(top, text='Books:').pack(side='left')
        for v, l in (('selected', 'Selected books'), ('all', 'All loaded books')):
            ttk.Radiobutton(top, text=l, value=v, variable=scope).pack(side='left', padx=4)
        ttk.Checkbutton(top, text='Only books missing genres', variable=only_missing).pack(side='left', padx=10)

        pb = ttk.Progressbar(d, mode='determinate')
        pb.pack(fill='x', padx=8, pady=2)
        status_lbl = ttk.Label(d, text='Click Start to look up genres online (changes are staged in memory only).')
        status_lbl.pack(anchor='w', padx=8, pady=2)

        tv = ttk.Treeview(d, columns=('book', 'src', 'status', 'genres'), show='headings')
        for c, t, wd in (('book', 'Book', 220), ('src', 'Provider', 110), ('status', 'Status', 210), ('genres', 'Matched Genres', 260)):
            tv.heading(c, text=t)
            tv.column(c, width=wd)
        tv.pack(fill='both', expand=True, padx=8, pady=6)

        bt = ttk.Frame(d)
        bt.pack(fill='x', padx=8, pady=6)
        start_btn = ttk.Button(bt, text='Start lookup')
        cancel_btn = ttk.Button(bt, text='Stop', state='disabled')
        stage_btn = ttk.Button(bt, text='Stage Matched Genres', state='disabled')
        close_btn = ttk.Button(bt, text='Close')
        for w in (start_btn, cancel_btn, stage_btn):
            w.pack(side='left', padx=3)
        close_btn.pack(side='right')

        def stop_lookup():
            cancel_ev.set()
            cancel_btn.config(state='disabled')
            status_lbl.config(text='Stopping…')

        def on_close_dlg():
            cancel_ev.set()
            d.destroy()

        def start_lookup():
            books = self.scope_books(scope.get())
            if only_missing.get():
                books = [b for b in books if not b.fields['tags']]
            if not books:
                messagebox.showinfo('Batch lookup', 'No books match the selected scope.', parent=d)
                return
            cancel_ev.clear()
            staged_map.clear()
            tv.delete(*tv.get_children())
            pb.configure(maximum=len(books), value=0)
            start_btn.config(state='disabled')
            stage_btn.config(state='disabled')
            cancel_btn.config(state='normal')
            status_lbl.config(text=f'Looking up 0 / {len(books)}…')

            def worker():
                # Combined cancel event: stops if dialog cancelled OR app closing
                done_n = 0
                for bk in books:
                    if cancel_ev.is_set() or self.closing.is_set():
                        break
                    title = bk.fields['title']
                    authors = list(bk.fields['authors'])
                    isbns = extract_isbns(bk.fields, bk.info)
                    try:
                        res = self.provider.lookup(title, authors, isbns, cancel_event=cancel_ev)
                    except LookupCancelled:
                        break
                    except ProviderError as e:
                        row = (title or bk.path.name, 'Error', str(e), '')
                        done_n += 1
                        self._post(lambda r=row, n=done_n: _step(r, n))
                        continue
                    if res.status == 'ok':
                        matched, unmatched = self.catalog.match_subjects(res.subjects)
                        sel_cf = {s.casefold() for s in bk.fields['tags']}
                        new_g = [g for g in matched if g.casefold() not in sel_cf]
                        if new_g:
                            staged_map[bk] = new_g
                        st_txt = f'{len(new_g)} new genre(s)' if new_g else ('Already tagged' if matched else 'No recognized genres')
                        row = (title or bk.path.name, res.source, st_txt, ', '.join(new_g))
                        self._post(lambda b=bk, src=res.source, msg=res.message, subs=res.subjects:
                                   self._apply_lookup_subjects(b, src, msg, subs))
                    elif res.status == 'ambiguous':
                        row = (title or bk.path.name, res.source, 'Ambiguous (review individually)', '')
                    else:
                        row = (title or bk.path.name, res.source, res.message or 'No match', '')
                    done_n += 1
                    self._post(lambda r=row, n=done_n: _step(r, n))
                self._post(lambda n=done_n, tot=len(books): _finish(n, tot))

            def _step(row, n):
                if not d.winfo_exists():
                    return
                tv.insert('', 'end', values=row)
                pb.configure(value=n)
                status_lbl.config(text=f'Looking up {n} / {len(books)}…')

            def _finish(n, tot):
                if not d.winfo_exists():
                    return
                start_btn.config(state='normal')
                cancel_btn.config(state='disabled')
                stage_btn.config(state='normal' if staged_map else 'disabled')
                sfx = ' (stopped)' if cancel_ev.is_set() else ''
                status_lbl.config(text=f'Done: {n}/{tot} checked, {len(staged_map)} book(s) have new genres{sfx}.')

            threading.Thread(target=worker, daemon=True).start()

        def stage_all():
            if not staged_map:
                return
            import copy
            self.undo_snap = []
            original_tags = {b: list(b.fields['tags']) for b in staged_map}
            for bk, genres in staged_map.items():
                sel_cf = {s.casefold() for s in bk.fields['tags']}
                for g in genres:
                    if g.casefold() not in sel_cf:
                        bk.fields['tags'].append(g)
                        sel_cf.add(g.casefold())
                self.undo_snap.append((bk, {'tags': (original_tags[bk], list(bk.fields['tags']))}))
                st = self._sugg_state(bk)
                st['suggested'] = [s for s in st['suggested'] if s.casefold() not in sel_cf]
            self.refresh_all()
            messagebox.showinfo('Batch lookup', f'Staged genres for {len(staged_map)} book(s). Save to write files.', parent=d)
            d.destroy()

        start_btn.config(command=start_lookup)
        cancel_btn.config(command=stop_lookup)
        stage_btn.config(command=stage_all)
        close_btn.config(command=on_close_dlg)
        d.protocol('WM_DELETE_WINDOW', on_close_dlg)

    def rename_dialog(self):
        if not self.books:
            return
        d = self.create_dialog('Rename Files', 880, 500)
        scope = tk.StringVar(value='selected' if len(self.tree.selection()) > 1 else 'all')
        tpl_var = tk.StringVar(value=self.settings.get('filename_template', '{author} - {title}'))
        col_var = tk.StringVar(value='skip')
        plans_box = []

        top = ttk.Frame(d)
        top.pack(fill='x', padx=8, pady=6)
        ttk.Label(top, text='Scope:').pack(side='left')
        for v, l in (('selected', 'Selected books'), ('all', 'All loaded books')):
            ttk.Radiobutton(top, text=l, value=v, variable=scope, command=lambda: refresh()).pack(side='left', padx=4)
        ttk.Label(top, text='  Collisions:').pack(side='left')
        for v, l in (('skip', 'Skip existing'), ('disambiguate', 'Append (2), (3)…')):
            ttk.Radiobutton(top, text=l, value=v, variable=col_var, command=lambda: refresh()).pack(side='left', padx=4)

        tf = ttk.Frame(d)
        tf.pack(fill='x', padx=8, pady=2)
        ttk.Label(tf, text='Template:').pack(side='left')
        tcb = ttk.Combobox(tf, textvariable=tpl_var, values=renamer.TEMPLATE_PRESETS, width=42)
        tcb.pack(side='left', fill='x', expand=True, padx=4)
        ttk.Button(tf, text='Preview', command=lambda: refresh()).pack(side='left')
        ttk.Label(d, text='Placeholders: ' + ' '.join('{' + p + '}' for p in renamer.PLACEHOLDERS),
                  style='Muted.TLabel').pack(anchor='w', padx=8)

        tv = ttk.Treeview(d, columns=('old', 'new', 'status'), show='headings')
        for c, t, wd in (('old', 'Current filename', 300), ('new', 'New filename', 320), ('status', 'Status', 210)):
            tv.heading(c, text=t)
            tv.column(c, width=wd)
        tv.pack(fill='both', expand=True, padx=8, pady=6)

        bt = ttk.Frame(d)
        bt.pack(fill='x', padx=8, pady=6)
        summary = ttk.Label(bt, text='')
        summary.pack(side='left')
        apply_btn = ttk.Button(bt, text='Rename Files')
        apply_btn.pack(side='right', padx=4)
        ttk.Button(bt, text='Close', command=d.destroy).pack(side='right')

        def refresh(*_):
            tv.delete(*tv.get_children())
            books = self.scope_books(scope.get())
            plans_box[:] = renamer.preview_renames(books, tpl_var.get(), collision_policy=col_var.get())
            n_ren = n_col = n_inv = 0
            for pl in plans_box:
                st = pl.status if not pl.reason else f'{pl.status}: {pl.reason}'
                tv.insert('', 'end', values=(pl.old_path.name, pl.new_path.name, st))
                n_ren += pl.status == 'rename'
                n_col += pl.status == 'collision'
                n_inv += pl.status == 'invalid'
            summary.config(text=f'To rename: {n_ren}   Collisions: {n_col}   Invalid: {n_inv}')
            apply_btn.config(state='normal' if n_ren else 'disabled')

        def do_rename():
            if self._op_busy:
                messagebox.showinfo('Rename Files', 'Wait for the current file operation to finish first.', parent=d)
                return
            self.settings['filename_template'] = tpl_var.get().strip() or '{author} - {title}'
            todo = [pl for pl in plans_box if pl.status == 'rename']
            other = [pl for pl in plans_box if pl.status != 'rename']
            renamed, skipped, failed = [], [], []
            for pl in other:
                if pl.status in ('collision', 'invalid'):
                    skipped.append((pl, pl.reason))
            self.start_progress('Renaming files…', total=len(todo), cancellable=(len(todo) > 1), lock_ops=True)
            try:
                for idx, pl in enumerate(todo, 1):
                    if self._op_cancel.is_set() or self.closing.is_set():
                        skipped.append((pl, 'Cancelled before renaming'))
                        continue
                    r1, s1, f1 = renamer.execute_renames([pl])
                    renamed.extend(r1); skipped.extend(s1); failed.extend(f1)
                    self.update_progress(idx, len(todo), 'Renaming files…')
                    try:
                        self.update()
                    except tk.TclError:
                        break
            finally:
                self.finish_progress(f'Renamed {len(renamed)} file{"s" if len(renamed) != 1 else ""}' +
                                     (f' · {len(failed)} failed' if failed else ''))
            self.refresh_all()
            refresh()
            msg = f'Renamed: {len(renamed)}   Skipped: {len(skipped)}   Failed: {len(failed)}'
            for label, lst in (('Skipped', skipped), ('Failed', failed)):
                if lst:
                    msg += f'\n\n{label}:\n' + '\n'.join(f'{pl.old_path.name}: {r}' for pl, r in lst[:15])
            (messagebox.showwarning if failed or skipped else messagebox.showinfo)('Rename summary', msg, parent=d)

        apply_btn.config(command=do_rename)
        tcb.bind('<<ComboboxSelected>>', refresh)
        tcb.bind('<Return>', refresh)
        refresh()

    # ---------- credential security, guides, settings & setup wizard
    def _pin_vcmd(self, widget):
        return (widget.register(lambda s: s == '' or (s.isascii() and s.isdigit() and len(s) <= 12)), '%P')

    def lock_credentials(self):
        self.auth_cancel.set()
        self.provider.clear_runtime_credentials()
        self.cred_store.lock()
        self.auth_cancel = threading.Event()

    def reset_credentials(self, parent=None):
        ok = messagebox.askyesno(
            'Reset stored credentials',
            'Permanently delete stored API credentials and return to Session Only mode?\n\n'
            'Your EPUB files, genre catalog, preferences, batch presets, and filename templates will NOT be affected.',
            parent=parent or self,
        )
        if not ok:
            return False
        self.auth_cancel.set()
        self.provider.clear_runtime_credentials()
        self.cred_store.reset()
        self.auth_cancel = threading.Event()
        self.settings['credential_mode'] = 'session'
        save_settings(self.settings)
        self.provider.sync_credentials()
        return True

    def prompt_unlock(self, parent=None, reason=''):
        if not self.cred_store.is_locked:
            return True
        auth_type = self.cred_store.stored_auth_type() or self.cred_store.mode
        is_pin = auth_type == 'pin'
        label = 'PIN' if is_pin else 'Password'

        d = self.create_dialog(f'Enter {label}', parent=parent or self, modal=True, resizable=False)
        if reason:
            ttk.Label(d, text=reason, wraplength=380).pack(padx=12, pady=(10, 4), anchor='w')
        ttk.Label(d, text=f'Enter your {label.lower()} to unlock API credentials:').pack(padx=12, pady=(4, 4), anchor='w')

        sec_var = tk.StringVar()
        show_var = tk.BooleanVar(value=False)
        ent_kw = {'textvariable': sec_var, 'show': '*', 'width': 28}
        if is_pin:
            ent_kw.update(validate='key', validatecommand=self._pin_vcmd(d))
        ent = ttk.Entry(d, **ent_kw)
        ent.pack(padx=12, pady=4, fill='x')
        ent.focus_set()
        ttk.Checkbutton(d, text=f'Show {label}', variable=show_var,
                        command=lambda: ent.config(show='' if show_var.get() else '*')).pack(anchor='w', padx=12)
        err_lbl = ttk.Label(d, text='', style='Err.TLabel', wraplength=380)
        err_lbl.pack(padx=12, pady=4, anchor='w')
        unlocked = [False]

        def try_unlock(_=None):
            val = sec_var.get()
            try:
                self.cred_store.unlock(val)
            except InvalidSecretError:
                self._failed_unlocks += 1
                delay = min(3, self._failed_unlocks // 3)
                err_lbl.config(text=f'Incorrect {label.lower()}. Stored credentials were not modified.' +
                               (f' (Wait {delay}s)' if delay else ''))
                sec_var.set('')
                if delay:
                    ok_btn.config(state='disabled')
                    d.after(delay * 1000, lambda: ok_btn.config(state='normal') if d.winfo_exists() else None)
                return
            except CorruptCredentialsError as e:
                err_lbl.config(text=f'Credentials file appears corrupted: {e}. Use Forgot {label} to reset.')
                return
            self._failed_unlocks = 0
            self.provider.sync_credentials()
            unlocked[0] = True
            d.destroy()

        def forgot():
            if self.reset_credentials(d):
                d.destroy()

        ent.bind('<Return>', try_unlock)
        bt = ttk.Frame(d)
        bt.pack(fill='x', padx=12, pady=(6, 10))
        ok_btn = ttk.Button(bt, text='Unlock', command=try_unlock)
        ok_btn.pack(side='left', padx=(0, 4))
        ttk.Button(bt, text='Cancel', command=d.destroy).pack(side='left')
        ttk.Button(bt, text=f'Forgot {label}…', command=forgot).pack(side='right')
        self.wait_window(d)
        return unlocked[0]

    def show_provider_guide(self, pid, parent=None):
        g = PROVIDER_GUIDES.get(pid)
        if not g:
            return
        d = self.create_dialog(f'{g["name"]} — Setup Guide', 560, 440, parent=parent or self)
        ttk.Label(d, text=g['name'], font=('TkDefaultFont', 11, 'bold')).pack(anchor='w', padx=12, pady=(10, 2))
        ttk.Label(d, text=g['description'], wraplength=530).pack(anchor='w', padx=12, pady=2)
        ttk.Label(d, text=f'Metadata: {g["metadata_types"]}', style='Muted.TLabel').pack(anchor='w', padx=12)
        ttk.Label(d, text=f'Authentication: {g["auth_requirement"]}', style='Muted.TLabel').pack(anchor='w', padx=12, pady=(0, 6))

        sf = ttk.LabelFrame(d, text='Setup steps')
        sf.pack(fill='both', expand=True, padx=12, pady=4)
        txt = tk.Text(sf, wrap='word', height=10, font='TkDefaultFont', relief='flat')
        body = '\n'.join(f'{i}. {step}' for i, step in enumerate(g['setup_steps'], 1))
        if g.get('notes'):
            body += '\n\nNote: ' + g['notes']
        txt.insert('1.0', body)
        txt.config(state='disabled')
        txt.pack(fill='both', expand=True, padx=6, pady=6)

        lf = ttk.Frame(d)
        lf.pack(fill='x', padx=12, pady=4)
        for lbl, url in g.get('links', []):
            ttk.Button(lf, text=lbl, command=lambda u=url: webbrowser.open(u)).pack(side='left', padx=2, pady=2)
        ttk.Button(d, text='Close', command=d.destroy).pack(pady=(4, 10))

    def _ask_secret(self, parent, title, prompt, is_pin=False):
        d = self.create_dialog(title, parent=parent, modal=True, resizable=False)
        ttk.Label(d, text=prompt, wraplength=340).pack(padx=12, pady=(10, 4), anchor='w')
        v, show, out = tk.StringVar(), tk.BooleanVar(value=False), [None]
        kw = {'textvariable': v, 'show': '*', 'width': 28}
        if is_pin:
            kw.update(validate='key', validatecommand=self._pin_vcmd(d))
        ent = ttk.Entry(d, **kw)
        ent.pack(padx=12, pady=4, fill='x')
        ent.focus_set()
        ttk.Checkbutton(d, text='Show', variable=show,
                        command=lambda: ent.config(show='' if show.get() else '*')).pack(anchor='w', padx=12)

        def ok(_=None):
            out[0] = v.get()
            d.destroy()
        ent.bind('<Return>', ok)
        bt = ttk.Frame(d)
        bt.pack(pady=8)
        ttk.Button(bt, text='OK', command=ok).pack(side='left', padx=4)
        ttk.Button(bt, text='Cancel', command=d.destroy).pack(side='left')
        self.wait_window(d)
        return out[0]

    def _change_secret_dialog(self, parent):
        mode = self.cred_store.mode
        if mode not in ENCRYPTED_MODES:
            messagebox.showinfo('Change secret', 'Select PIN or Password mode first.', parent=parent)
            return
        is_pin = mode == 'pin'
        label = 'PIN' if is_pin else 'Password'
        d = self.create_dialog(f'Change {label}', parent=parent, modal=True, resizable=False)
        cur_v, new_v, cfm_v, show_v = tk.StringVar(), tk.StringVar(), tk.StringVar(), tk.BooleanVar(value=False)
        entries = []
        for i, (txt, var) in enumerate(((f'Current {label}:', cur_v), (f'New {label}:', new_v), (f'Confirm new {label}:', cfm_v))):
            ttk.Label(d, text=txt).grid(row=i, column=0, sticky='w', padx=10, pady=4)
            kw = {'textvariable': var, 'show': '*', 'width': 26}
            if is_pin:
                kw.update(validate='key', validatecommand=self._pin_vcmd(d))
            e = ttk.Entry(d, **kw)
            e.grid(row=i, column=1, padx=10, pady=4)
            entries.append(e)
        ttk.Checkbutton(d, text=f'Show {label}', variable=show_v,
                        command=lambda: [e.config(show='' if show_v.get() else '*') for e in entries]).grid(row=3, column=1, sticky='w', padx=10)
        msg = ttk.Label(d, text='', style='Err.TLabel', wraplength=340)
        msg.grid(row=4, column=0, columnspan=2, padx=10, pady=4, sticky='w')

        def apply():
            nv, cv = new_v.get(), cfm_v.get()
            if nv != cv:
                msg.config(text=f'New {label} and confirmation do not match.')
                return
            try:
                (validate_pin if is_pin else validate_password)(nv)
                self.cred_store.change_secret(cur_v.get(), nv)
            except (ValueError, CredentialError) as e:
                msg.config(text=str(e))
                return
            messagebox.showinfo(f'Change {label}', f'{label} updated successfully.', parent=d)
            d.destroy()

        bt = ttk.Frame(d)
        bt.grid(row=5, column=0, columnspan=2, pady=8)
        ttk.Button(bt, text='Save', command=apply).pack(side='left', padx=4)
        ttk.Button(bt, text='Cancel', command=d.destroy).pack(side='left')
        self.wait_window(d)

    def settings_dialog(self):
        d = self.create_dialog('Settings', 780, 640, modal=True)
        nb = ttk.Notebook(d)
        nb.pack(fill='both', expand=True, padx=8, pady=6)

        # ---- Tab 1: General
        gen = ttk.Frame(nb)
        nb.add(gen, text='General')
        bk = tk.BooleanVar(value=self.settings['backup'])
        sub = tk.BooleanVar(value=self.settings['subfolders'])
        auto = tk.BooleanVar(value=self.settings.get('auto_suggest', False))
        auto_next = tk.BooleanVar(value=self.settings.get('auto_next_after_save', False))
        auto_par = tk.BooleanVar(value=self.settings.get('auto_select_parent_genres', False))
        menu_hov = tk.BooleanVar(value=self.settings.get('menu_hover_open', False))
        show_chg = tk.BooleanVar(value=self.settings.get('show_change_indicators', True))
        theme_v = tk.StringVar(value=self.settings.get('theme', 'system'))
        ttk.Checkbutton(gen, text='Create a backup (.bak) before saving', variable=bk).pack(anchor='w', padx=12, pady=(10, 3))
        ttk.Checkbutton(gen, text='Include subfolders when adding a folder', variable=sub).pack(anchor='w', padx=12, pady=3)
        ttk.Checkbutton(gen, text='Automatically suggest genres when opening a book', variable=auto).pack(anchor='w', padx=12, pady=3)
        ttk.Checkbutton(gen, text='Automatically advance to next book after Save Current', variable=auto_next).pack(anchor='w', padx=12, pady=3)
        ttk.Checkbutton(gen, text='Automatically select parent genres when picking a subgenre', variable=auto_par).pack(anchor='w', padx=12, pady=3)
        ttk.Checkbutton(gen, text='Open top-level menus on hover without clicking (themed menu bar)', variable=menu_hov).pack(anchor='w', padx=12, pady=3)
        ttk.Checkbutton(gen, text='Show metadata change indicators (unsaved, saved, removed)', variable=show_chg).pack(anchor='w', padx=12, pady=3)
        tf = ttk.Frame(gen); tf.pack(fill='x', padx=12, pady=6)
        ttk.Label(tf, text='Appearance theme:').pack(side='left')
        for tv_val, tv_lbl in (('system', 'System default'), ('light', 'Light'), ('dark', 'Dark')):
            ttk.Radiobutton(tf, text=tv_lbl, value=tv_val, variable=theme_v).pack(side='left', padx=6)
        gb_row = ttk.Frame(gen); gb_row.pack(fill='x', padx=12, pady=6)
        ttk.Button(gb_row, text='Manage Genres…', command=lambda: self.manage_genres_dialog(d)).pack(side='left', padx=2)
        ttk.Button(gb_row, text='Provider Setup Wizard…', command=lambda: self.setup_wizard_dialog(d)).pack(side='left', padx=2)
        ttk.Button(gb_row, text='Configure EPUBCheck…', command=lambda: dialogs.open_epubcheck_setup(self, parent=d)).pack(side='left', padx=2)
        ttk.Button(gb_row, text='Export / Import Settings…', command=lambda: dialogs.open_export_import_settings(self)).pack(side='left', padx=2)
        ttk.Button(gb_row, text='Clear Recent Locations',
                   command=lambda: (self.clear_recent_locations(), messagebox.showinfo('Recent Locations', 'Saved recent folders and last-opened paths have been cleared.', parent=d))).pack(side='left', padx=2)
        cmode, cdir = active_config_mode()
        ttk.Label(gen, text=f'Configuration mode: {cmode.title()} ({cdir})', style='Muted.TLabel', wraplength=640).pack(anchor='w', padx=12, pady=(10, 2))

        # ---- Tab 1b: Metadata Lookup Policies & Persistent Cache
        ml_sf = ScrollableFrame(nb)
        nb.add(ml_sf, text='Metadata Lookup')
        ml = ml_sf.inner
        af_meta = tk.BooleanVar(value=self.settings.get('auto_fetch_metadata', False))
        aa_meta = tk.BooleanVar(value=self.settings.get('auto_apply_metadata', False))
        req_app = tk.BooleanVar(value=self.settings.get('require_manual_approval', True))
        use_add = tk.BooleanVar(value=self.settings.get('use_additional_providers', True))
        pres_man = tk.BooleanVar(value=self.settings.get('preserve_manual_edits', True))
        skip_amb = tk.BooleanVar(value=self.settings.get('skip_ambiguous', True))
        strat_v = tk.StringVar(value=self.settings.get('lookup_strategy', 'preferred_fallback'))
        cov_pol_v = tk.StringVar(value=self.settings.get('cover_policy', 'fill'))

        opt_f = ttk.LabelFrame(ml, text='Lookup Behavior (opt-in automation)')
        opt_f.pack(fill='x', padx=8, pady=4)
        for txt, var in (
            ('Automatically retrieve metadata when opening a book', af_meta),
            ('Automatically apply metadata according to field policies below', aa_meta),
            ('Require manual approval in Review Online Changes before applying', req_app),
            ('Use additional enabled providers for missing metadata', use_add),
            ('Preserve manually edited fields', pres_man),
            ('Skip ambiguous matches automatically during batch lookups', skip_amb),
        ):
            ttk.Checkbutton(opt_f, text=txt, variable=var).pack(anchor='w', padx=8, pady=1)
        sr = ttk.Frame(opt_f); sr.pack(fill='x', padx=8, pady=4)
        ttk.Label(sr, text='Lookup strategy:').pack(side='left')
        ttk.Combobox(sr, textvariable=strat_v, state='readonly', width=20,
                     values=('first_useful', 'preferred_fallback', 'merge_all')).pack(side='left', padx=4)
        ttk.Label(sr, text='  Cover policy:').pack(side='left')
        ttk.Combobox(sr, textvariable=cov_pol_v, state='readonly', width=12,
                     values=('keep', 'fill', 'suggest', 'replace')).pack(side='left', padx=4)

        pol_f = ttk.LabelFrame(ml, text='Per-Field Update Policies (independent of Keep cleanup checkboxes)')
        pol_f.pack(fill='x', padx=8, pady=4)
        cur_pol = dict(DEFAULT_METADATA_POLICIES)
        cur_pol.update(self.settings.get('metadata_policies') or {})
        pol_vars = {}
        pre_row = ttk.Frame(pol_f); pre_row.pack(fill='x', padx=6, pady=3)
        ttk.Label(pre_row, text='Preset:').pack(side='left')
        for pname, pdict in POLICY_PRESETS.items():
            ttk.Button(pre_row, text=pname,
                       command=lambda pd=pdict: [pol_vars[k].set(pd[k]) for k in pol_vars if k in pd]).pack(side='left', padx=3)
        pgrid = ttk.Frame(pol_f); pgrid.pack(fill='x', padx=6, pady=2)
        for i, fk in enumerate(POLICY_FIELDS):
            pol_vars[fk] = tk.StringVar(value=cur_pol.get(fk, 'fill'))
            r_i, c_i = divmod(i, 2)
            ttk.Label(pgrid, text=batch.LABELS.get(fk, 'Cover') + ':').grid(row=r_i, column=c_i * 2, sticky='w', padx=4, pady=2)
            ttk.Combobox(pgrid, textvariable=pol_vars[fk], state='readonly', width=12,
                         values=(TAG_POLICY_MODES if fk == 'tags' else POLICY_MODES)).grid(row=r_i, column=c_i * 2 + 1, padx=4, pady=2, sticky='w')

        # Session Cache controls (RAM only)
        cf_f = ttk.LabelFrame(ml, text='Session Cache (RAM Only)')
        cf_f.pack(fill='x', padx=8, pady=4)
        crow = ttk.Frame(cf_f); crow.pack(fill='x', padx=6, pady=3)
        ttk.Label(
            crow,
            text='Provider responses and temporary cover previews are cached in memory for the current session only.',
            style='Muted.TLabel',
        ).pack(side='left')
        cstats_lbl = ttk.Label(cf_f, text='', style='Muted.TLabel')
        cstats_lbl.pack(anchor='w', padx=6, pady=2)

        def refresh_cstats():
            st = self.cache.stats()
            cstats_lbl.config(text=f'In-memory entries: {st["meta_entries"]} ({st["work_entries"]} work, {st["edition_entries"]} edition) · '
                              f'Temporary covers: {st["cover_files"]} ({st["cover_bytes"] / 1024:.0f} KB)')
        def clear_cache_btn():
            self.cache.clear_all()
            refresh_cstats()
            messagebox.showinfo('Cache cleared', 'In-memory session cache cleared.', parent=d)
        ttk.Button(crow, text='Clear Session Cache', command=clear_cache_btn).pack(side='right')
        refresh_cstats()

        # ---- Tab 2: Providers & Credential Security
        prv_sf = ScrollableFrame(nb)
        nb.add(prv_sf, text='Providers')
        prv = prv_sf.inner

        order = list(self.provider.order)
        en_vars = {pid: tk.BooleanVar(value=self.provider.enabled.get(pid, pid != 'hardcover')) for pid in PROVIDER_LABELS}

        pf = ttk.LabelFrame(prv, text='Metadata Providers (priority top to bottom)')
        pf.pack(fill='x', padx=8, pady=6)
        p_row = ttk.Frame(pf)
        p_row.pack(fill='x', padx=6, pady=4)
        plb = tk.Listbox(p_row, height=3, exportselection=False)
        plb.pack(side='left', fill='x', expand=True)
        pbt = ttk.Frame(p_row)
        pbt.pack(side='left', padx=6)

        def draw_order(sel_idx=0):
            plb.delete(0, 'end')
            for pid in order:
                mark = '✓' if en_vars[pid].get() else '✗'
                plb.insert('end', f'[{mark}] {PROVIDER_LABELS[pid]}')
            if order:
                plb.selection_set(max(0, min(sel_idx, len(order) - 1)))

        def move_p(delta):
            sel = plb.curselection()
            if not sel:
                return
            i, j = sel[0], sel[0] + delta
            if 0 <= j < len(order):
                order[i], order[j] = order[j], order[i]
                draw_order(j)

        def toggle_p():
            sel = plb.curselection()
            if not sel:
                return
            pid = order[sel[0]]
            en_vars[pid].set(not en_vars[pid].get())
            draw_order(sel[0])
            refresh_statuses()

        ttk.Button(pbt, text='Move Up', width=12, command=lambda: move_p(-1)).pack(pady=1)
        ttk.Button(pbt, text='Move Down', width=12, command=lambda: move_p(1)).pack(pady=1)
        ttk.Button(pbt, text='Enable/Disable', width=12, command=toggle_p).pack(pady=1)
        draw_order()

        # Per-provider cards with setup guides, links, masked credentials, and Test Connection
        cred_vars = {}
        cred_entries = {}
        status_lbls = {}
        show_creds = tk.BooleanVar(value=False)

        def load_cred_vars():
            for pid in ('googlebooks', 'hardcover'):
                if self.cred_store.is_locked:
                    cred_vars[pid].set('')
                    cred_entries[pid].config(state='disabled')
                else:
                    cred_entries[pid].config(state='normal')
                    cred_vars[pid].set(self.cred_store.get(pid))

        def refresh_statuses():
            for pid, lbl in status_lbls.items():
                if not en_vars[pid].get():
                    st = 'Provider disabled'
                else:
                    st = self.provider.provider_status(pid)
                lbl.config(text=f'Status: {st}')

        def run_test(pid):
            status_lbls[pid].config(text='Status: Testing connection…')
            override = None
            if pid in cred_vars and not self.cred_store.is_locked:
                override = cred_vars[pid].get().strip()

            def worker():
                st, detail = self.provider.test_connection(pid, cancel_event=self.closing, override_secret=override)
                self._post(lambda s=st, det=detail: _done(pid, s, det))

            def _done(p_id, s, det):
                if not d.winfo_exists():
                    return
                status_lbls[p_id].config(text=f'Status: {s} — {det}')

            threading.Thread(target=worker, daemon=True).start()

        for pid in ('openlibrary', 'googlebooks', 'hardcover'):
            g = PROVIDER_GUIDES[pid]
            card = ttk.LabelFrame(prv, text=g['name'])
            card.pack(fill='x', padx=8, pady=4)
            ttk.Label(card, text=f'{g["description"]} ({g["metadata_types"]})', wraplength=620).pack(anchor='w', padx=6, pady=(2, 0))
            ttk.Label(card, text=f'Auth: {g["auth_requirement"]}', style='Muted.TLabel').pack(anchor='w', padx=6)
            sl = ttk.Label(card, text='', style='Accent.TLabel', wraplength=620)
            sl.pack(anchor='w', padx=6, pady=(0, 3))
            status_lbls[pid] = sl

            if g['requires_key']:
                kr = ttk.Frame(card)
                kr.pack(fill='x', padx=6, pady=2)
                ttk.Label(kr, text=g['key_label'] + ':').pack(side='left')
                cv = cred_vars[pid] = tk.StringVar()
                ce = cred_entries[pid] = ttk.Entry(kr, textvariable=cv, show='*', width=34)
                ce.pack(side='left', fill='x', expand=True, padx=4)

            br = ttk.Frame(card)
            br.pack(fill='x', padx=6, pady=(2, 4))
            if g['get_key_url']:
                ttk.Button(br, text=g['get_key_label'], command=lambda u=g['get_key_url']: webbrowser.open(u)).pack(side='left', padx=2)
            ttk.Button(br, text='Setup Guide', command=lambda p_id=pid: self.show_provider_guide(p_id, d)).pack(side='left', padx=2)
            ttk.Button(br, text='Official Docs', command=lambda u=g['docs_url']: webbrowser.open(u)).pack(side='left', padx=2)
            ttk.Button(br, text='Test Connection', command=lambda p_id=pid: run_test(p_id)).pack(side='left', padx=2)

        ttk.Checkbutton(
            prv, text='Show API credentials', variable=show_creds,
            command=lambda: [e.config(show='' if show_creds.get() else '*') for e in cred_entries.values()],
        ).pack(anchor='w', padx=10, pady=(0, 4))

        # ---- Credential Security section
        sec_f = ttk.LabelFrame(prv, text='Credential Security')
        sec_f.pack(fill='x', padx=8, pady=6)
        ttk.Label(
            sec_f,
            text='Security levels are relative guidance, not guarantees. A predictable password may be weaker '
                 'than a sufficiently long random PIN. Local encryption protects credentials at rest only.',
            wraplength=620, style='Muted.TLabel',
        ).pack(anchor='w', padx=6, pady=(4, 6))

        mode_var = tk.StringVar(value=self.cred_store.mode)
        mode_specs = [
            ('plaintext', '●', '#d93025', 'Low Security — Plaintext (stored locally without encryption)'),
            ('pin', '●', '#e67e22', 'Medium Security — PIN (4–12 digits, AES-256-GCM + Scrypt)'),
            ('password', '●', '#1e8e3e', 'High Security — Password (12+ chars, AES-256-GCM + Scrypt)'),
            ('session', '○', '#5f6368', 'Session Only (kept in memory only, never saved to disk)'),
        ]
        for val, icon, color, text in mode_specs:
            mr = ttk.Frame(sec_f)
            mr.pack(fill='x', padx=8, pady=1)
            tk.Label(mr, text=icon, fg=color, font=('TkDefaultFont', 11, 'bold')).pack(side='left', padx=(0, 4))
            ttk.Radiobutton(mr, text=text, value=val, variable=mode_var, command=lambda: render_auth_panel()).pack(side='left')

        # Dynamic auth setup panel
        auth_panel = ttk.Frame(sec_f)
        auth_panel.pack(fill='x', padx=14, pady=4)
        pin1_v, pin2_v, show_pin_v = tk.StringVar(), tk.StringVar(), tk.BooleanVar(value=False)
        pw1_v, pw2_v, show_pw_v = tk.StringVar(), tk.StringVar(), tk.BooleanVar(value=False)

        def render_auth_panel():
            for w in auth_panel.winfo_children():
                w.destroy()
            m = mode_var.get()
            if m == 'plaintext':
                tk.Label(auth_panel, fg='#b91c1c', justify='left', wraplength=600,
                         text='Warning: Plaintext mode saves API keys unencrypted to credentials.json on disk. '
                              'Anyone with file access or backups can read them.').pack(anchor='w', pady=2)
            elif m == 'session':
                ttk.Label(auth_panel, style='Muted.TLabel',
                          text='Credentials remain in memory for this session only and must be re-entered after restart.').pack(anchor='w', pady=2)
            elif m == 'pin':
                f = ttk.Frame(auth_panel)
                f.pack(fill='x')
                vcmd = self._pin_vcmd(auth_panel)
                ttk.Label(f, text='Choose PIN (4–12 digits):').grid(row=0, column=0, sticky='w', pady=2)
                e1 = ttk.Entry(f, textvariable=pin1_v, show='*', width=18, validate='key', validatecommand=vcmd)
                e1.grid(row=0, column=1, padx=6, pady=2, sticky='w')
                ttk.Label(f, text='Confirm PIN:').grid(row=1, column=0, sticky='w', pady=2)
                e2 = ttk.Entry(f, textvariable=pin2_v, show='*', width=18, validate='key', validatecommand=vcmd)
                e2.grid(row=1, column=1, padx=6, pady=2, sticky='w')
                ttk.Checkbutton(f, text='Show PIN', variable=show_pin_v,
                                command=lambda: (e1.config(show='' if show_pin_v.get() else '*'),
                                                 e2.config(show='' if show_pin_v.get() else '*'))).grid(row=0, column=2, padx=4)
                warn = ttk.Label(auth_panel, style='Warn.TLabel', wraplength=600,
                                 text='Recommend 8–12 random digits. Short or predictable PINs are vulnerable to offline brute-force attacks.')
                warn.pack(anchor='w', pady=(2, 0))

                def upd_pin_warn(*_):
                    n = len(pin1_v.get())
                    if 0 < n < 8:
                        warn.config(text=f'{n} digits — short PINs are vulnerable to offline brute-force attacks (8–12 random digits recommended).')
                    else:
                        warn.config(text='Recommend 8–12 random digits. Short or predictable PINs are vulnerable to offline brute-force attacks.')
                pin1_v.trace_add('write', upd_pin_warn)
            elif m == 'password':
                f = ttk.Frame(auth_panel)
                f.pack(fill='x')
                ttk.Label(f, text='Choose Password (12+ chars):').grid(row=0, column=0, sticky='w', pady=2)
                e1 = ttk.Entry(f, textvariable=pw1_v, show='*', width=30)
                e1.grid(row=0, column=1, padx=6, pady=2, sticky='w')
                ttk.Label(f, text='Confirm Password:').grid(row=1, column=0, sticky='w', pady=2)
                e2 = ttk.Entry(f, textvariable=pw2_v, show='*', width=30)
                e2.grid(row=1, column=1, padx=6, pady=2, sticky='w')
                ttk.Checkbutton(f, text='Show Password', variable=show_pw_v,
                                command=lambda: (e1.config(show='' if show_pw_v.get() else '*'),
                                                 e2.config(show='' if show_pw_v.get() else '*'))).grid(row=0, column=2, padx=4)
                guide = ttk.Label(auth_panel, style='Muted.TLabel', wraplength=600, text=password_guidance(pw1_v.get()))
                guide.pack(anchor='w', pady=(2, 0))
                pw1_v.trace_add('write', lambda *_: guide.config(text=password_guidance(pw1_v.get())) if guide.winfo_exists() else None)

        render_auth_panel()

        # Unlock behavior
        ul_var = tk.StringVar(value=self.settings.get('credential_unlock', 'on_demand'))
        ul_f = ttk.Frame(sec_f)
        ul_f.pack(fill='x', padx=8, pady=(4, 2))
        ttk.Label(ul_f, text='Unlock encrypted credentials:').pack(side='left')
        ttk.Radiobutton(ul_f, text='When first using an authenticated API', value='on_demand', variable=ul_var).pack(side='left', padx=6)
        ttk.Radiobutton(ul_f, text='When starting the application', value='on_startup', variable=ul_var).pack(side='left', padx=6)

        # Credential action buttons
        act_f = ttk.Frame(sec_f)
        act_f.pack(fill='x', padx=8, pady=(4, 6))

        def do_apply_security():
            target = mode_var.get()
            old_mode = self.cred_store.mode
            # If leaving encrypted mode, authenticate first
            cur_sec = None
            if self.cred_store.is_encrypted:
                is_old_pin = (self.cred_store.stored_auth_type() or old_mode) == 'pin'
                cur_sec = self._ask_secret(d, 'Authenticate', f'Enter current {"PIN" if is_old_pin else "password"} to continue:', is_pin=is_old_pin)
                if cur_sec is None:
                    return
                try:
                    self.cred_store.verify_current_secret(cur_sec)
                except CredentialError as e:
                    messagebox.showerror('Authentication failed', str(e), parent=d)
                    return

            # Gather credentials (from entries if unlocked, otherwise existing decrypted)
            creds = {pid: cred_vars[pid].get().strip() for pid in ('googlebooks', 'hardcover')} if not self.cred_store.is_locked else None

            # Confirm security downgrade or switch to plaintext
            if MODE_RANK[target] < MODE_RANK[old_mode] and target != 'session':
                if not messagebox.askyesno(
                    'Confirm lower security level',
                    f'Switch credential storage from {old_mode.upper()} to {target.upper()}?' +
                    ('\n\nPlaintext stores API keys unencrypted on disk.' if target == 'plaintext' else ''),
                    parent=d,
                ):
                    return
            elif target == 'plaintext' and old_mode != 'plaintext':
                if not messagebox.askyesno('Confirm Plaintext storage',
                                           'Store API credentials unencrypted in credentials.json?', parent=d):
                    return

            new_sec = None
            if target == 'pin':
                p1, p2 = pin1_v.get(), pin2_v.get()
                if p1 != p2:
                    messagebox.showerror('PIN mismatch', 'PIN and Confirm PIN do not match.', parent=d)
                    return
                try:
                    validate_pin(p1)
                except ValueError as e:
                    messagebox.showerror('Invalid PIN', str(e), parent=d)
                    return
                new_sec = p1
            elif target == 'password':
                p1, p2 = pw1_v.get(), pw2_v.get()
                if p1 != p2:
                    messagebox.showerror('Password mismatch', 'Password and Confirm Password do not match.', parent=d)
                    return
                try:
                    validate_password(p1)
                except ValueError as e:
                    messagebox.showerror('Invalid password', str(e), parent=d)
                    return
                new_sec = p1

            was_plaintext = old_mode == 'plaintext' and self.cred_store.plain_path.exists()
            try:
                if target == old_mode and target in ('session', 'plaintext'):
                    self.cred_store.set_credentials(creds or {})
                else:
                    self.cred_store.migrate(target, current_secret=cur_sec, new_secret=new_sec, creds_override=creds)
            except (ValueError, CredentialError, OSError) as e:
                messagebox.showerror('Credential error', str(e), parent=d)
                return

            pin1_v.set(''); pin2_v.set(''); pw1_v.set(''); pw2_v.set('')
            self.settings['credential_mode'] = self.cred_store.mode
            save_settings(self.settings)
            self.provider.sync_credentials()
            load_cred_vars()
            refresh_statuses()
            extra = ('\n\nNote: Old backups or filesystem snapshots may still contain previously stored plaintext credentials.'
                     if was_plaintext and target != 'plaintext' else '')
            messagebox.showinfo('Credentials saved', f'Credential storage updated ({self.cred_store.mode}).{extra}', parent=d)

        def do_unlock():
            if self.prompt_unlock(d):
                load_cred_vars()
                refresh_statuses()

        def do_lock():
            self.lock_credentials()
            load_cred_vars()
            refresh_statuses()

        def do_reset():
            if self.reset_credentials(d):
                mode_var.set('session')
                render_auth_panel()
                load_cred_vars()
                refresh_statuses()

        ttk.Button(act_f, text='Save Credentials & Security', command=do_apply_security).pack(side='left', padx=2)
        ttk.Button(act_f, text='Change PIN/Password', command=lambda: self._change_secret_dialog(d)).pack(side='left', padx=2)
        ttk.Button(act_f, text='Unlock', command=do_unlock).pack(side='left', padx=2)
        ttk.Button(act_f, text='Lock', command=do_lock).pack(side='left', padx=2)
        ttk.Button(act_f, text='Reset Credentials', command=do_reset).pack(side='left', padx=2)

        load_cred_vars()
        refresh_statuses()

        # ---- Tab 3: Filename Template & Auto-Rename
        fnf = ttk.Frame(nb)
        nb.add(fnf, text='Filename')
        auto_ren_v = tk.BooleanVar(value=self.settings.get('auto_rename_on_save', False))
        tpl_var = tk.StringVar(value=self.settings.get('filename_template', '{author} - {title}'))
        sep_var = tk.StringVar(value=self.settings.get('rename_author_sep', ' & '))
        sp_var = tk.StringVar(value=self.settings.get('rename_space_mode', 'keep'))
        col_var = tk.StringVar(value=self.settings.get('rename_collision_policy', 'skip'))
        ttk.Checkbutton(fnf, text='Automatically rename files when saving (disabled by default)', variable=auto_ren_v).pack(anchor='w', padx=10, pady=(10, 4))
        ttk.Label(fnf, text='Filename template:').pack(anchor='w', padx=10, pady=(4, 2))
        tcb = ttk.Combobox(fnf, textvariable=tpl_var, values=renamer.TEMPLATE_PRESETS, width=48)
        tcb.pack(fill='x', padx=10)
        ph_f = ttk.Frame(fnf); ph_f.pack(fill='x', padx=10, pady=4)
        ttk.Label(ph_f, text='Insert:').pack(side='left')
        for p in renamer.PLACEHOLDERS:
            ttk.Button(ph_f, text='{' + p + '}', width=len(p) + 2,
                       command=lambda tok='{' + p + '}': tpl_var.set(tpl_var.get() + tok)).pack(side='left', padx=1)
        opt_r = ttk.Frame(fnf); opt_r.pack(fill='x', padx=10, pady=4)
        ttk.Label(opt_r, text='Multi-author separator:').pack(side='left')
        ttk.Entry(opt_r, textvariable=sep_var, width=8).pack(side='left', padx=4)
        ttk.Label(opt_r, text='  Spaces:').pack(side='left')
        ttk.Combobox(opt_r, textvariable=sp_var, state='readonly', width=11, values=renamer.SPACE_MODES).pack(side='left', padx=4)
        ttk.Label(opt_r, text='  Collisions:').pack(side='left')
        ttk.Combobox(opt_r, textvariable=col_var, state='readonly', width=12, values=renamer.COLLISION_POLICIES).pack(side='left', padx=4)
        sample_lbl = ttk.Label(fnf, text='', style='Accent.TLabel')
        sample_lbl.pack(anchor='w', padx=10, pady=6)
        sample_fields = {'title': 'The Great Gatsby', 'title_sort': 'Great Gatsby, The', 'authors': ['F. Scott Fitzgerald', 'Co Author'],
                         'author_sort': 'Fitzgerald, F. Scott', 'series': 'Classics', 'series_index': '1',
                         'date': '1925', 'publisher': 'Scribner', 'language': 'en', 'isbn': '9780743273565'}

        def upd_sample(*_):
            try:
                sample_lbl.config(text='Preview: ' + renamer.render_filename(
                    sample_fields, tpl_var.get(), author_sep=sep_var.get(), space_mode=sp_var.get()))
            except ValueError as e:
                sample_lbl.config(text=f'Invalid template: {e}')
        for v in (tpl_var, sep_var, sp_var):
            v.trace_add('write', upd_sample)
        upd_sample()

        # ---- Tab 5: Metadata Layout (per-format field visibility)
        mlay = ttk.Frame(nb)
        nb.add(mlay, text='Metadata Layout')
        _FAM_SPECS = (
            ('epub', 'EPUB', documents.EPUB_CAPS),
            ('pdf', 'PDF', documents.PDF_CAPS),
            ('fb2', 'FictionBook (FB2 / FB2.ZIP / FBZ / FB2.GZ)', documents.FB2_CAPS),
            ('comic', 'Comic Book (CBZ / CBT)', documents.CBZ_CAPS),
        )
        _MINIMAL_KEYS = {'title', 'authors', 'tags', 'series', 'series_index', 'description'}
        fv_draft = copy.deepcopy(self.settings.get('field_visibility') or {})
        fam_var = tk.StringVar(value='epub')

        ftop = ttk.Frame(mlay); ftop.pack(fill='x', padx=10, pady=(8, 4))
        ttk.Label(ftop, text='Format profile:').pack(side='left')
        for fkey, flbl, _ in _FAM_SPECS:
            ttk.Radiobutton(ftop, text=flbl.split(' (')[0], value=fkey, variable=fam_var).pack(side='left', padx=6)
        ttk.Label(
            mlay, style='Muted.TLabel', wraplength=700,
            text='Choose which supported metadata fields appear in the editor. Hiding a field never clears or modifies its metadata, Keep state, batch rules, or lookup values.',
        ).pack(anchor='w', padx=10, pady=(0, 6))

        fgrid = ttk.Frame(mlay); fgrid.pack(fill='both', expand=True, padx=12, pady=4)
        vis_vars = {}
        vis_cbs = {}
        all_specs = BASIC + ADV
        for idx, (fk, flab, _kind) in enumerate(all_specs):
            v = tk.BooleanVar(value=True)
            vis_vars[fk] = v
            cb = ttk.Checkbutton(fgrid, text=flab, variable=v)
            cb.grid(row=idx // 3, column=idx % 3, sticky='w', padx=8, pady=3)
            vis_cbs[fk] = cb

        _fam_caps = {fkey: caps for fkey, _, caps in _FAM_SPECS}
        _loading_fam = [False]

        def _sync_fam_ui(*_):
            _loading_fam[0] = True
            fam = fam_var.get()
            caps = _fam_caps[fam]
            fmap = fv_draft.get(fam) or {}
            for fk, _flab, _ in all_specs:
                sup = fk in caps.writable_fields
                if sup:
                    vis_cbs[fk].config(state='normal')
                    vis_vars[fk].set(bool(fmap.get(fk, True)))
                else:
                    vis_vars[fk].set(False)
                    vis_cbs[fk].config(state='disabled')
            _loading_fam[0] = False

        def _on_vis_toggle(*_):
            if _loading_fam[0]:
                return
            fam = fam_var.get()
            caps = _fam_caps[fam]
            fv_draft[fam] = {fk: bool(vis_vars[fk].get()) for fk in caps.writable_fields}

        for v in vis_vars.values():
            v.trace_add('write', _on_vis_toggle)
        fam_var.trace_add('write', _sync_fam_ui)
        _sync_fam_ui()

        def _lay_show_all():
            fam = fam_var.get()
            fv_draft[fam] = {fk: True for fk in _fam_caps[fam].writable_fields}
            _sync_fam_ui()

        def _lay_default():
            fv_draft.pop(fam_var.get(), None)
            _sync_fam_ui()

        def _lay_minimal():
            fam = fam_var.get()
            fv_draft[fam] = {fk: (fk in _MINIMAL_KEYS) for fk in _fam_caps[fam].writable_fields}
            _sync_fam_ui()

        reset_layout_requested = [False]

        def _lay_reset_all():
            fv_draft.clear()
            reset_layout_requested[0] = True
            _sync_fam_ui()

        lbt = ttk.Frame(mlay); lbt.pack(fill='x', padx=10, pady=8)
        ttk.Button(lbt, text='Show All', command=_lay_show_all).pack(side='left', padx=3)
        ttk.Button(lbt, text='Default Layout', command=_lay_default).pack(side='left', padx=3)
        ttk.Button(lbt, text='Minimal Layout', command=_lay_minimal).pack(side='left', padx=3)
        ttk.Button(lbt, text='Reset Layout', command=_lay_reset_all).pack(side='left', padx=3)

        def ok():
            if self.cred_store.mode in ('session', 'plaintext') and mode_var.get() == self.cred_store.mode:
                self.cred_store.set_credentials({pid: cred_vars[pid].get().strip() for pid in ('googlebooks', 'hardcover')})
            self.settings.update(
                backup=bk.get(),
                subfolders=sub.get(),
                auto_suggest=auto.get(),
                auto_next_after_save=auto_next.get(),
                auto_select_parent_genres=auto_par.get(),
                menu_hover_open=menu_hov.get(),
                show_change_indicators=show_chg.get(),
                field_visibility=copy.deepcopy(fv_draft),
                theme=theme_v.get(),
                auto_fetch_metadata=af_meta.get(),
                auto_apply_metadata=aa_meta.get(),
                require_manual_approval=req_app.get(),
                use_additional_providers=use_add.get(),
                preserve_manual_edits=pres_man.get(),
                skip_ambiguous=skip_amb.get(),
                lookup_strategy=strat_v.get(),
                cover_policy=cov_pol_v.get(),
                metadata_policies={k: v.get() for k, v in pol_vars.items()},
                providers=list(order),
                enabled_providers={pid: en_vars[pid].get() for pid in PROVIDER_LABELS},
                credential_mode=self.cred_store.mode,
                credential_unlock=ul_var.get(),
                filename_template=tpl_var.get().strip() or '{author} - {title}',
                auto_rename_on_save=auto_ren_v.get(),
                rename_author_sep=sep_var.get() or ' & ',
                rename_space_mode=sp_var.get(),
                rename_collision_policy=col_var.get(),
            )
            self.provider.configure(self.settings)
            if reset_layout_requested[0]:
                self.reset_layout()
            self.apply_theme()
            if self.cur:
                self._apply_format_capabilities(self.cur)
                self._update_change_indicators(self.cur)
            save_settings(self.settings)
            d.destroy()

        bt = ttk.Frame(d)
        bt.pack(pady=6)
        ttk.Button(bt, text='OK', command=ok).pack(side='left', padx=4)
        ttk.Button(bt, text='Cancel', command=d.destroy).pack(side='left')

    def setup_wizard_dialog(self, parent=None):
        """Optional first-time provider & credential security setup wizard."""
        d = self.create_dialog('Metadata Provider Setup Wizard', 700, 520, parent=parent or self, modal=True)
        ttk.Label(d, text='Optional Online Metadata Setup', font=('TkDefaultFont', 11, 'bold')).pack(anchor='w', padx=12, pady=(10, 2))
        ttk.Label(
            d, wraplength=600,
            text=f'{APP_NAME} works completely offline. Optionally configure online metadata providers below, '
                 'or click Skip to continue offline. Open Library works immediately with no account or API key.',
        ).pack(anchor='w', padx=12, pady=(0, 6))

        ol_v = tk.BooleanVar(value=self.provider.enabled.get('openlibrary', True))
        gb_v = tk.BooleanVar(value=self.provider.enabled.get('googlebooks', True))
        hc_v = tk.BooleanVar(value=self.provider.enabled.get('hardcover', False))
        gb_k = tk.StringVar(value='' if self.cred_store.is_locked else self.cred_store.get('googlebooks'))
        hc_t = tk.StringVar(value='' if self.cred_store.is_locked else self.cred_store.get('hardcover'))
        test_lbl = ttk.Label(d, text='', style='Accent.TLabel', wraplength=600)

        def quick_test(pid, sec=None):
            test_lbl.config(text=f'Testing {PROVIDER_LABELS[pid]}…')

            def worker():
                st, det = self.provider.test_connection(pid, cancel_event=self.closing, override_secret=sec)
                self._post(lambda: test_lbl.config(text=f'{PROVIDER_LABELS[pid]}: {st} — {det}') if d.winfo_exists() else None)
            threading.Thread(target=worker, daemon=True).start()

        pf = ttk.LabelFrame(d, text='1. Choose providers')
        pf.pack(fill='x', padx=12, pady=4)
        r0 = ttk.Frame(pf); r0.pack(fill='x', padx=6, pady=2)
        ttk.Checkbutton(r0, text='Open Library (no key required)', variable=ol_v).pack(side='left')
        ttk.Button(r0, text='Guide', command=lambda: self.show_provider_guide('openlibrary', d)).pack(side='right', padx=2)
        ttk.Button(r0, text='Test', command=lambda: quick_test('openlibrary')).pack(side='right', padx=2)

        r1 = ttk.Frame(pf); r1.pack(fill='x', padx=6, pady=2)
        ttk.Checkbutton(r1, text='Google Books API key:', variable=gb_v).pack(side='left')
        ttk.Entry(r1, textvariable=gb_k, show='*', width=26).pack(side='left', padx=4, fill='x', expand=True)
        ttk.Button(r1, text='Get Key', command=lambda: webbrowser.open(PROVIDER_GUIDES['googlebooks']['get_key_url'])).pack(side='left', padx=2)
        ttk.Button(r1, text='Guide', command=lambda: self.show_provider_guide('googlebooks', d)).pack(side='left', padx=2)
        ttk.Button(r1, text='Test', command=lambda: quick_test('googlebooks', gb_k.get().strip())).pack(side='left', padx=2)

        r2 = ttk.Frame(pf); r2.pack(fill='x', padx=6, pady=2)
        ttk.Checkbutton(r2, text='Hardcover API token:', variable=hc_v).pack(side='left')
        ttk.Entry(r2, textvariable=hc_t, show='*', width=26).pack(side='left', padx=4, fill='x', expand=True)
        ttk.Button(r2, text='Get Token', command=lambda: webbrowser.open(PROVIDER_GUIDES['hardcover']['get_key_url'])).pack(side='left', padx=2)
        ttk.Button(r2, text='Guide', command=lambda: self.show_provider_guide('hardcover', d)).pack(side='left', padx=2)
        ttk.Button(r2, text='Test', command=lambda: quick_test('hardcover', hc_t.get().strip())).pack(side='left', padx=2)
        test_lbl.pack(anchor='w', padx=12, pady=2)

        sf = ttk.LabelFrame(d, text='2. Choose credential storage security (if entering API keys)')
        sf.pack(fill='x', padx=12, pady=4)
        wmode = tk.StringVar(value=self.cred_store.mode if self.cred_store.mode in ('session', 'plaintext', 'pin', 'password') else 'session')
        wsec1, wsec2 = tk.StringVar(), tk.StringVar()
        for val, lbl in (('session', 'Session Only (recommended default — memory only)'),
                         ('plaintext', 'Low Security — Plaintext (unencrypted local file)'),
                         ('pin', 'Medium Security — PIN (4–12 digits, encrypted)'),
                         ('password', 'High Security — Password (12+ chars, encrypted)')):
            ttk.Radiobutton(sf, text=lbl, value=val, variable=wmode, command=lambda: draw_wsec()).pack(anchor='w', padx=8)
        ws_box = ttk.Frame(sf); ws_box.pack(fill='x', padx=14, pady=4)

        def draw_wsec():
            for w in ws_box.winfo_children():
                w.destroy()
            m = wmode.get()
            if m in ('pin', 'password'):
                kw = {'show': '*', 'width': 24}
                if m == 'pin':
                    kw.update(validate='key', validatecommand=self._pin_vcmd(ws_box))
                ttk.Label(ws_box, text='PIN:' if m == 'pin' else 'Password:').grid(row=0, column=0, sticky='w')
                ttk.Entry(ws_box, textvariable=wsec1, **kw).grid(row=0, column=1, padx=4)
                ttk.Label(ws_box, text='Confirm:').grid(row=0, column=2, sticky='w')
                ttk.Entry(ws_box, textvariable=wsec2, **kw).grid(row=0, column=3, padx=4)
        draw_wsec()

        def finish():
            m = wmode.get()
            creds = {'googlebooks': gb_k.get().strip(), 'hardcover': hc_t.get().strip()}
            if any(creds.values()) or m != self.cred_store.mode:
                sec = None
                if m in ('pin', 'password'):
                    if wsec1.get() != wsec2.get():
                        messagebox.showerror('Mismatch', 'Confirmation does not match.', parent=d)
                        return
                    try:
                        (validate_pin if m == 'pin' else validate_password)(wsec1.get())
                    except ValueError as e:
                        messagebox.showerror('Invalid secret', str(e), parent=d)
                        return
                    sec = wsec1.get()
                try:
                    if not self.cred_store.is_encrypted:
                        self.cred_store.migrate(m, new_secret=sec, creds_override=creds)
                except (ValueError, CredentialError, OSError) as e:
                    messagebox.showerror('Credential error', str(e), parent=d)
                    return
            self.settings['enabled_providers'] = {'openlibrary': ol_v.get(), 'googlebooks': gb_v.get(), 'hardcover': hc_v.get()}
            self.settings['credential_mode'] = self.cred_store.mode
            self.settings['setup_wizard_seen'] = True
            self.provider.configure(self.settings)
            save_settings(self.settings)
            d.destroy()

        def skip():
            self.settings['setup_wizard_seen'] = True
            save_settings(self.settings)
            d.destroy()

        bt = ttk.Frame(d)
        bt.pack(pady=8)
        ttk.Button(bt, text='Save & Finish', command=finish).pack(side='left', padx=4)
        ttk.Button(bt, text='Skip (Continue Offline)', command=skip).pack(side='left', padx=4)

    def manage_genres_dialog(self, parent):
        d = self.create_dialog('Manage Genres', 620, 480, parent=parent, modal=True)
        nb = ttk.Notebook(d)
        nb.pack(fill='both', expand=True, padx=8, pady=6)

        # Tab 1: Genres
        gf = ttk.Frame(nb)
        nb.add(gf, text='Genres')
        glb = tk.Listbox(gf)
        glb.pack(side='left', fill='both', expand=True, padx=(4, 0), pady=4)
        gsb = ttk.Scrollbar(gf, command=glb.yview)
        glb.configure(yscrollcommand=gsb.set)
        gsb.pack(side='left', fill='y', pady=4)
        gbt = ttk.Frame(gf)
        gbt.pack(side='left', fill='y', padx=8, pady=4)

        # Tab 2: Aliases
        af = ttk.Frame(nb)
        nb.add(af, text='Aliases')
        atv = ttk.Treeview(af, columns=('alias', 'target'), show='headings')
        atv.heading('alias', text='Alias')
        atv.heading('target', text='Catalog Genre')
        atv.pack(fill='both', expand=True, padx=4, pady=4)
        aed = ttk.Frame(af)
        aed.pack(fill='x', padx=4, pady=4)
        a_var, t_var = tk.StringVar(), tk.StringVar()
        ttk.Label(aed, text='Alias:').pack(side='left')
        ttk.Entry(aed, textvariable=a_var, width=18).pack(side='left', padx=3)
        ttk.Label(aed, text='→').pack(side='left')
        t_cb = ttk.Combobox(aed, textvariable=t_var, state='readonly', width=20)
        t_cb.pack(side='left', padx=3)

        # Tab 3: Hierarchy (Parent genres)
        hf = ttk.Frame(nb)
        nb.add(hf, text='Hierarchy')
        htv = ttk.Treeview(hf, columns=('child', 'parents'), show='headings')
        htv.heading('child', text='Subgenre')
        htv.heading('parents', text='Parent Genre(s)')
        htv.pack(fill='both', expand=True, padx=4, pady=4)
        hed = ttk.Frame(hf); hed.pack(fill='x', padx=4, pady=4)
        hc_var, hp_var = tk.StringVar(), tk.StringVar()
        ttk.Label(hed, text='Subgenre:').pack(side='left')
        hc_cb = ttk.Combobox(hed, textvariable=hc_var, state='readonly', width=18)
        hc_cb.pack(side='left', padx=2)
        ttk.Label(hed, text='→ Parent:').pack(side='left')
        hp_cb = ttk.Combobox(hed, textvariable=hp_var, state='readonly', width=18)
        hp_cb.pack(side='left', padx=2)

        # Tab 4: Ignored Subjects
        igf = ttk.Frame(nb)
        nb.add(igf, text='Ignored')
        ig_lb = tk.Listbox(igf)
        ig_lb.pack(fill='both', expand=True, padx=4, pady=4)
        ig_bt = ttk.Frame(igf); ig_bt.pack(fill='x', padx=4, pady=4)

        def refresh_lists():
            glb.delete(0, 'end')
            for g in self.catalog.genres:
                star = '★ ' if self.catalog.is_favorite(g) else ''
                glb.insert('end', star + g)
            atv.delete(*atv.get_children())
            for k, v in self.catalog.aliases.items():
                atv.insert('', 'end', values=(k, v))
            htv.delete(*htv.get_children())
            for k, vals in self.catalog.parents.items():
                htv.insert('', 'end', values=(k, ', '.join(vals)))
            ig_lb.delete(0, 'end')
            for x in self.catalog.ignored:
                ig_lb.insert('end', x)
            for cb, var in ((t_cb, t_var), (hc_cb, hc_var), (hp_cb, hp_var)):
                cb.config(values=self.catalog.genres)
                if self.catalog.genres and var.get() not in self.catalog.genres:
                    var.set(self.catalog.genres[0])
            if self.cur:
                self._refresh_genre_widget(self.cur)
            else:
                self.genre_sel.render()

        def _sel_genre():
            sel = glb.curselection()
            return glb.get(sel[0]).lstrip('★ ').strip() if sel else None

        def g_add():
            n = simpledialog.askstring('Add genre', 'Genre name:', parent=d)
            if n:
                try:
                    self.catalog.add_genre(n)
                except (ValueError, OSError) as e:
                    messagebox.showerror('Error', str(e), parent=d)
                refresh_lists()

        def g_rename():
            old = _sel_genre()
            if not old:
                return
            n = simpledialog.askstring('Rename genre', f'Rename "{old}" to:', initialvalue=old, parent=d)
            if n:
                try:
                    self.catalog.rename_genre(old, n)
                except (ValueError, OSError) as e:
                    messagebox.showerror('Error', str(e), parent=d)
                refresh_lists()

        def g_del():
            name = _sel_genre()
            if not name:
                return
            if messagebox.askyesno('Delete genre', f'Remove "{name}" from catalog?\nExisting EPUBs will not be modified.', parent=d):
                self.catalog.delete_genre(name)
                refresh_lists()

        def g_fav():
            name = _sel_genre()
            if name:
                self.catalog.toggle_favorite(name)
                refresh_lists()

        def a_set():
            try:
                self.catalog.set_alias(a_var.get(), t_var.get())
                a_var.set('')
            except (ValueError, OSError) as e:
                messagebox.showerror('Error', str(e), parent=d)
            refresh_lists()

        def a_del():
            for iid in atv.selection():
                self.catalog.delete_alias(atv.item(iid, 'values')[0])
            refresh_lists()

        def h_add():
            try:
                self.catalog.add_parent(hc_var.get(), hp_var.get())
            except (ValueError, OSError) as e:
                messagebox.showerror('Hierarchy error', str(e), parent=d)
            refresh_lists()

        def h_del():
            for iid in htv.selection():
                ch, ps = htv.item(iid, 'values')
                for p in ps.split(', '):
                    self.catalog.remove_parent(ch, p)
            refresh_lists()

        def ig_remove():
            sel = ig_lb.curselection()
            if sel:
                self.catalog.unignore_subject(ig_lb.get(sel[0]))
                refresh_lists()

        for t, c in (('Add…', g_add), ('Rename…', g_rename), ('★ Favorite', g_fav), ('Delete', g_del)):
            ttk.Button(gbt, text=t, command=c, width=11).pack(pady=2)
        ttk.Button(aed, text='Save Alias', command=a_set).pack(side='left', padx=3)
        ttk.Button(aed, text='Delete Selected', command=a_del).pack(side='left', padx=3)
        ttk.Button(hed, text='Add Parent', command=h_add).pack(side='left', padx=3)
        ttk.Button(hed, text='Remove Selected', command=h_del).pack(side='left', padx=3)
        ttk.Button(ig_bt, text='Remove from Ignored', command=ig_remove).pack(side='left')
        ttk.Button(d, text='Close', command=d.destroy).pack(pady=(0, 6))
        refresh_lists()

    def destroy(self):
        self._op_cancel.set()
        self.closing.set()
        aid = getattr(self, '_drain_after_id', None)
        if aid:
            try:
                self.after_cancel(aid)
            except Exception:
                pass
            self._drain_after_id = None
        _destroy_win32_hicons(self._win_hicon_sm, self._win_hicon_lg)
        self._win_hicon_sm = self._win_hicon_lg = None
        self._icon_photo = None
        self.photo = None
        super().destroy()

    def on_close(self):
        if self._op_busy:
            messagebox.showwarning('Operation in progress', 'Please wait for the active file operation to finish before closing.', parent=self)
            return
        if any(b.dirty for b in self.books.values()) and not messagebox.askyesno(
                'Unsaved changes', 'There are unsaved changes. Quit and discard them?'):
            return
        self._op_cancel.set()
        self.closing.set()
        is_max = False
        try:
            is_max = (self.state() == 'zoomed') if sys.platform == 'win32' else bool(self.attributes('-zoomed'))
        except tk.TclError:
            pass
        sash = self.settings.get('pane_sash', 0)
        try:
            cur_sash = int(self.pw.sashpos(0))
            pw_w = int(self.pw.winfo_width())
            if pw_w >= 400 and 160 <= cur_sash <= (pw_w - 220):
                sash = cur_sash
        except (AttributeError, tk.TclError, ValueError):
            pass
        col_widths = {}
        try:
            for c in ('mod', 'fmt', 'title', 'author'):
                col_widths[c] = max(24, int(self.tree.column(c, 'width')))
        except tk.TclError:
            pass
        self.settings.update(
            keep=self.keep_map(),
            window_maximized=is_max,
            pane_sash=sash,
            tree_col_widths=col_widths or self.settings.get('tree_col_widths', {}),
            sort_col=self.sort_col,
            sort_rev=self.sort_rev,
        )
        if not is_max:
            self.settings['geometry'] = self.geometry()
        if not save_settings(self.settings):
            messagebox.showwarning(
                'Settings not saved',
                'Check write access and settings.json before restarting. '
                'Existing settings were left in place.', parent=self)
        self.destroy()


def run_gui_smoke_test(initial_files=None, diagnostics_out=None):
    """Non-interactive packaged GUI smoke test: verifies Tk startup, EPUB cover display, and dialogs.

    Raises RuntimeError on any Tkinter callback exception, failed EPUB load, or missing cover image.
    """
    import traceback
    tk_errors = []
    if initial_files:
        for raw in initial_files:
            p = Path(raw)
            if not p.exists():
                raise FileNotFoundError(f'GUI smoke test input not found: {p}')
    app = App(skip_wizard=True)
    try:
        def _capture_exc(exc, val, tb):
            tk_errors.append(''.join(traceback.format_exception(exc, val, tb)))
        app.report_callback_exception = _capture_exc
        app.update()

        if initial_files:
            paths = [Path(p) for p in initial_files]
            app.load_paths(paths, async_load=False)
            app.update()
            if not app.books:
                raise RuntimeError('GUI smoke test failed: no books loaded')
            first_book = app.books[app.book_order[0]]
            app.show_cover(first_book)
            app.update()
            if getattr(first_book, 'cover_path', None) and app.photo is None:
                raise RuntimeError(f'GUI smoke test failed: cover image did not render for {first_book.path.name}')

        if diagnostics_out:
            out_path = Path(diagnostics_out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(dialogs.build_diagnostic_report(app) + '\n', encoding='utf-8')

        # Open and close representative dialogs to catch Tcl/Tk or layout errors
        for opener in (lambda: dialogs.open_about(app), app.settings_dialog, app.batch_dialog):
            before = list(app._open_dialogs)
            opener()
            app.update()
            for dlg in list(app._open_dialogs):
                if dlg not in before and dlg.winfo_exists():
                    dlg.update_idletasks()
                    dlg.destroy()
            app.update()

        if tk_errors:
            raise RuntimeError('GUI smoke test captured Tkinter exception(s):\n' + '\n---\n'.join(tk_errors))
        print(f'GUI smoke test OK ({APP_NAME} {APP_VERSION}, books={len(app.books)}, cover_ok={app.photo is not None})')
    finally:
        try:
            app.destroy()
        except Exception:
            pass


def main(initial_files=None):
    app = App()
    if initial_files:
        to_load = []
        sub = app.settings.get('subfolders', True)
        for raw in initial_files:
            p = Path(raw)
            if p.is_dir():
                to_load.extend(documents.find_documents(p, sub))
            elif p.is_file():
                to_load.append(p)
        if to_load:
            app.after(120, lambda ps=to_load: app.load_paths(ps))
    app.mainloop()
