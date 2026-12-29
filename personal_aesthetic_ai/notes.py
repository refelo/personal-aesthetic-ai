"""Private notes and explicit, append-only Eagle annotation updates."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import secrets
import tempfile
from pathlib import Path
from threading import Lock
from typing import NamedTuple
from urllib.parse import urlencode

from .models import Asset
from .project import check_node, exclusive
from .sources import check_path, read_asset

_LIMIT = 2 * 1024 * 1024
_MARK = "【AI 观察 · Personal Aesthetic AI】"
_FIELDS = ("asset_id", "user", "agent", "nonce", "revision")
_EAGLE_WRITE = Lock()


def _encode(value: dict) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False).encode()


def _decode(raw: bytes) -> dict:
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("JSON 字段重复")
        return obj

    try:
        value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique)
    except (ValueError, RecursionError) as exc:
        raise ValueError("JSON 损坏、重复或嵌套过深") from exc
    if not isinstance(value, dict):
        raise ValueError("需要 JSON 对象")
    return value


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _check_id(value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,180}", value):
        raise ValueError("无效素材 ID")


def _check_text(text: str) -> None:
    if not isinstance(text, str) or not text.strip() or "\x00" in text:
        raise ValueError("备注须为非空文本")
    if len(text.encode()) > 128 * 1024:
        raise ValueError("请缩短备注")


def _note_folder(state: Path) -> Path:
    if (
        ".." in state.parts
        or str(state).startswith(("\\", "//"))
        or state.drive
        and not state.is_absolute()
        or any(p.casefold() == ".bf" or p.casefold().endswith(".library") for p in state.parts)
    ):
        raise ValueError("请指定图库外的本机状态目录")
    folder = state.absolute() / "notes"
    if os.name == "nt":
        import ctypes

        if (
            not re.fullmatch(r"[A-Za-z]:", folder.drive)
            or ctypes.windll.kernel32.GetDriveTypeW(folder.anchor) not in (2, 3)
            or any(":" in p or p != p.rstrip(" .") for p in folder.parts[1:])
        ):
            raise ValueError("无效本机状态路径")
    for parent in (*reversed(folder.parents), folder):
        try:
            check_node(parent, directory=True)
        except FileNotFoundError:
            break
    return folder


def _path(state: Path, asset_id: str) -> Path:
    _check_id(asset_id)
    return _note_folder(state) / (_digest(asset_id) + ".json")


def _read_file(path: Path, *, device: int | None = None) -> bytes:
    """Read one bounded regular file and detect replacements during the read."""

    def stamp(info):
        return (info.st_dev, info.st_ino, info.st_nlink, info.st_size, info.st_mtime_ns)

    info = check_node(path)
    if info.st_size > _LIMIT or (device is not None and info.st_dev != device):
        raise ValueError("JSON 文件过大或跨设备")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        if stamp(os.fstat(handle.fileno())) != stamp(info):
            raise ValueError("打开时 JSON 文件被替换")
        raw = handle.read(info.st_size + 1)
        if (
            len(raw) != info.st_size
            or stamp(os.fstat(handle.fileno())) != stamp(info)
            or stamp(check_node(path)) != stamp(info)
        ):
            raise ValueError("读取时 JSON 文件发生变化")
    return raw


def _read_note(path: Path, asset_id: str | None = None) -> dict:
    raw = _read_file(path)
    data = _decode(raw)
    if (
        tuple(data) != _FIELDS
        or not all(isinstance(v, str) for v in data.values())
        or not re.fullmatch("[0-9a-f]{32}", data["nonce"])
        or _encode(data) != raw
    ):
        raise ValueError("备注文件格式已变，请保留手改内容并核查")
    if asset_id is None:
        # A scan knows the filename first; never reopen a path supplied by JSON.
        asset_id = data["asset_id"]
        _check_id(asset_id)
        if path.name != _digest(asset_id) + ".json":
            raise ValueError("备注文件名与素材身份不符")
    if (
        data["asset_id"] != asset_id
        or _digest({key: data[key] for key in _FIELDS[:-1]}) != data["revision"]
    ):
        raise ValueError("备注身份或版本异常")
    return data


def load_note(state: Path, asset_id: str) -> dict:
    path = _path(state, asset_id)
    try:
        return _read_note(path, asset_id)
    except FileNotFoundError:
        return {}


def save_note(
    state: Path,
    asset_id: str,
    *,
    text: str,
    author: str = "agent",
    expected: str | None = None,
) -> dict:
    """Create once, or replace one field with the previously read revision."""
    _check_text(text)
    if author not in ("user", "agent"):
        raise ValueError("作者只能是 user 或 agent")
    path = _path(state, asset_id)
    path.parent.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    path = _path(state, asset_id)
    with exclusive(path.with_suffix(".lock")):
        old = load_note(state, asset_id)
        if old.get("revision") != expected:
            raise ValueError("备注版本冲突，请重读并核对修改")
        if old.get(author) == text:
            return old
        record = {"asset_id": asset_id, "user": "", "agent": "", **old}
        record.pop("revision", None)
        record.update({author: text, "nonce": secrets.token_hex(16)})
        record["revision"] = _digest(record)
        payload = _encode(record)
        fd, name = tempfile.mkstemp(dir=path.parent)
        temp = Path(name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            if _read_file(temp) != payload or load_note(state, asset_id) != old:
                raise ValueError("备注写入前发生变化")
            if old:
                os.replace(temp, path)
            elif os.name == "nt":
                os.rename(temp, path)  # Windows rename never replaces a racing creator.
            else:
                os.link(temp, path)  # POSIX rename could silently overwrite a new file.
        finally:
            temp.unlink(missing_ok=True)
        if load_note(state, asset_id) != record:
            raise ValueError("备注保存后回读不符，请核查，勿自动重试")
        return record


class EagleWriteUnconfirmed(ValueError):
    """An update was attempted. Never infer that it is safe to retry."""


class _Snapshot(NamedTuple):
    nodes: tuple[tuple[int, int], ...]
    size: int
    image: str
    metadata: str


def _nodes(asset: Asset) -> tuple[tuple[int, int], ...]:
    # check_path verifies the approved local root, all ancestors, and images/<id>.info.
    image = check_path(asset)
    root = check_node(asset.source.root, directory=True)
    folder = check_node(asset.path.parent, directory=True)
    return tuple((info.st_dev, info.st_ino) for info in (root, folder, image))


def _check_item(item: dict, asset: Asset, size: int, *, local: bool = False) -> str:
    if item.get("id") != asset.key or item.get("isDeleted") or item.get("deleted"):
        raise ValueError("Eagle 条目不符或已删除")
    if (local or "name" in item) and item.get("name") != asset.title:
        raise ValueError("Eagle 名称不符")
    if local or "ext" in item:
        ext = item.get("ext")
        if not isinstance(ext, str) or "." + ext.lower() != asset.path.suffix.lower():
            raise ValueError("Eagle 文件类型不符")
    if "size" in item and (type(item["size"]) is not int or item["size"] != size):
        raise ValueError("Eagle 文件大小不符")
    note = item.get("annotation", "" if local else None)
    if not isinstance(note, str):
        raise ValueError("Eagle 原备注异常")
    return note


def _snapshot(asset: Asset, allowed_notes: tuple[str, ...]) -> _Snapshot:
    nodes = _nodes(asset)
    image = read_asset(asset)
    raw = _read_file(asset.path.with_name("metadata.json"), device=nodes[0][0])
    note = _check_item(_decode(raw), asset, len(image), local=True)
    if note not in allowed_notes or _nodes(asset) != nodes:
        raise ValueError("Eagle 本地条目或原注已变化，请重新核对")
    return _Snapshot(
        nodes, len(image), hashlib.sha256(image).hexdigest(), hashlib.sha256(raw).hexdigest()
    )


def _bound_snapshot(asset: Asset, asset_id: str) -> _Snapshot:
    # Catalog imports load_note. Reuse its exact ID rules without an import cycle.
    from .catalog import IMAGE_ID, locator

    if type(asset_id) is not str or not IMAGE_ID.fullmatch(asset_id):
        raise ValueError("需要检索结果中的完整素材 ID")
    key, digest = asset_id.rsplit(":", 1)
    if key != locator(asset):
        raise ValueError("素材 ID 与当前图库或条目不符，请重新检索")
    snapshot = _snapshot(asset, (asset.note,))
    if digest != snapshot.image:
        raise ValueError("素材 ID 与当前原图内容不符，请重新检索")
    return snapshot


def _plan(asset: Asset, asset_id: str, text: str) -> tuple[dict, _Snapshot]:
    _check_text(text)
    if (
        asset.source.kind != "eagle"
        or not isinstance(asset.key, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]+", asset.key)
        or asset.path.stem != asset.title
    ):
        raise ValueError("仅支持有明确条目 ID 的 Eagle 素材")
    if not isinstance(asset.note, str) or "\x00" in asset.note or _MARK in text:
        raise ValueError("原备注异常或草稿含保留标记")
    snapshot = _bound_snapshot(asset, asset_id)
    block = _MARK + "\n" + text
    before = asset.note
    after = before
    if before != block and not before.endswith("\n\n" + block):
        after = before + ("\n\n" if before else "") + block
    if len(_encode({"id": asset.key, "annotation": after})) > _LIMIT:
        raise ValueError("Eagle 备注过长，不截断原文")
    result = {
        "asset_id": asset_id,
        "eagle_id": asset.key,
        "source": asset.source.name,
        "library": str(asset.source.root),
        "relative": asset.relative,
        "before": before,
        "annotation": after,
        "applied": False,
    }
    result["confirmation"] = _digest(["eagle.annotation.v2", result, text, snapshot])
    return result, snapshot


def eagle_preview(asset: Asset, asset_id: str, text: str) -> dict:
    """Offline preview. The digest binds inputs; authorization belongs to the caller."""
    return _plan(asset, asset_id, text)[0]


def _api(endpoint: str, key: str = "", annotation: str | None = None) -> dict:
    url = "/api/" + endpoint
    body = None
    if endpoint == "item/info":
        url += "?" + urlencode({"id": key})
    elif endpoint == "item/update" and isinstance(annotation, str):
        body = _encode({"id": key, "annotation": annotation})
    elif endpoint != "library/info":
        raise ValueError("未知 Eagle 操作")
    conn = http.client.HTTPConnection("127.0.0.1", 41595, timeout=10)
    try:
        conn.request(
            "GET" if body is None else "POST",
            url,
            body,
            {"Content-Type": "application/json"},
        )
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("Eagle HTTP 状态异常")
        length = getattr(response, "length", None)
        raw = response.read(_LIMIT + 1)
        if len(raw) > _LIMIT or (length is not None and length != len(raw)):
            raise ValueError("Eagle 响应过大或不完整")
        payload = _decode(raw)
    except (OSError, http.client.HTTPException) as exc:
        raise ValueError("Eagle 请求失败") from exc
    finally:
        conn.close()
    if payload.get("status") != "success":
        raise ValueError("Eagle 未确认成功")
    data = payload.get("data")
    if data is None and endpoint == "item/update":
        return {}
    if not isinstance(data, dict):
        raise ValueError("Eagle 返回数据异常")
    return data


def _library_id(root: Path) -> str | int | None:
    library = _api("library/info").get("library")
    if not isinstance(library, dict) or not isinstance(library.get("path"), str):
        raise ValueError("无法核对 Eagle 当前图库")
    # Treat the server path as text only. Never resolve/stat an untrusted UNC path.
    reported = Path(library["path"])
    if (
        not reported.is_absolute()
        or reported.anchor.lower() != root.anchor.lower()
        or reported.parts[1:] != root.parts[1:]
    ):
        raise ValueError("Eagle 当前图库不符")
    key = library.get("id")
    if key is not None and (type(key) not in (str, int) or key == ""):
        raise ValueError("Eagle 图库 ID 异常")
    return key


def _protected(item: dict) -> dict:
    return {key: item[key] for key in ("tags", "star", "folders", "comments", "url") if key in item}


def eagle_apply(asset: Asset, asset_id: str, text: str, confirmation: str) -> dict:
    """One explicitly authorized operation; never queue behind another write."""
    if not _EAGLE_WRITE.acquire(blocking=False):
        raise ValueError("正在写回 Eagle，请勿并发操作")
    try:
        return _apply(asset, asset_id, text, confirmation)
    finally:
        _EAGLE_WRITE.release()


def _apply(asset: Asset, asset_id: str, text: str, confirmation: str) -> dict:
    if type(confirmation) is not str or not re.fullmatch("[a-f0-9]{64}", confirmation):
        raise ValueError("请提供本次预览的完整确认摘要")
    plan, target = _plan(asset, asset_id, text)
    if not secrets.compare_digest(confirmation, plan["confirmation"]):
        raise ValueError("确认摘要不匹配，请重新预览")
    library_id = _library_id(asset.source.root)

    def guard() -> None:
        if _library_id(asset.source.root) != library_id or _nodes(asset) != target.nodes:
            raise ValueError("Eagle 图库或条目发生变化")

    def current() -> dict:
        item = _api("item/info", asset.key)
        _check_item(item, asset, target.size)
        guard()
        return item

    initial = current()
    if initial["annotation"] == plan["annotation"]:
        return {**plan, "applied": True, "already_applied": True}
    if initial["annotation"] != plan["before"]:
        raise ValueError("Eagle 旧注冲突，请重读")
    latest = current()
    if latest["annotation"] != plan["before"] or _protected(latest) != _protected(initial):
        raise ValueError("Eagle 写入前条目已变化，请重读")
    # The image or metadata can change during item/info without changing its ID.
    if _bound_snapshot(asset, asset_id) != target:
        raise ValueError("Eagle 写入前本地原图或元数据已变化，请重读")
    guard()

    phase = "更新响应"
    try:
        ack = _api("item/update", asset.key, plan["annotation"])
        # A status-only acknowledgement is provisional; any echoed fields must match.
        echoed = {"id": asset.key, "annotation": plan["annotation"], **ack}
        if _check_item(echoed, asset, target.size) != plan["annotation"]:
            raise ValueError("Eagle 更新响应不符")
        phase = "回读"
        guard()
        updated = current()
        if updated["annotation"] != plan["annotation"] or _protected(updated) != _protected(latest):
            raise ValueError("回读不符")
        # Eagle may still be flushing metadata. The original bytes must be unchanged.
        disk = _snapshot(asset, (plan["before"], plan["annotation"]))
        if disk._replace(metadata=target.metadata) != target:
            raise ValueError("回读时原图已变化")
    except (Exception, KeyboardInterrupt) as exc:
        raise EagleWriteUnconfirmed(
            f"Eagle {phase}未确认，可能已经写入。请人工核对，勿自动重试或回滚"
        ) from exc
    return {**plan, "applied": True, "already_applied": False}
