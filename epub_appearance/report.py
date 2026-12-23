"""JSON for reviewable objects. Binary recovery records stay private."""

import json
from dataclasses import asdict, is_dataclass

from .engine import Bundle, Journal
from .source import Snapshot


def export(obj):
    def convert(o):
        if isinstance(o, (Snapshot, Bundle, Journal)):
            raise TypeError("Private bytes are not a report")
        if is_dataclass(o):
            return asdict(o)
        if isinstance(o, set):
            return sorted(o)
        raise TypeError(type(o).__name__)

    return json.dumps(obj, default=convert, sort_keys=True, indent=2, allow_nan=False)


def comparison(book, review, ids, *, journal=None, cancel=None):
    """Build private Before/After view data for an explicitly selected set.

    This is detached text. Do not execute it or treat it as sanitized HTML.
    """
    from .accessibility import evaluate
    from .config import Mode, resolve_theme
    from .engine import approve, edited
    from .inspect import analyze

    ids = tuple(ids)
    bundle = approve(book, review, ids, journal=journal, cancel=cancel)
    after = edited(book, bundle.replacements)
    original = dict(book.members)

    def side(snapshot):
        r = analyze(snapshot, cancel=cancel)
        return dict(
            snippets={path: page.snippet for path, page in r.pages.items()},
            declarations=tuple(r.declarations),
            declared_colors=tuple(
                d
                for d in r.declarations
                if "color" in d.property or d.property == "background"
            ),
        )

    target = []
    cfg = review.config
    if cfg and cfg.mode in (Mode.FORCED, Mode.ADAPTIVE):
        for theme in (
            (cfg.theme, cfg.dark) if cfg.mode == Mode.ADAPTIVE else (cfg.theme,)
        ):
            palette = resolve_theme(theme)
            target.append(dict(palette=palette, samples=evaluate(palette)))
    return dict(
        revision=book.revision,
        fingerprint=book.fingerprint,
        config=cfg,
        before=side(book),
        after=side(after),
        target=target,
        selected=tuple(p for p in review.proposals if p.id in ids),
        resources=tuple(
            dict(path=r.path, before=original[r.path].decode(), after=r.data.decode())
            for r in bundle.replacements
        ),
    )
