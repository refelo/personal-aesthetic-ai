"""Local, content-addressed notes. No media discovery or automatic previews."""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import subprocess
import tempfile
from typing import BinaryIO
import unicodedata
import zlib

from .project import Project, directory_id, exclusive


_MAX = 128 * 1024
_ID = re.compile(r"moment:([0-9a-f]{64})")
_TIMECODE = re.compile(r"(?:[0-9]{1,6}:)?[0-5]?[0-9]:[0-5][0-9](?:\.[0-9]{1,6})?")
_TEXT = {
    "project",
    "work",
    "author",
    "source",
    "speaker",
    "note",
    "mark",
    "evidence",
    "limitations",
    "keyframe",
}
_CLOCKS = {"source_s", "recording_s", "capture_s", "capture_end_s"}
_UNSAFE = (
    stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_OFFLINE | stat.FILE_ATTRIBUTE_DEVICE
)


def _path_syntax(path: Path) -> None:
    """Lexical checks only: no disk, network, or link resolution."""
    if (
        not path.is_absolute()
        or ".." in path.parts
        or str(path).startswith(("//", "\\\\"))
        or any(":" in part or "\0" in part for part in path.parts[1:])
    ):
        raise ValueError("需要本机绝对路径")
    if os.name == "nt":
        reserved = getattr(os.path, "isreserved", lambda p: Path(p).is_reserved())
        if not re.fullmatch(r"[A-Za-z]:", path.drive) or any(
            p.endswith((" ", ".")) or reserved(p) for p in path.parts[1:]
        ):
            raise ValueError("需要本机普通路径")


def _local(path: Path) -> Path:
    _path_syntax(path)
    if os.name == "nt":
        import ctypes

        if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3, 6):
            raise ValueError("需要本机磁盘")
    for item in (*reversed(path.parents), path):
        try:
            info = item.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & _UNSAFE:
            raise ValueError("不支持链接或重定向")
        if item != path and not stat.S_ISDIR(info.st_mode):
            raise ValueError("父目录异常")
    return path


def _identity(info: os.stat_result) -> tuple:
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_size == 0
        or getattr(info, "st_file_attributes", 0) & _UNSAFE
    ):
        raise ValueError("需要独立普通文件")
    # Windows lstat/fstat can disagree about ctime on a newly closed file.
    stamp = getattr(info, "st_birthtime_ns", None) if os.name == "nt" else info.st_ctime_ns
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, stamp


@contextmanager
def _open_file(path: Path):
    """Pin the selected file for the entire read, including child process use."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        before = _identity(_local(path).lstat())
        fd = os.open(path, flags | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        raise OSError("无法读取选定的本地文件") from None
    with os.fdopen(fd, "rb", buffering=0) as stream:
        if _identity(os.fstat(fd)) != before:
            raise ValueError("打开时文件已变化")
        yield stream
        try:
            if _identity(os.fstat(fd)) != before or _identity(_local(path).lstat()) != before:
                raise ValueError("读取期间文件已变化")
        except OSError:
            raise OSError("无法复核文件版本") from None


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("JSON 含重复字段")
    return obj


def _snapshot(path: Path, maximum: int) -> tuple[bytes, tuple]:
    with _open_file(path) as stream:
        version = _identity(os.fstat(stream.fileno()))
        data = stream.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError("文件过大")
    return data, version


def _decode(data: bytes) -> dict:
    try:
        obj = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise ValueError("无法读取 JSON") from None
    if not isinstance(obj, dict):
        raise ValueError("需要 JSON 对象")
    return obj


def _seconds(value) -> float:
    if isinstance(value, str):
        if not _TIMECODE.fullmatch(value):
            raise ValueError("时码格式为 HH:MM:SS.sss 或 MM:SS.sss")
        value = sum(float(part) * 60**i for i, part in enumerate(reversed(value.split(":"))))
    if type(value) not in (int, float) or not 0 <= value <= 1e9:
        raise ValueError("需要非负有限秒数")
    return round(float(value), 6) or 0.0


def _normalize(record: dict, *, stored=False) -> dict:
    extra = {"source_sha256"} if stored else set()
    if (
        not isinstance(record, dict)
        or record.keys() - _TEXT - _CLOCKS - {"preview", "source_path"} - extra
    ):
        raise ValueError("视频笔记含未知字段")
    row = {}
    for field in _TEXT & record.keys():
        value = record[field]
        if not isinstance(value, str) or not value.strip() or "\0" in value:
            raise ValueError(f"{field} 需要非空文本")
        row[field] = value.strip()
    if "work" not in row or "note" not in row:
        raise ValueError("请填写作品 work 与观点 note")
    for field in _CLOCKS & record.keys():
        row[field] = _seconds(record[field])
    if "capture_end_s" in row and (
        "capture_s" not in row or row["capture_end_s"] < row["capture_s"]
    ):
        raise ValueError("圈画起止时间不匹配")
    preview = record.get("preview", False)
    if type(preview) is not bool or preview != ("source_path" in record):
        raise ValueError("本机源片路径与预览授权须同时提供")
    if preview:
        name = record["source_path"]
        if (
            not isinstance(name, str)
            or "source_s" not in row
            or Path(name).suffix.lower() not in (".mp4", ".mov", ".m4v", ".mkv", ".webm")
        ):
            raise ValueError("请指定支持的本机源片与源时码")
        row.update(preview=True, source_path=name)
        if stored:
            digest = record.get("source_sha256")
            if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
                raise ValueError("源片摘要无效")
            row["source_sha256"] = digest
    elif "source_sha256" in record:
        raise ValueError("源片信息不完整")
    return row


def _digest(stream: BinaryIO) -> str:
    stream.seek(0)
    digest = hashlib.file_digest(stream, "sha256").hexdigest()
    stream.seek(0)
    return digest


def _encode(row: dict) -> tuple[str, bytes]:
    raw = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    if len(raw) > _MAX:
        raise ValueError("单条笔记不能超过 128 KiB")
    return "moment:" + hashlib.sha256(raw).hexdigest(), raw


def _public(row: dict, mid: str) -> dict:
    return {"id": mid, **{k: v for k, v in row.items() if k != "source_path"}}


def _folder(state: Path) -> Path:
    if not isinstance(state, Path):
        raise ValueError("需要本机状态目录 Path")
    return _local(state.absolute() / "moments")


def _filename(mid: str) -> str:
    match = _ID.fullmatch(mid) if isinstance(mid, str) else None
    if not match:
        raise ValueError("无效笔记 ID")
    return match[1] + ".json"


def validate_moment(record: dict) -> dict:
    """Normalize a new record without touching state or probing any named file."""
    row = _normalize(record)
    if row.get("preview"):
        _path_syntax(Path(row["source_path"]))
    # Reserve the exact space needed for the digest added at binding time.
    _encode(dict(row, source_sha256="0" * 64) if row.get("preview") else row)
    return row


def save_moment(state: Path, record: dict, *, expected: str | None = None) -> dict:
    """Save an immutable version; expected guards identical re-imports."""
    row = validate_moment(record)
    if expected is not None and (not isinstance(expected, str) or not _ID.fullmatch(expected)):
        raise ValueError("预期版本须为笔记 ID")
    if row.get("preview"):
        with _open_file(Path(row["source_path"])) as source:
            row["source_sha256"] = _digest(source)
    mid, raw = _encode(row)
    if expected is not None and expected != mid:
        raise ValueError("笔记或源片与预期版本不一致")
    folder = _folder(state)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with exclusive(folder / ".write.lock"):
        dest = _local(folder / _filename(mid))
        if dest.exists():
            return get_moment(state, mid)
        _publish(dest, raw)
    return _public(row, mid)


def _publish(dest: Path, raw: bytes, *, verify=None) -> tuple:
    """Publish an immutable note without replacing a concurrent writer's file."""
    fd, name = tempfile.mkstemp(dir=dest.parent)
    temp = Path(name)
    created = None
    try:
        with os.fdopen(fd, "wb") as tmp:
            created = os.fstat(fd)
            tmp.write(raw)
            tmp.flush()
            os.fsync(fd)
        if verify is not None:
            verify()
        if not os.path.samestat(created, _local(temp).lstat()) or _snapshot(temp, _MAX)[0] != raw:
            raise ValueError("笔记暂存文件已变化")
        if os.name == "nt":
            os.rename(temp, dest)
        else:
            os.link(temp, dest)  # POSIX rename can overwrite a newly appeared file.
    finally:
        if (
            created is not None
            and os.path.lexists(temp)
            and os.path.samestat(created, temp.lstat())
        ):
            temp.unlink()
    info = _local(dest).lstat()
    if not os.path.samestat(created, info):
        raise ValueError("保存后笔记已更换")
    return _identity(info)


def _load(state: Path, mid: str) -> dict:
    name = _filename(mid)
    data, _ = _snapshot(_folder(state) / name, _MAX)
    row = _normalize(_decode(data), stored=True)
    if _encode(row)[0] != mid:
        raise ValueError("笔记摘要不符")
    return row


def get_moment(state: Path, moment_id: str) -> dict:
    return _public(_load(state, moment_id), moment_id)


def unbind_moment(project: Project, moment_id: str, *, apply: bool = False) -> dict:
    """Retire exactly one project-owned binding, keeping its text and all clocks."""
    if type(apply) is not bool:
        raise ValueError("请明确是否应用")
    name = _filename(moment_id)
    project.verify()
    folder = _folder(project.state)
    parents = directory_id(project.state), directory_id(folder)
    with exclusive(folder / ".write.lock") if apply else nullcontext():
        old = folder / name
        original = _snapshot(old, _MAX)
        row = _normalize(_decode(original[0]), stored=True)
        # Reading tolerates formatting changes; removing a record requires exact bytes.
        if _encode(row) != (moment_id, original[0]):
            raise ValueError("笔记格式或摘要已变化，请保留原件并核对")
        if not row.get("preview"):
            raise ValueError("此笔记没有取帧绑定")
        _path_syntax(Path(row["source_path"]))  # Never probe the source, even on apply.
        for field in ("preview", "source_path", "source_sha256"):
            del row[field]
        new_id, raw = _encode(row)
        dest = _local(folder / _filename(new_id))

        def verify_binding():
            project.verify()
            current = directory_id(project.state), directory_id(folder)
            if current != parents or _snapshot(old, _MAX) != original:
                raise ValueError("项目目录或绑定笔记已变化，请重新核对")

        try:
            version = _identity(dest.lstat())
        except FileNotFoundError:
            version = _publish(dest, raw, verify=verify_binding) if apply else None
        if version is not None and _snapshot(dest, _MAX) != (raw, version):
            raise ValueError("纯文字笔记格式或内容不符，请保留两份记录并核对")
        if apply:
            verify_binding()
            if _identity(_local(dest).lstat()) != version:
                raise ValueError("纯文字笔记已变化，请重新核对")
            old.unlink()
    return {"applied": apply, "old_id": moment_id, "new_id": new_id}


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _query(query: str) -> tuple[set[str], list[tuple[str, float]]]:
    terms, clocks = set(), []
    for term in _fold(query).split():
        field, sep, value = term.partition("=")
        if sep and field in _CLOCKS:
            if re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,6})?", value):
                value = float(value)
            clocks.append((field, _seconds(value)))
        elif _TIMECODE.fullmatch(term):
            clocks.append(("source_s", _seconds(term)))
        else:
            terms.add(term)
    return terms, clocks


def find_moments(
    state: Path,
    query: str,
    *,
    limit: int = 5,
    project: str | None = None,
    warnings: list[str] | None = None,
) -> list[dict]:
    """Pass a warnings list to retain valid hits and report a count of unreadable records."""
    if warnings is not None and not isinstance(warnings, list):
        raise ValueError("warnings 需要列表")
    if (
        not isinstance(query, str)
        or len(query) > 1024
        or type(limit) is not int
        or not 1 <= limit <= 100
        or (project is not None and not isinstance(project, str))
    ):
        raise ValueError("检查查询、项目和数量（1–100）")
    terms, clocks = _query(query)
    folder = _folder(state)
    if not folder.exists():
        return []
    hits = []
    skipped = 0
    for path in folder.iterdir():
        if not re.fullmatch(r"[a-f0-9]{64}\.json", path.name):
            continue
        try:
            row = get_moment(state, "moment:" + path.stem)
        except (ValueError, OSError):
            if warnings is None:
                raise
            skipped += 1
            continue
        if project is not None and project != row.get("project"):
            continue
        if any(row.get(field) != value for field, value in clocks):
            continue
        text = _fold("\n".join(v for k, v in row.items() if k in _TEXT))
        if all(term in text for term in terms):
            note = _fold(row["note"])
            score = sum(term in note for term in terms)
            hits.append((-score, row["id"], row))
    if skipped and warnings is not None:
        warnings.append(f"已跳过 {skipped} 条无法读取或校验的时码笔记。")
    return [row for _, _, row in sorted(hits)[:limit]]


def _ffmpeg() -> Path:
    # Never implicitly search the project, execute scripts or probe a UNC path.
    executable = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    for directory in os.get_exec_path():
        try:
            path = _local(Path(directory) / executable)
            if path.is_file() and os.access(path, os.X_OK):
                return path
        except (OSError, ValueError):
            continue
    hint = "WinGet 的 Links 目录可能只含符号链接。" if os.name == "nt" else ""
    raise OSError(
        f"找不到安全可用的 FFmpeg。{hint}请核实来源，将 {executable} 所在的本机实体目录"
        "加入当前进程的 PATH；程序和上级目录均不能是符号链接或重解析点。"
    )


def _png(data: bytes) -> bytes:
    """Require one complete RGB PNG. Do not forward embedded text or EXIF."""
    if len(data) > 6 * 1024 * 1024 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("无有效预览图")
    out, pos, pixels = bytearray(data[:8]), 8, False
    while pos + 12 <= len(data):
        size, tag = struct.unpack_from(">I4s", data, pos)
        end = pos + size + 12
        if end > len(data) or zlib.crc32(data[pos + 4 : end - 4]) != int.from_bytes(
            data[end - 4 : end], "big"
        ):
            break
        if pos == 8:
            if tag != b"IHDR" or size != 13:
                break
            width, height, mode = struct.unpack_from(">II5s", data, pos + 8)
            if not (0 < width <= 1280 and 0 < height <= 1280 and mode == b"\x08\x02\0\0\0"):
                break
        elif tag == b"IDAT":
            pixels |= size > 0
        elif tag == b"IEND" and not size and pixels and end == len(data):
            return bytes(out) + data[pos:end]
        elif tag[:1].isupper():
            break
        if tag in (b"IHDR", b"IDAT", b"sRGB", b"gAMA", b"cHRM", b"pHYs"):
            out.extend(data[pos:end])
        pos = end
    raise ValueError("预览图不完整或格式异常")


def _extract(stream: BinaryIO, suffix: str, seconds: float) -> bytes:
    exe = _ffmpeg()
    pts = round(seconds * 1_000_000)
    demux = (
        ["-f", "matroska"]
        if suffix in (".mkv", ".webm")
        else ["-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0"]
    )
    # Input seek only narrows the search. Preserve the source clock, rescale to
    # microseconds and reject adjacent frames (including after discontinuities).
    filters = (
        f"settb=AVTB,select='eq(pts,{pts})',showinfo,"
        "scale=1280:1280:force_original_aspect_ratio=decrease,format=rgb24"
    )
    args = [
        str(exe),
        "-nostdin",
        "-hide_banner",
        "-nostats",
        "-v",
        "info",
        "-xerror",
        "-copyts",
        "-start_at_zero",
        "-protocol_whitelist",
        "fd",
        *demux,
        "-ss",
        f"{seconds:.6f}",
        "-t",
        "1",
        "-i",
        "fd:",
        "-map",
        "0:V:0",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
        "-frames:v",
        "1",
        "-vf",
        filters,
        "-fps_mode",
        "passthrough",
        "-c:v",
        "png",
        "-f",
        "image2pipe",
        "pipe:1",
    ]
    env = {"LC_ALL": "C", "AV_LOG_FORCE_NOCOLOR": "1"}
    if os.name == "nt" and "SystemRoot" in os.environ:
        env["SystemRoot"] = os.environ["SystemRoot"]
    try:
        result = subprocess.run(
            args, stdin=stream, capture_output=True, timeout=30, env=env, cwd=exe.parent
        )
    except subprocess.TimeoutExpired:
        raise OSError("取帧超时") from None
    except OSError:
        raise OSError("无法运行本地 FFmpeg") from None
    prefix = rb"(?m)^\[Parsed_showinfo_\d+ @ [^\]\r\n]+\]\s+"
    log = result.stderr or b""
    bases = re.findall(prefix + rb"config in time_base:\s*([\d/]+)", log)
    clocks = re.findall(prefix + rb"n:\s*(\d+)\s+pts:\s*(\S+)", log)
    if result.returncode or bases != [b"1/1000000"] or clocks != [(b"0", str(pts).encode())]:
        raise ValueError("无法核准源帧时码，请检查源片、显示时间戳和 FFmpeg 支持")
    return _png(result.stdout)


def frame_bytes(state: Path, moment_id: str) -> bytes:
    """Return one PNG; callers must also enforce current preview permission."""
    row = _load(state, moment_id)
    if not row.get("preview"):
        raise ValueError("未授权此笔记取帧")
    path = Path(row["source_path"])
    with _open_file(path) as source:
        if _digest(source) != row["source_sha256"]:
            raise ValueError("源片已变化")
        frame = _extract(source, path.suffix.lower(), row["source_s"])
        if _digest(source) != row["source_sha256"]:
            raise ValueError("取帧期间源片已变化")
    # A concurrent unbind must also stop a frame that was still being extracted.
    _load(state, moment_id)
    return frame


def hex_marks(path: Path) -> list[dict]:
    """Read just the selected metadata file. Return note fragments, never save."""
    if not isinstance(path, Path) or path.name.lower() not in ("annotation.json", "scrawl.json"):
        raise ValueError("请选择 annotation.json 或 scrawl.json")
    data, _ = _snapshot(path, 8 * 1024 * 1024)
    obj = _decode(data)
    meta = obj.get("annotation", obj) if path.name.lower() == "annotation.json" else obj
    if not isinstance(meta, dict) or not isinstance(meta.get("strokes"), list):
        raise ValueError("未知圈画格式")
    offset = meta.get("videoOffsetMs")
    if offset is not None and (type(offset) not in (float, int) or not -1e9 <= offset <= 1e9):
        raise ValueError("无效录屏偏移")
    marks = []
    for index, stroke in enumerate(meta["strokes"]):
        if not isinstance(stroke, dict):
            raise ValueError("未知笔画格式")
        start, end = stroke.get("t0"), stroke.get("t1")
        if (
            type(start) not in (float, int)
            or type(end) not in (float, int)
            or not 0 <= start <= end <= 1e12
        ):
            raise ValueError("无效笔画时间")
        label = f"Hex 笔画 #{index + 1}"
        points = stroke.get("pts", [])
        if (
            not isinstance(points, list)
            or len(points) % 3
            or any(
                type(x) not in (float, int) or (i % 3 != 2 and not 0 <= x <= 10000)
                for i, x in enumerate(points)
            )
        ):
            raise ValueError("未知笔画坐标")
        if points:
            xs, ys = points[::3], points[1::3]
            label += f" 捕获区域万分比 xyxy={min(xs)},{min(ys)},{max(xs)},{max(ys)}"
        fragment = dict(mark=label, capture_s=start / 1000, capture_end_s=end / 1000)
        if offset is not None and start >= offset:
            fragment["recording_s"] = (start - offset) / 1000
        marks.append(fragment)
    return marks
