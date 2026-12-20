from epub_audit import Limits, validate

from .fixtures import html, write
from .test_archive import OPF, Case
from .test_links import ONE


class Review(Case):
    def ids(self, **kw):
        return {
            d.id.removeprefix("native.")
            for d in validate(write(self.path, self.data), **kw).diagnostics
        }

    def add(self, path, kind, body):
        self.data["Book/" + path] = body
        self.change(
            OPF,
            "</manifest>",
            f'<item id="r{len(self.data)}" href="{path}" media-type="{kind}"/></manifest>',
        )

    def style(self, text):
        self.add("styles/main.css", "text/css", text)
        self.data[ONE] = html(
            '<h1 id="start">Page</h1>',
            '<link rel="stylesheet" href="styles/main.css"/>',
        )

    def test_namespace(self):
        self.change(ONE, "1999/xhtml", "bad")
        self.check("content.namespace")

    def test_structure(self):
        self.change(ONE, "body", "bad")
        self.check("content.structure")

    def test_heading(self):
        self.data[ONE] = html('<h1 id="start">A</h1><h3>B</h3>', lang="")
        self.assertTrue(
            {"accessibility.heading", "accessibility.language"} <= self.ids()
        )

    def test_alt(self):
        self.data[ONE] = html(
            '<img/><img alt="" title="Cover"/><img alt=""/><img role="presentation"/><img aria-label="Icon"/>'
        )
        r = self.check("accessibility.alt")
        self.assertEqual(len([d for d in r.diagnostics if d.id.endswith("alt")]), 2)

    def test_metadata(self):
        self.check("accessibility.metadata")
        self.change(
            OPF,
            "</metadata>",
            "".join(
                f'<meta property="schema:{k}">value</meta>'
                for k in ("accessMode", "accessibilityFeature", "accessibilityHazard")
            )
            + "</metadata>",
        )
        self.assertNotIn("accessibility.metadata", self.ids())

    def test_script(self):
        self.data[ONE] = html("<script>throw 1</script>")
        self.check("content.active")

    def test_svg(self):
        self.add(
            "pic.svg",
            "image/svg+xml",
            '<svg xmlns="http://www.w3.org/2000/svg"><image href="no.png"/><use href="#unknown"/></svg>',
        )
        self.assertTrue({"reference.missing", "reference.fragment"} <= self.ids())

    def test_css(self):
        self.style(
            """@import "absent.css"; @font-face {src:url('../missing.ttf')} body {background:url(pic.png)}"""
        )
        r = self.check("reference.missing")
        self.assertIn("font target", r.to_text())
        self.assertEqual(sum(d.id.endswith("missing") for d in r.diagnostics), 3)

    def test_lexical(self):
        for text in ("p{", "p { color red; }", "a{color:'x}", "/*", "b{url(x", "a{]"):
            self.style(text)
            self.check("css.syntax")

    def test_css_ignore(self):
        self.style(
            """/* url(absent) */ .a{content:"url(fake)";background:url(data:image/png;base64,abc);color:var(--ink)}"""
        )
        self.assertFalse(
            {"reference.missing", "css.syntax", "appearance.contrast"} & self.ids()
        )

    def test_contrast(self):
        self.style("p {color:#eee;background-color:#fff}")
        r = self.check("appearance.contrast")
        self.assertEqual(r.status, "checked")
        self.assertTrue(all(d.kind == "advisory" for d in r.diagnostics))
        for text in (
            "p{color:#000;background-color:#fff}",
            "p{color:#eee;background-color:var(--bg)}",
            "p{color:#eee;background-color:#fff;opacity:.5}",
        ):
            self.style(text)
            self.assertNotIn("appearance.contrast", self.ids())

    def test_inline(self):
        self.data[ONE] = html(
            '<p id="start" style="color:#777;background-color:#888">Hi</p>',
            "<style>p{background:url(x)}</style>",
        )
        self.assertTrue({"reference.missing", "appearance.contrast"} <= self.ids())

    def test_resource(self):
        for name in ("a.png", "b.png"):
            self.add(name, "image/png", b"GIF89a12345")
        self.assertTrue(
            {
                "resource.signature",
                "resource.unused",
                "resource.duplicate",
                "resource.large_image",
            }
            <= self.ids(limits=Limits(image_warning=10))
        )

    def test_css_used(self):
        self.style("p{background-image:url(../pic.png)}")
        self.add("pic.png", "image/png", b"no decoding")
        self.assertNotIn("resource.unused", self.ids())
