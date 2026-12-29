"""Local, attributed knowledge. Document registrations never cache source text."""

import hashlib
import heapq
import json
import os
import re
import sqlite3
import stat
import sys
import unicodedata
from bisect import bisect_right
from contextlib import closing, contextmanager
from copy import deepcopy
from pathlib import Path

from .knowledge_data import METHODS

_DOCUMENTS = ("guide", "project", "note")
_DEFAULT = ("method", *_DOCUMENTS)
SCOPES = (*_DEFAULT, "feedback", "opinion")
_MAX_BYTES = 1024 * 1024
_PRIVATE = re.compile(
    r"password|passwd|secret|credential|token|private|confidential|api[-_ ]?key|privacy|"
    r"密码|密钥|凭据|凭证|隐私|私密|私人|私钥|个人档案|会话记录|聊天记录|课程|"
    r"直接反馈|用户反馈|作者观点|不公开|不外传|仅内部|保密|联系方式|"
    r"^(agents?|claude|gemini|skill|config|settings|history|chat|logs?|memory|"
    r"env|feedback|opinions?|sessions?|cookies?|auth|ssh|keys?)(?:$|[._-])",
    re.I,
)
# Reject the file, not just the matching line: an adjacent paragraph may hold the value.
_SENSITIVE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f]|-----BEGIN [^\n]*PRIVATE KEY|"
    r"password|passwd|api[-_ ]?key|access[-_ ]?key|secret|credential|"
    r"\b(?:private|confidential|bearer)\b|"
    r"""(?:token|authorization|cookie|signature|签名|口令|电话|住址|邮箱)["'`*_\s]*[:=]|"""
    r"[\w.+-]@[\w.-]+\.\w+|://[^/\s@]+@|"
    r"密码|密钥|凭据|凭证|隐私|私密|私钥|私人记录|私人笔记|个人档案|身份证|"
    r"联系方式|不公开|不外传|仅内部|仅自己|保密|机密|"
    r"^[ \t>#*_-]*(?:直接反馈|用户反馈|作者观点|反馈记录|课程笔记|私人|敏感|内部|"
    r"feedback\b|(?:author )?opinions?\b)",
    re.I | re.M,
)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _version(row):
    return _digest(json.dumps(row, sort_keys=True, ensure_ascii=False).encode())


def _text(value, maximum=256):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\0" in value:
        raise ValueError(f"需要非空文本，最多 {maximum} 字")
    return value.strip()


def _check_path(path: Path):
    if (
        ".." in path.parts
        or str(path).startswith(("\\\\", "//"))
        or any(":" in part for part in path.parts[1:])
    ):
        raise ValueError("请指定本地路径，不能含上级跳转")
    if os.name == "nt":
        import ctypes

        reserved = getattr(os.path, "isreserved", lambda part: Path(part).is_reserved())
        if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3, 6) or any(
            p.endswith((" ", ".")) or reserved(p) for p in path.parts[1:]
        ):
            raise ValueError("需要本机普通路径")
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            return
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("不支持链接、联接或重解析点")
        if part != path and not stat.S_ISDIR(info.st_mode):
            raise ValueError("上级路径应为目录")
        if part == path and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
            raise ValueError("只支持普通单文件")


@contextmanager
def _store(state, *, write=False):
    path = state.absolute() / "knowledge.sqlite3"
    _check_path(path)
    if not write and not path.exists():
        yield None
        return
    for suffix in ("-journal", "-shm", "-wal"):
        sidecar = path.with_name(path.name + suffix)
        _check_path(sidecar)
        # An immutable reader cannot see uncheckpointed WAL or recover a hot journal.
        if not write and suffix != "-shm" and sidecar.exists() and sidecar.stat().st_size:
            raise OSError("知识库有未合并的日志，请等写入结束并关闭其他连接后重试")
    if write:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not path.exists():
            path.touch(mode=0o600)
    try:
        uri = path.as_uri() + ("?mode=rw" if write else "?mode=ro&immutable=1")
        with closing(sqlite3.connect(uri, uri=True)) as db, db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA temp_store=MEMORY")
            if write:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS entries("
                    "id TEXT PRIMARY KEY, scope TEXT NOT NULL, project TEXT, data TEXT NOT NULL)"
                )
                db.execute("BEGIN IMMEDIATE")
            else:
                db.execute("PRAGMA query_only=ON")
            yield db
    except sqlite3.Error as exc:
        raise OSError("知识库不可用，请检查状态目录和数据库") from exc


def _put(db, row):
    db.execute(
        "INSERT OR REPLACE INTO entries VALUES (?,?,?,?)",
        (row["id"], row["scope"], row.get("project"), json.dumps(row)),
    )
    return row


def validate_record(record: dict) -> dict:
    """Return a normalized preview, including ID and new version, without accessing state."""
    if not isinstance(record, dict) or record.get("scope") not in SCOPES:
        raise ValueError("请指定有效的 scope")
    scope = record["scope"]
    required = {"source"}
    if scope in ("method", "opinion"):
        required.update(("conditions", "limits"))
    if scope == "feedback":
        required.update(("project", "purpose", "conditions"))
    row = {
        "scope": scope,
        "title": _text(record.get("title")),
        "body": _text(record.get("body"), 32000),
    }
    optional = {"project", "author", "license", "conditions", "limits"}
    for key in sorted(required | (optional & record.keys())):
        row[key] = _text(record.get(key), 256 if key == "project" else 2048)
    tags = record.get("tags", [])
    if not isinstance(tags, list) or len(tags) > 64:
        raise ValueError("tags 需为最多 64 个短语的列表")
    row["tags"] = list(dict.fromkeys(_text(tag, 80) for tag in tags))
    if scope == "feedback":
        if record.get("confirmed") is not True:
            raise ValueError("保存反馈须由用户确认")
        row["confirmed"] = True
        if "asset_id" in record:
            from .catalog import IMAGE_ID

            asset_id = _text(record["asset_id"])
            if not IMAGE_ID.fullmatch(asset_id):
                raise ValueError("关联图片需要完整 asset_id")
            row["asset_id"] = asset_id
        for key in ("display", "adopt"):
            value = record.get(key)
            if value is not None and type(value) is not bool:
                raise ValueError("display 和 adopt 分别用 true、false 或 null")
            row[key] = value
        if row["display"] is None and row["adopt"] is None:
            raise ValueError("至少要明确表态展示或采用，未表态不能记为反馈")
    if record.keys() - row.keys() - {"id", "version"}:
        raise ValueError("记录含未知字段")
    if "version" in record and (
        not isinstance(record["version"], str)
        or not re.fullmatch("[0-9a-f]{64}", record["version"])
    ):
        raise ValueError("记录版本格式无效")
    rid = record.get("id", "K-" + _version(row)[:24])
    if not isinstance(rid, str) or not re.fullmatch(r"K-[a-zA-Z0-9_-]{1,64}", rid):
        raise ValueError("自建记录 ID 必须以 K- 开头，示例 K-cover")
    row["id"] = rid
    row["version"] = _version(row)
    return row


def save_record(state: Path, record: dict, *, expected: str | None = None) -> dict:
    """Create, or update by id and previously observed version."""
    row = validate_record(record)
    rid = row["id"]
    with _store(state, write=True) as db:
        old = db.execute("SELECT data FROM entries WHERE id=?", (rid,)).fetchone()
        previous = json.loads(old[0]) if old else {}
        if expected is None and row == previous:
            return previous
        if expected != previous.get("version"):
            raise ValueError("版本冲突，请重新读取后再修改")
        if previous and previous["scope"] != row["scope"]:
            raise ValueError("不能改变已有记录的范围")
        if previous and previous.get("asset_id") != row.get("asset_id"):
            raise ValueError("不能将已有反馈转给另一张图，请另存新记录")
        return _put(db, row)


def _visible_markdown(data):
    try:
        text = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError:
        raise ValueError("资料需要 UTF-8 编码") from None
    if _SENSITIVE.search(unicodedata.normalize("NFKC", text)):
        raise ValueError("资料含疑似敏感内容，请另存经审核的公开节选")

    # Keep line numbers aligned even when a heading appears inside hidden metadata.
    lines = text.split("\n")
    delimiter = lines[0].strip()
    if delimiter in ("---", "+++"):
        for end in range(1, len(lines)):
            if lines[end].strip() == delimiter:
                lines[: end + 1] = [""] * (end + 1)
                break
        else:
            raise ValueError("资料开头的元数据块未闭合")
    text = re.sub(
        r"<!--.*?(?:-->|\Z)",
        lambda m: "\n" * m[0].count("\n"),
        "\n".join(lines),
        flags=re.S,
    )
    if not text.strip() or re.search(
        r"<(?:script|style|details|input|iframe)\b|\bhidden\s*[=>]", text, re.I
    ):
        raise ValueError("需要可直接阅读的 Markdown 正文")
    return text


def _read_document(path, *, expected=None):
    # On macOS the system temp directory resolves below /private/var/folders/xx/.../T/.
    # Exempt only the first "private"; every descendant still passes the same checks.
    parts = path.parts
    mac_temp = (
        sys.platform == "darwin"
        and parts[:4] == ("/", "private", "var", "folders")
        and len(parts) >= 8
        and len(parts[4]) == 2
        and parts[6] == "T"
    )
    if path.suffix.lower() not in (".md", ".markdown") or any(
        p.startswith(".")
        or p.lower().endswith((".library", ".photoslibrary", ".lrdata"))
        or _PRIVATE.search(Path(p).stem)
        for p in parts[2 if mac_temp else 1 :]
    ):
        raise ValueError("只接受明确指定、非隐私的 Markdown 资料")
    _check_path(path)
    before = path.lstat()
    if before.st_size > _MAX_BYTES:
        raise ValueError("资料文件超过 1 MiB")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not os.path.samestat(info, before) or info.st_nlink != 1:
            raise ValueError("文件已更换")
        data = stream.read(_MAX_BYTES + 1)
    version = _digest(data)
    if len(data) > _MAX_BYTES or (expected is not None and expected != version):
        raise ValueError("文件版本变化，请核对后重新登记")
    return _visible_markdown(data), version


def _registration(path, project, scope, version):
    key = _version([project, scope, os.path.normcase(str(path))])
    return dict(
        id="D-" + key[:24],
        source=str(path),
        project=project,
        scope=scope,
        version=version,
        title=path.stem,
    )


def link_document(state: Path, path: Path, project: str, *, scope: str = "guide") -> dict:
    if scope not in _DOCUMENTS:
        raise ValueError("资料范围应为 guide、project 或 note")
    project = _text(project)
    path = path.absolute()
    _, version = _read_document(path)
    row = _registration(path, project, scope, version)
    with _store(state, write=True) as db:
        return _put(db, row)


def unlink_document(state: Path, record_id: str) -> dict:
    match = re.fullmatch(r"(D-[0-9a-f]{24})(?::([0-9a-f]{64}):[1-9]\d*)?", _text(record_id))
    if not match:
        raise ValueError("请指定文档或章节 ID")
    rid, version = match.groups()
    with _store(state, write=True) as db:
        row = db.execute("SELECT data FROM entries WHERE id=?", (rid,)).fetchone()
        if row is None:
            raise ValueError("文档未登记")
        if version and version != json.loads(row[0])["version"]:
            raise ValueError("章节版本过期，请核对文档 ID")
        db.execute("DELETE FROM entries WHERE id=?", (rid,))
    return {"id": rid, "unlinked": True}


def _sections(row, *, whole=False):
    text, version = _read_document(Path(row["source"]), expected=row["version"])
    if whole:
        yield dict(row, body=text, line=1)
        return
    lines = text.splitlines()
    starts = []
    fence = ""
    for i, line in enumerate(lines):
        if fence:
            if re.fullmatch(r" {0,3}" + fence + fence[0] + r"*\s*", line):
                fence = ""
        elif match := re.match(r" {0,3}(`{3,}|~{3,})", line):
            fence = match[1]
        elif match := re.match(r" {0,3}#{1,6}\s+(\S.*)", line):
            starts.append((i, match[1].strip()[:256]))
    if not starts or starts[0][0]:
        starts.insert(0, (0, row["title"]))
    for index, (start, title) in enumerate(starts):
        end = starts[index + 1][0] if index + 1 < len(starts) else len(lines)
        body = "\n".join(lines[start:end]).strip()
        if body:
            rid = f"{row['id']}:{version}:{start + 1}"
            yield dict(
                row,
                document_id=row["id"],
                id=rid,
                line=start + 1,
                title=title,
                body=body,
            )


def _registered_document(key, scope, project, data):
    """Check the registration against its project and stable ID before opening any path."""
    try:
        row = json.loads(data)
        path = Path(row["source"])
        version = row["version"]
        if (
            scope in _DOCUMENTS
            and path.is_absolute()
            and re.fullmatch("[0-9a-f]{64}", version)
            and key == row["id"]
            and row == _registration(path, _text(project), scope, version)
        ):
            return row
    except (ValueError, KeyError, TypeError, RecursionError):
        pass
    raise ValueError("文档登记信息损坏，请核对后重新登记")


def _records(state, scopes, project, rid=None, warnings=None):
    if not scopes:
        return
    if "method" in scopes and project is None and (not rid or rid.startswith("PK")):
        for card in deepcopy(METHODS):
            card.update(
                scope="method",
                author="refelo",
                license="CC BY 4.0",
                source="Personal Aesthetic AI · 原创方法示例（Agent 辅助编写）",
            )
            card["version"] = _version(card)
            yield card
    if rid and rid.startswith("PK"):
        return
    with _store(state) as db:
        if db is None:
            return
        # Apply the caller's boundaries before decoding any text or opening a document.
        args = list(scopes)
        sql = (
            "SELECT id,scope,project,data FROM entries WHERE scope IN ("
            + ",".join("?" for _ in args)
            + ")"
        )
        if project is not None:
            sql += " AND project=?"
            args.append(project)
        if rid:
            sql += " AND id=?"
            args.append(rid.split(":")[0])
        for key, scope, owner, data in db.execute(sql, args):
            if isinstance(key, str) and re.fullmatch(r"D-[0-9a-f]{24}", key):
                try:
                    row = _registered_document(key, scope, owner, data)
                    yield from _sections(row, whole=rid == key)
                except (OSError, ValueError) as exc:
                    if rid:
                        raise
                    if warnings is not None:
                        reason = (
                            "文件缺失或无法读取"
                            if isinstance(exc, OSError)
                            else "登记、版本或内容校验失败"
                        )
                        warnings.append(f"已跳过 {key}：{reason}，请核对后重新登记。")
            else:
                row = json.loads(data)
                if (
                    not isinstance(row, dict)
                    or not isinstance(key, str)
                    or not key.startswith("K-")
                    or row.get("id") != key
                    or row.get("scope") != scope
                    or row.get("project") != owner
                ):
                    raise ValueError("知识记录与登记信息不符")
                yield row


def get_record(
    state: Path,
    record_id: str,
    *,
    allow_opinions: bool = False,
    allow_feedback: bool = False,
) -> dict:
    """Load a full record; an ID alone does not grant access to private feedback."""
    rid = _text(record_id)
    scopes = set(_DEFAULT)
    if allow_opinions is True:
        scopes.add("opinion")
    if allow_feedback is True:
        scopes.add("feedback")
    for row in _records(state, scopes, None, rid):
        if row["id"] == rid:
            return row
    raise ValueError("找不到该记录，或不在启用范围内")


def feedback_for(state: Path, asset_id: str, *, limit: int = 8) -> dict:
    """Only for explicit requests, after resolving the current image identity."""
    matches = []
    for row in _records(state, {"feedback"}, None):
        if row.get("asset_id") != asset_id or row.get("confirmed") is not True:
            continue
        if len(matches) == limit:
            return {"items": matches, "more": True}
        matches.append(
            {
                key: row.get(key)
                for key in ("id", "project", "title", "purpose", "conditions", "display", "adopt")
            }
            | {"excerpt": row["body"][:240]}
        )
    return {"items": matches, "more": False}


def _normalize(text):
    return unicodedata.normalize("NFKC", text).casefold()


def _pairs(term):
    if len(term) > 2 and re.fullmatch("[一-鿿]+", term):
        return {term[i : i + 2] for i in range(len(term) - 1)}
    return set()


def _score(row, terms):
    title = _normalize(" ".join([row["title"], *row.get("tags", [])]))
    # A shared directory name should not qualify every section of every guide.
    keys = ("body", "purpose", "conditions", "limits", "author")
    if "document_id" not in row:
        keys += ("source",)
    text = _normalize(" ".join(row.get(k, "") for k in keys))
    score = 0
    for term in terms:
        if term == row["id"].casefold():
            return 10000
        if term in title:
            score += 5
        elif term in text:
            score += 3
        elif pairs := _pairs(term):
            score += sum(pair in title or pair in text for pair in pairs) / len(pairs)
    return score


def _excerpt(body, terms):
    normalized = _normalize(body)

    def first(words):
        return min(((i, word) for word in words if (i := normalized.find(word)) >= 0), default=None)

    hit = first(terms) or first(pair for term in terms for pair in _pairs(term))
    if hit is None:  # Title, tags or other metadata matched.
        return body[:480]
    offset, word = hit
    start = max(0, offset - 100)
    if word not in _normalize(body[start : start + 480]):
        # NFKC and case folding can expand and contract the text before the hit.
        # Map the normalized position back without building a per-character index.
        offset = (
            bisect_right(range(len(body) + 1), offset, key=lambda i: len(_normalize(body[:i]))) - 1
        )
        start = max(0, offset - 100)
    return body[start : start + 480]


def find(
    state: Path,
    query: str,
    *,
    scopes: list[str] | None = None,
    project: str | None = None,
    limit: int = 5,
    allow_opinions: bool = False,
    warnings: list[str] | None = None,
) -> list[dict]:
    """Search selected scopes; feedback requires an explicit 'feedback' scope.

    Pass warnings=[] to collect skipped document IDs and reasons without file paths or text.
    Only documents inside the requested scope and project are checked.
    """
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit 需在 1 到 100 之间")
    if warnings is not None and not isinstance(warnings, list):
        raise ValueError("warnings 应为接收文档警告的列表")
    if scopes is not None and (
        not isinstance(scopes, list) or any(s not in SCOPES for s in scopes)
    ):
        raise ValueError("未知检索范围")
    selected = set((*_DEFAULT, "opinion") if scopes is None else scopes)
    if allow_opinions is not True:
        selected.discard("opinion")
    if project is not None:
        project = _text(project)
    terms = sorted(set(re.findall(r"\w+(?:[:-]\w+)*", _normalize(_text(query)))))
    if not terms or not selected:
        return []
    results = []
    for row in _records(state, selected, project, warnings=warnings):
        score = _score(row, terms)
        if score:
            body = row["body"]
            if len(body) > 480:
                row = dict(row, body=_excerpt(body, terms), truncated=True)
            heapq.heappush(results, (score, row["id"], row))
            if len(results) > limit:
                heapq.heappop(results)
    return [row for _, _, row in sorted(results, reverse=True)]
