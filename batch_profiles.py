"""GUI-independent Batch Processing Profiles engine with combined single-candidate transactions.

Key guarantees:
- Strictly declarative JSON profiles (validated against DEFAULT_OPERATION_REGISTRY;
  zero eval/exec, zero arbitrary command/code execution, strict allowlisted schema).
- Preflights ALL selected documents BEFORE any output write: format capabilities,
  read-only Document Protection Analysis, unrelated dirty/staged-edit detection,
  destination filename collision detection across the batch, and source/dest overlap.
- Executes compatible mutating steps for each document sequentially on ONE private
  candidate copy in a temporary workspace, runs validation (Native Document Audit +
  optional EPUBCheck) on that candidate, rejects newly introduced validation errors
  when policy.reject_new_errors=True, publishes ONE verified backup via
  persistence.publish_backup, and atomically replaces the target once (followed by
  atomic no-replace rename if a file.rename step is enabled).
- Clearly distinguishes per-document atomicity from whole-batch atomicity.
- Supports dry_run, selective approval, cooperative cancellation, progress callbacks,
  and structured JSON / text reporting.
"""

from __future__ import annotations

from collections import Counter
import copy
import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

import document_protection as dp
import documents
import native_validation
import operations as ops
import persistence as tx
import renamer

PROFILE_SCHEMA_VERSION = 1
_ALLOWED_POLICY_KEYS = frozenset({
    'unsupported_action', 'reject_new_errors', 'allow_signed_pdf',
    'backup', 'epubcheck_jar', 'java_path',
})
_ALLOWED_PROFILE_KEYS = frozenset({
    'schema_version', 'profile_id', 'name', 'description', 'steps', 'policy',
})
_ALLOWED_STEP_KEYS = frozenset({
    'step_id', 'operation_id', 'label', 'enabled', 'params',
})
_FORBIDDEN_PARAM_KEYS = frozenset({'cmd', 'command', 'shell', 'exec', 'eval', 'code', 'script', 'subprocess'})
_BOOL_PARAM_KEYS = frozenset({
    'approve_lossy', 'allow_webp', 'override_editorial', 'validate_native', 'reject_new_errors', 'require_epubcheck',
    'commit', 'case_sensitive', 'whole_word', 'regex',
    'protect_copyright', 'protect_attribution', 'protect_publisher', 'protect_legal',
    'keep_link_text', 'remove_hyperlinks', 'remove_standalone_urls',
    'remove_promo_phrases', 'remove_email_addresses', 'remove_empty_blocks',
    'strip_utm', 'strip_tracking_params',
})


def _require_bool(val: Any, field_name: str) -> bool:
    if not isinstance(val, bool):
        raise ValueError(f'{field_name}: expected JSON boolean, got {type(val).__name__} ({val!r}).')
    return val


@dataclass(frozen=True)
class ProfilePolicy:
    unsupported_action: str = 'skip'  # 'skip' | 'refuse'
    reject_new_errors: bool = True
    allow_signed_pdf: bool = False
    backup: bool = True
    epubcheck_jar: str = ''
    java_path: str = 'java'


@dataclass(frozen=True)
class ProfileStep:
    step_id: str
    operation_id: str
    label: str
    enabled: bool = True
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class BatchProfile:
    profile_id: str
    name: str
    description: str
    steps: tuple[ProfileStep, ...]
    policy: ProfilePolicy = field(default_factory=ProfilePolicy)

    def to_dict(self) -> dict[str, Any]:
        return {
            'schema_version': PROFILE_SCHEMA_VERSION,
            'profile_id': self.profile_id,
            'name': self.name,
            'description': self.description,
            'steps': [asdict(s) for s in self.steps],
            'policy': asdict(self.policy),
        }


def _validate_params(params: Any, path_desc: str) -> dict[str, Any]:
    if not isinstance(params, dict):
        raise ValueError(f'{path_desc}: params must be a JSON object.')
    out: dict[str, Any] = {}
    for k, v in params.items():
        if not isinstance(k, str):
            raise ValueError(f'{path_desc}: param key must be string.')
        if k.lower() in _FORBIDDEN_PARAM_KEYS:
            raise ValueError(f'{path_desc}: forbidden parameter key {k!r}.')
        if k in _BOOL_PARAM_KEYS:
            _require_bool(v, f'{path_desc}.params.{k}')
        elif k == 'options' and isinstance(v, dict):
            for ok, ov in v.items():
                if not isinstance(ok, str):
                    raise ValueError(f'{path_desc}.params.options: key must be string.')
                if ok in _BOOL_PARAM_KEYS:
                    _require_bool(ov, f'{path_desc}.params.options.{ok}')
        # Ensure JSON-safe scalar/list/dict values only (never callables/objects)
        json.dumps(v)
        out[k] = v
    return out


def validate_profile_dict(raw: dict[str, Any], registry: ops.OperationRegistry | None = None) -> BatchProfile:
    """Validate and construct a BatchProfile from a strictly allowlisted JSON dict."""
    reg = registry or ops.DEFAULT_OPERATION_REGISTRY
    if not isinstance(raw, dict):
        raise ValueError('Profile must be a JSON object.')
    extra_keys = set(raw.keys()) - _ALLOWED_PROFILE_KEYS
    if extra_keys:
        raise ValueError(f'Unknown profile field(s): {sorted(extra_keys)}')
    if 'schema_version' in raw:
        sv = raw['schema_version']
        if not isinstance(sv, int) or isinstance(sv, bool) or sv != PROFILE_SCHEMA_VERSION:
            raise ValueError(f'Unsupported profile schema_version: {sv!r} (expected {PROFILE_SCHEMA_VERSION}).')
    pid = str(raw.get('profile_id') or uuid.uuid4().hex[:12]).strip()
    name = str(raw.get('name') or '').strip()
    if not name:
        raise ValueError('Profile name is required.')
    desc = str(raw.get('description') or '').strip()

    raw_pol = raw.get('policy')
    if raw_pol is None:
        raw_pol = {}
    if not isinstance(raw_pol, dict):
        raise ValueError('Profile policy must be a JSON object.')
    extra_pol = set(raw_pol.keys()) - _ALLOWED_POLICY_KEYS
    if extra_pol:
        raise ValueError(f'Unknown policy field(s): {sorted(extra_pol)}')
    ua = str(raw_pol.get('unsupported_action') or 'skip').lower()
    if ua not in ('skip', 'refuse'):
        raise ValueError(f'Invalid unsupported_action: {ua!r}')
    pol = ProfilePolicy(
        unsupported_action=ua,
        reject_new_errors=_require_bool(raw_pol['reject_new_errors'], 'policy.reject_new_errors') if 'reject_new_errors' in raw_pol else True,
        allow_signed_pdf=_require_bool(raw_pol['allow_signed_pdf'], 'policy.allow_signed_pdf') if 'allow_signed_pdf' in raw_pol else False,
        backup=_require_bool(raw_pol['backup'], 'policy.backup') if 'backup' in raw_pol else True,
        epubcheck_jar=str(raw_pol.get('epubcheck_jar') or ''),
        java_path=str(raw_pol.get('java_path') or 'java'),
    )

    raw_steps = raw.get('steps')
    if not isinstance(raw_steps, list):
        raise ValueError('Profile steps must be a list.')
    steps: list[ProfileStep] = []
    seen_step_ids: set[str] = set()
    known_ops = set(reg.ids())
    for i, rs in enumerate(raw_steps):
        if not isinstance(rs, dict):
            raise ValueError(f'Step {i}: must be a JSON object.')
        extra_s = set(rs.keys()) - _ALLOWED_STEP_KEYS
        if extra_s:
            raise ValueError(f'Step {i}: unknown field(s) {sorted(extra_s)}')
        op_id = str(rs.get('operation_id') or '').strip()
        if op_id not in known_ops:
            raise ValueError(f'Step {i}: unknown or disallowed operation_id {op_id!r}.')
        if 'step_id' in rs:
            if not isinstance(rs['step_id'], str) or not rs['step_id'].strip():
                raise ValueError(f'Step {i}: step_id must be a non-empty string.')
            sid = rs['step_id'].strip()
        else:
            sid = f'step-{i + 1}'
        if sid in seen_step_ids:
            raise ValueError(f'Step {i}: duplicate step_id {sid!r}.')
        seen_step_ids.add(sid)
        lbl = str(rs.get('label') or reg.get(op_id).capability.label).strip()
        enabled = _require_bool(rs['enabled'], f'Step {i}.enabled') if 'enabled' in rs else True
        raw_params = rs.get('params')
        prm = _validate_params({} if raw_params is None else raw_params, f'Step {i}')
        steps.append(ProfileStep(sid, op_id, lbl, enabled, prm))

    enabled_rename_count = sum(1 for s in steps if s.enabled and s.operation_id == 'file.rename')
    if enabled_rename_count > 1:
        raise ValueError('Batch profile cannot contain more than one enabled file.rename step.')

    return BatchProfile(pid, name, desc, tuple(steps), pol)


class ProfileStore:
    """Atomic JSON persistence for Batch Processing Profiles with strict import/export."""

    def __init__(self, path: Path | str, registry: ops.OperationRegistry | None = None):
        self.path = Path(path)
        self.registry = registry or ops.DEFAULT_OPERATION_REGISTRY
        self._profiles: dict[str, BatchProfile] = {}
        self.load()

    def load(self) -> list[BatchProfile]:
        self._profiles.clear()
        if not self.path.is_file():
            return []
        data = json.loads(self.path.read_text(encoding='utf-8'))
        items = data.get('profiles', []) if isinstance(data, dict) else []
        for raw in items:
            prof = validate_profile_dict(raw, self.registry)
            self._profiles[prof.profile_id] = prof
        return self.list_profiles()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            'schema_version': PROFILE_SCHEMA_VERSION,
            'profiles': [p.to_dict() for p in self._profiles.values()],
        }
        tmp = self.path.with_suffix('.tmp')
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding='utf-8')
        os.replace(tmp, self.path)

    def list_profiles(self) -> list[BatchProfile]:
        return list(self._profiles.values())

    def get(self, profile_id: str) -> BatchProfile:
        return self._profiles[profile_id]

    def put(self, profile: BatchProfile) -> BatchProfile:
        validated = validate_profile_dict(profile.to_dict(), self.registry)
        self._profiles[validated.profile_id] = validated
        self.save()
        return validated

    def duplicate(self, profile_id: str, new_name: str | None = None) -> BatchProfile:
        src = self._profiles[profile_id]
        dup = BatchProfile(
            profile_id=uuid.uuid4().hex[:12],
            name=new_name or f'{src.name} (Copy)',
            description=src.description,
            steps=tuple(copy.deepcopy(list(src.steps))),
            policy=src.policy,
        )
        return self.put(dup)

    def delete(self, profile_id: str) -> None:
        self._profiles.pop(profile_id, None)
        self.save()

    def export_profile(self, profile_id: str, out_path: Path | str) -> Path:
        prof = self._profiles[profile_id]
        dest = Path(out_path)
        dest.write_text(json.dumps(prof.to_dict(), indent=2, ensure_ascii=False), encoding='utf-8')
        return dest

    def import_profile(self, src_path: Path | str) -> BatchProfile:
        raw = json.loads(Path(src_path).read_text(encoding='utf-8'))
        prof = validate_profile_dict(raw, self.registry)
        if prof.profile_id in self._profiles:
            prof = BatchProfile(uuid.uuid4().hex[:12], prof.name, prof.description, prof.steps, prof.policy)
        return self.put(prof)


def make_default_cleanup_and_style_profile() -> BatchProfile:
    """Example declarative profile matching the programme specification."""
    return BatchProfile(
        profile_id='example-normalize-style-rename',
        name='Normalize, Style & Rename (Example)',
        description='Normalize metadata, generate Author Sort, apply dark forced appearance, rename, and validate.',
        steps=(
            ProfileStep('s1', 'metadata.normalize', 'Normalize metadata', True, {'profile': 'standard'}),
            ProfileStep('s2', 'metadata.author_sort', 'Generate Author Sort', True, {'format': 'Firstname Lastname'}),
            ProfileStep('s3', 'epub.appearance', 'Forced dark appearance', True, {'mode': 'forced', 'theme': 'dark'}),
            ProfileStep('s4', 'file.rename', 'Rename Author - Title (Year)', True, {'template': '{author} - {title} ({year})'}),
            ProfileStep('s5', 'validation.native', 'Native Document Audit', True, {'engine': 'native'}),
        ),
    )


def _close_open_preview(path: Path) -> None:
    dprev = sys.modules.get('document_preview')
    if dprev is not None and hasattr(dprev, 'DEFAULT_PREVIEW_MANAGER'):
        dprev.DEFAULT_PREVIEW_MANAGER.close_for_path(path)


@dataclass(frozen=True)
class StepOutcome:
    step_id: str
    operation_id: str
    status: str  # 'applied' | 'dry_run' | 'noop' | 'skipped' | 'refused' | 'cancelled' | 'error'
    summary: str
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class DocumentPreflight:
    path: Path
    format_label: str
    protection_status: str
    allowed: bool
    reason: str
    step_checks: tuple[tuple[str, str, bool, str], ...]  # (step_id, op_id, allowed, reason)
    planned_dest: Path | None = None


@dataclass(frozen=True)
class DocumentOutcome:
    source_path: Path
    final_path: Path
    status: str  # 'committed' | 'dry_run' | 'noop' | 'skipped' | 'refused' | 'cancelled' | 'error'
    committed: bool
    backup_path: Path | None
    steps: tuple[StepOutcome, ...]
    summary: str
    validation_errors_before: int = 0
    validation_errors_after: int = 0


@dataclass(frozen=True)
class BatchProfileReport:
    profile_name: str
    dry_run: bool
    cancelled: bool
    elapsed_ms: float
    documents: tuple[DocumentOutcome, ...]
    atomicity_note: str = (
        'Per-document atomicity: each document commits via one verified candidate and backup. '
        'A failure on one document does not roll back previously committed documents.'
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            'profile_name': self.profile_name,
            'dry_run': self.dry_run,
            'cancelled': self.cancelled,
            'elapsed_ms': self.elapsed_ms,
            'atomicity_note': self.atomicity_note,
            'documents': [
                {
                    'source_path': str(d.source_path),
                    'final_path': str(d.final_path),
                    'status': d.status,
                    'committed': d.committed,
                    'backup_path': (str(d.backup_path) if d.backup_path else None),
                    'summary': d.summary,
                    'validation_errors_before': d.validation_errors_before,
                    'validation_errors_after': d.validation_errors_after,
                    'steps': [asdict(s) for s in d.steps],
                }
                for d in self.documents
            ],
        }

    def to_text(self) -> str:
        lines = [
            f'Batch Processing Profile Report: {self.profile_name} '
            f'(dry_run={self.dry_run}, cancelled={self.cancelled}, elapsed={self.elapsed_ms:.1f} ms)',
            self.atomicity_note,
            '',
        ]
        for d in self.documents:
            lines.append(f'[{d.status.upper()}] {d.source_path.name} -> {d.final_path.name}: {d.summary}')
            for s in d.steps:
                lines.append(f'  - {s.operation_id} [{s.status}]: {s.summary}')
        return '\n'.join(lines)


def _doc_path(item: Any) -> Path:
    return Path(item.path).resolve() if hasattr(item, 'path') else Path(item).resolve()


def _validation_error_counts(outcomes) -> Counter[tuple[str, str, str, str]]:
    counts: Counter[tuple[str, str, str, str]] = Counter()
    for o in outcomes:
        for d in o.diagnostics:
            if d.severity in ('fatal', 'error'):
                counts[(o.engine, d.id, d.resource, d.message)] += 1
    return counts


def _extract_step_mandatory_policy(
    step: ProfileStep,
    profile_policy: ProfilePolicy,
    settings: dict[str, Any] | None,
) -> tuple[native_validation.ValidationPolicy | None, str]:
    """Return (ValidationPolicy | None, error_message) for a validation or mutating step."""
    if step.operation_id == 'validation.native':
        eng = str(step.params.get('engine') or 'native').strip().lower()
        if eng not in ('native', 'epubcheck', 'both'):
            return None, f'Unknown validation engine: {eng!r}'
        jar = str(step.params.get('epubcheck_jar') or profile_policy.epubcheck_jar or '').strip()
        java = str(step.params.get('java_path') or profile_policy.java_path or 'java').strip() or 'java'
        req_ec = eng in ('epubcheck', 'both')
        return native_validation.ValidationPolicy(
            validate_native=(eng in ('native', 'both')),
            require_epubcheck=req_ec,
            epubcheck_jar=(jar if req_ec else ''),
            java_path=java,
        ), ''
    req_ec = bool(step.params.get('require_epubcheck', False))
    raw_jar = str(step.params.get('epubcheck_jar') or '').strip()
    if not req_ec and not raw_jar:
        return None, ''
    explicit_jar = 'epubcheck_jar' in step.params
    java = str(step.params.get('java_path') or profile_policy.java_path or 'java').strip() or 'java'
    pol = native_validation.resolve_validation_policy(
        validate_native=bool(step.params.get('validate_native', True)),
        require_epubcheck=req_ec,
        epubcheck_jar=raw_jar,
        java_path=java,
        settings=settings,
        explicit_jar_key=explicit_jar,
    )
    return pol, ''


def _check_validation_outcomes(outcomes, requested_engine: str) -> tuple[bool, str, bool]:
    """Return (ok, error_message, was_cancelled) verifying exact requested engines completed cleanly."""
    expected = ('native', 'epubcheck') if requested_engine == 'both' else (requested_engine,)
    # Preserve cancellation classification even on partial outcome lists.
    for o in outcomes:
        if o.cancelled:
            return False, f'Validation cancelled ({o.engine}).', True
    if Counter(o.engine for o in outcomes) != Counter(expected):
        return False, f'Validation engine coverage mismatch for {requested_engine!r}.', False
    for o in outcomes:
        if not o.complete or o.status not in ('completed', 'completed_with_findings'):
            return False, f'Validation incomplete ({o.engine}: {o.status} - {o.summary}).', False
    return True, '', False


def _zip_entry_digests(path: Path) -> dict[str, str]:
    """Return {entry_name: sha256_hex} for ZIP-based documents, or {} if not a ZIP."""
    try:
        if not zipfile.is_zipfile(path):
            return {}
        out: dict[str, str] = {}
        with zipfile.ZipFile(path, 'r') as zf:
            for info in zf.infolist():
                if not info.is_dir():
                    out[info.filename] = hashlib.sha256(zf.read(info.filename)).hexdigest()
        return out
    except Exception:
        return {}


def _cleanup_scan_config_key(params: dict[str, Any]) -> Any:
    """Return canonical hashable key for a content.cleanup step's immutable ScanConfig."""
    import content_cleanup as cc

    domains = params.get('domains') or []
    options = dict(params.get('options') or {})
    if params.get('promo_phrases'):
        options['promo_phrases'] = list(params['promo_phrases'])
    return cc.make_scan_config(domains, options)


def _cleanup_source_targets(src: Path, params: dict[str, Any], requested_ids: list[str]) -> tuple[list[str], set[str], str]:
    """Verify explicit cleanup IDs on src and return (unique_ids, target_entries, error)."""
    import content_cleanup as cc
    import epub_metadata as em

    domains = params.get('domains') or []
    options = dict(params.get('options') or {})
    if params.get('promo_phrases'):
        options['promo_phrases'] = list(params['promo_phrases'])

    src_book = em.Book(src)
    src_findings = cc.scan_epub_content(src_book, domains, options)
    by_id = {f.finding_id: f for f in src_findings}
    missing = [fid for fid in requested_ids if fid not in by_id]
    if missing:
        return [], set(), f'Approved cleanup finding(s) not found on verified source: {missing}'
    entries: set[str] = set()
    for fid in requested_ids:
        loc = str(by_id[fid].location or '').strip()
        if loc and not loc.startswith('metadata:'):
            entries.add(loc.split('#', 1)[0])
        elif loc.startswith('metadata:'):
            entries.add('__metadata__')
    return requested_ids, entries, ''


def _map_cleanup_approved_ids(src: Path, cand_path: Path, params: dict[str, Any]) -> tuple[list[str], str]:
    """Resolve explicit cleanup IDs on verified src and map uniquely onto cand_path by structural signature."""
    import content_cleanup as cc
    import epub_metadata as em

    raw_ids = params.get('approved_ids')
    if not isinstance(raw_ids, (list, tuple, set)):
        return [], 'approved_ids must be a list of string IDs.'
    requested = list(dict.fromkeys(raw_ids))
    if not requested:
        return [], ''

    domains = params.get('domains') or []
    options = dict(params.get('options') or {})
    if params.get('promo_phrases'):
        options['promo_phrases'] = list(params['promo_phrases'])

    src_book = em.Book(src)
    src_findings = cc.scan_epub_content(src_book, domains, options)
    by_id = {f.finding_id: f for f in src_findings}
    missing = [fid for fid in requested if fid not in by_id]
    if missing:
        return [], f'Approved cleanup finding(s) not found on verified source: {missing}'

    def _sig(f) -> tuple[str, str, str, str, str]:
        return (f.location, f.kind, f.target_path, f.sub_slot, f.before)

    cand_book = em.Book(cand_path)
    cand_findings = cc.scan_epub_content(cand_book, domains, options)
    cand_by_sig: dict[tuple[str, str, str, str, str], list[str]] = {}
    for cf in cand_findings:
        cand_by_sig.setdefault(_sig(cf), []).append(cf.finding_id)

    mapped: list[str] = []
    for fid in requested:
        sig = _sig(by_id[fid])
        matches = cand_by_sig.get(sig, [])
        if len(matches) != 1:
            return [], (
                f'Approved cleanup finding {fid} could not be uniquely mapped onto candidate '
                f'({len(matches)} matches for {sig[0]}).'
            )
        mapped.append(matches[0])
    return mapped, ''


_METADATA_OP_IDS = frozenset({'metadata.edit', 'metadata.normalize', 'metadata.author_sort', 'metadata.title_sort'})
_FILE_META_OP_IDS = frozenset({'content.cleanup', 'epub.modernize', 'epub.repair'})


def _step_may_affect_metadata(step: ProfileStep) -> bool:
    if step.operation_id in _METADATA_OP_IDS:
        return True
    if step.operation_id == 'content.cleanup':
        opts = step.params.get('options') or {}
        if isinstance(opts, dict) and opts.get('clean_metadata') is False:
            return False
        return True
    return step.operation_id in _FILE_META_OP_IDS


def _predict_post_edit_doc_for_rename(
    src: Path,
    enabled_steps: list[ProfileStep],
    allowed_step_ids: set[str],
    reg: ops.OperationRegistry,
    *,
    settings: dict[str, Any] | None,
    allow_signed_pdf: bool,
) -> Any:
    """Predict post-edit metadata using actual ordered execution semantics without touching src."""
    relevant = [
        s for s in enabled_steps
        if s.step_id in allowed_step_ids and _step_may_affect_metadata(s)
    ]
    if not relevant:
        return documents.open_document(src)

    # Fast path: only in-memory metadata operations enabled
    if all(s.operation_id in _METADATA_OP_IDS for s in relevant):
        doc = documents.open_document(src)
        ctx = ops.OperationContext(
            dry_run=False, backup=False, allow_signed_pdf=allow_signed_pdf, settings=(settings or {}),
        )
        for s in relevant:
            op = reg.get(s.operation_id)
            step_params = dict(s.params)
            step_params['commit'] = False
            pl = op.plan(doc, step_params, ctx)
            if pl.changes:
                op.apply(doc, pl, ctx)
        return doc

    # Candidate path: run ordered metadata and file-level metadata-affecting steps on a private temp copy
    with tempfile.TemporaryDirectory(prefix='epubmm-preflight-') as td:
        cand = Path(td).resolve() / src.name
        shutil.copyfile(src, cand)
        cand_doc = None
        meta_dirty = False
        ctx = ops.OperationContext(
            dry_run=False, backup=False, allow_signed_pdf=allow_signed_pdf, settings=(settings or {}),
        )
        mutated_entries: set[str] = set()
        consumed_ids: set[str] = set()
        for s_idx, s in enumerate(relevant):
            if s.step_id in consumed_ids:
                continue
            op = reg.get(s.operation_id)
            is_meta_op = s.operation_id in _METADATA_OP_IDS
            if not is_meta_op and meta_dirty and cand_doc is not None:
                before_m = _zip_entry_digests(cand)
                cand_doc.save(backup=False)
                after_m = _zip_entry_digests(cand)
                mutated_entries.update(k for k, v in after_m.items() if before_m.get(k) != v)
                mutated_entries.update(k for k in before_m if k not in after_m)
                mutated_entries.add('__metadata__')
                meta_dirty = False
                cand_doc = None

            step_params = dict(s.params)
            if s.operation_id == 'content.cleanup' and step_params.get('approved_ids') is not None:
                raw_ids = step_params.get('approved_ids')
                if not isinstance(raw_ids, (list, tuple, set)):
                    raise ValueError('approved_ids must be a list of string IDs.')
                combined_ids = list(dict.fromkeys(raw_ids))
                if combined_ids:
                    base_cfg_key = _cleanup_scan_config_key(step_params)
                    _, touched_entries, target_err = _cleanup_source_targets(src, step_params, combined_ids)
                    if target_err:
                        raise ValueError(target_err)
                    if touched_entries & mutated_entries:
                        raise ValueError('Approved cleanup finding targets entry already modified by an earlier step.')
                    for nxt in relevant[s_idx + 1:]:
                        if nxt.operation_id != 'content.cleanup' or nxt.params.get('approved_ids') is None:
                            break
                        if _cleanup_scan_config_key(nxt.params) != base_cfg_key:
                            break
                        nxt_raw = nxt.params.get('approved_ids')
                        if not isinstance(nxt_raw, (list, tuple, set)):
                            break
                        nxt_ids = list(dict.fromkeys(nxt_raw))
                        _, nxt_entries, nxt_err = _cleanup_source_targets(src, nxt.params, nxt_ids)
                        if nxt_err or (nxt_entries & mutated_entries):
                            break
                        for fid in nxt_ids:
                            if fid not in combined_ids:
                                combined_ids.append(fid)
                        consumed_ids.add(nxt.step_id)
                    step_params['approved_ids'] = combined_ids
                mapped_ids, map_err = _map_cleanup_approved_ids(src, cand, step_params)
                if map_err:
                    raise ValueError(map_err)
                step_params['approved_ids'] = mapped_ids

            if is_meta_op:
                step_params['commit'] = False
                if cand_doc is None:
                    cand_doc = documents.open_document(cand)
                target_obj: Any = cand_doc
            else:
                target_obj = cand

            before_zip = _zip_entry_digests(cand) if not is_meta_op else {}
            pl = op.plan(target_obj, step_params, ctx)
            rs = op.apply(target_obj, pl, ctx)
            if rs.status in ('error', 'refused', 'cancelled'):
                raise ValueError(f'{s.operation_id}: {rs.summary}')
            if rs.status == 'applied':
                if is_meta_op:
                    if bool(getattr(cand_doc, 'dirty', False)):
                        meta_dirty = True
                else:
                    after_zip = _zip_entry_digests(cand)
                    mutated_entries.update(k for k, v in after_zip.items() if before_zip.get(k) != v)
                    mutated_entries.update(k for k in before_zip if k not in after_zip)

        if meta_dirty and cand_doc is not None:
            return cand_doc
        out_doc = documents.open_document(cand)
        # Detach fields from temp file path before tempdir cleanup
        out_doc.fields = copy.deepcopy(out_doc.fields)
        out_doc.path = src
        return out_doc


def preflight_batch_profile(
    profile: BatchProfile,
    items: list[Any],
    *,
    registry: ops.OperationRegistry | None = None,
    settings: dict[str, Any] | None = None,
    approved_paths: set[str] | None = None,
) -> list[DocumentPreflight]:
    """Preflight all selected documents BEFORE any writes occur (using post-edit rename claims)."""
    reg = registry or ops.DEFAULT_OPERATION_REGISTRY
    enabled_steps = [s for s in profile.steps if s.enabled]
    rename_steps = [s for s in enabled_steps if s.operation_id == 'file.rename']
    if len(rename_steps) > 1:
        return [
            DocumentPreflight(
                _doc_path(it),
                dp.analyze_protection(_doc_path(it)).format_label,
                dp.analyze_protection(_doc_path(it)).status,
                False,
                'Profile contains multiple enabled file.rename steps; enable at most one.',
                (),
            )
            for it in items
        ]
    rename_step = rename_steps[0] if rename_steps else None
    norm_approved = (
        {os.path.normcase(str(Path(ap).resolve(strict=False))) for ap in approved_paths}
        if approved_paths is not None else None
    )

    results: list[DocumentPreflight] = []
    dest_claims: dict[str, list[Path]] = {}
    source_keys = {os.path.normcase(str(_doc_path(it))) for it in items}

    for it in items:
        p = _doc_path(it)
        is_approved = norm_approved is None or os.path.normcase(str(p)) in norm_approved
        prot = dp.analyze_protection(p)
        if hasattr(it, 'dirty') and getattr(it, 'dirty', False):
            results.append(DocumentPreflight(
                p, prot.format_label, prot.status, False,
                'Document has unsaved staged edits. Save or reset before running a batch profile.',
                (),
            ))
            continue

        checks: list[tuple[str, str, bool, str]] = []
        allowed_step_ids: set[str] = set()
        blocked_reason = ''
        for s in enabled_steps:
            op = reg.get(s.operation_id)
            cc_res = op.check_capability(it, protection=prot, allow_signed_pdf=profile.policy.allow_signed_pdf)
            checks.append((s.step_id, s.operation_id, cc_res.allowed, cc_res.reason))
            if cc_res.allowed:
                allowed_step_ids.add(s.step_id)
            elif profile.policy.unsupported_action == 'refuse' and not blocked_reason:
                blocked_reason = f'{op.capability.label}: {cc_res.reason}'

        planned_dest = None
        if rename_step and not blocked_reason and is_approved and rename_step.step_id in allowed_step_ids:
            try:
                doc = _predict_post_edit_doc_for_rename(
                    p, enabled_steps, allowed_step_ids, reg,
                    settings=settings, allow_signed_pdf=profile.policy.allow_signed_pdf,
                )
                doc.path = p
                rp = renamer.preview_renames(
                    [doc],
                    str(rename_step.params.get('template') or '{author} - {title}'),
                    collision_policy='skip',
                    space_mode=str(rename_step.params.get('space_mode') or 'keep'),
                )[0]
                if rp.status == 'rename':
                    planned_dest = rp.new_path.resolve(strict=False)
                    dkey = os.path.normcase(str(planned_dest))
                    dest_claims.setdefault(dkey, []).append(p)
                    if dkey in source_keys and dkey != os.path.normcase(str(p)):
                        blocked_reason = f'Rename destination overlaps another batch source: {planned_dest.name}'
                    elif planned_dest.exists() and not renamer._is_same_file(p, planned_dest):
                        blocked_reason = f'Rename destination already exists: {planned_dest.name}'
                elif rp.status == 'collision':
                    planned_dest = rp.new_path.resolve(strict=False)
                    dkey = os.path.normcase(str(planned_dest))
                    dest_claims.setdefault(dkey, []).append(p)
                    blocked_reason = rp.reason or f'Rename destination already exists: {planned_dest.name}'
            except Exception as exc:
                blocked_reason = f'Rename preflight error: {exc}'

        results.append(DocumentPreflight(
            p, prot.format_label, prot.status, not blocked_reason, blocked_reason, tuple(checks), planned_dest,
        ))

    # Flag destination collisions across batch members (using post-edit destinations)
    final: list[DocumentPreflight] = []
    for pf in results:
        if pf.planned_dest is not None:
            dkey = os.path.normcase(str(pf.planned_dest))
            if len(dest_claims.get(dkey, [])) > 1:
                final.append(DocumentPreflight(
                    pf.path, pf.format_label, pf.protection_status, False,
                    f'Duplicate rename destination in batch: {pf.planned_dest.name}',
                    pf.step_checks, pf.planned_dest,
                ))
                continue
        final.append(pf)
    return final


def execute_batch_profile(
    profile: BatchProfile,
    items: list[Any],
    *,
    dry_run: bool = False,
    approved_paths: set[str] | None = None,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    settings: dict[str, Any] | None = None,
    registry: ops.OperationRegistry | None = None,
) -> BatchProfileReport:
    """Execute a BatchProfile combining compatible mutating steps into one candidate per document."""
    t0 = time.perf_counter()
    reg = registry or ops.DEFAULT_OPERATION_REGISTRY
    enabled_steps = [s for s in profile.steps if s.enabled]
    preflights = preflight_batch_profile(
        profile, items, registry=reg, settings=settings, approved_paths=approved_paths,
    )
    norm_approved = (
        {os.path.normcase(str(Path(ap).resolve(strict=False))) for ap in approved_paths}
        if approved_paths is not None else None
    )
    total = len(items)
    outcomes: list[DocumentOutcome] = []
    cancelled_all = False

    for idx, (item, pf) in enumerate(zip(items, preflights), 1):
        src = pf.path
        if cancel_event is not None and cancel_event.is_set():
            cancelled_all = True
            outcomes.append(DocumentOutcome(src, src, 'cancelled', False, None, (), 'Cancelled before start.'))
            continue
        if progress_cb:
            progress_cb(idx, total, src.name)
        if norm_approved is not None and os.path.normcase(str(src)) not in norm_approved:
            outcomes.append(DocumentOutcome(src, src, 'skipped', False, None, (), 'Not selected for approval.'))
            continue
        if not pf.allowed:
            outcomes.append(DocumentOutcome(src, src, 'refused', False, None, (), pf.reason))
            continue

        snap = tx.Snapshot.read(src)
        step_outcomes: list[StepOutcome] = []
        rename_step = None
        read_steps: list[ProfileStep] = []
        exec_steps: list[ProfileStep] = []

        step_check_map = {sid: (ok, reason) for sid, _oid, ok, reason in pf.step_checks}
        for s in enabled_steps:
            ok, reason = step_check_map.get(s.step_id, (False, 'Missing capability check'))
            if not ok:
                step_outcomes.append(StepOutcome(s.step_id, s.operation_id, 'skipped', reason))
                continue
            if s.operation_id == 'file.rename':
                rename_step = s
            elif s.operation_id == 'validation.native':
                exec_steps.append(s)
            elif (
                not reg.get(s.operation_id).capability.mutates_document
                or (s.operation_id == 'epub.appearance' and str(s.params.get('mode', 'preview')).lower() == 'preview')
            ):
                read_steps.append(s)
            else:
                exec_steps.append(s)

        # Read-only pre-steps
        for s in read_steps:
            op = reg.get(s.operation_id)
            ctx = ops.OperationContext(dry_run=dry_run, cancel_event=cancel_event, settings=(settings or {}))
            pl = op.plan(src, s.params, ctx)
            rs = op.apply(src, pl, ctx)
            step_outcomes.append(StepOutcome(s.step_id, s.operation_id, rs.status, rs.summary, rs.warnings))

        # Run all compatible steps in configured order against ONE private candidate copy
        with tempfile.TemporaryDirectory(prefix='epubmm-batch-') as td:
            cand_path = Path(td).resolve() / src.name
            shutil.copyfile(src, cand_path)
            cand_mutated = False
            meta_dirty = False
            cand_doc = None
            aborted_err = ''
            aborted_cancelled = False
            val_before_errs = 0
            val_after_errs = 0
            pending_journals: list[Any] = []
            mutating_op_ids: set[str] = set()
            dry_rename_fields: dict[str, Any] | None = None
            source_keys_all = {os.path.normcase(str(pf_i.path)) for pf_i in preflights}
            is_validatable_ext = src.name.lower().endswith(('.epub', '.fb2', '.cbz', '.cbt'))

            # Track active mandatory validation policies & SHA-256-bound validation evidence
            active_mandatory_policies: list[native_validation.ValidationPolicy] = []
            baseline_by_policy: dict[native_validation.ValidationPolicy, Counter[tuple[str, str, str, str]]] = {}
            validated_evidence: dict[native_validation.ValidationPolicy, native_validation.ValidatedCandidate] = {}

            def _register_policy(pol: native_validation.ValidationPolicy) -> None:
                if pol.enabled and pol not in active_mandatory_policies:
                    active_mandatory_policies.append(pol)

            def _flush_meta_if_dirty() -> str:
                nonlocal meta_dirty, cand_doc, cand_mutated, dry_rename_fields
                if not meta_dirty or cand_doc is None:
                    return ''
                if not dry_run:
                    try:
                        before_meta_zip = _zip_entry_digests(cand_path)
                        if getattr(cand_doc, 'is_signed', False):
                            cand_doc.save(backup=False, allow_signed=profile.policy.allow_signed_pdf)
                        else:
                            cand_doc.save(backup=False)
                        after_meta_zip = _zip_entry_digests(cand_path)
                        mutated_entries.update(
                            k for k, v in after_meta_zip.items() if before_meta_zip.get(k) != v
                        )
                        mutated_entries.update(k for k in before_meta_zip if k not in after_meta_zip)
                        mutated_entries.add('__metadata__')
                        mutating_op_ids.add('metadata.flush')
                        cand_mutated = True
                    except Exception as exc:
                        return f'Metadata save failed on candidate: {exc}'
                else:
                    dry_rename_fields = copy.deepcopy(cand_doc.fields)
                    mutated_entries.add('__metadata__')
                meta_dirty = False
                cand_doc = None
                return ''

            def _ensure_validated(
                target_file: Path,
                pol: native_validation.ValidationPolicy,
                *,
                is_mutated: bool,
                step_for_outcome: ProfileStep | None = None,
            ) -> tuple[bool, str, bool, int]:
                nonlocal cancelled_all, val_before_errs, val_after_errs
                if not pol.enabled:
                    return True, '', False, 0
                cur_snap = tx.Snapshot.read(target_file)
                existing_ev = validated_evidence.get(pol)
                if (
                    existing_ev is not None
                    and existing_ev.candidate_sha256 == cur_snap.digest.hex()
                    and existing_ev.policy == pol
                ):
                    cur_errs = sum(existing_ev.error_counter().values())
                    if step_for_outcome is not None:
                        step_outcomes.append(StepOutcome(
                            step_for_outcome.step_id, step_for_outcome.operation_id,
                            'applied' if not dry_run else 'dry_run',
                            f'Validation complete ({pol.engine}): {cur_errs} error(s).',
                        ))
                    return True, '', False, cur_errs

                if cancel_event is not None and cancel_event.is_set():
                    cancelled_all = True
                    msg = 'Cancelled before validation.'
                    if step_for_outcome is not None:
                        step_outcomes.append(StepOutcome(step_for_outcome.step_id, step_for_outcome.operation_id, 'cancelled', msg))
                    return False, msg, True, 0

                if pol not in baseline_by_policy:
                    try:
                        base_cnt = native_validation.run_required_validation_gate(
                            src, pol, stage='Baseline', cancel_event=cancel_event,
                        )
                    except tx.IntegrityError as exc:
                        msg = str(exc)
                        was_c = 'cancelled' in msg.lower()
                        if was_c:
                            cancelled_all = True
                        if step_for_outcome is not None:
                            step_outcomes.append(StepOutcome(
                                step_for_outcome.step_id, step_for_outcome.operation_id,
                                'cancelled' if was_c else 'refused', msg,
                            ))
                        return False, msg, was_c, 0
                    baseline_by_policy[pol] = base_cnt
                    val_before_errs = max(val_before_errs, sum(base_cnt.values()))

                if cancel_event is not None and cancel_event.is_set():
                    cancelled_all = True
                    msg = 'Cancelled before candidate validation.'
                    if step_for_outcome is not None:
                        step_outcomes.append(StepOutcome(step_for_outcome.step_id, step_for_outcome.operation_id, 'cancelled', msg))
                    return False, msg, True, 0

                try:
                    ev = native_validation.validate_candidate_with_evidence(
                        target_file, pol, stage='Candidate', cancel_event=cancel_event,
                    )
                except tx.IntegrityError as exc:
                    msg = str(exc)
                    was_c = 'cancelled' in msg.lower()
                    if was_c:
                        cancelled_all = True
                    if step_for_outcome is not None:
                        step_outcomes.append(StepOutcome(
                            step_for_outcome.step_id, step_for_outcome.operation_id,
                            'cancelled' if was_c else 'refused', msg,
                        ))
                    return False, msg, was_c, 0

                if cancel_event is not None and cancel_event.is_set():
                    cancelled_all = True
                    msg = 'Cancelled after candidate validation.'
                    if step_for_outcome is not None:
                        step_outcomes.append(StepOutcome(step_for_outcome.step_id, step_for_outcome.operation_id, 'cancelled', msg))
                    return False, msg, True, 0

                cand_counts = ev.error_counter()
                cur_errs = sum(cand_counts.values())
                val_after_errs = max(val_after_errs, cur_errs)
                if step_for_outcome is not None:
                    step_outcomes.append(StepOutcome(
                        step_for_outcome.step_id, step_for_outcome.operation_id,
                        'applied' if not dry_run else 'dry_run',
                        f'Validation complete ({pol.engine}): {cur_errs} error(s).',
                    ))
                base_counts = baseline_by_policy.get(pol, Counter())
                if is_mutated and profile.policy.reject_new_errors and (cand_counts - base_counts):
                    sample = sorted((cand_counts - base_counts).keys())[0]
                    return False, f'Validation regression refused ({sample[0]}): {sample[1]} ({sample[3]})', False, cur_errs
                validated_evidence[pol] = ev
                return True, '', False, cur_errs

            # Pre-register all mandatory policies from configured validation/mutating steps on validatable docs
            if is_validatable_ext:
                for st in exec_steps:
                    pol, pol_err = _extract_step_mandatory_policy(st, profile.policy, settings)
                    if pol_err:
                        aborted_err = pol_err
                        step_outcomes.append(StepOutcome(st.step_id, st.operation_id, 'refused', pol_err))
                        break
                    if pol is not None:
                        _register_policy(pol)

            # Fail fast if any explicit validation.native step is unconfigured/unavailable before mutating
            if not aborted_err and is_validatable_ext:
                for pol in active_mandatory_policies:
                    if pol.require_epubcheck and not pol.epubcheck_jar:
                        aborted_err = 'Baseline validation failed (epubcheck: unavailable - Official EPUBCheck JAR is not configured or not found.).'
                        break

            mutated_entries: set[str] = set()
            consumed_step_ids: set[str] = set()
            for s_idx, s in enumerate(exec_steps):
                if aborted_err:
                    break
                if s.step_id in consumed_step_ids:
                    continue
                if cancel_event is not None and cancel_event.is_set():
                    cancelled_all = True
                    aborted_cancelled = True
                    aborted_err = 'Cancelled.'
                    step_outcomes.append(StepOutcome(s.step_id, s.operation_id, 'cancelled', 'Cancelled.'))
                    break
                if s.operation_id == 'validation.native':
                    if is_validatable_ext:
                        ferr = _flush_meta_if_dirty()
                        if ferr:
                            aborted_err = ferr
                            break
                        pol, _ = _extract_step_mandatory_policy(s, profile.policy, settings)
                        if pol is not None:
                            target_val = cand_path if (cand_mutated and not dry_run) else src
                            ok_v, err_v, was_c, _ = _ensure_validated(
                                target_val, pol, is_mutated=cand_mutated, step_for_outcome=s,
                            )
                            if not ok_v:
                                aborted_err = err_v
                                aborted_cancelled = was_c
                                break
                    else:
                        step_outcomes.append(StepOutcome(
                            s.step_id, s.operation_id, 'skipped', 'Validation not applicable for this format.',
                        ))
                    continue

                op = reg.get(s.operation_id)
                is_meta_op = s.operation_id in _METADATA_OP_IDS
                # Flush staged metadata before non-metadata file operations run on cand_path
                if not is_meta_op:
                    ferr = _flush_meta_if_dirty()
                    if ferr:
                        aborted_err = ferr
                        break

                step_params = dict(s.params)
                coalesced_steps: list[ProfileStep] = [s]
                # D12: Coalesce compatible explicit-ID content.cleanup steps sharing the same ScanConfig
                # and refuse any explicit-ID cleanup step whose target entry was already structurally mutated.
                if s.operation_id == 'content.cleanup' and step_params.get('approved_ids') is not None:
                    raw_ids = step_params.get('approved_ids')
                    if not isinstance(raw_ids, (list, tuple, set)):
                        aborted_err = 'approved_ids must be a list of string IDs.'
                        step_outcomes.append(StepOutcome(s.step_id, s.operation_id, 'refused', aborted_err))
                        break
                    combined_ids = list(dict.fromkeys(raw_ids))
                    if combined_ids:
                        try:
                            base_cfg_key = _cleanup_scan_config_key(step_params)
                        except Exception as exc:
                            aborted_err = f'Invalid cleanup configuration: {exc}'
                            step_outcomes.append(StepOutcome(s.step_id, s.operation_id, 'refused', aborted_err))
                            break
                        _, touched_entries, target_err = _cleanup_source_targets(src, step_params, combined_ids)
                        if target_err:
                            aborted_err = target_err
                            step_outcomes.append(StepOutcome(s.step_id, s.operation_id, 'refused', target_err))
                            break
                        blocked_entries = sorted(touched_entries & mutated_entries)
                        if blocked_entries:
                            aborted_err = (
                                'Approved cleanup finding targets entry already modified by an earlier step: '
                                + ', '.join(blocked_entries[:5])
                            )
                            step_outcomes.append(StepOutcome(s.step_id, s.operation_id, 'refused', aborted_err))
                            break
                        # Look ahead through consecutive cleanup/metadata steps sharing the same ScanConfig
                        for nxt in exec_steps[s_idx + 1:]:
                            if nxt.operation_id != 'content.cleanup':
                                break
                            if nxt.params.get('approved_ids') is None:
                                break
                            try:
                                if _cleanup_scan_config_key(nxt.params) != base_cfg_key:
                                    break
                            except Exception:
                                break
                            nxt_raw = nxt.params.get('approved_ids')
                            if not isinstance(nxt_raw, (list, tuple, set)):
                                break
                            nxt_ids = list(dict.fromkeys(nxt_raw))
                            _, nxt_entries, nxt_err = _cleanup_source_targets(src, nxt.params, nxt_ids)
                            if nxt_err or (nxt_entries & mutated_entries):
                                break
                            for fid in nxt_ids:
                                if fid not in combined_ids:
                                    combined_ids.append(fid)
                            coalesced_steps.append(nxt)
                            consumed_step_ids.add(nxt.step_id)
                        step_params['approved_ids'] = combined_ids
                    mapped_ids, map_err = _map_cleanup_approved_ids(src, cand_path, step_params)
                    if map_err:
                        aborted_err = map_err
                        for cs in coalesced_steps:
                            step_outcomes.append(StepOutcome(cs.step_id, cs.operation_id, 'refused', map_err))
                        break
                    step_params['approved_ids'] = mapped_ids

                if is_meta_op:
                    step_params['commit'] = False
                    if cand_doc is None:
                        cand_doc = documents.open_document(cand_path)
                    target_obj: Any = cand_doc
                else:
                    target_obj = cand_path

                step_pol, _ = _extract_step_mandatory_policy(s, profile.policy, settings)
                ctx = ops.OperationContext(
                    dry_run=dry_run, backup=False, allow_signed_pdf=profile.policy.allow_signed_pdf,
                    cancel_event=cancel_event, settings=(settings or {}),
                )
                try:
                    before_cand_digest = tx.Snapshot.read(cand_path).digest if (not is_meta_op and not dry_run) else None
                    before_zip = _zip_entry_digests(cand_path) if (not is_meta_op and not dry_run) else {}
                    pl = op.plan(target_obj, step_params, ctx)
                    with native_validation.observe_validation_gates() as gate_observations:
                        rs = op.apply(target_obj, pl, ctx)
                except Exception as exc:
                    aborted_err = f'{s.operation_id}: {exc}'
                    for cs in coalesced_steps:
                        step_outcomes.append(StepOutcome(cs.step_id, cs.operation_id, 'refused', str(exc)))
                    break

                for c_idx, cs in enumerate(coalesced_steps):
                    step_sum = rs.summary if (c_idx == 0 or rs.status != 'applied') else f'Coalesced with step {s.step_id} (counted above).'
                    step_outcomes.append(StepOutcome(cs.step_id, cs.operation_id, rs.status, step_sum, rs.warnings))
                if rs.status == 'cancelled':
                    cancelled_all = True
                    aborted_cancelled = True
                    aborted_err = rs.summary or 'Cancelled.'
                    break
                if rs.status in ('error', 'refused'):
                    aborted_err = f'{s.operation_id}: {rs.summary}'
                    break
                if rs.status == 'applied' and not dry_run:
                    if is_meta_op:
                        if bool(getattr(cand_doc, 'dirty', False)):
                            meta_dirty = True
                    else:
                        after_cand_digest = tx.Snapshot.read(cand_path).digest
                        if after_cand_digest != before_cand_digest:
                            cand_mutated = True
                            mutating_op_ids.add(s.operation_id)
                            after_zip = _zip_entry_digests(cand_path)
                            mutated_entries.update(
                                k for k, v in after_zip.items() if before_zip.get(k) != v
                            )
                            mutated_entries.update(k for k in before_zip if k not in after_zip)
                            # Reuse actual completed gate evidence, never infer it from status or a post-step hash.
                            observed_candidates = [(ev, lim) for stage, ev, lim in gate_observations if stage == 'Candidate']
                            if observed_candidates and not any(ev.candidate_sha256 == after_cand_digest.hex() for ev, _ in observed_candidates):
                                aborted_err = 'Candidate bytes changed after internal validation.'
                                break
                            if step_pol is not None and is_validatable_ext and before_cand_digest == snap.digest:
                                for ev, lim in observed_candidates:
                                    if ev.policy != step_pol or ev.candidate_sha256 != after_cand_digest.hex():
                                        continue
                                    base = next((b for stage, b, blim in gate_observations
                                                 if stage == 'Baseline' and b.policy == step_pol and blim == lim
                                                 and b.candidate_sha256 == snap.digest.hex()), None)
                                    if base is None:
                                        continue
                                    if profile.policy.reject_new_errors and (ev.error_counter() - base.error_counter()):
                                        continue
                                    validated_evidence[step_pol] = ev
                                    val_before_errs = max(val_before_errs, sum(base.error_counter().values()))
                                    val_after_errs = max(val_after_errs, sum(ev.error_counter().values()))
                                    break
                        if s.operation_id == 'epub.appearance' and isinstance(rs.data, dict) and rs.data.get('journal') is not None:
                            pending_journals.append(rs.data['journal'])
                elif dry_run and is_meta_op and cand_doc is not None and pl.changes:
                    # Apply metadata changes in memory on temp cand_doc so dry-run rename reflects post-edit metadata
                    dry_ctx = ops.OperationContext(
                        dry_run=False, backup=False, allow_signed_pdf=profile.policy.allow_signed_pdf,
                        cancel_event=cancel_event, settings=(settings or {}),
                    )
                    try:
                        op.apply(cand_doc, pl, dry_ctx)
                        dry_rename_fields = copy.deepcopy(cand_doc.fields)
                    except Exception:
                        pass

            # Flush any trailing staged metadata ONCE into the candidate
            if not aborted_err:
                ferr = _flush_meta_if_dirty()
                if ferr:
                    aborted_err = ferr

            # D10: Compute post-edit rename destination and check collisions BEFORE validation/commit!
            post_rename_plan = None
            post_planned_dest = src
            if not aborted_err and rename_step is not None:
                try:
                    if not dry_run:
                        r_doc = documents.open_document(cand_path if cand_mutated else src)
                        # Use src as anchor path so destination resolves in src's directory
                        anchor_doc = copy.copy(r_doc)
                        anchor_doc.path = src
                        rp = renamer.preview_renames(
                            [anchor_doc],
                            str(rename_step.params.get('template') or '{author} - {title}'),
                            collision_policy='skip',
                            space_mode=str(rename_step.params.get('space_mode') or 'keep'),
                        )[0]
                    elif pf.planned_dest is not None:
                        # Use preflight's post-edit destination prediction so Dry Run matches Live semantics.
                        post_planned_dest = pf.planned_dest.resolve(strict=False)
                        rp = None
                        dkey = os.path.normcase(str(post_planned_dest))
                        if dkey in source_keys_all and dkey != os.path.normcase(str(src)):
                            aborted_err = f'Rename destination overlaps another batch source: {post_planned_dest.name}'
                            step_outcomes.append(StepOutcome(rename_step.step_id, rename_step.operation_id, 'refused', aborted_err))
                        elif post_planned_dest.exists() and not renamer._is_same_file(src, post_planned_dest):
                            aborted_err = f'Rename destination already exists: {post_planned_dest.name}'
                            step_outcomes.append(StepOutcome(rename_step.step_id, rename_step.operation_id, 'refused', aborted_err))
                    else:
                        r_doc = documents.open_document(src)
                        if dry_rename_fields is not None:
                            r_doc.fields = dry_rename_fields
                        anchor_doc = copy.copy(r_doc)
                        anchor_doc.path = src
                        rp = renamer.preview_renames(
                            [anchor_doc],
                            str(rename_step.params.get('template') or '{author} - {title}'),
                            collision_policy='skip',
                            space_mode=str(rename_step.params.get('space_mode') or 'keep'),
                        )[0]
                    if rp is not None:
                        if rp.status == 'rename':
                            post_planned_dest = rp.new_path.resolve(strict=False)
                            dkey = os.path.normcase(str(post_planned_dest))
                            if dkey in source_keys_all and dkey != os.path.normcase(str(src)):
                                aborted_err = f'Rename destination overlaps another batch source: {post_planned_dest.name}'
                                step_outcomes.append(StepOutcome(rename_step.step_id, rename_step.operation_id, 'refused', aborted_err))
                            elif post_planned_dest.exists() and not renamer._is_same_file(src, post_planned_dest):
                                aborted_err = f'Rename destination already exists: {post_planned_dest.name}'
                                step_outcomes.append(StepOutcome(rename_step.step_id, rename_step.operation_id, 'refused', aborted_err))
                            else:
                                post_rename_plan = rp
                        elif rp.status == 'collision':
                            post_planned_dest = rp.new_path.resolve(strict=False)
                            aborted_err = rp.reason or f'Rename destination already exists: {post_planned_dest.name}'
                            step_outcomes.append(StepOutcome(rename_step.step_id, rename_step.operation_id, 'refused', aborted_err))
                except Exception as exc:
                    aborted_err = f'Rename preflight error: {exc}'
                    step_outcomes.append(StepOutcome(rename_step.step_id, rename_step.operation_id, 'refused', aborted_err))

            # Final mandatory validation gate on the combined candidate (R3-F)
            if not aborted_err and is_validatable_ext:
                if cand_mutated and profile.policy.reject_new_errors and not any(
                    pol.validate_native for pol in active_mandatory_policies
                ):
                    _register_policy(native_validation.ValidationPolicy(
                        validate_native=True, require_epubcheck=False,
                        epubcheck_jar='', java_path=profile.policy.java_path or 'java',
                    ))
                target_val = cand_path if (cand_mutated and not dry_run) else src
                for pol in active_mandatory_policies:
                    ok_v, err_v, was_c, _ = _ensure_validated(
                        target_val, pol, is_mutated=cand_mutated,
                    )
                    if not ok_v:
                        aborted_err = err_v
                        aborted_cancelled = was_c
                        break

            # Compute dry-run rename summary (using preflight post-edit destination so Dry Run matches Live)
            if dry_run:
                dry_dest = pf.planned_dest if (rename_step is not None and pf.planned_dest is not None) else post_planned_dest
                if rename_step is not None and not aborted_err and dry_dest != src:
                    step_outcomes.append(StepOutcome(
                        rename_step.step_id, rename_step.operation_id, 'dry_run',
                        f'Would rename to {dry_dest.name}.',
                    ))
                if aborted_err:
                    outcomes.append(DocumentOutcome(
                        src, dry_dest, 'cancelled' if aborted_cancelled else 'refused',
                        False, None, tuple(step_outcomes), aborted_err, val_before_errs, val_after_errs,
                    ))
                else:
                    outcomes.append(DocumentOutcome(
                        src, dry_dest, 'dry_run', False, None, tuple(step_outcomes),
                        'Dry run complete (no files modified).', val_before_errs, val_after_errs,
                    ))
                continue

            if aborted_err:
                st_label = 'cancelled' if aborted_cancelled else 'refused'
                outcomes.append(DocumentOutcome(
                    src, src, st_label, False, None, tuple(step_outcomes), aborted_err,
                    val_before_errs, val_after_errs,
                ))
                continue

            # D05: Final cancellation check before backup & atomic publication
            if cancel_event is not None and cancel_event.is_set():
                cancelled_all = True
                outcomes.append(DocumentOutcome(
                    src, src, 'cancelled', False, None, tuple(step_outcomes),
                    'Cancelled before publication.', val_before_errs, val_after_errs,
                ))
                continue

            # Atomically commit the single combined candidate ONCE with ONE verified backup
            saved_bak = None
            committed = False
            final_path = src
            final_post_digest_hex = ''
            if cand_mutated:
                # Verify candidate bytes actually differ from original before publishing or creating a backup
                if tx.Snapshot.read(cand_path).digest == snap.digest:
                    cand_mutated = False
            if cand_mutated:
                _close_open_preview(src)
                with tx.directory_lock(src.parent):
                    snap.verify()
                    with tx.sibling(src, 'profile', src.suffix or '.tmp') as stage_tmp:
                        shutil.copyfile(cand_path, stage_tmp)
                        tx._sync(stage_tmp)
                        stage_snap = tx.Snapshot.read(stage_tmp)
                        if is_validatable_ext:
                            try:
                                for pol in active_mandatory_policies:
                                    native_validation.verify_validated_candidate(
                                        validated_evidence.get(pol), stage_snap, pol,
                                    )
                            except tx.IntegrityError as exc:
                                outcomes.append(DocumentOutcome(
                                    src, src, 'refused', False, None, tuple(step_outcomes),
                                    str(exc), val_before_errs, val_after_errs,
                                ))
                                continue
                        if cancel_event is not None and cancel_event.is_set():
                            cancelled_all = True
                            outcomes.append(DocumentOutcome(
                                src, src, 'cancelled', False, None, tuple(step_outcomes),
                                'Cancelled before backup and publication.', val_before_errs, val_after_errs,
                            ))
                            continue
                        saved_bak = tx.publish_backup(snap, src) if profile.policy.backup else None
                        stage_snap.verify()
                        snap.verify()
                        if cancel_event is not None and cancel_event.is_set():
                            cancelled_all = True
                            outcomes.append(DocumentOutcome(
                                src, src, 'cancelled', False, saved_bak, tuple(step_outcomes),
                                'Cancelled before publication.', val_before_errs, val_after_errs,
                            ))
                            continue
                        os.replace(stage_tmp, src)
                        committed = True
                        final_post_digest_hex = stage_snap.digest.hex()
                    try:
                        tx._sync_dir(src.parent)
                    except OSError:
                        pass
                # Only register exact appearance recovery provenance when Appearance was the sole mutator.
                if committed and final_post_digest_hex and pending_journals and mutating_op_ids == {'epub.appearance'}:
                    try:
                        import appearance_service as appsvc
                        for j in pending_journals:
                            appsvc.register_session_journal(final_post_digest_hex, j)
                    except Exception:
                        pass

            # Optional final atomic no-replace rename step using updated metadata
            if rename_step is not None:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled_all = True
                    step_outcomes.append(StepOutcome(
                        rename_step.step_id, rename_step.operation_id, 'cancelled', 'Cancelled before rename.',
                    ))
                else:
                    try:
                        updated_doc = documents.open_document(src)
                        rp = renamer.preview_renames(
                            [updated_doc],
                            str(rename_step.params.get('template') or '{author} - {title}'),
                            collision_policy='skip',
                            space_mode=str(rename_step.params.get('space_mode') or 'keep'),
                        )[0]
                        if rp.status == 'rename':
                            _close_open_preview(src)
                            renamed, skipped, failed = renamer.execute_renames([rp])
                            if renamed:
                                final_path = rp.new_path
                                committed = True
                                step_outcomes.append(StepOutcome(
                                    rename_step.step_id, rename_step.operation_id, 'applied',
                                    f'Renamed to {final_path.name}.',
                                ))
                            elif skipped:
                                step_outcomes.append(StepOutcome(
                                    rename_step.step_id, rename_step.operation_id, 'skipped', skipped[0][1],
                                ))
                            else:
                                step_outcomes.append(StepOutcome(
                                    rename_step.step_id, rename_step.operation_id, 'refused',
                                    failed[0][1] if failed else 'Rename failed.',
                                ))
                        else:
                            step_outcomes.append(StepOutcome(
                                rename_step.step_id, rename_step.operation_id, 'noop',
                                rp.reason or 'Filename unchanged.',
                            ))
                    except Exception as exc:
                        step_outcomes.append(StepOutcome(rename_step.step_id, rename_step.operation_id, 'error', str(exc)))

            outcomes.append(DocumentOutcome(
                src, final_path, 'committed' if committed else 'noop', committed, saved_bak,
                tuple(step_outcomes),
                'Committed single verified candidate.' if committed else 'No changes needed.',
                val_before_errs, val_after_errs,
            ))

    elapsed = round((time.perf_counter() - t0) * 1000, 3)
    return BatchProfileReport(profile.name, dry_run, cancelled_all, elapsed, tuple(outcomes))
