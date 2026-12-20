"""Public values and per-invocation state. No global document cache."""

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, field


@dataclass(frozen=True, slots=True)
class Limits:
    archive: int = 256 << 20
    directory: int = 4 << 20
    entries: int = 4096
    member: int = 64 << 20
    total: int = 384 << 20
    ratio: int = 250
    xml: int = 4 << 20
    css: int = 1 << 20
    css_total: int = 8 << 20
    nodes: int = 50000
    depth: int = 96
    references: int = 60000
    anchors: int = 100000
    diagnostics: int = 300
    roots: int = 8
    image_warning: int = 4 << 20

    def __post_init__(self):
        if any(type(n) is not int or n < 1 for n in asdict(self).values()):
            raise ValueError("Limits must be positive integers")


@dataclass(frozen=True, slots=True)
class Diagnostic:
    id: str
    severity: str
    category: str
    message: str
    version: str | None
    resource: str | None
    line: int | None
    column: int | None
    specification: str | None
    kind: str
    suggestion: str | None = None


@dataclass
class Report:
    versions: dict[str, str] = field(default_factory=dict)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    complete: bool = True
    cancelled: bool = False
    truncated: bool = False
    members_read: int = 0
    bytes_read: int = 0

    @property
    def status(self):
        if self.cancelled:
            return "cancelled"
        if not self.complete:
            return "incomplete"
        return (
            "errors"
            if any(d.severity == "error" for d in self.diagnostics)
            else "checked"
        )

    def to_dict(self):
        return dict(asdict(self), status=self.status, format_version=1)

    def to_json(self):
        return json.dumps(self.to_dict(), indent=2)

    def to_text(self):
        lines = [
            f"{self.status} | {len(self.diagnostics)} findings | {self.members_read} members read"
        ]
        for d in self.diagnostics:
            loc = d.resource or "(archive)"
            if d.line:
                loc += f":{d.line}:{d.column or 1}"
            lines.append(f"{d.severity.upper()} {d.id} [{d.kind}] {loc}  {d.message}")
            if d.suggestion:
                lines.append(f"  Try {d.suggestion}")
        if self.truncated:
            lines.append("Finding limit reached. Validation stopped.")
        return "\n".join(lines)


class Stop(Exception):
    """Stop one validation without hiding caller exceptions."""


Progress = Callable[[str, int, int], None]
Cancel = Callable[[], bool]


def clean(s, length=320):
    if s is None:
        return None
    return "".join(c if c.isprintable() else "?" for c in s[:length]) + (
        "…" if len(s) > length else ""
    )


class Run:
    def __init__(self, limits, progress, cancel):
        self.lim = limits
        self.progress = progress
        self.cancel = cancel
        self.out = Report()
        self.version = None
        self.path = None

    def tick(self, phase=None, done=0, total=0):
        if phase and self.progress:
            self.progress(phase, done, total)
        if self.cancel and self.cancel():
            self.out.cancelled = True
            self.out.complete = False
            raise Stop

    def issue(
        self,
        code,
        message,
        at=None,
        *,
        path=None,
        kind="violation",
        spec=None,
        fix=None,
        severity=None,
    ):
        if len(self.out.diagnostics) >= self.lim.diagnostics:
            self.out.truncated = True
            self.out.complete = False
            raise Stop
        category = code.partition(".")[0]
        if spec is None and kind == "violation":
            spec = "https://www.w3.org/TR/epub-33/"
            if self.version == "2.0" and category not in ("archive", "container"):
                part = (
                    "OPF"
                    if category in ("package", "metadata", "navigation")
                    else "OPS"
                )
                spec = f"https://idpf.org/epub/20/spec/{part}_2.0.1_draft.htm"
        self.out.diagnostics.append(
            Diagnostic(
                "native." + code,
                severity or ("warning" if kind == "advisory" else "error"),
                category,
                clean(message),
                self.version,
                clean(path if path is not None else self.path, 1024),
                getattr(at, "line", None),
                getattr(at, "column", None),
                spec,
                kind,
                fix,
            )
        )

    def stop(self, code, message, kind="limitation"):
        self.out.complete = False
        if code.startswith("limit."):
            key = code.partition(".")[2]
            amount = getattr(self.lim, key, None)
            if key == "directory":
                message += f" Limits of {self.lim.entries} entries and {self.lim.directory} bytes."
            elif amount:
                message += f" Configured limit {amount}."
        self.issue(code, message, kind=kind)
        raise Stop
