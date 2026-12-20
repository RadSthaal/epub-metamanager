"""Namespace-aware EPUB Content Cleanup tool for user-defined promotional domains and URLs.

Guarantees:
- Findings are bound to an immutable ScanConfig and stable content/structure IDs so changing
  options or removing earlier items never shifts subsequent finding identities.
- Never modifies copyright notices, rights metadata, DRM, internal anchors/IDs referenced
  elsewhere in the EPUB, footnotes, pagebreaks, or navigation landmarks.
- Never performs network requests to matched domains.
"""
import copy, hashlib, os, posixpath, re, shutil, tempfile, urllib.parse, zipfile
from dataclasses import dataclass
from pathlib import Path

from lxml import etree

import mutations
import persistence as tx

from epub_metadata import (
    EpubError, ExternalChange, MAX_XML_BYTES, Opf, _open, _parse_xml_safe, _read_bounded, validate_epub,
)

XHTML_NS = 'http://www.w3.org/1999/xhtml'
_URL_RE = re.compile(r'(?:https?://|www\.)[^\s<>"\'\)\]]+', re.I)
_COPYRIGHT_RE = re.compile(
    r'(?:©|\bcopyright\b|\ball\s+rights\s+reserved\b|\bisbn\b|\bpublished\s+by\b|\blicens(?:e|ed)\b)',
    re.I,
)
_CLEANABLE_META_FIELDS = ('description', 'publisher', 'source', 'other_ids', 'tags')
_PROTECTED_BLOCK_TAGS = ('p', 'div', 'section', 'aside', 'footer', 'blockquote', 'li', 'td', 'dd', 'header')
_PROTECTED_EPUB_TYPES = (
    'footnote', 'footnotes', 'noteref', 'endnote', 'endnotes', 'rearnote', 'rearnotes',
    'toc', 'landmarks', 'page-list', 'pagebreak', 'copyright-page', 'colophon', 'imprint',
    'titlepage', 'loa', 'loi', 'lot', 'lov',
)
_PROTECTED_ROLES = (
    'doc-noteref', 'doc-footnote', 'doc-endnote', 'doc-endnotes', 'doc-backlink',
    'doc-pagebreak', 'doc-colophon', 'doc-credit', 'doc-credits', 'doc-toc', 'navigation',
)

MAX_PREVIEW_XHTML_BYTES = 1_000_000
MAX_PREVIEW_RESOURCE_BYTES = 2_000_000
MAX_PREVIEW_IMAGES = 16


@dataclass(frozen=True)
class ScanConfig:
    """Immutable cleanup scan configuration bound to every discovered finding."""
    domains: tuple
    clean_links: bool = True
    clean_text_urls: bool = True
    clean_metadata: bool = True
    remove_empty_containers: bool = True
    keep_link_text: bool = True
    promo_phrases: tuple = ()
    scope: str = ''
    book_keys: tuple = ()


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
    target_path: str = ''
    sub_slot: str = ''
    change_mode: str = 'removed'  # 'removed' | 'link_unwrap'
    matched_tokens: tuple = ()
    config: ScanConfig = None
    file_sig: tuple = None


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


def make_scan_config(raw_domains, options=None, scope=None, book_keys=None):
    """Build an immutable ScanConfig from user domains, options dict, scope, and target book identities."""
    opts = options or {}
    domains = tuple(normalize_domains(raw_domains))
    promo = tuple(p.strip().casefold() for p in (opts.get('promo_phrases') or []) if str(p).strip())
    sc = str(opts.get('scope', '') if scope is None else scope)
    bkeys = tuple(opts.get('book_keys', ()) if book_keys is None else book_keys)
    return ScanConfig(
        domains=domains,
        clean_links=bool(opts.get('clean_links', True)),
        clean_text_urls=bool(opts.get('clean_text_urls', opts.get('clean_plain_urls', True))),
        clean_metadata=bool(opts.get('clean_metadata', True)),
        remove_empty_containers=bool(opts.get('remove_empty_containers', True)),
        keep_link_text=bool(opts.get('keep_link_text', True)),
        promo_phrases=promo,
        scope=sc,
        book_keys=bkeys,
    )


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


def _strip_matching_urls(text, domains, collect_matches=None):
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
            if collect_matches is not None and tok not in collect_matches:
                collect_matches.append(tok)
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


def _elem_tree_path(el):
    """Deterministic structural path from document root to element (e.g. '0/1/3/0')."""
    parts = []
    cur = el
    while cur is not None:
        parent = cur.getparent()
        if parent is None:
            break
        try:
            idx = parent.index(cur)
        except ValueError:
            break
        parts.append(str(idx))
        cur = parent
    parts.reverse()
    return '/'.join(parts) if parts else 'root'


def _stable_finding_id(book, cfg, location, kind, target_path, sub_slot, before_text):
    """Bind the operation and full input to the exact scan revision."""
    sig_src = repr((book.snapshot, cfg, location, kind, target_path, sub_slot, before_text))
    digest = hashlib.sha256(sig_src.encode('utf-8', errors='replace')).hexdigest()
    return f'{kind}:{digest}'


def _element_ids(el):
    """Return set of id/xml:id/name anchor identifiers carried directly on an element."""
    out = set()
    for k in ('id', '{http://www.w3.org/XML/1998/namespace}id', 'name'):
        v = (el.get(k) or '').strip()
        if v:
            out.add(v)
    return out


def _subtree_referenced_ids(el, entry_ref_ids):
    """Return any internally referenced IDs carried by el or its descendants."""
    if not entry_ref_ids:
        return set()
    found = set()
    for node in el.iter():
        if isinstance(node.tag, str):
            found.update(_element_ids(node) & entry_ref_ids)
    return found


def _collect_internal_referenced_ids(z, opf_name):
    """Scan all XHTML/HTML/NCX documents in the EPUB for internal fragment references (#id).

    Returns dict mapping normalized archive entry path -> set of referenced fragment IDs.
    """
    ref_map = {}
    names = set(z.namelist())
    scan_entries = []
    try:
        opf = Opf(z.read(opf_name))
        man = opf.manifest()
        opf_dir = posixpath.dirname(opf_name)
        if man is not None:
            for it in man.findall('{http://www.idpf.org/2007/opf}item'):
                mt = (it.get('media-type') or '').lower()
                if mt in ('application/xhtml+xml', 'text/html', 'application/x-dtbncx+xml'):
                    p = opf.resolve(opf_dir, it.get('href'))
                    if p and p in names:
                        scan_entries.append(p)
    except Exception:
        return ref_map

    for src_entry in scan_entries:
        try:
            raw = _read_bounded(z, src_entry, MAX_XML_BYTES)
            root = _parse_xml_safe(raw)
        except Exception:
            continue
        src_dir = posixpath.dirname(src_entry)
        for node in root.iter():
            if not isinstance(node.tag, str):
                continue
            for attr in ('href', 'src'):
                val = (node.get(attr) or '').strip()
                if not val or '#' not in val:
                    continue
                low = val.lower()
                if '://' in low or low.startswith(('//', 'mailto:', 'tel:', 'javascript:', 'data:')):
                    continue
                path_part, frag = val.split('#', 1)
                frag = urllib.parse.unquote(frag).strip()
                if not frag:
                    continue
                if not path_part:
                    target = src_entry
                else:
                    clean = urllib.parse.unquote(path_part).replace('\\', '/')
                    target = posixpath.normpath(posixpath.join(src_dir, clean))
                ref_map.setdefault(target, set()).add(frag)
    return ref_map


def _is_nav_or_footnote(el):
    """Avoid touching EPUB navigation landmarks, pagebreaks, copyright/colophon sections, or footnotes."""
    cur = el
    while cur is not None and isinstance(cur.tag, str):
        if _localname(cur) == 'nav':
            return True
        epub_type = ''
        for k, v in cur.attrib.items():
            if str(k).endswith('type'):
                epub_type += ' ' + str(v).lower()
        tokens = set(epub_type.split())
        if tokens & set(_PROTECTED_EPUB_TYPES) or any(t in epub_type for t in _PROTECTED_EPUB_TYPES):
            return True
        role = (cur.get('role') or '').lower()
        if role in _PROTECTED_ROLES:
            return True
        cur = cur.getparent()
    return False


def _is_in_copyright_block(el):
    """Protect copyright/rights notices across text, tail, and all descendant elements."""
    cur = el
    while cur is not None and isinstance(cur.tag, str):
        ln = _localname(cur)
        if ln == 'body':
            break
        if ln in _PROTECTED_BLOCK_TAGS:
            txt = ''.join(cur.itertext())
            if _COPYRIGHT_RE.search(txt):
                return True
        cur = cur.getparent()
    return False


def _unwrap_anchor(a_el, keep_text=True, preserve_anchor_ids=None):
    """Replace <a> cleanly while preserving inner text/children and any internally referenced ID."""
    parent = a_el.getparent()
    if parent is None:
        return
    own_ids = _element_ids(a_el)
    need_id = bool(preserve_anchor_ids and (own_ids & preserve_anchor_ids))
    if need_id:
        # Convert <a> in-place to a harmless <span> preserving its id/xml:id anchor target
        ns = etree.QName(a_el).namespace
        a_el.tag = f'{{{ns}}}span' if ns else 'span'
        for attr in ('href', 'target', 'rel', 'download', 'type', 'hreflang', 'referrerpolicy'):
            if attr in a_el.attrib:
                del a_el.attrib[attr]
        if not keep_text:
            a_el.text = None
            # Keep only descendant subtrees that themselves carry a referenced ID
            for child in list(a_el):
                if not _subtree_referenced_ids(child, preserve_anchor_ids):
                    a_el.remove(child)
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


def _protected_ids(root, entry_ref_ids):
    # CSS, SMIL, SVG, scripts and external bookmarks can use targets that
    # the link scanner cannot see. Protect every local target in both passes.
    protected = set(entry_ref_ids or ())
    for node in root.iter():
        if isinstance(node.tag, str):
            protected.update(_element_ids(node))
    return protected


def _discover_xhtml_plan(root, cfg: ScanConfig, book, entry_name, entry_ref_ids=None):
    """Pure read-only discovery pass: returns list of (CleanupFinding, plan_record).

    Every plan_record binds directly to the original lxml Element object so later mutations
    never shift or alias another finding's target.
    """
    ref_ids = _protected_ids(root, entry_ref_ids)
    results = []
    seen_ids = set()
    file_sig = getattr(book, 'sig', None)

    def _add(finding, rec):
        # Guarantee uniqueness even if two identical nodes somehow hash identically
        fid = finding.finding_id
        if fid in seen_ids:
            n = 2
            while f'{fid}_{n}' in seen_ids:
                n += 1
            finding.finding_id = f'{fid}_{n}'
        seen_ids.add(finding.finding_id)
        results.append((finding, rec))

    # 1. Matching external hyperlinks (<a> with matching href)
    if cfg.clean_links and cfg.domains:
        for el in root.iter():
            if _localname(el) != 'a':
                continue
            href = el.get('href') or ''
            if not url_matches_domains(href, cfg.domains) or _is_nav_or_footnote(el) or _is_in_copyright_block(el):
                continue
            inner = ''.join(el.itertext()).strip()
            visible_is_url = bool(inner) and _text_is_matching_domain_or_url(inner, cfg.domains)
            keep_this = cfg.keep_link_text and not visible_is_url
            # If removing visible text would destroy a descendant with an internally referenced ID, skip safely
            desc_refs = set()
            for ch in el.iterdescendants():
                if isinstance(ch.tag, str):
                    desc_refs.update(_element_ids(ch) & ref_ids)
            if not keep_this and desc_refs:
                continue
            tpath = _elem_tree_path(el)
            before_str = f'<a href="{href}">{inner}</a>'
            fid = _stable_finding_id(book, cfg, entry_name, 'hyperlink', tpath, 'el', before_str)
            own_ref = bool(_element_ids(el) & ref_ids)
            if keep_this:
                after_preview = inner + (' (anchor ID preserved)' if own_ref else '')
                change_mode = 'link_unwrap'
            else:
                after_preview = '(anchor ID preserved; link removed)' if own_ref else '(removed)'
                change_mode = 'removed'
            fnd = CleanupFinding(
                fid, book, entry_name, 'hyperlink',
                before=before_str, after=after_preview,
                detail=f'External link to {urllib.parse.urlparse(href).hostname or href}'
                       + (' (preserves internal anchor ID)' if own_ref else ''),
                target_path=tpath, sub_slot='el', change_mode=change_mode,
                matched_tokens=((inner,) if inner else (href,)),
                config=cfg, file_sig=file_sig,
            )
            _add(fnd, {'kind': 'hyperlink', 'el': el, 'keep_text': keep_this})

    # 2. Optional user-defined promotional paragraphs
    if cfg.promo_phrases:
        for el in root.iter():
            if _localname(el) not in ('p', 'div', 'span') or _is_nav_or_footnote(el) or _is_in_copyright_block(el):
                continue
            if any(_localname(c) in ('p', 'div', 'section', 'article', 'table', 'nav') for c in el):
                continue
            if _subtree_referenced_ids(el, ref_ids):
                continue
            txt = ' '.join(''.join(el.itertext()).split())
            if not txt or _COPYRIGHT_RE.search(txt):
                continue
            low = txt.casefold()
            if any(ph in low for ph in cfg.promo_phrases):
                tpath = _elem_tree_path(el)
                fid = _stable_finding_id(book, cfg, entry_name, 'promo_paragraph', tpath, 'el', txt)
                fnd = CleanupFinding(
                    fid, book, entry_name, 'promo_paragraph',
                    before=txt[:180], after='(paragraph removed)',
                    detail='Matched user-defined promotional phrase',
                    target_path=tpath, sub_slot='el', change_mode='removed',
                    matched_tokens=(txt[:180],),
                    config=cfg, file_sig=file_sig,
                )
                _add(fnd, {'kind': 'promo_paragraph', 'el': el})

    # 3. Matching plain-text URLs inside text/tail nodes
    if cfg.clean_text_urls and cfg.domains:
        for el in root.iter():
            ln = _localname(el)
            if ln in ('script', 'style') or _is_nav_or_footnote(el):
                continue
            handled_a = cfg.clean_links and ln == 'a' and url_matches_domains(el.get('href') or '', cfg.domains)
            for attr in ('text', 'tail'):
                if attr == 'text' and handled_a:
                    continue
                ctx_node = el if attr == 'text' else el.getparent()
                if ctx_node is not None and (_is_nav_or_footnote(ctx_node) or _is_in_copyright_block(ctx_node)):
                    continue
                val = getattr(el, attr)
                if not val or _COPYRIGHT_RE.search(val):
                    continue
                matched_urls = []
                new_val, hit = _strip_matching_urls(val, cfg.domains, collect_matches=matched_urls)
                if hit:
                    tpath = _elem_tree_path(el)
                    before_str = val.strip()[:180]
                    fid = _stable_finding_id(book, cfg, entry_name, 'plain_url', tpath, attr, val)
                    fnd = CleanupFinding(
                        fid, book, entry_name, 'plain_url',
                        before=before_str, after=new_val.strip()[:180] or '(removed)',
                        detail='Plain-text URL matching domain',
                        target_path=tpath, sub_slot=attr, change_mode='removed',
                        matched_tokens=tuple(matched_urls),
                        config=cfg, file_sig=file_sig,
                    )
                    _add(fnd, {'kind': 'plain_url', 'el': el, 'attr': attr})

    return results


def _apply_xhtml_plan(root, plan_items, allowed_ids, cfg: ScanConfig, entry_ref_ids=None):
    """Apply ONLY approved findings from an immutable discovery plan.

    Returns (applied_ids, modified_bool). Never mutates unapproved items or breaks referenced anchors.
    """
    ref_ids = _protected_ids(root, entry_ref_ids)
    applied_ids = []
    modified = False
    touched_parents = []

    selected = [(fnd, rec) for fnd, rec in plan_items if (allowed_ids is None or fnd.finding_id in allowed_ids)]
    if not selected:
        return applied_ids, False

    # Apply plain_url text/tail edits first (while elements are still attached), then structural edits
    for fnd, rec in selected:
        if rec['kind'] != 'plain_url':
            continue
        el = rec['el']
        attr = rec['attr']
        val = getattr(el, attr)
        new_val, hit = _strip_matching_urls(val, cfg.domains)
        if hit:
            setattr(el, attr, new_val)
            touched_parents.append(el)
            applied_ids.append(fnd.finding_id)
            modified = True

    for fnd, rec in selected:
        if rec['kind'] == 'hyperlink':
            el = rec['el']
            par = el.getparent()
            if par is None:
                continue  # already removed by an enclosing approved promo_paragraph
            _unwrap_anchor(el, keep_text=rec['keep_text'], preserve_anchor_ids=ref_ids)
            touched_parents.append(par)
            applied_ids.append(fnd.finding_id)
            modified = True
        elif rec['kind'] == 'promo_paragraph':
            el = rec['el']
            par = el.getparent()
            if par is None:
                continue
            if _subtree_referenced_ids(el, ref_ids):
                continue
            # The tail belongs to the surrounding text, outside the approval.
            if el.tail:
                previous = el.getprevious()
                if previous is None:
                    par.text = (par.text or '') + el.tail
                else:
                    previous.tail = (previous.tail or '') + el.tail
            par.remove(el)
            touched_parents.append(par)
            applied_ids.append(fnd.finding_id)
            modified = True

    # Clean up empty wrapper containers (span/p/div) left behind ONLY by our edits,
    # NEVER deleting any container carrying an id/xml:id/name anchor target.
    if modified and cfg.remove_empty_containers:
        for node in touched_parents:
            cur = node
            while cur is not None and isinstance(cur.tag, str) and _localname(cur) in ('span', 'p', 'div'):
                if _element_ids(cur):
                    break
                if len(cur) == 0 and not (cur.text or '').strip():
                    par = cur.getparent()
                    if par is None or _localname(par) in ('html', 'body'):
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

    return applied_ids, modified


def _discover_metadata_findings(book, cfg: ScanConfig):
    """Pure read-only discovery of cleanable non-rights metadata fields."""
    if not (cfg.clean_metadata and cfg.domains):
        return []
    out = []
    file_sig = getattr(book, 'sig', None)
    for k in _CLEANABLE_META_FIELDS:
        val = book.fields.get(k)
        if isinstance(val, list):
            new_list, hit_any, tokens = [], False, []
            for item in val:
                cleaned, hit = _strip_matching_urls(item, cfg.domains, collect_matches=tokens)
                if hit:
                    hit_any = True
                    if cleaned.strip():
                        new_list.append(cleaned.strip())
                else:
                    new_list.append(item)
            if hit_any:
                loc = f'metadata:{k}'
                before_s = '; '.join(val)[:180]
                fid = _stable_finding_id(book, cfg, loc, 'metadata', k, 'field', repr(val))
                out.append((
                    CleanupFinding(
                        fid, book, loc, 'metadata',
                        before=before_s, after='; '.join(new_list)[:180] or '(cleared)',
                        detail=f'Matching URL in metadata field "{k}"',
                        target_path=k, sub_slot='field', change_mode='removed',
                        matched_tokens=tuple(tokens), config=cfg, file_sig=file_sig,
                    ),
                    {'field': k, 'new_value': new_list},
                ))
        elif isinstance(val, str) and val and not _COPYRIGHT_RE.search(val):
            tokens = []
            cleaned, hit = _strip_matching_urls(val, cfg.domains, collect_matches=tokens)
            if hit:
                loc = f'metadata:{k}'
                before_s = val[:180]
                fid = _stable_finding_id(book, cfg, loc, 'metadata', k, 'field', repr(val))
                out.append((
                    CleanupFinding(
                        fid, book, loc, 'metadata',
                        before=before_s, after=cleaned.strip()[:180] or '(cleared)',
                        detail=f'Matching URL in metadata field "{k}"',
                        target_path=k, sub_slot='field', change_mode='removed',
                        matched_tokens=tuple(tokens), config=cfg, file_sig=file_sig,
                    ),
                    {'field': k, 'new_value': cleaned.strip()},
                ))
    return out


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


def scan_epub_content(book, raw_domains, options=None, ref_map_out=None):
    """Read-only scan of an EPUB returning stable, config-bound CleanupFinding items."""
    if getattr(book, 'format_id', 'epub') != 'epub':
        return []
    cfg = make_scan_config(raw_domains, options)
    if not cfg.domains and not cfg.promo_phrases:
        return []
    findings = []

    z, opf_name = _open(book.path)
    with z:
        ref_map = _collect_internal_referenced_ids(z, opf_name)
        if isinstance(ref_map_out, dict):
            ref_map_out.update(ref_map)
        for entry in _content_xhtml_entries(z, opf_name):
            try:
                raw = _read_bounded(z, entry, MAX_XML_BYTES)
                root = _parse_xml_safe(raw)
                plan = _discover_xhtml_plan(root, cfg, book, entry, entry_ref_ids=ref_map.get(entry))
            except Exception as e:
                raise EpubError(f'{entry}: {e}') from e
            findings.extend(fnd for fnd, _ in plan)

    findings.extend(fnd for fnd, _ in _discover_metadata_findings(book, cfg))
    return findings


def apply_content_cleanup(book, raw_domains, options, approved_ids, backup=True, expected_config=None):
    """Apply ONLY user-approved findings safely with backup, atomic replacement, and EPUB validation.

    Rejects stale or mismatched finding IDs rather than silently applying a different operation.
    Returns {'applied': int, 'backup_path': Path|None, 'validation': dict}.
    """
    if getattr(book, 'format_id', 'epub') != 'epub':
        raise EpubError('Content Cleanup is supported for EPUB files only.')
    allowed = set(approved_ids or ())
    if not allowed:
        return {'applied': 0, 'backup_path': None, 'validation': {'ok': True, 'errors': [], 'warnings': []}}
    cfg = make_scan_config(raw_domains, options)
    if expected_config is not None and cfg != expected_config:
        raise EpubError('Cleanup options or domains changed since scanning; please rescan before applying.')
    if book.dirty or book.needs_reload:
        raise EpubError('Save or discard pending edits and reload before cleanup.')
    plan = tx.Approval(book.snapshot, 'cleanup', (('ids', tuple(sorted(allowed))),))
    draft = mutations.freeze(book)
    validation = {}
    replacements = {}
    applied_ids = set()
    discovered_ids = set()

    def current():
        if book.dirty or book.needs_reload or book.snapshot != plan.source:
            raise EpubError('Book changed since cleanup approval. Please rescan.')

    def write(tmp):
        z, opf_name = _open(draft.path)
        with z:
            ref_map = _collect_internal_referenced_ids(z, opf_name)
            for entry in _content_xhtml_entries(z, opf_name):
                raw = _read_bounded(z, entry, MAX_XML_BYTES)
                root = _parse_xml_safe(raw)
                entry_plan = _discover_xhtml_plan(root, cfg, draft, entry, entry_ref_ids=ref_map.get(entry))
                discovered_ids.update(fnd.finding_id for fnd, _ in entry_plan)
                hit_ids, changed = _apply_xhtml_plan(root, entry_plan, allowed, cfg, entry_ref_ids=ref_map.get(entry))
                if hit_ids and changed:
                    new_bytes = etree.tostring(root.getroottree(), xml_declaration=True, encoding='utf-8')
                    if new_bytes != raw:
                        replacements[entry] = new_bytes
                        applied_ids.update(hit_ids)

            meta_plan = _discover_metadata_findings(draft, cfg)
            discovered_ids.update(fnd.finding_id for fnd, _ in meta_plan)
            new_fields = copy.deepcopy(draft.fields)
            meta_changed = False
            for fnd, rec in meta_plan:
                if fnd.finding_id in allowed:
                    new_fields[rec['field']] = rec['new_value']
                    meta_changed = True
                    applied_ids.add(fnd.finding_id)

            # Reject stale/unmatched approved IDs instead of silently applying a wrong edit
            stale = allowed - discovered_ids
            if stale:
                raise EpubError(
                    f'{len(stale)} selected cleanup finding(s) no longer match the current scan options or EPUB content. '
                    'Please rescan before applying.'
                )

            if applied_ids != allowed:
                raise EpubError('Cleanup did not apply exactly the approved findings.')
            if meta_changed or replacements:
                opf = Opf(z.read(opf_name))
                opf.read()
                if meta_changed:
                    opf.write(new_fields, draft.orig)
                opf.touch()
                replacements[opf_name] = opf.tobytes()
            if not replacements:
                raise EpubError('No matching cleanup edits. Please rescan.')
            with zipfile.ZipFile(tmp, 'w') as zo:
                if z.comment:
                    zo.comment = z.comment
                mi = z.getinfo('mimetype')
                zo.writestr(copy.copy(mi), z.read('mimetype'), zipfile.ZIP_STORED)
                for zi in z.infolist():
                    if zi.filename == 'mimetype':
                        continue
                    ni = zipfile.ZipInfo(zi.filename, zi.date_time)
                    ni.external_attr, ni.compress_type = zi.external_attr, zi.compress_type
                    ni.comment = zi.comment
                    if zi.filename in replacements:
                        zo.writestr(ni, replacements[zi.filename])
                    else:
                        with z.open(zi, 'r') as src, zo.open(ni, 'w') as dst:
                            shutil.copyfileobj(src, dst, 65536)

    def validate(tmp):
        validation.update(validate_epub(tmp))
        if not validation['ok']:
            raise EpubError('Cleaned EPUB failed validation: ' + '; '.join(validation['errors']))
        type(book)(tmp)
        with zipfile.ZipFile(tmp) as z:
            if any(z.read(name) != data for name, data in replacements.items()):
                raise EpubError('Cleanup candidate differs from the approved changes')

    result = mutations.apply(book, plan, write, validate, current, backup)
    return {'applied': len(applied_ids), 'backup_path': result.backup,
            'validation': validation, 'commit': result}


def _safe_resolve_epub_resource(entry_name, rel_href, zip_names):
    """Resolve a strictly local relative resource path inside the EPUB archive; reject external/traversal URIs."""
    href = str(rel_href or '').strip()
    if not href or href.startswith('#'):
        return None
    low = href.lower()
    if '://' in low or low.startswith(('//', 'data:', 'javascript:', 'mailto:', 'tel:', 'file:')):
        return None
    clean = urllib.parse.unquote(href.split('#', 1)[0].split('?', 1)[0]).replace('\\', '/')
    if not clean or clean.startswith('/'):
        return None
    base_dir = posixpath.dirname(entry_name)
    resolved = posixpath.normpath(posixpath.join(base_dir, clean))
    if resolved.startswith('..') or resolved.startswith('/') or resolved not in zip_names:
        return None
    return resolved


def _read_zip_prefix(z, entry_name, max_bytes):
    """Stream at most max_bytes from a ZIP entry without allocating the full entry in RAM."""
    with z.open(entry_name, 'r') as src:
        data = src.read(max_bytes + 1)
    if len(data) > max_bytes:
        return data[:max_bytes], True
    return data, False


def preview_cleanup_entry(book, location, raw_domains, options=None, allowed_ids=None,
                          entry_ref_ids=None, focus_finding_id=None):
    """Compute an in-memory, read-only Before/After preview using the exact cleanup plan.

    - Respects exact finding selections (including an empty selection) for BOTH XHTML and metadata.
    - Reads only the target entry with bounded streaming (reuses entry_ref_ids from scan when supplied).
    - Never reports exact=True when truncated or when preview transformation fails.
    - Never writes to disk, modifies the original EPUB, or performs network requests.
    """
    cfg = make_scan_config(raw_domains, options)
    loc = str(location or '')
    selected_set = set(allowed_ids) if allowed_ids is not None else None

    if loc.startswith('metadata:'):
        field = loc.split(':', 1)[1]
        val = book.fields.get(field, '')
        before_txt = '\n'.join(val) if isinstance(val, list) else str(val or '')
        meta_plan = _discover_metadata_findings(book, cfg)
        hit = next(((fnd, rec) for fnd, rec in meta_plan if fnd.location == loc), None)
        after_txt = before_txt
        hl_items = []
        if hit is not None:
            fnd, rec = hit
            if selected_set is None or fnd.finding_id in selected_set:
                nv = rec['new_value']
                after_txt = '\n'.join(nv) if isinstance(nv, list) else str(nv or '')
                for tok in fnd.matched_tokens:
                    hl_items.append((tok, 'removed'))
        return {
            'kind': 'metadata',
            'location': loc,
            'before_text': before_txt,
            'after_text': after_txt,
            'before_bytes': b'',
            'after_bytes': b'',
            'local_images': {},
            'highlight_snippets': [t for t, _ in hl_items],
            'highlight_items': hl_items,
            'findings_in_entry': [hit[0]] if hit is not None else [],
            'truncated': False,
            'exact': True,
            'preview_error': '',
        }

    z, opf_name = _open(book.path)
    with z:
        names = set(z.namelist())
        if loc not in names:
            raise EpubError(f'Section not found in EPUB archive: {loc}')
        ref_ids = entry_ref_ids if entry_ref_ids is not None else _collect_internal_referenced_ids(z, opf_name).get(loc)
        target_raw, truncated = _read_zip_prefix(z, loc, MAX_PREVIEW_XHTML_BYTES)
        target_findings = []
        hl_items = []
        preview_error = ''
        focus_snippet = ''
        focus_occurrence = 1

        if truncated:
            # Never claim exact transformation on a truncated XHTML section
            target_after = target_raw
        else:
            try:
                root = _parse_xml_safe(target_raw)
                plan = _discover_xhtml_plan(root, cfg, book, loc, entry_ref_ids=ref_ids)
                target_findings = [fnd for fnd, _ in plan]
                tok_seen_counts = {}
                for fnd, _ in plan:
                    for tok in fnd.matched_tokens:
                        norm_tok = ' '.join(str(tok or '').split()).casefold()
                        if norm_tok:
                            tok_seen_counts[norm_tok] = tok_seen_counts.get(norm_tok, 0) + 1
                    if focus_finding_id and fnd.finding_id == focus_finding_id and fnd.matched_tokens:
                        focus_snippet = str(fnd.matched_tokens[0] or '')
                        norm_f = ' '.join(focus_snippet.split()).casefold()
                        focus_occurrence = max(1, tok_seen_counts.get(norm_f, 1))
                    if selected_set is not None and fnd.finding_id not in selected_set:
                        continue
                    for tok in fnd.matched_tokens:
                        if tok and (tok, fnd.change_mode) not in hl_items:
                            hl_items.append((tok, fnd.change_mode))
                hit_ids, changed = _apply_xhtml_plan(root, plan, selected_set, cfg, entry_ref_ids=ref_ids)
                target_after = (
                    etree.tostring(root.getroottree(), xml_declaration=True, encoding='utf-8')
                    if (hit_ids and changed) else target_raw
                )
            except Exception as exc:
                preview_error = str(exc) or exc.__class__.__name__
                target_after = target_raw

        # Extract strictly local permitted images referenced by this XHTML section (bounded BEFORE read)
        local_images = {}
        try:
            root_img = _parse_xml_safe(target_raw)
            for img in root_img.iter():
                if _localname(img) in ('img', 'image'):
                    src = img.get('src') or img.get('{http://www.w3.org/1999/xlink}href') or img.get('href')
                    res = _safe_resolve_epub_resource(loc, src, names)
                    if res and src not in local_images and len(local_images) < MAX_PREVIEW_IMAGES:
                        info = z.getinfo(res)
                        if info.file_size <= MAX_PREVIEW_RESOURCE_BYTES:
                            img_bytes, img_trunc = _read_zip_prefix(z, res, MAX_PREVIEW_RESOURCE_BYTES)
                            if not img_trunc:
                                local_images[src] = img_bytes
        except Exception:
            pass

    return {
        'kind': 'xhtml',
        'location': loc,
        'before_bytes': target_raw,
        'after_bytes': target_after,
        'local_images': local_images,
        'highlight_snippets': [t for t, _ in hl_items],
        'highlight_items': hl_items,
        'findings_in_entry': target_findings,
        'truncated': truncated,
        'exact': (not truncated) and (not preview_error),
        'preview_error': preview_error,
        'focus_snippet': focus_snippet,
        'focus_occurrence': focus_occurrence,
    }
