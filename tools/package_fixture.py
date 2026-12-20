"""Generate one disposable cover fixture for CI package smoke tests."""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from epub_metadata import Book
from tools.epubcheck_compat_runner import build_synthetic_fixtures, synthetic_cover_png

if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as root:
        _, path = build_synthetic_fixtures(Path(root))
        book = Book(path)
        book.set_cover(synthetic_cover_png())
        book.save(backup=False)
        with Path('smoke_cover.epub').open('xb') as dest:
            dest.write(path.read_bytes())
