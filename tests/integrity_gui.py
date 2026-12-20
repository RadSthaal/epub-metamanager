"""Fresh Tk interpreter per test. Use a small high-DPI display for finding 26."""

import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pypdf import PdfWriter

import dialogs
import epub_metadata as em
import gui
import providers
from tools.epubcheck_compat_runner import build_synthetic_fixtures


def widgets(root):
    for w in root.winfo_children():
        yield w
        yield from widgets(w)


def buttons(root):
    return {w.cget("text"): w for w in widgets(root) if w.winfo_class() == "TButton"}


def check(app, root, which):
    if which == "26":
        _, p = build_synthetic_fixtures(root)
        app.load_paths([p], async_load=False)
        app.update()
        for action, expected in (
            (dialogs.open_content_cleanup, ["Close", "Apply Selected Cleanup…"]),
            (dialogs.open_review_all_changes, ["Close"]),
            (dialogs.open_validate_documents, ["Validate", "Close"]),
            (dialogs.open_normalize_metadata, ["Analyze", "Apply Approved to Staged", "Close"]),
            (dialogs.open_collection_consistency, ["Analyze", "Close"]),
        ):
            action(app)
            app.update()
            dlg = app._open_dialogs[-1]
            btn = buttons(dlg)
            for name in expected:
                w = btn[name]
                assert (
                    w.winfo_ismapped() and w.winfo_width() >= w.winfo_reqwidth() - 4
                ), name
            dlg.destroy()
        return
    p = root / "case.pdf"
    pdf = PdfWriter()
    pdf.add_blank_page(width=200, height=300)
    pdf.write(str(p))
    app.load_paths([p], async_load=False)
    app.update()
    book = next(iter(app.books.values()))
    calls = []

    def mock(*a, **kw):
        calls.append(True)
        return providers.LookupResult(
            "Mock",
            "ok",
            record=providers.MetadataRecord(
                series="Proposed series", edition_verified=True
            ),
        )

    app.provider.lookup = mock
    dialogs.open_extended_batch_lookup(app)
    btn = buttons(app._open_dialogs[-1])
    done = []

    def finish():
        if btn["Start Lookup"].instate(["disabled"]):
            app.after(30, finish)
            return
        with patch.object(dialogs.messagebox, "showinfo", return_value="ok"):
            btn["Apply Staged Updates"].invoke()
        done.append(True)
        app.quit()

    app.after(100, btn["Start Lookup"].invoke)
    app.after(250, finish)
    app.after(8000, app.quit)
    app.mainloop()
    assert done and calls and not book.fields["series"] and not book.dirty


if __name__ == "__main__":
    root = Path(sys.argv[1])
    em.configure_paths(config_dir_override=root / "config")
    app = gui.App(skip_wizard=True)
    try:
        check(app, root, sys.argv[2])
    finally:
        app.destroy()
