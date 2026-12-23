import json
from dataclasses import asdict, dataclass, replace

from tinycss2.color3 import parse_color

from .accessibility import evaluate, simulate
from .config import Config, Mode, resolve_theme, stylesheet
from .inspect import Proposal, analyze
from .source import Refused, Snapshot, digest, tick

MARK = "/* epub-appearance v1 */"
COLORS = {"color", "background-color"}
FONTS = {"font-size", "font-family"}
SPACE = {"line-height", "letter-spacing", "word-spacing", "text-indent"}
MARGINS = {"margin", "margin-top", "margin-bottom", "margin-left", "margin-right"}


class Stale(Refused):
    pass


class Conflict(Refused):
    pass


@dataclass(frozen=True)
class Preview:
    config: Config
    css: str
    simulation: str
    swatches: tuple
    samples: tuple
    pages: tuple
    warnings: tuple


@dataclass(frozen=True)
class Plan:
    revision: str
    fingerprint: str
    config: Config | None
    proposals: tuple
    warnings: tuple
    affected: tuple
    requires_backup: bool
    requires_validation: bool


@dataclass(frozen=True)
class Replacement:
    path: str
    before_sha256: str
    data: bytes


@dataclass(frozen=True)
class Journal:
    expected: str
    originals: tuple
    steps: tuple
    config: Config


@dataclass(frozen=True)
class Bundle:
    revision: str
    fingerprint: str
    replacements: tuple
    journal: Journal | None
    requires_backup: bool = True
    requires_validation: bool = True


def preview(book, config, *, cancel=None):
    if config.mode != Mode.PREVIEW:
        raise Refused("Preview config required")
    r = analyze(book, cancel=cancel)
    return Preview(
        config,
        stylesheet(config),
        config.profile.display,
        tuple(
            (key, simulate(value, config.profile.display))
            for key, value in vars(resolve_theme(config.theme)).items()
        )
        if resolve_theme(config.theme)
        else (),
        evaluate(resolve_theme(config.theme)),
        tuple((p, m.snippet) for p, m in r.pages.items()),
        (
            config.profile.advice,
            "Simulation only. Never load raw book content in a privileged view.",
        ),
    )


def edited(book, replacements):
    updates = {v.path: v.data for v in replacements}
    return Snapshot(
        book.revision, tuple((p, updates.get(p, b)) for p, b in book.members)
    )


def make_id(*parts):
    return digest(json.dumps(parts, sort_keys=True, ensure_ascii=True).encode())


def plan(book, config=Config(), *, journal=None, cancel=None):
    if config.mode == Mode.PREVIEW:
        raise Refused("Use preview()")
    fp = book.fingerprint
    if journal:
        if len(journal.steps) > 64:
            raise Refused("History limit")
        if journal.expected != fp:
            raise Stale("Book changed since appearance edit")
        if journal.config != config:
            raise Conflict(
                "Approve restoration first, then re-plan from restored resources"
            )
    r = analyze(book, cancel=cancel)
    files = dict(book.members)
    warnings = [
        config.profile.advice,
        "Reader settings may override document CSS. Review inherited colors and inline styles.",
    ]
    if r.blocked:
        warnings.append("Changes blocked. See analysis findings.")
    if any(d.important or d.context.startswith("inline") for d in r.declarations):
        warnings.append("Inline or important declarations can defeat author overlays.")
    if config.mode == Mode.ADAPTIVE:
        warnings.append(
            "A light fallback is used if the dark preference is unavailable."
        )
        if r.version != "3.0":
            warnings.append("Adaptive CSS restricted to EPUB 3.")
            r.blocked = True
    if config.profile.name == "kindle" and config.mode != Mode.READER:
        warnings.append("Conversion profile allows reader proposals only.")
        r.blocked = True
    if config.mode != Mode.READER:
        for t in (
            (config.theme, config.dark)
            if config.mode == Mode.ADAPTIVE
            else (config.theme,)
        ):
            for sample in evaluate(resolve_theme(t)):
                if sample.warning:
                    warnings.append(sample.role + " " + sample.warning)
                if "/" not in sample.role and sample.ratio < 4.5:
                    warnings.append("Theme blocked for low contrast.")
                    r.blocked = True
        if r.version == "2.0" and (
            config.typography.hyphens or config.typography.align == "start"
        ):
            warnings.append("EPUB 2 typography subset exceeded.")
            r.blocked = True
    marked = [p for p in r.pages if MARK.encode() in files[p]]
    if marked and not journal:
        raise Conflict(
            "Managed CSS found. Supply the trusted journal or recover from backup."
        )
    proposals = []
    hashes = {}
    groups = {}
    seed = make_id(book.revision, fp, asdict(config))

    def add(rule, path, start, before, after, why, risk="medium", group=None):
        if len(proposals) >= 1200:
            raise Refused("Proposal limit")
        if path not in hashes:
            hashes[path] = digest(files[path])
        pid = make_id(seed, path, start, rule, before, after)
        if group:
            groups.setdefault(group, []).append(pid)
        proposals.append(
            Proposal(
                pid,
                rule,
                path,
                hashes[path],
                start,
                before,
                after,
                why,
                risk,
                tuple(warnings[:3]),
            )
        )

    allowed = {p for p, v in r.pages.items() if not v.protected}
    linked = {}
    for p, page in r.pages.items():
        for link in page.links:
            linked.setdefault(link, set()).add(p)
    if r.shared_unknown:
        warnings.append("External edits withheld for possible indirect consumers.")
    if config.mode == Mode.READER and not r.blocked:
        c = config.controls
        keys = (
            (COLORS if c.colors else set())
            | (FONTS if c.typography else set())
            | (SPACE if c.spacing else set())
            | (MARGINS if c.margins else set())
        )
        for d in r.declarations:
            tick(cancel)
            if not d.editable or "var(" in d.value.lower():
                continue
            if d.context == "external":
                owners = linked.get(d.path, set())
                if not owners or not owners <= allowed or r.shared_unknown:
                    continue
            elif d.path not in allowed:
                continue
            k = d.property
            if k == "background":
                solid = parse_color(d.value)
                if solid and solid != "currentColor" and solid.alpha == 1:
                    k = "background-color"
                else:
                    continue
            if k not in COLORS | FONTS | SPACE | MARGINS:
                continue
            if d.duplicate and c.duplicates and k not in keys:
                add(
                    "normalize.duplicate",
                    d.path,
                    d.offset,
                    d.raw,
                    "",
                    "Remove an adjacent equivalent declaration.",
                    "low",
                )
            elif k in keys and d.value.lower() not in (
                "inherit",
                "unset",
                "revert",
                "currentcolor",
                "transparent",
            ):
                add(
                    "reader." + k,
                    d.path,
                    d.offset,
                    d.raw,
                    "",
                    "Release " + k + " to the remaining cascade. Check computed style.",
                    "medium",
                    (d.path, d.selector) if k in COLORS else None,
                )
            elif c.priorities and d.important:
                pos = d.raw.rfind("!")
                if (
                    pos > 0
                    and d.raw[pos:].removesuffix(";").replace(" ", "").lower()
                    == "!important"
                ):
                    add(
                        "reader.priority",
                        d.path,
                        d.offset,
                        d.raw,
                        d.raw[:pos] + (";" if d.raw.endswith(";") else ""),
                        "Lower publisher priority. Review competing declarations.",
                    )
    elif not r.blocked:
        css = stylesheet(config)
        block = '<style type="text/css">\n' + MARK + "\n" + css + "\n</style>"
        for path in sorted(allowed):
            tick(cancel)
            if path in marked:
                continue
            page = r.pages[path]
            relevant = {path} | page.links
            if any(
                d.path in relevant
                and (
                    d.property.startswith(("-webkit-text-fill", "-epub-text-fill"))
                    or d.property == "text-shadow"
                    or d.property in COLORS
                    and "var(" in d.value.lower()
                )
                for d in r.declarations
            ):
                warnings.append("Preserved dynamic colors or text effects in " + path)
                continue
            if any(
                d.path in relevant
                and (
                    d.property
                    in (
                        "background",
                        "background-image",
                        "all",
                        "opacity",
                        "filter",
                        "position",
                        "mix-blend-mode",
                        "transform",
                    )
                    or (
                        d.property in COLORS
                        and (
                            d.selector not in ("html", "body", "p")
                            or d.important
                            or d.property == "background-color"
                            and d.selector == "p"
                        )
                    )
                )
                for d in r.declarations
            ):
                warnings.append("Preserved complex or conflicting CSS in " + path)
                continue
            add(
                config.mode.value + ".overlay",
                path,
                page.head,
                "",
                block,
                "Append scoped document styles after publisher sheets.",
                "high",
            )
    if any(len(ids) > 48 for ids in groups.values()):
        raise Refused("Dependency limit")
    deps = {
        pid: tuple(i for i in ids if i != pid) for ids in groups.values() for pid in ids
    }
    proposals = tuple(
        sorted(
            (replace(p, requires=deps.get(p.id, ())) for p in proposals),
            key=lambda p: (p.path, p.offset),
        )
    )
    affected = set()
    for p in proposals:
        affected.update(linked.get(p.path, {p.path}))
    return Plan(
        book.revision,
        fp,
        config,
        proposals,
        tuple(warnings),
        tuple(sorted(affected)),
        bool(proposals),
        bool(proposals),
    )


def approve(book, review, ids, *, journal=None, cancel=None):
    """Rebuild from the current revision, then enforce exact selected byte edits."""
    if not isinstance(review, Plan):
        raise Refused("Expected a plan")
    if (book.revision, book.fingerprint) != (review.revision, review.fingerprint):
        raise Stale("Revision or digest mismatch")
    rebuilt = (
        plan(book, review.config, journal=journal, cancel=cancel)
        if review.config
        else restore(book, journal, cancel=cancel)
    )
    if review != rebuilt:
        raise Conflict("Plan differs from regenerated proposals")
    ids = tuple(ids)
    selected = set(ids)
    if (
        not ids
        or len(ids) != len(selected)
        or selected - {p.id for p in review.proposals}
    ):
        raise Conflict("Expected distinct reviewed IDs")
    changes = {}
    files = dict(book.members)
    for p in review.proposals:
        if p.id not in selected:
            continue
        if not selected.issuperset(p.requires):
            raise Conflict("Dependent changes need approval")
        changes.setdefault(p.path, []).append(p)
    replacements = []
    for path, items in changes.items():
        tick(cancel)
        src = files[path]
        parts = []
        cursor = 0
        for item in items:
            i = item.offset
            b = item.before.encode()
            if i < cursor or src[i : i + len(b)] != b:
                raise Conflict("Overlapping or stale source spans")
            parts.extend((src[cursor:i], item.after.encode()))
            cursor = i + len(b)
        data = b"".join(parts + [src[cursor:]])
        replacements.append(Replacement(path, digest(src), data))
    candidate = edited(book, replacements)
    if analyze(candidate, cancel=cancel).blocked:
        raise Refused("Candidate failed structural checks")
    if review.config and journal and len(journal.steps) >= 64:
        raise Refused("Restore before further edits")
    originals = dict(journal.originals if journal else ())
    for p in changes:
        originals.setdefault(p, files[p])
    record = (
        Journal(
            candidate.fingerprint,
            tuple(sorted(originals.items())),
            (journal.steps if journal else ()) + ((book.revision, ids),),
            review.config,
        )
        if review.config
        else None
    )
    return Bundle(book.revision, book.fingerprint, tuple(replacements), record)


def restore(book, journal, *, cancel=None):
    """Review an atomic rollback after verifying forward history from original bytes."""
    if not journal:
        raise Conflict("Recovery record required")
    if journal.expected != book.fingerprint:
        raise Stale("External changes detected")
    if not 1 <= len(journal.steps) <= 64:
        raise Refused("History limit")
    source = dict(journal.originals)
    if (
        not source
        or len(source) != len(journal.originals)
        or sum(map(len, source.values())) > 12 << 20
    ):
        raise Refused("Invalid recovery data")
    replay = Snapshot(
        book.revision, tuple((k, source.get(k, v)) for k, v in book.members)
    )
    prev = None
    for rev, ids in journal.steps:
        tick(cancel)
        replay = replace(replay, revision=rev)
        review = plan(replay, journal.config, journal=prev, cancel=cancel)
        b = approve(replay, review, ids, journal=prev, cancel=cancel)
        replay = edited(replay, b.replacements)
        prev = b.journal
    if prev != journal or replay.members != book.members:
        raise Conflict("Journal cannot reproduce exact book")
    files = dict(book.members)
    ps = []
    for path, original in journal.originals:
        pid = make_id(
            "restore", book.revision, journal.expected, path, digest(original)
        )
        ps.append(
            Proposal(
                pid,
                "restore.original",
                path,
                digest(files[path]),
                0,
                files[path].decode(),
                original.decode(),
                "Restore the original reviewed resource bytes.",
                "high",
                ("Atomic recovery group.",),
            )
        )
    # A dependency ring enforces all-or-nothing approval with linear storage.
    if len(ps) > 1:
        ps = [
            replace(p, requires=(ps[(i + 1) % len(ps)].id,)) for i, p in enumerate(ps)
        ]
    return Plan(
        book.revision,
        journal.expected,
        None,
        tuple(ps),
        ("Validate and back up before restoring.",),
        tuple(sorted(source)),
        True,
        True,
    )
