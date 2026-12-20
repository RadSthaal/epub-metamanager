import argparse

from . import validate


def main():
    parser = argparse.ArgumentParser(
        description="Offline EPUB inspection. A clean report does not certify conformance."
    )
    parser.add_argument("path", help="EPUB file or temporary candidate")
    parser.add_argument("--json", action="store_true", help="write a structured report")
    args = parser.parse_args()
    result = validate(args.path)
    print(result.to_json() if args.json else result.to_text())
    return {"checked": 0, "errors": 1, "incomplete": 2, "cancelled": 2}[result.status]


if __name__ == "__main__":
    raise SystemExit(main())
