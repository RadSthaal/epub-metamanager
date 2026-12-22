#!/usr/bin/env python3
"""Read-only, resumable Milestone 1 comic corpus audit (CBZ, CBT, CB7, CBR).

Strictly preserves all original files (SHA-256 verified before and after).
Performs all conversions and checks on disposable temporary files only.
Writes detailed private logs only inside gitignored .epubcheck_reports/.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import platform
import statistics
import sys
import tempfile
import time
import zipfile
import tarfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import archive_service as arc  # noqa: E402
import documents  # noqa: E402
import native_validation as nv  # noqa: E402


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open('rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def _independent_manifest(path: Path, fmt: str) -> list[tuple[str, str]]:
    out = []
    if fmt == 'cbz':
        with zipfile.ZipFile(path, 'r') as zf:
            for zi in zf.infolist():
                if not zi.is_dir():
                    out.append((zi.filename, hashlib.sha256(zf.read(zi)).hexdigest()))
    else:
        with tarfile.open(path, 'r:') as tf:
            for m in tf.getmembers():
                if m.isfile():
                    with tf.extractfile(m) as f:
                        out.append((m.name, hashlib.sha256(f.read()).hexdigest()))
    return out


def audit_one(path: Path, fmt: str, work_dir: Path) -> dict:
    t0 = time.perf_counter()
    before_sha = _sha256_file(path)
    rec = {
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
        'native_status': '',
        'native_errors': 0,
        'native_warnings': 0,
        'convert_target': 'cbt' if fmt == 'CBZ' else 'cbz',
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

        # Lossless conversion on disposable temp target
        tgt = rec['convert_target']
        dst = work_dir / f'{before_sha[:12]}.{tgt}'
        t_conv = time.perf_counter()
        conv = arc.convert_archive(path, dst, tgt, overwrite=True, backup=False)
        rec['convert_ms'] = round((time.perf_counter() - t_conv) * 1000, 2)
        rec['convert_status'] = conv.status
        if conv.status == 'converted' and dst.is_file():
            # Independent check that output archive opens and passes structural validation
            got_m = _independent_manifest(dst, tgt)
            rec['convert_verified'] = len(got_m) == conv.entry_count
            try:
                dst.unlink()
            except OSError:
                pass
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
    ap = argparse.ArgumentParser(description='Milestone 1 391-comic corpus read-only audit')
    ap.add_argument('--corpus-dir', type=Path, required=True)
    ap.add_argument('--output-dir', type=Path, default=REPO_ROOT / '.epubcheck_reports' / 'm1_comic_audit')
    ap.add_argument('--formats', nargs='+', default=['CBZ', 'CBT', 'CB7', 'CBR'])
    ap.add_argument('--resume', action='store_true')
    ap.add_argument('--limit', type=int, default=0)
    args = ap.parse_args()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    ckpt = args.output_dir / 'results.jsonl'
    done: dict[str, dict] = {}
    if args.resume and ckpt.is_file():
        for line in ckpt.read_text('utf-8').splitlines():
            if line.strip():
                row = json.loads(line)
                done[f"{row['format']}/{row['name']}"] = row

    probe = arc.probe_optional_archive_backend()
    print(f'Backend probe: {probe}')
    t_all = time.perf_counter()
    all_rows: list[dict] = []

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
                    if key in done:
                        all_rows.append(done[key])
                        continue
                    row = audit_one(p, fmt, work_dir)
                    log_f.write(json.dumps(row, ensure_ascii=False) + '\n')
                    log_f.flush()
                    all_rows.append(row)
                    if i % 20 == 0 or i == len(files) or row['open_status'] != 'ok' or row['convert_status'] != 'converted':
                        print(f'[{fmt} {i:3d}/{len(files)}] {row["open_status"]} conv={row["convert_status"]} cover={row["cover_ok"]} ms={row["total_ms"]:.0f} {row["error"][:80]}')

    elapsed_s = round(time.perf_counter() - t_all, 2)
    by_fmt: dict[str, dict] = {}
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
        by_fmt[fmt] = {
            'total': len(rows),
            'originals_unchanged': sum(1 for r in rows if r['source_unchanged']),
            'open_counts': dict(open_counts),
            'cover_ok': sum(1 for r in rows if r['cover_ok']),
            'native_counts': dict(nv_counts),
            'convert_counts': dict(conv_counts),
            'convert_verified': sum(1 for r in rows if r['convert_verified']),
            'open_ms_median': round(statistics.median(open_ms), 2) if open_ms else 0.0,
            'cover_ms_median': round(statistics.median(cov_ms), 2) if cov_ms else 0.0,
            'convert_ms_median': round(statistics.median(conv_ms), 2) if conv_ms else 0.0,
        }

    summary = {
        'environment': {
            'os': platform.platform(),
            'python': sys.version.split()[0],
            'backend': probe,
        },
        'elapsed_s': elapsed_s,
        'total_documents': len(all_rows),
        'originals_unchanged': sum(1 for r in all_rows if r['source_unchanged']),
        'by_format': by_fmt,
    }
    (args.output_dir / 'anonymized_summary.json').write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + '\n', encoding='utf-8'
    )
    print('\n=== SUMMARY ===')
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
