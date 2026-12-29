"""Small common types for the three read-only library adapters."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Source:
    name: str
    kind: str
    root: Path
    recursive: bool = False
    preview: bool = False
    directory_id: tuple[int, ...] = ()


@dataclass(frozen=True)
class Asset:
    source: Source
    key: str
    path: Path
    title: str
    tags: tuple[str, ...] = ()
    note: str = ""
    rating: int | float | str | None = None
    origin: str = ""
    folders: tuple[str, ...] = ()
    comments: tuple[str, ...] = ()
    # Per-scan guard for Billfish, separate from public identity and metadata.
    snapshot: tuple = field(default=(), repr=False, compare=False)

    @property
    def relative(self) -> str:
        return self.path.relative_to(self.source.root).as_posix()
