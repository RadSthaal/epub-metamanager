"""Appearance, intent and reading system are independent."""

import re
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from .source import Refused
from .typography import Typography


class Mode(StrEnum):
    PREVIEW = "preview"
    READER = "reader"
    ADAPTIVE = "adaptive"
    FORCED = "forced"


@dataclass(frozen=True)
class Palette:
    background: str
    text: str
    heading: str
    link: str
    visited: str
    quote: str
    code: str
    border: str

    def __post_init__(self):
        if not all(re.fullmatch("#[0-9a-fA-F]{6}", s) for s in vars(self).values()):
            raise Refused("Use opaque #RRGGBB colors")


def palette(s):
    return Palette(*("#" + x for x in s.split()))


THEMES = MappingProxyType(
    {
        "original": None,
        "light": palette("ffffff 202124 14243a 004aa8 652990 324761 243044 637082"),
        "dark": palette("181a1d eceef0 ffffff 8dcaff e4afff c1d1e5 d4e1f1 9ba8b5"),
        "amoled-black": palette(
            "000000 ffffff ffffff 83cfff ecb3ff d9e8ff e6e6e6 969696"
        ),
        "sepia": palette("faf0d9 392a18 4d290b 254978 67355e 50412a 3e3122 806748"),
        "nord-dark": palette("2e3440 eceff4 f0f4fa 8fdbef ebbeea d8dee9 e5e9f0 9daec3"),
        "high-contrast": palette(
            "ffffff 000000 000000 00167e 450054 111111 000000 000000"
        ),
    }
)


@dataclass(frozen=True)
class Profile:
    name: str = "universal"
    display: str = "desktop"
    advice: str = "Prefer reader control. Check publisher overrides and fallback."
    evidence: str = "inferred"

    def __post_init__(self):
        if self.display not in ("mono", "color", "desktop") or self.evidence not in (
            "documented",
            "inferred",
            "unknown",
            "experimentally verified",
        ):
            raise Refused("Invalid profile")


PROFILES = MappingProxyType(
    {
        p.name: p
        for p in (
            Profile(),
            Profile("reader", advice="Disable publisher styles where available."),
            Profile("pocketbook", "mono", "Check native dark mode separately."),
            Profile(
                "kobo",
                "mono",
                "Test standard EPUB and KEPUB separately. Avoid forced backgrounds.",
            ),
            Profile("kepub", "mono", "Use a separate Kobo WebKit test copy."),
            Profile(
                "kindle",
                "mono",
                "Keep body defaults for conversion. Persistent themes disabled.",
            ),
            Profile("mono", "mono", "Check link underlines and grayscale separation."),
            Profile("color", "color", "Check muted colors, small type and patterns."),
            Profile("desktop", advice="Compare system preference with app theme."),
            Profile("koreader", "mono", "Check night mode and embedded style toggles."),
            Profile("boox", "mono", "Record NeoReader version and refresh settings."),
            Profile(
                "apple-books",
                advice="Check system preference and Books theme independently.",
            ),
            Profile("thorium", advice="Compare publisher and custom settings."),
            Profile("calibre", advice="Compare custom CSS on and off."),
        )
    }
)


@dataclass(frozen=True)
class Controls:
    colors: bool = True
    typography: bool = False
    spacing: bool = False
    margins: bool = False
    priorities: bool = False
    duplicates: bool = False

    def __post_init__(self):
        if not all(type(v) is bool for v in vars(self).values()):
            raise Refused("Controls must be boolean")


@dataclass(frozen=True)
class Config:
    mode: Mode = Mode.READER
    theme: str | Palette = "light"
    dark: str | Palette = "dark"
    profile: Profile = PROFILES["universal"]
    controls: Controls = Controls()
    typography: Typography = Typography()

    def __post_init__(self):
        if not isinstance(self.mode, Mode):
            raise Refused("Expected Mode enum")
        if (
            not isinstance(self.controls, Controls)
            or not isinstance(self.typography, Typography)
            or not isinstance(self.profile, Profile)
        ):
            raise Refused("Invalid config type")
        if self.mode == Mode.READER and self.typography != Typography():
            raise Refused("Use controls to release reader typography")
        resolve_theme(self.theme)
        resolve_theme(self.dark)
        if self.mode in (Mode.FORCED, Mode.ADAPTIVE) and self.theme == "original":
            raise Refused("Use restore for the original document")
        if self.mode == Mode.ADAPTIVE and self.dark == "original":
            raise Refused("Select a dark palette")


def resolve_theme(value):
    if isinstance(value, Palette):
        return value
    if value not in THEMES:
        raise Refused("Unknown theme")
    return THEMES[value]


def stylesheet(c):
    def group(theme):
        p = resolve_theme(theme)
        if not p:
            return ""
        priority = " !important" if c.mode == Mode.FORCED else ""

        def rule(sel, **attrs):
            return (
                sel
                + " { "
                + " ".join(
                    k.replace("_", "-") + ": " + v + priority + ";"
                    for k, v in attrs.items()
                )
                + " }"
            )

        return "\n".join(
            [
                rule("html, body", color=p.text, background_color=p.background),
                rule("body p", color=p.text),
                rule("h1, h2, h3, h4, h5, h6", color=p.heading),
                rule("a:link", color=p.link, text_decoration="underline"),
                rule("a:visited", color=p.visited, text_decoration="underline"),
                rule("blockquote, blockquote p", color=p.quote, border_color=p.border),
                rule("code, pre", color=p.code, border_color=p.border),
                rule("hr", border_color=p.border),
            ]
        )

    light = (group(c.theme) + "\n" + c.typography.css(c.mode == Mode.FORCED)).strip()
    if c.mode == Mode.ADAPTIVE:
        return (
            light + "\n@media (prefers-color-scheme: dark) {\n" + group(c.dark) + "\n}"
        )
    return light
