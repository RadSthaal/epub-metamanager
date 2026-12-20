"""One-pass bounded grouping. Never proposes merges."""

import json
import unicodedata
from dataclasses import asdict, dataclass

from .core import canonical, check_json
from .values import id_key, identifier, ids


@dataclass(frozen=True)
class Group:
    rule_id: str
    field: str
    records: tuple[int, ...]
    examples: tuple[str, ...]
    explanation: str


@dataclass(frozen=True)
class Collection:
    scanned: int
    complete: bool
    cancelled: bool
    groups: tuple[Group, ...]
    reason: str = ""

    def to_json(self):
        return json.dumps(asdict(self), indent=2)

    def to_text(self):
        return "\n".join(
            [
                f"{self.scanned} scanned | {len(self.groups)} observations | {self.reason or 'complete'}"
            ]
            + [
                f"{g.rule_id} {g.field} {g.records} {canonical(g.examples)}"
                for g in self.groups
            ]
        )


def sample(text):
    return text if len(text) <= 256 else text[:255] + "…"


def spelling(text):
    return "".join(
        c for c in unicodedata.normalize("NFD", text.casefold()) if c.isalnum()
    )


def analyze_collection(records, *, cancel=None, progress=None, max_records=50000):
    if type(max_records) != int or not 1 <= max_records <= 50000:
        raise ValueError("Invalid collection budget")
    groups = {}
    notes = []
    scanned = total = entries = 0
    size = len(records) if type(records) in (tuple, list) else 0

    def stopped(reason):
        return Collection(
            scanned, False, reason == "cancelled", tuple(notes[:1000]), reason
        )

    def add(field, key, value, index, title=""):
        nonlocal entries
        if not key:
            return
        entries += 1
        g = groups.setdefault((field, key), [[], [], set()])
        if len(g[0]) < 12 and (not g[0] or g[0][-1] != index):
            g[0].append(index)
        if len(g[1]) < 6 and value not in g[1]:
            g[1].append(value)
        if title and len(g[2]) < 2:
            g[2].add(title)

    if progress:
        progress(0, size)
    if cancel and cancel():
        return stopped("cancelled")
    for i, rec in enumerate(records):
        if i >= max_records:
            return stopped("record limit")
        if type(rec) != dict:
            raise ValueError("Expected plain metadata objects")
        check_json(rec)
        total += len(canonical(rec).encode())
        if total > 32 << 20:
            return stopped("input limit")
        for field in ("authors", "publisher", "tags", "genres", "series"):
            vals = rec.get(field, [])
            if type(vals) != list:
                vals = [vals]
            for v in vals:
                if type(v) == dict:
                    v = v.get("name")
                if type(v) == str and v.strip():
                    add(field, spelling(v), v, i)
        # Fold once per record. Refer to the same immutable text for all IDs.
        raw_title = rec.get("title")
        title = raw_title.casefold() if type(raw_title) == str else ""
        for _, scheme, v in ids(rec):
            kind, val = identifier(scheme, v)
            if val:
                add(
                    "identifiers",
                    (kind, id_key(kind, val)),
                    v,
                    i,
                    title,
                )
        for field, sort in (("title", "title_sort"), ("authors", "author_sort")):
            if rec.get(field) and not rec.get(sort):
                add(sort, "missing", "", i)
        if entries > 120000:
            return stopped("index limit")
        scanned += 1
        if progress:
            progress(scanned, size)
        if cancel and cancel():
            return stopped("cancelled")
    for j, ((field, _), (indices, variants, titles)) in enumerate(groups.items()):
        if j % 256 == 0 and cancel and cancel():
            return stopped("cancelled")
        if field.endswith("_sort"):
            notes.append(
                Group(
                    "collection.sort",
                    field,
                    tuple(indices),
                    (),
                    "Missing sort key where supported.",
                )
            )
        elif len(indices) > 1:
            if field == "identifiers":
                notes.append(
                    Group(
                        "collection.identifier",
                        field,
                        tuple(indices),
                        tuple(sample(v) for v in variants),
                        "Equivalent identifier across records.",
                    )
                )
                if len(titles) > 1:
                    notes.append(
                        Group(
                            "collection.conflict",
                            field,
                            tuple(indices),
                            tuple(sample(v) for v in sorted(titles)),
                            "Different titles share an identifier.",
                        )
                    )
            elif len(variants) > 1:
                notes.append(
                    Group(
                        "collection.spelling",
                        field,
                        tuple(indices),
                        tuple(sample(v) for v in variants),
                        "Same letters and digits after case, accent and punctuation folding. Review only.",
                    )
                )
        if len(notes) > 1000:
            return stopped("group limit")
    return Collection(scanned, True, False, tuple(notes))
