"""Bounded JSON and immutable proposal records. No host model dependencies."""

import hashlib
import json
import math
from copy import deepcopy
from dataclasses import asdict, dataclass

FB = {"fb2", "fb2.zip", "fbz", "fb2.gz"}
COMIC = {"cbz", "cbt"}
EP = {"epub2", "epub3"}
COMMON = {"title", "authors", "tags", "description", "date", "language", "publisher"}
CAPS = {
    f: frozenset(COMMON | extra)
    for formats, extra in [
        (
            EP,
            {
                "isbn",
                "series",
                "series_index",
                "title_sort",
                "author_sort",
                "translators",
                "contributors",
                "rights",
                "identifiers",
                "other_ids",
            },
        ),
        (FB, {"isbn", "series", "series_index", "translators", "genres", "keywords"}),
        (COMIC, {"contributors", "series", "series_index", "format"}),
        ({"pdf"}, {"isbn", "rights"}),
    ]
    for f in formats
}
FORMATS = tuple(sorted(CAPS))
MAX_BYTES = 1048576


def canonical(x):
    return json.dumps(
        x, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )


def check_json(x, limit=MAX_BYTES):
    stack = [(x, 0)]
    count = cost = 0
    containers = set()
    while stack:
        obj, d = stack.pop()
        count += 1
        if d > 20 or count > 16000:
            raise ValueError("JSON structural budget exceeded")
        if type(obj) in (dict, list):
            if id(obj) in containers:
                raise ValueError("Shared or cyclic JSON containers")
            containers.add(id(obj))
            if len(obj) > 4000 or len(stack) + len(obj) > 16000:
                raise ValueError("Too many members")
            if type(obj) == dict:
                for k, v in obj.items():
                    if type(k) != str or len(k) > 256:
                        raise ValueError("Invalid key")
                    cost += len(k)
                    stack.append((v, d + 1))
            else:
                stack.extend((v, d + 1) for v in obj)
        elif type(obj) == str:
            if len(obj) > 65536:
                raise ValueError("String too long")
            cost += len(obj)
        elif type(obj) == int:
            if obj.bit_length() > 256:
                raise ValueError("Integer too large")
        elif type(obj) == float:
            if not math.isfinite(obj):
                raise ValueError("Nonfinite number")
        elif obj is not None and type(obj) != bool:
            raise ValueError("Expected plain JSON values")
        if cost > limit:
            raise ValueError("JSON text budget exceeded")
    if len(canonical(x).encode()) > limit:
        raise ValueError("JSON byte budget exceeded")


def loads(text, limit=MAX_BYTES):
    if len(text) > limit:
        raise ValueError("Input too large")

    def unique(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise ValueError("Duplicate JSON key")
            out[k] = v
        return out

    try:
        value = json.loads(text, object_pairs_hook=unique)
    except RecursionError as exc:
        raise ValueError("JSON too deep") from exc
    check_json(value, limit)
    return value


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Finding:
    rule_id: str
    field: tuple
    explanation: str
    risk: str = "advisory"


@dataclass(frozen=True, slots=True)
class Proposal:
    id: str
    rule_id: str
    field: tuple
    original: str | None
    proposed: str
    explanation: str
    risk: str
    format: str
    review_required: bool
    warning: str | None


@dataclass(frozen=True, slots=True)
class Report:
    format: str
    fingerprint: str
    profile_json: str
    findings: tuple[Finding, ...]
    proposals: tuple[Proposal, ...]
    conflicts: tuple[tuple[str, ...], ...]

    def to_dict(self):
        d = asdict(self)
        del d["profile_json"]
        return d

    def to_json(self):
        return json.dumps(self.to_dict(), indent=2)

    def to_text(self):
        lines = [
            f"{self.format} | {len(self.proposals)} proposals | {len(self.findings)} observations"
        ]
        for x in self.findings + self.proposals:
            message = f"{x.rule_id} {canonical(x.field)} [{x.risk}] {x.explanation}"
            if isinstance(x, Proposal):
                message += (
                    f" {canonical(x.original)} -> {canonical(x.proposed)} [{x.id}]"
                )
                if x.warning:
                    message += " WARNING " + x.warning
            lines.append("".join(c if c.isprintable() else "?" for c in message))
        for group in self.conflicts:
            lines.append("Choose at most one of " + ", ".join(group))
        return "\n".join(lines)


class Review:
    def __init__(self, record, fmt, profile):
        if fmt not in FORMATS:
            raise ValueError("Unsupported format")
        if type(record) != dict:
            raise ValueError("Expected metadata object")
        check_json(record)
        self.record, self.fmt, self.profile = record, fmt, profile
        self.source = digest([fmt, record, profile.to_json()])
        self.findings = []
        self.changes = []
        self.paths = {}
        self.chars = 0

    def enabled(self, key):
        return key in self.profile.rules

    def budget(self):
        if len(self.changes) + len(self.findings) >= 1024 or self.chars > 2 * MAX_BYTES:
            raise ValueError("Review budget exceeded. No partial approval available.")

    def note(self, key, path, reason, risk="advisory"):
        self.budget()
        self.findings.append(Finding(key, path, reason, risk))

    def suggest(self, key, path, old, new, why, risk="low", warning=None):
        if self.profile.name == "conservative" and risk != "low":
            return
        if not self.enabled(key) or not new or new == old:
            return
        if path[0] not in CAPS[self.fmt]:
            raise ValueError("Field outside capability map")
        if (
            (self.fmt in COMIC and path[0] in ("authors", "contributors", "tags"))
            or (self.fmt in FB and path[0] == "keywords")
        ) and "," in new:
            self.note(
                "record.unrepresentable",
                path,
                "Commas split values in this adapter.",
                "unsupported",
            )
            return
        if len(new) > 65536 or any(
            (ord(c) < 32 and c not in "\r\n\t") or c in "\ufffe\uffff" for c in new
        ):
            self.note(
                "record.unrepresentable",
                path,
                "Clean invalid content before review.",
                "unsupported",
            )
            return
        self.chars += len(new) + len(old or "")
        self.budget()
        pid = digest([self.source, key, path, old, new, risk, why, warning])
        p = Proposal(
            pid, key, path, old, new, why, risk, self.fmt, risk != "low", warning
        )
        self.changes.append(p)
        self.paths.setdefault(path, []).append(pid)

    def report(self):
        return Report(
            self.fmt,
            self.source,
            self.profile.to_json(),
            tuple(self.findings),
            tuple(self.changes),
            tuple(tuple(ids) for ids in self.paths.values() if len(ids) > 1),
        )


def fresh(record, report):
    check_json(record)
    return digest([report.format, record, report.profile_json]) == report.fingerprint


def detached(record, current, selected, reviewed):
    if type(selected) not in (list, tuple, set, frozenset) or any(
        type(x) != str for x in selected
    ):
        raise ValueError("Select proposal IDs")
    ids = set(selected)
    if len(ids) != len(selected):
        raise ValueError("Repeated selection")
    known = {p.id for p in current.proposals}
    if not ids <= known:
        raise ValueError("Unknown or stale proposal")
    if any(len(ids.intersection(group)) > 1 for group in current.conflicts):
        raise ValueError("Conflicting choices for the same path")
    out = deepcopy(record)
    for p in current.proposals:
        if p.id not in ids:
            continue
        if p.review_required and reviewed is not True:
            raise ValueError("Explicit review required")
        parent = out
        for part in p.field[:-1]:
            parent = parent[part]
        parent[p.field[-1]] = p.proposed
    check_json(out)
    return out
