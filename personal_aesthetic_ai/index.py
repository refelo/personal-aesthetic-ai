"""Rebuildable, per-source image vectors. Never load a serialized Python object."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import hashlib
import math
import os
from pathlib import Path
import sqlite3
import struct
import tempfile

from .catalog import Catalog, IMAGE_ID, identify
from .models import Source
from .project import Project, check_node, exclusive
from .sources import read_asset

PROVIDERS = ("visual", "clip", "voyage")
MAX_DIM = 8192


@dataclass
class Vectors:
    model: str
    dim: int
    rows: dict[str, tuple[str, bytes]]


def _path(project: Project, src: Source, provider: str) -> Path:
    if provider not in PROVIDERS:
        raise ValueError("未知向量服务")
    folder = project.state / "vectors"
    if os.path.lexists(folder):
        check_node(folder, directory=True)
    token = hashlib.sha256(f"{src.kind}\0{src.name}\0{src.root}".encode()).hexdigest()[:32]
    return folder / f"{token}-{provider}.sqlite3"


def unit(values, *, dim: int = 0) -> list[float]:
    if not 1 <= len(values) <= MAX_DIM or (dim and len(values) != dim):
        raise ValueError("向量维度不匹配")
    length = math.sqrt(sum(v * v for v in values))
    if not math.isfinite(length) or length <= 0:
        raise ValueError("无效向量")
    return [v / length for v in values]


def decode(blob: bytes, dim: int) -> tuple[float, ...]:
    vector = struct.unpack(f"<{dim}f", blob)
    if not 0.999 < sum(v * v for v in vector) < 1.001:
        raise ValueError("向量损坏，请重建索引")
    return vector


def _read(path: Path) -> Vectors:
    if not os.path.lexists(path):
        return Vectors("", 0, {})
    check_node(path)
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            meta = db.execute("SELECT model, dim FROM model WHERE schema_version=1").fetchone()
            if not meta or not isinstance(meta[0], str) or type(meta[1]) is not int:
                raise ValueError("索引格式无效，请重建")
            model, dim = meta
            if not model or not 1 <= dim <= MAX_DIM:
                raise ValueError("索引标识或维度无效")
            rows = {}
            for key, ref, blob in db.execute("SELECT locator, identity, embedding FROM images"):
                if (
                    not isinstance(ref, str)
                    or not IMAGE_ID.fullmatch(ref)
                    or key != ref.rsplit(":", 1)[0]
                    or not isinstance(blob, bytes)
                    or len(blob) != 4 * dim
                ):
                    raise ValueError("索引记录损坏，请重建")
                rows[key] = (ref, blob)
            return Vectors(model, dim, rows)
    except sqlite3.Error as exc:
        raise ValueError("无法打开图片索引，请重建") from exc


def _publish(path: Path, index: Vectors) -> None:
    fd, raw = tempfile.mkstemp(dir=path.parent)
    os.close(fd)
    temp = Path(raw)
    try:
        with closing(sqlite3.connect(temp)) as db:
            db.executescript("""
                CREATE TABLE model(schema_version INTEGER, model TEXT, dim INTEGER);
                CREATE TABLE images(locator TEXT PRIMARY KEY, identity TEXT, embedding BLOB);
            """)
            db.execute("INSERT INTO model VALUES (1,?,?)", (index.model, index.dim))
            db.executemany(
                "INSERT INTO images VALUES (?,?,?)",
                ((key, ref, blob) for key, (ref, blob) in index.rows.items()),
            )
            db.commit()
        if os.path.lexists(path):
            check_node(path)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def database(project: Project, src: Source, provider: str) -> Vectors:
    return _read(_path(project, src, provider))


def _cached_remote(path: Path, encoder, ref: str, data: bytes, *, allow_request: bool):
    """Commit each paid result before the next request, independent of index publication."""
    folder = path.with_suffix(".cache")
    folder.mkdir(exist_ok=True, mode=0o700)
    check_node(folder, directory=True)
    content_hash = ref.rsplit(":", 1)[1]
    token = hashlib.sha256(f"{encoder.identity}:{content_hash}".encode()).hexdigest()
    dest = folder / (token + ".vec")
    if os.path.lexists(dest):
        if check_node(dest).st_size != 32 + 4 * encoder.dimension:
            raise ValueError("在线编码缓存大小异常，请先核对，未重新请求")
        raw = dest.read_bytes()
        if hashlib.sha256(token.encode() + raw[32:]).digest() != raw[:32]:
            raise ValueError("在线编码缓存摘要异常，请先核对，未重新请求")
        decode(raw[32:], encoder.dimension)
        return raw[32:], True
    if not allow_request:
        return None, False
    vector = unit(encoder.image(data), dim=encoder.dimension)
    blob = struct.pack(f"<{encoder.dimension}f", *vector)
    fd, temp = tempfile.mkstemp(dir=folder)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(hashlib.sha256(token.encode() + blob).digest() + blob)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, dest)
    finally:
        Path(temp).unlink(missing_ok=True)
    return blob, False


def build_index(
    project: Project,
    name: str,
    *,
    provider: str = "visual",
    model_path: str | None = None,
    allow_online: bool = False,
    max_requests: int = 0,
    limit: int | None = None,
    rebuild: bool = False,
) -> dict:
    """Only one registered source per explicit operation. Reuse by verified content."""
    from .vectors import UnsupportedImage, make_encoder

    if limit is not None and limit < 1:
        raise ValueError("limit 必须为正数")
    if provider == "voyage" and not (allow_online and 0 < max_requests <= 10_000):
        raise ValueError("在线索引须显式设置 --allow-online 和 --max-requests (1–10000)")
    catalog = Catalog(project, [name])
    entries = catalog.assets(name)
    if not entries:
        raise ValueError("来源没有可用图片；原索引保持不变")
    if provider == "voyage":
        limit = min(limit or max_requests, max_requests)
    encoder = make_encoder(
        provider, model_path=model_path, allow_online=allow_online, max_requests=max_requests
    )
    project.ensure_state()
    path = _path(project, catalog.sources[name], provider)
    path.parent.mkdir(exist_ok=True, mode=0o700)
    with exclusive(path.with_suffix(".lock")):
        previous = Vectors("", 0, {}) if rebuild else _read(path)
        if previous.model and previous.model != encoder.identity:
            raise ValueError("模型或编码方法变化，请确认后用 --rebuild 另建索引")
        output = Vectors(encoder.identity, previous.dim, {})
        encoded = reused = unreadable = 0
        for key, asset in entries.items():
            old = previous.rows.get(key)
            if provider != "voyage" and not old and limit is not None and encoded >= limit:
                continue
            if provider == "voyage":
                project.confirm(catalog.sources[name])
            try:
                data = read_asset(asset)
            except (OSError, ValueError):
                unreadable += 1
                continue
            ref = identify(key, data)
            if old and ref == old[0]:
                decode(old[1], output.dim)
                output.rows[key] = old
                reused += 1
                continue
            try:
                if provider == "voyage":
                    project.confirm(catalog.sources[name])
                    blob, cached = _cached_remote(
                        path, encoder, ref, data, allow_request=encoded < limit
                    )
                    if blob is None:
                        continue
                    output.dim = encoder.dimension
                    output.rows[key] = (ref, blob)
                    if cached:
                        reused += 1
                        continue
                else:
                    if limit is not None and encoded >= limit:
                        continue
                    vector = unit(encoder.image(data), dim=output.dim)
                    output.dim = len(vector)
                    output.rows[key] = (ref, struct.pack(f"<{output.dim}f", *vector))
            except UnsupportedImage:
                unreadable += 1
                continue
            encoded += 1
        if not output.rows:
            raise ValueError("没有成功处理的图片；原索引保持不变")
        if unreadable:
            catalog.warnings.insert(0, f"跳过 {unreadable} 张不可读或不支持向量编码的图片")
        _publish(path, output)
    return {
        "source": name,
        "provider": provider,
        "model": output.model,
        "dimension": output.dim,
        "indexed": len(output.rows),
        "eligible": len(entries),
        "encoded": encoded,
        "reused": reused,
        "unreadable": unreadable,
        "partial": len(output.rows) < len(entries),
        "warnings": catalog.warnings[:20],
    }
