"""Numerical samples only. No computed styles or device calibration."""

from dataclasses import dataclass

from tinycss2.color3 import parse_color

from .source import Refused


def rgb(s):
    try:
        v = parse_color(s)
        if (
            v
            and v != "currentColor"
            and v.alpha == 1
            and all(0 <= c <= 1 for c in v[:3])
        ):
            return v[:3]
    except (ValueError, TypeError, OverflowError):
        pass
    raise Refused("Expected solid sRGB color")


def luminance(color):
    def linear(c):
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return sum(k * linear(c) for k, c in zip((0.2126, 0.7152, 0.0722), rgb(color)))


def contrast(a, b):
    low, high = sorted((luminance(a), luminance(b)))
    return (high + 0.05) / (low + 0.05)


def simulate(color, display):
    v = rgb(color)
    y = luminance(color)
    gray = 12.92 * y if y <= 0.0031308 else 1.055 * y ** (1 / 2.4) - 0.055
    if display == "mono":
        v = [round(15 * gray) / 15] * 3
    elif display == "color":
        v = [round(15 * (0.55 * c + 0.45 * gray)) / 15 for c in v]
    elif display != "desktop":
        raise Refused("Unknown display")
    return "#" + "".join(f"{round(c * 255):02x}" for c in v)


@dataclass(frozen=True)
class Sample:
    role: str
    foreground: str
    background: str
    ratio: float
    gray_ratio: float
    warning: str


def sample(role, fg, bg):
    cr = contrast(fg, bg)
    gray = contrast(simulate(fg, "mono"), simulate(bg, "mono"))
    label = "Indistinguishable" if cr == 1 else "Below 4.5" if cr < 4.5 else ""
    if gray < 4.5:
        label += " Low simulated grayscale contrast"
    return Sample(role, fg, bg, cr, gray, label.strip())


def evaluate(p):
    if p is None:
        return ()
    results = [
        sample(k, v, p.background)
        for k, v in vars(p).items()
        if k not in ("background", "border")
    ]
    for a, b in [
        ("link", "text"),
        ("link", "visited"),
        ("heading", "text"),
        ("border", "background"),
    ]:
        fg, bg = getattr(p, a), getattr(p, b)
        s = sample(a + "/" + b, fg, bg)
        warn = (
            "Similar gray levels. Use non-color cues."
            if s.gray_ratio < 1.5 and fg != bg
            else ""
        )
        results.append(Sample(s.role, fg, bg, s.ratio, s.gray_ratio, warn))
    return tuple(results)


def observe(report):
    """Hints from simple selectors within a single resource, without cascading."""
    inventory = {}
    for d in report.declarations:
        if d.selector in (
            "body",
            "html",
            "p",
            "a",
            "a:link",
            "a:visited",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
        ) and d.property in ("color", "background-color"):
            inventory.setdefault(d.path, {})[d.selector, d.property] = d.value
    for path, colors in inventory.items():
        default = colors.get(
            ("body", "background-color"), colors.get(("html", "background-color"))
        )
        body = colors.get(("body", "color"), colors.get(("p", "color")))
        for (role, key), fg in colors.items():
            if key != "color":
                continue
            try:
                if default and (role, "background-color") not in colors:
                    s = sample(role, fg, default)
                    if s.warning:
                        report.note(
                            "contrast.possible",
                            path,
                            f"{role} against possible page background {s.ratio:.3f}. {s.warning}. Check cascade.",
                        )
                if body and fg != body and role not in ("p", "body", "html"):
                    gray = contrast(simulate(body, "mono"), simulate(fg, "mono"))
                    if gray < 1.5:
                        report.note(
                            "contrast.gray",
                            path,
                            f"{role} and prose may merge in grayscale ({gray:.3f}). Verify non-color cues.",
                        )
            except Refused:
                continue
