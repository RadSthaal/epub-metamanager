"""Reusable, secure offline XHTML section & Before/After preview component for EPUB MetaManager.

Security design:
- Zero embedded browser runtime and zero external dependencies (uses lxml + Tkinter + Pillow).
- Never executes JavaScript (<script>, on* handlers, javascript: URIs are stripped/ignored).
- Never makes network requests (external http/https/ftp/@import URLs are never fetched).
- Restricts image loading strictly to pre-validated local archive bytes passed in memory;
  never accesses unrelated local files on disk.
- Enforces strict node and byte limits and cleans up image references on widget destruction.
"""

from __future__ import annotations

import collections
import io
import re
import threading
import tkinter as tk
from tkinter import ttk

from lxml import etree

from epub_metadata import _parse_xml_safe

MAX_PREVIEW_NODES = 4000
MAX_PREVIEW_CHARS = 80_000
MAX_PREVIEW_IMAGE_PIXELS = 8_000_000
MAX_CACHE_ENTRIES = 24
MAX_CACHE_BYTES = 8 * 1024 * 1024

_SKIP_TAGS = {'script', 'style', 'iframe', 'object', 'embed', 'applet', 'form', 'input', 'button', 'meta', 'link', 'head'}
_BLOCK_TAGS = {'p', 'div', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'blockquote', 'li', 'tr', 'section', 'article', 'header', 'footer', 'pre', 'hr'}
_HEX_COLOR_RE = re.compile(r'^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$')
_ALIGN_MAP = {'left': 'left', 'center': 'center', 'right': 'right', 'justify': 'left'}


def _localname(el) -> str:
    if not isinstance(el.tag, str):
        return ''
    return etree.QName(el).localname.lower()


def _parse_safe_inline_css(style_str: str) -> dict[str, str]:
    """Extract only safe visual hints (text-align, font-weight, font-style, hex colors); ignore urls/imports."""
    out: dict[str, str] = {}
    if not style_str or 'url(' in style_str.lower() or '@import' in style_str.lower():
        return out
    for decl in style_str.split(';'):
        if ':' not in decl:
            continue
        k, v = decl.split(':', 1)
        k, v = k.strip().lower(), v.strip().lower()
        if k == 'text-align' and v in _ALIGN_MAP:
            out['align'] = _ALIGN_MAP[v]
        elif k == 'font-weight' and ('bold' in v or v in ('600', '700', '800', '900')):
            out['bold'] = '1'
        elif k == 'font-style' and v in ('italic', 'oblique'):
            out['italic'] = '1'
        elif k == 'color' and _HEX_COLOR_RE.match(v):
            out['fg'] = v
    return out


def extract_safe_xhtml_runs(raw_bytes: bytes, max_nodes: int = MAX_PREVIEW_NODES) -> tuple[list[tuple], bool]:
    """Parse untrusted XHTML bytes into safe styled rendering runs: (kind, payload, tags).

    Kinds: 'text', 'newline', 'image', 'hr'. Never executes scripts or accesses disk/network.
    """
    if not raw_bytes:
        return [], False
    try:
        root = _parse_xml_safe(raw_bytes)
    except Exception:
        # Fallback for malformed XHTML: safe HTML parser with resolve_entities=False, no network
        try:
            parser = etree.HTMLParser(recover=True, remove_comments=True, no_network=True)
            root = etree.fromstring(raw_bytes, parser)
        except Exception:
            plain = raw_bytes.decode('utf-8', errors='replace')[:MAX_PREVIEW_CHARS]
            return [('text', plain, ('plain',))], False

    body = None
    for el in root.iter():
        if _localname(el) == 'body':
            body = el
            break
    start = body if body is not None else root

    runs: list[tuple] = []
    state = {'nodes': 0, 'chars': 0, 'truncated': False}

    def _emit_text(txt: str, active_tags: tuple[str, ...]):
        if not txt or state['truncated']:
            return
        collapsed = re.sub(r'[ \t\r\n]+', ' ', txt)
        if not collapsed:
            return
        if state['chars'] + len(collapsed) > MAX_PREVIEW_CHARS:
            collapsed = collapsed[: max(0, MAX_PREVIEW_CHARS - state['chars'])]
            state['truncated'] = True
        if collapsed:
            runs.append(('text', collapsed, active_tags))
            state['chars'] += len(collapsed)

    def _walk(el, inherited: tuple[str, ...]):
        if state['truncated']:
            return
        state['nodes'] += 1
        if state['nodes'] > max_nodes:
            state['truncated'] = True
            return
        ln = _localname(el)
        if not ln or ln in _SKIP_TAGS:
            return

        tags = list(inherited)
        css = _parse_safe_inline_css(el.get('style') or '')
        if ln in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            tags.append(ln if ln in ('h1', 'h2', 'h3') else 'h3')
        elif ln in ('b', 'strong') or css.get('bold'):
            tags.append('bold')
        elif ln in ('i', 'em') or css.get('italic'):
            tags.append('italic')
        elif ln == 'u':
            tags.append('underline')
        elif ln in ('code', 'pre'):
            tags.append('code')
        elif ln == 'blockquote':
            tags.append('quote')
        elif ln == 'a':
            href = (el.get('href') or '').strip()
            if not href.lower().startswith('javascript:'):
                tags.append('link')

        if css.get('align') == 'center':
            tags.append('center')
        elif css.get('align') == 'right':
            tags.append('right')

        tag_tuple = tuple(dict.fromkeys(tags))

        if ln == 'br':
            runs.append(('newline', '\n', ()))
            return
        if ln == 'hr':
            runs.append(('hr', '─' * 36 + '\n', ('muted', 'center')))
            return
        if ln in ('img', 'image'):
            src = el.get('src') or el.get('{http://www.w3.org/1999/xlink}href') or el.get('href') or ''
            alt = (el.get('alt') or '').strip()
            runs.append(('image', (src, alt), tag_tuple))
            return

        is_block = ln in _BLOCK_TAGS
        if is_block and runs and runs[-1][0] != 'newline':
            runs.append(('newline', '\n', ()))
        if ln == 'li':
            _emit_text('• ', tag_tuple)

        if el.text:
            _emit_text(el.text, tag_tuple)
        for child in el:
            _walk(child, tag_tuple)
            if child.tail:
                _emit_text(child.tail, tag_tuple)

        if is_block:
            runs.append(('newline', '\n\n' if ln in ('p', 'div', 'h1', 'h2', 'h3', 'blockquote') else '\n', ()))

    _walk(start, ())
    return runs, state['truncated']


class SafeXhtmlPane(ttk.Frame):
    """Scrollable, theme-aware, read-only rendered XHTML section pane."""

    def __init__(self, parent, title: str, palette: dict | None = None, compact: bool = False):
        super().__init__(parent)
        self._photos: list = []
        self._compact = compact
        pal = palette or {'bg': '#ffffff', 'fg': '#1a1a1a', 'entry_bg': '#ffffff', 'entry_fg': '#1a1a1a', 'muted': '#666666'}

        hdr = ttk.Label(self, text=title, font=('TkDefaultFont', 9, 'bold'))
        hdr.pack(anchor='w', padx=4, pady=(2, 2))

        body = ttk.Frame(self)
        body.pack(fill='both', expand=True)
        self.text = tk.Text(
            body, wrap='word', state='disabled', font=('TkDefaultFont', 9 if compact else 10),
            bg=pal.get('entry_bg', '#ffffff'), fg=pal.get('entry_fg', '#1a1a1a'),
            relief='solid', borderwidth=1, padx=8, pady=6, cursor='arrow',
            height=10 if compact else 22, width=38 if compact else 50,
        )
        vs = ttk.Scrollbar(body, orient='vertical', command=self.text.yview)
        self._vscroll = vs
        self._sync_cb = None

        def _on_yscroll(first, last):
            vs.set(first, last)
            if self._sync_cb is not None:
                self._sync_cb(float(first))

        self.text.configure(yscrollcommand=_on_yscroll)
        self.text.pack(side='left', fill='both', expand=True)
        vs.pack(side='right', fill='y')

        is_dark = pal.get('bg', '#ffffff').lower() not in ('#ffffff', '#f5f6f8', '#f0f0f0')
        self.text.tag_configure('h1', font=('TkDefaultFont', 13 if not compact else 11, 'bold'), spacing1=6, spacing3=4)
        self.text.tag_configure('h2', font=('TkDefaultFont', 12 if not compact else 10, 'bold'), spacing1=5, spacing3=3)
        self.text.tag_configure('h3', font=('TkDefaultFont', 11 if not compact else 10, 'bold'), spacing1=4, spacing3=2)
        self.text.tag_configure('bold', font=('TkDefaultFont', 9 if compact else 10, 'bold'))
        self.text.tag_configure('italic', font=('TkDefaultFont', 9 if compact else 10, 'italic'))
        self.text.tag_configure('underline', underline=True)
        self.text.tag_configure('code', font=('TkFixedFont', 9))
        self.text.tag_configure('quote', lmargin1=16, lmargin2=16, foreground=pal.get('muted', '#666666'))
        self.text.tag_configure('link', foreground='#5aa9ff' if is_dark else '#1a5fb4', underline=True)
        self.text.tag_configure('muted', foreground=pal.get('muted', '#666666'))
        self.text.tag_configure('center', justify='center')
        self.text.tag_configure('right', justify='right')
        self.text.tag_configure(
            'removed_hl',
            background='#6b2429' if is_dark else '#ffd6d6',
            foreground='#ffe8e8' if is_dark else '#7a0b12',
            overstrike=True,
        )
        self.text.tag_configure(
            'link_unwrap_hl',
            background='#5c4514' if is_dark else '#fff3cd',
            foreground='#ffe8a3' if is_dark else '#7a4d00',
            underline=True,
        )
        self.bind('<Destroy>', self._on_destroy, add='+')

    def _on_destroy(self, _ev=None):
        self._photos.clear()

    def render_xhtml(self, raw_bytes: bytes, local_images: dict | None = None,
                     highlight_snippets: list[str] | None = None, highlight_items: list[tuple] | None = None,
                     scroll_to_first: bool = True, focus_snippet: str = '', focus_occurrence: int = 1):
        from PIL import Image
        from gui import make_tk_photo

        self._photos.clear()
        runs, truncated = extract_safe_xhtml_runs(raw_bytes)
        imgs = local_images or {}

        self.text.config(state='normal')
        self.text.delete('1.0', 'end')
        for kind, payload, tags in runs:
            if kind in ('text', 'newline', 'hr'):
                self.text.insert('end', payload, tags)
            elif kind == 'image':
                src, alt = payload
                img_bytes = imgs.get(src)
                if img_bytes:
                    try:
                        with Image.open(io.BytesIO(img_bytes)) as raw_im:
                            w, h = raw_im.size
                            if w <= 0 or h <= 0 or (w * h) > MAX_PREVIEW_IMAGE_PIXELS:
                                raise ValueError('Image exceeds preview pixel limit')
                            raw_im.load()
                            im = raw_im.copy()
                        im.thumbnail((220, 220) if not self._compact else (120, 120))
                        ph = make_tk_photo(self, im)
                        self._photos.append(ph)
                        self.text.image_create('end', image=ph)
                        self.text.insert('end', '\n', tags)
                        continue
                    except Exception:
                        pass
                label = f'[Image: {alt or src}]' if (alt or src) else '[Image]'
                self.text.insert('end', label + '\n', ('muted',))
        if truncated:
            self.text.insert('end', '\n[Preview truncated at safe display limit]\n', ('muted',))

        # Highlight actual removed text (red strikethrough) vs link-markup removal (amber underline)
        items = list(highlight_items) if highlight_items is not None else [(s, 'removed') for s in (highlight_snippets or [])]
        first_idx = None
        focus_idx = None
        f_norm = ' '.join(str(focus_snippet or '').split())
        f_occ = max(1, int(focus_occurrence or 1))
        for snip, mode in items:
            s = ' '.join(str(snip or '').split())
            if not s or len(s) < 2:
                continue
            tag_name = 'link_unwrap_hl' if mode == 'link_unwrap' else 'removed_hl'
            pos = '1.0'
            occ = 0
            while True:
                idx = self.text.search(s, pos, stopindex='end', nocase=True)
                if not idx:
                    break
                occ += 1
                end_idx = f'{idx}+{len(s)}c'
                self.text.tag_add(tag_name, idx, end_idx)
                if first_idx is None:
                    first_idx = idx
                if f_norm and s.casefold() == f_norm.casefold() and occ == f_occ and focus_idx is None:
                    focus_idx = idx
                pos = end_idx
        if f_norm and focus_idx is None:
            pos = '1.0'
            for _ in range(f_occ):
                idx = self.text.search(f_norm, pos, stopindex='end', nocase=True)
                if not idx:
                    break
                focus_idx = idx
                pos = f'{idx}+{len(f_norm)}c'
        target_idx = focus_idx or first_idx
        if scroll_to_first and target_idx is not None:
            self.text.see(target_idx)
        self.text.config(state='disabled')
        return target_idx

    def render_plain(self, text_val: str, highlight_snippets: list[str] | None = None,
                     highlight_items: list[tuple] | None = None):
        self._photos.clear()
        self.text.config(state='normal')
        self.text.delete('1.0', 'end')
        self.text.insert('1.0', text_val or '(empty)')
        items = list(highlight_items) if highlight_items is not None else [(s, 'removed') for s in (highlight_snippets or [])]
        first_idx = None
        for snip, mode in items:
            s = str(snip or '').strip()
            if not s:
                continue
            tag_name = 'link_unwrap_hl' if mode == 'link_unwrap' else 'removed_hl'
            idx = self.text.search(s, '1.0', stopindex='end', nocase=True)
            if idx:
                self.text.tag_add(tag_name, idx, f'{idx}+{len(s)}c')
                if first_idx is None:
                    first_idx = idx
        self.text.config(state='disabled')
        return first_idx


class BeforeAfterPreviewFrame(ttk.Frame):
    """Reusable side-by-side Before / After preview widget with aligned positioning and optional sync scroll."""

    def __init__(self, parent, palette: dict | None = None, compact: bool = False):
        super().__init__(parent)
        self._compact = compact
        self._syncing = False
        self.sync_var = tk.BooleanVar(value=True)

        hdr = ttk.Frame(self)
        hdr.pack(fill='x', padx=6, pady=(4, 2))
        self.info_lbl = ttk.Label(
            hdr,
            text='Select a finding to preview the affected section (safe local renderer: JavaScript and external resources disabled).',
            wraplength=520 if compact else 760,
        )
        self.info_lbl.pack(side='left', fill='x', expand=True)
        if not compact:
            self.sync_cb = ttk.Checkbutton(hdr, text='Sync scroll', variable=self.sync_var)
            self.sync_cb.pack(side='right', padx=(8, 0))
        else:
            self.sync_cb = None

        panes = ttk.Frame(self)
        panes.pack(fill='both', expand=True, padx=4, pady=4)
        panes.columnconfigure(0, weight=1)
        panes.columnconfigure(1, weight=1)
        panes.rowconfigure(0, weight=1)

        self.before_pane = SafeXhtmlPane(panes, 'Before (red = removed text, amber = link unwrapped)', palette=palette, compact=compact)
        self.after_pane = SafeXhtmlPane(panes, 'After (proposed cleanup result)', palette=palette, compact=compact)
        self.before_pane.grid(row=0, column=0, sticky='nsew', padx=(0, 4))
        self.after_pane.grid(row=0, column=1, sticky='nsew', padx=(4, 0))

        self.before_pane._sync_cb = lambda f: self._propagate_scroll(self.after_pane, f)
        self.after_pane._sync_cb = lambda f: self._propagate_scroll(self.before_pane, f)

    def _propagate_scroll(self, target_pane: SafeXhtmlPane, first_frac: float):
        if self._syncing or not self.sync_var.get():
            return
        self._syncing = True
        try:
            target_pane.text.yview_moveto(first_frac)
        except Exception:
            pass
        finally:
            self._syncing = False

    def show_placeholder(self, msg: str):
        self.info_lbl.config(text=msg)
        self.before_pane.render_plain(msg)
        self.after_pane.render_plain('')

    def _align_panes_to_change(self, before_first_idx: str | None):
        """Scroll BOTH Before and After to the same surrounding document context."""
        self._syncing = True
        try:
            if not before_first_idx:
                self.before_pane.text.yview_moveto(0.0)
                self.after_pane.text.yview_moveto(0.0)
                return

            b_line = int(before_first_idx.split('.')[0])
            ctx_line = max(1, b_line - 2)
            # Find a nearby unchanged context line (preferring just before the change, else just after)
            anchor_idx_after = None
            b_total = int(self.before_pane.text.index('end-1c').split('.')[0])
            candidate_lines = [ln for ln in range(b_line - 1, max(0, b_line - 6), -1)] + [
                ln for ln in range(b_line + 1, min(b_total, b_line + 6) + 1)
            ]
            for ln in candidate_lines:
                raw_ln = self.before_pane.text.get(f'{ln}.0', f'{ln}.end').strip()
                if len(raw_ln) >= 8:
                    needle = raw_ln[:64]
                    hit = self.after_pane.text.search(needle, '1.0', stopindex='end', nocase=False)
                    if hit:
                        anchor_idx_after = hit
                        break

            self.before_pane.text.update_idletasks()
            self.before_pane.text.yview(f'{ctx_line}.0')
            self.before_pane.text.see(before_first_idx)

            if anchor_idx_after:
                a_line = int(anchor_idx_after.split('.')[0])
                a_ctx = max(1, a_line - 1)
                self.after_pane.text.update_idletasks()
                self.after_pane.text.yview(f'{a_ctx}.0')
                self.after_pane.text.see(anchor_idx_after)
            else:
                top_frac = self.before_pane.text.yview()[0]
                self.after_pane.text.yview_moveto(top_frac)
        except Exception:
            pass
        finally:
            self._syncing = False

    def load_preview_data(self, data: dict):
        loc = data.get('location', '')
        kind = data.get('kind', 'xhtml')
        hl_items = data.get('highlight_items')
        prev_err = data.get('preview_error') or ''
        if kind == 'metadata':
            self.info_lbl.config(text=f'Metadata field preview ({loc}) — original vs. proposed value.')
            first_idx = self.before_pane.render_plain(data.get('before_text', ''), data.get('highlight_snippets'), hl_items)
            self.after_pane.render_plain(data.get('after_text', ''))
            self._align_panes_to_change(first_idx)
        else:
            if prev_err:
                self.info_lbl.config(
                    text=f'Affected XHTML section: {loc} (PREVIEW ERROR — {prev_err}; exact cleanup transform could not be rendered).'
                )
            elif data.get('truncated'):
                self.info_lbl.config(
                    text=f'Affected XHTML section: {loc} (TRUNCATED — exceeds preview byte cap; exact cleanup transform not shown).'
                )
            else:
                self.info_lbl.config(
                    text=f'Affected XHTML section: {loc} · Safe local renderer (JavaScript, external network, and complex CSS layouts disabled).'
                )
            first_idx = self.before_pane.render_xhtml(
                data.get('before_bytes', b''), data.get('local_images'), data.get('highlight_snippets'), hl_items,
                scroll_to_first=False,
                focus_snippet=data.get('focus_snippet', ''),
                focus_occurrence=data.get('focus_occurrence', 1),
            )
            self.after_pane.render_xhtml(
                data.get('after_bytes', b''), data.get('local_images'), [], [],
                scroll_to_first=False,
            )
            self._align_panes_to_change(first_idx)


def _estimate_preview_bytes(data: dict) -> int:
    if not isinstance(data, dict):
        return 0
    total = len(data.get('before_bytes') or b'') + len(data.get('after_bytes') or b'')
    total += len(data.get('before_text') or '') + len(data.get('after_text') or '')
    for v in (data.get('local_images') or {}).values():
        total += len(v or b'')
    return max(256, total)


class BoundedPreviewCache:
    """Bounded LRU cache capped by both entry count and total byte size."""

    def __init__(self, max_entries: int = MAX_CACHE_ENTRIES, max_bytes: int = MAX_CACHE_BYTES):
        self.max_entries = max(1, int(max_entries))
        self.max_bytes = max(4096, int(max_bytes))
        self._od: collections.OrderedDict = collections.OrderedDict()
        self._sizes: dict = {}
        self.total_bytes = 0

    def get(self, key, default=None):
        if key not in self._od:
            return default
        self._od.move_to_end(key)
        return self._od[key]

    def __contains__(self, key):
        return key in self._od

    def __getitem__(self, key):
        self._od.move_to_end(key)
        return self._od[key]

    def __setitem__(self, key, value):
        sz = _estimate_preview_bytes(value)
        if key in self._od:
            self.total_bytes -= self._sizes.pop(key, 0)
            del self._od[key]
        if sz > self.max_bytes:
            return
        while self._od and (len(self._od) >= self.max_entries or self.total_bytes + sz > self.max_bytes):
            old_k, _ = self._od.popitem(last=False)
            self.total_bytes -= self._sizes.pop(old_k, 0)
        self._od[key] = value
        self._sizes[key] = sz
        self.total_bytes += sz

    def clear(self):
        self._od.clear()
        self._sizes.clear()
        self.total_bytes = 0


class HoverPreviewController:
    """Non-flickering 600ms hover preview popup with background worker, cancellation, and bounded LRU cache."""

    def __init__(self, tree: ttk.Treeview, app, get_preview_fn, delay_ms: int = 600):
        self.tree = tree
        self.app = app
        self.get_preview_fn = get_preview_fn
        self.delay_ms = delay_ms
        self._after_id = None
        self._hover_iid = None
        self._req_token = 0
        self._popup: tk.Toplevel | None = None
        self._cache = BoundedPreviewCache()
        self.enabled = True

        tree.bind('<Motion>', self._on_motion, add='+')
        tree.bind('<Leave>', self._on_leave, add='+')
        tree.bind('<ButtonPress>', self._on_leave, add='+')
        tree.bind('<Destroy>', self._on_destroy, add='+')

    def invalidate_cache(self):
        self._req_token += 1
        self._cache.clear()

    def cancel(self):
        self._req_token += 1
        if self._after_id is not None:
            try:
                self.tree.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        self._hover_iid = None

    def hide(self):
        self.cancel()
        if self._popup is not None:
            try:
                if self._popup.winfo_exists():
                    self._popup.destroy()
            except Exception:
                pass
            self._popup = None

    def _on_leave(self, _ev=None):
        self.hide()

    def _on_destroy(self, _ev=None):
        self.hide()
        self._cache.clear()

    def set_enabled(self, flag: bool):
        self.enabled = bool(flag)
        if not self.enabled:
            self.hide()

    def _on_motion(self, ev):
        if not self.enabled:
            return
        iid = self.tree.identify_row(ev.y)
        if not iid:
            self.hide()
            return
        if iid == self._hover_iid and (self._after_id is not None or self._popup is not None):
            return
        self.hide()
        self._hover_iid = iid
        rx, ry = ev.x_root, ev.y_root
        self._after_id = self.tree.after(self.delay_ms, lambda i=iid, x=rx, y=ry: self._start_fetch(i, x, y))

    def _start_fetch(self, iid, x_root, y_root):
        self._after_id = None
        if not self.tree.winfo_exists() or self._hover_iid != iid:
            return
        self._req_token += 1
        token = self._req_token
        try:
            # Allow get_preview_fn to return either a ready (cache_key, data) or a (cache_key, compute_callable)
            res = self.get_preview_fn(iid, self._cache)
            if not res:
                return
            cache_key, payload = res
            if payload is None:
                return
            if callable(payload):
                def _worker():
                    try:
                        data = payload()
                    except Exception:
                        return
                    if data is None:
                        return
                    try:
                        self.tree.after(0, lambda d=data: self._finish_show(token, iid, cache_key, d, x_root, y_root))
                    except Exception:
                        pass
                threading.Thread(target=_worker, daemon=True).start()
            else:
                self._finish_show(token, iid, cache_key, payload, x_root, y_root)
        except Exception:
            return

    def _finish_show(self, token, iid, cache_key, data, x_root, y_root):
        if token != self._req_token or self._hover_iid != iid or not self.tree.winfo_exists():
            return
        self._cache[cache_key] = data
        if self._popup is not None:
            try:
                if self._popup.winfo_exists():
                    self._popup.destroy()
            except Exception:
                pass
            self._popup = None

        pop = tk.Toplevel(self.tree)
        pop.wm_overrideredirect(True)
        pal = getattr(self.app, '_palette', {'bg': '#ffffff', 'fg': '#1a1a1a', 'entry_bg': '#ffffff', 'entry_fg': '#1a1a1a'})
        pop.configure(background=pal.get('border', '#888888'), padx=1, pady=1)
        frame = BeforeAfterPreviewFrame(pop, palette=pal, compact=True)
        frame.pack(fill='both', expand=True)
        frame.load_preview_data(data)
        pop.update_idletasks()

        pw = min(680, max(540, pop.winfo_reqwidth()))
        ph = min(340, max(240, pop.winfo_reqheight()))
        vx, vy = 0, 0
        sw = self.tree.winfo_screenwidth() or 1280
        sh = self.tree.winfo_screenheight() or 800
        try:
            import gui as _gui_mod
            wa = getattr(_gui_mod, '_monitor_work_area', None)
            if callable(wa):
                rect = wa(x_root, y_root)
                if rect:
                    vx, vy, vr, vb = rect
                    sw, sh = vr - vx, vb - vy
        except Exception:
            pass
        px = min(x_root + 18, max(vx, vx + sw - pw - 12))
        py = min(y_root + 18, max(vy, vy + sh - ph - 24))
        if py + ph > vy + sh - 20 and y_root - ph - 12 >= vy:
            py = y_root - ph - 12
        pop.geometry(f'{pw}x{ph}+{px}+{py}')
        self._popup = pop


def open_cleanup_preview_window(app, parent, preview_data: dict, title_suffix: str = ''):
    """Open a larger, resizable, scrollable Before/After comparison window."""
    title = f'Content Cleanup Preview — {title_suffix or preview_data.get("location", "")}'
    d = app.create_dialog(title, 960, 620, parent=parent, modal=False, resizable=True)
    pal = getattr(app, '_palette', None)
    view = BeforeAfterPreviewFrame(d, palette=pal, compact=False)
    view.pack(fill='both', expand=True, padx=8, pady=(6, 4))
    view.load_preview_data(preview_data)

    bt = ttk.Frame(d)
    bt.pack(fill='x', padx=10, pady=(2, 8))
    if preview_data.get('preview_error'):
        footer = f'Preview error ({preview_data["preview_error"]}) — exact cleanup transform could not be shown.'
    elif preview_data.get('truncated'):
        footer = 'Preview truncated for a large section — full-document transformation is not shown.'
    else:
        footer = 'Read-only preview using the exact Content Cleanup plan. Original EPUB is not modified.'
    ttk.Label(bt, text=footer).pack(side='left')
    ttk.Button(bt, text='Close', command=d.destroy).pack(side='right')
    d.bind('<Escape>', lambda _e: d.destroy())
    return d


def open_document_preview(app, book_or_path, parent=None):
    """Open the reusable offline Document Preview dialog (EPUB, CBZ, CBT, CB7, CBR, FB2, PDF)."""
    import document_preview as dprev
    from PIL import Image
    from gui import make_tk_photo

    target_path = book_or_path.path if hasattr(book_or_path, 'path') else book_or_path
    session = dprev.DEFAULT_PREVIEW_MANAGER.register(dprev.DocumentPreviewSession(target_path))
    card = session.book_card()
    title_name = card.title if card else session.path.name
    d = app.create_dialog(
        f'Document Preview — {title_name}', 1020, 680,
        parent=(parent or app), modal=False, resizable=True,
    )
    pal = getattr(app, '_palette', None) or {
        'bg': '#f5f6f8', 'fg': '#1a1a1a', 'entry_bg': '#ffffff', 'entry_fg': '#1a1a1a', 'muted': '#666666',
    }
    state = {'idx': 0, 'closed': False, 'cover_photo': None, 'page_photo': None, 'search_hits': [], 'hit_idx': -1}

    # Book Card header
    hdr = ttk.LabelFrame(d, text='Book Card')
    hdr.pack(fill='x', padx=8, pady=(6, 4))
    cov_lbl = ttk.Label(hdr, text='No cover', width=10, anchor='center')
    cov_lbl.pack(side='left', padx=8, pady=4)
    if card and card.cover_bytes:
        try:
            with Image.open(io.BytesIO(card.cover_bytes)) as raw_im:
                raw_im.load()
                im = raw_im.copy()
            im.thumbnail((72, 100))
            state['cover_photo'] = make_tk_photo(d, im)
            cov_lbl.config(image=state['cover_photo'], text='')
        except Exception:
            pass
    info_box = ttk.Frame(hdr)
    info_box.pack(side='left', fill='x', expand=True, padx=4, pady=4)
    if card:
        auth = ', '.join(card.authors) if card.authors else '—'
        ttk.Label(info_box, text=card.title, font=('TkDefaultFont', 11, 'bold')).pack(anchor='w')
        ttk.Label(
            info_box,
            text=f'Author(s): {auth}   |   Format: {card.format_label}   |   Sections/Pages: {card.page_or_section_count}',
        ).pack(anchor='w')
        ttk.Label(info_box, text=f'Protection: {card.protection_summary}', style='Muted.TLabel').pack(anchor='w')
    else:
        ttk.Label(info_box, text=session.init_error or session.path.name).pack(anchor='w')

    # Optional search bar placeholder slot (wired when content_search is available)
    search_bar = ttk.Frame(d)
    search_bar.pack(fill='x', padx=8, pady=(0, 4))
    search_var = tk.StringVar()
    case_var = tk.BooleanVar(value=False)
    regex_var = tk.BooleanVar(value=False)
    ttk.Label(search_bar, text='Find:').pack(side='left', padx=(0, 4))
    search_entry = ttk.Entry(search_bar, textvariable=search_var, width=28)
    search_entry.pack(side='left', padx=(0, 4))
    ttk.Checkbutton(search_bar, text='Case', variable=case_var).pack(side='left', padx=2)
    ttk.Checkbutton(search_bar, text='Regex', variable=regex_var).pack(side='left', padx=2)
    search_status = ttk.Label(search_bar, text='', style='Muted.TLabel')
    btn_search = ttk.Button(search_bar, text='Search')
    btn_find_sel = ttk.Button(search_bar, text='Find Selected')
    btn_prev_hit = ttk.Button(search_bar, text='◀ Prev Match')
    btn_next_hit = ttk.Button(search_bar, text='Next Match ▶')
    btn_search.pack(side='left', padx=2)
    btn_find_sel.pack(side='left', padx=2)
    btn_prev_hit.pack(side='left', padx=2)
    btn_next_hit.pack(side='left', padx=2)
    search_status.pack(side='left', padx=(8, 0))

    # Main split pane: navigation list on left, rendered content on right
    split = ttk.PanedWindow(d, orient='horizontal')
    split.pack(fill='both', expand=True, padx=8, pady=4)

    nav_frame = ttk.Frame(split, width=230)
    nav_list = tk.Listbox(
        nav_frame, exportselection=False,
        bg=pal.get('entry_bg', '#ffffff'), fg=pal.get('entry_fg', '#1a1a1a'),
        width=28,
    )
    nav_vs = ttk.Scrollbar(nav_frame, orient='vertical', command=nav_list.yview)
    nav_list.config(yscrollcommand=nav_vs.set)
    nav_list.pack(side='left', fill='both', expand=True)
    nav_vs.pack(side='right', fill='y')
    split.add(nav_frame, weight=1)

    content_frame = ttk.Frame(split)
    split.add(content_frame, weight=4)

    text_pane = SafeXhtmlPane(content_frame, 'Preview', palette=pal, compact=False)
    try:
        text_pane.text.config(padx=14, pady=10, spacing2=3)
        text_pane.text.tag_configure('active_hit_hl', background='#ff9800', foreground='#111111')
    except Exception:
        pass
    image_lbl = ttk.Label(content_frame, anchor='center')
    text_pane.pack(fill='both', expand=True)

    for sec in session.sections:
        nav_list.insert('end', f'{sec.index + 1}. {sec.title}')

    tech_state = {'open': False}
    tech_frame = ttk.LabelFrame(d, text='Technical Details (Internal Resource & Security Containment)')
    status_lbl = ttk.Label(tech_frame, text=dprev.PREVIEW_LIMITATIONS_NOTE, style='Muted.TLabel', wraplength=960, justify='left')
    status_lbl.pack(fill='x', padx=8, pady=4)

    def _render_index(idx: int, highlight_query: str = '', focus_occ: int = 1):
        if state['closed'] or session.is_closed:
            return
        if not session.sections:
            text_pane.render_plain(session.init_error or 'No previewable content.')
            return
        idx = max(0, min(idx, len(session.sections) - 1))
        state['idx'] = idx
        nav_list.selection_clear(0, 'end')
        nav_list.selection_set(idx)
        nav_list.see(idx)

        try:
            res = session.render_section(idx)
        except Exception as exc:
            image_lbl.pack_forget()
            text_pane.pack(fill='both', expand=True)
            text_pane.render_plain(f'Preview error: {exc}')
            return

        if res.section.kind == 'comic_page':
            text_pane.pack_forget()
            image_lbl.pack(fill='both', expand=True)
            pimg = res.images[0] if res.images else None
            if pimg and pimg.data:
                try:
                    with Image.open(io.BytesIO(pimg.data)) as raw_im:
                        raw_im.load()
                        im = raw_im.copy()
                    im.thumbnail((760, 560))
                    state['page_photo'] = make_tk_photo(d, im)
                    image_lbl.config(image=state['page_photo'], text='')
                except Exception as exc:
                    state['page_photo'] = None
                    image_lbl.config(image='', text=f'Unable to decode image: {exc}')
            else:
                state['page_photo'] = None
                image_lbl.config(image='', text=(pimg.blocked_reason if pimg else 'Image unavailable'))
        else:
            image_lbl.pack_forget()
            text_pane.pack(fill='both', expand=True)
            text_pane._photos.clear()
            text_pane.text.config(state='normal')
            text_pane.text.delete('1.0', 'end')
            img_map = {im.src: im.data for im in res.images if im.data}
            for kind, payload, tags in res.runs:
                if kind in ('text', 'newline', 'hr'):
                    text_pane.text.insert('end', payload, tags)
                elif kind == 'image':
                    src, alt = payload
                    raw_b = img_map.get(src)
                    if raw_b:
                        try:
                            with Image.open(io.BytesIO(raw_b)) as raw_im:
                                raw_im.load()
                                im = raw_im.copy()
                            im.thumbnail((240, 240))
                            ph = make_tk_photo(text_pane, im)
                            text_pane._photos.append(ph)
                            text_pane.text.image_create('end', image=ph)
                            text_pane.text.insert('end', '\n', tags)
                            continue
                        except Exception:
                            pass
                    label = f'[Image: {alt or src}]' if (alt or src) else '[Image]'
                    text_pane.text.insert('end', label + '\n', ('muted',))
            if res.truncated:
                text_pane.text.insert('end', '\n[Preview truncated at safe display limit]\n', ('muted',))
            if highlight_query:
                q_norm = ' '.join(highlight_query.split())
                if q_norm:
                    pos = '1.0'
                    first_idx = None
                    focus_idx = None
                    occ = 0
                    while True:
                        found = text_pane.text.search(q_norm, pos, stopindex='end', nocase=(not case_var.get()))
                        if not found:
                            break
                        occ += 1
                        end_idx = f'{found}+{len(q_norm)}c'
                        text_pane.text.tag_add('link_unwrap_hl', found, end_idx)
                        if first_idx is None:
                            first_idx = found
                        if occ == focus_occ:
                            focus_idx = found
                        pos = end_idx
                    if focus_idx or first_idx:
                        target_idx = focus_idx or first_idx
                        try:
                            text_pane.text.tag_add('active_hit_hl', target_idx, f'{target_idx}+{len(q_norm)}c')
                        except Exception:
                            pass
                        text_pane.text.see(target_idx)
            text_pane.text.config(state='disabled')

        hz = f'\nBlocked hazards: {", ".join(res.hazards_blocked)}' if res.hazards_blocked else ''
        wn = f'\nWarning: {res.warnings[0]}' if res.warnings else ''
        status_lbl.config(
            text=f'Chapter {idx + 1}/{len(session.sections)}: {res.section.title}\n'
                 f'Internal resource: {res.section.resource_path}{hz}{wn}\n'
                 f'{dprev.PREVIEW_LIMITATIONS_NOTE}'
        )

    def _on_select(_ev=None):
        sel = nav_list.curselection()
        if sel:
            _render_index(sel[0])

    def _jump_hit(delta: int):
        hits = state['search_hits']
        if not hits:
            return
        state['hit_idx'] = (state['hit_idx'] + delta) % len(hits)
        h = hits[state['hit_idx']]
        sec_idx = 0
        for s in session.sections:
            if s.resource_path == h.entry:
                sec_idx = s.index
                break
        _render_index(sec_idx, highlight_query=h.matched_text or search_var.get())
        search_status.config(text=f'Match {state["hit_idx"] + 1} of {len(hits)}')

    def _run_search():
        q = search_var.get()
        if not q.strip():
            state['search_hits'] = []
            state['hit_idx'] = -1
            search_status.config(text='')
            return
        try:
            import content_search as csearch
            opts = csearch.SearchOptions(case_sensitive=case_var.get(), regex=regex_var.get())
            rep = csearch.search_document(session.path, q, opts)
            state['search_hits'] = list(rep.matches)
            state['hit_idx'] = 0 if rep.matches else -1
            if rep.error:
                search_status.config(text=rep.error)
            elif not rep.matches:
                search_status.config(text='No matches')
            else:
                search_status.config(text=f'Match 1 of {len(rep.matches)}')
                _jump_hit(0)
        except Exception as exc:
            search_status.config(text=f'Search error: {exc}')

    def _selected_text() -> str:
        try:
            return text_pane.text.get('sel.first', 'sel.last').strip()
        except tk.TclError:
            return ''

    def _find_selected():
        sel_txt = _selected_text()
        if sel_txt:
            search_var.set(sel_txt)
            _run_search()

    def _current_entry_path() -> str:
        idx = state['idx']
        if 0 <= idx < len(session.sections):
            return str(session.sections[idx].resource_path or '')
        return ''

    def _send_to_find_replace():
        sel_txt = _selected_text()
        import workspace_dialogs
        workspace_dialogs.open_content_editor_dialog(
            app, session.path, initial_query=sel_txt, initial_tab='find_replace', parent=d,
        )

    def _send_to_remove():
        sel_txt = _selected_text()
        import workspace_dialogs
        workspace_dialogs.open_content_editor_dialog(
            app, session.path, initial_query=sel_txt, initial_tab='remove',
            initial_entry=_current_entry_path(), parent=d,
        )

    def _send_to_cleanup():
        sel_txt = _selected_text()
        import dialogs
        dialogs.open_content_cleanup(app, initial_domain=sel_txt, initial_phrase=sel_txt)

    is_epub_preview = session.path.name.lower().endswith('.epub')
    ctx_menu = tk.Menu(text_pane.text, tearoff=0)
    ctx_menu.add_command(label='Find Matching Occurrences in Document', command=_find_selected)
    if is_epub_preview:
        ctx_menu.add_separator()
        ctx_menu.add_command(label='Find & Replace Selected…', command=_send_to_find_replace)
        ctx_menu.add_command(label='Propose Removal…', command=_send_to_remove)
        ctx_menu.add_command(label='Cleanup Rule…', command=_send_to_cleanup)
    text_pane.text.bind(
        '<Button-3>',
        lambda ev: ctx_menu.tk_popup(ev.x_root, ev.y_root) if text_pane.text.tag_ranges('sel') else None,
        add='+',
    )

    btn_search.config(command=_run_search)
    btn_find_sel.config(command=_find_selected)
    btn_prev_hit.config(command=lambda: _jump_hit(-1))
    btn_next_hit.config(command=lambda: _jump_hit(1))
    search_entry.bind('<Return>', lambda _e: _run_search())
    nav_list.bind('<<ListboxSelect>>', _on_select)

    bt = ttk.Frame(d)
    bt.pack(fill='x', padx=8, pady=(2, 4))
    ttk.Button(bt, text='◀ Previous', command=lambda: _render_index(state['idx'] - 1)).pack(side='left', padx=2)
    ttk.Button(bt, text='Next ▶', command=lambda: _render_index(state['idx'] + 1)).pack(side='left', padx=2)
    if is_epub_preview:
        ttk.Separator(bt, orient='vertical').pack(side='left', fill='y', padx=8)
        ttk.Button(bt, text='Find & Replace Selected…', command=_send_to_find_replace).pack(side='left', padx=2)
        ttk.Button(bt, text='Propose Removal…', command=_send_to_remove).pack(side='left', padx=2)
        ttk.Button(bt, text='Cleanup Rule…', command=_send_to_cleanup).pack(side='left', padx=2)
    btn_tech = ttk.Button(bt, text='Technical Details')

    def _toggle_tech():
        if tech_state['open']:
            tech_frame.pack_forget()
            tech_state['open'] = False
            btn_tech.config(text='Technical Details')
        else:
            tech_frame.pack(fill='x', padx=8, pady=(0, 6))
            tech_state['open'] = True
            btn_tech.config(text='Hide Technical Details')

    btn_tech.config(command=_toggle_tech)
    ttk.Button(bt, text='Close', command=d.destroy).pack(side='right', padx=2)
    btn_tech.pack(side='right', padx=2)

    def _cleanup(_ev=None):
        if state['closed']:
            return
        state['closed'] = True
        dprev.DEFAULT_PREVIEW_MANAGER.unregister(session)
        session.close()
        state['cover_photo'] = None
        state['page_photo'] = None

    d.bind('<Destroy>', lambda ev: _cleanup(ev) if ev.widget is d else None, add='+')
    d.bind('<Escape>', lambda _e: d.destroy())
    d.bind('<Left>', lambda _e: _render_index(state['idx'] - 1) if d.focus_get() is not search_entry else None)
    d.bind('<Right>', lambda _e: _render_index(state['idx'] + 1) if d.focus_get() is not search_entry else None)

    if session.sections:
        _render_index(0)
    else:
        text_pane.render_plain(session.init_error or 'No previewable content.')
    return d
