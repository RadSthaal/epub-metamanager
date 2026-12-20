"""A bounded XML view. Retain direct text, element locations and children."""

import re
from dataclasses import dataclass, field
from xml.parsers import expat

OC = "urn:oasis:names:tc:opendocument:xmlns:container}"
OP = "http://www.idpf.org/2007/opf}"
DC = "http://purl.org/dc/elements/1.1/}"
XH = "http://www.w3.org/1999/xhtml}"
SVG = "http://www.w3.org/2000/svg}"
NC = "http://www.daisy.org/z3986/2005/ncx/}"
XML = "http://www.w3.org/XML/1998/namespace}"


@dataclass(slots=True, eq=False)
class Node:
    tag: str
    attrs: dict
    line: int
    column: int
    text: str = ""
    children: list = field(default_factory=list)

    def get(self, key, default=""):
        return self.attrs.get(key, default)

    def find(self, tag):
        return [c for c in self.children if c.tag == tag]


def parse(r, data):
    if data is None:
        r.out.complete = False
        r.issue(
            "limit.xml",
            "XML exceeds size budget or was already consumed.",
            kind="limitation",
        )
        return []
    # Do not let an encoding declaration select an arbitrary Python codec.
    prefix = data.removeprefix(b"\xef\xbb\xbf")
    utf16 = data.startswith((b"\xff\xfe", b"\xfe\xff", b"<\0", b"\0<", b"\0 ", b" \0"))
    if utf16:
        prefix = (
            data[:2048]
            .removeprefix(b"\xfe\xff")
            .removeprefix(b"\xff\xfe")
            .replace(b"\0", b"")
        )
    if prefix.startswith(b"<?xml"):
        end = prefix.find(b"?>", 0, 1024)
        if end < 0:
            r.stop("limit.prolog", "XML declaration exceeds budget or is incomplete.")
        encoding = re.search(rb"""encoding\s*=\s*["']([^"']*)""", prefix[:end])
        if encoding and encoding[1].lower() not in (b"utf-8", b"utf-16"):
            r.stop("xml.encoding", "Expected UTF-8 or UTF-16.", "violation")
        if encoding and (encoding[1].lower() == b"utf-16") != utf16:
            r.stop(
                "xml.encoding",
                "Byte encoding disagrees with XML declaration.",
                "violation",
            )
    p = expat.ParserCreate("UTF-16" if utf16 else "UTF-8", namespace_separator="}")
    nodes = []
    stack = []
    budget = 0
    attributes = 0

    def guard(*args):
        r.stop(
            "xml.declaration",
            "Entity declarations and internal DTD subsets are disabled.",
        )

    def namespace(prefix, uri):
        if uri and len(uri) > 256:
            r.stop("limit.namespace", "Namespace is too long.")

    def start(tag, attrs):
        nonlocal budget, attributes
        attributes += len(attrs)
        if len(nodes) % 512 == 0:
            r.tick()
        budget += len(tag) + sum(map(len, attrs))
        if (
            len(stack) >= r.lim.depth
            or len(nodes) >= r.lim.nodes
            or len(attrs) > 128
            or attributes > r.lim.nodes * 4
            or budget > r.lim.xml * 4
        ):
            r.stop("limit.structure", "XML nesting, name or element budget exceeded.")
        node = Node(tag, attrs, p.CurrentLineNumber, p.CurrentColumnNumber + 1)
        if stack:
            stack[-1][0].children.append(node)
        stack.append((node, []))
        nodes.append(node)

    def end(tag):
        node, chunks = stack.pop()
        node.text = "".join(chunks).strip()

    def chars(text):
        nonlocal budget
        budget += 16
        if budget > r.lim.xml * 4:
            r.stop("limit.structure", "XML event budget exceeded.")
        if stack:
            stack[-1][1].append(text)

    p.StartElementHandler = start
    p.EndElementHandler = end
    p.CharacterDataHandler = chars
    p.StartNamespaceDeclHandler = namespace
    p.StartDoctypeDeclHandler = lambda name, sys, pub, internal: (
        guard() if internal else None
    )
    p.EntityDeclHandler = guard
    p.ExternalEntityRefHandler = guard
    p.SkippedEntityHandler = guard
    p.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    try:
        p.Parse(data, True)
    except (expat.ExpatError, ValueError, LookupError, UnicodeError) as exc:
        r.out.complete = False
        r.issue(
            "xml.syntax",
            str(exc),
            Node("", {}, p.ErrorLineNumber, p.ErrorColumnNumber + 1),
            spec="https://www.w3.org/TR/xml/",
        )
        return []
    finally:
        # Break the callback -> parser cycle before processing the next member.
        p.StartElementHandler = None
    return nodes


def identifiers(r, nodes):
    ids = set()
    for node in nodes:
        for attr in ("id", XML + "id"):
            if attr not in node.attrs:
                continue
            val = node.get(attr)
            if not val or any(c.isspace() for c in val):
                r.issue("document.id", "Empty ID or whitespace in ID.", node)
            elif val in ids:
                r.issue("document.duplicate_id", f"Duplicate ID {val}", node)
            else:
                ids.add(val)
    return ids
