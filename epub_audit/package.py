from dataclasses import dataclass, field
from unicodedata import normalize

from . import metadata
from .archive import Archive
from .documents import Scan
from .structure import structure
from .urls import resolve
from .xmlread import OC, OP, identifiers, parse

CONTAINER = "META-INF/container.xml"
XHTML = "application/xhtml+xml"
NCX = "application/x-dtbncx+xml"
TYPES = {
    "xhtml": XHTML,
    "css": "text/css",
    "ncx": NCX,
    "png": "image/png",
    "jpeg": "image/jpeg",
    "jpg": "image/jpeg",
    "svg": "image/svg+xml",
    "gif": "image/gif",
}


@dataclass(slots=True)
class Book:
    path: str
    version: str
    items: dict = field(default_factory=dict)
    spine: set = field(default_factory=set)
    nav: set = field(default_factory=set)
    retained: set = field(default_factory=set)


def roots(r, z):
    r.path = CONTAINER
    if CONTAINER not in z.files:
        r.stop("container.missing", "Missing META-INF/container.xml.", "violation")
    nodes = parse(r, z.read(CONTAINER, r.lim.xml))
    if not nodes:
        return []
    root = nodes[0]
    if root.tag != OC + "container" or root.get("version") != "1.0":
        r.issue(
            "container.root",
            "Expected OCF container version 1.0 in the container namespace.",
            root,
        )
    groups = root.find(OC + "rootfiles")
    refs = [n for g in groups for n in g.find(OC + "rootfile")]
    if len(groups) != 1 or not refs:
        r.issue(
            "container.rootfiles",
            "Expected one rootfiles element with package declarations.",
            root,
        )
    if len(refs) > r.lim.roots:
        r.stop("limit.roots", "Too many rootfiles.")
    result = []
    for n in refs:
        if n.get("media-type") != "application/oebps-package+xml":
            r.issue("container.type", "Expected application/oebps-package+xml.", n)
        href = n.get("full-path")
        pair = resolve(r, "", href, n, local=True)
        if not pair or "#" in href or "?" in href:
            r.issue("container.path", "Expected a relative package path.", n)
            continue
        path = z.names.get(pair[0])
        if not path:
            r.issue("container.package_missing", f"Package does not exist: {href}", n)
        elif path in result:
            r.issue(
                "container.repeated",
                "Repeated package declaration.",
                n,
                kind="advisory",
            )
        else:
            result.append(path)
    return result


def package(r, z, path):
    nodes = parse(r, z.read(path, r.lim.xml))
    if not nodes:
        return None
    root = nodes[0]
    v = root.get("version")
    r.version = v[:32]
    r.out.versions[path] = r.version
    if root.tag != OP + "package":
        r.issue("package.namespace", "Expected package in the OPF namespace.", root)
        return None
    if v not in ("2.0", "3.0"):
        r.issue("package.version", "Expected package version 2.0 or 3.0.", root)
        r.out.complete = False
        return None
    structure(r, root, v)
    ids = identifiers(r, nodes)
    if v == "3.0":
        for node in nodes:
            value = node.get("refines")
            if value.startswith("#"):
                pair = resolve(r, path, value, node)
                if pair and pair[1] not in ids:
                    r.issue(
                        "metadata.refines",
                        "Unresolved local metadata refinement.",
                        node,
                    )

    book = Book(path, v)
    for tag in ("metadata", "manifest", "spine"):
        if len(root.find(OP + tag)) != 1:
            r.issue("package.section", f"Expected one {tag} element.", root)
    items = [n for m in root.find(OP + "manifest") for n in m.find(OP + "item")]
    if not items:
        r.issue("package.manifest", "Empty or absent manifest.", root)
    byid = {}
    fallbacks = {}
    for idx, n in enumerate(items):
        if idx % 256 == 0:
            r.tick()
        ident, href, kind = n.get("id"), n.get("href"), n.get("media-type")
        if not ident or not href or "/" not in kind or any(c.isspace() for c in kind):
            r.issue(
                "package.item", "Manifest item requires id, href and media type.", n
            )
        if ident:
            byid[ident] = n
        if n.get("fallback"):
            fallbacks[ident] = n.get("fallback")
        if "#" in href:
            r.issue("package.fragment", "Manifest URLs cannot contain fragments.", n)
        pair = resolve(r, path, href, n, local=v == "2.0")
        if not pair:
            if (
                v == "3.0"
                and href.lower().startswith(("http:", "https:", "//"))
                and kind
                in (XHTML, "text/css", "image/svg+xml", "image/png", "image/jpeg")
            ):
                r.issue(
                    "package.remote",
                    "Review remote manifest item. Check the scripting exception before assuming it can remain external.",
                    n,
                    kind="advisory",
                )
            continue
        target = z.names.get(pair[0], pair[0])
        if target == path or target == "mimetype" or target.startswith("META-INF/"):
            r.issue("package.reserved", "Reserved file in manifest.", n)
        if target in book.items:
            r.issue("package.duplicate_href", f"Repeated manifest path {target}", n)
        if target not in z.files:
            r.issue("package.missing", f"Missing manifest resource {target}", n)
        expected = TYPES.get(target.rpartition(".")[2].lower())
        if expected and expected != kind:
            r.issue(
                "package.media",
                f"Check declared {kind} against extension suggesting {expected}.",
                n,
                kind="advisory",
            )
        props = n.get("properties").split()
        if "nav" in props:
            book.nav.add(target)
        if "cover-image" in props:
            book.retained.add(target)
        book.items[target] = kind
        n.attrs["#path"] = target
    done = set()
    for ident in fallbacks:
        chain = set()
        current = ident
        while current in fallbacks and current not in done:
            if current in chain:
                r.issue(
                    "package.fallback_cycle",
                    "Circular manifest fallback.",
                    byid.get(current),
                )
                break
            chain.add(current)
            current = fallbacks[current]
        if current not in byid:
            r.issue("package.fallback", "Missing fallback target.", byid.get(ident))
        done.update(chain)
    for ident in fallbacks.values():
        if ident in byid:
            book.retained.add(byid[ident].get("#path"))
    for spine in root.find(OP + "spine"):
        refs = spine.find(OP + "itemref")
        if not refs or not any(n.get("linear", "yes") == "yes" for n in refs):
            r.issue("package.linear", "Spine requires a linear item.", spine)
        for ref in refs:
            item = byid.get(ref.get("idref"))
            if ref.get("linear", "yes") not in ("yes", "no"):
                r.issue("package.linear_value", "Expected yes or no.", ref)
            if item is None:
                r.issue("package.idref", f"Unknown spine idref {ref.get('idref')}", ref)
            else:
                book.spine.add(item.get("#path"))
                allowed = (
                    (XHTML, "image/svg+xml")
                    if v == "3.0"
                    else (XHTML, "application/x-dtbook+xml", "application/x-dtbook")
                )
                if item.get("media-type") not in allowed and not item.get("fallback"):
                    r.issue(
                        "package.spine_type",
                        "Non-content spine item without a fallback.",
                        ref,
                    )
    metadata.check(r, root, book, byid)
    return book


def inspect(r, stream):
    z = Archive(r, stream)
    z.names = {normalize("NFC", s): s for s in z.files if not s.endswith("/")}
    if "META-INF/encryption.xml" in z.files:
        r.issue(
            "archive.encryption_file",
            "Encryption metadata present. Obfuscated or protected bytes are not decoded.",
            kind="advisory",
            path="META-INF/encryption.xml",
        )
    books = []
    paths = roots(r, z)
    for i, path in enumerate(paths):
        r.tick("package", i, len(paths))
        r.version = None
        book = package(r, z, path)
        if book:
            books.append(book)
    r.version = None
    if not books or len(books) != len(paths):
        r.out.complete = False
    if len(set(r.out.versions.values())) > 1:
        r.issue("container.versions", "Rootfiles differ in version.", path=CONTAINER)
    Scan(r, z, books).resources()
    r.tick("done", len(z.files), len(z.files))
