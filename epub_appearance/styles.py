"""Token-based inspection. No selector execution or style reserialization."""

import re

import tinycss2 as css

from .accessibility import luminance, sample
from .inspect import Declaration, resolve
from .source import Refused, tick


def walk(tokens, depth=0):
    if depth > 20:
        raise Refused("CSS nesting limit")
    for t in tokens:
        yield t
        inner = getattr(t, "content", None) or getattr(t, "arguments", None)
        if inner:
            yield from walk(inner, depth + 1)


def balanced(s):
    # Reject EOF recovery by the tokenizer before considering edits.
    stack = []
    i = 0
    quote = ""
    while i < len(s):
        c = s[i]
        i += 1
        if c == "\\":
            if i >= len(s):
                return False
            i += 1
        elif quote:
            if c == quote:
                quote = ""
        elif c in ('"', "'"):
            quote = c
        elif c == "/" and s[i : i + 1] == "*":
            j = s.find("*/", i + 1)
            if j < 0:
                return False
            i = j + 2
        elif c in "([{":
            stack.append(c)
            if len(stack) > 20:
                raise Refused("CSS nesting limit")
        elif c in ")]}":
            if not stack or "([{".index(stack.pop()) != ")]}".index(c):
                return False
    return not stack and not quote


def inspect_css(r, files, path, s, base, context, first, *, cancel):
    if len(s) > 262144 or re.search(r"[0-9]{256}", s):
        raise Refused("CSS size or number limit")

    def note(code, detail, t=None, stop=False):
        r.note(code, path, detail, first + (t.source_line - 1 if t else 0), stop=stop)

    if not balanced(s) or "\x00" in s:
        note("css.syntax", "Unbalanced CSS", stop=True)
        return
    tokens = css.parse_component_value_list(s)
    for i, t in enumerate(walk(tokens)):
        if not i % 512:
            tick(cancel)
        if i >= 50000:
            raise Refused("Token limit")
        if t.type == "error":
            note("css.syntax", t.message, t, True)
            return
        if t.type == "url":
            resolve(path, t.value, files, r)
        if t.type == "function" and t.lower_name == "url":
            arg = [v for v in t.arguments if v.type not in ("whitespace", "comment")]
            if len(arg) == 1 and arg[0].type == "string":
                resolve(path, arg[0].value, files, r)
            else:
                note("ref.invalid", "Nonliteral URL", t, True)
    offsets = [0] + [m.end() for m in re.finditer(r"\r\n|[\r\n\f]", s)]

    def at(t):
        return offsets[t.source_line - 1] + t.source_column - 1

    # Character offsets to bytes in linear time.
    positions = [0]
    for c in s:
        positions.append(positions[-1] + len(c.encode()))
    seen = set()

    def declarations(parts, selector, conditional):
        previous = {}
        last = None
        ends = [at(t) + 1 for t in parts if t.type == "literal" and t.value == ";"]
        from bisect import bisect_right

        for d in css.parse_blocks_contents(
            parts, skip_comments=True, skip_whitespace=True
        ):
            if d.type != "declaration":
                note(
                    "css.syntax" if d.type == "error" else "css.nested",
                    "Malformed declaration or nested syntax",
                    d,
                    True,
                )
                continue
            key = d.lower_name
            v = css.serialize(d.value).strip()
            if len(v) > 4096 or len(r.declarations) >= 16000:
                raise Refused("Declaration budget")
            if any(
                t.type == "literal" and t.value in ("!", ":") for t in d.value
            ) and not key.startswith("--"):
                note("css.syntax", "Suspicious token in value", d, True)
            if (
                key == "color"
                and v.lower()
                not in (
                    "inherit",
                    "initial",
                    "revert",
                    "unset",
                    "currentcolor",
                    "transparent",
                )
                and not any(t.type == "function" for t in d.value)
            ):
                try:
                    luminance(v)
                except Refused:
                    note("css.value", "Unsupported or invalid color " + v, d, True)
            if not v:
                note("css.syntax", "Missing value", d, True)
            if key in (
                "writing-mode",
                "direction",
                "unicode-bidi",
                "-epub-writing-mode",
                "-webkit-writing-mode",
            ):
                note("css.direction", key, d, True)
            if (
                key
                in (
                    "position",
                    "transform",
                    "float",
                    "filter",
                    "mix-blend-mode",
                    "opacity",
                    "background-image",
                    "all",
                    "animation",
                )
                or "var(" in v
            ):
                note("css.risky", key, d)
            if key in ("height", "width", "min-width", "min-height") and re.search(
                r"\d(px|pt|cm|in)", v
            ):
                note("css.fixed", key + " " + v, d)
            if "color" in key or key == "background":
                note("css.color", selector + " " + v, d)
            if key.startswith("font"):
                note("css.font", selector + " " + v, d)
            if d.important:
                note("css.priority", selector + " " + key, d)
            pos = at(d)
            j = bisect_right(ends, pos)
            raw = s[pos : ends[j]] if j < len(ends) else ""
            if not raw:
                # The last semicolon is optional. Only accept an exact token round trip.
                literal = d.serialize().rstrip()
                tail = pos + len(literal)
                if s.startswith(literal, pos) and (
                    tail == len(s) or s[tail] in "} \t\n\r"
                ):
                    raw = literal
            dup = previous.get(key) == (v, d.important)
            adjacent = dup and key == last
            last = key
            if key in previous:
                note(
                    "css.duplicate" if dup else "css.conflict", selector + " " + key, d
                )
            previous[key] = (v, d.important)
            editable = bool(
                base >= 0
                and not conditional
                and raw
                and len(raw) <= 4096
                and "/*" not in raw
                and "\\" not in raw
                and selector in ("html", "body", "p", "inline p", "inline body")
                and not key.startswith("--")
            )
            r.declarations.append(
                Declaration(
                    path,
                    selector,
                    key,
                    v,
                    d.important,
                    context,
                    first + d.source_line - 1,
                    base + positions[pos] if base >= 0 else -1,
                    raw,
                    editable,
                    adjacent,
                    bool(conditional),
                )
            )

        if "color" in previous and "background-color" in previous:
            try:
                result = sample(
                    selector, previous["color"][0], previous["background-color"][0]
                )
            except Refused:
                result = None
            if result and result.warning:
                note(
                    "contrast.literal",
                    f"{selector} {result.ratio:.3f} {result.warning}. Same block only, computed colors unknown.",
                    d,
                )
        if "color" in previous and previous["color"][0].lower() == "transparent":
            note("contrast.transparent", selector, d)

    def rules(parts, depth):
        for rule in css.parse_stylesheet(
            parts, skip_comments=True, skip_whitespace=True
        ):
            if rule.type == "error":
                note("css.syntax", rule.message, rule, True)
                continue
            segments = [[]]
            for tok in rule.prelude:
                if tok.type == "literal" and tok.value == ",":
                    segments.append([])
                else:
                    segments[-1].append(tok)
            if len(segments) > 64:
                raise Refused("Selector complexity")
            total_tokens = sum(1 for _ in walk(rule.prelude))
            if total_tokens > 1024:
                raise Refused("Selector complexity")
            sel = css.serialize(rule.prelude).strip()
            if len(sel) > 4096:
                raise Refused("Selector length")
            for seg in segments:
                if sum(1 for _ in walk(seg)) > 128:
                    raise Refused("Selector complexity")
                if len(css.serialize(seg).strip()) > 512:
                    raise Refused("Selector length")
            if rule.type == "at-rule":
                kind = rule.lower_at_keyword
                if kind == "import":
                    for t in rule.prelude:
                        if t.type == "string":
                            resolve(path, t.value, files, r)
                    note(
                        "css.import",
                        "Indirect dependencies are review only",
                        rule,
                        True,
                    )
                elif (
                    kind in ("media", "supports", "layer", "container")
                    and rule.content is not None
                ):
                    note("css.conditional", kind + " " + sel, rule)
                    if "prefers-color-scheme" in sel.lower():
                        note("css.scheme", "Review competing scheme rules", rule)
                    rules(rule.content, depth + 1)
                elif kind in ("font-face", "page") and rule.content is not None:
                    declarations(rule.content, "@" + kind, True)
                elif kind == "namespace" and rule.content is None:
                    pass
                elif kind != "charset":
                    note("css.unknown", kind, rule, True)
                continue
            if sel in seen and not depth:
                note("css.repeated-rule", sel, rule)
            if not depth:
                seen.add(sel)
            if sel.count("#") >= 2 or sel.count(".") >= 4 or len(rule.prelude) > 32:
                note("css.specificity", sel, rule)
            if re.fullmatch(r"[.#][a-zA-Z_][\w-]*", sel) and sel[1:] not in (
                r.ids if sel[0] == "#" else r.classes
            ):
                note("css.possibly-unused", sel, rule)
            declarations(rule.content, sel, bool(depth))

    if context.startswith("inline"):
        declarations(tokens, context, False)
    else:
        rules(tokens, 0)
