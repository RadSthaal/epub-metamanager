"""Advanced modal dialogs for EPUB MetaManager (Cover Browser, Review Online/All Changes,
Extended Batch Lookup, Audit, Duplicates, Smart Batch Workflows, Cleanup Profiles, Copy/Paste,
Manual Search, Settings Export/Import, EPUB Validation, and Help/Diagnostics/About).
"""
import copy, datetime, io, json, logging, os, platform, re, subprocess, sys, threading, urllib.error, urllib.request, webbrowser
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

import app_info, app_logging, batch, content_cleanup, documents, renamer
from credentials import redact_secrets
from epub_metadata import (APP_DESCRIPTION, APP_NAME, APP_VERSION, KEYS, LISTS, active_config_mode, app_base_dir,
                           cache_dir, clear_unchecked, list_backups, resource_base_dir, restore_backup, run_epubcheck,
                           validate_epub)
from providers import (CoverError, LookupCancelled, POLICY_FIELDS, PROVIDER_GUIDES, PROVIDER_LABELS, ProviderError,
                       download_cover, extract_isbns, plan_metadata_updates)


def _fmt_val(k, v):
    if isinstance(v, list):
        return (batch.join_values(k, v) if k in LISTS else ', '.join(str(x) for x in v))[:140]
    return str(v or '')[:140].replace('\n', ' ')


def _prep_dialog(app, title, w=None, h=None, modal=False, resizable=True):
    """Create a themed, icon-enabled, geometry-clamped Toplevel via App.create_dialog."""
    return app.create_dialog(title, w=w, h=h, modal=modal, resizable=resizable)


# ---- 1. Cover Browser Dialog (Section 7)
def open_cover_browser(app, book):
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
            from PIL import Image, ImageTk
            im = Image.open(io.BytesIO(c.raw_bytes))
            im.thumbnail((420, 360))
            big_photo[0] = ImageTk.PhotoImage(im)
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

    def _render_strip():
        for w in strip_inner.winfo_children():
            w.destroy()
        thumb_photos.clear()
        from PIL import Image, ImageTk
        for i, c in enumerate(filtered):
            bg = '#1e6fd9' if i == idx[0] else '#cccccc'
            cell = tk.Frame(strip_inner, bg=bg, padx=2, pady=2)
            cell.pack(side='left', padx=3, pady=3)
            if c.raw_bytes:
                try:
                    im = Image.open(io.BytesIO(c.raw_bytes))
                    im.thumbnail((56, 78))
                    ph = ImageTk.PhotoImage(im)
                    thumb_photos.append(ph)
                    b = tk.Button(cell, image=ph, command=lambda n=i: _pick(n), relief='flat')
                except Exception:
                    b = tk.Button(cell, text=f'{i + 1}\n{c.source[:8]}', width=7, height=4, command=lambda n=i: _pick(n))
            else:
                b = tk.Button(cell, text=f'{i + 1}\n{c.source[:8]}', width=7, height=4, command=lambda n=i: _pick(n))
            b.pack()

    def _pick(n):
        idx[0] = n
        _render_strip()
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
            covs = app.provider.discover_covers(title, authors, isbns, original_cover_bytes=orig_bytes,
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


# ---- 3. Review All Staged Changes Dialog (Section 17)
def open_review_all_changes(app):
    dirty = [b for b in app.books.values() if b.dirty]
    if not dirty:
        messagebox.showinfo('Review Changes', 'No staged changes across loaded books.')
        return
    d = _prep_dialog(app, 'Review All Staged Changes', 960, 540)
    tv = ttk.Treeview(d, columns=('book', 'field', 'orig', 'cur', 'src'), show='headings')
    for c, t, w in (('book', 'Book', 190), ('field', 'Field', 115), ('orig', 'Original', 220),
                    ('cur', 'Current Staged', 220), ('src', 'Source / Note', 170)):
        tv.heading(c, text=t)
        tv.column(c, width=w)
    tv.pack(fill='both', expand=True, padx=8, pady=6)
    row_map = {}

    def populate():
        tv.delete(*tv.get_children())
        row_map.clear()
        tpl = app.settings.get('filename_template', '{author} - {title}')
        auto_ren = app.settings.get('auto_rename_on_save', False)
        for b in app.books.values():
            if not b.dirty:
                continue
            bn = b.fields['title'] or b.path.name
            st = app._sugg_state(b)
            for k in KEYS:
                if b.fields[k] != b.orig[k]:
                    src = st.get('auto_applied', {}).get(k, {}).get('source', 'Manual / Batch')
                    iid = tv.insert('', 'end', values=(bn, batch.LABELS[k], _fmt_val(k, b.orig[k]), _fmt_val(k, b.fields[k]), src))
                    row_map[iid] = (b, k)
            if b.cover_new is not None:
                iid = tv.insert('', 'end', values=(bn, 'Cover', 'Original', f'New image ({len(b.cover_new) // 1024} KB)', 'Cover replacement'))
                row_map[iid] = (b, 'cover')
            if b.strip:
                iid = tv.insert('', 'end', values=(bn, 'Unknown metadata', 'Preserved', 'Removal staged', 'Cleanup'))
                row_map[iid] = (b, 'strip')
            if auto_ren:
                try:
                    new_n = renamer.render_filename(b.fields, tpl,
                                                    author_sep=app.settings.get('rename_author_sep', ' & '),
                                                    space_mode=app.settings.get('rename_space_mode', 'keep'),
                                                    ext=(b.path.suffix.lower() or '.epub'))
                    if new_n and new_n != b.path.name:
                        tv.insert('', 'end', values=(bn, 'Filename (on save)', b.path.name, new_n, 'Auto-rename'))
                except ValueError:
                    pass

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
    bt.pack(fill='x', padx=8, pady=6)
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
    skip_amb = tk.BooleanVar(value=app.settings.get('skip_ambiguous', True))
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
    ttk.Checkbutton(r2, text='Skip ambiguous matches', variable=skip_amb).pack(side='left', padx=4)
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

        def worker():
            counts = {'matched': 0, 'updated': 0, 'ambiguous': 0, 'skipped': 0, 'errors': 0}
            for i, bk in enumerate(books, 1):
                if cancel_ev.is_set() or app.closing.is_set():
                    break
                try:
                    res = app.provider.lookup(
                        bk.fields['title'], list(bk.fields['authors']), extract_isbns(bk.fields, bk.info),
                        cancel_event=app._combined_cancel(cancel_ev), catalog=app.catalog,
                        strategy=app.settings.get('lookup_strategy', 'preferred_fallback'),
                        wanted_fields=sel_fields,
                    )
                except LookupCancelled:
                    break
                except ProviderError as e:
                    counts['errors'] += 1
                    app._post(lambda b=bk, err=str(e), n=i: _row((b.fields['title'] or b.path.name, 'Error', err, ''), n))
                    continue

                if res.status == 'ok' and res.record:
                    counts['matched'] += 1
                    plan = plan_metadata_updates(bk.fields, res.record, app.catalog, policies=pol,
                                                 options=opts, selected_fields=sel_fields)
                    upd = dict(plan['auto'])
                    if not req_ed_isbn.get() and 'isbn' in plan['suggest']:
                        upd['isbn'] = plan['suggest']['isbn']['value']
                    cov_bytes = None
                    if 'cover' in sel_fields and not (bk.cover_new or bk.cover_path) and res.record.cover_url:
                        try:
                            cov_bytes = download_cover(res.record.cover_url, cache=app.cache)[0]
                        except CoverError:
                            cov_bytes = None
                    if upd or cov_bytes:
                        staged_updates[bk] = {'fields': upd, 'cover': cov_bytes, 'source': res.source}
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
        before = app.history.snapshot(targets)
        for bk, data in staged_updates.items():
            st = app._sugg_state(bk)
            for k, v in data['fields'].items():
                prev = copy.deepcopy(bk.fields[k])
                bk.fields[k] = copy.deepcopy(v)
                st.setdefault('auto_applied', {})[k] = {'prev': prev, 'applied': copy.deepcopy(v), 'source': data['source']}
            if data['cover']:
                try:
                    bk.set_cover(data['cover'])
                except Exception:
                    pass
        app.history.push('Batch metadata lookup', before, app.history.snapshot(targets))
        app.refresh_all()
        messagebox.showinfo('Batch Lookup', f'Staged updates for {len(targets)} book(s). Save to write EPUB files.', parent=d)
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
        run_btn.config(state='disabled'); stop_btn.config(state='normal')

        def worker():
            res = batch.run_workflow(books, steps, catalog=app.catalog, provider=app.provider,
                                     settings=app.settings, cancel_event=app._combined_cancel(cancel_ev))
            def done():
                if not d.winfo_exists():
                    return
                app.history.push('Smart Batch workflow', before, app.history.snapshot(books))
                app.refresh_all()
                lines = [f'{b.fields["title"] or b.path.name}: {"; ".join(ns) if ns else "no changes"}'
                         for b, ns in res['changes']]
                log.config(state='normal'); log.delete('1.0', 'end'); log.insert('1.0', '\n'.join(lines)); log.config(state='disabled')
                run_btn.config(state='normal'); stop_btn.config(state='disabled')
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
    if not app.cur:
        return
    fmt_lbl = getattr(app.cur, 'format_label', 'EPUB')
    res = documents.validate_document(app.cur.path)
    lines = [
        f'File: {app.cur.path.name}',
        f'Format / Version: {fmt_lbl} ({res["version"] or "unknown"})',
        f'Lightweight structural check: {"PASSED" if res["ok"] else "ISSUES FOUND"}',
    ]
    if fmt_lbl == 'EPUB':
        lines.append('(Note: this is a lightweight structural check, not full EPUBCheck specification validation.)')
    lines.append('')
    if res['errors']:
        lines.append('Errors:')
        lines.extend(f'  • {e}' for e in res['errors'])
    if res['warnings']:
        lines.append('Warnings:')
        lines.extend(f'  • {w}' for w in res['warnings'])
    if not res['errors'] and not res['warnings']:
        lines.append('No structural errors or warnings found.')
    if fmt_lbl == 'EPUB':
        ec = run_epubcheck(app.cur.path)
        if ec is not None:
            lines.extend(['', f'External EPUBCheck (exit {ec["returncode"]}):', ec['output'][:1500]])
        else:
            lines.extend(['', 'External EPUBCheck: not installed on PATH (optional).'])

    d = _prep_dialog(app, f'Validate {fmt_lbl}', 620, 400)
    txt = tk.Text(d, wrap='word', font='TkDefaultFont')
    txt.insert('1.0', '\n'.join(lines))
    txt.config(state='disabled')
    txt.pack(fill='both', expand=True, padx=8, pady=8)
    ttk.Button(d, text='Close', command=d.destroy).pack(pady=(0, 8))
    d.bind('<Escape>', lambda e: d.destroy())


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
        try:
            pre = restore_backup(
                b.path, info['path'],
                validator=lambda p: documents.validate_document(p, structural_only=True),
            )
            reloaded = documents.open_document(b.path)
            app.replace_loaded_book(b, reloaded)
            app.status_var.set(f'Restored backup {info["name"]}')
            msg = f'Restored "{info["name"]}" successfully.'
            if pre is not None:
                msg += f'\n\nPrevious version preserved as:\n{pre.name}'
            messagebox.showinfo('Backup Restored', msg, parent=d)
            d.destroy()
        except Exception as e:
            messagebox.showerror('Restore Failed', f'Original file was not modified.\n\n{e}', parent=d)

    bt = ttk.Frame(d)
    bt.pack(fill='x', padx=10, pady=8)
    ttk.Button(bt, text='Restore Selected Backup…', command=do_restore,
               state='normal' if baks else 'disabled').pack(side='left')
    ttk.Button(bt, text='Close', command=d.destroy).pack(side='right')
    d.bind('<Escape>', lambda e: d.destroy())


# ---- 9c. General-Purpose EPUB Content Cleanup Dialog
def open_content_cleanup(app):
    if not app.books:
        messagebox.showinfo('Content Cleanup', 'Load one or more EPUB files first.', parent=app)
        return
    d = _prep_dialog(app, 'EPUB Content Cleanup (Promotional Links & URLs)', 960, 620)
    profiles = app.settings.setdefault('content_cleanup_profiles', {})
    scope = tk.StringVar(value='selected' if len(app.tree.selection()) > 1 else 'current')
    dom_var = tk.StringVar()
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

    tv = ttk.Treeview(d, columns=('inc', 'book', 'loc', 'kind', 'before', 'after'), show='headings')
    for c, t, w in (('inc', 'Include', 55), ('book', 'Book', 165), ('loc', 'File / Section', 155),
                    ('kind', 'Type', 110), ('before', 'Before', 220), ('after', 'After', 210)):
        tv.heading(c, text=t)
        tv.column(c, width=w)
    tv.pack(fill='both', expand=True, padx=10, pady=4)

    scan_state = {'items': [], 'domains': [], 'errors': []}  # items: list of (iid, book, finding)

    def toggle_row(_=None):
        sel = tv.selection()
        for iid in sel:
            for item in scan_state['items']:
                if item[0] == iid:
                    item[2].included = not item[2].included
                    vals = list(tv.item(iid, 'values'))
                    vals[0] = '☑' if item[2].included else '☐'
                    tv.item(iid, values=vals)

    def set_all_rows(flag):
        for iid, _, fnd in scan_state['items']:
            fnd.included = flag
            vals = list(tv.item(iid, 'values'))
            vals[0] = '☑' if flag else '☐'
            tv.item(iid, values=vals)

    tv.bind('<Double-Button-1>', toggle_row)
    tv.bind('<space>', toggle_row)

    def show_scan_errors():
        errs = scan_state.get('errors') or []
        if not errs:
            return
        ed = _prep_dialog(app, 'Content Cleanup Scan Errors', 640, 360, parent=d)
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
        scan_state['items'] = []
        scan_state['domains'] = doms
        scan_state['errors'] = []
        opts = {
            'clean_links': opt_links.get(), 'clean_text_urls': opt_text.get(),
            'clean_metadata': opt_meta.get(), 'remove_empty_containers': opt_empty.get(),
        }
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
                app.update_progress(idx - 1, len(epub_books), 'Scanning EPUB content…')
                try:
                    findings = content_cleanup.scan_epub_content(bk, doms, options=opts)
                    ok_books += 1
                    for fnd in findings:
                        iid = tv.insert('', 'end', values=(
                            '☑' if fnd.included else '☐', bk.fields['title'] or bk.path.name,
                            fnd.location, fnd.kind, fnd.before[:140], fnd.after[:140],
                        ))
                        scan_state['items'].append((iid, bk, fnd))
                except Exception as e:
                    logging.getLogger(__name__).exception('Content Cleanup scan failed for %s', bk.path.name)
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
        apply_btn.config(state='normal' if n_f else 'disabled')

    def do_apply():
        if getattr(app, '_op_busy', False):
            messagebox.showinfo('Content Cleanup', 'Please wait for the current file operation to finish first.', parent=d)
            return
        by_book = {}
        for _, bk, fnd in scan_state['items']:
            if fnd.included:
                by_book.setdefault(bk, []).append(fnd)
        if not by_book:
            messagebox.showinfo('Content Cleanup', 'No items are checked for removal.', parent=d)
            return
        dirty_books = [bk.path.name for bk in by_book if bk.dirty]
        warn_dirty = (
            '\n\nWarning: the following book(s) have unsaved metadata edits in memory that will be discarded on reload '
            'unless saved first:\n  • ' + '\n  • '.join(dirty_books[:10])
        ) if dirty_books else ''
        total_f = sum(len(v) for v in by_book.values())
        if not messagebox.askyesno(
            'Confirm Content Cleanup',
            f'Apply {total_f} cleanup change(s) across {len(by_book)} EPUB file(s)?\n\n'
            'A backup (.bak) will be created before modifying each file, and each EPUB will be validated before atomic replacement.' + warn_dirty,
            parent=d,
        ):
            return
        opts = {
            'clean_links': opt_links.get(), 'clean_text_urls': opt_text.get(),
            'clean_metadata': opt_meta.get(), 'remove_empty_containers': opt_empty.get(),
        }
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
                        bk, scan_state['domains'], opts, approved_ids={f.finding_id for f in fnds}, backup=True,
                    )
                    reloaded = documents.open_document(bk.path)
                    app.replace_loaded_book(bk, reloaded)
                    bak_name = res['backup_path'].name if res.get('backup_path') else 'none'
                    ok_lines.append(f'{bk.path.name}: {res["applied"]} item(s) cleaned (backup: {bak_name})')
                except Exception as e:
                    logging.getLogger(__name__).exception('Content Cleanup apply failed for %s', bk.path.name)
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

    bt = ttk.Frame(d); bt.pack(fill='x', padx=10, pady=8)
    ttk.Button(bt, text='Scan (Preview Only)', command=do_scan).pack(side='left', padx=2)
    ttk.Button(bt, text='Select All', command=lambda: set_all_rows(True)).pack(side='left', padx=2)
    ttk.Button(bt, text='Deselect All', command=lambda: set_all_rows(False)).pack(side='left', padx=2)
    err_btn = ttk.Button(bt, text='View Errors…', command=show_scan_errors, state='disabled')
    err_btn.pack(side='left', padx=(8, 2))
    apply_btn = ttk.Button(bt, text='Apply Selected Cleanup…', command=do_apply, state='disabled')
    apply_btn.pack(side='left', padx=(8, 2))
    ttk.Button(bt, text='Close', command=d.destroy).pack(side='right')
    d._cleanup_hooks = {
        'dom_var': dom_var, 'scope': scope, 'do_scan': do_scan, 'do_apply': do_apply,
        'toggle_row': toggle_row, 'set_all_rows': set_all_rows, 'tv': tv,
        'status_lbl': status_lbl, 'apply_btn': apply_btn, 'err_btn': err_btn, 'scan_state': scan_state,
    }
    d.bind('<Escape>', lambda e: d.destroy())


# ---- 10. Help Menu Guides, Diagnostics & About (Section 22)
HELP_TOPICS = {
    'Getting Started': (
        '1. Click Add Files or Add Folder to load EPUB or PDF files.\n'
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
        '(separate from Google AI, Gemini, and Antigravity quotas).\n\n'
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


def _dep_version(mod_name):
    try:
        import importlib.metadata
        return importlib.metadata.version(mod_name)
    except Exception:
        try:
            m = __import__(mod_name)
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
    lines = [
        f'{APP_NAME} {APP_VERSION}',
        f'Execution mode: {"Packaged executable" if getattr(sys, "frozen", False) else "Source"}  |  Config mode: {mode}',
        f'OS: {platform.system()} {platform.release()} ({platform.machine()})',
        f'Python: {sys.version.split()[0]}  |  Tcl/Tk: {tk.TclVersion} / {tk.TkVersion}',
        f'Display: {app.winfo_screenwidth()}x{app.winfo_screenheight()}  |  Tk scaling: {scaling}',
        f'Theme: {app._resolved_theme()} (pref={app.settings.get("theme", "system")})',
        'Dependencies: '
        f'lxml={_dep_version("lxml")}, Pillow={_dep_version("Pillow")}, '
        f'cryptography={_dep_version("cryptography")}, pypdf={_dep_version("pypdf")}',
        f'Session cache (RAM): {cstats.get("meta_entries", 0)} metadata, '
        f'{cstats.get("cover_files", 0)} covers ({cstats.get("cover_bytes", 0) / 1024:.0f} KB)',
        f'Credential mode: {app.cred_store.mode}  |  Locked: {app.cred_store.is_locked}',
        f'Loaded documents: {len(app.books)}  |  Modified: {sum(1 for b in app.books.values() if b.dirty)}',
        f'Log file active: {"yes" if app_logging.log_file_path() else "no"}',
        'Providers:',
    ]
    for pid in app.provider.order:
        lines.append(f'  • {PROVIDER_LABELS[pid]}: enabled={app.provider.enabled.get(pid)} status={app.provider.provider_status(pid)}')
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
                from PIL import Image, ImageTk
                im = Image.open(p)
                im.thumbnail((72, 72))
                ph = ImageTk.PhotoImage(im)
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

    info_txt = (
        f'Platform: {platform.system()} {platform.release()} (Python {sys.version.split()[0]})\n'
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
            with urllib.request.urlopen(req, timeout=6) as resp:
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
            app._post(lambda err=str(e): lbl.config(text=f'Update check failed (offline or network error):\n{err}') if d.winfo_exists() else None)

    threading.Thread(target=worker, daemon=True).start()
