"""Cross-platform GUI, visual, diagnostics, and HTTPS verification harness (public-safe evidence)."""
from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import html
import io
import json
import os
import platform
import posixpath
import re
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

STATUS_PASS = 'PASSED'
STATUS_FAIL = 'FAILED'
STATUS_UNAVAILABLE = 'UNAVAILABLE'

CAPTURE_SCOPE_WINDOW_ONLY = 'window-only'
CAPTURE_SCOPE_WINDOW_AND_FULLSCREEN = 'window-and-fullscreen'
ALLOW_FULLSCREEN_ENV = 'EPUB_MM_ALLOW_FULLSCREEN_CAPTURE'
VISUAL_REVIEW_REQUIRED = 'HUMAN_REVIEW_REQUIRED'
VISUAL_REVIEW_NOT_CAPTURED = 'NOT_CAPTURED'
REPRESENTATIVE_MENUS = ('File', 'Metadata', 'Document', 'Batch', 'Help')


# ---------------------------------------------------------------------------
# Public-safe sanitization & archive helpers
# ---------------------------------------------------------------------------

def sanitize_public_text(text: str, *, extra_paths=()) -> str:
    """Redact secrets and replace local workspace/home/temp paths before writing public evidence."""
    out = str(text or '')
    replacements = []
    for label, raw in extra_paths:
        if raw:
            p = str(raw)
            replacements.append((p, label))
            replacements.append((p.replace('\\', '/'), label))
            replacements.append((p.replace('/', '\\'), label))
    for label, raw in (
        ('<WORKSPACE>', ROOT),
        ('<HOME>', Path.home()),
        ('<TEMP>', tempfile.gettempdir()),
    ):
        p = str(raw)
        if p and len(p) >= 4:
            replacements.append((p, label))
            replacements.append((p.replace('\\', '/'), label))
            replacements.append((p.replace('/', '\\'), label))
    # Longest paths first so nested folders substitute cleanly.
    for target, label in sorted(set(replacements), key=lambda kv: len(kv[0]), reverse=True):
        out = out.replace(target, label)
    out = re.sub(r'[A-Za-z]:\\Users\\[^\\\s\'"]+', r'<HOME>', out)
    out = re.sub(r'/Users/[^/\s\'"]+', r'<HOME>', out)
    out = re.sub(r'/home/[^/\s\'"]+', r'<HOME>', out)
    try:
        from credentials import redact_secrets
        return redact_secrets(out)
    except Exception:
        # Stdlib-only fallback so minimal CI jobs without third-party cryptography still redact secrets.
        out = re.sub(r'(?i)(authorization\s*:\s*bearer\s+)\S+', r'\1[REDACTED]', out)
        out = re.sub(r'(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}', r'\1[REDACTED]', out)
        out = re.sub(r'\bAIza[0-9A-Za-z_-]{16,}\b', '[REDACTED]', out)
        out = re.sub(r'(?i)([?&](?:key|api_key|token|access_token)=)[^&\s\'"]+', r'\1[REDACTED]', out)
        out = re.sub(r'(?i)\b((?:api_?key|token|secret|password)\s*[=:]\s*)[^\s,&\'"]+', r'\1[REDACTED]', out)
        return out


def parse_sha256sums(path: Path) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for line in path.read_text('utf-8', errors='replace').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        parts = line.split(None, 1)
        if len(parts) == 2 and re.fullmatch(r'[0-9a-fA-F]{64}', parts[0]):
            fname = parts[1].lstrip('*').strip()
            mapping[Path(fname).name] = parts[0].lower()
    return mapping


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest().lower()


def _normalize_member_rel_posix(member_name: str) -> PurePosixPath:
    """Validate and normalize an archive member path to a safe relative PurePosixPath."""
    raw = str(member_name or '')
    if not raw or '\x00' in raw:
        raise ValueError(f'Refusing empty or NUL-containing archive entry: {member_name!r}')
    norm = raw.replace('\\', '/')
    if norm.startswith('/') or re.match(r'^[A-Za-z]:', norm):
        raise ValueError(f'Refusing absolute archive entry: {member_name}')
    # Strip trailing slash for directory entries, then normalize '.' segments.
    stripped = norm.rstrip('/')
    if not stripped or stripped == '.':
        return PurePosixPath('.')
    parts = [p for p in stripped.split('/') if p and p != '.']
    if '..' in parts:
        raise ValueError(f'Refusing path-traversal archive entry: {member_name}')
    if not parts:
        return PurePosixPath('.')
    return PurePosixPath(*parts)


def _safe_extract_member_path(dest: Path, member_name: str) -> Path:
    rel = _normalize_member_rel_posix(member_name)
    if rel == PurePosixPath('.'):
        return dest.resolve()
    target = (dest / Path(*rel.parts)).resolve()
    dest_resolved = dest.resolve()
    if target != dest_resolved and dest_resolved not in target.parents:
        raise ValueError(f'Archive entry escapes destination: {member_name}')
    return target


def _validate_symlink_target_syntax(member_name: str, link_target: str) -> str:
    raw = str(link_target or '')
    if not raw or '\x00' in raw:
        raise ValueError(f'Refusing empty or NUL symlink target: {member_name} -> {link_target!r}')
    norm = raw.replace('\\', '/')
    if norm.startswith('/') or re.match(r'^[A-Za-z]:', norm):
        raise ValueError(f'Refusing absolute symlink in archive: {member_name} -> {link_target}')
    return norm


def _resolve_virtual_path(start_parts: list[str], rel_target: str, symlinks: dict[str, str], *, max_hops: int = 32) -> str:
    """Resolve a relative path within a virtual archive tree, catching root escapes and cycles."""
    queue = [p for p in rel_target.replace('\\', '/').split('/') if p and p != '.']
    stack = list(start_parts)
    hops = 0
    while queue:
        part = queue.pop(0)
        if part == '..':
            if not stack:
                raise ValueError(f'Symlink target escapes extraction root: {rel_target!r}')
            stack.pop()
            continue
        stack.append(part)
        cur = '/'.join(stack)
        if cur in symlinks:
            hops += 1
            if hops > max_hops:
                raise ValueError(f'Symlink cycle or excessive indirection detected at {cur!r}')
            tgt = symlinks[cur]
            stack.pop()  # replace symlink name with its parent directory
            tgt_parts = [p for p in tgt.replace('\\', '/').split('/') if p and p != '.']
            queue = tgt_parts + queue
    return '/'.join(stack)


def _preflight_validate_archive_entries(entries: list[dict]) -> None:
    """Validate all archive entries (regular files, dirs, symlinks) before touching disk.

    Rejects:
    - Hardlinks and special devices/FIFOs
    - Absolute paths, drive letters, NUL bytes, and '..' traversal in member names
    - Duplicate or conflicting entry paths (including file/symlink vs. directory collisions)
    - Symlinks whose target (direct or chained) escapes the extraction root or forms a cycle
    - Any member whose parent directory traverses a symlink entry (regardless of entry order)
    """
    seen_kind: dict[str, str] = {}
    seen_casefold: dict[str, str] = {}
    symlinks: dict[str, str] = {}
    non_sym_paths: list[str] = []

    for ent in entries:
        kind = ent['kind']
        name = ent['name']
        if kind not in ('dir', 'file', 'symlink'):
            raise ValueError(f'Refusing unsupported archive entry type ({kind}): {name}')
        rel = _normalize_member_rel_posix(name)
        if rel == PurePosixPath('.'):
            continue
        key = rel.as_posix()
        prev = seen_kind.get(key)
        if prev is not None:
            if prev == 'dir' and kind == 'dir':
                continue
            raise ValueError(f'Conflicting duplicate archive entry: {key}')
        cf = key.casefold()
        if cf in seen_casefold and seen_casefold[cf] != key:
            raise ValueError(f'Case-colliding archive entries: {seen_casefold[cf]!r} and {key!r}')
        seen_casefold[cf] = key
        seen_kind[key] = kind
        if kind == 'symlink':
            tgt = _validate_symlink_target_syntax(name, ent['link_target'])
            symlinks[key] = tgt
        else:
            non_sym_paths.append(key)

    # Reject any file/dir/symlink placed beneath a symlinked parent directory (order-independent).
    for key in list(seen_kind.keys()):
        parts = key.split('/')
        for i in range(1, len(parts)):
            ancestor = '/'.join(parts[:i])
            if ancestor in symlinks:
                raise ValueError(f'Archive entry traverses symlink parent {ancestor!r}: {key!r}')
            if seen_kind.get(ancestor) == 'file':
                raise ValueError(f'Archive entry collides with file parent {ancestor!r}: {key!r}')

    # Resolve every symlink target (including chained symlinks) inside the virtual root.
    for skey, stgt in symlinks.items():
        parent_parts = skey.split('/')[:-1]
        _resolve_virtual_path(parent_parts, stgt, symlinks)


def _create_verified_symlink(link_target: str, target_path: Path, dest_resolved: Path) -> None:
    if target_path.exists() or target_path.is_symlink():
        target_path.unlink()
    os.symlink(link_target, target_path)
    # Note: on Windows, resolving a relative symlink to a non-existent target succeeds lexically.
    resolved = target_path.resolve()
    if resolved != dest_resolved and dest_resolved not in resolved.parents:
        try:
            target_path.unlink()
        except OSError:
            pass
        raise ValueError(f'Symlink escapes extraction destination: {target_path.name} -> {link_target}')


def extract_release_archive(archive_path: Path, dest_dir: Path, *, checksums_path: Path | None = None) -> Path:
    """Verify optional SHA-256 checksum and safely extract a .zip or .tar.gz release archive."""
    arch = Path(archive_path).resolve()
    if not arch.is_file():
        raise FileNotFoundError(f'Release archive not found: {arch}')
    if checksums_path is not None:
        sums = parse_sha256sums(Path(checksums_path))
        expected = sums.get(arch.name)
        if not expected:
            raise ValueError(f'No SHA-256 entry found for {arch.name} in {checksums_path}')
        actual = sha256_file(arch)
        if actual != expected:
            raise ValueError(f'SHA-256 mismatch for {arch.name}: expected {expected}, got {actual}')

    dest = Path(dest_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    lname = arch.name.lower()
    if lname.endswith('.zip'):
        with zipfile.ZipFile(arch, 'r') as zf:
            infos = zf.infolist()
            entries = []
            for info in infos:
                mode = (info.external_attr >> 16) & 0xFFFF
                if stat.S_ISLNK(mode):
                    entries.append({
                        'kind': 'symlink',
                        'name': info.filename,
                        'link_target': zf.read(info.filename).decode('utf-8'),
                        'info': info,
                        'mode': mode,
                    })
                elif info.is_dir():
                    entries.append({'kind': 'dir', 'name': info.filename, 'info': info, 'mode': mode})
                else:
                    entries.append({'kind': 'file', 'name': info.filename, 'info': info, 'mode': mode})
            _preflight_validate_archive_entries(entries)

            # Materialize directories and regular files first, then validated symlinks.
            for ent in entries:
                if ent['kind'] == 'dir':
                    target = _safe_extract_member_path(dest, ent['name'])
                    target.mkdir(parents=True, exist_ok=True)
            for ent in entries:
                if ent['kind'] == 'file':
                    target = _safe_extract_member_path(dest, ent['name'])
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(zf.read(ent['info'].filename))
                    if ent['mode'] & 0o111 and sys.platform != 'win32':
                        try:
                            os.chmod(target, ent['mode'] & 0o777)
                        except OSError:
                            pass
            for ent in entries:
                if ent['kind'] == 'symlink':
                    target = _safe_extract_member_path(dest, ent['name'])
                    target.parent.mkdir(parents=True, exist_ok=True)
                    _create_verified_symlink(ent['link_target'], target, dest)
    elif lname.endswith(('.tar.gz', '.tgz')):
        with tarfile.open(arch, 'r:gz') as tf:
            members = tf.getmembers()
            entries = []
            for member in members:
                if member.islnk():
                    raise ValueError(f'Refusing hardlink in archive: {member.name} -> {member.linkname}')
                if member.isdir():
                    entries.append({'kind': 'dir', 'name': member.name, 'member': member})
                elif member.issym():
                    entries.append({'kind': 'symlink', 'name': member.name, 'link_target': member.linkname, 'member': member})
                elif member.isfile():
                    entries.append({'kind': 'file', 'name': member.name, 'member': member})
                else:
                    raise ValueError(f'Refusing unsupported special entry in archive: {member.name}')
            _preflight_validate_archive_entries(entries)

            for ent in entries:
                if ent['kind'] == 'dir':
                    target = _safe_extract_member_path(dest, ent['name'])
                    target.mkdir(parents=True, exist_ok=True)
            for ent in entries:
                if ent['kind'] == 'file':
                    target = _safe_extract_member_path(dest, ent['name'])
                    target.parent.mkdir(parents=True, exist_ok=True)
                    fobj = tf.extractfile(ent['member'])
                    if fobj is not None:
                        target.write_bytes(fobj.read())
                        if sys.platform != 'win32':
                            try:
                                os.chmod(target, ent['member'].mode & 0o777)
                            except OSError:
                                pass
            for ent in entries:
                if ent['kind'] == 'symlink':
                    target = _safe_extract_member_path(dest, ent['name'])
                    target.parent.mkdir(parents=True, exist_ok=True)
                    _create_verified_symlink(ent['link_target'], target, dest)
    else:
        raise ValueError(f'Unsupported archive format: {arch.name}')

    # Post-extraction defense-in-depth: confirm no extracted symlink escapes dest.
    for p in dest.rglob('*'):
        if p.is_symlink():
            resolved = p.resolve()
            if resolved != dest and dest not in resolved.parents:
                try:
                    p.unlink()
                except OSError:
                    pass
                raise ValueError(f'Post-extraction symlink escaped destination: {p}')
    return dest


def locate_frozen_executable(extracted_dir: Path, platform_name: str | None = None) -> Path:
    import app_info
    plat = sys.platform if platform_name is None else platform_name
    base = Path(extracted_dir).resolve()
    if plat == 'win32':
        raw_matches = sorted(base.rglob(f'{app_info.APP_NAME}.exe'))
    elif plat == 'darwin':
        raw_matches = sorted(base.rglob(f'{app_info.APP_NAME}.app/Contents/MacOS/{app_info.APP_NAME}'))
    else:
        raw_matches = [
            p for p in sorted(base.rglob(app_info.APP_NAME))
            if p.parent.name == app_info.APP_NAME
        ]
    matches = []
    for p in raw_matches:
        if p.is_symlink() or not p.is_file():
            continue
        resolved = p.resolve()
        if resolved != base and base in resolved.parents:
            matches.append(resolved)
    if not matches:
        raise FileNotFoundError(f'Could not locate regular {app_info.APP_NAME} executable under {base}')
    if len(matches) > 1:
        raise ValueError(f'Ambiguous executables found under {base}: {[m.name for m in matches]}')
    return matches[0]


# ---------------------------------------------------------------------------
# Artifact provenance verification (W1)
# ---------------------------------------------------------------------------

_SHA256_RE = re.compile(r'^[0-9a-fA-F]{40}$')


def verify_workflow_run_provenance(
    run_meta: dict,
    *,
    expected_repo: str,
    expected_workflow_path: str = '.github/workflows/release.yml',
    expected_tag: str = '',
    expected_head_sha: str = '',
    allowed_events: tuple[str, ...] = ('push', 'workflow_dispatch'),
) -> dict:
    """Strictly verify a GitHub Actions workflow run record before consuming its artifacts."""
    if not isinstance(run_meta, dict):
        raise ValueError('Invalid workflow run metadata (expected JSON object)')
    repo_full = ((run_meta.get('repository') or {}).get('full_name') or '').strip()
    head_repo_full = ((run_meta.get('head_repository') or {}).get('full_name') or '').strip()
    if not expected_repo or repo_full != expected_repo:
        raise ValueError(f'Workflow run repository mismatch: expected {expected_repo!r}, got {repo_full!r}')
    if head_repo_full != expected_repo:
        raise ValueError(f'Workflow run head_repository mismatch (refusing fork/untrusted source): {head_repo_full!r}')
    wf_path = str(run_meta.get('path') or '').strip()
    if wf_path != expected_workflow_path:
        raise ValueError(f'Workflow path mismatch: expected {expected_workflow_path!r}, got {wf_path!r}')
    status = str(run_meta.get('status') or '').strip()
    conclusion = str(run_meta.get('conclusion') or '').strip()
    if status != 'completed' or conclusion != 'success':
        raise ValueError(f'Workflow run not successfully completed (status={status!r}, conclusion={conclusion!r})')
    event = str(run_meta.get('event') or '').strip()
    if event not in allowed_events:
        raise ValueError(f'Untrusted workflow run event: {event!r} (allowed: {allowed_events})')
    head_sha = str(run_meta.get('head_sha') or '').strip().lower()
    if not _SHA256_RE.fullmatch(head_sha):
        raise ValueError(f'Invalid workflow run head_sha: {head_sha!r}')
    if expected_head_sha:
        exp_sha = expected_head_sha.strip().lower()
        if head_sha != exp_sha:
            raise ValueError(f'Workflow run head_sha mismatch: expected {exp_sha}, got {head_sha}')
    head_branch = str(run_meta.get('head_branch') or '').strip()
    if event == 'push' and not head_branch.startswith('v'):
        raise ValueError(f'Push workflow run must originate from a release tag v*, got {head_branch!r}')
    if expected_tag and head_branch != expected_tag:
        raise ValueError(f'Workflow run tag/branch mismatch: expected {expected_tag!r}, got {head_branch!r}')
    return {
        'run_id': str(run_meta.get('id') or ''),
        'repository': repo_full,
        'workflow_path': wf_path,
        'event': event,
        'status': status,
        'conclusion': conclusion,
        'head_sha': head_sha,
        'head_branch': head_branch,
    }


def verify_staged_release_artifacts(
    raw_dir: Path,
    staged_dir: Path,
    *,
    expected_platforms: tuple[str, ...] = ('Windows-x64', 'Linux-x64', 'macOS-arm64', 'macOS-x64'),
    artifact_records: list[dict] | None = None,
    provenance_meta: dict | None = None,
) -> dict:
    """Validate downloaded producer artifacts without ever regenerating expected checksums from inputs."""
    raw = Path(raw_dir).resolve()
    staged = Path(staged_dir).resolve()
    staged.mkdir(parents=True, exist_ok=True)
    if not raw.is_dir():
        raise FileNotFoundError(f'Raw downloaded artifact directory not found: {raw}')

    # Walk recursively; refuse duplicate basenames (never silently overwrite via cp -f).
    seen_files: dict[str, Path] = {}
    for p in sorted(raw.rglob('*')):
        if p.is_symlink():
            raise ValueError(f'Refusing symlink in downloaded artifact directory: {p}')
        if not p.is_file():
            continue
        if p.name in seen_files:
            raise ValueError(f'Duplicate artifact basename detected: {p.name!r} ({seen_files[p.name]} vs {p})')
        seen_files[p.name] = p

    # Gather producer-supplied expected checksums ONLY (SHA256SUMS.txt or *.zip.sha256 / *.tar.gz.sha256).
    producer_sums: dict[str, str] = {}
    if 'SHA256SUMS.txt' in seen_files:
        producer_sums.update(parse_sha256sums(seen_files['SHA256SUMS.txt']))
    for name, path in sorted(seen_files.items()):
        if name.endswith(('.zip.sha256', '.tar.gz.sha256')):
            parsed = parse_sha256sums(path)
            target_name = name[:-len('.sha256')]
            if target_name not in parsed:
                raise ValueError(f'Invalid producer checksum file {name}: missing hash for {target_name}')
            if target_name in producer_sums and producer_sums[target_name] != parsed[target_name]:
                raise ValueError(f'Conflicting producer checksums for {target_name}')
            producer_sums[target_name] = parsed[target_name]

    if not producer_sums:
        raise ValueError('Missing producer-supplied checksum evidence (SHA256SUMS.txt or *.sha256); refusing to regenerate hashes from downloaded bytes')

    # Map expected platforms to unique archives and verify against producer checksums.
    ext_map = {
        'Windows-x64': '.zip',
        'Linux-x64': '.tar.gz',
        'macOS-arm64': '.zip',
        'macOS-x64': '.zip',
    }
    verified_archives: dict[str, dict] = {}
    artifact_id_by_name = {}
    for rec in (artifact_records or []):
        aname = str(rec.get('name') or '')
        aid = str(rec.get('id') or '')
        if aname and aid:
            artifact_id_by_name[aname] = aid

    sums_lines: list[str] = []
    for plat in expected_platforms:
        ext = ext_map.get(plat, '.zip')
        suffix = f'-{plat}{ext}'
        matches = [n for n in seen_files if n.endswith(suffix)]
        if len(matches) != 1:
            raise ValueError(f'Expected exactly 1 archive for {plat} ({suffix}), found {len(matches)}: {matches}')
        fname = matches[0]
        expected_hash = producer_sums.get(fname)
        if not expected_hash:
            raise ValueError(f'Missing producer-supplied SHA-256 checksum for {fname}')
        actual_hash = sha256_file(seen_files[fname])
        if actual_hash != expected_hash:
            raise ValueError(f'Producer checksum mismatch for {fname}: expected {expected_hash}, got {actual_hash}')
        shutil.copy2(seen_files[fname], staged / fname)
        sums_lines.append(f'{expected_hash}  {fname}')
        verified_archives[plat] = {
            'filename': fname,
            'sha256': expected_hash,
            'artifact_id': artifact_id_by_name.get(f'release-{plat}', ''),
        }

    (staged / 'SHA256SUMS.txt').write_text('\n'.join(sorted(sums_lines)) + '\n', encoding='utf-8')
    prov = dict(provenance_meta or {})
    prov['checksum_source'] = 'producer-verified'
    prov['archives'] = verified_archives
    (staged / 'provenance.json').write_text(json.dumps(prov, indent=2) + '\n', encoding='utf-8')
    return prov


# ---------------------------------------------------------------------------
# Frozen diagnostics validator (Q2)
# ---------------------------------------------------------------------------

def _validate_frozen_diagnostics(diag_raw: str, *, require_native_truststore: bool = True) -> tuple[bool, str]:
    """Validate packaged runtime dependencies and active TLS backend in smoke-test diagnostics."""
    if not diag_raw or 'Packaged executable' not in diag_raw:
        return False, 'missing Packaged executable header'
    dep_line = next((ln.strip() for ln in diag_raw.splitlines() if 'Pillow=' in ln or ln.startswith('Dependencies:')), '')
    tls_line = next((ln.strip() for ln in diag_raw.splitlines() if ln.startswith('TLS trust backend:')), '')
    missing = []
    for pkg in ('Pillow', 'truststore', 'certifi'):
        m = re.search(rf'\b{pkg}=([^\s,;]+)', dep_line)
        if not m:
            missing.append(f'{pkg} (missing)')
        elif m.group(1).lower() in ('not', 'none', 'missing', 'unavailable') or f'{pkg}=not installed' in dep_line:
            missing.append(f'{pkg} (not installed)')
    if missing:
        return False, f'missing mandatory packaged dependencies: {", ".join(missing)}'
    if not tls_line:
        return False, 'missing TLS trust backend summary'
    backend_val = tls_line.split(':', 1)[1].strip().lower()
    if require_native_truststore and not backend_val.startswith('truststore'):
        return False, f'native truststore backend not active ({tls_line})'
    if 'invalid' in backend_val or 'unavailable' in backend_val:
        return False, f'TLS backend unusable ({tls_line})'
    return True, f'{tls_line} | {dep_line}'


@contextlib.contextmanager
def _deny_external_network():
    """Block and count external socket/HTTP attempts during offline synthetic GUI verification (W4)."""
    attempts: list[str] = []
    orig_open = urllib.request.OpenerDirector.open
    orig_conn = socket.create_connection

    def _blocked_open(self, fullurl, data=None, timeout=socket._GLOBAL_DEFAULT_TIMEOUT):
        target = getattr(fullurl, 'full_url', str(fullurl))
        attempts.append(f'http:{target}')
        raise RuntimeError(f'External HTTP request blocked during offline GUI verification: {target}')

    def _blocked_conn(address, *args, **kwargs):
        attempts.append(f'socket:{address}')
        raise RuntimeError(f'External socket connection blocked during offline GUI verification: {address}')

    urllib.request.OpenerDirector.open = _blocked_open
    socket.create_connection = _blocked_conn
    try:
        yield attempts
    finally:
        urllib.request.OpenerDirector.open = orig_open
        socket.create_connection = orig_conn


# ---------------------------------------------------------------------------
# Screenshot validation & native capture
# ---------------------------------------------------------------------------

def validate_captured_image(path: Path, *, min_w: int = 200, min_h: int = 150, min_stddev: float = 2.0) -> tuple[bool, str]:
    """Reject missing, undersized, or uniform/blank screenshots so they never count as passing."""
    p = Path(path)
    if not p.is_file() or p.stat().st_size == 0:
        return False, 'screenshot file missing or empty'
    try:
        from PIL import Image, ImageStat
        with Image.open(p) as im:
            im.load()
            w, h = im.size
            if w < min_w or h < min_h:
                return False, f'screenshot too small ({w}x{h})'
            stat_rgb = ImageStat.Stat(im.convert('RGB'))
            max_std = max(stat_rgb.stddev)
            if max_std < min_stddev:
                return False, f'blank/uniform framebuffer (max channel stddev={max_std:.2f})'
            return True, f'{w}x{h} PNG ({p.stat().st_size:,} B, stddev={max_std:.1f})'
    except Exception as exc:
        return False, f'invalid PNG image ({type(exc).__name__}: {exc})'


def _win32_print_window(hwnd: int, out_path: Path) -> tuple[bool, str]:
    """Capture ONLY the target Win32 window via PrintWindow(PW_RENDERFULLCONTENT) — immune to overlapping windows."""
    try:
        import ctypes
        from ctypes import wintypes
        from PIL import Image

        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32

        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return False, 'GetWindowRect failed'
        w = int(rect.right - rect.left)
        h = int(rect.bottom - rect.top)
        if w < 100 or h < 80:
            return False, f'invalid window bounds ({w}x{h})'

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ('biSize', wintypes.DWORD), ('biWidth', wintypes.LONG), ('biHeight', wintypes.LONG),
                ('biPlanes', wintypes.WORD), ('biBitCount', wintypes.WORD), ('biCompression', wintypes.DWORD),
                ('biSizeImage', wintypes.DWORD), ('biXPelsPerMeter', wintypes.LONG),
                ('biYPelsPerMeter', wintypes.LONG), ('biClrUsed', wintypes.DWORD),
                ('biClrImportant', wintypes.DWORD),
            ]

        hwnd_dc = user32.GetWindowDC(hwnd)
        if not hwnd_dc:
            return False, 'GetWindowDC returned null'
        mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
        bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, w, h)
        old_obj = gdi32.SelectObject(mem_dc, bmp)
        try:
            PW_RENDERFULLCONTENT = 2
            ok = user32.PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT)
            if not ok:
                ok = user32.PrintWindow(hwnd, mem_dc, 0)
            if not ok:
                return False, 'PrintWindow failed'
            bmi = BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.biWidth = w
            bmi.biHeight = -h  # top-down DIB
            bmi.biPlanes = 1
            bmi.biBitCount = 32
            bmi.biCompression = 0  # BI_RGB
            buf = ctypes.create_string_buffer(w * h * 4)
            lines = gdi32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(bmi), 0)
            if lines != h:
                return False, f'GetDIBits returned {lines}/{h} lines'
            img = Image.frombuffer('RGB', (w, h), buf.raw, 'raw', 'BGRX', 0, 1)
            img.save(out_path, format='PNG')
        finally:
            gdi32.SelectObject(mem_dc, old_obj)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mem_dc)
            user32.ReleaseDC(hwnd, hwnd_dc)
        return validate_captured_image(out_path)
    except Exception as exc:
        return False, f'PrintWindow error ({type(exc).__name__}: {exc})'


def _find_win32_hwnd_for_pid(pid: int) -> int | None:
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    found = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lp):
        if not user32.IsWindowVisible(hwnd):
            return True
        wpid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
        if wpid.value == pid and user32.GetWindowTextLengthW(hwnd) > 0:
            found.append(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return int(found[0]) if found else None


def _find_macos_window_id_for_pid(pid: int, *, title_contains: str | None = None) -> int | None:
    """Resolve a visible CGWindowID belonging strictly to pid via CoreGraphics (no full-screen fallback).

    When multiple layer-0 windows exist for `pid`, requires `title_contains` to disambiguate;
    returns None if ambiguous so captures never record the wrong window.
    """
    try:
        import ctypes
        cg = ctypes.CDLL('/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics')
        cf = ctypes.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
        cg.CGWindowListCopyWindowInfo.restype = ctypes.c_void_p
        cg.CGWindowListCopyWindowInfo.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        cf.CFArrayGetCount.restype = ctypes.c_long
        cf.CFArrayGetCount.argtypes = [ctypes.c_void_p]
        cf.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
        cf.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
        cf.CFDictionaryGetValue.restype = ctypes.c_void_p
        cf.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFStringGetCString.restype = ctypes.c_bool
        cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        cf.CFNumberGetValue.restype = ctypes.c_bool
        cf.CFNumberGetValue.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        kCFStringEncodingUTF8 = 0x08000100
        kCFNumberInt64Type = 4
        kCGWindowListOptionOnScreenOnly = 1
        kCGWindowListExcludeDesktopElements = 16
        arr = cg.CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements, 0)
        if not arr:
            return None
        k_pid = cf.CFStringCreateWithCString(None, b'kCGWindowOwnerPID', kCFStringEncodingUTF8)
        k_num = cf.CFStringCreateWithCString(None, b'kCGWindowNumber', kCFStringEncodingUTF8)
        k_layer = cf.CFStringCreateWithCString(None, b'kCGWindowLayer', kCFStringEncodingUTF8)
        k_name = cf.CFStringCreateWithCString(None, b'kCGWindowName', kCFStringEncodingUTF8)
        candidates: list[tuple[int, str]] = []
        try:
            count = cf.CFArrayGetCount(arr)
            for i in range(count):
                d = cf.CFArrayGetValueAtIndex(arr, i)
                p_ref = cf.CFDictionaryGetValue(d, k_pid)
                n_ref = cf.CFDictionaryGetValue(d, k_num)
                l_ref = cf.CFDictionaryGetValue(d, k_layer)
                if not p_ref or not n_ref:
                    continue
                owner_pid = ctypes.c_int64(0)
                win_num = ctypes.c_int64(0)
                win_layer = ctypes.c_int64(0)
                cf.CFNumberGetValue(p_ref, kCFNumberInt64Type, ctypes.byref(owner_pid))
                cf.CFNumberGetValue(n_ref, kCFNumberInt64Type, ctypes.byref(win_num))
                if l_ref:
                    cf.CFNumberGetValue(l_ref, kCFNumberInt64Type, ctypes.byref(win_layer))
                if owner_pid.value == pid and win_layer.value == 0 and win_num.value > 0:
                    wname = ''
                    name_ref = cf.CFDictionaryGetValue(d, k_name)
                    if name_ref:
                        buf = ctypes.create_string_buffer(512)
                        if cf.CFStringGetCString(name_ref, buf, len(buf), kCFStringEncodingUTF8):
                            wname = buf.value.decode('utf-8', errors='replace')
                    candidates.append((int(win_num.value), wname))
        finally:
            cf.CFRelease(k_pid)
            cf.CFRelease(k_num)
            cf.CFRelease(k_layer)
            cf.CFRelease(k_name)
            cf.CFRelease(arr)
        if title_contains:
            needle = title_contains.casefold()
            matched = [wid for wid, wn in candidates if needle in wn.casefold()]
            if len(matched) == 1:
                return matched[0]
            return None
        if len(candidates) == 1:
            return candidates[0][0]
        return None
    except Exception:
        return None


def capture_specific_window(
    out_path: Path,
    *,
    hwnd: int | None = None,
    pid: int | None = None,
    xid: int | None = None,
    title_contains: str | None = None,
) -> tuple[bool, str]:
    """Capture ONLY the target application window. Refuses unsafe full-desktop fallbacks."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()

    if sys.platform == 'win32':
        import ctypes
        target_hwnd = hwnd
        if target_hwnd is None and pid is not None:
            target_hwnd = _find_win32_hwnd_for_pid(pid)
        if not target_hwnd:
            return False, 'no target Win32 window handle found (refusing full-desktop capture)'
        # Walk up to outer framed top-level HWND when given an inner Tk client HWND.
        outer = ctypes.windll.user32.GetAncestor(target_hwnd, 2) or target_hwnd  # GA_ROOT = 2
        ok, detail = _win32_print_window(int(outer), out)
        if not ok and out.exists():
            out.unlink()
        return ok, detail

    if sys.platform == 'darwin':
        target_pid = pid or os.getpid()
        cg_id = _find_macos_window_id_for_pid(target_pid, title_contains=title_contains)
        if not cg_id:
            return False, 'no unambiguous macOS CGWindowID found for target window (refusing full-desktop capture)'
        try:
            proc = subprocess.run(['screencapture', '-x', '-l', str(cg_id), str(out)], capture_output=True, text=True, timeout=15)
            if proc.returncode != 0:
                if out.exists():
                    out.unlink()
                return False, f'screencapture -l unavailable ({(proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()})'
        except Exception as exc:
            if out.exists():
                out.unlink()
            return False, f'screencapture -l error ({type(exc).__name__}: {exc})'
        ok, detail = validate_captured_image(out)
        if not ok and out.exists():
            out.unlink()
        return ok, detail

    # Linux (Xvfb): require window-specific `import -window <xid>` capture.
    if not shutil.which('import'):
        return False, 'ImageMagick import unavailable (refusing unsafe desktop capture)'
    target_xid = xid
    if target_xid is None and pid is not None and shutil.which('xdotool'):
        try:
            proc = subprocess.run(['xdotool', 'search', '--onlyvisible', '--pid', str(pid)], capture_output=True, text=True, timeout=5)
            lines = [ln.strip() for ln in (proc.stdout or '').splitlines() if ln.strip().isdigit()]
            if lines:
                target_xid = int(lines[0])
        except Exception:
            pass
    if not target_xid:
        return False, 'no X11 window ID resolved for target window (refusing full-screen capture)'
    try:
        proc = subprocess.run(['import', '-window', str(target_xid), str(out)], capture_output=True, text=True, timeout=15)
        if proc.returncode != 0:
            if out.exists():
                out.unlink()
            return False, f'import -window failed ({(proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()})'
    except Exception as exc:
        if out.exists():
            out.unlink()
        return False, f'import -window error ({type(exc).__name__}: {exc})'
    ok, detail = validate_captured_image(out)
    if not ok and out.exists():
        out.unlink()
    return ok, detail


def is_fullscreen_capture_authorized(
    capture_scope: str,
    env: Mapping[str, str] | None = None,
) -> tuple[bool, str]:
    """Authorize full-screen capture ONLY with explicit CLI scope, workflow opt-in, and GitHub-hosted runner.

    Disabled by default on local machines and self-hosted runners.
    """
    e = os.environ if env is None else env
    if capture_scope != CAPTURE_SCOPE_WINDOW_AND_FULLSCREEN:
        return False, f'capture_scope={capture_scope!r} (window-only mode; full-screen disabled)'
    runner_env = str(e.get('RUNNER_ENVIRONMENT', '')).strip().lower()
    if runner_env == 'self-hosted':
        return False, 'full-screen capture refused on self-hosted runner'
    if str(e.get('GITHUB_ACTIONS', '')).strip().lower() != 'true':
        return False, 'full-screen capture refused outside GitHub Actions'
    if runner_env != 'github-hosted':
        return False, f'full-screen capture requires RUNNER_ENVIRONMENT=github-hosted (got {runner_env or "unset"})'
    if str(e.get(ALLOW_FULLSCREEN_ENV, '')).strip() != '1':
        return False, f'full-screen capture requires explicit workflow opt-in ({ALLOW_FULLSCREEN_ENV}=1)'
    return True, 'authorized (explicit workflow opt-in on isolated github-hosted runner)'


def _fullscreen_method_for_platform(platform_name: str | None = None) -> str:
    plat = platform_name or sys.platform
    if plat == 'darwin':
        return 'full-screen-macos'
    if plat == 'win32':
        return 'full-screen-win32'
    return 'full-display-xvfb'


def _window_method_for_platform(platform_name: str | None = None) -> str:
    plat = platform_name or sys.platform
    if plat == 'darwin':
        return 'window-macos-cgwindow'
    if plat == 'win32':
        return 'window-win32-printwindow'
    return 'window-x11-import'


def capture_fullscreen(
    out_path: Path,
    *,
    capture_scope: str = CAPTURE_SCOPE_WINDOW_ONLY,
    env: Mapping[str, str] | None = None,
) -> tuple[bool, str, str]:
    """Capture the full isolated runner display ONLY when explicitly authorized by workflow + CLI."""
    method = _fullscreen_method_for_platform()
    allowed, reason = is_fullscreen_capture_authorized(capture_scope, env=env)
    if not allowed:
        return False, reason, 'refused'
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()

    if sys.platform == 'darwin':
        try:
            proc = subprocess.run(['screencapture', '-x', str(out)], capture_output=True, text=True, timeout=15)
            if proc.returncode != 0:
                if out.exists():
                    out.unlink()
                return False, f'screencapture failed ({(proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()})', method
        except Exception as exc:
            if out.exists():
                out.unlink()
            return False, f'screencapture error ({type(exc).__name__}: {exc})', method
        ok, detail = validate_captured_image(out)
        if not ok and out.exists():
            out.unlink()
        return ok, detail, method

    if sys.platform == 'win32':
        try:
            from PIL import ImageGrab
            img = ImageGrab.grab(all_screens=False)
            img.save(out, format='PNG')
        except Exception as exc:
            if out.exists():
                out.unlink()
            return False, f'ImageGrab failed ({type(exc).__name__}: {exc})', method
        ok, detail = validate_captured_image(out)
        if not ok and out.exists():
            out.unlink()
        return ok, detail, method

    # Linux (isolated Xvfb virtual display)
    if not shutil.which('import'):
        return False, 'ImageMagick import unavailable for Xvfb full-display capture', method
    try:
        proc = subprocess.run(['import', '-window', 'root', str(out)], capture_output=True, text=True, timeout=15)
        if proc.returncode != 0:
            if out.exists():
                out.unlink()
            return False, f'import -window root failed ({(proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()})', method
    except Exception as exc:
        if out.exists():
            out.unlink()
        return False, f'import -window root error ({type(exc).__name__}: {exc})', method
    ok, detail = validate_captured_image(out)
    if not ok and out.exists():
        out.unlink()
    return ok, detail, method


_WIN32_SHELL_CLASSES = frozenset({
    'Shell_TrayWnd', 'Shell_SecondaryTrayWnd', 'Progman', 'WorkerW',
})


def _minimize_other_win32_windows(
    keep_pid: int,
    *,
    capture_scope: str = CAPTURE_SCOPE_WINDOW_ONLY,
    env: Mapping[str, str] | None = None,
    user32_mod=None,
) -> int:
    """Minimize unrelated top-level windows on an isolated GitHub-hosted Windows runner.

    Refuses to run unless full-screen capture is explicitly authorized so local desktops
    and self-hosted runners are never disturbed.
    """
    allowed, _reason = is_fullscreen_capture_authorized(capture_scope, env=env)
    if not allowed:
        return 0
    if user32_mod is None and sys.platform != 'win32':
        return 0
    try:
        import ctypes
        from ctypes import wintypes
        user32 = user32_mod if user32_mod is not None else ctypes.windll.user32
        minimized = []
        SW_MINIMIZE = 6

        if user32_mod is not None:
            def _visit(hwnd):
                if not user32.IsWindowVisible(hwnd):
                    return
                wpid = user32.get_window_pid(hwnd)
                if wpid == keep_pid:
                    return
                cls = user32.get_window_class(hwnd)
                if cls in _WIN32_SHELL_CLASSES:
                    return
                user32.ShowWindow(hwnd, SW_MINIMIZE)
                minimized.append(hwnd)

            for hwnd in user32.list_windows():
                _visit(hwnd)
            return len(minimized)

        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd, _lp):
            if not user32.IsWindowVisible(hwnd):
                return True
            wpid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
            if wpid.value == keep_pid:
                return True
            cls_buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls_buf, len(cls_buf))
            if cls_buf.value in _WIN32_SHELL_CLASSES:
                return True
            user32.ShowWindow(hwnd, SW_MINIMIZE)
            minimized.append(int(hwnd))
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
        if minimized:
            time.sleep(0.2)
        return len(minimized)
    except Exception:
        return 0


def _activate_process_frontmost(
    pid: int,
    *,
    minimize_others: bool = False,
    capture_scope: str = CAPTURE_SCOPE_WINDOW_ONLY,
) -> tuple[bool, str]:
    """Best-effort activation of target app process prior to authorized full-screen capture."""
    if sys.platform == 'darwin':
        script = (
            f'tell application "System Events" to set frontmost of '
            f'(first process whose unix id is {int(pid)}) to true'
        )
        try:
            proc = subprocess.run(['osascript', '-e', script], capture_output=True, text=True, timeout=6)
            if proc.returncode != 0:
                return False, (proc.stderr or proc.stdout or f'exit {proc.returncode}').strip()
            time.sleep(0.35)
            return True, 'activated via System Events'
        except Exception as exc:
            return False, f'{type(exc).__name__}: {exc}'
    if sys.platform == 'win32':
        if minimize_others:
            _minimize_other_win32_windows(pid, capture_scope=capture_scope)
        ok, _bbox, detail = _focus_and_locate_process_window(pid)
        return ok, detail
    if shutil.which('xdotool'):
        try:
            proc = subprocess.run(['xdotool', 'search', '--onlyvisible', '--pid', str(pid)], capture_output=True, text=True, timeout=5)
            wids = [ln.strip() for ln in (proc.stdout or '').splitlines() if ln.strip().isdigit()]
            if wids:
                subprocess.run(['xdotool', 'windowactivate', '--sync', wids[0]], capture_output=True, text=True, timeout=5)
                time.sleep(0.25)
                return True, f'windowactivate {wids[0]}'
        except Exception as exc:
            return False, f'xdotool error ({type(exc).__name__}: {exc})'
    return True, 'Xvfb session active'


def _query_macos_menu_bar_items(pid: int) -> tuple[bool, list[str], str]:
    """Query native macOS menu bar item names for the given process via System Events."""
    if sys.platform != 'darwin':
        return False, [], 'not macOS'
    script = (
        f'tell application "System Events"\n'
        f'  set p to first process whose unix id is {int(pid)}\n'
        f'  set frontmost of p to true\n'
        f'  delay 0.25\n'
        f'  get name of every menu bar item of menu bar 1 of p\n'
        f'end tell'
    )
    try:
        proc = subprocess.run(['osascript', '-e', script], capture_output=True, text=True, timeout=8)
        if proc.returncode != 0:
            return False, [], (proc.stderr or proc.stdout or f'exit {proc.returncode}').strip()
        items = [part.strip() for part in (proc.stdout or '').split(',') if part.strip()]
        return True, items, 'queried via System Events'
    except Exception as exc:
        return False, [], f'{type(exc).__name__}: {exc}'


def _open_macos_menu(pid: int, menu_name: str) -> tuple[bool, str]:
    """Click a native macOS menu bar item for `pid` via System Events."""
    safe_name = str(menu_name).replace('\\', '\\\\').replace('"', '\\"')
    script = (
        f'tell application "System Events"\n'
        f'  set p to first process whose unix id is {int(pid)}\n'
        f'  set frontmost of p to true\n'
        f'  click menu bar item "{safe_name}" of menu bar 1 of p\n'
        f'end tell'
    )
    try:
        proc = subprocess.run(['osascript', '-e', script], capture_output=True, text=True, timeout=8)
        if proc.returncode != 0:
            return False, (proc.stderr or proc.stdout or f'exit {proc.returncode}').strip()
        time.sleep(0.35)
        return True, f'opened {menu_name} via System Events'
    except Exception as exc:
        return False, f'{type(exc).__name__}: {exc}'


def _dismiss_macos_menu() -> None:
    try:
        subprocess.run(
            ['osascript', '-e', 'tell application "System Events" to key code 53'],
            capture_output=True, text=True, timeout=4,
        )
        time.sleep(0.15)
    except Exception:
        pass


def capture_window_screenshot(out_path: Path, bbox: tuple[int, int, int, int] | None = None, *, hwnd: int | None = None, pid: int | None = None, xid: int | None = None) -> tuple[bool, str]:
    """Safe wrapper that requires window-specific capture and refuses full-desktop grabs."""
    del bbox
    return capture_specific_window(out_path, hwnd=hwnd, pid=pid, xid=xid)


def _focus_and_locate_process_window(pid: int) -> tuple[bool, tuple[int, int, int, int] | None, str]:
    """Bring the process's visible top-level window to the foreground and return its exact screen bbox."""
    if sys.platform == 'win32':
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            found_hwnds = []
            WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

            def _cb(hwnd, _lp):
                if not user32.IsWindowVisible(hwnd):
                    return True
                wpid = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
                if wpid.value == pid:
                    length = user32.GetWindowTextLengthW(hwnd)
                    if length > 0:
                        found_hwnds.append(hwnd)
                return True

            user32.EnumWindows(WNDENUMPROC(_cb), 0)
            if not found_hwnds:
                return False, None, f'no visible top-level window found for pid={pid}'
            hwnd = found_hwnds[0]
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)  # HWND_TOPMOST | NOMOVE | NOSIZE
            user32.SetForegroundWindow(hwnd)
            user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, 0x0001 | 0x0002)  # HWND_NOTOPMOST
            time.sleep(0.4)
            rect = wintypes.RECT()
            if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return False, None, 'GetWindowRect failed'
            fg = user32.GetForegroundWindow()
            if fg != hwnd:
                return False, None, 'target window could not be raised to foreground (avoiding obscured capture)'
            return True, (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)), 'window focused'
        except Exception as exc:
            return False, None, f'Win32 focus error: {type(exc).__name__}: {exc}'
    if sys.platform == 'darwin':
        try:
            script = (
                f'tell application "System Events" to set frontmost of '
                f'(first process whose unix id is {int(pid)}) to true'
            )
            proc = subprocess.run(['osascript', '-e', script], capture_output=True, text=True, timeout=5)
            if proc.returncode != 0:
                return False, None, f'could not raise macOS window ({(proc.stderr or "").strip()})'
            time.sleep(0.5)
            return True, (32, 8, 1136, 748), 'macOS window raised'
        except Exception as exc:
            return False, None, f'macOS focus error: {type(exc).__name__}: {exc}'
    return True, None, 'Xvfb root window'


def _widget_bbox(win) -> tuple[int, int, int, int]:
    x = int(win.winfo_rootx())
    y = int(win.winfo_rooty())
    w = max(200, int(win.winfo_width()))
    h = max(150, int(win.winfo_height()))
    return (max(0, x - 8), max(0, y - 32), x + w + 8, y + h + 8)


# ---------------------------------------------------------------------------
# macOS OS appearance helpers (reversible)
# ---------------------------------------------------------------------------

def get_macos_appearance() -> str | None:
    if sys.platform != 'darwin':
        return None
    try:
        proc = subprocess.run(['defaults', 'read', '-g', 'AppleInterfaceStyle'], capture_output=True, text=True, timeout=5)
        return 'dark' if proc.returncode == 0 and 'dark' in (proc.stdout or '').lower() else 'light'
    except (OSError, subprocess.SubprocessError):
        return None


def set_macos_appearance(dark: bool) -> tuple[bool, str]:
    if sys.platform != 'darwin':
        return False, 'not macOS'
    val = 'true' if dark else 'false'
    script = f'tell application "System Events" to tell appearance preferences to set dark mode to {val}'
    try:
        proc = subprocess.run(['osascript', '-e', script], capture_output=True, text=True, timeout=8)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or f'exit {proc.returncode}').strip()
            return False, f'osascript denied or failed ({detail})'
        time.sleep(0.6)
        actual = get_macos_appearance()
        expected = 'dark' if dark else 'light'
        if actual != expected:
            return False, f'OS appearance remained {actual!r} after toggle request'
        return True, f'OS appearance set to {actual}'
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f'osascript error ({type(exc).__name__}: {exc})'


# ---------------------------------------------------------------------------
# Synthetic test fixture (zero personal/copyrighted data)
# ---------------------------------------------------------------------------

def create_synthetic_epub(dest_dir: Path) -> Path:
    from PIL import Image, ImageDraw
    import epub_metadata as em
    from tools.epubcheck_compat_runner import build_synthetic_fixtures

    _, ep = build_synthetic_fixtures(dest_dir)
    # Build a crisp multi-band synthetic cover PNG (never uniform).
    im = Image.new('RGB', (320, 480), '#1f3a5f')
    draw = ImageDraw.Draw(im)
    draw.rectangle((0, 0, 320, 120), fill='#2c5d8f')
    draw.rectangle((24, 150, 296, 330), outline='#e8eef5', width=3)
    draw.rectangle((48, 210, 272, 232), fill='#d98a1c')
    draw.rectangle((72, 260, 248, 276), fill='#e8eef5')
    draw.rectangle((0, 410, 320, 480), fill='#13263e')
    buf = io.BytesIO()
    im.save(buf, format='PNG')
    cover_bytes = buf.getvalue()

    bk = em.Book(ep)
    bk.fields['title'] = 'The Synthetic Chronicle'
    bk.fields['authors'] = ['Alex Example']
    bk.fields['author_sort'] = 'Example, Alex'
    bk.fields['tags'] = ['Fantasy', 'Adventure']
    bk.fields['description'] = 'Synthetic test document generated for automated GUI and visual verification.'
    bk.set_cover(cover_bytes)
    bk.save(backup=False)
    return ep


# ---------------------------------------------------------------------------
# Source-mode runner
# ---------------------------------------------------------------------------

def _contrast_ratio(hex1: str, hex2: str) -> float:
    def _lum(h):
        h = h.lstrip('#')
        rgb = [int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
        lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    l1, l2 = _lum(hex1), _lum(hex2)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


def _current_verifier_sha() -> str:
    env_sha = os.environ.get('GITHUB_SHA', '').strip()
    if _SHA256_RE.fullmatch(env_sha):
        return env_sha.lower()
    try:
        proc = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=str(ROOT), capture_output=True, text=True, timeout=5)
        out = (proc.stdout or '').strip().lower()
        if proc.returncode == 0 and _SHA256_RE.fullmatch(out):
            return out
    except (OSError, subprocess.SubprocessError):
        pass
    return 'unknown'


def run_source_verification(
    out_dir: Path,
    *,
    run_https_check: bool = True,
    provenance: dict | None = None,
    capture_scope: str = CAPTURE_SCOPE_WINDOW_ONLY,
) -> dict:
    import tkinter as tk
    from tkinter import ttk
    import app_info
    import app_logging
    import dialogs
    import epub_metadata as em
    import gui
    import net_tls
    from providers import CoverCandidate

    shots_dir = out_dir / 'screenshots'
    shots_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix='epub_mm_vis_src_'))
    orig_mac_appearance = get_macos_appearance()
    fs_allowed, fs_reason = is_fullscreen_capture_authorized(capture_scope)
    env_info = _collect_env_info(capture_scope=capture_scope, os_appearance=orig_mac_appearance)
    verifier_sha = _current_verifier_sha()
    prov = dict(provenance or {})
    prov.setdefault('verifier_sha', verifier_sha)
    prov.setdefault('tested_head_sha', verifier_sha)
    results = {
        'mode': 'source',
        'generated_at': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'provenance': prov,
        'environment': env_info,
        'widget_assertions': [],
        'visual_captures': [],
        'frozen_checks': [],
        'https_checks': [],
        'diagnostics': '',
        'app_log': '',
    }

    def add_check(bucket, name, status, detail, **extra):
        entry = {'name': name, 'status': status, 'detail': sanitize_public_text(detail, extra_paths=[('<TEMP>', tmp)])}
        entry.update(extra)
        results[bucket].append(entry)

    def add_capture(scene_name, caption, ok, detail, *, method, active_theme='', os_appearance='', window='', out_png_rel=''):
        add_check(
            'visual_captures', scene_name,
            STATUS_PASS if ok else STATUS_UNAVAILABLE,
            f'{caption}: {detail}',
            file=out_png_rel if ok else '',
            caption=caption,
            window=window,
            capture_method=method,
            active_theme=active_theme or env_info.get('active_theme', 'unknown'),
            os_appearance=os_appearance or env_info.get('os_appearance', 'unknown'),
            visual_review=VISUAL_REVIEW_REQUIRED if ok else VISUAL_REVIEW_NOT_CAPTURED,
        )

    try:
        ep = create_synthetic_epub(tmp)
        cfg = tmp / 'cfg'
        em.configure_paths(config_dir_override=cfg)
        app_logging.setup_logging(cfg)
        app_logging.get_logger('app').info(
            'Starting visual verification (%s v%s, source, os=%s)',
            app_info.APP_NAME, app_info.APP_VERSION, env_info['os'],
        )
        app = gui.App(skip_wizard=True)
        try:
            with _deny_external_network() as blocked_net_calls:
                try:
                    tcl_p = str(app.tk.call('info', 'patchlevel'))
                except Exception:
                    tcl_p = str(tk.TclVersion)
                try:
                    tk_p = str(app.tk.call('set', 'tk_patchLevel'))
                except Exception:
                    tk_p = str(tk.TkVersion)
                env_info['tcl_tk'] = f'{tcl_p} / {tk_p}'
                try:
                    env_info['tk_scaling'] = f'{float(app.tk.call("tk", "scaling")):.2f}'
                except Exception:
                    env_info['tk_scaling'] = 'unknown'
                env_info['screen'] = f'{app.winfo_screenwidth()}x{app.winfo_screenheight()}'

                app.geometry('1088x700+40+40')
                app.load_paths([ep], async_load=False)
                app.update()
                book = app.books[app.book_order[0]]
                app.genre_sel.set_state(['Fantasy', 'Adventure'], suggested=['Horror'], status='1 suggestion found')

                diag_raw = dialogs.build_diagnostic_report(app)
                results['diagnostics'] = sanitize_public_text(diag_raw, extra_paths=[('<TEMP>', tmp)])

                # --- Automated Widget / Diagnostics Assertions ---
                style = ttk.Style(app)
                env_info['active_theme'] = f'{app._resolved_theme()} (ttk={style.theme_use()})'
                add_check(
                    'widget_assertions', 'Diagnostics reports Pillow version',
                    STATUS_PASS if 'Pillow=not installed' not in diag_raw and 'Pillow=' in diag_raw else STATUS_FAIL,
                    next((ln for ln in diag_raw.splitlines() if ln.startswith('Dependencies:')), 'missing Dependencies line'),
                )
                add_check(
                    'widget_assertions', 'Diagnostics reports TLS backend',
                    STATUS_PASS if 'TLS trust backend:' in diag_raw else STATUS_FAIL,
                    next((ln for ln in diag_raw.splitlines() if ln.startswith('TLS trust backend:')), 'missing TLS line'),
                )
                add_check(
                    'widget_assertions', 'Diagnostics reports Java status',
                    STATUS_PASS if 'Java available:' in diag_raw else STATUS_FAIL,
                    next((ln for ln in diag_raw.splitlines() if 'Java available:' in ln), 'missing Java line'),
                )
                add_check(
                    'widget_assertions', 'Diagnostics reports active ttk theme',
                    STATUS_PASS if 'ttk=' in diag_raw and 'parent=' in diag_raw else STATUS_FAIL,
                    next((ln for ln in diag_raw.splitlines() if ln.startswith('Theme:')), 'missing Theme line'),
                )
                expected_menus = ('File', 'Edit', 'Metadata', 'Document', 'Batch', 'View', 'Help')
                actual_menus = [lbl for lbl, _k, _m in getattr(app, '_top_menu_specs', ())]
                add_check(
                    'widget_assertions', 'Application exposes all 7 top-level menus',
                    STATUS_PASS if tuple(actual_menus) == expected_menus else STATUS_FAIL,
                    f'menus={actual_menus}',
                )
                if sys.platform == 'darwin':
                    no_dup_bar = (app.menubar_frame is None) and bool(app.cget('menu'))
                    add_check(
                        'widget_assertions', 'macOS uses native menu bar (no duplicate window menu bar)',
                        STATUS_PASS if no_dup_bar else STATUS_FAIL,
                        f'menubar_frame={app.menubar_frame is not None} native_menu={bool(app.cget("menu"))}',
                    )
                low_contrast = []
                for mode in ('light', 'dark'):
                    pal = gui.THEMES[mode]
                    for st in ('unselected', 'selected', 'suggested'):
                        c = gui._genre_chip_colors(pal, st, None)
                        ratio = _contrast_ratio(c['bg'], c['fg'])
                        if ratio < 4.5:
                            low_contrast.append(f'{mode}/{st}={ratio:.2f}')
                add_check(
                    'widget_assertions', 'Genre chip WCAG AA contrast (>= 4.5:1)',
                    STATUS_PASS if not low_contrast else STATUS_FAIL,
                    'All Light/Dark chip pairs >= 4.5:1' if not low_contrast else ', '.join(low_contrast),
                )
                if sys.platform == 'darwin':
                    lp = gui._light_theme_parent('darwin', style.theme_names())
                    add_check(
                        'widget_assertions', 'macOS Light theme derives from clam',
                        STATUS_PASS if lp == 'clam' else STATUS_FAIL,
                        f'_light_theme_parent(darwin) -> {lp}',
                    )

                def _cur_theme_label():
                    try:
                        return f'{app._resolved_theme()} (pref={app.settings.get("theme", "system")}, ttk={style.theme_use()})'
                    except Exception:
                        return app._resolved_theme()

                def _cur_os_appearance():
                    return get_macos_appearance() or 'default'

                def _capture_scene(scene_name, caption, target_win=None, title_contains=None, active_theme=None, os_appearance=None):
                    target = target_win or app
                    app.update_idletasks()
                    app.update()
                    time.sleep(0.35)
                    out_png = shots_dir / f'{scene_name}.png'
                    wid = None
                    try:
                        wid = int(target.winfo_id())
                    except Exception:
                        wid = None
                    method = _window_method_for_platform()
                    ok, detail = capture_specific_window(
                        out_png,
                        hwnd=wid if sys.platform == 'win32' else None,
                        pid=os.getpid() if sys.platform == 'darwin' else None,
                        xid=wid if sys.platform.startswith('linux') else None,
                        title_contains=title_contains,
                    )
                    if not ok and sys.platform.startswith('linux') and fs_allowed:
                        ok_fs, detail_fs, method_fs = capture_fullscreen(out_png, capture_scope=capture_scope)
                        if ok_fs:
                            ok, detail, method = True, f'{detail_fs} (fallback after window capture: {detail})', method_fs
                    add_capture(
                        scene_name, caption, ok, detail,
                        method=method,
                        active_theme=active_theme or _cur_theme_label(),
                        os_appearance=os_appearance or _cur_os_appearance(),
                        window=f'{target.winfo_width()}x{target.winfo_height()}',
                        out_png_rel=f'screenshots/{scene_name}.png',
                    )

                def _capture_desktop_scene(scene_name, caption, active_theme=None, os_appearance=None):
                    if not fs_allowed:
                        add_capture(
                            scene_name, caption, False, fs_reason,
                            method='refused',
                            active_theme=active_theme or _cur_theme_label(),
                            os_appearance=os_appearance or _cur_os_appearance(),
                        )
                        return
                    app.lift()
                    app.focus_force()
                    app.update_idletasks()
                    app.update()
                    _activate_process_frontmost(os.getpid(), minimize_others=fs_allowed, capture_scope=capture_scope)
                    time.sleep(0.3)
                    out_png = shots_dir / f'{scene_name}.png'
                    ok, detail, method = capture_fullscreen(out_png, capture_scope=capture_scope)
                    add_capture(
                        scene_name, caption, ok, detail,
                        method=method,
                        active_theme=active_theme or _cur_theme_label(),
                        os_appearance=os_appearance or _cur_os_appearance(),
                        window=f'{app.winfo_width()}x{app.winfo_height()}',
                        out_png_rel=f'screenshots/{scene_name}.png',
                    )

                # 1. Light theme (1088x700 focused)
                app.settings['theme'] = 'light'
                app.apply_theme()
                app.lift()
                app.focus_force()
                add_check(
                    'widget_assertions', 'Light theme activates epub-light ttk theme',
                    STATUS_PASS if style.theme_use() == 'epub-light' else STATUS_FAIL,
                    f'ttk.theme_use()={style.theme_use()}',
                )
                _capture_scene('main_light_1088x700', 'Main window — Light theme (1088x700, focused)',
                               title_contains=app_info.APP_NAME)
                if fs_allowed:
                    _capture_desktop_scene('desktop_main_light', 'Full desktop — Light theme (with system menu bar)')

                def _scroll_to_genre_controls():
                    sf_basic = app._scroll_frames[0]
                    app.genre_sel.reflow_bars()
                    app.update_idletasks()
                    total_h = max(1, int(sf_basic.inner.winfo_reqheight()))
                    target_y = max(0, int(app.genre_sel.winfo_y()) - 6)
                    sf_basic.canvas.yview_moveto(min(1.0, target_y / total_h))
                    app.update_idletasks()
                    app.update()

                # 1b. Genre controls scrolled into view (Light)
                try:
                    _scroll_to_genre_controls()
                    _capture_scene('genres_light', 'Genre controls — Light theme (selected, unselected, suggested)',
                                   title_contains=app_info.APP_NAME)
                except Exception as exc:
                    add_capture('genres_light', 'Genre controls — Light theme', False, f'{type(exc).__name__}: {exc}', method='unavailable')

                # 2. Dark theme (1088x700 focused)
                try:
                    app._scroll_frames[0].canvas.yview_moveto(0.0)
                except Exception:
                    pass
                app.settings['theme'] = 'dark'
                app.apply_theme()
                app.lift()
                app.focus_force()
                add_check(
                    'widget_assertions', 'Dark theme activates epub-dark ttk theme',
                    STATUS_PASS if style.theme_use() == 'epub-dark' else STATUS_FAIL,
                    f'ttk.theme_use()={style.theme_use()}',
                )
                _capture_scene('main_dark_1088x700', 'Main window — Dark theme (1088x700, focused)',
                               title_contains=app_info.APP_NAME)
                if fs_allowed:
                    _capture_desktop_scene('desktop_main_dark', 'Full desktop — Dark theme (with system menu bar)')

                # 2b. Genre controls scrolled into view (Dark)
                try:
                    _scroll_to_genre_controls()
                    _capture_scene('genres_dark', 'Genre controls — Dark theme (selected, unselected, suggested)',
                                   title_contains=app_info.APP_NAME)
                    app._scroll_frames[0].canvas.yview_moveto(0.0)
                except Exception as exc:
                    add_capture('genres_dark', 'Genre controls — Dark theme', False, f'{type(exc).__name__}: {exc}', method='unavailable')

                dark_ttk_ok = bool(app.genre_sel._buttons) and all(isinstance(b, ttk.Button) for b in app.genre_sel._buttons)
                add_check(
                    'widget_assertions', 'Dark theme genre chips use styled ttk.Button',
                    STATUS_PASS if dark_ttk_ok else STATUS_FAIL,
                    f'{len(app.genre_sel._buttons)} genre chip button(s) checked',
                )

                # 3. Unfocused window (auxiliary Toplevel holds focus)
                aux = tk.Toplevel(app)
                aux.title('Focus Helper')
                aux.geometry('180x80+1180+80')
                aux.lift()
                aux.focus_force()
                _capture_scene('main_dark_unfocused_1088x700', 'Main window — Dark theme (1088x700, unfocused)',
                               title_contains=app_info.APP_NAME)
                aux.destroy()
                app.lift()
                app.focus_force()

                # 4. System theme preference
                app.settings['theme'] = 'system'
                app.apply_theme()
                resolved = app._resolved_theme()
                _capture_scene('main_system_1088x700', f'Main window — System theme (resolved={resolved}, 1088x700)',
                               title_contains=app_info.APP_NAME)
                if fs_allowed:
                    _capture_desktop_scene('desktop_main_system', f'Full desktop — System theme (resolved={resolved})')

                # 5. Cross-appearance scenarios (macOS OS appearance toggle)
                if sys.platform == 'darwin' and orig_mac_appearance in ('light', 'dark'):
                    ok_d, msg_d = set_macos_appearance(True)
                    if ok_d:
                        app.settings['theme'] = 'light'
                        app.apply_theme(force_reapply=True)
                        _capture_scene('main_light_under_dark_os', 'Light app theme under Dark macOS appearance',
                                       title_contains=app_info.APP_NAME, os_appearance='dark')
                        if fs_allowed:
                            _capture_desktop_scene('desktop_light_under_dark_os', 'Full desktop — Light app under Dark macOS',
                                                   os_appearance='dark')
                    else:
                        add_capture('main_light_under_dark_os', 'Light app theme under Dark OS', False,
                                    f'Could not enable macOS Dark Mode: {msg_d}', method='unavailable', os_appearance='unknown')

                    ok_l, msg_l = set_macos_appearance(False)
                    if ok_l:
                        app.settings['theme'] = 'dark'
                        app.apply_theme(force_reapply=True)
                        _capture_scene('main_dark_under_light_os', 'Dark app theme under Light macOS appearance',
                                       title_contains=app_info.APP_NAME, os_appearance='light')
                        if fs_allowed:
                            _capture_desktop_scene('desktop_dark_under_light_os', 'Full desktop — Dark app under Light macOS',
                                                   os_appearance='light')
                    else:
                        add_capture('main_dark_under_light_os', 'Dark app theme under Light OS', False,
                                    f'Could not enable macOS Light Mode: {msg_l}', method='unavailable', os_appearance='unknown')
                else:
                    reason = 'OS appearance toggle only applicable on macOS' if sys.platform != 'darwin' else 'Current macOS appearance unavailable'
                    add_capture('main_light_under_dark_os', 'Light app theme under Dark OS', False, reason, method='unavailable')
                    add_capture('main_dark_under_light_os', 'Dark app theme under Light OS', False, reason, method='unavailable')

                # 5b. Representative opened menus (File, Metadata, Document, Batch, Help)
                app.settings['theme'] = 'dark'
                app.apply_theme(force_reapply=True)
                app.lift()
                app.focus_force()
                app.update_idletasks()
                app.update()
                if not fs_allowed:
                    for mname in REPRESENTATIVE_MENUS:
                        add_capture(
                            f'menu_{mname.lower()}', f'Opened menu — {mname}',
                            False, fs_reason, method='refused',
                        )
                elif sys.platform == 'darwin':
                    ok_mb, mb_items, mb_detail = _query_macos_menu_bar_items(os.getpid())
                    add_check(
                        'widget_assertions', 'macOS native menu bar accessible via System Events',
                        STATUS_PASS if (ok_mb and all(m in mb_items for m in REPRESENTATIVE_MENUS)) else STATUS_UNAVAILABLE,
                        f'items={mb_items} ({mb_detail})',
                    )
                    if not ok_mb:
                        for mname in REPRESENTATIVE_MENUS:
                            add_capture(
                                f'menu_{mname.lower()}', f'Opened native menu — {mname}',
                                False, f'System Events unavailable: {mb_detail}', method='unavailable',
                            )
                    else:
                        for mname in REPRESENTATIVE_MENUS:
                            ok_open, open_detail = _open_macos_menu(os.getpid(), mname)
                            if ok_open:
                                out_png = shots_dir / f'menu_{mname.lower()}.png'
                                ok_cap, cap_detail, cap_method = capture_fullscreen(out_png, capture_scope=capture_scope)
                                _dismiss_macos_menu()
                                add_capture(
                                    f'menu_{mname.lower()}', f'Opened native menu — {mname}',
                                    ok_cap, cap_detail, method=cap_method,
                                    out_png_rel=f'screenshots/menu_{mname.lower()}.png',
                                )
                            else:
                                add_capture(
                                    f'menu_{mname.lower()}', f'Opened native menu — {mname}',
                                    False, open_detail, method='unavailable',
                                )
                elif sys.platform == 'win32':
                    _activate_process_frontmost(os.getpid(), minimize_others=fs_allowed, capture_scope=capture_scope)
                    spec_idx = {lbl: i for i, (lbl, _k, _m) in enumerate(getattr(app, '_top_menu_specs', ()))}
                    open_fn = getattr(app, '_open_themed_menu', None)
                    close_fn = getattr(app, '_close_themed_menu', None)
                    for mname in REPRESENTATIVE_MENUS:
                        idx = spec_idx.get(mname)
                        if idx is None or open_fn is None:
                            add_capture(f'menu_{mname.lower()}', f'Opened menu — {mname}', False, 'themed menu hook unavailable', method='unavailable')
                            continue
                        try:
                            open_fn(idx)
                            app.update_idletasks()
                            app.update()
                            time.sleep(0.25)
                            out_png = shots_dir / f'menu_{mname.lower()}.png'
                            ok_cap, cap_detail, cap_method = capture_fullscreen(out_png, capture_scope=capture_scope)
                            add_capture(
                                f'menu_{mname.lower()}', f'Opened menu — {mname}',
                                ok_cap, cap_detail, method=cap_method,
                                out_png_rel=f'screenshots/menu_{mname.lower()}.png',
                            )
                        finally:
                            if close_fn is not None:
                                try:
                                    close_fn()
                                    app.update()
                                except Exception:
                                    pass
                else:
                    # Linux (Xvfb + openbox): post the real tk.Menu widget at the top menu bar position.
                    specs = {lbl: (i, m) for i, (lbl, _k, m) in enumerate(getattr(app, '_top_menu_specs', ()))}
                    for mname in REPRESENTATIVE_MENUS:
                        entry = specs.get(mname)
                        if entry is None:
                            add_capture(f'menu_{mname.lower()}', f'Opened menu — {mname}', False, 'menu object missing', method='unavailable')
                            continue
                        idx, menu_obj = entry
                        try:
                            px = max(0, int(app.winfo_rootx()) + idx * 58)
                            py = max(0, int(app.winfo_rooty()) + 2)
                            menu_obj.post(px, py)
                            app.update_idletasks()
                            app.update()
                            time.sleep(0.25)
                            out_png = shots_dir / f'menu_{mname.lower()}.png'
                            ok_cap, cap_detail, cap_method = capture_fullscreen(out_png, capture_scope=capture_scope)
                            add_capture(
                                f'menu_{mname.lower()}', f'Opened menu — {mname}',
                                ok_cap, cap_detail, method=cap_method,
                                out_png_rel=f'screenshots/menu_{mname.lower()}.png',
                            )
                        finally:
                            try:
                                menu_obj.unpost()
                                app.update()
                            except Exception:
                                pass

                # 6. Cover Browser dialog — strictly deterministic offline synthetic candidates (W4)
                app.settings['theme'] = 'dark'
                app.apply_theme()
                orig_bytes = book.cover_bytes() or b''

                def _synthetic_discover_covers(*_args, **_kwargs):
                    return [
                        CoverCandidate(
                            source='Synthetic Local',
                            url='',
                            thumb_url='',
                            width=320,
                            height=480,
                            file_size=len(orig_bytes),
                            raw_bytes=orig_bytes,
                            is_original=True,
                            edition_title='The Synthetic Chronicle (Local Cover)',
                            edition_format='EPUB',
                            language='en',
                        ),
                        CoverCandidate(
                            source='Synthetic Placeholder',
                            url='',
                            thumb_url='',
                            width=0,
                            height=0,
                            file_size=0,
                            raw_bytes=b'',
                            is_original=False,
                            edition_title='Synthetic Text Tile Fallback',
                            edition_format='Paperback',
                            language='en',
                        ),
                    ]

                orig_discover = app.provider.discover_covers
                app.provider.discover_covers = _synthetic_discover_covers
                before_dlgs = list(app._open_dialogs)
                try:
                    dialogs.open_cover_browser(app, book, discover_fn=_synthetic_discover_covers)
                    app.update()
                    cb_dlg = next((d for d in app._open_dialogs if d not in before_dlgs and d.winfo_exists()), None)
                    if cb_dlg is not None:
                        # Wait briefly for worker thread to populate both synthetic tiles.
                        deadline = time.monotonic() + 3.0
                        tile_count = 0
                        while time.monotonic() < deadline and cb_dlg.winfo_exists():
                            cb_dlg.update_idletasks()
                            cb_dlg.update()
                            found_btns = []

                            def _walk(w):
                                for ch in w.winfo_children():
                                    if isinstance(ch, ttk.Button) and str(ch.cget('text')) not in ('Use This Cover', 'Keep Original', 'Cancel', 'Refresh', 'Prev', 'Next', '◀', '▶'):
                                        if isinstance(ch.master, tk.Frame) and getattr(ch.master, '_custom_bg', False):
                                            found_btns.append(ch)
                                    _walk(ch)

                            _walk(cb_dlg)
                            tile_count = len(found_btns)
                            if tile_count >= 2:
                                break
                            time.sleep(0.05)
                        add_check(
                            'widget_assertions', 'Cover Browser renders deterministic synthetic tiles (offline)',
                            STATUS_PASS if tile_count >= 2 else STATUS_FAIL,
                            f'rendered {tile_count} synthetic tile(s) with zero external discovery',
                        )
                        _capture_scene('cover_browser_dark', 'Cover Browser dialog — Dark theme (synthetic)',
                                       target_win=cb_dlg, title_contains='Cover Browser')
                        cb_dlg.destroy()
                    else:
                        add_check('visual_captures', 'cover_browser_dark', STATUS_UNAVAILABLE,
                                  'Cover Browser dialog did not remain open', caption='Cover Browser dialog')
                finally:
                    app.provider.discover_covers = orig_discover
                src_dialogs = Path(dialogs.__file__).read_text('utf-8')
                cb_start = src_dialogs.index('def open_cover_browser(')
                cb_end = src_dialogs.index('\ndef open_review_online(', cb_start)
                no_raw_cb = re.search(r'(?<![A-Za-z0-9_])tk\.Button\(', src_dialogs[cb_start:cb_end]) is None
                add_check(
                    'widget_assertions', 'Cover Browser uses no raw tk.Button widgets',
                    STATUS_PASS if no_raw_cb else STATUS_FAIL,
                    'Verified zero raw tk.Button calls inside open_cover_browser()',
                )

                # 7. Compact responsive layout check (800x600 @ scaling 1.33)
                orig_scaling = app.tk.call('tk', 'scaling')
                try:
                    app.tk.call('tk', 'scaling', 1.33)
                    app.apply_theme()
                    app.geometry('800x600+40+40')
                    app.update_idletasks()
                    app.update()
                    app.toolbar._relayout(790)
                    app._actions_bar.reflow()
                    app.genre_sel.reflow_bars()
                    app.update_idletasks()
                    tb_right = app.toolbar.winfo_rootx() + max(790, app.toolbar.winfo_width()) + 4
                    tb_clipped = [
                        str(b.cget('text')) for b in app.toolbar.buttons
                        if (not b.winfo_ismapped()) or (b.winfo_rootx() + b.winfo_width() > tb_right)
                    ]
                    add_check(
                        'widget_assertions', 'Responsive top toolbar wrapping (800x600, scaling 1.33)',
                        STATUS_PASS if not tb_clipped else STATUS_FAIL,
                        f'tb_w={app.toolbar.winfo_width()}, clipped={tb_clipped or "none"}',
                    )
                    bar_right = app._actions_bar.winfo_rootx() + app._actions_bar.winfo_width() + 1
                    clipped = [
                        str(b.cget('text')) for b in app._actions_bar.buttons
                        if (not b.winfo_ismapped()) or (b.winfo_rootx() + b.winfo_width() > bar_right)
                    ]
                    add_check(
                        'widget_assertions', 'Responsive Actions bar wrapping (800x600, scaling 1.33)',
                        STATUS_PASS if not clipped else STATUS_FAIL,
                        f'bar_w={app._actions_bar.winfo_width()}, clipped={clipped or "none"}',
                    )
                    _capture_scene('main_compact_800x600_scale133', 'Main window — Dark theme (800x600, scaling 1.33)',
                                   title_contains=app_info.APP_NAME)
                finally:
                    app.tk.call('tk', 'scaling', orig_scaling)

                add_check(
                    'widget_assertions', 'Offline synthetic GUI verification made zero external network calls',
                    STATUS_PASS if not blocked_net_calls else STATUS_FAIL,
                    '0 external network attempts' if not blocked_net_calls else f'blocked: {blocked_net_calls[:5]}',
                )

            # 8. Fresh first-launch subprocess captures (mirrors frozen startup without post-hoc apply_theme())
            for st_theme in ('light', 'dark'):
                tcfg = tmp / f'startup_cfg_{st_theme}'
                tcfg.mkdir(parents=True, exist_ok=True)
                (tcfg / 'settings.json').write_text(
                    json.dumps({'setup_wizard_seen': True, 'geometry': '1088x700+40+40', 'theme': st_theme}),
                    encoding='utf-8',
                )
                proc = subprocess.Popen(
                    [sys.executable, str(ROOT / 'main.py'), '--config-dir', str(tcfg), str(ep)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                try:
                    time.sleep(3.2)
                    if proc.poll() is not None:
                        add_capture(
                            f'startup_main_{st_theme}',
                            f'Fresh first-launch subprocess — {st_theme.title()} theme',
                            False, f'subprocess exited prematurely (rc={proc.returncode})',
                            method='unavailable', active_theme=st_theme,
                        )
                    else:
                        out_w = shots_dir / f'startup_main_{st_theme}.png'
                        w_method = _window_method_for_platform()
                        ok_w, det_w = capture_specific_window(out_w, pid=proc.pid)
                        if not ok_w and sys.platform.startswith('linux') and fs_allowed:
                            ok_fb, det_fb, m_fb = capture_fullscreen(out_w, capture_scope=capture_scope)
                            if ok_fb:
                                ok_w, det_w, w_method = True, f'{det_fb} (fallback after window capture: {det_w})', m_fb
                        add_capture(
                            f'startup_main_{st_theme}',
                            f'Fresh first-launch subprocess — {st_theme.title()} theme',
                            ok_w, det_w, method=w_method,
                            active_theme=f'{st_theme} (fresh launch)',
                            out_png_rel=f'screenshots/startup_main_{st_theme}.png',
                        )
                        if fs_allowed:
                            _activate_process_frontmost(proc.pid, minimize_others=fs_allowed, capture_scope=capture_scope)
                            out_d = shots_dir / f'startup_desktop_{st_theme}.png'
                            ok_d, det_d, m_d = capture_fullscreen(out_d, capture_scope=capture_scope)
                            add_capture(
                                f'startup_desktop_{st_theme}',
                                f'Fresh first-launch full desktop — {st_theme.title()} theme',
                                ok_d, det_d, method=m_d,
                                active_theme=f'{st_theme} (fresh launch)',
                                out_png_rel=f'screenshots/startup_desktop_{st_theme}.png',
                            )
                        st_log = tcfg / 'logs' / 'app.log'
                        st_txt = st_log.read_text('utf-8', errors='replace') if st_log.is_file() else ''
                        expected_marker = f'ttk=epub-{st_theme}'
                        add_check(
                            'widget_assertions', f'Fresh launch logs active ttk theme ({st_theme})',
                            STATUS_PASS if expected_marker in st_txt else STATUS_FAIL,
                            next((ln for ln in st_txt.splitlines() if 'Active theme:' in ln), 'missing Active theme log line'),
                        )
                finally:
                    try:
                        proc.terminate()
                        proc.wait(timeout=5)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass

            # 9. Optional explicit HTTPS TLS verification (strictly separate from offline synthetic scenes)
            if run_https_check:
                hres = net_tls.verify_public_https_endpoint()
                add_check(
                    'https_checks', 'Public HTTPS TLS verification (source)',
                    STATUS_PASS if (hres['tls_ok'] and hres.get('transport_verified', True)) else STATUS_FAIL,
                    f'backend={hres["backend"]} http_status={hres["http_status"]} endpoint_ok={hres.get("endpoint_ok")} {hres["detail"]}',
                )
            else:
                add_check('https_checks', 'Public HTTPS TLS verification (source)', STATUS_UNAVAILABLE,
                          'Disabled by --no-https-check')
        finally:
            app.closing.set()
            app.destroy()
            if sys.platform == 'darwin' and orig_mac_appearance in ('light', 'dark'):
                set_macos_appearance(orig_mac_appearance == 'dark')

        log_path = cfg / 'logs' / 'app.log'
        if log_path.is_file():
            results['app_log'] = sanitize_public_text(log_path.read_text('utf-8', errors='replace'), extra_paths=[('<TEMP>', tmp)])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    return results


# ---------------------------------------------------------------------------
# Frozen / official release-artifact runner
# ---------------------------------------------------------------------------

def run_frozen_verification(
    out_dir: Path,
    *,
    executable: Path | None = None,
    archive: Path | None = None,
    checksums: Path | None = None,
    run_https_check: bool = True,
    provenance: dict | None = None,
    require_native_truststore: bool = True,
    capture_scope: str = CAPTURE_SCOPE_WINDOW_ONLY,
) -> dict:
    shots_dir = out_dir / 'screenshots'
    shots_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix='epub_mm_vis_frz_'))
    orig_mac_appearance = get_macos_appearance()
    fs_allowed, fs_reason = is_fullscreen_capture_authorized(capture_scope)
    env_info = _collect_env_info(capture_scope=capture_scope, os_appearance=orig_mac_appearance)
    prov = dict(provenance or {})
    prov.setdefault('verifier_sha', _current_verifier_sha())
    if archive is not None and Path(archive).is_file():
        prov.setdefault('tested_archive', Path(archive).name)
        prov.setdefault('tested_archive_sha256', sha256_file(Path(archive)))
    results = {
        'mode': 'frozen',
        'generated_at': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'provenance': prov,
        'environment': env_info,
        'widget_assertions': [],
        'visual_captures': [],
        'frozen_checks': [],
        'https_checks': [],
        'diagnostics': '',
        'app_log': '',
    }

    def add_check(bucket, name, status, detail, **extra):
        entry = {'name': name, 'status': status, 'detail': sanitize_public_text(detail, extra_paths=[('<TEMP>', tmp)])}
        entry.update(extra)
        results[bucket].append(entry)

    def add_capture(scene_name, caption, status, detail, *, method, active_theme='', os_appearance='', out_png_rel=''):
        ok = (status == STATUS_PASS)
        add_check(
            'visual_captures', scene_name, status, detail,
            file=out_png_rel if ok else '',
            caption=caption,
            capture_method=method,
            active_theme=active_theme or env_info.get('active_theme', 'unknown'),
            os_appearance=os_appearance or env_info.get('os_appearance', 'unknown'),
            visual_review=VISUAL_REVIEW_REQUIRED if ok else VISUAL_REVIEW_NOT_CAPTURED,
        )

    try:
        exe = executable
        if archive is not None:
            ext_dir = tmp / 'unpacked'
            try:
                extract_release_archive(archive, ext_dir, checksums_path=checksums)
                add_check(
                    'frozen_checks', 'Archive checksum & safe extraction',
                    STATUS_PASS,
                    f'Extracted {archive.name}' + (' (SHA-256 verified)' if checksums else ''),
                )
            except Exception as exc:
                add_check('frozen_checks', 'Archive checksum & safe extraction', STATUS_FAIL, str(exc))
                return results
            exe = locate_frozen_executable(ext_dir)
        if exe is None or not Path(exe).is_file():
            add_check('frozen_checks', 'Frozen executable exists', STATUS_FAIL, f'Executable not found: {exe}')
            return results
        exe = Path(exe).resolve()
        add_check('frozen_checks', 'Frozen executable located', STATUS_PASS, exe.name)

        ep = create_synthetic_epub(tmp)
        cfg = tmp / 'cfg'
        cfg.mkdir(parents=True, exist_ok=True)
        ver_file = tmp / 'version.txt'
        diag_file = tmp / 'diagnostics.txt'
        https_file = tmp / 'https_verify.json'

        # 1. --version (prefer --version-out file for console=False Windows executables)
        p_ver = subprocess.run(
            [str(exe), '--version', '--version-out', str(ver_file)],
            capture_output=True, text=True, timeout=20,
        )
        ver_text = ver_file.read_text('utf-8', errors='replace').strip() if ver_file.is_file() else ''
        if not ver_text:
            ver_text = (p_ver.stdout or '').strip()
        add_check(
            'frozen_checks', 'Frozen --version',
            STATUS_PASS if p_ver.returncode == 0 and bool(ver_text) else STATUS_FAIL,
            f'rc={p_ver.returncode} version={ver_text or "(empty)"}',
        )

        # 2. Offline --gui-smoke-test --diagnostics-out
        p_smoke = subprocess.run(
            [str(exe), '--config-dir', str(cfg), '--gui-smoke-test', '--diagnostics-out', str(diag_file), str(ep)],
            capture_output=True, text=True, timeout=90,
        )
        add_check(
            'frozen_checks', 'Frozen offline --gui-smoke-test',
            STATUS_PASS if p_smoke.returncode == 0 else STATUS_FAIL,
            f'rc={p_smoke.returncode} {((p_smoke.stdout or "") + " " + (p_smoke.stderr or "")).strip()[:240]}',
        )

        diag_raw = diag_file.read_text('utf-8', errors='replace') if diag_file.is_file() else ''
        results['diagnostics'] = sanitize_public_text(diag_raw, extra_paths=[('<TEMP>', tmp)])
        if diag_raw:
            add_check(
                'frozen_checks', 'Frozen execution mode & Pillow diagnostics',
                STATUS_PASS if ('Packaged executable' in diag_raw and 'Pillow=' in diag_raw and 'Pillow=not installed' not in diag_raw) else STATUS_FAIL,
                next((ln for ln in diag_raw.splitlines() if ln.startswith('Dependencies:')), 'missing Dependencies line'),
            )
            tls_diag_ok, tls_diag_detail = _validate_frozen_diagnostics(
                diag_raw, require_native_truststore=require_native_truststore,
            )
            add_check(
                'frozen_checks', 'Frozen truststore & certifi diagnostics',
                STATUS_PASS if tls_diag_ok else STATUS_FAIL,
                tls_diag_detail,
            )
            java_line = next((ln for ln in diag_raw.splitlines() if 'Java available:' in ln), '')
            add_check(
                'frozen_checks', 'Frozen Java runtime detection',
                STATUS_PASS if java_line else STATUS_FAIL,
                java_line or 'missing Java availability line',
            )
            for ln in diag_raw.splitlines():
                if ln.startswith('Tcl/Tk:') or 'Tcl/Tk:' in ln:
                    env_info['tcl_tk'] = ln.split('Tcl/Tk:', 1)[1].strip()
                if 'Tk scaling:' in ln:
                    env_info['tk_scaling'] = ln.split('Tk scaling:', 1)[1].strip()
                if ln.startswith('Display:'):
                    env_info['screen'] = ln.split('Display:', 1)[1].split('|', 1)[0].strip()
                if ln.startswith('Theme:'):
                    env_info['active_theme'] = ln.split('Theme:', 1)[1].strip()
        else:
            add_check('frozen_checks', 'Frozen diagnostics output', STATUS_FAIL, 'diagnostics file was not created')

        # 3. Public HTTPS TLS verification (explicit, credential-free; prefers structured JSON file)
        if run_https_check:
            p_tls = subprocess.run(
                [str(exe), '--config-dir', str(cfg), '--verify-https', '--verify-https-out', str(https_file)],
                capture_output=True, text=True, timeout=30,
            )
            if https_file.is_file():
                try:
                    hdata = json.loads(https_file.read_text('utf-8', errors='replace'))
                    h_ok = (
                        p_tls.returncode == 0
                        and hdata.get('tls_ok') is True
                        and hdata.get('transport_verified') is True
                        and hdata.get('backend') not in (None, '', 'none', 'env-invalid')
                    )
                    h_detail = (
                        f'rc={p_tls.returncode} backend={hdata.get("backend")} '
                        f'tls_ok={hdata.get("tls_ok")} endpoint_ok={hdata.get("endpoint_ok")} '
                        f'http_status={hdata.get("http_status")} {hdata.get("detail", "")}'
                    )
                except Exception as exc:
                    h_ok = False
                    h_detail = f'invalid --verify-https-out JSON ({type(exc).__name__}: {exc})'
            else:
                out_tls = (p_tls.stdout or p_tls.stderr or '').strip()
                h_ok = (p_tls.returncode == 0 and 'tls_ok=True' in out_tls)
                h_detail = f'rc={p_tls.returncode} {out_tls or "(empty output)"}'
            add_check(
                'https_checks', 'Frozen --verify-https (public endpoint)',
                STATUS_PASS if h_ok else STATUS_FAIL,
                h_detail,
            )
        else:
            add_check('https_checks', 'Frozen --verify-https (public endpoint)', STATUS_UNAVAILABLE,
                      'Disabled by --no-https-check')

        # 4. Verify app.log exists, non-empty, contains startup INFO
        log_file = cfg / 'logs' / 'app.log'
        log_raw = log_file.read_text('utf-8', errors='replace') if log_file.is_file() else ''
        results['app_log'] = sanitize_public_text(log_raw, extra_paths=[('<TEMP>', tmp)])
        add_check(
            'frozen_checks', 'Frozen app.log startup banner',
            STATUS_PASS if (log_raw and '[INFO] epub_editor.app: Starting' in log_raw) else STATUS_FAIL,
            f'bytes={len(log_raw.encode("utf-8"))}',
        )

        # 5. Live frozen captures (Light, Dark, System themes)
        for theme_name in ('light', 'dark', 'system'):
            tcfg = tmp / f'cfg_{theme_name}'
            tcfg.mkdir(parents=True, exist_ok=True)
            (tcfg / 'settings.json').write_text(
                json.dumps({'setup_wizard_seen': True, 'geometry': '1088x700+40+40', 'theme': theme_name}),
                encoding='utf-8',
            )
            proc = subprocess.Popen(
                [str(exe), '--config-dir', str(tcfg), str(ep)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            try:
                time.sleep(3.2)
                if proc.poll() is not None:
                    add_capture(
                        f'frozen_main_{theme_name}',
                        f'Frozen app — {theme_name.title()} theme',
                        STATUS_FAIL,
                        f'Frozen app exited prematurely (rc={proc.returncode})',
                        method='unavailable',
                        active_theme=f'{theme_name} (pref={theme_name})',
                    )
                else:
                    out_png = shots_dir / f'frozen_main_{theme_name}.png'
                    w_method = _window_method_for_platform()
                    ok, detail = capture_specific_window(out_png, pid=proc.pid)
                    if not ok and sys.platform.startswith('linux') and fs_allowed:
                        ok_fb, det_fb, m_fb = capture_fullscreen(out_png, capture_scope=capture_scope)
                        if ok_fb:
                            ok, detail, w_method = True, f'{det_fb} (fallback after window capture: {detail})', m_fb
                    add_capture(
                        f'frozen_main_{theme_name}',
                        f'Frozen app — {theme_name.title()} theme (1088x700)',
                        STATUS_PASS if ok else STATUS_UNAVAILABLE,
                        f'Frozen app ({theme_name}): {detail}',
                        method=w_method,
                        active_theme=f'{theme_name} (pref={theme_name})',
                        out_png_rel=f'screenshots/frozen_main_{theme_name}.png',
                    )
                    if fs_allowed:
                        _activate_process_frontmost(proc.pid, minimize_others=fs_allowed, capture_scope=capture_scope)
                        out_desk = shots_dir / f'frozen_desktop_{theme_name}.png'
                        ok_d, det_d, m_d = capture_fullscreen(out_desk, capture_scope=capture_scope)
                        add_capture(
                            f'frozen_desktop_{theme_name}',
                            f'Frozen app full desktop — {theme_name.title()} theme',
                            STATUS_PASS if ok_d else STATUS_UNAVAILABLE,
                            f'Frozen desktop ({theme_name}): {det_d}',
                            method=m_d,
                            active_theme=f'{theme_name} (pref={theme_name})',
                            out_png_rel=f'screenshots/frozen_desktop_{theme_name}.png',
                        )
            finally:
                try:
                    proc.terminate()
                    proc.wait(timeout=5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    return results


# ---------------------------------------------------------------------------
# Environment & Report Rendering (JSON, Markdown, HTML)
# ---------------------------------------------------------------------------

def _collect_env_info(
    *,
    capture_scope: str = CAPTURE_SCOPE_WINDOW_ONLY,
    os_appearance: str | None = None,
) -> dict:
    fs_allowed, fs_reason = is_fullscreen_capture_authorized(capture_scope)
    return {
        'os': f'{platform.system()} {platform.release()}',
        'arch': platform.machine() or 'unknown',
        'python': sys.version.split()[0],
        'platform_tag': sys.platform,
        'tcl_tk': 'unknown',
        'tk_scaling': 'unknown',
        'screen': 'unknown',
        'os_appearance': os_appearance or 'default',
        'active_theme': 'unknown',
        'capture_scope': capture_scope,
        'fullscreen_authorized': fs_allowed,
        'fullscreen_auth_detail': fs_reason,
    }


def _count_statuses(results: dict) -> dict[str, int]:
    counts = {STATUS_PASS: 0, STATUS_FAIL: 0, STATUS_UNAVAILABLE: 0}
    for bucket in ('widget_assertions', 'frozen_checks', 'https_checks', 'visual_captures'):
        for item in results.get(bucket, []):
            st = item.get('status', STATUS_UNAVAILABLE)
            counts[st] = counts.get(st, 0) + 1
    return counts


def render_reports(results: dict, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    counts = _count_statuses(results)
    env = results.get('environment', {})
    results['summary_counts'] = counts

    (out_dir / 'report.json').write_text(json.dumps(results, indent=2), encoding='utf-8')
    if results.get('diagnostics'):
        (out_dir / 'diagnostics.txt').write_text(results['diagnostics'] + '\n', encoding='utf-8')
    if results.get('app_log'):
        (out_dir / 'app.log').write_text(results['app_log'] + '\n', encoding='utf-8')

    # Markdown summary (also written to $GITHUB_STEP_SUMMARY)
    prov = results.get('provenance') or {}
    prov_lines = []
    if prov:
        prov_lines = [
            f'- **Verifier revision:** `{prov.get("verifier_sha", "unknown")}`',
            f'- **Tested revision:** `{prov.get("tested_head_sha", "unknown")}`',
        ]
        if prov.get('head_branch'):
            prov_lines.append(f'- **Tested tag/branch:** `{prov["head_branch"]}`')
        if prov.get('run_id'):
            prov_lines.append(f'- **Producer workflow run ID:** `{prov["run_id"]}`')
        if prov.get('tested_archive'):
            prov_lines.append(f'- **Tested archive:** `{prov["tested_archive"]}` (`{prov.get("tested_archive_sha256", "unknown")}`)')
        if prov.get('checksum_source'):
            prov_lines.append(f'- **Checksum source:** `{prov["checksum_source"]}`')
    lines = [
        f'# GUI & Visual Verification — `{results.get("mode", "unknown")}` ({env.get("os", "")} / {env.get("arch", "")})',
        '',
        f'- **Generated:** {results.get("generated_at", "")}',
        *prov_lines,
        f'- **Python:** {env.get("python", "unknown")} | **Tcl/Tk:** {env.get("tcl_tk", "unknown")} | **Tk scaling:** {env.get("tk_scaling", "unknown")} | **Screen:** {env.get("screen", "unknown")}',
        f'- **Theme:** {env.get("active_theme", "unknown")} | **OS appearance:** {env.get("os_appearance", "unknown")} | **Capture scope:** `{env.get("capture_scope", CAPTURE_SCOPE_WINDOW_ONLY)}` (full-screen authorized: `{env.get("fullscreen_authorized", False)}`)',
        f'- **Counts:** **{counts[STATUS_PASS]} passed** · **{counts[STATUS_FAIL]} failed** · **{counts[STATUS_UNAVAILABLE]} unavailable**',
        '',
    ]
    sections = (
        ('Frozen Application Verification', 'frozen_checks'),
        ('HTTPS / TLS Verification', 'https_checks'),
        ('Automated Widget & Layout Assertions', 'widget_assertions'),
        ('Actual Rendered Screenshots', 'visual_captures'),
    )
    for title, key in sections:
        items = results.get(key) or []
        if not items:
            continue
        if key == 'visual_captures':
            lines.extend([f'## {title}', '', '| Check | Capture Status | Visual Review | Capture Method | Theme / OS | Detail |', '|---|---|---|---|---|---|'])
            for it in items:
                detail_cell = str(it.get('detail', '')).replace('|', '\\|')
                method_cell = str(it.get('capture_method', 'unknown')).replace('|', '\\|')
                theme_os = f'{it.get("active_theme", "unknown")} / {it.get("os_appearance", "unknown")}'.replace('|', '\\|')
                vrev = str(it.get('visual_review', VISUAL_REVIEW_REQUIRED if it.get('status') == STATUS_PASS else VISUAL_REVIEW_NOT_CAPTURED))
                lines.append(f'| `{it["name"]}` | **{it["status"]}** | `{vrev}` | `{method_cell}` | {theme_os} | {detail_cell} |')
        else:
            lines.extend([f'## {title}', '', '| Check | Status | Detail |', '|---|---|---|'])
            for it in items:
                detail_cell = str(it.get('detail', '')).replace('|', '\\|')
                lines.append(f'| `{it["name"]}` | **{it["status"]}** | {detail_cell} |')
        lines.append('')

    lines.extend([
        '## Acceptance Boundaries',
        '',
        '- **Successful image capture is distinct from visual correctness:** `PASSED` on a screenshot check means a non-blank image was captured; every captured PNG is marked `HUMAN_REVIEW_REQUIRED` until visually inspected.',
        '- **Automated widget assertions** verify programmatic properties, styles, diagnostics, and wrapping math only.',
        '- **Actual rendered screenshots** are validated non-blank PNGs captured on the runner; `UNAVAILABLE` captures are **never** counted as passing visual tests.',
        '- **Full-screen capture policy:** Disabled by default locally and on self-hosted runners; permitted only with explicit CLI `--capture-scope window-and-fullscreen`, workflow opt-in env marker `EPUB_MM_ALLOW_FULLSCREEN_CAPTURE=1`, and `RUNNER_ENVIRONMENT=github-hosted`.',
        '- **Frozen application verification** tests the packaged executable without rebuilding it.',
        '- **Native interactive desktop testing** (especially macOS Retina / OS Dark Mode / VoiceOver / manual mouse & trackpad workflows) is **not** replaced by automated runner captures.',
        '- All uploaded logs, diagnostics, and fixtures use synthetic data only with local paths and secrets redacted.',
        '',
    ])
    (out_dir / 'report.md').write_text('\n'.join(lines), encoding='utf-8')

    # Self-contained HTML report with relative links to captured PNGs
    cards = []
    for it in results.get('visual_captures', []):
        if it.get('status') == STATUS_PASS and it.get('file'):
            cap = html.escape(it.get('caption') or it['name'])
            fn = html.escape(it['file'])
            det = html.escape(it.get('detail', ''))
            mth = html.escape(str(it.get('capture_method', 'unknown')))
            vrev = html.escape(str(it.get('visual_review', VISUAL_REVIEW_REQUIRED)))
            cards.append(
                f'<figure style="margin:12px 0;padding:10px;border:1px solid #d0d7de;border-radius:6px">'
                f'<figcaption style="font-weight:600;margin-bottom:6px">{cap} '
                f'<span style="font-weight:400;color:#57606a">[{mth} &middot; {vrev}] ({det})</span></figcaption>'
                f'<img src="{fn}" alt="{cap}" style="max-width:100%;height:auto;border:1px solid #ccc"/></figure>'
            )
    rows_html = []
    for title, key in sections:
        items = results.get(key) or []
        if not items:
            continue
        if key == 'visual_captures':
            rows_html.append(f'<h2>{html.escape(title)}</h2><table><thead><tr><th>Check</th><th>Capture Status</th><th>Visual Review</th><th>Method</th><th>Theme / OS</th><th>Detail</th></tr></thead><tbody>')
            for it in items:
                color = {'PASSED': '#1a7f37', 'FAILED': '#cf222e', 'UNAVAILABLE': '#9a6700'}.get(it['status'], '#57606a')
                vrev = str(it.get('visual_review', VISUAL_REVIEW_REQUIRED if it.get('status') == STATUS_PASS else VISUAL_REVIEW_NOT_CAPTURED))
                rows_html.append(
                    f'<tr><td><code>{html.escape(it["name"])}</code></td>'
                    f'<td style="color:{color};font-weight:600">{html.escape(it["status"])}</td>'
                    f'<td><code>{html.escape(vrev)}</code></td>'
                    f'<td><code>{html.escape(str(it.get("capture_method", "unknown")))}</code></td>'
                    f'<td>{html.escape(str(it.get("active_theme", "unknown")))} / {html.escape(str(it.get("os_appearance", "unknown")))}</td>'
                    f'<td>{html.escape(str(it.get("detail", "")))}</td></tr>'
                )
        else:
            rows_html.append(f'<h2>{html.escape(title)}</h2><table><thead><tr><th>Check</th><th>Status</th><th>Detail</th></tr></thead><tbody>')
            for it in items:
                color = {'PASSED': '#1a7f37', 'FAILED': '#cf222e', 'UNAVAILABLE': '#9a6700'}.get(it['status'], '#57606a')
                rows_html.append(
                    f'<tr><td><code>{html.escape(it["name"])}</code></td>'
                    f'<td style="color:{color};font-weight:600">{html.escape(it["status"])}</td>'
                    f'<td>{html.escape(str(it.get("detail", "")))}</td></tr>'
                )
        rows_html.append('</tbody></table>')

    prov_html = ''
    if prov:
        prov_html = (
            f'<p><strong>Verifier SHA:</strong> <code>{html.escape(str(prov.get("verifier_sha", "unknown")))}</code> &middot; '
            f'<strong>Tested SHA:</strong> <code>{html.escape(str(prov.get("tested_head_sha", "unknown")))}</code>'
            + (f' &middot; <strong>Tag/Branch:</strong> <code>{html.escape(str(prov["head_branch"]))}</code>' if prov.get('head_branch') else '')
            + (f' &middot; <strong>Run ID:</strong> <code>{html.escape(str(prov["run_id"]))}</code>' if prov.get('run_id') else '')
            + (f' &middot; <strong>Archive:</strong> <code>{html.escape(str(prov["tested_archive"]))}</code>' if prov.get('tested_archive') else '')
            + '</p>'
        )
    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"/><title>EPUB MetaManager Visual Verification — {html.escape(env.get("os", ""))}</title>
<style>body{{font-family:system-ui,-apple-system,sans-serif;max-width:1120px;margin:24px auto;padding:0 16px;color:#24292f}}
table{{border-collapse:collapse;width:100%;margin:8px 0 20px}}th,td{{border:1px solid #d0d7de;padding:6px 10px;text-align:left;vertical-align:top}}
th{{background:#f6f8fa}}code{{background:#f6f8fa;padding:1px 4px;border-radius:3px}}
.note{{background:#fff8c5;border:1px solid #d4a72c;padding:10px 14px;border-radius:6px;margin:16px 0}}</style></head>
<body>
<h1>EPUB MetaManager — GUI &amp; Visual Verification ({html.escape(results.get("mode", ""))})</h1>
{prov_html}
<p><strong>Platform:</strong> {html.escape(env.get("os", ""))} ({html.escape(env.get("arch", ""))}) &middot;
<strong>Python:</strong> {html.escape(env.get("python", ""))} &middot;
<strong>Tcl/Tk:</strong> {html.escape(env.get("tcl_tk", ""))} &middot;
<strong>Tk scaling:</strong> {html.escape(env.get("tk_scaling", ""))}</p>
<p><strong>Summary:</strong> {counts[STATUS_PASS]} passed &middot; {counts[STATUS_FAIL]} failed &middot; {counts[STATUS_UNAVAILABLE]} unavailable</p>
<div class="note"><strong>Acceptance boundaries:</strong> Automated widget assertions, validated screenshots, and frozen smoke checks do not replace interactive desktop testing on physical macOS hardware. Unavailable captures are never counted as passing.</div>
{''.join(rows_html)}
<h2>Captured Screenshots</h2>
{''.join(cards) if cards else '<p><em>No validated screenshots were captured in this environment.</em></p>'}
</body></html>
"""
    (out_dir / 'report.html').write_text(html_doc, encoding='utf-8')


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='Cross-platform GUI & visual verification harness.')
    ap.add_argument('--mode', choices=('source', 'frozen'), required=True)
    ap.add_argument('--output-dir', required=True, help='Directory to write report.md/html/json and screenshots/')
    ap.add_argument('--executable', default=None, help='Path to frozen executable (frozen mode).')
    ap.add_argument('--archive', default=None, help='Path to official .zip/.tar.gz release artifact (frozen mode).')
    ap.add_argument('--checksums', default=None, help='Optional SHA256SUMS.txt for verifying --archive.')
    ap.add_argument('--provenance-json', default=None, help='Optional producer-verified provenance.json to embed in reports.')
    ap.add_argument('--run-https-check', action='store_true', default=False, help='Perform explicit credential-free HTTPS TLS check.')
    ap.add_argument('--require-screenshots', action='store_true', default=False, help='Fail if zero validated screenshots were captured.')
    ap.add_argument(
        '--capture-scope',
        choices=(CAPTURE_SCOPE_WINDOW_ONLY, CAPTURE_SCOPE_WINDOW_AND_FULLSCREEN),
        default=CAPTURE_SCOPE_WINDOW_ONLY,
        help='Screenshot capture scope (window-only by default; full-screen additionally requires isolated GitHub-hosted runner + workflow env opt-in).',
    )
    args = ap.parse_args(argv)

    prov = None
    if args.provenance_json:
        prov_path = Path(args.provenance_json)
        if prov_path.is_file():
            prov = json.loads(prov_path.read_text('utf-8'))

    out_dir = Path(args.output_dir).resolve()
    if args.mode == 'source':
        results = run_source_verification(
            out_dir,
            run_https_check=args.run_https_check,
            provenance=prov,
            capture_scope=args.capture_scope,
        )
    else:
        results = run_frozen_verification(
            out_dir,
            executable=Path(args.executable) if args.executable else None,
            archive=Path(args.archive) if args.archive else None,
            checksums=Path(args.checksums) if args.checksums else None,
            run_https_check=args.run_https_check,
            provenance=prov,
            capture_scope=args.capture_scope,
        )

    render_reports(results, out_dir)
    counts = results['summary_counts']
    print(
        f'Visual verification complete ({args.mode}): '
        f'passed={counts[STATUS_PASS]} failed={counts[STATUS_FAIL]} unavailable={counts[STATUS_UNAVAILABLE]} '
        f'-> {out_dir / "report.md"}'
    )
    if counts[STATUS_FAIL] > 0:
        return 1
    if args.require_screenshots and not any(
        c.get('status') == STATUS_PASS for c in results.get('visual_captures', [])
    ):
        print('ERROR: --require-screenshots set but zero validated screenshots were captured.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
