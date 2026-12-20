"""Non-rendering observations. No image codecs or executable content."""

from .metadata import language
from .xmlread import SVG, XH, XML

A11Y = "https://www.w3.org/TR/epub-a11y-11/"


def content(r, nodes, kind):
    root = nodes[0]
    if kind == "image/svg+xml" and root.tag != SVG + "svg":
        r.issue("content.svg", "Expected a namespaced SVG root.", root)
    if kind == "application/xhtml+xml":
        if root.tag != XH + "html":
            r.issue("content.namespace", "Expected html in the XHTML namespace.", root)
            return
        heads = root.find(XH + "head")
        if len(heads) != 1 or len(root.find(XH + "body")) != 1:
            r.issue("content.structure", "Expected one head and one body.", root)
        elif not any(t.text for t in heads[0].find(XH + "title")):
            r.issue(
                "accessibility.title",
                "Review missing or empty document title.",
                heads[0],
                kind="advisory",
                spec=A11Y,
            )
        tag = root.get(XML + "lang") or root.get("lang")
        if not tag or not language(tag):
            r.issue(
                "accessibility.language",
                "Review missing or malformed document language.",
                root,
                kind="advisory",
                spec=A11Y,
            )
        elif root.get("lang", tag).lower() != tag.lower():
            r.issue(
                "accessibility.conflict",
                "Document language attributes disagree.",
                root,
                kind="advisory",
                spec=A11Y,
            )
    previous = 0
    active = False
    for n in nodes:
        if n.tag in (XH + "ul", XH + "ol"):
            for child in n.children:
                if child.tag not in (XH + "li", XH + "script", XH + "template"):
                    r.issue(
                        "content.list",
                        "List children must be list items or script-supporting elements.",
                        child,
                    )
        if n.tag == XH + "img":
            decorative = (
                n.get("role") in ("presentation", "none")
                or n.get("aria-hidden") == "true"
            )
            named = n.get("aria-label").strip() or n.get("aria-labelledby").strip()
            if "alt" not in n.attrs and not (decorative or named):
                r.issue(
                    "accessibility.alt",
                    "Image lacks alternative text.",
                    n,
                    kind="advisory",
                    spec=A11Y,
                    fix="Describe the information, or use empty alt for a decorative image.",
                )
            elif (
                not n.get("alt").strip()
                and not (decorative or named)
                and (
                    n.get("title").strip()
                    or n.get("role") in ("img", "doc-cover")
                    or n.get("alt")
                )
            ):
                r.issue(
                    "accessibility.empty_alt",
                    "Confirm that this image with blank alt is decorative.",
                    n,
                    kind="advisory",
                    spec=A11Y,
                )
        if n.tag.startswith(XH + "h") and n.tag[len(XH) :] in (
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
        ):
            level = int(n.tag[-1])
            if previous and level > previous + 1:
                r.issue(
                    "accessibility.heading",
                    f"Heading jumps from h{previous} to h{level}.",
                    n,
                    kind="advisory",
                    spec=A11Y,
                )
            previous = level
        if not active and (
            n.tag in (XH + "script", SVG + "script", XH + "iframe")
            or any(a.lower().startswith("on") and a.isalpha() for a in n.attrs)
        ):
            active = True
            r.issue(
                "content.active",
                "Review script, embedded frame or event handler. No code ran.",
                n,
                kind="advisory",
            )


def optimize(scan):
    r = scan.r
    digests = {}
    for name, m in scan.z.files.items():
        kind = scan.types.get(name)
        if not kind or not m.size:
            continue
        if m.digest in digests:
            r.issue(
                "resource.duplicate",
                f"Same byte digest as {digests[m.digest]}. Review references before consolidating.",
                path=name,
                kind="advisory",
                severity="info",
            )
        else:
            digests[m.digest] = name
        if kind.startswith("image/"):
            if m.size > r.lim.image_warning:
                r.issue(
                    "resource.large_image",
                    f"Image contains {m.size} bytes. Review size for the intended display.",
                    path=name,
                    kind="advisory",
                )
            for sig, fmt in [
                (b"\x89PNG\r\n\x1a\n", "png"),
                (b"\xff\xd8\xff", "jpeg"),
                (b"GIF87a", "gif"),
                (b"GIF89a", "gif"),
            ]:
                if m.prefix.startswith(sig) and kind != "image/" + fmt:
                    r.issue(
                        "resource.signature",
                        f"Header suggests {fmt}, declared {kind}.",
                        path=name,
                        kind="advisory",
                    )
        if (
            r.out.complete
            and name not in scan.used
            and kind not in ("application/x-dtbncx+xml", "application/smil+xml")
        ):
            r.issue(
                "resource.unused",
                "No static use observed. Check fallbacks, scripts and alternate uses before making changes.",
                path=name,
                kind="advisory",
                severity="info",
            )
