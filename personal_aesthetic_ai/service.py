"""Shared operations for the CLI and local MCP server."""

from __future__ import annotations

import hashlib
from importlib.util import find_spec
from pathlib import Path
import shutil

from . import __version__, knowledge
from .catalog import Catalog
from .index import PROVIDERS, database
from .project import Project


def status(project: Project, *, scan: bool = False) -> dict:
    """By default report configuration, without traversing any library."""
    sources = []
    catalog = Catalog(project)
    for source in catalog.sources.values():
        item = {
            "name": source.name,
            "kind": source.kind,
            "recursive": source.recursive,
            "preview": source.preview,
        }
        if scan:
            try:
                entries = catalog.assets(source.name)
                item["eligible"] = len(entries)
                item["indexes"] = {}
                for provider in PROVIDERS:
                    index = database(project, source, provider)
                    if index.model:
                        item["indexes"][provider] = {
                            "model": index.model,
                            "entries": len(index.rows),
                            "matching_locators": len(entries.keys() & index.rows.keys()),
                            "content_verified": False,
                        }
            except (ValueError, OSError) as exc:
                item["error"] = str(exc)
        sources.append(item)
    return {
        "project": str(project.root),
        "version": __version__,
        "sources": sources,
        "scanned": scan,
        "author_opinions": project.opinions(),
        "bundled_cards": len(knowledge.METHODS),
        "packages_detected": {
            name: find_spec(name) is not None for name in ("PIL", "mcp", "torch", "transformers")
        },
        "ffmpeg_detected": shutil.which("ffmpeg") is not None,
        "warnings": catalog.warnings[:20],
    }


def discover(
    project: Project,
    query: str,
    *,
    scopes: list[str] | None = None,
    workspace: str | None = None,
    limit: int = 5,
) -> dict:
    """Keep independently scored sources separate. Never query an image library here."""
    from .moments import find_moments

    if not 1 <= limit <= 30:
        raise ValueError("每组条数须在 1 到 30 之间")
    if not query.strip() or len(query) > 256:
        raise ValueError("请提供 1–256 字查询")
    selection = None if scopes is None else [s for s in scopes if s != "moment"]
    groups = {}
    warnings = []
    if selection != []:
        try:
            groups["knowledge"] = knowledge.find(
                project.state,
                query,
                scopes=selection,
                project=workspace,
                limit=limit,
                allow_opinions=project.opinions(),
                warnings=warnings,
            )
        except (ValueError, OSError):
            if scopes is not None and "moment" not in scopes:
                raise
            warnings.append("知识记录不可用，请核对来源和项目状态")
    if scopes is None or "moment" in scopes:
        try:
            groups["moments"] = find_moments(
                project.state, query, limit=limit, project=workspace, warnings=warnings
            )
        except (ValueError, OSError):
            if not groups:
                raise
            warnings.append("视频笔记不可用，请核对时间条件和记录")
    return {"query": query, "groups": groups, "warnings": warnings[:20], "partial": bool(warnings)}


def frame(project: Project, moment_id: str) -> tuple[str, bytes]:
    from .moments import frame_bytes

    data = frame_bytes(project.state, moment_id)
    return f"frame:{moment_id}:{hashlib.sha256(data).hexdigest()}", data


def export(
    project: Project,
    target: Path,
    plan: dict,
    *,
    allow_frames=False,
    eagle_keys: dict[str, str] | None = None,
) -> dict:
    from .gallery import export_gallery

    catalog = Catalog(project)
    used_sources = set()
    used_moments = set()

    def fetch(asset_id: str) -> bytes:
        if asset_id.startswith("frame:"):
            if not allow_frames:
                raise ValueError("预览或导出视频帧须额外允许 --allow-frames")
            ref, _, checksum = asset_id[6:].rpartition(":")
            if not ref or not checksum:
                raise ValueError("需要按实际取帧结果给出的完整 ID")
            identity, data = frame(project, ref)
            if identity != asset_id:
                raise ValueError("该帧已变化，请重新确认画面")
            used_moments.add(ref)
            return data
        item, data = catalog.resolve(
            asset_id, preview=True, eagle_key=eagle_keys.get(asset_id) if eagle_keys else None
        )
        used_sources.add(item.source)
        return data

    def confirm():
        if project.sources() != catalog.sources:
            raise ValueError("准备图册期间来源或授权有变化，请重新核对")
        for src in used_sources:
            project.confirm(src)
        if used_moments:
            from .moments import get_moment

            for mid in used_moments:
                if not get_moment(project.state, mid).get("preview"):
                    raise ValueError("视频帧不在预览授权内")

    return export_gallery(
        target, plan, fetch, protected_roots=project.protected_roots(), before_write=confirm
    )
