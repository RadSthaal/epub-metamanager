"""Tkinter/ttk Appearance Editor dialog with visual offline chapter preview (EPUB only)."""

from __future__ import annotations

import io
import tkinter as tk
import uuid
from pathlib import Path
from tkinter import colorchooser, messagebox, ttk
from typing import Any

from PIL import Image

import appearance_service as appsvc
import batch_profiles as bp
import document_preview as dprev
import epub_appearance as ea
import operations as ops
from preview_widget import SafeXhtmlPane

_MODE_EXPLANATIONS = {
    'preview': 'Preview Only: Inspect how a theme looks on your book without changing any file.',
    'reader': 'Reader Controlled: Removes rigid overrides so your e-reader can apply its own fonts, margins, and dark mode.',
    'adaptive': 'Adaptive Theme: Applies light colors normally and switches to your dark palette on supporting readers.',
    'forced': 'Forced Theme: Embeds explicit background, text, link, and spacing rules for readers that ignore dark mode.',
}


def _reload_if_supported(app: Any, target_path: Path) -> None:
    if hasattr(app, 'reload_path'):
        try:
            app.reload_path(target_path)
            return
        except Exception:
            pass
    if hasattr(app, 'books') and hasattr(app, 'replace_loaded_book'):
        try:
            import documents
            resolved = target_path.resolve()
            for b in list(app.books.values()):
                if Path(b.path).resolve() == resolved:
                    if not getattr(b, 'dirty', False):
                        app.replace_loaded_book(b, documents.open_document(b.path))
                    else:
                        b.needs_reload = True
                    break
        except Exception:
            pass


def _resolve_theme_colors(theme_key: str, state: dict[str, Any]) -> dict[str, str]:
    if theme_key == 'custom':
        return {
            'background': state['custom_bg'],
            'text': state['custom_fg'],
            'heading': state['custom_fg'],
            'link': state['custom_link'],
        }
    th = ea.THEMES.get(theme_key)
    if th is None:
        return {'background': '#ffffff', 'text': '#1a1a1a', 'heading': '#111111', 'link': '#1a5fb4'}
    if isinstance(th, dict):
        return {
            'background': str(th.get('background') or '#ffffff'),
            'text': str(th.get('text') or '#1a1a1a'),
            'heading': str(th.get('heading') or th.get('text') or '#111111'),
            'link': str(th.get('link') or '#1a5fb4'),
        }
    return {
        'background': str(getattr(th, 'background', '#ffffff')),
        'text': str(getattr(th, 'text', '#1a1a1a')),
        'heading': str(getattr(th, 'heading', getattr(th, 'text', '#111111'))),
        'link': str(getattr(th, 'link', '#1a5fb4')),
    }


def open_appearance_editor(app, book_or_path, parent=None):
    """Open the resizable, high-DPI-friendly Appearance Editor with visual chapter preview."""
    target_path = Path(book_or_path.path if hasattr(book_or_path, 'path') else book_or_path).resolve()
    if not target_path.name.lower().endswith('.epub'):
        messagebox.showinfo(
            'Appearance Editor',
            'Appearance editing is currently available for EPUB files only.',
            parent=(parent or app),
        )
        return None

    cfg_dir = Path(getattr(app, 'cfg_dir', target_path.parent)) if hasattr(app, 'cfg_dir') else None
    journal_dir = (cfg_dir / 'appearance_journals') if cfg_dir else None
    pal = getattr(app, '_palette', None) or {
        'bg': '#f5f6f8', 'fg': '#1a1a1a', 'entry_bg': '#ffffff', 'entry_fg': '#1a1a1a', 'muted': '#666666',
    }

    d = app.create_dialog(
        f'Appearance Editor — {target_path.name}', 1080, 740,
        parent=(parent or app), modal=False, resizable=True,
    )
    d.minsize(780, 560)

    state: dict[str, Any] = {
        'planned': None,
        'prop_vars': {},
        'custom_bg': '#ffffff',
        'custom_fg': '#1a1a1a',
        'custom_link': '#1a5fb4',
        'session': None,
        'closed': False,
        'adv_visible': False,
        'syncing_scroll': False,
        'last_eligibility': None,
        'last_mode_css': '',
    }
    plan_lc = ops.ApprovalLifecycle()

    def _close_session() -> None:
        sess = state.get('session')
        state['session'] = None
        if sess is not None:
            try:
                dprev.DEFAULT_PREVIEW_MANAGER.unregister(sess)
            except Exception:
                pass
            try:
                sess.close()
            except Exception:
                pass

    def _ensure_session():
        if state['closed']:
            return None
        sess = state.get('session')
        if sess is None or getattr(sess, 'is_closed', True):
            try:
                sess = dprev.DocumentPreviewSession(target_path)
                state['session'] = sess
                dprev.DEFAULT_PREVIEW_MANAGER.register(sess)
            except Exception:
                return None
        return sess

    # Reserve bottom bar first for small-screen & high-DPI accessibility
    bottom_bar = ttk.Frame(d)
    bottom_bar.pack(side='bottom', fill='x', padx=10, pady=(4, 8))
    status_var = tk.StringVar(value='Ready. Preview Only makes no changes to your file.')
    ttk.Label(bottom_bar, textvariable=status_var, style='Muted.TLabel', anchor='w').pack(
        side='left', fill='x', expand=True,
    )
    ttk.Button(bottom_bar, text='Close', command=d.destroy).pack(side='right')

    # Compact notice
    ttk.Label(
        d,
        text='Simplified offline preview only — physical e-readers may render fonts, images, and dark mode differently.',
        style='Muted.TLabel',
        wraplength=1020,
    ).pack(fill='x', padx=10, pady=(6, 2))

    # Top controls
    ctrl = ttk.LabelFrame(d, text='Appearance Settings')
    ctrl.pack(fill='x', padx=10, pady=3)

    mode_var = tk.StringVar(value='preview')
    theme_var = tk.StringVar(value='light')
    dark_var = tk.StringVar(value='dark')
    preview_tone_var = tk.StringVar(value='Light')
    profile_var = tk.StringVar(value='universal')
    size_var = tk.StringVar(value='')
    lh_var = tk.StringVar(value='')
    margin_var = tk.StringVar(value='')
    ctrl_colors = tk.BooleanVar(value=True)
    ctrl_typo = tk.BooleanVar(value=False)
    ctrl_spacing = tk.BooleanVar(value=False)
    ctrl_margins = tk.BooleanVar(value=False)
    view_mode_var = tk.StringVar(value='Side-by-Side')
    sync_scroll_var = tk.BooleanVar(value=True)
    chapter_var = tk.StringVar(value='')

    r0 = ttk.Frame(ctrl)
    r0.pack(fill='x', padx=6, pady=2)
    ttk.Label(r0, text='Mode:').pack(side='left', padx=(0, 4))
    for val, lbl in (
        ('preview', 'Preview Only'),
        ('reader', 'Reader Controlled'),
        ('adaptive', 'Adaptive Theme'),
        ('forced', 'Forced Theme'),
    ):
        ttk.Radiobutton(r0, text=lbl, value=val, variable=mode_var).pack(side='left', padx=6)

    mode_desc_var = tk.StringVar(value=_MODE_EXPLANATIONS['preview'])
    ttk.Label(ctrl, textvariable=mode_desc_var, style='Muted.TLabel', wraplength=1000).pack(
        anchor='w', padx=10, pady=(0, 3),
    )

    r1 = ttk.Frame(ctrl)
    r1.pack(fill='x', padx=6, pady=2)
    theme_lbl = ttk.Label(r1, text='Theme:')
    theme_lbl.pack(side='left', padx=(0, 4))
    theme_choices = list(ea.THEMES.keys()) + ['custom']
    ttk.Combobox(r1, textvariable=theme_var, values=theme_choices, state='readonly', width=14).pack(side='left', padx=(0, 10))
    dark_lbl = ttk.Label(r1, text='Dark Palette:')
    dark_lbl.pack(side='left', padx=(0, 4))
    dark_cb = ttk.Combobox(r1, textvariable=dark_var, values=list(ea.THEMES.keys()), state='disabled', width=12)
    dark_cb.pack(side='left', padx=(0, 10))
    tone_lbl = ttk.Label(r1, text='Preview as:')
    tone_lbl.pack(side='left', padx=(0, 4))
    tone_cb = ttk.Combobox(r1, textvariable=preview_tone_var, values=('Light', 'Dark'), state='disabled', width=7)
    tone_cb.pack(side='left', padx=(0, 10))
    ttk.Label(r1, text='Reader Profile:').pack(side='left', padx=(0, 4))
    ttk.Combobox(r1, textvariable=profile_var, values=list(ea.PROFILES.keys()), state='readonly', width=12).pack(side='left', padx=(0, 12))
    ttk.Label(r1, text='Font (em):').pack(side='left', padx=(0, 3))
    ttk.Entry(r1, textvariable=size_var, width=5).pack(side='left', padx=(0, 8))
    ttk.Label(r1, text='Line spacing:').pack(side='left', padx=(0, 3))
    ttk.Entry(r1, textvariable=lh_var, width=5).pack(side='left', padx=(0, 8))
    ttk.Label(r1, text='Margin (em):').pack(side='left', padx=(0, 3))
    ttk.Entry(r1, textvariable=margin_var, width=5).pack(side='left')

    r2 = ttk.Frame(ctrl)
    r2.pack(fill='x', padx=6, pady=(2, 4))
    ttk.Label(r2, text='Reader controls:').pack(side='left', padx=(0, 4))
    for var, lbl in ((ctrl_colors, 'Colors'), (ctrl_typo, 'Typography'), (ctrl_spacing, 'Spacing'), (ctrl_margins, 'Margins')):
        ttk.Checkbutton(r2, text=lbl, variable=var).pack(side='left', padx=4)
    ttk.Separator(r2, orient='vertical').pack(side='left', fill='y', padx=8)

    def _pick(key: str, label: str):
        c = colorchooser.askcolor(color=state[key], title=f'Select {label}', parent=d)
        if c and c[1]:
            state[key] = c[1]
            _invalidate_plan('Custom color changed — click Plan Changes to review updated proposals.')
            theme_var.set('custom')
            swatch_lbl.config(text=f'Custom: {state["custom_bg"]} / {state["custom_fg"]} / {state["custom_link"]}')
            _render_visual_preview()

    ttk.Button(r2, text='BG Color…', command=lambda: _pick('custom_bg', 'Background')).pack(side='left', padx=2)
    ttk.Button(r2, text='Text Color…', command=lambda: _pick('custom_fg', 'Text')).pack(side='left', padx=2)
    ttk.Button(r2, text='Link Color…', command=lambda: _pick('custom_link', 'Link')).pack(side='left', padx=2)
    swatch_lbl = ttk.Label(r2, text='', style='Muted.TLabel')
    swatch_lbl.pack(side='left', padx=6)

    def _ec_paths() -> tuple[str, str]:
        try:
            import dialogs
            settings = getattr(app, 'settings', {}) or {}
            jar = str(dialogs.detect_epubcheck_jar(settings.get('epubcheck_jar', '')) or '')
            java = str(dialogs.detect_java_executable(settings.get('java_path', '')) or 'java')
            return jar, java
        except Exception:
            return '', 'java'

    jar_found, java_found = _ec_paths()
    use_epubcheck = tk.BooleanVar(value=False)
    ttk.Separator(r2, orient='vertical').pack(side='left', fill='y', padx=8)
    ttk.Checkbutton(
        r2,
        text='Validate with EPUBCheck' + ('' if jar_found else ' (not configured)'),
        variable=use_epubcheck,
        state=('normal' if jar_found else 'disabled'),
    ).pack(side='left', padx=4)

    # Action bar
    act = ttk.Frame(d)
    act.pack(fill='x', padx=10, pady=3)
    btn_plan = ttk.Button(act, text='Plan Changes')
    btn_apply = ttk.Button(act, text='Apply Selected…', state='disabled')
    btn_batch = ttk.Button(act, text='Add to Batch Profile…')
    btn_restore = ttk.Button(act, text='Restore Original Appearance')
    btn_adv = ttk.Button(act, text='Show Advanced Technical Details (CSS & Contrast)')
    btn_plan.pack(side='left', padx=(0, 4))
    btn_apply.pack(side='left', padx=(0, 4))
    btn_batch.pack(side='left', padx=(0, 8))
    ttk.Label(act, text='Chapter:').pack(side='left', padx=(4, 2))
    chapter_cb = ttk.Combobox(act, textvariable=chapter_var, state='readonly', width=24)
    chapter_cb.pack(side='left', padx=(0, 6))
    ttk.Label(act, text='View:').pack(side='left', padx=(2, 2))
    view_cb = ttk.Combobox(
        act, textvariable=view_mode_var, state='readonly', width=14,
        values=('Side-by-Side', 'Proposed Only', 'Original Only'),
    )
    view_cb.pack(side='left', padx=(0, 6))
    ttk.Checkbutton(act, text='Sync scroll', variable=sync_scroll_var).pack(side='left', padx=(2, 6))
    btn_restore.pack(side='right', padx=(4, 0))
    btn_adv.pack(side='right', padx=(4, 0))

    elig_var = tk.StringVar(value='Eligibility: Checking…')
    elig_lbl = ttk.Label(d, textvariable=elig_var, anchor='w', wraplength=1040, padding=(10, 2))
    elig_lbl.pack(fill='x', padx=10, pady=(0, 2))

    # Primary visual preview area (Before / After actual chapter content)
    main_split = ttk.PanedWindow(d, orient='vertical')
    main_split.pack(fill='both', expand=True, padx=10, pady=4)

    prev_split = ttk.PanedWindow(main_split, orient='horizontal')
    orig_pane = SafeXhtmlPane(prev_split, 'Original Appearance', palette=pal, compact=False)
    prop_pane = SafeXhtmlPane(prev_split, 'Proposed Appearance (Preview)', palette=pal, compact=False)
    prev_split.add(orig_pane, weight=1)
    prev_split.add(prop_pane, weight=1)
    main_split.add(prev_split, weight=4)

    def _wire_sync_scroll(src_pane: SafeXhtmlPane, dst_pane: SafeXhtmlPane) -> None:
        orig_yscroll = src_pane.text.cget('yscrollcommand')
        def _on_yview(first, last):
            if orig_yscroll:
                try:
                    src_pane.tk.call(orig_yscroll, first, last)
                except Exception:
                    pass
            if sync_scroll_var.get() and not state['syncing_scroll']:
                state['syncing_scroll'] = True
                try:
                    dst_pane.text.yview_moveto(first)
                except Exception:
                    pass
                finally:
                    state['syncing_scroll'] = False
        src_pane.text.configure(yscrollcommand=_on_yview)

    _wire_sync_scroll(orig_pane, prop_pane)
    _wire_sync_scroll(prop_pane, orig_pane)

    # Proposals + collapsible advanced technical details
    lower_frame = ttk.Frame(main_split)
    prop_frame = ttk.LabelFrame(lower_frame, text='Proposed Changes (checked items will be applied)')
    prop_frame.pack(fill='both', expand=True)
    prop_canvas = tk.Canvas(prop_frame, height=100, highlightthickness=0)
    prop_vs = ttk.Scrollbar(prop_frame, orient='vertical', command=prop_canvas.yview)
    prop_inner = ttk.Frame(prop_canvas)
    prop_inner.bind('<Configure>', lambda _e: prop_canvas.configure(scrollregion=prop_canvas.bbox('all')))
    prop_canvas.create_window((0, 0), window=prop_inner, anchor='nw')
    prop_canvas.configure(yscrollcommand=prop_vs.set)
    prop_canvas.pack(side='left', fill='both', expand=True)
    prop_vs.pack(side='right', fill='y')
    main_split.add(lower_frame, weight=1)

    adv_frame = ttk.LabelFrame(d, text='Advanced Technical Details (Generated CSS & Contrast Report)')
    out_text = tk.Text(adv_frame, wrap='word', height=9, font=('TkFixedFont', 9), state='disabled')
    out_vs = ttk.Scrollbar(adv_frame, orient='vertical', command=out_text.yview)
    out_text.configure(yscrollcommand=out_vs.set)
    out_text.pack(side='left', fill='both', expand=True, padx=4, pady=4)
    out_vs.pack(side='right', fill='y', pady=4)

    def _set_output(txt: str):
        out_text.config(state='normal')
        out_text.delete('1.0', 'end')
        out_text.insert('1.0', txt)
        out_text.config(state='disabled')

    def _toggle_adv():
        if state['adv_visible']:
            adv_frame.pack_forget()
            btn_adv.config(text='Show Advanced Technical Details (CSS & Contrast)')
            state['adv_visible'] = False
        else:
            adv_frame.pack(side='bottom', fill='x', padx=10, pady=(0, 4), before=bottom_bar)
            btn_adv.config(text='Hide Advanced Technical Details')
            state['adv_visible'] = True

    def _apply_view_mode(*_a):
        vm = view_mode_var.get()
        for child in list(prev_split.panes()):
            prev_split.forget(child)
        if vm == 'Original Only':
            prev_split.add(orig_pane, weight=1)
        elif vm == 'Proposed Only':
            prev_split.add(prop_pane, weight=1)
        else:
            prev_split.add(orig_pane, weight=1)
            prev_split.add(prop_pane, weight=1)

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

    def _render_pane_content(pane: SafeXhtmlPane, res, colors: dict[str, str] | None = None, *, size_em: float = 1.0, lh: float = 1.4, margin_em: float = 1.0):
        from gui import make_tk_photo
        pane._photos.clear()
        t = pane.text
        t.config(state='normal')
        t.delete('1.0', 'end')
        base_px = max(8, min(22, int(round(10 * size_em))))
        pad_x = max(8, min(56, int(round(14 * margin_em))))
        line_gap = max(1, min(14, int(round((lh - 1.0) * base_px))))
        if colors:
            bg = colors.get('background', '#ffffff')
            fg = colors.get('text', '#1a1a1a')
            hd = colors.get('heading', fg)
            lk = colors.get('link', '#1a5fb4')
            t.config(bg=bg, fg=fg, padx=pad_x, pady=10, spacing2=line_gap)
            t.tag_configure('h1', foreground=hd, font=('TkDefaultFont', base_px + 5, 'bold'))
            t.tag_configure('h2', foreground=hd, font=('TkDefaultFont', base_px + 3, 'bold'))
            t.tag_configure('h3', foreground=hd, font=('TkDefaultFont', base_px + 1, 'bold'))
            t.tag_configure('link', foreground=lk, underline=True)
            t.tag_configure('plain', font=('TkDefaultFont', base_px))
        else:
            t.config(bg='#ffffff', fg='#1a1a1a', padx=14, pady=10, spacing2=3)
            t.tag_configure('h1', foreground='#111111', font=('TkDefaultFont', 15, 'bold'))
            t.tag_configure('h2', foreground='#111111', font=('TkDefaultFont', 13, 'bold'))
            t.tag_configure('h3', foreground='#111111', font=('TkDefaultFont', 11, 'bold'))
            t.tag_configure('link', foreground='#1a5fb4', underline=True)
        img_map = {im.src: im.data for im in res.images if im.data}
        for kind, payload, tags in res.runs:
            if kind in ('text', 'newline', 'hr'):
                t.insert('end', payload, tags)
            elif kind == 'image':
                src, alt = payload
                raw_b = img_map.get(src)
                if raw_b:
                    try:
                        with Image.open(io.BytesIO(raw_b)) as raw_im:
                            raw_im.load()
                            im = raw_im.copy()
                        im.thumbnail((220, 220))
                        ph = make_tk_photo(pane, im)
                        pane._photos.append(ph)
                        t.image_create('end', image=ph)
                        t.insert('end', '\n', tags)
                        continue
                    except Exception:
                        pass
                t.insert('end', (f'[Image: {alt or src}]' if (alt or src) else '[Image]') + '\n', ('muted',))
        if res.truncated:
            t.insert('end', '\n[Preview truncated at safe display limit]\n', ('muted',))
        t.config(state='disabled')

    def _update_mode_controls(mode: str) -> None:
        if mode == 'adaptive':
            theme_lbl.config(text='Light / Fallback Palette:')
            dark_lbl.config(text='Dark Palette:')
            dark_cb.config(state='readonly')
            tone_cb.config(state='readonly')
        else:
            theme_lbl.config(text='Theme:')
            dark_lbl.config(text='Dark Palette:')
            dark_cb.config(state='disabled')
            tone_cb.config(state='disabled')

    def _render_visual_preview(*_a):
        mode = mode_var.get()
        _update_mode_controls(mode)
        mode_desc_var.set(_MODE_EXPLANATIONS.get(mode, ''))
        sess = _ensure_session()
        if sess is None or not sess.sections:
            orig_pane.render_plain('No previewable chapter content available.')
            prop_pane.render_plain('No previewable chapter content available.')
            return
        idx = chapter_cb.current()
        if idx < 0 or idx >= len(sess.sections):
            idx = 0
            chapter_cb.current(0)
        cur_sec = sess.sections[idx]
        cur_entry = getattr(cur_sec, 'entry', '') or getattr(cur_sec, 'path', '')
        try:
            res = sess.render_section(idx)
        except Exception as exc:
            orig_pane.render_plain(f'Preview error: {exc}')
            prop_pane.render_plain(f'Preview error: {exc}')
            return

        try:
            s_em = float(size_var.get().strip()) if size_var.get().strip() else 1.0
        except ValueError:
            s_em = 1.0
        try:
            lh_v = float(lh_var.get().strip()) if lh_var.get().strip() else 1.4
        except ValueError:
            lh_v = 1.4
        try:
            m_em = float(margin_var.get().strip()) if margin_var.get().strip() else 1.0
        except ValueError:
            m_em = 1.0

        _render_pane_content(orig_pane, res, colors=None)
        if mode == 'reader':
            _render_pane_content(prop_pane, res, colors={'background': '#fafafa', 'text': '#222222', 'heading': '#111111', 'link': '#1a5fb4'}, size_em=s_em, lh=lh_v, margin_em=m_em)
        elif mode == 'adaptive':
            tkey = dark_var.get() if preview_tone_var.get().strip().lower() == 'dark' else theme_var.get()
            cols = _resolve_theme_colors(tkey, state)
            _render_pane_content(prop_pane, res, colors=cols, size_em=s_em, lh=lh_v, margin_em=m_em)
        else:
            cols = _resolve_theme_colors(theme_var.get(), state)
            _render_pane_content(prop_pane, res, colors=cols, size_em=s_em, lh=lh_v, margin_em=m_em)

        try:
            cfg = _build_cfg()
            pv = appsvc.preview_appearance(target_path, cfg, journal_dir=journal_dir)
            elig = pv.get('eligibility') or {}
            state['last_eligibility'] = elig
            mode_css = pv.get('mode_css') or pv.get('css', '')
            state['last_mode_css'] = mode_css

            # Eligibility banner distinguishing simulation vs applicable changes
            if mode == 'preview':
                elig_var.set(
                    'Preview Only (read-only simulation — no file changes). '
                    'Choose Reader Controlled, Adaptive Theme, or Forced Theme to check eligibility and plan edits.'
                )
            else:
                st = elig.get('status', '')
                base_sum = elig.get('summary') or 'Eligibility unavailable.'
                if st in ('unsupported', 'refused'):
                    elig_var.set(f'{base_sum}  [Hypothetical preview only — will not modify file]')
                else:
                    ch_note = ''
                    elig_paths = set(elig.get('eligible_paths') or ())
                    inelig_map = elig.get('ineligible_reasons') or {}
                    if cur_entry:
                        if cur_entry in elig_paths:
                            ch_note = '  |  Current chapter: eligible'
                        elif cur_entry in inelig_map:
                            ch_note = f'  |  Current chapter: skipped ({inelig_map[cur_entry]}) — simulation only'
                    elig_var.set(base_sum + ch_note)

            mode_label = appsvc.MODE_LABELS.get(cfg.mode, mode)
            lines = [
                f'Mode: {mode_label}',
                f'Eligibility: {elig.get("summary", "Unknown")}',
                f'Simulation Profile: {pv.get("simulation", "")}',
                f'Warnings: {len(pv.get("warnings") or [])}',
            ]
            for w in (pv.get('warnings') or []):
                lines.append(f'  - {w}')
            if elig.get('document_reasons'):
                lines.append('\nDocument-level reasons:')
                lines.extend(f'  - {rsn}' for rsn in elig['document_reasons'])
            if elig.get('ineligible_reasons'):
                lines.append(f'\nProtected / skipped chapters ({len(elig["ineligible_reasons"])}):')
                for path_k, rsn in list(elig['ineligible_reasons'].items())[:40]:
                    lines.append(f'  - {path_k}: {rsn}')
                if len(elig['ineligible_reasons']) > 40:
                    lines.append(f'  ... and {len(elig["ineligible_reasons"]) - 40} more')
            if pv.get('swatches'):
                lines.append('\nSwatches:')
                lines.extend(f'  {sw}' for sw in pv['swatches'])
            lines.append(f'\nGenerated {mode_label} CSS (offline estimate):\n')
            lines.append(mode_css)
            _set_output('\n'.join(lines))
        except Exception as exc:
            elig_var.set(f'Eligibility check unavailable: {exc}')
            _set_output(f'Technical preview unavailable: {exc}')

    def _show_prop_notice(header: str, details: list[str] | tuple[str, ...] = ()) -> None:
        ttk.Label(prop_inner, text=header, wraplength=920, justify='left').pack(anchor='w', padx=6, pady=(6, 2))
        for line in details:
            ttk.Label(prop_inner, text=f'• {line}', style='Muted.TLabel', wraplength=900, justify='left').pack(
                anchor='w', padx=14, pady=1
            )

    def _invalidate_plan(reason: str = '') -> None:
        had_plan = plan_lc.invalidate(reason) or state['planned'] is not None or bool(state['prop_vars'])
        state['planned'] = None
        state['prop_vars'].clear()
        for w in prop_inner.winfo_children():
            w.destroy()
        btn_apply.config(state='disabled')
        if had_plan or reason:
            msg = reason or (
                'Preview Only is read-only. Previous plan cleared.'
                if mode_var.get() == 'preview'
                else 'Appearance settings changed — click Plan Changes to review updated proposals before applying.'
            )
            _show_prop_notice(msg)
            status_var.set(msg)

    def _on_setting_changed(*_a):
        if mode_var.get() == 'preview':
            _invalidate_plan('Preview Only is read-only. Previous plan cleared.' if state['planned'] is not None else '')
        elif state['planned'] is not None or state['prop_vars']:
            _invalidate_plan('Appearance settings changed — click Plan Changes to review updated proposals before applying.')
        _render_visual_preview()

    def _plan_policy() -> tuple[bool, str, str]:
        if not use_epubcheck.get():
            return (False, '', 'java')
        jar, java = _ec_paths()
        return (True, jar, java)

    def _do_plan():
        for w in prop_inner.winfo_children():
            w.destroy()
        state['prop_vars'].clear()
        state['planned'] = None
        btn_apply.config(state='disabled')
        _render_visual_preview()
        try:
            cfg = _build_cfg()
            if cfg.mode == ea.Mode.PREVIEW:
                _show_prop_notice(
                    'Preview Only is read-only. Choose Reader Controlled, Adaptive Theme, or Forced Theme to plan file changes.'
                )
                status_var.set('Preview updated (read-only; no file changes).')
                return
            planned = appsvc.plan_appearance(target_path, cfg, journal_dir=journal_dir)
            req = plan_lc.begin(
                'epub.appearance',
                target_path,
                cfg,
                validation_policy=_plan_policy(),
                revision=planned.source_snapshot.digest.hex(),
            )
            if not plan_lc.accept(req, planned, current_config=_build_cfg(), current_policy=_plan_policy()):
                _invalidate_plan('Appearance settings changed while planning — please re-plan.')
                return
            state['planned'] = planned
            props = planned.plan.proposals
            elig = planned.eligibility
            if not props:
                header = elig.summary if elig else 'No eligible changes proposed for this EPUB and mode.'
                detail_lines: list[str] = []
                if elig and elig.document_reasons:
                    detail_lines.extend(elig.document_reasons)
                for wmsg in planned.warnings:
                    if wmsg not in detail_lines:
                        detail_lines.append(wmsg)
                if elig and elig.ineligible_reasons:
                    detail_lines.append(
                        f'Protected/skipped chapters: {len(elig.ineligible_reasons)} of {elig.total_chapters}.'
                    )
                    for p_k, rsn in list(elig.ineligible_reasons.items())[:15]:
                        detail_lines.append(f'{p_k}: {rsn}')
                _show_prop_notice(header, detail_lines)
                st_label = elig.status if elig else 'no_proposals'
                status_var.set(f'Plan complete ({st_label}): 0 proposals. {header}')
                return
            if elig:
                summary_line = (
                    f'{elig.eligible_chapters} eligible, {elig.ineligible_chapters} skipped/protected '
                    f'(out of {elig.total_chapters} content chapters).'
                )
                ttk.Label(prop_inner, text=summary_line, style='Muted.TLabel', wraplength=920).pack(
                    anchor='w', padx=6, pady=(4, 2)
                )
            for p in props:
                v = tk.BooleanVar(value=True)
                state['prop_vars'][p.id] = v
                desc = f'{p.path} — {p.explanation} (risk: {p.risk})'
                ttk.Checkbutton(prop_inner, text=desc, variable=v).pack(anchor='w', padx=6, pady=1)
            if elig and elig.ineligible_reasons:
                skip_lines = [f'{pk}: {rsn}' for pk, rsn in list(elig.ineligible_reasons.items())[:12]]
                if len(elig.ineligible_reasons) > 12:
                    skip_lines.append(f'… and {len(elig.ineligible_reasons) - 12} more skipped chapter(s)')
                _show_prop_notice(
                    f'Skipped/protected chapters ({len(elig.ineligible_reasons)} — will NOT be modified):',
                    skip_lines,
                )
            btn_apply.config(state='normal')
            status_var.set(
                f'Planned {len(props)} change(s)'
                + (f' ({elig.eligible_chapters}/{elig.total_chapters} chapters eligible)' if elig else '')
                + '. Review the preview and click Apply Selected… to save.'
            )
        except (ea.Refused, ea.Conflict) as exc:
            _show_prop_notice(f'Refused: {exc}')
            elig_var.set(f'Refused: {exc}  [Hypothetical preview only — will not modify file]')
            status_var.set(f'Plan refused: {exc}')
        except Exception as exc:
            _show_prop_notice(f'Could not plan changes: {exc}')
            status_var.set(f'Plan failed: {exc}')
            messagebox.showerror('Appearance Plan Error', str(exc), parent=d)

    def _do_apply():
        if mode_var.get() == 'preview':
            _invalidate_plan('Preview Only mode cannot modify files. Previous plan cleared.')
            return
        planned = state['planned']
        if planned is None:
            btn_apply.config(state='disabled')
            return
        try:
            cur_cfg = _build_cfg()
        except Exception as exc:
            _invalidate_plan(f'Invalid appearance settings: {exc}')
            return
        if cur_cfg.mode == ea.Mode.PREVIEW:
            _invalidate_plan('Preview Only mode cannot modify files. Previous plan cleared.')
            return
        if cur_cfg != planned.config:
            _invalidate_plan('Appearance settings changed since planning — click Plan Changes to re-plan.')
            return
        verified_plan, stale_err = plan_lc.verify_for_apply(
            current_path=target_path, current_config=cur_cfg,
            current_operation='epub.appearance', current_policy=_plan_policy(),
        )
        if stale_err or verified_plan is None:
            _invalidate_plan(stale_err or 'Plan is no longer current — click Plan Changes to re-plan.')
            return
        planned = verified_plan
        chosen = [pid for pid, v in state['prop_vars'].items() if v.get()]
        if not chosen:
            messagebox.showinfo('Appearance Editor', 'Select at least one change to apply.', parent=d)
            return
        req_ec = bool(use_epubcheck.get())
        jar_cur, java_cur = _ec_paths()
        if req_ec and not jar_cur:
            messagebox.showerror(
                'Appearance Apply Refused',
                'Official EPUBCheck validation is required but epubcheck.jar is not configured or not found.',
                parent=d,
            )
            return
        if not messagebox.askyesno(
            'Apply Appearance Changes',
            f'Apply {len(chosen)} selected change(s) to {target_path.name} with backup and validation?',
            parent=d,
        ):
            return
        _close_session()
        try:
            res = appsvc.apply_appearance(
                planned, chosen,
                backup=bool(getattr(app, 'settings', {}).get('backup', True)),
                validate_native=True,
                epubcheck_jar=(jar_cur if req_ec else ''),
                java_path=java_cur,
                require_epubcheck=req_ec,
                expected_config=cur_cfg,
                journal_dir=journal_dir,
            )
            msg = f'Applied appearance changes to {len(res.changed_paths)} resource(s).'
            if res.backup_path:
                msg += f'\nBackup: {res.backup_path.name}'
            if res.warning:
                msg += f'\nWarning: {res.warning}'
            status_var.set(msg.replace('\n', ' | '))
            messagebox.showinfo('Appearance Applied', msg, parent=d)
            _reload_if_supported(app, target_path)
            _invalidate_plan()
            _render_visual_preview()
        except Exception as exc:
            status_var.set(f'Apply refused/failed: {exc}')
            messagebox.showerror('Appearance Apply Error', str(exc), parent=d)

    def _do_restore():
        if not appsvc.has_recovery_journal(target_path, journal_dir):
            messagebox.showinfo('Restore Appearance', 'No appearance recovery journal exists for this EPUB.', parent=d)
            return
        req_ec = bool(use_epubcheck.get())
        jar_cur, java_cur = _ec_paths()
        if req_ec and not jar_cur:
            msg = 'Official EPUBCheck validation is required but epubcheck.jar is not configured or not found.'
            status_var.set(f'Restore refused: {msg}')
            messagebox.showerror('Restore Appearance Refused', msg, parent=d)
            return
        if not messagebox.askyesno(
            'Restore Original Appearance',
            f'Restore original appearance for {target_path.name} using the saved recovery journal?',
            parent=d,
        ):
            return
        _close_session()
        try:
            res = appsvc.restore_appearance(
                target_path,
                journal_dir,
                backup=bool(getattr(app, 'settings', {}).get('backup', True)),
                validate_native=True,
                epubcheck_jar=(jar_cur if req_ec else ''),
                java_path=java_cur,
                require_epubcheck=req_ec,
            )
            status_var.set(f'Restored {len(res.changed_paths)} resource(s).')
            messagebox.showinfo('Appearance Restored', f'Restored {len(res.changed_paths)} resource(s).', parent=d)
            _invalidate_plan()
            _reload_if_supported(app, target_path)
            _render_visual_preview()
        except Exception as exc:
            err_txt = str(exc)
            title = 'Restore Appearance Refused' if isinstance(exc, appsvc.tx.IntegrityError) else 'Restore Appearance Error'
            status_var.set(f'Restore refused: {err_txt}')
            messagebox.showerror(title, err_txt, parent=d)

    def _do_batch():
        try:
            import workspace_dialogs as wd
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
            typo: dict[str, float] = {}
            if size_var.get().strip():
                typo['size'] = float(size_var.get().strip())
            if lh_var.get().strip():
                typo['line_height'] = float(lh_var.get().strip())
            if margin_var.get().strip():
                typo['margin'] = float(margin_var.get().strip())
            req_ec = bool(use_epubcheck.get())
            jar_cur, java_cur = _ec_paths()
            step = bp.ProfileStep(
                step_id=uuid.uuid4().hex[:8],
                operation_id='epub.appearance',
                label=f'Appearance ({mode_var.get()}: {th})',
                enabled=True,
                params={
                    'mode': mode_var.get(),
                    'theme': theme_val,
                    'dark': dark_var.get(),
                    'profile': profile_var.get(),
                    'controls': {
                        'colors': bool(ctrl_colors.get()),
                        'typography': bool(ctrl_typo.get()),
                        'spacing': bool(ctrl_spacing.get()),
                        'margins': bool(ctrl_margins.get()),
                    },
                    'typography': typo,
                    'validate_native': True,
                    'require_epubcheck': req_ec,
                    'epubcheck_jar': (jar_cur if req_ec else ''),
                    'java_path': java_cur,
                },
            )
            wd.add_step_to_batch_profile(app, step, parent=d)
        except Exception as exc:
            messagebox.showerror('Batch Profile Error', str(exc), parent=d)

    # Populate chapter list from shared preview session
    sess = _ensure_session()
    if sess is not None and sess.sections:
        ch_labels = [f'{i + 1}. {s.title}' for i, s in enumerate(sess.sections)]
        chapter_cb.config(values=ch_labels)
        chapter_cb.current(0)
    else:
        chapter_cb.config(values=['No chapters'])
        chapter_cb.current(0)

    btn_plan.config(command=_do_plan)
    btn_apply.config(command=_do_apply)
    btn_batch.config(command=_do_batch)
    btn_restore.config(command=_do_restore)
    btn_adv.config(command=_toggle_adv)

    for v in (mode_var, theme_var, dark_var, profile_var, size_var, lh_var, margin_var, ctrl_colors, ctrl_typo, ctrl_spacing, ctrl_margins):
        v.trace_add('write', _on_setting_changed)
    use_epubcheck.trace_add('write', _on_setting_changed)
    preview_tone_var.trace_add('write', _render_visual_preview)
    chapter_cb.bind('<<ComboboxSelected>>', _render_visual_preview)
    view_cb.bind('<<ComboboxSelected>>', _apply_view_mode)

    d._appearance_state = {
        'mode_var': mode_var,
        'theme_var': theme_var,
        'dark_var': dark_var,
        'preview_tone_var': preview_tone_var,
        'sync_scroll_var': sync_scroll_var,
        'use_epubcheck': use_epubcheck,
        'theme_lbl': theme_lbl,
        'dark_lbl': dark_lbl,
        'elig_var': elig_var,
        'status_var': status_var,
        'btn_apply': btn_apply,
        'do_plan': _do_plan,
        'do_apply': _do_apply,
        'state': state,
    }

    def _on_destroy(ev):
        if ev.widget is d:
            state['closed'] = True
            plan_lc.close()
            _close_session()

    d.bind('<Destroy>', _on_destroy, add='+')
    d.bind('<Escape>', lambda _e: d.destroy())
    _render_visual_preview()
    return d
