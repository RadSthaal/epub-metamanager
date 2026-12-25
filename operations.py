"""GUI-independent shared document operation interfaces and registry.

Designed so individual editing workflows, preview/search/appearance modules, and
future Batch Processing Profiles share one declarative, revision-bound, capability-
and protection-aware operation contract with zero Tkinter dependencies.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import threading
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field, is_dataclass
from pathlib import Path
from typing import Any, Callable

import archive_service
import batch
import document_protection as dp
import native_validation
import persistence as tx


def _canonicalize_for_digest(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return _canonicalize_for_digest(asdict(value))
    if isinstance(value, dict):
        return {str(k): _canonicalize_for_digest(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_canonicalize_for_digest(v) for v in value]
    if isinstance(value, set):
        return sorted((_canonicalize_for_digest(v) for v in value), key=lambda x: json.dumps(x, sort_keys=True, default=str))
    if isinstance(value, Path):
        return str(value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def canonical_config_digest(config: Any) -> str:
    """Return a deterministic SHA-256 hex digest of a write-affecting configuration."""
    payload = json.dumps(_canonicalize_for_digest(config), sort_keys=True, separators=(',', ':'), ensure_ascii=True, default=str)
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def _normalized_doc_id(path: Path | str) -> str:
    return os.path.normcase(str(Path(path).resolve(strict=False)))


@dataclass(frozen=True)
class PlanRequest:
    """Immutable identity binding a planning calculation to one document, config, and generation."""
    generation: int
    operation: str
    document_id: str
    document_revision: str
    config_digest: str
    validation_policy: tuple[bool, str, str] = (False, '', 'java')


class ApprovalLifecycle:
    """Generation-bound approval lifecycle guarding async planning and publication boundaries.

    Every invalidation, cancellation, closure, or new planning request unconditionally
    advances ``generation`` so late/out-of-order worker results can never reinstate
    stale proposals or enable Apply for superseded settings.
    """

    def __init__(self) -> None:
        self.generation: int = 0
        self.active_request: PlanRequest | None = None
        self.approved_request: PlanRequest | None = None
        self.approved_plan: Any = None
        self.closed: bool = False

    def begin(
        self,
        operation: str,
        path: Path | str,
        config: Any,
        validation_policy: tuple[bool, str, str] = (False, '', 'java'),
        *,
        revision: str = '',
    ) -> PlanRequest:
        self.generation += 1
        self.approved_request = None
        self.approved_plan = None
        doc_rev = str(revision or '')
        if not doc_rev:
            try:
                p = Path(path)
                if p.is_file():
                    doc_rev = tx.Snapshot.read(p).digest.hex()
            except Exception:
                doc_rev = ''
        req = PlanRequest(
            generation=self.generation,
            operation=str(operation),
            document_id=_normalized_doc_id(path),
            document_revision=doc_rev,
            config_digest=canonical_config_digest(config),
            validation_policy=(
                bool(validation_policy[0]),
                str(validation_policy[1] or ''),
                str(validation_policy[2] or 'java'),
            ),
        )
        self.active_request = req
        return req

    def invalidate(self, reason: str = '') -> bool:
        del reason
        had_state = (self.active_request is not None) or (self.approved_plan is not None)
        self.generation += 1
        self.active_request = None
        self.approved_request = None
        self.approved_plan = None
        return had_state

    def cancel(self) -> bool:
        return self.invalidate('cancelled')

    def close(self) -> None:
        self.closed = True
        self.invalidate('closed')

    def accept(
        self,
        req: PlanRequest | None,
        plan: Any,
        *,
        current_config: Any,
        current_revision: str = '',
        current_policy: tuple[bool, str, str] | None = None,
    ) -> bool:
        if self.closed or req is None:
            return False
        if self.active_request != req or req.generation != self.generation:
            return False
        if canonical_config_digest(current_config) != req.config_digest:
            return False
        if current_policy is not None and current_policy != req.validation_policy:
            return False
        if current_revision and req.document_revision and current_revision != req.document_revision:
            return False
        self.approved_request = req
        self.approved_plan = plan
        self.active_request = None
        return True

    def rebind_stronger_policy(
        self,
        *,
        current_path: Path | str,
        current_config: Any,
        current_operation: str,
        new_policy: tuple[bool, str, str],
    ) -> bool:
        """Issue a fresh generation when strictly strengthening policy on an unchanged approved plan."""
        if self.closed or self.active_request is not None:
            self.invalidate('policy_changed')
            return False
        req = self.approved_request
        plan = self.approved_plan
        if req is None or plan is None or req.generation != self.generation:
            self.invalidate('policy_changed')
            return False
        norm_pol = (bool(new_policy[0]), str(new_policy[1] or ''), str(new_policy[2] or 'java'))
        if not (norm_pol[0] and not req.validation_policy[0]):
            self.invalidate('policy_changed')
            return False
        if current_operation != req.operation or _normalized_doc_id(current_path) != req.document_id:
            self.invalidate('policy_changed')
            return False
        if canonical_config_digest(current_config) != req.config_digest:
            self.invalidate('policy_changed')
            return False
        if req.document_revision:
            try:
                cur_rev = tx.Snapshot.read(current_path).digest.hex()
            except Exception:
                self.invalidate('policy_changed')
                return False
            if cur_rev != req.document_revision:
                self.invalidate('policy_changed')
                return False
        self.generation += 1
        self.approved_request = PlanRequest(
            generation=self.generation,
            operation=req.operation,
            document_id=req.document_id,
            document_revision=req.document_revision,
            config_digest=req.config_digest,
            validation_policy=norm_pol,
        )
        return True

    def verify_for_apply(
        self,
        *,
        current_path: Path | str,
        current_config: Any,
        check_disk_revision: bool = True,
        current_policy: tuple[bool, str, str] | None = None,
        current_operation: str | None = None,
    ) -> tuple[Any, str]:
        if self.closed:
            return None, 'Dialog is closed.'
        req = self.approved_request
        plan = self.approved_plan
        if req is None or plan is None:
            return None, 'No current approved plan. Re-plan before applying.'
        if req.generation != self.generation:
            return None, 'Approved plan is superseded. Re-plan before applying.'
        if current_operation is not None and current_operation != req.operation:
            return None, 'Operation changed. Re-plan before applying.'
        if current_policy is not None and current_policy != req.validation_policy:
            return None, 'Validation policy changed. Re-plan before applying.'
        if _normalized_doc_id(current_path) != req.document_id:
            return None, 'Target document changed since planning. Re-plan before applying.'
        if canonical_config_digest(current_config) != req.config_digest:
            return None, 'Settings changed since planning. Re-plan before applying.'
        if check_disk_revision and req.document_revision:
            try:
                cur_rev = tx.Snapshot.read(current_path).digest.hex()
            except Exception as exc:
                return None, f'Could not verify document revision: {exc}'
            if cur_rev != req.document_revision:
                return None, 'Document changed on disk since planning. Re-plan before applying.'
        return plan, ''

MUTATING_BLOCKED_STATUSES = frozenset({
    dp.PROTECTION_DRM,
    dp.PROTECTION_UNKNOWN_ENCRYPTION,
    dp.PROTECTION_PASSWORD_PDF,
    dp.PROTECTION_ENCRYPTED_ARCHIVE,
    dp.PROTECTION_INCONCLUSIVE,
})


def _resolve_approved_ids(
    params: dict[str, Any],
    key: str,
    available_ids: list[str] | tuple[str, ...],
    *,
    reject_unknown: bool = True,
    label: str = 'proposal',
) -> tuple[list[str], bool]:
    """Resolve explicit vs omitted approval IDs without conflating [] with None.

    Returns (deduplicated_ids, is_explicit).
    """
    if key not in params or params[key] is None:
        return list(available_ids), False
    raw = params[key]
    if not isinstance(raw, (list, tuple, set)):
        raise ValueError(f'{key} must be a list of string IDs.')
    seen: set[str] = set()
    chosen: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ValueError(f'{key} entries must be strings.')
        if item not in seen:
            seen.add(item)
            chosen.append(item)
    if reject_unknown and chosen:
        avail_set = set(available_ids)
        unknown = [i for i in chosen if i not in avail_set]
        if unknown:
            raise tx.IntegrityError(f'Unknown or stale {label} ID(s): {unknown}')
    return chosen, True


@dataclass(frozen=True)
class OperationCapability:
    operation_id: str
    label: str
    supported_formats: frozenset[str]
    mutates_document: bool = True
    requires_optional_backend: bool = False
    supports_dry_run: bool = True
    allow_read_only_format: bool = False
    description: str = ''


@dataclass(frozen=True)
class CapabilityCheck:
    allowed: bool
    reason: str = ''
    requires_confirmation: bool = False
    protection: dp.ProtectionReport | None = None


@dataclass
class OperationContext:
    dry_run: bool = False
    backup: bool = True
    allow_signed_pdf: bool = False
    cancel_event: threading.Event | None = None
    progress_cb: Callable[[int, int, str], None] | None = None
    settings: dict[str, Any] = field(default_factory=dict)

    def is_cancelled(self) -> bool:
        return bool(self.cancel_event is not None and self.cancel_event.is_set())


@dataclass(frozen=True)
class ChangeItem:
    target: str
    summary: str
    old_value: Any = None
    new_value: Any = None
    kind: str = 'update'  # 'update' | 'remove' | 'add' | 'convert' | 'info'


@dataclass(frozen=True)
class OperationPlan:
    operation_id: str
    document_path: Path
    source_snapshot: tx.Snapshot | None
    changes: tuple[ChangeItem, ...]
    notes: tuple[str, ...] = ()
    requires_confirmation: bool = False
    payload: dict[str, Any] = field(default_factory=dict)
    reviewed_effects: tuple[Any, ...] = ()

    @property
    def is_noop(self) -> bool:
        return not self.changes


@dataclass(frozen=True)
class OperationResult:
    operation_id: str
    document_path: Path
    status: str  # 'applied' | 'dry_run' | 'noop' | 'skipped' | 'refused' | 'cancelled' | 'error'
    committed: bool
    summary: str
    backup_path: Path | None = None
    output_path: Path | None = None
    warnings: tuple[str, ...] = ()
    data: dict[str, Any] = field(default_factory=dict)


def _doc_path(doc_or_path: Any) -> Path:
    return Path(doc_or_path.path) if hasattr(doc_or_path, 'path') else Path(doc_or_path)


def _doc_format_id(doc_or_path: Any) -> str:
    caps = getattr(doc_or_path, 'capabilities', None)
    if caps is not None and getattr(caps, 'format_id', None):
        return str(caps.format_id).lower()
    p = _doc_path(doc_or_path)
    low = p.name.lower()
    for compound in ('.fb2.zip', '.fb2.gz', '.fb2.bz2', '.fb2.xz'):
        if low.endswith(compound):
            return 'fb2'
    ext = p.suffix.lower()
    return {
        '.epub': 'epub',
        '.pdf': 'pdf',
        '.fb2': 'fb2',
        '.fbz': 'fb2',
        '.cbz': 'cbz',
        '.cbt': 'cbt',
        '.cb7': 'cb7',
        '.cbr': 'cbr',
    }.get(ext, ext.lstrip('.') or 'unknown')


def check_document_capability(
    doc_or_path: Any,
    capability: OperationCapability,
    *,
    protection: dp.ProtectionReport | None = None,
    allow_signed_pdf: bool = False,
) -> CapabilityCheck:
    """Check whether an operation is supported and safe on a document or path."""
    fmt_id = _doc_format_id(doc_or_path)
    caps = getattr(doc_or_path, 'capabilities', None)
    if capability.supported_formats and fmt_id not in capability.supported_formats:
        return CapabilityCheck(False, f'{capability.label} is not supported for {fmt_id.upper()} documents.')

    if capability.mutates_document and not capability.allow_read_only_format:
        if caps is not None and getattr(caps, 'is_read_only', False):
            return CapabilityCheck(False, f'{fmt_id.upper()} is read-only; convert before modifying.')
        if fmt_id in ('cb7', 'cbr'):
            return CapabilityCheck(False, f'{fmt_id.upper()} is read-only; convert to CBZ or CBT first.')

    needs_backend = capability.requires_optional_backend or (
        fmt_id in ('cb7', 'cbr') and (caps is None or getattr(caps, 'requires_optional_backend', True))
    )
    if needs_backend:
        probe = archive_service.probe_optional_archive_backend()
        if probe.get('available') != '1':
            return CapabilityCheck(
                False,
                probe.get('note') or f'Optional libarchive backend unavailable for {fmt_id.upper()}.',
            )

    prot = protection if protection is not None else getattr(doc_or_path, 'protection', None)
    if prot is None:
        prot = dp.analyze_protection(doc_or_path)

    if capability.mutates_document:
        if prot.status in MUTATING_BLOCKED_STATUSES:
            return CapabilityCheck(False, prot.summary, protection=prot)
        if prot.status == dp.PROTECTION_SIGNED_PDF:
            if not allow_signed_pdf:
                return CapabilityCheck(
                    False,
                    'Digitally signed PDF requires explicit confirmation before modification.',
                    requires_confirmation=True,
                    protection=prot,
                )
            return CapabilityCheck(True, '', requires_confirmation=True, protection=prot)

    return CapabilityCheck(True, '', requires_confirmation=False, protection=prot)


class DocumentOperation(ABC):
    """Reusable, GUI-independent operation contract."""

    capability: OperationCapability

    def check_capability(
        self,
        doc_or_path: Any,
        *,
        protection: dp.ProtectionReport | None = None,
        allow_signed_pdf: bool = False,
    ) -> CapabilityCheck:
        return check_document_capability(
            doc_or_path,
            self.capability,
            protection=protection,
            allow_signed_pdf=allow_signed_pdf,
        )

    @abstractmethod
    def plan(
        self,
        doc_or_path: Any,
        params: dict[str, Any],
        ctx: OperationContext,
    ) -> OperationPlan:
        """Compute a revision-bound, side-effect-free OperationPlan."""

    @abstractmethod
    def apply(
        self,
        doc_or_path: Any,
        plan: OperationPlan,
        ctx: OperationContext,
    ) -> OperationResult:
        """Execute a previously planned operation, respecting dry_run, cancel, and snapshots."""


def _snapshot_for(doc_or_path: Any) -> tx.Snapshot | None:
    snap = getattr(doc_or_path, 'snapshot', None)
    if isinstance(snap, tx.Snapshot):
        return snap
    p = _doc_path(doc_or_path)
    if p.is_file():
        return tx.Snapshot.read(p)
    return None


def require_target(target: Path | str, expected: tx.Snapshot | None) -> tx.Snapshot:
    """Verify target exists as a regular file matching the exact expected Snapshot identity and digest."""
    if expected is None:
        raise tx.IntegrityError('Reviewed source snapshot is missing.')
    p = Path(target).resolve()
    actual = tx.Snapshot.read(p)
    if actual != expected:
        raise tx.IntegrityError('Target or revision does not match reviewed plan.')
    return actual


def _verify_plan_snapshot(plan: OperationPlan, target_path: Path | None = None) -> str | None:
    if plan.source_snapshot is None:
        return None
    try:
        if target_path is not None:
            if plan.document_path.resolve() != target_path.resolve():
                return 'Target document does not match reviewed plan.'
            require_target(target_path, plan.source_snapshot)
        else:
            plan.source_snapshot.verify()
        return None
    except (tx.ExternalChange, tx.IntegrityError, OSError) as exc:
        return str(exc)


class MetadataEditOperation(DocumentOperation):
    capability = OperationCapability(
        operation_id='metadata.edit',
        label='Metadata Edit',
        supported_formats=frozenset({'epub', 'pdf', 'fb2', 'cbz', 'cbt'}),
        mutates_document=True,
        description='Apply declarative metadata rules to supported document fields.',
    )

    def plan(self, doc: Any, params: dict[str, Any], ctx: OperationContext) -> OperationPlan:
        path = _doc_path(doc)
        if ctx.is_cancelled():
            return OperationPlan(self.capability.operation_id, path, _snapshot_for(doc), (), ('Cancelled.',))
        rules = list(params.get('rules') or [])
        caps = getattr(doc, 'capabilities', None)
        writable = set(getattr(caps, 'writable_fields', doc.fields.keys()))
        proposed = copy.deepcopy(doc.fields)
        notes: list[str] = []
        for rule in rules:
            field_name = rule.get('field')
            op_name = rule.get('op')
            target_field = 'author_sort' if op_name in ('swap_sort', 'gen_sort') else field_name
            if target_field not in writable:
                notes.append(f'Skipped unsupported field for this format: {target_field}')
                continue
            batch.apply_rule(proposed, rule, notes)
        changes = tuple(
            ChangeItem(
                target=k,
                summary=f'Update {k}',
                old_value=doc.fields.get(k),
                new_value=proposed.get(k),
                kind='update',
            )
            for k in proposed
            if proposed.get(k) != doc.fields.get(k)
        )
        return OperationPlan(
            operation_id=self.capability.operation_id,
            document_path=path,
            source_snapshot=_snapshot_for(doc),
            changes=changes,
            notes=tuple(notes),
            requires_confirmation=bool(getattr(doc, 'is_signed', False)),
            payload={'proposed_fields': proposed, 'commit': bool(params.get('commit', False))},
        )

    def apply(self, doc: Any, plan: OperationPlan, ctx: OperationContext) -> OperationResult:
        path = _doc_path(doc)
        if ctx.is_cancelled():
            return OperationResult(self.capability.operation_id, path, 'cancelled', False, 'Cancelled.')
        cap = self.check_capability(doc, allow_signed_pdf=ctx.allow_signed_pdf)
        if not cap.allowed:
            return OperationResult(self.capability.operation_id, path, 'refused', False, cap.reason)
        if plan.is_noop:
            return OperationResult(self.capability.operation_id, path, 'noop', False, 'No metadata changes proposed.')
        stale = _verify_plan_snapshot(plan, target_path=path)
        if stale:
            return OperationResult(self.capability.operation_id, path, 'refused', False, stale)
        if ctx.dry_run:
            return OperationResult(
                self.capability.operation_id,
                path,
                'dry_run',
                False,
                f'Would update {len(plan.changes)} field(s).',
                warnings=plan.notes,
            )
        proposed = plan.payload.get('proposed_fields')
        if not isinstance(proposed, dict):
            return OperationResult(self.capability.operation_id, path, 'error', False, 'Missing proposed fields.')
        for item in plan.changes:
            doc.fields[item.target] = copy.deepcopy(proposed[item.target])
        if plan.payload.get('commit', False):
            try:
                if getattr(doc, 'is_signed', False):
                    doc.save(backup=ctx.backup, allow_signed=ctx.allow_signed_pdf)
                else:
                    doc.save(backup=ctx.backup)
                last = getattr(doc, 'last_commit', None)
                return OperationResult(
                    self.capability.operation_id,
                    path,
                    'applied',
                    True,
                    f'Saved {len(plan.changes)} metadata field(s).',
                    backup_path=(last.backup if last else None),
                    warnings=plan.notes,
                )
            except Exception as exc:
                return OperationResult(self.capability.operation_id, path, 'error', False, str(exc))
        return OperationResult(
            self.capability.operation_id,
            path,
            'applied',
            False,
            f'Staged {len(plan.changes)} metadata field(s).',
            warnings=plan.notes,
        )


class AuthorSortOperation(DocumentOperation):
    capability = OperationCapability(
        operation_id='metadata.author_sort',
        label='Generate Author Sort',
        supported_formats=frozenset({'epub'}),
        mutates_document=True,
        description='Generate author_sort from authors using the requested name format.',
    )

    def plan(self, doc: Any, params: dict[str, Any], ctx: OperationContext) -> OperationPlan:
        path = _doc_path(doc)
        fmt = str(params.get('format') or 'Lastname, Firstname')
        authors = list(doc.fields.get('authors') or [])
        val, flagged = batch.generate_sort(authors, fmt)
        notes = tuple(f'Ambiguous author name skipped: {n}' for n in flagged)
        changes: tuple[ChangeItem, ...] = ()
        if val is not None and val != doc.fields.get('author_sort', ''):
            changes = (
                ChangeItem(
                    target='author_sort',
                    summary=f'Set author_sort ({fmt})',
                    old_value=doc.fields.get('author_sort', ''),
                    new_value=val,
                    kind='update',
                ),
            )
        return OperationPlan(
            operation_id=self.capability.operation_id,
            document_path=path,
            source_snapshot=_snapshot_for(doc),
            changes=changes,
            notes=notes,
            payload={'author_sort': val, 'commit': bool(params.get('commit', False))},
        )

    def apply(self, doc: Any, plan: OperationPlan, ctx: OperationContext) -> OperationResult:
        path = _doc_path(doc)
        if ctx.is_cancelled():
            return OperationResult(self.capability.operation_id, path, 'cancelled', False, 'Cancelled.')
        cap = self.check_capability(doc, allow_signed_pdf=ctx.allow_signed_pdf)
        if not cap.allowed:
            return OperationResult(self.capability.operation_id, path, 'refused', False, cap.reason)
        if plan.is_noop:
            return OperationResult(self.capability.operation_id, path, 'noop', False, 'Author sort unchanged.', warnings=plan.notes)
        stale = _verify_plan_snapshot(plan, target_path=path)
        if stale:
            return OperationResult(self.capability.operation_id, path, 'refused', False, stale)
        if ctx.dry_run:
            return OperationResult(self.capability.operation_id, path, 'dry_run', False, 'Would update author_sort.', warnings=plan.notes)
        doc.fields['author_sort'] = plan.payload['author_sort']
        if plan.payload.get('commit', False):
            doc.save(backup=ctx.backup)
            last = getattr(doc, 'last_commit', None)
            return OperationResult(
                self.capability.operation_id, path, 'applied', True, 'Updated and saved author_sort.',
                backup_path=(last.backup if last else None), warnings=plan.notes,
            )
        return OperationResult(self.capability.operation_id, path, 'applied', False, 'Staged author_sort.', warnings=plan.notes)


class TitleSortOperation(DocumentOperation):
    capability = OperationCapability(
        operation_id='metadata.title_sort',
        label='Generate Title Sort',
        supported_formats=frozenset({'epub'}),
        mutates_document=True,
        description='Generate language-aware title_sort from title.',
    )

    def plan(self, doc: Any, params: dict[str, Any], ctx: OperationContext) -> OperationPlan:
        path = _doc_path(doc)
        articles_map = params.get('articles_map') or ctx.settings.get('title_sort_articles')
        val = batch.generate_title_sort(
            doc.fields.get('title', ''),
            doc.fields.get('language', ''),
            articles_map=articles_map,
        )
        changes: tuple[ChangeItem, ...] = ()
        if val != doc.fields.get('title_sort', ''):
            changes = (
                ChangeItem(
                    target='title_sort',
                    summary='Update title_sort',
                    old_value=doc.fields.get('title_sort', ''),
                    new_value=val,
                    kind='update',
                ),
            )
        return OperationPlan(
            operation_id=self.capability.operation_id,
            document_path=path,
            source_snapshot=_snapshot_for(doc),
            changes=changes,
            payload={'title_sort': val, 'commit': bool(params.get('commit', False))},
        )

    def apply(self, doc: Any, plan: OperationPlan, ctx: OperationContext) -> OperationResult:
        path = _doc_path(doc)
        if ctx.is_cancelled():
            return OperationResult(self.capability.operation_id, path, 'cancelled', False, 'Cancelled.')
        cap = self.check_capability(doc, allow_signed_pdf=ctx.allow_signed_pdf)
        if not cap.allowed:
            return OperationResult(self.capability.operation_id, path, 'refused', False, cap.reason)
        if plan.is_noop:
            return OperationResult(self.capability.operation_id, path, 'noop', False, 'Title sort unchanged.')
        stale = _verify_plan_snapshot(plan, target_path=path)
        if stale:
            return OperationResult(self.capability.operation_id, path, 'refused', False, stale)
        if ctx.dry_run:
            return OperationResult(self.capability.operation_id, path, 'dry_run', False, 'Would update title_sort.')
        doc.fields['title_sort'] = plan.payload['title_sort']
        if plan.payload.get('commit', False):
            doc.save(backup=ctx.backup)
            last = getattr(doc, 'last_commit', None)
            return OperationResult(
                self.capability.operation_id, path, 'applied', True, 'Updated and saved title_sort.',
                backup_path=(last.backup if last else None),
            )
        return OperationResult(self.capability.operation_id, path, 'applied', False, 'Staged title_sort.')


class ProtectionAnalysisOperation(DocumentOperation):
    capability = OperationCapability(
        operation_id='analysis.protection',
        label='Document Protection Analysis',
        supported_formats=frozenset(),  # all formats
        mutates_document=False,
        supports_dry_run=True,
        allow_read_only_format=True,
        description='Inspect document protection status read-only.',
    )

    def plan(self, doc_or_path: Any, params: dict[str, Any], ctx: OperationContext) -> OperationPlan:
        path = _doc_path(doc_or_path)
        return OperationPlan(
            operation_id=self.capability.operation_id,
            document_path=path,
            source_snapshot=_snapshot_for(doc_or_path),
            changes=(ChangeItem(target=str(path), summary='Inspect protection status', kind='info'),),
        )

    def apply(self, doc_or_path: Any, plan: OperationPlan, ctx: OperationContext) -> OperationResult:
        path = _doc_path(doc_or_path)
        if ctx.is_cancelled():
            return OperationResult(self.capability.operation_id, path, 'cancelled', False, 'Cancelled.')
        report = dp.analyze_protection(doc_or_path)
        return OperationResult(
            operation_id=self.capability.operation_id,
            document_path=path,
            status=('dry_run' if ctx.dry_run else 'applied'),
            committed=False,
            summary=report.summary,
            data={'protection': report.to_dict()},
        )


class NativeValidationOperation(DocumentOperation):
    capability = OperationCapability(
        operation_id='validation.native',
        label='Native Document Audit',
        supported_formats=frozenset({'epub', 'fb2', 'cbz', 'cbt', 'cb7', 'cbr'}),
        mutates_document=False,
        supports_dry_run=True,
        allow_read_only_format=True,
        description='Run read-only native document validation.',
    )

    def plan(self, doc_or_path: Any, params: dict[str, Any], ctx: OperationContext) -> OperationPlan:
        path = _doc_path(doc_or_path)
        return OperationPlan(
            operation_id=self.capability.operation_id,
            document_path=path,
            source_snapshot=_snapshot_for(doc_or_path),
            changes=(ChangeItem(target=str(path), summary='Run Native Document Audit', kind='info'),),
            payload={
                'engine': str(params.get('engine') or 'native').strip().lower(),
                'epubcheck_jar': str(params.get('epubcheck_jar') or ''),
                'java_path': str(params.get('java_path') or 'java'),
            },
        )

    def apply(self, doc_or_path: Any, plan: OperationPlan, ctx: OperationContext) -> OperationResult:
        path = _doc_path(doc_or_path)
        if ctx.is_cancelled():
            return OperationResult(self.capability.operation_id, path, 'cancelled', False, 'Cancelled.')
        if ctx.dry_run:
            return OperationResult(self.capability.operation_id, path, 'dry_run', False, 'Would run Native Document Audit.')
        engine = str(plan.payload.get('engine') or 'native').strip().lower()
        if engine not in ('native', 'epubcheck', 'both'):
            return OperationResult(
                self.capability.operation_id, path, 'refused', False,
                f'Unknown validation engine: {engine!r}.',
            )
        report = native_validation.validate_documents(
            [doc_or_path],
            engine=engine,
            epubcheck_jar=plan.payload.get('epubcheck_jar', ''),
            java_path=plan.payload.get('java_path', 'java'),
            cancel_event=ctx.cancel_event,
        )
        expected = {'native', 'epubcheck'} if engine == 'both' else {engine}
        seen_engines = {o.engine for o in report.outcomes}
        issues: list[str] = []
        status = 'applied'
        if report.cancelled:
            status = 'cancelled'
        else:
            for o in report.outcomes:
                if o.cancelled:
                    status = 'cancelled'
                    issues.append(f'{o.engine}: cancelled')
                    break
                if o.status == 'unavailable':
                    issues.append(f'{o.engine}: unavailable')
                    if status == 'applied':
                        status = 'unavailable'
                elif o.status == 'unsupported':
                    issues.append(f'{o.engine}: unsupported')
                    if status == 'applied':
                        status = 'refused'
                elif not o.complete or o.status not in ('completed', 'completed_with_findings'):
                    issues.append(f'{o.engine}: {o.status}')
                    if status in ('applied', 'unavailable', 'refused'):
                        status = 'error'
            missing = sorted(expected - seen_engines)
            if missing and status != 'cancelled':
                issues.extend(f'{m}: not executed' for m in missing)
                if status == 'applied':
                    status = 'unavailable'
        totals = report.totals()
        if status == 'applied':
            summary = f'Validation complete: {totals["errors"]} error(s), {totals["warnings"]} warning(s).'
        elif status == 'cancelled':
            summary = f'Validation cancelled ({", ".join(issues) or engine}).'
        else:
            summary = (
                f'Validation did not complete ({", ".join(issues)}): '
                f'{totals["errors"]} error(s), {totals["warnings"]} warning(s).'
            )
        return OperationResult(
            self.capability.operation_id,
            path,
            status=status,
            committed=False,
            summary=summary,
            data={'report': report.to_dict()},
        )


class ArchiveConvertOperation(DocumentOperation):
    capability = OperationCapability(
        operation_id='archive.convert',
        label='Convert Archive',
        supported_formats=frozenset({'cbz', 'cbt', 'cb7', 'cbr'}),
        mutates_document=True,
        allow_read_only_format=True,
        description='Losslessly convert comic archive to CBZ or CBT with verified output.',
    )

    def plan(self, doc_or_path: Any, params: dict[str, Any], ctx: OperationContext) -> OperationPlan:
        src = _doc_path(doc_or_path)
        target_format = str(params.get('target_format') or 'cbz').lower().lstrip('.')
        dst = Path(params['destination']) if params.get('destination') else src.with_suffix(f'.{target_format}')
        return OperationPlan(
            operation_id=self.capability.operation_id,
            document_path=src,
            source_snapshot=_snapshot_for(doc_or_path),
            changes=(
                ChangeItem(
                    target=str(dst),
                    summary=f'Convert {src.name} -> {dst.name} ({target_format.upper()})',
                    old_value=str(src),
                    new_value=str(dst),
                    kind='convert',
                ),
            ),
            payload={
                'destination': dst,
                'target_format': target_format,
                'overwrite': bool(params.get('overwrite', False)),
            },
        )

    def apply(self, doc_or_path: Any, plan: OperationPlan, ctx: OperationContext) -> OperationResult:
        src = _doc_path(doc_or_path)
        if ctx.is_cancelled():
            return OperationResult(self.capability.operation_id, src, 'cancelled', False, 'Cancelled.')
        cap = self.check_capability(doc_or_path, allow_signed_pdf=ctx.allow_signed_pdf)
        if not cap.allowed:
            return OperationResult(self.capability.operation_id, src, 'refused', False, cap.reason)
        stale = _verify_plan_snapshot(plan, target_path=src)
        if stale:
            return OperationResult(self.capability.operation_id, src, 'refused', False, stale)
        dst: Path = plan.payload['destination']
        target_format: str = plan.payload['target_format']
        overwrite: bool = plan.payload['overwrite']
        if ctx.dry_run:
            return OperationResult(
                self.capability.operation_id,
                src,
                'dry_run',
                False,
                f'Would convert {src.name} to {dst.name}.',
                output_path=dst,
            )
        import sys as _sys
        _dprev = _sys.modules.get('document_preview')
        if _dprev is not None and hasattr(_dprev, 'DEFAULT_PREVIEW_MANAGER'):
            _dprev.DEFAULT_PREVIEW_MANAGER.close_for_path(src)
            _dprev.DEFAULT_PREVIEW_MANAGER.close_for_path(dst)
        try:
            res = archive_service.convert_archive(
                src,
                dst,
                target_format,
                overwrite=overwrite,
                backup=ctx.backup,
                cancel=(ctx.cancel_event.is_set if ctx.cancel_event is not None else None),
            )
            return OperationResult(
                self.capability.operation_id,
                src,
                'applied',
                res.committed,
                f'Converted {src.name} -> {res.destination.name}.',
                backup_path=res.backup_path,
                output_path=res.destination,
                warnings=((res.warning,) if res.warning else ()),
                data={'entry_count': res.entry_count, 'target_format': res.target_format},
            )
        except Exception as exc:
            return OperationResult(self.capability.operation_id, src, 'error', False, str(exc))


class OperationRegistry:
    """Registry of GUI-independent DocumentOperation instances."""

    def __init__(self) -> None:
        self._ops: dict[str, DocumentOperation] = {}

    def register(self, op: DocumentOperation) -> None:
        self._ops[op.capability.operation_id] = op

    def get(self, operation_id: str) -> DocumentOperation:
        if operation_id not in self._ops:
            raise KeyError(f'Unknown operation: {operation_id!r}')
        return self._ops[operation_id]

    def list_operations(self) -> tuple[OperationCapability, ...]:
        return tuple(op.capability for op in self._ops.values())

    def ids(self) -> tuple[str, ...]:
        return tuple(self._ops.keys())


class ContentSearchOperation(DocumentOperation):
    capability = OperationCapability(
        operation_id='content.search',
        label='Content Search',
        supported_formats=frozenset({'epub', 'fb2', 'cbz', 'cbt', 'cb7', 'cbr'}),
        mutates_document=False,
        supports_dry_run=True,
        allow_read_only_format=True,
        description='Search document text with exact Unicode NFC/casefold source-span mapping.',
    )

    def plan(self, doc_or_path: Any, params: dict[str, Any], ctx: OperationContext) -> OperationPlan:
        path = _doc_path(doc_or_path)
        query = str(params.get('query') or '')
        return OperationPlan(
            operation_id=self.capability.operation_id,
            document_path=path,
            source_snapshot=_snapshot_for(doc_or_path),
            changes=(ChangeItem(target=str(path), summary=f'Search for {query!r}', kind='info'),),
            payload={
                'query': query,
                'case_sensitive': bool(params.get('case_sensitive', False)),
                'whole_word': bool(params.get('whole_word', False)),
                'regex': bool(params.get('regex', False)),
            },
        )

    def apply(self, doc_or_path: Any, plan: OperationPlan, ctx: OperationContext) -> OperationResult:
        import content_search as csearch
        path = _doc_path(doc_or_path)
        if ctx.is_cancelled():
            return OperationResult(self.capability.operation_id, path, 'cancelled', False, 'Cancelled.')
        if ctx.dry_run:
            return OperationResult(self.capability.operation_id, path, 'dry_run', False, 'Would run content search.')
        opts = csearch.SearchOptions(
            case_sensitive=plan.payload['case_sensitive'],
            whole_word=plan.payload['whole_word'],
            regex=plan.payload['regex'],
        )
        rep = csearch.search_document(doc_or_path, plan.payload['query'], opts, cancel=ctx.is_cancelled)
        if rep.cancelled:
            return OperationResult(self.capability.operation_id, path, 'cancelled', False, 'Cancelled.', data={'report': rep.to_dict()})
        if rep.error:
            return OperationResult(self.capability.operation_id, path, 'error', False, rep.error, data={'report': rep.to_dict()})
        return OperationResult(
            self.capability.operation_id,
            path,
            'applied',
            False,
            f'Found {len(rep.matches)} match(es) across {rep.searched_entries} section(s).',
            data={'report': rep.to_dict()},
        )


class AppearanceOperation(DocumentOperation):
    capability = OperationCapability(
        operation_id='epub.appearance',
        label='EPUB Appearance',
        supported_formats=frozenset({'epub'}),
        mutates_document=True,
        description='Apply reversible EPUB reading appearance (Preview/Reader/Adaptive/Forced/Restore).',
    )

    def plan(self, doc_or_path: Any, params: dict[str, Any], ctx: OperationContext) -> OperationPlan:
        import appearance_service as appsvc
        path = _doc_path(doc_or_path)
        cfg = appsvc.build_config(
            mode=params.get('mode', 'preview'),
            theme=params.get('theme', 'light'),
            dark=params.get('dark', 'dark'),
            profile=params.get('profile', 'universal'),
            controls=params.get('controls'),
            typography=params.get('typography'),
        )
        planned = (
            appsvc.plan_appearance(path, cfg, journal_dir=params.get('journal_dir'), cancel=ctx.is_cancelled)
            if str(cfg.mode) != 'preview' else None
        )
        proposals = tuple(planned.plan.proposals) if planned else ()
        available_ids = [c.id for c in proposals]
        chosen, chosen_explicit = _resolve_approved_ids(
            params, 'chosen_ids', available_ids, reject_unknown=True, label='appearance proposal',
        )
        chosen_set = set(chosen)
        changes = tuple(
            ChangeItem(target=p.path, summary=p.explanation, old_value=p.before, new_value=p.after, kind='update')
            for p in proposals if p.id in chosen_set
        )
        req_ec = bool(params.get('require_epubcheck', False))
        has_jar_key = 'epubcheck_jar' in params
        raw_jar = str(params.get('epubcheck_jar') or '').strip()
        if req_ec and not raw_jar and not has_jar_key:
            raw_jar = str((ctx.settings or {}).get('epubcheck_jar') or '').strip()
        raw_java = str(params.get('java_path') or '').strip() or str((ctx.settings or {}).get('java_path') or 'java').strip() or 'java'
        return OperationPlan(
            operation_id=self.capability.operation_id,
            document_path=path,
            source_snapshot=(planned.source_snapshot if planned else _snapshot_for(doc_or_path)),
            changes=changes,
            payload={
                'config': cfg,
                'planned': planned,
                'chosen_ids': chosen,
                'chosen_explicit': chosen_explicit,
                'journal_dir': params.get('journal_dir'),
                'validate_native': bool(params.get('validate_native', True)),
                'require_epubcheck': req_ec,
                'epubcheck_jar': raw_jar,
                'java_path': raw_java,
            },
        )

    def apply(self, doc_or_path: Any, plan: OperationPlan, ctx: OperationContext) -> OperationResult:
        import appearance_service as appsvc
        import epub_appearance as ea
        import persistence as tx
        path = _doc_path(doc_or_path)
        if ctx.is_cancelled():
            return OperationResult(self.capability.operation_id, path, 'cancelled', False, 'Cancelled.')
        cfg = plan.payload['config']
        if str(cfg.mode) == 'preview':
            prev = appsvc.preview_appearance(path, cfg, cancel=ctx.is_cancelled)
            return OperationResult(
                self.capability.operation_id, path,
                ('dry_run' if ctx.dry_run else 'noop'), False,
                'Generated read-only preview (no document changes).',
                data={'preview': prev, 'read_only': True},
            )
        cap = self.check_capability(doc_or_path, allow_signed_pdf=ctx.allow_signed_pdf)
        if not cap.allowed:
            return OperationResult(self.capability.operation_id, path, 'refused', False, cap.reason)
        if plan.is_noop:
            msg = 'No appearance proposals selected.' if plan.payload.get('chosen_explicit') else 'No appearance proposals.'
            return OperationResult(self.capability.operation_id, path, 'noop', False, msg)
        stale = _verify_plan_snapshot(plan, target_path=path)
        if stale:
            return OperationResult(self.capability.operation_id, path, 'refused', False, stale)
        if ctx.dry_run:
            return OperationResult(
                self.capability.operation_id, path, 'dry_run', False,
                f'Would apply {len(plan.payload["chosen_ids"])} appearance proposal(s).',
            )
        try:
            res = appsvc.apply_appearance(
                plan.payload['planned'],
                plan.payload['chosen_ids'],
                backup=ctx.backup,
                validate_native=plan.payload.get('validate_native', True),
                epubcheck_jar=str(plan.payload.get('epubcheck_jar') or ''),
                java_path=str(plan.payload.get('java_path') or 'java'),
                require_epubcheck=bool(plan.payload.get('require_epubcheck', False)),
                expected_config=cfg,
                journal_dir=plan.payload.get('journal_dir'),
                cancel=ctx.is_cancelled,
            )
            return OperationResult(
                self.capability.operation_id, path, 'applied', res.committed,
                f'Applied appearance to {len(res.changed_paths)} resource(s).',
                backup_path=res.backup_path,
                warnings=((res.warning,) if res.warning else ()),
                data={
                    'changed_paths': list(res.changed_paths),
                    'journal_saved': res.journal_saved,
                    'journal': res.journal,
                },
            )
        except (ea.Refused, ea.Conflict, tx.IntegrityError) as exc:
            return OperationResult(self.capability.operation_id, path, 'refused', False, str(exc))
        except Exception as exc:
            return OperationResult(self.capability.operation_id, path, 'error', False, str(exc))


class FindReplaceOperation(DocumentOperation):
    capability = OperationCapability(
        operation_id='content.find_replace',
        label='Structured Find & Replace (EPUB)',
        supported_formats=frozenset({'epub'}),
        mutates_document=True,
        description='Structured XML Find & Replace preserving inline markup, anchors, and editorial protection.',
    )

    def plan(self, doc_or_path: Any, params: dict[str, Any], ctx: OperationContext) -> OperationPlan:
        import content_editor as cedit
        import content_search as csearch
        path = _doc_path(doc_or_path)
        query = str(params.get('query') or '')
        replacement = str(params.get('replacement') or '')
        opts = csearch.SearchOptions(
            case_sensitive=bool(params.get('case_sensitive', False)),
            whole_word=bool(params.get('whole_word', False)),
            regex=bool(params.get('regex', False)),
        )
        pol = cedit.EditorialProtectionPolicy(
            protect_copyright=bool(params.get('protect_copyright', True)),
            protect_attribution=bool(params.get('protect_attribution', True)),
            protect_publisher=bool(params.get('protect_publisher', True)),
            protect_legal=bool(params.get('protect_legal', True)),
        )
        edit_plan = cedit.plan_find_replace(path, query, replacement, opts, policy=pol)
        override_ed = bool(params.get('override_editorial', False))
        default_ids = [
            it.edit_id for it in edit_plan.items
            if not it.technical_block and (override_ed or not it.editorial_flags)
        ]
        all_ids = [it.edit_id for it in edit_plan.items]
        if 'approved_ids' not in params or params['approved_ids'] is None:
            chosen, chosen_explicit = default_ids, False
        else:
            chosen, chosen_explicit = _resolve_approved_ids(
                params, 'approved_ids', all_ids, reject_unknown=True, label='edit',
            )
        chosen_set = set(chosen)
        changes = tuple(
            ChangeItem(target=f'{it.entry}#{it.paragraph_id}', summary=f'{it.before!r} -> {it.after!r}',
                       old_value=it.before, new_value=it.after, kind='update')
            for it in edit_plan.items if it.edit_id in chosen_set
        )
        req_ec = bool(params.get('require_epubcheck', False))
        has_jar_key = 'epubcheck_jar' in params
        raw_jar = str(params.get('epubcheck_jar') or '').strip()
        if req_ec and not raw_jar and not has_jar_key:
            raw_jar = str((ctx.settings or {}).get('epubcheck_jar') or '').strip()
        raw_java = str(params.get('java_path') or '').strip() or str((ctx.settings or {}).get('java_path') or 'java').strip() or 'java'
        return OperationPlan(
            operation_id=self.capability.operation_id,
            document_path=path,
            source_snapshot=edit_plan.source_snapshot,
            changes=changes,
            payload={
                'edit_plan': edit_plan,
                'approved_ids': chosen,
                'approved_explicit': chosen_explicit,
                'override_editorial': override_ed,
                'validate_native': bool(params.get('validate_native', True)),
                'require_epubcheck': req_ec,
                'epubcheck_jar': raw_jar,
                'java_path': raw_java,
            },
        )

    def apply(self, doc_or_path: Any, plan: OperationPlan, ctx: OperationContext) -> OperationResult:
        import content_editor as cedit
        path = _doc_path(doc_or_path)
        if ctx.is_cancelled():
            return OperationResult(self.capability.operation_id, path, 'cancelled', False, 'Cancelled.')
        cap = self.check_capability(doc_or_path, allow_signed_pdf=ctx.allow_signed_pdf)
        if not cap.allowed:
            return OperationResult(self.capability.operation_id, path, 'refused', False, cap.reason)
        if plan.is_noop:
            return OperationResult(self.capability.operation_id, path, 'noop', False, 'No matching edits.')
        stale = _verify_plan_snapshot(plan, target_path=path)
        if stale:
            return OperationResult(self.capability.operation_id, path, 'refused', False, stale)
        if ctx.dry_run:
            return OperationResult(self.capability.operation_id, path, 'dry_run', False,
                                   f'Would apply {len(plan.payload["approved_ids"])} edit(s).')
        try:
            res = cedit.apply_content_edits(
                plan.payload['edit_plan'],
                plan.payload['approved_ids'],
                backup=ctx.backup,
                validate_native=plan.payload.get('validate_native', True),
                epubcheck_jar=str(plan.payload.get('epubcheck_jar') or ''),
                java_path=str(plan.payload.get('java_path') or 'java'),
                require_epubcheck=bool(plan.payload.get('require_epubcheck', False)),
                override_editorial=plan.payload.get('override_editorial', False),
                cancel=ctx.is_cancelled,
            )
            return OperationResult(
                self.capability.operation_id, path, 'applied', res.committed,
                f'Applied {res.applied_count} structured edit(s).',
                backup_path=res.backup_path,
                warnings=((res.warning,) if res.warning else ()),
                data={'changed_entries': list(res.changed_entries)},
            )
        except Exception as exc:
            return OperationResult(self.capability.operation_id, path, 'error', False, str(exc))


class ContentCleanupOperation(DocumentOperation):
    capability = OperationCapability(
        operation_id='content.cleanup',
        label='Content Cleanup (EPUB)',
        supported_formats=frozenset({'epub'}),
        mutates_document=True,
        description='Remove user-specified promotional domains, URLs, and phrases.',
    )

    def plan(self, doc_or_path: Any, params: dict[str, Any], ctx: OperationContext) -> OperationPlan:
        import content_cleanup as cc
        import epub_metadata as em
        path = _doc_path(doc_or_path)
        book = doc_or_path if isinstance(doc_or_path, em.Book) else em.Book(path)
        domains = params.get('domains') or []
        options = dict(params.get('options') or {})
        if params.get('promo_phrases'):
            options['promo_phrases'] = list(params['promo_phrases'])
        cfg = cc.make_scan_config(domains, options)
        findings = cc.scan_epub_content(book, domains, options)
        chosen, chosen_explicit = _resolve_approved_ids(
            params, 'approved_ids', [f.finding_id for f in findings],
            reject_unknown=True, label='cleanup finding',
        )
        chosen_set = set(chosen)
        changes = tuple(
            ChangeItem(target=f.location, summary=f'{f.kind}: {f.before[:80]}', old_value=f.before, new_value=f.after, kind='remove')
            for f in findings if f.finding_id in chosen_set
        )
        return OperationPlan(
            operation_id=self.capability.operation_id,
            document_path=path,
            source_snapshot=book.snapshot,
            changes=changes,
            payload={
                'domains': domains,
                'options': options,
                'approved_ids': chosen,
                'approved_explicit': chosen_explicit,
                'config': cfg,
            },
        )

    def apply(self, doc_or_path: Any, plan: OperationPlan, ctx: OperationContext) -> OperationResult:
        import content_cleanup as cc
        import epub_metadata as em
        path = _doc_path(doc_or_path)
        if ctx.is_cancelled():
            return OperationResult(self.capability.operation_id, path, 'cancelled', False, 'Cancelled.')
        cap = self.check_capability(doc_or_path, allow_signed_pdf=ctx.allow_signed_pdf)
        if not cap.allowed:
            return OperationResult(self.capability.operation_id, path, 'refused', False, cap.reason)
        if plan.is_noop:
            return OperationResult(self.capability.operation_id, path, 'noop', False, 'No cleanup findings.')
        stale = _verify_plan_snapshot(plan, target_path=path)
        if stale:
            return OperationResult(self.capability.operation_id, path, 'refused', False, stale)
        if ctx.dry_run:
            return OperationResult(self.capability.operation_id, path, 'dry_run', False,
                                   f'Would apply {len(plan.payload["approved_ids"])} cleanup finding(s).')
        try:
            book = doc_or_path if isinstance(doc_or_path, em.Book) else em.Book(path)
            res = cc.apply_content_cleanup(
                book, plan.payload['domains'], plan.payload['options'],
                plan.payload['approved_ids'], backup=ctx.backup, expected_config=plan.payload['config'],
            )
            return OperationResult(
                self.capability.operation_id, path, 'applied', bool(res.get('applied', 0) > 0),
                f'Applied {res.get("applied", 0)} cleanup finding(s).',
                backup_path=res.get('backup_path'),
            )
        except Exception as exc:
            return OperationResult(self.capability.operation_id, path, 'error', False, str(exc))


class EpubRepairOperation(DocumentOperation):
    capability = OperationCapability(
        operation_id='epub.repair',
        label='Conservative EPUB Repair',
        supported_formats=frozenset({'epub'}),
        mutates_document=True,
        description='Apply unambiguous diagnostic-driven EPUB structural repairs.',
    )

    def plan(self, doc_or_path: Any, params: dict[str, Any], ctx: OperationContext) -> OperationPlan:
        import epub_repair as erep
        path = _doc_path(doc_or_path)
        rplan = erep.plan_epub_repairs(path)
        chosen, chosen_explicit = _resolve_approved_ids(
            params, 'approved_ids', [p.repair_id for p in rplan.proposals],
            reject_unknown=True, label='repair',
        )
        chosen_set = set(chosen)
        changes = tuple(
            ChangeItem(target=p.target_entry, summary=p.description, old_value=p.before, new_value=p.after, kind='update')
            for p in rplan.proposals if p.repair_id in chosen_set
        )
        req_ec = bool(params.get('require_epubcheck', False))
        has_jar_key = 'epubcheck_jar' in params
        raw_jar = str(params.get('epubcheck_jar') or '').strip()
        if req_ec and not raw_jar and not has_jar_key:
            raw_jar = str((ctx.settings or {}).get('epubcheck_jar') or '').strip()
        raw_java = str(params.get('java_path') or '').strip() or str((ctx.settings or {}).get('java_path') or 'java').strip() or 'java'
        return OperationPlan(
            operation_id=self.capability.operation_id, document_path=path,
            source_snapshot=rplan.source_snapshot, changes=changes, notes=rplan.skipped_ambiguous,
            payload={
                'repair_plan': rplan,
                'approved_ids': chosen,
                'approved_explicit': chosen_explicit,
                'validate_native': bool(params.get('validate_native', True)),
                'require_epubcheck': req_ec,
                'epubcheck_jar': raw_jar,
                'java_path': raw_java,
            },
        )

    def apply(self, doc_or_path: Any, plan: OperationPlan, ctx: OperationContext) -> OperationResult:
        import epub_repair as erep
        path = _doc_path(doc_or_path)
        if ctx.is_cancelled():
            return OperationResult(self.capability.operation_id, path, 'cancelled', False, 'Cancelled.')
        cap = self.check_capability(doc_or_path, allow_signed_pdf=ctx.allow_signed_pdf)
        if not cap.allowed:
            return OperationResult(self.capability.operation_id, path, 'refused', False, cap.reason)
        if plan.is_noop:
            return OperationResult(self.capability.operation_id, path, 'noop', False, 'No unambiguous repairs proposed.')
        stale = _verify_plan_snapshot(plan, target_path=path)
        if stale:
            return OperationResult(self.capability.operation_id, path, 'refused', False, stale)
        if ctx.dry_run:
            return OperationResult(self.capability.operation_id, path, 'dry_run', False, f'Would apply {len(plan.payload["approved_ids"])} repair(s).')
        try:
            res = erep.apply_epub_repairs(
                plan.payload['repair_plan'], plan.payload['approved_ids'],
                backup=ctx.backup,
                validate_native=plan.payload.get('validate_native', True),
                epubcheck_jar=str(plan.payload.get('epubcheck_jar') or ''),
                java_path=str(plan.payload.get('java_path') or 'java'),
                require_epubcheck=bool(plan.payload.get('require_epubcheck', False)),
                cancel=ctx.is_cancelled,
            )
            return OperationResult(
                self.capability.operation_id, path, 'applied', res.committed,
                f'Applied {len(res.applied_ids)} repair(s) ({res.before_errors} -> {res.after_errors} errors).',
                backup_path=res.backup_path, warnings=((res.warning,) if res.warning else ()),
                data={'changed_entries': list(res.changed_entries)},
            )
        except Exception as exc:
            return OperationResult(self.capability.operation_id, path, 'error', False, str(exc))


class ImageOptimizeOperation(DocumentOperation):
    capability = OperationCapability(
        operation_id='epub.optimize_images',
        label='Optimize Images (EPUB)',
        supported_formats=frozenset({'epub'}),
        mutates_document=True,
        description='Optimize EPUB images (lossless, reader_compatible, modern/WebP, custom).',
    )

    def plan(self, doc_or_path: Any, params: dict[str, Any], ctx: OperationContext) -> OperationPlan:
        import image_optimizer as iopt
        raw_p = _doc_path(doc_or_path).absolute()
        path = raw_p.parent.resolve() / raw_p.name
        source = tx.Snapshot.read(path)
        norm_opts = iopt.normalize_optimize_options(
            mode=str(params.get('mode') or 'lossless'),
            quality=int(params.get('quality', 82)),
            max_dimension=params.get('max_dimension'),
            allow_webp=bool(params.get('allow_webp', False)),
            approve_lossy=bool(params.get('approve_lossy', False)),
        )
        rep = iopt.optimize_epub_images(
            path,
            expected_snapshot=source,
            mode=norm_opts['mode'],
            quality=norm_opts['quality'],
            max_dimension=norm_opts['max_dimension'],
            allow_webp=norm_opts['allow_webp'],
            approve_lossy=norm_opts['approve_lossy'],
            dry_run=True,
            cancel=ctx.is_cancelled,
        )
        def _fmt_item_summary(it: dict[str, Any]) -> str:
            base = f'{it["original_format"]}->{it["new_format"]}'
            kind = it.get('transformation') or ('lossy' if it.get('is_lossy') else 'lossless')
            if it.get('resized') and it.get('original_dimensions') and it.get('new_dimensions'):
                ow, oh = it['original_dimensions']
                nw, nh = it['new_dimensions']
                label = 'lossy/resized' if it.get('codec_lossy') else 'resized/lossy'
                return f'{base} ({ow}x{oh}->{nw}x{nh}, {label})'
            return f'{base} ({kind})'

        changes = tuple(
            ChangeItem(target=it['entry'], summary=_fmt_item_summary(it),
                       old_value=it['original_bytes'], new_value=it['proposed_bytes'], kind='update')
            for it in rep.items
        )
        return OperationPlan(
            operation_id=self.capability.operation_id, document_path=path,
            source_snapshot=source, changes=changes, notes=rep.warnings,
            reviewed_effects=rep.resource_keys,
            payload={
                'params': dict(params),
                'report': rep.to_dict(),
                'resource_keys': rep.resource_keys,
                'params_digest': canonical_config_digest(params),
            },
        )

    def apply(self, doc_or_path: Any, plan: OperationPlan, ctx: OperationContext) -> OperationResult:
        import image_optimizer as iopt
        raw_p = _doc_path(doc_or_path).absolute()
        path = raw_p.parent.resolve() / raw_p.name
        if ctx.is_cancelled():
            return OperationResult(self.capability.operation_id, path, 'cancelled', False, 'Cancelled.')
        cap = self.check_capability(doc_or_path, allow_signed_pdf=ctx.allow_signed_pdf)
        if not cap.allowed:
            return OperationResult(self.capability.operation_id, path, 'refused', False, cap.reason)
        if plan.is_noop:
            return OperationResult(self.capability.operation_id, path, 'noop', False, 'No beneficial image optimizations found.')
        stale = _verify_plan_snapshot(plan, target_path=path)
        if stale:
            return OperationResult(self.capability.operation_id, path, 'refused', False, stale)
        if ctx.dry_run:
            return OperationResult(self.capability.operation_id, path, 'dry_run', False,
                                   f'Would optimize {len(plan.changes)} image(s).', data={'report': plan.payload['report']})
        try:
            prm = plan.payload['params']
            if (
                plan.operation_id != self.capability.operation_id
                or plan.source_snapshot is None
                or plan.document_path.resolve() != path.resolve()
                or canonical_config_digest(prm) != plan.payload.get('params_digest')
            ):
                raise tx.IntegrityError('Wrong image operation, target, or settings.')
            norm_opts = iopt.normalize_optimize_options(
                mode=str(prm.get('mode') or 'lossless'),
                quality=int(prm.get('quality', 82)),
                max_dimension=prm.get('max_dimension'),
                allow_webp=bool(prm.get('allow_webp', False)),
                approve_lossy=bool(prm.get('approve_lossy', False)),
            )
            rep = iopt.optimize_epub_images(
                path,
                expected_snapshot=plan.source_snapshot,
                expected_options=norm_opts,
                expected_resources=(plan.reviewed_effects or plan.payload.get('resource_keys')),
                mode=norm_opts['mode'],
                quality=norm_opts['quality'],
                max_dimension=norm_opts['max_dimension'],
                allow_webp=norm_opts['allow_webp'],
                approve_lossy=norm_opts['approve_lossy'],
                dry_run=False,
                backup=ctx.backup,
                cancel=ctx.is_cancelled,
            )
            item_warns: list[str] = list(rep.warnings)
            for it in rep.items:
                for w in (it.get('warnings') or ()):
                    entry_w = f'{it["entry"]}: {w}'
                    if entry_w not in item_warns:
                        item_warns.append(entry_w)
            resized_n = sum(1 for it in rep.items if it.get('resized'))
            lossy_n = sum(1 for it in rep.items if it.get('is_lossy'))
            qualifiers: list[str] = []
            if resized_n:
                qualifiers.append(f'{resized_n} resized/lossy')
            elif lossy_n:
                qualifiers.append(f'{lossy_n} lossy')
            else:
                qualifiers.append('lossless')
            return OperationResult(
                self.capability.operation_id, path, 'applied', rep.committed,
                f'Optimized {rep.changed_count} image(s) ({", ".join(qualifiers)}), saved {rep.bytes_saved} bytes.',
                backup_path=(Path(rep.backup_path) if rep.backup_path else None),
                warnings=tuple(item_warns), data={'report': rep.to_dict()},
            )
        except tx.IntegrityError as exc:
            return OperationResult(self.capability.operation_id, path, 'refused', False, str(exc))
        except Exception as exc:
            return OperationResult(self.capability.operation_id, path, 'error', False, str(exc))


class EpubModernizeOperation(DocumentOperation):
    capability = OperationCapability(
        operation_id='epub.modernize',
        label='Modernize EPUB 2 to EPUB 3',
        supported_formats=frozenset({'epub'}),
        mutates_document=True,
        description='Conservative semantic EPUB 2 to EPUB 3 migration retaining toc.ncx.',
    )

    def plan(self, doc_or_path: Any, params: dict[str, Any], ctx: OperationContext) -> OperationPlan:
        import epub_modernizer as emod
        path = _doc_path(doc_or_path)
        mplan = emod.evaluate_epub2_modernization(path)
        changes = tuple(ChangeItem(target=path.name, summary=c, kind='update') for c in mplan.changes) if mplan.eligible else ()
        req_ec = bool(params.get('require_epubcheck', False))
        has_jar_key = 'epubcheck_jar' in params
        raw_jar = str(params.get('epubcheck_jar') or '').strip()
        if req_ec and not raw_jar and not has_jar_key:
            raw_jar = str((ctx.settings or {}).get('epubcheck_jar') or '').strip()
        raw_java = str(params.get('java_path') or '').strip() or str((ctx.settings or {}).get('java_path') or 'java').strip() or 'java'
        return OperationPlan(
            operation_id=self.capability.operation_id, document_path=path,
            source_snapshot=mplan.source_snapshot, changes=changes, notes=mplan.warnings,
            payload={
                'mod_plan': mplan,
                'validate_native': bool(params.get('validate_native', True)),
                'require_epubcheck': req_ec,
                'epubcheck_jar': raw_jar,
                'java_path': raw_java,
                'reject_new_errors': bool(params.get('reject_new_errors', True)),
            },
        )

    def apply(self, doc_or_path: Any, plan: OperationPlan, ctx: OperationContext) -> OperationResult:
        import epub_modernizer as emod
        path = _doc_path(doc_or_path)
        if ctx.is_cancelled():
            return OperationResult(self.capability.operation_id, path, 'cancelled', False, 'Cancelled.')
        cap = self.check_capability(doc_or_path, allow_signed_pdf=ctx.allow_signed_pdf)
        if not cap.allowed:
            return OperationResult(self.capability.operation_id, path, 'refused', False, cap.reason)
        mplan = plan.payload['mod_plan']
        if not mplan.eligible:
            return OperationResult(self.capability.operation_id, path, 'skipped', False, mplan.reason)
        stale = _verify_plan_snapshot(plan, target_path=path)
        if stale:
            return OperationResult(self.capability.operation_id, path, 'refused', False, stale)
        if ctx.dry_run:
            return OperationResult(self.capability.operation_id, path, 'dry_run', False, 'Would modernize EPUB 2 to EPUB 3.')
        try:
            res = emod.modernize_epub2_to_epub3(
                mplan,
                backup=ctx.backup,
                validate_native=bool(plan.payload.get('validate_native', True)),
                epubcheck_jar=str(plan.payload.get('epubcheck_jar') or ''),
                java_path=str(plan.payload.get('java_path') or 'java'),
                reject_new_errors=bool(plan.payload.get('reject_new_errors', True)),
                require_epubcheck=bool(plan.payload.get('require_epubcheck', False)),
                cancel=ctx.is_cancelled,
            )
            return OperationResult(
                self.capability.operation_id, path, 'applied', res.committed,
                f'Modernized to EPUB 3 (added {res.nav_entry}).',
                backup_path=res.backup_path, warnings=((res.warning,) if res.warning else ()),
            )
        except Exception as exc:
            return OperationResult(self.capability.operation_id, path, 'error', False, str(exc))


class MetadataNormalizeOperation(DocumentOperation):
    capability = OperationCapability(
        operation_id='metadata.normalize',
        label='Normalize Metadata',
        supported_formats=frozenset({'epub', 'pdf', 'fb2', 'cbz', 'cbt'}),
        mutates_document=True,
        description='Run Metadata Normalizer proposals and stage/commit approved updates.',
    )

    def plan(self, doc_or_path: Any, params: dict[str, Any], ctx: OperationContext) -> OperationPlan:
        import documents
        import normalization as nm
        path = _doc_path(doc_or_path)
        doc = doc_or_path if hasattr(doc_or_path, 'fields') else documents.open_document(path)
        profile_name = str(params.get('profile') or 'standard')
        norm_plan = nm.analyze_book(doc, ctx.settings or None, profile_name=profile_name)
        chosen, chosen_explicit = _resolve_approved_ids(
            params, 'approved_ids', [p.id for p in norm_plan.proposals],
            reject_unknown=True, label='normalization proposal',
        )
        chosen_set = set(chosen)
        changes = tuple(
            ChangeItem(target='.'.join(str(x) for x in p.field) if isinstance(p.field, tuple) else str(p.field),
                       summary=p.explanation, old_value=p.original, new_value=p.proposed, kind='update')
            for p in norm_plan.proposals if p.id in chosen_set
        )
        return OperationPlan(
            operation_id=self.capability.operation_id, document_path=path,
            source_snapshot=_snapshot_for(doc), changes=changes,
            payload={
                'norm_plan': norm_plan,
                'approved_ids': chosen,
                'approved_explicit': chosen_explicit,
                'commit': bool(params.get('commit', False)),
            },
        )

    def apply(self, doc_or_path: Any, plan: OperationPlan, ctx: OperationContext) -> OperationResult:
        import documents
        import normalization as nm
        path = _doc_path(doc_or_path)
        if ctx.is_cancelled():
            return OperationResult(self.capability.operation_id, path, 'cancelled', False, 'Cancelled.')
        cap = self.check_capability(doc_or_path, allow_signed_pdf=ctx.allow_signed_pdf)
        if not cap.allowed:
            return OperationResult(self.capability.operation_id, path, 'refused', False, cap.reason)
        if plan.is_noop:
            return OperationResult(self.capability.operation_id, path, 'noop', False, 'No normalization proposals.')
        stale = _verify_plan_snapshot(plan, target_path=path)
        if stale:
            return OperationResult(self.capability.operation_id, path, 'refused', False, stale)
        if ctx.dry_run:
            return OperationResult(self.capability.operation_id, path, 'dry_run', False,
                                   f'Would apply {len(plan.payload["approved_ids"])} normalization proposal(s).')
        try:
            doc = doc_or_path if hasattr(doc_or_path, 'fields') else documents.open_document(path)
            nm.apply_approved_proposals(
                doc, plan.payload['norm_plan'], plan.payload['approved_ids'],
                reviewed=bool(plan.payload.get('reviewed', True)),
            )
            if plan.payload.get('commit', False):
                if getattr(doc, 'is_signed', False):
                    doc.save(backup=ctx.backup, allow_signed=ctx.allow_signed_pdf)
                else:
                    doc.save(backup=ctx.backup)
                last = getattr(doc, 'last_commit', None)
                return OperationResult(
                    self.capability.operation_id, path, 'applied', True,
                    f'Normalized and saved {len(plan.payload["approved_ids"])} field(s).',
                    backup_path=(last.backup if last else None),
                )
            return OperationResult(
                self.capability.operation_id, path, 'applied', False,
                f'Staged {len(plan.payload["approved_ids"])} normalization proposal(s).',
            )
        except Exception as exc:
            return OperationResult(self.capability.operation_id, path, 'error', False, str(exc))


class FileRenameOperation(DocumentOperation):
    capability = OperationCapability(
        operation_id='file.rename',
        label='Rename File (Template)',
        supported_formats=frozenset({'epub', 'pdf', 'fb2', 'cbz', 'cbt', 'cb7', 'cbr'}),
        mutates_document=True,
        allow_read_only_format=True,
        description='Atomically rename file using metadata template without overwriting existing files.',
    )

    def plan(self, doc_or_path: Any, params: dict[str, Any], ctx: OperationContext) -> OperationPlan:
        import documents
        import renamer
        path = _doc_path(doc_or_path)
        doc = doc_or_path if hasattr(doc_or_path, 'fields') else documents.open_document(path)
        template = str(params.get('template') or '{author} - {title}')
        space_mode = str(params.get('space_mode') or 'keep')
        rp = renamer.preview_renames([doc], template, collision_policy='skip', space_mode=space_mode)[0]
        changes = ()
        if rp.status == 'rename':
            changes = (ChangeItem(target=str(rp.new_path), summary=f'{rp.old_path.name} -> {rp.new_path.name}',
                                  old_value=str(rp.old_path), new_value=str(rp.new_path), kind='update'),)
        return OperationPlan(
            operation_id=self.capability.operation_id, document_path=path,
            source_snapshot=_snapshot_for(doc), changes=changes,
            notes=((rp.reason,) if rp.reason else ()),
            payload={'rename_plan': rp, 'status': rp.status},
        )

    def apply(self, doc_or_path: Any, plan: OperationPlan, ctx: OperationContext) -> OperationResult:
        import renamer
        path = _doc_path(doc_or_path)
        if ctx.is_cancelled():
            return OperationResult(self.capability.operation_id, path, 'cancelled', False, 'Cancelled.')
        if plan.payload.get('status') == 'unchanged' or plan.is_noop:
            return OperationResult(self.capability.operation_id, path, 'noop', False,
                                   plan.notes[0] if plan.notes else 'Filename unchanged.')
        stale = _verify_plan_snapshot(plan, target_path=path)
        if stale:
            return OperationResult(self.capability.operation_id, path, 'refused', False, stale)
        rp = plan.payload['rename_plan']
        if ctx.dry_run:
            return OperationResult(self.capability.operation_id, path, 'dry_run', False,
                                   f'Would rename {rp.old_path.name} -> {rp.new_path.name}.', output_path=rp.new_path)
        import sys as _sys
        _dprev = _sys.modules.get('document_preview')
        if _dprev is not None and hasattr(_dprev, 'DEFAULT_PREVIEW_MANAGER'):
            _dprev.DEFAULT_PREVIEW_MANAGER.close_for_path(path)
        try:
            renamed, skipped, failed = renamer.execute_renames([rp])
            if renamed:
                return OperationResult(
                    self.capability.operation_id, path, 'applied', True,
                    f'Renamed {rp.old_path.name} -> {rp.new_path.name}.', output_path=rp.new_path,
                )
            if skipped:
                return OperationResult(self.capability.operation_id, path, 'skipped', False, skipped[0][1])
            msg = failed[0][1] if failed else 'Rename failed.'
            return OperationResult(self.capability.operation_id, path, 'error', False, msg)
        except Exception as exc:
            return OperationResult(self.capability.operation_id, path, 'error', False, str(exc))


DEFAULT_OPERATION_REGISTRY = OperationRegistry()
for _op in (
    MetadataEditOperation(),
    MetadataNormalizeOperation(),
    AuthorSortOperation(),
    TitleSortOperation(),
    ProtectionAnalysisOperation(),
    NativeValidationOperation(),
    ContentSearchOperation(),
    ContentCleanupOperation(),
    FindReplaceOperation(),
    AppearanceOperation(),
    EpubRepairOperation(),
    ImageOptimizeOperation(),
    EpubModernizeOperation(),
    FileRenameOperation(),
    ArchiveConvertOperation(),
):
    DEFAULT_OPERATION_REGISTRY.register(_op)
