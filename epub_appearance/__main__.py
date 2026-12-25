"""Read-only CLI. stdout is a report, never a replacement archive."""

import argparse
import json
import sys

from . import (
    PROFILES,
    THEMES,
    Config,
    Controls,
    Mode,
    Palette,
    Typography,
    analyze,
    plan,
    preview,
    read,
)
from .report import export


def safe(s):
    return str(s).encode("unicode_escape").decode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", nargs="?")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--mode", choices=list(Mode))
    parser.add_argument("--profile", choices=PROFILES, default="universal")
    parser.add_argument("--theme", choices=THEMES, default="light")
    parser.add_argument("--dark", choices=THEMES, default="dark")
    parser.add_argument(
        "--config", help="Inline JSON for typography, controls, theme or dark"
    )
    parser.add_argument("--revision", default="0")
    parser.add_argument("--json", action="store_true")
    a = parser.parse_args()
    if a.list:
        print(
            export(dict(themes=dict(THEMES), profiles=dict(PROFILES), modes=list(Mode)))
        )
        return 0
    if not a.file:
        parser.error("Provide an EPUB path or --list")
    try:
        book = read(a.file, a.revision)
        result = {
            "revision": book.revision,
            "fingerprint": book.fingerprint,
            "analysis": analyze(book),
        }
        if a.mode:
            o = json.loads(a.config or "{}")
            if not isinstance(o, dict) or set(o) - {
                "theme",
                "dark",
                "typography",
                "controls",
            }:
                raise ValueError("Unknown config option")

            def palette(k):
                t = o.get(k, getattr(a, k))
                return Palette(**t) if isinstance(t, dict) else t

            cfg = Config(
                Mode(a.mode),
                palette("theme"),
                palette("dark"),
                PROFILES[a.profile],
                Controls(**o.get("controls", {})),
                Typography(**o.get("typography", {})),
            )
            if cfg.mode == Mode.PREVIEW:
                result["preview"] = preview(book, cfg)
            else:
                result["plan"] = plan(book, cfg)
        if a.json:
            print(export(result))
        else:
            r = result["analysis"]
            print(
                f"EPUB {r.version} | {len(r.pages)} pages | {len(r.declarations)} declarations | blocked={r.blocked}"
            )
            for f in r.findings:
                print(f"{safe(f.path)}:{f.line} {f.code} {safe(f.detail)}")
            if "plan" in result:
                review = result["plan"]
                for w in review.warnings:
                    print("Warning", safe(w))
                for p in review.proposals:
                    print(p.id, p.rule, safe(p.path), p.risk, p.explanation)
                    print("-", safe(p.before))
                    print("+", safe(p.after))
                    if p.requires:
                        print("Requires", *p.requires)
            if "preview" in result:
                print(export(result["preview"]))
        return 0
    except (ValueError, TypeError, OSError, RecursionError, OverflowError) as e:
        print(export({"error": str(e)}) if a.json else safe(e), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
