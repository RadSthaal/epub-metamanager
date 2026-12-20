import re
import unicodedata
from datetime import date

from . import editorial
from .core import CAPS, COMIC, FB


def clean(value):
    return unicodedata.normalize("NFC", re.sub(r"[ \t]+", " ", value.strip(" \t")))


def basic(r, path, s):
    if not s.strip():
        r.note("text.empty", path, "Blank value retained for review.")
        return
    if "\n" in s or "\r" in s:
        return
    if any(unicodedata.category(c) == "Cc" and c != "\t" for c in s):
        r.note("text.control", path, "Unexpected control characters.")
    if path[0] in ("title", "series", "publisher"):
        punct = r.profile.mapping("punctuation")
        if punct:
            r.suggest(
                "text.punctuation",
                path,
                s,
                s.translate(str.maketrans(punct)),
                "Apply chosen punctuation mapping.",
                "review",
                "Check the original typography.",
            )
    t = clean(s)
    r.suggest(
        "text.clean",
        path,
        s,
        t,
        "Trim horizontal padding, collapse ASCII spaces and use NFC.",
    )
    if any(unicodedata.category(c) == "Cc" and c != "\t" for c in s):
        r.suggest(
            "text.controls",
            path,
            s,
            clean("".join(" " if unicodedata.category(c) == "Cc" else c for c in s)),
            "Replace control characters with spaces.",
            "review",
        )


def calendar(r, path, s):
    m = re.fullmatch(
        r"([0-9]{4})(?:([-/.])([0-9]{1,2})(?:\2([0-9]{1,2}))?)?", s.strip()
    )
    if not m:
        r.note(
            "date.uncertain", path, "Unrecognized date order or precision.", "ambiguous"
        )
        return
    y, _, mo, day = m.groups()
    try:
        date(int(y), int(mo or 1), int(day or 1))
    except ValueError:
        r.note("date.invalid", path, "Calendar date is invalid.")
        return
    if r.fmt == "pdf" and not day:
        r.note(
            "date.precision",
            path,
            "Host PDF writer can fill missing date components.",
            "unsupported",
        )
        return
    r.suggest(
        "date.iso",
        path,
        s,
        y + ("-" + mo.zfill(2) if mo else "") + ("-" + day.zfill(2) if day else ""),
        "Use ISO order without increasing precision.",
    )


def number(r, path, s):
    v = s.strip()
    if not re.fullmatch(r"[+-]?[0-9]{1,100}(?:\.[0-9]{1,100})?", v):
        r.note(
            "series.invalid",
            path,
            "Non-numeric position retained. Issue labels may be intentional.",
        )
        return
    if r.fmt in FB and "." in v:
        r.note(
            "series.integer",
            path,
            "FictionBook sequence number must be integral.",
            "unsupported",
        )
        return
    a, _, b = v.lstrip("+-").partition(".")
    value = (a.lstrip("0") or "0") + ("." + b if b else "")
    if v.startswith("-"):
        value = "-" + value
    r.suggest(
        "series.number",
        path,
        s,
        value,
        "Remove redundant integer padding and preserve fractional digits.",
        "review" if r.fmt in COMIC else "low",
    )


KNOWN = frozenset().union(*CAPS.values())


def scan(r):
    if not r.record.get("title"):
        r.note("title.missing", ("title",), "Supply a verified title.")
    for k in sorted(r.record):
        s = r.record[k]
        path = (k,)
        if k not in CAPS[r.fmt]:
            if k in KNOWN:
                r.note(
                    "record.unsupported",
                    path,
                    "Not writable in this format.",
                    "unsupported",
                )
            continue
        if type(s) == list:
            if k in ("authors", "contributors", "translators"):
                editorial.people(r, k, s, basic, clean)
            elif k in ("tags", "genres", "keywords"):
                editorial.tags(r, k, s, basic, clean)
            elif k == "publisher" and len(
                {clean(x).casefold() for x in s if type(x) == str}
            ) < sum(type(x) == str for x in s):
                r.note(
                    "publisher.duplicate",
                    path,
                    "Potential repeated publisher in structured list.",
                )
            continue
        if type(s) != str:
            continue
        if k == "date":
            calendar(r, path, s)
        elif k == "series_index":
            number(r, path, s)
        elif k == "language":
            editorial.language(r, s)
        elif k == "description":
            editorial.description(r, s)
        elif k == "format" and r.fmt in COMIC:
            if (
                re.fullmatch(r"[+-]?[0-9]{1,10}", s.strip())
                and -2147483648 <= int(s) <= 2147483647
            ):
                r.suggest(
                    "series.volume",
                    path,
                    s,
                    str(int(s)),
                    "Normalize the ComicInfo Volume integer.",
                    "review",
                )
            else:
                r.note(
                    "series.invalid",
                    path,
                    "ComicInfo Volume must fit a signed 32-bit integer.",
                    "unsupported",
                )
        elif k in {
            "title",
            "publisher",
            "series",
            "author_sort",
            "title_sort",
            "rights",
        }:
            basic(r, path, s)
            if k == "title" and s:
                editorial.title(r, s, clean)
            elif k == "publisher":
                target = r.profile.mapping("publisher_aliases").get(clean(s).casefold())
                if target:
                    r.suggest(
                        "publisher.alias",
                        path,
                        s,
                        target,
                        "Explicit publisher mapping.",
                        "review",
                        "Check imprint and publisher identity.",
                    )
    editorial.identifiers(r)
