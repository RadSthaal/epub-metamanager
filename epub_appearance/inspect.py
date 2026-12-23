"""Inventory of a restricted EPUB subset. Offsets are raw UTF-8 bytes."""

import posixpath
import re
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit
from xml.parsers import expat

from .source import Refused, tick

X = "http://www.w3.org/1999/xhtml}"
OP = "http://www.idpf.org/2007/opf}"
OC = "urn:oasis:names:tc:opendocument:xmlns:container}"
XML = "http://www.w3.org/XML/1998/namespace}"


@dataclass(frozen=True)
class Finding:
    code: str
    path: str
    detail: str
    line: int = 0


@dataclass(frozen=True)
class Proposal:
    id: str
    rule: str
    path: str
    resource_sha256: str
    offset: int
    before: str
    after: str
    explanation: str
    risk: str
    warnings: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()


@dataclass(frozen=True)
class Declaration:
    path: str
    selector: str
    property: str
    value: str
    important: bool
    context: str
    line: int
    offset: int
    raw: str
    editable: bool
    duplicate: bool


@dataclass
class Page:
    head: int = -1
    protected: bool = False
    links: set = field(default_factory=set)
    snippet: str = ""


@dataclass
class Report:
    version: str = ""
    fixed: bool = False
    findings: list = field(default_factory=list)
    pages: dict = field(default_factory=dict)
    declarations: list = field(default_factory=list)
    blocked: bool = False
    shared_unknown: bool = False
    classes: set = field(default_factory=set, repr=False)
    ids: set = field(default_factory=set, repr=False)

    def note(self, code, path, detail, line=0, *, stop=False):
        self.blocked |= stop
        if len(self.findings) < 500:
            self.findings.append(Finding(code, path, detail[:220], line))
        elif len(self.findings) == 500:
            self.findings.append(
                Finding("limit.report", "", "Additional observations omitted")
            )


def resolve(path, href, files, r):
    try:
        if len(href) > 2048 or re.search(r"[\x00-\x1f\\]|%(?![\da-fA-F]{2})", href):
            raise ValueError
        u = urlsplit(href)
        if u.scheme or u.netloc or href.startswith("/"):
            r.note("ref.external", path, href, stop=True)
            return
        raw = unquote(u.path, errors="strict")
        if (
            re.search(r"%2f|%5c", u.path, re.I)
            or raw.startswith("/")
            or re.search(r"[\x00-\x1f\\]", raw)
        ):
            raise ValueError
        p = (
            posixpath.normpath(posixpath.join(posixpath.dirname(path), raw))
            if raw
            else path
        )
        if p in (".", "..", "") or p.startswith("../"):
            raise ValueError
    except ValueError:
        r.note("ref.invalid", path, href, stop=True)
        return
    if p not in files:
        r.note("ref.missing", path, p, stop=True)
    return p


def xml(data, cancel):
    if len(data) > 2 << 20:
        raise Refused("XML limit")
    p = expat.ParserCreate("UTF-8", namespace_separator="}")
    stack = []
    nodes = []
    budget = 0

    def reject(*args):
        raise Refused("Unsafe XML declaration")

    def start(tag, a):
        nonlocal budget
        budget += len(tag) + sum(map(len, a))
        if budget > 4000000 or len(stack) >= 80 or len(nodes) >= 40000 or len(a) > 96:
            raise Refused("XML structure limit")
        if not len(nodes) % 256:
            tick(cancel)
        node = [tag, a, p.CurrentByteIndex, None, [], p.CurrentLineNumber, len(stack)]
        stack.append(node)
        nodes.append(node)

    def end(tag):
        stack.pop()[3] = p.CurrentByteIndex

    def chars(t):
        nonlocal budget
        budget += 16
        if budget > 4000000:
            raise Refused("XML event limit")
        if stack:
            stack[-1][4].append(t)

    p.StartElementHandler = start
    p.EndElementHandler = end
    p.CharacterDataHandler = chars
    p.StartNamespaceDeclHandler = lambda pre, uri: (
        reject() if uri and len(uri) > 256 else None
    )
    p.ExternalEntityRefHandler = p.EntityDeclHandler = p.SkippedEntityHandler = reject
    p.StartDoctypeDeclHandler = lambda n, s, pub, internal: (
        reject() if internal else None
    )
    p.XmlDeclHandler = lambda ver, enc, stand: (
        reject() if enc and enc.lower() != "utf-8" else None
    )
    p.ProcessingInstructionHandler = reject
    p.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    try:
        data.decode("utf8")
        if b"\x00" in data:
            reject()
        p.Parse(data, True)
    except (ValueError, LookupError, expat.ExpatError) as e:
        raise Refused(f"Invalid XML: {e}") from e
    finally:
        p.StartElementHandler = p.EndElementHandler = None
    return nodes


def page_info(r, path, files, nav, cancel):
    data = files[path]
    nodes = xml(data, cancel)
    page = r.pages[path] = Page(protected=nav)
    if nodes[0][0] != X + "html":
        raise Refused("Expected XHTML")
    if any(
        n[0] == X + "meta" and n[1].get("name", "").lower() == "viewport" for n in nodes
    ):
        r.fixed = True
    styles = []
    bodies = 0
    for tag, a, start, end, ch, line, depth in nodes:
        local = tag.split("}")[-1]
        if any(len(v) > 8192 for v in a.values()):
            raise Refused("Attribute size limit")
        r.classes.update(a.get("class", "").split())
        if "id" in a:
            r.ids.add(a["id"])
        if len(r.classes) + len(r.ids) > 50000:
            raise Refused("Token index limit")
        if tag == X + "head" and depth == 1:
            if page.head != -1:
                raise Refused("Multiple heads")
            page.head = (
                end
                if data[end : end + 7] == b"</head>"
                and data[start : start + 6] == b"<head>"
                and data[nodes[0][2] :].startswith(b"<html ")
                and b'xmlns="http://www.w3.org/1999/xhtml"' in data[nodes[0][2] : start]
                else -2
            )
        if tag == X + "body" and depth == 1:
            bodies += 1
        if tag == X + "p" and not page.snippet:
            page.snippet = "".join(ch).strip()[:140]
        if (
            not tag.startswith(X)
            or local
            not in "html head title meta link style body p h1 h2 h3 h4 h5 h6 strong b i em a span sup sub br hr div section article img blockquote pre code".split()
            or any(
                k in a
                for k in (
                    "dir",
                    XML + "base",
                    "role",
                    "class",
                    "{http://www.idpf.org/2007/ops}type",
                    "http://www.idpf.org/2007/ops}type",
                )
            )
            or depth > 0
            and ("lang" in a or XML + "lang" in a)
            or re.search("[\u0590-\u08ff\u3000-\u9fff\uac00-\ud7af]", "".join(ch))
        ):
            page.protected = True
        if local in ("style", "link") and not tag.startswith(X):
            r.shared_unknown = True
        if local in ("script", "iframe", "object", "base") or any(
            k.lower().startswith("on") for k in a
        ):
            r.note("content.active", path, local, line, stop=True)
        if tag == X + "meta" and a.get("name", "").lower() == "viewport":
            page.protected = True
        if tag == X + "link" and "stylesheet" in a.get("rel", "").lower().split():
            link = resolve(path, a.get("href", ""), files, r)
            if link:
                if len(page.links) >= 96:
                    raise Refused("Linked stylesheet limit")
                page.links.add(link)
        if local in ("img", "image") and "src" in a:
            resolve(path, a["src"], files, r)
        if tag == X + "style":
            at = data.find(b">", start, end) + 1
            raw = data[at:end] if at else b""
            s = "".join(ch)
            exact = (
                raw == s.encode() and b"<" not in raw and b"&" not in raw and depth == 2
            )
            styles.append((path, s, at if exact else -1, "embedded", line))
            if not exact:
                page.protected = True
        if "style" in a:
            # Attribute offsets must be unambiguous. Never patch escaped XML.
            close = data.find(b">", start, min(end, start + 4096))
            attr = data[start:close] if close >= 0 else b""
            s = a["style"]
            at = -1
            if (
                tag in (X + "body", X + "p")
                and b"&" not in attr
                and b"<" not in attr[1:]
                and len(a) == 1
                and attr.count(b"style=") == 1
            ):
                for quote in (b'"', b"'"):
                    marker = b" style=" + quote + s.encode() + quote
                    if marker in attr:
                        at = start + attr.index(marker) + 8
            styles.append((path, s, at, "inline " + local, line))
    if page.head < 0 or bodies != 1:
        page.protected = True
    if page.protected:
        r.note(
            "page.protected",
            path,
            "Navigation, complex typography, markup or ambiguous head. Preserve this document.",
        )
    return styles


def analyze(book, *, cancel=None):
    from .styles import inspect_css

    tick(cancel)
    files = dict(book.members)
    r = Report()
    if len(files) != len(book.members):
        raise Refused("Duplicate resources")
    if any(p in files for p in ("META-INF/encryption.xml", "META-INF/signatures.xml")):
        r.note("package.protected", "", "Encrypted or signed package", stop=True)
    roots = [
        a.get("full-path", "")
        for tag, a, *_ in xml(files.get("META-INF/container.xml", b""), cancel)
        if tag == OC + "rootfile"
    ]
    if len(roots) != 1 or roots[0] not in files:
        raise Refused("Expected one package")
    opf = roots[0]
    nodes = xml(files[opf], cancel)
    r.version = nodes[0][1].get("version", "")
    if nodes[0][0] != OP + "package" or r.version not in ("2.0", "3.0"):
        raise Refused("Unsupported package")
    pending = []
    size = 0
    seen = set()
    sheets = set()
    for tag, a, _, __, ch, *rest in nodes:
        if (
            tag == OP + "meta"
            and (
                ("layout" in a.get("property", "") and "pre-paginated" in "".join(ch))
                or (
                    "fixed-layout" in a.get("name", "")
                    and a.get("content", "").lower() != "false"
                )
            )
            or "layout-pre-paginated" in a.get("properties", "")
        ):
            r.fixed = True
        if XML + "base" in a:
            r.note("package.base", opf, "Ambiguous XML base", stop=True)
        if tag != OP + "item":
            continue
        path = resolve(opf, a.get("href", ""), files, r)
        if path not in files:
            continue
        if path in seen:
            raise Refused("Duplicate manifest resource")
        seen.add(path)
        typ = a.get("media-type")
        if typ in ("application/xhtml+xml", "text/css"):
            size += len(files[path])
            if size > 12 << 20 or len(r.pages) >= 512:
                raise Refused("Document set limit")
            if typ == "text/css":
                if len(files[path]) > 262144:
                    raise Refused("CSS byte limit")
                sheets.add(path)
                try:
                    css = files[path].decode("utf8")
                except UnicodeError as exc:
                    raise Refused("Expected UTF-8 CSS") from exc
                pending.append((path, css, 0, "external", 1))
            else:
                pending.extend(
                    page_info(
                        r, path, files, "nav" in a.get("properties", "").split(), cancel
                    )
                )
            if len(pending) > 4096:
                raise Refused("Sheet count limit")
        elif typ == "image/svg+xml":
            r.shared_unknown = True
            r.note("svg.preserve", path, "Independent SVG may reference shared CSS")
    if (
        r.fixed
        or "META-INF/com.apple.ibooks.display-options.xml" in files
        or "META-INF/com.kobobooks.display-options.xml" in files
    ):
        r.fixed = True
        r.note("layout.fixed", opf, "Fixed layout or vendor display options", stop=True)
    for path, page in r.pages.items():
        if page.links - sheets:
            r.note("css.unlisted", path, "Missing or unlisted stylesheet", stop=True)
    if any(
        path.lower().endswith((".svg", ".xhtml", ".html", ".htm"))
        and path not in r.pages
        for path in files
    ):
        r.shared_unknown = True
    if not r.pages:
        r.note("package.no-pages", opf, "No XHTML", stop=True)
    for args in pending:
        tick(cancel)
        inspect_css(r, files, *args, cancel=cancel)
    from .accessibility import observe

    observe(r)
    return r
