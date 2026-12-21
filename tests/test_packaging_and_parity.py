"""Stage E regression tests: H02 packaging notices, H03 review archive completeness, S11 language-aware sort, and SBOM accuracy."""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import app_info
import batch
import epub_metadata as em
import normalization as nm
from tests.test_integrity_contract import build_synthetic_fixtures

SRC = Path(em.__file__).resolve().parent


def _load_mod(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_pkg_fixture(tmp_path: Path, platform_tag: str, drop_notice: str | None = None):
    mod = _load_mod("package_release_test", SRC / "packaging" / "package_release.py")
    mod.ROOT = tmp_path
    for doc in ("LICENSE", "PRIVACY.md", "THIRD_PARTY_NOTICES.md", "packaging/sbom.cdx.json"):
        dst = tmp_path / doc
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SRC / doc, dst)
    shutil.copytree(SRC / "LICENSES", tmp_path / "LICENSES")
    if drop_notice:
        (tmp_path / drop_notice).unlink()
    app = tmp_path / "dist" / (app_info.APP_NAME + (".app" if platform_tag.startswith("macOS") else ""))
    app.mkdir(parents=True)
    (app / "dummy").write_bytes(b"fixture")
    return mod


# ---------------------------------------------------------------------------
# H02: Mandatory license notices enforced at build & archive verification
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "missing_rel",
    [
        "LICENSES/BSD-2-Clause-FictionBook.txt",
        "LICENSES/MIT-Anansi-ComicInfo.txt",
        "LICENSES/MIT-EPUB-MetaManager.txt",
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
    ],
)
def test_h02_missing_mandatory_notice_fails_packaging_before_checksums(tmp_path, missing_rel):
    mod = _make_pkg_fixture(tmp_path, "Linux-x64", drop_notice=missing_rel)
    with pytest.raises((FileNotFoundError, ValueError)):
        mod.package_release("Linux-x64")
    assert not list((tmp_path / "release").glob("*.sha256"))


@pytest.mark.parametrize("platform_tag", ["Linux-x64", "Windows-x64", "macOS-x64", "macOS-arm64"])
def test_h02_all_platforms_include_and_verify_all_mandatory_notices(tmp_path, platform_tag):
    mod = _make_pkg_fixture(tmp_path, platform_tag)
    arch, _sha = mod.package_release(platform_tag)
    names = mod.verify_archive(arch)
    for lic in ("MIT-EPUB-MetaManager.txt", "BSD-2-Clause-FictionBook.txt", "MIT-Anansi-ComicInfo.txt"):
        assert any(n.endswith(f"/LICENSES/{lic}") for n in names)


# ---------------------------------------------------------------------------
# H03: Generated review archive includes all packages & notices and runs standalone
# ---------------------------------------------------------------------------

def test_h03_review_archive_includes_all_packages_notices_and_imports_cleanly(tmp_path):
    mod = _load_mod("build_review_test", SRC / "packaging" / "build_review_package.py")
    tree = tmp_path / "tree"
    # Copy clean source tree excluding local dev artifacts
    ignore = shutil.ignore_patterns(
        ".git", ".venv", ".dev_tmp", ".epubcheck_reports", ".vt_reports",
        "release", "dist", "build", "__pycache__", ".pytest_cache", "*.zip",
    )
    shutil.copytree(SRC, tree, ignore=ignore)
    mod.ROOT = tree
    zip_path, _sha, names = mod.build_review_package()

    included = {s.split("/", 1)[1] for s in names}
    required = {
        p.relative_to(SRC).as_posix()
        for folder in ("LICENSES", "document_audit", "epub_audit", "metadata_normalizer")
        for p in (SRC / folder).rglob("*")
        if p.suffix in (".py", ".txt") and "__pycache__" not in p.parts
    }
    assert sorted(required - included) == []

    # Extract to an isolated directory and verify imports WITHOUT the repo checkout on PYTHONPATH
    extracted = tmp_path / "extracted"
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(extracted)
    root_dir = next(extracted.iterdir())
    check_code = (
        f"import sys; from pathlib import Path; "
        f"src_r = Path({str(SRC)!r}).resolve(); "
        f"sys.path = [{str(root_dir)!r}] + [p for p in sys.path if not p or Path(p).resolve() != src_r]; "
        "import epub_metadata, documents, native_validation, normalization, document_audit, epub_audit, metadata_normalizer; "
        f"assert Path(epub_metadata.__file__).resolve().parent == Path({str(root_dir)!r}).resolve(); "
        f"assert Path(document_audit.__file__).resolve().is_relative_to(Path({str(root_dir)!r}).resolve()); "
        "print('CLEAN_REVIEW_IMPORT_OK')"
    )
    cp = subprocess.run(
        [sys.executable, "-c", check_code],
        cwd=str(root_dir),
        env={k: v for k, v in __import__("os").environ.items() if k != "PYTHONPATH"},
        capture_output=True, text=True, timeout=20,
    )
    assert cp.returncode == 0, cp.stderr
    assert "CLEAN_REVIEW_IMPORT_OK" in cp.stdout
    # Also verify pytest collects cleanly from the freshly extracted archive
    cp_col = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "tests"],
        cwd=str(root_dir),
        env={k: v for k, v in __import__("os").environ.items() if k != "PYTHONPATH"},
        capture_output=True, text=True, timeout=30,
    )
    assert cp_col.returncode == 0, cp_col.stderr


# ---------------------------------------------------------------------------
# S11: Language-aware title sorting parity with batch.generate_title_sort
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "title,lang,expected",
    [
        ("Die Hard", "en", "Die Hard"),
        ("The Great Gatsby", "en", "Great Gatsby, The"),
        ("Die Verwandlung", "de", "Verwandlung, Die"),
        ("En man som heter Ove", "sv", "man som heter Ove, En"),
    ],
)
def test_s11_language_aware_title_sort_matches_batch_command(tmp_path, title, lang, expected):
    p = build_synthetic_fixtures(tmp_path)[1]
    b = em.Book(p)
    b.fields.update(title=title, language=lang, title_sort="")
    plan = nm.analyze_book(b, em.DEFAULTS, profile_name="standard")
    pr = next(x for x in plan.proposals if x.rule_id == "title.sort")
    assert pr.review_required is True
    assert pr.proposed == expected
    assert pr.proposed == batch.generate_title_sort(title, lang, em.DEFAULTS["title_sort_articles"])


def test_sbom_generator_records_licenses_and_separates_roles(tmp_path):
    mod = _load_mod("gen_sbom_test", SRC / "packaging" / "generate_sbom.py")
    out = tmp_path / "sbom.cdx.json"
    bom = mod.generate_sbom(platform_tag="Test-x64", output_path=out)
    assert bom["bomFormat"] == "CycloneDX"
    comps = {c["name"]: c for c in bom["components"]}
    for rt in ("lxml", "pillow", "cryptography", "pypdf"):
        assert rt in comps
        assert comps[rt]["scope"] == "required"
        assert comps[rt]["licenses"]
    assert "FictionBookGenres.xsd vocabulary" in comps
    assert comps["FictionBookGenres.xsd vocabulary"]["licenses"] == [{"license": {"id": "BSD-2-Clause"}}]
    if "pytest" in comps:
        assert comps["pytest"]["scope"] == "excluded"
