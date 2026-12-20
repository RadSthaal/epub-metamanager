import argparse
import json
import sys

from . import FORMATS, analyze, apply, load_profile, profile
from .core import MAX_BYTES, loads


def read(path, size):
    if path == "-":
        return sys.stdin.buffer.read(size + 1)
    with open(path, "rb") as f:
        return f.read(size + 1)


def main():
    p = argparse.ArgumentParser(
        description="Review JSON metadata without editing documents"
    )
    p.add_argument("format", choices=(*FORMATS, "collection"))
    p.add_argument("input", help="JSON file or - for stdin")
    p.add_argument("--json", action="store_true")
    p.add_argument(
        "--profile", default="standard", help="Preset name or JSON profile path"
    )
    p.add_argument("--select", action="append")
    p.add_argument("--reviewed", action="store_true")
    a = p.parse_args()
    try:
        if a.format == "collection":
            from .collection import analyze_collection

            if a.select or a.profile != "standard":
                p.error("Collection mode is read-only and profile independent")
            records = loads(read(a.input, MAX_BYTES))
            if type(records) != list:
                raise ValueError("Expected an array of metadata records")
            result = analyze_collection(records)
            print(result.to_json() if a.json else result.to_text())
            return 0 if result.complete else 2
        cfg = (
            profile(a.profile)
            if a.profile in ("conservative", "standard", "advanced")
            else load_profile(read(a.profile, 65536))
        )
        data = loads(read(a.input, MAX_BYTES))
        r = analyze(data, a.format, cfg)
        if a.select:
            print(json.dumps(apply(data, r, a.select, reviewed=a.reviewed), indent=2))
        else:
            print(r.to_json() if a.json else r.to_text())
    except (OSError, ValueError) as e:
        p.error(str(e))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
