import re
from unicodedata import normalize
from urllib.parse import unquote


def resolve(r, base, href, node, *, local=False):
    """Return a root-relative path and fragment, or skip external/invalid URLs."""

    def invalid():
        r.issue("reference.invalid", f"Invalid or escaping reference {href}", node)

    # Embedded data never needs URL parsing or decoding. Local-only references still reject it.
    if not local and href[:5].lower() == "data:":
        return None
    if len(href) > 4096:
        r.stop("limit.url", "URL exceeds 4096 characters.")
    if not href.strip() or "\\" in href or any(ord(c) < 32 for c in href):
        return invalid()
    href = href.strip()
    if re.match(r"^[A-Za-z][A-Za-z0-9+.\-]*:", href) or href.startswith("//"):
        if local:
            return invalid()
        if href.lower().startswith(("javascript:", "file:")):
            r.issue(
                "reference.active",
                "Local file or script URL ignored.",
                node,
                kind="advisory",
            )
        return None
    if re.search(r"%(?![a-fA-F0-9]{2})", href):
        return invalid()
    path, _, frag = href.partition("#")
    path = path.partition("?")[0]
    if path.startswith("/") or re.search("%2f|%5c", path, re.IGNORECASE):
        return invalid()
    try:
        path = unquote(path, errors="strict")
        frag = unquote(frag, errors="strict")
    except UnicodeError:
        return invalid()
    if any(ord(c) < 32 for c in path + frag):
        return invalid()
    parts = base.split("/")[:-1] if path else base.split("/")
    if path:
        for part in path.split("/"):
            if part == "..":
                if not parts:
                    return invalid()
                parts.pop()
            elif part == ".":
                continue
            elif not part:
                return invalid()
            else:
                parts.append(part)
    if not parts or not parts[-1]:
        return invalid()
    return normalize("NFC", "/".join(parts)), frag
