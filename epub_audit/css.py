"""Single-pass lexical review, not a CSS grammar or a cascade."""

import re
from dataclasses import dataclass


@dataclass(slots=True)
class At:
    line: int
    column: int


def luminance(value):
    rgb = value[1:]
    if len(rgb) == 3:
        rgb = "".join(c * 2 for c in rgb)

    def channel(i):
        s = int(rgb[i : i + 2], 16) / 255
        return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(0) + 0.7152 * channel(2) + 0.0722 * channel(4)


def colors(r, declarations, at):
    if not declarations:
        return
    r.issue(
        "appearance.colors",
        "Fixed text or background color may interfere with reader themes.",
        at,
        kind="advisory",
        severity="info",
    )
    if len(declarations) != 2:
        return
    values = dict(declarations)
    if set(values) != {"color", "background-color"} or not all(
        re.fullmatch(r"#[a-f0-9]{3}(?:[a-f0-9]{3})?", v) for v in values.values()
    ):
        return
    low, high = sorted(map(luminance, values.values()))
    ratio = (high + 0.05) / (low + 0.05)
    if ratio < 4.5:
        r.issue(
            "appearance.contrast",
            f"Declared pair has contrast {ratio:.2f} to 1. Review normal text in context.",
            at,
            kind="advisory",
            spec="https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html",
        )


def check(scan, text, origin=None, inline=False):
    r = scan.r
    scan.css_chars += len(text)
    if scan.css_chars > r.lim.css_total:
        r.stop("limit.css_total", "Combined CSS character budget exceeded.")
    if len(text) > r.lim.css:
        r.stop("limit.css", "Stylesheet exceeds size budget.")
    line = origin.line if origin else 1
    col = 1
    start = 0
    i = 0
    stack = []
    declarations = []
    complex_bg = False

    def warn(reason):
        r.issue(
            "css.syntax",
            reason,
            At(line, col),
            kind="advisory",
            spec="https://www.w3.org/TR/css-syntax-3/",
        )

    def url(value):
        if not value or "\\" in value or value.startswith("#"):
            return
        path = value.lower().partition("?")[0].partition("#")[0]
        role = (
            "font"
            if path.endswith((".ttf", ".otf", ".woff", ".woff2"))
            else "CSS resource"
        )
        scan.link(value, At(line, col), role)

    while i < len(text):
        if i % 4096 == 0:
            r.tick()
        c = text[i]
        j = i + 1
        if text.startswith("/*", i):
            close = text.find("*/", i + 2)
            if close < 0:
                return warn("Unclosed CSS comment.")
            j = close + 2
        elif c in "\"'":
            while j < len(text) and text[j] != c:
                if text[j] == "\\":
                    j += 1
                j += 1
            if j >= len(text):
                return warn("Unclosed CSS string.")
            if text[max(0, i - 24) : i].rstrip().lower().endswith("@import"):
                url(text[i + 1 : j])
            j += 1
        elif c == "\\":
            j += 1
        elif text[i : i + 4].lower() == "url(" and (
            i == 0 or not (text[i - 1].isalnum() or text[i - 1] in "_-")
        ):
            k = i + 4
            quote = None
            while k < len(text):
                a = text[k]
                if a == "\\":
                    k += 2
                    continue
                if quote:
                    if a == quote:
                        quote = None
                elif a in "\"'":
                    quote = a
                elif a == ")":
                    break
                k += 1
            if k >= len(text):
                return warn("Unclosed CSS URL.")
            value = text[i + 4 : k].strip()
            if value and value[0] in "\"'" and value[-1] == value[0]:
                value = value[1:-1]
            url(value)
            j = k + 1
        elif c in "{([":
            if len(stack) >= r.lim.depth:
                r.stop("limit.css_depth", "CSS nesting exceeds budget.")
            stack.append(c)
            if c == "{":
                declarations = []
                complex_bg = False
                start = j
        elif c in ";}])":
            if c != ";" and (
                not stack or stack.pop() != {"}": "{", ")": "(", "]": "["}[c]
            ):
                return warn("Mismatched CSS delimiters.")
            if c == "}" or (c == ";" and (not stack or stack[-1] == "{")):
                key, sep, value = text[start:i].strip().lower().partition(":")
                key = key.strip()
                value = value.strip().removesuffix("!important").strip()
                if key in (
                    "background",
                    "background-image",
                    "opacity",
                    "filter",
                    "mix-blend-mode",
                ):
                    complex_bg = True
                if (
                    key in ("color", "background-color")
                    and value
                    and not value.startswith(
                        ("var(", "inherit", "currentcolor", "unset", "transparent")
                    )
                    and len(declarations) < 3
                ):
                    declarations.append((key, value))
                if (
                    key
                    and not sep
                    and not key.startswith(("@", "/*"))
                    and (stack or c == "}" or inline)
                ):
                    warn("Possible missing colon in declaration.")
                if c == "}":
                    if not complex_bg:
                        colors(r, declarations, At(line, col))
                    declarations = []
                    complex_bg = False
                start = j
        block = text[i:j]
        breaks = block.count("\n")
        line += breaks
        col = len(block) - block.rfind("\n") if breaks else col + j - i
        i = j
    if stack:
        warn("Unclosed CSS delimiter.")
    if inline and not complex_bg:
        colors(r, declarations, At(line, col))
