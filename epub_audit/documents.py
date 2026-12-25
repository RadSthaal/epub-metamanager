"""Index local documents once. Resolve cross-document anchors after scanning."""

from dataclasses import dataclass

from . import css, review
from .urls import resolve
from .xmlread import NC, SVG, XH, XML, identifiers, parse

EPUB_TYPE = "http://www.idpf.org/2007/ops}type"
XLINK = "http://www.w3.org/1999/xlink}href"
DOCS = {
    "application/xhtml+xml",
    "application/x-dtbncx+xml",
    "image/svg+xml",
    "application/smil+xml",
}


@dataclass(frozen=True, slots=True)
class Location:
    line: int
    column: int


def navigation(r, nodes, is_nav, is_ncx):
    toc_links = set()
    if is_ncx:
        maps = nodes[0].find(NC + "navMap")
        if (
            nodes[0].tag != NC + "ncx"
            or len(maps) != 1
            or not maps[0].find(NC + "navPoint")
        ):
            r.issue(
                "navigation.ncx_map",
                "Expected NCX with one populated navMap.",
                nodes[0],
            )
        for n in nodes:
            if n.tag != NC + "navPoint":
                continue
            if not any(
                t.text
                for label in n.find(NC + "navLabel")
                for t in label.find(NC + "text")
            ):
                r.issue(
                    "navigation.ncx_label", "NCX navigation point lacks label text.", n
                )
            if not any(c.get("src") for c in n.find(NC + "content")):
                r.issue("navigation.ncx_src", "NCX navigation point lacks a target.", n)
    if is_nav:
        tocs = [
            n
            for n in nodes
            if n.tag == XH + "nav" and "toc" in n.get(EPUB_TYPE).split()
        ]
        if len(tocs) != 1:
            r.issue(
                "navigation.toc",
                "Expected exactly one nav with epub:type toc.",
                nodes[0],
            )
        named = set()
        for n in reversed(nodes):
            if (
                n.text
                or n.get("alt").strip()
                or n.get("aria-label").strip()
                or n.get("aria-labelledby")
                or any(c in named for c in n.children)
            ):
                named.add(n)
        for toc in tocs:
            lists = toc.find(XH + "ol")
            if len(lists) != 1 or not lists[0].find(XH + "li"):
                r.issue(
                    "navigation.list",
                    "The table of contents needs one populated ordered list.",
                    toc,
                )
            todo = list(lists)
            while todo:
                if len(todo) % 256 == 0:
                    r.tick()
                child = todo.pop()
                if child.tag == XH + "a":
                    toc_links.add(child)
                    if child not in named:
                        r.issue(
                            "navigation.label",
                            "Review navigation link without an accessible label.",
                            child,
                            kind="advisory",
                        )
                    if not child.get("href"):
                        r.issue(
                            "navigation.href",
                            "Missing table of contents link target.",
                            child,
                        )
                if child.tag == XH + "li" and not (
                    child.find(XH + "a")
                    or (child.find(XH + "span") and child.find(XH + "ol"))
                ):
                    r.issue(
                        "navigation.entry",
                        "Expected a link or group label and nested list.",
                        child,
                    )
                todo.extend(child.children)
    return toc_links


class Scan:
    def __init__(self, r, z, books):
        self.r, self.z = r, z
        self.css_chars = 0
        self.types = {}
        self.nav = set()
        self.spine = set()
        self.used = set()
        self.ids = {}
        self.pending = []
        self.anchor_count = self.count = self.characters = 0
        for book in books:
            self.types.update(book.items)
            self.nav.update(book.nav)
            self.spine.update(book.spine)
            self.used.update(book.spine | book.nav | book.retained)
        self.version = (
            books[0].version
            if books and all(b.version == books[0].version for b in books)
            else None
        )

    def link(self, href, n, role="link"):
        r = self.r
        self.count += 1
        if self.count > r.lim.references:
            r.stop("limit.references", "Too many references.")
        pair = resolve(r, r.path, href, n, local=role == "toc")
        if not pair:
            return
        target, frag = pair
        actual = self.z.names.get(target)
        if not actual:
            r.issue("reference.missing", f"Missing {role} target {target}", n)
            return
        if actual != r.path:
            self.used.add(actual)
        if role == "toc" and actual not in self.spine:
            r.issue(
                "navigation.spine", "Table of contents target is outside the spine.", n
            )
        if actual not in self.types and (
            role != "link" or actual.lower().endswith((".xhtml", ".svg"))
        ):
            r.issue("reference.unlisted", f"Resource absent from manifest: {actual}", n)
        if (
            role == "stylesheet"
            and actual in self.types
            and self.types[actual] != "text/css"
        ):
            if self.types[actual] == "application/vnd.adobe-page-template+xml":
                r.issue(
                    "reference.page_template",
                    "Legacy Adobe Page Template (XPGT) linked as stylesheet; valid legacy extension, not a CSS stylesheet.",
                    n,
                    kind="advisory",
                    severity="info",
                )
            else:
                r.issue(
                    "reference.stylesheet",
                    "Stylesheet target is not declared as text/css.",
                    n,
                    kind="advisory",
                )
        if (
            role == "image"
            and actual in self.types
            and not self.types[actual].startswith("image/")
        ):
            r.issue(
                "reference.image",
                "Image target is not declared as an image.",
                n,
                kind="advisory",
            )
        if (
            frag
            and actual in self.types
            and self.types[actual] == "image/svg+xml"
            and frag.startswith(("t=", "xywh="))
        ):
            return
        if frag and not frag.startswith(("epubcfi(", "svgView(", ":~:text=")):
            self.characters += len(frag)
            self.pending.append((r.path, Location(n.line, n.column), actual, frag))
        self.budget()

    def budget(self):
        if self.characters > 8 << 20 or self.anchor_count > self.r.lim.anchors:
            self.r.stop("limit.index", "Anchor index budget exceeded.")

    def document(self, name, data):
        r = self.r
        nodes = parse(r, data)
        if not nodes:
            return
        ids = identifiers(r, nodes)
        if self.types[name] == "application/xhtml+xml":
            ids.update(
                n.get("name") for n in nodes if n.tag == XH + "a" and n.get("name")
            )
        self.ids[name] = ids
        self.anchor_count += len(ids)
        self.characters += sum(map(len, ids))
        self.budget()
        kind = self.types[name]
        review.content(r, nodes, kind)
        toc_links = navigation(
            r, nodes, name in self.nav, kind == "application/x-dtbncx+xml"
        )
        if any(n.tag == XH + "base" or XML + "base" in n.attrs for n in nodes):
            r.out.complete = False
            r.issue(
                "reference.base",
                "Base override present. Relative references skipped in this document.",
                kind="limitation",
            )
            return
        for i, n in enumerate(nodes):
            if i % 512 == 0:
                r.tick()
            if n.tag in (XH + "style", SVG + "style"):
                css.check(self, n.text, n)
            if n.get("style"):
                css.check(self, n.get("style") + ";", n, inline=True)
            for attr in ("href", "src", "poster", XLINK, "data"):
                if attr not in n.attrs or (attr == "data" and n.tag != XH + "object"):
                    continue
                role = "link"
                if n.tag in (XH + "img", SVG + "image") or attr == "poster":
                    role = "image"
                elif (
                    n.tag == XH + "link"
                    and "stylesheet" in n.get("rel").lower().split()
                ):
                    role = "stylesheet"
                elif attr in ("src", "data") or n.tag == SVG + "use":
                    role = "resource"
                if n in toc_links and attr == "href":
                    role = "toc"
                self.link(n.get(attr), n, role)

    def resources(self):
        r, z = self.r, self.z
        r.version = self.version
        for i, (name, m) in enumerate(z.files.items()):
            r.tick("resources", i, len(z.files))
            if m.digest:
                continue
            kind = self.types.get(name)
            if kind in DOCS:
                self.document(name, z.read(name, r.lim.xml))
            elif kind == "text/css":
                data = z.read(name, r.lim.css)
                if data is None:
                    r.stop("limit.css", "Stylesheet exceeds size budget.")
                try:
                    text = data.decode("utf-8-sig")
                except UnicodeDecodeError:
                    r.out.complete = False
                    r.issue(
                        "css.encoding",
                        "Cannot inspect non-UTF-8 CSS.",
                        kind="limitation",
                    )
                    continue
                css.check(self, text)
            else:
                z.read(name)
        for i, (source, at, target, frag) in enumerate(self.pending):
            if i % 512 == 0:
                r.tick()
            if (
                frag.lower() == "top"
                and self.types.get(target) == "application/xhtml+xml"
            ):
                continue
            if target in self.ids and frag not in self.ids[target]:
                r.issue(
                    "reference.fragment",
                    f"Missing anchor {frag} in {target}",
                    at,
                    path=source,
                )
        r.path = None
        review.optimize(self)
