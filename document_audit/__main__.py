import argparse

from . import FORMATS, validate


def main():
    p = argparse.ArgumentParser(description="Offline document inspection")
    p.add_argument("path")
    p.add_argument("--format", choices=FORMATS)
    p.add_argument("--json", action="store_true")
    args = p.parse_args()
    try:
        out = validate(args.path, args.format)
    except ValueError as exc:
        p.error(str(exc))
    print(out.to_json() if args.json else out.to_text())
    return {"checked": 0, "errors": 1, "incomplete": 2, "cancelled": 2}[out.status]


if __name__ == "__main__":
    raise SystemExit(main())
