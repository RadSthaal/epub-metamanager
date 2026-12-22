#!/usr/bin/env python3
"""Deterministic, cross-platform source tree identity & manifest generator.

Produces reproducible source provenance across Windows checkouts (CRLF),
Linux/macOS checkouts (LF), exported review ZIP archives, and patch-applied trees.

Always distinguishes:
  - ``canonical_source_digest`` / ``canonical_python_digest``: LF-normalized text
    files (binary files hashed raw), sorted by UTF-8 POSIX relative path string.
    Reproducible identically across Windows, Linux, review ZIP, and patched trees.
  - ``raw_tree_digest`` / ``raw_python_digest``: exact raw on-disk bytes, sorted by
    UTF-8 POSIX relative path string (sensitive to CRLF vs LF checkout settings).

Never use a canonical source digest as a substitute for raw distribution archive
SHA-256 checksums.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

ALGORITHM_VERSION = "1.0"

EXCLUDED_DIRS = frozenset({
    ".git",
    ".venv",
    ".venv_qa",
    ".dev_tmp",
    ".epubcheck_reports",
    ".vt_reports",
    ".tools",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "__pycache__",
    "build",
    "dist",
    "release",
})

EXCLUDED_FILE_SUFFIXES = (
    ".pyc",
    ".pyo",
    ".zip",
    ".tar",
    ".gz",
    ".7z",
    ".rar",
    ".patch",
    ".sha256",
    ".bak",
    ".log",
    ".db",
    ".sqlite",
    ".epub",
    ".pdf",
    ".fb2",
    ".fbz",
    ".cbz",
    ".cbt",
    ".cbr",
    ".cb7",
    ".mobi",
    ".azw3",
)

EXCLUDED_BASENAMES = frozenset({
    "settings.json",
    "credentials.json",
    "credentials.enc",
    "metadata_cache.db",
    ".epub-metamanager.lock",
    ".env",
    ".DS_Store",
    "Thumbs.db",
    "VERSION_INFO.json",
    "AUDIT_INSTRUCTIONS.md",
})

TEXT_EXTENSIONS = frozenset({
    ".py", ".pyi", ".md", ".txt", ".json", ".yml", ".yaml", ".toml", ".cfg", ".ini",
    ".spec", ".sh", ".bat", ".ps1", ".gitignore", ".gitattributes", ".csv", ".xml",
    ".xsd", ".html", ".xhtml", ".css", ".svg",
})

TEXT_BASENAMES = frozenset({
    "LICENSE", "README", "CHANGELOG", "NOTICE", ".gitignore", ".gitattributes",
})


def _is_text_file(rel_posix: str, raw: bytes) -> bool:
    if b"\x00" in raw:
        return False
    name = Path(rel_posix).name
    suf = Path(rel_posix).suffix.lower()
    if suf in TEXT_EXTENSIONS or name in TEXT_BASENAMES:
        return True
    try:
        raw.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def _canonicalize_bytes(rel_posix: str, raw: bytes) -> tuple[bytes, bool]:
    is_text = _is_text_file(rel_posix, raw)
    if not is_text:
        return raw, False
    return raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n"), True


def iter_source_files(root: Path, *, py_only: bool = False) -> list[tuple[str, Path]]:
    """Return deterministically sorted ``(posix_relpath, abs_path)`` pairs."""
    root = Path(root).resolve()
    found: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in EXCLUDED_DIRS
            and (d == ".github" or not d.startswith("."))
            and not d.endswith(".egg-info")
        )
        for fn in sorted(filenames):
            if fn in EXCLUDED_BASENAMES:
                continue
            low = fn.lower()
            if any(low.endswith(sfx) for sfx in EXCLUDED_FILE_SUFFIXES):
                continue
            if py_only and not low.endswith(".py"):
                continue
            p = Path(dirpath) / fn
            if not p.is_file():
                continue
            rel = p.relative_to(root).as_posix()
            found.append((rel, p))
    found.sort(key=lambda item: item[0].encode("utf-8"))
    return found


def compute_source_identity(root: Path, *, include_files: bool = True) -> dict[str, Any]:
    """Compute raw + canonical source digests and ordered per-file manifest."""
    root = Path(root).resolve()
    all_entries = iter_source_files(root, py_only=False)

    h_raw_all = hashlib.sha256()
    h_can_all = hashlib.sha256()
    h_raw_py = hashlib.sha256()
    h_can_py = hashlib.sha256()
    py_count = 0
    manifest_files: list[dict[str, Any]] = []

    for rel, path in all_entries:
        raw = path.read_bytes()
        can, is_text = _canonicalize_bytes(rel, raw)
        rel_b = rel.encode("utf-8")

        h_raw_all.update(rel_b + b"\x00" + raw + b"\x00")
        h_can_all.update(rel_b + b"\x00" + can + b"\x00")

        if rel.lower().endswith(".py"):
            py_count += 1
            h_raw_py.update(rel_b + b"\x00" + raw + b"\x00")
            h_can_py.update(rel_b + b"\x00" + can + b"\x00")

        if include_files:
            manifest_files.append({
                "path": rel,
                "size": len(raw),
                "is_text": is_text,
                "raw_sha256": hashlib.sha256(raw).hexdigest(),
                "canonical_sha256": hashlib.sha256(can).hexdigest(),
            })

    git_commit = ""
    git_clean: bool | None = None
    if (root / ".git").exists():
        try:
            cp = subprocess.run(
                ["git", "-C", str(root), "rev-parse", "HEAD"],
                capture_output=True, text=True, timeout=10,
            )
            if cp.returncode == 0:
                git_commit = cp.stdout.strip()
            st = subprocess.run(
                ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"],
                capture_output=True, text=True, timeout=10,
            )
            if st.returncode == 0:
                git_clean = (st.stdout.strip() == "")
        except Exception:
            pass

    result: dict[str, Any] = {
        "algorithm_version": ALGORITHM_VERSION,
        "git_commit": git_commit or None,
        "git_tracked_worktree_clean": git_clean,
        "file_count": len(all_entries),
        "python_file_count": py_count,
        "canonical_source_digest": h_can_all.hexdigest(),
        "raw_tree_digest": h_raw_all.hexdigest(),
        "canonical_python_digest": h_can_py.hexdigest(),
        "raw_python_digest": h_raw_py.hexdigest(),
        "inclusion_rules": [
            "All regular files under repository root except excluded directories, basenames, and artifact suffixes.",
            "Relative paths normalized to UTF-8 POSIX forward slashes and sorted by UTF-8 byte order.",
            "Canonical digests normalize CRLF and lone CR to LF for text files; binary files are hashed verbatim.",
        ],
        "exclusion_rules": {
            "directories": sorted(EXCLUDED_DIRS),
            "file_suffixes": list(EXCLUDED_FILE_SUFFIXES),
            "basenames": sorted(EXCLUDED_BASENAMES),
        },
    }
    if include_files:
        result["files"] = manifest_files
    return result


def main() -> None:
    ap = argparse.ArgumentParser(description="Compute reproducible source identity & per-file SHA-256 manifest.")
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    ap.add_argument("--output", type=Path, default=None, help="Optional JSON path to write full manifest.")
    ap.add_argument("--no-files", action="store_true", help="Omit per-file array when printing to stdout.")
    args = ap.parse_args()
    ident = compute_source_identity(args.root, include_files=(not args.no_files or args.output is not None))
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(ident, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    summary = {k: v for k, v in ident.items() if k != "files" or not args.no_files}
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
