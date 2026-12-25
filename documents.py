"""Multi-format document adapter layer (EPUB, PDF, FB2, FB2.ZIP, FBZ, FB2.GZ, FB2.BZ2, FB2.XZ, CBZ, CBT, CB7, and CBR).

- EPUB 2/3 via epub_metadata.Book
- PDF via pypdf (Document Info + XMP synchronization)
- FB2, FB2.ZIP, FBZ, FB2.GZ, FB2.BZ2 & FB2.XZ via secure lxml XML + stdlib containers
- CBZ & CBT via ComicInfo.xml + shared archive_service (preserving all comic pages byte-for-byte)
- CB7 & CBR read-only via optional isolated libarchive/bsdtar backend (convertible losslessly to CBZ/CBT)
"""
import base64, bz2, copy, datetime, gzip, importlib.util, io, lzma, os, re, shutil, tarfile, tempfile, unicodedata, zipfile
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

import archive_service
import mutations

from epub_metadata import (
    Book, EpubError, ExternalChange, KEYS, LISTS, MAX_ARCHIVE_ENTRIES, MAX_COVER_BYTES,
    MAX_ENTRY_BYTES as MAX_SINGLE_ENTRY, MAX_TOTAL_UNCOMPRESSED, MAX_XML_BYTES, _parse_xml_safe,
    _read_bounded, empty_fields, is_safe_archive_path, validate_epub,
)

SUPPORTED_EXTENSIONS = (
    '.epub', '.pdf', '.fb2', '.fb2.zip', '.fbz', '.fb2.gz', '.fb2.bz2', '.fb2.xz',
    '.cbz', '.cbt', '.cb7', '.cbr',
)
MAX_PDF_BYTES = 250 * 1024 * 1024
MAX_FB2_BYTES = 100 * 1024 * 1024
_CBZ_IMG_EXTS = ('.jpg', '.jpeg', '.png', '.webp', '.gif')
FB2_NS = 'http://www.gribuser.ru/xml/fictionbook/2.0'
XLINK_NS = 'http://www.w3.org/1999/xlink'

X_NS = 'adobe:ns:meta/'
RDF_NS = 'http://www.w3.org/1999/02/22-rdf-syntax-ns#'
DC_NS = 'http://purl.org/dc/elements/1.1/'
PDF_NS = 'http://ns.adobe.com/pdf/1.3/'
XMP_NS = 'http://ns.adobe.com/xap/1.0/'
PRISM_NS = 'http://prismstandard.org/namespaces/basic/2.0/'


@dataclass(frozen=True)
class FormatCapabilities:
    format_id: str
    label: str
    extensions: tuple
    readable_fields: frozenset
    writable_fields: frozenset
    supports_cover: bool = False
    supports_cover_replace: bool = False
    supports_content_cleanup: bool = False
    supports_unknown_strip: bool = False
    is_read_only: bool = False
    convertible_formats: tuple = ()
    requires_optional_backend: bool = False
    limitations: tuple = ()


EPUB_CAPS = FormatCapabilities(
    format_id='epub',
    label='EPUB',
    extensions=('.epub',),
    readable_fields=frozenset(KEYS),
    writable_fields=frozenset(KEYS),
    supports_cover=True,
    supports_cover_replace=True,
    supports_content_cleanup=True,
    supports_unknown_strip=True,
    limitations=('DRM/encrypted EPUBs are refused.',),
)

PDF_WRITABLE = frozenset({'title', 'authors', 'tags', 'description', 'date', 'language', 'publisher', 'isbn', 'rights'})
PDF_CAPS = FormatCapabilities(
    format_id='pdf',
    label='PDF',
    extensions=('.pdf',),
    readable_fields=PDF_WRITABLE,
    writable_fields=PDF_WRITABLE,
    supports_cover=False,
    supports_cover_replace=False,
    supports_content_cleanup=False,
    supports_unknown_strip=False,
    limitations=(
        'PDF cover editing is not supported (page 1 is document content, not an EPUB cover resource).',
        'Encrypted/password-protected PDFs are refused.',
        'Modifying metadata on digitally signed PDFs invalidates digital signatures.',
        'Fields without standard PDF/XMP equivalents (title sort, author sort, series, ASIN, translators) are disabled.',
    ),
)

FB2_WRITABLE = frozenset({
    'title', 'authors', 'tags', 'description', 'date', 'language',
    'publisher', 'isbn', 'series', 'series_index', 'translators',
})
FB2_CAPS = FormatCapabilities(
    format_id='fb2',
    label='FB2',
    extensions=('.fb2', '.fb2.zip', '.fbz', '.fb2.gz', '.fb2.bz2', '.fb2.xz'),
    readable_fields=FB2_WRITABLE,
    writable_fields=FB2_WRITABLE,
    supports_cover=True,
    supports_cover_replace=True,
    supports_content_cleanup=False,
    supports_unknown_strip=False,
    limitations=(
        'Supports FictionBook 2.0 metadata and embedded cover binary replacement (.fb2, .fb2.zip, .fbz, .fb2.gz, .fb2.bz2, .fb2.xz).',
        'Unrelated XML elements, namespaces, embedded binaries, and ZIP archive entries are preserved.',
        'Ambiguous ZIP archives containing multiple .fb2 files are refused.',
    ),
)

CBZ_WRITABLE = frozenset({
    'title', 'authors', 'contributors', 'tags', 'description', 'date',
    'language', 'publisher', 'series', 'series_index', 'format',
})
CBZ_CAPS = FormatCapabilities(
    format_id='cbz',
    label='CBZ',
    extensions=('.cbz',),
    readable_fields=CBZ_WRITABLE,
    writable_fields=CBZ_WRITABLE,
    supports_cover=True,
    supports_cover_replace=False,
    supports_content_cleanup=False,
    supports_unknown_strip=False,
    convertible_formats=('cbt', 'cbz'),
    limitations=(
        'Uses ComicInfo.xml for metadata (Format field maps to ComicInfo Volume; Series Index maps to Issue Number).',
        'Cover preview displays the first comic page; cover replacement is disabled to preserve original comic pages.',
        'ComicInfo.xml is created only when saving explicit metadata edits.',
    ),
)

CBT_CAPS = FormatCapabilities(
    format_id='cbt',
    label='CBT',
    extensions=('.cbt',),
    readable_fields=CBZ_WRITABLE,
    writable_fields=CBZ_WRITABLE,
    supports_cover=True,
    supports_cover_replace=False,
    supports_content_cleanup=False,
    supports_unknown_strip=False,
    convertible_formats=('cbz', 'cbt'),
    limitations=(
        'TAR-based comic archive using ComicInfo.xml (Format maps to Volume; Series Index maps to Issue Number).',
        'Cover preview displays the first comic page; cover replacement is disabled to preserve original comic pages.',
        'ComicInfo.xml is created only when saving explicit metadata edits; symlinks, hard links, and special TAR entries are refused.',
    ),
)

CB7_CAPS = FormatCapabilities(
    format_id='cb7',
    label='CB7',
    extensions=('.cb7',),
    readable_fields=CBZ_WRITABLE,
    writable_fields=frozenset(),
    supports_cover=True,
    supports_cover_replace=False,
    supports_content_cleanup=False,
    supports_unknown_strip=False,
    is_read_only=True,
    convertible_formats=('cbz', 'cbt'),
    requires_optional_backend=True,
    limitations=(
        'CB7 (7-Zip) is read-only via optional libarchive/bsdtar backend.',
        'Convert losslessly to CBZ or CBT (Tools -> Convert Archive or File -> Save As) to edit ComicInfo.xml.',
        'Direct CB7 writing is not supported.',
    ),
)

CBR_CAPS = FormatCapabilities(
    format_id='cbr',
    label='CBR',
    extensions=('.cbr',),
    readable_fields=CBZ_WRITABLE,
    writable_fields=frozenset(),
    supports_cover=True,
    supports_cover_replace=False,
    supports_content_cleanup=False,
    supports_unknown_strip=False,
    is_read_only=True,
    convertible_formats=('cbz', 'cbt'),
    requires_optional_backend=True,
    limitations=(
        'CBR (RAR4/RAR5) is read-only via optional libarchive/bsdtar backend.',
        'RAR creation is not supported; convert losslessly to CBZ or CBT to edit ComicInfo.xml.',
        'Encrypted and multi-volume RAR archives are refused.',
    ),
)


def document_extension(path):
    """Return normalized extension including compound '.fb2.zip', '.fb2.gz', '.fb2.bz2', and '.fb2.xz'."""
    name = Path(path).name.lower()
    for compound in ('.fb2.zip', '.fb2.gz', '.fb2.bz2', '.fb2.xz'):
        if name.endswith(compound):
            return compound
    return Path(path).suffix.lower()


def _detect_magic(path):
    """Inspect leading file signature bytes rather than trusting filename extensions alone."""
    return archive_service.detect_container_signature(path)


def _read_gzip_bounded(path, max_bytes=MAX_FB2_BYTES):
    """Read a GZIP stream with strict uncompressed byte cap to prevent decompression bombs."""
    chunks = []
    total = 0
    try:
        with gzip.open(path, 'rb') as gz:
            while True:
                buf = gz.read(65536)
                if not buf:
                    break
                total += len(buf)
                if total > max_bytes:
                    raise EpubError(f'GZIP uncompressed content exceeds safe size limit ({max_bytes // (1024 * 1024)} MB)')
                chunks.append(buf)
    except EpubError:
        raise
    except (OSError, EOFError, gzip.BadGzipFile) as e:
        raise EpubError(f'Invalid GZIP archive: {e}') from e
    return b''.join(chunks)


def _tar_read_mode(path):
    """Validate actual signature and determine safe tarfile open mode ('r:', 'r:gz', 'r:bz2', 'r:xz')."""
    magic = _detect_magic(path)
    if magic == 'tar':
        return 'r:', 'w:'
    if magic == 'gzip':
        return 'r:gz', 'w:gz'
    if magic == 'bzip2':
        return 'r:bz2', 'w:bz2'
    if magic == 'xz':
        return 'r:xz', 'w:xz'
    raise EpubError(f'File signature ({magic}) is not a valid TAR archive')


def _normalize_tar_name(name):
    s = str(name or '')
    while s.startswith('./'):
        s = s[2:]
    return s


def _check_tar_safety(tf):
    """Stream TAR headers with tf.next(), enforcing entry count, type, path, duplicate, and size limits up front."""
    members = []
    seen = set()
    total_unc = 0
    while True:
        m = tf.next()
        if m is None:
            break
        if len(members) >= MAX_ARCHIVE_ENTRIES:
            raise EpubError(f'TAR archive exceeds safe entry limit ({MAX_ARCHIVE_ENTRIES})')
        if m.issym():
            raise EpubError(f'TAR symbolic link refused: {m.name}')
        if m.islnk():
            raise EpubError(f'TAR hard link refused: {m.name}')
        if m.ischr() or m.isblk() or m.isfifo() or m.isdev():
            raise EpubError(f'TAR special device/FIFO entry refused: {m.name}')
        if getattr(m, 'sparse', None):
            raise EpubError(f'TAR sparse entry refused: {m.name}')
        if not (m.isfile() or m.isdir()):
            raise EpubError(f'Unsupported TAR entry type refused: {m.name}')
        norm = _normalize_tar_name(m.name)
        if norm in ('', '.'):
            if m.isdir():
                members.append(m)
                continue
            raise EpubError(f'Unsafe TAR entry name: {m.name!r}')
        if not is_safe_archive_path(norm):
            raise EpubError(f'Unsafe TAR path refused: {m.name}')
        key = norm.rstrip('/')
        if key in seen:
            raise EpubError(f'TAR archive contains duplicate entry: {m.name}')
        seen.add(key)
        if m.isfile():
            if m.size < 0 or m.size > MAX_SINGLE_ENTRY:
                raise EpubError(f'TAR entry exceeds single-entry size limit: {m.name}')
            total_unc += m.size
            if total_unc > MAX_TOTAL_UNCOMPRESSED:
                raise EpubError('TAR archive exceeds total uncompressed size limit')
        members.append(m)
    if not members:
        raise EpubError('TAR archive is empty')
    return members


def _read_tar_member_bounded(tf, member, max_bytes):
    """Read a TAR regular file entry with a hard byte limit independent of header size."""
    f = tf.extractfile(member)
    if f is None:
        raise EpubError(f'Cannot read TAR entry: {member.name}')
    chunks = []
    total = 0
    with f:
        while True:
            buf = f.read(65536)
            if not buf:
                break
            total += len(buf)
            if total > max_bytes:
                raise EpubError(f'TAR entry exceeds safe size limit ({max_bytes // (1024 * 1024)} MB): {member.name}')
            chunks.append(buf)
    return b''.join(chunks)

def get_document_protection(doc_or_path):
    """Return a read-only ProtectionReport for a document adapter or filesystem path."""
    try:
        import document_protection
        return document_protection.analyze_protection(doc_or_path)
    except Exception:
        return None


# Attach format metadata onto existing EPUB Book class without rewriting it
Book.format_id = 'epub'
Book.format_label = 'EPUB'
Book.capabilities = EPUB_CAPS
Book.is_signed = False


def _xmp_parser():
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)


def _detect_pdf_signature(reader):
    """Detect digital signatures (/AcroForm /SigFlags, /FT /Sig fields, or /Perms /DocMDP)."""
    try:
        root = reader.trailer.get('/Root')
        if hasattr(root, 'get_object'):
            root = root.get_object()
        if not isinstance(root, dict):
            return False
        perms = root.get('/Perms')
        if hasattr(perms, 'get_object'):
            perms = perms.get_object()
        if isinstance(perms, dict) and ('/DocMDP' in perms or '/UR3' in perms):
            return True
        acro = root.get('/AcroForm')
        if hasattr(acro, 'get_object'):
            acro = acro.get_object()
        if isinstance(acro, dict):
            sf = acro.get('/SigFlags')
            if isinstance(sf, int) and (sf & 1):
                return True
            fields = acro.get('/Fields')
            if hasattr(fields, 'get_object'):
                fields = fields.get_object()
            if isinstance(fields, list):
                pending, seen = list(fields), set()
                while pending:
                    ref = pending.pop()
                    obj = ref.get_object() if hasattr(ref, 'get_object') else ref
                    if id(obj) in seen:
                        continue
                    seen.add(id(obj))
                    if len(seen) > 10000 or not isinstance(obj, dict):
                        return True
                    if obj.get('/FT') == '/Sig':
                        return True
                    children = obj.get('/Kids', [])
                    pending.extend(children.get_object() if hasattr(children, 'get_object') else children)
    except Exception:
        # Uncertain signature state requires the same explicit consent.
        return True
    return False


def _format_pdf_date(s):
    """Parse PDF D:YYYYMMDDHHmmSS... or ISO date into clean YYYY-MM-DD (or raw if custom)."""
    raw = str(s or '').strip()
    m = re.match(r'^D:(\d{4})(\d{2})?(\d{2})?', raw)
    if m:
        y, mo, da = m.group(1), m.group(2), m.group(3)
        return f'{y}-{mo}-{da}' if (mo and da) else (f'{y}-{mo}' if mo else y)
    return raw


def _to_pdf_date(s):
    raw = str(s or '').strip()
    m = re.match(r'^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?$', raw)
    if m:
        return f'D:{m.group(1)}{m.group(2) or "01"}{m.group(3) or "01"}000000Z'
    return raw


def _read_xmp_bytes(reader):
    try:
        root = reader.trailer.get('/Root')
        if hasattr(root, 'get_object'):
            root = root.get_object()
        if isinstance(root, dict) and '/Metadata' in root:
            md = root['/Metadata']
            if hasattr(md, 'get_object'):
                md = md.get_object()
            if hasattr(md, 'get_data'):
                return md.get_data()
            raise EpubError('Unexpected PDF metadata object')
    except Exception as exc:
        raise EpubError('Cannot safely read PDF metadata') from exc
    return None


def _parse_xmp_root(xmp_bytes):
    """Parse an XMP packet namespace-aware (supports any prefix for xmpmeta or standalone rdf:RDF)."""
    if not xmp_bytes or not xmp_bytes.strip():
        return None
    raw = xmp_bytes.lstrip(b'\xef\xbb\xbf \t\r\n')
    # Strip xpacket processing instructions around the XML payload
    cleaned = re.sub(rb'<\?xpacket\b.*?\?>', b'', raw, flags=re.S).strip()
    candidates = [cleaned] if cleaned else []
    m = re.search(
        rb'<([A-Za-z_][\w.-]*:)?xmpmeta\b.*?</([A-Za-z_][\w.-]*:)?xmpmeta>'
        rb'|<([A-Za-z_][\w.-]*:)?RDF\b.*?</([A-Za-z_][\w.-]*:)?RDF>',
        raw, re.S,
    )
    if m and m.group(0) not in candidates:
        candidates.append(m.group(0))
    last_err = None
    for chunk in candidates:
        try:
            root = etree.fromstring(chunk, _xmp_parser())
            if root.tag in (f'{{{X_NS}}}xmpmeta', f'{{{RDF_NS}}}RDF'):
                return root
            # Handle XML wrapper containing an xmpmeta or rdf:RDF descendant
            inner = root.find(f'.//{{{X_NS}}}xmpmeta')
            if inner is None:
                inner = root.find(f'.//{{{RDF_NS}}}RDF')
            if inner is not None:
                return inner
        except Exception as e:
            last_err = e
    raise EpubError(f'Existing XMP metadata could not be parsed safely: {last_err or "unrecognized XMP root"}')


def _parse_xmp_fields(xmp_bytes):
    """Extract dc/prism/pdf/xmp fields from an existing XMP XML packet, preserving unknown XML."""
    out = {}
    if not xmp_bytes or not xmp_bytes.strip():
        return out
    try:
        root = _parse_xmp_root(xmp_bytes)
    except Exception:
        return out
    if root is None:
        return out

    def _bag_or_text(ns, tag):
        subjects = [d for d in root.findall(f'.//{{{RDF_NS}}}Description')
                    if not d.get(f'{{{RDF_NS}}}about') and not d.get(f'{{{RDF_NS}}}nodeID')]
        el = next((e for d in subjects for e in d.findall(f'{{{ns}}}{tag}')), None)
        if el is not None:
            default = el.find('.//{'+RDF_NS+'}li[@{http://www.w3.org/XML/1998/namespace}lang="x-default"]')
            if default is not None and default.text:
                return [default.text.strip()]
            lis = [(''.join(li.itertext()).strip()) for li in el.findall(f'.//{{{RDF_NS}}}li')]
            lis = [x for x in lis if x]
            if lis:
                return lis
            t = ''.join(el.itertext()).strip()
            if t:
                return [t]
        for desc in subjects:
            attr_val = (desc.get(f'{{{ns}}}{tag}') or '').strip()
            if attr_val:
                return [attr_val]
        return []

    for key, ns, tag, is_list in (
        ('title', DC_NS, 'title', False),
        ('authors', DC_NS, 'creator', True),
        ('description', DC_NS, 'description', False),
        ('tags', DC_NS, 'subject', True),
        ('publisher', DC_NS, 'publisher', False),
        ('language', DC_NS, 'language', False),
        ('rights', DC_NS, 'rights', False),
        ('isbn', PRISM_NS, 'isbn', False),
        ('date', XMP_NS, 'CreateDate', False),
    ):
        vals = _bag_or_text(ns, tag)
        if vals:
            out[key] = vals if is_list else vals[0]
    if 'isbn' not in out:
        for ident in _bag_or_text(DC_NS, 'identifier'):
            if ident.lower().startswith('urn:isbn:'):
                out['isbn'] = ident[9:].strip()
                break
    return out


def _update_xmp_packet(orig_xmp_bytes, fields, now_iso, date_cleared=False, date_changed=True, changed=None):
    """Update XMP XML namespace-aware while preserving unknown custom XMP namespaces and descriptions.

    Raises EpubError rather than silently discarding unparseable existing XMP metadata.
    """
    if orig_xmp_bytes and orig_xmp_bytes.strip():
        root = _parse_xmp_root(orig_xmp_bytes)
    else:
        nsmap = {'x': X_NS}
        root = etree.Element(f'{{{X_NS}}}xmpmeta', nsmap=nsmap)
        etree.SubElement(root, f'{{{RDF_NS}}}RDF', nsmap={'rdf': RDF_NS})

    if root.tag == f'{{{RDF_NS}}}RDF':
        rdf = root
    else:
        rdf = root.find(f'{{{RDF_NS}}}RDF')
        if rdf is None:
            rdf = etree.SubElement(root, f'{{{RDF_NS}}}RDF', nsmap={'rdf': RDF_NS})

    descs = [node for node in rdf.findall(f'{{{RDF_NS}}}Description')
             if not node.get(f'{{{RDF_NS}}}about') and not node.get(f'{{{RDF_NS}}}nodeID')]
    if descs:
        desc = descs[0]
    else:
        desc = etree.SubElement(
            rdf, f'{{{RDF_NS}}}Description',
            nsmap={'dc': DC_NS, 'pdf': PDF_NS, 'xmp': XMP_NS, 'prism': PRISM_NS},
        )
        desc.set(f'{{{RDF_NS}}}about', '')
        descs = [desc]

    def _clear_managed(ns, tag):
        qname = f'{{{ns}}}{tag}'
        for d in descs:
            for old in list(d.findall(qname)):
                d.remove(old)
            if qname in d.attrib:
                del d.attrib[qname]

    def _set_alt(ns, tag, text):
        name = f'{{{ns}}}{tag}'
        lang = '{http://www.w3.org/XML/1998/namespace}lang'
        existing = [el for node in descs for el in node.findall(name)]
        if len(existing) > 1:
            raise EpubError(f'Ambiguous XMP alternatives for {tag}')
        if existing:
            alt = existing[0].find(f'{{{RDF_NS}}}Alt')
            if alt is not None:
                defaults = [li for li in alt if li.get(lang) == 'x-default']
                if len(defaults) > 1:
                    raise EpubError(f'Duplicate x-default values for {tag}')
                if not text and len(alt) > len(defaults):
                    raise EpubError(f'Cannot clear multilingual {tag} without a language selection')
                if text:
                    if defaults:
                        li = defaults[0]
                    else:
                        li = etree.Element(f'{{{RDF_NS}}}li')
                        li.set(lang, 'x-default')
                        alt.insert(0, li)
                    if len(li):
                        raise EpubError(f'Complex XMP value for {tag}')
                    li.text = text
                    return
        _clear_managed(ns, tag)
        if text:
            el = etree.SubElement(desc, f'{{{ns}}}{tag}')
            alt = etree.SubElement(el, f'{{{RDF_NS}}}Alt')
            li = etree.SubElement(alt, f'{{{RDF_NS}}}li')
            li.set('{http://www.w3.org/XML/1998/namespace}lang', 'x-default')
            li.text = text

    def _set_seq_or_bag(ns, tag, container, items):
        if tag in ('publisher', 'language'):
            existing = [li for node in descs for li in node.findall(
                f'{{{ns}}}{tag}/{{{RDF_NS}}}{container}/{{{RDF_NS}}}li')]
            if len(existing) > 1:
                if not items or len(existing[0]):
                    raise EpubError(f'Cannot safely clear or replace complex XMP {tag}')
                existing[0].text = items[0]
                return
        _clear_managed(ns, tag)
        clean = [str(x).strip() for x in (items or []) if str(x).strip()]
        if clean:
            el = etree.SubElement(desc, f'{{{ns}}}{tag}')
            cont = etree.SubElement(el, f'{{{RDF_NS}}}{container}')
            for x in clean:
                li = etree.SubElement(cont, f'{{{RDF_NS}}}li')
                li.text = x

    def _set_simple(ns, tag, text):
        _clear_managed(ns, tag)
        if text:
            el = etree.SubElement(desc, f'{{{ns}}}{tag}')
            el.text = text

    if changed is None:
        changed = set(fields)
    if 'title' in changed:
        _set_alt(DC_NS, 'title', fields.get('title', ''))
    if 'authors' in changed:
        _set_seq_or_bag(DC_NS, 'creator', 'Seq', fields.get('authors', []))
    if 'description' in changed:
        _set_alt(DC_NS, 'description', fields.get('description', ''))
    if 'tags' in changed:
        _set_seq_or_bag(DC_NS, 'subject', 'Bag', fields.get('tags', []))
    if 'publisher' in changed:
        _set_seq_or_bag(DC_NS, 'publisher', 'Bag', [fields['publisher']] if fields.get('publisher') else [])
    if 'language' in changed:
        _set_seq_or_bag(DC_NS, 'language', 'Bag', [fields['language']] if fields.get('language') else [])
    if 'rights' in changed:
        _set_alt(DC_NS, 'rights', fields.get('rights', ''))
    if 'tags' in changed:
        _set_simple(PDF_NS, 'Keywords', ', '.join(fields.get('tags', [])))
    if 'isbn' in changed:
        _set_simple(PRISM_NS, 'isbn', fields.get('isbn', ''))
    if date_cleared:
        _clear_managed(XMP_NS, 'CreateDate')
        _clear_managed(DC_NS, 'date')
    elif date_changed and fields.get('date'):
        _set_simple(XMP_NS, 'CreateDate', fields['date'])
    _set_simple(XMP_NS, 'ModifyDate', now_iso)
    _set_simple(XMP_NS, 'MetadataDate', now_iso)

    xml = etree.tostring(root, encoding='utf-8')
    return b'<?xpacket begin="\xef\xbb\xbf" id="W5M0MpCehiHzreSzNTczkc9d"?>\n' + xml + b'\n<?xpacket end="w"?>'


def pdf_supported():
    """Return True if optional/runtime PDF dependency (pypdf) is available."""
    return importlib.util.find_spec('pypdf') is not None


def _require_pypdf():
    try:
        from pypdf import PdfReader, PdfWriter
        return PdfReader, PdfWriter
    except ImportError as e:
        raise EpubError(
            'PDF support requires the "pypdf" package, which is not installed in this Python environment. '
            'Run the app using the project virtual environment (.venv) or install dependencies with: '
            'pip install -r requirements.txt'
        ) from e


def validate_pdf(path):
    """Lightweight structural validation of a PDF using pypdf."""
    errors, warnings, version = [], [], ''
    p = Path(path)
    try:
        st = p.stat()
        if st.st_size > MAX_PDF_BYTES:
            return {'ok': False, 'errors': ['PDF exceeds safe size limit (250 MB)'], 'warnings': [], 'version': ''}
        PdfReader, _ = _require_pypdf()
        reader = PdfReader(str(p), strict=False)
        version = str(getattr(reader, 'pdf_header', 'PDF') or 'PDF').lstrip('%')
        if reader.is_encrypted:
            errors.append('Encrypted or password-protected PDF is not supported')
        else:
            n_pages = len(reader.pages)
            if n_pages == 0:
                warnings.append('PDF has 0 pages')
            if _detect_pdf_signature(reader):
                warnings.append('PDF is digitally signed; editing metadata will invalidate signatures')
    except Exception as e:
        errors.append(f'Invalid PDF file: {e}')
    return {'ok': not errors, 'errors': errors, 'warnings': warnings, 'version': version}


class PdfBook:
    """PDF document adapter implementing the shared Book interface for GUI, batch, rename, and backup."""
    format_id = 'pdf'
    format_label = 'PDF'
    capabilities = PDF_CAPS

    def __init__(self, path):
        self.path = Path(path).resolve()
        self.load()

    @mutations.tracked_load
    def load(self):
        st = self.path.stat()
        if st.st_size > MAX_PDF_BYTES:
            raise EpubError('PDF exceeds safe size limit (250 MB)')
        PdfReader, _ = _require_pypdf()
        try:
            reader = PdfReader(str(self.path), strict=False)
        except Exception as e:
            raise EpubError(f'Not a valid PDF file: {e}') from e
        if reader.is_encrypted:
            raise EpubError('Encrypted or password-protected PDF; not supported')
        self.sig = (st.st_mtime_ns, st.st_size)
        self.page_count = len(reader.pages)
        self.is_signed = _detect_pdf_signature(reader)
        self.version = str(getattr(reader, 'pdf_header', 'PDF-1.7') or 'PDF').lstrip('%')
        self.cover_path = None
        self.has_cover = False
        self.cover_new = None
        self.strip = False
        self.opf_name = ''

        fields = empty_fields()
        meta = reader.metadata or {}
        xmp_raw = _read_xmp_bytes(reader)
        xmp = _parse_xmp_fields(xmp_raw)

        # Merge Document Info + XMP without dropping either
        fields['title'] = str(meta.get('/Title') or xmp.get('title') or '').strip()
        raw_auth = str(meta.get('/Author') or '').strip()
        if xmp.get('authors'):
            fields['authors'] = list(xmp['authors'])
        elif raw_auth:
            fields['authors'] = [a.strip() for a in re.split(r'\s*[;&]\s*', raw_auth) if a.strip()]
        fields['description'] = str(meta.get('/Subject') or xmp.get('description') or '').strip()
        raw_kw = str(meta.get('/Keywords') or '').strip()
        if xmp.get('tags'):
            fields['tags'] = list(xmp['tags'])
        elif raw_kw:
            fields['tags'] = [t.strip() for t in re.split(r'[;,]', raw_kw) if t.strip()]
        fields['date'] = _format_pdf_date(meta.get('/CreationDate') or xmp.get('date') or '')
        fields['publisher'] = xmp.get('publisher', '')
        fields['isbn'] = xmp.get('isbn', '')
        fields['rights'] = xmp.get('rights', '')

        # Language from PDF catalog /Lang or XMP
        lang = ''
        try:
            root = reader.trailer.get('/Root')
            if hasattr(root, 'get_object'):
                root = root.get_object()
            if isinstance(root, dict) and root.get('/Lang'):
                lang = str(root['/Lang']).strip()
        except Exception:
            pass
        fields['language'] = lang or xmp.get('language', '')

        mod_date = _format_pdf_date(meta.get('/ModDate') or '')
        self.info = {
            'primary': f'PDF ({self.page_count} pages)' + (' [Digitally Signed]' if self.is_signed else ''),
            'uuid': '',
            'modified': mod_date,
        }
        # Expose unknown Document Info entries as read-only metadata
        known_pdf = {'/Title', '/Author', '/Subject', '/Keywords', '/CreationDate', '/ModDate'}
        self.unknown = [(f'{k}: {str(v)[:60]}', False) for k, v in meta.items() if k not in known_pdf and v]
        self.fields = fields
        self.orig = copy.deepcopy(fields)
        self.protection = get_document_protection(self.path)

    @property
    def dirty(self):
        return self.fields != self.orig

    def reset(self):
        self.fields = copy.deepcopy(self.orig)

    def cover_bytes(self):
        return None

    def set_cover(self, data):
        raise EpubError('Cover replacement is not supported for PDF files (page 1 is document content).')

    def _check_unchanged(self):
        self.snapshot.verify()

    def _verify_fields(self, reopened):
        for key in PDF_WRITABLE:
            if reopened.fields[key] != self.fields[key]:
                raise EpubError(f'PDF round trip would change {key}. No file written.')

    def save(self, backup=True, allow_signed=False, *, approved=None):
        if self.dirty and self.is_signed and not allow_signed:
            raise EpubError('PDF is digitally signed; modifying metadata will invalidate its signature.')
        return mutations.save(self, backup, approved)

    def _write_candidate(self, tmp):
        PdfReader, PdfWriter = _require_pypdf()
        from pypdf.generic import DecodedStreamObject, NameObject, TextStringObject

        now = datetime.datetime.now(datetime.timezone.utc)
        now_pdf = now.strftime('D:%Y%m%d%H%M%SZ')
        now_iso = now.strftime('%Y-%m-%dT%H:%M:%SZ')

        reader = PdfReader(str(self.path), strict=False)
        if reader.is_encrypted:
            raise EpubError('Encrypted or password-protected PDF; not supported')
        orig_pages = len(reader.pages)
        orig_xmp = _read_xmp_bytes(reader)

        writer = PdfWriter(clone_from=reader)
        # Preserve existing unknown Document Info keys while updating standard keys consistently
        date_changed = (self.fields.get('date', '') != self.orig.get('date', ''))
        date_cleared = date_changed and not str(self.fields.get('date') or '').strip()
        changed = {k for k in PDF_WRITABLE if self.fields[k] != self.orig[k]}
        # The cloned Info object retains custom types and unedited values.
        new_meta = {}
        for key, name, sep in (('title', '/Title', None), ('authors', '/Author', ' & '),
                               ('description', '/Subject', None), ('tags', '/Keywords', ', ')):
            if key in changed:
                new_meta[name] = sep.join(self.fields[key]) if sep else self.fields[key]
        if date_cleared:
            new_meta.pop('/CreationDate', None)
            info_ref = getattr(writer, '_info', None)
            info_obj = info_ref.get_object() if hasattr(info_ref, 'get_object') else info_ref
            if isinstance(info_obj, dict) and NameObject('/CreationDate') in info_obj:
                del info_obj[NameObject('/CreationDate')]
        elif date_changed and self.fields['date']:
            new_meta['/CreationDate'] = _to_pdf_date(self.fields['date'])
        new_meta['/ModDate'] = now_pdf
        writer.add_metadata(new_meta)

        # Synchronize catalog /Lang
        if 'language' in changed and self.fields['language']:
            writer._root_object[NameObject('/Lang')] = TextStringObject(self.fields['language'])
        elif 'language' in changed and NameObject('/Lang') in writer._root_object:
            del writer._root_object[NameObject('/Lang')]

        # Synchronize XMP packet (preserving custom XMP namespaces; never silently discards corrupt XMP)
        xmp_bytes = _update_xmp_packet(
            orig_xmp, self.fields, now_iso, changed=changed, date_cleared=date_cleared, date_changed=date_changed
        )
        stream = DecodedStreamObject()
        stream.set_data(xmp_bytes)
        stream[NameObject('/Type')] = NameObject('/Metadata')
        stream[NameObject('/Subtype')] = NameObject('/XML')
        writer._root_object[NameObject('/Metadata')] = writer._add_object(stream)

        with open(tmp, 'wb') as f:
            writer.write(f)

        # Verify written PDF preserves page count and parses cleanly
        verify_reader = PdfReader(str(tmp), strict=False)
        if len(verify_reader.pages) != orig_pages:
            raise EpubError('PDF verification failed: page count changed; original file untouched')


def _xml_ln(el):
    return etree.QName(el).localname.lower() if isinstance(el.tag, str) else ''


def _child(parent, local_name):
    if parent is None:
        return None
    for c in parent:
        if c.tag == _tag_in_ns(parent, local_name):
            return c
    return None


def _children(parent, local_name):
    if parent is None:
        return []
    return [c for c in parent if c.tag == _tag_in_ns(parent, local_name)]


def _tag_in_ns(parent, local_name):
    if parent is not None and isinstance(parent.tag, str) and parent.tag.startswith('{'):
        ns = parent.tag[1:].split('}', 1)[0]
        return f'{{{ns}}}{local_name}'
    return local_name


def _ensure_child(parent, local_name):
    c = _child(parent, local_name)
    if c is None:
        c = etree.SubElement(parent, _tag_in_ns(parent, local_name))
    return c


def _check_zip_safety(zf):
    infolist = zf.infolist()
    if not infolist:
        raise EpubError('Archive is empty')
    if len(infolist) > MAX_ARCHIVE_ENTRIES:
        raise EpubError(f'Archive exceeds safe entry limit ({MAX_ARCHIVE_ENTRIES})')
    seen = set()
    total_unc = 0
    for info in infolist:
        if info.filename in seen:
            raise EpubError(f'Archive contains duplicate entry: {info.filename}')
        seen.add(info.filename)
        if not is_safe_archive_path(info.filename):
            raise EpubError(f'Unsafe archive path: {info.filename}')
        if info.flag_bits & 1:
            raise EpubError(f'Encrypted ZIP entry refused: {info.filename}')
        if ((info.external_attr >> 16) & 0o170000) == 0o120000:
            raise EpubError(f'Archive symlink refused: {info.filename}')
        if info.file_size > MAX_SINGLE_ENTRY:
            raise EpubError(f'Archive entry exceeds single-entry size limit: {info.filename}')
        total_unc += info.file_size
        if total_unc > MAX_TOTAL_UNCOMPRESSED:
            raise EpubError('Archive exceeds total uncompressed size limit')
    return infolist


def _fb2_zip_entry(zf):
    infolist = _check_zip_safety(zf)
    fb2s = [i.filename for i in infolist if not i.is_dir() and i.filename.lower().endswith('.fb2')]
    if len(fb2s) == 0:
        raise EpubError('FB2.ZIP archive contains no .fb2 document')
    if len(fb2s) > 1:
        raise EpubError(f'Ambiguous FB2.ZIP archive contains {len(fb2s)} .fb2 documents; refusing to edit')
    return fb2s[0]


def _fb2_person_name(el):
    parts = []
    for k in ('first-name', 'middle-name', 'last-name'):
        c = _child(el, k)
        if c is not None and (c.text or '').strip():
            parts.append(c.text.strip())
    if parts:
        return ' '.join(parts)
    nick = _child(el, 'nickname')
    return (nick.text or '').strip() if nick is not None else ''


def _fb2_make_person(parent, tag_name, full_name):
    el = etree.SubElement(parent, _tag_in_ns(parent, tag_name))
    s = str(full_name or '').strip()
    if ',' in s and s.count(',') == 1:
        last, first = [x.strip() for x in s.split(',', 1)]
        if not (first and last):
            raise EpubError('Enter a complete last, first name or a single nickname.')
        if first:
            etree.SubElement(el, _tag_in_ns(el, 'first-name')).text = first
        if last:
            etree.SubElement(el, _tag_in_ns(el, 'last-name')).text = last
    else:
        toks = s.split()
        if len(toks) == 1:
            etree.SubElement(el, _tag_in_ns(el, 'nickname')).text = toks[0]
        elif len(toks) == 2:
            etree.SubElement(el, _tag_in_ns(el, 'first-name')).text = toks[0]
            etree.SubElement(el, _tag_in_ns(el, 'last-name')).text = toks[1]
        elif len(toks) >= 3:
            etree.SubElement(el, _tag_in_ns(el, 'first-name')).text = toks[0]
            etree.SubElement(el, _tag_in_ns(el, 'middle-name')).text = ' '.join(toks[1:-1])
            etree.SubElement(el, _tag_in_ns(el, 'last-name')).text = toks[-1]
    return el


_FB2_PERSON_ORDER = (
    'first-name', 'middle-name', 'last-name', 'nickname', 'home-page', 'email', 'id',
)
_FB2_PERSON_NAME_TAGS = frozenset({'first-name', 'middle-name', 'last-name', 'nickname'})


def _fb2_norm_key(val):
    return ' '.join(unicodedata.normalize('NFKC', str(val or '')).casefold().split())


def _fb2_person_has_rich_meta(el):
    if el.attrib:
        return True
    has_fml = any(_child(el, t) is not None and (_child(el, t).text or '').strip() for t in ('first-name', 'middle-name', 'last-name'))
    has_nick = _child(el, 'nickname') is not None and (_child(el, 'nickname').text or '').strip() != ''
    if has_fml and has_nick:
        return True
    for c in el:
        ln = _xml_ln(c)
        if ln and ln not in _FB2_PERSON_NAME_TAGS:
            return True
    return False


def _fb2_update_person_element(el, full_name):
    """Update only displayed name components on an existing FB2 person node, preserving
    undisplayed <nickname>, <id>, <email>, <home-page>, attributes, and unknown children."""
    s = str(full_name or '').strip()
    if not s:
        raise EpubError('FictionBook names cannot be empty.')
    old_name = _fb2_person_name(el)
    fml_nodes = [
        _child(el, t) for t in ('first-name', 'middle-name', 'last-name')
        if _child(el, t) is not None and (_child(el, t).text or '').strip()
    ]
    nick_node = _child(el, 'nickname')
    has_fml = bool(fml_nodes)
    has_nick = nick_node is not None and (nick_node.text or '').strip() != ''
    displayed_nodes = fml_nodes if has_fml else ([nick_node] if has_nick else [])

    # Fast path 1: whitespace/case/NFKC-only edit preserves exact existing component segmentation
    # AND leaves undisplayed <nickname>, <id>, <email>, <home-page>, attributes, and unknown children untouched.
    if _fb2_norm_key(old_name) == _fb2_norm_key(s) and displayed_nodes:
        new_toks = s.split()
        old_counts = [len((n.text or '').split()) for n in displayed_nodes]
        if sum(old_counts) == len(new_toks):
            idx = 0
            for node, cnt in zip(displayed_nodes, old_counts):
                node.text = ' '.join(new_toks[idx:idx + cnt])
                idx += cnt
            if _fb2_person_name(el) == s:
                return el

    # General path: replace ONLY the displayed name tags; always preserve undisplayed <nickname>
    # (when first/middle/last was displayed), <home-page>, <email>, <id>, attributes, and unknown children.
    displayed_tags = {'first-name', 'middle-name', 'last-name'} if has_fml else {'nickname'}
    preserved_extra = [c for c in list(el) if _xml_ln(c) not in displayed_tags]

    tmp_p = etree.Element(_tag_in_ns(el, 'tmp'))
    built = _fb2_make_person(tmp_p, _xml_ln(el) or 'author', s)
    new_name_nodes = list(built)

    # Refuse unsafe collision if replacing a full name with a mononym (<nickname>) when an
    # undisplayed <nickname> already exists with a different value.
    if has_fml and has_nick and any(_xml_ln(n) == 'nickname' for n in new_name_nodes):
        new_nick_txt = next((n.text or '').strip() for n in new_name_nodes if _xml_ln(n) == 'nickname')
        old_nick_txt = (nick_node.text or '').strip()
        if new_nick_txt != old_nick_txt:
            raise EpubError(
                f'Ambiguous FictionBook person edit: replacing full name {old_name!r} with mononym '
                f'{s!r} would overwrite existing undisplayed <nickname> {old_nick_txt!r}.'
            )
        preserved_extra = [c for c in preserved_extra if _xml_ln(c) != 'nickname']

    # Rebuild child order strictly matching FictionBook <authorType> schema order
    for c in list(el):
        el.remove(c)
    ordered_children = new_name_nodes + preserved_extra
    rank = {name: i for i, name in enumerate(_FB2_PERSON_ORDER)}
    ordered_children.sort(key=lambda c: rank.get(_xml_ln(c), len(_FB2_PERSON_ORDER)))
    for c in ordered_children:
        el.append(c)
    return el


def _fb2_sync_persons(ti, tag_name, new_names):
    """Sync FB2 <author> or <translator> nodes preserving person identities, IDs, emails, and home-pages."""
    old_els = _children(ti, tag_name)
    old_names = [_fb2_person_name(e) for e in old_els]
    mapped = [None] * len(new_names)
    claimed_old = set()

    # Pass 1: exact display-name match
    for ni, name in enumerate(new_names):
        for oi, onm in enumerate(old_names):
            if oi not in claimed_old and onm == name:
                mapped[ni] = old_els[oi]
                claimed_old.add(oi)
                break

    unmatched_new = [(ni, name) for ni, name in enumerate(new_names) if mapped[ni] is None]
    unclaimed_old = [(oi, old_els[oi], old_names[oi]) for oi in range(len(old_els)) if oi not in claimed_old]

    # Pass 2a: unique normalized-name match (whitespace/case/NFKC cleanup)
    if unmatched_new and unclaimed_old:
        new_by_norm = {}
        for ni, name in unmatched_new:
            new_by_norm.setdefault(_fb2_norm_key(name), []).append((ni, name))
        old_by_norm = {}
        for oi, el, onm in unclaimed_old:
            old_by_norm.setdefault(_fb2_norm_key(onm), []).append((oi, el, onm))
        for nk, nlist in new_by_norm.items():
            olist = old_by_norm.get(nk, [])
            if nk and len(nlist) == 1 and len(olist) == 1:
                ni, name = nlist[0]
                oi, el, _ = olist[0]
                _fb2_update_person_element(el, name)
                mapped[ni] = el
                claimed_old.add(oi)
        unmatched_new = [(ni, name) for ni, name in enumerate(new_names) if mapped[ni] is None]
        unclaimed_old = [(oi, el, onm) for oi, el, onm in unclaimed_old if oi not in claimed_old]

    # Pass 2b: unambiguous single 1-to-1 positional edit
    if (
        len(unmatched_new) == 1
        and len(unclaimed_old) == 1
        and len(new_names) == len(old_els)
        and unmatched_new[0][0] == unclaimed_old[0][0]
    ):
        ni, name = unmatched_new[0]
        oi, el, _ = unclaimed_old[0]
        _fb2_update_person_element(el, name)
        mapped[ni] = el
        claimed_old.add(oi)
        unmatched_new = []
        unclaimed_old = []

    # Pass 2c: refuse ambiguous person edits that would discard rich person metadata
    if unmatched_new and unclaimed_old:
        rich_lost = [onm for _, el, onm in unclaimed_old if _fb2_person_has_rich_meta(el)]
        if rich_lost:
            raise EpubError(
                f'Ambiguous FictionBook {tag_name} edit would discard existing person metadata '
                f'(id/email/home-page) for {rich_lost[0]!r}; edit one person at a time or remove separately.'
            )

    for old in old_els:
        ti.remove(old)

    for ni, name in enumerate(new_names):
        el = mapped[ni]
        if el is None:
            el = etree.Element(_tag_in_ns(ti, tag_name))
            tmp_p = etree.Element(_tag_in_ns(ti, 'tmp'))
            built = _fb2_make_person(tmp_p, tag_name, name)
            for sub in list(built):
                el.append(sub)
        _insert_in_schema_order(ti, el, _FB2_TITLE_INFO_ORDER)


def _split_fb2_tags_with_provenance(tags, orig_genres=(), orig_keywords=()):
    """Split FB2 tags into (<genre> codes, <keywords> items) while preserving source category provenance.

    - Terms originally in <keywords> only (e.g. 'marketing', 'adventure') stay in <keywords>.
    - Terms originally in BOTH <genre> and <keywords> (simultaneous dual membership, e.g. 'sf')
      retain membership in BOTH <genre> and <keywords>.
    - Brand-new terms map via standard FB2 genre codes/labels or fall back to <keywords>.
    """
    orig_g_exact = {}
    orig_g_norm = {}
    for g in orig_genres:
        gs = str(g).strip()
        if gs:
            orig_g_exact.setdefault(gs.casefold(), gs)
            orig_g_norm.setdefault(_fb2_norm_key(gs), gs)
    orig_k_exact = {}
    orig_k_norm = {}
    for k in orig_keywords:
        ks = str(k).strip()
        if ks:
            orig_k_exact.setdefault(ks.casefold(), ks)
            orig_k_norm.setdefault(_fb2_norm_key(ks), ks)

    codes, custom, seen_g, seen_k = [], [], set(), set()
    for raw in tags:
        s = str(raw or '').strip()
        if not s:
            continue
        cf = s.casefold()
        nk = _fb2_norm_key(s)
        in_orig_g = (cf in orig_g_exact) or (nk in orig_g_norm)
        in_orig_k = (cf in orig_k_exact) or (nk in orig_k_norm)

        if in_orig_g and in_orig_k:
            # Simultaneous membership: retain in BOTH <genre> and <keywords>
            orig_g_val = orig_g_exact.get(cf) or orig_g_norm.get(nk) or s
            if orig_g_val in _FB2_VALID_GENRES or orig_g_val.casefold() in _FB2_VALID_GENRES:
                code = orig_g_val if orig_g_val in _FB2_VALID_GENRES else orig_g_val.casefold()
                if code not in seen_g:
                    seen_g.add(code)
                    codes.append(code)
            elif s in _FB2_VALID_GENRES or cf in _FB2_VALID_GENRES:
                code = s if s in _FB2_VALID_GENRES else cf
                if code not in seen_g:
                    seen_g.add(code)
                    codes.append(code)
            if ',' in s:
                raise EpubError('FictionBook <keywords> items cannot contain commas.')
            kw_val = orig_k_exact.get(cf) if cf in orig_k_exact else s
            if cf not in seen_k:
                seen_k.add(cf)
                custom.append(kw_val)
        elif in_orig_g and not in_orig_k:
            if s in _FB2_VALID_GENRES or cf in _FB2_VALID_GENRES:
                code = s if s in _FB2_VALID_GENRES else cf
                if code not in seen_g:
                    seen_g.add(code)
                    codes.append(code)
            else:
                if ',' in s:
                    raise EpubError('FictionBook <keywords> items cannot contain commas.')
                if cf not in seen_k:
                    seen_k.add(cf)
                    custom.append(s)
        elif in_orig_k and not in_orig_g:
            if ',' in s:
                raise EpubError('FictionBook <keywords> items cannot contain commas.')
            if cf not in seen_k:
                seen_k.add(cf)
                custom.append(s)
        else:
            mapped_code = cf if cf in _FB2_VALID_GENRES else _FB2_LABEL_TO_CODE.get(cf)
            if mapped_code and mapped_code in _FB2_VALID_GENRES:
                if mapped_code not in seen_g:
                    seen_g.add(mapped_code)
                    codes.append(mapped_code)
            else:
                if ',' in s:
                    raise EpubError('FictionBook <keywords> items cannot contain commas.')
                if cf not in seen_k:
                    seen_k.add(cf)
                    custom.append(s)

    if not codes:
        raise EpubError('FictionBook requires at least one standard <genre> code.')
    return codes, custom


def _fb2_cover_href(title_info):
    cp = _child(title_info, 'coverpage')
    if cp is None:
        return None
    img = _child(cp, 'image')
    if img is None:
        return None
    for k, v in img.attrib.items():
        if k.endswith('}href') or k == 'href':
            return str(v or '').lstrip('#').strip() or None
    return None


_FB2_TITLE_INFO_ORDER = (
    'genre', 'author', 'book-title', 'annotation', 'keywords', 'date',
    'coverpage', 'lang', 'src-lang', 'translator', 'sequence',
)
_FB2_PUBLISH_INFO_ORDER = (
    'book-name', 'publisher', 'city', 'year', 'isbn', 'sequence',
)
_FB2_DESC_ORDER = (
    'title-info', 'src-title-info', 'document-info', 'publish-info', 'custom-info', 'output',
)
# FictionBookGenres.xsd, gribuser/fb2 4d3740e. See THIRD_PARTY_NOTICES.md.
_FB2_VALID_GENRES = frozenset("""
accounting adv_animal adv_geo adv_history adv_maritime adv_western adventure antique
antique_ant antique_east antique_european antique_myths antique_russian aphorism_quote
architecture_book auto_regulations banking beginning_authors child_adv child_det
child_education child_prose child_sf child_tale child_verse children cinema_theatre
city_fantasy comp_db comp_hard comp_osnet comp_programming comp_soft comp_www computers design
det_action det_classic det_crime det_espionage det_hard det_history det_irony det_police
det_political detective dragon_fantasy dramaturgy economics essays fantasy_fight
foreign_action foreign_adventure foreign_antique foreign_business foreign_children
foreign_comp foreign_contemporary foreign_contemporary_lit foreign_desc foreign_detective
foreign_dramaturgy foreign_edu foreign_fantasy foreign_home foreign_humor foreign_language
foreign_love foreign_novel foreign_other foreign_poetry foreign_prose foreign_psychology
foreign_publicism foreign_religion foreign_sf geo_guides geography_book global_economy
historical_fantasy home home_cooking home_crafts home_diy home_entertain home_garden
home_health home_pets home_sex home_sport humor humor_anecdote humor_fantasy humor_prose
humor_verse industries job_hunting literature_18 literature_19 literature_20 love_contemporary
love_detective love_erotica love_fantasy love_history love_sf love_short magician_book
management marketing military_special music_dancing narrative newspapers nonf_biography
nonf_criticism nonf_publicism nonfiction org_behavior paper_work pedagogy_book periodic
personal_finance poetry popadanec popular_business prose_classic prose_counter prose_history
prose_military prose_rus_classic prose_su_classics psy_alassic psy_childs psy_generic
psy_personal psy_sex_and_family psy_social psy_theraphy real_estate ref_dict ref_encyc
ref_guide ref_ref reference religion religion_esoterics religion_rel religion_self
russian_contemporary russian_fantasy sci_biology sci_chem sci_culture sci_history sci_juris
sci_linguistic sci_math sci_medicine sci_philosophy sci_phys sci_politics sci_religion
sci_tech science sf sf_action sf_cyberpunk sf_detective sf_fantasy sf_heroic sf_history
sf_horror sf_humor sf_social sf_space short_story sketch small_business sociology_book stock
thriller unrecognised upbringing_book vampire_book visual_arts
""".split())
_FB2_LABEL_TO_CODE = {
    'science fiction': 'sf', 'sci-fi': 'sf', 'scifi': 'sf', 'space opera': 'sf_space',
    'fantasy': 'sf_fantasy', 'epic fantasy': 'sf_epic', 'heroic fantasy': 'sf_heroic',
    'cyberpunk': 'sf_cyberpunk', 'dystopian': 'sf_social', 'horror': 'sf_horror',
    'mystery': 'detective', 'detective': 'detective', 'detective fiction': 'detective',
    'crime': 'det_crime', 'crime fiction': 'det_crime', 'true crime': 'det_crime',
    'thriller': 'thriller', 'psychological thriller': 'thriller', 'suspense': 'thriller',
    'romance': 'love_contemporary', 'dark romance': 'love_contemporary',
    'romantic comedy': 'love_contemporary', 'historical romance': 'love_history',
    'historical fiction': 'prose_history', 'contemporary': 'prose_contemporary',
    'classics': 'prose_classic', 'classic': 'prose_classic', 'classic fiction': 'prose_classic',
    'drama': 'dramaturgy', 'poetry': 'poetry',
    'adventure': 'adventure', 'action': 'adventure', 'western': 'adv_western',
    'comedy': 'humor', 'humor': 'humor', 'humour': 'humor',
    'biography': 'nonf_biography', 'non-fiction': 'nonfiction', 'nonfiction': 'nonfiction',
    'children': 'children', 'young adult': 'child_prose', 'science': 'science',
    'history': 'sci_history', 'philosophy': 'sci_philosophy', 'psychology': 'sci_psychology',
    'religion': 'religion', 'reference': 'reference', 'computers': 'computers',
}


def _insert_in_schema_order(parent, new_el, order_tuple):
    """Insert new_el into parent respecting XML Schema <xs:sequence> element order."""
    rank_map = {name: i for i, name in enumerate(order_tuple)}
    target_rank = rank_map.get(_xml_ln(new_el), len(order_tuple))
    insert_idx = len(parent)
    for i, child in enumerate(parent):
        if not isinstance(child.tag, str):
            continue
        cr = rank_map.get(_xml_ln(child), len(order_tuple))
        if cr > target_rank:
            insert_idx = i
            break
    parent.insert(insert_idx, new_el)
    return new_el


def _ensure_child_ordered(parent, name, order_tuple):
    c = _child(parent, name)
    if c is None:
        c = etree.Element(_tag_in_ns(parent, name))
        _insert_in_schema_order(parent, c, order_tuple)
    return c


def _map_fb2_genres_and_keywords(tags):
    """Map user tags into XSD-valid FictionBook 2.0 genre codes plus optional custom keywords."""
    codes, custom = [], []
    seen_codes, seen_custom = set(), set()
    for raw in (tags or []):
        s = str(raw or '').strip()
        if not s:
            continue
        low = s.casefold()
        if low in _FB2_VALID_GENRES:
            code = low
        elif _FB2_LABEL_TO_CODE.get(low) in _FB2_VALID_GENRES:
            code = _FB2_LABEL_TO_CODE[low]
        else:
            if ',' in s:
                raise EpubError('A FictionBook keyword cannot contain a comma.')
            if low not in seen_custom:
                seen_custom.add(low)
                custom.append(s)
            continue
        if code not in seen_codes:
            seen_codes.add(code)
            codes.append(code)
    if not codes:
        raise EpubError('Select at least one FictionBook genre code alongside custom keywords.')
    return codes, custom


def _validate_calendar_date(date_str):
    """Validate YYYY, YYYY-MM, or YYYY-MM-DD against real calendar dates; return (year, month, day) or raise EpubError."""
    s = str(date_str or '').strip()
    if not s:
        return ('', '', '')
    m = re.fullmatch(r'(\d{4})(?:-(\d{1,2})(?:-(\d{1,2}))?)?', s)
    if not m:
        raise EpubError(f'Invalid date format "{s}": expected YYYY, YYYY-MM, or YYYY-MM-DD')
    yr = int(m.group(1))
    if not (1 <= yr <= 9999):
        raise EpubError(f'Invalid year in date "{s}"')
    mo = int(m.group(2)) if m.group(2) is not None else None
    dy = int(m.group(3)) if m.group(3) is not None else None
    if mo is not None:
        if not (1 <= mo <= 12):
            raise EpubError(f'Invalid month in date "{s}"')
    if dy is not None:
        try:
            datetime.date(yr, mo, dy)
        except ValueError as e:
            raise EpubError(f'Invalid calendar date "{s}": {e}') from e
    return (f'{yr:04d}', (f'{mo:02d}' if mo is not None else ''), (f'{dy:02d}' if dy is not None else ''))


def _fb2_body_image_refs(root):
    """Return set of binary IDs referenced outside <coverpage> (e.g. inside <body> or <annotation>)."""
    refs = set()
    desc = _child(root, 'description')
    ti = _child(desc, 'title-info') if desc is not None else None
    cp = _child(ti, 'coverpage') if ti is not None else None
    cp_nodes = set(cp.iter()) if cp is not None else set()
    for node in root.iter():
        if node in cp_nodes or not isinstance(node.tag, str):
            continue
        if _xml_ln(node) == 'image':
            for k, v in node.attrib.items():
                if k.endswith('}href') or k == 'href':
                    cid = str(v or '').lstrip('#').strip()
                    if cid:
                        refs.add(cid)
    return refs


def _fb2_unique_cover_id(root, fmt, current_cover_id=None):
    """Choose a safe binary ID for the cover that never collides with unrelated or body-shared images."""
    ext = 'png' if fmt == 'PNG' else 'jpg'
    all_bin_ids = {(b.get('id') or '').strip() for b in _children(root, 'binary') if (b.get('id') or '').strip()}
    body_refs = _fb2_body_image_refs(root)
    # Only reuse current_cover_id if it is NOT referenced outside <coverpage> and extension matches format
    if current_cover_id and current_cover_id not in body_refs:
        low = current_cover_id.lower()
        if (fmt == 'PNG' and low.endswith('.png')) or (fmt == 'JPEG' and low.endswith(('.jpg', '.jpeg'))):
            return current_cover_id
    used = all_bin_ids | body_refs
    base = f'cover.{ext}'
    if base not in used:
        return base
    n = 1
    while f'cover_{n}.{ext}' in used:
        n += 1
    return f'cover_{n}.{ext}'


def _fb2_detect_encoding(raw_bytes):
    """Preserve UTF-16 or declared XML encoding when serializing FictionBook XML."""
    if raw_bytes.startswith((b'\xff\xfe', b'\xfe\xff')):
        return 'utf-16'
    m = re.match(rb'\s*<\?xml[^>]+encoding=["\']([^"\']+)["\']', raw_bytes[:200], re.I)
    if m:
        enc = m.group(1).decode('ascii', errors='ignore').strip().lower()
        if enc in ('utf-8', 'utf-16', 'utf-16-le', 'utf-16-be', 'windows-1251', 'cp1251', 'iso-8859-1', 'koi8-r'):
            return enc
    return 'utf-8'


def _fb2_container_read(path, container_kind):
    """Read raw FictionBook XML bytes from XML, ZIP (.fb2.zip/.fbz), GZIP (.fb2.gz), BZIP2 (.fb2.bz2), or XZ (.fb2.xz)."""
    p = Path(path)
    if container_kind == 'zip':
        try:
            with zipfile.ZipFile(p, 'r') as zf:
                # Enforce safety limits BEFORE decompressing the entire archive with testzip()
                entry = _fb2_zip_entry(zf)
                bad = zf.testzip()
                if bad is not None:
                    raise EpubError(f'Corrupt ZIP entry: {bad}')
                return _read_bounded(zf, entry, MAX_FB2_BYTES), entry
        except EpubError:
            raise
        except (zipfile.BadZipFile, OSError) as e:
            raise EpubError(f'Invalid FB2 ZIP archive: {e}') from e
    if container_kind in ('gzip', 'bzip2', 'xz'):
        return archive_service.read_compressed_stream_bounded(p, container_kind, MAX_FB2_BYTES), None
    if container_kind == 'xml':
        if p.stat().st_size > MAX_FB2_BYTES:
            raise EpubError(f'FB2 file exceeds safe size limit ({MAX_FB2_BYTES // (1024 * 1024)} MB)')
        return p.read_bytes(), None
    raise EpubError(f'Unsupported FB2 container signature: {container_kind}')


def _fb2_container_write(src_path, dst_tmp, new_xml, container_kind, fb2_entry=None):
    """Write updated FictionBook XML bytes into XML, ZIP, GZIP, BZIP2, or XZ preserving unrelated entries & comments."""
    if container_kind == 'zip':
        with zipfile.ZipFile(src_path, 'r') as zin, zipfile.ZipFile(dst_tmp, 'w') as zout:
            if zin.comment:
                zout.comment = zin.comment
            for zi in zin.infolist():
                ni = zipfile.ZipInfo(zi.filename, zi.date_time)
                ni.external_attr, ni.compress_type = zi.external_attr, zi.compress_type
                ni.comment = zi.comment
                if zi.filename == fb2_entry:
                    zout.writestr(ni, new_xml)
                else:
                    with zin.open(zi, 'r') as src, zout.open(ni, 'w') as dst:
                        shutil.copyfileobj(src, dst, 65536)
    elif container_kind == 'gzip':
        with open(dst_tmp, 'wb') as raw_f:
            with gzip.GzipFile(filename='', mode='wb', fileobj=raw_f, mtime=0) as gz:
                gz.write(new_xml)
    elif container_kind == 'bzip2':
        with bz2.open(dst_tmp, 'wb') as bz:
            bz.write(new_xml)
    elif container_kind == 'xz':
        with lzma.open(dst_tmp, 'wb', format=lzma.FORMAT_XZ) as xz:
            xz.write(new_xml)
    else:
        Path(dst_tmp).write_bytes(new_xml)


def validate_fb2(path):
    """Validate an FB2, FB2.ZIP, FBZ, FB2.GZ, FB2.BZ2, or FB2.XZ file (including backup .bak/.tmp files)."""
    p = Path(path)
    errors, warnings = [], []
    try:
        magic = _detect_magic(p)
        ext = document_extension(p)
        if ext in ('.fb2.zip', '.fbz') and magic != 'zip':
            return {'ok': False, 'errors': [f'Invalid {ext.upper()} signature (detected {magic}, expected ZIP)'], 'warnings': [], 'version': ''}
        if ext == '.fb2.gz' and magic != 'gzip':
            return {'ok': False, 'errors': [f'Invalid FB2.GZ signature (detected {magic}, expected GZIP)'], 'warnings': [], 'version': ''}
        if ext == '.fb2.bz2' and magic != 'bzip2':
            return {'ok': False, 'errors': [f'Invalid FB2.BZ2 signature (detected {magic}, expected BZIP2)'], 'warnings': [], 'version': ''}
        if ext == '.fb2.xz' and magic != 'xz':
            return {'ok': False, 'errors': [f'Invalid FB2.XZ signature (detected {magic}, expected XZ)'], 'warnings': [], 'version': ''}
        if ext == '.fb2' and magic != 'xml':
            return {'ok': False, 'errors': [f'Invalid FB2 signature (detected {magic}, expected XML)'], 'warnings': [], 'version': ''}
        if magic not in ('xml', 'zip', 'gzip', 'bzip2', 'xz'):
            return {'ok': False, 'errors': [f'Unrecognized FB2 container signature: {magic}'], 'warnings': [], 'version': ''}
        raw, _ = _fb2_container_read(p, magic)
        root = _parse_xml_safe(raw)
        if _xml_ln(root) != 'fictionbook':
            errors.append(f'Unexpected root element: {root.tag}')
        desc = _child(root, 'description')
        ti = _child(desc, 'title-info') if desc is not None else None
        if desc is None or ti is None:
            errors.append('Missing <description>/<title-info>')
        else:
            # Report schema order / year warnings without rejecting imperfect pre-existing backups
            pi = _child(desc, 'publish-info')
            if pi is not None:
                yr = _child(pi, 'year')
                if yr is not None and (yr.text or '').strip() and not re.fullmatch(r'-?\d{4}', (yr.text or '').strip()):
                    warnings.append(f'<publish-info>/<year> is not a 4-digit year: {(yr.text or "").strip()!r}')
            cov_id = _fb2_cover_href(ti)
            if cov_id:
                bin_ids = {(b.get('id') or '').strip() for b in _children(root, 'binary')}
                if cov_id not in bin_ids:
                    warnings.append(f'Cover reference #{cov_id} has no matching <binary> element')
    except Exception as e:
        errors.append(f'Invalid FB2: {e}')
    return {'ok': not errors, 'errors': errors, 'warnings': warnings, 'version': '2.0'}


class Fb2Book:
    """FictionBook 2.0 (.fb2, .fb2.zip, .fbz, .fb2.gz) document handler separating metadata from container."""
    format_id = 'fb2'
    format_label = 'FB2'
    capabilities = FB2_CAPS
    is_signed = False

    def __init__(self, path):
        self.path = Path(path).resolve()
        self.load()

    @mutations.tracked_load
    def load(self):
        st = self.path.stat()
        if st.st_size > MAX_FB2_BYTES:
            raise EpubError(f'FB2 file exceeds safe size limit ({MAX_FB2_BYTES // (1024 * 1024)} MB)')
        ext = document_extension(self.path)
        magic = _detect_magic(self.path)
        if ext in ('.fb2.zip', '.fbz'):
            if magic != 'zip':
                raise EpubError(f'File signature ({magic}) does not match {ext.upper()} ZIP container')
            self.container_kind = 'zip'
        elif ext == '.fb2.gz':
            if magic != 'gzip':
                raise EpubError(f'File signature ({magic}) does not match FB2.GZ GZIP container')
            self.container_kind = 'gzip'
        elif ext == '.fb2.bz2':
            if magic != 'bzip2':
                raise EpubError(f'File signature ({magic}) does not match FB2.BZ2 BZIP2 container')
            self.container_kind = 'bzip2'
        elif ext == '.fb2.xz':
            if magic != 'xz':
                raise EpubError(f'File signature ({magic}) does not match FB2.XZ XZ container')
            self.container_kind = 'xz'
        elif ext == '.fb2':
            if magic != 'xml':
                raise EpubError(f'File signature ({magic}) does not match uncompressed FB2 XML')
            self.container_kind = 'xml'
        else:
            if magic not in ('xml', 'zip', 'gzip', 'bzip2', 'xz'):
                raise EpubError(f'Unsupported FB2 container signature: {magic}')
            self.container_kind = magic

        self.is_zip = (self.container_kind == 'zip')
        self.raw, self.fb2_entry = _fb2_container_read(self.path, self.container_kind)

        try:
            root = _parse_xml_safe(self.raw)
        except Exception as e:
            raise EpubError(f'Invalid FB2 XML: {e}') from e
        if _xml_ln(root) != 'fictionbook':
            raise EpubError('Not a valid FictionBook (<FictionBook>) XML document')

        desc = _child(root, 'description')
        ti = _child(desc, 'title-info')
        pi = _child(desc, 'publish-info')
        if ti is None:
            raise EpubError('FB2 document missing <description>/<title-info>')

        f = empty_fields()
        bt = _child(ti, 'book-title')
        f['title'] = (bt.text or '').strip() if bt is not None else ''
        f['authors'] = [n for n in (_fb2_person_name(a) for a in _children(ti, 'author')) if n]
        f['translators'] = [n for n in (_fb2_person_name(a) for a in _children(ti, 'translator')) if n]
        genre_tags = [(g.text or '').strip() for g in _children(ti, 'genre') if (g.text or '').strip()]
        kw_el = _child(ti, 'keywords')
        kw_tags = [x.strip() for x in (kw_el.text or '').split(',') if x.strip()] if kw_el is not None else []
        self._orig_genres = list(genre_tags)
        self._orig_keywords = list(kw_tags)
        seen_t = set()
        merged_tags = []
        for t in genre_tags + kw_tags:
            if t.casefold() not in seen_t:
                seen_t.add(t.casefold())
                merged_tags.append(t)
        f['tags'] = merged_tags
        lang = _child(ti, 'lang')
        f['language'] = (lang.text or '').strip() if lang is not None else ''
        ann = _child(ti, 'annotation')
        if ann is not None:
            f['description'] = '\n\n'.join(
                ''.join(p.itertext()).strip() for p in ann if ''.join(p.itertext()).strip()
            ) or ' '.join(''.join(ann.itertext()).split())
        seq = _child(ti, 'sequence')
        if seq is not None:
            f['series'] = (seq.get('name') or '').strip()
            f['series_index'] = (seq.get('number') or '').strip()
        # Prefer full <title-info>/<date> over 4-digit <publish-info>/<year> when reading
        dt = _child(ti, 'date')
        if dt is not None:
            f['date'] = (dt.get('value') or dt.text or '').strip()
        if pi is not None:
            pub = _child(pi, 'publisher')
            f['publisher'] = (pub.text or '').strip() if pub is not None else ''
            isbn = _child(pi, 'isbn')
            f['isbn'] = (isbn.text or '').strip() if isbn is not None else ''
            if not f['date']:
                yr = _child(pi, 'year')
                f['date'] = (yr.text or '').strip() if yr is not None else ''

        self.cover_id = _fb2_cover_href(ti)
        self._cover_raw = None
        if self.cover_id:
            for b_el in _children(root, 'binary'):
                if (b_el.get('id') or '').strip() == self.cover_id:
                    try:
                        raw_cov = base64.b64decode((b_el.text or '').strip(), validate=False)
                        if raw_cov and len(raw_cov) <= MAX_COVER_BYTES:
                            self._cover_raw = raw_cov
                    except Exception:
                        pass
                    break

        self.fields = f
        self.orig = copy.deepcopy(f)
        self.sig = (st.st_mtime_ns, st.st_size)
        if ext == '.fbz':
            lbl = 'FBZ'
        elif self.container_kind == 'zip':
            lbl = 'FB2.ZIP'
        elif self.container_kind == 'gzip':
            lbl = 'FB2.GZ'
        elif self.container_kind == 'bzip2':
            lbl = 'FB2.BZ2'
        elif self.container_kind == 'xz':
            lbl = 'FB2.XZ'
        else:
            lbl = 'FB2'
        self.format_label = lbl
        self.version = f'{lbl} 2.0'
        self.info = {'primary': f['isbn'] or '', 'uuid': '', 'modified': '', 'version': self.version}
        self.unknown = []
        self.cover_path = self.cover_id if self._cover_raw else None
        self.has_cover = self._cover_raw is not None
        self.cover_new = None
        self.strip = False
        self.protection = get_document_protection(self.path)

    @property
    def dirty(self):
        return self.fields != self.orig or self.cover_new is not None

    def reset(self):
        self.fields = copy.deepcopy(self.orig)
        self.cover_new = None
        self.strip = False

    def cover_bytes(self):
        if self.cover_new:
            return self.cover_new
        return self._cover_raw

    def set_cover(self, data):
        target_fmt = None
        if self.cover_id:
            low = self.cover_id.lower()
            if low.endswith(('.jpg', '.jpeg')):
                target_fmt = 'JPEG'
            elif low.endswith('.png'):
                target_fmt = 'PNG'
        prepared, _out_fmt = Book._prepare_cover_bytes(data, target_fmt=target_fmt)
        self.cover_new = prepared

    def _check_unchanged(self):
        self.snapshot.verify()

    def _verify_fields(self, reopened):
        for key in FB2_WRITABLE:
            expected = self.fields[key]
            if expected != self.orig[key]:
                if key == 'tags':
                    # Independent check: every retained original <genre> must remain in <genre>,
                    # and every retained original <keywords> term must remain in <keywords>,
                    # including simultaneous dual-membership terms.
                    req_cf = {str(t or '').strip().casefold() for t in expected if str(t or '').strip()}
                    req_norm = {_fb2_norm_key(t) for t in expected if str(t or '').strip()}
                    reopened_g_cf = {g.casefold() for g in reopened._orig_genres}
                    reopened_k_cf = {k.casefold() for k in reopened._orig_keywords}
                    reopened_k_norm = {_fb2_norm_key(k) for k in reopened._orig_keywords}
                    for g in self._orig_genres:
                        if g.casefold() in req_cf and g.casefold() not in reopened_g_cf:
                            raise EpubError(f'FictionBook round trip would drop original <genre> {g!r}. No file written.')
                    for kw in self._orig_keywords:
                        if (kw.casefold() in req_cf or _fb2_norm_key(kw) in req_norm) and not (
                            kw.casefold() in reopened_k_cf or _fb2_norm_key(kw) in reopened_k_norm
                        ):
                            raise EpubError(f'FictionBook round trip would drop original <keywords> item {kw!r}. No file written.')
                    codes, keywords = _split_fb2_tags_with_provenance(
                        expected, self._orig_genres, self._orig_keywords
                    )
                    if reopened._orig_genres != codes or reopened._orig_keywords != keywords:
                        raise EpubError('FictionBook round trip would alter genre/keyword categories. No file written.')
                    expected = []
                    seen_cf = set()
                    for item in codes + keywords:
                        if item.casefold() not in seen_cf:
                            seen_cf.add(item.casefold())
                            expected.append(item)
                elif key in ('authors', 'translators'):
                    expected = [' '.join(reversed([p.strip() for p in v.split(',')]))
                                if v.count(',') == 1 else v.strip() for v in expected]
                elif key == 'date':
                    expected = '-'.join(x for x in _validate_calendar_date(expected) if x)
                else:
                    expected = expected.strip()
            if reopened.fields[key] != expected:
                raise EpubError(f'FictionBook round trip would change {key}. No file written.')

    def save(self, backup=True, *, approved=None):
        return mutations.save(self, backup, approved)

    def _write_candidate(self, tmp):
        ch = {k for k in FB2_WRITABLE if self.fields[k] != self.orig[k]}

        # Format-aware validation BEFORE mutating XML
        if 'title' in ch and not self.fields['title'].strip():
            raise EpubError('FictionBook <book-title> is required and cannot be empty.')
        if 'language' in ch and not self.fields['language'].strip():
            raise EpubError('FictionBook <lang> is required and cannot be empty.')
        if 'authors' in ch and not self.fields['authors']:
            raise EpubError('FictionBook requires at least one author.')
        for key in ('authors', 'translators'):
            if key in ch and any(not name.strip() for name in self.fields[key]):
                raise EpubError('FictionBook names cannot be empty.')
        if ch & {'series', 'series_index'} and self.fields['series_index'].strip():
            if not self.fields['series'].strip():
                raise EpubError('Enter a series name before setting its position.')
            if not re.fullmatch(r'-?\d+', self.fields['series_index'].strip()):
                raise EpubError(f'FictionBook <sequence number="..."> must be an integer, got {self.fields["series_index"]!r}')
        parsed_date = None
        if 'date' in ch:
            parsed_date = _validate_calendar_date(self.fields['date'])

        root = _parse_xml_safe(self.raw)
        desc = _child(root, 'description')
        if desc is None:
            desc = etree.Element(_tag_in_ns(root, 'description'))
            root.insert(0, desc)
        ti = _ensure_child_ordered(desc, 'title-info', _FB2_DESC_ORDER)

        if 'title' in ch:
            _ensure_child_ordered(ti, 'book-title', _FB2_TITLE_INFO_ORDER).text = self.fields['title'].strip()
        if 'authors' in ch:
            _fb2_sync_persons(ti, 'author', self.fields['authors'])
        if 'translators' in ch:
            _fb2_sync_persons(ti, 'translator', self.fields['translators'])
        if 'tags' in ch:
            codes, custom_kw = _split_fb2_tags_with_provenance(
                self.fields['tags'], self._orig_genres, self._orig_keywords
            )
            existing = {}
            existing_cf = {}
            for g in _children(ti, 'genre'):
                gt = (g.text or '').strip()
                if gt:
                    existing.setdefault(gt, g)
                    existing_cf.setdefault(gt.casefold(), g)
            for old in _children(ti, 'genre'):
                ti.remove(old)
            for code in codes:
                g_el = existing.get(code)
                if g_el is None:
                    g_el = existing_cf.get(code.casefold())
                if g_el is None:
                    g_el = etree.Element(_tag_in_ns(ti, 'genre'))
                g_el.text = code
                _insert_in_schema_order(ti, g_el, _FB2_TITLE_INFO_ORDER)
            kw_el = _child(ti, 'keywords')
            if custom_kw:
                if kw_el is None:
                    kw_el = _ensure_child_ordered(ti, 'keywords', _FB2_TITLE_INFO_ORDER)
                kw_el.text = ', '.join(custom_kw)
            elif kw_el is not None:
                ti.remove(kw_el)
        if 'language' in ch:
            _ensure_child_ordered(ti, 'lang', _FB2_TITLE_INFO_ORDER).text = self.fields['language'].strip()
        if 'description' in ch:
            old_ann = _child(ti, 'annotation')
            if old_ann is not None:
                ti.remove(old_ann)
            if self.fields['description'].strip():
                ann = etree.Element(_tag_in_ns(ti, 'annotation'))
                for para in [p.strip() for p in re.split(r'\n\s*\n', self.fields['description']) if p.strip()]:
                    etree.SubElement(ann, _tag_in_ns(ann, 'p')).text = para
                _insert_in_schema_order(ti, ann, _FB2_TITLE_INFO_ORDER)
        if 'series' in ch or 'series_index' in ch:
            seq = _child(ti, 'sequence')
            if self.fields['series'].strip():
                if seq is None:
                    seq = _ensure_child_ordered(ti, 'sequence', _FB2_TITLE_INFO_ORDER)
                seq.set('name', self.fields['series'].strip())
                if self.fields['series_index'].strip():
                    seq.set('number', self.fields['series_index'].strip())
                elif 'number' in seq.attrib:
                    del seq.attrib['number']
            elif seq is not None:
                ti.remove(seq)
        if 'date' in ch:
            yr_s, mo_s, dy_s = parsed_date
            dt_el = _child(ti, 'date')
            if yr_s:
                if dt_el is None:
                    dt_el = _ensure_child_ordered(ti, 'date', _FB2_TITLE_INFO_ORDER)
                full_str = self.fields['date'].strip()
                dt_el.text = full_str
                if yr_s and mo_s and dy_s:
                    dt_el.set('value', f'{yr_s}-{mo_s}-{dy_s}')
                elif 'value' in dt_el.attrib:
                    del dt_el.attrib['value']
            elif dt_el is not None:
                ti.remove(dt_el)
            # Update <publish-info>/<year> strictly with 4-digit year ONLY
            pi_existing = _child(desc, 'publish-info')
            if yr_s and pi_existing is not None:
                yr_el = _ensure_child_ordered(pi_existing, 'year', _FB2_PUBLISH_INFO_ORDER)
                yr_el.text = yr_s
            elif not yr_s and pi_existing is not None:
                yr_el = _child(pi_existing, 'year')
                if yr_el is not None:
                    pi_existing.remove(yr_el)
        if ch & {'publisher', 'isbn'}:
            pi = _ensure_child_ordered(desc, 'publish-info', _FB2_DESC_ORDER)
            for fk, tag in (('publisher', 'publisher'), ('isbn', 'isbn')):
                if fk in ch:
                    el = _child(pi, tag)
                    val = self.fields[fk].strip()
                    if val:
                        if el is None:
                            el = _ensure_child_ordered(pi, tag, _FB2_PUBLISH_INFO_ORDER)
                        el.text = val
                    elif el is not None:
                        pi.remove(el)

        new_cover_id = None
        if self.cover_new is not None:
            from PIL import Image
            with Image.open(io.BytesIO(self.cover_new)) as im:
                fmt = (im.format or 'JPEG').upper()
            mt = 'image/png' if fmt == 'PNG' else 'image/jpeg'
            cid = _fb2_unique_cover_id(root, fmt, current_cover_id=self.cover_id)
            new_cover_id = cid
            cp = _ensure_child_ordered(ti, 'coverpage', _FB2_TITLE_INFO_ORDER)
            img = _child(cp, 'image')
            if img is None:
                img = etree.SubElement(cp, _tag_in_ns(cp, 'image'))
                img.set(f'{{{XLINK_NS}}}href', f'#{cid}')
            else:
                href_attr = next((k for k in img.attrib if k.endswith('}href') or k == 'href'), f'{{{XLINK_NS}}}href')
                img.set(href_attr, f'#{cid}')
            bin_el = next((b for b in _children(root, 'binary') if (b.get('id') or '').strip() == cid), None)
            if bin_el is None:
                bin_el = etree.SubElement(root, _tag_in_ns(root, 'binary'))
                bin_el.set('id', cid)
            bin_el.set('content-type', mt)
            bin_el.text = base64.b64encode(self.cover_new).decode('ascii')

        out_enc = _fb2_detect_encoding(self.raw)
        try:
            new_xml = etree.tostring(root.getroottree(), xml_declaration=True, encoding=out_enc)
        except (LookupError, UnicodeEncodeError):
            new_xml = etree.tostring(root.getroottree(), xml_declaration=True, encoding='utf-8')
        _fb2_container_write(self.path, tmp, new_xml, self.container_kind, self.fb2_entry)
        val = validate_fb2(tmp)
        if not val['ok']:
            raise EpubError('FB2 save verification failed: ' + '; '.join(val['errors']))
        # Post-save round-trip verification of edited fields & cover reference
        chk_raw, _ = _fb2_container_read(tmp, self.container_kind)
        if chk_raw != new_xml:
            raise EpubError('FictionBook candidate XML differs from approved content')
        chk_root = _parse_xml_safe(chk_raw)
        chk_ti = _child(_child(chk_root, 'description'), 'title-info')
        if 'title' in ch and ((_child(chk_ti, 'book-title').text or '').strip() != self.fields['title'].strip()):
            raise EpubError('FB2 save verification failed: reloaded title mismatch')
        if new_cover_id is not None:
            if _fb2_cover_href(chk_ti) != new_cover_id:
                raise EpubError('FB2 save verification failed: cover reference mismatch')
            cov_bin = next((b for b in _children(chk_root, 'binary') if (b.get('id') or '').strip() == new_cover_id), None)
            if cov_bin is None or base64.b64decode((cov_bin.text or '').strip()) != self.cover_new:
                raise EpubError('FB2 save verification failed: cover binary mismatch')



# ---- Shared ComicInfo.xml Metadata + CBZ (ZIP) / CBT (TAR) Container Support
_COMICINFO_ORDER = (
    'title', 'series', 'number', 'count', 'volume', 'alternateseries', 'alternatenumber',
    'alternatecount', 'summary', 'notes', 'year', 'month', 'day', 'writer', 'penciller',
    'inker', 'colorist', 'letterer', 'coverartist', 'editor', 'translator', 'publisher',
    'imprint', 'genre', 'tags', 'web', 'pagecount', 'languageiso', 'format', 'blackandwhite',
    'manga', 'characters', 'teams', 'locations', 'scaninformation', 'storyarc', 'storyarcnumber',
    'seriesgroup', 'agerating', 'pages', 'communityrating', 'maincharacterorteam', 'review', 'gtin',
)


def _find_comicinfo_entry(names):
    """Locate ComicInfo.xml strictly; refuse ambiguous archives with multiple ComicInfo.xml entries."""
    matches = [n for n in names if Path(_normalize_tar_name(n)).name.lower() == 'comicinfo.xml']
    if len(matches) > 1:
        raise EpubError(f'Ambiguous comic archive contains {len(matches)} ComicInfo.xml entries; refusing to edit')
    return matches[0] if matches else None


def _comic_page_images(names):
    imgs = []
    for raw_name in names:
        norm = _normalize_tar_name(raw_name)
        low = norm.lower()
        if not low or low.endswith('/'):
            continue
        if low.startswith('__macosx/') or '/.' in low or Path(low).name.startswith('.'):
            continue
        if low.endswith(_CBZ_IMG_EXTS):
            imgs.append(raw_name)
    imgs.sort(key=lambda s: [int(t) if t.isdigit() else t.lower() for t in re.split(r'(\d+)', _normalize_tar_name(s))])
    return imgs


def _parse_comicinfo_xml(ci_raw):
    """Parse ComicInfo.xml bytes into the standard metadata fields dictionary."""
    f = empty_fields()
    if not ci_raw:
        return f
    try:
        root = _parse_xml_safe(ci_raw)
    except Exception as e:
        raise EpubError(f'Invalid ComicInfo.xml: {e}') from e
    if _xml_ln(root) != 'comicinfo':
        raise EpubError('ComicInfo.xml root element is not <ComicInfo>')

    def _gt(name):
        el = _child(root, name)
        return (el.text or '').strip() if el is not None else ''

    f['title'] = _gt('Title')
    f['series'] = _gt('Series')
    f['series_index'] = _gt('Number')
    f['format'] = _gt('Volume')
    w = _gt('Writer')
    f['authors'] = [x.strip() for x in w.split(',') if x.strip()] if w else []
    pen = _gt('Penciller')
    f['contributors'] = [x.strip() for x in pen.split(',') if x.strip()] if pen else []
    f['publisher'] = _gt('Publisher')
    yr, mo, dy = _gt('Year'), _gt('Month'), _gt('Day')
    if yr and mo and dy:
        f['date'] = f'{yr}-{mo.zfill(2)}-{dy.zfill(2)}'
    elif yr and mo:
        f['date'] = f'{yr}-{mo.zfill(2)}'
    elif yr:
        f['date'] = yr
    gen = _gt('Genre')
    f['tags'] = [x.strip() for x in gen.split(',') if x.strip()] if gen else []
    f['description'] = _gt('Summary')
    f['language'] = _gt('LanguageISO')
    return f


def _build_comicinfo_xml(orig_raw, fields, orig_fields):
    """Validate and update only changed ComicInfo.xml elements in exact Anansi ComicInfo XSD order."""
    root = _parse_xml_safe(orig_raw) if orig_raw else etree.Element('ComicInfo')
    ch = {k for k in CBZ_WRITABLE if fields[k] != orig_fields[k]}

    # Strict format-aware validation BEFORE serializing
    if 'format' in ch and fields['format'].strip():
        value = fields['format'].strip()
        if not re.fullmatch(r'-?[0-9]{1,10}', value) or not -(2**31) <= int(value) < 2**31:
            raise EpubError(
                f'ComicInfo Volume must be a whole integer (e.g. 1, 2024), got {fields["format"]!r}'
            )
    for fk, lbl in (('authors', 'Writer'), ('contributors', 'Penciller'), ('tags', 'Genre')):
        if fk in ch:
            for item in fields[fk]:
                if ',' in str(item):
                    raise EpubError(
                        f'ComicInfo {lbl} is comma-separated and cannot contain commas inside a single entry '
                        f'({item!r}); use "First Last" or separate entries instead.'
                    )
    parsed_date = None
    if 'date' in ch:
        parsed_date = _validate_calendar_date(fields['date'])

    def _set_el(tag_name, val):
        el = _child(root, tag_name)
        v = str(val or '').strip()
        if v:
            if el is None:
                el = etree.Element(_tag_in_ns(root, tag_name))
                _insert_in_schema_order(root, el, _COMICINFO_ORDER)
            el.text = v
        elif el is not None:
            root.remove(el)

    mapping = {
        'title': 'Title', 'series': 'Series', 'series_index': 'Number',
        'format': 'Volume', 'publisher': 'Publisher', 'description': 'Summary',
        'language': 'LanguageISO',
    }
    for fk, tag in mapping.items():
        if fk in ch:
            _set_el(tag, fields[fk])
    if 'authors' in ch:
        _set_el('Writer', ', '.join(fields['authors']))
    if 'contributors' in ch:
        _set_el('Penciller', ', '.join(fields['contributors']))
    if 'tags' in ch:
        _set_el('Genre', ', '.join(fields['tags']))
    if 'date' in ch:
        yr_s, mo_s, dy_s = parsed_date
        _set_el('Year', yr_s)
        _set_el('Month', str(int(mo_s)) if mo_s else '')
        _set_el('Day', str(int(dy_s)) if dy_s else '')

    return etree.tostring(root.getroottree(), xml_declaration=True, encoding='utf-8')


def validate_cbz(path):
    """Validate a CBZ ZIP comic archive structurally (safety limits enforced BEFORE testzip)."""
    p = Path(path)
    errors, warnings = [], []
    if _detect_magic(p) != 'zip':
        return {'ok': False, 'errors': [f'Invalid CBZ signature (expected ZIP, got {_detect_magic(p)})'], 'warnings': [], 'version': ''}
    try:
        with zipfile.ZipFile(p, 'r') as zf:
            infolist = _check_zip_safety(zf)
            bad = zf.testzip()
            if bad is not None:
                errors.append(f'Corrupt ZIP entry: {bad}')
            file_names = [i.filename for i in infolist if not i.is_dir()]
            imgs = _comic_page_images(file_names)
            ci = _find_comicinfo_entry(file_names)
            if ci:
                root = _parse_xml_safe(_read_bounded(zf, ci, MAX_XML_BYTES))
                if _xml_ln(root) != 'comicinfo':
                    errors.append(f'Unexpected ComicInfo root element: {root.tag}')
            if not imgs and not ci:
                errors.append('CBZ archive contains no comic images or ComicInfo.xml')
    except Exception as e:
        errors.append(f'Invalid CBZ archive: {e}')
    return {'ok': not errors, 'errors': errors, 'warnings': warnings, 'version': 'ComicInfo'}


def validate_cbt(path):
    """Validate a CBT TAR comic archive structurally (verifying actual TAR signature and archive safety)."""
    p = Path(path)
    errors, warnings = [], []
    try:
        rmode, _ = _tar_read_mode(p)
        with tarfile.open(p, rmode) as tf:
            members = _check_tar_safety(tf)
            file_members = [m for m in members if m.isfile()]
            file_names = [m.name for m in file_members]
            imgs = _comic_page_images(file_names)
            ci_name = _find_comicinfo_entry(file_names)
            ci_m = next((m for m in file_members if m.name == ci_name), None) if ci_name else None
            if ci_m is not None:
                root = _parse_xml_safe(_read_tar_member_bounded(tf, ci_m, MAX_XML_BYTES))
                if _xml_ln(root) != 'comicinfo':
                    errors.append(f'Unexpected ComicInfo root element: {root.tag}')
            if not imgs and ci_m is None:
                errors.append('CBT archive contains no comic images or ComicInfo.xml')
    except Exception as e:
        errors.append(f'Invalid CBT archive: {e}')
    return {'ok': not errors, 'errors': errors, 'warnings': warnings, 'version': 'ComicInfo'}


class _ComicBookBase:
    """Shared ComicInfo.xml metadata lifecycle for CBZ (ZIP) and CBT (TAR) comic archives."""
    is_signed = False

    def __init__(self, path):
        self.path = Path(path).resolve()
        self.load()

    def _read_container(self, target_path=None):
        raise NotImplementedError

    def _read_cover_entry(self, entry_name):
        raise NotImplementedError

    def _write_container(self, tmp_path, ci_target, new_xml):
        raise NotImplementedError

    def _validate_file(self, path):
        raise NotImplementedError

    @mutations.tracked_load
    def load(self):
        st = self.path.stat()
        self._pages, self._ci_name, self._ci_raw = self._read_container(self.path)
        if not self._pages and self._ci_raw is None:
            raise EpubError(f'{self.format_label} archive contains no comic page images or ComicInfo.xml')
        f = _parse_comicinfo_xml(self._ci_raw)
        self.fields = f
        self.orig = copy.deepcopy(f)
        self.sig = (st.st_mtime_ns, st.st_size)
        self.version = f'{self.format_label} ({len(self._pages)} pages)'
        self.info = {'primary': '', 'uuid': '', 'modified': '', 'version': self.version}
        self.unknown = []
        self.cover_path = self._pages[0] if self._pages else None
        self.has_cover = bool(self._pages)
        self.cover_new = None
        self.strip = False
        self.protection = get_document_protection(self.path)

    @property
    def dirty(self):
        return self.fields != self.orig

    def reset(self):
        self.fields = copy.deepcopy(self.orig)
        self.cover_new = None
        self.strip = False

    def cover_bytes(self):
        if not self._pages:
            return None
        try:
            return self._read_cover_entry(self._pages[0])
        except Exception:
            return None

    def set_cover(self, _data):
        raise EpubError(f'{self.format_label} cover replacement is disabled to preserve original comic pages.')

    def _check_unchanged(self):
        self.snapshot.verify()

    def save(self, backup=True, *, approved=None):
        return mutations.save(self, backup, approved)

    def _write_candidate(self, tmp):
        ch = {k for k in CBZ_WRITABLE if self.fields[k] != self.orig[k]}
        new_xml = _build_comicinfo_xml(self._ci_raw, self.fields, self.orig)
        ci_target = self._ci_name or 'ComicInfo.xml'
        self._write_container(tmp, ci_target, new_xml)
        val = self._validate_file(tmp)
        if not val['ok']:
            raise EpubError(f'{self.format_label} save verification failed: ' + '; '.join(val['errors']))
        # Post-save round-trip verification of edited metadata and page order
        chk_pages, _, chk_ci_raw = self._read_container(tmp)
        if chk_pages != self._pages:
            raise EpubError(f'{self.format_label} save verification failed: comic page list/order changed')
        if chk_ci_raw != new_xml:
            raise EpubError('ComicInfo candidate XML differs from approved content')
        chk_fields = _parse_comicinfo_xml(chk_ci_raw)
        for k in ch:
            exp = self.fields[k]
            got = chk_fields[k]
            if isinstance(exp, list):
                exp_norm = [str(x).strip() for x in exp if str(x).strip()]
                if got != exp_norm:
                    raise EpubError(f'{self.format_label} save verification failed for "{k}": expected {exp_norm!r}, got {got!r}')
            else:
                if k == 'date':
                    yr_s, mo_s, dy_s = _validate_calendar_date(exp)
                    exp_norm = '-'.join(p for p in (yr_s, mo_s, dy_s) if p)
                else:
                    exp_norm = str(exp or '').strip()
                if got != exp_norm:
                    raise EpubError(f'{self.format_label} save verification failed for "{k}": expected {exp_norm!r}, got {got!r}')


class CbzBook(_ComicBookBase):
    """CBZ ZIP comic archive handler preserving all comic pages byte-for-byte."""
    format_id = 'cbz'
    format_label = 'CBZ'
    capabilities = CBZ_CAPS

    def _read_container(self, target_path=None):
        tp = Path(target_path or self.path)
        with archive_service.open_archive(tp, expected_kind='zip') as handle:
            file_names = [e.path for e in handle.entries() if not e.is_dir]
            pages = _comic_page_images(file_names)
            ci_name = _find_comicinfo_entry(file_names)
            ci_raw = handle.read_bytes(ci_name, max_bytes=MAX_XML_BYTES) if ci_name else None
            return pages, ci_name, ci_raw

    def _read_cover_entry(self, entry_name):
        with archive_service.open_archive(self.path, expected_kind='zip') as handle:
            return handle.read_bytes(entry_name, max_bytes=MAX_COVER_BYTES)

    def _write_container(self, tmp_path, ci_target, new_xml):
        with zipfile.ZipFile(self.path, 'r') as zin, zipfile.ZipFile(tmp_path, 'w') as zout:
            if zin.comment:
                zout.comment = zin.comment
            wrote_ci = False
            for zi in zin.infolist():
                ni = zipfile.ZipInfo(zi.filename, zi.date_time)
                ni.external_attr, ni.compress_type = zi.external_attr, zi.compress_type
                ni.comment = zi.comment
                if zi.filename == ci_target:
                    zout.writestr(ni, new_xml)
                    wrote_ci = True
                else:
                    with zin.open(zi, 'r') as src, zout.open(ni, 'w') as dst:
                        shutil.copyfileobj(src, dst, 65536)
            if not wrote_ci:
                zout.writestr(zipfile.ZipInfo(ci_target, (2020, 1, 1, 0, 0, 0)), new_xml, zipfile.ZIP_DEFLATED)

    def _validate_file(self, path):
        return validate_cbz(path)


class CbtBook(_ComicBookBase):
    """CBT TAR comic archive handler preserving all comic pages, order, and unrelated entries byte-for-byte."""
    format_id = 'cbt'
    format_label = 'CBT'
    capabilities = CBT_CAPS

    def _read_container(self, target_path=None):
        tp = Path(target_path or self.path)
        rmode, wmode = _tar_read_mode(tp)
        if target_path is None or Path(target_path) == self.path:
            self._rmode, self._wmode = rmode, wmode
        with archive_service.open_archive(tp, expected_kind='tar') as handle:
            file_names = [e.raw_name for e in handle.entries() if not e.is_dir]
            pages = _comic_page_images(file_names)
            ci_name = _find_comicinfo_entry(file_names)
            ci_raw = handle.read_bytes(ci_name, max_bytes=MAX_XML_BYTES) if ci_name else None
            return pages, ci_name, ci_raw

    def _read_cover_entry(self, entry_name):
        with archive_service.open_archive(self.path, expected_kind='tar') as handle:
            return handle.read_bytes(entry_name, max_bytes=MAX_COVER_BYTES)

    def _write_container(self, tmp_path, ci_target, new_xml):
        with tarfile.open(self.path, self._rmode) as tin, tarfile.open(tmp_path, self._wmode) as tout:
            wrote_ci = False
            for m in tin.getmembers():
                if m.isfile() and m.name == ci_target:
                    ni = copy.copy(m)
                    ni.size = len(new_xml)
                    tout.addfile(ni, io.BytesIO(new_xml))
                    wrote_ci = True
                elif m.isfile():
                    f = tin.extractfile(m)
                    if f is not None:
                        with f:
                            tout.addfile(copy.copy(m), f)
                else:
                    tout.addfile(copy.copy(m))
            if not wrote_ci:
                ni = tarfile.TarInfo(name=ci_target)
                ni.size = len(new_xml)
                ni.mode = 0o644
                ni.mtime = int(datetime.datetime.now().timestamp())
                tout.addfile(ni, io.BytesIO(new_xml))

    def _validate_file(self, path):
        return validate_cbt(path)


class _ReadOnlyComicBook(_ComicBookBase):
    """Read-only comic archive handler (CB7/CBR) backed by optional isolated libarchive/bsdtar."""
    _expected_kind: str = ''

    def _read_container(self, target_path=None):
        tp = Path(target_path or self.path)
        with archive_service.open_archive(tp, expected_kind=self._expected_kind) as handle:
            file_names = [e.path for e in handle.entries() if not e.is_dir]
            pages = _comic_page_images(file_names)
            ci_name = _find_comicinfo_entry(file_names)
            # Single-pass preload of ComicInfo.xml + page-1 cover to avoid decompressing solid archives twice
            to_preload = []
            if ci_name:
                to_preload.append(ci_name)
            if pages:
                to_preload.append(pages[0])
            preloaded = {}
            if to_preload:
                # Only preload cover bytes if within safe cover limit
                cap = MAX_COVER_BYTES if pages else MAX_XML_BYTES
                try:
                    preloaded = handle.preload_entries(to_preload, max_entry_bytes=cap)
                except archive_service.ArchiveLimitError:
                    if ci_name:
                        preloaded = handle.preload_entries([ci_name], max_entry_bytes=MAX_XML_BYTES)
            ci_raw = preloaded.get(ci_name) if ci_name else None
            if ci_raw is not None and len(ci_raw) > MAX_XML_BYTES:
                raise EpubError(f'ComicInfo.xml exceeds safe size limit ({MAX_XML_BYTES // (1024 * 1024)} MiB)')
            return pages, ci_name, ci_raw

    def _read_cover_entry(self, entry_name):
        with archive_service.open_archive(self.path, expected_kind=self._expected_kind) as handle:
            return handle.read_bytes(entry_name, max_bytes=MAX_COVER_BYTES)

    @property
    def dirty(self):
        return False

    def save(self, backup=True, *, approved=None):
        raise EpubError(
            f'{self.format_label} archives are read-only. '
            'Use Tools -> Convert Archive (or File -> Save As) to convert losslessly to CBZ or CBT before editing.'
        )


class Cb7Book(_ReadOnlyComicBook):
    """Read-only CB7 (7-Zip) comic archive handler."""
    format_id = 'cb7'
    format_label = 'CB7'
    capabilities = CB7_CAPS
    _expected_kind = '7z'


class CbrBook(_ReadOnlyComicBook):
    """Read-only CBR (RAR4/RAR5) comic archive handler."""
    format_id = 'cbr'
    format_label = 'CBR'
    capabilities = CBR_CAPS
    _expected_kind = 'rar'


def _validate_optional_comic(path, expected_kind, label):
    p = Path(path)
    errors, warnings = [], []
    try:
        with archive_service.open_archive(p, expected_kind=expected_kind) as handle:
            file_names = [e.path for e in handle.entries() if not e.is_dir]
            imgs = _comic_page_images(file_names)
            ci = _find_comicinfo_entry(file_names)
            if ci:
                root = _parse_xml_safe(handle.read_bytes(ci, max_bytes=MAX_XML_BYTES))
                if _xml_ln(root) != 'comicinfo':
                    errors.append(f'Unexpected ComicInfo root element: {root.tag}')
            if not imgs and not ci:
                errors.append(f'{label} archive contains no comic images or ComicInfo.xml')
    except Exception as e:
        errors.append(f'Invalid {label} archive: {e}')
    return {'ok': not errors, 'errors': errors, 'warnings': warnings, 'version': 'ComicInfo'}


def validate_cb7(path):
    """Validate a CB7 (7-Zip) comic archive read-only via optional libarchive/bsdtar backend."""
    return _validate_optional_comic(path, '7z', 'CB7')


def validate_cbr(path):
    """Validate a CBR (RAR4/RAR5) comic archive read-only via optional libarchive/bsdtar backend."""
    return _validate_optional_comic(path, 'rar', 'CBR')


def open_document(path):
    """Open an EPUB, PDF, FB2/ZIP/FBZ/GZ/BZ2/XZ, CBZ, CBT, CB7, or CBR file using the appropriate handler."""
    p = Path(path)
    ext = document_extension(p)
    if ext == '.epub':
        return Book(p)
    if ext == '.pdf':
        return PdfBook(p)
    if ext in ('.fb2', '.fb2.zip', '.fbz', '.fb2.gz', '.fb2.bz2', '.fb2.xz'):
        return Fb2Book(p)
    if ext == '.cbz':
        return CbzBook(p)
    if ext == '.cbt':
        return CbtBook(p)
    if ext == '.cb7':
        return Cb7Book(p)
    if ext == '.cbr':
        return CbrBook(p)
    raise EpubError(
        f'Unsupported book format: {ext or "(none)"} '
        '(supported: EPUB, PDF, FB2, FB2.ZIP, FBZ, FB2.GZ, FB2.BZ2, FB2.XZ, CBZ, CBT, CB7, CBR)'
    )


def find_documents(folder, recursive=True, extensions=SUPPORTED_EXTENSIONS):
    exts = {e.lower() for e in extensions}
    it = Path(folder).rglob('*') if recursive else Path(folder).glob('*')
    return sorted(p for p in it if p.is_file() and document_extension(p) in exts)


def validate_document(path, structural_only=False, format_hint=None):
    """Validate any supported document file (including .bak/.tmp backup copies)."""
    p = Path(path)
    if format_hint == 'pdf':
        return validate_pdf(p)
    if format_hint == 'fb2':
        return validate_fb2(p)
    if format_hint == 'cbz':
        return validate_cbz(p)
    if format_hint == 'cbt':
        return validate_cbt(p)
    if format_hint == 'cb7':
        return validate_cb7(p)
    if format_hint == 'cbr':
        return validate_cbr(p)
    if format_hint == 'epub':
        return validate_epub(p, structural_only=structural_only)
    ext = document_extension(p)
    if ext == '.pdf':
        return validate_pdf(p)
    if ext in ('.fb2', '.fb2.zip', '.fbz', '.fb2.gz', '.fb2.bz2', '.fb2.xz'):
        return validate_fb2(p)
    if ext == '.cbz':
        return validate_cbz(p)
    if ext == '.cbt':
        return validate_cbt(p)
    if ext == '.cb7':
        return validate_cb7(p)
    if ext == '.cbr':
        return validate_cbr(p)
    if ext == '.epub':
        return validate_epub(p, structural_only=structural_only)
    # Inspect backup/temp copies (.bak, .tmp) by name prefix or actual signature
    low = p.name.lower()
    if any(tok in low for tok in ('.fb2.zip.', '.fb2.gz.', '.fb2.bz2.', '.fb2.xz.', '.fb2.', '.fbz.')):
        return validate_fb2(p)
    if '.cbz.' in low:
        return validate_cbz(p)
    if '.cbt.' in low:
        return validate_cbt(p)
    if '.cb7.' in low:
        return validate_cb7(p)
    if '.cbr.' in low:
        return validate_cbr(p)
    magic = _detect_magic(p)
    if magic == 'pdf':
        return validate_pdf(p)
    if magic == 'xml':
        return validate_fb2(p)
    if magic == 'tar':
        return validate_cbt(p)
    if magic == '7z':
        return validate_cb7(p)
    if magic in ('rar4', 'rar5'):
        return validate_cbr(p)
    if magic in ('gzip', 'bzip2', 'xz'):
        tmode = {'gzip': 'r:gz', 'bzip2': 'r:bz2', 'xz': 'r:xz'}[magic]
        try:
            with tarfile.open(p, tmode) as tf:
                if tf.next() is not None:
                    return validate_cbt(p)
        except Exception:
            pass
        return validate_fb2(p)
    if magic == 'zip':
        try:
            with zipfile.ZipFile(p, 'r') as zf:
                names = zf.namelist()
            if 'META-INF/container.xml' in names or 'mimetype' in names:
                return validate_epub(p, structural_only=structural_only)
            if any(n.lower().endswith('.fb2') for n in names):
                return validate_fb2(p)
            if any(n.lower().endswith(_CBZ_IMG_EXTS) or Path(n).name.lower() == 'comicinfo.xml' for n in names):
                return validate_cbz(p)
        except (OSError, zipfile.BadZipFile):
            pass
    return validate_epub(p, structural_only=structural_only)
