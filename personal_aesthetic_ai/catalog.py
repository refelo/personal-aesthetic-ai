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
from .notes import _note_folder, _read_note, load_note
from .project import Project, local_path
from .sources import (
    _billfish_candidates,
    eagle_entry,
    ordered_reads,
    read_asset,
    scan,
    validate_source,
)

IMAGE_ID = re.compile(r"img:([a-zA-Z0-9_-]{1,48}):[a-f0-9]{24}:[a-f0-9]{64}")


def _by_locator(assets) -> dict[str, Asset]:
    entries = {}
    for asset in assets:
        key = locator(asset)
        if key in entries:
            raise ValueError("素材身份冲突，请核对来源")
        entries[key] = asset
    return entries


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
        self._billfish_lookup: dict[str, dict[str, Asset]] = {}
        self._notes: dict[str, list[dict]] | None = None

    def assets(self, name: str) -> dict[str, Asset]:
        if name not in self.sources:
            raise ValueError("来源未登记或不在本次范围")
        if name not in self._scanned:
            source = self.sources[name]
            self.project.confirm(source)
            validate_source(source)
            self._scanned[name] = _by_locator(scan(source, self.warnings))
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
        """Read each note once; never hash the image library to discover notes."""
        self.project.verify()
        if self._notes is not None:
            return self._notes
        state = self.project.state
        folder = _note_folder(state)
        names = [
            p.name for p in folder.glob("*.json") if re.fullmatch(r"[0-9a-f]{64}\.json", p.name)
        ]

        def read(name):
            try:
                # Recheck every ancestor before each open, even in a large scan.
                return _read_note(_note_folder(state) / name)
            except (OSError, ValueError):
                return None

        by_key = defaultdict(list)
        for item in ordered_reads(names, read, workers=4):
            if item is None:
                self.warnings.append("跳过一条损坏或身份不符的本地备注")
                continue
            asset_id = item["asset_id"]
            match = IMAGE_ID.fullmatch(asset_id)
            if match and match[1] in self.sources:
                by_key[asset_id.rsplit(":", 1)[0]].append(item)
        self._notes = by_key
        return by_key

    def _confirm_sources(self, entries: dict[str, Asset]) -> None:
        """A second query can reuse the scan, never a withdrawn permission."""
        for source in dict.fromkeys(asset.source for asset in entries.values()):
            if self.sources.get(source.name) != source:
                raise ValueError("来源未登记或不在本次范围")
            self.project.confirm(source)

    def confirm_results(self, rows: list[dict]) -> None:
        """A batch may span multiple libraries and outlive its first permission check."""
        for name in dict.fromkeys(row["source"] for row in rows):
            self.project.confirm(self.sources[name])

    def _document_parts(self, entries: dict[str, Asset], matches_note):
        """Keep possible versions separate until the original bytes select one."""
        if not entries:
            return
        notes = self._sidecars()
        self._confirm_sources(entries)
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
            versions = {v["asset_id"]: v["user"] + "\n" + v["agent"] for v in notes.get(key, ())}
            if (
                versions
                and matches_note is not None
                and not any(map(matches_note, versions.values()))
            ):
                versions = {}
            yield key, "\n".join(fields), versions

    def documents(self, entries: dict[str, Asset], *, matches_note=None) -> dict[str, str]:
        return self._documents(entries, matches_note, verified=None)

    def _documents(self, entries, matches_note, verified):
        """Only local text search reuses the verified IDs, within one query."""
        data = {}
        pending = []
        for key, text, versions in self._document_parts(entries, matches_note):
            data[key] = text
            if versions:
                pending.append((key, versions))

        def read(item):
            key, versions = item
            try:
                current = identify(key, read_asset(entries[key]))
            except (OSError, ValueError):
                return key, None, None
            return key, current, versions.get(current)

        # Originals can be large. Keep at most two in flight; never retain pixels.
        for key, current, note in ordered_reads(pending, read, workers=2):
            if current is None:
                del data[key]
                continue
            if verified is not None:
                verified[key] = current
            if note is not None:
                data[key] += "\n" + note
        if pending:
            self._confirm_sources(entries)
        return data

    def eagle_keys(self, rows: list[dict]) -> dict[str, str]:
        """Return only item numbers for actual hits, never cached notes or pixels."""
        return {
            row["asset_id"]: self._scanned[row["source"]][row["asset_id"].rsplit(":", 1)[0]].key
            for row in rows
            if row["kind"] == "eagle"
        }

    def resolve(
        self, asset_id: str, *, preview: bool = False, eagle_key: str | None = None
    ) -> tuple[Asset, bytes]:
        match = IMAGE_ID.fullmatch(asset_id)
        if not match:
            raise ValueError("需要检索结果中的完整 asset_id")
        name = match[1]
        if name not in self.sources:
            raise ValueError("来源未登记或不在本次范围")
        source = self.sources[name]
        self.project.confirm(source)
        if preview and not source.preview:
            raise ValueError(f"来源 {name} 未允许图片预览")
        key = asset_id.rsplit(":", 1)[0]
        if eagle_key is not None and source.kind == "eagle":
            asset = eagle_entry(source, eagle_key, self.warnings)
        elif source.kind == "billfish" and name not in self._scanned:
            # Keep provisional DB rows out of search, indexing and status. All
            # visibility, path, snapshot and image checks run on the actual hit.
            if name not in self._billfish_lookup:
                self._billfish_lookup[name] = _by_locator(
                    _billfish_candidates(source, self.warnings)
                )
            asset = self._billfish_lookup[name].get(key)
        else:
            asset = self.assets(name).get(key)
        if not asset or locator(asset) != key:
            raise ValueError("找不到原来的素材，请重新检索")
        self.project.confirm(source)
        content = read_asset(asset)
        if identify(key, content) != asset_id:
            raise ValueError("素材内容已变化；请重新检索，不要沿用原编号")
        self.project.confirm(source)
        return asset, content

    def inspect(
        self, asset_id: str, *, preview: bool = False, eagle_key: str | None = None
    ) -> tuple[dict, bytes | None]:
        asset, pixels = self.resolve(asset_id, preview=preview, eagle_key=eagle_key)
        info = {
            **label(asset, asset_id),
            "context": context(asset, load_note(self.project.state, asset_id)),
        }
        return info, pixels if preview else None

    def get(self, asset_id: str) -> dict:
        return self.inspect(asset_id)[0]

    def preview(self, asset_id: str) -> bytes:
        return self.resolve(asset_id, preview=True)[1]

    def pending(self, *, limit: int = 10) -> dict:
        """Find a bounded batch with no local agent observation for this version."""
        if not 1 <= limit <= 100:
            raise ValueError("limit 应为 1–100")
        notes = self._sidecars()
        rows = []
        entries = self.collect()
        self._confirm_sources(entries)
        for key, asset in entries.items():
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
        self._confirm_sources(entries)
        return {"results": rows, "warnings": self.warnings[:20]}
