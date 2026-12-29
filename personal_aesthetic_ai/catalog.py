"""Live metadata, stable handles and consent-checked access to image bytes."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from .models import Asset, Source
from .notes import load_note
from .project import Project, check_node, json_file, local_path
from .sources import read_asset, scan, validate_source

IMAGE_ID = re.compile(r"img:([a-zA-Z0-9_-]{1,48}):[a-f0-9]{24}:[a-f0-9]{64}")


def locator(asset: Asset) -> str:
    """Keep file paths private in handles; bind a key to its exact library."""
    src = asset.source
    fields = [
        src.kind,
        os.path.normcase(str(src.root)),
        src.directory_id,
        asset.key,
        asset.relative,
    ]
    key = hashlib.sha256(json.dumps(fields).encode()).hexdigest()[:24]
    return f"img:{src.name}:{key}"


def identify(key: str, content: bytes) -> str:
    return key + ":" + hashlib.sha256(content).hexdigest()


def reference_file(path: Path) -> bytes:
    """One explicit CLI reference, never a server-supplied filesystem path."""
    path = local_path(path)
    source = Source("reference", "folder", path.parent)
    return read_asset(Asset(source, path.name, path, path.stem))


def origin_label(value: str) -> str:
    """Omit URL credentials, query strings and fragments from matches and replies."""
    if "://" not in value:
        return value
    try:
        url = urlsplit(value)
        if url.scheme.lower() not in ("https", "http") or not url.hostname:
            return ""
        return urlunsplit((url.scheme, url.netloc.rsplit("@", 1)[-1], url.path, "", ""))
    except ValueError:
        return ""


def context(asset: Asset, extra: dict) -> dict:
    return {
        "tags": list(asset.tags),
        "folders": list(asset.folders),
        "rating": asset.rating,
        "origin": origin_label(asset.origin),
        "annotation": asset.note,
        "comments": list(asset.comments),
        "user_note": extra.get("user", ""),
        "agent_note": extra.get("agent", ""),
        "note_revision": extra.get("revision"),
    }


def label(asset: Asset, asset_id: str) -> dict:
    return {
        "asset_id": asset_id,
        "source": asset.source.name,
        "kind": asset.source.kind,
        "path": asset.relative,
        "title": asset.title,
        "preview_allowed": asset.source.preview,
    }


class Catalog:
    """A single request's source snapshot. Nothing is shared between users."""

    def __init__(self, project: Project, names: list[str] | None = None):
        self.project = project
        self.sources = {s.name: s for s in project.select(names)}
        self.warnings: list[str] = []
        self._scanned: dict[str, dict[str, Asset]] = {}
        self._notes: dict[str, list[dict]] | None = None

    def assets(self, name: str) -> dict[str, Asset]:
        if name not in self.sources:
            raise ValueError("来源未登记或不在本次范围")
        if name not in self._scanned:
            source = self.sources[name]
            self.project.confirm(source)
            validate_source(source)
            entries = {}
            for asset in scan(source, self.warnings):
                key = locator(asset)
                if key in entries:
                    raise ValueError("素材身份冲突，请核对来源")
                entries[key] = asset
            self._scanned[name] = entries
        return self._scanned[name]

    def collect(self) -> dict[str, Asset]:
        entries: dict[str, Asset] = {}
        failed = 0
        for name in self.sources:
            try:
                entries.update(self.assets(name))
            except (OSError, ValueError) as exc:
                failed += 1
                if len(self.sources) == 1:
                    raise
                self.warnings.append(f"{name}: {exc}")
        if failed and failed == len(self.sources):
            raise ValueError("本次选择的来源均不可读取，请检查路径和库状态")
        return entries

    def _sidecars(self) -> dict[str, list[dict]]:
        """Notes are few in a typical library. Never hash every image to find them."""
        if self._notes is not None:
            return self._notes
        by_key = defaultdict(list)
        folder = self.project.state / "notes"
        if os.path.lexists(folder):
            check_node(folder, directory=True)
            for path in folder.glob("*.json"):
                if not re.fullmatch(r"[0-9a-f]{64}\.json", path.name):
                    continue
                try:
                    asset_id = json_file(path)["asset_id"]
                    match = IMAGE_ID.fullmatch(asset_id)
                    if match and match[1] in self.sources:
                        item = load_note(self.project.state, asset_id)
                        if item:
                            by_key[asset_id.rsplit(":", 1)[0]].append(item)
                except (OSError, ValueError, TypeError, KeyError):
                    self.warnings.append("跳过一条损坏或身份不符的本地备注")
        self._notes = by_key
        return by_key

    def documents(self, entries: dict[str, Asset], *, matches_note=None) -> dict[str, str]:
        data = {}
        notes = self._sidecars()
        for key, asset in entries.items():
            fields = [
                asset.title,
                asset.relative,
                asset.note,
                origin_label(asset.origin),
                *asset.tags,
                *asset.folders,
                *asset.comments,
            ]
            versions = notes.get(key, ())
            # Never let notes on replaced files affect exclusions, document
            # frequency or ranks. Skip byte reads for wholly unrelated notes.
            if versions and (
                matches_note is None
                or any(matches_note(v["user"] + "\n" + v["agent"]) for v in versions)
            ):
                try:
                    current = identify(key, read_asset(asset))
                except (OSError, ValueError):
                    continue
                for item in versions:
                    if item["asset_id"] == current:
                        fields.extend((item["user"], item["agent"]))
            data[key] = "\n".join(fields)
        return data

    def resolve(self, asset_id: str, *, preview: bool = False) -> tuple[Asset, bytes]:
        match = IMAGE_ID.fullmatch(asset_id)
        if not match:
            raise ValueError("需要检索结果中的完整 asset_id")
        name = match[1]
        if name not in self.sources:
            raise ValueError("来源未登记或不在本次范围")
        self.project.confirm(self.sources[name])
        if preview and not self.sources[name].preview:
            raise ValueError(f"来源 {name} 未允许图片预览")
        key = asset_id.rsplit(":", 1)[0]
        asset = self.assets(name).get(key)
        if not asset:
            raise ValueError("找不到原来的素材，请重新检索")
        content = read_asset(asset)
        if identify(key, content) != asset_id:
            raise ValueError("素材内容已变化；请重新检索，不要沿用原编号")
        return asset, content

    def get(self, asset_id: str) -> dict:
        asset, _ = self.resolve(asset_id)
        return {
            **label(asset, asset_id),
            "context": context(asset, load_note(self.project.state, asset_id)),
        }

    def preview(self, asset_id: str) -> bytes:
        return self.resolve(asset_id, preview=True)[1]

    def pending(self, *, limit: int = 10) -> dict:
        """Find a bounded batch with no local agent observation for this version."""
        if not 1 <= limit <= 100:
            raise ValueError("limit 应为 1–100")
        notes = self._sidecars()
        rows = []
        for key, asset in self.collect().items():
            try:
                asset_id = identify(key, read_asset(asset))
            except (OSError, ValueError):
                self.warnings.append("跳过不可读素材")
                continue
            if any(v["agent"] and v["asset_id"] == asset_id for v in notes.get(key, ())):
                continue
            rows.append(label(asset, asset_id))
            if len(rows) == limit:
                break
        return {"results": rows, "warnings": self.warnings[:20]}
