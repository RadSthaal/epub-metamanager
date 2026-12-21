"""One-pass bounded grouping. Never proposes merges."""

import json
import unicodedata
from dataclasses import asdict, dataclass

from .core import canonical, check_json
from .values import id_key, identifier, ids


MAX_GROUP_MEMBERS = 64


@dataclass(frozen=True)
class Group:
    rule_id: str
    field: str
    records: tuple[int, ...]
    examples: tuple[str, ...]
    explanation: str
    total_count: int = 0
    omitted_count: int = 0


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
        # [sample_indices, variants, title_witness_map, total_distinct, last_index]
        g = groups.setdefault((field, key), [[], [], {}, 0, -1])
        if g[4] != index:
            g[4] = index
            g[3] += 1
            if len(g[0]) < MAX_GROUP_MEMBERS:
                g[0].append(index)
        if len(g[1]) < 6 and value not in g[1]:
            g[1].append(value)
        if title and title not in g[2] and len(g[2]) < 6:
            g[2][title] = index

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
    truncated_any = False
    for j, ((field, _), (indices, variants, title_witnesses, total_distinct, _)) in enumerate(groups.items()):
        if j % 256 == 0 and cancel and cancel():
            return stopped("cancelled")
        # Ensure all conflicting title witnesses are present in the reported record sample
        sample_indices = list(indices)
        if field == "identifiers" and len(title_witnesses) > 1:
            for w_idx in title_witnesses.values():
                if w_idx not in sample_indices:
                    sample_indices.append(w_idx)
        omitted = max(0, total_distinct - len(sample_indices))
        if field.endswith("_sort"):
            if omitted > 0:
                truncated_any = True
            notes.append(
                Group(
                    "collection.sort",
                    field,
                    tuple(sample_indices),
                    (),
                    "Missing sort key where supported.",
                    total_count=total_distinct,
                    omitted_count=omitted,
                )
            )
        elif total_distinct > 1:
            if field == "identifiers":
                if omitted > 0:
                    truncated_any = True
                notes.append(
                    Group(
                        "collection.identifier",
                        field,
                        tuple(sample_indices),
                        tuple(sample(v) for v in variants),
                        "Equivalent identifier across records.",
                        total_count=total_distinct,
                        omitted_count=omitted,
                    )
                )
                if len(title_witnesses) > 1:
                    notes.append(
                        Group(
                            "collection.conflict",
                            field,
                            tuple(sample_indices),
                            tuple(sample(v) for v in sorted(title_witnesses.keys())),
                            "Different titles share an identifier.",
                            total_count=total_distinct,
                            omitted_count=omitted,
                        )
                    )
            elif len(variants) > 1:
                if omitted > 0:
                    truncated_any = True
                notes.append(
                    Group(
                        "collection.spelling",
                        field,
                        tuple(sample_indices),
                        tuple(sample(v) for v in variants),
                        "Same letters and digits after case, accent and punctuation folding. Review only.",
                        total_count=total_distinct,
                        omitted_count=omitted,
                    )
                )
        if len(notes) > 1000:
            return stopped("group limit")
    return Collection(scanned, True, False, tuple(notes))
