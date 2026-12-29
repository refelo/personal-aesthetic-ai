"""Explicit project boundaries. Merely opening a project does not initialize it."""

from __future__ import annotations

import json
import os
import re
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .models import Source

DIRECTORY = ".personal-aesthetic-ai"
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}")


def check_node(path: Path, *, directory: bool = False) -> os.stat_result:
    info = path.lstat()
    flags = getattr(info, "st_file_attributes", 0)
    if stat.S_ISLNK(info.st_mode) or flags & (
        stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_OFFLINE | 0x40000 | 0x400000
    ):
        raise ValueError("不允许使用符号链接或重解析点")
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("需要普通目录")
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("需要独立的普通文件")
    return info


def directory_id(path: Path) -> tuple[int, ...]:
    info = check_node(path, directory=True)
    if os.name == "nt":
        # Python 3.11 reports a 32-bit volume serial; newer Python uses 64 bits.
        born = getattr(info, "st_birthtime_ns", info.st_ctime_ns)
        return info.st_dev & 0xFFFFFFFF, info.st_ino, born
    return info.st_dev, info.st_ino


def local_path(path: Path | str, *, directory: bool = False, new: bool = False) -> Path:
    """Do not resolve links before checking the path that the user supplied."""
    if isinstance(path, str) and not path.strip():
        raise ValueError("路径不能为空")
    path = Path(path).expanduser()
    if ".." in path.parts or str(path).startswith(("\\", "//")):
        raise ValueError("请指定本机路径，避免网络共享和上级目录跳转")
    if path.drive and not path.is_absolute():
        raise ValueError("请指定盘符和完整路径")
    path = path.absolute()
    if os.name == "nt":
        import ctypes

        if not re.fullmatch(r"[A-Za-z]:", path.drive) or ctypes.windll.kernel32.GetDriveTypeW(
            path.anchor
        ) not in (2, 3):
            raise ValueError("请使用本机磁盘")
        if any(":" in part or part != part.rstrip(" .") for part in path.parts[1:]):
            raise ValueError("Windows 路径含无效字符")
    for folder in reversed(path.parents):
        check_node(folder, directory=True)
    if new:
        if os.path.lexists(path):
            raise ValueError("输出位置已存在")
    else:
        check_node(path, directory=directory)
    return path.resolve(strict=not new)


def json_file(path: Path, *, limit: int = 2_097_152) -> dict:
    if check_node(path).st_size > limit:
        raise ValueError("JSON 文件过大")
    with path.open("rb") as handle:
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("JSON 文件过大")

    def unique(pairs):
        obj = dict(pairs)
        if len(pairs) != len(obj):
            raise ValueError("JSON 含重复字段")
        return obj

    try:
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique)
    except RecursionError:
        raise ValueError("JSON 层级过深") from None
    if not isinstance(data, dict):
        raise ValueError("JSON 顶层须为对象")
    return data


def atomic_json(path: Path, data: dict) -> None:
    payload = (json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()
    if os.path.lexists(path):
        check_node(path)
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


@contextmanager
def exclusive(path: Path):
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        raise ValueError("有操作尚未完成，先核实锁的归属，不要并发写入") from None
    try:
        yield
    finally:
        path.rmdir()


def _project_path(root: Path) -> Path:
    path = local_path(root, directory=True)
    if path == Path.home().resolve() or path == path.parent:
        raise ValueError("请指定独立项目，不能使用主目录或磁盘根目录")
    for part in (path, *path.parents):
        if (
            part.name.casefold()
            in {
                ".git",
                ".bf",
                ".ssh",
                ".config",
                ".codex",
                ".agents",
                ".claude",
                ".opencode",
                DIRECTORY,
            }
            or part.suffix.casefold() in {".library", ".lrdata", ".info", ".photoslibrary"}
            or any(os.path.lexists(part / marker) for marker in (".bf", ".billfish", "billfish.db"))
            or (os.path.lexists(part / "metadata.json") and os.path.lexists(part / "images"))
        ):
            raise ValueError("项目不能位于图库、版本控制或工具的私有目录中")
    return path


def _source(name: str, kind: str, root: Path, recursive: bool, preview: bool, identity) -> Source:
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise ValueError("来源名用 1–48 个英文字母、数字、短横线或下划线，以字母或数字开头")
    if kind not in ("folder", "billfish", "eagle"):
        raise ValueError("来源类型应为 folder、billfish 或 eagle")
    if type(recursive) is not bool or type(preview) is not bool or (recursive and kind != "folder"):
        raise ValueError("来源权限无效；只有普通文件夹支持递归选项")
    if not root.is_absolute() or ".." in root.parts or root == root.parent:
        raise ValueError("请指定本机图库目录，不能使用磁盘根目录")
    if (
        not isinstance(identity, (list, tuple))
        or len(identity) not in (2, 3)
        or any(type(x) is not int for x in identity)
    ):
        raise ValueError("缺少目录身份，请重新核对来源")
    return Source(name, kind, root, recursive, preview, tuple(identity))


class Project:
    def __init__(self, root: Path | str):
        if isinstance(root, str) and not root.strip():
            raise ValueError("项目路径不能为空，请明确指定项目")
        self.root = _project_path(Path(root))
        self.identity = directory_id(self.root)
        self.state = self.root / DIRECTORY
        self.config = self.state / "config.json"
        self.owner = self.state / "owner.json"
        self.verify()

    def verify(self) -> None:
        if directory_id(self.root) != self.identity:
            raise ValueError("项目目录已更换，请重新核对")
        if os.path.lexists(self.state):
            check_node(self.state, directory=True)
            if os.path.lexists(self.owner):
                if json_file(self.owner) != self.binding():
                    raise ValueError("私有数据不属于当前项目，请核对原项目，勿自动迁移")
            elif any(
                os.path.lexists(self.state / name)
                for name in ("config.json", "knowledge.sqlite3", "moments", "notes", "vectors")
            ):
                raise ValueError("私有数据缺少项目归属，请先核实来源")

    def binding(self) -> dict:
        return {"project": str(self.root), "identity": list(self.identity), "schema": 1}

    def ensure_state(self) -> Path:
        self.verify()
        self.state.mkdir(mode=0o700, exist_ok=True)
        check_node(self.state, directory=True)
        ignore = self.state / ".gitignore"
        try:
            with ignore.open("x", encoding="ascii") as handle:
                handle.write("*\n")
        except FileExistsError:
            check_node(ignore)
            rules = ignore.read_text("utf-8-sig").splitlines()
            if "*" not in rules or any(rule.startswith("!") for rule in rules):
                raise ValueError("私有目录的 .gitignore 已存在，请确认其排除所有数据后再写入")
        if not os.path.lexists(self.owner):
            with self.owner.open("x", encoding="utf-8") as handle:
                json.dump(self.binding(), handle)
        self.verify()
        return self.state

    def opinions(self) -> bool:
        self.verify()
        receipt = self.state / "install.json"
        if not os.path.lexists(receipt):
            return False
        record = json_file(receipt)
        return (
            record.get("version") == 1
            and record.get("project") == str(self.root)
            and record.get("opinions") == "enable"
        )

    def sources(self) -> dict[str, Source]:
        self.verify()
        if not os.path.lexists(self.config):
            return {}
        data = json_file(self.config)
        if data.get("schema") != 1 or data.get("project") != str(self.root):
            raise ValueError("配置版本或项目路径变化，请核对来源和授权")
        records = data.get("sources")
        if not isinstance(records, list):
            raise ValueError("无效的来源配置")
        sources = {}
        for row in records:
            if not isinstance(row, dict) or not isinstance(row.get("root"), str):
                raise ValueError("无效的来源记录")
            source = _source(
                row.get("name"),
                row.get("kind"),
                Path(row["root"]),
                row.get("recursive"),
                row.get("preview"),
                row.get("directory_id"),
            )
            if (
                any(n.casefold() == source.name.casefold() for n in sources)
                or source.root == Path.home().resolve()
                or self.root.is_relative_to(source.root)
                or source.root.is_relative_to(self.state)
                or any(
                    s.root.is_relative_to(source.root) or source.root.is_relative_to(s.root)
                    for s in sources.values()
                )
            ):
                raise ValueError("来源名或路径冲突")
            sources[source.name] = source
        return sources

    def _store(self, sources: dict[str, Source]) -> None:
        existing = json_file(self.config) if os.path.lexists(self.config) else {}
        rows = {r["name"]: r for r in existing.get("sources", [])}
        atomic_json(
            self.config,
            {
                **existing,
                "schema": 1,
                "project": str(self.root),
                "sources": [
                    {
                        **rows.get(s.name, {}),
                        "name": s.name,
                        "kind": s.kind,
                        "root": str(s.root),
                        "directory_id": list(s.directory_id),
                        "recursive": s.recursive,
                        "preview": s.preview,
                    }
                    for s in sources.values()
                ],
            },
        )

    def add(self, name: str, kind: str, root: Path, *, recursive=False, preview=False) -> Source:
        from .sources import validate_source

        path = local_path(root, directory=True)
        if (
            path == Path.home().resolve()
            or self.root.is_relative_to(path)
            or path.is_relative_to(self.state)
        ):
            raise ValueError("请单独指定资料目录，使项目私有数据和图库分开")
        source = _source(name, kind, path, recursive, preview, directory_id(path))
        validate_source(source)
        with exclusive(self.ensure_state() / "config.lock"):
            sources = self.sources()
            for other in sources.values():
                if other == source:
                    return other
                if other.name.casefold() == name.casefold():
                    raise ValueError("同名来源已存在；修改预览权限请用 source preview")
                if other.root.is_relative_to(path) or path.is_relative_to(other.root):
                    raise ValueError("来源路径重叠，请分别指定互不包含的目录")
            sources[name] = source
            self._store(sources)
        return source

    def change(self, name: str, *, preview: bool | None) -> dict:
        from dataclasses import replace

        # Denying access must work even if someone changed the ignore rules.
        if preview is True:
            self.ensure_state()
        with exclusive(self.state / "config.lock"):
            sources = self.sources()
            if name not in sources:
                raise ValueError("指定的来源未登记")
            if preview is None:
                del sources[name]
            elif type(preview) is bool:
                if preview:
                    self.confirm(sources[name])
                sources[name] = replace(sources[name], preview=preview)
            else:
                raise ValueError("预览选择无效")
            self._store(sources)
        return {"name": name, "removed": preview is None, "preview": bool(preview)}

    def confirm(self, source: Source) -> None:
        if self.sources().get(source.name) != source:
            raise ValueError("来源或预览许可已更改，请重新核对")
        if local_path(
            source.root, directory=True
        ) != source.root or source.directory_id != directory_id(source.root):
            raise ValueError("图库目录已更换，请先断开再重新授权")

    def select(self, names: list[str] | None) -> list[Source]:
        sources = self.sources()
        if names is None:
            return list(sources.values())
        if not names or any(n not in sources for n in names):
            raise ValueError("请明确指定已登记的来源名；不会回退到其他图库")
        return [sources[n] for n in dict.fromkeys(names)]

    def guard_output(self, path: Path) -> Path:
        output = local_path(path, new=True)
        if any(output.is_relative_to(root) for root in self.protected_roots()):
            raise ValueError("不能写入图库或项目私有目录")
        return output

    def protected_roots(self) -> list[Path]:
        return [self.state, *(s.root for s in self.sources().values())]
