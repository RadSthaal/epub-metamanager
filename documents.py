"""Multi-format document adapter layer (EPUB + PDF).

PDF support uses pypdf (BSD-3-Clause, pure Python) with Document Info + XMP synchronization,
encryption & digital-signature detection, backup creation, and atomic saving.
"""
import copy, datetime, importlib.util, os, re, shutil, tempfile
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

from epub_metadata import Book, EpubError, ExternalChange, KEYS, LISTS, empty_fields, validate_epub

SUPPORTED_EXTENSIONS = ('.epub', '.pdf')
MAX_PDF_BYTES = 250 * 1024 * 1024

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
    supports_content_cleanup: bool = False
    supports_unknown_strip: bool = False
    limitations: tuple = ()


EPUB_CAPS = FormatCapabilities(
    format_id='epub',
    label='EPUB',
    extensions=('.epub',),
    readable_fields=frozenset(KEYS),
    writable_fields=frozenset(KEYS),
    supports_cover=True,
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
    supports_content_cleanup=False,
    supports_unknown_strip=False,
    limitations=(
        'PDF cover editing is not supported (page 1 is document content, not an EPUB cover resource).',
        'Encrypted/password-protected PDFs are refused.',
        'Modifying metadata on digitally signed PDFs invalidates digital signatures.',
        'Fields without standard PDF/XMP equivalents (title sort, author sort, series, ASIN, translators) are disabled.',
    ),
)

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
                for ref in fields:
                    fobj = ref.get_object() if hasattr(ref, 'get_object') else ref
                    if isinstance(fobj, dict) and fobj.get('/FT') == '/Sig':
                        return True
    except Exception:
        pass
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
    except Exception:
        pass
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
        el = root.find(f'.//{{{ns}}}{tag}')
        if el is not None:
            lis = [(''.join(li.itertext()).strip()) for li in el.findall(f'.//{{{RDF_NS}}}li')]
            lis = [x for x in lis if x]
            if lis:
                return lis
            t = ''.join(el.itertext()).strip()
            if t:
                return [t]
        for desc in root.findall(f'.//{{{RDF_NS}}}Description'):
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


def _update_xmp_packet(orig_xmp_bytes, fields, now_iso, date_cleared=False, date_changed=True):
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

    descs = list(rdf.findall(f'{{{RDF_NS}}}Description'))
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
        _clear_managed(ns, tag)
        if text:
            el = etree.SubElement(desc, f'{{{ns}}}{tag}')
            alt = etree.SubElement(el, f'{{{RDF_NS}}}Alt')
            li = etree.SubElement(alt, f'{{{RDF_NS}}}li')
            li.set('{http://www.w3.org/XML/1998/namespace}lang', 'x-default')
            li.text = text

    def _set_seq_or_bag(ns, tag, container, items):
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

    _set_alt(DC_NS, 'title', fields.get('title', ''))
    _set_seq_or_bag(DC_NS, 'creator', 'Seq', fields.get('authors', []))
    _set_alt(DC_NS, 'description', fields.get('description', ''))
    _set_seq_or_bag(DC_NS, 'subject', 'Bag', fields.get('tags', []))
    _set_seq_or_bag(DC_NS, 'publisher', 'Bag', [fields['publisher']] if fields.get('publisher') else [])
    _set_seq_or_bag(DC_NS, 'language', 'Bag', [fields['language']] if fields.get('language') else [])
    _set_alt(DC_NS, 'rights', fields.get('rights', ''))
    _set_simple(PDF_NS, 'Keywords', ', '.join(fields.get('tags', [])))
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
        try:
            st = self.path.stat()
        except OSError:
            raise ExternalChange('File no longer accessible')
        if (st.st_mtime_ns, st.st_size) != self.sig:
            raise ExternalChange('File changed on disk since it was loaded')

    def save(self, backup=True, allow_signed=False):
        """Write PDF Document Info + synchronized XMP metadata atomically while preserving pages/structure."""
        if not self.dirty:
            return False
        if self.is_signed and not allow_signed:
            raise EpubError('PDF is digitally signed; modifying metadata will invalidate its signature.')
        self._check_unchanged()
        PdfReader, PdfWriter = _require_pypdf()
        from pypdf.generic import DecodedStreamObject, NameObject, TextStringObject

        now = datetime.datetime.now(datetime.timezone.utc)
        now_pdf = now.strftime('D:%Y%m%d%H%M%SZ')
        now_iso = now.strftime('%Y-%m-%dT%H:%M:%SZ')

        tmp = None
        try:
            reader = PdfReader(str(self.path), strict=False)
            if reader.is_encrypted:
                raise EpubError('Encrypted or password-protected PDF; not supported')
            orig_pages = len(reader.pages)
            orig_xmp = _read_xmp_bytes(reader)

            writer = PdfWriter(clone_from=reader)
            # Preserve existing unknown Document Info keys while updating standard keys consistently
            date_changed = (self.fields.get('date', '') != self.orig.get('date', ''))
            date_cleared = date_changed and not str(self.fields.get('date') or '').strip()
            new_meta = {}
            for k, v in (reader.metadata or {}).items():
                if isinstance(k, str) and v is not None:
                    new_meta[k] = str(v)
            new_meta['/Title'] = self.fields['title']
            new_meta['/Author'] = ' & '.join(self.fields['authors'])
            new_meta['/Subject'] = self.fields['description']
            new_meta['/Keywords'] = ', '.join(self.fields['tags'])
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
            if self.fields['language']:
                writer._root_object[NameObject('/Lang')] = TextStringObject(self.fields['language'])
            elif NameObject('/Lang') in writer._root_object:
                del writer._root_object[NameObject('/Lang')]

            # Synchronize XMP packet (preserving custom XMP namespaces; never silently discards corrupt XMP)
            xmp_bytes = _update_xmp_packet(
                orig_xmp, self.fields, now_iso, date_cleared=date_cleared, date_changed=date_changed
            )
            stream = DecodedStreamObject()
            stream.set_data(xmp_bytes)
            stream[NameObject('/Type')] = NameObject('/Metadata')
            stream[NameObject('/Subtype')] = NameObject('/XML')
            writer._root_object[NameObject('/Metadata')] = writer._add_object(stream)

            fd, tmp_name = tempfile.mkstemp(prefix='.pdfedit-', suffix='.tmp', dir=str(self.path.parent))
            os.close(fd)
            tmp = Path(tmp_name)
            with open(tmp, 'wb') as f:
                writer.write(f)

            # Verify written PDF preserves page count and parses cleanly
            verify_reader = PdfReader(str(tmp), strict=False)
            if len(verify_reader.pages) != orig_pages:
                raise EpubError('PDF verification failed: page count changed; original file untouched')

            self._check_unchanged()
            if backup:
                b = self.path.with_name(self.path.name + '.bak')
                n = 0
                while b.exists():
                    n += 1
                    b = self.path.with_name(f'{self.path.name}.bak{n}')
                shutil.copy2(self.path, b)
            shutil.copymode(self.path, tmp)
            os.replace(tmp, self.path)
            tmp = None
        finally:
            if tmp is not None and tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        self.load()
        return True


def open_document(path):
    """Open an EPUB or PDF file using the appropriate format handler."""
    p = Path(path)
    ext = p.suffix.lower()
    if ext == '.epub':
        return Book(p)
    if ext == '.pdf':
        return PdfBook(p)
    raise EpubError(f'Unsupported book format: {ext or "(none)"} (supported: EPUB, PDF)')


def find_documents(folder, recursive=True, extensions=SUPPORTED_EXTENSIONS):
    exts = {e.lower() for e in extensions}
    it = Path(folder).rglob('*') if recursive else Path(folder).glob('*')
    return sorted(p for p in it if p.is_file() and p.suffix.lower() in exts)


def validate_document(path, structural_only=False):
    """Validate an EPUB or PDF file (including .bak/.tmp backup copies via PDF header detection)."""
    p = Path(path)
    if p.suffix.lower() == '.pdf':
        return validate_pdf(p)
    if p.suffix.lower() != '.epub':
        try:
            with open(p, 'rb') as f:
                if f.read(5) == b'%PDF-':
                    return validate_pdf(p)
        except OSError:
            pass
    return validate_epub(p, structural_only=structural_only)
