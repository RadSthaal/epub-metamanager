"""Conservative syntax checks. No registration or ownership assertions."""

import re
from uuid import UUID

NAMES = {
    "english": "en",
    "swedish": "sv",
    "svenska": "sv",
    "german": "de",
    "deutsch": "de",
    "french": "fr",
    "français": "fr",
    "spanish": "es",
    "español": "es",
    "japanese": "ja",
    "日本語": "ja",
    "chinese": "zh",
    "中文": "zh",
    "arabic": "ar",
    "العربية": "ar",
    "portuguese": "pt",
    "italian": "it",
    "dutch": "nl",
    "russian": "ru",
    "finnish": "fi",
    "norwegian": "no",
    "danish": "da",
}
CODES = {
    "eng": "en",
    "swe": "sv",
    "fra": "fr",
    "fre": "fr",
    "deu": "de",
    "ger": "de",
    "spa": "es",
    "jpn": "ja",
    "zho": "zh",
    "chi": "zh",
    "ara": "ar",
    "por": "pt",
    "rus": "ru",
    "ita": "it",
    "nld": "nl",
    "fin": "fi",
    "dan": "da",
}


def language_tag(raw):
    if not raw.isascii() or len(raw) > 255:
        return None
    parts = raw.strip().replace("_", "-").lower().split("-")
    if any(not (1 <= len(p) <= 8 and p.isalnum()) for p in parts):
        return None
    if parts[0] == "x":
        return "-".join(parts) if len(parts) > 1 else None
    if len(parts[0]) not in (2, 3) or not parts[0].isalpha():
        return None
    out = [CODES.get(parts[0], parts[0])]
    i = 1
    while i < min(4, len(parts)) and len(parts[i]) == 3 and parts[i].isalpha():
        out.append(parts[i])
        i += 1
    if i < len(parts) and len(parts[i]) == 4 and parts[i].isalpha():
        out.append(parts[i].title())
        i += 1
    if i < len(parts) and (
        (len(parts[i]) == 2 and parts[i].isalpha())
        or (len(parts[i]) == 3 and parts[i].isdigit())
    ):
        out.append(parts[i].upper())
        i += 1
    seen = set()
    while i < len(parts) and (
        len(parts[i]) >= 5 or (len(parts[i]) == 4 and parts[i][0].isdigit())
    ):
        if parts[i] in seen:
            return None
        seen.add(parts[i])
        out.append(parts[i])
        i += 1
    while i < len(parts):
        key = parts[i]
        if len(key) != 1 or key in seen or i + 1 == len(parts):
            return None
        if key == "x":
            return "-".join(out + parts[i:])
        seen.add(key)
        out.append(key)
        i += 1
        if len(parts[i]) == 1:
            return None
        while i < len(parts) and len(parts[i]) > 1:
            out.append(parts[i])
            i += 1
    return "-".join(out)


def check_digit(body):
    return str((-sum((3 if i % 2 else 1) * int(c) for i, c in enumerate(body))) % 10)


def isbn(value):
    """Return canonical ISBN if valid, otherwise None."""
    if type(value) != str or len(value) > 80:
        return None
    val = re.sub(
        r"^ISBN(?:-1[03])?:?\s*", "", value.strip(), flags=re.IGNORECASE | re.ASCII
    )
    if not re.fullmatch(r"[0-9Xx]+(?:[ -][0-9Xx]+)*", val):
        return None
    code = val.replace("-", "").replace(" ", "").upper()
    label = re.match(r"ISBN-(10|13)", value.strip(), re.IGNORECASE)
    if label and int(label[1]) != len(code):
        return None
    if len(set(code)) == 1:
        return None
    if re.fullmatch("[0-9]{9}[0-9X]", code) and (
        sum((10 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(code)) % 11
        == 0
    ):
        return code
    if (
        re.fullmatch("97[89][0-9]{10}", code)
        and not code.startswith("9790")
        and check_digit(code[:-1]) == code[-1]
    ):
        return code
    return None


def isbn13(code):
    value = isbn(code)
    if not value or len(value) == 13:
        return value
    body = "978" + value[:9]
    return body + check_digit(body)


def identifier(scheme, s):
    key = scheme.casefold()
    v = s.strip()
    if key in ("isbn", "isbn-10", "isbn-13", "isbn10", "isbn13"):
        result = isbn(v)
        if result and (key == "isbn" or key.endswith(str(len(result)))):
            return "isbn", result
        return "isbn", None
    if key == "doi":
        body = re.sub(
            r"^(?:doi:\s*|https?://(?:dx\.)?doi\.org/)", "", v, flags=re.IGNORECASE
        )
        return "doi", body if re.fullmatch(r"10\.[0-9]{4,9}/[^\s?#%]+", body) else None
    if key == "uuid":
        prefix = "urn:uuid:" if v.lower().startswith("urn:uuid:") else ""
        part = v[len(prefix) :]
        if part.startswith("{") and part.endswith("}"):
            part = part[1:-1]
        if re.fullmatch(
            r"(?:[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})",
            part,
            re.IGNORECASE,
        ):
            return "uuid", prefix + str(UUID(part))
        return "uuid", None
    return None, None


def ids(record):
    if type(record.get("isbn")) == str:
        yield ("isbn",), "isbn", record["isbn"]
    for field in ("identifiers", "other_ids"):
        items = record.get(field)
        if type(items) != list:
            continue
        for i, item in enumerate(items):
            if (
                type(item) == dict
                and type(item.get("scheme")) == str
                and type(item.get("value")) == str
            ):
                yield (field, i, "value"), item["scheme"], item["value"]


def id_key(kind, value):
    if kind == "isbn":
        return isbn13(value)
    if kind == "uuid":
        return value.removeprefix("urn:uuid:")
    return value.casefold()
