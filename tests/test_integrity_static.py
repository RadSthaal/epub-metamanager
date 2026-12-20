"""Small bounded probes from the audit's static review. All data is synthetic."""
import io
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from lxml import etree

import content_cleanup as cleanup
import documents
import epub_metadata as em
import providers
from test_integrity_contract import CHAPTER, OPF, epub, rewrite


def test_preflight_before_crc(epub, monkeypatch):
    monkeypatch.setattr(em, "MAX_ARCHIVE_ENTRIES", 1)
    with patch.object(zipfile.ZipFile, "testzip", side_effect=AssertionError("too early")):
        assert not em.validate_epub(epub)["ok"]


def test_nested_pdf_signature():
    field = {"/Kids": [{"/FT": "/Sig"}]}
    form = {"/Fields": [field]}
    reader = SimpleNamespace(trailer={"/Root": {"/AcroForm": form}})
    assert documents._detect_pdf_signature(reader)
    field["/Kids"] = [field]
    assert not documents._detect_pdf_signature(reader)


def test_xmp_read_failure_is_not_absence():
    class Broken:
        def get_data(self):
            raise OSError("read")

    reader = SimpleNamespace(trailer={"/Root": {"/Metadata": Broken()}})
    with pytest.raises(em.EpubError):
        documents._read_xmp_bytes(reader)


@pytest.mark.parametrize("cause", ["permission", "invalid", "wrong_type"])
def test_settings_fallback_not_autosaved(tmp_path, cause):
    path = tmp_path / "settings.json"
    payload = {"permission": b'{"backup":false}', "invalid": b"{", "wrong_type": b"[]"}[cause]
    path.write_bytes(payload)
    if cause == "permission":
        with patch.object(Path, "read_text", side_effect=PermissionError()):
            settings = em.load_settings(path)
    else:
        settings = em.load_settings(path)
    assert settings["backup"]
    settings["theme"] = "dark"
    assert not em.save_settings(settings, path)
    assert path.read_bytes() == payload
    path.write_text("{}", encoding="utf-8")
    assert em.save_settings(em.load_settings(path), path)


def test_cleanup_preserves_mixed_text_after_promotion(epub):
    rewrite(epub, {CHAPTER: lambda b: b.replace(
        b"</body>", b"<p>Start <span>Limited deal</span> end of story.</p></body>")})
    book = em.Book(epub)
    options = {"promo_phrases": ["limited deal"]}
    hits = cleanup.scan_epub_content(book, "", options)
    hit = next(f for f in hits if f.before == "Limited deal")
    cleanup.apply_content_cleanup(book, "", options, {hit.finding_id})
    with zipfile.ZipFile(epub) as z:
        xml = z.read(CHAPTER)
        assert b"end of story" in xml and b"Limited deal" not in xml


def test_cleanup_overlay_anchor(epub):
    rewrite(epub, {
        CHAPTER: lambda b: b.replace(
            b"</body>", b'<p><a id="cue" href="https://example.org/ad">Story</a></p></body>'),
        OPF: lambda b: b.replace(
            b"</manifest>", b'<item href="timing.smil" id="t" media-type="application/smil+xml"/></manifest>'),
        "OEBPS/timing.smil": b'<smil xmlns="http://www.w3.org/ns/SMIL"><body><par><text src="ch1.xhtml#cue"/></par></body></smil>',
    })
    book = em.Book(epub)
    hits = cleanup.scan_epub_content(book, "example.org")
    assert hits
    cleanup.apply_content_cleanup(book, "example.org", {}, {f.finding_id for f in hits})
    with zipfile.ZipFile(epub) as z:
        root = etree.fromstring(z.read(CHAPTER))
        assert root.xpath('//*[@id="cue" and not(@href)]/text()') == ["Story"]


def test_json_transport_limits():
    req = urllib.request.Request("https://example.org/data")
    with pytest.raises(urllib.error.URLError):
        providers._SameOrigin().redirect_request(req, None, 302, "", {}, "https://example.net/data")

    class Short(io.BytesIO):
        def read(self, size):
            return super().read(min(2, size))

    assert providers._json_response(Short(b'{"a":1}')) == {"a": 1}
    with pytest.raises(ValueError, match="exceeds"):
        providers._json_response(io.BytesIO(b" " * (8 * 1024 * 1024 + 1)))


def test_bounded_epubcheck_report(tmp_path):
    import dialogs

    p = tmp_path / "report"
    p.write_bytes(b"0123456789")
    with patch.object(Path, "read_bytes", side_effect=AssertionError("unbounded")):
        assert dialogs._read_diagnostic(p, 4, truncate=True) == "0123"
        with pytest.raises(ValueError, match="size limit"):
            dialogs._read_diagnostic(p, 4)
