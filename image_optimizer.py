"""GUI-independent EPUB resource reachability analysis and image optimization.

Independently implemented using Pillow (MIT-CMU) and lxml (BSD-3-Clause).
Supports four explicit modes:
- 'lossless'          : Optimize PNG/JPEG without lossy re-encoding.
- 'reader_compatible' : JPEG/PNG only (requires approve_lossy=True for JPEG re-encode).
- 'modern'            : Optional WebP conversion (discloses compatibility limitations;
                        requires approve_lossy=True; updates OPF and XHTML references).
- 'custom'            : Configurable quality, max_dimension, allow_webp, lossy_allowed.

Preserves transparency, EXIF orientation, ICC color profile, and original files whenever
optimization offers no meaningful savings. Skips animated GIF, SVG, and CMYK conservatively.
"""

from __future__ import annotations

from collections import Counter
import hashlib
import io
import os
import posixpath
import re
import sys
import urllib.parse
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from lxml import etree
from PIL import Image, ImageOps

import document_protection as dp
import native_validation
import persistence as tx

_CSS_URL_RE = re.compile(r'url\s*\(\s*["\']?([^"\')]+)["\']?\s*\)', re.I)
_MIN_SAVINGS_BYTES = 128
_MIN_SAVINGS_RATIO = 0.05
MAX_IMAGE_PIXELS = 25_000_000


def _safe_xml_parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)


def _close_open_preview(path: Path) -> None:
    dprev = sys.modules.get('document_preview')
    if dprev is not None and hasattr(dprev, 'DEFAULT_PREVIEW_MANAGER'):
        dprev.DEFAULT_PREVIEW_MANAGER.close_for_path(path)


def _resolve_ref(base_entry: str, raw: str) -> str | None:
    s = urllib.parse.unquote(str(raw or '').strip()).split('#', 1)[0].split('?', 1)[0]
    if not s or ':' in s.split('/', 1)[0] or s.startswith('/'):
        return None
    bdir = posixpath.dirname(base_entry)
    joined = posixpath.normpath(posixpath.join(bdir, s)) if bdir else posixpath.normpath(s)
    if joined.startswith(('/', '..')) or '/..' in joined:
        return None
    return joined


@dataclass(frozen=True)
class ResourceAnalysis:
    path: str
    referenced: tuple[str, ...]
    unreferenced: tuple[str, ...]
    duplicate_groups: tuple[tuple[str, ...], ...]


def analyze_epub_resources(epub_path: Path | str) -> ResourceAnalysis:
    """Trace resource reachability across OPF, XHTML, CSS url(), SVG, and SMIL plus exact duplicates."""
    raw_p = Path(epub_path).absolute()
    p = raw_p.parent.resolve() / raw_p.name
    with zipfile.ZipFile(p, 'r') as zf:
        names = [n for n in zf.namelist() if not n.endswith('/')]
        name_set = set(names)
        referenced: set[str] = {'mimetype', 'META-INF/container.xml'}
        c_root = etree.fromstring(zf.read('META-INF/container.xml'), parser=_safe_xml_parser())
        opf_path = posixpath.normpath(urllib.parse.unquote(str(c_root.xpath('//*[local-name()="rootfile"]/@full-path')[0]).strip()))
        referenced.add(opf_path)
        opf_dir = posixpath.dirname(opf_path)
        opf = etree.fromstring(zf.read(opf_path), parser=_safe_xml_parser())

        manifest: dict[str, tuple[str, str]] = {}
        for it in opf.xpath('//*[local-name()="manifest"]/*[local-name()="item"]'):
            iid = (it.get('id') or '').strip()
            href = urllib.parse.unquote((it.get('href') or '').strip()).split('#', 1)[0]
            mt = (it.get('media-type') or '').strip().lower()
            joined = posixpath.normpath(posixpath.join(opf_dir, href)) if opf_dir else posixpath.normpath(href)
            if joined in name_set:
                manifest[iid] = (joined, mt)
                referenced.add(joined)

        for n in names:
            low = n.lower()
            try:
                if low.endswith(('.xhtml', '.html', '.svg', '.smil')):
                    root = etree.fromstring(zf.read(n), parser=_safe_xml_parser())
                    for el in root.iter():
                        for k, v in el.attrib.items():
                            kl = k.split('}')[-1].lower()
                            if kl in ('src', 'href'):
                                r = _resolve_ref(n, v)
                                if r and r in name_set:
                                    referenced.add(r)
                elif low.endswith('.css'):
                    txt = zf.read(n).decode('utf-8', errors='replace')
                    for m in _CSS_URL_RE.finditer(txt):
                        r = _resolve_ref(n, m.group(1))
                        if r and r in name_set:
                            referenced.add(r)
            except Exception:
                continue

        # Exact SHA-256 duplicates across non-metadata resources (review-only)
        by_sha: dict[str, list[str]] = {}
        for n in names:
            if n in ('mimetype', 'META-INF/container.xml', opf_path):
                continue
            by_sha.setdefault(hashlib.sha256(zf.read(n)).hexdigest(), []).append(n)
        dup_groups = tuple(tuple(sorted(v)) for v in by_sha.values() if len(v) >= 2)
        unreferenced = tuple(sorted(name_set - referenced))
    return ResourceAnalysis(str(p), tuple(sorted(referenced)), unreferenced, dup_groups)


@dataclass(frozen=True)
class OptimizationItem:
    entry: str
    new_entry: str
    original_format: str
    new_format: str
    original_bytes: int
    proposed_bytes: int
    is_lossy: bool
    warnings: tuple[str, ...]
    data: bytes
    codec_lossy: bool = False
    resized: bool = False
    original_dimensions: tuple[int, int] = (0, 0)
    new_dimensions: tuple[int, int] = (0, 0)


def normalize_optimize_options(
    mode: str = 'lossless',
    quality: int = 82,
    max_dimension: int | None = None,
    allow_webp: bool = False,
    approve_lossy: bool = False,
) -> dict[str, Any]:
    """Return canonical normalized optimizer options dict shared by GUI, registry, and service."""
    return {
        'mode': str(mode or 'lossless'),
        'quality': int(quality),
        'max_dimension': (int(max_dimension) if max_dimension is not None else None),
        'allow_webp': bool(allow_webp),
        'approve_lossy': bool(approve_lossy),
    }


@dataclass(frozen=True)
class OptimizationReport:
    path: str
    mode: str
    original_total_bytes: int
    proposed_total_bytes: int
    bytes_saved: int
    changed_count: int
    items: tuple[dict[str, Any], ...]
    warnings: tuple[str, ...]
    committed: bool = False
    backup_path: str = ''
    validation_errors: int = 0
    resource_keys: tuple[tuple, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _optimize_one_image(
    name: str,
    raw: bytes,
    *,
    mode: str,
    quality: int,
    max_dimension: int | None,
    allow_webp: bool,
    lossy_allowed: bool,
) -> OptimizationItem | None:
    if name.lower().endswith('.svg'):
        return None
    try:
        with Image.open(io.BytesIO(raw)) as im0:
            fmt = (im0.format or '').upper()
            if fmt not in ('JPEG', 'PNG', 'WEBP', 'GIF'):
                return None
            if getattr(im0, 'is_animated', False) or getattr(im0, 'n_frames', 1) > 1:
                return None
            if im0.mode == 'CMYK':
                return None
            if im0.width * im0.height > MAX_IMAGE_PIXELS:
                return None
            if mode == 'lossless' and fmt == 'JPEG':
                # Never re-encode JPEG lossily under a lossless profile (regardless of max_dimension)
                return None
            icc = im0.info.get('icc_profile')
            im = ImageOps.exif_transpose(im0)
            orig_dims = (int(im.width), int(im.height))
            has_alpha = im.mode in ('RGBA', 'LA') or (im.mode == 'P' and 'transparency' in im.info)
            resized = False
            if max_dimension and max(im.width, im.height) > max_dimension:
                if not lossy_allowed:
                    return None
                im.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
                resized = (im.size != orig_dims)
            new_dims = (int(im.width), int(im.height))

            target_fmt = fmt
            new_name = name
            codec_lossy = False
            warnings: list[str] = []

            if mode == 'lossless':
                if fmt == 'PNG':
                    target_fmt = 'PNG'
                    codec_lossy = False
                elif fmt == 'JPEG':
                    target_fmt = 'JPEG'
                    codec_lossy = False
                else:
                    return None
            elif mode == 'reader_compatible':
                if fmt == 'WEBP':
                    target_fmt = 'PNG' if has_alpha else 'JPEG'
                    new_name = str(Path(name).with_suffix('.png' if has_alpha else '.jpg')).replace('\\', '/')
                    codec_lossy = (target_fmt == 'JPEG')
                elif fmt == 'JPEG' and lossy_allowed:
                    target_fmt = 'JPEG'
                    codec_lossy = True
                elif fmt == 'PNG':
                    target_fmt = 'PNG'
                    codec_lossy = False
                else:
                    return None
            elif mode == 'modern' or (mode == 'custom' and allow_webp):
                if allow_webp and lossy_allowed:
                    target_fmt = 'WEBP'
                    new_name = str(Path(name).with_suffix('.webp')).replace('\\', '/')
                    codec_lossy = True
                    warnings.append('WebP may not display on older dedicated e-readers.')
                else:
                    return None
            elif mode == 'custom':
                if fmt == 'JPEG' and lossy_allowed:
                    target_fmt = 'JPEG'
                    codec_lossy = True
                elif fmt == 'PNG':
                    target_fmt = 'PNG'
                    codec_lossy = False
                else:
                    return None

            is_lossy = bool(codec_lossy or resized)
            if resized:
                warnings.append(
                    f'Resized from {orig_dims[0]}x{orig_dims[1]} to {new_dims[0]}x{new_dims[1]} '
                    '(resolution reduced; discards pixels).'
                )

            buf = io.BytesIO()
            save_kw: dict[str, Any] = {}
            if icc:
                save_kw['icc_profile'] = icc
            if target_fmt == 'PNG':
                save_kw['optimize'] = True
                im.save(buf, format='PNG', **save_kw)
            elif target_fmt == 'JPEG':
                if mode == 'lossless':
                    return None
                out_im = im.convert('RGB') if im.mode not in ('RGB', 'L') else im
                save_kw['quality'] = max(30, min(95, int(quality)))
                save_kw['optimize'] = True
                out_im.save(buf, format='JPEG', **save_kw)
            elif target_fmt == 'WEBP':
                save_kw['quality'] = max(30, min(95, int(quality)))
                save_kw['method'] = 4
                im.save(buf, format='WEBP', **save_kw)

            candidate = buf.getvalue()
            saved_bytes = len(raw) - len(candidate)
            if saved_bytes < _MIN_SAVINGS_BYTES:
                return None
            if target_fmt == fmt and (saved_bytes / max(1, len(raw))) < _MIN_SAVINGS_RATIO:
                return None
            if not codec_lossy and target_fmt == 'PNG':
                with Image.open(io.BytesIO(candidate)) as check_im:
                    check_t = ImageOps.exif_transpose(check_im)
                    if (
                        check_t.size != im.size
                        or check_t.convert('RGBA').tobytes() != im.convert('RGBA').tobytes()
                    ):
                        return None
            return OptimizationItem(
                entry=name,
                new_entry=new_name,
                original_format=fmt,
                new_format=target_fmt,
                original_bytes=len(raw),
                proposed_bytes=len(candidate),
                is_lossy=is_lossy,
                warnings=tuple(warnings),
                data=candidate,
                codec_lossy=codec_lossy,
                resized=resized,
                original_dimensions=orig_dims,
                new_dimensions=new_dims,
            )
    except Exception:
        return None


def _rewrite_css_refs(raw_css: bytes, rename_map: dict[str, str], entry_name: str) -> bytes:
    txt = raw_css.decode('utf-8', errors='replace')
    bdir = posixpath.dirname(entry_name)
    changed = False

    def _repl(m):
        nonlocal changed
        raw_url = m.group(1)
        joined = _resolve_ref(entry_name, raw_url)
        if joined and joined in rename_map:
            new_rel = posixpath.relpath(rename_map[joined], bdir or '.')
            changed = True
            return m.group(0).replace(raw_url, new_rel, 1)
        return m.group(0)

    out = _CSS_URL_RE.sub(_repl, txt)
    return out.encode('utf-8') if changed else raw_css


def _rewrite_renamed_refs(raw_xml: bytes, rename_map: dict[str, str], entry_name: str, is_opf: bool) -> bytes:
    """Update OPF manifest href/media-type and XHTML/CSS references when an image extension changes."""
    root = etree.fromstring(raw_xml, parser=_safe_xml_parser())
    bdir = posixpath.dirname(entry_name)
    changed = False
    mt_map = {'.webp': 'image/webp', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png'}

    if is_opf:
        for item in root.xpath('//*[local-name()="manifest"]/*[local-name()="item"]'):
            href = item.get('href') or ''
            joined = _resolve_ref(entry_name, href)
            if joined and joined in rename_map:
                new_full = rename_map[joined]
                new_rel = posixpath.relpath(new_full, bdir or '.')
                item.set('href', new_rel)
                ext = Path(new_full).suffix.lower()
                if ext in mt_map:
                    item.set('media-type', mt_map[ext])
                changed = True
    else:
        for el in root.iter():
            for attr in ('src', 'href'):
                val = el.get(attr)
                if not val:
                    continue
                joined = _resolve_ref(entry_name, val)
                if joined and joined in rename_map:
                    new_full = rename_map[joined]
                    new_rel = posixpath.relpath(new_full, bdir or '.')
                    el.set(attr, new_rel)
                    changed = True
    return etree.tostring(root, encoding='utf-8', xml_declaration=False) if changed else raw_xml


def optimize_epub_images(
    epub_path: Path | str,
    *,
    mode: str = 'lossless',
    quality: int = 82,
    max_dimension: int | None = None,
    allow_webp: bool = False,
    approve_lossy: bool = False,
    dry_run: bool = True,
    backup: bool = True,
    validate_native: bool = True,
    expected_snapshot: tx.Snapshot | None = None,
    expected_options: dict[str, Any] | None = None,
    expected_resources: tuple[tuple, ...] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> OptimizationReport:
    """Plan or apply EPUB image optimization with approval gating and atomic backup commit."""
    if mode not in ('lossless', 'reader_compatible', 'modern', 'custom'):
        raise ValueError(f'Unknown optimization mode: {mode!r}')
    raw_p = Path(epub_path).absolute()
    p = raw_p.parent.resolve() / raw_p.name
    cur_opts = normalize_optimize_options(mode, quality, max_dimension, allow_webp, approve_lossy)
    if not dry_run and expected_options is not None:
        if {'approve_lossy': False, **expected_options} != cur_opts:
            raise tx.IntegrityError('Image optimization settings changed since preview. Run Dry Run Preview again.')
    if expected_snapshot is not None and tx.Snapshot.read(p) != expected_snapshot:
        raise tx.IntegrityError('Target or revision does not match preview.')
    if expected_resources is not None and expected_snapshot is None:
        raise tx.IntegrityError('Reviewed resources require a bound source snapshot.')
    prot = dp.analyze_protection(p)
    if not prot.editable:
        raise tx.IntegrityError(prot.summary)

    lossy_allowed = bool(approve_lossy) and mode in ('reader_compatible', 'modern', 'custom')
    if mode == 'modern' and not allow_webp:
        allow_webp = True
    if mode == 'modern' and not approve_lossy:
        raise tx.IntegrityError('Modern (WebP) optimization is lossy and requires approve_lossy=True.')

    snap = tx.Snapshot.read(p)
    if expected_snapshot is not None and expected_snapshot != snap:
        raise tx.IntegrityError('Preview snapshot changed.')
    keys: list[tuple] = []
    orig_digests: dict[str, str] = {}
    proposals: list[OptimizationItem] = []
    warnings: list[str] = []
    if mode == 'modern':
        warnings.append('WebP images may not render on older dedicated e-readers.')

    with zipfile.ZipFile(p, 'r') as zf:
        in_names = zf.namelist()
        if len(in_names) != len(set(in_names)):
            raise tx.IntegrityError('Source archive contains duplicate entry names.')
        orig_total = p.stat().st_size
        for zi in zf.infolist():
            if cancel and cancel():
                raise tx.IntegrityError('Cancelled during image optimization scan.')
            raw = zf.read(zi.filename)
            orig_digests[zi.filename] = hashlib.sha256(raw).hexdigest()
            if zi.filename.lower().endswith(('.png', '.jpg', '.jpeg', '.webp', '.gif')):
                opt = _optimize_one_image(
                    zi.filename, raw, mode=mode, quality=quality,
                    max_dimension=max_dimension, allow_webp=allow_webp,
                    lossy_allowed=lossy_allowed,
                )
                if opt is not None:
                    if opt.is_lossy and not approve_lossy:
                        raise tx.IntegrityError('Lossy transformation requires explicit approve_lossy=True.')
                    keys.append((
                        zi.filename, orig_digests[zi.filename],
                        opt.new_entry, hashlib.sha256(opt.data).hexdigest(),
                        opt.original_format, opt.new_format, opt.is_lossy,
                    ))
                    proposals.append(opt)

    snap.verify()
    # Reject target output name collisions before staging
    rename_map = {x.entry: x.new_entry for x in proposals if x.new_entry != x.entry}
    if rename_map:
        final_names = [rename_map.get(n, n) for n in orig_digests]
        if len(final_names) != len(set(final_names)):
            raise tx.IntegrityError('Image optimization would cause duplicate archive entry names.')

    resources = tuple(keys)
    if expected_resources is not None and resources != expected_resources:
        raise tx.IntegrityError('Resource set or encoding changed since preview.')
    saved = sum(x.original_bytes - x.proposed_bytes for x in proposals)

    def _transform_kind(x: OptimizationItem) -> str:
        if x.codec_lossy and x.resized:
            return 'lossy_resized'
        if x.resized:
            return 'resized'
        if x.codec_lossy:
            return 'lossy'
        return 'lossless'

    resized_cnt = sum(1 for x in proposals if x.resized)
    if resized_cnt:
        warnings.append(f'{resized_cnt} image(s) resized (resolution reduced; discards pixels).')
    item_dicts = tuple(
        {
            'entry': x.entry, 'new_entry': x.new_entry,
            'original_format': x.original_format, 'new_format': x.new_format,
            'original_bytes': x.original_bytes, 'proposed_bytes': x.proposed_bytes,
            'is_lossy': x.is_lossy,
            'codec_lossy': x.codec_lossy,
            'resized': x.resized,
            'original_dimensions': list(x.original_dimensions),
            'new_dimensions': list(x.new_dimensions),
            'transformation': _transform_kind(x),
            'warnings': list(x.warnings),
        }
        for x in proposals
    )
    if dry_run or not proposals:
        return OptimizationReport(
            path=str(p), mode=mode, original_total_bytes=orig_total,
            proposed_total_bytes=max(0, orig_total - saved), bytes_saved=saved,
            changed_count=len(proposals), items=item_dicts, warnings=tuple(warnings),
            resource_keys=resources, committed=False,
        )

    replace_map = {x.entry: x for x in proposals}

    _close_open_preview(p)
    with tx.directory_lock(p.parent):
        if expected_snapshot is not None and tx.Snapshot.read(p) != expected_snapshot:
            raise tx.IntegrityError('Target or revision changed before staging.')
        snap.verify()
        with tx.sibling(p, 'optimize', '.epub') as tmp:
            with zipfile.ZipFile(p, 'r') as zin:
                c_root = etree.fromstring(zin.read('META-INF/container.xml'), parser=_safe_xml_parser())
                opf_path = posixpath.normpath(urllib.parse.unquote(str(c_root.xpath('//*[local-name()="rootfile"]/@full-path')[0]).strip()))
                infos = zin.infolist()
                ordered = [zi for zi in infos if zi.filename == 'mimetype'] + [zi for zi in infos if zi.filename != 'mimetype']
                with zipfile.ZipFile(tmp, 'w') as zout:
                    for zi in ordered:
                        if zi.filename in replace_map:
                            opt = replace_map[zi.filename]
                            nzi = zipfile.ZipInfo(opt.new_entry, date_time=zi.date_time)
                            nzi.external_attr = zi.external_attr
                            nzi.compress_type = zipfile.ZIP_STORED if opt.new_format in ('JPEG', 'PNG', 'WEBP') else zipfile.ZIP_DEFLATED
                            zout.writestr(nzi, opt.data)
                        else:
                            nzi = zipfile.ZipInfo(zi.filename, date_time=zi.date_time)
                            nzi.external_attr = zi.external_attr
                            nzi.compress_type = zipfile.ZIP_STORED if zi.filename == 'mimetype' else (
                                zi.compress_type if zi.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) else zipfile.ZIP_DEFLATED
                            )
                            raw = zin.read(zi.filename)
                            if rename_map and zi.filename == opf_path:
                                raw = _rewrite_renamed_refs(raw, rename_map, zi.filename, is_opf=True)
                            elif rename_map and zi.filename.lower().endswith(('.xhtml', '.html', '.svg')):
                                raw = _rewrite_renamed_refs(raw_xml=raw, rename_map=rename_map, entry_name=zi.filename, is_opf=False)
                            elif rename_map and zi.filename.lower().endswith('.css'):
                                raw = _rewrite_css_refs(raw, rename_map, zi.filename)
                            zout.writestr(nzi, raw)
            tx._sync(tmp)
            cand_snap = tx.Snapshot.read(tmp)
            # Independently reopen staged archive and verify exact approved resource outputs and unchanged members
            with zipfile.ZipFile(tmp, 'r') as staged:
                s_names = staged.namelist()
                if len(s_names) != len(set(s_names)):
                    raise tx.IntegrityError('Staged archive contains duplicate entry names.')
                expected_final_names = {rename_map.get(n, n) for n in orig_digests}
                if set(s_names) != expected_final_names:
                    raise tx.IntegrityError('Staged archive entry set differs from reviewed plan.')
                new_digest_by_name = {new_name: new_dig for _, _, new_name, new_dig, *_ in resources}
                for sname, exp_dig in new_digest_by_name.items():
                    if hashlib.sha256(staged.read(sname)).hexdigest() != exp_dig:
                        raise tx.IntegrityError('Staged image differs from approved output.')
                for orig_name, orig_dig in orig_digests.items():
                    if orig_name in replace_map:
                        continue
                    if rename_map and (
                        orig_name == opf_path
                        or orig_name.lower().endswith(('.xhtml', '.html', '.svg', '.css'))
                    ):
                        continue
                    if hashlib.sha256(staged.read(orig_name)).hexdigest() != orig_dig:
                        raise tx.IntegrityError(f'Unexpected modification to unrelated resource: {orig_name}.')
            val_errs = 0
            if validate_native:
                policy = native_validation.resolve_validation_policy(validate_native=True, require_epubcheck=False)
                base_errs = native_validation.run_required_validation_gate(p, policy, stage='Baseline')
                cand_errs = native_validation.run_required_validation_gate(tmp, policy, stage='Candidate')
                val_errs = sum(cand_errs.values())
                new_errs = cand_errs - base_errs
                if new_errs:
                    sample = sorted(new_errs.keys())[0]
                    raise tx.IntegrityError(
                        f'Image optimization refused: introduced {sum(new_errs.values())} new validation error(s) '
                        f'({sample[1]} in {sample[2]}: {sample[3]}).'
                    )
            if cancel and cancel():
                raise tx.IntegrityError('Cancelled before publishing optimized images.')
            cand_snap.verify()
            snap.verify()
            saved_bak = tx.publish_backup(snap, p) if backup else None
            cand_snap.verify()
            snap.verify()
            if cancel and cancel():
                raise tx.IntegrityError('Cancelled before publishing optimized images.')
            new_size = tmp.stat().st_size
            os.replace(tmp, p)
        try:
            tx._sync_dir(p.parent)
        except OSError:
            pass
    return OptimizationReport(
        path=str(p), mode=mode, original_total_bytes=orig_total,
        proposed_total_bytes=new_size, bytes_saved=orig_total - new_size,
        changed_count=len(proposals), items=item_dicts, warnings=tuple(warnings),
        committed=True, backup_path=(str(saved_bak) if saved_bak else ''), validation_errors=val_errs,
        resource_keys=resources,
    )
