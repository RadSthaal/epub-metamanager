"""Tkinter/ttk dialog for managing and running Batch Processing Profiles in the background."""

from __future__ import annotations

import threading
import tkinter as tk
import uuid
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

import batch_profiles as bp
import operations as ops


def open_batch_profiles_dialog(app, parent=None):
    """Open the cohesive Batch Processing Profiles dialog with Dry Run and background execution."""
    cfg_dir = Path(getattr(app, 'cfg_dir', Path.home() / '.config' / 'EPUBMetaManager'))
    store = bp.ProfileStore(cfg_dir / 'batch_profiles.json')
    if not store.list_profiles():
        store.put(bp.make_default_cleanup_and_style_profile())

    d = app.create_dialog('Batch Processing Profiles', 980, 680, parent=(parent or app), modal=False, resizable=True)
    state = {'current_id': None, 'cancel_event': None, 'running': False}

    # Layout: left profile list, right step editor + run controls + report
    split = ttk.PanedWindow(d, orient='horizontal')
    split.pack(fill='both', expand=True, padx=10, pady=8)

    left = ttk.LabelFrame(split, text='Profiles', width=240)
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

    step_frame = ttk.LabelFrame(right, text='Ordered Steps')
    step_frame.pack(fill='both', expand=True, pady=(0, 4))
    step_tree = ttk.Treeview(step_frame, columns=('enabled', 'op', 'label'), show='headings', height=8)
    step_tree.heading('enabled', text='On')
    step_tree.heading('op', text='Operation')
    step_tree.heading('label', text='Label')
    step_tree.column('enabled', width=44, anchor='center')
    step_tree.column('op', width=180)
    step_tree.column('label', width=280)
    step_tree.pack(side='left', fill='both', expand=True, padx=4, pady=4)
    sbtns = ttk.Frame(step_frame)
    sbtns.pack(side='right', fill='y', padx=4, pady=4)
    btn_up = ttk.Button(sbtns, text='Up')
    btn_dn = ttk.Button(sbtns, text='Down')
    btn_tog = ttk.Button(sbtns, text='Toggle')
    btn_rm = ttk.Button(sbtns, text='Remove')
    btn_add = ttk.Button(sbtns, text='Add Step…')
    for b in (btn_up, btn_dn, btn_tog, btn_rm, btn_add):
        b.pack(fill='x', pady=2)

    run_bar = ttk.Frame(right)
    run_bar.pack(fill='x', pady=4)
    scope_var = tk.StringVar(value='selected')
    ttk.Radiobutton(run_bar, text='Selected books', value='selected', variable=scope_var).pack(side='left', padx=4)
    ttk.Radiobutton(run_bar, text='All loaded books', value='all', variable=scope_var).pack(side='left', padx=4)
    btn_dry = ttk.Button(run_bar, text='Dry Run')
    btn_run = ttk.Button(run_bar, text='Run Profile')
    btn_cancel = ttk.Button(run_bar, text='Cancel', state='disabled')
    btn_cancel.pack(side='right', padx=3)
    btn_run.pack(side='right', padx=3)
    btn_dry.pack(side='right', padx=3)

    prog_lbl = ttk.Label(right, text='Ready.', style='Muted.TLabel')
    prog_lbl.pack(fill='x')

    rep_frame = ttk.LabelFrame(right, text='Processing Report')
    rep_text = tk.Text(rep_frame, wrap='word', height=12, font=('TkFixedFont', 9))
    rep_vs = ttk.Scrollbar(rep_frame, orient='vertical', command=rep_text.yview)
    rep_text.configure(yscrollcommand=rep_vs.set)
    rep_text.pack(side='left', fill='both', expand=True)
    rep_vs.pack(side='right', fill='y')
    rep_frame.pack(fill='both', expand=True, pady=(4, 0))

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
            step_tree.insert('', 'end', iid=str(i), values=('Yes' if s.enabled else 'No', s.operation_id, s.label))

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
        op_ids = ops.DEFAULT_OPERATION_REGISTRY.ids()
        chosen = simpledialog.askstring('Add Step', f'Enter operation ID:\n{", ".join(op_ids)}', parent=d)
        if not chosen or chosen.strip() not in op_ids:
            return
        cid = chosen.strip()
        prof = store.get(state['current_id'])
        cap = ops.DEFAULT_OPERATION_REGISTRY.get(cid).capability
        steps = list(prof.steps) + [bp.ProfileStep(uuid.uuid4().hex[:8], cid, cap.label, True, {})]
        store.put(bp.BatchProfile(prof.profile_id, prof.name, prof.description, tuple(steps), prof.policy))
        _refresh_steps()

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
            f'Execute profile "{prof.name}" on {len(targets)} book(s) with backup and validation?',
            parent=d,
        ):
            return
        ev = threading.Event()
        state['cancel_event'] = ev
        state['running'] = True
        btn_dry.config(state='disabled')
        btn_run.config(state='disabled')
        btn_cancel.config(state='normal')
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
                    prog_lbl.config(text=f'Completed ({len(rep.documents)} document(s), {rep.elapsed_ms:.0f} ms).')
                    _set_report(rep.to_text())
                else:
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
    d.bind('<Escape>', lambda _e: d.destroy())

    _refresh_profiles()
    return d
