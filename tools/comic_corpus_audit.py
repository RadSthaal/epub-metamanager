#!/usr/bin/env python3
"""Read-only, resumable Milestone 1 comic corpus audit (CBZ, CBT, CB7, CBR).

Strictly preserves all original files (SHA-256 verified before and after).
Performs all conversions and checks on disposable temporary files only.
Writes detailed private logs only inside gitignored .epubcheck_reports/.

Audit ledger invariants:
  - Compares ordered (kind, path, size, sha256) entries including explicit and
    empty directories against an independent source ledger.
  - Binds checkpoints to schema version, run configuration hash, and actual
    input SHA-256; rehashes every input file before reusing a checkpoint row.
  - Exits nonzero whenever an unexpected failure occurs on a mandatory check.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import platform
import statistics
import sys
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import archive_service as arc  # noqa: E402
import documents  # noqa: E402
import native_validation as nv  # noqa: E402

AUDIT_SCHEMA_VERSION = 'ledger_v2'


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open('rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def _normalize_dir_name(name: str) -> str:
    return name if name.endswith('/') else name + '/'


def _ledger_digest(ledger: list[tuple[str, str, int, str]]) -> str:
    h = hashlib.sha256()
    for kind, name, size, sha in ledger:
        h.update(f'{kind}\0{name}\0{size}\0{sha}\n'.encode('utf-8'))
    return h.hexdigest()


def _config_hash(formats: list[str]) -> str:
    payload = {
        'schema_version': AUDIT_SCHEMA_VERSION,
        'formats': list(formats),
        'target_map': {f: ('cbt' if f == 'CBZ' else 'cbz') for f in formats},
        'required_ops': ['open', 'cover', 'native_validate', 'convert', 'ledger_verify'],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode('utf-8')).hexdigest()


def _independent_archive_ledger(path: Path, fmt: str) -> list[tuple[str, str, int, str]]:
    """Build an ordered (kind, path, size, sha256) ledger including explicit directories."""
    fmt_l = fmt.lower().lstrip('.')
    out: list[tuple[str, str, int, str]] = []
    if fmt_l == 'cbz':
        with zipfile.ZipFile(path, 'r') as zf:
            for zi in zf.infolist():
                if zi.is_dir():
                    out.append(('dir', _normalize_dir_name(zi.filename), 0, ''))
                else:
                    data = zf.read(zi)
                    out.append(('file', zi.filename, len(data), hashlib.sha256(data).hexdigest()))
        return out
    if fmt_l == 'cbt':
        with tarfile.open(path, 'r:') as tf:
            for m in tf.getmembers():
                if m.isdir():
                    out.append(('dir', _normalize_dir_name(m.name), 0, ''))
                elif m.isfile():
                    f = tf.extractfile(m)
                    if f is None:
                        raise arc.ArchiveError(f'Cannot read TAR member: {m.name!r}')
                    with f:
                        data = f.read()
                    out.append(('file', m.name, len(data), hashlib.sha256(data).hexdigest()))
        return out
    # CB7 / CBR source ledger via isolated optional backend handle.
    with arc.open_archive(path) as h:
        entries = h.entries()
        file_iter = iter(h.iter_entries_bytes())
        for e in entries:
            if e.is_dir:
                out.append(('dir', _normalize_dir_name(e.path), 0, ''))
            else:
                fe, data = next(file_iter)
                if fe.path != e.path:
                    raise arc.ArchiveError(f'Source ledger order mismatch: {e.path!r} vs {fe.path!r}')
                out.append(('file', e.path, len(data), hashlib.sha256(data).hexdigest()))
    return out


def _is_unexpected_failure(row: dict) -> bool:
    open_st = str(row.get('open_status') or '')
    if not row.get('source_unchanged', False):
        return True
    if open_st.startswith('expected_refusal_'):
        return False
    if open_st in ('unavailable_backend', 'cancelled'):
        return False
    if open_st != 'ok':
        return True
    return row.get('convert_status') != 'converted' or not row.get('convert_verified', False)


def _checkpoint_reusable(row: dict, actual_sha: str, cfg_hash: str) -> bool:
    if row.get('schema_version') != AUDIT_SCHEMA_VERSION:
        return False
    if row.get('config_hash') != cfg_hash:
        return False
    if row.get('sha256_before') != actual_sha or row.get('sha256_after') != actual_sha:
        return False
    if not row.get('source_unchanged', False):
        return False
    open_st = str(row.get('open_status') or '')
    if open_st.startswith('expected_refusal_'):
        return True
    if open_st == 'ok' and row.get('convert_status') == 'converted' and row.get('convert_verified'):
        return True
    return False


def audit_one(path: Path, fmt: str, work_dir: Path, *, cfg_hash: str = '') -> dict:
    t0 = time.perf_counter()
    before_sha = _sha256_file(path)
    tgt = 'cbt' if fmt == 'CBZ' else 'cbz'
    rec = {
        'schema_version': AUDIT_SCHEMA_VERSION,
        'config_hash': cfg_hash or _config_hash([fmt]),
        'name': path.name,
        'format': fmt,
        'size_bytes': path.stat().st_size,
        'sha256_before': before_sha,
        'sha256_after': '',
        'source_unchanged': False,
        'open_status': '',
        'open_ms': 0.0,
        'cover_ok': False,
        'cover_ms': 0.0,
        'entry_count': 0,
        'dir_count': 0,
        'source_ledger_sha256': '',
        'output_ledger_sha256': '',
        'native_status': '',
        'native_errors': 0,
        'native_warnings': 0,
        'convert_target': tgt,
        'convert_status': '',
        'convert_ms': 0.0,
        'convert_verified': False,
        'error': '',
    }
    try:
        t_open = time.perf_counter()
        doc = documents.open_document(path)
        rec['open_ms'] = round((time.perf_counter() - t_open) * 1000, 2)
        rec['open_status'] = 'ok'
        rec['entry_count'] = len(getattr(doc, '_pages', ())) + (1 if getattr(doc, '_ci_name', None) else 0)

        t_cov = time.perf_counter()
        cov = doc.cover_bytes() if doc.has_cover else None
        rec['cover_ms'] = round((time.perf_counter() - t_cov) * 1000, 2)
        rec['cover_ok'] = bool(cov)

        nv_out = nv.validate_single_document(path, engine='native')[0]
        rec['native_status'] = nv_out.status
        rec['native_errors'] = nv_out.errors
        rec['native_warnings'] = nv_out.warnings

        # Independent ordered source ledger (including explicit and empty directories).
        src_ledger = _independent_archive_ledger(path, fmt)
        rec['dir_count'] = sum(1 for k, *_ in src_ledger if k == 'dir')
        rec['source_ledger_sha256'] = _ledger_digest(src_ledger)

        # Lossless conversion on disposable temp target.
        dst = work_dir / f'{before_sha[:12]}.{tgt}'
        t_conv = time.perf_counter()
        conv = arc.convert_archive(path, dst, tgt, overwrite=True, backup=False)
        rec['convert_ms'] = round((time.perf_counter() - t_conv) * 1000, 2)
        rec['convert_status'] = conv.status
        if conv.status == 'converted' and dst.is_file():
            got_ledger = _independent_archive_ledger(dst, tgt)
            rec['output_ledger_sha256'] = _ledger_digest(got_ledger)
            rec['convert_verified'] = bool(src_ledger) and got_ledger == src_ledger
            if not rec['convert_verified']:
                rec['error'] = 'Output ledger mismatch against independent source ledger.'
            try:
                dst.unlink()
            except OSError:
                pass
    except arc.ArchiveBackendUnavailableError as exc:
        rec['open_status'] = rec['open_status'] or 'unavailable_backend'
        rec['error'] = str(exc)
    except arc.ArchiveCancelledError as exc:
        rec['open_status'] = rec['open_status'] or 'cancelled'
        rec['error'] = str(exc)
    except arc.ArchiveEncryptedError as exc:
        rec['open_status'] = 'expected_refusal_encrypted'
        rec['error'] = str(exc)
    except arc.ArchiveUnsupportedError as exc:
        rec['open_status'] = 'expected_refusal_unsupported'
        rec['error'] = str(exc)
    except arc.ArchiveSecurityError as exc:
        rec['open_status'] = 'expected_refusal_security'
        rec['error'] = str(exc)
    except arc.ArchiveLimitError as exc:
        rec['open_status'] = 'expected_refusal_limit'
        rec['error'] = str(exc)
    except Exception as exc:
        rec['open_status'] = rec['open_status'] or 'error'
        rec['error'] = f'{type(exc).__name__}: {exc}'
    finally:
        rec['sha256_after'] = _sha256_file(path)
        rec['source_unchanged'] = (rec['sha256_before'] == rec['sha256_after'])
        rec['total_ms'] = round((time.perf_counter() - t0) * 1000, 2)
    return rec


def main() -> int:
    ap = argparse.ArgumentParser(description='Milestone 1 comic corpus read-only audit')
    ap.add_argument('--corpus-dir', type=Path, required=True)
    ap.add_argument('--output-dir', type=Path, default=REPO_ROOT / '.epubcheck_reports' / 'm1_comic_audit')
    ap.add_argument('--formats', nargs='+', default=['CBZ', 'CBT', 'CB7', 'CBR'])
    ap.add_argument('--resume', action='store_true')
    ap.add_argument('--limit', type=int, default=0)
    args = ap.parse_args()

    cfg_hash = _config_hash(args.formats)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    ckpt = args.output_dir / 'results.jsonl'
    done: dict[str, dict] = {}
    if args.resume and ckpt.is_file():
        for line in ckpt.read_text('utf-8').splitlines():
            if line.strip():
                try:
                    row = json.loads(line)
                    done[f"{row['format']}/{row['name']}"] = row
                except (ValueError, KeyError):
                    continue

    probe = arc.probe_optional_archive_backend()
    print(f'Backend probe: {probe}')
    t_all = time.perf_counter()
    all_rows: list[dict] = []
    reused_count = 0

    with tempfile.TemporaryDirectory(prefix='mm_comic_audit_') as tmp:
        work_dir = Path(tmp)
        with ckpt.open('a', encoding='utf-8') as log_f:
            for fmt in args.formats:
                d = args.corpus_dir / fmt
                if not d.is_dir():
                    continue
                files = sorted(p for p in d.iterdir() if p.is_file())
                if args.limit > 0:
                    files = files[:args.limit]
                for i, p in enumerate(files, 1):
                    key = f'{fmt}/{p.name}'
                    prev = done.get(key)
                    if prev is not None and args.resume:
                        actual_sha = _sha256_file(p)
                        if _checkpoint_reusable(prev, actual_sha, cfg_hash):
                            all_rows.append(prev)
                            reused_count += 1
                            continue
                    row = audit_one(p, fmt, work_dir, cfg_hash=cfg_hash)
                    log_f.write(json.dumps(row, ensure_ascii=False) + '\n')
                    log_f.flush()
                    all_rows.append(row)
                    if i % 20 == 0 or i == len(files) or row['open_status'] != 'ok' or not row['convert_verified']:
                        print(
                            f'[{fmt} {i:3d}/{len(files)}] {row["open_status"]} '
                            f'conv={row["convert_status"]} verified={row["convert_verified"]} '
                            f'cover={row["cover_ok"]} ms={row["total_ms"]:.0f} {row["error"][:80]}'
                        )

    elapsed_s = round(time.perf_counter() - t_all, 2)
    by_fmt: dict[str, dict] = {}
    unexpected_total = 0
    for fmt in args.formats:
        rows = [r for r in all_rows if r['format'] == fmt]
        if not rows:
            continue
        open_counts = collections.Counter(r['open_status'] for r in rows)
        conv_counts = collections.Counter(r['convert_status'] for r in rows)
        nv_counts = collections.Counter(r['native_status'] for r in rows)
        open_ms = [r['open_ms'] for r in rows if r['open_status'] == 'ok']
        cov_ms = [r['cover_ms'] for r in rows if r['cover_ok']]
        conv_ms = [r['convert_ms'] for r in rows if r['convert_status'] == 'converted']
        unexpected = sum(1 for r in rows if _is_unexpected_failure(r))
        unexpected_total += unexpected
        by_fmt[fmt] = {
            'total': len(rows),
            'originals_unchanged': sum(1 for r in rows if r['source_unchanged']),
            'open_counts': dict(open_counts),
            'cover_ok': sum(1 for r in rows if r['cover_ok']),
            'native_counts': dict(nv_counts),
            'convert_counts': dict(conv_counts),
            'convert_verified': sum(1 for r in rows if r['convert_verified']),
            'expected_refusals': sum(1 for r in rows if str(r['open_status']).startswith('expected_refusal_')),
            'unavailable_backend': sum(1 for r in rows if r['open_status'] == 'unavailable_backend'),
            'cancelled': sum(1 for r in rows if r['open_status'] == 'cancelled'),
            'unexpected_failures': unexpected,
            'open_ms_median': round(statistics.median(open_ms), 2) if open_ms else 0.0,
            'cover_ms_median': round(statistics.median(cov_ms), 2) if cov_ms else 0.0,
            'convert_ms_median': round(statistics.median(conv_ms), 2) if conv_ms else 0.0,
        }

    summary = {
        'schema_version': AUDIT_SCHEMA_VERSION,
        'config_hash': cfg_hash,
        'environment': {
            'os': platform.platform(),
            'python': sys.version.split()[0],
            'backend': probe,
        },
        'elapsed_s': elapsed_s,
        'total_documents': len(all_rows),
        'reused_checkpoints': reused_count,
        'originals_unchanged': sum(1 for r in all_rows if r['source_unchanged']),
        'unexpected_failures': unexpected_total,
        'by_format': by_fmt,
    }
    (args.output_dir / 'anonymized_summary.json').write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + '\n', encoding='utf-8'
    )
    print('\n=== SUMMARY ===')
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 1 if unexpected_total > 0 else 0


if __name__ == '__main__':
    raise SystemExit(main())
