"""Shared, read-only document protection analysis for EPUB MetaManager.

Distinguishes confirmed protection states from inconclusive or unsupported checks
without ever modifying files, attempting decryption, or circumventing access controls.
Zero Tkinter dependency so it can be reused by document adapters, validators, GUIs,
and batch capability checks.
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lxml import etree

import archive_service

PROTECTION_NONE = 'none'
PROTECTION_DRM = 'drm'
PROTECTION_UNKNOWN_ENCRYPTION = 'unknown_encryption'
PROTECTION_FONT_OBFUSCATION = 'font_obfuscation'
PROTECTION_PASSWORD_PDF = 'password_pdf'
PROTECTION_SIGNED_PDF = 'signed_pdf'
PROTECTION_ENCRYPTED_ARCHIVE = 'encrypted_archive'
PROTECTION_INCONCLUSIVE = 'inconclusive'

FONT_OBFUSCATION_ALGORITHMS = frozenset({
    'http://www.idpf.org/2008/embedding',
    'http://ns.adobe.com/pdf/enc#RC',
})

_KNOWN_DRM_ALGORITHMS = frozenset({
    'http://www.w3.org/2001/04/xmlenc#aes128-cbc',
    'http://www.w3.org/2001/04/xmlenc#aes192-cbc',
    'http://www.w3.org/2001/04/xmlenc#aes256-cbc',
    'http://www.w3.org/2009/xmlenc11#aes128-gcm',
    'http://www.w3.org/2009/xmlenc11#aes256-gcm',
    'http://www.w3.org/2001/04/xmlenc#tripledes-cbc',
    'http://www.w3.org/2001/04/xmlenc#rsa-oaep-mgf1p',
    'http://www.w3.org/2001/04/xmlenc#rsa-1_5',
    'http://www.w3.org/2009/xmlenc11#rsa-oaep',
})

_DRM_MARKER_FILES = {
    'META-INF/sinf.xml': 'Apple FairPlay sinf.xml DRM marker',
    'META-INF/license.lcpl': 'Readium LCP license.lcpl DRM marker',
}

_ADOBE_ADEPT_NS = 'http://ns.adobe.com/adept'


def _inspect_rights_xml(zf: zipfile.ZipFile) -> tuple[str, str, str, tuple[str, ...], tuple[str, ...]]:
    """Inspect META-INF/rights.xml without inferring vendor DRM from filename alone.

    Returns (status, confidence, summary, mechanisms, notes).
    """
    try:
        raw = _read_zip_entry_bounded(zf, 'META-INF/rights.xml', _MAX_ENC_XML_BYTES)
        root = etree.fromstring(raw, parser=_xml_parser())
    except Exception as exc:
        return (
            PROTECTION_INCONCLUSIVE,
            'inconclusive',
            'Unable to inspect META-INF/rights.xml.',
            ('rights.xml',),
            (f'Inspection failed safely: {exc}', 'Original file is preserved.'),
        )
    ns_vals = {str(v) for v in (root.nsmap or {}).values() if v}
    tag_ns = etree.QName(root).namespace if isinstance(root.tag, str) and root.tag.startswith('{') else ''
    local_names = {etree.QName(el).localname.lower() for el in root.iter() if isinstance(el.tag, str)}
    if (
        _ADOBE_ADEPT_NS in ns_vals
        or tag_ns == _ADOBE_ADEPT_NS
        or 'adept' in (root.tag or '').lower()
        or ({'licenseToken', 'hmac', 'encryptedKey'} & {etree.QName(el).localname for el in root.iter() if isinstance(el.tag, str)})
    ):
        return (
            PROTECTION_DRM,
            'confirmed',
            'Adobe ADEPT DRM rights.xml detected.',
            ('Adobe ADEPT rights.xml',),
            ('DRM removal and circumvention are not supported. Original file is preserved.',),
        )
    if 'license' in local_names or 'rights' in local_names:
        return (
            PROTECTION_UNKNOWN_ENCRYPTION,
            'inconclusive',
            'Unrecognized META-INF/rights.xml protection indicator detected.',
            ('META-INF/rights.xml (unverified indicator)',),
            (
                'Filename rights.xml alone does not confirm a specific DRM vendor; '
                'refusing edits conservatively until protection status is verified.',
            ),
        )
    return (
        PROTECTION_INCONCLUSIVE,
        'inconclusive',
        'Unrecognized META-INF/rights.xml declaration detected.',
        ('META-INF/rights.xml',),
        ('Refusing edits conservatively because rights.xml content is unrecognized.',),
    )

_MAX_ENC_XML_BYTES = 10 * 1024 * 1024
_MAX_PDF_BYTES = 250 * 1024 * 1024


@dataclass(frozen=True)
class ProtectionReport:
    path: str
    format_label: str
    status: str
    confidence: str  # 'confirmed' | 'inconclusive'
    editable: bool
    requires_confirmation: bool
    summary: str
    mechanisms: tuple[str, ...] = ()
    encrypted_resources: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    @property
    def is_protected(self) -> bool:
        return self.status not in (PROTECTION_NONE, PROTECTION_FONT_OBFUSCATION)

    def to_dict(self) -> dict[str, Any]:
        return {
            'path': self.path,
            'format_label': self.format_label,
            'status': self.status,
            'confidence': self.confidence,
            'editable': self.editable,
            'requires_confirmation': self.requires_confirmation,
            'summary': self.summary,
            'mechanisms': list(self.mechanisms),
            'encrypted_resources': list(self.encrypted_resources),
            'notes': list(self.notes),
        }


def _detect_format_label(path: Path) -> str:
    low = path.name.lower()
    for compound, label in (
        ('.fb2.zip', 'FB2.ZIP'),
        ('.fb2.gz', 'FB2.GZ'),
        ('.fb2.bz2', 'FB2.BZ2'),
        ('.fb2.xz', 'FB2.XZ'),
    ):
        if low.endswith(compound):
            return label
    return path.suffix.lstrip('.').upper() or 'UNKNOWN'


def _xml_parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)


def _read_zip_entry_bounded(zf: zipfile.ZipFile, name: str, max_bytes: int) -> bytes:
    with zf.open(name, 'r') as f:
        data = f.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f'{name} exceeds safe analysis size limit')
    return data


def _extract_encrypted_entries_from_xml(
    root: etree._Element, max_resources: int
) -> tuple[list[str], list[str], list[str], bool, bool]:
    """Return (algorithms, resource_uris, obf_font_uris, has_drm_alg, has_unknown_alg) from encryption.xml."""
    algs: list[str] = []
    seen_algs: set[str] = set()
    resources: list[str] = []
    seen_res: set[str] = set()
    obf_resources: list[str] = []
    seen_obf: set[str] = set()
    has_drm = False
    has_unknown = False

    for enc_data in root.xpath('//*[local-name()="EncryptedData"]'):
        methods = enc_data.xpath('.//*[local-name()="EncryptionMethod"]/@Algorithm')
        row_algs = [str(a).strip() for a in methods if str(a).strip()]
        if not row_algs:
            has_unknown = True
        row_is_obf = bool(row_algs) and all(a in FONT_OBFUSCATION_ALGORITHMS for a in row_algs)
        for a in row_algs:
            if a not in seen_algs:
                seen_algs.add(a)
                algs.append(a)
            if a in FONT_OBFUSCATION_ALGORITHMS:
                continue
            if a in _KNOWN_DRM_ALGORITHMS or 'xmlenc' in a.lower() or 'lcp' in a.lower() or 'drm' in a.lower():
                has_drm = True
            else:
                has_unknown = True
        for uri in enc_data.xpath('.//*[local-name()="CipherReference"]/@URI'):
            u = str(uri).strip()
            if not u:
                continue
            if row_is_obf:
                if u not in seen_obf and len(obf_resources) < max_resources:
                    seen_obf.add(u)
                    obf_resources.append(u)
            else:
                if u not in seen_res and len(resources) < max_resources:
                    seen_res.add(u)
                    resources.append(u)

    # Also catch standalone EncryptionMethod elements outside EncryptedData
    for a_raw in root.xpath('//*[local-name()="EncryptionMethod"]/@Algorithm'):
        a = str(a_raw).strip()
        if not a:
            continue
        if a not in seen_algs:
            seen_algs.add(a)
            algs.append(a)
        if a in FONT_OBFUSCATION_ALGORITHMS:
            continue
        if a in _KNOWN_DRM_ALGORITHMS or 'xmlenc' in a.lower() or 'lcp' in a.lower() or 'drm' in a.lower():
            has_drm = True
        else:
            has_unknown = True

    return algs, resources, obf_resources, has_drm, has_unknown


def _analyze_epub(path: Path, max_resources: int) -> ProtectionReport:
    try:
        with zipfile.ZipFile(path, 'r') as zf:
            infos = zf.infolist()
            names = {i.filename for i in infos}
            enc_zip_entries = [i.filename for i in infos if i.flag_bits & 1][:max_resources]
            if enc_zip_entries:
                return ProtectionReport(
                    path=str(path),
                    format_label='EPUB',
                    status=PROTECTION_ENCRYPTED_ARCHIVE,
                    confidence='confirmed',
                    editable=False,
                    requires_confirmation=False,
                    summary='Encrypted ZIP archive entries detected.',
                    mechanisms=('zip_encryption',),
                    encrypted_resources=tuple(enc_zip_entries),
                    notes=('Encrypted ZIP entries cannot be edited. Original file is preserved.',),
                )

            drm_markers = [desc for marker, desc in _DRM_MARKER_FILES.items() if marker in names]
            if drm_markers:
                marker_names = tuple(m for m in _DRM_MARKER_FILES if m in names)
                return ProtectionReport(
                    path=str(path),
                    format_label='EPUB',
                    status=PROTECTION_DRM,
                    confidence='confirmed',
                    editable=False,
                    requires_confirmation=False,
                    summary='DRM-protected EPUB detected.',
                    mechanisms=tuple(drm_markers),
                    encrypted_resources=marker_names,
                    notes=('DRM removal and circumvention are not supported. Original file is preserved.',),
                )

            if 'META-INF/rights.xml' in names:
                r_status, r_conf, r_sum, r_mechs, r_notes = _inspect_rights_xml(zf)
                return ProtectionReport(
                    path=str(path),
                    format_label='EPUB',
                    status=r_status,
                    confidence=r_conf,
                    editable=False,
                    requires_confirmation=False,
                    summary=r_sum,
                    mechanisms=r_mechs,
                    encrypted_resources=('META-INF/rights.xml',),
                    notes=r_notes,
                )

            if 'META-INF/encryption.xml' in names:
                try:
                    raw = _read_zip_entry_bounded(zf, 'META-INF/encryption.xml', _MAX_ENC_XML_BYTES)
                    root = etree.fromstring(raw, parser=_xml_parser())
                except Exception as exc:
                    return ProtectionReport(
                        path=str(path),
                        format_label='EPUB',
                        status=PROTECTION_INCONCLUSIVE,
                        confidence='inconclusive',
                        editable=False,
                        requires_confirmation=False,
                        summary='Unable to inspect META-INF/encryption.xml.',
                        mechanisms=('encryption.xml',),
                        notes=(f'Inspection failed safely: {exc}',),
                    )
                algs, resources, obf_resources, has_drm, has_unknown = _extract_encrypted_entries_from_xml(root, max_resources)
                missing_res = [r for r in resources if r not in names]
                res_conf = 'inconclusive' if missing_res else 'confirmed'
                missing_note = (
                    (f'Referenced encrypted resource(s) absent from archive: {", ".join(missing_res[:5])}.',)
                    if missing_res else ()
                )
                if has_drm:
                    return ProtectionReport(
                        path=str(path),
                        format_label='EPUB',
                        status=PROTECTION_DRM,
                        confidence=res_conf,
                        editable=False,
                        requires_confirmation=False,
                        summary='DRM / encrypted EPUB content detected.',
                        mechanisms=tuple(algs) or ('encryption.xml',),
                        encrypted_resources=tuple(resources),
                        notes=('Encrypted EPUB content cannot be edited. Original file is preserved.',) + missing_note,
                    )
                if has_unknown:
                    return ProtectionReport(
                        path=str(path),
                        format_label='EPUB',
                        status=PROTECTION_UNKNOWN_ENCRYPTION,
                        confidence=res_conf,
                        editable=False,
                        requires_confirmation=False,
                        summary='Unknown encryption mechanism in META-INF/encryption.xml.',
                        mechanisms=tuple(algs) or ('unknown',),
                        encrypted_resources=tuple(resources),
                        notes=('Refusing edits because encryption algorithm is unrecognized.',) + missing_note,
                    )
                if algs and all(a in FONT_OBFUSCATION_ALGORITHMS for a in algs):
                    labels = []
                    if 'http://www.idpf.org/2008/embedding' in algs:
                        labels.append('IDPF font obfuscation')
                    if 'http://ns.adobe.com/pdf/enc#RC' in algs:
                        labels.append('Adobe font obfuscation')
                    missing_fonts = [r for r in obf_resources if r not in names]
                    font_conf = 'inconclusive' if missing_fonts else 'confirmed'
                    font_notes = (
                        'Obfuscated embedded fonts are preserved unchanged during metadata edits.',
                    ) + (
                        (f'Referenced obfuscated font resource(s) absent from archive: {", ".join(missing_fonts[:5])}.',)
                        if missing_fonts else ()
                    )
                    return ProtectionReport(
                        path=str(path),
                        format_label='EPUB',
                        status=PROTECTION_FONT_OBFUSCATION,
                        confidence=font_conf,
                        editable=True,
                        requires_confirmation=False,
                        summary='Standard EPUB font obfuscation only (not DRM).',
                        mechanisms=tuple(labels) or tuple(algs),
                        notes=font_notes,
                    )

            return ProtectionReport(
                path=str(path),
                format_label='EPUB',
                status=PROTECTION_NONE,
                confidence='confirmed',
                editable=True,
                requires_confirmation=False,
                summary='No protection detected.',
            )
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        return ProtectionReport(
            path=str(path),
            format_label='EPUB',
            status=PROTECTION_INCONCLUSIVE,
            confidence='inconclusive',
            editable=False,
            requires_confirmation=False,
            summary='Protection check inconclusive (invalid or unreadable EPUB).',
            notes=(str(exc),),
        )


def _analyze_pdf(path: Path) -> ProtectionReport:
    try:
        if path.stat().st_size > _MAX_PDF_BYTES:
            return ProtectionReport(
                path=str(path),
                format_label='PDF',
                status=PROTECTION_INCONCLUSIVE,
                confidence='inconclusive',
                editable=False,
                requires_confirmation=False,
                summary='PDF exceeds safe inspection size limit (250 MB).',
            )
        from documents import _detect_pdf_signature, _require_pypdf

        PdfReader, _ = _require_pypdf()
        reader = PdfReader(str(path), strict=False)
        if reader.is_encrypted:
            return ProtectionReport(
                path=str(path),
                format_label='PDF',
                status=PROTECTION_PASSWORD_PDF,
                confidence='confirmed',
                editable=False,
                requires_confirmation=False,
                summary='Password-protected / encrypted PDF.',
                mechanisms=('pdf_encryption',),
                notes=('Encrypted PDFs cannot be modified. Original file is preserved.',),
            )
        if _detect_pdf_signature(reader):
            return ProtectionReport(
                path=str(path),
                format_label='PDF',
                status=PROTECTION_SIGNED_PDF,
                confidence='confirmed',
                editable=True,
                requires_confirmation=True,
                summary='Digitally signed PDF (editing invalidates signatures).',
                mechanisms=('pdf_digital_signature',),
                notes=('Explicit confirmation is required before modifying a digitally signed PDF.',),
            )
        return ProtectionReport(
            path=str(path),
            format_label='PDF',
            status=PROTECTION_NONE,
            confidence='confirmed',
            editable=True,
            requires_confirmation=False,
            summary='No protection detected.',
        )
    except Exception as exc:
        return ProtectionReport(
            path=str(path),
            format_label='PDF',
            status=PROTECTION_INCONCLUSIVE,
            confidence='inconclusive',
            editable=False,
            requires_confirmation=False,
            summary='Protection check inconclusive (PDF could not be inspected).',
            notes=(str(exc),),
        )


def _analyze_zip_container(path: Path, fmt_label: str, max_resources: int) -> ProtectionReport:
    try:
        with zipfile.ZipFile(path, 'r') as zf:
            enc_entries = [i.filename for i in zf.infolist() if i.flag_bits & 1][:max_resources]
        if enc_entries:
            return ProtectionReport(
                path=str(path),
                format_label=fmt_label,
                status=PROTECTION_ENCRYPTED_ARCHIVE,
                confidence='confirmed',
                editable=False,
                requires_confirmation=False,
                summary=f'Encrypted {fmt_label} archive entries detected.',
                mechanisms=('zip_encryption',),
                encrypted_resources=tuple(enc_entries),
                notes=('Encrypted archives cannot be edited. Original file is preserved.',),
            )
        return ProtectionReport(
            path=str(path),
            format_label=fmt_label,
            status=PROTECTION_NONE,
            confidence='confirmed',
            editable=True,
            requires_confirmation=False,
            summary='No protection detected.',
        )
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        return ProtectionReport(
            path=str(path),
            format_label=fmt_label,
            status=PROTECTION_INCONCLUSIVE,
            confidence='inconclusive',
            editable=False,
            requires_confirmation=False,
            summary=f'Protection check inconclusive (invalid or unreadable {fmt_label}).',
            notes=(str(exc),),
        )


def _analyze_rar_or_7z(path: Path, fmt_label: str, magic: str) -> ProtectionReport:
    if magic in ('rar4', 'rar5'):
        flags = archive_service.detect_rar_flags(path)
        is_enc = bool(flags.get('encrypted_headers'))
        is_mv = bool(flags.get('multi_volume'))
        if is_enc:
            return ProtectionReport(
                path=str(path),
                format_label=fmt_label,
                status=PROTECTION_ENCRYPTED_ARCHIVE,
                confidence='confirmed',
                editable=False,
                requires_confirmation=False,
                summary='Encrypted RAR archive detected.',
                mechanisms=(f'{magic}_header_encrypted',),
                notes=('Encrypted RAR archives are refused. Original file is preserved.',),
            )
        if is_mv:
            return ProtectionReport(
                path=str(path),
                format_label=fmt_label,
                status=PROTECTION_INCONCLUSIVE,
                confidence='inconclusive',
                editable=False,
                requires_confirmation=False,
                summary='Multi-volume RAR archive (unsupported).',
                mechanisms=(f'{magic}_multivolume',),
            )

    probe = archive_service.probe_optional_archive_backend()
    if probe.get('available') != '1':
        return ProtectionReport(
            path=str(path),
            format_label=fmt_label,
            status=PROTECTION_INCONCLUSIVE,
            confidence='inconclusive',
            editable=False,
            requires_confirmation=False,
            summary=f'Protection check inconclusive (optional libarchive backend unavailable for {fmt_label}).',
            notes=('Cannot confirm absence of per-entry encryption without the optional archive backend.',),
        )

    try:
        with archive_service.open_archive(path):
            return ProtectionReport(
                path=str(path),
                format_label=fmt_label,
                status=PROTECTION_NONE,
                confidence='confirmed',
                editable=False,  # CB7/CBR remain read-only containers until converted
                requires_confirmation=False,
                summary=f'No protection detected (read-only {fmt_label} container).',
            )
    except archive_service.ArchiveEncryptedError as exc:
        return ProtectionReport(
            path=str(path),
            format_label=fmt_label,
            status=PROTECTION_ENCRYPTED_ARCHIVE,
            confidence='confirmed',
            editable=False,
            requires_confirmation=False,
            summary=f'Encrypted {fmt_label} archive detected.',
            mechanisms=(f'{magic}_encryption',),
            notes=(str(exc),),
        )
    except archive_service.ArchiveError as exc:
        return ProtectionReport(
            path=str(path),
            format_label=fmt_label,
            status=PROTECTION_INCONCLUSIVE,
            confidence='inconclusive',
            editable=False,
            requires_confirmation=False,
            summary=f'Protection check inconclusive ({fmt_label} inspection failed).',
            notes=(str(exc),),
        )


def analyze_protection(target: Path | str | Any, *, max_resources: int = 50) -> ProtectionReport:
    """Inspect a document file or open adapter read-only and classify its protection state."""
    path = Path(target.path) if hasattr(target, 'path') else Path(target)
    fmt_label = _detect_format_label(path)

    if not path.is_file():
        return ProtectionReport(
            path=str(path),
            format_label=fmt_label,
            status=PROTECTION_INCONCLUSIVE,
            confidence='inconclusive',
            editable=False,
            requires_confirmation=False,
            summary='File not found or not a regular file.',
        )

    try:
        magic = archive_service.detect_container_signature(path)
    except OSError as exc:
        return ProtectionReport(
            path=str(path),
            format_label=fmt_label,
            status=PROTECTION_INCONCLUSIVE,
            confidence='inconclusive',
            editable=False,
            requires_confirmation=False,
            summary='Protection check inconclusive (file unreadable).',
            notes=(str(exc),),
        )

    if fmt_label == 'EPUB' or (magic == 'zip' and path.suffix.lower() == '.epub'):
        return _analyze_epub(path, max_resources)
    if fmt_label == 'PDF' or magic == 'pdf':
        return _analyze_pdf(path)
    if fmt_label in ('CBZ', 'FB2.ZIP', 'FBZ'):
        return _analyze_zip_container(path, fmt_label, max_resources)
    if fmt_label in ('CBT', 'FB2', 'FB2.GZ', 'FB2.BZ2', 'FB2.XZ'):
        return ProtectionReport(
            path=str(path),
            format_label=fmt_label,
            status=PROTECTION_NONE,
            confidence='confirmed',
            editable=True,
            requires_confirmation=False,
            summary='No container-level protection detected.',
            notes=('Format container does not natively support standard DRM/password encryption.',),
        )
    if fmt_label in ('CBR', 'CB7') or magic in ('rar4', 'rar5', '7z'):
        return _analyze_rar_or_7z(path, fmt_label, magic)

    return ProtectionReport(
        path=str(path),
        format_label=fmt_label,
        status=PROTECTION_INCONCLUSIVE,
        confidence='inconclusive',
        editable=False,
        requires_confirmation=False,
        summary=f'Protection status unknown for unsupported format ({fmt_label}).',
        notes=('Format is not supported for inspection or editing.',),
    )
