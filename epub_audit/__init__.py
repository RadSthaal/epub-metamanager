"""Offline inspection of an EPUB or a closed temporary candidate."""

from pathlib import Path
from stat import S_ISREG

from .model import Cancel, Diagnostic, Limits, Progress, Report, Run, Stop
from .package import inspect

__all__ = ["Diagnostic", "Limits", "Report", "validate"]


_DEFAULT_LIMITS = Limits()


def validate(
    path: str | Path,
    *,
    limits: Limits = _DEFAULT_LIMITS,
    progress: Progress | None = None,
    cancel: Cancel | None = None,
) -> Report:
    run = Run(limits, progress, cancel)
    try:
        run.tick("open")
        try:
            if not S_ISREG(Path(path).stat().st_mode):
                run.stop("engine.io", "Expected a regular local file.")
            with open(path, "rb") as stream:
                inspect(run, stream)
        except OSError as exc:
            run.stop("engine.io", str(exc))
    except Stop:
        pass
    return run.out
