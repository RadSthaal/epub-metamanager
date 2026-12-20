"""Small edition-specific structural checks, deliberately outside any schema engine."""

from .xmlread import OP


def structure(r, root, version):
    required = [OP + "metadata", OP + "manifest", OP + "spine"]
    actual = [n.tag for n in root.children if n.tag in required]
    if len(actual) == 3 and set(actual) == set(required) and actual != required:
        r.issue(
            "package.order",
            "Expected metadata, manifest and spine in that order.",
            root,
        )
    attrs = {"id", "href", "media-type", "fallback"}
    if version == "2.0":
        attrs.update(("fallback-style", "required-namespace", "required-modules"))
    else:
        attrs.update(("properties", "media-overlay"))

    def check(n, allowed):
        for key in n.attrs:
            if key in allowed:
                continue
            if "}" in key:
                r.issue(
                    "package.extension",
                    "Check the namespaced extension against the package schema.",
                    n,
                    kind="advisory",
                )
            else:
                r.issue(
                    "package.attribute",
                    f"Unexpected {key} attribute on {n.tag.split('}')[-1]}.",
                    n,
                )

    for manifest in root.find(OP + "manifest"):
        check(manifest, {"id"})
        for i, n in enumerate(manifest.children):
            if i % 256 == 0:
                r.tick()
            if n.tag != OP + "item":
                r.issue(
                    "package.manifest_child",
                    "Expected an OPF item element in the manifest.",
                    n,
                )
                continue
            check(n, attrs)
            if n.children or n.text:
                r.issue("package.item_content", "Manifest items must be empty.", n)
    for spine in root.find(OP + "spine"):
        for n in spine.children:
            if n.tag != OP + "itemref":
                r.issue(
                    "package.spine_child", "Expected an OPF itemref in the spine.", n
                )
