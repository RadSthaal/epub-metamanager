"""Edition-specific package metadata and navigation declarations."""

import re
from datetime import datetime

from .xmlread import DC, OP


def language(value):
    # Conservative shape test. Allow grandfathered i- tags and private use.
    if len(value) > 255:
        return False
    pieces = value.lower().split("-")
    if not all(1 <= len(p) <= 8 and p.isascii() and p.isalnum() for p in pieces):
        return False
    first = pieces[0]
    if first == "x":
        return len(pieces) > 1
    if not first.isalpha() or (len(first) < 2 and first != "i"):
        return False
    if "x" in pieces:
        return pieces.index("x") < len(pieces) - 1
    return len(pieces[-1]) > 1


def date_ok(text, modified=False):
    if modified and not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", text
    ):
        return False
    if re.fullmatch("[0-9]{4}(-[0-9]{2})?", text):
        text += "-01" * (2 - text.count("-"))
    try:
        datetime.fromisoformat(text)
    except ValueError:
        return False
    return True


def check(r, root, book, byid):
    sections = root.find(OP + "metadata")
    for section in sections:
        for tag in ("title", "identifier", "language"):
            fields = section.find(DC + tag)
            if not fields or any(not f.text for f in fields):
                r.issue("metadata.required", f"Missing or empty dc:{tag}.", section)
        uid = root.get("unique-identifier")
        if not uid or not any(
            n.get("id") == uid and n.text for n in section.find(DC + "identifier")
        ):
            r.issue(
                "metadata.identifier",
                "unique-identifier must select a nonempty dc:identifier by ID.",
                root,
            )
        for n in section.find(DC + "language"):
            if n.text and not language(n.text):
                r.issue(
                    "metadata.language",
                    f"Malformed language tag {n.text}",
                    n,
                    spec="https://www.rfc-editor.org/rfc/rfc5646.html",
                    fix="Use a BCP 47 tag such as en-GB.",
                )
        for n in section.find(DC + "date"):
            if not date_ok(n.text):
                r.issue(
                    "metadata.date",
                    "Review publication date format or calendar value.",
                    n,
                    kind="advisory",
                )
        meta = section.find(OP + "meta")
        if book.version == "3.0":
            mods = [
                n
                for n in meta
                if n.get("property") == "dcterms:modified" and "refines" not in n.attrs
            ]
            if len(mods) != 1 or not date_ok(mods[0].text, True):
                r.issue(
                    "metadata.modified",
                    "Expected one publication modification time in UTC (YYYY-MM-DDThh:mm:ssZ).",
                    mods[0] if mods else section,
                )
        fields = {
            n.get("property") or n.get("name")
            for n in meta
            if n.text or n.get("content").strip()
        }
        absent = [
            key
            for key in (
                "schema:accessMode",
                "schema:accessibilityFeature",
                "schema:accessibilityHazard",
            )
            if key not in fields
        ]
        if absent:
            r.issue(
                "accessibility.metadata",
                "Discoverability fields not observed: " + ", ".join(absent),
                section,
                kind="advisory",
                severity="info",
                spec="https://www.w3.org/TR/epub-a11y-11/",
            )
        for n in meta:
            if n.get("name") == "cover" and n.get("content") in byid:
                book.retained.add(byid[n.get("content")].get("#path"))
    if book.version == "3.0":
        if len(book.nav) != 1:
            r.issue("navigation.count", "Declare exactly one local nav item.", root)
        for target in book.nav:
            if book.items[target] != "application/xhtml+xml":
                r.issue("navigation.media", "Navigation document must be XHTML.", root)
    for spine in root.find(OP + "spine"):
        toc = byid.get(spine.get("toc"))
        if (book.version == "2.0" or "toc" in spine.attrs) and (
            toc is None or toc.get("media-type") != "application/x-dtbncx+xml"
        ):
            r.issue(
                "navigation.ncx_item",
                "Spine toc must reference an NCX item.",
                spine,
            )
