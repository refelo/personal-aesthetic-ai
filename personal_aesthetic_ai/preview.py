"""Consent is checked by the caller for each input, including contact sheets."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Callable

from .project import Project


def _thumb(data: bytes, size: int):
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "GIF", "WEBP", "BMP", "TIFF")) as im:
        if im.width * im.height > 48_000_000:
            raise ValueError("请先为超大图片准备预览副本")
        im.thumbnail((size, size), Image.Resampling.LANCZOS)
        upright = ImageOps.exif_transpose(im)
        rgba = upright.convert("RGBA")
        image = Image.new("RGB", rgba.size, (248, 248, 248))
        image.paste(rgba, mask=rgba.getchannel("A"))
    return image


def _jpeg(image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=87, optimize=True)
    return buffer.getvalue()


def image_bytes(data: bytes) -> bytes:
    with _thumb(data, 1024) as image:
        return _jpeg(image)


def contact_sheet(rows: list[dict], fetch: Callable[[str], bytes]) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    if not 1 <= len(rows) <= 50:
        raise ValueError("联系表需要 1–50 张已获准预览的图片")
    cols = min(5, len(rows))
    cell = 272
    sheet = Image.new("RGB", (cols * cell, ((len(rows) + cols - 1) // cols) * cell), "#f5f4ee")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=21)
    for pos, row in enumerate(rows):
        x, y = (pos % cols) * cell, (pos // cols) * cell
        with _thumb(fetch(row["asset_id"]), cell - 12) as thumb:
            sheet.paste(thumb, (x + (cell - thumb.width) // 2, y + (cell - thumb.height) // 2))
        draw.rounded_rectangle((x + 9, y + 9, x + 53, y + 42), 5, fill="#132b2c")
        draw.text((x + 31, y + 25), str(row["number"]), font=font, fill="white", anchor="mm")
    return _jpeg(sheet)


def save_preview(project: Project, target: Path, data: bytes) -> str:
    output = project.guard_output(target)
    if output.suffix.lower() not in {".jpg", ".jpeg"}:
        raise ValueError("预览文件名须以 .jpg 或 .jpeg 结尾")
    with output.open("xb") as stream:
        stream.write(data)
    return str(output)
