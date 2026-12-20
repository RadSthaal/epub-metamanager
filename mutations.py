"""Adapter between mutable editor models and single-file transactions."""

from __future__ import annotations

import copy
import hashlib
from functools import wraps

import persistence as tx


def tracked_load(load):
    """Do not publish partial refresh state or bind a parse to a different file."""

    @wraps(load)
    def tracked(book):
        fresh = copy.copy(book)
        start = book.path.stat()
        load(fresh)
        snapshot = tx.Snapshot.read(book.path)
        if snapshot.identity != tx._identity(start):
            raise tx.ExternalChange("File changed on disk while loading")
        fresh.snapshot = snapshot
        fresh.needs_reload = False
        book.__dict__.update(fresh.__dict__)

    return tracked


def approval(book):
    if book.needs_reload:
        raise tx.IntegrityError(
            "Already committed. Reload from disk before editing again."
        )
    if book.path != book.snapshot.path:
        raise tx.ExternalChange("Document path changed. Reload first.")
    caps = getattr(book, "capabilities", None)
    changes = []
    for key, value in book.fields.items():
        if key not in book.orig or (
            value != book.orig[key] and caps and key not in caps.writable_fields
        ):
            raise tx.IntegrityError(f"Unsupported field for this document: {key}")
        if value != book.orig[key]:
            changes.append((key, tuple(value) if isinstance(value, list) else value))
    if book.cover_new is not None:
        if caps and not caps.supports_cover_replace:
            raise tx.IntegrityError("Cover replacement is unsupported")
        changes.append(("@cover", hashlib.sha256(book.cover_new).hexdigest()))
    if book.strip:
        if caps and not caps.supports_unknown_strip:
            raise tx.IntegrityError("Removing unknown metadata is unsupported")
        changes.append(("@strip", "yes"))
    return tx.Approval(book.snapshot, "save", tuple(changes))


def freeze(book):
    draft = copy.copy(book)
    draft.fields = copy.deepcopy(book.fields)
    draft.orig = copy.deepcopy(book.orig)
    if book.cover_new is not None:
        draft.cover_new = bytes(book.cover_new)
    return draft


def apply(book, plan, write, validate, check, backup):
    from documents import document_extension

    result = tx.commit(
        plan,
        write,
        validate,
        backup=backup,
        check=check,
        refresh=book.load,
        suffix=document_extension(book.path),
    )
    book.last_commit = result
    book.needs_reload = not result.refreshed
    return result


def save(book, backup, approved=None):
    """Explicit Save approves the staged values unless a prior review is supplied."""
    draft = freeze(book)
    plan = approval(draft)
    if approved is not None and approved != plan:
        raise tx.IntegrityError("Reviewed edits changed. Review again before saving.")
    if not plan.changes:
        return False

    def current():
        if approval(book) != plan or book.orig != draft.orig:
            raise tx.IntegrityError(
                "Staged changes changed during save. Please review again."
            )

    def validate(tmp):
        # Admission through the real handler, including suffix-specific container checks.
        reopened = type(book)(tmp)
        if hasattr(draft, "_verify_fields"):
            draft._verify_fields(reopened)

    apply(book, plan, draft._write_candidate, validate, current, backup)
    return True
