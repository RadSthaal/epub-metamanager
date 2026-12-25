"""Common reporting around isolated native readers. No output persistence."""

import json
import stat
import time
from dataclasses import dataclass, replace
from pathlib import Path

import epub_audit
from epub_audit.model import Limits, Report, Run, Stop

from . import comics, fiction

VERSION = "0.4.1"
DEFAULT = Limits()
FORMATS = ("epub", "fb2.zip", "fb2.gz", "fb2.bz2", "fb2.xz", "fb2", "fbz", "cbz", "cbt", "cb7", "cbr")
__all__ = ["FORMATS", "VERSION", "Limits", "Result", "validate"]


@dataclass
class Result:
    format: str
    validator: str
    elapsed_ms: float
    limitations: tuple[str, ...]
    report: Report

    @property
    def status(self):
        return self.report.status

    @property
    def complete(self):
        return self.report.complete

    @property
    def cancelled(self):
        return self.report.cancelled

    @property
    def diagnostics(self):
        return self.report.diagnostics

    def to_dict(self):
        ds = self.diagnostics
        return dict(
            self.report.to_dict(),
            format=self.format,
            validator=self.validator,
            validator_version=VERSION,
            elapsed_ms=self.elapsed_ms,
            limitations=self.limitations,
            errors=sum(x.severity == "error" for x in ds),
            warnings=sum(x.severity == "warning" for x in ds),
            advisories=sum(x.kind == "advisory" for x in ds),
        )

    def to_json(self):
        return json.dumps(self.to_dict(), indent=2)

    def to_text(self):
        return (
            f"{self.format} | {self.validator} {VERSION} | {self.elapsed_ms:.2f} ms\n"
            + self.report.to_text()
            + "\nScope limits - "
            + ", ".join(self.limitations)
        )


class DocumentRun(Run):
    """Reuse event, location and finding limits without assigning OPF references."""

    def __init__(self, family, reference, *args):
        super().__init__(*args)
        self.family = family
        self.reference = reference

    def issue(self, code, message, at=None, **kwargs):
        section = code.split(".")[0]
        if section == "archive" and code in (
            "archive.duplicate",
            "archive.encrypted",
            "archive.compression",
            "archive.path",
        ):
            kwargs["kind"] = "limitation"
        if section == "archive" and code == "archive.compression":
            message = "Only stored and Deflate ZIP members are supported."
        ref = kwargs.get("spec") or (self.reference if section == self.family else None)
        kwargs["spec"] = ref or ""
        super().issue(code, message, at, **kwargs)
        d = self.out.diagnostics[-1]
        name = code if section == self.family else self.family + "." + code
        self.out.diagnostics[-1] = replace(d, id="native." + name, specification=ref)

    def fail(self, code, message):
        self.stop(self.family + "." + code, message, "violation")

    def error(self, code, message, node=None):
        self.issue(self.family + "." + code, message, node)

    def warn(self, code, message, node=None):
        self.issue(self.family + "." + code, message, node, kind="advisory")


def validate(path, fmt=None, *, limits=DEFAULT, progress=None, cancel=None):
    """Use a trusted stable local path. Supply fmt explicitly for temporary candidates."""
    start = time.perf_counter()
    path = Path(path)
    if fmt is None:
        fmt = next((f for f in FORMATS if path.name.lower().endswith("." + f)), None)
    if fmt not in FORMATS:
        raise ValueError("Unsupported document format")
    if fmt == "epub":
        report = epub_audit.validate(
            path, limits=limits, progress=progress, cancel=cancel
        )
        family = "epub"
        gaps = ("partial EPUB rules", "no full schema or rendering")
    else:
        module = comics if fmt in ("cbz", "cbt", "cb7", "cbr") else fiction
        family = module.FAMILY
        gaps = module.GAPS
        run = DocumentRun(family, module.REFERENCE, limits, progress, cancel)
        report = run.out
        try:
            run.tick("open")
            try:
                if not stat.S_ISREG(path.stat().st_mode):
                    run.stop("engine.io", "Expected a regular file.")
                if fmt in ("cb7", "cbr"):
                    module.inspect_path(run, path, fmt)
                else:
                    with path.open("rb") as stream:
                        size = stream.seek(0, 2)
                        if size > limits.archive:
                            run.stop("limit.archive", "File too large.")
                        stream.seek(0)
                        module.inspect(run, stream, fmt, size)
                run.tick("done", report.members_read, report.members_read)
            except OSError as exc:
                run.stop("engine.io", str(exc))
        except Stop:
            pass
    return Result(
        fmt,
        "native." + family,
        round((time.perf_counter() - start) * 1000, 3),
        gaps,
        report,
    )
