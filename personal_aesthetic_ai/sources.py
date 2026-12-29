"""Read-only local sources. No image decoding, network or library writes."""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import stat
from collections import Counter, defaultdict
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unicodedata import normalize

from .models import Asset, Source

MAX_IMAGE_BYTES = 128 * 1024 * 1024
_MAGIC = {
    ".jpg": b"\xff\xd8\xff",
    ".jpeg": b"\xff\xd8\xff",
    ".png": b"\x89PNG\r\n\x1a\n",
    ".gif": (b"GIF87a", b"GIF89a"),
    ".webp": b"RIFF",
    ".bmp": b"BM",
    ".tif": (b"II*\0", b"MM\0*"),
    ".tiff": (b"II*\0", b"MM\0*"),
}
_SUFFIXES = tuple(_MAGIC)
_FORBIDDEN = (
    stat.FILE_ATTRIBUTE_REPARSE_POINT
    | stat.FILE_ATTRIBUTE_OFFLINE
    | stat.FILE_ATTRIBUTE_DEVICE
    | 0x40000
    | 0x400000  # Windows RECALL_ON_OPEN / DATA_ACCESS
)
_HIDDEN = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM
_SKIP = {
    "system volume information",
    "windows",
    "program files",
    "program files (x86)",
    "programdata",
    "appdata",
    "recovery",
    "recycle bin",
    "recyclebin",
    "trash",
    "回收站",
    "credentials",
    "sensitive",
    "confidential",
    "secrets",
    "private",
    "passwords",
    "keys",
    "secret",
    "password",
    "ssh",
    "tokens",
    "vault",
    "private keys",
    "node_modules",
    "venv",
    "__pycache__",
    "dist",
    "build",
    "__macosx",
    "vendor",
    "target",
    "cache",
    "caches",
    "temp",
    "tmp",
    "thumbnails",
    "thumbs",
    "preview",
    "previews",
    "私密",
    "隐私",
    "密码",
    "凭据",
    "密钥",
    "缓存",
    "缩略图",
    "敏感",
    "机密",
    "证件",
    "身份证",
    "env",
    "logs",
    "crashdumps",
    "obj",
    "backups",
    "backup",
    "备份",
    "system32",
}


def ordered_reads(items, read, *, workers=4):
    """Overlap independent file I/O, with bounded work and stable order on Python 3.11+."""
    if len(items) < 32 or workers == 1:
        yield from map(read, items)
        return
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for start in range(0, len(items), 128):
            yield from pool.map(read, items[start : start + 128])


def _simple(name):
    return (
        isinstance(name, str)
        and name
        and name == name.rstrip(" .")
        and not re.search(r'[\x00-\x1f<>:"/\\|?*\ud800-\udfff]', name)
        and not re.fullmatch(
            r"(?i)con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9¹²³]",
            name.split(".", 1)[0].rstrip(),
        )
    )


def _visible(name):
    return _simple(name) and not name.startswith((".", "$", "~"))


def _directory(name):
    return (
        _visible(name)
        and name.casefold() not in _SKIP
        and not name.casefold().endswith((".library", ".info", ".lrdata", ".photoslibrary"))
    )


_BILLFISH_MARKERS = (".bf", ".billfish", "billfish.db")
_MARKERS = frozenset((*_BILLFISH_MARKERS, "metadata.json", "images"))


def _guard_folder(folder, entries=None):
    """Do not bypass a managed library's visibility rules through folder mode."""
    # Reuse the existing listing when descending. Never enumerate a parent
    # outside the selected root, inspect a marker's children or open its data.
    markers = (
        None
        if entries is None
        else _MARKERS.intersection(entry.name.casefold() for entry in entries)
    )

    def present(name):
        if markers is not None:
            return name in markers
        try:
            (folder / name).lstat()
        except FileNotFoundError:
            return False
        return True

    if any(map(present, _BILLFISH_MARKERS)) or (present("metadata.json") and present("images")):
        raise ValueError("普通文件夹不能位于 Billfish 或 Eagle 图库内，请使用对应的图库来源。")


def _stat(path, directory=False, internal=False, device=None):
    info = path.lstat()
    forbidden = _FORBIDDEN if internal else _FORBIDDEN | _HIDDEN
    if (
        getattr(info, "st_file_attributes", 0) & forbidden
        or not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode)
        or (not directory and info.st_nlink != 1)
        or (device is not None and info.st_dev != device)
    ):
        raise ValueError("路径不是安全的本地目录或普通文件。")
    return info


def _root(source):
    root = source.root
    if (
        source.kind not in ("folder", "billfish", "eagle")
        or not root.is_absolute()
        or root.anchor.startswith(("\\", "//"))
        or not _visible(root.name)
        or root.name.casefold() in _SKIP
        or type(source.recursive) is not bool
        or (source.recursive and source.kind != "folder")
    ):
        raise ValueError("请指定受支持的本地图库目录。")
    if os.name == "nt":
        import ctypes

        if not re.fullmatch("[A-Za-z]:", root.drive) or ctypes.windll.kernel32.GetDriveTypeW(
            root.anchor
        ) not in (2, 3):
            raise ValueError("请使用本地磁盘。")
    part = Path(root.anchor)
    for name in root.parts[1:]:
        if (
            not _simple(name)
            or name.casefold() in {".git", ".bf", ".ssh", "$recycle.bin"}
            or (source.kind != "eagle" and name.casefold().endswith(".library"))
        ):
            raise ValueError("图库路径无效。")
        if source.kind == "folder":
            _guard_folder(part)
        part /= name
        info = _stat(part, directory=True, internal=part != root)
    if root.resolve(strict=True) != root:
        raise ValueError("图库路径发生重定向。")
    return info.st_dev


def _image_stat(path, device):
    info = _stat(path, device=device)
    if not 0 < info.st_size <= MAX_IMAGE_BYTES:
        raise ValueError("图片为空或超过大小限制。")
    return info


def check_path(asset: Asset) -> os.stat_result:
    """Recheck a cached path without opening the image."""
    source, path = asset.source, asset.path
    device = _root(source)
    depth = len(source.root.parts)
    parts = path.parts[depth:]
    if (
        path.parts[:depth] != source.root.parts
        or not parts
        or not _visible(path.name)
        or path.suffix.lower() not in _MAGIC
    ):
        raise ValueError("无效的图片路径。")
    if source.kind == "eagle":
        if (
            not isinstance(asset.key, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]+", asset.key)
            or parts[:-1] != ("images", asset.key + ".info")
            or not _simple(parts[1])
        ):
            raise ValueError("Eagle 编号和原图路径不符。")
    elif (
        source.kind == "folder"
        and not source.recursive
        and len(parts) != 1
        or not all(map(_directory, parts[:-1]))
    ):
        raise ValueError("图片超出指定范围。")
    if source.kind == "billfish":
        db = source.root / ".bf" / "billfish.db"
        if not asset.snapshot or _snapshot(db, device) != asset.snapshot:
            raise ValueError("Billfish 资源库发生变化或缺少扫描记录，请重新扫描。")
    current = source.root
    if source.kind == "folder":
        _guard_folder(current)
    for name in parts[:-1]:
        current /= name
        _stat(current, directory=True, device=device)
        if source.kind == "folder":
            _guard_folder(current)
    info = _image_stat(path, device)
    if path.resolve(strict=True) != path:
        raise ValueError("图片路径发生重定向。")
    return info


def _stamp(info):
    # Windows stat and fstat may report different meanings for ctime.
    return (
        info.st_dev,
        info.st_ino,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns if os.name != "nt" else None,
    )


def _header(ext, head, size):
    """Cheap container check only; never decode untrusted pixels during search."""
    if len(head) < 12 or not head.startswith(_MAGIC[ext]):
        return False
    if ext == ".png":
        return (
            size >= 45
            and head[8:16] == b"\0\0\0\rIHDR"
            and all(int.from_bytes(head[n : n + 4]) for n in (16, 20))
        )
    if ext == ".webp":
        return (
            head[8:12] == b"WEBP"
            and head[12:16] in {b"VP8 ", b"VP8L", b"VP8X"}
            and 20 < int.from_bytes(head[4:8], "little") + 8 <= size
        )
    if ext == ".bmp":
        return 26 <= int.from_bytes(head[10:14], "little") < size
    if ext in (".tif", ".tiff"):
        return 8 <= int.from_bytes(head[4:8], "little" if head[:2] == b"II" else "big") < size
    if ext == ".gif":
        return size > 13 and head[6:8] != b"\0\0" and head[8:10] != b"\0\0"
    # JPEG: a marker and a plausible first segment length after SOI.
    return head[3] != 0 and (head[3] == 255 or 2 <= int.from_bytes(head[4:6]) <= size - 4)


def _opener(name, flags):
    return os.open(name, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))


def _read(path, before, limit, image=False):
    if not 0 < before.st_size <= limit:
        raise ValueError("文件为空或过大。")

    with open(path, "rb", opener=_opener) as stream:
        if _stamp(os.fstat(stream.fileno())) != _stamp(before):
            raise ValueError("打开文件时内容发生变化。")
        if image:
            if not _header(path.suffix.lower(), stream.read(32), before.st_size):
                raise ValueError("无法确认图片格式。")
            stream.seek(0)
        data = stream.read(before.st_size + 1)
        if len(data) != before.st_size or _stamp(os.fstat(stream.fileno())) != _stamp(before):
            raise ValueError("读取文件时内容发生变化。")
    return data


def read_asset(asset: Asset) -> bytes:
    """For local fingerprinting too; permission to show bytes is separate."""
    before = check_path(asset)
    device = before.st_dev
    kind = asset.source.kind
    if kind == "eagle":
        metadata = asset.path.parent / "metadata.json"
        state = _stamp(_stat(metadata, device=device))
        item = _eagle_item(asset.path.parent, device)
        if item is None or item[0].name != asset.path.name:
            raise ValueError("Eagle 条目已删除或原图路径改变，请重新扫描。")
    data = _read(asset.path, before, MAX_IMAGE_BYTES, True)
    if _stamp(check_path(asset)) != _stamp(before):
        raise ValueError("读取时图片路径发生变化。")
    if kind == "eagle" and _stamp(_stat(metadata, device=device)) != state:
        raise ValueError("读取时 Eagle 条目发生变化。")
    return data


def _folder(source, device, warnings):
    pending = [source.root]
    skipped = 0
    while pending:
        folder = pending.pop()
        try:
            if folder != source.root:
                _stat(folder, directory=True, device=device)
                if folder.resolve(strict=True) != folder:
                    raise ValueError("子目录发生重定向。")
            with os.scandir(folder) as stream:
                entries = sorted(stream, key=lambda entry: entry.name)
            _guard_folder(folder, entries)
        except (OSError, ValueError):
            if folder == source.root:
                raise
            skipped += 1
            continue
        parts = folder.relative_to(source.root).parts
        prefix = "/".join(parts) + "/" if parts else ""
        children = []
        for entry in entries:
            name = entry.name
            if not _visible(name):
                continue
            try:
                # DirEntry normally has the type already. Only candidate images
                # need a separate lstat (including the hard-link count on Windows).
                directory = source.recursive and entry.is_dir(follow_symlinks=False)
                if not directory and not name.lower().endswith(_SUFFIXES):
                    continue
                # Some cloud recall flags are only present in Windows enumeration data.
                if os.name == "nt" and entry.stat(follow_symlinks=False).st_file_attributes & (
                    _FORBIDDEN | _HIDDEN
                ):
                    continue
                if directory:
                    if _directory(name):
                        children.append(folder / name)
                else:
                    path = folder / name
                    _image_stat(path, device)
                    yield Asset(source, prefix + name, path, path.stem, folders=parts)
            except (OSError, ValueError):
                skipped += 1
        pending.extend(reversed(children))
    if skipped:
        warnings.append(f"已跳过 {skipped} 个不可用的文件或目录。")


def _text(value):
    if isinstance(value, str) and not re.search(r"[\ud800-\udfff]", value):
        return value
    return ""


def _rating(value):
    if isinstance(value, str):
        return _text(value)
    if type(value) is int or (isinstance(value, float) and math.isfinite(value)):
        return value
    return None


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Eagle 元数据字段重复。")
    return result


def _json(path, device, limit=4 << 20):
    info = _stat(path, device=device)
    raw = _read(path, info, limit)
    if _stamp(_stat(path, device=device)) != _stamp(info):
        raise ValueError("Eagle 元数据发生变化。")
    try:
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_fields)
    except RecursionError:
        raise ValueError("Eagle 元数据层级过深。") from None
    if not isinstance(data, dict):
        raise ValueError("Eagle 元数据格式无效。")
    return data


def _items(data, field):
    values = data.get(field)
    return values if isinstance(values, list) else []


def _names(source, device, warnings):
    try:
        root = _json(source.root / "metadata.json", device, 32 << 20)
    except (OSError, ValueError):
        warnings.append("无法读取 Eagle 文件夹名称，仅使用条目元数据。")
        return {}
    pending = [(item, ()) for item in _items(root, "folders")]
    names = {}
    while pending:
        item, ancestors = pending.pop()
        if not isinstance(item, dict):
            continue
        parts = ancestors + (_text(item.get("name")),)
        if key := _text(item.get("id")):
            names[key] = "" if key in names else " / ".join(filter(None, parts))
        pending.extend((child, parts) for child in _items(item, "children"))
    return {key: name for key, name in names.items() if name}


def _eagle_item(folder, device):
    data = _json(folder / "metadata.json", device)
    if data.get("isDeleted") or data.get("deleted"):
        return None
    ext = "." + _text(data.get("ext"))
    if ext.lower() not in _MAGIC:
        return None
    title = _text(data.get("name"))
    if data.get("id") != folder.stem or not title or not _visible(title + ext):
        raise ValueError("Eagle 条目编号或原图名称无效。")
    note = data.get("annotation")
    if note is not None and note != _text(note):
        raise ValueError("无法完整读取 Eagle 原备注。")
    return folder / (title + ext), data


def _eagle(source, device, warnings, *, item_key=None):
    images = source.root / "images"
    if item_key is None:
        folders = sorted(images.iterdir(), key=lambda p: p.name)
    else:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", item_key) or not _simple(item_key + ".info"):
            raise ValueError("无效的 Eagle 条目编号。")
        folders = (images / (item_key + ".info"),)
    names = _names(source, device, warnings)

    def inspect(folder):
        if not re.fullmatch(r"[A-Za-z0-9_-]+\.info", folder.name) or not _simple(folder.name):
            return None
        try:
            _stat(folder, directory=True, device=device)
            item = _eagle_item(folder, device)
            if item is None:
                return None
            path, data = item
            _image_stat(path, device)
            comments = (
                _text(row.get("annotation") or row.get("text") or row.get("comment"))
                if isinstance(row, dict)
                else _text(row)
                for row in _items(data, "comments")
            )
            return Asset(
                source,
                folder.stem,
                path,
                data["name"],
                tags=tuple(filter(None, map(_text, _items(data, "tags")))),
                note=_text(data.get("annotation")),
                rating=_rating(data.get("star")),
                origin=_text(data.get("url")),
                folders=tuple(names[k] for k in _items(data, "folders") if _text(k) in names),
                comments=tuple(filter(None, comments)),
            )
        except (OSError, ValueError):
            return False

    skipped = 0
    for asset in ordered_reads(folders, inspect, workers=4 if os.name == "nt" else 1):
        if asset is False:
            skipped += 1
        elif asset is not None:
            yield asset
    if skipped:
        warnings.append(f"已跳过 {skipped} 个无法核对的 Eagle 条目。")


def eagle_entry(source: Source, item_key: str, warnings: list[str]) -> Asset | None:
    """Reopen one recent hit through the same visibility checks as a full scan."""
    if source.kind != "eagle":
        raise ValueError("仅适用于 Eagle 图库")
    device = _root(source)
    _stat(source.root / "images", directory=True, device=device)
    return next(_eagle(source, device, warnings, item_key=item_key), None)


_SCHEMA = {
    "bf_file": "id name pid",
    "bf_folder": "id name pid",
    "bf_material_userdata": "file_id score note origin",
    "bf_tag_join_file": "file_id tag_id",
}
# Observed file flags: is_hide, is_link. Folder flags: hide, is_recycle.
# Other names are defensive exclusions when present.
_STATUS = {
    "is_hide",
    "hide",
    "is_link",
    "is_hidden",
    "is_delete",
    "is_deleted",
    "is_del",
    "deleted",
    "is_trash",
    "is_trashed",
    "in_trash",
    "is_in_trash",
    "trashed",
    "is_recycle",
    "is_recycled",
    "recycled",
    "in_recycle",
    "is_in_recycle",
    "is_recycle_bin",
    "in_recycle_bin",
    "is_in_recycle_bin",
}
_UNKNOWN = "无法识别 Billfish 表结构或记录有歧义。"


def _snapshot(path, device):
    folder = _stat(path.parent, directory=True, internal=True, device=device)
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            path.with_name(path.name + suffix).lstat()
        except FileNotFoundError:
            continue
        raise ValueError("发现 WAL、SHM 或 journal。请关闭 Billfish，使用已合并日志的静止副本。")
    info = _stat(path, internal=True, device=device)
    if path.resolve(strict=True) != path:
        raise ValueError("数据库路径发生重定向。")
    # A committed SQLite transaction can leave both size and timestamps
    # unchanged. Read only the header's change counter and version-valid-for.
    with open(path, "rb", buffering=0, opener=_opener) as stream:
        if _stamp(os.fstat(stream.fileno())) != _stamp(info):
            raise ValueError("Billfish 数据库发生变化。")
        header = stream.read(100)
    if len(header) != 100 or not header.startswith(b"SQLite format 3\0"):
        raise ValueError(_UNKNOWN)
    return (
        _stamp(folder),
        _stamp(info),
        int.from_bytes(header[24:28]),
        int.from_bytes(header[92:96]),
    )


def _indexed(rows):
    result = {}
    for key, *values in rows:
        if (
            not isinstance(key, (int, str))
            or not str(key)
            or key in result
            or (isinstance(key, str) and not _text(key))
        ):
            raise ValueError(_UNKNOWN)
        result[key] = values
    return result


def _schema(db):
    # Only interpolate identifiers from our own fixed sets. An invalid v2
    # schema cannot silently divert the reader to a stale legacy table.
    objects = {
        key.casefold(): (kind, sql)
        for key, kind, sql in db.execute(
            "SELECT name,type,sql FROM sqlite_master WHERE type IN ('table','view')"
        )
    }
    tags = "bf_tag_v2" if "bf_tag_v2" in objects else "bf_tag"
    required_tables = _SCHEMA | {tags: "id name"}
    if "bf_recycle" in objects:
        required_tables["bf_recycle"] = "file_id folder_id"
    fields = {}
    for table, required in required_tables.items():
        kind, sql = objects.get(table, (None, None))
        if kind != "table" or not sql or not sql.upper().startswith("CREATE TABLE "):
            raise ValueError(_UNKNOWN)
        columns = {row[1].casefold(): row[6] for row in db.execute(f"PRAGMA table_xinfo({table})")}
        wanted = set(required.split())
        if table in ("bf_file", "bf_folder"):
            wanted.update(_STATUS.intersection(columns))
        if table == tags:
            if tags == "bf_tag_v2" or "pid" in columns:
                wanted.add("pid")
            else:
                wanted.update(("color", "born"))
        if any(columns.get(col) != 0 for col in wanted):
            raise ValueError(_UNKNOWN)
        fields[table] = wanted
    return tags, fields


def _clear(states):
    # Null, text and unknown values do not grant visibility.
    return all(type(value) is int and value == 0 for value in states)


def _chain(table, parent, valid):
    parts, seen = [], set()
    visible = True
    while parent not in (None, 0, "0"):
        if parent in seen or parent not in table or len(seen) >= 128:
            return None, False
        seen.add(parent)
        name, parent, *states = table[parent]
        visible = visible and _clear(states)
        if not valid(name):
            return None, False
        parts.append(name)
    if parent in table:
        visible = visible and _clear(table[parent][2:])
    return tuple(reversed(parts)), visible


def _billfish_rows(source, db, device, warnings, tag_table, fields, snapshot, *, for_lookup=False):
    if "is_hide" not in fields["bf_file"] or not {"hide", "is_hide"} & fields["bf_folder"]:
        warnings.append("Billfish 缺少文件 is_hide 或目录 hide 标志，无法完整核对隐藏状态。")
    folder_fields = ",".join(("id", "name", "pid", *sorted(_STATUS & fields["bf_folder"])))
    file_fields = ",".join(("id", "name", "pid", *sorted(_STATUS & fields["bf_file"])))
    folders = _indexed(db.execute(f"SELECT {folder_fields} FROM bf_folder"))
    files = _indexed(db.execute(f"SELECT {file_fields} FROM bf_file ORDER BY id"))
    notes = _indexed(db.execute("SELECT file_id,score,note,origin FROM bf_material_userdata"))
    parent = "pid" if "pid" in fields[tag_table] else "NULL"
    names = _indexed(db.execute(f"SELECT id,name,{parent} FROM {tag_table}"))
    # folder_id may refer to the containing folder of a single recycled file.
    # Use explicit folder flags for subtrees, never infer them from this table.
    recycled = set()
    if "bf_recycle" in fields:
        for (fid,) in db.execute("SELECT file_id FROM bf_recycle WHERE file_id IS NOT NULL"):
            if not isinstance(fid, (int, str)):
                raise ValueError(_UNKNOWN)
            recycled.add(str(fid))
    tags = defaultdict(dict)
    paths = {}
    for fid, tag in db.execute("SELECT file_id,tag_id FROM bf_tag_join_file ORDER BY tag_id"):
        if tag in names and (leaf := _text(names[tag][0])):
            tags[fid][leaf] = None
            if tag not in paths:
                chain, _ = _chain(names, tag, _text)
                paths[tag] = " / ".join(chain or ())
            if paths[tag]:
                tags[fid][paths[tag]] = None
    candidates = {}
    counts = Counter()
    skipped = 0
    parents = {}
    for fid, (name, pid, *states) in files.items():
        if not _visible(name) or Path(name).suffix.lower() not in _MAGIC:
            continue
        if pid not in parents:
            parents[pid] = _chain(folders, pid, _directory)
        parts, visible = parents[pid]
        if parts is None:
            skipped += 1
            continue
        normalized = normalize("NFC", "/".join((*parts, name))).casefold()
        # A hidden record can still make the visible twin's path ambiguous.
        counts[normalized] += 1
        if visible and _clear(states) and str(fid) not in recycled:
            candidates[fid] = parts, name, normalized

    def inspect(fid):
        parts, name, normalized = candidates[fid]
        if counts[normalized] != 1:
            return None
        path = source.root.joinpath(*parts, name)
        score, note, origin = notes.get(fid, (None, "", ""))
        asset = Asset(
            source,
            str(fid),
            path,
            path.stem,
            tuple(tags.get(fid, ())),
            _text(note),
            _rating(score),
            _text(origin),
            parts,
            snapshot=snapshot,
        )
        if for_lookup:
            # A direct ID lookup must still run read_asset() on its match before
            # returning any information. No need to stat unrelated files here.
            return asset
        try:
            current = source.root
            for component in asset.folders:
                current /= component
                _stat(current, directory=True, device=device)
            _image_stat(path, device)
            if os.name == "nt" and path.resolve(strict=True) != path:
                raise ValueError(_UNKNOWN)
        except (OSError, ValueError):
            return None
        return asset

    workers = 4 if os.name == "nt" and not for_lookup else 1
    for asset in ordered_reads(list(candidates), inspect, workers=workers):
        if asset is None:
            skipped += 1
        else:
            yield asset
    if skipped:
        warnings.append(f"已跳过 {skipped} 个路径有歧义或不可用的 Billfish 条目。")


def _billfish(source, device, warnings=None, *, for_lookup=False):
    path = source.root / ".bf" / "billfish.db"
    before = _snapshot(path, device)
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            for pragma in ("query_only=ON", "trusted_schema=OFF", "temp_store=MEMORY"):
                db.execute("PRAGMA " + pragma)
            tag_table, fields = _schema(db)
            # Hold all results until the post-query snapshot is verified.
            rows = (
                []
                if warnings is None
                else list(
                    _billfish_rows(
                        source,
                        db,
                        device,
                        warnings,
                        tag_table,
                        fields,
                        before,
                        for_lookup=for_lookup,
                    )
                )
            )
    except sqlite3.Error as exc:
        raise ValueError(_UNKNOWN) from exc
    if before != _snapshot(path, _root(source)):
        raise ValueError("资源库读取期间有变化，请关闭 Billfish 后重试。")
    if len({row.key for row in rows}) != len(rows):
        raise ValueError(_UNKNOWN)
    return rows


def _billfish_candidates(source: Source, warnings: list[str]) -> list[Asset]:
    """Internal ID lookup only. These DB records have not passed filesystem checks."""
    if source.kind != "billfish":
        raise ValueError("仅适用于 Billfish 图库")
    return _billfish(source, _root(source), warnings, for_lookup=True)


def validate_source(source: Source) -> None:
    device = _root(source)
    if source.kind == "folder":
        _guard_folder(source.root)
    elif source.kind == "billfish":
        _billfish(source, device)
    elif source.kind == "eagle":
        _stat(source.root / "images", directory=True, device=device)


def scan(source: Source, warnings: list[str]) -> Iterable[Asset]:
    """Enumerate metadata candidates. Image bytes are verified by read_asset."""
    device = _root(source)
    if source.kind == "billfish":
        yield from _billfish(source, device, warnings)
    elif source.kind == "eagle":
        _stat(source.root / "images", directory=True, device=device)
        yield from _eagle(source, device, warnings)
    else:
        yield from _folder(source, device, warnings)
