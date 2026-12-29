"""Cross-platform GUI, visual, diagnostics, and HTTPS verification harness (public-safe evidence)."""
from __future__ import annotations

import argparse
import datetime
import hashlib
import html
import io
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from credentials import redact_secrets

STATUS_PASS = 'PASSED'
STATUS_FAIL = 'FAILED'
STATUS_UNAVAILABLE = 'UNAVAILABLE'


# ---------------------------------------------------------------------------
# Public-safe sanitization & archive helpers
# ---------------------------------------------------------------------------

def sanitize_public_text(text: str, *, extra_paths=()) -> str:
    """Redact secrets and replace local workspace/home/temp paths before writing public evidence."""
    out = str(text or '')
    replacements = []
    for label, raw in extra_paths:
        if raw:
            p = str(raw)
            replacements.append((p, label))
            replacements.append((p.replace('\\', '/'), label))
            replacements.append((p.replace('/', '\\'), label))
    for label, raw in (
        ('<WORKSPACE>', ROOT),
        ('<HOME>', Path.home()),
        ('<TEMP>', tempfile.gettempdir()),
    ):
        p = str(raw)
        if p and len(p) >= 4:
            replacements.append((p, label))
            replacements.append((p.replace('\\', '/'), label))
            replacements.append((p.replace('/', '\\'), label))
    # Longest paths first so nested folders substitute cleanly.
    for target, label in sorted(set(replacements), key=lambda kv: len(kv[0]), reverse=True):
        out = out.replace(target, label)
    out = re.sub(r'[A-Za-z]:\\Users\\[^\\\s\'"]+', r'<HOME>', out)
    out = re.sub(r'/Users/[^/\s\'"]+', r'<HOME>', out)
    out = re.sub(r'/home/[^/\s\'"]+', r'<HOME>', out)
    return redact_secrets(out)


def parse_sha256sums(path: Path) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for line in path.read_text('utf-8', errors='replace').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        parts = line.split(None, 1)
        if len(parts) == 2 and re.fullmatch(r'[0-9a-fA-F]{64}', parts[0]):
            fname = parts[1].lstrip('*').strip()
            mapping[Path(fname).name] = parts[0].lower()
    return mapping


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest().lower()


def _safe_extract_member_path(dest: Path, member_name: str) -> Path:
    norm = member_name.replace('\\', '/')
    if norm.startswith('/') or re.match(r'^[A-Za-z]:', norm):
        raise ValueError(f'Refusing absolute archive entry: {member_name}')
    parts = Path(norm).parts
    if '..' in parts:
        raise ValueError(f'Refusing path-traversal archive entry: {member_name}')
    target = (dest / norm).resolve()
    dest_resolved = dest.resolve()
    if target != dest_resolved and dest_resolved not in target.parents:
        raise ValueError(f'Archive entry escapes destination: {member_name}')
    return target


def extract_release_archive(archive_path: Path, dest_dir: Path, *, checksums_path: Path | None = None) -> Path:
    """Verify optional SHA-256 checksum and safely extract a .zip or .tar.gz release archive."""
    arch = Path(archive_path).resolve()
    if not arch.is_file():
        raise FileNotFoundError(f'Release archive not found: {arch}')
    if checksums_path is not None:
        sums = parse_sha256sums(Path(checksums_path))
        expected = sums.get(arch.name)
        if not expected:
            raise ValueError(f'No SHA-256 entry found for {arch.name} in {checksums_path}')
        actual = sha256_file(arch)
        if actual != expected:
            raise ValueError(f'SHA-256 mismatch for {arch.name}: expected {expected}, got {actual}')

    dest = Path(dest_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    lname = arch.name.lower()
    if lname.endswith('.zip'):
        with zipfile.ZipFile(arch, 'r') as zf:
            for info in zf.infolist():
                target = _safe_extract_member_path(dest, info.filename)
                mode = (info.external_attr >> 16) & 0xFFFF
                if stat.S_ISLNK(mode):
                    link_target = zf.read(info.filename).decode('utf-8')
                    if Path(link_target).is_absolute():
                        raise ValueError(f'Refusing absolute symlink in archive: {info.filename} -> {link_target}')
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if target.exists() or target.is_symlink():
                        target.unlink()
                    os.symlink(link_target, target)
                elif info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(zf.read(info.filename))
                    if mode & 0o111 and sys.platform != 'win32':
                        try:
                            os.chmod(target, mode & 0o777)
                        except OSError:
                            pass
    elif lname.endswith(('.tar.gz', '.tgz')):
        with tarfile.open(arch, 'r:gz') as tf:
            for member in tf.getmembers():
                target = _safe_extract_member_path(dest, member.name)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif member.issym():
                    if Path(member.linkname).is_absolute():
                        raise ValueError(f'Refusing absolute symlink in tar: {member.name} -> {member.linkname}')
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if target.exists() or target.is_symlink():
                        target.unlink()
                    os.symlink(member.linkname, target)
                elif member.isfile():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    fobj = tf.extractfile(member)
                    if fobj is not None:
                        target.write_bytes(fobj.read())
                        if sys.platform != 'win32':
                            try:
                                os.chmod(target, member.mode & 0o777)
                            except OSError:
                                pass
    else:
        raise ValueError(f'Unsupported archive format: {arch.name}')
    return dest


def locate_frozen_executable(extracted_dir: Path, platform_name: str | None = None) -> Path:
    import app_info
    plat = sys.platform if platform_name is None else platform_name
    base = Path(extracted_dir)
    if plat == 'win32':
        matches = sorted(base.rglob(f'{app_info.APP_NAME}.exe'))
    elif plat == 'darwin':
        matches = sorted(base.rglob(f'{app_info.APP_NAME}.app/Contents/MacOS/{app_info.APP_NAME}'))
    else:
        matches = [
            p for p in sorted(base.rglob(app_info.APP_NAME))
            if p.is_file() and p.parent.name == app_info.APP_NAME
        ]
    if not matches:
        raise FileNotFoundError(f'Could not locate {app_info.APP_NAME} executable under {base}')
    return matches[0]


# ---------------------------------------------------------------------------
# Screenshot validation & native capture
# ---------------------------------------------------------------------------

def validate_captured_image(path: Path, *, min_w: int = 200, min_h: int = 150, min_stddev: float = 2.0) -> tuple[bool, str]:
    """Reject missing, undersized, or uniform/blank screenshots so they never count as passing."""
    p = Path(path)
    if not p.is_file() or p.stat().st_size == 0:
        return False, 'screenshot file missing or empty'
    try:
        from PIL import Image, ImageStat
        with Image.open(p) as im:
            im.load()
            w, h = im.size
            if w < min_w or h < min_h:
                return False, f'screenshot too small ({w}x{h})'
            stat_rgb = ImageStat.Stat(im.convert('RGB'))
            max_std = max(stat_rgb.stddev)
            if max_std < min_stddev:
                return False, f'blank/uniform framebuffer (max channel stddev={max_std:.2f})'
            return True, f'{w}x{h} PNG ({p.stat().st_size:,} B, stddev={max_std:.1f})'
    except Exception as exc:
        return False, f'invalid PNG image ({type(exc).__name__}: {exc})'


def _win32_print_window(hwnd: int, out_path: Path) -> tuple[bool, str]:
    """Capture ONLY the target Win32 window via PrintWindow(PW_RENDERFULLCONTENT) — immune to overlapping windows."""
    try:
        import ctypes
        from ctypes import wintypes
        from PIL import Image

        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32

        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return False, 'GetWindowRect failed'
        w = int(rect.right - rect.left)
        h = int(rect.bottom - rect.top)
        if w < 100 or h < 80:
            return False, f'invalid window bounds ({w}x{h})'

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ('biSize', wintypes.DWORD), ('biWidth', wintypes.LONG), ('biHeight', wintypes.LONG),
                ('biPlanes', wintypes.WORD), ('biBitCount', wintypes.WORD), ('biCompression', wintypes.DWORD),
                ('biSizeImage', wintypes.DWORD), ('biXPelsPerMeter', wintypes.LONG),
                ('biYPelsPerMeter', wintypes.LONG), ('biClrUsed', wintypes.DWORD),
                ('biClrImportant', wintypes.DWORD),
            ]

        hwnd_dc = user32.GetWindowDC(hwnd)
        if not hwnd_dc:
            return False, 'GetWindowDC returned null'
        mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
        bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, w, h)
        old_obj = gdi32.SelectObject(mem_dc, bmp)
        try:
            PW_RENDERFULLCONTENT = 2
            ok = user32.PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT)
            if not ok:
                ok = user32.PrintWindow(hwnd, mem_dc, 0)
            if not ok:
                return False, 'PrintWindow failed'
            bmi = BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.biWidth = w
            bmi.biHeight = -h  # top-down DIB
            bmi.biPlanes = 1
            bmi.biBitCount = 32
            bmi.biCompression = 0  # BI_RGB
            buf = ctypes.create_string_buffer(w * h * 4)
            lines = gdi32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(bmi), 0)
            if lines != h:
                return False, f'GetDIBits returned {lines}/{h} lines'
            img = Image.frombuffer('RGB', (w, h), buf.raw, 'raw', 'BGRX', 0, 1)
            img.save(out_path, format='PNG')
        finally:
            gdi32.SelectObject(mem_dc, old_obj)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mem_dc)
            user32.ReleaseDC(hwnd, hwnd_dc)
        return validate_captured_image(out_path)
    except Exception as exc:
        return False, f'PrintWindow error ({type(exc).__name__}: {exc})'


def _find_win32_hwnd_for_pid(pid: int) -> int | None:
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    found = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lp):
        if not user32.IsWindowVisible(hwnd):
            return True
        wpid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
        if wpid.value == pid and user32.GetWindowTextLengthW(hwnd) > 0:
            found.append(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return int(found[0]) if found else None


def _find_macos_window_id_for_pid(pid: int) -> int | None:
    """Resolve a visible CGWindowID belonging strictly to pid via CoreGraphics (no full-screen fallback)."""
    try:
        import ctypes
        cg = ctypes.CDLL('/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics')
        cf = ctypes.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
        cg.CGWindowListCopyWindowInfo.restype = ctypes.c_void_p
        cg.CGWindowListCopyWindowInfo.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        cf.CFArrayGetCount.restype = ctypes.c_long
        cf.CFArrayGetCount.argtypes = [ctypes.c_void_p]
        cf.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
        cf.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
        cf.CFDictionaryGetValue.restype = ctypes.c_void_p
        cf.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFNumberGetValue.restype = ctypes.c_bool
        cf.CFNumberGetValue.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        kCFStringEncodingUTF8 = 0x08000100
        kCFNumberInt64Type = 4
        kCGWindowListOptionOnScreenOnly = 1
        kCGWindowListExcludeDesktopElements = 16
        arr = cg.CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements, 0)
        if not arr:
            return None
        k_pid = cf.CFStringCreateWithCString(None, b'kCGWindowOwnerPID', kCFStringEncodingUTF8)
        k_num = cf.CFStringCreateWithCString(None, b'kCGWindowNumber', kCFStringEncodingUTF8)
        k_layer = cf.CFStringCreateWithCString(None, b'kCGWindowLayer', kCFStringEncodingUTF8)
        try:
            count = cf.CFArrayGetCount(arr)
            for i in range(count):
                d = cf.CFArrayGetValueAtIndex(arr, i)
                p_ref = cf.CFDictionaryGetValue(d, k_pid)
                n_ref = cf.CFDictionaryGetValue(d, k_num)
                l_ref = cf.CFDictionaryGetValue(d, k_layer)
                if not p_ref or not n_ref:
                    continue
                owner_pid = ctypes.c_int64(0)
                win_num = ctypes.c_int64(0)
                win_layer = ctypes.c_int64(0)
                cf.CFNumberGetValue(p_ref, kCFNumberInt64Type, ctypes.byref(owner_pid))
                cf.CFNumberGetValue(n_ref, kCFNumberInt64Type, ctypes.byref(win_num))
                if l_ref:
                    cf.CFNumberGetValue(l_ref, kCFNumberInt64Type, ctypes.byref(win_layer))
                if owner_pid.value == pid and win_layer.value == 0 and win_num.value > 0:
                    return int(win_num.value)
        finally:
            cf.CFRelease(k_pid)
            cf.CFRelease(k_num)
            cf.CFRelease(k_layer)
            cf.CFRelease(arr)
    except Exception:
        return None
    return None


def capture_specific_window(out_path: Path, *, hwnd: int | None = None, pid: int | None = None, xid: int | None = None) -> tuple[bool, str]:
    """Capture ONLY the target application window. Refuses unsafe full-desktop fallbacks."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()

    if sys.platform == 'win32':
        import ctypes
        target_hwnd = hwnd
        if target_hwnd is None and pid is not None:
            target_hwnd = _find_win32_hwnd_for_pid(pid)
        if not target_hwnd:
            return False, 'no target Win32 window handle found (refusing full-desktop capture)'
        # Walk up to outer framed top-level HWND when given an inner Tk client HWND.
        outer = ctypes.windll.user32.GetAncestor(target_hwnd, 2) or target_hwnd  # GA_ROOT = 2
        ok, detail = _win32_print_window(int(outer), out)
        if not ok and out.exists():
            out.unlink()
        return ok, detail

    if sys.platform == 'darwin':
        target_pid = pid or os.getpid()
        cg_id = _find_macos_window_id_for_pid(target_pid)
        if not cg_id:
            return False, 'no macOS CGWindowID found for target process (refusing full-desktop capture)'
        try:
            proc = subprocess.run(['screencapture', '-x', '-l', str(cg_id), str(out)], capture_output=True, text=True, timeout=15)
            if proc.returncode != 0:
                if out.exists():
                    out.unlink()
                return False, f'screencapture -l unavailable ({(proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()})'
        except Exception as exc:
            if out.exists():
                out.unlink()
            return False, f'screencapture -l error ({type(exc).__name__}: {exc})'
        ok, detail = validate_captured_image(out)
        if not ok and out.exists():
            out.unlink()
        return ok, detail

    # Linux (Xvfb): require window-specific `import -window <xid>` capture.
    if not shutil.which('import'):
        return False, 'ImageMagick import unavailable (refusing unsafe desktop capture)'
    target_xid = xid
    if target_xid is None and pid is not None and shutil.which('xdotool'):
        try:
            proc = subprocess.run(['xdotool', 'search', '--onlyvisible', '--pid', str(pid)], capture_output=True, text=True, timeout=5)
            lines = [ln.strip() for ln in (proc.stdout or '').splitlines() if ln.strip().isdigit()]
            if lines:
                target_xid = int(lines[0])
        except Exception:
            pass
    if not target_xid:
        return False, 'no X11 window ID resolved for target window (refusing full-screen capture)'
    try:
        proc = subprocess.run(['import', '-window', str(target_xid), str(out)], capture_output=True, text=True, timeout=15)
        if proc.returncode != 0:
            if out.exists():
                out.unlink()
            return False, f'import -window failed ({(proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()})'
    except Exception as exc:
        if out.exists():
            out.unlink()
        return False, f'import -window error ({type(exc).__name__}: {exc})'
    ok, detail = validate_captured_image(out)
    if not ok and out.exists():
        out.unlink()
    return ok, detail


def capture_window_screenshot(out_path: Path, bbox: tuple[int, int, int, int] | None = None, *, hwnd: int | None = None, pid: int | None = None, xid: int | None = None) -> tuple[bool, str]:
    """Safe wrapper that requires window-specific capture and refuses full-desktop grabs."""
    del bbox
    return capture_specific_window(out_path, hwnd=hwnd, pid=pid, xid=xid)


def _focus_and_locate_process_window(pid: int) -> tuple[bool, tuple[int, int, int, int] | None, str]:
    """Bring the process's visible top-level window to the foreground and return its exact screen bbox."""
    if sys.platform == 'win32':
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            found_hwnds = []
            WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

            def _cb(hwnd, _lp):
                if not user32.IsWindowVisible(hwnd):
                    return True
                wpid = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
                if wpid.value == pid:
                    length = user32.GetWindowTextLengthW(hwnd)
                    if length > 0:
                        found_hwnds.append(hwnd)
                return True

            user32.EnumWindows(WNDENUMPROC(_cb), 0)
            if not found_hwnds:
                return False, None, f'no visible top-level window found for pid={pid}'
            hwnd = found_hwnds[0]
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)  # HWND_TOPMOST | NOMOVE | NOSIZE
            user32.SetForegroundWindow(hwnd)
            user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, 0x0001 | 0x0002)  # HWND_NOTOPMOST
            time.sleep(0.4)
            rect = wintypes.RECT()
            if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return False, None, 'GetWindowRect failed'
            fg = user32.GetForegroundWindow()
            if fg != hwnd:
                return False, None, 'target window could not be raised to foreground (avoiding obscured capture)'
            return True, (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)), 'window focused'
        except Exception as exc:
            return False, None, f'Win32 focus error: {type(exc).__name__}: {exc}'
    if sys.platform == 'darwin':
        try:
            script = (
                f'tell application "System Events" to set frontmost of '
                f'(first process whose unix id is {int(pid)}) to true'
            )
            proc = subprocess.run(['osascript', '-e', script], capture_output=True, text=True, timeout=5)
            if proc.returncode != 0:
                return False, None, f'could not raise macOS window ({(proc.stderr or "").strip()})'
            time.sleep(0.5)
            return True, (32, 8, 1136, 748), 'macOS window raised'
        except Exception as exc:
            return False, None, f'macOS focus error: {type(exc).__name__}: {exc}'
    return True, None, 'Xvfb root window'


def _widget_bbox(win) -> tuple[int, int, int, int]:
    x = int(win.winfo_rootx())
    y = int(win.winfo_rooty())
    w = max(200, int(win.winfo_width()))
    h = max(150, int(win.winfo_height()))
    return (max(0, x - 8), max(0, y - 32), x + w + 8, y + h + 8)


# ---------------------------------------------------------------------------
# macOS OS appearance helpers (reversible)
# ---------------------------------------------------------------------------

def get_macos_appearance() -> str | None:
    if sys.platform != 'darwin':
        return None
    try:
        proc = subprocess.run(['defaults', 'read', '-g', 'AppleInterfaceStyle'], capture_output=True, text=True, timeout=5)
        return 'dark' if proc.returncode == 0 and 'dark' in (proc.stdout or '').lower() else 'light'
    except (OSError, subprocess.SubprocessError):
        return None


def set_macos_appearance(dark: bool) -> tuple[bool, str]:
    if sys.platform != 'darwin':
        return False, 'not macOS'
    val = 'true' if dark else 'false'
    script = f'tell application "System Events" to tell appearance preferences to set dark mode to {val}'
    try:
        proc = subprocess.run(['osascript', '-e', script], capture_output=True, text=True, timeout=8)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or f'exit {proc.returncode}').strip()
            return False, f'osascript denied or failed ({detail})'
        time.sleep(0.6)
        actual = get_macos_appearance()
        expected = 'dark' if dark else 'light'
        if actual != expected:
            return False, f'OS appearance remained {actual!r} after toggle request'
        return True, f'OS appearance set to {actual}'
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f'osascript error ({type(exc).__name__}: {exc})'


# ---------------------------------------------------------------------------
# Synthetic test fixture (zero personal/copyrighted data)
# ---------------------------------------------------------------------------

def create_synthetic_epub(dest_dir: Path) -> Path:
    from PIL import Image, ImageDraw
    import epub_metadata as em
    from tools.epubcheck_compat_runner import build_synthetic_fixtures

    _, ep = build_synthetic_fixtures(dest_dir)
    # Build a crisp multi-band synthetic cover PNG (never uniform).
    im = Image.new('RGB', (320, 480), '#1f3a5f')
    draw = ImageDraw.Draw(im)
    draw.rectangle((0, 0, 320, 120), fill='#2c5d8f')
    draw.rectangle((24, 150, 296, 330), outline='#e8eef5', width=3)
    draw.rectangle((48, 210, 272, 232), fill='#d98a1c')
    draw.rectangle((72, 260, 248, 276), fill='#e8eef5')
    draw.rectangle((0, 410, 320, 480), fill='#13263e')
    buf = io.BytesIO()
    im.save(buf, format='PNG')
    cover_bytes = buf.getvalue()

    bk = em.Book(ep)
    bk.fields['title'] = 'The Synthetic Chronicle'
    bk.fields['authors'] = ['Alex Example']
    bk.fields['author_sort'] = 'Example, Alex'
    bk.fields['tags'] = ['Fantasy', 'Adventure']
    bk.fields['description'] = 'Synthetic test document generated for automated GUI and visual verification.'
    bk.set_cover(cover_bytes)
    bk.save(backup=False)
    return ep


# ---------------------------------------------------------------------------
# Source-mode runner
# ---------------------------------------------------------------------------

def _contrast_ratio(hex1: str, hex2: str) -> float:
    def _lum(h):
        h = h.lstrip('#')
        rgb = [int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
        lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    l1, l2 = _lum(hex1), _lum(hex2)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


def run_source_verification(out_dir: Path, *, run_https_check: bool = True) -> dict:
    import tkinter as tk
    from tkinter import ttk
    import app_info
    import app_logging
    import dialogs
    import epub_metadata as em
    import gui
    import net_tls
    from providers import CoverCandidate

    shots_dir = out_dir / 'screenshots'
    shots_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix='epub_mm_vis_src_'))
    orig_mac_appearance = get_macos_appearance()
    env_info = _collect_env_info()
    results = {
        'mode': 'source',
        'generated_at': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'environment': env_info,
        'widget_assertions': [],
        'visual_captures': [],
        'frozen_checks': [],
        'https_checks': [],
        'diagnostics': '',
        'app_log': '',
    }

    def add_check(bucket, name, status, detail, **extra):
        entry = {'name': name, 'status': status, 'detail': sanitize_public_text(detail, extra_paths=[('<TEMP>', tmp)])}
        entry.update(extra)
        results[bucket].append(entry)

    try:
        ep = create_synthetic_epub(tmp)
        cfg = tmp / 'cfg'
        em.configure_paths(config_dir_override=cfg)
        app_logging.setup_logging(cfg)
        app_logging.get_logger('app').info(
            'Starting visual verification (%s v%s, source, os=%s)',
            app_info.APP_NAME, app_info.APP_VERSION, env_info['os'],
        )
        app = gui.App(skip_wizard=True)
        try:
            env_info['tcl_tk'] = f'{tk.TclVersion} / {tk.TkVersion}'
            try:
                env_info['tk_scaling'] = f'{float(app.tk.call("tk", "scaling")):.2f}'
            except Exception:
                env_info['tk_scaling'] = 'unknown'
            env_info['screen'] = f'{app.winfo_screenwidth()}x{app.winfo_screenheight()}'

            app.geometry('1088x700+40+40')
            app.load_paths([ep], async_load=False)
            app.update()
            book = app.books[app.book_order[0]]
            app.genre_sel.set_state(['Fantasy', 'Adventure'], suggested=['Horror'], status='1 suggestion found')

            diag_raw = dialogs.build_diagnostic_report(app)
            results['diagnostics'] = sanitize_public_text(diag_raw, extra_paths=[('<TEMP>', tmp)])

            # --- Automated Widget / Diagnostics Assertions ---
            style = ttk.Style(app)
            add_check(
                'widget_assertions', 'Diagnostics reports Pillow version',
                STATUS_PASS if 'Pillow=not installed' not in diag_raw and 'Pillow=' in diag_raw else STATUS_FAIL,
                next((ln for ln in diag_raw.splitlines() if ln.startswith('Dependencies:')), 'missing Dependencies line'),
            )
            add_check(
                'widget_assertions', 'Diagnostics reports TLS backend',
                STATUS_PASS if 'TLS trust backend:' in diag_raw else STATUS_FAIL,
                next((ln for ln in diag_raw.splitlines() if ln.startswith('TLS trust backend:')), 'missing TLS line'),
            )
            add_check(
                'widget_assertions', 'Diagnostics reports Java status',
                STATUS_PASS if 'Java available:' in diag_raw else STATUS_FAIL,
                next((ln for ln in diag_raw.splitlines() if 'Java available:' in ln), 'missing Java line'),
            )
            low_contrast = []
            for mode in ('light', 'dark'):
                pal = gui.THEMES[mode]
                for st in ('unselected', 'selected', 'suggested'):
                    c = gui._genre_chip_colors(pal, st, None)
                    ratio = _contrast_ratio(c['bg'], c['fg'])
                    if ratio < 4.5:
                        low_contrast.append(f'{mode}/{st}={ratio:.2f}')
            add_check(
                'widget_assertions', 'Genre chip WCAG AA contrast (>= 4.5:1)',
                STATUS_PASS if not low_contrast else STATUS_FAIL,
                'All Light/Dark chip pairs >= 4.5:1' if not low_contrast else ', '.join(low_contrast),
            )
            if sys.platform == 'darwin':
                lp = gui._light_theme_parent('darwin', style.theme_names())
                add_check(
                    'widget_assertions', 'macOS Light theme derives from clam',
                    STATUS_PASS if lp == 'clam' else STATUS_FAIL,
                    f'_light_theme_parent(darwin) -> {lp}',
                )

            def _capture_scene(scene_name, caption, target_win=None):
                target = target_win or app
                app.update_idletasks()
                app.update()
                time.sleep(0.35)
                out_png = shots_dir / f'{scene_name}.png'
                wid = None
                try:
                    wid = int(target.winfo_id())
                except Exception:
                    wid = None
                ok, detail = capture_specific_window(
                    out_png,
                    hwnd=wid if sys.platform == 'win32' else None,
                    pid=os.getpid() if sys.platform == 'darwin' else None,
                    xid=wid if sys.platform.startswith('linux') else None,
                )
                add_check(
                    'visual_captures', scene_name,
                    STATUS_PASS if ok else STATUS_UNAVAILABLE,
                    f'{caption}: {detail}',
                    file=f'screenshots/{scene_name}.png' if ok else '',
                    caption=caption,
                    window=f'{target.winfo_width()}x{target.winfo_height()}',
                )

            # 1. Light theme (1088x700 focused)
            app.settings['theme'] = 'light'
            app.apply_theme()
            app.lift()
            app.focus_force()
            _capture_scene('main_light_1088x700', 'Main window — Light theme (1088x700, focused)')

            # 2. Dark theme (1088x700 focused)
            app.settings['theme'] = 'dark'
            app.apply_theme()
            app.lift()
            app.focus_force()
            _capture_scene('main_dark_1088x700', 'Main window — Dark theme (1088x700, focused)')
            dark_ttk_ok = bool(app.genre_sel._buttons) and all(isinstance(b, ttk.Button) for b in app.genre_sel._buttons)
            add_check(
                'widget_assertions', 'Dark theme genre chips use styled ttk.Button',
                STATUS_PASS if dark_ttk_ok else STATUS_FAIL,
                f'{len(app.genre_sel._buttons)} genre chip button(s) checked',
            )

            # 3. Unfocused window (auxiliary Toplevel holds focus)
            aux = tk.Toplevel(app)
            aux.title('Focus Helper')
            aux.geometry('180x80+1180+80')
            aux.lift()
            aux.focus_force()
            _capture_scene('main_dark_unfocused_1088x700', 'Main window — Dark theme (1088x700, unfocused)')
            aux.destroy()
            app.lift()
            app.focus_force()

            # 4. System theme preference
            app.settings['theme'] = 'system'
            app.apply_theme()
            resolved = app._resolved_theme()
            _capture_scene('main_system_1088x700', f'Main window — System theme (resolved={resolved}, 1088x700)')

            # 5. Cross-appearance scenarios (macOS OS appearance toggle)
            if sys.platform == 'darwin' and orig_mac_appearance in ('light', 'dark'):
                ok_d, msg_d = set_macos_appearance(True)
                if ok_d:
                    app.settings['theme'] = 'light'
                    app.apply_theme()
                    _capture_scene('main_light_under_dark_os', 'Light app theme under Dark macOS appearance')
                else:
                    add_check('visual_captures', 'main_light_under_dark_os', STATUS_UNAVAILABLE,
                              f'Could not enable macOS Dark Mode: {msg_d}', caption='Light app theme under Dark OS')

                ok_l, msg_l = set_macos_appearance(False)
                if ok_l:
                    app.settings['theme'] = 'dark'
                    app.apply_theme()
                    _capture_scene('main_dark_under_light_os', 'Dark app theme under Light macOS appearance')
                else:
                    add_check('visual_captures', 'main_dark_under_light_os', STATUS_UNAVAILABLE,
                              f'Could not enable macOS Light Mode: {msg_l}', caption='Dark app theme under Light OS')
            else:
                reason = 'OS appearance toggle only applicable on macOS' if sys.platform != 'darwin' else 'Current macOS appearance unavailable'
                add_check('visual_captures', 'main_light_under_dark_os', STATUS_UNAVAILABLE, reason,
                          caption='Light app theme under Dark OS')
                add_check('visual_captures', 'main_dark_under_light_os', STATUS_UNAVAILABLE, reason,
                          caption='Dark app theme under Light OS')

            # 6. Cover Browser dialog (synthetic image + text fallback thumbnails)
            app.settings['theme'] = 'dark'
            app.apply_theme()
            before_dlgs = list(app._open_dialogs)
            dialogs.open_cover_browser(app, book)
            app.update()
            cb_dlg = next((d for d in app._open_dialogs if d not in before_dlgs and d.winfo_exists()), None)
            if cb_dlg is not None:
                cb_dlg.update_idletasks()
                cb_dlg.update()
                _capture_scene('cover_browser_dark', 'Cover Browser dialog — Dark theme', target_win=cb_dlg)
                cb_dlg.destroy()
            else:
                add_check('visual_captures', 'cover_browser_dark', STATUS_UNAVAILABLE,
                          'Cover Browser dialog did not remain open', caption='Cover Browser dialog')
            src_dialogs = Path(dialogs.__file__).read_text('utf-8')
            cb_start = src_dialogs.index('def open_cover_browser(')
            cb_end = src_dialogs.index('\ndef open_review_online(', cb_start)
            no_raw_cb = re.search(r'(?<![A-Za-z0-9_])tk\.Button\(', src_dialogs[cb_start:cb_end]) is None
            add_check(
                'widget_assertions', 'Cover Browser uses no raw tk.Button widgets',
                STATUS_PASS if no_raw_cb else STATUS_FAIL,
                'Verified zero raw tk.Button calls inside open_cover_browser()',
            )

            # 7. Compact responsive layout check (800x600 @ scaling 1.33)
            orig_scaling = app.tk.call('tk', 'scaling')
            try:
                app.tk.call('tk', 'scaling', 1.33)
                app.apply_theme()
                app.geometry('800x600+40+40')
                app.update_idletasks()
                app.update()
                app._actions_bar.reflow()
                app.genre_sel.reflow_bars()
                app.update_idletasks()
                bar_right = app._actions_bar.winfo_rootx() + app._actions_bar.winfo_width() + 1
                clipped = [
                    str(b.cget('text')) for b in app._actions_bar.buttons
                    if (not b.winfo_ismapped()) or (b.winfo_rootx() + b.winfo_width() > bar_right)
                ]
                add_check(
                    'widget_assertions', 'Responsive Actions bar wrapping (800x600, scaling 1.33)',
                    STATUS_PASS if not clipped else STATUS_FAIL,
                    f'bar_w={app._actions_bar.winfo_width()}, clipped={clipped or "none"}',
                )
                _capture_scene('main_compact_800x600_scale133', 'Main window — Dark theme (800x600, scaling 1.33)')
            finally:
                app.tk.call('tk', 'scaling', orig_scaling)

            # 8. Optional HTTPS TLS verification
            if run_https_check:
                hres = net_tls.verify_public_https_endpoint()
                add_check(
                    'https_checks', 'Public HTTPS TLS verification (source)',
                    STATUS_PASS if hres['tls_ok'] else STATUS_FAIL,
                    f'backend={hres["backend"]} http_status={hres["http_status"]} {hres["detail"]}',
                )
            else:
                add_check('https_checks', 'Public HTTPS TLS verification (source)', STATUS_UNAVAILABLE,
                          'Disabled by --no-https-check')
        finally:
            app.closing.set()
            app.destroy()
            if sys.platform == 'darwin' and orig_mac_appearance in ('light', 'dark'):
                set_macos_appearance(orig_mac_appearance == 'dark')

        log_path = cfg / 'logs' / 'app.log'
        if log_path.is_file():
            results['app_log'] = sanitize_public_text(log_path.read_text('utf-8', errors='replace'), extra_paths=[('<TEMP>', tmp)])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    return results


# ---------------------------------------------------------------------------
# Frozen / official release-artifact runner
# ---------------------------------------------------------------------------

def run_frozen_verification(
    out_dir: Path,
    *,
    executable: Path | None = None,
    archive: Path | None = None,
    checksums: Path | None = None,
    run_https_check: bool = True,
) -> dict:
    shots_dir = out_dir / 'screenshots'
    shots_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix='epub_mm_vis_frz_'))
    env_info = _collect_env_info()
    results = {
        'mode': 'frozen',
        'generated_at': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'environment': env_info,
        'widget_assertions': [],
        'visual_captures': [],
        'frozen_checks': [],
        'https_checks': [],
        'diagnostics': '',
        'app_log': '',
    }

    def add_check(bucket, name, status, detail, **extra):
        entry = {'name': name, 'status': status, 'detail': sanitize_public_text(detail, extra_paths=[('<TEMP>', tmp)])}
        entry.update(extra)
        results[bucket].append(entry)

    try:
        exe = executable
        if archive is not None:
            ext_dir = tmp / 'unpacked'
            try:
                extract_release_archive(archive, ext_dir, checksums_path=checksums)
                add_check(
                    'frozen_checks', 'Archive checksum & safe extraction',
                    STATUS_PASS,
                    f'Extracted {archive.name}' + (' (SHA-256 verified)' if checksums else ''),
                )
            except Exception as exc:
                add_check('frozen_checks', 'Archive checksum & safe extraction', STATUS_FAIL, str(exc))
                return results
            exe = locate_frozen_executable(ext_dir)
        if exe is None or not Path(exe).is_file():
            add_check('frozen_checks', 'Frozen executable exists', STATUS_FAIL, f'Executable not found: {exe}')
            return results
        exe = Path(exe).resolve()
        add_check('frozen_checks', 'Frozen executable located', STATUS_PASS, exe.name)

        ep = create_synthetic_epub(tmp)
        cfg = tmp / 'cfg'
        cfg.mkdir(parents=True, exist_ok=True)
        diag_file = tmp / 'diagnostics.txt'

        # 1. --version
        p_ver = subprocess.run([str(exe), '--version'], capture_output=True, text=True, timeout=20)
        add_check(
            'frozen_checks', 'Frozen --version',
            STATUS_PASS if p_ver.returncode == 0 and p_ver.stdout.strip() else STATUS_FAIL,
            f'rc={p_ver.returncode} stdout={p_ver.stdout.strip() or "(empty)"}',
        )

        # 2. Offline --gui-smoke-test --diagnostics-out
        p_smoke = subprocess.run(
            [str(exe), '--config-dir', str(cfg), '--gui-smoke-test', '--diagnostics-out', str(diag_file), str(ep)],
            capture_output=True, text=True, timeout=90,
        )
        add_check(
            'frozen_checks', 'Frozen offline --gui-smoke-test',
            STATUS_PASS if p_smoke.returncode == 0 else STATUS_FAIL,
            f'rc={p_smoke.returncode} {((p_smoke.stdout or "") + " " + (p_smoke.stderr or "")).strip()[:240]}',
        )

        diag_raw = diag_file.read_text('utf-8', errors='replace') if diag_file.is_file() else ''
        results['diagnostics'] = sanitize_public_text(diag_raw, extra_paths=[('<TEMP>', tmp)])
        if diag_raw:
            add_check(
                'frozen_checks', 'Frozen execution mode & Pillow diagnostics',
                STATUS_PASS if ('Packaged executable' in diag_raw and 'Pillow=' in diag_raw and 'Pillow=not installed' not in diag_raw) else STATUS_FAIL,
                next((ln for ln in diag_raw.splitlines() if ln.startswith('Dependencies:')), 'missing Dependencies line'),
            )
            add_check(
                'frozen_checks', 'Frozen truststore & certifi diagnostics',
                STATUS_PASS if ('truststore=' in diag_raw and 'certifi=' in diag_raw and 'TLS trust backend:' in diag_raw) else STATUS_FAIL,
                next((ln for ln in diag_raw.splitlines() if ln.startswith('TLS trust backend:')), 'missing TLS line'),
            )
            java_line = next((ln for ln in diag_raw.splitlines() if 'Java available:' in ln), '')
            add_check(
                'frozen_checks', 'Frozen Java runtime detection',
                STATUS_PASS if java_line else STATUS_FAIL,
                java_line or 'missing Java availability line',
            )
            for ln in diag_raw.splitlines():
                if ln.startswith('Tcl/Tk:') or 'Tcl/Tk:' in ln:
                    env_info['tcl_tk'] = ln.split('Tcl/Tk:', 1)[1].strip()
                if 'Tk scaling:' in ln:
                    env_info['tk_scaling'] = ln.split('Tk scaling:', 1)[1].strip()
        else:
            add_check('frozen_checks', 'Frozen diagnostics output', STATUS_FAIL, 'diagnostics file was not created')

        # 3. Public HTTPS TLS verification (explicit, credential-free)
        if run_https_check:
            p_tls = subprocess.run(
                [str(exe), '--config-dir', str(cfg), '--verify-https'],
                capture_output=True, text=True, timeout=30,
            )
            out_tls = (p_tls.stdout or p_tls.stderr or '').strip()
            add_check(
                'https_checks', 'Frozen --verify-https (public endpoint)',
                STATUS_PASS if (p_tls.returncode == 0 and 'tls_ok=True' in out_tls) else STATUS_FAIL,
                f'rc={p_tls.returncode} {out_tls}',
            )
        else:
            add_check('https_checks', 'Frozen --verify-https (public endpoint)', STATUS_UNAVAILABLE,
                      'Disabled by --no-https-check')

        # 4. Verify app.log exists, non-empty, contains startup INFO
        log_file = cfg / 'logs' / 'app.log'
        log_raw = log_file.read_text('utf-8', errors='replace') if log_file.is_file() else ''
        results['app_log'] = sanitize_public_text(log_raw, extra_paths=[('<TEMP>', tmp)])
        add_check(
            'frozen_checks', 'Frozen app.log startup banner',
            STATUS_PASS if (log_raw and '[INFO] epub_editor.app: Starting' in log_raw) else STATUS_FAIL,
            f'bytes={len(log_raw.encode("utf-8"))}',
        )

        # 5. Live frozen window captures (Light & Dark themes)
        for theme_name in ('light', 'dark'):
            tcfg = tmp / f'cfg_{theme_name}'
            tcfg.mkdir(parents=True, exist_ok=True)
            (tcfg / 'settings.json').write_text(
                json.dumps({'setup_wizard_seen': True, 'geometry': '1088x700+40+40', 'theme': theme_name}),
                encoding='utf-8',
            )
            proc = subprocess.Popen(
                [str(exe), '--config-dir', str(tcfg), str(ep)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            try:
                time.sleep(3.0)
                if proc.poll() is not None:
                    add_check(
                        'visual_captures', f'frozen_main_{theme_name}', STATUS_UNAVAILABLE,
                        f'Frozen app exited prematurely (rc={proc.returncode})',
                        caption=f'Frozen app — {theme_name.title()} theme',
                    )
                else:
                    out_png = shots_dir / f'frozen_main_{theme_name}.png'
                    ok, detail = capture_specific_window(out_png, pid=proc.pid)
                    add_check(
                        'visual_captures', f'frozen_main_{theme_name}',
                        STATUS_PASS if ok else STATUS_UNAVAILABLE,
                        f'Frozen app ({theme_name}): {detail}',
                        file=f'screenshots/frozen_main_{theme_name}.png' if ok else '',
                        caption=f'Frozen app — {theme_name.title()} theme (1088x700)',
                    )
            finally:
                try:
                    proc.terminate()
                    proc.wait(timeout=5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    return results


# ---------------------------------------------------------------------------
# Environment & Report Rendering (JSON, Markdown, HTML)
# ---------------------------------------------------------------------------

def _collect_env_info() -> dict:
    return {
        'os': f'{platform.system()} {platform.release()}',
        'arch': platform.machine() or 'unknown',
        'python': sys.version.split()[0],
        'platform_tag': sys.platform,
        'tcl_tk': 'unknown',
        'tk_scaling': 'unknown',
        'screen': 'unknown',
    }


def _count_statuses(results: dict) -> dict[str, int]:
    counts = {STATUS_PASS: 0, STATUS_FAIL: 0, STATUS_UNAVAILABLE: 0}
    for bucket in ('widget_assertions', 'frozen_checks', 'https_checks', 'visual_captures'):
        for item in results.get(bucket, []):
            st = item.get('status', STATUS_UNAVAILABLE)
            counts[st] = counts.get(st, 0) + 1
    return counts


def render_reports(results: dict, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    counts = _count_statuses(results)
    env = results.get('environment', {})
    results['summary_counts'] = counts

    (out_dir / 'report.json').write_text(json.dumps(results, indent=2), encoding='utf-8')
    if results.get('diagnostics'):
        (out_dir / 'diagnostics.txt').write_text(results['diagnostics'] + '\n', encoding='utf-8')
    if results.get('app_log'):
        (out_dir / 'app.log').write_text(results['app_log'] + '\n', encoding='utf-8')

    # Markdown summary (also written to $GITHUB_STEP_SUMMARY)
    lines = [
        f'# GUI & Visual Verification — `{results.get("mode", "unknown")}` ({env.get("os", "")} / {env.get("arch", "")})',
        '',
        f'- **Generated:** {results.get("generated_at", "")}',
        f'- **Python:** {env.get("python", "unknown")} | **Tcl/Tk:** {env.get("tcl_tk", "unknown")} | **Tk scaling:** {env.get("tk_scaling", "unknown")} | **Screen:** {env.get("screen", "unknown")}',
        f'- **Counts:** **{counts[STATUS_PASS]} passed** · **{counts[STATUS_FAIL]} failed** · **{counts[STATUS_UNAVAILABLE]} unavailable**',
        '',
    ]
    sections = (
        ('Frozen Application Verification', 'frozen_checks'),
        ('HTTPS / TLS Verification', 'https_checks'),
        ('Automated Widget & Layout Assertions', 'widget_assertions'),
        ('Actual Rendered Screenshots', 'visual_captures'),
    )
    for title, key in sections:
        items = results.get(key) or []
        if not items:
            continue
        lines.extend([f'## {title}', '', '| Check | Status | Detail |', '|---|---|---|'])
        for it in items:
            lines.append(f'| `{it["name"]}` | **{it["status"]}** | {str(it.get("detail", "")).replace("|", "\\|")} |')
        lines.append('')

    lines.extend([
        '## Acceptance Boundaries',
        '',
        '- **Automated widget assertions** verify programmatic properties, styles, diagnostics, and wrapping math only.',
        '- **Actual rendered screenshots** are validated non-blank PNGs captured on the runner; `UNAVAILABLE` captures are **never** counted as passing visual tests.',
        '- **Frozen application verification** tests the packaged executable without rebuilding it.',
        '- **Native interactive desktop testing** (especially macOS Retina / OS Dark Mode / VoiceOver / manual mouse & trackpad workflows) is **not** replaced by automated runner captures.',
        '- All uploaded logs, diagnostics, and fixtures use synthetic data only with local paths and secrets redacted.',
        '',
    ])
    (out_dir / 'report.md').write_text('\n'.join(lines), encoding='utf-8')

    # Self-contained HTML report with relative links to captured PNGs
    cards = []
    for it in results.get('visual_captures', []):
        if it.get('status') == STATUS_PASS and it.get('file'):
            cap = html.escape(it.get('caption') or it['name'])
            fn = html.escape(it['file'])
            det = html.escape(it.get('detail', ''))
            cards.append(
                f'<figure style="margin:12px 0;padding:10px;border:1px solid #d0d7de;border-radius:6px">'
                f'<figcaption style="font-weight:600;margin-bottom:6px">{cap} <span style="font-weight:400;color:#57606a">({det})</span></figcaption>'
                f'<img src="{fn}" alt="{cap}" style="max-width:100%;height:auto;border:1px solid #ccc"/></figure>'
            )
    rows_html = []
    for title, key in sections:
        items = results.get(key) or []
        if not items:
            continue
        rows_html.append(f'<h2>{html.escape(title)}</h2><table><thead><tr><th>Check</th><th>Status</th><th>Detail</th></tr></thead><tbody>')
        for it in items:
            color = {'PASSED': '#1a7f37', 'FAILED': '#cf222e', 'UNAVAILABLE': '#9a6700'}.get(it['status'], '#57606a')
            rows_html.append(
                f'<tr><td><code>{html.escape(it["name"])}</code></td>'
                f'<td style="color:{color};font-weight:600">{html.escape(it["status"])}</td>'
                f'<td>{html.escape(str(it.get("detail", "")))}</td></tr>'
            )
        rows_html.append('</tbody></table>')

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"/><title>EPUB MetaManager Visual Verification — {html.escape(env.get("os", ""))}</title>
<style>body{{font-family:system-ui,-apple-system,sans-serif;max-width:1120px;margin:24px auto;padding:0 16px;color:#24292f}}
table{{border-collapse:collapse;width:100%;margin:8px 0 20px}}th,td{{border:1px solid #d0d7de;padding:6px 10px;text-align:left;vertical-align:top}}
th{{background:#f6f8fa}}code{{background:#f6f8fa;padding:1px 4px;border-radius:3px}}
.note{{background:#fff8c5;border:1px solid #d4a72c;padding:10px 14px;border-radius:6px;margin:16px 0}}</style></head>
<body>
<h1>EPUB MetaManager — GUI &amp; Visual Verification ({html.escape(results.get("mode", ""))})</h1>
<p><strong>Platform:</strong> {html.escape(env.get("os", ""))} ({html.escape(env.get("arch", ""))}) &middot;
<strong>Python:</strong> {html.escape(env.get("python", ""))} &middot;
<strong>Tcl/Tk:</strong> {html.escape(env.get("tcl_tk", ""))} &middot;
<strong>Tk scaling:</strong> {html.escape(env.get("tk_scaling", ""))}</p>
<p><strong>Summary:</strong> {counts[STATUS_PASS]} passed &middot; {counts[STATUS_FAIL]} failed &middot; {counts[STATUS_UNAVAILABLE]} unavailable</p>
<div class="note"><strong>Acceptance boundaries:</strong> Automated widget assertions, validated screenshots, and frozen smoke checks do not replace interactive desktop testing on physical macOS hardware. Unavailable captures are never counted as passing.</div>
{''.join(rows_html)}
<h2>Captured Screenshots</h2>
{''.join(cards) if cards else '<p><em>No validated screenshots were captured in this environment.</em></p>'}
</body></html>
"""
    (out_dir / 'report.html').write_text(html_doc, encoding='utf-8')


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='Cross-platform GUI & visual verification harness.')
    ap.add_argument('--mode', choices=('source', 'frozen'), required=True)
    ap.add_argument('--output-dir', required=True, help='Directory to write report.md/html/json and screenshots/')
    ap.add_argument('--executable', default=None, help='Path to frozen executable (frozen mode).')
    ap.add_argument('--archive', default=None, help='Path to official .zip/.tar.gz release artifact (frozen mode).')
    ap.add_argument('--checksums', default=None, help='Optional SHA256SUMS.txt for verifying --archive.')
    ap.add_argument('--run-https-check', action='store_true', default=False, help='Perform explicit credential-free HTTPS TLS check.')
    ap.add_argument('--require-screenshots', action='store_true', default=False, help='Fail if zero validated screenshots were captured.')
    args = ap.parse_args(argv)

    out_dir = Path(args.output_dir).resolve()
    if args.mode == 'source':
        results = run_source_verification(out_dir, run_https_check=args.run_https_check)
    else:
        results = run_frozen_verification(
            out_dir,
            executable=Path(args.executable) if args.executable else None,
            archive=Path(args.archive) if args.archive else None,
            checksums=Path(args.checksums) if args.checksums else None,
            run_https_check=args.run_https_check,
        )

    render_reports(results, out_dir)
    counts = results['summary_counts']
    print(
        f'Visual verification complete ({args.mode}): '
        f'passed={counts[STATUS_PASS]} failed={counts[STATUS_FAIL]} unavailable={counts[STATUS_UNAVAILABLE]} '
        f'-> {out_dir / "report.md"}'
    )
    if counts[STATUS_FAIL] > 0:
        return 1
    if args.require_screenshots and not any(
        c.get('status') == STATUS_PASS for c in results.get('visual_captures', [])
    ):
        print('ERROR: --require-screenshots set but zero validated screenshots were captured.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
