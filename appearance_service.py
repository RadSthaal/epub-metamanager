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


_MAX_JOURNAL_BYTES = 8 << 20
_STREAM_CHUNK = 64 * 1024


def _doc_key(path: Path | str) -> str:
    return os.path.normcase(str(Path(path).resolve(strict=False)))


def _sha256_zip_member(zf: zipfile.ZipFile, name: str) -> str:
    h = hashlib.sha256()
    with zf.open(name, 'r') as fh:
        while True:
            chunk = fh.read(_STREAM_CHUNK)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _zip_members_equal(zf_a: zipfile.ZipFile, name_a: str, zf_b: zipfile.ZipFile, name_b: str) -> bool:
    with zf_a.open(name_a, 'r') as fa, zf_b.open(name_b, 'r') as fb:
        while True:
            ca = fa.read(_STREAM_CHUNK)
            cb = fb.read(_STREAM_CHUNK)
            if ca != cb:
                return False
            if not ca:
                return True


def _save_journal(
    journal_path: Path,
    post_digest_hex: str,
    journal: ea.Journal,
    *,
    document_key: str = '',
    origin_sha256: str = '',
    origin_backup_name: str = '',
) -> None:
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        'version': 2,
        'document_key': document_key,
        'post_commit_sha256': post_digest_hex,
        'origin_sha256': origin_sha256,
        'origin_backup_name': origin_backup_name,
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


def _load_journal_record(journal_path: Path) -> tuple[str, str, str, str, ea.Journal] | None:
    """Bounded single-pass parse returning (post_sha256, origin_sha256, backup_name, doc_key, journal)."""
    if not journal_path.is_file():
        return None
    if journal_path.stat().st_size > _MAX_JOURNAL_BYTES:
        raise tx.IntegrityError('Recovery journal exceeds maximum supported size.')
    raw_bytes = journal_path.read_bytes()
    if len(raw_bytes) > _MAX_JOURNAL_BYTES:
        raise tx.IntegrityError('Recovery journal exceeds maximum supported size.')
    raw = json.loads(raw_bytes.decode('utf-8'))
    if not isinstance(raw, dict):
        return None
    originals = tuple((p, base64.b64decode(b64.encode('ascii'))) for p, b64 in raw['originals'])
    cfg = _deserialize_config(raw['config'])
    steps = tuple((str(rev), tuple(str(i) for i in ids)) for rev, ids in raw['steps'])
    j = ea.Journal(
        expected=raw['expected'],
        originals=originals,
        steps=steps,
        config=cfg,
    )
    return (
        str(raw.get('post_commit_sha256') or ''),
        str(raw.get('origin_sha256') or ''),
        str(raw.get('origin_backup_name') or ''),
        str(raw.get('document_key') or ''),
        j,
    )


def _load_journal(journal_path: Path) -> tuple[str, ea.Journal] | None:
    rec = _load_journal_record(journal_path)
    if rec is None:
        return None
    return rec[0], rec[4]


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
class AppearanceEligibility:
    status: str  # 'compatible' | 'partially_compatible' | 'noop' | 'unsupported' | 'refused'
    epub_version: str
    total_chapters: int
    eligible_chapters: int
    ineligible_chapters: int
    eligible_paths: tuple[str, ...]
    ineligible_reasons: dict[str, str]
    document_reasons: tuple[str, ...]
    summary: str

    def to_dict(self) -> dict[str, Any]:
        return {
            'status': self.status,
            'epub_version': self.epub_version,
            'total_chapters': self.total_chapters,
            'eligible_chapters': self.eligible_chapters,
            'ineligible_chapters': self.ineligible_chapters,
            'eligible_paths': list(self.eligible_paths),
            'ineligible_reasons': dict(self.ineligible_reasons),
            'document_reasons': list(self.document_reasons),
            'summary': self.summary,
        }


@dataclass(frozen=True)
class AppearancePlanResult:
    path: Path
    source_snapshot: tx.Snapshot
    config: ea.Config
    plan: ea.Plan
    warnings: tuple[str, ...]
    limitations: str = LIMITATIONS_NOTICE
    eligibility: AppearanceEligibility | None = None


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


def _build_eligibility(
    rep: Any,
    plan_obj: Any | None,
    config: ea.Config,
    warnings: list[str],
) -> AppearanceEligibility:
    ver = str(getattr(rep, 'version', '') or '')
    content_pages = {
        path: pg
        for path, pg in rep.pages.items()
        if 'navigation document' not in (getattr(pg, 'protect_reasons', None) or ())
    }
    total = len(content_pages)
    doc_reasons: list[str] = []
    seen_doc: set[str] = set()

    def _add_doc(msg: str) -> None:
        m = str(msg or '').strip()
        if m and m not in seen_doc:
            seen_doc.add(m)
            doc_reasons.append(m)

    if config.mode == ea.Mode.ADAPTIVE and ver and ver != '3.0':
        _add_doc(
            f'Adaptive Theme requires EPUB 3 (this file is EPUB {ver}). '
            'Use Forced Theme or modernize to EPUB 3.'
        )
    if config.profile.name == 'kindle' and config.mode != ea.Mode.READER:
        _add_doc('Kindle conversion profile allows Reader Controlled mode only.')

    for f in getattr(rep, 'findings', ()):
        if f.code == 'layout.fixed':
            _add_doc('Fixed-layout EPUB or vendor display options are not eligible for appearance rewriting.')
        elif f.code == 'package.protected':
            _add_doc(f.detail or 'Protected, encrypted, or signed package.')
        elif f.code == 'content.active':
            _add_doc(f'Active content detected ({f.detail}) in {f.path}.')
        elif f.code == 'css.unlisted':
            _add_doc(f'Missing or unlisted stylesheet referenced by {f.path}.')
        elif f.code in ('css.syntax', 'css.import', 'css.direction', 'css.unknown'):
            _add_doc(f'Unsupported or unsafe CSS ({f.code}: {f.detail}) in {f.path}.')
        elif f.code in ('ref.missing', 'ref.invalid', 'ref.external'):
            _add_doc(f'Invalid or external resource reference ({f.code}: {f.detail}) in {f.path}.')
        elif f.code == 'package.base':
            _add_doc('Ambiguous xml:base in package document.')
        elif f.code == 'package.no-pages':
            _add_doc('No XHTML content documents found.')

    for w in warnings:
        if any(
            k in w
            for k in (
                'Theme blocked',
                'EPUB 2 typography subset exceeded',
                'Adaptive CSS restricted',
                'Conversion profile allows',
                'External edits withheld',
            )
        ):
            _add_doc(w)

    ineligible_reasons: dict[str, str] = {}
    for path, pg in sorted(content_pages.items()):
        if pg.protected:
            reasons = list(getattr(pg, 'protect_reasons', None) or ())
            ineligible_reasons[path] = '; '.join(reasons) if reasons else 'Protected chapter markup or structure.'

    if plan_obj is not None:
        prop_paths = {p.path for p in plan_obj.proposals}
        # In Reader mode proposals may target external CSS linked by pages.
        linked_eligible: set[str] = set()
        if config.mode == ea.Mode.READER:
            for path, pg in content_pages.items():
                if not pg.protected and (path in prop_paths or (getattr(pg, 'links', set()) & prop_paths)):
                    linked_eligible.add(path)
        else:
            linked_eligible = {p for p in prop_paths if p in content_pages}

        for w in warnings:
            if ' in ' in w and w.startswith(('Preserved ',)):
                prefix, target = w.rsplit(' in ', 1)
                t = target.strip()
                if t in content_pages and t not in linked_eligible:
                    ineligible_reasons[t] = prefix.strip()

        if config.mode in (ea.Mode.ADAPTIVE, ea.Mode.FORCED) and not getattr(rep, 'blocked', False) and not (
            config.mode == ea.Mode.ADAPTIVE and ver != '3.0'
        ):
            for path in sorted(content_pages):
                if path not in linked_eligible and path not in ineligible_reasons:
                    ineligible_reasons[path] = 'No eligible changes for this chapter under the selected mode.'

        if config.mode == ea.Mode.ADAPTIVE and ver and ver != '3.0':
            status = 'unsupported'
            eligible_paths: tuple[str, ...] = ()
            summary = f'Unsupported: Adaptive Theme requires EPUB 3 (this file is EPUB {ver}).'
        elif config.profile.name == 'kindle' and config.mode != ea.Mode.READER:
            status = 'unsupported'
            eligible_paths = ()
            summary = 'Unsupported: Kindle profile allows Reader Controlled mode only.'
        elif getattr(rep, 'blocked', False) or any(
            f.code in ('layout.fixed', 'package.protected', 'content.active', 'css.unlisted', 'css.syntax', 'css.import', 'css.direction', 'css.unknown', 'ref.missing', 'ref.invalid', 'ref.external', 'package.base', 'package.no-pages')
            for f in getattr(rep, 'findings', ())
        ):
            status = 'refused'
            eligible_paths = ()
            primary = doc_reasons[0] if doc_reasons else 'Blocked by safety or compatibility checks.'
            summary = f'Refused: {primary}'
        elif linked_eligible:
            eligible_paths = tuple(sorted(linked_eligible))
            if len(eligible_paths) >= total:
                status = 'compatible'
                summary = f'Compatible: {len(eligible_paths)} of {total} content chapter(s) eligible.'
            else:
                status = 'partially_compatible'
                summary = (
                    f'Partially compatible: {len(eligible_paths)} of {total} content chapter(s) eligible '
                    f'({total - len(eligible_paths)} protected or skipped).'
                )
        else:
            eligible_paths = ()
            if doc_reasons and any(
                'blocked' in r.lower() or 'unsupported' in r.lower() or 'protected' in r.lower()
                for r in doc_reasons
            ):
                status = 'refused'
                summary = f'Refused: {doc_reasons[0]}'
            elif config.mode == ea.Mode.READER and total > len(ineligible_reasons):
                status = 'noop'
                summary = 'No changes needed: no removable publisher overrides found for the selected controls.'
            elif total > 0 and len(ineligible_reasons) >= total:
                status = 'refused'
                first_reason = next(iter(ineligible_reasons.values()), 'All chapters are protected or skipped.')
                summary = f'Refused: 0 of {total} content chapter(s) eligible ({first_reason}).'
            else:
                status = 'noop'
                summary = 'No changes needed for this EPUB and selected mode.'
        elig_count = len(eligible_paths)
        inelig_count = max(0, total - elig_count)
        return AppearanceEligibility(
            status=status,
            epub_version=ver,
            total_chapters=total,
            eligible_chapters=elig_count,
            ineligible_chapters=inelig_count,
            eligible_paths=eligible_paths,
            ineligible_reasons=ineligible_reasons,
            document_reasons=tuple(doc_reasons),
            summary=summary,
        )

    # Preview-only / analysis-only fallback
    if doc_reasons:
        status = 'unsupported' if (config.mode == ea.Mode.ADAPTIVE and ver and ver != '3.0') else 'refused'
        eligible_paths = ()
        summary = f'{"Unsupported" if status == "unsupported" else "Refused"}: {doc_reasons[0]}'
    else:
        eligible_paths = tuple(sorted(p for p, pg in content_pages.items() if not pg.protected))
        if not eligible_paths:
            status = 'refused'
            summary = f'Refused: 0 of {total} content chapter(s) eligible.'
        elif len(eligible_paths) < total:
            status = 'partially_compatible'
            summary = (
                f'Partially compatible: {len(eligible_paths)} of {total} content chapter(s) eligible '
                f'({total - len(eligible_paths)} protected).'
            )
        else:
            status = 'compatible'
            summary = f'Compatible: {len(eligible_paths)} of {total} content chapter(s) eligible.'
    return AppearanceEligibility(
        status=status,
        epub_version=ver,
        total_chapters=total,
        eligible_chapters=len(eligible_paths),
        ineligible_chapters=max(0, total - len(eligible_paths)),
        eligible_paths=eligible_paths,
        ineligible_reasons=ineligible_reasons,
        document_reasons=tuple(doc_reasons),
        summary=summary,
    )


def assess_appearance_eligibility(
    path: Path | str,
    config: ea.Config,
    *,
    journal_dir: Path | None = None,
    cancel: Callable[[], bool] | None = None,
) -> AppearanceEligibility:
    """Read-only compatibility assessment for an EPUB under the selected appearance config."""
    p = Path(path).resolve()
    try:
        prot = dp.analyze_protection(p)
        if not prot.editable:
            return AppearanceEligibility(
                status='refused',
                epub_version='',
                total_chapters=0,
                eligible_chapters=0,
                ineligible_chapters=0,
                eligible_paths=(),
                ineligible_reasons={},
                document_reasons=(prot.summary,),
                summary=f'Refused: {prot.summary}',
            )
        snap = tx.Snapshot.read(p)
        trusted_journal = _lookup_trusted_journal(p, snap.digest.hex(), journal_dir=journal_dir)
        book = ea.read(p, revision=snap.digest.hex(), cancel=cancel)
        rep = ea.analyze(book, cancel=cancel)
        if config.mode == ea.Mode.PREVIEW:
            return _build_eligibility(rep, None, config, [])
        review = ea.plan(book, config, journal=trusted_journal, cancel=cancel)
        warnings = list(review.warnings) if hasattr(review, 'warnings') else []
        return _build_eligibility(rep, review, config, warnings)
    except ea.Conflict as exc:
        msg = str(exc) or 'Existing appearance edits must be restored before re-planning.'
        return AppearanceEligibility(
            status='refused',
            epub_version='',
            total_chapters=0,
            eligible_chapters=0,
            ineligible_chapters=0,
            eligible_paths=(),
            ineligible_reasons={},
            document_reasons=(msg,),
            summary=f'Refused: {msg}',
        )
    except (ea.Refused, tx.IntegrityError, ValueError) as exc:
        msg = str(exc) or 'Refused by safety or compatibility checks.'
        return AppearanceEligibility(
            status='refused',
            epub_version='',
            total_chapters=0,
            eligible_chapters=0,
            ineligible_chapters=0,
            eligible_paths=(),
            ineligible_reasons={},
            document_reasons=(msg,),
            summary=f'Refused: {msg}',
        )


def preview_appearance(
    path: Path | str,
    config: ea.Config,
    *,
    journal_dir: Path | None = None,
    cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Strictly read-only simulation returning CSS, swatches, samples, eligibility, and warnings."""
    p = Path(path).resolve()
    snap = tx.Snapshot.read(p)
    book = ea.read(p, revision=snap.digest.hex(), cancel=cancel)
    prev_cfg = replace(config, mode=ea.Mode.PREVIEW)
    prev = ea.preview(book, prev_cfg, cancel=cancel)
    exported = json.loads(ea.export(prev))
    from epub_appearance.config import stylesheet as _ea_stylesheet
    mode_css = (
        _ea_stylesheet(config)
        if config.mode in (ea.Mode.ADAPTIVE, ea.Mode.FORCED)
        else prev.css
    )
    exported['css'] = prev.css
    exported['mode_css'] = mode_css
    exported['simulation'] = prev.simulation
    exported['limitations'] = LIMITATIONS_NOTICE
    exported['eligibility'] = assess_appearance_eligibility(
        p, config, journal_dir=journal_dir, cancel=cancel
    ).to_dict()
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
    rep = ea.analyze(book, cancel=cancel)
    review = ea.plan(book, config, journal=trusted_journal, cancel=cancel)
    warnings = list(review.warnings) if hasattr(review, 'warnings') else []
    elig = _build_eligibility(rep, review, config, warnings)
    return AppearancePlanResult(
        path=p,
        source_snapshot=snap,
        config=config,
        plan=review,
        warnings=tuple(warnings),
        eligibility=elig,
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
    java_path: str = 'java',
    require_epubcheck: bool = False,
    journal_dir: Path | None = None,
    save_journal: bool = True,
    clear_journal: bool = False,
    exact_source: tx.Snapshot | None = None,
    origin_digest: str = '',
    journal_snapshot: tx.Snapshot | None = None,
    cancel: Callable[[], bool] | None = None,
) -> AppearanceApplyResult:
    _close_open_preview(path)
    changed_paths = tuple(r.path for r in bundle.replacements)
    policy = native_validation.resolve_validation_policy(
        validate_native=validate_native,
        require_epubcheck=require_epubcheck,
        epubcheck_jar=epubcheck_jar,
        java_path=java_path,
        explicit_jar_key=True,
    )
    if policy.require_epubcheck and not policy.epubcheck_jar:
        raise tx.IntegrityError(
            'Baseline validation failed (epubcheck: unavailable - Official EPUBCheck JAR is not configured or not found.).'
        )
    with tx.directory_lock(path.parent):
        source_snapshot.verify()
        prot = dp.analyze_protection(path)
        if not prot.editable:
            raise tx.IntegrityError(prot.summary)
        if cancel and cancel():
            raise ea.Cancelled('Cancelled before writing candidate.')

        base_errors: Counter[tuple[str, str, str, str]] = Counter()
        import document_audit as _da
        # Appearance overlays emit per-rule `info` advisories (`native.appearance.colors`).
        # Scale only the diagnostic cap symmetrically for baseline/candidate comparison
        # (all archive/XML/CSS/depth/ratio resource limits remain strictly at defaults).
        val_diag_cap = min(10000, 300 + max(0, len(bundle.replacements)) * 32)
        val_limits = _da.Limits(diagnostics=val_diag_cap)
        if policy.enabled:
            base_errors = native_validation.run_required_validation_gate(
                path, policy, stage='Baseline', limits=val_limits, cancel_exc_factory=ea.Cancelled,
            )

        with tx.sibling(path, 'appearance', '.epub') as tmp:
            if clear_journal:
                if journal_snapshot is None or not origin_digest:
                    raise tx.IntegrityError('No verified original archive identity.')
                journal_snapshot.verify()
            if exact_source is not None:
                import shutil
                exact_source.verify()
                shutil.copyfile(exact_source.path, tmp)
                exact_source.verify()
            else:
                _write_candidate_zip(path, tmp, bundle.replacements)
            tx._sync(tmp)
            cand_snap = tx.Snapshot.read(tmp)
            if clear_journal:
                if cand_snap.digest.hex() != origin_digest:
                    raise tx.IntegrityError('Recovery could not reproduce original bytes.')
                changes = {r.path: r for r in bundle.replacements}
                with zipfile.ZipFile(path, 'r') as old_zf, zipfile.ZipFile(tmp, 'r') as new_zf:
                    names = old_zf.namelist()
                    new_names = new_zf.namelist()
                    if (
                        len(set(names)) != len(names)
                        or len(set(new_names)) != len(new_names)
                        or sorted(new_names) != sorted(names)
                        or not set(changes).issubset(names)
                    ):
                        raise tx.IntegrityError('Unexpected recovery members.')
                    for name in names:
                        if name in changes:
                            if _sha256_zip_member(old_zf, name) != changes[name].before_sha256:
                                raise tx.IntegrityError('Stale recovery member.')
                            want_hex = hashlib.sha256(changes[name].data).hexdigest()
                            if _sha256_zip_member(new_zf, name) != want_hex:
                                raise tx.IntegrityError('Unexpected recovery change.')
                        else:
                            if not _zip_members_equal(old_zf, name, new_zf, name):
                                raise tx.IntegrityError('Unexpected recovery change.')

            if policy.enabled:
                cand_errors = native_validation.run_required_validation_gate(
                    tmp, policy, stage='Candidate', limits=val_limits, cancel_exc_factory=ea.Cancelled,
                )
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

            if journal_snapshot is not None:
                journal_snapshot.verify()
            saved_backup = tx.publish_backup(source_snapshot, path) if backup else None
            if journal_snapshot is not None:
                journal_snapshot.verify()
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
                    if journal_snapshot is not None:
                        journal_snapshot.verify()
                    jp.unlink()
                except Exception:
                    warning = (warning + ' Recovery journal could not be cleared.').strip()
            elif save_journal and bundle.journal is not None:
                try:
                    cur_key = _doc_key(path)
                    orig_hex = source_snapshot.digest.hex()
                    bak_name = saved_backup.name if saved_backup else ''
                    # Preserve verified root provenance across contiguous Appearance-only chains.
                    if jp.is_file():
                        try:
                            prev = _load_journal_record(jp)
                        except Exception:
                            prev = None
                        if prev is not None:
                            p_post, p_orig, p_bak, p_key, _p_j = prev
                            if (
                                p_post == source_snapshot.digest.hex()
                                and p_orig
                                and (not p_key or p_key == cur_key)
                            ):
                                chain_ok = True
                                if p_bak:
                                    import re as _re
                                    if not _re.fullmatch(_re.escape(path.name) + r'\.bak(?:[1-9][0-9]{0,4})?', p_bak):
                                        chain_ok = False
                                    else:
                                        pb = path.with_name(p_bak)
                                        try:
                                            if pb.is_symlink() or not pb.is_file() or tx.Snapshot.read(pb).digest.hex() != p_orig:
                                                chain_ok = False
                                        except Exception:
                                            chain_ok = False
                                if chain_ok:
                                    orig_hex = p_orig
                                    bak_name = p_bak
                    _save_journal(
                        jp, cand_snap.digest.hex(), bundle.journal,
                        document_key=cur_key,
                        origin_sha256=orig_hex,
                        origin_backup_name=bak_name,
                    )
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
    java_path: str = 'java',
    require_epubcheck: bool = False,
    expected_config: ea.Config | None = None,
    journal_dir: Path | None = None,
    cancel: Callable[[], bool] | None = None,
) -> AppearanceApplyResult:
    """Approve selected appearance proposals and commit atomically with backup & validation."""
    if planned.config.mode == ea.Mode.PREVIEW or (
        expected_config is not None and expected_config.mode == ea.Mode.PREVIEW
    ):
        raise ea.Refused('Preview Only mode cannot modify files.')
    if expected_config is not None and expected_config != planned.config:
        raise ea.Conflict('Appearance settings changed since planning. Re-plan before applying.')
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
        java_path=java_path,
        require_epubcheck=require_epubcheck,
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
    java_path: str = 'java',
    require_epubcheck: bool = False,
    cancel: Callable[[], bool] | None = None,
) -> AppearanceApplyResult:
    """Restore exact original archive bytes using verified host-side recovery provenance."""
    import re
    p = Path(path).resolve()
    jp = _journal_path_for(p, journal_dir)
    if jp is None or not jp.is_file():
        raise tx.IntegrityError('No appearance recovery journal found for this EPUB.')
    journal_snapshot = tx.Snapshot.read(jp)
    try:
        rec = _load_journal_record(jp)
    except tx.IntegrityError:
        raise
    except Exception as exc:
        raise tx.IntegrityError(f'Recovery journal unreadable: {exc}') from exc
    journal_snapshot.verify()
    if rec is None:
        raise tx.IntegrityError('Recovery journal unreadable.')
    post_hex, origin_digest, backup_name, doc_key, journal = rec
    if doc_key and doc_key != _doc_key(p):
        raise tx.IntegrityError('Recovery journal does not belong to this document.')
    snap = tx.Snapshot.read(p)
    if snap.digest.hex() != post_hex:
        raise tx.IntegrityError('Document changed since appearance application.')
    if not origin_digest:
        raise tx.IntegrityError('No verified original archive identity. Use explicit Restore Backup if desired.')
    exact = None
    if backup_name:
        if not re.fullmatch(re.escape(p.name) + r'\.bak(?:[1-9][0-9]{0,4})?', backup_name):
            raise tx.IntegrityError('Invalid recovery backup name.')
        bak_path = p.with_name(backup_name)
        if bak_path.is_symlink():
            raise tx.IntegrityError('Recovery backup cannot be a symbolic link.')
        try:
            exact = tx.Snapshot.read(bak_path)
        except OSError as exc:
            raise tx.IntegrityError(f'Recovery backup file is missing or unreadable: {backup_name}') from exc
        if exact.digest.hex() != origin_digest:
            raise tx.IntegrityError('Recovery backup changed.')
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
        java_path=java_path,
        require_epubcheck=require_epubcheck,
        journal_dir=journal_dir,
        save_journal=False,
        clear_journal=True,
        exact_source=exact,
        origin_digest=origin_digest,
        journal_snapshot=journal_snapshot,
        cancel=cancel,
    )
