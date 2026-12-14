"""Namespace-aware EPUB Content Cleanup tool for user-defined promotional domains and URLs.

Never modifies copyright notices, rights metadata, DRM, internal anchors, footnotes, or navigation.
Never performs network requests to matched domains.
"""
import copy, os, posixpath, re, shutil, tempfile, urllib.parse, zipfile
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

from epub_metadata import EpubError, ExternalChange, Opf, _open, _parse_xml_safe, validate_epub

XHTML_NS = 'http://www.w3.org/1999/xhtml'
_URL_RE = re.compile(r'(?:https?://|www\.)[^\s<>"\'\)\]]+', re.I)
_COPYRIGHT_RE = re.compile(r'(?:©|\bcopyright\b|\ball\s+rights\s+reserved\b|\bisbn\b|\bpublished\s+by\b|\blicens(?:e|ed)\b)', re.I)
_CLEANABLE_META_FIELDS = ('description', 'publisher', 'source', 'other_ids', 'tags')
# Never clean rights, title, authors, language, primary identifier, or UUID


@dataclass
class CleanupFinding:
    finding_id: str
    book: object
    location: str   # archive entry path or 'metadata:<field>'
    kind: str       # 'hyperlink', 'plain_url', 'promo_paragraph', 'metadata'
    before: str
    after: str
    included: bool = True
    detail: str = ''


def normalize_domains(raw_domains):
    """Normalize user-entered domain strings (strip schemes, paths, leading www., whitespace)."""
    out, seen = [], set()
    items = re.split(r'[\s,;]+', raw_domains) if isinstance(raw_domains, str) else list(raw_domains or [])
    for item in items:
        s = str(item or '').strip().lower()
        if not s:
            continue
        if '://' in s:
            host = (urllib.parse.urlparse(s).hostname or '').lower()
        else:
            host = s.split('/', 1)[0].split(':', 1)[0].strip('.')
        if host.startswith('www.'):
            host = host[4:]
        if host and '.' in host and re.fullmatch(r'[a-z0-9.-]+', host) and host not in seen:
            seen.add(host)
            out.append(host)
    return out


def url_matches_domains(url, domains):
    """True only when URL has an http/https/www hostname matching a domain or its true subdomain."""
    u = str(url or '').strip()
    if not u or u.startswith('#') or u.lower().startswith(('mailto:', 'tel:', 'javascript:', 'data:')):
        return False
    if u.lower().startswith('www.'):
        u = 'https://' + u
    parsed = urllib.parse.urlparse(u)
    if parsed.scheme.lower() not in ('http', 'https') or not parsed.hostname:
        return False
    host = parsed.hostname.lower().rstrip('.')
    for d in domains:
        if host == d or host.endswith('.' + d):
            return True
    return False


def _text_is_matching_domain_or_url(text, domains):
    """True when visible link text is itself a matching URL or bare matching domain (e.g. 'Example.com')."""
    s = str(text or '').strip().strip('()[]<>.,;:!?')
    if not s or any(ch.isspace() for ch in s):
        return False
    if url_matches_domains(s, domains):
        return True
    return '.' in s and url_matches_domains('https://' + s, domains)


def _strip_matching_urls(text, domains):
    if not text:
        return text, False
    changed = False

    def repl(m):
        nonlocal changed
        tok = m.group(0)
        trailing = ''
        while tok and tok[-1] in '.,;:!?':
            trailing = tok[-1] + trailing
            tok = tok[:-1]
        if url_matches_domains(tok, domains):
            changed = True
            return trailing
        return m.group(0)

    out = _URL_RE.sub(repl, text)
    if changed:
        out = re.sub(r'[ \t]{2,}', ' ', out)
    return out, changed


def _localname(el):
    if not isinstance(el.tag, str):
        return ''
    return etree.QName(el).localname.lower()


def _unwrap_anchor(a_el, keep_text=True):
    """Replace <a> element cleanly in its parent while preserving inner text/children if keep_text=True."""
    parent = a_el.getparent()
    if parent is None:
        return
    idx = list(parent).index(a_el)
    tail = a_el.tail or ''
    if keep_text:
        head_text = a_el.text or ''
        kids = list(a_el)
        if head_text:
            if idx > 0:
                prev = parent[idx - 1]
                prev.tail = (prev.tail or '') + head_text
            else:
                parent.text = (parent.text or '') + head_text
        for offset, ch in enumerate(kids):
            parent.insert(idx + offset, ch)
        if tail:
            if kids:
                kids[-1].tail = (kids[-1].tail or '') + tail
            elif idx > 0:
                prev = parent[idx - 1]
                prev.tail = (prev.tail or '') + tail
            else:
                parent.text = (parent.text or '') + tail
    else:
        if tail:
            if idx > 0:
                prev = parent[idx - 1]
                prev.tail = (prev.tail or '') + tail
            else:
                parent.text = (parent.text or '') + tail
    parent.remove(a_el)


def _is_nav_or_footnote(el):
    """Avoid touching EPUB navigation landmarks, copyright/colophon sections, or footnotes/backlinks (including ancestors)."""
    cur = el
    while cur is not None and isinstance(cur.tag, str):
        if _localname(cur) == 'nav':
            return True
        epub_type = ''
        for k, v in cur.attrib.items():
            if str(k).endswith('type'):
                epub_type += ' ' + str(v).lower()
        if any(t in epub_type for t in ('footnote', 'noteref', 'endnote', 'toc', 'landmarks', 'page-list', 'copyright-page', 'colophon')):
            return True
        role = (cur.get('role') or '').lower()
        if role in ('doc-noteref', 'doc-footnote', 'doc-endnote', 'doc-backlink', 'navigation'):
            return True
        cur = cur.getparent()
    return False


def _is_in_copyright_block(el):
    cur = el
    while cur is not None and isinstance(cur.tag, str):
        txt = ''.join(cur.itertext())
        if _localname(cur) in ('p', 'div', 'section', 'footer') and _COPYRIGHT_RE.search(txt):
            return True
        if _localname(cur) == 'body':
            break
        cur = cur.getparent()
    return False


def _process_xhtml_bytes(raw_bytes, domains, opts, book, entry_name, fid_gen, dry_run=True, allowed_ids=None):
    """Scan or transform a single XHTML/HTML XML entry cleanly without regexing raw XML."""
    try:
        root = _parse_xml_safe(raw_bytes)
    except (etree.LxmlError, EpubError):
        return [], raw_bytes

    findings = []
    keep_link_text = bool(opts.get('keep_link_text', True))
    clean_links = bool(opts.get('clean_links', True))
    clean_plain = bool(opts.get('clean_text_urls', opts.get('clean_plain_urls', True)))
    remove_empty = bool(opts.get('remove_empty_containers', True))
    promo_phrases = [p.strip().casefold() for p in (opts.get('promo_phrases') or []) if str(p).strip()]
    modified = False
    touched_parents = []

    # 1. Matching external hyperlinks (<a> with matching href)
    if clean_links:
        for el in list(root.iter()):
            if _localname(el) != 'a':
                continue
            href = el.get('href') or ''
            if not url_matches_domains(href, domains) or _is_nav_or_footnote(el) or _is_in_copyright_block(el):
                continue
            inner = ''.join(el.itertext()).strip()
            # If the visible link text itself IS a matching URL or bare domain (e.g. <i>Example.com</i>), remove it
            visible_is_url = bool(inner) and _text_is_matching_domain_or_url(inner, domains)
            keep_this = keep_link_text and not visible_is_url
            fid = next(fid_gen)
            after_preview = inner if keep_this else '(removed)'
            findings.append(CleanupFinding(
                fid, book, entry_name, 'hyperlink',
                before=f'<a href="{href}">{inner}</a>', after=after_preview,
                detail=f'External link to {urllib.parse.urlparse(href).hostname or href}',
            ))
            if not dry_run and (allowed_ids is None or fid in allowed_ids):
                par = el.getparent()
                _unwrap_anchor(el, keep_text=keep_this)
                if par is not None:
                    touched_parents.append(par)
                modified = True

    # 2. Optional explicitly user-defined promotional paragraphs (never touches copyright/rights notices or footnotes)
    if promo_phrases:
        for el in list(root.iter()):
            if _localname(el) not in ('p', 'div', 'span') or _is_nav_or_footnote(el):
                continue
            if list(el):  # only leaf-like paragraphs without nested structural blocks
                if any(_localname(c) in ('p', 'div', 'section', 'article', 'table', 'nav') for c in el):
                    continue
            txt = ' '.join(''.join(el.itertext()).split())
            if not txt or _COPYRIGHT_RE.search(txt):
                continue
            low = txt.casefold()
            if any(ph in low for ph in promo_phrases):
                fid = next(fid_gen)
                findings.append(CleanupFinding(
                    fid, book, entry_name, 'promo_paragraph',
                    before=txt[:180], after='(paragraph removed)',
                    detail='Matched user-defined promotional phrase',
                ))
                if not dry_run and (allowed_ids is None or fid in allowed_ids):
                    parent = el.getparent()
                    if parent is not None:
                        parent.remove(el)
                        touched_parents.append(parent)
                        modified = True

    # 3. Matching plain-text URLs inside text/tail nodes (skipping <script>/<style>, footnotes/nav, handled <a> text, and copyright text)
    if clean_plain:
        for el in root.iter():
            ln = _localname(el)
            if ln in ('script', 'style') or _is_nav_or_footnote(el):
                continue
            handled_a = clean_links and ln == 'a' and url_matches_domains(el.get('href') or '', domains)
            for attr in ('text', 'tail'):
                if attr == 'text' and handled_a:
                    continue
                val = getattr(el, attr)
                if not val or _COPYRIGHT_RE.search(val):
                    continue
                new_val, hit = _strip_matching_urls(val, domains)
                if hit:
                    fid = next(fid_gen)
                    findings.append(CleanupFinding(
                        fid, book, entry_name, 'plain_url',
                        before=val.strip()[:180], after=new_val.strip()[:180] or '(removed)',
                        detail='Plain-text URL matching domain',
                    ))
                    if not dry_run and (allowed_ids is None or fid in allowed_ids):
                        setattr(el, attr, new_val)
                        touched_parents.append(el)
                        modified = True

    # 4. Clean up empty wrapper containers (span/p/div) left behind ONLY by our edits
    if not dry_run and modified and remove_empty:
        for node in touched_parents:
            cur = node
            while cur is not None and isinstance(cur.tag, str) and _localname(cur) in ('span', 'p', 'div'):
                if len(cur) == 0 and not (cur.text or '').strip():
                    par = cur.getparent()
                    if par is None or _localname(par) == 'html':
                        break
                    tail = cur.tail or ''
                    idx = list(par).index(cur)
                    if tail:
                        if idx > 0:
                            par[idx - 1].tail = (par[idx - 1].tail or '') + tail
                        else:
                            par.text = (par.text or '') + tail
                    par.remove(cur)
                    cur = par
                else:
                    break

    if not dry_run and modified:
        out_bytes = etree.tostring(root.getroottree(), xml_declaration=True, encoding='utf-8')
        return findings, out_bytes
    return findings, raw_bytes


def _iter_id():
    n = 0
    while True:
        n += 1
        yield f'f{n}'


def _content_xhtml_entries(z, opf_name):
    """Locate content XHTML/HTML manifest items (excluding nav documents)."""
    opf = Opf(z.read(opf_name))
    man = opf.manifest()
    if man is None:
        return []
    opf_dir = posixpath.dirname(opf_name)
    names = set(z.namelist())
    out = []
    for it in man.findall('{http://www.idpf.org/2007/opf}item'):
        mt = (it.get('media-type') or '').lower()
        props = (it.get('properties') or '').split()
        if 'nav' in props:
            continue
        if mt in ('application/xhtml+xml', 'text/html'):
            p = opf.resolve(opf_dir, it.get('href'))
            if p and p in names:
                out.append(p)
    return out


def scan_epub_content(book, raw_domains, options=None):
    """Read-only scan of an EPUB for matching links, plain URLs, metadata URLs, and optional promo phrases."""
    if getattr(book, 'format_id', 'epub') != 'epub':
        return []
    domains = normalize_domains(raw_domains)
    opts = options or {}
    promo = [p.strip() for p in (opts.get('promo_phrases') or []) if str(p).strip()]
    if not domains and not promo:
        return []
    findings = []
    fid_gen = _iter_id()

    # 1. Scan XHTML content entries
    z, opf_name = _open(book.path)
    with z:
        for entry in _content_xhtml_entries(z, opf_name):
            try:
                found, _ = _process_xhtml_bytes(z.read(entry), domains, opts, book, entry, fid_gen, dry_run=True)
            except Exception as e:
                raise EpubError(f'{entry}: {e}') from e
            findings.extend(found)

    # 2. Scan editable non-rights metadata fields
    if opts.get('clean_metadata', True) and domains:
        for k in _CLEANABLE_META_FIELDS:
            val = book.fields.get(k)
            if isinstance(val, list):
                new_list = []
                hit_any = False
                for item in val:
                    cleaned, hit = _strip_matching_urls(item, domains)
                    if hit:
                        hit_any = True
                        if cleaned.strip():
                            new_list.append(cleaned.strip())
                    else:
                        new_list.append(item)
                if hit_any:
                    fid = next(fid_gen)
                    findings.append(CleanupFinding(
                        fid, book, f'metadata:{k}', 'metadata',
                        before='; '.join(val)[:180], after='; '.join(new_list)[:180] or '(cleared)',
                        detail=f'Matching URL in metadata field "{k}"',
                    ))
            elif isinstance(val, str) and val and not _COPYRIGHT_RE.search(val):
                cleaned, hit = _strip_matching_urls(val, domains)
                if hit:
                    fid = next(fid_gen)
                    findings.append(CleanupFinding(
                        fid, book, f'metadata:{k}', 'metadata',
                        before=val[:180], after=cleaned.strip()[:180] or '(cleared)',
                        detail=f'Matching URL in metadata field "{k}"',
                    ))
    return findings


def apply_content_cleanup(book, raw_domains, options, approved_ids, backup=True):
    """Apply ONLY user-approved findings safely with backup, atomic replacement, and EPUB validation.

    Returns {'applied': int, 'backup_path': Path|None, 'validation': dict}.
    """
    if getattr(book, 'format_id', 'epub') != 'epub':
        raise EpubError('Content Cleanup is supported for EPUB files only.')
    allowed = set(approved_ids or ())
    if not allowed:
        return {'applied': 0, 'backup_path': None, 'validation': {'ok': True, 'errors': [], 'warnings': []}}
    book._check_unchanged()
    domains = normalize_domains(raw_domains)
    opts = options or {}
    fid_gen = _iter_id()
    replacements = {}
    applied = 0

    z, opf_name = _open(book.path)
    tmp = None
    bak_path = None
    try:
        with z:
            for entry in _content_xhtml_entries(z, opf_name):
                raw = z.read(entry)
                found, new_bytes = _process_xhtml_bytes(
                    raw, domains, opts, book, entry, fid_gen, dry_run=False, allowed_ids=allowed,
                )
                hit_ids = [f.finding_id for f in found if f.finding_id in allowed]
                if hit_ids and new_bytes != raw:
                    replacements[entry] = new_bytes
                    applied += len(hit_ids)

            # Metadata updates (never touches rights/copyright/primary ID)
            meta_changed = False
            new_fields = copy.deepcopy(book.fields)
            if opts.get('clean_metadata', True) and domains:
                for k in _CLEANABLE_META_FIELDS:
                    val = new_fields.get(k)
                    if isinstance(val, list):
                        new_list, hit_any = [], False
                        for item in val:
                            cleaned, hit = _strip_matching_urls(item, domains)
                            if hit:
                                hit_any = True
                                if cleaned.strip():
                                    new_list.append(cleaned.strip())
                            else:
                                new_list.append(item)
                        if hit_any:
                            fid = next(fid_gen)
                            if fid in allowed:
                                new_fields[k] = new_list
                                meta_changed = True
                                applied += 1
                    elif isinstance(val, str) and val and not _COPYRIGHT_RE.search(val):
                        cleaned, hit = _strip_matching_urls(val, domains)
                        if hit:
                            fid = next(fid_gen)
                            if fid in allowed:
                                new_fields[k] = cleaned.strip()
                                meta_changed = True
                                applied += 1

            if meta_changed:
                opf = Opf(z.read(opf_name))
                opf.read()
                opf.write(new_fields, book.orig)
                opf.touch()
                replacements[opf_name] = opf.tobytes()

            if not replacements:
                return {'applied': 0, 'backup_path': None, 'validation': validate_epub(book.path)}

            fd, tmp_name = tempfile.mkstemp(prefix='.cleanup-', suffix='.tmp', dir=str(book.path.parent))
            os.close(fd)
            tmp = Path(tmp_name)
            with zipfile.ZipFile(tmp, 'w') as zo:
                mi = z.getinfo('mimetype')
                zo.writestr(zipfile.ZipInfo('mimetype', mi.date_time), z.read('mimetype'), zipfile.ZIP_STORED)
                for zi in z.infolist():
                    if zi.filename == 'mimetype':
                        continue
                    data = replacements[zi.filename] if zi.filename in replacements else z.read(zi)
                    ni = zipfile.ZipInfo(zi.filename, zi.date_time)
                    ni.external_attr, ni.compress_type = zi.external_attr, zi.compress_type
                    zo.writestr(ni, data)

        val = validate_epub(tmp)
        if not val['ok']:
            raise EpubError('Cleaned EPUB failed validation: ' + '; '.join(val['errors']))
        book._check_unchanged()
        if backup:
            b = book.path.with_name(book.path.name + '.bak')
            n = 0
            while b.exists():
                n += 1
                b = book.path.with_name(f'{book.path.name}.bak{n}')
            shutil.copy2(book.path, b)
            bak_path = b
        shutil.copymode(book.path, tmp)
        os.replace(tmp, book.path)
        tmp = None
    finally:
        if tmp is not None and tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    book.load()
    return {'applied': applied, 'backup_path': bak_path, 'validation': val}
