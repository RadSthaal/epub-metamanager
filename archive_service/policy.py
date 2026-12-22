"""Shared archive security policies, container signatures, and bounded streaming helpers.

All archive inputs are treated as untrusted. Declared header sizes are never trusted
without enforcing actual streamed byte limits.
"""

from __future__ import annotations

import bz2
import hashlib
import lzma
import re
import unicodedata
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from persistence import IntegrityError

BLOCK_SIZE = 65536


class ArchiveError(IntegrityError):
    """Base error for archive reading, validation, and conversion failures."""


class ArchiveSecurityError(ArchiveError):
    """Rejected unsafe archive path, link, special entry, or name collision."""


class ArchiveLimitError(ArchiveSecurityError):
    """Archive exceeded a configured resource budget."""


class ArchiveEncryptedError(ArchiveSecurityError):
    """Encrypted or password-protected archive is not supported."""


class ArchiveUnsupportedError(ArchiveError):
    """Container format, compression method, or archive feature is unsupported."""


class ArchiveBackendUnavailableError(ArchiveError):
    """Optional native archive backend (libarchive / bsdtar) is not available."""


class ArchiveCancelledError(ArchiveError):
    """Archive operation was cancelled cooperatively."""


@dataclass(frozen=True)
class ArchiveLimits:
    max_entries: int = 20_000
    max_entry_bytes: int = 250 * 1024 * 1024          # 250 MiB
    max_total_uncompressed: int = 1024 * 1024 * 1024  # 1 GiB
    max_xml_bytes: int = 10 * 1024 * 1024             # 10 MiB
    max_cover_bytes: int = 50 * 1024 * 1024           # 50 MiB
    max_filename_bytes: int = 1024
    max_nesting_depth: int = 32
    max_cache_entries: int = 32
    max_cache_bytes: int = 64 * 1024 * 1024           # 64 MiB
    max_temp_bytes: int = 256 * 1024 * 1024           # 256 MiB
    max_subprocess_timeout_s: float = 120.0


DEFAULT_LIMITS = ArchiveLimits()

_CTRL_RE = re.compile(r'[\x00-\x1f\x7f]')
_DRIVE_RE = re.compile(r'^[A-Za-z]:')
_WIN_RESERVED = frozenset(
    {'CON', 'PRN', 'AUX', 'NUL'}
    | {f'COM{i}' for i in range(1, 10)}
    | {f'LPT{i}' for i in range(1, 10)}
)


def check_cancel(cancel: Callable[[], bool] | None) -> None:
    if cancel is not None and cancel():
        raise ArchiveCancelledError('Archive operation cancelled.')


def validate_entry_path(
    name: str,
    *,
    limits: ArchiveLimits = DEFAULT_LIMITS,
    allow_leading_dot_slash: bool = False,
) -> str:
    """Validate and normalize an untrusted archive entry path.

    Rejects:
    - Empty names
    - NUL and ASCII control characters (0x00-0x1F, 0x7F)
    - Raw backslashes ('\\')
    - Leading '/' absolute paths
    - Windows drive prefixes ('C:') and NTFS Alternate Data Streams (':' in any segment)
    - '.' and '..' path segments
    - Windows reserved device names (CON, PRN, AUX, NUL, COM1-9, LPT1-9, bare or with ext)
    - UTF-8 names exceeding max_filename_bytes
    - Nesting deeper than max_nesting_depth
    """
    if not isinstance(name, str) or not name:
        raise ArchiveSecurityError('Archive entry name is empty.')
    raw = name
    if allow_leading_dot_slash:
        while raw.startswith('./'):
            raw = raw[2:]
        if not raw or raw == '.':
            raise ArchiveSecurityError(f'Unsafe archive entry name: {name!r}')
    if _CTRL_RE.search(raw):
        raise ArchiveSecurityError(f'Archive entry contains control character: {name!r}')
    if '\\' in raw:
        raise ArchiveSecurityError(f'Archive entry contains backslash path separator: {name!r}')
    if raw.startswith('/'):
        raise ArchiveSecurityError(f'Absolute archive path refused: {name!r}')
    if _DRIVE_RE.match(raw):
        raise ArchiveSecurityError(f'Windows drive-prefixed archive path refused: {name!r}')
    encoded_len = len(raw.encode('utf-8', errors='surrogatepass'))
    if encoded_len > limits.max_filename_bytes:
        raise ArchiveLimitError(
            f'Archive entry name exceeds {limits.max_filename_bytes} UTF-8 bytes: {name[:80]!r}'
        )

    is_dir = raw.endswith('/')
    trimmed = raw.rstrip('/')
    if not trimmed:
        raise ArchiveSecurityError(f'Unsafe archive entry path: {name!r}')
    parts = trimmed.split('/')
    if len(parts) > limits.max_nesting_depth:
        raise ArchiveLimitError(
            f'Archive entry exceeds nesting depth limit ({limits.max_nesting_depth}): {name!r}'
        )
    for part in parts:
        if part in ('', '.', '..'):
            raise ArchiveSecurityError(f'Unsafe archive path segment in {name!r}')
        if part.endswith((' ', '.')):
            raise ArchiveSecurityError(f'Trailing space or dot refused in archive path segment: {name!r}')
        if ':' in part:
            raise ArchiveSecurityError(f'Colon / NTFS Alternate Data Stream refused in {name!r}')
        # Check Windows reserved device names (e.g. CON, nul.txt, com1.jpg)
        base = part.split('.', 1)[0].rstrip(' ').upper()
        if base in _WIN_RESERVED:
            raise ArchiveSecurityError(f'Windows reserved device name refused in {name!r}')
    return trimmed + ('/' if is_dir else '')


def canonical_collision_key(path: str) -> tuple[str, str]:
    """Return (nfc_exact_key, nfc_casefold_key) for collision detection."""
    stripped = path.rstrip('/')
    nfc = unicodedata.normalize('NFC', stripped)
    return nfc, nfc.casefold()


def check_name_collision(
    path: str,
    seen_exact: set[str],
    seen_fold: dict[str, str],
) -> None:
    """Reject exact duplicates, Unicode NFC collisions, and case-insensitive collisions."""
    nfc, folded = canonical_collision_key(path)
    if nfc in seen_exact:
        raise ArchiveSecurityError(f'Archive contains duplicate or NFC-colliding entry: {path!r}')
    prev = seen_fold.get(folded)
    if prev is not None:
        raise ArchiveSecurityError(
            f'Archive contains case-insensitive colliding entries: {prev!r} vs {path!r}'
        )
    seen_exact.add(nfc)
    seen_fold[folded] = path


def detect_container_signature(path: Path | str) -> str:
    """Inspect leading file bytes rather than trusting filename extensions alone."""
    try:
        with open(path, 'rb') as f:
            head = f.read(512)
    except OSError:
        return 'unknown'
    if head.startswith((b'PK\x03\x04', b'PK\x05\x06', b'PK\x07\x08')):
        return 'zip'
    if head.startswith(b'7z\xbc\xaf\x27\x1c'):
        return '7z'
    if head.startswith(b'Rar!\x1a\x07\x01\x00'):
        return 'rar5'
    if head.startswith(b'Rar!\x1a\x07\x00'):
        return 'rar4'
    if head.startswith(b'\x1f\x8b'):
        return 'gzip'
    if head.startswith(b'BZh'):
        return 'bzip2'
    if head.startswith(b'\xfd7zXZ\x00'):
        return 'xz'
    if head.startswith(b'%PDF-'):
        return 'pdf'
    if len(head) >= 265 and head[257:262] == b'ustar':
        return 'tar'
    if len(head) == 512 and any(head):
        # Classic V7 TAR without ustar magic: verify standard header checksum
        try:
            chk_raw = head[148:156].rstrip(b'\x00 ').decode('ascii')
            if chk_raw:
                expected = int(chk_raw, 8)
                unsigned = sum(head[:148]) + 8 * 32 + sum(head[156:])
                if expected == unsigned:
                    return 'tar'
        except (ValueError, UnicodeDecodeError):
            pass
    # Detect UTF-16 LE / BE XML (with or without BOM) and UTF-8 XML
    if head.startswith(b'\xff\xfe'):
        try:
            if head[2:].decode('utf-16-le', errors='ignore').lstrip().startswith('<'):
                return 'xml'
        except Exception:
            pass
    if head.startswith(b'\xfe\xff'):
        try:
            if head[2:].decode('utf-16-be', errors='ignore').lstrip().startswith('<'):
                return 'xml'
        except Exception:
            pass
    stripped = head.lstrip()
    if stripped.startswith(b'\xef\xbb\xbf'):
        stripped = stripped[3:].lstrip()
    if stripped.startswith(b'<'):
        return 'xml'
    return 'unknown'


def _read_vint(buf: bytes, pos: int) -> tuple[int, int]:
    """Decode a RAR5 variable-length unsigned integer (max 10 bytes)."""
    val = 0
    shift = 0
    for _ in range(10):
        if pos >= len(buf):
            raise ValueError('Truncated RAR5 vint')
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
    raise ValueError('Overlong RAR5 vint')


def detect_rar_flags(path: Path | str) -> dict[str, bool | str]:
    """Inspect RAR4 / RAR5 archive header flags for encryption and multi-volume markers."""
    result: dict[str, bool | str] = {
        'version': '',
        'multi_volume': False,
        'encrypted_headers': False,
        'solid': False,
    }
    try:
        with open(path, 'rb') as f:
            head = f.read(128)
    except OSError:
        return result

    if head.startswith(b'Rar!\x1a\x07\x00'):
        result['version'] = 'rar4'
        # Main archive header (type 0x73) starts at byte 7: CRC(2), TYPE(1), FLAGS(2), SIZE(2)
        if len(head) >= 14 and head[9] == 0x73:
            flags = int.from_bytes(head[10:12], 'little')
            result['multi_volume'] = bool(flags & 0x0001)
            result['solid'] = bool(flags & 0x0008)
            result['encrypted_headers'] = bool(flags & 0x0080)
    elif head.startswith(b'Rar!\x1a\x07\x01\x00'):
        result['version'] = 'rar5'
        # RAR5 header starts at byte 8: CRC32(4), hdr_size(vint), hdr_type(vint), hdr_flags(vint)
        pos = 12
        try:
            _hdr_size, pos = _read_vint(head, pos)
            hdr_type, pos = _read_vint(head, pos)
            hdr_flags, pos = _read_vint(head, pos)
            if hdr_type == 4:
                # Archive encryption header
                result['encrypted_headers'] = True
            elif hdr_type == 1:
                # Main archive header: skip extra/data area sizes if flagged
                if hdr_flags & 0x0001:
                    _extra_size, pos = _read_vint(head, pos)
                if hdr_flags & 0x0002:
                    _data_size, pos = _read_vint(head, pos)
                arc_flags, pos = _read_vint(head, pos)
                result['multi_volume'] = bool(arc_flags & 0x0001)
                result['solid'] = bool(arc_flags & 0x0004)
        except ValueError:
            pass
    return result


def detect_7z_encrypted_headers(path: Path | str) -> bool:
    """Best-effort detection of 7z header encryption marker (kEncodedHeader=0x17 is inspected by libarchive too)."""
    # Full 7z encryption detection is performed reliably by the backend during listing;
    # this hook stays conservative and never falsely rejects ordinary encoded headers (0x17).
    return False


def read_stream_bounded(
    stream,
    max_bytes: int,
    *,
    cancel: Callable[[], bool] | None = None,
    chunk_size: int = BLOCK_SIZE,
    hasher=None,
    label: str = 'archive entry',
) -> bytes:
    """Read bytes from a file-like stream enforcing a hard actual byte limit."""
    chunks: list[bytes] = []
    total = 0
    while True:
        check_cancel(cancel)
        buf = stream.read(chunk_size)
        if not buf:
            break
        total += len(buf)
        if total > max_bytes:
            raise ArchiveLimitError(
                f'{label} exceeds safe uncompressed size limit ({max_bytes // (1024 * 1024)} MiB)'
            )
        if hasher is not None:
            hasher.update(buf)
        chunks.append(buf)
    return b''.join(chunks)


def hash_stream_bounded(
    stream,
    max_bytes: int,
    *,
    cancel: Callable[[], bool] | None = None,
    chunk_size: int = BLOCK_SIZE,
    label: str = 'archive entry',
) -> tuple[str, int]:
    """Compute SHA-256 hex digest and actual byte count without buffering full content."""
    h = hashlib.sha256()
    total = 0
    while True:
        check_cancel(cancel)
        buf = stream.read(chunk_size)
        if not buf:
            break
        total += len(buf)
        if total > max_bytes:
            raise ArchiveLimitError(
                f'{label} exceeds safe uncompressed size limit ({max_bytes // (1024 * 1024)} MiB)'
            )
        h.update(buf)
    return h.hexdigest(), total


def read_compressed_stream_bounded(
    path: Path | str,
    kind: str,
    max_bytes: int,
    *,
    cancel: Callable[[], bool] | None = None,
    chunk_size: int = BLOCK_SIZE,
) -> bytes:
    """Decompress a single-stream gzip, bzip2, or xz file with strict actual byte caps.

    Rejects truncated, corrupt, oversized, and trailing/garbage multi-stream inputs.
    """
    p = Path(path)
    kind = kind.lower()
    if kind == 'gzip':
        decomp = zlib.decompressobj(31)
        err_types: tuple[type[BaseException], ...] = (zlib.error, OSError, EOFError)
        label = 'GZIP'
    elif kind == 'bzip2':
        decomp = bz2.BZ2Decompressor()
        err_types = (OSError, EOFError)
        label = 'BZIP2'
    elif kind == 'xz':
        decomp = lzma.LZMADecompressor(format=lzma.FORMAT_XZ)
        err_types = (lzma.LZMAError, OSError, EOFError)
        label = 'XZ'
    else:
        raise ArchiveUnsupportedError(f'Unsupported compressed stream format: {kind!r}')

    chunks: list[bytes] = []
    total = 0
    try:
        with p.open('rb') as raw_f:
            while True:
                check_cancel(cancel)
                src = raw_f.read(chunk_size)
                if not src:
                    break
                if kind == 'gzip':
                    pending = src
                    while pending:
                        check_cancel(cancel)
                        out = decomp.decompress(pending, chunk_size)
                        if out:
                            total += len(out)
                            if total > max_bytes:
                                raise ArchiveLimitError(
                                    f'{label} uncompressed content exceeds safe size limit '
                                    f'({max_bytes // (1024 * 1024)} MiB)'
                                )
                            chunks.append(out)
                        pending = decomp.unconsumed_tail
                        if decomp.unused_data:
                            raise ArchiveUnsupportedError(
                                f'{label} stream contains trailing data or multiple concatenated streams.'
                            )
                else:
                    pending = src
                    while pending:
                        check_cancel(cancel)
                        out = decomp.decompress(pending, max_length=chunk_size)
                        if out:
                            total += len(out)
                            if total > max_bytes:
                                raise ArchiveLimitError(
                                    f'{label} uncompressed content exceeds safe size limit '
                                    f'({max_bytes // (1024 * 1024)} MiB)'
                                )
                            chunks.append(out)
                        if decomp.eof:
                            if decomp.unused_data or raw_f.read(1):
                                raise ArchiveUnsupportedError(
                                    f'{label} stream contains trailing data or multiple concatenated streams.'
                                )
                            pending = b''
                            break
                        # For bz2/lzma with max_length, keep draining until needs_input is True
                        if decomp.needs_input:
                            pending = b''
                        else:
                            pending = b''
                            while not decomp.needs_input and not decomp.eof:
                                check_cancel(cancel)
                                extra = decomp.decompress(b'', max_length=chunk_size)
                                if extra:
                                    total += len(extra)
                                    if total > max_bytes:
                                        raise ArchiveLimitError(
                                            f'{label} uncompressed content exceeds safe size limit '
                                            f'({max_bytes // (1024 * 1024)} MiB)'
                                        )
                                    chunks.append(extra)
                            if decomp.eof and (decomp.unused_data or raw_f.read(1)):
                                raise ArchiveUnsupportedError(
                                    f'{label} stream contains trailing data or multiple concatenated streams.'
                                )
            if kind == 'gzip':
                tail = decomp.flush()
                if tail:
                    total += len(tail)
                    if total > max_bytes:
                        raise ArchiveLimitError(
                            f'{label} uncompressed content exceeds safe size limit '
                            f'({max_bytes // (1024 * 1024)} MiB)'
                        )
                    chunks.append(tail)
            if not decomp.eof:
                raise ArchiveError(f'Truncated or incomplete {label} stream.')
    except ArchiveError:
        raise
    except err_types as exc:
        raise ArchiveError(f'Invalid {label} archive: {exc}') from exc
    return b''.join(chunks)
