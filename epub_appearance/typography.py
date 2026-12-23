import math
import re
from dataclasses import dataclass

from .source import Refused


@dataclass(frozen=True)
class Typography:
    family: str | None = None
    size: float | None = None
    line_height: float | None = None
    paragraph_gap: float | None = None
    indent: float | None = None
    align: str | None = None
    margin: float | None = None
    heading_size: float | None = None
    letter_spacing: float | None = None
    word_spacing: float | None = None
    hyphens: str | None = None

    def __post_init__(self):
        if self.family is not None and not re.fullmatch(
            r"[A-Za-z][A-Za-z0-9 -]{0,62}", self.family
        ):
            raise Refused("Invalid font family")
        if self.align not in (
            None,
            "start",
            "justify",
            "center",
            "left",
            "right",
        ) or self.hyphens not in (None, "none", "manual", "auto"):
            raise Refused("Unsupported typography")
        for x, lo, hi in [
            (self.size, 0.75, 2),
            (self.line_height, 1, 3),
            (self.paragraph_gap, 0, 3),
            (self.indent, 0, 4),
            (self.margin, 0, 3),
            (self.heading_size, 1, 4),
            (self.letter_spacing, 0, 0.2),
            (self.word_spacing, 0, 0.6),
        ]:
            if x is not None and (
                type(x) not in (float, int) or not math.isfinite(x) or not lo <= x <= hi
            ):
                raise Refused("Typography out of range")

    def css(self, force=False):
        rules = []

        def prop(selector, name, value, unit="em"):
            if value is None:
                return
            if type(value) in (float, int):
                value = f"{value:.5f}".rstrip("0").rstrip(".") + unit
            rules.append(
                f"{selector} {{ {name}: {value}"
                + (" !important" if force else "")
                + "; }"
            )

        family = self.family
        if family and family not in (
            "serif",
            "sans-serif",
            "monospace",
            "cursive",
            "fantasy",
        ):
            family = '"' + family + '", serif'
        prop("body", "font-family", family)
        prop("body", "font-size", self.size)
        prop("body", "margin", self.margin)
        prop("body > p", "line-height", self.line_height, "")
        prop("body > p", "margin-bottom", self.paragraph_gap)
        prop("body > p", "text-indent", self.indent)
        prop("body > p", "text-align", self.align)
        prop("body > p", "letter-spacing", self.letter_spacing)
        prop("body > p", "word-spacing", self.word_spacing)
        prop("body > p", "hyphens", self.hyphens)
        prop("h1", "font-size", self.heading_size)
        return "\n".join(rules)
