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

import copy
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import uuid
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
    'approve_lossy', 'allow_webp', 'override_editorial', 'validate_native',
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


def _error_keys(outcomes) -> set[tuple[str, str, str]]:
    return {
        (d.id, d.resource, d.message)
        for o in outcomes for d in o.diagnostics
        if d.severity in ('fatal', 'error')
    }


def preflight_batch_profile(
    profile: BatchProfile,
    items: list[Any],
    *,
    registry: ops.OperationRegistry | None = None,
) -> list[DocumentPreflight]:
    """Preflight all selected documents BEFORE any writes occur."""
    reg = registry or ops.DEFAULT_OPERATION_REGISTRY
    enabled_steps = [s for s in profile.steps if s.enabled]
    rename_step = next((s for s in enabled_steps if s.operation_id == 'file.rename'), None)

    results: list[DocumentPreflight] = []
    dest_claims: dict[str, list[Path]] = {}
    source_keys = {os.path.normcase(str(_doc_path(it))) for it in items}

    for it in items:
        p = _doc_path(it)
        prot = dp.analyze_protection(p)
        if hasattr(it, 'dirty') and getattr(it, 'dirty', False):
            results.append(DocumentPreflight(
                p, prot.format_label, prot.status, False,
                'Document has unsaved staged edits. Save or reset before running a batch profile.',
                (),
            ))
            continue

        checks: list[tuple[str, str, bool, str]] = []
        blocked_reason = ''
        for s in enabled_steps:
            op = reg.get(s.operation_id)
            cc = op.check_capability(it, protection=prot, allow_signed_pdf=profile.policy.allow_signed_pdf)
            checks.append((s.step_id, s.operation_id, cc.allowed, cc.reason))
            if not cc.allowed and profile.policy.unsupported_action == 'refuse' and not blocked_reason:
                blocked_reason = f'{op.capability.label}: {cc.reason}'

        planned_dest = None
        if rename_step and not blocked_reason:
            try:
                doc = it if hasattr(it, 'fields') else documents.open_document(p)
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
                    elif planned_dest.exists():
                        blocked_reason = f'Rename destination already exists: {planned_dest.name}'
            except Exception as exc:
                blocked_reason = f'Rename preflight error: {exc}'

        results.append(DocumentPreflight(
            p, prot.format_label, prot.status, not blocked_reason, blocked_reason, tuple(checks), planned_dest,
        ))

    # Flag destination collisions across batch members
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
    preflights = preflight_batch_profile(profile, items, registry=reg)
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
        val_steps: list[ProfileStep] = []
        mut_steps: list[ProfileStep] = []
        read_steps: list[ProfileStep] = []

        step_check_map = {sid: (ok, reason) for sid, _oid, ok, reason in pf.step_checks}
        for s in enabled_steps:
            ok, reason = step_check_map.get(s.step_id, (False, 'Missing capability check'))
            if not ok:
                step_outcomes.append(StepOutcome(s.step_id, s.operation_id, 'skipped', reason))
                continue
            if s.operation_id == 'file.rename':
                rename_step = s
            elif s.operation_id == 'validation.native':
                val_steps.append(s)
            elif (
                not reg.get(s.operation_id).capability.mutates_document
                or (s.operation_id == 'epub.appearance' and str(s.params.get('mode', 'preview')).lower() == 'preview')
            ):
                read_steps.append(s)
            else:
                mut_steps.append(s)

        # Read-only pre-steps
        for s in read_steps:
            op = reg.get(s.operation_id)
            ctx = ops.OperationContext(dry_run=dry_run, cancel_event=cancel_event, settings=(settings or {}))
            pl = op.plan(src, s.params, ctx)
            rs = op.apply(src, pl, ctx)
            step_outcomes.append(StepOutcome(s.step_id, s.operation_id, rs.status, rs.summary, rs.warnings))

        # Run all compatible mutating steps against ONE private candidate copy
        with tempfile.TemporaryDirectory(prefix='epubmm-batch-') as td:
            cand_path = Path(td) / src.name
            shutil.copyfile(src, cand_path)
            cand_mutated = False
            meta_dirty = False
            cand_doc = None
            aborted_err = ''
            val_before_errs = 0
            val_after_errs = 0

            # Compute baseline validation errors if gating is requested
            base_err_set: set[tuple[str, str, str]] = set()
            if (val_steps or profile.policy.reject_new_errors) and src.name.lower().endswith(('.epub', '.fb2', '.cbz', '.cbt')):
                base_val = native_validation.validate_single_document(src, engine='native')
                base_err_set = _error_keys(base_val)
                val_before_errs = len(base_err_set)

            for s in mut_steps:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled_all = True
                    aborted_err = 'Cancelled.'
                    step_outcomes.append(StepOutcome(s.step_id, s.operation_id, 'cancelled', 'Cancelled.'))
                    break
                op = reg.get(s.operation_id)
                is_meta_op = s.operation_id in ('metadata.edit', 'metadata.normalize', 'metadata.author_sort', 'metadata.title_sort')
                # Flush staged metadata before non-metadata file operations run on cand_path
                if not is_meta_op and meta_dirty and cand_doc is not None:
                    cand_doc.save(backup=False)
                    meta_dirty = False
                    cand_doc = None
                    cand_mutated = True

                step_params = dict(s.params)
                if is_meta_op:
                    step_params['commit'] = False
                    if cand_doc is None:
                        cand_doc = documents.open_document(cand_path)
                    target_obj: Any = cand_doc
                else:
                    target_obj = cand_path

                ctx = ops.OperationContext(
                    dry_run=dry_run, backup=False, allow_signed_pdf=profile.policy.allow_signed_pdf,
                    cancel_event=cancel_event, settings=(settings or {}),
                )
                before_cand_digest = tx.Snapshot.read(cand_path).digest if (not is_meta_op and not dry_run) else None
                pl = op.plan(target_obj, step_params, ctx)
                rs = op.apply(target_obj, pl, ctx)
                step_outcomes.append(StepOutcome(s.step_id, s.operation_id, rs.status, rs.summary, rs.warnings))
                if rs.status == 'error':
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

            # Flush any trailing staged metadata ONCE into the candidate
            if not aborted_err and not dry_run and meta_dirty and cand_doc is not None:
                try:
                    if getattr(cand_doc, 'is_signed', False):
                        cand_doc.save(backup=False, allow_signed=profile.policy.allow_signed_pdf)
                    else:
                        cand_doc.save(backup=False)
                    cand_mutated = True
                except Exception as exc:
                    aborted_err = f'Metadata save failed on candidate: {exc}'

            # Validation step / regression gate on the single combined candidate
            if not aborted_err and (val_steps or (cand_mutated and profile.policy.reject_new_errors)):
                target_val = cand_path if (cand_mutated and not dry_run) else src
                eng = 'native'
                jar = profile.policy.epubcheck_jar
                if val_steps:
                    eng = str(val_steps[0].params.get('engine') or 'native')
                    jar = str(val_steps[0].params.get('epubcheck_jar') or jar)
                if eng in ('epubcheck', 'both') and not jar:
                    eng = 'native'
                if target_val.name.lower().endswith(('.epub', '.fb2', '.cbz', '.cbt')):
                    cand_val = native_validation.validate_single_document(
                        target_val, engine=eng, epubcheck_jar=jar, java_path=profile.policy.java_path,
                    )
                    cand_err_set = _error_keys(cand_val)
                    val_after_errs = len(cand_err_set)
                    for vs in val_steps:
                        step_outcomes.append(StepOutcome(
                            vs.step_id, vs.operation_id, 'applied' if not dry_run else 'dry_run',
                            f'Validation complete: {val_after_errs} error(s).',
                        ))
                    if cand_mutated and profile.policy.reject_new_errors and (cand_err_set - base_err_set):
                        sample = sorted(cand_err_set - base_err_set)[0]
                        aborted_err = f'Validation regression refused: {sample[0]} ({sample[2]})'

            # Compute dry-run rename summary
            if dry_run:
                if rename_step is not None and pf.planned_dest is not None:
                    step_outcomes.append(StepOutcome(
                        rename_step.step_id, rename_step.operation_id, 'dry_run',
                        f'Would rename to {pf.planned_dest.name}.',
                    ))
                outcomes.append(DocumentOutcome(
                    src, pf.planned_dest or src, 'dry_run', False, None, tuple(step_outcomes),
                    'Dry run complete (no files modified).', val_before_errs, val_after_errs,
                ))
                continue

            if aborted_err:
                st_label = 'cancelled' if aborted_err == 'Cancelled.' else 'refused'
                outcomes.append(DocumentOutcome(
                    src, src, st_label, False, None, tuple(step_outcomes), aborted_err,
                    val_before_errs, val_after_errs,
                ))
                continue

            # Atomically commit the single combined candidate ONCE with ONE verified backup
            saved_bak = None
            committed = False
            final_path = src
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
                        saved_bak = tx.publish_backup(snap, src) if profile.policy.backup else None
                        stage_snap.verify()
                        snap.verify()
                        os.replace(stage_tmp, src)
                        committed = True
                    try:
                        tx._sync_dir(src.parent)
                    except OSError:
                        pass

            # Optional final atomic no-replace rename step using updated metadata
            if rename_step is not None:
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
