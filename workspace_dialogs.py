"""Tkinter/ttk interactive dialogs for EPUB Stage E/F operations.

Provides:
- add_step_to_batch_profile: append a declarative ProfileStep to a saved Batch Processing Profile.
- open_content_editor_dialog: Structured Find & Replace, Repeated Content, and Safe Element Removal.
- open_epub_repair_dialog: Safe EPUB Repair proposals, ambiguous skips, selective apply.
- open_image_optimizer_dialog: Read-only resource analysis, Dry Run preview, lossless/lossy optimization.
- open_epub_modernizer_dialog: Conservative EPUB 2 -> EPUB 3 migration with optional EPUBCheck gate.
"""

from __future__ import annotations

import threading
import tkinter as tk
import uuid
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any

import batch_profiles as bp
import content_editor as cedit
import content_search as csearch
import epub_modernizer as emod
import epub_repair as erep
import image_optimizer as iopt
import operations as ops
import persistence as tx


def _resolve_epub_path(app: Any, book_or_path: Any, title: str, parent: Any) -> Path | None:
    if book_or_path is None:
        messagebox.showinfo(title, 'Select an EPUB document first.', parent=(parent or app))
        return None
    p = Path(book_or_path.path if hasattr(book_or_path, 'path') else book_or_path).resolve()
    if not p.name.lower().endswith('.epub'):
        messagebox.showinfo(title, f'{title} is available for EPUB files only.', parent=(parent or app))
        return None
    if not p.exists():
        messagebox.showerror(title, f'File not found: {p}', parent=(parent or app))
        return None
    return p


def _post_ui(app: Any, fn: Any) -> None:
    if hasattr(app, '_post'):
        app._post(fn)
    else:
        try:
            app.after(0, fn)
        except Exception:
            pass


def _ui_alive(app: Any, dlg: Any) -> bool:
    alive = app._ui_alive() if hasattr(app, '_ui_alive') else True
    try:
        return bool(alive and dlg.winfo_exists())
    except Exception:
        return False


def _epubcheck_config(app: Any) -> tuple[str, str]:
    try:
        import dialogs
        settings = getattr(app, 'settings', {}) or {}
        jar = str(dialogs.detect_epubcheck_jar(settings.get('epubcheck_jar', '')) or '')
        java = str(dialogs.detect_java_executable(settings.get('java_path', '')) or 'java')
        return jar, java
    except Exception:
        return '', 'java'


def _set_text_readonly(widget: tk.Text, content: str) -> None:
    widget.config(state='normal')
    widget.delete('1.0', 'end')
    widget.insert('1.0', content)
    widget.config(state='disabled')


def _reload_if_supported(app: Any, path: Path) -> None:
    if hasattr(app, 'reload_path'):
        try:
            app.reload_path(path)
            return
        except Exception:
            pass
    if hasattr(app, 'books') and hasattr(app, 'replace_loaded_book'):
        try:
            import documents
            target = path.resolve()
            for b in list(app.books.values()):
                if Path(b.path).resolve() == target:
                    if not getattr(b, 'dirty', False):
                        reloaded = documents.open_document(b.path)
                        app.replace_loaded_book(b, reloaded)
                    else:
                        b.needs_reload = True
                    break
        except Exception:
            pass


def _format_bytes(num: int) -> str:
    n = float(num)
    for unit in ('B', 'KB', 'MB', 'GB'):
        if abs(n) < 1024.0 or unit == 'GB':
            return f'{n:.0f} {unit}' if unit == 'B' else f'{n:.1f} {unit}'
        n /= 1024.0
    return f'{num} B'


def add_step_to_batch_profile(
    app: Any,
    step: bp.ProfileStep,
    parent: Any = None,
    *,
    scope_note: str = '',
) -> bool:
    """Prompt the user to append *step* to an existing or newly created Batch Processing Profile."""
    cfg_dir = Path(getattr(app, 'cfg_dir', Path.home() / '.config' / 'EPUBMetaManager'))
    store = bp.ProfileStore(cfg_dir / 'batch_profiles.json')
    profiles = store.list_profiles()
    if not profiles:
        default_prof = bp.make_default_cleanup_and_style_profile()
        store.put(default_prof)
        profiles = store.list_profiles()

    owner = parent or app
    dlg = app.create_dialog('Add Step to Batch Profile', 480, 330 if scope_note else 300, parent=owner, modal=True, resizable=False)
    result = {'saved': False}

    ttk.Label(
        dlg, text=f'Operation: {step.label or step.operation_id}', wraplength=440,
    ).pack(anchor='w', padx=12, pady=(10, 4))
    if scope_note:
        ttk.Label(
            dlg, text=scope_note, wraplength=440, style='Muted.TLabel', justify='left',
        ).pack(anchor='w', padx=12, pady=(0, 6))

    choice_var = tk.StringVar(value='existing')
    rb_ex = ttk.Radiobutton(dlg, text='Append to existing profile:', value='existing', variable=choice_var)
    rb_ex.pack(anchor='w', padx=12, pady=(4, 2))

    names = [p.name for p in profiles]
    name_to_id = {p.name: p.profile_id for p in profiles}
    prof_var = tk.StringVar(value=names[0])
    prof_cb = ttk.Combobox(dlg, textvariable=prof_var, values=names, state='readonly')
    prof_cb.pack(fill='x', padx=28, pady=(0, 8))

    rb_new = ttk.Radiobutton(dlg, text='Create new profile named:', value='new', variable=choice_var)
    rb_new.pack(anchor='w', padx=12, pady=(2, 2))
    new_name_var = tk.StringVar(value=f'Custom: {step.label or step.operation_id}')
    new_ent = ttk.Entry(dlg, textvariable=new_name_var)
    new_ent.pack(fill='x', padx=28, pady=(0, 8))

    def _toggle_mode(*_a: Any) -> None:
        if choice_var.get() == 'existing':
            prof_cb.config(state='readonly')
            new_ent.config(state='disabled')
        else:
            prof_cb.config(state='disabled')
            new_ent.config(state='normal')

    choice_var.trace_add('write', _toggle_mode)
    _toggle_mode()

    bt = ttk.Frame(dlg)
    bt.pack(side='bottom', fill='x', padx=12, pady=(4, 10))

    def _confirm() -> None:
        try:
            if choice_var.get() == 'existing':
                pid = name_to_id.get(prof_var.get())
                target = store.get(pid) if pid else None
                if target is None:
                    messagebox.showwarning('Add to Profile', 'Select a valid profile.', parent=dlg)
                    return
                updated = bp.BatchProfile(
                    profile_id=target.profile_id,
                    name=target.name,
                    description=target.description,
                    steps=tuple(target.steps) + (step,),
                    policy=target.policy,
                )
                store.put(updated)
                result['saved'] = True
                messagebox.showinfo(
                    'Added to Profile',
                    f'Added "{step.label or step.operation_id}" to "{target.name}".',
                    parent=dlg,
                )
            else:
                nm = new_name_var.get().strip()
                if not nm:
                    messagebox.showwarning('Add to Profile', 'Enter a profile name.', parent=dlg)
                    return
                new_prof = bp.BatchProfile(
                    profile_id=uuid.uuid4().hex[:12],
                    name=nm,
                    description='Created from interactive EPUB tool.',
                    steps=(step,),
                )
                store.put(new_prof)
                result['saved'] = True
                messagebox.showinfo(
                    'Profile Created',
                    f'Created profile "{nm}" with "{step.label or step.operation_id}".',
                    parent=dlg,
                )
            dlg.destroy()
        except Exception as exc:
            messagebox.showerror('Batch Profile Error', str(exc), parent=dlg)

    ttk.Button(bt, text='Add Step', command=_confirm).pack(side='right', padx=(4, 0))
    ttk.Button(bt, text='Cancel', command=dlg.destroy).pack(side='right')
    dlg.bind('<Escape>', lambda _e: dlg.destroy())
    dlg.wait_window()
    return bool(result['saved'])


def open_content_editor_dialog(
    app: Any,
    book_or_path: Any,
    *,
    initial_query: str = '',
    initial_replacement: str = '',
    initial_tab: str = 'find_replace',
    initial_entry: str = '',
    parent: Any = None,
) -> Any:
    """Open the Advanced Content Editor dialog (Find & Replace, Repeated Content, Safe Element Removal)."""
    target_path = _resolve_epub_path(app, book_or_path, 'Advanced Content Editor', parent)
    if target_path is None:
        return None

    d = app.create_dialog(
        f'Advanced Content Editor — {target_path.name}', 980, 680,
        parent=(parent or app), modal=False, resizable=True,
    )
    d.minsize(720, 500)

    state: dict[str, Any] = {
        'running': False,
        'cancel_event': None,
        'fr_plan': None,
        'fr_checked': set(),
        'fr_items': {},
        'rep_groups': (),
        'rep_occ_map': {},
        'rm_plan': None,
        'rm_checked': set(),
        'rm_items': {},
    }
    fr_lc = ops.ApprovalLifecycle()
    rm_lc = ops.ApprovalLifecycle()

    # Bottom status & close bar reserved BEFORE expandable content
    bt = ttk.Frame(d)
    bt.pack(side='bottom', fill='x', padx=10, pady=(4, 8))
    status_var = tk.StringVar(value='Ready. Review all proposals before applying changes.')
    ttk.Label(bt, textvariable=status_var, style='Muted.TLabel', anchor='w').pack(side='left', fill='x', expand=True)
    btn_cancel_task = ttk.Button(bt, text='Cancel Task', state='disabled')
    btn_cancel_task.pack(side='right', padx=(4, 4))
    ttk.Button(bt, text='Close', command=d.destroy).pack(side='right')

    def _cancel_task() -> None:
        fr_lc.cancel()
        rm_lc.cancel()
        ev = state.get('cancel_event')
        if ev is not None:
            ev.set()
            status_var.set('Cancelling…')

    btn_cancel_task.config(command=_cancel_task)

    nb = ttk.Notebook(d)
    nb.pack(fill='both', expand=True, padx=10, pady=(8, 4))

    # --- Shared Editorial Protection variables ---
    prot_copy = tk.BooleanVar(value=True)
    prot_attr = tk.BooleanVar(value=True)
    prot_pub = tk.BooleanVar(value=True)
    prot_legal = tk.BooleanVar(value=True)
    override_ed = tk.BooleanVar(value=False)

    def _build_policy() -> cedit.EditorialProtectionPolicy:
        return cedit.EditorialProtectionPolicy(
            protect_copyright=bool(prot_copy.get()),
            protect_attribution=bool(prot_attr.get()),
            protect_publisher=bool(prot_pub.get()),
            protect_legal=bool(prot_legal.get()),
        )

    jar_found, _java_found = _epubcheck_config(app)
    use_epubcheck = tk.BooleanVar(value=False)

    # =====================================================================
    # Tab 1: Structured Find & Replace
    # =====================================================================
    tab_fr = ttk.Frame(nb)
    nb.add(tab_fr, text='Find & Replace')

    fr_top = ttk.LabelFrame(tab_fr, text='1. Search & Replace  (leave Replace empty to remove matched text)')
    fr_top.pack(fill='x', padx=8, pady=(6, 4))

    q_var = tk.StringVar(value=initial_query)
    rep_var = tk.StringVar(value=initial_replacement)
    case_var = tk.BooleanVar(value=False)
    word_var = tk.BooleanVar(value=False)
    regex_var = tk.BooleanVar(value=False)

    gr0 = ttk.Frame(fr_top)
    gr0.pack(fill='x', padx=6, pady=3)
    ttk.Label(gr0, text='Find:', width=10).pack(side='left')
    fr_query_ent = ttk.Entry(gr0, textvariable=q_var)
    fr_query_ent.pack(side='left', fill='x', expand=True, padx=(0, 8))
    ttk.Label(gr0, text='Replace:', width=9).pack(side='left')
    ttk.Entry(gr0, textvariable=rep_var).pack(side='left', fill='x', expand=True)

    gr1 = ttk.Frame(fr_top)
    gr1.pack(fill='x', padx=6, pady=2)
    ttk.Checkbutton(gr1, text='Case sensitive', variable=case_var).pack(side='left', padx=(0, 10))
    ttk.Checkbutton(gr1, text='Whole word', variable=word_var).pack(side='left', padx=(0, 10))
    ttk.Checkbutton(gr1, text='Regex', variable=regex_var).pack(side='left', padx=(0, 14))
    ttk.Label(gr1, text='Protect:').pack(side='left', padx=(0, 4))
    ttk.Checkbutton(gr1, text='Copyright', variable=prot_copy).pack(side='left', padx=3)
    ttk.Checkbutton(gr1, text='Attribution', variable=prot_attr).pack(side='left', padx=3)
    ttk.Checkbutton(gr1, text='Publisher', variable=prot_pub).pack(side='left', padx=3)
    ttk.Checkbutton(gr1, text='Legal', variable=prot_legal).pack(side='left', padx=3)

    gr2 = ttk.Frame(fr_top)
    gr2.pack(fill='x', padx=6, pady=(1, 4))
    ttk.Checkbutton(gr2, text='Allow overriding editorial protection warnings', variable=override_ed).pack(side='left', padx=(0, 12))
    ec_cb = ttk.Checkbutton(
        gr2, text='Validate with EPUBCheck' + ('' if jar_found else ' (not configured)'),
        variable=use_epubcheck, state=('normal' if jar_found else 'disabled'),
    )
    ec_cb.pack(side='left')

    fr_btns = ttk.Frame(tab_fr)
    fr_btns.pack(fill='x', padx=8, pady=3)
    btn_fr_plan = ttk.Button(fr_btns, text='Plan Edits')
    btn_fr_toggle = ttk.Button(fr_btns, text='Toggle Selected', state='disabled')
    btn_fr_safe = ttk.Button(fr_btns, text='Select Safe', state='disabled')
    btn_fr_clear = ttk.Button(fr_btns, text='Clear Selection', state='disabled')
    btn_fr_apply = ttk.Button(fr_btns, text='Apply Selected…', state='disabled')
    btn_fr_batch = ttk.Button(fr_btns, text='Add to Batch Profile…')
    for b in (btn_fr_plan, btn_fr_toggle, btn_fr_safe, btn_fr_clear):
        b.pack(side='left', padx=(0, 4))
    btn_fr_batch.pack(side='right', padx=(4, 0))
    btn_fr_apply.pack(side='right', padx=(4, 0))

    fr_counts_var = tk.StringVar(value='Steps: 1. Search -> 2. Plan Edits -> 3. Review & Approve -> 4. Apply Selected')
    ttk.Label(tab_fr, textvariable=fr_counts_var, style='Muted.TLabel', anchor='w').pack(fill='x', padx=8, pady=(0, 2))

    fr_split = ttk.PanedWindow(tab_fr, orient='vertical')
    fr_split.pack(fill='both', expand=True, padx=8, pady=(2, 6))

    fr_tv_frame = ttk.Frame(fr_split)
    fr_cols = ('sel', 'entry', 'para', 'flags', 'before', 'after')
    fr_tv = ttk.Treeview(fr_tv_frame, columns=fr_cols, show='headings', selectmode='extended', height=10)
    for col, txt, w in (
        ('sel', 'Approve', 62), ('entry', 'Chapter / File', 175), ('para', 'Location', 90),
        ('flags', 'Protection', 145), ('before', 'Before', 210), ('after', 'After', 210),
    ):
        fr_tv.heading(col, text=txt)
        fr_tv.column(col, width=w, anchor=('center' if col == 'sel' else 'w'))
    fr_vs = ttk.Scrollbar(fr_tv_frame, orient='vertical', command=fr_tv.yview)
    fr_tv.configure(yscrollcommand=fr_vs.set)
    fr_tv.pack(side='left', fill='both', expand=True)
    fr_vs.pack(side='right', fill='y')
    fr_split.add(fr_tv_frame, weight=3)

    fr_detail_frame = ttk.LabelFrame(fr_split, text='Before / After Context for Highlighted Row')
    fr_detail = tk.Text(fr_detail_frame, height=6, wrap='word', font=('TkFixedFont', 9), state='disabled')
    try:
        fr_detail.tag_configure('removed_hl', background='#fde2e1', foreground='#8a1c1c')
        fr_detail.tag_configure('added_hl', background='#e2f5e6', foreground='#175c2b')
    except Exception:
        pass
    fr_dvs = ttk.Scrollbar(fr_detail_frame, orient='vertical', command=fr_detail.yview)
    fr_detail.configure(yscrollcommand=fr_dvs.set)
    fr_detail.pack(side='left', fill='both', expand=True, padx=4, pady=4)
    fr_dvs.pack(side='right', fill='y', pady=4)
    fr_split.add(fr_detail_frame, weight=1)

    def _set_running(flag: bool) -> None:
        state['running'] = flag
        st = 'disabled' if flag else 'normal'
        btn_fr_plan.config(state=st)
        btn_rep_scan.config(state=st)
        btn_rm_plan.config(state=st)
        btn_cancel_task.config(state=('normal' if flag else 'disabled'))
        if flag:
            btn_fr_apply.config(state='disabled')
            btn_rm_apply.config(state='disabled')
        else:
            btn_fr_apply.config(state=('normal' if (fr_lc.approved_plan is not None and state['fr_checked']) else 'disabled'))
            btn_rm_apply.config(state=('normal' if (rm_lc.approved_plan is not None and state['rm_checked']) else 'disabled'))

    def _update_fr_counts() -> None:
        pl = state['fr_plan']
        total = len(pl.items) if pl is not None else 0
        approved = len(state['fr_checked'])
        try:
            rows_sel = len(fr_tv.selection() or ())
        except Exception:
            rows_sel = 0
        if pl is None:
            fr_counts_var.set('Steps: 1. Search -> 2. Plan Edits -> 3. Review & Approve -> 4. Apply Selected')
        elif total == 0:
            fr_counts_var.set('No matching text found in this book. Adjust search terms or options and click Plan Edits.')
        else:
            fr_counts_var.set(
                f'{total} match(es) found  |  {approved} approved to change  |  {rows_sel} row(s) highlighted in table'
            )

    def _render_fr_rows() -> None:
        fr_tv.delete(*fr_tv.get_children())
        pl = state['fr_plan']
        state['fr_items'].clear()
        if pl is None:
            _update_fr_counts()
            return
        for it in pl.items:
            state['fr_items'][it.edit_id] = it
            mark = 'Yes' if it.edit_id in state['fr_checked'] else 'No'
            flags = 'BLOCKED' if it.technical_block else (', '.join(it.editorial_flags) or 'Safe')
            fr_tv.insert('', 'end', iid=it.edit_id, values=(
                mark, it.entry, it.paragraph_id, flags,
                it.before.replace('\n', ' ')[:120],
                (it.after.replace('\n', ' ')[:120] if it.after else '(removed)'),
            ))
        btn_fr_toggle.config(state=('normal' if pl.items else 'disabled'))
        btn_fr_safe.config(state=('normal' if pl.items else 'disabled'))
        btn_fr_clear.config(state=('normal' if pl.items else 'disabled'))
        btn_fr_apply.config(state=('normal' if state['fr_checked'] else 'disabled'))
        _update_fr_counts()

    def _on_fr_select(_ev: Any = None) -> None:
        _update_fr_counts()
        sel = fr_tv.selection()
        if not sel:
            return
        it = state['fr_items'].get(sel[0])
        if it is None:
            return
        prot_line = (
            f'Protected (cannot modify): {it.technical_block}\n'
            if it.technical_block else
            (f'Protection warning: {", ".join(it.editorial_flags)}\n' if it.editorial_flags else 'Protection: Safe to modify\n')
        )
        try:
            fr_detail.config(state='normal')
            fr_detail.delete('1.0', 'end')
            fr_detail.insert('end', 'BEFORE:\n')
            fr_detail.insert('end', f'{it.before}\n\n', ('removed_hl',))
            fr_detail.insert('end', 'AFTER:\n')
            fr_detail.insert('end', f'{it.after if it.after else "(text removed)"}\n\n', ('added_hl',))
            fr_detail.insert('end', prot_line)
            fr_detail.insert('end', f'Location: {it.entry}  #{it.paragraph_id}  |  Kind: {it.kind}  |  ID: {it.edit_id}')
            fr_detail.config(state='disabled')
        except Exception:
            _set_text_readonly(fr_detail, f'BEFORE:\n{it.before}\n\nAFTER:\n{it.after}\n\n{prot_line}')

    def _fr_toggle_selected() -> None:
        sel = fr_tv.selection()
        for eid in sel:
            it = state['fr_items'].get(eid)
            if it is None:
                continue
            if it.technical_block:
                continue
            if eid in state['fr_checked']:
                state['fr_checked'].remove(eid)
            else:
                if it.editorial_flags and not override_ed.get():
                    continue
                state['fr_checked'].add(eid)
        _render_fr_rows()
        status_var.set(f'{len(state["fr_checked"])} edit(s) approved to change.')

    def _fr_select_safe() -> None:
        pl = state['fr_plan']
        if pl is None:
            return
        state['fr_checked'] = {
            it.edit_id for it in pl.items if not it.technical_block and not it.editorial_flags
        }
        _render_fr_rows()
        status_var.set(f'Approved {len(state["fr_checked"])} safe edit(s).')

    def _fr_clear_sel() -> None:
        state['fr_checked'].clear()
        _render_fr_rows()
        status_var.set('Cleared approved changes.')

    def _fr_cfg() -> dict[str, Any]:
        pol = _build_policy()
        return {
            'kind': 'find_replace',
            'query': q_var.get(),
            'replacement': rep_var.get(),
            'case_sensitive': bool(case_var.get()),
            'whole_word': bool(word_var.get()),
            'regex': bool(regex_var.get()),
            'policy': {
                'protect_copyright': pol.protect_copyright,
                'protect_attribution': pol.protect_attribution,
                'protect_publisher': pol.protect_publisher,
                'protect_legal': pol.protect_legal,
            },
        }

    def _rm_cfg() -> dict[str, Any]:
        pol = _build_policy()
        return {
            'kind': 'remove_element',
            'entry_path': rm_entry_var.get().strip(),
            'element_id': rm_id_var.get().strip(),
            'policy': {
                'protect_copyright': pol.protect_copyright,
                'protect_attribution': pol.protect_attribution,
                'protect_publisher': pol.protect_publisher,
                'protect_legal': pol.protect_legal,
            },
        }

    def _ce_val_policy() -> tuple[bool, str, str]:
        if not use_epubcheck.get():
            return (False, '', 'java')
        j_cur, jv_cur = _epubcheck_config(app)
        return (True, j_cur, jv_cur)

    def _on_ce_policy_changed(*_a) -> None:
        new_pol = _ce_val_policy()
        for lc, cfg_fn, op_id, inv_fn in (
            (fr_lc, _fr_cfg, 'content.find_replace', _invalidate_fr_plan),
            (rm_lc, _rm_cfg, 'content.remove_element', _invalidate_rm_plan),
        ):
            if lc.active_request is not None:
                lc.invalidate('policy_changed')
            elif lc.approved_plan is not None:
                if not lc.rebind_stronger_policy(
                    current_path=target_path, current_config=cfg_fn(),
                    current_operation=op_id, new_policy=new_pol,
                ):
                    inv_fn()

    use_epubcheck.trace_add('write', _on_ce_policy_changed)

    def _do_fr_plan() -> None:
        if state['running']:
            return
        query = q_var.get()
        if not query:
            messagebox.showinfo('Find & Replace', 'Enter search text to plan edits.', parent=d)
            return
        opts = csearch.SearchOptions(
            case_sensitive=bool(case_var.get()),
            whole_word=bool(word_var.get()),
            regex=bool(regex_var.get()),
        )
        pol = _build_policy()
        repl = rep_var.get()
        cfg = _fr_cfg()
        val_pol = _ce_val_policy()
        req = fr_lc.begin('content.find_replace', target_path, cfg, validation_policy=val_pol)
        cev = threading.Event()
        state['cancel_event'] = cev
        state['fr_plan'] = None
        state['fr_checked'].clear()
        _set_running(True)
        status_var.set('Planning structured edits…')

        def _worker() -> None:
            try:
                pl = cedit.plan_find_replace(target_path, query, repl, opts, policy=pol)
                err = ''
            except Exception as exc:
                pl, err = None, str(exc)

            def _done() -> None:
                if not _ui_alive(app, d):
                    return
                if err:
                    if req.generation == fr_lc.generation:
                        fr_lc.invalidate('error')
                    _set_running(False)
                    status_var.set(f'Plan failed: {err}')
                    messagebox.showerror('Plan Edits Error', err, parent=d)
                    return
                accepted = fr_lc.accept(req, pl, current_config=_fr_cfg(), current_policy=_ce_val_policy())
                _set_running(False)
                if not accepted:
                    btn_fr_apply.config(state='disabled')
                    status_var.set('Search settings changed while planning — outdated results discarded.')
                    return
                state['fr_plan'] = pl
                state['fr_checked'] = {
                    it.edit_id for it in pl.items if not it.technical_block and not it.editorial_flags
                }
                _render_fr_rows()
                status_var.set(
                    f'Found {len(pl.items)} proposed edit(s); {len(state["fr_checked"])} safe selected.'
                )
            _post_ui(app, _done)

        threading.Thread(target=_worker, daemon=True).start()

    def _do_fr_apply() -> None:
        if state['running']:
            return
        req_ec = bool(use_epubcheck.get())
        jar_cur, java_cur = _epubcheck_config(app)
        if req_ec and not jar_cur:
            msg = 'Official EPUBCheck validation is unavailable: epubcheck.jar is not configured or not found.'
            status_var.set(f'Apply refused: {msg}')
            messagebox.showerror('Apply Edits Refused', msg, parent=d)
            return
        cur_cfg = _fr_cfg()
        pl, stale_err = fr_lc.verify_for_apply(
            current_path=target_path, current_config=cur_cfg,
            current_operation='content.find_replace', current_policy=(req_ec, jar_cur if req_ec else '', java_cur if req_ec else 'java'),
        )
        if stale_err or pl is None:
            _invalidate_fr_plan()
            status_var.set(stale_err or 'Re-plan edits before applying.')
            return
        chosen = [it.edit_id for it in pl.items if it.edit_id in state['fr_checked']]
        if not chosen:
            messagebox.showinfo('Find & Replace', 'Select at least one proposed edit.', parent=d)
            return
        if not messagebox.askyesno(
            'Apply Structured Edits',
            f'Apply {len(chosen)} selected edit(s) to {target_path.name} with backup and validation?',
            parent=d,
        ):
            return
        jar = jar_cur if req_ec else ''
        do_override = bool(override_ed.get())
        do_backup = bool((getattr(app, 'settings', {}) or {}).get('backup', True))
        cev = threading.Event()
        state['cancel_event'] = cev
        _set_running(True)
        status_var.set('Applying structured edits…')

        def _worker() -> None:
            try:
                res = cedit.apply_content_edits(
                    pl, chosen, backup=do_backup, validate_native=True,
                    epubcheck_jar=jar, java_path=java_cur, require_epubcheck=req_ec,
                    override_editorial=do_override, expected_params=cur_cfg, cancel=cev.is_set,
                )
                err = ''
            except Exception as exc:
                res, err = None, str(exc)

            def _done() -> None:
                if not _ui_alive(app, d):
                    return
                _set_running(False)
                if err:
                    status_var.set(f'Apply refused/failed: {err}')
                    messagebox.showerror('Apply Edits Error', err, parent=d)
                    return
                msg = f'Applied {res.applied_count} edit(s) across {len(res.changed_entries)} entry(ies).'
                if res.backup_path:
                    msg += f'\nBackup: {res.backup_path.name}'
                if res.warning:
                    msg += f'\nWarning: {res.warning}'
                status_var.set(msg.replace('\n', ' | '))
                fr_lc.invalidate('applied')
                state['fr_plan'] = None
                state['fr_checked'].clear()
                _render_fr_rows()
                _reload_if_supported(app, target_path)
                messagebox.showinfo('Edits Applied', msg, parent=d)
            _post_ui(app, _done)

        threading.Thread(target=_worker, daemon=True).start()

    def _do_fr_batch() -> None:
        query = q_var.get()
        if not query:
            messagebox.showinfo('Add to Batch Profile', 'Enter search text first.', parent=d)
            return
        req_ec = bool(use_epubcheck.get())
        params = {
            'query': query,
            'replacement': rep_var.get(),
            'case_sensitive': bool(case_var.get()),
            'whole_word': bool(word_var.get()),
            'regex': bool(regex_var.get()),
            'protect_copyright': bool(prot_copy.get()),
            'protect_attribution': bool(prot_attr.get()),
            'protect_publisher': bool(prot_pub.get()),
            'protect_legal': bool(prot_legal.get()),
            'override_editorial': bool(override_ed.get()),
            'validate_native': True,
            'require_epubcheck': req_ec,
            'epubcheck_jar': (jar_found if req_ec else ''),
            'java_path': _java_found,
        }
        step = bp.ProfileStep(
            step_id=uuid.uuid4().hex[:8],
            operation_id='content.find_replace',
            label=f'Find & Replace: {query[:28]!r} -> {rep_var.get()[:24]!r}',
            params=params,
            enabled=True,
        )
        pl = state.get('fr_plan')
        eligible_cnt = (
            sum(1 for it in pl.items if not it.technical_block and (override_ed.get() or not it.editorial_flags))
            if pl is not None else None
        )
        checked_cnt = len(state.get('fr_checked') or ())
        if eligible_cnt is not None and checked_cnt < eligible_cnt:
            scope_note = (
                f'Note: Saved rules apply to ALL eligible matches across target books '
                f'(currently {eligible_cnt} eligible in this book; {checked_cnt} checked manually). '
                f'Individual row checkboxes are not saved across books.'
            )
        else:
            scope_note = (
                'Note: Saved rules apply to all eligible matches in each target book '
                '(editorial protection and validation settings are preserved).'
            )
        add_step_to_batch_profile(app, step, parent=d, scope_note=scope_note)

    def _invalidate_fr_plan(*_a) -> None:
        had = fr_lc.invalidate('settings_changed') or state['fr_plan'] is not None or bool(state['fr_checked'])
        state['fr_plan'] = None
        state['fr_checked'].clear()
        btn_fr_apply.config(state='disabled')
        if had:
            _render_fr_rows()
            btn_fr_apply.config(state='disabled')
            status_var.set('Search settings changed — click Plan Edits to re-plan before applying.')

    for _v in (q_var, rep_var, case_var, word_var, regex_var, prot_copy, prot_attr, prot_pub, prot_legal):
        _v.trace_add('write', _invalidate_fr_plan)

    fr_tv.bind('<<TreeviewSelect>>', _on_fr_select)
    fr_tv.bind('<Double-1>', lambda _e: _fr_toggle_selected())
    btn_fr_plan.config(command=_do_fr_plan)
    btn_fr_toggle.config(command=_fr_toggle_selected)
    btn_fr_safe.config(command=_fr_select_safe)
    btn_fr_clear.config(command=_fr_clear_sel)
    btn_fr_apply.config(command=_do_fr_apply)
    btn_fr_batch.config(command=_do_fr_batch)

    # =====================================================================
    # Tab 2: Repeated Content (read-only analysis + handoffs)
    # =====================================================================
    tab_rep = ttk.Frame(nb)
    nb.add(tab_rep, text='Repeated Content')

    rep_ctrl = ttk.Frame(tab_rep)
    rep_ctrl.pack(fill='x', padx=8, pady=6)
    ttk.Label(rep_ctrl, text='Minimum length:').pack(side='left')
    min_len_var = tk.StringVar(value='4')
    ttk.Spinbox(rep_ctrl, from_=2, to=500, textvariable=min_len_var, width=6).pack(side='left', padx=(4, 10))
    btn_rep_scan = ttk.Button(rep_ctrl, text='Scan Repeated Content')
    btn_rep_scan.pack(side='left', padx=(0, 8))
    btn_rep_to_fr = ttk.Button(rep_ctrl, text='Send to Find & Replace', state='disabled')
    btn_rep_to_rm = ttk.Button(rep_ctrl, text='Propose Removal…', state='disabled')
    btn_rep_to_rm.pack(side='right', padx=(4, 0))
    btn_rep_to_fr.pack(side='right', padx=(4, 0))

    rep_split = ttk.PanedWindow(tab_rep, orient='horizontal')
    rep_split.pack(fill='both', expand=True, padx=8, pady=(0, 6))

    rg_frame = ttk.LabelFrame(rep_split, text='Repeated Groups (read-only)')
    rg_tv = ttk.Treeview(rg_frame, columns=('type', 'count', 'text'), show='headings', height=12)
    rg_tv.heading('type', text='Match')
    rg_tv.heading('count', text='Count')
    rg_tv.heading('text', text='Text')
    rg_tv.column('type', width=80)
    rg_tv.column('count', width=60, anchor='center')
    rg_tv.column('text', width=280)
    rg_vs = ttk.Scrollbar(rg_frame, orient='vertical', command=rg_tv.yview)
    rg_tv.configure(yscrollcommand=rg_vs.set)
    rg_tv.pack(side='left', fill='both', expand=True)
    rg_vs.pack(side='right', fill='y')
    rep_split.add(rg_frame, weight=2)

    ro_frame = ttk.LabelFrame(rep_split, text='Occurrences')
    ro_tv = ttk.Treeview(ro_frame, columns=('entry', 'anchor', 'role', 'text'), show='headings', height=12)
    for col, txt, w in (('entry', 'Entry', 150), ('anchor', 'Anchor', 80), ('role', 'Role', 80), ('text', 'Excerpt', 200)):
        ro_tv.heading(col, text=txt)
        ro_tv.column(col, width=w)
    ro_vs = ttk.Scrollbar(ro_frame, orient='vertical', command=ro_tv.yview)
    ro_tv.configure(yscrollcommand=ro_vs.set)
    ro_tv.pack(side='left', fill='both', expand=True)
    ro_vs.pack(side='right', fill='y')
    rep_split.add(ro_frame, weight=2)

    def _on_rg_select(_ev: Any = None) -> None:
        ro_tv.delete(*ro_tv.get_children())
        state['rep_occ_map'].clear()
        sel = rg_tv.selection()
        if not sel:
            btn_rep_to_fr.config(state='disabled')
            btn_rep_to_rm.config(state='disabled')
            return
        idx = int(sel[0].lstrip('g'))
        grp = state['rep_groups'][idx]
        for occ in grp.occurrences:
            ro_tv.insert('', 'end', iid=occ.occurrence_id, values=(
                occ.entry, occ.anchor, occ.role, occ.text.replace('\n', ' ')[:120],
            ))
            state['rep_occ_map'][occ.occurrence_id] = occ
        btn_rep_to_fr.config(state='normal')
        btn_rep_to_rm.config(state='normal')

    def _do_rep_scan() -> None:
        if state['running']:
            return
        try:
            ml = max(2, int(min_len_var.get()))
        except ValueError:
            ml = 4
        _set_running(True)
        status_var.set('Scanning for repeated content…')

        def _worker() -> None:
            try:
                groups = cedit.detect_repeated_content(target_path, min_len=ml)
                err = ''
            except Exception as exc:
                groups, err = (), str(exc)

            def _done() -> None:
                if not _ui_alive(app, d):
                    return
                _set_running(False)
                if err:
                    status_var.set(f'Scan failed: {err}')
                    messagebox.showerror('Repeated Content Error', err, parent=d)
                    return
                state['rep_groups'] = groups
                rg_tv.delete(*rg_tv.get_children())
                ro_tv.delete(*ro_tv.get_children())
                for i, g in enumerate(groups):
                    rg_tv.insert('', 'end', iid=f'g{i}', values=(
                        g.match_type, len(g.occurrences), g.canonical_text.replace('\n', ' ')[:120],
                    ))
                btn_rep_to_fr.config(state='disabled')
                btn_rep_to_rm.config(state='disabled')
                status_var.set(f'Found {len(groups)} repeated group(s) (read-only).')
            _post_ui(app, _done)

        threading.Thread(target=_worker, daemon=True).start()

    def _rep_send_fr() -> None:
        sel = rg_tv.selection()
        if not sel:
            return
        grp = state['rep_groups'][int(sel[0].lstrip('g'))]
        q_var.set(grp.canonical_text)
        nb.select(tab_fr)
        status_var.set('Sent repeated text to Find & Replace.')

    def _rep_send_rm() -> None:
        occ_sel = ro_tv.selection()
        if occ_sel:
            occ = state['rep_occ_map'].get(occ_sel[0])
            if occ is not None:
                rm_entry_var.set(occ.entry)
                rm_id_var.set(occ.anchor)
                nb.select(tab_rm)
                status_var.set(f'Loaded {occ.entry}#{occ.anchor} into Safe Element Removal.')
                return
        sel = rg_tv.selection()
        if sel:
            grp = state['rep_groups'][int(sel[0].lstrip('g'))]
            if grp.occurrences:
                occ = grp.occurrences[0]
                rm_entry_var.set(occ.entry)
                rm_id_var.set(occ.anchor)
                nb.select(tab_rm)
                status_var.set(f'Loaded {occ.entry}#{occ.anchor} into Safe Element Removal.')

    rg_tv.bind('<<TreeviewSelect>>', _on_rg_select)
    btn_rep_scan.config(command=_do_rep_scan)
    btn_rep_to_fr.config(command=_rep_send_fr)
    btn_rep_to_rm.config(command=_rep_send_rm)

    # =====================================================================
    # Tab 3: Safe Element Removal
    # =====================================================================
    tab_rm = ttk.Frame(nb)
    nb.add(tab_rm, text='Safe Element Removal')

    rm_top = ttk.LabelFrame(tab_rm, text='Target Element')
    rm_top.pack(fill='x', padx=8, pady=(6, 4))
    rm_entry_var = tk.StringVar(value=initial_entry)
    rm_id_var = tk.StringVar(value='')
    rm_row = ttk.Frame(rm_top)
    rm_row.pack(fill='x', padx=6, pady=4)
    ttk.Label(rm_row, text='Entry path:').pack(side='left', padx=(0, 4))
    ttk.Entry(rm_row, textvariable=rm_entry_var, width=32).pack(side='left', fill='x', expand=True, padx=(0, 10))
    ttk.Label(rm_row, text='Element id:').pack(side='left', padx=(0, 4))
    ttk.Entry(rm_row, textvariable=rm_id_var, width=22).pack(side='left', fill='x', expand=True)

    rm_btns = ttk.Frame(tab_rm)
    rm_btns.pack(fill='x', padx=8, pady=3)
    btn_rm_plan = ttk.Button(rm_btns, text='Plan Removal')
    btn_rm_apply = ttk.Button(rm_btns, text='Apply Selected…', state='disabled')
    btn_rm_plan.pack(side='left', padx=(0, 4))
    btn_rm_apply.pack(side='right')

    rm_detail_frame = ttk.LabelFrame(tab_rm, text='Removal Proposal Preview')
    rm_detail_frame.pack(fill='both', expand=True, padx=8, pady=(2, 6))
    rm_detail = tk.Text(rm_detail_frame, wrap='word', font=('TkFixedFont', 9), state='disabled')
    rm_dvs = ttk.Scrollbar(rm_detail_frame, orient='vertical', command=rm_detail.yview)
    rm_detail.configure(yscrollcommand=rm_dvs.set)
    rm_detail.pack(side='left', fill='both', expand=True, padx=4, pady=4)
    rm_dvs.pack(side='right', fill='y', pady=4)

    def _do_rm_plan() -> None:
        if state['running']:
            return
        ep = rm_entry_var.get().strip()
        eid = rm_id_var.get().strip()
        if not ep or not eid:
            messagebox.showinfo('Safe Element Removal', 'Enter both Entry path and Element id.', parent=d)
            return
        pol = _build_policy()
        cfg = _rm_cfg()
        req = rm_lc.begin('content.remove_element', target_path, cfg, validation_policy=_ce_val_policy())
        state['rm_plan'] = None
        state['rm_checked'].clear()
        _set_running(True)
        status_var.set('Planning safe element removal…')

        def _worker() -> None:
            try:
                pl = cedit.plan_remove_element(target_path, ep, eid, policy=pol)
                err = ''
            except Exception as exc:
                pl, err = None, str(exc)

            def _done() -> None:
                if not _ui_alive(app, d):
                    return
                if err:
                    if req.generation == rm_lc.generation:
                        rm_lc.invalidate('error')
                    _set_running(False)
                    status_var.set(f'Removal plan failed: {err}')
                    messagebox.showerror('Removal Plan Error', err, parent=d)
                    return
                accepted = rm_lc.accept(req, pl, current_config=_rm_cfg(), current_policy=_ce_val_policy())
                _set_running(False)
                if not accepted:
                    btn_rm_apply.config(state='disabled')
                    status_var.set('Removal target changed while planning — outdated results discarded.')
                    return
                state['rm_plan'] = pl
                state['rm_checked'] = {
                    it.edit_id for it in pl.items
                    if not it.technical_block and (override_ed.get() or not it.editorial_flags)
                }
                lines = [f'Planned {len(pl.items)} removal proposal(s):']
                for it in pl.items:
                    lines.append(
                        f'\n[{it.edit_id}] {it.entry}#{it.paragraph_id} <{it.element_tag}>\n'
                        f'  Technical block: {it.technical_block or "None"}\n'
                        f'  Editorial flags: {", ".join(it.editorial_flags) if it.editorial_flags else "None"}\n'
                        f'  BEFORE: {it.before}'
                    )
                _set_text_readonly(rm_detail, '\n'.join(lines))
                btn_rm_apply.config(state=('normal' if state['rm_checked'] else 'disabled'))
                status_var.set(f'Planned {len(pl.items)} removal(s); {len(state["rm_checked"])} eligible.')
            _post_ui(app, _done)

        threading.Thread(target=_worker, daemon=True).start()

    def _do_rm_apply() -> None:
        if state['running']:
            return
        req_ec = bool(use_epubcheck.get())
        jar_cur, java_cur = _epubcheck_config(app)
        if req_ec and not jar_cur:
            msg = 'Official EPUBCheck validation is unavailable: epubcheck.jar is not configured or not found.'
            status_var.set(f'Apply refused: {msg}')
            messagebox.showerror('Apply Removal Refused', msg, parent=d)
            return
        cur_cfg = _rm_cfg()
        pl, stale_err = rm_lc.verify_for_apply(
            current_path=target_path, current_config=cur_cfg,
            current_operation='content.remove_element', current_policy=(req_ec, jar_cur if req_ec else '', java_cur if req_ec else 'java'),
        )
        if stale_err or pl is None:
            _invalidate_rm_plan()
            status_var.set(stale_err or 'Re-plan removal before applying.')
            return
        chosen = sorted(state['rm_checked'])
        if not chosen:
            return
        if not messagebox.askyesno(
            'Apply Element Removal',
            f'Remove {len(chosen)} element(s) from {target_path.name} with backup and validation?',
            parent=d,
        ):
            return
        jar = jar_cur if req_ec else ''
        do_override = bool(override_ed.get())
        do_backup = bool((getattr(app, 'settings', {}) or {}).get('backup', True))
        _set_running(True)
        status_var.set('Applying element removal…')

        def _worker() -> None:
            try:
                res = cedit.apply_content_edits(
                    pl, chosen, backup=do_backup, validate_native=True,
                    epubcheck_jar=jar, java_path=java_cur, require_epubcheck=req_ec,
                    override_editorial=do_override, expected_params=cur_cfg,
                )
                err = ''
            except Exception as exc:
                res, err = None, str(exc)

            def _done() -> None:
                if not _ui_alive(app, d):
                    return
                _set_running(False)
                if err:
                    status_var.set(f'Removal refused/failed: {err}')
                    messagebox.showerror('Removal Error', err, parent=d)
                    return
                msg = f'Removed {res.applied_count} element(s).'
                if res.backup_path:
                    msg += f'\nBackup: {res.backup_path.name}'
                rm_lc.invalidate('applied')
                state['rm_plan'] = None
                state['rm_checked'].clear()
                btn_rm_apply.config(state='disabled')
                _set_text_readonly(rm_detail, msg)
                _reload_if_supported(app, target_path)
                status_var.set(msg.replace('\n', ' | '))
                messagebox.showinfo('Element Removed', msg, parent=d)
            _post_ui(app, _done)

        threading.Thread(target=_worker, daemon=True).start()

    def _invalidate_rm_plan(*_a) -> None:
        had = rm_lc.invalidate('settings_changed') or state['rm_plan'] is not None or bool(state['rm_checked'])
        state['rm_plan'] = None
        state['rm_checked'].clear()
        btn_rm_apply.config(state='disabled')
        if had:
            status_var.set('Removal target changed — click Plan Removal to re-plan before applying.')

    for _v in (rm_entry_var, rm_id_var, prot_copy, prot_attr, prot_pub, prot_legal):
        _v.trace_add('write', _invalidate_rm_plan)

    def _on_ced_destroy(ev: Any) -> None:
        if ev.widget is d:
            fr_lc.close()
            rm_lc.close()

    d.bind('<Destroy>', _on_ced_destroy, add='+')
    btn_rm_plan.config(command=_do_rm_plan)
    btn_rm_apply.config(command=_do_rm_apply)

    tab_map = {'find_replace': tab_fr, 'repeated': tab_rep, 'remove': tab_rm}
    nb.select(tab_map.get(initial_tab, tab_fr))
    d.bind('<Escape>', lambda _e: d.destroy())
    if initial_query and initial_tab == 'find_replace':
        fr_query_ent.focus_set()
    return d


def open_epub_repair_dialog(app: Any, book_or_path: Any, parent: Any = None) -> Any:
    """Open the safe EPUB Repair dialog with proposals, skipped ambiguous items, and selective apply."""
    target_path = _resolve_epub_path(app, book_or_path, 'EPUB Repair', parent)
    if target_path is None:
        return None

    d = app.create_dialog(
        f'EPUB Repair — {target_path.name}', 900, 620,
        parent=(parent or app), modal=False, resizable=True,
    )
    d.minsize(680, 460)

    state: dict[str, Any] = {'plan': None, 'checked': set(), 'props': {}, 'running': False, 'cancel_event': None}
    rep_lc = ops.ApprovalLifecycle()
    jar_found, _java_found = _epubcheck_config(app)
    use_epubcheck = tk.BooleanVar(value=False)

    bt = ttk.Frame(d)
    bt.pack(side='bottom', fill='x', padx=10, pady=(4, 8))
    status_var = tk.StringVar(value='Click Scan for Repairs to inspect safe, unambiguous repair proposals.')
    ttk.Label(bt, textvariable=status_var, style='Muted.TLabel', anchor='w').pack(side='left', fill='x', expand=True)
    btn_cancel_task = ttk.Button(bt, text='Cancel Task', state='disabled')
    btn_cancel_task.pack(side='right', padx=(4, 4))
    ttk.Button(bt, text='Close', command=d.destroy).pack(side='right')

    ctrl = ttk.Frame(d)
    ctrl.pack(fill='x', padx=10, pady=(8, 4))
    btn_scan = ttk.Button(ctrl, text='Scan for Repairs')
    btn_toggle = ttk.Button(ctrl, text='Toggle Selected', state='disabled')
    btn_apply = ttk.Button(ctrl, text='Apply Selected…', state='disabled')
    btn_batch = ttk.Button(ctrl, text='Add to Batch Profile…')
    btn_scan.pack(side='left', padx=(0, 4))
    btn_toggle.pack(side='left', padx=(0, 10))
    ttk.Checkbutton(
        ctrl, text='Validate with EPUBCheck' + ('' if jar_found else ' (not configured)'),
        variable=use_epubcheck, state=('normal' if jar_found else 'disabled'),
    ).pack(side='left')
    btn_batch.pack(side='right', padx=(4, 0))
    btn_apply.pack(side='right')

    ttk.Label(
        d, text=erep.AUTO_REPAIR_SCOPE_SUMMARY, style='Muted.TLabel', wraplength=860, justify='left',
    ).pack(fill='x', padx=10, pady=(0, 4))

    split = ttk.PanedWindow(d, orient='vertical')
    split.pack(fill='both', expand=True, padx=10, pady=4)

    pf = ttk.LabelFrame(split, text='Proposed Repairs (unambiguous only)')
    tv = ttk.Treeview(pf, columns=('sel', 'kind', 'target', 'desc'), show='headings', selectmode='extended', height=9)
    for col, txt, w in (('sel', 'Apply', 50), ('kind', 'Kind', 160), ('target', 'Target', 190), ('desc', 'Description', 380)):
        tv.heading(col, text=txt)
        tv.column(col, width=w, anchor=('center' if col == 'sel' else 'w'))
    vs = ttk.Scrollbar(pf, orient='vertical', command=tv.yview)
    tv.configure(yscrollcommand=vs.set)
    tv.pack(side='left', fill='both', expand=True)
    vs.pack(side='right', fill='y')
    split.add(pf, weight=3)

    det_frame = ttk.LabelFrame(split, text='Repair Detail & Skipped Ambiguous Items')
    det_txt = tk.Text(det_frame, height=8, wrap='word', font=('TkFixedFont', 9), state='disabled')
    dvs = ttk.Scrollbar(det_frame, orient='vertical', command=det_txt.yview)
    det_txt.configure(yscrollcommand=dvs.set)
    det_txt.pack(side='left', fill='both', expand=True, padx=4, pady=4)
    dvs.pack(side='right', fill='y', pady=4)
    split.add(det_frame, weight=2)

    def _render_rows() -> None:
        tv.delete(*tv.get_children())
        state['props'].clear()
        pl = state['plan']
        if pl is None:
            return
        for p in pl.proposals:
            state['props'][p.repair_id] = p
            tv.insert('', 'end', iid=p.repair_id, values=(
                'Yes' if p.repair_id in state['checked'] else 'No',
                p.kind, p.target_entry, p.description,
            ))
        btn_toggle.config(state=('normal' if pl.proposals else 'disabled'))
        btn_apply.config(state=('normal' if state['checked'] else 'disabled'))

    def _show_skipped() -> None:
        pl = state['plan']
        if pl is None:
            return
        if pl.skipped_ambiguous:
            _set_text_readonly(
                det_txt,
                'Skipped ambiguous items (not auto-repaired):\n- ' + '\n- '.join(pl.skipped_ambiguous),
            )
        elif not pl.proposals:
            _set_text_readonly(
                det_txt,
                'No unambiguous auto-repairable issues were found.\n\n'
                'Other validation warnings or advisories (such as legacy Adobe Page Templates (.xpgt), '
                'XML stylesheet targets, or editorial/specification advisories) are outside automatic repair scope '
                'and are intentionally left untouched to preserve document integrity.',
            )
        else:
            _set_text_readonly(det_txt, 'No ambiguous items skipped.')

    def _on_select(_ev: Any = None) -> None:
        sel = tv.selection()
        if not sel:
            return
        p = state['props'].get(sel[0])
        if p is None:
            return
        txt = (
            f'Repair ID: {p.repair_id}\nKind: {p.kind}\nTarget: {p.target_entry}\n'
            f'Description: {p.description}\nBEFORE: {p.before}\nAFTER:  {p.after}'
        )
        pl = state['plan']
        if pl and pl.skipped_ambiguous:
            txt += '\n\nSkipped ambiguous:\n- ' + '\n- '.join(pl.skipped_ambiguous)
        _set_text_readonly(det_txt, txt)

    def _toggle() -> None:
        for rid in tv.selection():
            if rid in state['checked']:
                state['checked'].remove(rid)
            else:
                state['checked'].add(rid)
        _render_rows()

    def _rep_val_policy() -> tuple[bool, str, str]:
        if not use_epubcheck.get():
            return (False, '', 'java')
        j_cur, jv_cur = _epubcheck_config(app)
        return (True, j_cur, jv_cur)

    def _on_rep_policy_changed(*_a) -> None:
        if rep_lc.active_request is not None:
            rep_lc.invalidate('policy_changed')
        elif rep_lc.approved_plan is not None:
            if not rep_lc.rebind_stronger_policy(
                current_path=target_path, current_config={'op': 'epub.repair'},
                current_operation='epub.repair', new_policy=_rep_val_policy(),
            ):
                state['plan'] = None
                state['checked'].clear()
                _render_rows()
                status_var.set('Validation policy changed — re-scan EPUB before applying repairs.')

    use_epubcheck.trace_add('write', _on_rep_policy_changed)

    def _do_scan() -> None:
        if state['running']:
            return
        req = rep_lc.begin('epub.repair', target_path, {'op': 'epub.repair'}, validation_policy=_rep_val_policy())
        state['plan'] = None
        state['checked'].clear()
        state['running'] = True
        btn_scan.config(state='disabled')
        btn_apply.config(state='disabled')
        status_var.set('Scanning EPUB for safe repairs…')

        def _worker() -> None:
            try:
                pl = erep.plan_epub_repairs(target_path)
                err = ''
            except Exception as exc:
                pl, err = None, str(exc)

            def _done() -> None:
                if not _ui_alive(app, d):
                    return
                state['running'] = False
                btn_scan.config(state='normal')
                if err:
                    if req.generation == rep_lc.generation:
                        rep_lc.invalidate('error')
                    status_var.set(f'Scan failed: {err}')
                    messagebox.showerror('EPUB Repair Error', err, parent=d)
                    return
                if not rep_lc.accept(req, pl, current_config={'op': 'epub.repair'}, current_policy=_rep_val_policy()):
                    btn_apply.config(state='disabled')
                    status_var.set('Repair scan superseded or cancelled — results discarded.')
                    return
                state['plan'] = pl
                state['checked'] = {p.repair_id for p in pl.proposals}
                _render_rows()
                _show_skipped()
                status_var.set(
                    f'Found {len(pl.proposals)} safe repair(s); {len(pl.skipped_ambiguous)} ambiguous item(s) skipped.'
                )
            _post_ui(app, _done)

        threading.Thread(target=_worker, daemon=True).start()

    def _do_apply() -> None:
        if state['running']:
            return
        req_ec = bool(use_epubcheck.get())
        jar_cur, java_cur = _epubcheck_config(app)
        if req_ec and not jar_cur:
            msg = 'Official EPUBCheck validation is unavailable: epubcheck.jar is not configured or not found.'
            status_var.set(f'Apply refused: {msg}')
            messagebox.showerror('EPUB Repair Refused', msg, parent=d)
            return
        pl, stale_err = rep_lc.verify_for_apply(
            current_path=target_path, current_config={'op': 'epub.repair'},
            current_operation='epub.repair', current_policy=(req_ec, jar_cur if req_ec else '', java_cur if req_ec else 'java'),
        )
        if stale_err or pl is None:
            rep_lc.invalidate('stale')
            state['plan'] = None
            state['checked'].clear()
            _render_rows()
            status_var.set(stale_err or 'Re-scan EPUB before applying repairs.')
            return
        chosen = [p.repair_id for p in pl.proposals if p.repair_id in state['checked']]
        if not chosen:
            return
        if not messagebox.askyesno(
            'Apply EPUB Repairs',
            f'Apply {len(chosen)} repair(s) to {target_path.name} with backup and validation?',
            parent=d,
        ):
            return
        jar = jar_cur if req_ec else ''
        do_backup = bool((getattr(app, 'settings', {}) or {}).get('backup', True))
        cev = threading.Event()
        state['cancel_event'] = cev
        state['running'] = True
        btn_scan.config(state='disabled')
        btn_apply.config(state='disabled')
        btn_cancel_task.config(state='normal')
        status_var.set('Applying EPUB repairs…')

        def _worker() -> None:
            try:
                res = erep.apply_epub_repairs(
                    pl, chosen, backup=do_backup, validate_native=True,
                    epubcheck_jar=jar, java_path=java_cur, require_epubcheck=req_ec,
                    cancel=cev.is_set,
                )
                err = ''
            except Exception as exc:
                res, err = None, str(exc)

            def _done() -> None:
                if not _ui_alive(app, d):
                    return
                state['running'] = False
                btn_scan.config(state='normal')
                btn_cancel_task.config(state='disabled')
                if err:
                    status_var.set(f'Repair refused/failed: {err}')
                    btn_apply.config(state=('normal' if (rep_lc.approved_plan is not None and state['checked']) else 'disabled'))
                    messagebox.showerror('EPUB Repair Error', err, parent=d)
                    return
                msg = (
                    f'Applied {len(res.applied_ids)} repair(s) '
                    f'({res.before_errors} -> {res.after_errors} errors).'
                )
                if res.backup_path:
                    msg += f'\nBackup: {res.backup_path.name}'
                if res.warning:
                    msg += f'\nWarning: {res.warning}'
                rep_lc.invalidate('applied')
                state['plan'] = None
                state['checked'].clear()
                _render_rows()
                _reload_if_supported(app, target_path)
                status_var.set(msg.replace('\n', ' | '))
                messagebox.showinfo('Repairs Applied', msg, parent=d)
            _post_ui(app, _done)

        threading.Thread(target=_worker, daemon=True).start()

    def _cancel_rep() -> None:
        rep_lc.cancel()
        if state.get('cancel_event'):
            state['cancel_event'].set()

    btn_cancel_task.config(command=_cancel_rep)
    d.bind('<Destroy>', lambda e: rep_lc.close() if e.widget is d else None, add='+')
    btn_scan.config(command=_do_scan)
    btn_toggle.config(command=_toggle)
    btn_apply.config(command=_do_apply)
    btn_batch.config(command=lambda: add_step_to_batch_profile(
        app,
        bp.ProfileStep(
            step_id=uuid.uuid4().hex[:8],
            operation_id='epub.repair',
            label='EPUB Safe Repair',
            params={
                'validate_native': True,
                'require_epubcheck': bool(use_epubcheck.get()),
                'epubcheck_jar': (jar_found if use_epubcheck.get() else ''),
                'java_path': _java_found,
            },
            enabled=True,
        ),
        parent=d,
    ))
    tv.bind('<<TreeviewSelect>>', _on_select)
    tv.bind('<Double-1>', lambda _e: _toggle())
    d.bind('<Escape>', lambda _e: d.destroy())
    return d


def open_image_optimizer_dialog(app: Any, book_or_path: Any, parent: Any = None) -> Any:
    """Open the EPUB Image & Resource Optimizer dialog with resource analysis, Dry Run, and lossy consent."""
    target_path = _resolve_epub_path(app, book_or_path, 'Optimize Images & Resources', parent)
    if target_path is None:
        return None

    d = app.create_dialog(
        f'Optimize Images & Resources — {target_path.name}', 940, 660,
        parent=(parent or app), modal=False, resizable=True,
    )
    d.minsize(700, 480)
    state: dict[str, Any] = {'running': False, 'cancel_event': None, 'last_report': None}
    opt_lc = ops.ApprovalLifecycle()

    bt = ttk.Frame(d)
    bt.pack(side='bottom', fill='x', padx=10, pady=(4, 8))
    status_var = tk.StringVar(value='Ready. Run Dry Run Preview before applying changes.')
    ttk.Label(bt, textvariable=status_var, style='Muted.TLabel', anchor='w').pack(side='left', fill='x', expand=True)
    btn_cancel = ttk.Button(bt, text='Cancel Task', state='disabled')
    btn_cancel.pack(side='right', padx=(4, 4))
    ttk.Button(bt, text='Close', command=d.destroy).pack(side='right')

    res_frame = ttk.LabelFrame(d, text='Resource Reachability & Duplicates (read-only)')
    res_frame.pack(fill='x', padx=10, pady=(8, 4))
    res_var = tk.StringVar(value='Not analyzed yet.')
    ttk.Label(res_frame, textvariable=res_var, wraplength=880, justify='left').pack(
        side='left', fill='x', expand=True, padx=8, pady=6,
    )
    btn_analyze = ttk.Button(res_frame, text='Analyze Resources')
    btn_analyze.pack(side='right', padx=8, pady=4)

    opt_frame = ttk.LabelFrame(d, text='Optimization Settings')
    opt_frame.pack(fill='x', padx=10, pady=4)
    mode_var = tk.StringVar(value='lossless')
    quality_var = tk.StringVar(value='82')
    max_dim_var = tk.StringVar(value='')
    allow_webp_var = tk.BooleanVar(value=False)
    approve_lossy_var = tk.BooleanVar(value=False)

    r0 = ttk.Frame(opt_frame)
    r0.pack(fill='x', padx=6, pady=3)
    ttk.Label(r0, text='Mode:').pack(side='left', padx=(0, 6))
    for val, lbl in (
        ('lossless', 'Lossless'), ('reader_compatible', 'Reader Compatible'),
        ('modern', 'Modern (WebP)'), ('custom', 'Custom'),
    ):
        ttk.Radiobutton(r0, text=lbl, value=val, variable=mode_var).pack(side='left', padx=6)

    r1 = ttk.Frame(opt_frame)
    r1.pack(fill='x', padx=6, pady=(2, 4))
    ttk.Label(r1, text='Quality (1–95):').pack(side='left')
    ttk.Spinbox(r1, from_=1, to=95, textvariable=quality_var, width=5).pack(side='left', padx=(4, 12))
    ttk.Label(r1, text='Max dimension (px, optional):').pack(side='left')
    ttk.Entry(r1, textvariable=max_dim_var, width=7).pack(side='left', padx=(4, 12))
    ttk.Checkbutton(r1, text='Allow WebP output', variable=allow_webp_var).pack(side='left', padx=(0, 12))
    ttk.Checkbutton(r1, text='Approve lossy compression', variable=approve_lossy_var).pack(side='left')

    act = ttk.Frame(d)
    act.pack(fill='x', padx=10, pady=3)
    btn_dry = ttk.Button(act, text='Dry Run Preview')
    btn_apply = ttk.Button(act, text='Apply Optimizations…', state='disabled')
    btn_batch = ttk.Button(act, text='Add to Batch Profile…')
    btn_dry.pack(side='left', padx=(0, 4))
    btn_batch.pack(side='right', padx=(4, 0))
    btn_apply.pack(side='right')

    tbl_frame = ttk.LabelFrame(d, text='Proposed Image Optimizations')
    tbl_frame.pack(fill='both', expand=True, padx=10, pady=(2, 4))
    cols = ('entry', 'fmt', 'orig', 'prop', 'saved', 'lossy', 'warn')
    tv = ttk.Treeview(tbl_frame, columns=cols, show='headings', height=11)
    for col, txt, w in (
        ('entry', 'Entry', 240), ('fmt', 'Format', 95), ('orig', 'Original', 80),
        ('prop', 'Proposed', 80), ('saved', 'Savings', 80), ('lossy', 'Lossy', 55), ('warn', 'Warnings', 250),
    ):
        tv.heading(col, text=txt)
        tv.column(col, width=w, anchor=('center' if col in ('lossy',) else 'w'))
    vs = ttk.Scrollbar(tbl_frame, orient='vertical', command=tv.yview)
    tv.configure(yscrollcommand=vs.set)
    tv.pack(side='left', fill='both', expand=True)
    vs.pack(side='right', fill='y')

    def _read_opts() -> tuple[dict[str, Any] | None, str]:
        try:
            q = max(1, min(95, int(quality_var.get())))
        except ValueError:
            return None, 'Quality must be an integer between 1 and 95.'
        md_raw = max_dim_var.get().strip()
        md: int | None = None
        if md_raw:
            try:
                md = int(md_raw)
                if md <= 0:
                    raise ValueError
            except ValueError:
                return None, 'Max dimension must be a positive integer.'
        return {
            'mode': mode_var.get(),
            'quality': q,
            'max_dimension': md,
            'allow_webp': bool(allow_webp_var.get()),
            'approve_lossy': bool(approve_lossy_var.get()),
        }, ''

    def _do_analyze() -> None:
        if state['running']:
            return
        state['running'] = True
        btn_analyze.config(state='disabled')
        status_var.set('Analyzing EPUB resources…')

        def _worker() -> None:
            try:
                ra = iopt.analyze_epub_resources(target_path)
                err = ''
            except Exception as exc:
                ra, err = None, str(exc)

            def _done() -> None:
                if not _ui_alive(app, d):
                    return
                state['running'] = False
                btn_analyze.config(state='normal')
                if err:
                    status_var.set(f'Analysis failed: {err}')
                    messagebox.showerror('Resource Analysis Error', err, parent=d)
                    return
                res_var.set(
                    f'Referenced: {len(ra.referenced)}   |   '
                    f'Unreferenced: {len(ra.unreferenced)}   |   '
                    f'Duplicate groups: {len(ra.duplicate_groups)}'
                    + (f'\nUnreferenced sample: {", ".join(ra.unreferenced[:5])}' if ra.unreferenced else '')
                )
                status_var.set('Resource analysis complete (read-only).')
            _post_ui(app, _done)

        threading.Thread(target=_worker, daemon=True).start()

    def _run_optimize(dry_run: bool) -> None:
        if state['running']:
            return
        opts, opt_err = _read_opts()
        if opt_err or opts is None:
            messagebox.showwarning('Invalid Settings', opt_err, parent=d)
            return
        opts_key = iopt.normalize_optimize_options(
            mode=opts['mode'],
            quality=opts['quality'],
            max_dimension=opts['max_dimension'],
            allow_webp=opts['allow_webp'],
            approve_lossy=opts['approve_lossy'],
        )
        exp_snap = None
        exp_opts = None
        req = None
        if not dry_run:
            approved, stale_err = opt_lc.verify_for_apply(
                current_path=target_path, current_config=opts_key,
                current_operation='epub.optimize_images', current_policy=(False, '', 'java'),
            )
            if stale_err or approved is None:
                _invalidate_opt_preview()
                status_var.set(stale_err or 'Run Dry Run Preview before applying optimizations.')
                return
            last, exp_snap, exp_opts = approved
            has_lossy = bool(last and any(it.get('is_lossy') for it in last.items))
            if has_lossy and not opts['approve_lossy']:
                messagebox.showwarning(
                    'Lossy Approval Required',
                    'Check "Approve lossy compression" before applying lossy optimizations.',
                    parent=d,
                )
                return
            if not messagebox.askyesno(
                'Apply Image Optimizations',
                f'Apply image optimizations (mode: {opts["mode"]}) to {target_path.name} with backup?',
                parent=d,
            ):
                return
        else:
            try:
                exp_snap = tx.Snapshot.read(target_path)
            except Exception as exc:
                messagebox.showerror('Image Optimization Error', str(exc), parent=d)
                return
            req = opt_lc.begin(
                'epub.optimize_images', target_path, opts_key,
                validation_policy=(False, '', 'java'), revision=exp_snap.digest.hex(),
            )
            state['last_report'] = None
        do_backup = bool((getattr(app, 'settings', {}) or {}).get('backup', True))
        cev = threading.Event()
        state['cancel_event'] = cev
        state['running'] = True
        btn_dry.config(state='disabled')
        btn_apply.config(state='disabled')
        btn_cancel.config(state='normal')
        status_var.set('Running image optimization preview…' if dry_run else 'Optimizing images…')

        def _worker() -> None:
            try:
                rep = iopt.optimize_epub_images(
                    target_path,
                    mode=opts['mode'],
                    quality=opts['quality'],
                    max_dimension=opts['max_dimension'],
                    allow_webp=opts['allow_webp'],
                    approve_lossy=opts['approve_lossy'],
                    dry_run=dry_run,
                    backup=do_backup,
                    validate_native=True,
                    expected_snapshot=exp_snap,
                    expected_options=(exp_opts if not dry_run else None),
                    expected_resources=(None if dry_run else last.resource_keys),
                    cancel=cev.is_set,
                )
                err = ''
            except Exception as exc:
                rep, err = None, str(exc)

            def _done() -> None:
                if not _ui_alive(app, d):
                    return
                state['running'] = False
                btn_dry.config(state='normal')
                btn_cancel.config(state='disabled')
                if err:
                    if dry_run and req is not None and req.generation == opt_lc.generation:
                        opt_lc.invalidate('error')
                    status_var.set(f'Optimization refused/failed: {err}')
                    messagebox.showerror('Image Optimization Error', err, parent=d)
                    return
                if dry_run:
                    cur_opts, cur_err = _read_opts()
                    cur_key = (
                        iopt.normalize_optimize_options(
                            mode=cur_opts['mode'],
                            quality=cur_opts['quality'],
                            max_dimension=cur_opts['max_dimension'],
                            allow_webp=cur_opts['allow_webp'],
                            approve_lossy=cur_opts['approve_lossy'],
                        )
                        if not cur_err and cur_opts is not None else None
                    )
                    if cur_key is None or not opt_lc.accept(
                        req, (rep, exp_snap, opts_key), current_config=cur_key,
                        current_policy=(False, '', 'java'),
                    ):
                        state['last_report'] = None
                        btn_apply.config(state='disabled')
                        status_var.set('Optimization settings changed during preview — outdated results discarded.')
                        return
                state['last_report'] = rep
                tv.delete(*tv.get_children())
                for it in rep.items:
                    saved = it['original_bytes'] - it['proposed_bytes']
                    tv.insert('', 'end', values=(
                        it['entry'],
                        f'{it["original_format"]} -> {it["new_format"]}',
                        _format_bytes(it['original_bytes']),
                        _format_bytes(it['proposed_bytes']),
                        _format_bytes(saved),
                        'Yes' if it.get('is_lossy') else 'No',
                        '; '.join(it.get('warnings') or ()),
                    ))
                if dry_run:
                    btn_apply.config(state=('normal' if rep.items else 'disabled'))
                    extra = f' | {rep.warnings[0]}' if rep.warnings else ''
                    status_var.set(
                        f'Dry Run: {len(rep.items)} image(s), estimated savings {_format_bytes(rep.bytes_saved)}{extra}'
                    )
                else:
                    opt_lc.invalidate('applied')
                    state['last_report'] = None
                    btn_apply.config(state='disabled')
                    msg = f'Optimized {rep.changed_count} image(s), saved {_format_bytes(rep.bytes_saved)}.'
                    if rep.backup_path:
                        msg += f'\nBackup: {Path(rep.backup_path).name}'
                    if rep.warnings:
                        msg += '\nWarnings: ' + '; '.join(rep.warnings)
                    _reload_if_supported(app, target_path)
                    status_var.set(msg.replace('\n', ' | '))
                    messagebox.showinfo('Optimization Complete', msg, parent=d)
            _post_ui(app, _done)

        threading.Thread(target=_worker, daemon=True).start()

    def _do_batch() -> None:
        opts, opt_err = _read_opts()
        if opt_err or opts is None:
            messagebox.showwarning('Invalid Settings', opt_err, parent=d)
            return
        step = bp.ProfileStep(
            step_id=uuid.uuid4().hex[:8],
            operation_id='epub.optimize_images',
            label=f'Optimize Images ({opts["mode"]})',
            params=opts,
            enabled=True,
        )
        add_step_to_batch_profile(app, step, parent=d)

    def _invalidate_opt_preview(*_a) -> None:
        had = opt_lc.invalidate('settings_changed') or state.get('last_report') is not None
        state['last_report'] = None
        btn_apply.config(state='disabled')
        if had:
            status_var.set('Optimization settings changed — run Dry Run Preview before applying.')

    for _v in (mode_var, quality_var, max_dim_var, allow_webp_var, approve_lossy_var):
        _v.trace_add('write', _invalidate_opt_preview)

    def _cancel_opt() -> None:
        opt_lc.cancel()
        if state.get('cancel_event'):
            state['cancel_event'].set()

    btn_cancel.config(command=_cancel_opt)
    d.bind('<Destroy>', lambda e: opt_lc.close() if e.widget is d else None, add='+')
    btn_analyze.config(command=_do_analyze)
    btn_dry.config(command=lambda: _run_optimize(True))
    btn_apply.config(command=lambda: _run_optimize(False))
    btn_batch.config(command=_do_batch)
    d.bind('<Escape>', lambda _e: d.destroy())
    return d


def open_epub_modernizer_dialog(app: Any, book_or_path: Any, parent: Any = None) -> Any:
    """Open the conservative EPUB 2 -> EPUB 3 Modernization dialog."""
    target_path = _resolve_epub_path(app, book_or_path, 'Modernize EPUB 2 to EPUB 3', parent)
    if target_path is None:
        return None

    d = app.create_dialog(
        f'Modernize EPUB 2 to EPUB 3 — {target_path.name}', 840, 560,
        parent=(parent or app), modal=False, resizable=True,
    )
    d.minsize(640, 420)
    state: dict[str, Any] = {'plan': None, 'running': False, 'cancel_event': None}
    mod_lc = ops.ApprovalLifecycle()
    jar_found, java_found = _epubcheck_config(app)
    use_epubcheck = tk.BooleanVar(value=bool(jar_found))

    bt = ttk.Frame(d)
    bt.pack(side='bottom', fill='x', padx=10, pady=(4, 8))
    status_var = tk.StringVar(value='Click Check Eligibility to evaluate this EPUB.')
    ttk.Label(bt, textvariable=status_var, style='Muted.TLabel', anchor='w').pack(side='left', fill='x', expand=True)
    btn_cancel = ttk.Button(bt, text='Cancel Task', state='disabled')
    btn_cancel.pack(side='right', padx=(4, 4))
    ttk.Button(bt, text='Close', command=d.destroy).pack(side='right')

    ctrl = ttk.Frame(d)
    ctrl.pack(fill='x', padx=10, pady=(8, 4))
    btn_eval = ttk.Button(ctrl, text='Check Eligibility')
    btn_mod = ttk.Button(ctrl, text='Modernize EPUB…', state='disabled')
    btn_batch = ttk.Button(ctrl, text='Add to Batch Profile…')
    btn_eval.pack(side='left', padx=(0, 8))
    ttk.Checkbutton(
        ctrl, text='Require EPUBCheck validation gate' + ('' if jar_found else ' (not configured)'),
        variable=use_epubcheck, state=('normal' if jar_found else 'disabled'),
    ).pack(side='left')
    btn_batch.pack(side='right', padx=(4, 0))
    btn_mod.pack(side='right')

    det_frame = ttk.LabelFrame(d, text='Eligibility, Migration Summary & Warnings')
    det_frame.pack(fill='both', expand=True, padx=10, pady=4)
    det_txt = tk.Text(det_frame, wrap='word', font=('TkFixedFont', 9), state='disabled')
    vs = ttk.Scrollbar(det_frame, orient='vertical', command=det_txt.yview)
    det_txt.configure(yscrollcommand=vs.set)
    det_txt.pack(side='left', fill='both', expand=True, padx=6, pady=6)
    vs.pack(side='right', fill='y', pady=6)

    def _mod_val_policy() -> tuple[bool, str, str]:
        if not use_epubcheck.get():
            return (False, '', 'java')
        j_cur, jv_cur = _epubcheck_config(app)
        return (True, j_cur, jv_cur)

    def _on_mod_policy_changed(*_a) -> None:
        if mod_lc.active_request is not None:
            mod_lc.invalidate('policy_changed')
        elif mod_lc.approved_plan is not None:
            if not mod_lc.rebind_stronger_policy(
                current_path=target_path, current_config={'op': 'epub.modernize'},
                current_operation='epub.modernize', new_policy=_mod_val_policy(),
            ):
                state['plan'] = None
                btn_mod.config(state='disabled')
                status_var.set('Validation policy changed — re-evaluate EPUB before modernizing.')

    use_epubcheck.trace_add('write', _on_mod_policy_changed)

    def _do_eval() -> None:
        if state['running']:
            return
        req = mod_lc.begin('epub.modernize', target_path, {'op': 'epub.modernize'}, validation_policy=_mod_val_policy())
        state['plan'] = None
        state['running'] = True
        btn_eval.config(state='disabled')
        btn_mod.config(state='disabled')
        status_var.set('Evaluating EPUB 2 -> EPUB 3 eligibility…')

        def _worker() -> None:
            try:
                pl = emod.evaluate_epub2_modernization(target_path)
                err = ''
            except Exception as exc:
                pl, err = None, str(exc)

            def _done() -> None:
                if not _ui_alive(app, d):
                    return
                state['running'] = False
                btn_eval.config(state='normal')
                if err:
                    if req.generation == mod_lc.generation:
                        mod_lc.invalidate('error')
                    status_var.set(f'Evaluation failed: {err}')
                    _set_text_readonly(det_txt, err)
                    return
                if not mod_lc.accept(req, pl, current_config={'op': 'epub.modernize'}, current_policy=_mod_val_policy()):
                    btn_mod.config(state='disabled')
                    status_var.set('Modernization evaluation superseded or cancelled — results discarded.')
                    return
                state['plan'] = pl
                lines = [
                    f'Document: {target_path.name}',
                    f'Eligible: {"Yes" if pl.eligible else "No"}',
                    f'Reason: {pl.reason}',
                ]
                if pl.nav_entry:
                    lines.append(f'Planned navigation document: {pl.nav_entry}')
                if pl.changes:
                    lines.append('\nPlanned changes:')
                    lines.extend(f'  - {c}' for c in pl.changes)
                if pl.warnings:
                    lines.append('\nWarnings:')
                    lines.extend(f'  - {w}' for w in pl.warnings)
                _set_text_readonly(det_txt, '\n'.join(lines))
                btn_mod.config(state=('normal' if pl.eligible else 'disabled'))
                status_var.set(pl.reason)
            _post_ui(app, _done)

        threading.Thread(target=_worker, daemon=True).start()

    def _do_modernize() -> None:
        if state['running']:
            return
        req_ec = bool(use_epubcheck.get())
        jar_cur, java_cur = _epubcheck_config(app)
        if req_ec and not jar_cur:
            msg = 'Official EPUBCheck validation is unavailable: epubcheck.jar is not configured or not found.'
            status_var.set(f'Modernization refused: {msg}')
            messagebox.showerror('Modernization Error', msg, parent=d)
            return
        pl, stale_err = mod_lc.verify_for_apply(
            current_path=target_path, current_config={'op': 'epub.modernize'},
            current_operation='epub.modernize', current_policy=(req_ec, jar_cur if req_ec else '', java_cur if req_ec else 'java'),
        )
        if stale_err or pl is None or not pl.eligible:
            mod_lc.invalidate('stale')
            state['plan'] = None
            btn_mod.config(state='disabled')
            if stale_err:
                status_var.set(stale_err)
            return
        if not messagebox.askyesno(
            'Modernize EPUB 2 to EPUB 3',
            f'Modernize {target_path.name} to EPUB 3 with backup and validation?\n'
            'Existing toc.ncx and XHTML content bytes are preserved.',
            parent=d,
        ):
            return
        jar = jar_cur if req_ec else ''
        do_backup = bool((getattr(app, 'settings', {}) or {}).get('backup', True))
        cev = threading.Event()
        state['cancel_event'] = cev
        state['running'] = True
        btn_eval.config(state='disabled')
        btn_mod.config(state='disabled')
        btn_cancel.config(state='normal')
        status_var.set('Modernizing EPUB 2 to EPUB 3…')

        def _worker() -> None:
            try:
                res = emod.modernize_epub2_to_epub3(
                    pl, backup=do_backup, validate_native=True,
                    epubcheck_jar=jar, java_path=java_cur,
                    reject_new_errors=True, require_epubcheck=req_ec, cancel=cev.is_set,
                )
                err = ''
            except Exception as exc:
                res, err = None, str(exc)

            def _done() -> None:
                if not _ui_alive(app, d):
                    return
                state['running'] = False
                btn_eval.config(state='normal')
                btn_cancel.config(state='disabled')
                if err:
                    status_var.set(f'Modernization refused/failed: {err}')
                    messagebox.showerror('Modernization Error', err, parent=d)
                    return
                msg = f'Modernized to EPUB 3.\nAdded navigation document: {res.nav_entry}'
                if res.backup_path:
                    msg += f'\nBackup: {res.backup_path.name}'
                if res.warning:
                    msg += f'\nWarning: {res.warning}'
                mod_lc.invalidate('applied')
                state['plan'] = None
                _set_text_readonly(det_txt, msg)
                _reload_if_supported(app, target_path)
                status_var.set(msg.replace('\n', ' | '))
                messagebox.showinfo('Modernization Complete', msg, parent=d)
            _post_ui(app, _done)

        threading.Thread(target=_worker, daemon=True).start()

    def _cancel_mod() -> None:
        mod_lc.cancel()
        if state.get('cancel_event'):
            state['cancel_event'].set()
        btn_mod.config(state='disabled')

    btn_cancel.config(command=_cancel_mod)
    btn_eval.config(command=_do_eval)
    btn_mod.config(command=_do_modernize)
    btn_batch.config(command=lambda: add_step_to_batch_profile(
        app,
        bp.ProfileStep(
            step_id=uuid.uuid4().hex[:8],
            operation_id='epub.modernize',
            label='Modernize EPUB 2 to EPUB 3',
            params={
                'validate_native': True,
                'require_epubcheck': bool(use_epubcheck.get()),
                'epubcheck_jar': (jar_found if use_epubcheck.get() else ''),
                'java_path': java_found,
                'reject_new_errors': True,
            },
            enabled=True,
        ),
        parent=d,
    ))
    d.bind('<Escape>', lambda _e: d.destroy())
    d.bind('<Destroy>', lambda e: mod_lc.close() if e.widget is d else None, add='+')
    return d
