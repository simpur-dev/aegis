"""Search reviewed, page-bound passages from the local import without sending queries off site."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import closing
from functools import lru_cache
from pathlib import Path

from .literature_catalog import DOCUMENTS, PASSAGES, Passage

ROOT = Path(__file__).resolve().parents[5]
INDEX = ROOT / "backend/data/research_v1/literature.sqlite"
SCOPE = "文献仅用于方法对照。区域统计来自本地资料，摘录合并了排版空白。"
CITATION_CHECK = "文献原件、页码与摘录一致"


@lru_cache(maxsize=6)
def _fingerprint(path: Path, size: int, modified: int) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _verify(db: sqlite3.Connection, key: str, version: str) -> dict:
    doc = DOCUMENTS[key]
    name = "data/intake/20261229/originals/" + doc.filename
    row = db.execute("SELECT version,file,sha256 FROM documents WHERE id=?", (key,)).fetchone()
    if not version or row != (version, name, doc.sha256):
        raise ValueError("索引版本不符")
    original = ROOT / name
    stat = original.stat()
    if _fingerprint(original, stat.st_size, stat.st_mtime_ns) != doc.sha256:
        raise ValueError("原件不符")
    return {"file": name, "sha256": doc.sha256}


def _locator(key: str, page: int) -> str:
    first = DOCUMENTS[key].first_page
    return f"PDF 第 {page} 页 · 刊页 {first + page - 1}" if first else f"转换版第 {page} 页"


def _literal_pattern(term: str) -> re.Pattern:
    # Normalization joins words across typesetting spaces. "and Wiesinger" must
    # not match the water index NDWI when the user searches for that acronym.
    start = "(?<![a-z])" if re.match("[a-z]", term) else ""
    end = "(?![a-z])" if re.search("[a-z]$", term) else ""
    return re.compile(start + re.escape(term) + end)


def search_pages(query: str, version: str) -> dict:
    """Find page locations only. Never promote arbitrary OCR text to reviewed evidence."""
    term = "".join(query.split()).lower()
    if len(term) < 2:
        raise ValueError("请输入至少两个有效字符")
    pattern = _literal_pattern(term)
    hits = []
    try:
        with closing(sqlite3.connect(INDEX.as_uri() + "?mode=ro", uri=True)) as db:
            # A terrain study may pin a joint manifest. Resolve only that
            # exact combination, and still verify every original document.
            from aegis.agents.hazards import terrain_catalog

            first = db.execute("SELECT version FROM documents LIMIT 1").fetchone()
            if not first:
                raise ValueError("文献索引为空")
            base = first[0]
            if version != base and version != terrain_catalog.manifest_version(base, terrain_catalog.active()[0]):
                raise ValueError("研究清单与文献版本不匹配")
            for key, doc in DOCUMENTS.items():
                _verify(db, key, base)
                # The corpus is just 78 pages. Match literals, including percent and underscores.
                for page, text in db.execute("SELECT page,content FROM pages WHERE document=? ORDER BY page", (key,)):
                    count = sum(1 for _ in pattern.finditer(text.lower()))
                    if count:
                        topics = [
                            p.topic for p in PASSAGES if p.document == key and p.page == page and pattern.search(p.extract(text).lower())
                        ]
                        hits.append({"title": doc.title, "page": page, "locator": _locator(key, page), "matches": count, "topics": topics})
    except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
        raise LookupError("无法核对报告版本对应的文献，请检查原件和本地索引。") from exc
    hits.sort(key=lambda item: (not item["topics"], -item["matches"]))
    return {"hits": hits, "version": version}


def _score(p: Passage, excerpt: str, query: str, kind: str) -> int:
    # Prefer explicit questions over a generic recommendation for the study objective.
    keywords = sum(word.lower() in query for word in p.keywords.split())
    clause = any(n in re.findall(r"\d+(?:\.\d+)+", query) for n in re.findall(r"\d+(?:\.\d+)+", p.section))
    # Hazard, study and action words are already routed. An assistant command with
    # the same objective as a form submission must not displace its default passage.
    focus = re.sub("泥石流|滑坡|崩塌|冰湖溃决|雪崩|冰湖|地质|灾害|研究|事件|复原|历史|地形|易发性|发起|分析", " ", query)
    words = set(re.findall(r"(?=([\u4e00-\u9fff]{2}))", focus))
    overlap = sum(word in excerpt or word in p.topic for word in words)
    return 100 * clause + 30 * keywords + 5 * min(4, overlap) + 10 * (kind in p.tasks.split()) + 4 * bool(p.hazard)


def _select(db: sqlite3.Connection, key: str, hazard: str, kind: str, query: str) -> dict:
    doc = DOCUMENTS[key]
    candidates = [p for p in PASSAGES if p.document == key and p.hazard in ("", hazard)]
    pages = {}
    best = None
    best_score = -1
    for p in candidates:
        if p.page not in pages:
            row = db.execute("SELECT content FROM pages WHERE document=? AND page=?", (key, p.page)).fetchone()
            if not row:
                raise ValueError("缺少文献页")
            pages[p.page] = row[0]
        excerpt = p.extract(pages[p.page])
        score = _score(p, excerpt, query, kind)
        if score > best_score:
            best, best_score = (p, excerpt), score
    if best is None:
        raise ValueError("没有适用段落")
    p, excerpt = best
    return {
        "title": doc.title,
        "publication": doc.publication,
        "doi": doc.doi,
        "page": p.page,
        "locator": _locator(key, p.page),
        "section": p.section,
        "extraction": doc.extraction,
        "topic": p.topic,
        "application": p.application,
        "excerpt": excerpt,
        "excerpt_sha256": p.digest,
        "scope": "reference_only",
    }


def retrieve(evidence: dict, hazard: str, kind: str) -> dict:
    refs = evidence.get("bibliography") or []
    if not refs or kind not in {"history", "terrain", "susceptibility", "reconstruction"}:
        return {}
    fallback = {"bibliography": refs, "citations": [], "citation_status": "unavailable"}
    if not INDEX.is_file():
        return {**fallback, "citation_note": "本机未建立正文索引，仅列出已登记的文献。"}
    citations: list[dict] = []
    query = re.sub(r"\s+", "", str(evidence.get("literature_query") or "")[:2000]).lower()
    try:
        with closing(sqlite3.connect(INDEX.as_uri() + "?mode=ro", uri=True)) as db:
            for key in (hazard, "general"):
                if key not in DOCUMENTS:
                    continue
                ref = _verify(db, key, evidence.get("base_version", evidence.get("version", "")))
                if ref not in refs:
                    raise ValueError("未登记的文献")
                citations.append({**ref, "number": len(citations) + 1, **_select(db, key, hazard, kind, query)})
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return {**fallback, "citation_status": "invalid", "citation_note": "原件、正文或索引版本未通过核对，已暂停引用，请重建文献索引。"}
    return {"citations": citations, "citation_status": "ready", "citation_note": SCOPE, "bibliography": []}
