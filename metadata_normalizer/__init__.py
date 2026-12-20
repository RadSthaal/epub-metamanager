from .collection import Collection, analyze_collection
from .core import FORMATS, Finding, Proposal, Report, Review, detached, fresh
from .profiles import Profile, load_profile, profile
from .rules import scan

__all__ = [
    "FORMATS",
    "Collection",
    "Finding",
    "Profile",
    "Proposal",
    "Report",
    "analyze",
    "analyze_collection",
    "apply",
    "fresh",
    "load_profile",
    "profile",
    "propose",
]


def analyze(record, fmt, config=None):
    if config is None:
        config = profile()
    if type(config) != Profile:
        raise ValueError("Use profile() or load_profile()")
    r = Review(record, fmt, load_profile(config.to_json()))
    scan(r)
    return r.report()


def propose(record, fmt, config=None):
    return analyze(record, fmt, config).proposals


def apply(record, report, selected, *, reviewed=False):
    if not fresh(record, report):
        raise ValueError("Metadata has changed")
    current = analyze(record, report.format, load_profile(report.profile_json))
    if current != report:
        raise ValueError("Stale or modified review")
    return detached(record, current, selected, reviewed)
