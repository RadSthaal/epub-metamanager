"""Tkinter/ttk Appearance Editor dialog wired to appearance_service (EPUB only)."""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import colorchooser, messagebox, ttk

import appearance_service as appsvc
import epub_appearance as ea


def open_appearance_editor(app, book_or_path, parent=None):
    """Open the resizable, high-DPI-friendly Appearance Editor dialog."""
    target_path = Path(book_or_path.path if hasattr(book_or_path, 'path') else book_or_path).resolve()
    if not target_path.name.lower().endswith('.epub'):
        messagebox.showinfo('Appearance Editor', 'Appearance editing is currently available for EPUB files only.', parent=(parent or app))
        return None

    cfg_dir = Path(getattr(app, 'cfg_dir', target_path.parent)) if hasattr(app, 'cfg_dir') else None
    journal_dir = (cfg_dir / 'appearance_journals') if cfg_dir else None

    d = app.create_dialog(
        f'Appearance Editor — {target_path.name}', 940, 680,
        parent=(parent or app), modal=False, resizable=True,
    )
    state = {
        'planned': None,
        'prop_vars': {},
        'custom_bg': '#ffffff',
        'custom_fg': '#1a1a1a',
        'custom_link': '#1a5fb4',
    }

    # Banner
    ttk.Label(d, text=appsvc.LIMITATIONS_NOTICE, style='Muted.TLabel', wraplength=900).pack(
        fill='x', padx=10, pady=(6, 4)
    )

    # Top controls
    ctrl = ttk.LabelFrame(d, text='Appearance Configuration')
    ctrl.pack(fill='x', padx=10, pady=4)

    mode_var = tk.StringVar(value='preview')
    theme_var = tk.StringVar(value='light')
    dark_var = tk.StringVar(value='dark')
    profile_var = tk.StringVar(value='universal')
    size_var = tk.StringVar(value='')
    lh_var = tk.StringVar(value='')
    margin_var = tk.StringVar(value='')
    ctrl_colors = tk.BooleanVar(value=True)
    ctrl_typo = tk.BooleanVar(value=False)
    ctrl_spacing = tk.BooleanVar(value=False)
    ctrl_margins = tk.BooleanVar(value=False)

    r0 = ttk.Frame(ctrl)
    r0.pack(fill='x', padx=6, pady=3)
    ttk.Label(r0, text='Mode:').pack(side='left', padx=(0, 4))
    for val, lbl in (('preview', 'Preview Only'), ('reader', 'Reader Controlled'), ('adaptive', 'Adaptive Theme'), ('forced', 'Forced Theme')):
        ttk.Radiobutton(r0, text=lbl, value=val, variable=mode_var).pack(side='left', padx=6)

    r1 = ttk.Frame(ctrl)
    r1.pack(fill='x', padx=6, pady=3)
    ttk.Label(r1, text='Theme:').pack(side='left', padx=(0, 4))
    theme_choices = list(ea.THEMES.keys()) + ['custom']
    ttk.Combobox(r1, textvariable=theme_var, values=theme_choices, state='readonly', width=15).pack(side='left', padx=(0, 12))
    ttk.Label(r1, text='Adaptive Dark:').pack(side='left', padx=(0, 4))
    ttk.Combobox(r1, textvariable=dark_var, values=list(ea.THEMES.keys()), state='readonly', width=14).pack(side='left', padx=(0, 12))
    ttk.Label(r1, text='Profile:').pack(side='left', padx=(0, 4))
    ttk.Combobox(r1, textvariable=profile_var, values=list(ea.PROFILES.keys()), state='readonly', width=13).pack(side='left')

    r2 = ttk.Frame(ctrl)
    r2.pack(fill='x', padx=6, pady=3)
    ttk.Label(r2, text='Font size (em):').pack(side='left', padx=(0, 3))
    ttk.Entry(r2, textvariable=size_var, width=6).pack(side='left', padx=(0, 10))
    ttk.Label(r2, text='Line height:').pack(side='left', padx=(0, 3))
    ttk.Entry(r2, textvariable=lh_var, width=6).pack(side='left', padx=(0, 10))
    ttk.Label(r2, text='Margin (em):').pack(side='left', padx=(0, 3))
    ttk.Entry(r2, textvariable=margin_var, width=6).pack(side='left', padx=(0, 14))

    def _pick(key: str, label: str):
        c = colorchooser.askcolor(color=state[key], title=f'Select {label}', parent=d)
        if c and c[1]:
            state[key] = c[1]
            theme_var.set('custom')
            swatch_lbl.config(text=f'Custom: bg={state["custom_bg"]} fg={state["custom_fg"]} link={state["custom_link"]}')

    ttk.Button(r2, text='BG Color…', command=lambda: _pick('custom_bg', 'Background')).pack(side='left', padx=2)
    ttk.Button(r2, text='Text Color…', command=lambda: _pick('custom_fg', 'Text')).pack(side='left', padx=2)
    ttk.Button(r2, text='Link Color…', command=lambda: _pick('custom_link', 'Link')).pack(side='left', padx=2)
    swatch_lbl = ttk.Label(r2, text='', style='Muted.TLabel')
    swatch_lbl.pack(side='left', padx=6)

    r3 = ttk.Frame(ctrl)
    r3.pack(fill='x', padx=6, pady=(2, 4))
    ttk.Label(r3, text='Reader controls:').pack(side='left', padx=(0, 6))
    for var, lbl in ((ctrl_colors, 'Colors'), (ctrl_typo, 'Typography'), (ctrl_spacing, 'Spacing'), (ctrl_margins, 'Margins')):
        ttk.Checkbutton(r3, text=lbl, variable=var).pack(side='left', padx=4)

    # Action bar
    act = ttk.Frame(d)
    act.pack(fill='x', padx=10, pady=4)
    btn_preview = ttk.Button(act, text='Analyze / Preview')
    btn_plan = ttk.Button(act, text='Plan Changes')
    btn_apply = ttk.Button(act, text='Apply Selected…', state='disabled')
    btn_restore = ttk.Button(act, text='Restore Original Appearance')
    btn_preview.pack(side='left', padx=3)
    btn_plan.pack(side='left', padx=3)
    btn_apply.pack(side='left', padx=3)
    btn_restore.pack(side='right', padx=3)

    # Split output area: proposals list + details/CSS output
    split = ttk.PanedWindow(d, orient='vertical')
    split.pack(fill='both', expand=True, padx=10, pady=4)

    prop_frame = ttk.LabelFrame(split, text='Proposed Changes (select items to approve)')
    prop_canvas = tk.Canvas(prop_frame, height=160, highlightthickness=0)
    prop_vs = ttk.Scrollbar(prop_frame, orient='vertical', command=prop_canvas.yview)
    prop_inner = ttk.Frame(prop_canvas)
    prop_inner.bind('<Configure>', lambda _e: prop_canvas.configure(scrollregion=prop_canvas.bbox('all')))
    prop_canvas.create_window((0, 0), window=prop_inner, anchor='nw')
    prop_canvas.configure(yscrollcommand=prop_vs.set)
    prop_canvas.pack(side='left', fill='both', expand=True)
    prop_vs.pack(side='right', fill='y')
    split.add(prop_frame, weight=1)

    out_frame = ttk.LabelFrame(split, text='Analysis / Preview CSS / Contrast Report')
    out_text = tk.Text(out_frame, wrap='word', height=14, font=('TkFixedFont', 9))
    out_vs = ttk.Scrollbar(out_frame, orient='vertical', command=out_text.yview)
    out_text.configure(yscrollcommand=out_vs.set)
    out_text.pack(side='left', fill='both', expand=True)
    out_vs.pack(side='right', fill='y')
    split.add(out_frame, weight=2)

    status_var = tk.StringVar(value='Ready. Preview Only makes no file changes.')
    ttk.Label(d, textvariable=status_var, style='Muted.TLabel').pack(fill='x', padx=10, pady=(2, 6))

    def _set_output(txt: str):
        out_text.config(state='normal')
        out_text.delete('1.0', 'end')
        out_text.insert('1.0', txt)
        out_text.config(state='disabled')

    def _build_cfg():
        th = theme_var.get()
        if th == 'custom':
            theme_val = {
                'background': state['custom_bg'],
                'text': state['custom_fg'],
                'heading': state['custom_fg'],
                'link': state['custom_link'],
                'visited': state['custom_link'],
                'quote': state['custom_fg'],
                'code': state['custom_fg'],
                'border': '#888888',
            }
        else:
            theme_val = th
        typo = {}
        if size_var.get().strip():
            typo['size'] = float(size_var.get().strip())
        if lh_var.get().strip():
            typo['line_height'] = float(lh_var.get().strip())
        if margin_var.get().strip():
            typo['margin'] = float(margin_var.get().strip())
        return appsvc.build_config(
            mode=mode_var.get(),
            theme=theme_val,
            dark=dark_var.get(),
            profile=profile_var.get(),
            controls={
                'colors': ctrl_colors.get(),
                'typography': ctrl_typo.get(),
                'spacing': ctrl_spacing.get(),
                'margins': ctrl_margins.get(),
            },
            typography=typo or None,
        )

    def _do_preview():
        try:
            cfg = _build_cfg()
            res = appsvc.preview_appearance(target_path, cfg)
            lines = [
                f'Simulation Profile: {res.get("simulation", "")}',
                f'Warnings: {len(res.get("warnings") or [])}',
            ]
            for w in (res.get('warnings') or []):
                lines.append(f'  - {w}')
            if res.get('swatches'):
                lines.append('\nSwatches:')
                for sw in res['swatches']:
                    lines.append(f'  {sw}')
            lines.append('\nGenerated Preview CSS (offline estimate):\n')
            lines.append(res.get('css', ''))
            _set_output('\n'.join(lines))
            status_var.set('Preview generated (read-only; no file changes).')
        except Exception as exc:
            messagebox.showerror('Appearance Preview Error', str(exc), parent=d)

    def _do_plan():
        for w in prop_inner.winfo_children():
            w.destroy()
        state['prop_vars'].clear()
        state['planned'] = None
        btn_apply.config(state='disabled')
        try:
            cfg = _build_cfg()
            if cfg.mode == ea.Mode.PREVIEW:
                _do_preview()
                return
            planned = appsvc.plan_appearance(target_path, cfg)
            state['planned'] = planned
            props = planned.plan.proposals
            if not props:
                ttk.Label(prop_inner, text='No eligible changes proposed for this EPUB and mode.').pack(anchor='w', padx=6, pady=6)
                status_var.set('Plan complete: 0 proposals.')
                return
            for p in props:
                v = tk.BooleanVar(value=True)
                state['prop_vars'][p.id] = v
                desc = f'{p.path} — {p.explanation} (risk: {p.risk})'
                ttk.Checkbutton(prop_inner, text=desc, variable=v).pack(anchor='w', padx=6, pady=1)
            btn_apply.config(state='normal')
            lines = [f'Planned {len(props)} proposal(s) for mode {cfg.mode}.']
            for p in props:
                lines.append(f'\n[{p.id}] {p.path} ({p.explanation})')
                if p.before:
                    lines.append(f'  BEFORE: {p.before}')
                if p.after:
                    lines.append(f'  AFTER : {p.after[:300]}')
            _set_output('\n'.join(lines))
            status_var.set(f'Planned {len(props)} proposal(s). Review and click Apply Selected… to commit.')
        except Exception as exc:
            messagebox.showerror('Appearance Plan Error', str(exc), parent=d)

    def _do_apply():
        planned = state['planned']
        if planned is None:
            return
        chosen = [pid for pid, v in state['prop_vars'].items() if v.get()]
        if not chosen:
            messagebox.showinfo('Appearance Editor', 'Select at least one proposal to apply.', parent=d)
            return
        if not messagebox.askyesno(
            'Apply Appearance Changes',
            f'Apply {len(chosen)} selected change(s) to {target_path.name} with backup and validation?',
            parent=d,
        ):
            return
        try:
            res = appsvc.apply_appearance(
                planned, chosen,
                backup=bool(getattr(app, 'settings', {}).get('backup', True)),
                validate_native=True,
                journal_dir=journal_dir,
            )
            msg = f'Committed {len(res.changed_paths)} resource(s).'
            if res.backup_path:
                msg += f'\nBackup: {res.backup_path.name}'
            if res.warning:
                msg += f'\nWarning: {res.warning}'
            status_var.set(msg.replace('\n', ' | '))
            messagebox.showinfo('Appearance Applied', msg, parent=d)
            if hasattr(app, 'reload_path'):
                app.reload_path(target_path)
            btn_apply.config(state='disabled')
        except Exception as exc:
            messagebox.showerror('Appearance Apply Error', str(exc), parent=d)

    def _do_restore():
        if not appsvc.has_recovery_journal(target_path, journal_dir):
            messagebox.showinfo('Restore Appearance', 'No appearance recovery journal exists for this EPUB.', parent=d)
            return
        if not messagebox.askyesno(
            'Restore Original Appearance',
            f'Restore original appearance bytes for {target_path.name} using the saved recovery journal?',
            parent=d,
        ):
            return
        try:
            res = appsvc.restore_appearance(target_path, journal_dir, backup=True, validate_native=True)
            status_var.set(f'Restored {len(res.changed_paths)} resource(s).')
            messagebox.showinfo('Appearance Restored', f'Restored {len(res.changed_paths)} resource(s).', parent=d)
        except Exception as exc:
            messagebox.showerror('Restore Appearance Error', str(exc), parent=d)

    btn_preview.config(command=_do_preview)
    btn_plan.config(command=_do_plan)
    btn_apply.config(command=_do_apply)
    btn_restore.config(command=_do_restore)
    d.bind('<Escape>', lambda _e: d.destroy())
    return d
