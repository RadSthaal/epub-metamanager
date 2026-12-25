"""Tkinter/ttk dialog for managing and running Batch Processing Profiles in the background."""

from __future__ import annotations

import threading
import tkinter as tk
import uuid
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

import batch_profiles as bp
import operations as ops


def _format_step_summary(step: bp.ProfileStep, reg: ops.OperationRegistry) -> tuple[str, str, str]:
    """Return (operation_label, formats_text, validation_text)."""
    try:
        cap = reg.get(step.operation_id).capability
        label = cap.label
        fmts = ', '.join(sorted(f.upper() for f in cap.supported_formats))
    except Exception:
        label = step.operation_id
        fmts = '—'
    prm = step.params or {}
    if prm.get('require_epubcheck') or (step.operation_id == 'validation.native' and prm.get('engine') in ('epubcheck', 'both')):
        val = 'EPUBCheck'
    elif step.operation_id == 'validation.native' or prm.get('validate_native', False):
        val = 'Native'
    else:
        val = 'Policy'
    return label, fmts, val


def open_batch_profiles_dialog(app, parent=None):
    """Open the cohesive Batch Processing Profiles dialog with Dry Run, clear summaries, and recovery."""
    cfg_dir = Path(getattr(app, 'cfg_dir', Path.home() / '.config' / 'EPUBMetaManager'))
    store = bp.ProfileStore(cfg_dir / 'batch_profiles.json')
    if not store.list_profiles():
        store.put(bp.make_default_cleanup_and_style_profile())

    d = app.create_dialog('Batch Processing Profiles', 1020, 700, parent=(parent or app), modal=False, resizable=True)
    d.minsize(760, 520)
    state = {'current_id': None, 'cancel_event': None, 'running': False}
    reg = ops.DEFAULT_OPERATION_REGISTRY

    # Bottom bar reserved first for high-DPI / small-screen usability
    bot = ttk.Frame(d)
    bot.pack(side='bottom', fill='x', padx=10, pady=(4, 8))
    prog_lbl = ttk.Label(bot, text='Ready. Run Dry Run first to preview which books will change.', style='Muted.TLabel')
    prog_lbl.pack(side='left', fill='x', expand=True)

    def _open_restore():
        try:
            import dialogs
            dialogs.open_restore_backup(app)
        except Exception as exc:
            messagebox.showerror('Restore Backup', str(exc), parent=d)

    ttk.Button(bot, text='Restore Backup…', command=_open_restore).pack(side='right', padx=(4, 4))
    ttk.Button(bot, text='Close', command=d.destroy).pack(side='right')

    # Layout: left profile list, right step editor + run controls + summary + report
    split = ttk.PanedWindow(d, orient='horizontal')
    split.pack(fill='both', expand=True, padx=10, pady=(8, 2))

    left = ttk.LabelFrame(split, text='Saved Profiles', width=240)
    prof_list = tk.Listbox(left, exportselection=False, width=28)
    prof_list.pack(fill='both', expand=True, padx=4, pady=4)
    pbtns = ttk.Frame(left)
    pbtns.pack(fill='x', padx=4, pady=(0, 4))
    btn_new = ttk.Button(pbtns, text='New')
    btn_dup = ttk.Button(pbtns, text='Duplicate')
    btn_del = ttk.Button(pbtns, text='Delete')
    btn_imp = ttk.Button(pbtns, text='Import…')
    btn_exp = ttk.Button(pbtns, text='Export…')
    btn_new.grid(row=0, column=0, padx=1, pady=1, sticky='ew')
    btn_dup.grid(row=0, column=1, padx=1, pady=1, sticky='ew')
    btn_del.grid(row=0, column=2, padx=1, pady=1, sticky='ew')
    btn_imp.grid(row=1, column=0, padx=1, pady=1, sticky='ew')
    btn_exp.grid(row=1, column=1, columnspan=2, padx=1, pady=1, sticky='ew')
    split.add(left, weight=1)

    right = ttk.Frame(split)
    split.add(right, weight=3)

    step_frame = ttk.LabelFrame(right, text='Ordered Steps (run top-to-bottom per book)')
    step_frame.pack(fill='both', expand=True, pady=(0, 4))
    step_tree = ttk.Treeview(
        step_frame, columns=('enabled', 'op', 'formats', 'validation', 'label'), show='headings', height=8,
    )
    for col, txt, w, anc in (
        ('enabled', 'On', 40, 'center'),
        ('op', 'Action', 180, 'w'),
        ('formats', 'Formats', 120, 'w'),
        ('validation', 'Check', 80, 'center'),
        ('label', 'Description / Label', 240, 'w'),
    ):
        step_tree.heading(col, text=txt)
        step_tree.column(col, width=w, anchor=anc)
    step_tree.pack(side='left', fill='both', expand=True, padx=4, pady=4)
    sbtns = ttk.Frame(step_frame)
    sbtns.pack(side='right', fill='y', padx=4, pady=4)
    btn_up = ttk.Button(sbtns, text='Move Up')
    btn_dn = ttk.Button(sbtns, text='Move Down')
    btn_tog = ttk.Button(sbtns, text='Enable / Disable')
    btn_rm = ttk.Button(sbtns, text='Remove')
    btn_add = ttk.Button(sbtns, text='Add Step…')
    for b in (btn_up, btn_dn, btn_tog, btn_rm, btn_add):
        b.pack(fill='x', pady=2)

    step_desc_var = tk.StringVar(value='Select a step to view its description and supported formats.')
    ttk.Label(right, textvariable=step_desc_var, style='Muted.TLabel', wraplength=700).pack(anchor='w', pady=(0, 4))

    run_bar = ttk.Frame(right)
    run_bar.pack(fill='x', pady=3)
    scope_var = tk.StringVar(value='selected')
    ttk.Radiobutton(run_bar, text='Selected books', value='selected', variable=scope_var).pack(side='left', padx=4)
    ttk.Radiobutton(run_bar, text='All loaded books', value='all', variable=scope_var).pack(side='left', padx=4)
    btn_dry = ttk.Button(run_bar, text='Dry Run (Preview)')
    btn_run = ttk.Button(run_bar, text='Run Profile')
    btn_cancel = ttk.Button(run_bar, text='Cancel', state='disabled')
    btn_cancel.pack(side='right', padx=3)
    btn_run.pack(side='right', padx=3)
    btn_dry.pack(side='right', padx=3)

    summary_var = tk.StringVar(value='')
    ttk.Label(right, textvariable=summary_var, anchor='w').pack(fill='x', pady=(2, 2))

    rep_frame = ttk.LabelFrame(right, text='Processing Report')
    rep_text = tk.Text(rep_frame, wrap='word', height=11, font=('TkFixedFont', 9))
    rep_vs = ttk.Scrollbar(rep_frame, orient='vertical', command=rep_text.yview)
    rep_text.configure(yscrollcommand=rep_vs.set, state='disabled')
    rep_text.pack(side='left', fill='both', expand=True)
    rep_vs.pack(side='right', fill='y')
    rep_frame.pack(fill='both', expand=True, pady=(2, 0))

    def _set_report(txt: str):
        rep_text.config(state='normal')
        rep_text.delete('1.0', 'end')
        rep_text.insert('1.0', txt)
        rep_text.config(state='disabled')

    def _refresh_profiles(select_id=None):
        prof_list.delete(0, 'end')
        profs = store.list_profiles()
        sel_idx = 0
        for i, p in enumerate(profs):
            prof_list.insert('end', p.name)
            if p.profile_id == select_id:
                sel_idx = i
        if profs:
            prof_list.selection_set(sel_idx)
            state['current_id'] = profs[sel_idx].profile_id
            _refresh_steps()
        else:
            state['current_id'] = None
            step_tree.delete(*step_tree.get_children())

    def _refresh_steps():
        step_tree.delete(*step_tree.get_children())
        if not state['current_id']:
            return
        prof = store.get(state['current_id'])
        for i, s in enumerate(prof.steps):
            lbl, fmts, val = _format_step_summary(s, reg)
            step_tree.insert('', 'end', iid=str(i), values=('Yes' if s.enabled else 'No', lbl, fmts, val, s.label))

    def _on_step_sel(_ev=None):
        sel = step_tree.selection()
        if not sel or not state['current_id']:
            return
        idx = int(sel[0])
        prof = store.get(state['current_id'])
        if idx >= len(prof.steps):
            return
        s = prof.steps[idx]
        try:
            cap = reg.get(s.operation_id).capability
            fmts = ', '.join(sorted(f.upper() for f in cap.supported_formats))
            mut = 'Modifies file' if cap.mutates_document else 'Read-only'
            step_desc_var.set(f'{cap.label} ({mut}) — Formats: {fmts} — {cap.description}')
        except Exception:
            step_desc_var.set(f'{s.operation_id}: {s.label}')

    def _on_prof_sel(_ev=None):
        sel = prof_list.curselection()
        if not sel:
            return
        profs = store.list_profiles()
        state['current_id'] = profs[sel[0]].profile_id
        _refresh_steps()

    def _move_step(delta: int):
        sel = step_tree.selection()
        if not sel or not state['current_id']:
            return
        idx = int(sel[0])
        prof = store.get(state['current_id'])
        steps = list(prof.steps)
        nxt = idx + delta
        if not (0 <= nxt < len(steps)):
            return
        steps[idx], steps[nxt] = steps[nxt], steps[idx]
        store.put(bp.BatchProfile(prof.profile_id, prof.name, prof.description, tuple(steps), prof.policy))
        _refresh_steps()
        step_tree.selection_set(str(nxt))

    def _toggle_step():
        sel = step_tree.selection()
        if not sel or not state['current_id']:
            return
        idx = int(sel[0])
        prof = store.get(state['current_id'])
        steps = list(prof.steps)
        s = steps[idx]
        steps[idx] = bp.ProfileStep(s.step_id, s.operation_id, s.label, not s.enabled, s.params)
        store.put(bp.BatchProfile(prof.profile_id, prof.name, prof.description, tuple(steps), prof.policy))
        _refresh_steps()
        step_tree.selection_set(str(idx))

    def _remove_step():
        sel = step_tree.selection()
        if not sel or not state['current_id']:
            return
        idx = int(sel[0])
        prof = store.get(state['current_id'])
        steps = [s for i, s in enumerate(prof.steps) if i != idx]
        store.put(bp.BatchProfile(prof.profile_id, prof.name, prof.description, tuple(steps), prof.policy))
        _refresh_steps()

    def _add_step():
        if not state['current_id']:
            return
        picker = app.create_dialog('Add Operation Step', 680, 460, parent=d, modal=True, resizable=True)
        ttk.Label(picker, text='Choose an operation to append to the selected profile:').pack(anchor='w', padx=10, pady=(8, 4))
        ptv = ttk.Treeview(picker, columns=('label', 'formats', 'writes', 'desc'), show='headings', height=12)
        for col, txt, w in (
            ('label', 'Operation', 190),
            ('formats', 'Supported Formats', 130),
            ('writes', 'Mode', 80),
            ('desc', 'What it does', 240),
        ):
            ptv.heading(col, text=txt)
            ptv.column(col, width=w)
        pvs = ttk.Scrollbar(picker, orient='vertical', command=ptv.yview)
        ptv.configure(yscrollcommand=pvs.set)
        ptv.pack(side='top', fill='both', expand=True, padx=10, pady=4)
        pvs.place(in_=ptv, relx=1.0, rely=0, relheight=1.0, anchor='ne')
        for cap in reg.list_operations():
            fmts = ', '.join(sorted(f.upper() for f in cap.supported_formats))
            ptv.insert('', 'end', iid=cap.operation_id, values=(
                cap.label, fmts, 'Edits file' if cap.mutates_document else 'Read-only', cap.description,
            ))

        pbt = ttk.Frame(picker)
        pbt.pack(side='bottom', fill='x', padx=10, pady=(4, 10))

        def _confirm_add(_ev=None):
            sel = ptv.selection()
            if not sel:
                return
            cid = sel[0]
            prof = store.get(state['current_id'])
            cap = reg.get(cid).capability
            try:
                steps = list(prof.steps) + [bp.ProfileStep(uuid.uuid4().hex[:8], cid, cap.label, True, {})]
                store.put(bp.BatchProfile(prof.profile_id, prof.name, prof.description, tuple(steps), prof.policy))
                _refresh_steps()
                picker.destroy()
            except Exception as exc:
                messagebox.showerror('Cannot Add Step', str(exc), parent=picker)

        ttk.Button(pbt, text='Add Selected Step', command=_confirm_add).pack(side='right', padx=(4, 0))
        ttk.Button(pbt, text='Cancel', command=picker.destroy).pack(side='right')
        ptv.bind('<Double-1>', _confirm_add)
        picker.bind('<Escape>', lambda _e: picker.destroy())

    def _target_books():
        if scope_var.get() == 'all':
            return list(getattr(app, 'books', []))
        return list(app.selected_books()) if hasattr(app, 'selected_books') else list(getattr(app, 'books', []))

    def _execute(dry_run: bool):
        if state['running'] or not state['current_id']:
            return
        targets = _target_books()
        if not targets:
            messagebox.showinfo('Batch Profiles', 'No books selected/loaded.', parent=d)
            return
        prof = store.get(state['current_id'])
        if not dry_run and not messagebox.askyesno(
            'Run Batch Profile',
            f'Execute profile "{prof.name}" on {len(targets)} book(s) with backup and validation?\n'
            'Originals can be recovered via Restore Backup…',
            parent=d,
        ):
            return
        ev = threading.Event()
        state['cancel_event'] = ev
        state['running'] = True
        btn_dry.config(state='disabled')
        btn_run.config(state='disabled')
        btn_cancel.config(state='normal')
        summary_var.set('')
        prog_lbl.config(text=f'Running {"dry run" if dry_run else "profile"} on {len(targets)} book(s)…')

        def _prog(i, n, nm):
            d.after(0, lambda: prog_lbl.config(text=f'Processing {i}/{n}: {nm}'))

        def _worker():
            rep = None
            err_msg = ''
            try:
                rep = bp.execute_batch_profile(
                    prof, targets, dry_run=dry_run, cancel_event=ev,
                    progress_cb=_prog, settings=getattr(app, 'settings', None),
                )
            except Exception as exc:
                err_msg = str(exc)

            def _done():
                state['running'] = False
                btn_dry.config(state='normal')
                btn_run.config(state='normal')
                btn_cancel.config(state='disabled')
                if rep is not None:
                    counts = {'committed': 0, 'dry_run': 0, 'noop': 0, 'skipped': 0, 'refused': 0, 'cancelled': 0}
                    for doc in rep.documents:
                        counts[doc.status] = counts.get(doc.status, 0) + 1
                    if dry_run:
                        summary_var.set(
                            f'Dry Run Summary — Would process: {counts["dry_run"]} | '
                            f'Refused: {counts["refused"]} | Skipped: {counts["skipped"]}'
                            + (f' | Cancelled: {counts["cancelled"]}' if counts['cancelled'] else '')
                        )
                    else:
                        summary_var.set(
                            f'Result — Changed: {counts["committed"]} | Unchanged: {counts["noop"]} | '
                            f'Skipped: {counts["skipped"]} | Refused: {counts["refused"]}'
                            + (f' | Cancelled: {counts["cancelled"]}' if counts['cancelled'] else '')
                        )
                    prog_lbl.config(text=f'Completed ({len(rep.documents)} document(s), {rep.elapsed_ms:.0f} ms).')
                    _set_report(rep.to_text())
                else:
                    summary_var.set('Execution failed — no files committed beyond any earlier per-book commits.')
                    prog_lbl.config(text=f'Failed: {err_msg}')
                    _set_report(f'Batch profile execution failed:\n{err_msg}')

            try:
                d.after(0, _done)
            except Exception:
                state['running'] = False

        threading.Thread(target=_worker, daemon=True).start()

    btn_new.config(command=lambda: (
        (nm := simpledialog.askstring('New Profile', 'Profile name:', parent=d)) and
        _refresh_profiles(store.put(bp.BatchProfile(uuid.uuid4().hex[:12], nm.strip(), '', ())).profile_id)
    ))
    btn_dup.config(command=lambda: state['current_id'] and _refresh_profiles(store.duplicate(state['current_id']).profile_id))
    btn_del.config(command=lambda: state['current_id'] and (store.delete(state['current_id']), _refresh_profiles()))
    btn_imp.config(command=lambda: (
        (fp := filedialog.askopenfilename(title='Import Profile', filetypes=[('JSON', '*.json')], parent=d)) and
        _refresh_profiles(store.import_profile(fp).profile_id)
    ))
    btn_exp.config(command=lambda: (
        state['current_id'] and (fp := filedialog.asksaveasfilename(title='Export Profile', defaultextension='.json', filetypes=[('JSON', '*.json')], parent=d)) and
        store.export_profile(state['current_id'], fp)
    ))
    btn_up.config(command=lambda: _move_step(-1))
    btn_dn.config(command=lambda: _move_step(1))
    btn_tog.config(command=_toggle_step)
    btn_rm.config(command=_remove_step)
    btn_add.config(command=_add_step)
    btn_dry.config(command=lambda: _execute(True))
    btn_run.config(command=lambda: _execute(False))
    btn_cancel.config(command=lambda: state['cancel_event'] and state['cancel_event'].set())
    prof_list.bind('<<ListboxSelect>>', _on_prof_sel)
    step_tree.bind('<<TreeviewSelect>>', _on_step_sel)
    d.bind('<Escape>', lambda _e: d.destroy())

    _refresh_profiles()
    return d
