"""Generate an accurate CycloneDX 1.5 SBOM with licenses, PURLs, and component role separation.

Distinguishes:
- Application & embedded modules (MIT) + bundled schema vocabularies (BSD-2-Clause / MIT)
- Direct & transitive runtime Python dependencies (with SPDX license & installed metadata)
- Actual bundled native libraries when --dist-dir is provided (with SHA-256 hashes)
- Build / development tools (marked role=build-or-dev-tool, scope=excluded)
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.metadata as ilm
import json
import platform
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app_info
import document_audit
import metadata_normalizer

RUNTIME_PACKAGES = {
    "lxml": ("BSD-3-Clause", "direct-runtime"),
    "pillow": ("MIT-CMU", "direct-runtime"),
    "cryptography": ("Apache-2.0 OR BSD-3-Clause", "direct-runtime"),
    "pypdf": ("BSD-3-Clause", "direct-runtime"),
    "tinycss2": ("BSD-3-Clause", "direct-runtime"),
    "webencodings": ("BSD-3-Clause", "direct-runtime"),
    "truststore": ("MIT", "direct-runtime"),
    "certifi": ("MPL-2.0", "direct-runtime"),
    "cffi": ("MIT", "transitive-runtime"),
    "pycparser": ("BSD-3-Clause", "transitive-runtime"),
}

BUILD_DEV_PACKAGES = {
    "pyinstaller": ("GPL-2.0-or-later WITH Bootloader-exception", "build-tool"),
    "pyinstaller-hooks-contrib": ("Apache-2.0 OR GPL-2.0-or-later", "build-tool"),
    "pytest": ("MIT", "dev-test-tool"),
    "pip-audit": ("Apache-2.0", "dev-security-tool"),
}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _dist_info(pkg_name: str) -> tuple[str, str] | None:
    try:
        dist = ilm.distribution(pkg_name)
    except ilm.PackageNotFoundError:
        return None
    ver = dist.version or ""
    lic_expr = dist.metadata.get("License-Expression") or dist.metadata.get("License") or ""
    if len(lic_expr) > 120 or "\n" in lic_expr:
        lic_expr = ""
    return ver, lic_expr.strip()


def _license_block(spdx_expr: str) -> list[dict]:
    if not spdx_expr:
        return []
    if " OR " in spdx_expr or " WITH " in spdx_expr or " AND " in spdx_expr:
        return [{"expression": spdx_expr}]
    return [{"license": {"id": spdx_expr}}]


def generate_sbom(
    *,
    platform_tag: str = "",
    dist_dir: Path | None = None,
    output_path: Path | None = None,
) -> dict:
    components: list[dict] = []

    # 1. Embedded internal packages & bundled schema vocabularies
    embedded = [
        ("archive_service", app_info.APP_VERSION, "MIT", "embedded-module", "Shared bounded archive reading, security policies & lossless comic conversion"),
        ("epub_audit", document_audit.VERSION, "MIT", "embedded-module", "Native EPUB 2/3 read-only validator"),
        ("document_audit", document_audit.VERSION, "MIT", "embedded-module", "Native FB2/CBZ/CBT read-only validator"),
        ("metadata_normalizer", getattr(metadata_normalizer, "__version__", getattr(metadata_normalizer, "VERSION", "0.2.1")), "MIT", "embedded-module", "Offline metadata normalization & collection analysis"),
        ("epub_appearance", "0.1.0", "MIT", "embedded-module", "EPUB reading appearance planning, contrast evaluation & reversible overlay engine"),
        ("FictionBookGenres.xsd vocabulary", "2.0 (gribuser/fb2@4d3740e3)", "BSD-2-Clause", "bundled-vocabulary", "186 FictionBook 2.0 genre codes (Copyright 2004 Dmitry Gribov)"),
        ("Anansi ComicInfo schema vocabulary", "2.0 (anansi-project/comicinfo@99e1453a)", "MIT", "bundled-vocabulary", "ComicInfo v2.0 XML field mappings"),
    ]
    for name, ver, spdx, role, desc in embedded:
        components.append({
            "type": "library",
            "bom-ref": f"embedded:{name}",
            "name": name,
            "version": ver,
            "description": desc,
            "scope": "required",
            "licenses": _license_block(spdx),
            "properties": [{"name": "epub-metamanager:role", "value": role}],
        })

    # 2. Direct & transitive runtime Python dependencies (strictly verified from active environment)
    for pkg, (fallback_spdx, role) in RUNTIME_PACKAGES.items():
        info = _dist_info(pkg)
        if info is None:
            continue
        ver, meta_lic = info
        spdx = meta_lic or fallback_spdx
        components.append({
            "type": "library",
            "bom-ref": f"pkg:pypi/{pkg}@{ver}",
            "name": pkg,
            "version": ver,
            "purl": f"pkg:pypi/{pkg}@{ver}",
            "scope": "required",
            "licenses": _license_block(spdx),
            "properties": [{"name": "epub-metamanager:role", "value": role}],
        })

    # 3. Runtime interpreter & GUI toolkit
    components.append({
        "type": "framework",
        "bom-ref": f"runtime:python@{platform.python_version()}",
        "name": "CPython",
        "version": platform.python_version(),
        "scope": "required",
        "licenses": _license_block("PSF-2.0"),
        "properties": [{"name": "epub-metamanager:role", "value": "runtime-interpreter"}],
    })
    components.append({
        "type": "library",
        "bom-ref": "runtime:tcltk",
        "name": "Tcl/Tk",
        "version": "8.6",
        "scope": "required",
        "licenses": [{"license": {"name": "Tcl/Tk License"}}],
        "properties": [{"name": "epub-metamanager:role", "value": "runtime-gui-toolkit"}],
    })

    # 4. Build & development tools (clearly separated via scope=excluded & role)
    for pkg, (fallback_spdx, role) in BUILD_DEV_PACKAGES.items():
        info = _dist_info(pkg)
        if info is None:
            continue
        ver, meta_lic = info
        spdx = meta_lic or fallback_spdx
        components.append({
            "type": "library",
            "bom-ref": f"tool:pypi/{pkg}@{ver}",
            "name": pkg,
            "version": ver,
            "purl": f"pkg:pypi/{pkg}@{ver}",
            "scope": "excluded",
            "licenses": _license_block(spdx),
            "properties": [{"name": "epub-metamanager:role", "value": role}],
        })

    # 5. Actual bundled native libraries when inspecting a built distribution directory
    if dist_dir is not None and dist_dir.is_dir():
        native_exts = (".dll", ".pyd", ".so", ".dylib")
        for p in sorted(dist_dir.rglob("*")):
            if not p.is_file() or p.is_symlink():
                continue
            low = p.name.lower()
            if any(low.endswith(ext) or ".so." in low for ext in native_exts):
                rel = p.relative_to(dist_dir).as_posix()
                components.append({
                    "type": "file",
                    "bom-ref": f"native:{rel}",
                    "name": p.name,
                    "scope": "required",
                    "hashes": [{"alg": "SHA-256", "content": _sha256(p)}],
                    "properties": [
                        {"name": "epub-metamanager:role", "value": "bundled-native-binary"},
                        {"name": "epub-metamanager:relative-path", "value": rel},
                    ],
                })

    bom = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, f'{app_info.REPO_URL}@{app_info.APP_VERSION}:{platform_tag}')}",
        "version": 1,
        "metadata": {
            "timestamp": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "component": {
                "type": "application",
                "bom-ref": f"app:{app_info.APP_ARTIFACT_NAME}@{app_info.APP_VERSION}",
                "name": app_info.APP_NAME,
                "version": app_info.APP_VERSION,
                "description": app_info.APP_DESCRIPTION,
                "licenses": _license_block("MIT"),
                "properties": [
                    {"name": "epub-metamanager:target-platform", "value": platform_tag or f"{platform.system()}-{platform.machine()}"},
                    {"name": "epub-metamanager:qa-only-requirements", "value": "requirements-qa.txt (excluded from runtime)"},
                ],
            },
        },
        "components": components,
    }
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(bom, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return bom


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--platform", default="", help="Target platform tag (e.g. Windows-x64, Linux-x64)")
    ap.add_argument("--dist-dir", type=Path, default=None, help="Optional built PyInstaller directory to inventory native binaries")
    ap.add_argument("--output", type=Path, default=ROOT / "packaging" / "sbom.cdx.json")
    args = ap.parse_args()
    bom = generate_sbom(platform_tag=args.platform, dist_dir=args.dist_dir, output_path=args.output)
    print(f"Generated CycloneDX {bom['specVersion']} SBOM ({len(bom['components'])} components) -> {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
