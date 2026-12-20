from dataclasses import dataclass

from .core import canonical, check_json, loads

LOW = ("text.clean", "date.iso", "series.number", "description.lines", "language.tag")
STANDARD = LOW + (
    "text.controls",
    "language.name",
    "isbn.format",
    "doi.format",
    "uuid.format",
    "series.volume",
    "title.sort",
)
ADVANCED = STANDARD + (
    "title.case",
    "author.sort",
    "author.alias",
    "author.order",
    "author.initials",
    "genre.alias",
    "genre.hierarchy",
    "publisher.alias",
    "isbn.convert",
    "text.punctuation",
    "description.blanks",
    "description.plain",
)
MAPS = (
    "genre_aliases",
    "publisher_aliases",
    "author_aliases",
    "languages",
    "hierarchy",
    "punctuation",
)
PRESETS = {
    "conservative": LOW,
    "standard": STANDARD,
    "advanced": ADVANCED,
    "custom": (),
}


@dataclass(frozen=True)
class Profile:
    name: str
    rules: tuple
    maps: tuple
    articles: tuple
    order: str
    catalog: tuple

    def mapping(self, key):
        return dict(dict(self.maps)[key])

    def to_json(self):
        return canonical(
            dict(
                name=self.name,
                rules=self.rules,
                **{k: dict(v) for k, v in self.maps},
                articles=self.articles,
                order=self.order,
                catalog=self.catalog,
            )
        )


def profile(name="standard", **options):
    return parse({"name": name, **options})


def load_profile(text):
    return parse(loads(text, 65536))


def parse(d):
    check_json(d, 65536)
    if type(d) != dict or set(d) - {
        "name",
        "rules",
        "articles",
        "order",
        "catalog",
        *MAPS,
    }:
        raise ValueError("Invalid profile keys")
    name = d.get("name", "custom")
    if type(name) != str or name not in PRESETS:
        raise ValueError("Unknown profile")

    def valid(s):
        return (
            type(s) == str and 0 < len(s) <= 256 and s.strip() == s and s.isprintable()
        )

    def strings(k, default):
        vals = d.get(k, list(default))
        if (
            type(vals) != list
            or len(vals) > 1024
            or not all(valid(x) for x in vals)
            or len(set(vals)) != len(vals)
        ):
            raise ValueError("Invalid profile array")
        return tuple(vals)

    rules = strings("rules", PRESETS[name])
    if set(rules) - set(ADVANCED) or (
        name != "custom" and set(rules) - set(PRESETS[name])
    ):
        raise ValueError("Invalid preset rules")
    order = d.get("order", "keep")
    if order not in ("keep", "family", "given"):
        raise ValueError("Invalid name order")
    maps = []
    for key in MAPS:
        m = d.get(key, {})
        if (
            type(m) != dict
            or len(m) > 512
            or not all(valid(k) and valid(v) for k, v in m.items())
        ):
            raise ValueError("Invalid mapping")
        pairs = {k.casefold(): v for k, v in m.items()}
        if len(pairs) != len(m) or any(
            pairs.get(v.casefold(), v) != v for v in pairs.values()
        ):
            raise ValueError("Alias chain or collision")
        if key == "punctuation" and any(
            len(k) != 1 or len(v) != 1 or k.isalnum() or v.isalnum()
            for k, v in pairs.items()
        ):
            raise ValueError("Single punctuation characters required")
        maps.append((key, tuple(sorted(pairs.items()))))
    catalog = strings("catalog", ())
    if len({x.casefold() for x in catalog}) != len(catalog):
        raise ValueError("Duplicate catalog keys")
    from .values import language_tag

    for target in d.get("languages", {}).values():
        if language_tag(target) != target:
            raise ValueError("Use canonical language targets")
    result = Profile(
        name,
        tuple(sorted(rules)),
        tuple(maps),
        strings("articles", ()),
        order,
        strings("catalog", ()),
    )
    if len(result.to_json().encode()) > 65536:
        raise ValueError("Expanded profile exceeds byte limit")
    return result
