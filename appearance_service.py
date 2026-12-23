"""GUI-independent host adapter for EPUB Appearance Engine (epub_appearance).

Follows the host integration contract:
- Zero Tkinter imports.
- Preview Only is strictly read-only with zero file mutations.
- Persistent changes (Reader Controlled, Adaptive Theme, Forced Theme) and Restore
  flow through directory_lock, persistence.Snapshot verification, member before_sha256
  verification, byte-preserving candidate ZIP creation (mimetype uncompressed first),
  Native Document Audit (+ optional EPUBCheck) regression gating, verified exclusive
  backup creation, and atomic os.replace.
- Closes any open DocumentPreviewSession for the target path before committing so
  Windows file replacement never collides with a pinned read handle.
- Stores recovery journals strictly in the per-user config directory under
  appearance_journals/, never inside user ebooks.
"""

from __future__ import annotations

import base64
from collections import Counter, OrderedDict
import hashlib
import json
import os
import sys
import zipfile
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Callable

import document_protection as dp
import epub_appearance as ea
import native_validation
import persistence as tx

LIMITATIONS_NOTICE = (
    'Preview simulations are simplified offline estimates. Actual rendering, dark-mode media queries, '
    'and publisher-style overrides vary across physical e-readers and reading apps (compatibility unverified).'
)

MODE_LABELS = {
    ea.Mode.PREVIEW: 'Preview Only',
    ea.Mode.READER: 'Reader Controlled',
    ea.Mode.ADAPTIVE: 'Adaptive Theme',
    ea.Mode.FORCED: 'Forced Theme',
}


def parse_mode(mode: str | ea.Mode) -> ea.Mode:
    if isinstance(mode, ea.Mode):
        return mode
    m = str(mode or 'preview').strip().lower()
    mapping = {
        'preview': ea.Mode.PREVIEW,
        'preview only': ea.Mode.PREVIEW,
        'reader': ea.Mode.READER,
        'reader controlled': ea.Mode.READER,
        'adaptive': ea.Mode.ADAPTIVE,
        'adaptive theme': ea.Mode.ADAPTIVE,
        'forced': ea.Mode.FORCED,
        'forced theme': ea.Mode.FORCED,
    }
    if m not in mapping:
        raise ValueError(f'Unknown appearance mode: {mode!r}')
    return mapping[m]


def build_palette(theme: str | ea.Palette | dict[str, str]) -> str | ea.Palette:
    if isinstance(theme, ea.Palette):
        return theme
    if isinstance(theme, dict):
        return ea.Palette(
            background=theme['background'],
            text=theme['text'],
            heading=theme.get('heading', theme['text']),
            link=theme.get('link', '#1a5fb4'),
            visited=theme.get('visited', theme.get('link', '#5e4fa2')),
            quote=theme.get('quote', theme['text']),
            code=theme.get('code', theme['text']),
            border=theme.get('border', '#888888'),
        )
    name = str(theme or 'light').strip().lower()
    if name not in ea.THEMES:
        raise ValueError(f'Unknown appearance theme: {theme!r}')
    return name


def build_config(
    *,
    mode: str | ea.Mode = ea.Mode.PREVIEW,
    theme: str | ea.Palette | dict[str, str] = 'light',
    dark: str | ea.Palette | dict[str, str] = 'dark',
    profile: str = 'universal',
    controls: dict[str, bool] | None = None,
    typography: dict[str, Any] | None = None,
) -> ea.Config:
    m = parse_mode(mode)
    prof_name = str(profile or 'universal').strip().lower()
    prof = ea.PROFILES.get(prof_name, ea.PROFILES['universal'])
    ctrl_kwargs = {
        'colors': True, 'typography': False, 'spacing': False,
        'margins': False, 'priorities': False, 'duplicates': False,
    }
    if controls:
        for k in ctrl_kwargs:
            if k in controls:
                ctrl_kwargs[k] = bool(controls[k])
    typo_fields = (
        'family', 'size', 'line_height', 'paragraph_gap', 'indent',
        'align', 'margin', 'heading_size', 'letter_spacing', 'word_spacing', 'hyphens',
    )
    typo_kwargs: dict[str, Any] = {}
    if typography:
        for k in typo_fields:
            if k in typography and typography[k] not in (None, ''):
                typo_kwargs[k] = typography[k]
    return ea.Config(
        mode=m,
        theme=build_palette(theme),
        dark=build_palette(dark),
        profile=prof,
        controls=ea.Controls(**ctrl_kwargs),
        typography=ea.Typography(**typo_kwargs),
    )


def _close_open_preview(path: Path) -> None:
    dprev = sys.modules.get('document_preview')
    if dprev is not None and hasattr(dprev, 'DEFAULT_PREVIEW_MANAGER'):
        dprev.DEFAULT_PREVIEW_MANAGER.close_for_path(path)


def _journal_path_for(path: Path, journal_dir: Path | None) -> Path | None:
    if journal_dir is None:
        return None
    key = hashlib.sha256(os.path.normcase(str(path.resolve(strict=False))).encode('utf-8')).hexdigest()
    return Path(journal_dir) / f'{key}.journal.json'


def _serialize_config(cfg: ea.Config) -> dict[str, Any]:
    def _ser_pal(p: str | ea.Palette):
        return p if isinstance(p, str) else asdict(p)
    return {
        'mode': str(cfg.mode),
        'theme': _ser_pal(cfg.theme),
        'dark': _ser_pal(cfg.dark),
        'profile': cfg.profile.name,
        'controls': asdict(cfg.controls),
        'typography': asdict(cfg.typography),
    }


def _deserialize_config(d: dict[str, Any]) -> ea.Config:
    return build_config(
        mode=d.get('mode', 'reader'),
        theme=d.get('theme', 'light'),
        dark=d.get('dark', 'dark'),
        profile=d.get('profile', 'universal'),
        controls=d.get('controls'),
        typography=d.get('typography'),
    )


def _save_journal(journal_path: Path, post_digest_hex: str, journal: ea.Journal) -> None:
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        'post_commit_sha256': post_digest_hex,
        'expected': journal.expected,
        'originals': [
            [p, base64.b64encode(data).decode('ascii')]
            for p, data in journal.originals
        ],
        'steps': list(journal.steps),
        'config': _serialize_config(journal.config),
    }
    tmp = journal_path.with_suffix('.tmp')
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding='utf-8')
    os.replace(tmp, journal_path)


def _load_journal(journal_path: Path) -> tuple[str, ea.Journal] | None:
    if not journal_path.is_file():
        return None
    raw = json.loads(journal_path.read_text(encoding='utf-8'))
    originals = tuple((p, base64.b64decode(b64.encode('ascii'))) for p, b64 in raw['originals'])
    cfg = _deserialize_config(raw['config'])
    steps = tuple((str(rev), tuple(str(i) for i in ids)) for rev, ids in raw['steps'])
    j = ea.Journal(
        expected=raw['expected'],
        originals=originals,
        steps=steps,
        config=cfg,
    )
    return raw.get('post_commit_sha256', ''), j


def _write_candidate_zip(src_path: Path, dst_tmp: Path, replacements: tuple[Any, ...]) -> None:
    """Copy src_path ZIP to dst_tmp, replacing only approved members byte-for-byte."""
    rep_map = {r.path: r for r in replacements}
    with zipfile.ZipFile(src_path, 'r') as zin:
        infos = zin.infolist()
        existing = {zi.filename for zi in infos}
        for rpath, rep in rep_map.items():
            if rpath not in existing:
                raise tx.IntegrityError(f'Approved appearance target missing from archive: {rpath}')
            cur_bytes = zin.read(rpath)
            cur_sha = hashlib.sha256(cur_bytes).hexdigest()
            if cur_sha != rep.before_sha256:
                raise tx.ExternalChange(f'Resource changed before appearance write: {rpath}')
        # Write mimetype first uncompressed, then preserve every entry order and metadata
        ordered = [zi for zi in infos if zi.filename == 'mimetype'] + [zi for zi in infos if zi.filename != 'mimetype']
        with zipfile.ZipFile(dst_tmp, 'w') as zout:
            for zi in ordered:
                new_zi = zipfile.ZipInfo(zi.filename, date_time=zi.date_time)
                new_zi.external_attr = zi.external_attr
                new_zi.create_system = zi.create_system
                new_zi.comment = zi.comment
                if zi.filename == 'mimetype':
                    new_zi.compress_type = zipfile.ZIP_STORED
                else:
                    new_zi.compress_type = zi.compress_type if zi.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) else zipfile.ZIP_DEFLATED
                if zi.filename in rep_map:
                    zout.writestr(new_zi, rep_map[zi.filename].data)
                else:
                    with zin.open(zi, 'r') as fin, zout.open(new_zi, 'w') as fout:
                        while True:
                            chunk = fin.read(65536)
                            if not chunk:
                                break
                            fout.write(chunk)


_SESSION_JOURNALS_MAX = 128
_SESSION_JOURNALS: OrderedDict[str, ea.Journal] = OrderedDict()


def register_session_journal(post_digest_hex: str, journal: ea.Journal | None) -> None:
    """Store a trusted recovery journal in memory keyed by post-commit SHA-256 hex."""
    if not post_digest_hex or journal is None:
        return
    key = post_digest_hex.lower()
    _SESSION_JOURNALS[key] = journal
    _SESSION_JOURNALS.move_to_end(key)
    while len(_SESSION_JOURNALS) > _SESSION_JOURNALS_MAX:
        _SESSION_JOURNALS.popitem(last=False)


def _lookup_trusted_journal(path: Path, digest_hex: str, journal_dir: Path | None = None) -> ea.Journal | None:
    key = digest_hex.lower()
    jp = _journal_path_for(path, journal_dir)
    if jp is not None and jp.is_file():
        try:
            loaded = _load_journal(jp)
            if loaded is not None and loaded[0].lower() == key:
                return loaded[1]
        except Exception:
            pass
    return _SESSION_JOURNALS.get(key)


def _validation_error_counts(outcome_list) -> Counter[tuple[str, str, str, str]]:
    counts: Counter[tuple[str, str, str, str]] = Counter()
    for o in outcome_list:
        for d in o.diagnostics:
            if d.severity in ('fatal', 'error'):
                counts[(o.engine, d.id, d.resource, d.message)] += 1
    return counts


def _ensure_validation_complete(outcome_list, label: str) -> None:
    for o in outcome_list:
        if o.cancelled:
            raise ea.Cancelled(f'{label} validation cancelled ({o.engine}).')
        if not o.complete or o.status not in ('completed', 'completed_with_findings'):
            raise tx.IntegrityError(f'{label} validation did not complete ({o.engine}: {o.status} - {o.summary}).')


@dataclass(frozen=True)
class AppearancePlanResult:
    path: Path
    source_snapshot: tx.Snapshot
    config: ea.Config
    plan: ea.Plan
    warnings: tuple[str, ...]
    limitations: str = LIMITATIONS_NOTICE


@dataclass(frozen=True)
class AppearanceApplyResult:
    path: Path
    committed: bool
    backup_path: Path | None
    changed_paths: tuple[str, ...]
    post_digest: bytes | None
    warning: str = ''
    journal_saved: bool = False
    journal: ea.Journal | None = None


def analyze_appearance(path: Path | str, *, cancel: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Read-only appearance inspection of an EPUB."""
    p = Path(path).resolve()
    snap = tx.Snapshot.read(p)
    book = ea.read(p, revision=snap.digest.hex(), cancel=cancel)
    rep = ea.analyze(book, cancel=cancel)
    return {
        'path': str(p),
        'revision': snap.digest.hex(),
        'report': json.loads(ea.export(rep)),
        'limitations': LIMITATIONS_NOTICE,
    }


def preview_appearance(
    path: Path | str,
    config: ea.Config,
    *,
    cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Strictly read-only Preview Only simulation returning CSS, swatches, samples, and warnings."""
    p = Path(path).resolve()
    snap = tx.Snapshot.read(p)
    book = ea.read(p, revision=snap.digest.hex(), cancel=cancel)
    prev_cfg = replace(config, mode=ea.Mode.PREVIEW)
    prev = ea.preview(book, prev_cfg, cancel=cancel)
    exported = json.loads(ea.export(prev))
    exported['css'] = prev.css
    exported['simulation'] = prev.simulation
    exported['limitations'] = LIMITATIONS_NOTICE
    return exported


def plan_appearance(
    path: Path | str,
    config: ea.Config,
    *,
    journal_dir: Path | None = None,
    cancel: Callable[[], bool] | None = None,
) -> AppearancePlanResult:
    """Compute a revision-bound appearance change plan without modifying disk."""
    p = Path(path).resolve()
    prot = dp.analyze_protection(p)
    if not prot.editable:
        raise tx.IntegrityError(prot.summary)
    snap = tx.Snapshot.read(p)
    trusted_journal = _lookup_trusted_journal(p, snap.digest.hex(), journal_dir=journal_dir)
    book = ea.read(p, revision=snap.digest.hex(), cancel=cancel)
    review = ea.plan(book, config, journal=trusted_journal, cancel=cancel)
    warnings = list(review.warnings) if hasattr(review, 'warnings') else []
    return AppearancePlanResult(
        path=p,
        source_snapshot=snap,
        config=config,
        plan=review,
        warnings=tuple(warnings),
    )


def compare_appearance(
    planned: AppearancePlanResult,
    chosen_ids: list[str] | tuple[str, ...],
    *,
    cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Compute detached before/after resource comparison for selected proposals."""
    planned.source_snapshot.verify()
    book = ea.read(planned.path, revision=planned.source_snapshot.digest.hex(), cancel=cancel)
    view = ea.comparison(book, planned.plan, tuple(chosen_ids), cancel=cancel)
    return json.loads(ea.export(view))


def _commit_bundle(
    path: Path,
    source_snapshot: tx.Snapshot,
    bundle: ea.Bundle,
    *,
    backup: bool = True,
    validate_native: bool = True,
    epubcheck_jar: str = '',
    journal_dir: Path | None = None,
    save_journal: bool = True,
    clear_journal: bool = False,
    cancel: Callable[[], bool] | None = None,
) -> AppearanceApplyResult:
    _close_open_preview(path)
    changed_paths = tuple(r.path for r in bundle.replacements)
    with tx.directory_lock(path.parent):
        source_snapshot.verify()
        prot = dp.analyze_protection(path)
        if not prot.editable:
            raise tx.IntegrityError(prot.summary)
        if cancel and cancel():
            raise ea.Cancelled('Cancelled before writing candidate.')

        base_errors: Counter[tuple[str, str, str, str]] = Counter()
        if validate_native:
            base_out = native_validation.validate_single_document(
                path, engine=('both' if epubcheck_jar else 'native'), epubcheck_jar=epubcheck_jar,
            )
            _ensure_validation_complete(base_out, 'Baseline')
            base_errors = _validation_error_counts(base_out)

        with tx.sibling(path, 'appearance', '.epub') as tmp:
            _write_candidate_zip(path, tmp, bundle.replacements)
            tx._sync(tmp)
            cand_snap = tx.Snapshot.read(tmp)

            if validate_native:
                cand_out = native_validation.validate_single_document(
                    tmp, engine=('both' if epubcheck_jar else 'native'), epubcheck_jar=epubcheck_jar,
                )
                _ensure_validation_complete(cand_out, 'Candidate')
                cand_errors = _validation_error_counts(cand_out)
                new_errors = cand_errors - base_errors
                if new_errors:
                    sample = sorted(new_errors.keys())[0]
                    raise tx.IntegrityError(
                        f'Appearance change refused: {sum(new_errors.values())} new validation error(s) introduced '
                        f'({sample[1]}: {sample[3]}).'
                    )

            cand_snap.verify()
            source_snapshot.verify()
            if cancel and cancel():
                raise ea.Cancelled('Cancelled before publishing appearance change.')

            saved_backup = tx.publish_backup(source_snapshot, path) if backup else None
            cand_snap.verify()
            source_snapshot.verify()
            if cancel and cancel():
                raise ea.Cancelled('Cancelled before publishing appearance change.')
            os.replace(tmp, path)

        warning = ''
        try:
            tx._sync_dir(path.parent)
        except OSError:
            warning = 'Directory sync failed. Durability is uncertain.'

        j_saved = False
        if save_journal and bundle.journal is not None:
            register_session_journal(cand_snap.digest.hex(), bundle.journal)
        jp = _journal_path_for(path, journal_dir)
        if jp is not None:
            if clear_journal and jp.is_file():
                try:
                    jp.unlink()
                except OSError:
                    pass
            elif save_journal and bundle.journal is not None:
                try:
                    _save_journal(jp, cand_snap.digest.hex(), bundle.journal)
                    j_saved = True
                except Exception:
                    warning = (warning + ' Recovery journal could not be persisted.').strip()

        return AppearanceApplyResult(
            path=path,
            committed=True,
            backup_path=saved_backup,
            changed_paths=changed_paths,
            post_digest=cand_snap.digest,
            warning=warning,
            journal_saved=j_saved,
            journal=bundle.journal if save_journal else None,
        )


def apply_appearance(
    planned: AppearancePlanResult,
    chosen_ids: list[str] | tuple[str, ...],
    *,
    backup: bool = True,
    validate_native: bool = True,
    epubcheck_jar: str = '',
    journal_dir: Path | None = None,
    cancel: Callable[[], bool] | None = None,
) -> AppearanceApplyResult:
    """Approve selected appearance proposals and commit atomically with backup & validation."""
    if planned.config.mode == ea.Mode.PREVIEW:
        raise ea.Refused('Preview Only mode cannot modify files.')
    planned.source_snapshot.verify()
    book = ea.read(planned.path, revision=planned.source_snapshot.digest.hex(), cancel=cancel)
    bundle = ea.approve(book, planned.plan, tuple(chosen_ids), cancel=cancel)
    return _commit_bundle(
        planned.path,
        planned.source_snapshot,
        bundle,
        backup=backup,
        validate_native=validate_native,
        epubcheck_jar=epubcheck_jar,
        journal_dir=journal_dir,
        save_journal=True,
        clear_journal=False,
        cancel=cancel,
    )


def has_recovery_journal(path: Path | str, journal_dir: Path | None) -> bool:
    jp = _journal_path_for(Path(path), journal_dir)
    return bool(jp is not None and jp.is_file())


def restore_appearance(
    path: Path | str,
    journal_dir: Path | None,
    *,
    backup: bool = True,
    validate_native: bool = True,
    epubcheck_jar: str = '',
    cancel: Callable[[], bool] | None = None,
) -> AppearanceApplyResult:
    """Restore exact original member bytes using the persisted host-side recovery journal."""
    p = Path(path).resolve()
    jp = _journal_path_for(p, journal_dir)
    if jp is None or not jp.is_file():
        raise tx.IntegrityError('No appearance recovery journal found for this EPUB.')
    loaded = _load_journal(jp)
    if loaded is None:
        raise tx.IntegrityError('Recovery journal unreadable.')
    _post_hex, journal = loaded
    snap = tx.Snapshot.read(p)
    book = ea.read(p, revision=snap.digest.hex(), cancel=cancel)
    rest_plan = ea.restore(book, journal, cancel=cancel)
    all_ids = tuple(prop.id for prop in rest_plan.proposals)
    bundle = ea.approve(book, rest_plan, all_ids, journal=journal, cancel=cancel)
    return _commit_bundle(
        p,
        snap,
        bundle,
        backup=backup,
        validate_native=validate_native,
        epubcheck_jar=epubcheck_jar,
        journal_dir=journal_dir,
        save_journal=False,
        clear_journal=True,
        cancel=cancel,
    )
