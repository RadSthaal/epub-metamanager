"""Generate a 1280x640 GitHub social preview image from root icon.png and app_info.py.

Run this script after finalizing APP_NAME and APP_DESCRIPTION in app_info.py.
"""
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import app_info


def build_social_preview(out_path=None):
    src = ROOT / 'icon.png'
    if not src.is_file():
        raise FileNotFoundError(f'Source icon not found: {src}')
    out = Path(out_path or (ROOT / 'assets' / 'social_preview.png'))
    out.parent.mkdir(parents=True, exist_ok=True)

    canvas = Image.new('RGB', (1280, 640), (24, 30, 42))
    draw = ImageDraw.Draw(canvas)
    # Subtle accent bar
    draw.rectangle([0, 0, 1280, 10], fill=(30, 111, 217))
    draw.rectangle([0, 630, 1280, 640], fill=(30, 111, 217))

    icon = Image.open(src).convert('RGBA')
    icon.thumbnail((340, 340), Image.Resampling.LANCZOS)
    canvas.paste(icon, (96, (640 - icon.height) // 2), icon)

    try:
        title_font = ImageFont.truetype('arialbd.ttf', 54)
        sub_font = ImageFont.truetype('arial.ttf', 28)
        tag_font = ImageFont.truetype('arial.ttf', 22)
    except OSError:
        title_font = sub_font = tag_font = ImageFont.load_default()

    draw.text((480, 195), app_info.APP_NAME, fill=(240, 244, 250), font=title_font)
    draw.text((480, 275), 'Lightweight, offline-first EPUB & PDF metadata editor', fill=(185, 198, 218), font=sub_font)
    draw.text((480, 340), 'Windows  ·  Linux  ·  macOS  ·  Atomic Saves  ·  Backups  ·  No Telemetry',
              fill=(125, 175, 245), font=tag_font)
    canvas.save(out, format='PNG', optimize=True)
    return out


if __name__ == '__main__':
    p = build_social_preview()
    print(f'Generated social preview: {p}')
