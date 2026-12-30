"""Advanced modal dialogs for EPUB MetaManager (Cover Browser, Review Online/All Changes,
Extended Batch Lookup, Audit, Duplicates, Smart Batch Workflows, Cleanup Profiles, Copy/Paste,
Manual Search, Settings Export/Import, EPUB Validation, and Help/Diagnostics/About).
"""
import copy, datetime, io, json, logging, os, platform, re, shutil, subprocess, sys, tempfile, threading, urllib.error, urllib.request, webbrowser
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

import mutations
import app_info, app_logging, batch, content_cleanup, documents, epub_metadata as em, net_tls, renamer
from credentials import redact_secrets
from epub_metadata import (APP_DESCRIPTION, APP_NAME, APP_VERSION, KEYS, LISTS, active_config_mode, app_base_dir,
                           cache_dir, clear_unchecked, list_backups, resource_base_dir, restore_backup, run_epubcheck,
                           save_settings, validate_epub)
from providers import (CoverError, LookupCancelled, POLICY_FIELDS, PROVIDER_GUIDES, PROVIDER_LABELS, ProviderError,
                       download_cover, extract_isbns, plan_metadata_updates)

_LOG = app_logging.get_logger('dialogs')


def _fmt_val(k, v):
    if isinstance(v, list):
        return (batch.join_values(k, v) if k in LISTS else ', '.join(str(x) for x in v))[:140]
    return str(v or '')[:140].replace('\n', ' ')


def _prep_dialog(app, title, w=None, h=None, modal=False, resizable=True):
    """Create a themed, icon-enabled, geometry-clamped Toplevel via App.create_dialog."""
    return app.create_dialog(title, w=w, h=h, modal=modal, resizable=resizable)


# ---- 1. Cover Browser Dialog (Section 7)
def open_cover_browser(app, book, *, discover_fn=None):
    caps = getattr(book, 'capabilities', documents.EPUB_CAPS)
    if not getattr(caps, 'supports_cover_replace', caps.supports_cover):
        messagebox.showinfo('Cover Browser unavailable',
                            f'Cover replacement is not supported for {getattr(book, "format_label", "this")} files.',
                            parent=app)
        return
    d = _prep_dialog(app, f'Cover Browser — {book.fields["title"] or book.path.name}', 920, 640)
    cancel_ev = threading.Event()
    all_covers = []
    filtered = []
    idx = [0]
    big_photo = [None]
    thumb_photos = []
    selected_bytes = [None]

    # Filter bar
    flt = ttk.Frame(d)
    flt.pack(fill='x', padx=8, pady=6)
    p_var = tk.StringVar(value='All providers')
    l_var = tk.StringVar(value='All languages')
    e_var = tk.StringVar(value='')
    r_var = tk.StringVar(value='0')
    ttk.Label(flt, text='Provider:').pack(side='left')
    p_cb = ttk.Combobox(flt, textvariable=p_var, state='readonly', width=14, values=['All providers'])
    p_cb.pack(side='left', padx=(2, 6))
    ttk.Label(flt, text='Language:').pack(side='left')
    l_cb = ttk.Combobox(flt, textvariable=l_var, state='readonly', width=10, values=['All languages'])
    l_cb.pack(side='left', padx=(2, 6))
    ttk.Label(flt, text='Edition:').pack(side='left')
    ttk.Entry(flt, textvariable=e_var, width=14).pack(side='left', padx=(2, 6))
    ttk.Label(flt, text='Min width (px):').pack(side='left')
    ttk.Combobox(flt, textvariable=r_var, state='readonly', width=6, values=['0', '200', '400', '600', '800']).pack(side='left', padx=(2, 6))
    refresh_btn = ttk.Button(flt, text='Refresh')
    refresh_btn.pack(side='right')

    status_lbl = ttk.Label(d, text='Discovering covers…', style='Accent.TLabel')
    status_lbl.pack(anchor='w', padx=10)

    # Center preview + metadata info
    mid = ttk.Frame(d)
    mid.pack(fill='both', expand=True, padx=8, pady=4)
    prev_box = ttk.Frame(mid, relief='sunken', borderwidth=1)
    prev_box.pack(side='left', fill='both', expand=True)
    prev_lbl = ttk.Label(prev_box, text='Loading…', anchor='center')
    prev_lbl.pack(fill='both', expand=True, padx=8, pady=8)

    info_f = ttk.LabelFrame(mid, text='Cover details', width=260)
    info_f.pack(side='right', fill='y', padx=(8, 0))
    info_f.pack_propagate(False)
    info_lbl = ttk.Label(info_f, text='', justify='left', wraplength=240)
    info_lbl.pack(anchor='nw', padx=8, pady=8)

    # Navigation + thumbnail strip
    nav = ttk.Frame(d)
    nav.pack(fill='x', padx=8, pady=2)
    prev_btn = ttk.Button(nav, text='◀ Previous')
    prev_btn.pack(side='left')
    idx_lbl = ttk.Label(nav, text='0 / 0', width=14, anchor='center')
    idx_lbl.pack(side='left', padx=8)
    next_btn = ttk.Button(nav, text='Next ▶')
    next_btn.pack(side='left')

    strip_canvas = tk.Canvas(d, height=96, highlightthickness=0)
    strip_canvas._is_pill_canvas = True
    strip_sb = ttk.Scrollbar(d, orient='horizontal', command=strip_canvas.xview)
    strip_inner = ttk.Frame(strip_canvas)
    strip_canvas.create_window((0, 0), window=strip_inner, anchor='nw')
    strip_canvas.configure(xscrollcommand=strip_sb.set)
    strip_inner.bind('<Configure>', lambda e: strip_canvas.configure(scrollregion=strip_canvas.bbox('all')))
    strip_canvas.pack(fill='x', padx=8, pady=(4, 0))
    strip_sb.pack(fill='x', padx=8)

    # Bottom actions
    bt = ttk.Frame(d)
    bt.pack(fill='x', padx=8, pady=8)
    use_btn = ttk.Button(bt, text='Use This Cover', state='disabled')
    orig_btn = ttk.Button(bt, text='Keep Original')
    use_btn.pack(side='left', padx=4)
    orig_btn.pack(side='left', padx=4)
    ttk.Button(bt, text='Cancel', command=lambda: (cancel_ev.set(), d.destroy())).pack(side='right')

    def show_current():
        if not filtered:
            prev_lbl.config(image='', text='No covers match the current filters.')
            idx_lbl.config(text='0 / 0')
            info_lbl.config(text='')
            use_btn.config(state='disabled')
            return
        idx[0] = max(0, min(idx[0], len(filtered) - 1))
        c = filtered[idx[0]]
        idx_lbl.config(text=f'{idx[0] + 1} / {len(filtered)}')
        dims = f'{c.width} × {c.height} px' if c.width and c.height else 'Loading…'
        sz = f'{c.file_size / 1024:.1f} KB' if c.file_size else '—'
        info_lbl.config(text=(
            f'Provider: {c.source}\n'
            f'Edition: {c.edition_title or "—"}\n'
            f'Format: {c.edition_format or "—"}\n'
            f'Language: {c.language or "—"}\n'
            f'ISBN: {c.isbn or "—"}\n'
            f'Dimensions: {dims}\n'
            f'File size: {sz}'
        ))
        if c.raw_bytes:
            _render_big(c)
        elif c.url:
            prev_lbl.config(image='', text='Downloading cover…')
            use_btn.config(state='disabled')
            _load_full(c)

    def _render_big(c):
        try:
            from PIL import Image
            from gui import make_tk_photo
            with Image.open(io.BytesIO(c.raw_bytes)) as raw_im:
                if raw_im.width * raw_im.height > em.MAX_COVER_PIXELS:
                    raise em.EpubError('Cover exceeds safe pixel limit')
                raw_im.load()
                im = raw_im.copy()
            im.thumbnail((420, 360))
            big_photo[0] = make_tk_photo(d, im)
            prev_lbl.config(image=big_photo[0], text='')
            selected_bytes[0] = c.raw_bytes
            use_btn.config(state='normal' if not c.is_original else 'disabled')
        except Exception as e:
            prev_lbl.config(image='', text=f'Could not display cover: {e}')
            use_btn.config(state='disabled')

    def _load_full(c):
        def worker():
            try:
                raw, w, h, _, sha, dh = download_cover(c.url, cache=app.cache)
                c.raw_bytes, c.width, c.height, c.file_size, c.sha256, c.dhash = raw, w, h, len(raw), sha, dh
                app._post(lambda: (_render_strip(), show_current()) if d.winfo_exists() and filtered and filtered[idx[0]] is c else None)
            except CoverError as e:
                app._post(lambda err=str(e): prev_lbl.config(image='', text=f'Download failed: {err}') if d.winfo_exists() else None)
        threading.Thread(target=worker, daemon=True).start()

    strip_cells = []

    def _update_strip_borders():
        pal = getattr(app, '_palette', None) or {'sel_bg': '#1e6fd9', 'border': '#cccccc'}
        sel_bg = pal.get('sel_bg', '#1e6fd9')
        unsel_border = pal.get('border', '#cccccc')
        for i, cell in enumerate(strip_cells):
            if cell.winfo_exists():
                cell.configure(bg=sel_bg if i == idx[0] else unsel_border)

    def _render_strip(restore_focus=False):
        had_focus = restore_focus
        try:
            cur_focus = d.focus_get()
            if cur_focus is not None and str(cur_focus).startswith(str(strip_inner)):
                had_focus = True
        except Exception:
            pass
        for w in strip_inner.winfo_children():
            w.destroy()
        strip_cells.clear()
        thumb_photos.clear()
        from PIL import Image
        from gui import make_tk_photo
        pal = getattr(app, '_palette', None) or {'field_bg': '#ffffff', 'field_fg': '#1a1a1a', 'sel_bg': '#1e6fd9', 'border': '#cccccc'}
        sel_bg = pal.get('sel_bg', '#1e6fd9')
        unsel_border = pal.get('border', '#cccccc')
        focus_btn = None
        for i, c in enumerate(filtered):
            bg = sel_bg if i == idx[0] else unsel_border
            cell = tk.Frame(strip_inner, bg=bg, padx=2, pady=2)
            cell._custom_bg = True
            cell.pack(side='left', padx=3, pady=3)
            strip_cells.append(cell)
            if c.raw_bytes:
                try:
                    with Image.open(io.BytesIO(c.raw_bytes)) as raw_im:
                        if raw_im.width * raw_im.height > em.MAX_COVER_PIXELS:
                            raise em.EpubError('Cover exceeds safe pixel limit')
                        raw_im.load()
                        im = raw_im.copy()
                    im.thumbnail((56, 78))
                    ph = make_tk_photo(d, im)
                    thumb_photos.append(ph)
                    b = ttk.Button(cell, image=ph, command=lambda n=i: _pick(n))
                except Exception:
                    b = ttk.Button(cell, text=f'{i + 1}\n{c.source[:8]}', width=8, command=lambda n=i: _pick(n))
            else:
                b = ttk.Button(cell, text=f'{i + 1}\n{c.source[:8]}', width=8, command=lambda n=i: _pick(n))
            b.bind('<Return>', lambda _e, w=b: (w.invoke(), 'break')[1])
            b.pack(fill='both', expand=True)
            if i == idx[0]:
                focus_btn = b
        if had_focus and focus_btn is not None and focus_btn.winfo_exists():
            focus_btn.focus_set()

    def _pick(n):
        idx[0] = n
        _update_strip_borders()
        show_current()

    def apply_filters(*_):
        pv, lv, ev, min_w = p_var.get(), l_var.get(), e_var.get().strip().casefold(), int(r_var.get() or 0)
        filtered[:] = [
            c for c in all_covers
            if (pv == 'All providers' or c.source == pv)
            and (lv == 'All languages' or (c.language or '').casefold() == lv.casefold())
            and (not ev or ev in (c.edition_title or '').casefold() or ev in (c.edition_format or '').casefold())
            and (c.width == 0 or c.width >= min_w or c.is_original)
        ]
        idx[0] = 0
        _render_strip()
        show_current()

    def start_discover(force=False):
        status_lbl.config(text='Discovering covers from enabled providers…')
        refresh_btn.config(state='disabled')
        orig_bytes = book.cover_bytes()
        title, authors, isbns = book.fields['title'], list(book.fields['authors']), extract_isbns(book.fields, book.info)

        def worker():
            fn = discover_fn if discover_fn is not None else app.provider.discover_covers
            covs = fn(title, authors, isbns, original_cover_bytes=orig_bytes,
                      cancel_event=app._combined_cancel(cancel_ev), force_refresh=force)

            def finish():
                if not d.winfo_exists():
                    return
                all_covers[:] = covs
                provs = ['All providers'] + sorted({c.source for c in covs if c.source})
                langs = ['All languages'] + sorted({c.language for c in covs if c.language})
                p_cb.config(values=provs)
                l_cb.config(values=langs)
                refresh_btn.config(state='normal')
                status_lbl.config(text=f'Found {len(covs)} cover candidate(s).')
                apply_filters()
                # Fetch first few thumbnails asynchronously
                for c in covs[:8]:
                    if not c.raw_bytes and c.thumb_url and not cancel_ev.is_set():
                        threading.Thread(target=_load_thumb, args=(c,), daemon=True).start()

            app._post(finish)

        def _load_thumb(c):
            if cancel_ev.is_set() or app.closing.is_set():
                return
            try:
                raw, w, h, _, sha, dh = download_cover(c.thumb_url or c.url, cache=app.cache)
                if not c.raw_bytes:
                    c.raw_bytes, c.width, c.height, c.file_size, c.sha256, c.dhash = raw, w, h, len(raw), sha, dh
                app._post(lambda: _render_strip() if d.winfo_exists() else None)
            except CoverError:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def use_cover():
        if not filtered or not filtered[idx[0]].raw_bytes:
            return
        try:
            before = app.history.snapshot([book])
            book.set_cover(filtered[idx[0]].raw_bytes)
            app.history.push('Replace cover', before, app.history.snapshot([book]))
            app.show_cover(book)
            app.refresh_row(book)
            cancel_ev.set()
            d.destroy()
        except Exception as e:
            messagebox.showerror('Cover error', str(e), parent=d)

    def keep_orig():
        if book.cover_new is not None:
            before = app.history.snapshot([book])
            book.cover_new = None
            app.history.push('Keep original cover', before, app.history.snapshot([book]))
            app.show_cover(book)
            app.refresh_row(book)
        cancel_ev.set()
        d.destroy()

    prev_btn.config(command=lambda: _pick(max(0, idx[0] - 1)))
    next_btn.config(command=lambda: _pick(min(len(filtered) - 1, idx[0] + 1)))
    refresh_btn.config(command=lambda: start_discover(force=True))
    use_btn.config(command=use_cover)
    orig_btn.config(command=keep_orig)
    for v in (p_var, l_var, e_var, r_var):
        v.trace_add('write', apply_filters)
    d.bind('<Left>', lambda e: _pick(max(0, idx[0] - 1)))
    d.bind('<Right>', lambda e: _pick(min(len(filtered) - 1, idx[0] + 1)))
    d.bind('<Escape>', lambda e: (cancel_ev.set(), d.destroy()))
    d.protocol('WM_DELETE_WINDOW', lambda: (cancel_ev.set(), d.destroy()))
    start_discover(force=False)


# ---- 2. Review Online Changes Dialog (Section 6)
def open_review_online(app, book):
    st = app._sugg_state(book)
    pending = st.get('pending_fields') or {}
    auto_applied = st.get('auto_applied') or {}
    if not pending and not auto_applied:
        messagebox.showinfo('Review Online Changes', 'No online metadata suggestions or auto-populated fields for this book.')
        return
    d = _prep_dialog(app, f'Review Online Changes — {book.fields["title"] or book.path.name}', 940, 520)

    diag = st.get('diagnostics') or []
    if diag:
        ttk.Label(d, text='Diagnostics: ' + ' | '.join(diag[-3:]), style='Muted.TLabel', wraplength=910).pack(anchor='w', padx=8, pady=4)

    frm = ttk.Frame(d)
    frm.pack(fill='both', expand=True, padx=8, pady=4)
    cols = ('accept', 'field', 'orig', 'cur', 'sugg', 'src', 'kind')
    tv = ttk.Treeview(frm, columns=cols, show='headings')
    heads = (('accept', 'Accept', 55), ('field', 'Field', 100), ('orig', 'Original', 170),
             ('cur', 'Current Staged', 170), ('sugg', 'Suggested', 190), ('src', 'Provider', 110), ('kind', 'Match', 110))
    for c, t, w in heads:
        tv.heading(c, text=t)
        tv.column(c, width=w)
    tv.pack(fill='both', expand=True)

    checks = {}
    for k, info in pending.items():
        checks[k] = info.get('match_kind') != 'edition_unverified'
        tv.insert('', 'end', k, values=(
            '☑' if checks[k] else '☐', batch.LABELS.get(k, k), _fmt_val(k, book.orig.get(k)),
            _fmt_val(k, book.fields.get(k)), _fmt_val(k, info['value']),
            info.get('source', ''), info.get('match_kind', ''),
        ))

    def toggle_row(_=None):
        sel = tv.selection()
        if not sel or sel[0] not in checks:
            return
        k = sel[0]
        checks[k] = not checks[k]
        vals = list(tv.item(k, 'values'))
        vals[0] = '☑' if checks[k] else '☐'
        tv.item(k, values=vals)

    tv.bind('<Double-Button-1>', toggle_row)
    tv.bind('<space>', toggle_row)

    def accept_selected():
        chosen = {k: pending[k] for k, on in checks.items() if on and k in pending}
        if not chosen:
            return
        before = app.history.snapshot([book])
        for k, info in chosen.items():
            prev_val = copy.deepcopy(book.fields[k])
            book.fields[k] = copy.deepcopy(info['value'])
            st.setdefault('auto_applied', {})[k] = {'prev': prev_val, 'applied': copy.deepcopy(info['value']),
                                                    'source': info.get('source', '')}
            pending.pop(k, None)
            if k == 'tags':
                st['suggested'] = []
        app.history.push('Accept online metadata', before, app.history.snapshot([book]))
        app.refresh_all()
        d.destroy()

    def accept_safe():
        for k in list(checks):
            checks[k] = pending[k].get('match_kind') != 'edition_unverified'
        accept_selected()

    def dismiss():
        pending.clear()
        st['suggested'] = []
        app.refresh_all()
        d.destroy()

    def undo_online():
        """Undo online-populated fields while preserving unrelated & subsequent manual edits."""
        if not auto_applied:
            messagebox.showinfo('Undo Online Changes', 'No automatically populated fields to undo.', parent=d)
            return
        before = app.history.snapshot([book])
        reverted = 0
        for k, rec in list(auto_applied.items()):
            # Only revert if user has not subsequently modified this field manually
            if book.fields[k] == rec['applied']:
                book.fields[k] = copy.deepcopy(rec['prev'])
                reverted += 1
            auto_applied.pop(k, None)
        app.history.push('Undo online changes', before, app.history.snapshot([book]))
        app.refresh_all()
        messagebox.showinfo('Undo Online Changes', f'Reverted {reverted} field(s); manual edits preserved.', parent=d)
        d.destroy()

    bt = ttk.Frame(d)
    bt.pack(fill='x', padx=8, pady=8)
    ttk.Label(bt, text='Double-click or press Space to toggle Accept.').pack(side='left')
    ttk.Button(bt, text='Close', command=d.destroy).pack(side='right', padx=2)
    ttk.Button(bt, text='Undo Online Changes', command=undo_online).pack(side='right', padx=2)
    ttk.Button(bt, text='Dismiss Suggestions', command=dismiss).pack(side='right', padx=2)
    ttk.Button(bt, text='Accept Safe', command=accept_safe).pack(side='right', padx=2)
    ttk.Button(bt, text='Accept Selected', command=accept_selected).pack(side='right', padx=2)
    d.bind('<Escape>', lambda e: d.destroy())


# ---- 3. Review Metadata Changes Dialog (Single-Book & Batch Side-by-Side Comparison)
def _change_status(orig_val, cur_val):
    def _empty(v):
        return (not v) if isinstance(v, list) else (not str(v or '').strip())
    if orig_val == cur_val:
        return 'Unchanged'
    if _empty(orig_val) and not _empty(cur_val):
        return 'Added'
    if not _empty(orig_val) and _empty(cur_val):
        return 'Removed'
    return 'Modified'


def open_review_all_changes(app):
    if not app.books:
        messagebox.showinfo('Review Changes', 'No books are loaded.')
        return
    dirty = [b for b in app.books.values() if b.dirty]
    d = _prep_dialog(app, 'Review Metadata Changes', 1040, 680)

    default_scope = 'modified' if (len(dirty) > 1 or (dirty and (app.cur is None or not app.cur.dirty))) else ('current' if app.cur else 'modified')
    scope_var = tk.StringVar(value=default_scope)
    show_unchanged = tk.BooleanVar(value=(not dirty))

    ctrl = ttk.Frame(d)
    ctrl.pack(fill='x', padx=8, pady=(8, 4))
    ttk.Label(ctrl, text='Scope:').pack(side='left')
    ttk.Radiobutton(ctrl, text='Current book', value='current', variable=scope_var).pack(side='left', padx=(4, 8))
    ttk.Radiobutton(ctrl, text=f'All modified books ({len(dirty)})', value='modified', variable=scope_var).pack(side='left', padx=(0, 14))
    ttk.Checkbutton(ctrl, text='Show unchanged fields', variable=show_unchanged).pack(side='left')
    summary_lbl = ttk.Label(ctrl, text='')
    summary_lbl.pack(side='right')

    tv_frame = ttk.Frame(d)
    tv_frame.pack(fill='both', expand=True, padx=8, pady=4)
    tv = ttk.Treeview(tv_frame, columns=('book', 'field', 'status', 'orig', 'cur', 'src'), show='headings')
    for c, t, w in (('book', 'Book', 170), ('field', 'Field', 110), ('status', 'Status', 82),
                    ('orig', 'Original', 225), ('cur', 'Proposed (Staged)', 225), ('src', 'Source / Note', 140)):
        tv.heading(c, text=t)
        tv.column(c, width=w)
    vs = ttk.Scrollbar(tv_frame, orient='vertical', command=tv.yview)
    tv.configure(yscrollcommand=vs.set)
    tv.pack(side='left', fill='both', expand=True)
    vs.pack(side='right', fill='y')

    is_dark = app._resolved_theme() == 'dark'
    tv.tag_configure('Added', foreground='#7ee787' if is_dark else '#116329')
    tv.tag_configure('Modified', foreground='#79c0ff' if is_dark else '#0969da')
    tv.tag_configure('Removed', foreground='#ff7b72' if is_dark else '#cf222e')
    tv.tag_configure('Unchanged', foreground='#8b949e' if is_dark else '#6e7781')

    # Full untruncated value viewer for the selected row
    det_frame = ttk.LabelFrame(d, text='Full Field Value (Selected Row)')
    det_frame.pack(fill='x', padx=8, pady=(2, 4))
    det_frame.columnconfigure(0, weight=1)
    det_frame.columnconfigure(1, weight=1)
    ttk.Label(det_frame, text='Original (complete):').grid(row=0, column=0, sticky='w', padx=6, pady=(2, 0))
    ttk.Label(det_frame, text='Proposed / Staged (complete):').grid(row=0, column=1, sticky='w', padx=6, pady=(2, 0))
    det_orig = tk.Text(det_frame, height=4, wrap='word', state='disabled', font='TkDefaultFont')
    det_cur = tk.Text(det_frame, height=4, wrap='word', state='disabled', font='TkDefaultFont')
    det_orig.grid(row=1, column=0, sticky='nsew', padx=(6, 3), pady=(2, 6))
    det_cur.grid(row=1, column=1, sticky='nsew', padx=(3, 6), pady=(2, 6))

    # Optional side-by-side Cover Comparison panel (shown for selected book or first cover-modified book)
    cov_frame = ttk.LabelFrame(d, text='Cover Comparison (Original vs. Proposed)')
    cov_photos = []

    row_map = {}
    full_vals = {}  # iid -> (book, orig_full, cur_full)

    def _set_detail_texts(o_txt, c_txt):
        for w, txt in ((det_orig, o_txt), (det_cur, c_txt)):
            w.config(state='normal')
            w.delete('1.0', 'end')
            w.insert('1.0', txt or '(empty)')
            w.config(state='disabled')

    def _full_val(k, v):
        if isinstance(v, list):
            return batch.join_values(k, v) if k in LISTS else ', '.join(str(x) for x in v)
        return str(v or '')

    def _refresh_cover_compare(books_in_scope, preferred_book=None):
        for child in cov_frame.winfo_children():
            child.destroy()
        cov_photos.clear()
        cov_books = [b for b in books_in_scope if getattr(b, 'cover_new', None) is not None]
        if not cov_books:
            cov_frame.pack_forget()
            return
        cov_frame.pack(fill='x', padx=8, pady=(2, 4))
        b = preferred_book if (preferred_book in cov_books) else cov_books[0]
        from PIL import Image
        from gui import make_tk_photo
        row = ttk.Frame(cov_frame)
        row.pack(fill='x', padx=8, pady=6)
        ttk.Label(row, text=f'{b.fields["title"] or b.path.name}:', font=('TkDefaultFont', 9, 'bold')).pack(side='left', padx=(0, 12))

        orig_bytes = None
        if getattr(b, 'cover_path', None):
            saved_new = b.cover_new
            try:
                b.cover_new = None
                orig_bytes = b.cover_bytes()
            except Exception:
                orig_bytes = None
            finally:
                b.cover_new = saved_new

        for lbl_txt, raw in (('Original Cover', orig_bytes), ('Proposed Cover', b.cover_new)):
            box = ttk.Frame(row)
            box.pack(side='left', padx=10)
            ttk.Label(box, text=lbl_txt).pack()
            if raw:
                try:
                    with Image.open(io.BytesIO(raw)) as rim:
                        if rim.width * rim.height > em.MAX_COVER_PIXELS:
                            raise em.EpubError('Cover exceeds safe pixel limit')
                        rim.load()
                        im = rim.copy()
                    im.thumbnail((84, 118))
                    ph = make_tk_photo(d, im)
                    cov_photos.append(ph)
                    ttk.Label(box, image=ph).pack(pady=2)
                except Exception:
                    ttk.Label(box, text='(preview unavailable)').pack(pady=2)
            else:
                ttk.Label(box, text='(no original cover)').pack(pady=2)

    books_box = []

    def _on_row_select(_ev=None):
        sel = tv.selection()
        if sel and sel[0] in full_vals:
            bk_sel, o_full, c_full = full_vals[sel[0]]
            _set_detail_texts(o_full, c_full)
            _refresh_cover_compare(books_box, preferred_book=bk_sel)
        else:
            _set_detail_texts('', '')

    tv.bind('<<TreeviewSelect>>', _on_row_select)

    def populate(*_):
        tv.delete(*tv.get_children())
        row_map.clear()
        full_vals.clear()
        tpl = app.settings.get('filename_template', '{author} - {title}')
        auto_ren = app.settings.get('auto_rename_on_save', False)
        inc_unch = show_unchanged.get()
        if scope_var.get() == 'current' and app.cur is not None:
            books = [app.cur]
        else:
            books = [b for b in app.books.values() if b.dirty]
        books_box[:] = books
        changed_count = 0
        for b in books:
            bn = b.fields['title'] or b.path.name
            st = app._sugg_state(b)
            caps = getattr(b, 'capabilities', documents.EPUB_CAPS)
            for k in KEYS:
                if k not in caps.writable_fields and b.fields[k] == b.orig[k]:
                    continue
                status = _change_status(b.orig[k], b.fields[k])
                if status == 'Unchanged' and not inc_unch:
                    continue
                if status != 'Unchanged':
                    changed_count += 1
                src = st.get('auto_applied', {}).get(k, {}).get('source', 'Manual / Batch') if status != 'Unchanged' else ''
                iid = tv.insert('', 'end', values=(bn, batch.LABELS[k], status, _fmt_val(k, b.orig[k]), _fmt_val(k, b.fields[k]), src), tags=(status,))
                full_vals[iid] = (b, _full_val(k, b.orig[k]), _full_val(k, b.fields[k]))
                if status != 'Unchanged':
                    row_map[iid] = (b, k)
            if getattr(b, 'cover_new', None) is not None:
                changed_count += 1
                c_desc = f'New image ({len(b.cover_new) // 1024} KB)'
                iid = tv.insert('', 'end', values=(bn, 'Cover', 'Modified', 'Original', c_desc, 'Cover replacement'), tags=('Modified',))
                full_vals[iid] = (b, 'Original cover', c_desc)
                row_map[iid] = (b, 'cover')
            if getattr(b, 'strip', False):
                changed_count += 1
                iid = tv.insert('', 'end', values=(bn, 'Unknown metadata', 'Removed', 'Preserved', 'Removal staged', 'Cleanup'), tags=('Removed',))
                full_vals[iid] = (b, 'Preserved', 'Removal staged')
                row_map[iid] = (b, 'strip')
            if auto_ren and b.dirty:
                try:
                    new_n = renamer.render_filename(b.fields, tpl,
                                                    author_sep=app.settings.get('rename_author_sep', ' & '),
                                                    space_mode=app.settings.get('rename_space_mode', 'keep'),
                                                    ext=(documents.document_extension(b.path) or '.epub'))
                    if new_n and new_n != b.path.name:
                        iid = tv.insert('', 'end', values=(bn, 'Filename (on save)', 'Modified', b.path.name, new_n, 'Auto-rename'), tags=('Modified',))
                        full_vals[iid] = (b, b.path.name, new_n)
                except ValueError:
                    pass
        summary_lbl.config(text=f'{changed_count} staged change(s) across {len(books)} book(s)')
        children = tv.get_children()
        if children:
            tv.selection_set(children[0])
            _on_row_select()
        else:
            _set_detail_texts('', '')
            _refresh_cover_compare(books)

    scope_var.trace_add('write', populate)
    show_unchanged.trace_add('write', populate)

    def revert_field():
        sel = tv.selection()
        if not sel or sel[0] not in row_map:
            return
        b, k = row_map[sel[0]]
        before = app.history.snapshot([b])
        if k == 'cover':
            b.cover_new = None
        elif k == 'strip':
            b.strip = False
        else:
            b.fields[k] = copy.deepcopy(b.orig[k])
        app.history.push(f'Revert {k}', before, app.history.snapshot([b]))
        app.refresh_all()
        populate()

    def revert_book():
        sel = tv.selection()
        if not sel or sel[0] not in row_map:
            return
        b, _ = row_map[sel[0]]
        before = app.history.snapshot([b])
        b.reset()
        app.history.push('Revert book', before, app.history.snapshot([b]))
        app.refresh_all()
        populate()

    bt = ttk.Frame(d)
    bt.pack(side='bottom', fill='x', padx=8, pady=6, before=d.pack_slaves()[0])
    ttk.Button(bt, text='Revert Selected Field', command=revert_field).pack(side='left', padx=3)
    ttk.Button(bt, text='Revert Entire Book', command=revert_book).pack(side='left', padx=3)
    ttk.Button(bt, text='Close', command=d.destroy).pack(side='right')
    d.bind('<Escape>', lambda e: d.destroy())
    populate()


# ---- 4. Manual Search Override Dialog (Section 5)
def open_manual_search(app, book):
    d = _prep_dialog(app, 'Manual Metadata Search (does not modify file)', modal=True)
    t_v = tk.StringVar(value=book.fields['title'])
    a_v = tk.StringVar(value=book.fields['authors'][0] if book.fields['authors'] else '')
    i_v = tk.StringVar(value=(extract_isbns(book.fields, book.info) or [''])[0])
    ttk.Label(d, text='Adjust search terms for lookup only; EPUB fields remain unchanged.').grid(
        row=0, column=0, columnspan=2, padx=10, pady=(8, 4), sticky='w')
    for r, (lbl, var) in enumerate((('Title:', t_v), ('Author:', a_v), ('ISBN:', i_v)), 1):
        ttk.Label(d, text=lbl).grid(row=r, column=0, sticky='w', padx=10, pady=3)
        ttk.Entry(d, textvariable=var, width=42).grid(row=r, column=1, padx=10, pady=3)

    def go(_=None):
        title = t_v.get().strip()
        authors = [a_v.get().strip()] if a_v.get().strip() else []
        isbns = [i_v.get().strip()] if i_v.get().strip() else []
        d.destroy()
        app.fetch_metadata(book=book, custom_query=(title, authors, isbns), force_refresh=True)

    bt = ttk.Frame(d)
    bt.grid(row=4, column=0, columnspan=2, pady=8)
    ttk.Button(bt, text='Search', command=go).pack(side='left', padx=4)
    ttk.Button(bt, text='Cancel', command=d.destroy).pack(side='left')
    d.bind('<Return>', go)
    d.bind('<Escape>', lambda e: d.destroy())


# ---- 5. Extended Batch Metadata Lookup Dialog (Section 8)
def open_extended_batch_lookup(app):
    if not app.books:
        return
    if app.provider.needs_unlock():
        app.prompt_unlock(reason='Unlock stored credentials for authenticated providers (Cancel to continue without them).')
    d = _prep_dialog(app, 'Batch Metadata Lookup', 920, 580)
    scope = tk.StringVar(value='selected' if len(app.tree.selection()) > 1 else 'all')
    fill_only = tk.BooleanVar(value=True)
    merge_genres = tk.BooleanVar(value=True)
    req_ed_isbn = tk.BooleanVar(value=True)
    field_vars = {k: tk.BooleanVar(value=(k in ('tags', 'description', 'series', 'series_index', 'publisher', 'date', 'language', 'isbn')))
                  for k in ('tags', 'description', 'isbn', 'series', 'series_index', 'publisher', 'date', 'language', 'cover')}
    cancel_ev = threading.Event()
    staged_updates = {}  # Book -> {'fields': {...}, 'cover': bytes|None}

    top = ttk.LabelFrame(d, text='Scope & Options')
    top.pack(fill='x', padx=8, pady=4)
    r1 = ttk.Frame(top); r1.pack(fill='x', padx=6, pady=2)
    for v, l in (('current', 'Current book'), ('selected', 'Selected books'), ('all', 'All loaded books'), ('missing', 'Missing selected fields')):
        ttk.Radiobutton(r1, text=l, value=v, variable=scope).pack(side='left', padx=4)
    r2 = ttk.Frame(top); r2.pack(fill='x', padx=6, pady=2)
    ttk.Checkbutton(r2, text='Fill missing fields only', variable=fill_only).pack(side='left', padx=4)
    ttk.Checkbutton(r2, text='Merge genres', variable=merge_genres).pack(side='left', padx=4)
    ttk.Label(r2, text='Ambiguous matches are skipped').pack(side='left', padx=4)
    ttk.Checkbutton(r2, text='Require verified edition for ISBN', variable=req_ed_isbn).pack(side='left', padx=4)

    ff = ttk.LabelFrame(d, text='Fields to retrieve')
    ff.pack(fill='x', padx=8, pady=2)
    for k, var in field_vars.items():
        ttk.Checkbutton(ff, text=batch.LABELS.get(k, k.title()), variable=var).pack(side='left', padx=4, pady=2)

    pb = ttk.Progressbar(d, mode='determinate')
    pb.pack(fill='x', padx=8, pady=3)
    status_lbl = ttk.Label(d, text='Ready. Changes are staged in memory and never written until Save.')
    status_lbl.pack(anchor='w', padx=8)

    tv = ttk.Treeview(d, columns=('book', 'src', 'status', 'fields'), show='headings')
    for c, t, wd in (('book', 'Book', 210), ('src', 'Provider', 120), ('status', 'Status', 210), ('fields', 'Proposed Updates', 340)):
        tv.heading(c, text=t)
        tv.column(c, width=wd)
    tv.pack(fill='both', expand=True, padx=8, pady=4)

    bt = ttk.Frame(d); bt.pack(fill='x', padx=8, pady=6)
    start_btn = ttk.Button(bt, text='Start Lookup')
    stop_btn = ttk.Button(bt, text='Stop', state='disabled')
    apply_btn = ttk.Button(bt, text='Apply Staged Updates', state='disabled')
    for w in (start_btn, stop_btn, apply_btn):
        w.pack(side='left', padx=3)
    ttk.Button(bt, text='Close', command=lambda: (cancel_ev.set(), d.destroy())).pack(side='right')

    def start():
        sel_fields = {k for k, v in field_vars.items() if v.get()}
        if not sel_fields:
            messagebox.showinfo('Batch Lookup', 'Select at least one field.', parent=d)
            return
        sc = scope.get()
        books = app.scope_books('all' if sc == 'missing' else sc)
        if sc == 'missing':
            books = [b for b in books if any((not (b.cover_new or b.cover_path) if k == 'cover' else not b.fields.get(k)) for k in sel_fields)]
        if not books:
            messagebox.showinfo('Batch Lookup', 'No books match the selected scope.', parent=d)
            return
        cancel_ev.clear()
        staged_updates.clear()
        tv.delete(*tv.get_children())
        pb.configure(maximum=len(books), value=0)
        start_btn.config(state='disabled'); apply_btn.config(state='disabled'); stop_btn.config(state='normal')
        pol = copy.deepcopy(app.settings.get('metadata_policies') or {})
        if fill_only.get():
            for k in sel_fields:
                pol[k] = 'merge' if (k == 'tags' and merge_genres.get()) else 'fill'
        elif merge_genres.get() and 'tags' in sel_fields:
            pol['tags'] = 'merge'
        opts = dict(app.settings, auto_apply_metadata=True, require_manual_approval=False)

        require_edition = req_ed_isbn.get()
        inputs = {bk: (bk.snapshot, copy.deepcopy(bk.fields), copy.deepcopy(bk.info),
                       bk.cover_new, bk.cover_path, app.cache.epoch) for bk in books}

        def worker():
            counts = {'matched': 0, 'updated': 0, 'ambiguous': 0, 'skipped': 0, 'errors': 0}
            for i, bk in enumerate(books, 1):
                if cancel_ev.is_set() or app.closing.is_set():
                    break
                revision, original, info, cover, cover_path, epoch = inputs[bk]
                caps = getattr(bk, 'capabilities', documents.EPUB_CAPS)
                if getattr(caps, 'is_read_only', False):
                    counts['skipped'] += 1
                    continue
                fields = sel_fields & caps.writable_fields
                if caps.supports_cover_replace and 'cover' in sel_fields:
                    fields = fields | {'cover'}
                if not fields:
                    counts['skipped'] += 1
                    continue
                try:
                    res = app.provider.lookup(
                        original['title'], list(original['authors']), extract_isbns(original, info),
                        cancel_event=app._combined_cancel(cancel_ev), catalog=app.catalog,
                        strategy=opts.get('lookup_strategy', 'preferred_fallback'),
                        wanted_fields=fields,
                    )
                except LookupCancelled:
                    break
                except ProviderError as e:
                    counts['errors'] += 1
                    app._post(lambda b=bk, err=str(e), n=i: _row((b.fields['title'] or b.path.name, 'Error', err, ''), n))
                    continue

                if res.status == 'ok' and res.record:
                    counts['matched'] += 1
                    plan = plan_metadata_updates(original, res.record, app.catalog, policies=pol,
                                                 options=opts, selected_fields=fields)
                    upd = {k: v for k, v in plan['auto'].items() if k in fields and k in caps.writable_fields}
                    if not require_edition and 'isbn' in fields and 'isbn' in plan['suggest']:
                        upd['isbn'] = plan['suggest']['isbn']['value']
                    cov_bytes = None
                    if 'cover' in fields and not (cover or cover_path) and res.record.cover_url:
                        try:
                            cov_bytes = download_cover(res.record.cover_url, cache=app.cache)[0]
                        except CoverError:
                            cov_bytes = None
                    if upd or cov_bytes:
                        staged_updates[bk] = {'fields': upd, 'cover': cov_bytes, 'source': res.source, 'base': inputs[bk]}
                        counts['updated'] += 1
                        desc = ', '.join(list(upd.keys()) + (['cover'] if cov_bytes else []))
                        st_txt = f'Updated {len(upd) + (1 if cov_bytes else 0)} field(s)'
                    else:
                        desc = ''
                        st_txt = f'Matched ({res.subject_class or "no new fields"})'
                    app._post(lambda b=bk, s=res.source, st=st_txt, ds=desc, n=i:
                              _row((b.fields['title'] or b.path.name, s, st, ds), n))
                elif res.status == 'ambiguous':
                    counts['ambiguous'] += 1
                    app._post(lambda b=bk, s=res.source, n=i:
                              _row((b.fields['title'] or b.path.name, s, 'Ambiguous (skipped)', ''), n))
                else:
                    counts['skipped'] += 1
                    app._post(lambda b=bk, s=res.source, n=i:
                              _row((b.fields['title'] or b.path.name, s, 'Not found', ''), n))
            app._post(lambda c=counts: _done(c, len(books)))

        def _row(vals, n):
            if d.winfo_exists():
                tv.insert('', 'end', values=vals)
                pb.configure(value=n)
                status_lbl.config(text=f'Checked {n} / {len(books)}…')
            if not app._op_busy:
                app.update_progress(n, len(books), 'Fetching metadata…')

        def _done(c, tot):
            if not app._op_busy:
                app.finish_progress(f'Fetched metadata: {c["matched"]}/{tot} matched · {c["updated"]} with updates')
            if not d.winfo_exists():
                return
            start_btn.config(state='normal'); stop_btn.config(state='disabled')
            apply_btn.config(state='normal' if staged_updates else 'disabled')
            status_lbl.config(text=(
                f'Summary: {c["matched"]}/{tot} matched · {c["updated"]} with updates · '
                f'{c["ambiguous"]} ambiguous · {c["skipped"]} not found · {c["errors"]} error(s).'
            ))

        if not app._op_busy:
            app.start_progress('Fetching metadata…', total=len(books), cancellable=False, lock_ops=False)
        threading.Thread(target=worker, daemon=True).start()

    def apply_staged():
        if not staged_updates:
            return
        targets = list(staged_updates.keys())
        for bk in targets:
            now = (bk.snapshot, bk.fields, bk.info, bk.cover_new, bk.cover_path, app.cache.epoch)
            if bk not in app.books.values() or now != staged_updates[bk]['base']:
                messagebox.showwarning('Batch Lookup', 'Books or provider state changed. Run lookup again.', parent=d)
                return
        before = app.history.snapshot(targets)
        for bk, data in staged_updates.items():
            st = app._sugg_state(bk)
            for k, v in data['fields'].items():
                prev = copy.deepcopy(bk.fields[k])
                bk.fields[k] = copy.deepcopy(v)
                st.setdefault('auto_applied', {})[k] = {'prev': prev, 'applied': copy.deepcopy(v), 'source': data['source']}
            caps = getattr(bk, 'capabilities', documents.EPUB_CAPS)
            if data['cover'] and getattr(caps, 'supports_cover_replace', caps.supports_cover):
                try:
                    bk.set_cover(data['cover'])
                except Exception:
                    pass
        app.history.push('Batch metadata lookup', before, app.history.snapshot(targets))
        app.refresh_all()
        messagebox.showinfo('Batch Lookup', f'Staged updates for {len(targets)} book(s). Save to write files.', parent=d)
        d.destroy()

    start_btn.config(command=start)
    stop_btn.config(command=lambda: (cancel_ev.set(), stop_btn.config(state='disabled')))
    apply_btn.config(command=apply_staged)
    d.bind('<Escape>', lambda e: (cancel_ev.set(), d.destroy()))
    d.protocol('WM_DELETE_WINDOW', lambda: (cancel_ev.set(), d.destroy()))


# ---- 6. Metadata Audit & Duplicate Detection Dialogs (Sections 12 & 13)
def open_audit_dialog(app):
    if not app.books:
        return
    d = _prep_dialog(app, 'Metadata Audit', 660, 460)
    chk_struct = tk.BooleanVar(value=False)
    top = ttk.Frame(d); top.pack(fill='x', padx=8, pady=6)
    ttk.Checkbutton(top, text='Also run structural EPUB checks (slower for large folders)', variable=chk_struct).pack(side='left')
    run_btn = ttk.Button(top, text='Run Audit')
    run_btn.pack(side='right')

    tv = ttk.Treeview(d, columns=('issue', 'type', 'count'), show='headings')
    for c, t, w in (('issue', 'Issue', 360), ('type', 'Severity', 130), ('count', 'Books', 80)):
        tv.heading(c, text=t); tv.column(c, width=w)
    tv.pack(fill='both', expand=True, padx=8, pady=4)
    issue_map = {}

    def run():
        tv.delete(*tv.get_children())
        issue_map.clear()
        res = batch.audit_books(list(app.books.values()), criteria=app.settings.get('audit_criteria'),
                                check_structure=chk_struct.get())
        for key, info in res.items():
            cnt = len(info['books'])
            sev = 'Validity / Error' if info['category'] == 'validity' else 'Optional missing'
            iid = tv.insert('', 'end', values=(info['label'], sev, cnt))
            issue_map[iid] = info

    def filter_main(_=None):
        sel = tv.selection()
        if not sel or sel[0] not in issue_map:
            return
        info = issue_map[sel[0]]
        app.set_custom_book_filter(f'Audit: {info["label"]}', set(info['books']))

    tv.bind('<Double-Button-1>', filter_main)
    bt = ttk.Frame(d); bt.pack(fill='x', padx=8, pady=6)
    ttk.Button(bt, text='Filter Book List by Selected Issue', command=filter_main).pack(side='left')
    ttk.Button(bt, text='Clear Custom Filter', command=lambda: app.set_custom_book_filter(None, None)).pack(side='left', padx=6)
    ttk.Button(bt, text='Close', command=d.destroy).pack(side='right')
    run_btn.config(command=run)
    d.bind('<Escape>', lambda e: d.destroy())
    run()


def open_duplicates_dialog(app):
    if not app.books:
        return
    groups = batch.detect_duplicates(list(app.books.values()))
    d = _prep_dialog(app, 'Possible Duplicate Books', 760, 440)
    ttk.Label(d, text='Review duplicate files and alternative editions. Files are never automatically deleted or merged.').pack(anchor='w', padx=8, pady=6)
    tv = ttk.Treeview(d, columns=('kind', 'label', 'files'), show='headings')
    for c, t, w in (('kind', 'Match Type', 130), ('label', 'Group', 260), ('files', 'Files', 330)):
        tv.heading(c, text=t); tv.column(c, width=w)
    tv.pack(fill='both', expand=True, padx=8, pady=4)
    gmap = {}
    kind_labels = {'exact_file': 'Exact duplicate', 'same_isbn': 'Same ISBN',
                   'same_work': 'Same work/edition', 'same_primary_id': 'Same primary ID'}
    for g in groups:
        iid = tv.insert('', 'end', values=(kind_labels.get(g['kind'], g['kind']), g['label'],
                                           ', '.join(b.path.name for b in g['books'])))
        gmap[iid] = g
    if not groups:
        tv.insert('', 'end', values=('—', 'No duplicates detected among loaded books.', ''))

    def filter_grp(_=None):
        sel = tv.selection()
        if sel and sel[0] in gmap:
            g = gmap[sel[0]]
            app.set_custom_book_filter(f'Duplicate: {g["label"]}', set(g['books']))

    tv.bind('<Double-Button-1>', filter_grp)
    bt = ttk.Frame(d); bt.pack(fill='x', padx=8, pady=6)
    ttk.Button(bt, text='Filter Book List to Group', command=filter_grp).pack(side='left')
    ttk.Button(bt, text='Close', command=d.destroy).pack(side='right')
    d.bind('<Escape>', lambda e: d.destroy())


# ---- 7. Smart Batch Workflows Dialog (Section 14)
def open_smart_batch_dialog(app):
    if not app.books:
        return
    d = _prep_dialog(app, 'Smart Batch Workflows', 860, 560)
    steps = []
    workflows = app.settings.setdefault('workflows', {})
    scope = tk.StringVar(value='selected' if len(app.tree.selection()) > 1 else 'all')
    cancel_ev = threading.Event()

    top = ttk.Frame(d); top.pack(fill='x', padx=8, pady=6)
    ttk.Label(top, text='Workflow preset:').pack(side='left')
    wf_cb = ttk.Combobox(top, values=sorted(workflows.keys()), width=22)
    wf_cb.pack(side='left', padx=4)

    def draw_steps():
        tv.delete(*tv.get_children())
        for i, s in enumerate(steps):
            tv.insert('', 'end', str(i), values=('✓' if s['enabled'] else '✗', batch.WORKFLOW_OPS[s['op']], json.dumps(s['params'])))

    def wf_action(act):
        name = wf_cb.get().strip()
        try:
            if act == 'load' and name in workflows:
                steps[:] = batch.validate_workflow_steps(workflows[name])
            elif act == 'save':
                n = simpledialog.askstring('Save workflow', 'Workflow name:', initialvalue=name, parent=d)
                if n:
                    workflows[n] = batch.validate_workflow_steps(steps)
                    wf_cb.config(values=sorted(workflows.keys())); wf_cb.set(n)
            elif act == 'dup' and name in workflows:
                n = simpledialog.askstring('Duplicate workflow', 'New name:', initialvalue=name + ' (copy)', parent=d)
                if n:
                    workflows[n] = copy.deepcopy(workflows[name])
                    wf_cb.config(values=sorted(workflows.keys())); wf_cb.set(n)
            elif act == 'rename' and name in workflows:
                n = simpledialog.askstring('Rename workflow', 'New name:', initialvalue=name, parent=d)
                if n and n != name:
                    workflows[n] = workflows.pop(name)
                    wf_cb.config(values=sorted(workflows.keys())); wf_cb.set(n)
            elif act == 'delete' and name in workflows:
                del workflows[name]
                wf_cb.config(values=sorted(workflows.keys())); wf_cb.set('')
            elif act == 'import':
                p = filedialog.askopenfilename(filetypes=[('JSON', '*.json')])
                if p:
                    steps[:] = batch.validate_workflow_steps(json.loads(Path(p).read_text('utf-8')))
            elif act == 'export':
                p = filedialog.asksaveasfilename(defaultextension='.json', filetypes=[('JSON', '*.json')])
                if p:
                    Path(p).write_text(json.dumps(batch.validate_workflow_steps(steps), indent=2), 'utf-8')
        except (ValueError, OSError) as e:
            messagebox.showerror('Workflow error', str(e), parent=d)
        draw_steps()

    for lbl, act in (('Load', 'load'), ('Save', 'save'), ('Duplicate', 'dup'), ('Rename', 'rename'),
                     ('Delete', 'delete'), ('Import…', 'import'), ('Export…', 'export')):
        ttk.Button(top, text=lbl, command=lambda a=act: wf_action(a)).pack(side='left', padx=2)

    add_f = ttk.Frame(d); add_f.pack(fill='x', padx=8, pady=4)
    op_labels = {v: k for k, v in batch.WORKFLOW_OPS.items()}
    op_cb = ttk.Combobox(add_f, values=list(op_labels.keys()), state='readonly', width=38)
    op_cb.current(1)
    op_cb.pack(side='left', padx=4)
    p1_v, p2_v = tk.StringVar(), tk.StringVar()
    ttk.Label(add_f, text='Param 1:').pack(side='left')
    ttk.Entry(add_f, textvariable=p1_v, width=14).pack(side='left', padx=2)
    ttk.Label(add_f, text='Param 2:').pack(side='left')
    ttk.Entry(add_f, textvariable=p2_v, width=14).pack(side='left', padx=2)

    def add_step():
        op = op_labels[op_cb.get()]
        params = {}
        if op == 'gen_author_sort' and p1_v.get().strip() in batch.FORMATS:
            params['format'] = p1_v.get().strip()
        elif op in ('find_replace', 'regex_replace'):
            params = {'field': 'title', 'find': p1_v.get(), 'replace': p2_v.get()}
        elif op == 'copy_field':
            params = {'source': p1_v.get().strip() or 'title', 'target': p2_v.get().strip() or 'title_sort'}
        elif op == 'preview_filename' and p1_v.get().strip():
            params = {'template': p1_v.get().strip()}
        steps.append({'op': op, 'enabled': True, 'params': params})
        draw_steps()

    ttk.Button(add_f, text='Add Step', command=add_step).pack(side='left', padx=4)

    tv = ttk.Treeview(d, columns=('en', 'op', 'params'), show='headings', height=10)
    for c, t, w in (('en', 'On', 40), ('op', 'Operation', 340), ('params', 'Parameters', 420)):
        tv.heading(c, text=t); tv.column(c, width=w)
    tv.pack(fill='both', expand=True, padx=8, pady=4)

    def step_cmd(act):
        sel = tv.selection()
        if not sel:
            return
        i = int(sel[0])
        if act == 'toggle':
            steps[i]['enabled'] = not steps[i]['enabled']
        elif act == 'up' and i > 0:
            steps[i - 1], steps[i] = steps[i], steps[i - 1]
        elif act == 'down' and i < len(steps) - 1:
            steps[i + 1], steps[i] = steps[i], steps[i + 1]
        elif act == 'del':
            del steps[i]
        draw_steps()

    ctl = ttk.Frame(d); ctl.pack(fill='x', padx=8, pady=2)
    for lbl, act in (('Toggle On/Off', 'toggle'), ('Move Up', 'up'), ('Move Down', 'down'), ('Remove', 'del')):
        ttk.Button(ctl, text=lbl, command=lambda a=act: step_cmd(a)).pack(side='left', padx=2)
    ttk.Radiobutton(ctl, text='Selected books', value='selected', variable=scope).pack(side='right', padx=4)
    ttk.Radiobutton(ctl, text='All loaded books', value='all', variable=scope).pack(side='right', padx=4)

    log = tk.Text(d, height=7, wrap='word', state='disabled', font='TkDefaultFont')
    log.pack(fill='x', padx=8, pady=4)

    def run_wf():
        books = app.scope_books(scope.get())
        if not steps or not books:
            messagebox.showinfo('Smart Batch', 'Add at least one step and select books.', parent=d)
            return
        cancel_ev.clear()
        before = app.history.snapshot(books)
        revisions = [b.snapshot for b in books]
        epoch = app.cache.epoch
        drafts = [mutations.freeze(b) for b in books]
        selected_steps = copy.deepcopy(steps)
        settings = copy.deepcopy(app.settings)
        run_btn.config(state='disabled'); stop_btn.config(state='normal')

        def worker():
            try:
                res = batch.run_workflow(drafts, selected_steps, catalog=app.catalog, provider=app.provider,
                                         settings=settings, cancel_event=app._combined_cancel(cancel_ev))
            except Exception as exc:
                _LOG.warning('Smart Batch preview failed (%s)', type(exc).__name__)
                res = None

            def done():
                if not d.winfo_exists():
                    return
                run_btn.config(state='normal'); stop_btn.config(state='disabled')
                if res is None or cancel_ev.is_set() or app.closing.is_set():
                    if res is None:
                        messagebox.showwarning('Smart Batch', 'Workflow failed. No changes applied.', parent=d)
                    return
                if (epoch != app.cache.epoch or any(b not in app.books.values() for b in books)
                        or revisions != [b.snapshot for b in books] or before != app.history.snapshot(books)):
                    messagebox.showwarning('Smart Batch', 'Books or provider state changed. Run again.', parent=d)
                    return
                for book, draft in zip(books, drafts):
                    book.fields, book.cover_new, book.strip = draft.fields, draft.cover_new, draft.strip
                app.history.push('Smart Batch workflow', before, app.history.snapshot(books))
                app.refresh_all()
                lines = [f'{b.fields["title"] or b.path.name}: {"; ".join(ns) if ns else "no changes"}'
                         for b, ns in res['changes']]
                log.config(state='normal'); log.delete('1.0', 'end'); log.insert('1.0', '\n'.join(lines)); log.config(state='disabled')
            app._post(done)
        threading.Thread(target=worker, daemon=True).start()

    bt = ttk.Frame(d); bt.pack(fill='x', padx=8, pady=6)
    run_btn = ttk.Button(bt, text='Run Workflow (Stage in Memory)', command=run_wf)
    stop_btn = ttk.Button(bt, text='Cancel', state='disabled', command=lambda: cancel_ev.set())
    run_btn.pack(side='left', padx=3); stop_btn.pack(side='left', padx=3)
    ttk.Button(bt, text='Close', command=lambda: (cancel_ev.set(), d.destroy())).pack(side='right')
    d.bind('<Escape>', lambda e: (cancel_ev.set(), d.destroy()))


# ---- 8. Cleanup Profiles & Copy/Paste Dialogs (Sections 15 & 16)
def open_cleanup_profiles(app):
    d = _prep_dialog(app, 'Metadata Cleanup Profiles', 520, 360, modal=True)
    custom = app.settings.setdefault('cleanup_profiles', {})

    def all_profiles():
        out = dict(batch.BUILTIN_CLEANUP_PROFILES)
        out.update(custom)
        return out

    lb = tk.Listbox(d, height=10)
    lb.pack(fill='both', expand=True, padx=10, pady=6)

    def refresh():
        lb.delete(0, 'end')
        for n in all_profiles():
            tag = ' (built-in)' if n in batch.BUILTIN_CLEANUP_PROFILES else ''
            lb.insert('end', n + tag)

    def picked_name():
        sel = lb.curselection()
        return lb.get(sel[0]).replace(' (built-in)', '') if sel else None

    def load_profile():
        n = picked_name()
        if not n:
            return
        prof = all_profiles()[n]
        for k, var in app.keep.items():
            var.set(bool(prof.get(k, True)))
        messagebox.showinfo('Profile loaded', f'Loaded Keep checkboxes from "{n}". Use Clear unchecked fields to apply.', parent=d)

    def save_current():
        n = simpledialog.askstring('Save cleanup profile', 'Profile name:', parent=d)
        if n and n not in batch.BUILTIN_CLEANUP_PROFILES:
            custom[n] = app.keep_map()
            refresh()

    def del_profile():
        n = picked_name()
        if n and n in custom:
            del custom[n]
            refresh()

    bt = ttk.Frame(d); bt.pack(fill='x', padx=10, pady=6)
    ttk.Button(bt, text='Load into Checkboxes', command=load_profile).pack(side='left', padx=2)
    ttk.Button(bt, text='Save Current as Profile…', command=save_current).pack(side='left', padx=2)
    ttk.Button(bt, text='Delete', command=del_profile).pack(side='left', padx=2)
    ttk.Button(bt, text='Close', command=d.destroy).pack(side='right')
    d.bind('<Escape>', lambda e: d.destroy())
    refresh()


def open_copy_metadata(app):
    if not app.cur:
        return
    d = _prep_dialog(app, 'Copy Metadata', modal=True)
    ttk.Label(d, text='Select fields to copy (primary identifier and UUID are never copied):').pack(anchor='w', padx=10, pady=6)
    vars_m = {k: tk.BooleanVar(value=(k in ('authors', 'author_sort', 'tags', 'series', 'publisher', 'language')))
              for k in batch.COPYABLE_FIELDS}
    grid = ttk.Frame(d); grid.pack(padx=10, pady=4)
    for i, (k, v) in enumerate(vars_m.items()):
        lbl = (batch.LABELS.get(k, 'Cover') + (' ⚠ edition ID' if k in batch.EDITION_COPY_WARN else ''))
        ttk.Checkbutton(grid, text=lbl, variable=v).grid(row=i // 2, column=i % 2, sticky='w', padx=8, pady=2)

    def do_copy():
        chosen = [k for k, v in vars_m.items() if v.get()]
        if not chosen:
            return
        if set(chosen) & batch.EDITION_COPY_WARN:
            if not messagebox.askyesno('Edition-specific identifier',
                                       'ISBN/ASIN are edition-specific identifiers. Copy them anyway?', parent=d):
                return
        app.clipboard_meta = batch.copy_metadata(app.cur, chosen)
        d.destroy()

    bt = ttk.Frame(d); bt.pack(pady=8)
    ttk.Button(bt, text='Copy', command=do_copy).pack(side='left', padx=4)
    ttk.Button(bt, text='Cancel', command=d.destroy).pack(side='left')
    d.bind('<Escape>', lambda e: d.destroy())


def open_paste_metadata(app):
    if not getattr(app, 'clipboard_meta', None):
        messagebox.showinfo('Paste Metadata', 'Nothing copied yet. Use Copy Metadata first.')
        return
    d = _prep_dialog(app, 'Paste Metadata', modal=True)
    scope = tk.StringVar(value='selected' if len(app.tree.selection()) > 1 else 'current')
    merge = tk.BooleanVar(value=True)
    fields = list((app.clipboard_meta.get('fields') or {}).keys()) + (['cover'] if app.clipboard_meta.get('cover') else [])
    ttk.Label(d, text='Copied fields: ' + ', '.join(batch.LABELS.get(f, f.title()) for f in fields), wraplength=420).pack(anchor='w', padx=10, pady=6)
    for v, l in (('current', 'Current book'), ('selected', 'Selected books'), ('all', 'All loaded books')):
        ttk.Radiobutton(d, text=l, value=v, variable=scope).pack(anchor='w', padx=18)
    ttk.Checkbutton(d, text='Merge multi-value fields (e.g. Genre / Tags) instead of replacing', variable=merge).pack(anchor='w', padx=10, pady=6)

    def do_paste():
        books = app.scope_books(scope.get())
        if not books:
            return
        before = app.history.snapshot(books)
        n = batch.paste_metadata(books, app.clipboard_meta, merge_lists=merge.get())
        app.history.push('Paste metadata', before, app.history.snapshot(books))
        app.refresh_all()
        messagebox.showinfo('Paste Metadata', f'Staged changes on {n} book(s).', parent=d)
        d.destroy()

    bt = ttk.Frame(d); bt.pack(pady=8)
    ttk.Button(bt, text='Paste (Stage in Memory)', command=do_paste).pack(side='left', padx=4)
    ttk.Button(bt, text='Cancel', command=d.destroy).pack(side='left')
    d.bind('<Escape>', lambda e: d.destroy())


# ---- 9. Settings Export / Import & Validate EPUB (Sections 21 & 23)
def open_export_import_settings(app):
    d = _prep_dialog(app, 'Export / Import Settings (Non-Secret)', 520, 260, modal=True)
    ttk.Label(
        d, wraplength=490,
        text='Exports and imports non-secret settings (genres, aliases, hierarchy, policies, templates, '
             'cleanup profiles, workflows, theme, provider order). API keys, tokens, PINs, passwords, '
             'and encrypted credential files are NEVER exported.',
    ).pack(anchor='w', padx=12, pady=10)
    mode = tk.StringVar(value='merge')
    ttk.Radiobutton(d, text='Merge imported settings with existing (recommended)', value='merge', variable=mode).pack(anchor='w', padx=18)
    ttk.Radiobutton(d, text='Replace existing non-secret settings', value='replace', variable=mode).pack(anchor='w', padx=18)

    def do_export():
        p = filedialog.asksaveasfilename(defaultextension='.json', initialfile=f'{app_info.APP_ID}-settings.json',
                                         filetypes=[('JSON', '*.json')])
        if not p:
            return
        try:
            bundle = batch.export_settings_bundle(app.settings, app.catalog)
            Path(p).write_text(json.dumps(bundle, indent=2, ensure_ascii=False), 'utf-8')
            messagebox.showinfo('Export Settings', f'Exported non-secret settings to:\n{p}', parent=d)
        except OSError as e:
            messagebox.showerror('Export error', str(e), parent=d)

    def do_import():
        p = filedialog.askopenfilename(filetypes=[('JSON', '*.json')])
        if not p:
            return
        try:
            raw = json.loads(Path(p).read_text('utf-8'))
            clean = batch.validate_import_bundle(raw)
        except (OSError, ValueError) as e:
            messagebox.showerror('Invalid import file', str(e), parent=d)
            return
        n_s = len(clean['settings'])
        n_g = len((clean['genres'] or {}).get('genres', []))
        if not messagebox.askyesno('Confirm Import',
                                   f'Import {n_s} settings section(s) and {n_g} genre(s) ({mode.get()} mode)?', parent=d):
            return
        try:
            batch.apply_import_bundle(raw, app.settings, app.catalog, mode=mode.get())
            app.provider.configure(app.settings)
            app.apply_theme()
            app.refresh_all()
            messagebox.showinfo('Import Settings', 'Settings imported successfully.', parent=d)
            d.destroy()
        except Exception as e:
            messagebox.showerror('Import failed', f'Existing configuration preserved.\n{e}', parent=d)

    bt = ttk.Frame(d); bt.pack(pady=14)
    ttk.Button(bt, text='Export Settings…', command=do_export).pack(side='left', padx=6)
    ttk.Button(bt, text='Import Settings…', command=do_import).pack(side='left', padx=6)
    ttk.Button(bt, text='Close', command=d.destroy).pack(side='left', padx=6)
    d.bind('<Escape>', lambda e: d.destroy())


def open_validate_epub(app):
    """Open unified Validate Documents dialog scoped to the current document (native engine)."""
    return open_validate_documents(app, initial_scope='current', initial_engine='native')


# ---- 9a. Optional Local EPUBCheck Validation Dialog (Read-Only)
_JAVA_PROBE_CACHE = {}


def _run_java_probe(cmd, timeout=2.0):
    kwargs = {'capture_output': True, 'text': True, 'timeout': timeout}
    if sys.platform == 'win32':
        kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    return subprocess.run(cmd, **kwargs)


def _resolve_java_launcher(configured=''):
    cfg = (configured or '').strip()
    if cfg:
        p = Path(cfg).expanduser()
        if p.is_file():
            return str(p)
        return shutil.which(cfg) or ''
    return shutil.which('java') or ''


def _is_macos_java_stub(path_str: str) -> bool:
    """Return True if path_str (or its symlink target) is the macOS Apple Java launcher shim."""
    def _matches_stub(p: str) -> bool:
        return (
            p in ('/usr/bin/java', '/private/usr/bin/java')
            or (p.startswith('/System/Library/Frameworks/JavaVM.framework/') and p.endswith('/java'))
        )

    raw = str(path_str or '').strip().replace('\\', '/').rstrip('/')
    if not raw:
        return False
    if _matches_stub(raw):
        return True
    try:
        resolved = os.path.realpath(path_str).replace('\\', '/').rstrip('/')
        if resolved and _matches_stub(resolved):
            return True
    except OSError:
        pass
    return False


def probe_java_runtime(configured='', *, run_cmd=None, platform_name=None):
    """Distinguish a Java launcher on PATH (notably macOS /usr/bin/java stub) from a verified JVM runtime.

    Never executes macOS's /usr/bin/java stub directly (even when explicitly configured or aliased)
    so diagnostics do not trigger the OS "Unable to locate a Java Runtime" dialog.
    """
    cfg = (configured or '').strip()
    plat = sys.platform if platform_name is None else platform_name
    runner = run_cmd or _run_java_probe
    launcher = _resolve_java_launcher(cfg)

    if not launcher:
        return {'launcher': '', 'runtime': '', 'available': False, 'status': 'no'}

    def _has_version_text(proc):
        out = proc.stdout or ''
        err = proc.stderr or ''
        if isinstance(out, bytes):
            out = out.decode('utf-8', errors='ignore')
        if isinstance(err, bytes):
            err = err.decode('utf-8', errors='ignore')
        combined = (out + '\n' + err).strip().lower()
        return 'version' in combined

    # macOS stub guard: /usr/bin/java (and aliases to it) exist even when no JDK/JRE is installed.
    # Always guard resolved launcher identity regardless of whether `configured` was set.
    is_mac_stub = (plat == 'darwin' and _is_macos_java_stub(launcher))
    if is_mac_stub:
        try:
            proc = runner(['/usr/libexec/java_home'], timeout=2.0)
            home = proc.stdout or ''
            if isinstance(home, bytes):
                home = home.decode('utf-8', errors='ignore')
            home = home.strip()
            if proc.returncode == 0 and home:
                real_java = Path(home) / 'bin' / 'java'
                if _is_macos_java_stub(str(real_java)):
                    return {'launcher': launcher, 'runtime': '', 'available': False,
                            'status': 'no (macOS Java launcher stub only)'}
                if real_java.is_file():
                    vp = runner([str(real_java), '-version'], timeout=2.0)
                    if vp.returncode == 0 and _has_version_text(vp):
                        return {'launcher': launcher, 'runtime': str(real_java), 'available': True, 'status': 'yes'}
            return {'launcher': launcher, 'runtime': '', 'available': False,
                    'status': 'no (macOS Java launcher stub only)'}
        except (OSError, subprocess.SubprocessError):
            return {'launcher': launcher, 'runtime': '', 'available': False,
                    'status': 'no (macOS Java launcher stub only)'}

    try:
        proc = runner([launcher, '-version'], timeout=2.0)
        if proc.returncode == 0 and _has_version_text(proc):
            return {'launcher': launcher, 'runtime': launcher, 'available': True, 'status': 'yes'}
        return {'launcher': launcher, 'runtime': '', 'available': False,
                'status': 'no (launcher found, runtime unverified)'}
    except (OSError, subprocess.SubprocessError):
        return {'launcher': launcher, 'runtime': '', 'available': False,
                'status': 'no (launcher found, runtime unusable)'}


def detect_java_executable(configured=''):
    """Return a validated working Java runtime executable path if available, else ''."""
    return probe_java_runtime(configured)['runtime']


def detect_epubcheck_jar(configured=''):
    """Return an existing local epubcheck.jar path if configured or found in local .tools/epubcheck, else ''."""
    cfg = (configured or '').strip()
    if cfg:
        p = Path(cfg).expanduser()
        if p.is_file():
            return str(p.resolve())
        return ''
    for base in (app_base_dir(), Path(__file__).resolve().parent):
        tdir = base / '.tools' / 'epubcheck'
        if tdir.is_dir():
            found = sorted(tdir.rglob('epubcheck.jar'))
            if found:
                return str(found[-1].resolve())
    return ''


def _read_diagnostic(path, limit, *, truncate=False):
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit and not truncate:
        raise ValueError('EPUBCheck report exceeds the size limit')
    return raw[:limit].decode('utf-8', errors='replace')


def run_epubcheck_cli(epub_path, jar_path='', java_path='', timeout=120, cancel_event=None, proc_holder=None):
    """Run local W3C EPUBCheck read-only via explicit subprocess argument list (never shell=True).

    Returns a dict with keys: ok, error, returncode, epub_version, counts, diagnostics, tool_version, file.
    """
    ep = Path(epub_path)
    if not ep.is_file():
        return {'ok': False, 'error': f'EPUB file not found: {ep}', 'counts': {}, 'diagnostics': []}
    if (java_path or '').strip():
        resolved_cfg = _resolve_java_launcher(java_path)
        if sys.platform == 'darwin' and _is_macos_java_stub(resolved_cfg):
            java_exe = detect_java_executable(java_path)
        else:
            java_exe = resolved_cfg
    else:
        java_exe = detect_java_executable('')
    if not java_exe:
        return {
            'ok': False,
            'error': 'Java runtime not found. Install Java (JRE/JDK 11+) or set the Java executable path manually. '
                     'EPUBCheck is optional and is not required for metadata editing.',
            'counts': {}, 'diagnostics': [],
        }
    jar = detect_epubcheck_jar(jar_path)
    if not jar:
        return {
            'ok': False,
            'error': 'EPUBCheck JAR not configured or not found. Download epubcheck.jar from '
                     'https://github.com/w3c/epubcheck/releases and select it here. '
                     'EPUB MetaManager never downloads EPUBCheck automatically.',
            'counts': {}, 'diagnostics': [],
        }
    with tempfile.TemporaryDirectory(prefix='epubcheck_gui_', ignore_cleanup_errors=True) as tmpdir:
        json_out = Path(tmpdir) / 'report.json'
        stdout_p = Path(tmpdir) / 'stdout.txt'
        stderr_p = Path(tmpdir) / 'stderr.txt'
        cmd = [java_exe, '-jar', jar, '--json', str(json_out), str(ep)]
        proc = None
        try:
            with open(stdout_p, 'wb') as f_out, open(stderr_p, 'wb') as f_err:
                proc = subprocess.Popen(
                    cmd, stdout=f_out, stderr=f_err,
                    creationflags=(subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' and hasattr(subprocess, 'CREATE_NO_WINDOW') else 0),
                )
                if proc_holder is not None:
                    proc_holder['proc'] = proc
                deadline = datetime.datetime.now().timestamp() + max(1, float(timeout))
                while proc.poll() is None:
                    if cancel_event is not None and cancel_event.is_set():
                        try:
                            proc.terminate()
                            proc.wait(timeout=3)
                        except Exception:
                            try:
                                proc.kill()
                                proc.wait(timeout=2)
                            except Exception:
                                pass
                        return {'ok': False, 'passed': False, 'cancelled': True, 'error': 'EPUBCheck validation cancelled.', 'counts': {}, 'diagnostics': []}
                    if datetime.datetime.now().timestamp() > deadline:
                        try:
                            proc.kill()
                            proc.wait(timeout=2)
                        except Exception:
                            pass
                        return {'ok': False, 'passed': False, 'timed_out': True, 'error': f'EPUBCheck timed out after {timeout} seconds.', 'counts': {}, 'diagnostics': []}
                    threading.Event().wait(0.05)
        except OSError as e:
            return {'ok': False, 'passed': False, 'error': f'Could not launch Java / EPUBCheck: {e}', 'counts': {}, 'diagnostics': []}
        finally:
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                except Exception:
                    pass
            if proc_holder is not None:
                proc_holder['proc'] = None

        stdout = _read_diagnostic(stdout_p, 4096, truncate=True) if stdout_p.is_file() else ''
        stderr = _read_diagnostic(stderr_p, 4096, truncate=True) if stderr_p.is_file() else ''

        if not json_out.is_file():
            detail = (stderr or stdout or '').strip()[:500]
            return {
                'ok': False, 'passed': False,
                'error': f'EPUBCheck exited (code {proc.returncode}) without producing a JSON report.' + (f'\n{detail}' if detail else ''),
                'returncode': proc.returncode, 'counts': {}, 'diagnostics': [],
            }
        try:
            data = json.loads(_read_diagnostic(json_out, 16 * 1024 * 1024))
        except Exception as e:
            return {'ok': False, 'passed': False, 'error': f'Could not parse EPUBCheck JSON output: {e}', 'counts': {}, 'diagnostics': []}
        if not isinstance(data, dict) or not isinstance(data.get('checker'), dict) or not isinstance(data.get('messages'), list):
            return {'ok': False, 'passed': False, 'error': 'EPUBCheck JSON report is missing required "checker" or "messages" structure.', 'counts': {}, 'diagnostics': []}
        pub = data.get('publication')
        if pub is not None and not isinstance(pub, dict):
            return {'ok': False, 'passed': False, 'error': 'EPUBCheck JSON report has invalid "publication" field.', 'counts': {}, 'diagnostics': []}

    valid_severities = {'FATAL', 'ERROR', 'WARNING', 'INFO', 'USAGE'}
    counts = {'FATAL': 0, 'ERROR': 0, 'WARNING': 0, 'INFO': 0, 'USAGE': 0}
    diags = []
    for idx, msg in enumerate(data.get('messages', [])):
        if not isinstance(msg, dict):
            return {'ok': False, 'passed': False, 'error': f'EPUBCheck JSON messages[{idx}] is not an object.', 'counts': {}, 'diagnostics': []}
        raw_sev = msg.get('severity')
        raw_id = msg.get('ID')
        raw_text = msg.get('message')
        if not isinstance(raw_sev, str) or raw_sev.strip().upper() not in valid_severities:
            return {'ok': False, 'passed': False, 'error': f'EPUBCheck JSON messages[{idx}] has missing or invalid severity: {raw_sev!r}.', 'counts': {}, 'diagnostics': []}
        if not isinstance(raw_id, str) or not raw_id.strip():
            return {'ok': False, 'passed': False, 'error': f'EPUBCheck JSON messages[{idx}] is missing required diagnostic ID.', 'counts': {}, 'diagnostics': []}
        if not isinstance(raw_text, str) or not raw_text.strip():
            return {'ok': False, 'passed': False, 'error': f'EPUBCheck JSON messages[{idx}] is missing required message text.', 'counts': {}, 'diagnostics': []}
        sev = raw_sev.strip().upper()
        mid = raw_id.strip()
        text = raw_text.strip()
        raw_locs = msg.get('locations')
        if raw_locs is not None and not isinstance(raw_locs, list):
            return {'ok': False, 'passed': False, 'error': f'EPUBCheck JSON messages[{idx}] has invalid "locations" structure.', 'counts': {}, 'diagnostics': []}
        locs = raw_locs or []
        raw_add = msg.get('additionalLocations', 0)
        if raw_add is None:
            raw_add = 0
        if isinstance(raw_add, bool) or not isinstance(raw_add, int) or raw_add < 0:
            return {'ok': False, 'passed': False, 'error': f'EPUBCheck JSON messages[{idx}] has invalid "additionalLocations": {raw_add!r}.', 'counts': {}, 'diagnostics': []}
        n_add = raw_add
        n_occ = max(1, len(locs) + n_add)
        counts[sev] += n_occ
        if locs:
            for lidx, loc in enumerate(locs):
                if not isinstance(loc, dict):
                    return {'ok': False, 'passed': False, 'error': f'EPUBCheck JSON messages[{idx}].locations[{lidx}] is not an object.', 'counts': {}, 'diagnostics': []}
                raw_path = loc.get('path')
                if raw_path is not None and not isinstance(raw_path, str):
                    return {'ok': False, 'passed': False, 'error': f'EPUBCheck JSON messages[{idx}].locations[{lidx}].path is invalid.', 'counts': {}, 'diagnostics': []}
                line = loc.get('line', -1)
                col = loc.get('column', -1)
                if line is not None and (isinstance(line, bool) or not isinstance(line, int) or line < -1):
                    return {'ok': False, 'passed': False, 'error': f'EPUBCheck JSON messages[{idx}].locations[{lidx}].line is invalid.', 'counts': {}, 'diagnostics': []}
                if col is not None and (isinstance(col, bool) or not isinstance(col, int) or col < -1):
                    return {'ok': False, 'passed': False, 'error': f'EPUBCheck JSON messages[{idx}].locations[{lidx}].column is invalid.', 'counts': {}, 'diagnostics': []}
                path_s = raw_path or ''
                line_i = line if isinstance(line, int) and line > 0 else None
                col_i = col if isinstance(col, int) and col > 0 else None
                loc_str = path_s
                if line_i is not None:
                    loc_str += f':{line_i}' + (f':{col_i}' if col_i is not None else '')
                diags.append({
                    'severity': sev,
                    'code': mid,
                    'resource': loc_str,
                    'path': path_s,
                    'line': line_i,
                    'column': col_i,
                    'message': text,
                })
            if n_add > 0:
                diags.append({
                    'severity': sev,
                    'code': mid,
                    'resource': f'(+{n_add} additional location(s))',
                    'path': '',
                    'line': None,
                    'column': None,
                    'message': text,
                })
        else:
            diags.append({
                'severity': sev,
                'code': mid,
                'resource': '',
                'path': '',
                'line': None,
                'column': None,
                'message': text,
            })

    if proc.returncode not in (0, 1):
        return {'ok': False, 'passed': False, 'error': f'EPUBCheck exited with unexpected code {proc.returncode}.', 'returncode': proc.returncode, 'counts': {}, 'diagnostics': []}
    if proc.returncode == 0 and (counts['FATAL'] + counts['ERROR'] > 0):
        return {'ok': False, 'passed': False, 'error': 'EPUBCheck exited 0 while reporting FATAL/ERROR diagnostics (inconsistent report).', 'returncode': proc.returncode, 'counts': {}, 'diagnostics': []}
    if proc.returncode == 1 and (counts['FATAL'] + counts['ERROR'] + counts['WARNING'] == 0):
        return {'ok': False, 'passed': False, 'error': 'EPUBCheck exited 1 without reporting any FATAL, ERROR, or WARNING diagnostics (inconsistent report).', 'returncode': proc.returncode, 'counts': {}, 'diagnostics': []}

    checker = data.get('checker') or {}
    pub = data.get('publication') or {}
    return {
        'ok': True,
        'passed': (counts['FATAL'] == 0 and counts['ERROR'] == 0),
        'error': '',
        'returncode': proc.returncode,
        'file': ep.name,
        'epub_version': str(pub.get('ePubVersion', '') or ''),
        'tool_version': str(checker.get('checkerVersion', '') or ''),
        'counts': counts,
        'diagnostics': diags,
    }


def format_epubcheck_markdown(res):
    """Render an EPUBCheck result dictionary as a clean local Markdown report."""
    c = res.get('counts') or {}
    lines = [
        f'# EPUBCheck Validation Report — {res.get("file", "")}',
        '',
        f'- **EPUB version:** {res.get("epub_version") or "unknown"}',
        f'- **EPUBCheck version:** {res.get("tool_version") or "unknown"}',
        f'- **Fatal:** {c.get("FATAL", 0)}  |  **Error:** {c.get("ERROR", 0)}  |  **Warning:** {c.get("WARNING", 0)}  |  **Info:** {c.get("INFO", 0)}',
        '',
    ]
    diags = res.get('diagnostics') or []
    if not diags:
        lines.append('No EPUBCheck diagnostics reported.')
    else:
        lines.append('| Severity | Code | Resource | Message |')
        lines.append('|---|---|---|---|')
        for item in diags:
            msg_clean = str(item.get('message', '')).replace('|', '\\|').replace('\n', ' ')
            res_clean = str(item.get('resource', '')).replace('|', '\\|')
            lines.append(f'| {item.get("severity", "")} | `{item.get("code", "")}` | `{res_clean}` | {msg_clean} |')
    return '\n'.join(lines) + '\n'


def _epubcheck_verified_status(settings: dict | None, jar_override: str | None = None, java_override: str | None = None) -> tuple[str, str]:
    """Classify local EPUBCheck setup status: ('missing'|'failed'|'verified'|'configured', detail)."""
    st = settings or {}
    jar_str = str((st.get('epubcheck_jar', '') if jar_override is None else jar_override) or '').strip()
    java_str = str((st.get('java_path', '') if java_override is None else java_override) or '').strip()
    if not jar_str:
        return 'missing', ''
    if not Path(jar_str).is_file():
        return 'failed', 'Configured epubcheck.jar path was not found.'
    if not java_str:
        return 'configured', 'Java executable is missing.'
    java_ok = bool(Path(java_str).is_file() or detect_java_executable(java_str))
    if not java_ok:
        return 'configured', 'Java executable could not be found.'
    v_jar = str(st.get('epubcheck_verified_jar') or '').strip()
    v_java = str(st.get('epubcheck_verified_java') or '').strip()
    if v_jar and v_java and jar_str == v_jar and java_str == v_java:
        return 'verified', str(st.get('epubcheck_verified_detail') or '').strip()
    return 'configured', ''


def open_epubcheck_setup(app, parent=None):
    """Shared setup dialog for optional local W3C EPUBCheck and Java detection/testing."""
    official_url = 'https://github.com/w3c/epubcheck/releases'
    d = _prep_dialog(app, 'Configure Official EPUBCheck (Optional)', 660, 400)
    d.minsize(560, 340)

    detected_jar = str(detect_epubcheck_jar(app.settings.get('epubcheck_jar', '')) or '')
    detected_java = str(detect_java_executable(app.settings.get('java_path', '')) or '')
    jar_var = tk.StringVar(value=str(app.settings.get('epubcheck_jar') or detected_jar))
    java_var = tk.StringVar(value=str(app.settings.get('java_path') or detected_java))
    status_var = tk.StringVar(value='Status: Not tested yet.')
    detail_var = tk.StringVar(value='')

    init_st, init_det = _epubcheck_verified_status(app.settings, jar_var.get(), java_var.get())
    verified_state = {
        'pair': ((jar_var.get().strip(), java_var.get().strip()) if init_st == 'verified' else None),
        'failed': False,
        'detail': (init_det if init_st == 'verified' else ''),
    }

    def _refresh_state_label():
        jp = jar_var.get().strip()
        jv = java_var.get().strip()
        if not jp:
            status_var.set('Status: Missing — epubcheck.jar not configured (Native Document Audit still works without Java).')
        elif not Path(jp).is_file():
            status_var.set('Status: Failed — configured epubcheck.jar path was not found.')
        elif not jv:
            status_var.set('Status: Configured (unverified) — epubcheck.jar found, but Java executable is missing.')
        elif verified_state['failed']:
            status_var.set('Status: Failed')
        elif verified_state['pair'] == (jp, jv):
            status_var.set('Status: Available and verified')
            if verified_state['detail']:
                detail_var.set(verified_state['detail'])
        else:
            status_var.set('Status: Configured (unverified) — click "Test Installation" to verify Java and EPUBCheck versions.')

    def _on_path_edit(*_a):
        cur_pair = (jar_var.get().strip(), java_var.get().strip())
        if verified_state['pair'] != cur_pair:
            verified_state['pair'] = None
            verified_state['failed'] = False
            verified_state['detail'] = ''
            detail_var.set('')
        _refresh_state_label()

    jar_var.trace_add('write', _on_path_edit)
    java_var.trace_add('write', _on_path_edit)

    ttk.Label(
        d, wraplength=620, justify='left',
        text='Official W3C EPUBCheck is optional. Built-in Native Document Audit works completely offline without Java.\n'
             'EPUBCheck requires both a local Java runtime and epubcheck.jar for official EPUB specification checks. '
             'This application never downloads or installs external tools automatically.',
    ).pack(anchor='w', padx=12, pady=(10, 6))

    url_row = ttk.Frame(d)
    url_row.pack(fill='x', padx=12, pady=(0, 8))
    ttk.Label(url_row, text=f'Official download: {official_url}', style='Muted.TLabel').pack(side='left')
    ttk.Button(
        url_row, text='Copy URL',
        command=lambda: (d.clipboard_clear(), d.clipboard_append(official_url), status_var.set('Official W3C download URL copied to clipboard.')),
    ).pack(side='right')

    cfg = ttk.LabelFrame(d, text='Local Tool Paths (shared across manual checks and Batch Profiles)')
    cfg.pack(fill='x', padx=12, pady=4)

    r1 = ttk.Frame(cfg); r1.pack(fill='x', padx=8, pady=4)
    ttk.Label(r1, text='epubcheck.jar:', width=15).pack(side='left')
    ttk.Entry(r1, textvariable=jar_var).pack(side='left', fill='x', expand=True, padx=4)
    ttk.Button(
        r1, text='Browse…',
        command=lambda: (
            (p := filedialog.askopenfilename(title='Select epubcheck.jar', filetypes=[('JAR files', '*.jar'), ('All files', '*.*')], parent=d))
            and (jar_var.set(p), _refresh_state_label())
        ),
    ).pack(side='left')

    r2 = ttk.Frame(cfg); r2.pack(fill='x', padx=8, pady=(0, 6))
    ttk.Label(r2, text='Java executable:', width=15).pack(side='left')
    ttk.Entry(r2, textvariable=java_var).pack(side='left', fill='x', expand=True, padx=4)
    ft_java = [('Executable', '*.exe'), ('All files', '*.*')] if sys.platform == 'win32' else [('All files', '*.*')]
    ttk.Button(
        r2, text='Browse…',
        command=lambda: (
            (p := filedialog.askopenfilename(title='Select Java executable', filetypes=ft_java, parent=d))
            and (java_var.set(p), _refresh_state_label())
        ),
    ).pack(side='left')

    ttk.Label(d, textvariable=status_var, wraplength=620, justify='left').pack(anchor='w', padx=12, pady=(8, 2))
    ttk.Label(d, textvariable=detail_var, style='Muted.TLabel', wraplength=620, justify='left').pack(anchor='w', padx=12, pady=(0, 4))

    bt = ttk.Frame(d)
    bt.pack(side='bottom', fill='x', padx=12, pady=(4, 10))
    btn_test = ttk.Button(bt, text='Test Installation')
    btn_test.pack(side='left', padx=(0, 6))

    def _save_paths():
        jp = jar_var.get().strip()
        jv = java_var.get().strip()
        app.settings['epubcheck_jar'] = jp
        app.settings['java_path'] = jv
        if verified_state['pair'] == (jp, jv) and jp and jv:
            app.settings['epubcheck_verified_jar'] = jp
            app.settings['epubcheck_verified_java'] = jv
            app.settings['epubcheck_verified_detail'] = verified_state['detail']
        else:
            app.settings.pop('epubcheck_verified_jar', None)
            app.settings.pop('epubcheck_verified_java', None)
            app.settings.pop('epubcheck_verified_detail', None)
        save_settings(app.settings)
        _refresh_state_label()

    def _do_test():
        btn_test.config(state='disabled')
        status_var.set('Testing Java and EPUBCheck…')
        detail_var.set('')
        jp = jar_var.get().strip()
        jar_java_raw = java_var.get().strip()
        jv = jar_java_raw or 'java'

        def _worker():
            java_ver = ''
            ec_ver = ''
            err = ''
            if not jp or not Path(jp).is_file():
                err = 'epubcheck.jar was not found at the selected path.'
            else:
                try:
                    rj = subprocess.run([jv, '-version'], capture_output=True, text=True, timeout=15)
                    java_ver = ((rj.stderr or rj.stdout).strip().splitlines() or [''])[0]
                    if rj.returncode != 0:
                        err = f'Java exited with code {rj.returncode}: {java_ver}'
                except Exception as exc:
                    err = f'Unable to run Java ({jv}): {exc}'
                if not err:
                    try:
                        rc = subprocess.run([jv, '-jar', jp, '--version'], capture_output=True, text=True, timeout=20)
                        ec_ver = ((rc.stdout or rc.stderr).strip().splitlines() or [''])[0]
                        if rc.returncode != 0:
                            err = f'EPUBCheck exited with code {rc.returncode}: {ec_ver}'
                    except Exception as exc:
                        err = f'Unable to run epubcheck.jar: {exc}'

            def _done():
                if not d.winfo_exists():
                    return
                btn_test.config(state='normal')
                if err:
                    verified_state['pair'] = None
                    verified_state['failed'] = True
                    verified_state['detail'] = ''
                    had_verified = any(
                        app.settings.get(k)
                        for k in ('epubcheck_verified_jar', 'epubcheck_verified_java', 'epubcheck_verified_detail')
                    )
                    app.settings['epubcheck_verified_jar'] = ''
                    app.settings['epubcheck_verified_java'] = ''
                    app.settings['epubcheck_verified_detail'] = ''
                    if had_verified and em.config_path().is_file():
                        save_settings(app.settings)
                    status_var.set('Status: Failed')
                    detail_var.set(err)
                else:
                    det = f'Java: {java_ver or "detected"}\nEPUBCheck: {ec_ver or "detected"}'
                    verified_state['pair'] = (jp, jar_java_raw)
                    verified_state['failed'] = False
                    verified_state['detail'] = det
                    detail_var.set(det)
                    _save_paths()
            app._post(_done)

        threading.Thread(target=_worker, daemon=True).start()

    btn_test.config(command=_do_test)
    ttk.Button(bt, text='Save & Close', command=lambda: (_save_paths(), d.destroy())).pack(side='right', padx=(4, 0))
    ttk.Button(bt, text='Cancel', command=d.destroy).pack(side='right')
    _refresh_state_label()
    d.bind('<Escape>', lambda _e: d.destroy())
    return d


def open_epubcheck_dialog(app, book=None):
    """Open unified Validate Documents dialog with Official EPUBCheck selected."""
    if book is not None and getattr(book, 'format_id', 'epub') != 'epub':
        messagebox.showinfo(
            'EPUBCheck Validation',
            f'EPUBCheck validates EPUB files only (selected file is {getattr(book, "format_label", "non-EPUB")}).',
            parent=app,
        )
        return None
    if book is not None:
        app.cur = book
    return open_validate_documents(app, initial_scope='current', initial_engine='epubcheck')


# ---- 9b. Restore Backup Workflow
def open_restore_backup(app, book=None):
    b = book or app.cur
    if not b:
        messagebox.showinfo('Restore Backup', 'Select a loaded book first.', parent=app)
        return
    baks = list_backups(b.path)
    d = _prep_dialog(app, f'Restore Backup — {b.path.name}', 720, 400)
    ttk.Label(d, text=f'Destination file: {b.path}', wraplength=680).pack(anchor='w', padx=10, pady=(8, 2))
    ttk.Label(
        d, wraplength=680,
        text='Restoring validates the selected backup first, preserves the current file as a .pre-restore.bak copy, '
             'and replaces the destination atomically.',
    ).pack(anchor='w', padx=10, pady=(0, 6))

    tv = ttk.Treeview(d, columns=('name', 'mtime', 'size'), show='headings')
    for c, t, w in (('name', 'Backup file', 360), ('mtime', 'Modified', 170), ('size', 'Size', 100)):
        tv.heading(c, text=t)
        tv.column(c, width=w)
    tv.pack(fill='both', expand=True, padx=10, pady=4)

    bak_map = {}
    for info in baks:
        ts = datetime.datetime.fromtimestamp(info['mtime']).strftime('%Y-%m-%d %H:%M:%S')
        sz = f'{info["size"] / 1024:.1f} KB'
        iid = tv.insert('', 'end', values=(info['name'], ts, sz))
        bak_map[iid] = info
    if not baks:
        tv.insert('', 'end', values=('No backup files (.bak) found beside this book.', '', ''))

    def do_restore():
        sel = tv.selection()
        if not sel or sel[0] not in bak_map:
            return
        info = bak_map[sel[0]]
        extra = '\n\nNote: unsaved in-memory edits for this book will be discarded after reload.' if b.dirty else ''
        if not messagebox.askyesno(
            'Confirm Backup Restoration',
            f'Restore "{info["name"]}" over:\n{b.path}?\n\n'
            'The current file will first be saved as a .pre-restore.bak safety copy.' + extra,
            parent=d,
        ):
            return
        result = None
        try:
            result = restore_backup(
                b.path, info['path'], expected=b.snapshot, return_result=True,
                validator=lambda p: documents.validate_document(p, structural_only=True, format_hint=getattr(b, 'format_id', None)),
            )
            pre = result.backup
            reloaded = documents.open_document(b.path)
            app.replace_loaded_book(b, reloaded)
            app.status_var.set(f'Restored backup {info["name"]}')
            msg = f'Restored "{info["name"]}" successfully.'
            if pre is not None:
                msg += f'\n\nPrevious version preserved as:\n{pre.name}'
            messagebox.showinfo('Backup Restored', msg + '\n' + result.warning, parent=d)
            d.destroy()
        except Exception as e:
            if result is not None:
                b.needs_reload = True
                messagebox.showwarning('Backup restored', f'File replaced. Reload required. Previous version: {result.backup}\n{e}', parent=d)
            else:
                messagebox.showerror('Restore Failed', f'Restore did not complete.\n\n{e}', parent=d)

    bt = ttk.Frame(d)
    bt.pack(fill='x', padx=10, pady=8)
    ttk.Button(bt, text='Restore Selected Backup…', command=do_restore,
               state='normal' if baks else 'disabled').pack(side='left')
    ttk.Button(bt, text='Close', command=d.destroy).pack(side='right')
    d.bind('<Escape>', lambda e: d.destroy())


# ---- 9c. General-Purpose EPUB Content Cleanup Dialog
def open_content_cleanup(app, initial_domain='', initial_phrase=''):
    if not app.books:
        messagebox.showinfo('Content Cleanup', 'Load one or more EPUB files first.', parent=app)
        return
    init_mode = app.settings.get('cleanup_preview_mode', 'hover')
    if init_mode not in ('hover', 'panel', 'disabled'):
        init_mode = 'hover'
    init_w, init_h = (1280, 680) if init_mode == 'panel' else (920, 600)
    d = _prep_dialog(app, 'EPUB Content Cleanup (Promotional Links & URLs)', init_w, init_h)
    d.minsize(640, 420)
    saved_init_geo = app.settings.get('cleanup_geo_panel' if init_mode == 'panel' else 'cleanup_geo_compact', '')
    if saved_init_geo:
        try:
            d._skip_auto_fit = True
            d.geometry(saved_init_geo)
        except Exception:
            pass
    profiles = app.settings.setdefault('content_cleanup_profiles', {})
    scope = tk.StringVar(value='selected' if len(app.tree.selection()) > 1 else 'current')
    preview_mode_var = tk.StringVar(value=init_mode)
    dom_var = tk.StringVar(value=str(initial_domain or initial_phrase or '').strip())
    prof_var = tk.StringVar()
    opt_links = tk.BooleanVar(value=True)
    opt_text = tk.BooleanVar(value=True)
    opt_meta = tk.BooleanVar(value=True)
    opt_empty = tk.BooleanVar(value=True)

    ttk.Label(
        d, wraplength=920,
        text='Remove unwanted promotional hyperlinks, URLs, or third-party download-site references from EPUB content '
             'and non-rights metadata for domains you specify. Copyright notices, rights statements, DRM, internal '
             'anchors, footnotes, and navigation links are never modified. Backups are created before saving.',
    ).pack(anchor='w', padx=10, pady=(8, 4))

    cfg = ttk.LabelFrame(d, text='Target Domains & Options')
    cfg.pack(fill='x', padx=10, pady=4)
    r1 = ttk.Frame(cfg); r1.pack(fill='x', padx=6, pady=3)
    ttk.Label(r1, text='Domains (comma-separated):').pack(side='left')
    ttk.Entry(r1, textvariable=dom_var, width=44).pack(side='left', fill='x', expand=True, padx=6)
    ttk.Label(r1, text='Profile:').pack(side='left', padx=(6, 2))
    prof_cb = ttk.Combobox(r1, textvariable=prof_var, values=sorted(profiles.keys()), state='readonly', width=18)
    prof_cb.pack(side='left', padx=2)

    def prof_load():
        p = profiles.get(prof_var.get())
        if isinstance(p, dict):
            dom_var.set(', '.join(p.get('domains') or []))
            opt_links.set(bool(p.get('clean_links', True)))
            opt_text.set(bool(p.get('clean_text_urls', True)))
            opt_meta.set(bool(p.get('clean_metadata', True)))
            opt_empty.set(bool(p.get('remove_empty_containers', True)))

    def prof_save():
        doms = content_cleanup.normalize_domains(dom_var.get())
        if not doms:
            messagebox.showinfo('Save Profile', 'Enter at least one domain first.', parent=d)
            return
        name = simpledialog.askstring('Save Cleanup Profile', 'Profile name:', initialvalue=prof_var.get(), parent=d)
        if name and name.strip():
            profiles[name.strip()] = {
                'domains': doms, 'clean_links': opt_links.get(), 'clean_text_urls': opt_text.get(),
                'clean_metadata': opt_meta.get(), 'remove_empty_containers': opt_empty.get(),
            }
            prof_cb.config(values=sorted(profiles.keys()))
            prof_var.set(name.strip())

    def prof_del():
        name = prof_var.get()
        if name in profiles:
            del profiles[name]
            prof_cb.config(values=sorted(profiles.keys()))
            prof_var.set('')

    ttk.Button(r1, text='Load', command=prof_load).pack(side='left', padx=2)
    ttk.Button(r1, text='Save…', command=prof_save).pack(side='left', padx=2)
    ttk.Button(r1, text='Delete', command=prof_del).pack(side='left', padx=2)

    r2 = ttk.Frame(cfg); r2.pack(fill='x', padx=6, pady=2)
    ttk.Label(r2, text='Scope:').pack(side='left')
    for v, l in (('current', 'Current book'), ('selected', 'Selected books'), ('all', 'All loaded books')):
        ttk.Radiobutton(r2, text=l, value=v, variable=scope).pack(side='left', padx=4)
    ttk.Checkbutton(r2, text='Hyperlinks', variable=opt_links).pack(side='left', padx=(12, 4))
    ttk.Checkbutton(r2, text='Standalone URLs', variable=opt_text).pack(side='left', padx=4)
    ttk.Checkbutton(r2, text='Metadata URLs (non-rights)', variable=opt_meta).pack(side='left', padx=4)
    ttk.Checkbutton(r2, text='Empty containers', variable=opt_empty).pack(side='left', padx=4)

    status_lbl = ttk.Label(d, text='Enter one or more target domains and click Scan (Preview Only).')
    status_lbl.pack(anchor='w', padx=10, pady=2)

    import preview_widget

    split = ttk.PanedWindow(d, orient='horizontal')
    split.pack(fill='both', expand=True, padx=10, pady=4)

    left_pane = ttk.Frame(split)
    tv = ttk.Treeview(left_pane, columns=('inc', 'book', 'loc', 'kind', 'before', 'after'), show='headings')
    for c, t, w in (('inc', 'Include', 55), ('book', 'Book', 150), ('loc', 'File / Section', 145),
                    ('kind', 'Type', 100), ('before', 'Before', 190), ('after', 'After', 180)):
        tv.heading(c, text=t)
        tv.column(c, width=w)
    tv_vs = ttk.Scrollbar(left_pane, orient='vertical', command=tv.yview)
    tv.configure(yscrollcommand=tv_vs.set)
    tv.pack(side='left', fill='both', expand=True)
    tv_vs.pack(side='right', fill='y')
    split.add(left_pane, weight=3)

    preview_panel = preview_widget.BeforeAfterPreviewFrame(split, palette=getattr(app, '_palette', None), compact=False)
    panel_state = {'visible': False, 'req': 0, 'mode': init_mode}
    if init_mode == 'panel':
        split.add(preview_panel, weight=4)
        panel_state['visible'] = True

    scan_state = {
        'items': [], 'domains': [], 'errors': [], 'config': None,
        'opts': {}, 'stale': False, 'ref_maps': {},
    }

    def _current_book_keys():
        try:
            return tuple(str(bk.path) for bk in app.scope_books(scope.get()))
        except Exception:
            return ()

    def _current_opts():
        return {
            'clean_links': opt_links.get(), 'clean_text_urls': opt_text.get(),
            'clean_metadata': opt_meta.get(), 'remove_empty_containers': opt_empty.get(),
            'scope': scope.get(), 'book_keys': _current_book_keys(),
        }

    def _invalidate_scan(*_):
        if scan_state['config'] is None:
            return
        cur_cfg = content_cleanup.make_scan_config(dom_var.get(), _current_opts())
        if cur_cfg != scan_state['config']:
            scan_state['stale'] = True
            panel_state['req'] += 1
            hover_ctrl.hide()
            hover_ctrl.invalidate_cache()
            apply_btn.config(state='disabled')
            preview_btn.config(state='disabled')
            preview_panel.show_placeholder('Scan settings or scope changed — click "Scan (Preview Only)" to refresh.')
            status_lbl.config(
                style='Warn.TLabel',
                text='Domains, scope, or cleanup options changed since last scan — click "Scan (Preview Only)" to refresh.',
            )

    for var in (dom_var, scope, opt_links, opt_text, opt_meta, opt_empty):
        var.trace_add('write', _invalidate_scan)

    def _build_preview_for_iid(iid, cache_dict=None, async_compute=True):
        if scan_state['stale'] or scan_state['config'] is None:
            return None, None
        match = next((it for it in scan_state['items'] if it[0] == iid), None)
        if not match:
            return None, None
        _, bk, fnd = match
        allowed = tuple(sorted(
            x[2].finding_id for x in scan_state['items'] if x[1] is bk and x[2].included
        ))
        opts = dict(scan_state['opts'])
        doms = list(scan_state['domains'])
        ref_map = scan_state['ref_maps'].get(str(bk.path))
        entry_refs = ref_map.get(fnd.location, frozenset()) if ref_map is not None else None
        key = (str(bk.path), fnd.location, fnd.finding_id, tuple(doms), allowed, tuple(sorted((k, v) for k, v in opts.items() if k != 'book_keys')))
        if cache_dict is not None and key in cache_dict:
            return key, cache_dict[key]
        if async_compute:
            return key, (lambda b=bk, loc=fnd.location, dm=doms, op=opts, al=set(allowed), er=entry_refs, ff=fnd.finding_id:
                         content_cleanup.preview_cleanup_entry(b, loc, dm, options=op, allowed_ids=al, entry_ref_ids=er, focus_finding_id=ff))
        data = content_cleanup.preview_cleanup_entry(
            bk, fnd.location, doms, options=opts, allowed_ids=set(allowed), entry_ref_ids=entry_refs, focus_finding_id=fnd.finding_id,
        )
        return key, data

    hover_ctrl = preview_widget.HoverPreviewController(tv, app, _build_preview_for_iid, delay_ms=600)
    hover_ctrl.set_enabled(init_mode == 'hover')

    def refresh_preview_panel(_ev=None):
        panel_state['req'] += 1
        token = panel_state['req']
        if not panel_state['visible']:
            return
        if scan_state['stale'] or scan_state['config'] is None:
            preview_panel.show_placeholder('Click "Scan (Preview Only)" to preview findings.')
            return
        sel = tv.selection()
        if not sel:
            preview_panel.show_placeholder('Select a finding on the left to inspect Before / After.')
            return
        iid = sel[0]
        try:
            res = _build_preview_for_iid(iid, hover_ctrl._cache, async_compute=True)
            if not res or res[1] is None:
                return
            key, payload = res
        except Exception as exc:
            preview_panel.show_placeholder(f'Preview error: {exc}')
            return

        def _apply_panel(data):
            if not d.winfo_exists() or token != panel_state['req'] or scan_state['stale']:
                return
            cur_sel = tv.selection()
            if not cur_sel or cur_sel[0] != iid:
                return
            hover_ctrl._cache[key] = data
            preview_panel.load_preview_data(data)

        if callable(payload):
            def _worker():
                try:
                    data = payload()
                except Exception as exc:
                    data = {
                        'kind': 'xhtml', 'location': '', 'before_bytes': b'', 'after_bytes': b'',
                        'local_images': {}, 'highlight_snippets': [], 'highlight_items': [],
                        'truncated': False, 'exact': False, 'preview_error': str(exc),
                    }
                try:
                    d.after(0, lambda dt=data: _apply_panel(dt))
                except Exception:
                    pass
            threading.Thread(target=_worker, daemon=True).start()
        else:
            _apply_panel(payload)

    def _save_cleanup_geo(for_mode=None):
        m = for_mode or panel_state['mode']
        try:
            if not d.winfo_exists():
                return
            w, h = d.winfo_width(), d.winfo_height()
            if w >= 300 and h >= 200:
                geo = f'{w}x{h}+{max(0, d.winfo_x())}+{max(0, d.winfo_y())}'
                key = 'cleanup_geo_panel' if m == 'panel' else 'cleanup_geo_compact'
                app.settings[key] = geo
        except Exception:
            pass

    def _apply_mode_geo(new_mode):
        d.minsize(640, 420)
        vx, vy = 0, 0
        sw = d.winfo_screenwidth() or 1280
        sh = d.winfo_screenheight() or 800
        try:
            import gui as _gui_mod
            wa = getattr(_gui_mod, '_monitor_work_area', None)
            if callable(wa):
                rect = wa(d.winfo_x() + 20, d.winfo_y() + 20)
                if rect:
                    vx, vy, vr, vb = rect
                    sw, sh = vr - vx, vb - vy
        except Exception:
            pass
        key = 'cleanup_geo_panel' if new_mode == 'panel' else 'cleanup_geo_compact'
        saved = app.settings.get(key, '')
        if saved:
            try:
                m = em._GEOM_RE.match(saved)
                if m:
                    gw = min(int(m.group(1)), max(480, sw - 40))
                    gh = min(int(m.group(2)), max(360, sh - 60))
                    gx = min(max(vx, int(m.group(3) or (vx + 40))), max(vx, vx + sw - gw))
                    gy = min(max(vy, int(m.group(4) or (vy + 40))), max(vy, vy + sh - gh))
                    d._skip_auto_fit = True
                    d.geometry(f'{gw}x{gh}+{gx}+{gy}')
                    return
            except Exception:
                pass
        dw, dh = (min(1280, max(640, sw - 60)), min(680, max(440, sh - 80))) if new_mode == 'panel' else (min(920, max(540, sw - 60)), min(600, max(420, sh - 80)))
        d.geometry(f'{dw}x{dh}')

    def set_preview_mode(new_mode=None, save_pref=True):
        mode = new_mode if new_mode in ('hover', 'panel', 'disabled') else preview_mode_var.get()
        if mode not in ('hover', 'panel', 'disabled'):
            mode = 'hover'
        old_mode = panel_state['mode']
        if mode != old_mode:
            _save_cleanup_geo(old_mode)
        preview_mode_var.set(mode)
        panel_state['mode'] = mode
        panel_state['req'] += 1
        hover_ctrl.hide()
        hover_ctrl.set_enabled(mode == 'hover')
        if mode == 'panel':
            if not panel_state['visible']:
                try:
                    split.add(preview_panel, weight=4)
                except Exception:
                    pass
                panel_state['visible'] = True
            if old_mode != 'panel':
                _apply_mode_geo('panel')
            refresh_preview_panel()
        else:
            if panel_state['visible']:
                try:
                    split.forget(preview_panel)
                except Exception:
                    pass
                panel_state['visible'] = False
            if old_mode == 'panel':
                _apply_mode_geo(mode)
        if save_pref:
            app.settings['cleanup_preview_mode'] = mode
            em.save_settings(app.settings)

    def toggle_preview_panel():
        set_preview_mode('hover' if panel_state['visible'] else 'panel')

    def _on_cleanup_close():
        _save_cleanup_geo()
        em.save_settings(app.settings)
        d.destroy()

    d.protocol('WM_DELETE_WINDOW', _on_cleanup_close)

    tv.bind('<<TreeviewSelect>>', refresh_preview_panel)

    def preview_selected():
        hover_ctrl.hide()
        if scan_state['stale'] or scan_state['config'] is None:
            messagebox.showinfo('Preview', 'Click "Scan (Preview Only)" to refresh results first.', parent=d)
            return
        sel = tv.selection()
        if not sel:
            if scan_state['items']:
                iid = scan_state['items'][0][0]
            else:
                messagebox.showinfo('Preview', 'Run Scan first and select a finding to preview.', parent=d)
                return
        else:
            iid = sel[0]
        try:
            key, data = _build_preview_for_iid(iid, hover_ctrl._cache, async_compute=False)
            if data is None:
                return
            hover_ctrl._cache[key] = data
            match = next((it for it in scan_state['items'] if it[0] == iid), None)
            bk_name = (match[1].fields['title'] or match[1].path.name) if match else ''
            preview_widget.open_cleanup_preview_window(app, d, data, title_suffix=f'{bk_name} · {data["location"]}')
        except Exception as exc:
            messagebox.showerror('Preview Error', f'Could not render section preview:\n{exc}', parent=d)

    def toggle_row(_=None):
        hover_ctrl.hide()
        sel = tv.selection()
        for iid in sel:
            for item in scan_state['items']:
                if item[0] == iid:
                    item[2].included = not item[2].included
                    vals = list(tv.item(iid, 'values'))
                    vals[0] = '☑' if item[2].included else '☐'
                    tv.item(iid, values=vals)
        hover_ctrl.invalidate_cache()
        refresh_preview_panel()

    def set_all_rows(flag):
        hover_ctrl.hide()
        for iid, _, fnd in scan_state['items']:
            fnd.included = flag
            vals = list(tv.item(iid, 'values'))
            vals[0] = '☑' if flag else '☐'
            tv.item(iid, values=vals)
        hover_ctrl.invalidate_cache()
        refresh_preview_panel()

    tv.bind('<Double-Button-1>', toggle_row)
    tv.bind('<space>', toggle_row)

    def show_scan_errors():
        errs = scan_state.get('errors') or []
        if not errs:
            return
        ed = app.create_dialog('Content Cleanup Scan Errors', 640, 360, parent=d)
        ttk.Label(ed, text=f'{len(errs)} book(s) failed during Content Cleanup scan:').pack(anchor='w', padx=10, pady=(8, 4))
        txt = tk.Text(ed, wrap='word', font='TkDefaultFont', padx=8, pady=6)
        body = '\n'.join(errs)
        txt.insert('1.0', body)
        txt.config(state='disabled')
        txt.pack(fill='both', expand=True, padx=10, pady=4)

        def copy_errs():
            ed.clipboard_clear()
            ed.clipboard_append(body)
            messagebox.showinfo('Copied', 'Scan error details copied to clipboard.', parent=ed)

        eb = ttk.Frame(ed); eb.pack(fill='x', padx=10, pady=(2, 8))
        ttk.Button(eb, text='Copy Errors', command=copy_errs).pack(side='left')
        ttk.Button(eb, text='Close', command=ed.destroy).pack(side='right')
        ed.bind('<Escape>', lambda _e: ed.destroy())

    def do_scan():
        doms = content_cleanup.normalize_domains(dom_var.get())
        if not doms:
            messagebox.showinfo('Content Cleanup', 'Enter at least one valid domain name (e.g. example.com).', parent=d)
            return
        books = app.scope_books(scope.get())
        if not books:
            return
        tv.delete(*tv.get_children())
        opts = _current_opts()
        cfg = content_cleanup.make_scan_config(doms, opts)
        scan_state['items'] = []
        scan_state['domains'] = doms
        scan_state['errors'] = []
        scan_state['opts'] = dict(opts)
        scan_state['config'] = cfg
        scan_state['stale'] = False
        scan_state['ref_maps'] = {}
        skipped_fmt, ok_books, errs = 0, 0, []
        epub_books = []
        for bk in books:
            caps = getattr(bk, 'capabilities', None)
            if caps is not None and not caps.supports_content_cleanup:
                skipped_fmt += 1
            else:
                epub_books.append(bk)

        app.start_progress('Scanning EPUB content…', total=len(epub_books), cancellable=False, lock_ops=False)
        try:
            for idx, bk in enumerate(epub_books, 1):
                if not d.winfo_exists():
                    return
                app.update_progress(idx - 1, len(epub_books), 'Scanning EPUB content…')
                try:
                    rmap = {}
                    findings = content_cleanup.scan_epub_content(bk, doms, options=opts, ref_map_out=rmap)
                    scan_state['ref_maps'][str(bk.path)] = rmap
                    ok_books += 1
                    for fnd in findings:
                        iid = tv.insert('', 'end', values=(
                            '☑' if fnd.included else '☐', bk.fields['title'] or bk.path.name,
                            fnd.location, fnd.kind, fnd.before[:140], fnd.after[:140],
                        ))
                        scan_state['items'].append((iid, bk, fnd))
                except Exception as e:
                    _LOG.warning('Content Cleanup scan failed (%s)', type(e).__name__)
                    errs.append(f'{bk.path.name}: {type(e).__name__}: {e}')
                app.update_progress(idx, len(epub_books), 'Scanning EPUB content…')
        finally:
            app.finish_progress(
                f'Scan finished: {ok_books} book(s) scanned' + (f' · {len(errs)} failed' if errs else '')
            )

        scan_state['errors'] = errs
        n_f = len(scan_state['items'])
        extra = f' · {skipped_fmt} non-EPUB skipped' if skipped_fmt else ''
        if errs:
            status_lbl.config(
                style='Err.TLabel',
                text=f'Scan failed on {len(errs)} book(s) ({ok_books} scanned OK, {n_f} finding(s){extra}). Click "View Errors…" for details.',
            )
            err_btn.config(state='normal')
            messagebox.showwarning(
                'Content Cleanup Scan Errors',
                f'Scanned OK: {ok_books}   Failed: {len(errs)}   Findings: {n_f}\n\n'
                + '\n'.join(errs[:10])
                + ('\n…' if len(errs) > 10 else ''),
                parent=d,
            )
        else:
            status_lbl.config(
                style='TLabel',
                text=f'Scan complete: {n_f} matching item(s) across {ok_books} book(s) for domain(s) {", ".join(doms)}{extra}. Double-click or press Space to toggle.',
            )
            err_btn.config(state='disabled')
        if not d.winfo_exists():
            return
        cur_cfg_end = content_cleanup.make_scan_config(dom_var.get(), _current_opts())
        if cur_cfg_end != cfg:
            _invalidate_scan()
            status_lbl.config(
                style='Err.TLabel',
                text='Settings changed during scan — results discarded. Click "Scan (Preview Only)" again.',
            )
            return
        apply_btn.config(state='normal' if n_f else 'disabled')
        preview_btn.config(state='normal' if n_f else 'disabled')
        hover_ctrl.invalidate_cache()
        if scan_state['items']:
            first_iid = scan_state['items'][0][0]
            tv.selection_set(first_iid)
            refresh_preview_panel()
        else:
            preview_panel.show_placeholder('No matching items found.')

    def do_apply():
        if getattr(app, '_op_busy', False):
            messagebox.showinfo('Content Cleanup', 'Please wait for the current file operation to finish first.', parent=d)
            return
        if scan_state['stale'] or scan_state['config'] is None:
            messagebox.showwarning(
                'Rescan Required',
                'Domains or cleanup options changed since the last scan. Click "Scan (Preview Only)" before applying.',
                parent=d,
            )
            return
        cur_cfg = content_cleanup.make_scan_config(dom_var.get(), _current_opts())
        if cur_cfg != scan_state['config']:
            _invalidate_scan()
            messagebox.showwarning(
                'Rescan Required',
                'Domains or cleanup options changed since the last scan. Click "Scan (Preview Only)" before applying.',
                parent=d,
            )
            return
        by_book = {}
        for _, bk, fnd in scan_state['items']:
            if fnd.included:
                by_book.setdefault(bk, []).append(fnd)
        if not by_book:
            messagebox.showinfo('Content Cleanup', 'No items are checked for removal.', parent=d)
            return
        dirty_books = [bk.path.name for bk in by_book if bk.dirty]
        if dirty_books:
            messagebox.showwarning('Resolve pending edits', 'Save or discard edits, then rescan before cleanup.\n' +
                                   '\n'.join(dirty_books), parent=d)
            return
        total_f = sum(len(v) for v in by_book.values())
        if not messagebox.askyesno(
            'Confirm Content Cleanup',
            f'Apply {total_f} cleanup change(s) across {len(by_book)} EPUB file(s)?\n\n'
            'A backup (.bak) will be created before modifying each file, and each EPUB will be validated before atomic replacement.',
            parent=d,
        ):
            return
        opts = dict(scan_state['opts'])
        exp_cfg = scan_state['config']
        ok_lines, fail_lines = [], []
        items = list(by_book.items())
        app.start_progress('Cleaning books…', total=len(items), cancellable=(len(items) > 1), lock_ops=True)
        try:
            for idx, (bk, fnds) in enumerate(items, 1):
                if app._op_cancel.is_set() or app.closing.is_set():
                    fail_lines.append(f'{bk.path.name}: Cancelled before cleaning')
                    continue
                app.update_progress(idx - 1, len(items), 'Cleaning books…')
                try:
                    app.update()
                except tk.TclError:
                    break
                try:
                    res = content_cleanup.apply_content_cleanup(
                        bk, scan_state['domains'], opts, approved_ids={f.finding_id for f in fnds},
                        backup=True, expected_config=exp_cfg,
                    )
                    notice = res['commit'].warning
                    if res['commit'].refreshed:
                        try:
                            app.replace_loaded_book(bk, bk)
                        except Exception:
                            notice += ' File saved. Reopen to update the interface.'
                    bak_name = res['backup_path'].name if res.get('backup_path') else 'none'
                    ok_lines.append(f'{bk.path.name}: {res["applied"]} item(s) cleaned (backup: {bak_name}) {notice}')
                except Exception as e:
                    _LOG.warning('Content Cleanup apply failed (%s)', type(e).__name__)
                    fail_lines.append(f'{bk.path.name}: {e}')
                app.update_progress(idx, len(items), 'Cleaning books…')
        finally:
            app.finish_progress(f'Cleaned {len(ok_lines)} book{"s" if len(ok_lines) != 1 else ""}' +
                                (f' · {len(fail_lines)} failed' if fail_lines else ''))
        msg = f'Cleaned: {len(ok_lines)}   Failed: {len(fail_lines)}'
        if ok_lines:
            msg += '\n\nCleaned:\n' + '\n'.join(ok_lines[:15])
        if fail_lines:
            msg += '\n\nFailed (original preserved):\n' + '\n'.join(fail_lines[:15])
        msg += '\n\nUse Tools → Restore Backup… if you ever need to revert a file.'
        (messagebox.showwarning if fail_lines else messagebox.showinfo)('Content Cleanup Summary', msg, parent=d)
        d.destroy()

    # Reserve the commit and close row before the expanding preview body.
    actions = ttk.Frame(d)
    actions.pack(side='bottom', fill='x', padx=10, pady=4, before=d.pack_slaves()[0])
    bt = ttk.Frame(d)
    bt.pack(side='bottom', fill='x', padx=10, pady=4, after=actions)
    ttk.Button(bt, text='Scan (Preview Only)', command=do_scan).pack(side='left', padx=2)
    ttk.Button(bt, text='Select All', command=lambda: set_all_rows(True)).pack(side='left', padx=2)
    ttk.Button(bt, text='Deselect All', command=lambda: set_all_rows(False)).pack(side='left', padx=2)
    preview_btn = ttk.Button(bt, text='Preview Window…', command=preview_selected, state='disabled')
    preview_btn.pack(side='left', padx=(8, 2))
    bt = ttk.Frame(d)
    bt.pack(side='bottom', fill='x', padx=10, pady=2, after=actions)
    ttk.Label(bt, text='Preview:').pack(side='left', padx=(8, 2))
    for mlbl, mval in (('Hover', 'hover'), ('Panel', 'panel'), ('Disabled', 'disabled')):
        ttk.Radiobutton(
            bt, text=mlbl, value=mval, variable=preview_mode_var,
            command=lambda mv=mval: set_preview_mode(mv),
        ).pack(side='left', padx=2)
    err_btn = ttk.Button(bt, text='View Errors…', command=show_scan_errors, state='disabled')
    err_btn.pack(side='left', padx=(6, 2))
    apply_btn = ttk.Button(actions, text='Apply Selected Cleanup…', command=do_apply, state='disabled')
    apply_btn.pack(side='left', padx=(8, 2))
    ttk.Button(actions, text='Close', command=_on_cleanup_close).pack(side='right')
    d._cleanup_hooks = {
        'dom_var': dom_var, 'scope': scope, 'do_scan': do_scan, 'do_apply': do_apply,
        'toggle_row': toggle_row, 'set_all_rows': set_all_rows, 'tv': tv,
        'status_lbl': status_lbl, 'apply_btn': apply_btn, 'err_btn': err_btn,
        'preview_btn': preview_btn, 'preview_selected': preview_selected,
        'preview_panel': preview_panel, 'toggle_preview_panel': toggle_preview_panel,
        'set_preview_mode': set_preview_mode, 'preview_mode_var': preview_mode_var,
        'refresh_preview_panel': refresh_preview_panel, 'panel_state': panel_state,
        'hover_ctrl': hover_ctrl, 'scan_state': scan_state,
    }
    d.bind('<Escape>', lambda e: _on_cleanup_close())


# ---- 10. Help Menu Guides, Diagnostics & About (Section 22)
HELP_TOPICS = {
    'Getting Started': (
        '1. Click Add Files or Add Folder to load EPUB, PDF, FB2, FB2.ZIP, FBZ, FB2.GZ, CBZ, or CBT files.\n'
        '2. Select a book on the left to inspect and edit its metadata on the right.\n'
        '3. All edits stay in memory until you click Save Current or Save All.\n'
        '4. Backups (.bak) are created automatically by default before overwriting.\n'
        '5. No online account or API configuration is required — all core features work offline.'
    ),
    'API Setup Guide': (
        'Configure online providers in Settings → Providers (or via the Setup Wizard):\n\n'
        '• Open Library: Works immediately with no API key or account. Usage limits apply.\n'
        '• Hardcover: Requires a personal API token from hardcover.app/account/api.\n'
        '• Google Books (optional): Requires a Google Cloud API key with Books API enabled '
        '(separate from unrelated Google AI or Gemini quotas).\n\n'
        'Click "Setup Guide" beside any provider in Settings → Providers for step-by-step instructions and direct links.'
    ),
    'Credential Security Guide': (
        'Four storage modes are available under Settings → Providers → Credential Security:\n\n'
        '• Session Only (default): Credentials remain in memory only and are cleared on exit.\n'
        '• Low Security — Plaintext: Saved unencrypted in credentials.json.\n'
        '• Medium Security — PIN: 4–12 ASCII digits (8–12 random digits recommended), encrypted with AES-256-GCM + Scrypt.\n'
        '• High Security — Password: 12+ character unique passphrase, encrypted with AES-256-GCM + Scrypt.\n\n'
        'Security levels are relative guidance, not guarantees. Local encryption protects credentials at rest on disk, '
        'not against malware or an attacker with access to the running, unlocked application.'
    ),
    'Genre Management Guide': (
        '• Click genre buttons to toggle selection (white = unselected, blue = selected, amber = online suggestion).\n'
        '• Type a custom genre below the buttons and press Enter to add it permanently to genres.json.\n'
        '• Use Alphabetical or Grouped view, star Favorites, and configure parent/subgenre hierarchies under Settings → Manage Genres.\n'
        '• Unmatched online subjects can be added to the catalog, mapped permanently to an existing genre, or ignored.\n'
        '• Existing EPUB subjects remain visible and selected as flat dc:subject elements.'
    ),
    'Metadata Lookup Guide': (
        '• Use Suggest Genres for subjects/genres, or Fetch Metadata to retrieve work & edition metadata.\n'
        '• Work metadata (genres, description, series) is separated from edition metadata (ISBN, publisher, date, language).\n'
        '• Edition-specific identifiers require verified edition evidence or manual approval in Review Online Changes.\n'
        '• Configure per-field policies (Keep, Fill if empty, Replace, Suggest only, Merge) in Settings → Metadata Lookup.'
    ),
    'Cover Browser Guide': (
        '• Click Find Covers to browse the original EPUB cover plus verified covers from enabled providers.\n'
        '• Filter by provider, language, edition text, or minimum width; navigate with Previous/Next or Left/Right keys.\n'
        '• All external cover URLs must use HTTPS and are validated for size, pixel count, and real image content before staging.'
    ),
    'Filename Template Reference': (
        'Supported placeholders:\n'
        '  {author} {author_sort} {title} {title_sort} {series} {series_index} {year} {publisher} {language} {isbn}\n\n'
        'Examples:\n  {author} - {title}\n  {author_sort} - {title}\n  {series} - {series_index} - {title}\n\n'
        'Optional automatic renaming on Save can be enabled in Settings → Filename (disabled by default). '
        'Illegal characters, Windows reserved names, and collisions are handled safely without overwriting other files.'
    ),
    'Batch Editing Guide': (
        'Use Batch Edit for sequential rule-based changes across selected or all loaded books:\n'
        'Set, Clear, Append, Prepend, Find/Replace, Regex, Trim, Change Case, Swap/Generate Author Sort, Copy Field, Add/Remove Tags.\n'
        'Always preview before applying. Changes are staged in memory and support Undo/Redo.'
    ),
    'Smart Batch Guide': (
        'Smart Batch Workflows combine ordered operations (cleanup, sort generation, language/genre normalization, '
        'HTML stripping, find/replace, online lookup, missing cover retrieval, filename preview, EPUB validation) '
        'into reusable JSON presets. Changes are staged in memory until Save.'
    ),
    'Metadata Audit Guide': (
        'Tools → Metadata Audit checks loaded books for optional missing metadata (genres, author sort, description, cover, etc.) '
        'separately from validity issues (invalid ISBN checksums, duplicate subjects, structural EPUB problems). '
        'Double-click any issue to filter the main book list.'
    ),
    'Keyboard Shortcuts': (
        'Windows / Linux (use Cmd instead of Ctrl on macOS where applicable):\n\n'
        '  Ctrl+O           Add EPUB files\n'
        '  Ctrl+S           Save Current\n'
        '  Ctrl+Shift+S     Save All\n'
        '  Ctrl+F           Focus book search\n'
        '  Ctrl+Z           Undo staged change\n'
        '  Ctrl+Shift+Z / Y Redo staged change\n'
        '  Ctrl+Left / Alt+Left   Previous book\n'
        '  Ctrl+Right / Alt+Right Next book\n'
        '  Escape           Close / cancel dialog'
    ),
    'Portable Mode Guide': (
        'To run in Portable Mode (storing all settings, genres, credentials, and cache beside the application):\n\n'
        '• Create an empty file named "portable.flag" next to the executable or main.py, OR\n'
        '• Launch with the "--portable" command-line argument.\n\n'
        'All data is stored in a writable "data/" folder beside the app. Existing per-user credentials are never copied automatically.'
    ),
}


def open_help_topic(app, topic):
    body = HELP_TOPICS.get(topic, '')
    d = _prep_dialog(app, f'Help — {topic}', 600, 400)
    txt = tk.Text(d, wrap='word', font='TkDefaultFont', padx=10, pady=10)
    txt.insert('1.0', body)
    txt.config(state='disabled')
    txt.pack(fill='both', expand=True)
    ttk.Button(d, text='Close', command=d.destroy).pack(pady=6)
    d.bind('<Escape>', lambda e: d.destroy())


_DEP_IMPORT_MAP = {
    'pillow': 'PIL',
}


def _dep_version(mod_name, import_name=None):
    try:
        import importlib.metadata
        return importlib.metadata.version(mod_name)
    except Exception:
        target = import_name or _DEP_IMPORT_MAP.get(str(mod_name).lower(), mod_name)
        try:
            m = __import__(target)
            return getattr(m, '__version__', 'installed')
        except Exception:
            return 'not installed'


def _open_folder_in_os(path):
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    if sys.platform == 'win32':
        os.startfile(str(p))
    elif sys.platform == 'darwin':
        subprocess.Popen(['open', str(p)])
    else:
        subprocess.Popen(['xdg-open', str(p)])


def build_diagnostic_report(app):
    """Build a privacy-safe diagnostic summary (zero credentials, zero personal book metadata)."""
    mode, _ = active_config_mode()
    cstats = app.cache.stats() if getattr(app, 'cache', None) else {}
    try:
        scaling = f'{float(app.tk.call("tk", "scaling")):.2f}'
    except Exception:
        scaling = 'unknown'
    osi = app_info.get_os_info()
    os_line = f'OS: {osi["summary"]}'
    if osi.get('build'):
        os_line += f' (build {osi["build"]})'
    os_line += f'  |  Arch: {osi["arch"]}'
    if osi.get('glibc'):
        os_line += f'  |  Libc: {osi["glibc"]}'
    if osi.get('wsl'):
        os_line += '  |  WSL: yes'
    try:
        tcl_patch = str(app.tk.call('info', 'patchlevel'))
    except Exception:
        tcl_patch = str(tk.TclVersion)
    try:
        tk_patch = str(app.tk.call('set', 'tk_patchLevel'))
    except Exception:
        tk_patch = str(tk.TkVersion)
    try:
        active_ttk = str(ttk.Style(app).theme_use())
    except Exception:
        active_ttk = 'unknown'
    try:
        import gui as _gui_mod
        ttk_parent = _gui_mod._THEME_PARENTS.get(active_ttk, 'unknown')
    except Exception:
        ttk_parent = 'unknown'
    lines = [
        f'{APP_NAME} {APP_VERSION}',
        f'Execution mode: {"Packaged executable" if getattr(sys, "frozen", False) else "Source"}  |  Config mode: {mode}',
        os_line,
        f'Python: {osi["python"]}  |  Tcl/Tk: {tcl_patch} / {tk_patch}',
        f'Display: {app.winfo_screenwidth()}x{app.winfo_screenheight()}  |  Tk scaling: {scaling}',
        f'Theme: {app._resolved_theme()} (pref={app.settings.get("theme", "system")}, ttk={active_ttk}, parent={ttk_parent})',
        'Dependencies: '
        f'lxml={_dep_version("lxml")}, Pillow={_dep_version("Pillow")}, '
        f'cryptography={_dep_version("cryptography")}, pypdf={_dep_version("pypdf")}, '
        f'truststore={_dep_version("truststore")}, certifi={_dep_version("certifi")}',
        f'TLS trust backend: {net_tls.tls_backend_summary()}',
        f'Session cache (RAM): {cstats.get("meta_entries", 0)} metadata, '
        f'{cstats.get("cover_files", 0)} covers ({cstats.get("cover_bytes", 0) / 1024:.0f} KB)',
        f'Credential mode: {app.cred_store.mode}  |  Locked: {app.cred_store.is_locked}',
        f'Supported formats: EPUB 2/3, PDF, FB2/ZIP/FBZ/GZ/BZ2/XZ, CBZ, CBT, CB7 (RO), CBR (RO)',
        f'Optional EPUBCheck configured: {"yes" if detect_epubcheck_jar(app.settings.get("epubcheck_jar", "")) else "no"}  |  '
        f'Java available: {probe_java_runtime(app.settings.get("java_path", ""))["status"]}',
        f'Loaded documents: {len(app.books)}  |  Modified: {sum(1 for b in app.books.values() if b.dirty)}',
        f'Log file active: {"yes" if app_logging.log_file_path() else "no"}',
        'Providers:',
    ]
    for pid in app.provider.order:
        lines.append(f'  • {PROVIDER_LABELS[pid]}: enabled={app.provider.enabled.get(pid)} status={app.provider.provider_status(pid)}')
    try:
        import archive_service
        ap = archive_service.probe_optional_archive_backend()
        if ap.get('available') == '1':
            lines.append(f'Optional archive backend (CB7/CBR): available ({ap.get("backend")} — {ap.get("version")})')
        else:
            lines.append(f'Optional archive backend (CB7/CBR): unavailable ({ap.get("note")})')
    except Exception as exc:
        lines.append(f'Optional archive backend (CB7/CBR): probe error ({type(exc).__name__})')
    return redact_secrets('\n'.join(lines), app.cred_store.all_secrets())


def open_diagnostics(app):
    report = build_diagnostic_report(app)
    d = _prep_dialog(app, 'Diagnostics (Credentials & Personal Data Redacted)', 680, 430)
    txt = tk.Text(d, wrap='word', font='TkDefaultFont', padx=8, pady=8)
    txt.insert('1.0', report)
    txt.config(state='disabled')
    txt.pack(fill='both', expand=True, padx=8, pady=(8, 4))

    def copy_diag():
        d.clipboard_clear()
        d.clipboard_append(report)
        app.status_var.set('Diagnostic information copied to clipboard.')
        messagebox.showinfo('Diagnostics', 'Diagnostic information copied to clipboard (no credentials or book data included).', parent=d)

    def open_logs():
        try:
            _open_folder_in_os(app_logging.log_dir())
        except Exception as e:
            messagebox.showerror('Log Folder', f'Could not open log folder:\n{e}', parent=d)

    bt = ttk.Frame(d)
    bt.pack(fill='x', padx=8, pady=(4, 8))
    ttk.Button(bt, text='Copy Diagnostic Information', command=copy_diag).pack(side='left', padx=2)
    ttk.Button(bt, text='Open Log Folder', command=open_logs).pack(side='left', padx=2)
    ttk.Button(bt, text='Close', command=d.destroy).pack(side='right')
    d.bind('<Escape>', lambda e: d.destroy())


def _open_bundled_doc(app, title, filename):
    d = _prep_dialog(app, title, 700, 480)
    candidates = [resource_base_dir() / filename, app_base_dir() / filename, Path(__file__).resolve().parent / filename]
    body = f'{filename} was not found alongside the application.'
    for p in candidates:
        if p.is_file():
            try:
                body = p.read_text('utf-8', errors='replace')
                break
            except OSError:
                pass
    txt = tk.Text(d, wrap='word', font='TkDefaultFont', padx=10, pady=10)
    txt.insert('1.0', body)
    txt.config(state='disabled')
    txt.pack(fill='both', expand=True, padx=8, pady=8)
    ttk.Button(d, text='Close', command=d.destroy).pack(pady=(0, 8))
    d.bind('<Escape>', lambda e: d.destroy())


def open_about(app):
    mode, cdir = active_config_mode()
    d = _prep_dialog(app, f'About {APP_NAME}', 540, 360)
    top = ttk.Frame(d)
    top.pack(fill='x', padx=14, pady=(14, 6))
    ico_holder = []
    png_candidates = [
        resource_base_dir() / 'assets' / 'app_icon.png',
        app_base_dir() / 'assets' / 'app_icon.png',
        Path(__file__).resolve().parent / 'assets' / 'app_icon.png',
    ]
    for p in png_candidates:
        if p.is_file():
            try:
                from PIL import Image
                from gui import make_tk_photo
                with Image.open(p) as raw_im:
                    if raw_im.width * raw_im.height > em.MAX_COVER_PIXELS:
                        raise em.EpubError('Cover exceeds safe pixel limit')
                    raw_im.load()
                    im = raw_im.copy()
                im.thumbnail((72, 72))
                ph = make_tk_photo(d, im)
                ico_holder.append(ph)
                lbl = ttk.Label(top, image=ph)
                lbl.image = ph
                lbl.pack(side='left', padx=(0, 12))
                break
            except Exception:
                pass
    hdr = ttk.Frame(top)
    hdr.pack(side='left', fill='x', expand=True)
    ttk.Label(hdr, text=APP_NAME, font=('TkDefaultFont', 13, 'bold')).pack(anchor='w')
    ttk.Label(hdr, text=f'Version {APP_VERSION}').pack(anchor='w', pady=(2, 0))
    ttk.Label(hdr, text=APP_DESCRIPTION, wraplength=390).pack(anchor='w', pady=(4, 0))

    osi = app_info.get_os_info()
    plat_extra = f' · build {osi["build"]}' if osi.get('build') else ''
    if osi.get('glibc'):
        plat_extra += f' · {osi["glibc"]}'
    if osi.get('wsl'):
        plat_extra += ' · WSL'
    info_txt = (
        f'Platform: {osi["summary"]} ({osi["arch"]}{plat_extra})\n'
        f'Runtime: Python {osi["python"]} · Tcl/Tk {tk.TclVersion}/{tk.TkVersion}\n'
        f'Configuration mode: {mode}\n'
        f'Configuration directory: {cdir}\n'
        f'License: {app_info.LICENSE_NAME}'
    )
    if app_info.COPYRIGHT:
        info_txt += f'\n{app_info.COPYRIGHT}'
    ttk.Label(d, text=info_txt, justify='left', wraplength=500).pack(anchor='w', padx=14, pady=8)

    links = ttk.Frame(d)
    links.pack(fill='x', padx=14, pady=2)
    if app_info.REPO_URL:
        ttk.Button(links, text='Repository', command=lambda: webbrowser.open(app_info.REPO_URL)).pack(side='left', padx=2)
    if app_info.RELEASES_URL:
        ttk.Button(links, text='Releases', command=lambda: webbrowser.open(app_info.RELEASES_URL)).pack(side='left', padx=2)
    ttk.Button(links, text='License', command=lambda: _open_bundled_doc(app, app_info.LICENSE_NAME, 'LICENSE')).pack(side='left', padx=2)
    ttk.Button(links, text='Privacy Notice', command=lambda: _open_bundled_doc(app, 'Privacy Notice', 'PRIVACY.md')).pack(side='left', padx=2)
    ttk.Button(links, text='Third-Party Notices', command=lambda: _open_bundled_doc(app, 'Third-Party Notices', 'THIRD_PARTY_NOTICES.md')).pack(side='left', padx=2)
    ttk.Button(links, text='Diagnostics…', command=lambda: open_diagnostics(app)).pack(side='left', padx=2)

    ttk.Button(d, text='Close', command=d.destroy).pack(pady=(12, 10))
    d.bind('<Escape>', lambda e: d.destroy())


def open_check_updates(app):
    """Optional, manual-only check against GitHub Releases API (never auto-downloads or executes)."""
    repo = (app_info.REPO_URL or '').strip().rstrip('/')
    m = re.match(r'^https://github\.com/([^/]+)/([^/]+)$', repo, re.I)
    if not m:
        messagebox.showinfo(
            'Check for Updates',
            f'Current version: {APP_VERSION}\n\n'
            'Automatic update checks are disabled and no GitHub repository URL is configured in this build.\n'
            'No network request was made.',
            parent=app,
        )
        return
    owner, name = m.group(1), m.group(2)
    api_url = f'https://api.github.com/repos/{owner}/{name}/releases'
    d = _prep_dialog(app, 'Check for Updates', 500, 220)
    lbl = ttk.Label(d, text=f'Checking GitHub Releases for {APP_NAME} (current: v{APP_VERSION})…', wraplength=460)
    lbl.pack(anchor='w', padx=14, pady=14)
    bt = ttk.Frame(d); bt.pack(fill='x', padx=14, pady=8)
    open_btn = ttk.Button(bt, text='Open Releases Page', state='disabled',
                          command=lambda: webbrowser.open(app_info.RELEASES_URL or (repo + '/releases')))
    open_btn.pack(side='left')
    ttk.Button(bt, text='Close', command=d.destroy).pack(side='right')
    d.bind('<Escape>', lambda e: d.destroy())

    def worker():
        try:
            req = urllib.request.Request(api_url, headers={'User-Agent': f'{app_info.APP_ID}/{APP_VERSION}',
                                                           'Accept': 'application/vnd.github+json'})
            with net_tls.build_https_opener().open(req, timeout=6) as resp:
                data = json.loads(resp.read(256 * 1024).decode('utf-8'))
            releases = [r for r in (data if isinstance(data, list) else []) if not r.get('draft')]
            if not releases:
                msg = f'No published releases found yet (current: v{APP_VERSION}).'
            else:
                # Pick highest SemVer tag
                best = None
                for r in releases:
                    tag = str(r.get('tag_name') or '').lstrip('vV')
                    try:
                        app_info.parse_semver(tag)
                    except ValueError:
                        continue
                    if best is None or app_info.compare_semver(tag, best[0]) > 0:
                        best = (tag, r)
                if best is None:
                    msg = f'Could not parse release tags (current: v{APP_VERSION}).'
                else:
                    tag, rel = best
                    cmp = app_info.compare_semver(tag, APP_VERSION)
                    pre = ' (prerelease)' if rel.get('prerelease') else ''
                    if cmp > 0:
                        msg = f'Update available: v{tag}{pre}\nCurrent version: v{APP_VERSION}\n\nClick "Open Releases Page" to review and download manually.'
                    else:
                        msg = f'You are up to date (current: v{APP_VERSION}, latest release: v{tag}{pre}).'
            app._post(lambda m_txt=msg: (lbl.config(text=m_txt), open_btn.config(state='normal')) if d.winfo_exists() else None)
        except Exception as e:
            if net_tls.is_tls_error(e):
                detail = net_tls.describe_tls_error(e)
                _LOG.warning('op=update_check category=tls detail=%s', detail)
                err_txt = f'Update check failed due to SSL/TLS certificate verification:\n{detail}'
            else:
                _LOG.warning('op=update_check category=network error=%s', type(e).__name__)
                err_txt = f'Update check failed (offline or network error: {type(e).__name__}).'
            app._post(lambda txt=err_txt: lbl.config(text=txt) if d.winfo_exists() else None)

    threading.Thread(target=worker, daemon=True).start()


def open_validate_documents(app, initial_scope=None, initial_engine=None):
    """Unified Validate Documents dialog supporting Native Document Audit and Official EPUBCheck."""
    import native_validation as nv

    if not app.books:
        messagebox.showinfo('Validate Documents', 'Load one or more documents first.', parent=app)
        return

    d = _prep_dialog(app, 'Validate Documents', 960, 620)
    d.minsize(720, 460)

    sel_books = app.selected_books() if hasattr(app, 'selected_books') else []
    default_scope = initial_scope or ('selected' if len(sel_books) > 1 else ('current' if app.cur else 'all'))
    scope_var = tk.StringVar(value=default_scope)
    engine_var = tk.StringVar(value=initial_engine or 'native')
    sev_filter_var = tk.StringVar(value='all')
    eng_filter_var = tk.StringVar(value='all')
    search_var = tk.StringVar(value='')
    group_var = tk.BooleanVar(value=False)

    state = {
        'run_id': 0,
        'cancel_event': None,
        'running': False,
        'report': None,
        'repair_counts': None,
        'sort_col': 'document',
        'sort_rev': False,
        'row_meta': {},
        'group_var': group_var,
        'summary_text': '',
    }

    ctrl = ttk.Frame(d)
    ctrl.pack(fill='x', padx=10, pady=(8, 4))
    ttk.Label(ctrl, text='Scope:').pack(side='left')
    for val, lbl in (('current', 'Current'), ('selected', 'Selected'), ('all', 'All loaded')):
        ttk.Radiobutton(ctrl, text=lbl, value=val, variable=scope_var).pack(side='left', padx=(4, 6))
    ttk.Separator(ctrl, orient='vertical').pack(side='left', fill='y', padx=8)
    ttk.Label(ctrl, text='Engine:').pack(side='left')
    for val, lbl in (('native', 'Native'), ('epubcheck', 'EPUBCheck (EPUB)'), ('both', 'Both (EPUB)')):
        ttk.Radiobutton(ctrl, text=lbl, value=val, variable=engine_var).pack(side='left', padx=(4, 6))

    jar_found = detect_epubcheck_jar(app.settings.get('epubcheck_jar', ''))
    avail_var = tk.StringVar()

    def _update_avail():
        jf = detect_epubcheck_jar(app.settings.get('epubcheck_jar', ''))
        jv = detect_java_executable(app.settings.get('java_path', ''))
        st_code, _det = _epubcheck_verified_status(app.settings)
        if st_code == 'verified' and jf and jv:
            avail_var.set('Validators: Native Document Audit (Ready)  |  Official EPUBCheck (Available and verified)')
        elif jf and jv:
            avail_var.set('Validators: Native Document Audit (Ready)  |  Official EPUBCheck (Configured — unverified)')
        elif jf:
            avail_var.set('Validators: Native Document Audit (Ready)  |  Official EPUBCheck (JAR found, Java missing)')
        elif st_code == 'failed':
            avail_var.set('Validators: Native Document Audit (Ready)  |  Official EPUBCheck (Failed — JAR path not found)')
        else:
            avail_var.set('Validators: Native Document Audit (Ready)  |  Official EPUBCheck (Not configured — optional)')

    _update_avail()
    avail_row = ttk.Frame(d)
    avail_row.pack(fill='x', padx=10, pady=(0, 2))
    ttk.Label(avail_row, textvariable=avail_var, style='Muted.TLabel').pack(side='left', fill='x', expand=True)
    ttk.Button(
        avail_row, text='Configure EPUBCheck…',
        command=lambda: (open_epubcheck_setup(app, parent=d).wait_window() if hasattr(d, 'wait_window') else None, _update_avail()),
    ).pack(side='right', padx=(4, 0))
    ttk.Button(
        avail_row, text='Repair EPUB…',
        command=lambda: __import__('workspace_dialogs').open_epub_repair_dialog(app, app.cur, parent=d) if app.cur else None,
    ).pack(side='right', padx=(4, 0))

    note_txt = nv.NATIVE_LIMITATIONS_NOTE
    ttk.Label(d, text=note_txt, wraplength=860, justify='left', foreground='#666666').pack(
        fill='x', padx=10, pady=(0, 4)
    )

    flt = ttk.Frame(d)
    flt.pack(fill='x', padx=10, pady=(0, 4))
    ttk.Label(flt, text='Severity:').pack(side='left')
    sev_cb = ttk.Combobox(
        flt, textvariable=sev_filter_var, state='readonly', width=12,
        values=('all', 'errors', 'warnings', 'advisories', 'status'),
    )
    sev_cb.pack(side='left', padx=(4, 10))
    ttk.Label(flt, text='Engine filter:').pack(side='left')
    eng_cb = ttk.Combobox(
        flt, textvariable=eng_filter_var, state='readonly', width=12,
        values=('all', 'native', 'epubcheck'),
    )
    eng_cb.pack(side='left', padx=(4, 10))
    ttk.Label(flt, text='Filter:').pack(side='left')
    search_ent = ttk.Entry(flt, textvariable=search_var, width=22)
    search_ent.pack(side='left', padx=(4, 10))
    group_cb = ttk.Checkbutton(flt, text='Group repeated findings', variable=group_var)
    group_cb.pack(side='left', padx=(2, 4))

    summary_box = ttk.LabelFrame(d, text='Validation Summary')
    summary_box.pack(fill='x', padx=10, pady=(0, 4))
    summary_var = tk.StringVar(value='Ready. Select scope and engine, then click Validate.')
    ttk.Label(summary_box, textvariable=summary_var, anchor='w', justify='left', wraplength=920).pack(
        fill='x', padx=8, pady=4
    )

    # Reserve action buttons BEFORE expandable panes (high-DPI / 1024x768 accessibility)
    bt = ttk.Frame(d)
    bt.pack(side='bottom', fill='x', padx=10, pady=(4, 8))
    close_btn = ttk.Button(bt, text='Close', command=d.destroy)
    close_btn.pack(side='right', padx=(4, 0))
    run_btn = ttk.Button(bt, text='Validate')
    run_btn.pack(side='left', padx=(0, 3))
    cancel_btn = ttk.Button(bt, text='Cancel', state='disabled')
    cancel_btn.pack(side='left', padx=3)
    copy_btn = ttk.Button(bt, text='Copy Report', state='disabled')
    copy_btn.pack(side='left', padx=3)
    exp_txt_btn = ttk.Button(bt, text='Export Text…', state='disabled')
    exp_txt_btn.pack(side='left', padx=3)
    exp_json_btn = ttk.Button(bt, text='Export JSON…', state='disabled')
    exp_json_btn.pack(side='left', padx=3)

    pw = ttk.PanedWindow(d, orient='vertical')
    pw.pack(fill='both', expand=True, padx=10, pady=2)

    top_pane = ttk.Frame(pw)
    cols = ('document', 'format', 'validator', 'status', 'severity', 'id', 'resource', 'message')
    tv = ttk.Treeview(top_pane, columns=cols, show='headings', height=12)
    col_cfg = [
        ('document', 'Document', 150),
        ('format', 'Format', 68),
        ('validator', 'Validator', 120),
        ('status', 'Status', 110),
        ('severity', 'Severity', 72),
        ('id', 'Diagnostic ID', 150),
        ('resource', 'Resource', 120),
        ('message', 'Message', 260),
    ]
    for cid, label, w in col_cfg:
        tv.heading(cid, text=label, command=lambda c=cid: _sort_by(c))
        tv.column(cid, width=w, minwidth=50)
    vsb = ttk.Scrollbar(top_pane, orient='vertical', command=tv.yview)
    hsb = ttk.Scrollbar(top_pane, orient='horizontal', command=tv.xview)
    tv.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
    tv.grid(row=0, column=0, sticky='nsew')
    vsb.grid(row=0, column=1, sticky='ns')
    hsb.grid(row=1, column=0, sticky='ew')
    top_pane.rowconfigure(0, weight=1)
    top_pane.columnconfigure(0, weight=1)
    pw.add(top_pane, weight=3)

    det_pane = ttk.LabelFrame(pw, text='Selected Finding / Outcome Details')
    det_txt = tk.Text(det_pane, height=6, wrap='word', font='TkDefaultFont', padx=6, pady=6)
    det_vsb = ttk.Scrollbar(det_pane, orient='vertical', command=det_txt.yview)
    det_txt.configure(yscrollcommand=det_vsb.set, state='disabled')
    det_txt.pack(side='left', fill='both', expand=True)
    det_vsb.pack(side='right', fill='y')
    pw.add(det_pane, weight=1)

    def _set_detail(text):
        det_txt.config(state='normal')
        det_txt.delete('1.0', 'end')
        det_txt.insert('1.0', text)
        det_txt.config(state='disabled')

    def _targets():
        sc = scope_var.get()
        if sc == 'current':
            return [app.cur] if app.cur is not None else []
        if sc == 'selected':
            s = app.selected_books() if hasattr(app, 'selected_books') else []
            return s or ([app.cur] if app.cur is not None else [])
        return [app.books[k] for k in app.book_order if k in app.books]

    def _render_rows(*_a):
        tv.delete(*tv.get_children())
        state['row_meta'].clear()
        rep = state['report']
        if rep is None:
            return
        sf = sev_filter_var.get()
        ef = eng_filter_var.get()
        q = search_var.get().strip().casefold()

        rows = []
        grouped = bool(group_var.get())
        for o in rep.outcomes:
            if ef != 'all' and o.engine != ef:
                continue
            val_lbl = f'{o.validator} {o.validator_version}'.strip()
            if not o.diagnostics or sf == 'status':
                row_tuple = (
                    o.document_name, o.format_label, val_lbl, o.status,
                    '—', '—', '', o.summary,
                )
                detail = (
                    f'Document: {o.document_name} ({o.format_label})\n'
                    f'Validator: {val_lbl}\n'
                    f'Status: {o.status} (complete={o.complete}, elapsed={o.elapsed_ms:.1f} ms)\n'
                    f'Counts: {o.errors} error(s), {o.warnings} warning(s), {o.advisories} advisory(s)\n'
                    f'Summary: {o.summary}\n'
                    + ('Limitations: ' + '; '.join(o.limitations) if o.limitations else '')
                )
                if sf in ('all', 'status'):
                    rows.append((row_tuple, detail))
            if sf != 'status':
                filtered_diags = []
                for diag in o.diagnostics:
                    if sf == 'errors' and diag.severity not in ('fatal', 'error'):
                        continue
                    if sf == 'warnings' and diag.severity != 'warning':
                        continue
                    if sf == 'advisories' and diag.kind != 'advisory':
                        continue
                    filtered_diags.append(diag)
                if grouped:
                    for grp in nv.group_validation_diagnostics(filtered_diags):
                        cnt = grp['count']
                        res_list = grp['resources']
                        if not res_list:
                            loc = ''
                        elif len(res_list) == 1:
                            loc = res_list[0]
                        else:
                            loc = f'{res_list[0]} (+{len(res_list) - 1} more)'
                        msg_disp = f'(×{cnt}) {grp["message"]}' if cnt > 1 else grp['message']
                        row_tuple = (
                            grp['document_name'], grp['format_label'], val_lbl, o.status,
                            grp['severity'], grp['id'], loc, msg_disp,
                        )
                        res_block = '\n'.join(f'  - {r}' for r in res_list[:50])
                        if len(res_list) > 50:
                            res_block += f'\n  ... and {len(res_list) - 50} more location(s)'
                        detail = (
                            f'Document: {grp["document_name"]} ({grp["format_label"]})\n'
                            f'Validator: {val_lbl} ({grp["engine"]})\n'
                            f'Status: {o.status}\n'
                            f'Diagnostic ID: {grp["id"]}  |  Severity: {grp["severity"]}  |  Kind: {grp["kind"]}  |  Occurrences: {cnt}\n'
                            f'Message: {grp["message"]}\n'
                            + (f'Specification: {grp["specification"]}\n' if grp['specification'] else '')
                            + (f'Suggestion: {grp["suggestion"]}\n' if grp['suggestion'] else '')
                            + (f'Affected locations ({len(res_list)}):\n{res_block}\n' if res_list else '')
                        )
                        rows.append((row_tuple, detail))
                else:
                    for diag in filtered_diags:
                        loc = diag.resource + (f':{diag.line}' if diag.line else '')
                        row_tuple = (
                            diag.document_name, diag.format_label, val_lbl, o.status,
                            diag.severity, diag.id, loc, diag.message,
                        )
                        detail = (
                            f'Document: {diag.document_name} ({diag.format_label})\n'
                            f'Validator: {val_lbl} ({diag.engine})\n'
                            f'Status: {o.status}\n'
                            f'Diagnostic ID: {diag.id}  |  Severity: {diag.severity}  |  Kind: {diag.kind}\n'
                            f'Resource: {loc or "(archive)"}\n'
                            f'Message: {diag.message}\n'
                            + (f'Specification: {diag.specification}\n' if diag.specification else '')
                            + (f'Suggestion: {diag.suggestion}\n' if diag.suggestion else '')
                        )
                        rows.append((row_tuple, detail))

        if q:
            rows = [r for r in rows if any(q in str(cell).casefold() for cell in r[0])]

        col_idx = cols.index(state['sort_col'])
        rows.sort(key=lambda r: str(r[0][col_idx]).casefold(), reverse=state['sort_rev'])

        for i, (vals, detail) in enumerate(rows):
            iid = f'v{i}'
            tv.insert('', 'end', iid=iid, values=vals)
            state['row_meta'][iid] = detail

    def _sort_by(col):
        if state['sort_col'] == col:
            state['sort_rev'] = not state['sort_rev']
        else:
            state['sort_col'] = col
            state['sort_rev'] = False
        _render_rows()

    def _on_select(_ev=None):
        sel = tv.selection()
        if not sel:
            return
        _set_detail(state['row_meta'].get(sel[0], ''))

    tv.bind('<<TreeviewSelect>>', _on_select)
    sev_cb.bind('<<ComboboxSelected>>', _render_rows)
    eng_cb.bind('<<ComboboxSelected>>', _render_rows)
    search_var.trace_add('write', _render_rows)
    group_var.trace_add('write', _render_rows)

    def _cancel():
        ev = state.get('cancel_event')
        if ev is not None:
            ev.set()
        summary_var.set('Cancelling validation…')

    def _start_validation():
        if state['running']:
            return
        targets = _targets()
        if not targets:
            messagebox.showinfo('Validate Documents', 'No documents match the selected scope.', parent=d)
            return
        eng = engine_var.get()
        jar = str(detect_epubcheck_jar(app.settings.get('epubcheck_jar', '')) or '')
        java_p = str(detect_java_executable(app.settings.get('java_path', '')) or 'java')

        snap_paths = [Path(b.path) for b in targets]
        state['run_id'] += 1
        rid = state['run_id']
        cev = threading.Event()
        state['cancel_event'] = cev
        state['running'] = True
        state['report'] = None
        tv.delete(*tv.get_children())
        _set_detail('')
        run_btn.config(state='disabled')
        cancel_btn.config(state='normal')
        copy_btn.config(state='disabled')
        exp_txt_btn.config(state='disabled')
        exp_json_btn.config(state='disabled')
        summary_var.set(f'Validating 0 of {len(snap_paths)} document(s)…')

        def _prog(done, total, doc_name):
            def _ui():
                if not app._ui_alive() or not d.winfo_exists() or state['run_id'] != rid:
                    return
                summary_var.set(f'Validating {done} of {total}: {doc_name}')
            app._post(_ui)

        def _worker():
            rep = nv.validate_documents(
                snap_paths,
                engine=eng,
                epubcheck_jar=jar,
                java_path=java_p,
                cancel_event=cev,
                progress_cb=_prog,
            )
            repair_counts: dict[str, int] = {}
            if not rep.cancelled:
                try:
                    import epub_repair as erep
                    for sp in snap_paths:
                        if cev.is_set():
                            break
                        if sp.suffix.lower() == '.epub' and sp.is_file():
                            try:
                                repair_counts[str(sp)] = len(erep.plan_epub_repairs(sp).proposals)
                            except Exception:
                                pass
                except Exception:
                    pass

            def _finish():
                if not app._ui_alive() or not d.winfo_exists() or state['run_id'] != rid:
                    return
                state['running'] = False
                state['report'] = rep
                state['repair_counts'] = repair_counts
                run_btn.config(state='normal')
                cancel_btn.config(state='disabled')
                copy_btn.config(state='normal')
                exp_txt_btn.config(state='normal')
                exp_json_btn.config(state='normal')
                sum_info = nv.summarize_validation_report(rep, safe_repair_counts=repair_counts)
                state['summary_text'] = sum_info['text']
                summary_var.set(sum_info['text'])
                _render_rows()
            app._post(_finish)

        threading.Thread(target=_worker, daemon=True).start()

    def _copy_report():
        rep = state['report']
        if rep is None:
            return
        d.clipboard_clear()
        d.clipboard_append(rep.to_text())
        app.status_var.set('Validation report copied to clipboard.')

    def _export(kind):
        rep = state['report']
        if rep is None:
            return
        ext = '.json' if kind == 'json' else '.txt'
        ft = [('JSON files', '*.json')] if kind == 'json' else [('Text files', '*.txt'), ('Markdown files', '*.md')]
        out = filedialog.asksaveasfilename(
            parent=d, title='Export Validation Report', defaultextension=ext, filetypes=ft,
            initialfile=f'validation_report{ext}',
        )
        if not out:
            return
        try:
            Path(out).write_text(rep.to_json() if kind == 'json' else rep.to_text(), 'utf-8')
            app.status_var.set(f'Validation report exported to {Path(out).name}.')
        except OSError as exc:
            messagebox.showerror('Export Validation Report', f'Could not save report:\n{exc}', parent=d)

    run_btn.config(command=_start_validation)
    cancel_btn.config(command=_cancel)
    copy_btn.config(command=_copy_report)
    exp_txt_btn.config(command=lambda: _export('text'))
    exp_json_btn.config(command=lambda: _export('json'))

    def _on_destroy(_ev=None):
        state['run_id'] += 1
        ev = state.get('cancel_event')
        if ev is not None:
            ev.set()

    d.bind('<Destroy>', lambda e: _on_destroy() if e.widget is d else None)
    d.bind('<Escape>', lambda e: d.destroy())
    d._validate_state = state
    d._start_validation = _start_validation
    return d


def open_normalize_metadata(app, initial_scope=None, initial_profile=None):
    """Transaction-safe Normalize Metadata dialog staging approved proposals into memory only."""
    import normalization as nm
    from metadata_normalizer.profiles import ADVANCED, STANDARD

    if not app.books:
        messagebox.showinfo('Normalize Metadata', 'Load one or more documents first.', parent=app)
        return

    d = _prep_dialog(app, 'Normalize Metadata (Staged Preview)', 1000, 640)
    d.minsize(740, 480)

    sel_books = app.selected_books() if hasattr(app, 'selected_books') else []
    default_scope = initial_scope or ('selected' if len(sel_books) > 1 else ('current' if app.cur else 'all'))
    scope_var = tk.StringVar(value=default_scope)
    prof_var = tk.StringVar(value=initial_profile or app.settings.get('normalization_profile', 'standard'))
    use_aliases_var = tk.BooleanVar(value=bool(app.settings.get('normalization_use_genre_aliases', True)))
    custom_rules = list(app.settings.get('normalization_custom_rules') or STANDARD)

    state = {
        'plans': [],
        'selected': {},       # (book_key, proposal_id) -> bool
        'prop_map': {},       # iid -> (plan, proposal)
        'book_map': {},       # book_key -> Book
        'custom_rules': custom_rules,
    }

    ctrl = ttk.Frame(d)
    ctrl.pack(fill='x', padx=10, pady=(8, 4))
    ttk.Label(ctrl, text='Scope:').pack(side='left')
    for val, lbl in (('current', 'Current'), ('selected', 'Selected'), ('all', 'All loaded')):
        ttk.Radiobutton(ctrl, text=lbl, value=val, variable=scope_var).pack(side='left', padx=(4, 6))
    ttk.Separator(ctrl, orient='vertical').pack(side='left', fill='y', padx=8)
    ttk.Label(ctrl, text='Profile:').pack(side='left')
    prof_cb = ttk.Combobox(
        ctrl, textvariable=prof_var, state='readonly', width=14,
        values=nm.PROFILE_NAMES,
    )
    prof_cb.pack(side='left', padx=(4, 6))

    def _edit_custom_rules():
        cd = _prep_dialog(app, 'Custom Normalization Rules', 520, 460, modal=True)
        ttk.Label(cd, text='Select rules enabled for the Custom profile:').pack(anchor='w', padx=10, pady=(8, 4))
        bt_c = ttk.Frame(cd)
        bt_c.pack(side='bottom', fill='x', padx=10, pady=(4, 8))
        box = ttk.Frame(cd)
        box.pack(fill='both', expand=True, padx=10, pady=4)
        canvas = tk.Canvas(box, highlightthickness=0)
        sb = ttk.Scrollbar(box, orient='vertical', command=canvas.yview)
        inner = ttk.Frame(canvas)
        inner.bind('<Configure>', lambda e: canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.create_window((0, 0), window=inner, anchor='nw')
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side='left', fill='both', expand=True)
        sb.pack(side='right', fill='y')
        vars_map = {}
        active = set(state['custom_rules'])
        for r_id in ADVANCED:
            v = tk.BooleanVar(value=(r_id in active))
            vars_map[r_id] = v
            ttk.Checkbutton(inner, text=r_id, variable=v).pack(anchor='w', padx=4, pady=1)

        def _save_rules():
            chosen = [r for r in ADVANCED if vars_map[r].get()]
            if not chosen:
                messagebox.showwarning('Custom Rules', 'Select at least one rule.', parent=cd)
                return
            state['custom_rules'] = chosen
            app.settings['normalization_custom_rules'] = list(chosen)
            save_settings(app.settings)
            prof_var.set('custom')
            _invalidate_plans('Custom rules changed — click Analyze to refresh proposals.')
            cd.destroy()

        ttk.Button(bt_c, text='Save Rules', command=_save_rules).pack(side='left', padx=2)
        ttk.Button(bt_c, text='Cancel', command=cd.destroy).pack(side='right', padx=2)

    custom_btn = ttk.Button(ctrl, text='Custom Rules…', command=_edit_custom_rules)
    custom_btn.pack(side='left', padx=4)
    ttk.Checkbutton(ctrl, text='Use genre catalog aliases (read-only)', variable=use_aliases_var).pack(side='left', padx=(8, 4))

    ttk.Label(
        d,
        text='Approved changes are staged in memory only (never written directly to disk). '
             'Use Review Changes… and Save / Save All to persist via the shared transaction protocol. '
             'Ambiguous and review-required proposals are unchecked by default.',
        wraplength=860, justify='left', foreground='#666666',
    ).pack(fill='x', padx=10, pady=(0, 4))

    sel_bar = ttk.Frame(d)
    sel_bar.pack(fill='x', padx=10, pady=(0, 2))
    sel_safe_btn = ttk.Button(sel_bar, text='Select Low-Risk Only')
    sel_safe_btn.pack(side='left', padx=(0, 4))
    sel_all_btn = ttk.Button(sel_bar, text='Select All (Non-Conflicting)')
    sel_all_btn.pack(side='left', padx=4)
    desel_btn = ttk.Button(sel_bar, text='Deselect All')
    desel_btn.pack(side='left', padx=4)
    summary_var = tk.StringVar(value='Click Analyze to scan metadata and generate proposals.')
    ttk.Label(d, textvariable=summary_var, anchor='w').pack(fill='x', padx=10, pady=(0, 4))

    # Reserve action bar BEFORE expandable results pane (high-DPI / 1024x768)
    bt = ttk.Frame(d)
    bt.pack(side='bottom', fill='x', padx=10, pady=(4, 8))
    close_btn = ttk.Button(bt, text='Close', command=d.destroy)
    close_btn.pack(side='right', padx=(4, 0))
    analyze_btn = ttk.Button(bt, text='Analyze')
    analyze_btn.pack(side='left', padx=(0, 4))
    apply_btn = ttk.Button(bt, text='Apply Approved to Staged', state='disabled')
    apply_btn.pack(side='left', padx=4)
    review_btn = ttk.Button(bt, text='Review Changes…', command=lambda: open_review_all_changes(app))
    review_btn.pack(side='left', padx=4)

    pw = ttk.PanedWindow(d, orient='vertical')
    pw.pack(fill='both', expand=True, padx=10, pady=2)

    top_pane = ttk.Frame(pw)
    cols = ('sel', 'document', 'field', 'original', 'proposed', 'rule', 'risk', 'review', 'explanation')
    tv = ttk.Treeview(top_pane, columns=cols, show='headings', height=12)
    for cid, lbl, w in (
        ('sel', 'Apply', 48),
        ('document', 'Document', 135),
        ('field', 'Field', 95),
        ('original', 'Original', 145),
        ('proposed', 'Proposed', 145),
        ('rule', 'Rule ID', 110),
        ('risk', 'Risk', 75),
        ('review', 'Review', 60),
        ('explanation', 'Explanation', 200),
    ):
        tv.heading(cid, text=lbl)
        tv.column(cid, width=w, minwidth=44)
    vsb = ttk.Scrollbar(top_pane, orient='vertical', command=tv.yview)
    hsb = ttk.Scrollbar(top_pane, orient='horizontal', command=tv.xview)
    tv.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
    tv.grid(row=0, column=0, sticky='nsew')
    vsb.grid(row=0, column=1, sticky='ns')
    hsb.grid(row=1, column=0, sticky='ew')
    top_pane.rowconfigure(0, weight=1)
    top_pane.columnconfigure(0, weight=1)
    pw.add(top_pane, weight=3)

    det_pane = ttk.LabelFrame(pw, text='Selected Proposal / Advisory Observations')
    det_txt = tk.Text(det_pane, height=6, wrap='word', font='TkDefaultFont', padx=6, pady=6)
    det_vsb = ttk.Scrollbar(det_pane, orient='vertical', command=det_txt.yview)
    det_txt.configure(yscrollcommand=det_vsb.set, state='disabled')
    det_txt.pack(side='left', fill='both', expand=True)
    det_vsb.pack(side='right', fill='y')
    pw.add(det_pane, weight=1)

    def _set_detail(text):
        det_txt.config(state='normal')
        det_txt.delete('1.0', 'end')
        det_txt.insert('1.0', text)
        det_txt.config(state='disabled')

    def _targets():
        sc = scope_var.get()
        if sc == 'current':
            return [app.cur] if app.cur is not None else []
        if sc == 'selected':
            s = app.selected_books() if hasattr(app, 'selected_books') else []
            return s or ([app.cur] if app.cur is not None else [])
        return [app.books[k] for k in app.book_order if k in app.books]

    def _refresh_counts():
        n_sel = sum(1 for v in state['selected'].values() if v)
        n_tot = len(state['prop_map'])
        n_obs = sum(len(pl.findings) for pl in state['plans'])
        summary_var.set(f'{n_tot} proposal(s) ({n_sel} selected), {n_obs} observation(s) across {len(state["plans"])} document(s).')
        apply_btn.config(state=('normal' if n_sel > 0 else 'disabled'))

    def _conflicts_for(plan, pid):
        out = set()
        for grp in plan.conflicts:
            if pid in grp:
                out.update(grp)
        out.discard(pid)
        return out

    def _toggle_iid(iid):
        entry = state['prop_map'].get(iid)
        if not entry:
            return
        plan, prop = entry
        key = (plan.book_key, prop.id)
        new_val = not state['selected'].get(key, False)
        if new_val:
            # Prevent selecting conflicting proposals for the same field path
            for other_id in _conflicts_for(plan, prop.id):
                okey = (plan.book_key, other_id)
                if state['selected'].get(okey):
                    state['selected'][okey] = False
                    for oiid, (opl, oprop) in state['prop_map'].items():
                        if opl.book_key == plan.book_key and oprop.id == other_id:
                            tv.set(oiid, 'sel', '☐')
        state['selected'][key] = new_val
        tv.set(iid, 'sel', '✓' if new_val else '☐')
        _refresh_counts()

    def _on_click(ev):
        iid = tv.identify_row(ev.y)
        if iid:
            _toggle_iid(iid)

    def _on_select(_ev=None):
        sel = tv.selection()
        if not sel:
            return
        entry = state['prop_map'].get(sel[0])
        if not entry:
            return
        plan, prop = entry
        cfl = _conflicts_for(plan, prop.id)
        lines = [
            f'Document: {plan.document_name} ({plan.format_token})  |  Profile: {plan.profile_name}',
            f'Field: {nm.format_field_path(prop.field)}  |  Rule: {prop.rule_id}',
            f'Risk: {prop.risk}  |  Explicit Review Required: {"Yes" if prop.review_required else "No"}',
            f'Original: {prop.original!r}',
            f'Proposed: {prop.proposed!r}',
            f'Explanation: {prop.explanation}',
        ]
        if prop.warning:
            lines.append(f'Warning: {prop.warning}')
        if cfl:
            lines.append(f'Conflict: Mutually exclusive with {len(cfl)} other proposal(s) for this field.')
        _set_detail('\n'.join(lines))

    tv.bind('<ButtonRelease-1>', _on_click)
    tv.bind('<space>', lambda e: [_toggle_iid(i) for i in tv.selection()])
    tv.bind('<<TreeviewSelect>>', _on_select)

    def _select_mode(mode):
        used_conflicts = set()
        for iid, (plan, prop) in state['prop_map'].items():
            key = (plan.book_key, prop.id)
            if mode == 'none':
                pick = False
            elif mode == 'safe':
                pick = (prop.risk == 'low' and not prop.review_required)
            else:
                pick = True
            if pick:
                cfl = _conflicts_for(plan, prop.id)
                if any((plan.book_key, cid) in used_conflicts for cid in cfl):
                    pick = False
                else:
                    used_conflicts.add(key)
            state['selected'][key] = pick
            tv.set(iid, 'sel', '✓' if pick else '☐')
        _refresh_counts()

    def _current_context():
        return (
            scope_var.get(),
            prof_var.get(),
            bool(use_aliases_var.get()),
            tuple(state['custom_rules']),
        )

    def _invalidate_plans(reason='Context changed — click Analyze to refresh proposals.'):
        if not state['plans'] and not state['prop_map']:
            return
        state['plans'] = []
        state['book_map'] = {}
        state['selected'].clear()
        state['prop_map'].clear()
        state['context'] = None
        tv.delete(*tv.get_children())
        _set_detail('')
        summary_var.set(reason)
        apply_btn.config(state='disabled')

    scope_var.trace_add('write', lambda *_: _invalidate_plans('Scope changed — click Analyze to refresh proposals.'))
    prof_var.trace_add('write', lambda *_: _invalidate_plans('Profile changed — click Analyze to refresh proposals.'))
    use_aliases_var.trace_add('write', lambda *_: _invalidate_plans('Genre alias setting changed — click Analyze to refresh proposals.'))

    def _analyze():
        targets = _targets()
        if not targets:
            messagebox.showinfo('Normalize Metadata', 'No documents match the selected scope.', parent=d)
            return
        app.settings['normalization_profile'] = prof_var.get()
        app.settings['normalization_use_genre_aliases'] = bool(use_aliases_var.get())
        save_settings(app.settings)

        plans = nm.analyze_books(
            targets,
            app.settings,
            catalog=app.catalog if use_aliases_var.get() else None,
            profile_name=prof_var.get(),
            custom_rules=state['custom_rules'],
        )
        state['plans'] = plans
        state['context'] = _current_context()
        state['book_map'] = {str(b.path): b for b in targets}
        state['selected'].clear()
        state['prop_map'].clear()
        tv.delete(*tv.get_children())

        idx = 0
        obs_lines = []
        for plan in plans:
            if plan.error:
                obs_lines.append(f'[ERROR] {plan.document_name}: {plan.error}')
                continue
            for f in plan.findings:
                obs_lines.append(f'[{f.risk}] {plan.document_name} {nm.format_field_path(f.field)} ({f.rule_id}): {f.explanation}')
            used_cfl = set()
            for prop in plan.proposals:
                # Default-select ONLY low-risk non-conflicting proposals; never auto-select ambiguous/review
                auto_pick = (prop.risk == 'low' and not prop.review_required)
                if auto_pick:
                    cfl = _conflicts_for(plan, prop.id)
                    if any((plan.book_key, cid) in used_cfl for cid in cfl):
                        auto_pick = False
                    else:
                        used_cfl.add((plan.book_key, prop.id))
                iid = f'p{idx}'
                idx += 1
                state['selected'][(plan.book_key, prop.id)] = auto_pick
                state['prop_map'][iid] = (plan, prop)
                tv.insert(
                    '', 'end', iid=iid,
                    values=(
                        '✓' if auto_pick else '☐',
                        plan.document_name,
                        nm.format_field_path(prop.field),
                        '' if prop.original is None else str(prop.original),
                        str(prop.proposed),
                        prop.rule_id,
                        prop.risk,
                        'Yes' if prop.review_required else 'No',
                        prop.explanation,
                    ),
                )
        _set_detail('\n'.join(obs_lines) if obs_lines else 'No advisory observations.')
        _refresh_counts()

    def _apply():
        if state.get('context') != _current_context():
            _invalidate_plans('Normalization settings changed — click Analyze to refresh proposals.')
            messagebox.showwarning(
                'Normalize Metadata',
                'Normalization scope, profile, rules, or alias settings changed since analysis.\n'
                'Click Analyze to generate fresh proposals before applying.',
                parent=d,
            )
            return
        by_book = {}
        needs_review_count = 0
        for iid, (plan, prop) in state['prop_map'].items():
            if state['selected'].get((plan.book_key, prop.id)):
                by_book.setdefault(plan.book_key, (plan, []))[1].append(prop.id)
                if prop.review_required:
                    needs_review_count += 1
        if not by_book:
            return
        if needs_review_count:
            ok = messagebox.askyesno(
                'Confirm Review-Required Changes',
                f'{needs_review_count} selected proposal(s) require explicit review (ambiguous or editorial).\n'
                'Apply approved proposals to staged in-memory metadata?\n'
                '(Nothing is written to disk until you click Save / Save All.)',
                parent=d,
            )
            if not ok:
                return

        affected_books = [state['book_map'][k] for k in by_book if k in state['book_map']]
        before_snap = app.history.snapshot(affected_books)
        applied_books = 0
        applied_fields = 0
        errors = []
        for bkey, (plan, pids) in by_book.items():
            book = state['book_map'].get(bkey)
            if book is None or book not in app.books.values():
                errors.append(f'{plan.document_name}: document is no longer loaded.')
                continue
            try:
                changed = nm.apply_approved_proposals(
                    book, plan, pids,
                    reviewed=True,
                    current_catalog=app.catalog if plan.catalog_digest else None,
                )
                if changed:
                    applied_books += 1
                    applied_fields += len(changed)
                    app.refresh_row(book)
            except Exception as exc:
                errors.append(f'{plan.document_name}: {exc}')

        if applied_fields:
            app.history.push(
                f'Normalize metadata ({prof_var.get()})',
                before_snap,
                app.history.snapshot(affected_books),
            )
            if app.cur in affected_books:
                app.populate(app.cur)
            app.status_var.set(
                f'Staged {applied_fields} normalized field(s) across {applied_books} document(s). Save to write to disk.'
            )
        if errors:
            messagebox.showwarning(
                'Normalize Metadata',
                'Some documents could not be updated (re-analyze to refresh):\n\n' + '\n'.join(errors),
                parent=d,
            )
        elif applied_fields:
            messagebox.showinfo(
                'Normalize Metadata',
                f'Applied {applied_fields} normalized field change(s) to staged metadata across {applied_books} document(s).\n'
                'Use Review Changes… and Save / Save All to persist.',
                parent=d,
            )
        _analyze()

    analyze_btn.config(command=_analyze)
    apply_btn.config(command=_apply)
    sel_safe_btn.config(command=lambda: _select_mode('safe'))
    sel_all_btn.config(command=lambda: _select_mode('all'))
    desel_btn.config(command=lambda: _select_mode('none'))
    d.bind('<Escape>', lambda e: d.destroy())
    d._norm_state = state
    d._analyze = _analyze
    d._apply = _apply
    return d


def open_collection_consistency(app):
    """Non-blocking Collection Consistency Analysis dialog (review-only suggestions, never auto-merges)."""
    import normalization as nm

    if not app.books:
        messagebox.showinfo('Collection Consistency', 'Load one or more documents first.', parent=app)
        return

    d = _prep_dialog(app, 'Collection Consistency Analysis (Review Only)', 920, 580)
    d.minsize(700, 440)

    state = {'run_id': 0, 'cancel_event': None, 'running': False, 'report': None, 'obs_map': {}}

    ttk.Label(
        d,
        text='Identifies spelling/case variants across authors, publishers, genres, and series, missing sort keys '
             '(where supported), duplicate identifiers, and conflicting titles sharing an identifier. '
             'Similarity groupings are review suggestions only — distinct works or people are never merged automatically.',
        wraplength=860, justify='left', foreground='#666666',
    ).pack(fill='x', padx=10, pady=(8, 4))

    hdr_bar = ttk.Frame(d)
    hdr_bar.pack(fill='x', padx=10, pady=(0, 4))
    summary_var = tk.StringVar(value=f'Ready to analyze {len(app.books)} loaded document(s).')
    ttk.Label(hdr_bar, textvariable=summary_var, anchor='w').pack(side='left', fill='x', expand=True)
    ttk.Button(hdr_bar, text='Detect Duplicates…', command=lambda: open_duplicates_dialog(app)).pack(side='right', padx=(4, 0))
    ttk.Button(hdr_bar, text='Metadata Audit…', command=lambda: open_audit_dialog(app)).pack(side='right', padx=4)

    # Reserve action bar BEFORE expandable pane (high-DPI / 1024x768)
    bt = ttk.Frame(d)
    bt.pack(side='bottom', fill='x', padx=10, pady=(4, 8))
    ttk.Button(bt, text='Close', command=d.destroy).pack(side='right', padx=(4, 0))
    run_btn = ttk.Button(bt, text='Analyze')
    run_btn.pack(side='left', padx=(0, 4))
    cancel_btn = ttk.Button(bt, text='Cancel', state='disabled')
    cancel_btn.pack(side='left', padx=4)
    copy_btn = ttk.Button(bt, text='Copy Report', state='disabled')
    copy_btn.pack(side='left', padx=4)
    exp_btn = ttk.Button(bt, text='Export JSON…', state='disabled')
    exp_btn.pack(side='left', padx=4)

    pw = ttk.PanedWindow(d, orient='vertical')
    pw.pack(fill='both', expand=True, padx=10, pady=2)

    top_pane = ttk.Frame(pw)
    cols = ('rule', 'field', 'count', 'examples', 'explanation')
    tv = ttk.Treeview(top_pane, columns=cols, show='headings', height=11)
    for cid, lbl, w in (
        ('rule', 'Rule ID', 145),
        ('field', 'Field', 95),
        ('count', 'Documents', 80),
        ('examples', 'Examples / Variants', 260),
        ('explanation', 'Explanation', 280),
    ):
        tv.heading(cid, text=lbl)
        tv.column(cid, width=w, minwidth=50)
    vsb = ttk.Scrollbar(top_pane, orient='vertical', command=tv.yview)
    hsb = ttk.Scrollbar(top_pane, orient='horizontal', command=tv.xview)
    tv.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
    tv.grid(row=0, column=0, sticky='nsew')
    vsb.grid(row=0, column=1, sticky='ns')
    hsb.grid(row=1, column=0, sticky='ew')
    top_pane.rowconfigure(0, weight=1)
    top_pane.columnconfigure(0, weight=1)
    pw.add(top_pane, weight=3)

    det_pane = ttk.LabelFrame(pw, text='Selected Consistency Group')
    det_txt = tk.Text(det_pane, height=6, wrap='word', font='TkDefaultFont', padx=6, pady=6)
    det_vsb = ttk.Scrollbar(det_pane, orient='vertical', command=det_txt.yview)
    det_txt.configure(yscrollcommand=det_vsb.set, state='disabled')
    det_txt.pack(side='left', fill='both', expand=True)
    det_vsb.pack(side='right', fill='y')
    pw.add(det_pane, weight=1)

    def _set_detail(text):
        det_txt.config(state='normal')
        det_txt.delete('1.0', 'end')
        det_txt.insert('1.0', text)
        det_txt.config(state='disabled')

    def _on_select(_ev=None):
        sel = tv.selection()
        if not sel:
            return
        obs = state['obs_map'].get(sel[0])
        if obs is None:
            return
        tot = obs.total_count or len(obs.document_names)
        om_note = f' (showing {len(obs.document_names)}, {obs.omitted_count} omitted)' if obs.omitted_count else ''
        lines = [
            f'Rule: {obs.rule_id}  |  Field: {obs.field}',
            f'Explanation: {obs.explanation}',
            f'Examples: {", ".join(obs.examples) if obs.examples else "(none)"}',
            f'Affected Documents ({tot}{om_note}):',
            *[f'  • {name}' for name in obs.document_names],
        ]
        _set_detail('\n'.join(lines))

    tv.bind('<<TreeviewSelect>>', _on_select)

    def _cancel():
        ev = state.get('cancel_event')
        if ev is not None:
            ev.set()
        summary_var.set('Cancelling collection analysis…')

    def _start():
        if state['running']:
            return
        books_snap = [app.books[k] for k in app.book_order if k in app.books]
        if not books_snap:
            return
        # Take only lightweight shallow field/info snapshots on GUI thread so heavy preparation runs off-thread
        raw_snaps = []
        for b in books_snap:
            raw_snaps.append(
                type(
                    '_BookSnap',
                    (),
                    {
                        'path': b.path,
                        'format_id': getattr(b, 'format_id', 'epub'),
                        'version': getattr(b, 'version', '3.0'),
                        'capabilities': getattr(b, 'capabilities', None),
                        'fields': copy.deepcopy(getattr(b, 'fields', {})),
                        'info': dict(getattr(b, 'info', {}) or {}),
                        '_orig_genres': tuple(getattr(b, '_orig_genres', ())),
                        '_orig_keywords': tuple(getattr(b, '_orig_keywords', ())),
                    },
                )()
            )

        state['run_id'] += 1
        rid = state['run_id']
        cev = threading.Event()
        state['cancel_event'] = cev
        state['running'] = True
        state['report'] = None
        tv.delete(*tv.get_children())
        state['obs_map'].clear()
        _set_detail('')
        run_btn.config(state='disabled')
        cancel_btn.config(state='normal')
        copy_btn.config(state='disabled')
        exp_btn.config(state='disabled')
        summary_var.set(f'Analyzing 0 of {len(raw_snaps)} document(s)…')

        def _prog(done, total):
            def _ui():
                if not app._ui_alive() or not d.winfo_exists() or state['run_id'] != rid:
                    return
                summary_var.set(f'Analyzing {done} of {total} document(s)…')
            app._post(_ui)

        def _worker():
            rep = None
            err_msg = None
            try:
                rep = nm.analyze_collection_books(
                    raw_snaps,
                    cancel_event=cev,
                    progress_cb=_prog,
                )
            except Exception as exc:
                err_msg = f'{type(exc).__name__}: {exc}'

            def _finish():
                if not app._ui_alive() or not d.winfo_exists() or state['run_id'] != rid:
                    return
                state['running'] = False
                run_btn.config(state='normal')
                cancel_btn.config(state='disabled')
                if err_msg is not None or rep is None:
                    state['report'] = None
                    copy_btn.config(state='disabled')
                    exp_btn.config(state='disabled')
                    summary_var.set(f'Collection analysis failed: {err_msg or "unknown error"}')
                    _set_detail(f'Error during collection analysis:\n{err_msg or "unknown error"}')
                    return
                state['report'] = rep
                copy_btn.config(state='normal')
                exp_btn.config(state='normal')
                summary_var.set(
                    f'Done ({rep.elapsed_ms:.0f} ms) — Scanned {rep.scanned} document(s), '
                    f'{len(rep.observations)} consistency observation(s)'
                    + (' [CANCELLED]' if rep.cancelled else (f' [INCOMPLETE: {rep.reason}]' if not rep.complete else ''))
                )
                for i, obs in enumerate(rep.observations):
                    iid = f'c{i}'
                    state['obs_map'][iid] = obs
                    tot = obs.total_count or len(obs.document_names)
                    cnt_lbl = f'{tot} (+{obs.omitted_count} omitted)' if obs.omitted_count else str(tot)
                    tv.insert(
                        '', 'end', iid=iid,
                        values=(
                            obs.rule_id,
                            obs.field,
                            cnt_lbl,
                            ', '.join(obs.examples),
                            obs.explanation,
                        ),
                    )
            app._post(_finish)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_destroy(_ev=None):
        state['run_id'] += 1
        ev = state.get('cancel_event')
        if ev is not None:
            ev.set()

    d.bind('<Destroy>', _on_destroy, add='+')

    def _copy():
        rep = state['report']
        if rep is None:
            return
        d.clipboard_clear()
        d.clipboard_append(rep.to_text())
        app.status_var.set('Collection consistency report copied to clipboard.')

    def _export_json():
        rep = state['report']
        if rep is None:
            return
        out = filedialog.asksaveasfilename(
            parent=d, title='Export Collection Consistency Report',
            defaultextension='.json', filetypes=[('JSON files', '*.json')],
            initialfile='collection_consistency.json',
        )
        if not out:
            return
        try:
            Path(out).write_text(rep.to_json(), 'utf-8')
            app.status_var.set(f'Collection report exported to {Path(out).name}.')
        except OSError as exc:
            messagebox.showerror('Export Report', f'Could not save report:\n{exc}', parent=d)

    run_btn.config(command=_start)
    cancel_btn.config(command=_cancel)
    copy_btn.config(command=_copy)
    exp_btn.config(command=_export_json)

    def _on_destroy(_ev=None):
        state['run_id'] += 1
        ev = state.get('cancel_event')
        if ev is not None:
            ev.set()

    d.bind('<Destroy>', lambda e: _on_destroy() if e.widget is d else None)
    d.bind('<Escape>', lambda e: d.destroy())
    d._col_state = state
    d._start = _start
    return d


# ---- Lossless Comic Archive Conversion & Save As Dialog (Milestone 1)
def open_convert_archive_dialog(app, initial_books=None, save_as_mode=False):
    """Open the lossless comic archive conversion dialog (CBZ / CBT targets only)."""
    import archive_service

    title = 'Save As (Convert Comic Archive Copy)' if save_as_mode else 'Convert Comic Archive (CBZ / CBT)'
    d = _prep_dialog(app, title, 780, 520)
    d.minsize(640, 420)

    def _convertible_books(scope_val):
        if initial_books is not None and scope_val == 'initial':
            raw = list(initial_books)
        elif scope_val == 'current':
            raw = [app.cur] if app.cur else []
        elif scope_val == 'selected':
            sel_ids = app.tree.selection()
            raw = [app.books[i] for i in sel_ids if i in app.books]
        else:
            raw = list(app.books.values())
        return [b for b in raw if getattr(b, 'format_id', '') in ('cbz', 'cbt', 'cb7', 'cbr')]

    default_scope = 'current' if save_as_mode else ('selected' if len(app.tree.selection()) > 1 else 'current')
    scope_var = tk.StringVar(value=default_scope)
    target_var = tk.StringVar(value='cbz')
    dest_var = tk.StringVar(value='')
    overwrite_var = tk.BooleanVar(value=False)
    backup_var = tk.BooleanVar(value=True)
    add_loaded_var = tk.BooleanVar(value=True)

    cur_books = _convertible_books(default_scope)
    if save_as_mode and cur_books:
        src0 = cur_books[0].path
        ext0 = '.cbz' if target_var.get() == 'cbz' else '.cbt'
        cand0 = src0.with_suffix(ext0)
        if cand0.resolve() == src0.resolve():
            cand0 = src0.with_name(f'{src0.stem}_converted{ext0}')
        dest_var.set(str(cand0))
    elif cur_books:
        dest_var.set(str(cur_books[0].path.parent))

    # Reserve bottom action bar BEFORE expanding result view (High-DPI safe)
    bt = ttk.Frame(d)
    bt.pack(side='bottom', fill='x', padx=10, pady=(4, 10))
    run_btn = ttk.Button(bt, text='Convert' if not save_as_mode else 'Save Converted Copy')
    cancel_btn = ttk.Button(bt, text='Cancel', state='disabled')
    close_btn = ttk.Button(bt, text='Close', command=d.destroy)
    run_btn.pack(side='left', padx=(0, 6))
    cancel_btn.pack(side='left', padx=(0, 6))
    close_btn.pack(side='right')

    # Top controls
    opts = ttk.LabelFrame(d, text='Conversion Options')
    opts.pack(fill='x', padx=10, pady=(8, 4))

    r_scope = ttk.Frame(opts)
    r_scope.pack(fill='x', padx=8, pady=(4, 2))
    ttk.Label(r_scope, text='Scope:').pack(side='left', padx=(0, 6))
    for val, lbl in (('current', 'Current comic'), ('selected', 'Selected comics'), ('all', 'All loaded comics')):
        ttk.Radiobutton(r_scope, text=lbl, value=val, variable=scope_var).pack(side='left', padx=4)

    r_tgt = ttk.Frame(opts)
    r_tgt.pack(fill='x', padx=8, pady=2)
    ttk.Label(r_tgt, text='Target format:').pack(side='left', padx=(0, 6))
    ttk.Radiobutton(r_tgt, text='CBZ (ZIP)', value='cbz', variable=target_var).pack(side='left', padx=4)
    ttk.Radiobutton(r_tgt, text='CBT (uncompressed TAR)', value='cbt', variable=target_var).pack(side='left', padx=4)
    ttk.Label(
        r_tgt, text='(RAR/CBR creation and direct CB7 writing are not supported)',
        style='Muted.TLabel',
    ).pack(side='left', padx=8)

    r_dest = ttk.Frame(opts)
    r_dest.pack(fill='x', padx=8, pady=2)
    dest_lbl = ttk.Label(r_dest, text='Output file:' if save_as_mode else 'Output folder:')
    dest_lbl.pack(side='left', padx=(0, 6))
    ttk.Entry(r_dest, textvariable=dest_var).pack(side='left', fill='x', expand=True, padx=(0, 6))

    def _browse_dest():
        if save_as_mode:
            ext = '.' + target_var.get()
            out = filedialog.asksaveasfilename(
                parent=d,
                title='Save Converted Comic Archive',
                defaultextension=ext,
                filetypes=[(f'{target_var.get().upper()} archive', f'*{ext}')],
                initialfile=(Path(dest_var.get()).name if dest_var.get() else f'converted{ext}'),
            )
            if out:
                dest_var.set(out)
        else:
            out = filedialog.askdirectory(
                parent=d,
                title='Select Output Folder for Converted Archives',
                initialdir=dest_var.get() or None,
            )
            if out:
                dest_var.set(out)

    ttk.Button(r_dest, text='Browse…', command=_browse_dest).pack(side='left')

    r_flags = ttk.Frame(opts)
    r_flags.pack(fill='x', padx=8, pady=(2, 6))
    ttk.Checkbutton(r_flags, text='Allow overwriting existing destination files', variable=overwrite_var).pack(side='left', padx=(0, 10))
    ttk.Checkbutton(r_flags, text='Back up overwritten destination (.bak)', variable=backup_var).pack(side='left', padx=(0, 10))
    ttk.Checkbutton(r_flags, text='Add converted files to book list', variable=add_loaded_var).pack(side='left')

    note_lbl = ttk.Label(
        d,
        text=archive_service.NON_PRESERVED_CONTAINER_NOTES,
        style='Muted.TLabel',
        wraplength=730,
        justify='left',
    )
    note_lbl.pack(fill='x', padx=10, pady=(2, 4))

    pb = ttk.Progressbar(d, mode='determinate')
    pb.pack(fill='x', padx=10, pady=(2, 2))
    status_var = tk.StringVar(value='Ready. Original source files are always preserved unchanged.')
    ttk.Label(d, textvariable=status_var).pack(anchor='w', padx=10, pady=(0, 4))

    tv_wrap = ttk.Frame(d)
    tv_wrap.pack(fill='both', expand=True, padx=10, pady=(0, 4))
    tv = ttk.Treeview(tv_wrap, columns=('src', 'status', 'files', 'detail'), show='headings')
    for col, heading, wd in (
        ('src', 'Source File', 220),
        ('status', 'Status', 95),
        ('files', 'Entries', 65),
        ('detail', 'Details', 350),
    ):
        tv.heading(col, text=heading)
        tv.column(col, width=wd, anchor='w')
    vs = ttk.Scrollbar(tv_wrap, orient='vertical', command=tv.yview)
    tv.configure(yscrollcommand=vs.set)
    tv.pack(side='left', fill='both', expand=True)
    vs.pack(side='right', fill='y')

    state = {'run_id': 0, 'busy': False, 'cancel_event': None}

    def _start():
        if state['busy']:
            return
        sc = scope_var.get()
        books = _convertible_books(sc)
        if not books:
            messagebox.showinfo(
                'Convert Archive',
                'No comic archives (CBZ, CBT, CB7, CBR) match the selected scope.',
                parent=d,
            )
            return
        dirty_names = [b.path.name for b in books if getattr(b, 'dirty', False)]
        if dirty_names:
            messagebox.showwarning(
                'Unsaved changes',
                'Save or discard pending metadata edits before converting:\n'
                + '\n'.join(dirty_names[:10]),
                parent=d,
            )
            return
        raw_dest = dest_var.get().strip()
        if not raw_dest:
            messagebox.showwarning('Convert Archive', 'Choose a destination path first.', parent=d)
            return
        tgt = target_var.get()
        items = []
        if save_as_mode and len(books) == 1:
            dst_p = Path(raw_dest)
            if dst_p.suffix.lower() != f'.{tgt}':
                dst_p = dst_p.with_suffix(f'.{tgt}')
            items.append((books[0].path, dst_p))
        else:
            out_dir = Path(raw_dest)
            for b in books:
                dst_p = out_dir / f'{b.path.stem}.{tgt}'
                if dst_p.resolve() == b.path.resolve():
                    dst_p = out_dir / f'{b.path.stem}_converted.{tgt}'
                items.append((b.path, dst_p))

        do_overwrite = bool(overwrite_var.get())
        do_backup = bool(backup_var.get())
        do_add = bool(add_loaded_var.get())
        try:
            plan = archive_service.plan_archive_batch(items, tgt, overwrite=do_overwrite)
        except Exception as exc:
            messagebox.showwarning('Convert Archive', str(exc), parent=d)
            return
        if plan.conflicts:
            detail = '\n'.join(f'• {c}' for c in plan.conflicts[:8])
            if len(plan.conflicts) > 8:
                detail += f'\n…and {len(plan.conflicts) - 8} more conflict(s).'
            messagebox.showwarning(
                'Conversion Plan Conflict',
                'No files were written because the conversion plan contains conflicting paths:\n\n'
                f'{detail}\n\n'
                'Choose a different output folder or adjust the selected files and try again.',
                parent=d,
            )
            return

        state['run_id'] += 1
        rid = state['run_id']
        ev = threading.Event()
        state['cancel_event'] = ev
        state['busy'] = True
        run_btn.config(state='disabled')
        cancel_btn.config(state='normal')
        tv.delete(*tv.get_children())
        pb.configure(maximum=len(items), value=0)
        status_var.set(f'Converting {len(items)} archive(s) to {tgt.upper()}…')

        def _worker():
            def _prog(cur, tot, name):
                def _ui():
                    if rid == state['run_id'] and d.winfo_exists():
                        pb.configure(value=cur - 1, maximum=tot)
                        status_var.set(f'Converting {cur} of {tot}: {name}…')
                d.after(0, _ui)

            results = archive_service.convert_archive_batch(
                items,
                tgt,
                overwrite=do_overwrite,
                backup=do_backup,
                plan=plan,
                cancel=ev.is_set,
                progress=_prog,
            )

            def _done():
                if rid != state['run_id'] or not d.winfo_exists():
                    return
                state['busy'] = False
                run_btn.config(state='normal')
                cancel_btn.config(state='disabled')
                pb.configure(value=len(items))
                converted_paths = []
                counts = {'converted': 0, 'refused': 0, 'failed': 0, 'cancelled': 0}
                warn_count = 0
                for r in results:
                    counts[r.status] = counts.get(r.status, 0) + 1
                    label = r.status.upper()
                    if r.committed and r.warning:
                        label = 'CONVERTED (WARNING)'
                        warn_count += 1
                    tv.insert(
                        '', 'end',
                        values=(
                            r.source.name,
                            label,
                            r.entry_count if r.status == 'converted' else '—',
                            r.message,
                        ),
                    )
                    if r.status == 'converted' and r.destination is not None:
                        converted_paths.append(str(r.destination))
                summary_txt = (
                    f'Done: {counts["converted"]} converted, {counts["refused"]} refused, '
                    f'{counts["failed"]} failed, {counts["cancelled"]} cancelled.'
                )
                if warn_count:
                    summary_txt += f' ({warn_count} with post-commit warning.)'
                status_var.set(summary_txt)
                if do_add and converted_paths:
                    app.load_paths(converted_paths)

            d.after(0, _done)

        threading.Thread(target=_worker, daemon=True).start()

    def _cancel():
        ev = state.get('cancel_event')
        if ev is not None:
            ev.set()
            status_var.set('Cancelling…')

    run_btn.config(command=_start)
    cancel_btn.config(command=_cancel)

    def _on_destroy(_ev=None):
        state['run_id'] += 1
        ev = state.get('cancel_event')
        if ev is not None:
            ev.set()

    d.bind('<Destroy>', lambda e: _on_destroy() if e.widget is d else None)
    d.bind('<Escape>', lambda e: d.destroy())
    d._conv_state = state
    d._start = _start
    return d
