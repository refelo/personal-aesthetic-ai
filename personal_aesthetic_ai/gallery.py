"""Personal Aesthetic AI 的离线图册。原图仅由调用方按已确认的 ID 提供。"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import stat
import tempfile
import uuid
import warnings
from collections.abc import Callable
from pathlib import Path

from .gallery_page import render

FILES = ("index.html", "gallery.md", "gallery.json")
FIELDS = {
    "caption": "说明",
    "purpose": "用途",
    "action": "实拍",
    "conditions": "条件",
    "source": "来源",
}
KIND = "personal-aesthetic-ai/gallery/1"


def _reserved(name):
    if hasattr(os.path, "isreserved"):
        return os.path.isreserved(name)
    return Path(name).is_reserved()


def _fields(obj, names):
    if not isinstance(obj, dict) or obj.keys() - set(names):
        raise ValueError(f"计划对象仅接受这些字段：{', '.join(names)}。")


def _text(obj, key, required=False):
    value = obj.get(key, "")
    if not isinstance(value, str) or "\0" in value or len(value) > 20000:
        raise ValueError(f"{key} 须为不超过两万字的文字。")
    value.encode()
    if required and not value.strip():
        raise ValueError(f"缺少 {key}。")
    return value.strip()


def _list(obj, key, optional=False):
    value = obj.get(key, [])
    if not isinstance(value, list) or (not value and not optional):
        raise ValueError(f"请检查列表 {key} 及其中的条目。")
    return value


def _prepare(plan, old):
    _fields(plan, ("title", "intro", "facts", "sections", "notes"))
    data = {k: _text(plan, k) for k in ("title", "intro", "notes")}
    data["title"] = data["title"] or "参考图册"
    facts, groups, rows = [], [], []
    for fact in _list(plan, "facts", optional=True):
        _fields(fact, ("label", "value"))
        facts.append({k: _text(fact, k, True) for k in ("label", "value")})
    numbers = {r["asset_id"]: r["number"] for r in old.get("items", [])}
    last = old.get("last_number", 0)
    seen = set()
    for section in _list(plan, "sections"):
        _fields(section, ("title", "note", "items"))
        order = []
        for item in _list(section, "items"):
            _fields(item, ("asset_id", *FIELDS))
            key = _text(item, "asset_id", True)
            if (
                key != item["asset_id"]
                or not key.isprintable()
                or "/" in key
                or "\\" in key
                or key in {".", ".."}
                or key in seen
            ):
                raise ValueError("请使用唯一、无首尾空格的素材 ID，不能传入路径。")
            seen.add(key)
            if key not in numbers:
                last += 1
                numbers[key] = last
            order.append(numbers[key])
            row = {"number": numbers[key], "asset_id": key}
            row.update({k: _text(item, k) for k in FIELDS if k in item})
            rows.append(row)
        groups.append(
            {
                "title": _text(section, "title"),
                "note": _text(section, "note"),
                "items": order,
            }
        )
    return dict(
        data,
        kind=KIND,
        gallery_id=old.get("gallery_id", uuid.uuid4().hex),
        facts=facts,
        sections=groups,
        items=rows,
        last_number=last,
    )


def _encode(raw):
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:
        raise ValueError("导出图册需要安装 Pillow。") from exc
    if not isinstance(raw, bytes) or not raw:
        raise ValueError("预览须返回非空图片字节。")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            # 仅解码常见栅格图片，避免打开会调用外部工具的格式。
            Image.init()
            formats = [
                fmt
                for fmt in ("JPEG", "PNG", "WEBP", "GIF", "TIFF", "BMP", "AVIF")
                if fmt in Image.OPEN
            ]
            with Image.open(io.BytesIO(raw), formats=formats) as original:
                view = ImageOps.exif_transpose(original)
                view.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
                rgba = view.convert("RGBA")
                clean = Image.new("RGB", rgba.size, "white")
                clean.paste(rgba, mask=rgba.getchannel("A"))
                buf = io.BytesIO()
                clean.save(buf, "JPEG", quality=88)
                return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as exc:
        raise ValueError("无法安全解码该图片，请核对原图或静帧。") from exc


def _json(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode()


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _mode(path):
    info = path.lstat()
    if (
        stat.S_ISLNK(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("交付路径不能包含链接或重解析点。")
    if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
        raise ValueError("不能覆盖硬链接。")
    return info.st_mode


def _inspect(target, roots):
    if not target.is_absolute() or ".." in target.parts or target == target.parent:
        raise ValueError("请给出独立交付目录的绝对路径。")
    if os.name == "nt" and (
        target.drive.startswith("\\\\")
        or any(":" in p or p.endswith((" ", ".")) or _reserved(p) for p in target.parts[1:])
    ):
        raise ValueError("请使用有效的本机目录。")
    for part in (*reversed(target.parents), target):
        try:
            if not stat.S_ISDIR(_mode(part)):
                raise ValueError("目标须为目录。")
        except FileNotFoundError:
            break
    resolved = target.resolve()
    for root in roots:
        root = Path(root).resolve()
        if resolved.is_relative_to(root) or root.is_relative_to(resolved):
            raise ValueError("交付目录与保护目录重叠。")
    if not target.exists() or not any(target.iterdir()):
        return {}
    error = "目录包含其他文件，或旧图册有改动。请保留原目录，另选新目录。"
    if {p.name for p in target.iterdir()} != set(FILES):
        raise ValueError(error)
    if any(not stat.S_ISREG(_mode(target / name)) for name in FILES):
        raise ValueError(error)
    raw = (target / FILES[-1]).read_bytes()
    try:
        data = json.loads(raw)
        check = data.pop("checksum")
        if (
            check != _digest(_json(data))
            or _json(dict(data, checksum=check)) != raw
            or data["kind"] != KIND
            or uuid.UUID(data["gallery_id"]).hex != data["gallery_id"]
            or data["files"] != {n: _digest((target / n).read_bytes()) for n in FILES[:-1]}
        ):
            raise ValueError(error)
        for row in data["items"]:
            if not isinstance(row["asset_id"], str) or not 0 < row["number"] <= data["last_number"]:
                raise ValueError(error)
        return dict(data, checksum=check)
    except (AttributeError, ValueError, KeyError, TypeError, RecursionError) as exc:
        raise ValueError(error) from exc


def _markdown(data):
    # 把所有输入放入缩进代码块，避免 Markdown 加载外部图片或解析 HTML。
    lines = ["# 图册编号对照", ""]

    def add(text):
        if text:
            lines.extend("    " + s for s in text.splitlines())
            lines.append("")

    add(data["title"])
    add(data["intro"])
    for f in data["facts"]:
        add(f"{f['label']}：{f['value']}")
    rows = {r["number"]: r for r in data["items"]}
    for i, section in enumerate(data["sections"], 1):
        lines.extend([f"## 第 {i} 组", ""])
        add(section["title"])
        add(section["note"])
        for n in section["items"]:
            lines.extend([f"### #{n}", ""])
            row = rows[n]
            add(row["asset_id"])
            for key, label in FIELDS.items():
                if row.get(key):
                    add(f"{label}：{row[key]}")
    add(data["notes"])
    return "\n".join(lines).encode()


def export_gallery(
    output_dir: Path,
    plan: dict,
    fetch: Callable[[str], bytes],
    *,
    protected_roots: list[Path],
    before_write: Callable[[], None] | None = None,
) -> dict:
    """先核对计划和所有图片，再向指定目录写入三个固定文件。"""
    target = Path(output_dir)
    old = _inspect(target, protected_roots)
    data = _prepare(plan, old)
    images = {r["number"]: _encode(fetch(r["asset_id"])) for r in data["items"]}
    payload = {
        "index.html": render(data, images, FIELDS).encode(),
        "gallery.md": _markdown(data),
    }
    data["files"] = {name: _digest(raw) for name, raw in payload.items()}
    data["checksum"] = _digest(_json(data))
    payload["gallery.json"] = _json(data)
    if _inspect(target, protected_roots) != old:
        raise ValueError("准备图片期间目录已更改。")
    if before_write is not None:
        before_write()
    target.mkdir(parents=True, exist_ok=True)
    if not old:
        for name, raw in payload.items():
            with (target / name).open("xb") as handle:
                handle.write(raw)
        return _result(target, data)
    staged = {}
    try:
        for name, raw in payload.items():
            with tempfile.NamedTemporaryFile(dir=target, delete=False) as handle:
                staged[name] = Path(handle.name)
                handle.write(raw)
        if set(target.iterdir()) != set(staged.values()) | {target / n for n in FILES}:
            raise ValueError("写入期间目录已更改。")
        for name, path in staged.items():
            dest = target / name
            expected = old["files"].get(name) or _digest(_json(old))
            if not stat.S_ISREG(_mode(dest)) or _digest(dest.read_bytes()) != expected:
                raise ValueError("写入期间图册已更改。")
            path.replace(dest)
    finally:
        for path in staged.values():
            path.unlink(missing_ok=True)
    return _result(target, data)


def _result(target, data):
    return {
        "html": str(target / "index.html"),
        "output_dir": str(target),
        "count": len(data["items"]),
        "items": data["items"],
        "mapping": {str(r["number"]): r["asset_id"] for r in data["items"]},
    }
