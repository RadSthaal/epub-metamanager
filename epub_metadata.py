"""EPUB metadata reading/writing core (no GUI). Edits only the OPF (and cover image); all other entries are copied untouched."""
import copy, datetime, html, io, json, logging, os, posixpath, re, shutil, subprocess, sys, tempfile, unicodedata, zipfile
from pathlib import Path
from urllib.parse import unquote

from lxml import etree

import mutations
import persistence as tx

from app_info import (APP_DESCRIPTION, APP_ID, APP_NAME, APP_VERSION, CONFIG_DIR_NAME, COPYRIGHT,
                      LEGACY_CONFIG_DIR_NAMES, LICENSE_NAME, MACOS_BUNDLE_ID, RELEASES_URL, REPO_URL)

MAX_XML_BYTES = 10 * 1024 * 1024          # 10 MB cap per parsed XML file (container, encryption, OPF)
MAX_COVER_BYTES = 50 * 1024 * 1024        # 50 MB cap for reading/validating cover image entries
MAX_ENTRY_BYTES = 250 * 1024 * 1024       # 250 MB cap per single archive entry
MAX_TOTAL_UNCOMPRESSED = 1024 * 1024 * 1024  # 1 GB total uncompressed archive cap
MAX_ARCHIVE_ENTRIES = 20_000              # 20,000 archive entry cap
MAX_COVER_PIXELS = 25_000_000             # 25 MP image decompression cap
_LOG = logging.getLogger('epub_editor.epub')

OPF = 'http://www.idpf.org/2007/opf'
DC = 'http://purl.org/dc/elements/1.1/'
CNT = 'urn:oasis:names:tc:opendocument:xmlns:container'
XML_LANG = '{http://www.w3.org/XML/1998/namespace}lang'

BASIC = [('title', 'Title', 'line'), ('title_sort', 'Title sort', 'line'), ('authors', 'Author(s)', 'lines'),
         ('author_sort', 'Author sort', 'line'), ('tags', 'Genre / Tags', 'lines'), ('series', 'Series', 'line'),
         ('series_index', 'Series index', 'line'), ('language', 'Language', 'line'), ('publisher', 'Publisher', 'line'),
         ('date', 'Publication date', 'line'), ('description', 'Description', 'text'), ('isbn', 'ISBN', 'line'),
         ('asin', 'ASIN', 'line')]
ADV = [('contributors', 'Contributor', 'lines'), ('translators', 'Translator', 'lines'),
       ('rights', 'Rights / Copyright', 'line'), ('source', 'Source', 'line'), ('format', 'Format', 'line'),
       ('type', 'Type', 'line'), ('other_ids', 'Other identifiers', 'lines')]
KEYS = [k for k, _, _ in BASIC + ADV]
LISTS = {'authors', 'tags', 'contributors', 'translators', 'other_ids'}
PROTECTED = {'title', 'language'}  # required by the EPUB spec; never cleared
SIMPLE = {'language', 'publisher', 'date', 'description', 'rights', 'source', 'format', 'type'}
ASIN_SCHEMES = {'MOBI-ASIN', 'ASIN', 'AMAZON'}
UUID_RE = re.compile(r'^(urn:uuid:)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', re.I)
OPF_MT = 'application/oebps-package+xml'


from persistence import IntegrityError as EpubError, ExternalChange


def q(ns, t):
    return '{%s}%s' % (ns, t)


def _parser():
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)


def empty_fields():
    return {k: ([] if k in LISTS else '') for k in KEYS}


def mk(parent, tag, text=None, at=None):
    """Append a child, keeping the surrounding indentation tidy."""
    el = etree.SubElement(parent, tag)
    kids = list(parent)
    if len(kids) > 1:
        prev = kids[-2]
        el.tail = prev.tail
        prev.tail = kids[-3].tail if len(kids) > 2 else parent.text
    el.text = text
    for k, v in (at or {}).items():
        el.set(k, v)
    return el


def _parse_xml_safe(data):
    """Parse XML securely, rejecting entity declarations (Billion Laughs / XXE) and network access."""
    if b'<!ENTITY' in data.upper() and b'<!DOCTYPE' in data.upper():
        # Still parse with resolve_entities=False unless recursive/excessive entities appear;
        # block excessive entity definitions (> 10) to prevent quadratic/exponential expansion attempts.
        if data.upper().count(b'<!ENTITY') > 10:
            raise EpubError('Rejected XML with excessive entity declarations')
    return etree.fromstring(data, _parser())


class Opf:
    def __init__(self, data):
        try:
            self.root = _parse_xml_safe(data)
        except etree.XMLSyntaxError as e:
            raise EpubError(f'Invalid OPF XML: {e}')
        if self.root.tag != q(OPF, 'package'):
            raise EpubError('Not an OPF package document')
        self.md = self.root.find(q(OPF, 'metadata'))
        if self.md is None:
            raise EpubError('OPF has no metadata section')
        self.version = self.root.get('version', '2.0')
        self.v3 = self.version.startswith('3')
        self.uid = self.root.get('unique-identifier')

    # ---- helpers
    def els(self):
        return [e for e in self.md if isinstance(e.tag, str)]

    @staticmethod
    def ln(e):
        return etree.QName(e).localname

    def dc(self, e):
        return self.ln(e) if etree.QName(e).namespace == DC else None

    def refine(self, e):
        i, out = e.get('id'), {}
        if i:
            for m in self.els():
                if self.ln(m) == 'meta' and m.get('refines') == '#' + i and m.get('property'):
                    out.setdefault(m.get('property'), m)
        return out

    def attr(self, e, n, prop=None):
        v = e.get(q(OPF, n))
        if v is None:
            v = e.get(n)
        if v is None:
            m = self.refine(e).get(prop or n)
            v = (m.text or '') if m is not None else ''
        return v.strip()

    def txt(self, e):
        return ''.join(e.itertext()).strip()

    def drop(self, e):
        i = e.get('id')
        if i:
            for m in self.els():
                if self.ln(m) == 'meta' and m.get('refines') == '#' + i and m.getparent() is not None:
                    self.drop(m)
        prev = e.getprevious()
        if e.getnext() is None and prev is not None:
            prev.tail = e.tail
        e.getparent().remove(e)

    def ensure_id(self, e, prefix):
        if not e.get('id'):
            used = set(self.root.xpath('//@id'))
            n = 1
            while f'{prefix}{n}' in used:
                n += 1
            e.set('id', f'{prefix}{n}')
        return e.get('id')

    def refine_set(self, e, prop, val, scheme=None):
        m = self.refine(e).get(prop)
        if m is not None:
            self.drop(m)
        if val:
            at = {'refines': '#' + self.ensure_id(e, 'id'), 'property': prop}
            if scheme:
                at['scheme'] = scheme
            mk(self.md, q(OPF, 'meta'), val, at)

    # ---- read
    def read(self):
        f, info = empty_fields(), {'primary': '', 'uuid': '', 'modified': ''}
        self.E = {k: [] for k in KEYS}   # elements backing each field
        self.T = {}                      # element -> text as shown
        self.unknown = []                # (element, label, removable)
        self.coll = None
        cal, seen, sorts = {}, set(), []
        for e in self.els():
            n, d, t = self.ln(e), self.dc(e), self.txt(e)

            def use(k, val=None):
                self.E[k].append(e)
                self.T[e] = t if val is None else val
            if d == 'title' and 'title' not in seen:
                seen.add('title'); f['title'] = t; use('title'); f['title_sort'] = self.attr(e, 'file-as')
            elif d == 'creator' and self.attr(e, 'role') in ('', 'aut'):
                if t:
                    f['authors'].append(t); use('authors'); sorts.append(self.attr(e, 'file-as'))
            elif d == 'contributor':
                if t:
                    k = 'translators' if self.attr(e, 'role') == 'trl' else 'contributors'
                    f[k].append(t); use(k)
            elif d == 'subject':
                if t:
                    f['tags'].append(t); use('tags')
            elif d in SIMPLE and d not in seen:
                seen.add(d); f[d] = t; use(d)
            elif d == 'identifier':
                sch, low = self.attr(e, 'scheme', 'identifier-type'), t.lower()
                if e.get('id') is not None and e.get('id') == self.uid:
                    info['primary'] = t
                    if UUID_RE.match(t):
                        info['uuid'] = t
                elif UUID_RE.match(t) or sch.lower() in ('uuid', 'calibre'):
                    info['uuid'] = info['uuid'] or t
                elif (sch.upper() == 'ISBN' or low.startswith('urn:isbn:')) and 'isbn' not in seen:
                    seen.add('isbn'); f['isbn'] = re.sub('^urn:isbn:', '', t, flags=re.I); use('isbn')
                elif (sch.upper() in ASIN_SCHEMES or low.startswith('urn:asin:')) and 'asin' not in seen:
                    seen.add('asin'); f['asin'] = re.sub('^urn:asin:', '', t, flags=re.I); use('asin')
                elif t:
                    s = f'{sch}:{t}' if sch else t
                    f['other_ids'].append(s); use('other_ids', s)
            elif n == 'meta':
                name, prop, refines = e.get('name'), e.get('property'), e.get('refines')
                if name == 'cover':
                    pass
                elif name in ('calibre:title_sort', 'calibre:series', 'calibre:series_index'):
                    cal[name] = e.get('content') or ''
                elif refines:
                    pass  # refinement: handled with its target
                elif prop == 'dcterms:modified':
                    info['modified'] = t
                elif prop == 'belongs-to-collection' and self.coll is None and \
                        (self.refine(e).get('collection-type').text if 'collection-type' in self.refine(e) else '') == 'series':
                    self.coll = e
                else:
                    rem = bool(name) or (prop or '').startswith(('dcterms:', 'calibre:', 'belongs-to-collection'))
                    self.unknown.append((e, f'meta {name or prop} = {(e.get("content") or t)[:60]}', rem))
            else:
                a = ' '.join(f'{etree.QName(k).localname}={v}' for k, v in e.attrib.items()
                             if etree.QName(k).localname in ('role', 'scheme'))
                self.unknown.append((e, f'{"dc:" if d else ""}{n} {a}: {t[:60]}'.replace(' :', ':'), bool(d)))
        if f['authors'] and any(sorts):
            f['author_sort'] = ' & '.join(dict.fromkeys(s for s in sorts if s)) if len(f['authors']) > 1 else next(s for s in sorts if s)
        f['title_sort'] = f['title_sort'] or cal.get('calibre:title_sort', '')
        f['series'] = cal.get('calibre:series', '')
        f['series_index'] = cal.get('calibre:series_index', '')
        if self.coll is not None:
            r = self.refine(self.coll)
            f['series'] = f['series'] or self.txt(self.coll)
            if not f['series_index'] and 'group-position' in r:
                f['series_index'] = self.txt(r['group-position'])
        return f, info

    @staticmethod
    def _norm_key(val):
        return ' '.join(unicodedata.normalize('NFKC', str(val or '')).casefold().split())

    def _has_rich_meta(self, e, k, *, allow_sort_replace=False, multi_ambiguous=False):
        refs = self.refine(e)
        if allow_sort_replace and k == 'authors':
            extra_refs = {p for p in refs if p not in ('file-as', 'role')}
            if extra_refs:
                return True
            allowed = {'id', q(OPF, 'role'), 'role', q(OPF, 'file-as'), 'file-as'}
            return any(ak not in allowed for ak in e.attrib)
        if e.get('id') or refs:
            return True
        default_attrs = set()
        if k in ('authors', 'translators'):
            default_attrs = {q(OPF, 'role'), 'role'}
            if not multi_ambiguous:
                default_attrs |= {q(OPF, 'file-as'), 'file-as'}
        for ak, av in e.attrib.items():
            if ak in default_attrs and (ak not in (q(OPF, 'role'), 'role') or (av or '').strip() in ('aut', 'trl', '')):
                continue
            return True
        return False

    def _meta_richness(self, e):
        """Rank duplicate OPF elements by carried XML identity/refinement metadata."""
        refs = self.refine(e)
        return (
            1 if e.get('id') else 0,
            len(refs),
            1 if (e.get(q(OPF, 'file-as')) or e.get('file-as')) else 0,
            len(e.attrib),
        )

    def _subsumes(self, winner, loser, k):
        """Return True only when ``winner`` strictly carries all XML identity,
        attribute, and refinement metadata of ``loser`` so dropping ``loser``
        loses zero metadata. Elements with an ``id``, refinements, children, or
        any attribute not identically present on ``winner`` are never subsumed."""
        if loser.get('id') or self.refine(loser) or len(loser):
            return False
        role_attrs = {q(OPF, 'role'), 'role'}
        default_role = 'aut' if k == 'authors' else ('trl' if k == 'translators' else None)
        winner_role = self.attr(winner, 'role')
        for ak, av in loser.attrib.items():
            if winner.get(ak) == av:
                continue
            if default_role and ak in role_attrs and (av or '').strip() in ('', default_role):
                if winner_role in ('', default_role):
                    continue
            return False
        return True

    def _el_xml_signature(self, e):
        """Capture exact XML identity, attributes (incl. unknown extensions), and refinements."""
        refs = tuple(
            sorted(
                (prop, m.get('scheme') or '', m.get(XML_LANG) or '', self.txt(m))
                for prop, m in self.refine(e).items()
            )
        )
        return (
            self.T.get(e, self.txt(e)),
            e.get('id') or '',
            tuple(sorted((ak, av) for ak, av in e.attrib.items())),
            refs,
        )

    # ---- write
    def sync(self, k, vals, make, *, allow_sort_replace=False):
        old_els = list(self.E[k])
        old_texts = [self.T.get(e) for e in old_els]

        # Partition exact-text duplicate groups into distinct non-subsuming identities
        # vs strictly subsumed redundant copies (never using richness alone to drop
        # complementary or distinct-ID elements).
        by_exact = {}
        for oi, ot in enumerate(old_texts):
            by_exact.setdefault(ot, []).append(oi)
        distinct_by_text = {}
        subsumed_old = set()
        for ot, indices in by_exact.items():
            if len(indices) == 1:
                distinct_by_text[ot] = list(indices)
                continue
            kept_idx = []
            for oi in indices:
                e_i = old_els[oi]
                is_subsumed = False
                for oj in indices:
                    if oj == oi:
                        continue
                    e_j = old_els[oj]
                    if self._subsumes(e_j, e_i, k):
                        # Break ties deterministically in favor of earlier document order
                        if not self._subsumes(e_i, e_j, k) or oj < oi:
                            is_subsumed = True
                            break
                if is_subsumed:
                    subsumed_old.add(oi)
                else:
                    kept_idx.append(oi)
            distinct_by_text[ot] = kept_idx or [indices[0]]

        # Detect ambiguous count reduction on non-subsuming duplicate identities:
        # e.g. ['Alex', 'Alex'] -> ['Alex'] when both carry distinct XML identities.
        req_counts = {}
        for v in vals:
            req_counts[v] = req_counts.get(v, 0) + 1
        old_unique = list(dict.fromkeys(old_texts))
        new_unique = list(dict.fromkeys(vals))
        for ot, dist_idx in distinct_by_text.items():
            if len(dist_idx) > 1 and 0 < req_counts.get(ot, 0) < len(dist_idx):
                if new_unique == old_unique or set(new_unique) == set(old_unique):
                    raise EpubError(
                        f'Ambiguous {k} edit: cannot determine which distinct XML element '
                        f'for {ot!r} to remove; remove all copies or leave unchanged.'
                    )

        # Build the target sequence preserving multiplicities of distinct retained
        # identities (never silently collapsing distinct source elements when a
        # flattened caller retains the value alongside another edit).
        target_vals = []
        seen_slots = {}
        for v in vals:
            dist_idx = distinct_by_text.get(v)
            if dist_idx and len(dist_idx) > 1:
                used = seen_slots.get(v, 0)
                if req_counts.get(v, 0) < len(dist_idx):
                    # Flattened caller kept value alongside another edit: preserve all distinct source elements
                    if used == 0:
                        target_vals.extend([v] * len(dist_idx))
                        seen_slots[v] = len(dist_idx)
                elif used < len(dist_idx):
                    target_vals.append(v)
                    seen_slots[v] = used + 1
            else:
                if seen_slots.get(v, 0) == 0:
                    target_vals.append(v)
                    seen_slots[v] = 1

        mapped = [None] * len(target_vals)
        claimed_old = set()

        # Pass 1: exact display-text match against non-subsumed distinct source elements in order
        for ni, v in enumerate(target_vals):
            for oi in distinct_by_text.get(v, ()):
                if oi not in claimed_old:
                    mapped[ni] = old_els[oi]
                    claimed_old.add(oi)
                    break

        claimed_exact_texts = {old_texts[oi] for oi in claimed_old}
        unmatched_new = [(ni, v) for ni, v in enumerate(target_vals) if mapped[ni] is None]
        # Exclude only strictly subsumed redundant copies whose winner was kept or is competing
        unclaimed_old = [
            (oi, old_els[oi], old_texts[oi])
            for oi in range(len(old_els))
            if oi not in claimed_old and oi not in subsumed_old
        ]

        def _update_in_place(el, new_text):
            for child in list(el):
                el.remove(child)
            el.text = new_text
            self.T[el] = new_text

        # Pass 2a: unique normalized-text match (whitespace/case/NFKC cleanup)
        if unmatched_new and unclaimed_old:
            new_by_norm = {}
            for ni, v in unmatched_new:
                new_by_norm.setdefault(self._norm_key(v), []).append((ni, v))
            old_by_norm = {}
            for oi, el, ot in unclaimed_old:
                old_by_norm.setdefault(self._norm_key(ot), []).append((oi, el, ot))
            for nk, nlist in new_by_norm.items():
                olist = old_by_norm.get(nk, [])
                if nk and len(nlist) == 1 and len(olist) == 1:
                    ni, v = nlist[0]
                    oi, el, _ = olist[0]
                    _update_in_place(el, v)
                    mapped[ni] = el
                    claimed_old.add(oi)
            unmatched_new = [(ni, v) for ni, v in enumerate(target_vals) if mapped[ni] is None]
            unclaimed_old = [(oi, el, ot) for oi, el, ot in unclaimed_old if oi not in claimed_old]

        # Pass 2b: unambiguous single 1-to-1 positional person edit (preserves ID/file-as/role/refinements)
        non_subsumed_old = [oi for oi in range(len(old_els)) if oi not in subsumed_old]
        if (
            k in ('authors', 'contributors', 'translators')
            and len(unmatched_new) == 1
            and len(unclaimed_old) == 1
            and len(target_vals) == len(non_subsumed_old)
            and non_subsumed_old.index(unclaimed_old[0][0]) == unmatched_new[0][0]
        ):
            ni, v = unmatched_new[0]
            oi, el, _ = unclaimed_old[0]
            _update_in_place(el, v)
            mapped[ni] = el
            claimed_old.add(oi)
            unmatched_new = []
            unclaimed_old = []

        # Pass 2c: refuse ambiguous edits that would silently discard rich attributes or refinements
        if unmatched_new and unclaimed_old:
            multi_amb = len(unmatched_new) > 1 and len(unclaimed_old) > 1
            norm_collision = any(
                self._norm_key(nv) and sum(1 for _, _, ot in unclaimed_old if self._norm_key(ot) == self._norm_key(nv)) > 1
                for _, nv in unmatched_new
            )
            rich_lost = [
                ot for _, el, ot in unclaimed_old
                if norm_collision or self._has_rich_meta(el, k, allow_sort_replace=allow_sort_replace, multi_ambiguous=multi_amb)
            ]
            if rich_lost:
                raise EpubError(
                    f'Ambiguous {k} edit would discard existing XML attributes or refinements '
                    f'for {rich_lost[0]!r}; edit one entry in place or remove it separately.'
                )
        if k == 'authors':
            self._authors_dropped = bool(unclaimed_old)

        # Pass 3: create fresh elements for remaining new entries and drop removed/subsumed old elements
        fresh = set()
        keep = []
        preserved_sigs = []
        for ni, v in enumerate(target_vals):
            el = mapped[ni]
            if el is None:
                el = make(v)
                self.T[el] = v
                fresh.add(el)
            else:
                preserved_sigs.append(self._el_xml_signature(el))
            keep.append(el)

        for oi, el in enumerate(old_els):
            if oi not in claimed_old:
                self.drop(el)

        # Only reorder document nodes when requested order differs from existing document order
        keep_set = set(keep)
        actual_order = [e for e in self.els() if e in keep_set]
        if actual_order != keep:
            for i, el in enumerate(keep):
                if i and el.getprevious() is not keep[i - 1]:
                    tail = keep[i - 1].tail
                    keep[i - 1].addnext(el)
                    el.tail = tail
                elif not i and el in fresh:
                    nxt = next((x for x in keep if x not in fresh), None)
                    if nxt is not None:
                        tail = nxt.tail
                        nxt.addprevious(el)
                        el.tail = tail
        self.E[k] = keep
        self._expected_list[k] = [self.T[e] for e in keep]
        self._preserved_sigs[k] = preserved_sigs

    def set_simple(self, k, v):
        els = self.E[k]
        if v:
            if els:
                for c in list(els[0]):
                    els[0].remove(c)
                els[0].text = v
            else:
                self.E[k] = [mk(self.md, q(DC, k), v)]
        else:
            if k in PROTECTED:
                raise EpubError(f'{k} is required and cannot be empty')
            for e in els:
                self.drop(e)
            self.E[k] = []

    def set_role(self, e, role):
        if self.v3:
            self.refine_set(e, 'role', role, 'marc:relators')
        else:
            e.set(q(OPF, 'role'), role)

    def set_sortname(self, e, val):
        for a in (q(OPF, 'file-as'), 'file-as'):
            e.attrib.pop(a, None)
        if self.v3:
            self.refine_set(e, 'file-as', val)
        elif val:
            e.set(q(OPF, 'file-as'), val)

    def set_name_meta(self, name, val):
        ms = [m for m in self.els() if self.ln(m) == 'meta' and m.get('name') == name]
        if val and ms:
            ms[0].set('content', val)
            for m in ms[1:]:
                self.drop(m)
        elif val:
            mk(self.md, q(OPF, 'meta'), None, {'name': name, 'content': val})
        else:
            for m in ms:
                self.drop(m)

    def set_series(self, series, index):
        self.set_name_meta('calibre:series', series)
        self.set_name_meta('calibre:series_index', index)
        if not self.v3:
            return
        c = self.coll
        if series:
            if c is None:
                c = self.coll = mk(self.md, q(OPF, 'meta'), series, {'property': 'belongs-to-collection'})
                self.refine_set(c, 'collection-type', 'series')
            else:
                c.text = series
            self.refine_set(c, 'group-position', index)
        elif c is not None:
            self.drop(c); self.coll = None

    def set_ident(self, k, v):
        els, pre = self.E[k], f'urn:{k}:'
        if els:
            if v:
                els[0].text = (pre if (els[0].text or '').lower().startswith(pre) else '') + v
            else:
                self.drop(els[0]); self.E[k] = []
        elif v:
            scheme = 'ISBN' if k == 'isbn' else 'MOBI-ASIN'
            if self.v3:
                self.E[k] = [mk(self.md, q(DC, 'identifier'), pre + v)]
            else:
                self.E[k] = [mk(self.md, q(DC, 'identifier'), v, {q(OPF, 'scheme'): scheme})]

    def make_other_id(self, v):
        sch, sep, val = v.partition(':')
        if self.v3 or not sep:
            return mk(self.md, q(DC, 'identifier'), v)
        return mk(self.md, q(DC, 'identifier'), val, {q(OPF, 'scheme'): sch})

    def write(self, new, old):
        self._expected_list = {}
        self._preserved_sigs = {}
        ch = {k for k in KEYS if new[k] != old[k]}
        for k in ch & (SIMPLE | {'title'}):
            self.set_simple(k, new[k])
        if 'authors' in ch:
            def make(v):
                el = mk(self.md, q(DC, 'creator'), v)
                if not self.v3:
                    self.set_role(el, 'aut')
                return el
            self.sync('authors', new['authors'], make, allow_sort_replace=('author_sort' in ch))
        if 'author_sort' in ch:
            auth, val = self.E['authors'], new['author_sort']
            if val and not auth:
                raise EpubError('Author sort requires at least one author')
            parts = [p.strip() for p in val.split(' & ')] if val else []
            for i, e in enumerate(auth):
                self.set_sortname(e, parts[i] if len(parts) == len(auth) else (val if i == 0 else ''))
        if 'title_sort' in ch:
            self.set_sortname(self.E['title'][0], new['title_sort'] if self.v3 else '')
            self.set_name_meta('calibre:title_sort', new['title_sort'])
        for k, role in (('contributors', None), ('translators', 'trl')):
            if k in ch:
                def make(v, role=role):
                    el = mk(self.md, q(DC, 'contributor'), v)
                    if role:
                        self.set_role(el, role)
                    return el
                self.sync(k, new[k], make)
        if 'tags' in ch:
            self.sync('tags', new['tags'], lambda v: mk(self.md, q(DC, 'subject'), v))
        if 'series' in ch or 'series_index' in ch:
            self.set_series(new['series'], new['series_index'])
        for k in ('isbn', 'asin'):
            if k in ch:
                self.set_ident(k, new[k])
        if 'other_ids' in ch:
            self.sync('other_ids', new['other_ids'], self.make_other_id)

    def strip_unknown(self):
        for e, _, rem in self.unknown:
            if rem and e.getparent() is not None:
                self.drop(e)

    def touch(self):
        """EPUB 3 requires dcterms:modified to reflect the last change."""
        if not self.v3:
            return
        ts = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        m = next((m for m in self.els() if self.ln(m) == 'meta' and m.get('property') == 'dcterms:modified'
                  and not m.get('refines')), None)
        if m is not None:
            m.text = ts
        else:
            mk(self.md, q(OPF, 'meta'), ts, {'property': 'dcterms:modified'})

    # ---- cover
    def manifest(self):
        return self.root.find(q(OPF, 'manifest'))

    def cover_item(self):
        man = self.manifest()
        if man is None:
            return None
        items = man.findall(q(OPF, 'item'))
        for it in items:
            if 'cover-image' in (it.get('properties') or '').split():
                return it
        cid = next((m.get('content') for m in self.els() if self.ln(m) == 'meta' and m.get('name') == 'cover'), None)
        return next((it for it in items if cid and it.get('id') == cid
                     and (it.get('media-type') or '').startswith('image/')), None)

    @staticmethod
    def resolve(opf_dir, href):
        p = posixpath.normpath(posixpath.join(opf_dir, unquote((href or '').split('#')[0])))
        return None if p.startswith('..') or p.startswith('/') else p

    def cover_path(self, opf_dir, names):
        it = self.cover_item()
        p = self.resolve(opf_dir, it.get('href')) if it is not None else None
        return p if p in names else None

    def apply_cover(self, mt, names, opf_dir, *, separate=False):
        """Adjust manifest for a new cover; return the archive entry to write."""
        man, it = self.manifest(), self.cover_item()
        if man is None:
            raise EpubError('OPF has no manifest; cannot replace cover safely')
        if it is not None:
            p = self.resolve(opf_dir, it.get('href'))
            if p not in names:
                raise EpubError('Existing cover file is not inside the EPUB; cannot replace it safely')
            if not separate:
                if it.get('media-type') != mt:
                    it.set('media-type', mt)
                return p
            # Retain the old manifest item and all references to it. Only
            # the designated cover identity is redirected.
            props = [v for v in it.get('properties', '').split() if v != 'cover-image']
            if props:
                it.set('properties', ' '.join(props))
            else:
                it.attrib.pop('properties', None)
        ext, n, ids = ('.png' if mt == 'image/png' else '.jpg'), 0, set(self.root.xpath('//@id'))
        while True:
            sfx = str(n or '')
            href, cid = f'cover-image{sfx}{ext}', f'cover-image{sfx}'
            p = self.resolve(opf_dir, href)
            if p not in names and cid not in ids:
                break
            n += 1
        at = {'id': cid, 'href': href, 'media-type': mt}
        if self.v3:
            at['properties'] = 'cover-image'
        mk(man, q(OPF, 'item'), None, at)
        self.set_name_meta('cover', cid)
        return p

    def tobytes(self):
        return etree.tostring(self.root.getroottree(), xml_declaration=True, encoding='utf-8')


def is_safe_archive_path(name):
    """Reject absolute paths, drive prefixes, NUL bytes, and '..' traversal in ZIP entries."""
    if not name or '\x00' in name or '\\' in name or name.startswith('/'):
        return False
    if re.match(r'^[A-Za-z]:', name):
        return False
    parts = name.split('/')
    return '..' not in parts


def _read_bounded(z, name, max_bytes=MAX_XML_BYTES):
    info = z.getinfo(name)
    if info.file_size > max_bytes:
        raise EpubError(f'Archive entry "{name}" exceeds safe size limit ({info.file_size} bytes)')
    return z.read(info)


def _is_zip_symlink(info):
    """Detect POSIX symbolic-link entries stored in ZIP external attributes."""
    mode = (info.external_attr >> 16) & 0o170000
    return mode == 0o120000


def _open(path):
    """Open an EPUB, returning (zip, opf_name). Refuses invalid/encrypted/unsafe/ZIP-bomb files."""
    try:
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as e:
        raise EpubError(f'Not a valid EPUB/ZIP file: {e}')
    try:
        infolist = z.infolist()
        if len(infolist) > MAX_ARCHIVE_ENTRIES:
            raise EpubError(f'Archive exceeds safe entry count limit ({len(infolist)} entries)')
        names, total_uncomp = set(), 0
        for i in infolist:
            if not is_safe_archive_path(i.filename):
                raise EpubError(f'Unsafe archive path detected: {i.filename!r}')
            if _is_zip_symlink(i):
                raise EpubError(f'Unsafe symbolic link entry in archive: {i.filename!r}')
            if i.file_size > MAX_ENTRY_BYTES:
                raise EpubError(f'Archive entry exceeds {MAX_ENTRY_BYTES // (1024 * 1024)} MB safety limit: {i.filename!r}')
            total_uncomp += i.file_size
            if total_uncomp > MAX_TOTAL_UNCOMPRESSED:
                raise EpubError(f'Archive exceeds {MAX_TOTAL_UNCOMPRESSED // (1024 * 1024)} MB total uncompressed size limit')
            if i.flag_bits & 1:
                raise EpubError('Encrypted ZIP entries are not supported')
            if i.filename in names:
                raise EpubError(f'Duplicate archive entry detected: {i.filename!r}')
            names.add(i.filename)
        if 'mimetype' not in names or _read_bounded(z, 'mimetype', 256).strip() != b'application/epub+zip':
            raise EpubError('Missing or invalid mimetype entry')
        if 'META-INF/rights.xml' in names:
            raise EpubError('DRM-protected EPUB (rights.xml); not supported')
        if 'META-INF/encryption.xml' in names:
            enc = _parse_xml_safe(_read_bounded(z, 'META-INF/encryption.xml'))
            algs = {a for a in enc.xpath('//*[local-name()="EncryptionMethod"]/@Algorithm')}
            if any(a not in ('http://www.idpf.org/2008/embedding', 'http://ns.adobe.com/pdf/enc#RC') for a in algs):
                raise EpubError('DRM-protected/encrypted EPUB; not supported')
        if 'META-INF/container.xml' not in names:
            raise EpubError('Missing META-INF/container.xml')
        c = _parse_xml_safe(_read_bounded(z, 'META-INF/container.xml'))
        rf = c.findall(f'.//{{{CNT}}}rootfile')
        rf = [r for r in rf if r.get('media-type') in (None, OPF_MT)] or rf
        opf_path = unquote(rf[0].get('full-path') or '') if rf else ''
        if not opf_path or not is_safe_archive_path(opf_path) or opf_path not in names:
            raise EpubError('OPF package document not found')
        return z, opf_path
    except EpubError:
        z.close(); raise
    except (etree.LxmlError, KeyError, RuntimeError, zipfile.BadZipFile, NotImplementedError) as e:
        z.close(); raise EpubError(f'Invalid EPUB: {e}')


class Book:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.load()

    @mutations.tracked_load
    def load(self):
        st = self.path.stat()
        z, self.opf_name = _open(self.path)
        with z:
            self.raw = _read_bounded(z, self.opf_name, MAX_XML_BYTES)
            opf = Opf(self.raw)
            self.fields, info = opf.read()
            self.cover_path = opf.cover_path(posixpath.dirname(self.opf_name), set(z.namelist()))
            self.has_cover = opf.cover_item() is not None
        self.sig = (st.st_mtime_ns, st.st_size)
        self.version, self.info = opf.version, info
        self.unknown = [(lab, rem) for _, lab, rem in opf.unknown]
        self.orig = copy.deepcopy(self.fields)
        self.cover_new, self.strip = None, False
        try:
            import document_protection
            self.protection = document_protection.analyze_protection(self.path)
        except Exception:
            self.protection = None

    @property
    def dirty(self):
        return self.fields != self.orig or self.cover_new is not None or self.strip

    def reset(self):
        self.fields, self.cover_new, self.strip = copy.deepcopy(self.orig), None, False

    def cover_bytes(self):
        if self.cover_new:
            return self.cover_new
        if self.cover_path:
            with zipfile.ZipFile(self.path) as z:
                return _read_bounded(z, self.cover_path, MAX_COVER_BYTES)
        return None

    @staticmethod
    def _target_cover_format(opf):
        """Return 'JPEG' or 'PNG' if an existing cover resource has a known target format, else None.

        Checks the filename extension first so a manifest item with a mismatched media-type
        (e.g. href="cover.png" with media-type="image/jpeg") is encoded to match its extension
        and has its media-type corrected on save.
        """
        it = opf.cover_item()
        if it is None:
            return None
        href = (it.get('href') or '').lower()
        if href.endswith(('.jpg', '.jpeg')):
            return 'JPEG'
        if href.endswith('.png'):
            return 'PNG'
        mt = (it.get('media-type') or '').lower()
        if mt == 'image/jpeg':
            return 'JPEG'
        if mt == 'image/png':
            return 'PNG'
        return None

    @staticmethod
    def _prepare_cover_bytes(data, target_fmt=None):
        """Validate cover image bytes, apply EXIF orientation, and convert to target_fmt if needed.

        Avoids unnecessary re-encoding when format already matches and no EXIF rotation is present.
        """
        from PIL import Image, ImageOps
        if not data or len(data) > MAX_COVER_BYTES:
            raise EpubError('Cover image is empty or too large')
        try:
            with Image.open(io.BytesIO(data)) as im:
                fmt = (im.format or '').upper()
                if im.width * im.height > MAX_COVER_PIXELS:
                    raise EpubError('Cover image exceeds safe pixel limit')
                im.verify()
            if fmt not in ('JPEG', 'PNG'):
                raise EpubError('Cover must be JPEG or PNG')
            with Image.open(io.BytesIO(data)) as im:
                im.load()
                if im.width * im.height > MAX_COVER_PIXELS:
                    raise EpubError('Cover image exceeds safe pixel limit')
                orient = 1
                try:
                    orient = im.getexif().get(274, 1)
                except Exception:
                    orient = 1
                out_fmt = target_fmt or fmt
                if out_fmt == fmt and orient in (1, None):
                    return data, fmt
                if orient not in (1, None):
                    im = ImageOps.exif_transpose(im)
                buf = io.BytesIO()
                if out_fmt == 'JPEG':
                    if im.mode in ('RGBA', 'LA') or (im.mode == 'P' and 'transparency' in im.info):
                        rgba = im.convert('RGBA')
                        bg = Image.new('RGB', rgba.size, (255, 255, 255))
                        bg.paste(rgba, mask=rgba.split()[-1])
                        bg.save(buf, format='JPEG', quality=92, optimize=True)
                    else:
                        im.convert('RGB').save(buf, format='JPEG', quality=92, optimize=True)
                else:
                    im.save(buf, format='PNG', optimize=True)
                return buf.getvalue(), out_fmt
        except EpubError:
            raise
        except Exception as e:
            raise EpubError(f'Not a valid image: {e}') from e

    def set_cover(self, data):
        opf = Opf(self.raw)
        target_fmt = self._target_cover_format(opf)
        prepared, out_fmt = self._prepare_cover_bytes(data, target_fmt=target_fmt)
        with zipfile.ZipFile(self.path) as z:  # dry run: is replacement safe?
            Opf(self.raw).apply_cover(_MT[out_fmt], set(z.namelist()), posixpath.dirname(self.opf_name))
        self.cover_new = prepared

    def save(self, backup=True, *, approved=None):
        return mutations.save(self, backup, approved)

    def _cover_may_be_shared(self, archive, opf):
        """Conservative copy-on-write. Only reuse a demonstrably simple cover.

        An image-bearing chapter, other rendition, dynamic content or CSS
        reference is enough to keep the old bytes, even on a false positive.
        """
        if not self.cover_path:
            return False
        item = opf.cover_item()
        if item is None:
            return True
        if sum(opf.resolve(posixpath.dirname(self.opf_name), e.get('href'))
               == self.cover_path for e in opf.manifest().findall(q(OPF,'item'))) != 1:
            return True
        if item.get('id') and self.raw.count(('"' + item.get('id') + '"').encode()) > 2:
            return True
        for zi in archive.infolist():
            name = zi.filename.lower()
            if zi.filename in (self.cover_path, self.opf_name, 'META-INF/container.xml', 'mimetype'):
                continue
            if name.endswith(('.jpg', '.jpeg', '.png', '.gif', '.webp', '.woff', '.woff2', '.ttf', '.otf')):
                continue
            if zi.file_size > MAX_XML_BYTES:
                return True
            if name.endswith('.css'):
                css = archive.read(zi).lower()
                if any(marker in css for marker in (b'url', b'import', b'\\', b'\0', b'image', b'/**/')):
                    return True
            elif name.endswith(('.html', '.xhtml', '.htm')):
                try:
                    root = _parse_xml_safe(archive.read(zi))
                except EpubError:
                    return True
                if any(node.attrib or (isinstance(node.tag, str) and etree.QName(node).localname.lower()
                       in ('style','script','img','image','object','svg','video','picture','source'))
                       for node in root.iter()):
                    return True
            else:
                return True
        return False

    def _write_candidate(self, tmp):
        opf_dir = posixpath.dirname(self.opf_name)
        z, _ = _open(self.path)
        with z:
            names = set(z.namelist())
            opf = Opf(self.raw); opf.read()
            opf.write(self.fields, self.orig)
            if self.strip:
                opf.strip_unknown()
            cover_name = cover_data = None
            if self.cover_new:
                from PIL import Image
                with Image.open(io.BytesIO(self.cover_new)) as im:
                    cover_name = opf.apply_cover(_MT[im.format], names, opf_dir,
                                                 separate=self._cover_may_be_shared(z, opf))
                cover_data = self.cover_new
            opf.touch()
            new_opf = opf.tobytes()
            back_opf = Opf(new_opf)
            back, _ = back_opf.read()
            for k in KEYS:
                if self.fields[k] != self.orig[k]:
                    if k in LISTS:
                        expected = opf._expected_list.get(k, list(dict.fromkeys(self.fields[k])))
                        if back[k] != expected or list(dict.fromkeys(back[k])) != list(dict.fromkeys(self.fields[k])):
                            raise EpubError(f'Verification failed for "{k}"; file not modified')
                        if k in opf._preserved_sigs and k != 'authors' or (k == 'authors' and self.fields['author_sort'] == self.orig['author_sort']):
                            back_sigs = [back_opf._el_xml_signature(e) for e in back_opf.E[k]]
                            rem = list(back_sigs)
                            for sig in opf._preserved_sigs.get(k, ()):
                                if sig in rem:
                                    rem.remove(sig)
                                else:
                                    raise EpubError(f'Verification failed: preserved XML metadata for "{k}" would be lost; file not modified')
                    elif back[k] != self.fields[k]:
                        raise EpubError(f'Verification failed for "{k}"; file not modified')
                elif k == 'author_sort':
                    # Untouched author_sort keys must survive whenever existing authors were kept/edited in place
                    if not getattr(opf, '_authors_dropped', False):
                        orig_parts = sorted(p.strip() for p in self.orig['author_sort'].split(' & ') if p.strip())
                        back_parts = sorted(p.strip() for p in back['author_sort'].split(' & ') if p.strip())
                        if back_parts != orig_parts:
                            raise EpubError('Verification failed: untouched author_sort would be lost; file not modified')
                elif k not in LISTS and back[k] != self.orig[k]:
                    raise EpubError(f'Verification failed: untouched "{k}" would change; file not modified')
            self._write_zip(z, tmp, new_opf, cover_name, cover_data)
            self._verify(z, tmp, names, cover_name)
            with zipfile.ZipFile(tmp) as output:
                if _read_bounded(output, self.opf_name, MAX_XML_BYTES) != new_opf:
                    raise EpubError('OPF candidate differs from the approved changes')

    def _check_unchanged(self):
        self.snapshot.verify()

    def _write_zip(self, zin, tmp, new_opf, cover_name, cover_data):
        with zipfile.ZipFile(tmp, 'w') as zo:
            zo.comment = zin.comment
            mi = zin.getinfo('mimetype')
            zo.writestr(copy.copy(mi), zin.read('mimetype'), zipfile.ZIP_STORED)
            for zi in zin.infolist():
                if zi.filename == 'mimetype':
                    continue
                ni = zipfile.ZipInfo(zi.filename, zi.date_time)
                ni.external_attr, ni.compress_type = zi.external_attr, zi.compress_type
                ni.comment = zi.comment
                if zi.filename == self.opf_name:
                    zo.writestr(ni, new_opf)
                elif zi.filename == cover_name:
                    zo.writestr(ni, cover_data)
                else:
                    # Stream untouched entries in chunks to avoid loading large resources into memory
                    with zin.open(zi, 'r') as src, zo.open(ni, 'w') as dst:
                        shutil.copyfileobj(src, dst, 65536)
            if cover_name and cover_name not in zin.namelist():
                zo.writestr(zipfile.ZipInfo(cover_name, (2020, 1, 1, 0, 0, 0)), cover_data, zipfile.ZIP_STORED)

    def _verify(self, zin, tmp, names, cover_name):
        with zipfile.ZipFile(tmp) as zt:
            if zt.testzip() is not None:
                raise EpubError('Verification failed: corrupt archive written')
            first = zt.infolist()[0]
            if first.filename != 'mimetype' or first.compress_type != zipfile.ZIP_STORED \
                    or zt.read('mimetype') != zin.read('mimetype'):
                raise EpubError('Verification failed: bad mimetype entry')
            if set(zt.namelist()) != names | ({cover_name} if cover_name else set()):
                raise EpubError('Verification failed: entry list differs')
            for zi in zin.infolist():
                if zi.filename not in (self.opf_name, cover_name):
                    o = zt.getinfo(zi.filename)
                    if o.CRC != zi.CRC or o.file_size != zi.file_size:
                        raise EpubError(f'Verification failed: {zi.filename} differs')
            if cover_name and _read_bounded(zt, cover_name, MAX_COVER_BYTES) != self.cover_new:
                raise EpubError('Cover verification failed')
            Opf(zt.read(self.opf_name)).read()


_MT = {'JPEG': 'image/jpeg', 'PNG': 'image/png'}


def clear_unchecked(book, keep):
    """Stage removal of optional fields whose Keep box is unchecked. Returns cleared keys."""
    out = []
    for k in KEYS:
        if not keep.get(k, True) and k not in PROTECTED and book.fields[k]:
            book.fields[k] = [] if k in LISTS else ''
            out.append(k)
    return out


def find_epubs(folder, recursive=True):
    it = Path(folder).rglob('*') if recursive else Path(folder).glob('*')
    return sorted(p for p in it if p.is_file() and p.suffix.lower() == '.epub')


def strip_html(text):
    """Convert HTML description to clean plain text."""
    if not text:
        return ''
    s = re.sub(r'(?is)<(script|style)[^>]*>.*?</\1>', '', text)
    s = re.sub(r'(?i)<\s*br\s*/?\s*>', '\n', s)
    s = re.sub(r'(?i)</\s*(p|div|li|h[1-6]|blockquote)\s*>', '\n\n', s)
    s = re.sub(r'<[^>]+>', '', s)
    s = html.unescape(s)
    lines = [re.sub(r'[ \t]+', ' ', ln).strip() for ln in s.replace('\r\n', '\n').replace('\r', '\n').split('\n')]
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(lines)).strip()


def validate_epub(path, structural_only=False):
    """Lightweight built-in EPUB structural check (not a substitute for full EPUBCheck).

    When structural_only=True (used during backup restoration), verifies ZIP, container,
    and OPF XML integrity without rejecting real-world EPUBs for pre-existing metadata
    omissions such as a missing dc:language or unique-identifier.

    Returns {'ok': bool, 'errors': [...], 'warnings': [...], 'version': str}.
    """
    errors, warnings, version = [], [], ''
    p = Path(path)
    try:
        z, _ = _open(p)
    except (EpubError, zipfile.BadZipFile, OSError) as e:
        return {'ok': False, 'errors': [f'Invalid ZIP archive: {e}'], 'warnings': [], 'version': ''}
    with z:
        try:
            bad = z.testzip()
            if bad is not None:
                errors.append(f'Corrupt ZIP entry: {bad}')
        except (zipfile.BadZipFile, RuntimeError, OSError) as e:
            errors.append(f'ZIP integrity check failed: {e}')
        infolist = z.infolist()
        if not infolist:
            return {'ok': False, 'errors': ['Empty archive'], 'warnings': [], 'version': ''}
        for i in infolist:
            if not is_safe_archive_path(i.filename):
                errors.append(f'Unsafe archive path: {i.filename}')
            if i.flag_bits & 1:
                errors.append(f'Encrypted ZIP entry: {i.filename}')
        first = infolist[0]
        names = {i.filename for i in infolist}
        if 'mimetype' not in names:
            errors.append('Missing required mimetype entry')
        else:
            if first.filename != 'mimetype':
                warnings.append('mimetype entry is not first in archive')
            if z.getinfo('mimetype').compress_type != zipfile.ZIP_STORED:
                warnings.append('mimetype entry is compressed (EPUB requires uncompressed)')
            if _read_bounded(z, 'mimetype', 256) != b'application/epub+zip':
                errors.append('mimetype content does not match "application/epub+zip"')
        if 'META-INF/container.xml' not in names:
            errors.append('Missing META-INF/container.xml')
            return {'ok': not errors, 'errors': errors, 'warnings': warnings, 'version': version}
        try:
            c = etree.fromstring(_read_bounded(z, 'META-INF/container.xml'), _parser())
            rf = c.findall(f'.//{{{CNT}}}rootfile')
            rf = [r for r in rf if r.get('media-type') in (None, OPF_MT)] or rf
            opf_path = unquote(rf[0].get('full-path') or '') if rf else ''
        except Exception as e:
            errors.append(f'Invalid META-INF/container.xml: {e}')
            return {'ok': False, 'errors': errors, 'warnings': warnings, 'version': version}
        if not opf_path or opf_path not in names:
            errors.append(f'OPF package document missing: {opf_path or "(none)"}')
            return {'ok': False, 'errors': errors, 'warnings': warnings, 'version': version}
        try:
            opf = Opf(_read_bounded(z, opf_path))
            fields, info = opf.read()
            version = opf.version
        except Exception as e:
            errors.append(f'Invalid OPF XML: {e}')
            return {'ok': False, 'errors': errors, 'warnings': warnings, 'version': version}
        if not structural_only:
            if not fields['title']:
                errors.append('Missing required dc:title')
            if not fields['language']:
                errors.append('Missing required dc:language')
            if not info['primary']:
                errors.append('Missing primary identifier referenced by unique-identifier')
        if opf.v3 and not info['modified']:
            warnings.append('EPUB 3 OPF missing dcterms:modified timestamp')
        man = opf.manifest()
        if man is None:
            errors.append('OPF missing manifest section')
        else:
            opf_dir = posixpath.dirname(opf_path)
            ids = set()
            for it in man.findall(q(OPF, 'item')):
                iid, href = it.get('id') or '', it.get('href') or ''
                if iid in ids:
                    if structural_only:
                        warnings.append(f'Duplicate manifest item id: {iid}')
                    else:
                        errors.append(f'Duplicate manifest item id: {iid}')
                ids.add(iid)
                resolved = opf.resolve(opf_dir, href)
                if not resolved or resolved not in names:
                    errors.append(f'Manifest file missing from archive: {href}')
            cid = next((m.get('content') for m in opf.els() if opf.ln(m) == 'meta' and m.get('name') == 'cover'), None)
            if cid and cid not in ids:
                warnings.append(f'Cover meta references missing manifest id: {cid}')
            if opf.cover_item() is not None and opf.cover_path(opf_dir, names) is None:
                errors.append('Cover manifest item points to missing image file')
    return {'ok': not errors, 'errors': errors, 'warnings': warnings, 'version': version}


def run_epubcheck(path):
    """Optionally run an externally installed epubcheck CLI if available on PATH."""
    exe = shutil.which('epubcheck')
    if not exe:
        return None
    try:
        proc = subprocess.run([exe, str(path)], capture_output=True, text=True, timeout=60)
        return {'returncode': proc.returncode, 'output': (proc.stdout + '\n' + proc.stderr).strip()}
    except (OSError, subprocess.SubprocessError) as e:
        return {'returncode': -1, 'output': str(e)}


# ---- default policies & settings
DEFAULT_METADATA_POLICIES = {
    'title': 'keep',
    'authors': 'keep',
    'tags': 'merge',
    'description': 'fill',
    'series': 'fill',
    'series_index': 'fill',
    'publisher': 'fill',
    'date': 'fill',
    'language': 'fill',
    'isbn': 'fill',
    'asin': 'keep',
    'cover': 'fill',
}

DEFAULTS = {
    'backup': True,
    'subfolders': True,
    'auto_suggest': False,
    'auto_fetch_metadata': False,
    'auto_apply_metadata': False,
    'require_manual_approval': True,
    'use_additional_providers': True,
    'preserve_manual_edits': True,
    'skip_ambiguous': True,
    'lookup_strategy': 'preferred_fallback',  # 'first_useful', 'preferred_fallback', 'merge_all'
    'metadata_policies': copy.deepcopy(DEFAULT_METADATA_POLICIES),
    'cover_policy': 'fill',                   # 'keep', 'fill', 'suggest', 'replace'
    'providers': ['hardcover', 'openlibrary', 'googlebooks'],
    'enabled_providers': {'openlibrary': True, 'googlebooks': False, 'hardcover': False},
    'credential_mode': 'session',             # 'session', 'plaintext', 'pin', 'password'
    'credential_unlock': 'on_demand',         # 'on_demand', 'on_startup'
    'setup_wizard_seen': False,
    'filename_template': '{author} - {title}',
    'auto_rename_on_save': False,
    'rename_author_sep': ' & ',
    'rename_space_mode': 'keep',              # 'keep', 'underscore', 'hyphen'
    'rename_collision_policy': 'skip',        # 'skip', 'disambiguate', 'ask'
    'auto_next_after_save': False,
    'theme': 'system',                        # 'system', 'light', 'dark'
    'auto_select_parent_genres': False,
    'genre_display_mode': 'alphabetical',     # 'alphabetical', 'grouped'
    'title_sort_articles': {
        'en': ['The', 'A', 'An'],
        'sv': ['En', 'Ett', 'Den', 'Det', 'De'],
        'de': ['Der', 'Die', 'Das', 'Ein', 'Eine'],
        'fr': ['Le', 'La', 'Les', 'Un', 'Une', 'Des'],
        'es': ['El', 'La', 'Los', 'Las', 'Un', 'Una'],
    },
    'cleanup_profiles': {},
    'workflows': {},
    'content_cleanup_profiles': {},
    'audit_criteria': {
        'tags': True, 'author_sort': True, 'title_sort': False, 'isbn': False,
        'description': True, 'cover': True, 'publisher': False, 'date': False,
    },
    'keep': {},
    'last_dir': '',
    'last_file_dir': '',
    'last_folder_dir': '',
    'recent_dirs': [],
    'menu_hover_open': False,
    'epubcheck_jar': '',
    'java_path': '',
    'epubcheck_verified_jar': '',
    'epubcheck_verified_java': '',
    'epubcheck_verified_detail': '',
    'presets': {},
    'geometry': '1240x800',
    'window_maximized': False,
    'pane_sash': 0,
    'tree_col_widths': {'mod': 26, 'fmt': 46, 'title': 175, 'author': 125},
    'sort_col': None,
    'sort_rev': False,
    'cleanup_preview_mode': 'hover',
    'cleanup_geo_compact': '',
    'cleanup_geo_panel': '',
    'genre_height': 120,
    'desc_height': 5,
    'field_visibility': {},
    'show_change_indicators': True,
    'normalization_profile': 'standard',      # 'conservative', 'standard', 'advanced', 'custom'
    'normalization_custom_rules': [],
    'normalization_author_order': 'keep',     # 'keep', 'family', 'given'
    'normalization_use_genre_aliases': True,
}

_GEOM_RE = re.compile(r'^(\d{3,5})x(\d{3,5})(?:([+-]\d+)([+-]\d+))?$')
_BOOL_KEYS = {
    'backup', 'subfolders', 'auto_suggest', 'auto_fetch_metadata', 'auto_apply_metadata',
    'require_manual_approval', 'use_additional_providers', 'preserve_manual_edits',
    'skip_ambiguous', 'setup_wizard_seen', 'auto_rename_on_save', 'auto_next_after_save',
    'auto_select_parent_genres', 'window_maximized', 'sort_rev', 'menu_hover_open',
    'show_change_indicators', 'normalization_use_genre_aliases',
}
_ENUM_KEYS = {
    'theme': {'system', 'light', 'dark'},
    'lookup_strategy': {'first_useful', 'preferred_fallback', 'merge_all'},
    'cover_policy': {'keep', 'fill', 'suggest', 'replace'},
    'credential_mode': {'session', 'plaintext', 'pin', 'password'},
    'credential_unlock': {'on_demand', 'on_startup'},
    'rename_space_mode': {'keep', 'underscore', 'hyphen'},
    'rename_collision_policy': {'skip', 'disambiguate', 'ask'},
    'genre_display_mode': {'alphabetical', 'grouped'},
    'cleanup_preview_mode': {'hover', 'panel', 'disabled'},
    'normalization_profile': {'conservative', 'standard', 'advanced', 'custom'},
    'normalization_author_order': {'keep', 'family', 'given'},
}
_VALID_POLICIES = {'keep', 'fill', 'replace', 'suggest', 'merge'}
_KNOWN_PROVIDERS = {'openlibrary', 'googlebooks', 'hardcover'}


def validate_settings(raw):
    """Validate and sanitize a settings dict, replacing invalid individual fields with safe defaults."""
    s = copy.deepcopy(DEFAULTS)
    if not isinstance(raw, dict):
        return s
    for k in _BOOL_KEYS:
        if k in raw and isinstance(raw[k], bool):
            s[k] = raw[k]
    for k, allowed in _ENUM_KEYS.items():
        if k in raw and isinstance(raw[k], str) and raw[k] in allowed:
            s[k] = raw[k]
    for gk in ('geometry', 'cleanup_geo_compact', 'cleanup_geo_panel'):
        if isinstance(raw.get(gk), str):
            m = _GEOM_RE.match(raw[gk].strip())
            if m and int(m.group(1)) >= 300 and int(m.group(2)) >= 200:
                s[gk] = raw[gk].strip()
    if isinstance(raw.get('pane_sash'), int) and not isinstance(raw.get('pane_sash'), bool) and 0 <= raw['pane_sash'] <= 4000:
        s['pane_sash'] = raw['pane_sash']
    if isinstance(raw.get('genre_height'), int) and not isinstance(raw.get('genre_height'), bool) and 64 <= raw['genre_height'] <= 480:
        s['genre_height'] = raw['genre_height']
    if isinstance(raw.get('desc_height'), int) and not isinstance(raw.get('desc_height'), bool) and 3 <= raw['desc_height'] <= 24:
        s['desc_height'] = raw['desc_height']
    if isinstance(raw.get('field_visibility'), dict):
        fv = {}
        for fam, fmap in raw['field_visibility'].items():
            if fam in ('epub', 'pdf', 'fb2', 'comic') and isinstance(fmap, dict):
                fv[fam] = {str(fk): bool(v) for fk, v in fmap.items() if isinstance(fk, str) and isinstance(v, bool)}
        s['field_visibility'] = fv
    if raw.get('sort_col') in (None, 'mod', 'fmt', 'title', 'author'):
        s['sort_col'] = raw.get('sort_col')
    for sk in ('filename_template', 'rename_author_sep', 'last_dir', 'last_file_dir', 'last_folder_dir', 'epubcheck_jar', 'java_path'):
        if isinstance(raw.get(sk), str):
            if sk == 'filename_template' and not raw[sk].strip():
                continue
            s[sk] = raw[sk]
    # Retain EPUBCheck verified state ONLY when it matches the active configured pair.
    v_jar = raw.get('epubcheck_verified_jar')
    v_java = raw.get('epubcheck_verified_java')
    v_det = raw.get('epubcheck_verified_detail')
    if (
        isinstance(v_jar, str) and isinstance(v_java, str)
        and v_jar.strip() and v_java.strip()
        and v_jar.strip() == s['epubcheck_jar'].strip()
        and v_java.strip() == s['java_path'].strip()
    ):
        s['epubcheck_verified_jar'] = v_jar.strip()
        s['epubcheck_verified_java'] = v_java.strip()
        s['epubcheck_verified_detail'] = v_det if isinstance(v_det, str) else ''
    else:
        s['epubcheck_verified_jar'] = ''
        s['epubcheck_verified_java'] = ''
        s['epubcheck_verified_detail'] = ''
    if isinstance(raw.get('recent_dirs'), list):
        s['recent_dirs'] = [str(d) for d in raw['recent_dirs'] if isinstance(d, str) and d.strip()][:12]
    if isinstance(raw.get('normalization_custom_rules'), list):
        try:
            from metadata_normalizer.profiles import ADVANCED as _NORM_ALL_RULES
            allowed_rules = set(_NORM_ALL_RULES)
        except Exception:
            allowed_rules = None
        rules_clean = []
        for r_id in raw['normalization_custom_rules']:
            if isinstance(r_id, str) and r_id.strip() and (allowed_rules is None or r_id in allowed_rules):
                if r_id not in rules_clean:
                    rules_clean.append(r_id)
        s['normalization_custom_rules'] = rules_clean
    if isinstance(raw.get('providers'), list):
        provs = [p for p in raw['providers'] if isinstance(p, str) and p in _KNOWN_PROVIDERS]
        for p in DEFAULTS['providers']:
            if p not in provs:
                provs.append(p)
        s['providers'] = provs
    if isinstance(raw.get('enabled_providers'), dict):
        for p in _KNOWN_PROVIDERS:
            if isinstance(raw['enabled_providers'].get(p), bool):
                s['enabled_providers'][p] = raw['enabled_providers'][p]
    if isinstance(raw.get('metadata_policies'), dict):
        for fk, dv in DEFAULT_METADATA_POLICIES.items():
            v = raw['metadata_policies'].get(fk)
            if isinstance(v, str) and v in _VALID_POLICIES and (v != 'merge' or fk == 'tags'):
                s['metadata_policies'][fk] = v
    if isinstance(raw.get('keep'), dict):
        s['keep'] = {str(k): bool(v) for k, v in raw['keep'].items() if isinstance(k, str) and isinstance(v, bool)}
    if isinstance(raw.get('audit_criteria'), dict):
        for ak in DEFAULTS['audit_criteria']:
            if isinstance(raw['audit_criteria'].get(ak), bool):
                s['audit_criteria'][ak] = raw['audit_criteria'][ak]
    if isinstance(raw.get('tree_col_widths'), dict):
        for col in ('mod', 'fmt', 'title', 'author'):
            w = raw['tree_col_widths'].get(col)
            if isinstance(w, int) and not isinstance(w, bool) and 20 <= w <= 1200:
                s['tree_col_widths'][col] = w
    for dk in ('presets', 'cleanup_profiles', 'workflows', 'title_sort_articles', 'content_cleanup_profiles'):
        if isinstance(raw.get(dk), dict):
            s[dk] = copy.deepcopy(raw[dk])
    # Preserve legacy credential keys transiently so CredentialStore.migrate_legacy_settings() can migrate & strip them
    for lk in ('google_books_api_key', 'hardcover_api_token'):
        if isinstance(raw.get(lk), str) and raw[lk].strip():
            s[lk] = raw[lk]
    return s

_PORTABLE = False
_CONFIG_DIR_OVERRIDE = None
_CACHE_DIR_OVERRIDE = None


def app_base_dir():
    """Return directory alongside the running executable (outside .app on macOS) or source directory."""
    if getattr(sys, 'frozen', False):
        exe = Path(sys.executable).resolve()
        if sys.platform == 'darwin' and exe.parent.name == 'MacOS' and exe.parent.parent.name == 'Contents':
            return exe.parent.parent.parent.parent
        return exe.parent
    return Path(__file__).resolve().parent


def resource_base_dir():
    """Return directory containing bundled read-only assets/docs (PyInstaller _MEIPASS when frozen)."""
    meipass = getattr(sys, '_MEIPASS', None)
    if getattr(sys, 'frozen', False) and meipass:
        return Path(meipass).resolve()
    return Path(__file__).resolve().parent


def configure_paths(portable=None, config_dir_override=None, cache_dir_override=None):
    """Configure standard vs portable data/cache directories. Verifies writability in portable mode."""
    global _PORTABLE, _CONFIG_DIR_OVERRIDE, _CACHE_DIR_OVERRIDE
    if config_dir_override is not None:
        _PORTABLE = bool(portable)
        _CONFIG_DIR_OVERRIDE = Path(config_dir_override).resolve()
        _CACHE_DIR_OVERRIDE = Path(cache_dir_override).resolve() if cache_dir_override else (_CONFIG_DIR_OVERRIDE / 'cache')
        return
    base = app_base_dir()
    is_port = bool(portable) if portable is not None else (base / 'portable.flag').exists()
    if is_port:
        data_dir = base / 'data'
        try:
            data_dir.mkdir(parents=True, exist_ok=True)
            probe = data_dir / '.write_test'
            probe.write_text('ok', 'utf-8')
            probe.unlink()
        except OSError as e:
            raise EpubError(f'Portable data directory is not writable: {data_dir} ({e})') from e
        _PORTABLE = True
        _CONFIG_DIR_OVERRIDE = data_dir
        _CACHE_DIR_OVERRIDE = data_dir / 'cache'
    else:
        _PORTABLE = False
        _CONFIG_DIR_OVERRIDE = None
        _CACHE_DIR_OVERRIDE = None


def active_config_mode():
    return ('portable' if _PORTABLE else 'standard', config_dir())


def list_backups(target_path):
    """Discover backup files (.bak, .bak1, .pre-restore.bak...) beside target_path, newest first."""
    p = Path(target_path).resolve()
    if not p.parent.exists():
        return []
    prefix = p.name + '.'
    out = []
    try:
        for cand in p.parent.iterdir():
            if (not cand.is_symlink() and cand.is_file() and cand.name.startswith(prefix)
                    and re.fullmatch(r'(?:pre-restore\.)?bak[0-9]*', cand.name[len(prefix):])):
                st = cand.stat()
                out.append({'path': cand, 'name': cand.name, 'mtime': st.st_mtime, 'size': st.st_size})
    except OSError:
        return []
    out.sort(key=lambda x: x['mtime'], reverse=True)
    return out


def restore_backup(target_path, backup_path, validator=None, *, expected=None, return_result=False):
    """Restore only a byte-verified, normally openable file of the target subtype."""
    import documents
    target = Path(target_path).resolve()
    backup = tx.Snapshot.read(backup_path)
    source = expected or tx.Snapshot.read(target)
    if source.path != target or backup.path == target:
        raise EpubError('Unexpected restore path')
    plan = tx.Approval(source, 'restore', (('backup', backup.digest.hex()),))

    def write(tmp):
        backup.verify()
        shutil.copyfile(backup.path, tmp)
        backup.verify()

    def validate(tmp):
        try:
            if tx.Snapshot.read(tmp).digest != backup.digest:
                raise EpubError('Backup copy differs')
            documents.open_document(tmp)
            result = (validator(tmp) if validator else
                      documents.validate_document(tmp, structural_only=True))
            if not result.get('ok'):
                raise EpubError('; '.join(result.get('errors') or ['invalid document']))
        except Exception as exc:
            raise EpubError(f'Backup validation failed ({backup.path.name}): {exc}') from exc

    result = tx.commit(plan, write, validate, check=backup.verify,
                       backup_kind='.pre-restore.bak', suffix=documents.document_extension(target))
    return result if return_result else result.backup


def config_dir():
    if _CONFIG_DIR_OVERRIDE is not None:
        return _CONFIG_DIR_OVERRIDE
    if sys.platform == 'win32':
        roaming_base = Path(os.environ.get('APPDATA') or Path.home() / 'AppData' / 'Roaming')
        local_base = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')
        primary = local_base / CONFIG_DIR_NAME
        if primary.exists():
            return primary
        # Safe migration/preservation across roaming or legacy product directory names
        for name in (CONFIG_DIR_NAME,) + tuple(LEGACY_CONFIG_DIR_NAMES):
            for base in (local_base, roaming_base):
                cand = base / name
                try:
                    if (cand / 'settings.json').exists() or (cand / 'credentials.enc').exists() or (cand / 'genres.json').exists():
                        return cand
                except OSError:
                    pass
        return primary
    if sys.platform == 'darwin':
        base = Path.home() / 'Library' / 'Application Support'
    else:
        base = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    primary = base / CONFIG_DIR_NAME
    if not primary.exists():
        for name in LEGACY_CONFIG_DIR_NAMES:
            cand = base / name
            try:
                if (cand / 'settings.json').exists() or (cand / 'credentials.enc').exists():
                    return cand
            except OSError:
                pass
    return primary


def cache_dir():
    if _CACHE_DIR_OVERRIDE is not None:
        return _CACHE_DIR_OVERRIDE
    if sys.platform == 'win32':
        base = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')
        return base / CONFIG_DIR_NAME / 'Cache'
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Caches' / CONFIG_DIR_NAME
    return Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / CONFIG_DIR_NAME


def config_path():
    return config_dir() / 'settings.json'


class _FallbackSettings(dict):
    """Defaults from a failed read must never replace that file on exit."""

    def __init__(self, path):
        super().__init__(copy.deepcopy(DEFAULTS))
        self.unread_path = path.absolute()


def load_settings(path=None):
    p = Path(path or config_path())
    try:
        loaded = json.loads(p.read_text('utf-8'))
        if not isinstance(loaded, dict):
            raise ValueError('Expected settings object')
    except FileNotFoundError:
        return copy.deepcopy(DEFAULTS)
    except (OSError, ValueError) as e:
        _LOG.warning('Could not load settings from %s: %s (using defaults)', path or config_path(), e)
        return _FallbackSettings(p)
    return validate_settings(loaded)


def save_settings(s, path=None):
    p = Path(path or config_path())
    if isinstance(s, _FallbackSettings) and s.unread_path == p.absolute():
        _LOG.warning('Preserving unread settings at %s', p)
        return False
    tmp = None
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        # Never persist credential secrets into settings.json
        clean = {k: v for k, v in s.items() if k not in ('google_books_api_key', 'hardcover_api_token')}
        fd, tmp_name = tempfile.mkstemp(prefix='.settings-', suffix='.tmp', dir=str(p.parent))
        tmp = Path(tmp_name)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(clean, f, indent=2, ensure_ascii=False)
        os.replace(tmp, p)
        tmp = None
        return True
    except OSError as e:
        _LOG.warning('Could not save settings to %s: %s', p, e)
        return False
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
