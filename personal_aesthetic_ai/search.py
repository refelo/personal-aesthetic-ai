"""Rank distinct choices, expose missing terms, then verify the selected originals."""

from __future__ import annotations

from dataclasses import dataclass
import heapq
import math
from pathlib import Path
import unicodedata

from .catalog import Catalog, identify, label, reference_file
from .index import database, decode, unit
from .models import Asset
from .sources import read_asset


def fold(value: str) -> str:
    return unicodedata.normalize("NFKC", value).casefold()


@dataclass
class Terms:
    include: list[str]
    exclude: list[str]

    @classmethod
    def parse(cls, query: str) -> Terms:
        if not isinstance(query, str) or len(query) > 500:
            raise ValueError("查询须为 500 字以内的文字")
        positive, negative = [], []
        for term in dict.fromkeys(fold(query).split()):
            word = term.removeprefix("-")
            if not all(word.split("|")):
                raise ValueError("空的同义词或排除项")
            (negative if term.startswith("-") else positive).append(word)
        if len(positive) + len(negative) > 32:
            raise ValueError("用空格分隔至多 32 个条件")
        return cls(positive, negative)

    @property
    def semantic_text(self) -> str:
        return " ".join(self.include).replace("|", " ")

    def blocked(self, text: str) -> bool:
        return any(token in text for term in self.exclude for token in term.split("|"))

    def relevant(self, note: str) -> bool:
        text = fold(note)
        return any(t in text for group in (*self.include, *self.exclude) for t in group.split("|"))

    def missing(self, text: str) -> list[str]:
        return [term for term in self.include if not any(t in text for t in term.split("|"))]


def _lexical(terms: Terms, docs: dict[str, str]) -> list[str]:
    if not terms.include:
        return list(docs)
    weights = {}
    for word in terms.include:
        alternatives = word.split("|")
        freq = sum(any(t in text for t in alternatives) for text in docs.values())
        weights[word] = math.log1p((len(docs) + 1) / (freq + 1))
    phrase = " ".join(terms.include)
    scores = {}
    for key, text in docs.items():
        count = 0
        score = 0.0
        for word in terms.include:
            hits = sum(text.count(part) for part in word.split("|"))
            if hits:
                count += 1
                score += weights[word] * hits / (1 + hits)
        if count:
            scores[key] = count, phrase in text, score
    return sorted(scores, key=scores.get, reverse=True)


def _single_word_docs(catalog, entries, terms, verify, excluded, limit):
    """For one literal word every hit has the same IDF and phrase bonus.

    Only the hit count orders matches, with ties kept in scan order. Once enough
    earlier originals are verified, even the best possible note on a later file
    may be unable to displace them. Never use an unverified hit to set this bound.
    """
    word = terms.include[0]
    best = []
    docs = {}
    for key, base, versions in catalog._document_parts(entries, terms.relevant):
        text = fold(base)
        if versions:
            if len(best) == limit:
                upper = text.count(word) + max(fold(v).count(word) for v in versions.values())
                if upper <= best[0]:
                    continue
            current = verify(key)
            if not current or current in excluded:
                continue
            if current in versions:
                text += "\n" + fold(versions[current])
            if hits := text.count(word):
                if len(best) < limit:
                    heapq.heappush(best, hits)
                else:
                    heapq.heappushpop(best, hits)
        docs[key] = text
    return docs


def _fuse(rankings: list[list[str]]) -> list[str]:
    """Reciprocal rank fusion; agreement matters, score scales are unrelated."""
    votes = {}
    for ranking in rankings:
        for position, key in enumerate(ranking, 1):
            votes[key] = votes.get(key, 0) + 1 / (60 + position)
    return sorted(votes, key=votes.get, reverse=True)


def _visual(
    catalog: Catalog,
    eligible: set[str],
    terms: Terms,
    refs: list[str],
    image: Path | None,
    provider: str,
    model_path: str | None,
    allow_online: bool,
    max_requests: int,
    excluded: set[str],
    verify,
) -> tuple[list[dict[str, float]], dict[str, str]]:
    from .vectors import make_encoder

    if provider == "visual" and not (image or refs):
        raise ValueError("visual 只支持以图找图，需指定参考图 ID 或文件")
    for ref in refs:
        catalog.resolve(ref)
    if not eligible:
        return [], {}
    seed_keys = {ref.rsplit(":", 1)[0] for ref in refs}
    seed_hashes = {ref.rsplit(":", 1)[1] for ref in refs}
    needed = {key.split(":")[1] for key in eligible | seed_keys}
    vectors, available = {}, False
    identities = set()
    for source in catalog.sources.values():
        if source.name not in needed:
            continue
        current = database(catalog.project, source, provider)
        available |= bool(current.rows)
        subset = {
            key: row
            for key, row in current.rows.items()
            if key in seed_keys
            or (
                key in eligible
                and row[0] not in excluded
                and row[0].rsplit(":", 1)[1] not in seed_hashes
            )
        }
        if subset:
            identities.add((current.model, current.dim))
            vectors.update(subset)
    if not available:
        raise ValueError(f"缺少 {provider} 索引，请先为指定来源建立索引")
    if not vectors and not refs:
        return [], {}
    if len(identities) != 1:
        raise ValueError("不同模型的索引不能混用，请限定来源或重新建库")
    model, dim = identities.pop()
    seeds = []
    for ref in refs:
        row = vectors.get(ref.rsplit(":", 1)[0])
        if not row or row[0] != ref:
            raise ValueError("参考图未索引或已变化，请先更新索引")
        seeds.append(decode(row[1], dim))
    candidates = {k: v for k, v in vectors.items() if k not in seed_keys}
    if not candidates:
        return [], {}
    use_text = bool(terms.include) and provider != "visual"
    if use_text or image:
        if provider == "voyage" and (
            not allow_online or max_requests < int(use_text) + int(image is not None)
        ):
            raise ValueError("该查询需要显式的在线许可和足够的请求额度")
        if provider == "voyage":
            # A filter with no usable, live vectors must cost zero requests.
            for _, blob in candidates.values():
                decode(blob, dim)
            if not any(verify(k) == ref for k, (ref, _) in candidates.items()):
                return [], {}
        raw = reference_file(image) if image else None
        encoder = make_encoder(
            provider, model_path=model_path, allow_online=allow_online, max_requests=max_requests
        )
        if encoder.identity != model:
            raise ValueError("查询模型与索引不一致，请使用同一模型")

        def confirm_online():
            if provider == "voyage":
                for name in needed:
                    catalog.project.confirm(catalog.sources[name])

        if raw is not None:
            confirm_online()
            seeds.append(unit(encoder.image(raw), dim=dim))
        if use_text:
            confirm_online()
            seeds.append(unit(encoder.text(terms.semantic_text), dim=dim))
    if not seeds:
        raise ValueError("需要文字或图片作为向量检索条件")
    scores = [{} for _ in seeds]
    expected = {}
    for key, (ref, blob) in candidates.items():
        vec = decode(blob, dim)
        expected[key] = ref
        for i, seed in enumerate(seeds):
            scores[i][key] = sum(a * b for a, b in zip(seed, vec))
    return scores, expected


class Search:
    def __init__(self, catalog: Catalog):
        self.catalog = catalog
        self._entries: dict[str, Asset] | None = None

    def query(
        self,
        query: str = "",
        *,
        limit: int = 8,
        tags: list[str] | None = None,
        exclude_ids: list[str] | None = None,
        reference_ids: list[str] | None = None,
        image: Path | None = None,
        provider: str | None = None,
        model_path: str | None = None,
        route: str = "auto",
        allow_online: bool = False,
        max_requests: int = 0,
    ) -> dict:
        terms = Terms.parse(query)
        refs = list(dict.fromkeys(reference_ids or []))
        if not 1 <= limit <= 50 or len(refs) > 8:
            raise ValueError("请指定 1–50 条结果和至多 8 个参考 ID")
        if route == "auto":
            route = "hybrid" if provider or refs or image else "metadata"
        if route not in ("metadata", "hybrid", "vector"):
            raise ValueError("route 应为 metadata、hybrid 或 vector")
        if route == "metadata" and (refs or image or provider):
            raise ValueError("metadata 不使用参考图或向量模型")
        if not terms.include and not (tags or refs or image):
            raise ValueError("请提供具体查询、标签或参考图")
        if self._entries is None:
            self._entries = self.catalog.collect()
        entries = self._entries
        if not self.catalog.sources:
            raise ValueError("此项目尚未授权图片来源；可先用附件或知识示例")
        excluded = set(exclude_ids or []) | set(refs)
        seed_hashes = {ref.rsplit(":", 1)[-1] for ref in refs}
        required_tags = {fold(t) for t in tags or []}
        scoped = {
            k: a
            for k, a in entries.items()
            if not required_tags or required_tags.issubset(map(fold, a.tags))
        }
        verified = {}

        def verify(key):
            if key not in verified:
                try:
                    verified[key] = identify(key, read_asset(entries[key]))
                except (ValueError, OSError):
                    verified[key] = None
            return verified[key]

        if (
            route == "metadata"
            and len(terms.include) == 1
            and "|" not in terms.include[0]
            and not terms.exclude
        ):
            docs = _single_word_docs(self.catalog, scoped, terms, verify, excluded, limit)
            if verified:
                self.catalog._confirm_sources(scoped)
        else:
            texts = self.catalog._documents(
                scoped, terms.relevant, verified=verified if route == "metadata" else None
            )
            docs = {k: text for k, v in texts.items() if not terms.blocked(text := fold(v))}
        lexical = (
            _lexical(terms, docs)
            if route != "vector" and (terms.include or not (refs or image))
            else []
        )
        warnings = self.catalog.warnings.copy()
        scores, expected = [], {}
        if route != "metadata":
            provider = provider or "visual"
            scores, expected = _visual(
                self.catalog,
                set(docs),
                terms,
                refs,
                image,
                provider,
                model_path,
                allow_online,
                max_requests,
                excluded,
                verify,
            )
        lexical_keys, stale = set(lexical), set()
        seed_keys = {ref.rsplit(":", 1)[0] for ref in refs}
        eligible = set(docs) - seed_keys
        score_orders = [sorted(s, key=s.get, reverse=True) for s in scores]
        # A stale vector must lose its vote as well as its label. Recompute
        # affected rank lists when verification removes any potential winner.
        while True:
            missing_vectors = len(eligible - expected.keys()) if route != "metadata" else 0
            visual = _fuse([[k for k in order if k in expected] for order in score_orders])
            ranked = _fuse([lexical, visual]) if lexical and visual else lexical or visual
            if missing_vectors and lexical and visual:
                ranked.sort(key=lambda k: bool(terms.missing(docs[k])))
            selected = []
            before = len(stale)
            for key in ranked:
                asset_id = verify(key)
                if key in expected and asset_id != expected[key]:
                    stale.add(key)
                    del expected[key]
                if (
                    not asset_id
                    or asset_id in excluded
                    or asset_id.rsplit(":", 1)[1] in seed_hashes
                ):
                    continue
                if key not in lexical_keys and key not in expected:
                    continue
                selected.append((key, asset_id))
                if len(selected) == limit:
                    break
            if len(stale) == before:
                break
        rows = []
        for key, asset_id in selected:
            asset = entries[key]
            via = [provider] if key in expected else []
            if key in lexical_keys:
                via.append("metadata")
            row = {
                **label(asset, asset_id),
                "number": len(rows) + 1,
                "matched_by": via,
                "missing": terms.missing(docs[key]),
                "tags": list(asset.tags[:8]),
            }
            if key in expected:
                row["similarity"] = round(max(s[key] for s in scores), 6)
            rows.append(row)
        if missing_vectors:
            warnings.append(f"{missing_vectors} 个筛选项缺少可用向量或已被排除")
        if stale:
            warnings.append(f"{len(stale)} 个素材内容已更换，未采用旧向量")
        unreadable = sum(value is None for value in verified.values())
        if unreadable:
            warnings.append(f"跳过 {unreadable} 个不可读候选")
        effective = route
        if route == "hybrid":
            effective = "metadata" if not expected else "hybrid" if lexical else "vector"
        self.catalog.confirm_results(rows)
        return {
            "results": rows,
            "effective_route": effective,
            "provider": provider,
            "vector_candidates": len(expected),
            "warnings": warnings[:20],
            "notice": "仅供初筛。missing 表示文字未命中，选用前请按 asset_id 核对图片和完整备注。",
        }

    def batch(self, queries: list[str], *, limit: int = 6) -> dict:
        if not 1 <= len(queries) <= 4 or not 1 <= limit <= 12:
            raise ValueError("请一次查 1–4 组，每组 1–12 条")
        rows, warnings = [], []
        for i, query in enumerate(queries, 1):
            group = self.query(query, limit=limit, exclude_ids=[x["asset_id"] for x in rows])
            warnings.extend(group["warnings"])
            for row in group["results"]:
                rows.append({**row, "number": len(rows) + 1, "group": i})
        self.catalog.confirm_results(rows)
        return {
            "results": rows,
            "queries": queries,
            "effective_route": "metadata",
            "warnings": list(dict.fromkeys(warnings)),
            "notice": group["notice"],
        }
