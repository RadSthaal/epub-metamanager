"""Editorial alternatives are opt-in. Never infer parts by splitting a display name."""

import re
from xml.parsers import expat

from .core import COMIC, EP, FB
from .genres import GENRES
from .values import NAMES, id_key, identifier, ids, isbn13, language_tag


def language(r, s):
    p = ("language",)
    key = s.strip().casefold()
    mapped = r.profile.mapping("languages").get(key, NAMES.get(key))
    if mapped:
        tag = language_tag(mapped)
        if tag:
            r.suggest(
                "language.name",
                p,
                s,
                tag,
                "Use the explicit language-name mapping.",
                "review",
            )
        else:
            r.note("language.invalid", p, "Mapping is not a supported tag.")
    else:
        tag = language_tag(s)
        if tag:
            r.suggest(
                "language.tag",
                p,
                s,
                tag,
                "Canonicalize supported identifier and subtag casing.",
            )
        else:
            r.note(
                "language.invalid",
                p,
                "Unknown, ambiguous or malformed language. Verify the source.",
                "ambiguous",
            )


def identifiers(r):
    seen = set()
    for path, scheme, s in ids(r.record):
        if r.fmt in COMIC or (path[0] != "isbn" and r.fmt not in EP):
            continue
        kind, val = identifier(scheme, s)
        if not kind:
            continue
        if not val:
            r.note(
                "identifier.invalid",
                path,
                "Check identifier syntax, scheme or check digit. Original retained.",
            )
            continue
        key = (kind, id_key(kind, val))
        if key in seen:
            r.note(
                "identifier.duplicate",
                path,
                "An equivalent identifier occurs elsewhere.",
            )
        seen.add(key)
        if kind == "isbn":
            r.suggest(
                "isbn.format",
                path,
                s,
                val,
                "Remove separators after checksum validation.",
            )
            if len(val) == 10 and scheme.casefold() == "isbn":
                r.suggest(
                    "isbn.convert",
                    path,
                    s,
                    isbn13(val),
                    "Convert a verified ISBN-10 using its ISBN-13 check digit.",
                    "review",
                    "Check the edition and identifier role.",
                )
        elif kind == "doi":
            r.suggest(
                "doi.format",
                path,
                s,
                val,
                "Remove DOI resolver or label, keeping suffix case.",
                "review",
            )
        else:
            r.suggest(
                "uuid.format",
                path,
                s,
                val,
                "Canonical UUID spelling, retaining the URN form if present.",
                "review",
                "Verify references and identity before changing the spelling.",
            )


def title(r, s, clean):
    if not s.strip():
        r.note("title.missing", ("title",), "Supply a verified title.")
        return
    sub = r.record.get("subtitle")
    v = clean(s)
    if (
        type(sub) == str
        and sub.strip()
        and v.casefold().endswith(clean(sub).casefold())
    ):
        r.note(
            "title.subtitle", ("title",), "The title may already contain the subtitle."
        )
    if re.search(
        r"\.(epub|pdf|fb2|cbz|cbt|mobi)$|[_]{2,}|^scan[-_ ]?[0-9]+$", v, re.IGNORECASE
    ):
        r.note(
            "title.filename",
            ("title",),
            "This resembles a file name. Check the original title.",
        )
    if r.fmt in EP and r.record.get("title_sort") in ("", None) and r.profile.articles:
        new = v
        for art in sorted(r.profile.articles, key=len, reverse=True):
            if v[: len(art) + 1].casefold() == art.casefold() + " ":
                new = v[len(art) + 1 :] + ", " + v[: len(art)]
                break
        r.suggest(
            "title.sort",
            ("title_sort",),
            r.record.get("title_sort"),
            new,
            "Generate a sort key using the chosen article list.",
            "review",
        )
    if re.fullmatch(r"[a-z]+(?: [a-z]+)*", s):
        r.suggest(
            "title.case",
            ("title",),
            s,
            s[0].upper() + s[1:],
            "Consider initial capitalization only.",
            "ambiguous",
            "Intentional lowercase styling is common.",
        )


def people(r, field, items, basic, clean):
    seen = set()
    for i, person in enumerate(items):
        info = person if type(person) == dict else {}
        s = info.get("name") if info else person
        path = (field, i, "name") if info else (field, i)
        if type(s) != str:
            continue
        key = clean(s).casefold()
        if key in seen:
            r.note(
                "author.duplicate",
                path,
                "Repeated display name. Check roles and identity before merging.",
                "ambiguous",
            )
        seen.add(key)
        basic(r, path, s)
        if info.get("kind") in ("organization", "group", "corporate"):
            continue
        alias = r.profile.mapping("author_aliases").get(key)
        if alias:
            r.suggest(
                "author.alias",
                path,
                s,
                alias,
                "User-supplied name mapping.",
                "ambiguous",
                "Confirm role and identity.",
            )
        if info.get("kind") != "person":
            continue
        initial = re.sub(r"(?<!\S)([A-Z])(?= )", r"\1.", s)
        r.suggest(
            "author.initials",
            path,
            s,
            initial,
            "Review single-letter initials.",
            "ambiguous",
            "Single letters may be complete names.",
        )
        given, family, suffix = (info.get(k, "") for k in ("given", "family", "suffix"))
        if (
            not all(type(v) == str for v in (given, family, suffix))
            or not given.strip()
            or not family.strip()
        ):
            continue
        forward = clean(given + " " + family + (" " + suffix if suffix else ""))
        reverse = clean(family + ", " + given + (" " + suffix if suffix else ""))
        if clean(s) not in (forward, reverse):
            continue
        if r.profile.order != "keep":
            r.suggest(
                "author.order",
                path,
                s,
                forward if r.profile.order == "given" else reverse,
                "Render the provided name parts in your chosen order.",
                "ambiguous",
                "Confirm local conventions and suffix placement.",
            )
        if (
            r.fmt in EP
            and field == "authors"
            and len(items) == 1
            and r.record.get("author_sort") in (None, "")
        ):
            r.suggest(
                "author.sort",
                ("author_sort",),
                r.record.get("author_sort"),
                reverse,
                "Use the supplied family name for sorting.",
                "review",
            )
    if field == "authors" and items and r.fmt in EP and not r.record.get("author_sort"):
        r.note(
            "author.missing_sort",
            ("author_sort",),
            "Author sort value is absent. Confirm the preferred order.",
        )


def tags(r, k, items, basic, clean):
    catalog = {s.casefold(): s for s in r.profile.catalog}
    aliases = r.profile.mapping("genre_aliases")
    groups = r.profile.mapping("hierarchy")
    seen = set()
    for i, s in enumerate(items):
        if type(s) != str:
            continue
        path = (k, i)
        key = clean(s).casefold()
        if key in seen:
            r.note(
                "genre.duplicate",
                path,
                "Duplicate after spacing and case comparison. No removal proposed.",
            )
        seen.add(key)
        if r.fmt in FB and k == "tags":
            if i == 0:
                r.note(
                    "genre.mixed",
                    (k,),
                    "Merged FictionBook tags cannot distinguish codes from keywords.",
                    "unsupported",
                )
            continue
        if k != "genres" or clean(s) in GENRES:
            basic(r, path, s)
        if k == "keywords":
            continue
        if k == "genres" and s not in GENRES:
            r.note("genre.code", path, "Check against published FictionBook codes.")
        for rule, target in (
            ("genre.alias", aliases.get(key, catalog.get(key))),
            ("genre.hierarchy", groups.get(key)),
        ):
            if not target or target == s:
                continue
            if (k == "genres" and target not in GENRES) or (
                catalog and target not in catalog.values()
            ):
                r.note(
                    "genre.constraint",
                    path,
                    "Mapping outside catalog or genre enumeration.",
                    "unsupported",
                )
            else:
                r.suggest(
                    rule,
                    path,
                    s,
                    target,
                    "Explicit genre or hierarchy mapping.",
                    "review",
                    "Confirm intentional custom tags and hierarchy.",
                )


def description(r, s):
    path = ("description",)
    lines = s.replace("\r\n", "\n").replace("\r", "\n")
    if re.search(r"<[!?/A-Za-z]", s):
        if "<!" in s or "<?" in s:
            r.note(
                "description.markup",
                path,
                "Declaration or special markup left unparsed.",
            )
            return
        chunks = []
        active = False
        parser = expat.ParserCreate("UTF-8")

        def boundary(tag, *args):
            nonlocal active
            if tag.lower() in ("style", "script", "iframe", "object"):
                active = True
            if tag.lower() in ("p", "div", "li", "br", "h1", "h2", "blockquote"):
                chunks.append("\n")

        parser.StartElementHandler = parser.EndElementHandler = boundary
        parser.CharacterDataHandler = chunks.append
        try:
            parser.Parse(("<root>" + s + "</root>").encode(), True)
        except expat.ExpatError:
            r.note(
                "description.markup",
                path,
                "Fragment is not XML-well-formed. It may still be legal HTML.",
            )
            return
        if active:
            r.note(
                "description.active",
                path,
                "Active or styled markup retained without rendering.",
            )
            return
        plain = re.sub(r"\n{3,}", "\n\n", "".join(chunks)).strip()
        if "<" not in plain:
            r.suggest(
                "description.plain",
                path,
                s,
                plain,
                "Consider a plain-text copy.",
                "review",
                "Removes markup, destinations and formatting.",
            )
        return
    r.suggest("description.lines", path, s, lines, "Normalize plain-text line endings.")
    compact = re.sub(r"\n{3,}", "\n\n", lines)
    if compact != lines:
        r.suggest(
            "description.blanks",
            path,
            s,
            compact,
            "Collapse excess blank lines.",
            "review",
            "Check poetry and intentional spacing.",
        )
