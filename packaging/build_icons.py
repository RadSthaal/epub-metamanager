"""Reproducibly generate Windows (.ico), Linux (.png), and macOS (.icns) icons from root icon.png.

Never modifies the original icon.png. Preserves aspect ratio and transparency.
"""
import io, struct, sys
from pathlib import Path
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / 'icon.png'
ASSETS = ROOT / 'assets'

WIN_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
LINUX_SIZES = [16, 24, 32, 48, 64, 128, 256, 512]
# macOS ICNS PNG-based OSType chunks (10.7+ standard + Retina @2x)
ICNS_TYPES = [
    (b'icp4', 16), (b'icp5', 32), (b'icp6', 64), (b'ic07', 128),
    (b'ic08', 256), (b'ic09', 512), (b'ic10', 1024),
    (b'ic11', 32), (b'ic12', 64), (b'ic13', 256), (b'ic14', 512),
]


def _square_rgba(im, size):
    """Resize preserving aspect ratio onto a transparent square canvas."""
    im = im.convert('RGBA')
    w, h = im.size
    scale = min(size / w, size / h)
    nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
    resized = im.resize((nw, nh), Image.Resampling.LANCZOS)
    canvas = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    canvas.paste(resized, ((size - nw) // 2, (size - nh) // 2), resized)
    return canvas


def build_icns(im, out_path):
    """Write a valid Apple ICNS container with PNG chunks for standard and Retina sizes."""
    chunks = []
    for ostype, px in ICNS_TYPES:
        buf = io.BytesIO()
        _square_rgba(im, px).save(buf, format='PNG', optimize=True)
        data = buf.getvalue()
        chunks.append(ostype + struct.pack('>I', len(data) + 8) + data)
    body = b''.join(chunks)
    out_path.write_bytes(b'icns' + struct.pack('>I', len(body) + 8) + body)


def build_all(src=SRC, out_dir=ASSETS):
    if not src.exists():
        raise FileNotFoundError(f'Source logo not found: {src}')
    out_dir.mkdir(parents=True, exist_ok=True)
    linux_dir = out_dir / 'icons'
    linux_dir.mkdir(parents=True, exist_ok=True)

    with Image.open(src) as im:
        im.load()
        base = im.convert('RGBA')

    # Master 256px PNG for Tk iconphoto & About dialog
    _square_rgba(base, 256).save(out_dir / 'app_icon.png', format='PNG', optimize=True)

    # Multi-resolution Windows ICO (16..256) using BMP/DIB frames for full Win32 & Tk 8.6 iconbitmap() compatibility
    # (Pillow defaults to bitmap_format='png', which Tk 8.6's tkWinWm.c cannot decode for small/taskbar icons.)
    base_256 = _square_rgba(base, 256)
    base_256.save(out_dir / 'app_icon.ico', format='ICO', sizes=WIN_SIZES, bitmap_format='bmp')

    # Linux hicolor PNG set
    for px in LINUX_SIZES:
        _square_rgba(base, px).save(linux_dir / f'icon_{px}x{px}.png', format='PNG', optimize=True)

    # macOS ICNS
    build_icns(base, out_dir / 'app_icon.icns')
    print(f'Generated icons from {src.name} ({base.size[0]}x{base.size[1]}, {im.mode}) into {out_dir}')


if __name__ == '__main__':
    build_all()
