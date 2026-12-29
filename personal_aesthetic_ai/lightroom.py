"""Read global Camera Raw settings and compare two local sRGB exports."""

import base64
import io
import os
import re
import stat
import struct
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

_CRS = "{http://ns.adobe.com/camera-raw-settings/1.0/}"
_RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
_META = "{adobe:ns:meta/}xmpmeta"
_APP1 = b"http://ns.adobe.com/xap/1.0/\0"
_FIELDS = set(
    """Temperature Tint IncrementalTemperature IncrementalTint Exposure2012
    Contrast2012 Highlights2012 Shadows2012 Whites2012 Blacks2012 Texture Clarity2012
    Dehaze Vibrance Saturation ParametricShadows ParametricDarks ParametricLights
    ParametricHighlights SplitToningShadowHue SplitToningShadowSaturation
    SplitToningHighlightHue SplitToningHighlightSaturation SplitToningBalance
    ColorGradeBlending ColorGradeShadowLum ColorGradeHighlightLum ColorGradeMidtoneHue
    ColorGradeMidtoneSat ColorGradeMidtoneLum ColorGradeGlobalHue ColorGradeGlobalSat
    ColorGradeGlobalLum CropTop CropLeft CropBottom CropRight CropAngle""".split()
)
_FIELDS.update(
    channel + "Adjustment" + color
    for channel in ("Hue", "Saturation", "Luminance")
    for color in "Red Orange Yellow Green Aqua Blue Purple Magenta".split()
)


def _check(path: Path, *, new: bool = False) -> None:
    if ".." in path.parts or (
        os.name == "nt"
        and (
            path.drive.startswith("\\")
            or any(":" in part for part in path.parts if part != path.anchor)
        )
    ):
        raise ValueError("请使用本地文件路径，避免上级目录跳转")
    path = path.absolute()
    for parent in reversed(path.parents):
        info = parent.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("目录不能为链接或重解析点")
    try:
        info = path.lstat()
    except FileNotFoundError:
        if new:
            return
        raise
    if new:
        raise FileExistsError("输出已存在，请另选文件")
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("仅支持无链接的普通文件")


class _XmpTree(ET.TreeBuilder):
    _depth = 0

    def start(self, tag, attrs):
        self._depth += 1
        if self._depth > 64:
            raise ValueError("XMP 嵌套过深")
        return super().start(tag, attrs)

    def end(self, tag):
        self._depth -= 1
        return super().end(tag)

    def start_ns(self, prefix, uri):
        if len(uri) > 512:
            raise ValueError("XMP 命名空间过长")

    def doctype(self, name, pubid, system):
        raise ValueError("XMP 不允许 DTD")


def _properties(desc: ET.Element):
    yield from desc.items()
    for child in desc:
        # Structured values and resource references are not global scalars.
        if not len(child) and not child.attrib:
            yield child.tag, child.text


def _settings(packet: bytes) -> dict:
    # Restrict the encoding before parsing so a DTD cannot hide in UTF-16.
    if b"\0" in packet or b"<!DOCTYPE" in packet:
        raise ValueError("拒绝含 DTD 或空字节的 XMP")
    try:
        root = ET.fromstring(packet.decode("utf-8-sig"), parser=ET.XMLParser(target=_XmpTree()))
    except (UnicodeError, ET.ParseError) as exc:
        raise ValueError("无效的 UTF-8 XMP") from exc
    if root.tag == _META:
        roots = root.findall(_RDF + "RDF")
        if len(roots) != 1:
            raise ValueError("XMP 应包含唯一的 RDF 根节点")
        root = roots[0]
    if root.tag != _RDF + "RDF":
        raise ValueError("缺少 XMP 的 RDF 根节点")
    settings = {}
    for desc in root.findall(_RDF + "Description"):
        # Nested descriptions may refer to masks, history, or other resources.
        if desc.get(_RDF + "about") or any(
            _RDF + key in desc.attrib for key in ("ID", "nodeID", "resource")
        ):
            continue
        for key, raw in _properties(desc):
            if not key.startswith(_CRS):
                continue
            name = key[len(_CRS) :]
            if name not in _FIELDS and name != "WhiteBalance":
                continue
            text = (raw or "").strip()
            if name == "WhiteBalance":
                if text not in {
                    "As Shot",
                    "Auto",
                    "Daylight",
                    "Cloudy",
                    "Shade",
                    "Tungsten",
                    "Fluorescent",
                    "Flash",
                    "Custom",
                }:
                    continue
                value = text
            elif re.fullmatch(r"[+-]?[0-9]{1,6}(?:\.[0-9]{1,8})?", text):
                value = float(text)
            else:
                raise ValueError(f"无效参数：{name}")
            if name in settings and settings[name] != value:
                raise ValueError(f"参数冲突：{name}")
            settings[name] = value
    return settings


def _oriented_rgb(image: Image.Image) -> Image.Image:
    # Pillow's getexif() can infer orientation from a raw XMP text match.
    # Use only the EXIF IFD, including for mirrored orientations.
    exif = Image.Exif()
    if "exif" in image.info:
        exif.load(image.info["exif"])
    orientation = exif.get(274, 1)
    if not isinstance(orientation, int) or not 1 <= orientation <= 8:
        raise ValueError("无效的 EXIF 方向")
    transform = {
        2: Image.Transpose.FLIP_LEFT_RIGHT,
        3: Image.Transpose.ROTATE_180,
        4: Image.Transpose.FLIP_TOP_BOTTOM,
        5: Image.Transpose.TRANSPOSE,
        6: Image.Transpose.ROTATE_270,
        7: Image.Transpose.TRANSVERSE,
        8: Image.Transpose.ROTATE_90,
    }.get(orientation)
    rgb = image.transpose(transform) if transform is not None else image.copy()
    rgb.info.clear()
    return rgb if rgb.mode == "RGB" else rgb.convert("RGB")


def _measure(rgb: Image.Image) -> dict:
    count = rgb.width * rgb.height
    hist = rgb.convert("L").histogram()
    quantiles = {}
    total = 0
    for level, frequency in enumerate(hist):
        total += frequency
        for q in (5, 50, 95):
            if total * 100 >= count * q:
                quantiles.setdefault(f"p{q}", level)
    red, green, blue = ImageStat.Stat(rgb).mean
    r, g, b = rgb.split()
    maximum = ImageChops.lighter(ImageChops.lighter(r, g), b)
    highlights = sum(hist[224:])
    return {
        "luma": quantiles,
        "shadow_pct": round(100 * sum(hist[:32]) / count, 4),
        "highlight_pixels": highlights,
        "highlight_pct": round(100 * highlights / count, 4),
        "near_white_pct": round(100 * sum(hist[250:]) / count, 4),
        "channel_255_pct": round(100 * maximum.histogram()[255] / count, 4),
        "red_minus_green": round(red - green, 2),
        "blue_minus_green": round(blue - green, 2),
    }


def _read(path: Path, *, preview: bool = False) -> tuple[dict, str]:
    suffix = path.suffix.lower()
    sidecar = suffix == ".xmp" and not preview
    if not sidecar and suffix not in {".jpg", ".jpeg"}:
        raise ValueError("对照仅接受 JPEG；单文件分析另支持 XMP")
    _check(path)
    limit = (1 if sidecar else 64) * 1024**2
    with path.open("rb") as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError("输入超过大小限制")
    if sidecar:
        return {"kind": "xmp", "settings": _settings(data)}, ""
    if not data.endswith(b"\xff\xd9"):
        raise ValueError("JPEG 结尾无效")
    try:
        with Image.open(io.BytesIO(data), formats=["JPEG"]) as image:
            if image.format != "JPEG":
                raise ValueError("仅支持单张 JPEG")
            if image.width * image.height > 40_000_000 or image.mode not in {
                "RGB",
                "L",
            }:
                raise ValueError("仅支持 4000 万像素以内的 RGB 或灰度 JPEG")
            packets = [
                raw[len(_APP1) :]
                for marker, raw in image.applist
                if marker == "APP1" and raw.startswith(_APP1)
            ]
            if len(packets) > 1:
                raise ValueError("存在多个主 XMP 包")
            settings = _settings(packets[0]) if packets else {}
            rgb = _oriented_rgb(image)
    except (
        Image.DecompressionBombError,
        struct.error,
        SyntaxError,
        LookupError,
        OSError,
        OverflowError,
        TypeError,
        ZeroDivisionError,
    ) as exc:
        raise ValueError("无效或过大的 JPEG") from exc
    result = {
        "kind": "jpeg",
        "settings": settings,
        "width": rgb.width,
        "height": rgb.height,
        "metrics": _measure(rgb),
    }
    if not preview:
        return result, ""
    rgb.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
    stream = io.BytesIO()
    Image.frombytes("RGB", rgb.size, rgb.tobytes()).save(stream, "JPEG", quality=92, subsampling=0)
    return result, base64.b64encode(stream.getvalue()).decode("ascii")


def analyze(path: Path) -> dict:
    """Analyze one JPEG or XMP. Never discover or load adjacent files."""
    return _read(path)[0]


def compare(before: Path, after: Path, output: Path) -> dict:
    """Write a new self-contained HTML comparison and return its source measurements."""
    if output.suffix.lower() != ".html":
        raise ValueError("输出须为新 .html 文件")
    _check(output, new=True)
    a, left = _read(before, preview=True)
    b, right = _read(after, preview=True)
    if (a["width"], a["height"]) != (b["width"], b["height"]):
        raise ValueError("按 EXIF 转正后两图尺寸必须相同")
    first, second = a["settings"], b["settings"]
    changes = {
        key: [first.get(key), second.get(key)]
        for key in sorted(first.keys() | second.keys())
        if first.get(key) != second.get(key)
    }
    rows = ""
    for key, (old, new) in changes.items():
        rows += f"<tr><th>{key}</th><td>{'未记录' if old is None else old}</td>"
        rows += f"<td>{'未记录' if new is None else new}</td></tr>"
    if not rows:
        rows = '<tr><td colspan="3">可读参数无差异，或两图均未记录支持的参数。</td></tr>'
    html = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:;
 style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>调色对照 · A / B</title>
<style>
body{{background:#202020;color:#eee;font:16px system-ui;max-width:1100px;margin:2% auto;padding:1rem}}
figure{{position:relative;margin:0;--split:50%}} img,input,table{{display:block;width:100%;margin:0}}
#a{{position:absolute;inset:0;clip-path:inset(0 calc(100% - var(--split)) 0 0)}}
figure:after{{content:"";position:absolute;inset:0 auto 0 var(--split);border-left:1px solid white}}
input{{height:40px;cursor:ew-resize}}td,th{{text-align:left;padding:.5em;border-bottom:1px solid #555}}
table{{overflow:auto}}th{{font-weight:500}}
</style>
<h1>左 A · 右 B</h1>
<figure><img alt="B" src="data:image/jpeg;base64,{right}">
<img id="a" alt="A" src="data:image/jpeg;base64,{left}"></figure>
<input type="range" aria-label="A 显示比例" value="50" min="0" max="100"
 oninput="document.querySelector('figure').style.setProperty('--split',this.value+'%')">
<p>拖动滑块或按左右键。原图 {a["width"]} × {a["height"]}，此处为重新编码的预览。</p>
<p>灰度 ≥ 224：A {a["metrics"]["highlight_pixels"]} 像素（{a["metrics"]["highlight_pct"]}%） · B {b["metrics"]["highlight_pixels"]} 像素（{b["metrics"]["highlight_pct"]}%）</p>
<p>灰度 ≥ 250：A {a["metrics"]["near_white_pct"]}% · B {b["metrics"]["near_white_pct"]}%。
任一通道达到 255：A {a["metrics"]["channel_255_pct"]}% · B {b["metrics"]["channel_255_pct"]}%。</p>
<h2>全局参数差异</h2><table><tr><th>Camera Raw</th><th>A</th><th>B</th></tr>{rows}</table>
<p>未记录不等于零。仅列支持的字段，无法据此确定画面变化的原因。</p></html>"""
    _check(output, new=True)
    with output.open("x", encoding="utf-8") as file:
        file.write(html)
    return {"before": a, "after": b, "changes": changes}
