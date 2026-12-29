"""外部文献检索（阶段 19 / P5）。

【先审查，再实现】
  审查结论：Research Agent 原本**没有**任何外部文献检索能力——没有文献库、没有检索客户端，
  学术依据只来自内置知识库与 5 条硬编码判据。所以这里新建检索能力。

【选源（依据实测核验）】
  · **OpenAlex**（主检索）：元数据 CC0，字段全（标题/作者/年份/DOI/摘要/OA 链接/撤稿标记）。
  · **Crossref**（按 DOI 校验）：免 key，书目元数据可自由使用；**摘要版权归出版商**，
    只用于展示短摘，不做再分发；撤稿要看 `updated-by`。
  · Semantic Scholar 不接入：许可为 CC BY-NC（非商用）且协议可随时终止。

【红线】
  1. **不编造**：只记录接口返回的字段；DOI 缺失就如实标 `citable=false`（只能当线索）；
  2. **摘要 ≠ 全文**：明确区分 `abstract_available` 与 `full_text_available`；
     只记录接口给出的开放获取链接，**不抓取付费墙全文**；
  3. 撤稿论文必须标出，不得进入证据链；
  4. 文献结论与**研究区证据分开**：这里的每条记录都带 `scope=reference_only`，
     跨区域研究只能作参考，不能直接成为西藏的定量结论；
  5. 检索不可用时如实记 `unavailable`，不留空壳冒充"查过了"。

【礼貌使用】
  · User-Agent 带真实联系邮箱（`AEGIS_LITERATURE_MAILTO`）；**没有就省略**——
    用占位邮箱（example.com 等）会被 Crossref 稳定 429；
  · 结果按查询缓存（默认 7 天），避免重复请求；
  · 429/503 退避重试一次，仍失败即如实记不可用；403 立即停止（可能是被封）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, NotRequired, TypedDict

log = logging.getLogger("aegis.agents.hazards.research_agent.literature")

OPENALEX_WORKS = "https://api.openalex.org/works"
CROSSREF_WORKS = "https://api.crossref.org/works"
DOAJ_ARTICLES = "https://doaj.org/api/search/articles/"
USER_AGENT = "AEGIS-Research/1.0"
CACHE_TTL_SECONDS = 7 * 24 * 3600
#: 占位邮箱（RFC 2606 保留域）会被 Crossref 稳定 429——宁可不给，也不用假地址
_PLACEHOLDER_DOMAINS = ("example.com", "example.org", "example.net", "test.com", "localhost")

#: 这些类型**不是同行评议论文**（会议摘要 / 预印本 / 附随材料）：可以当线索，但不能生成正式引文
_NON_CITABLE_TYPES = {"conference-abstract", "preprint", "posted-content", "paratext", "editorial", "erratum"}

_OPENALEX_SELECT = (
    "id,doi,title,display_name,publication_year,publication_date,authorships,primary_location,"
    "best_oa_location,open_access,cited_by_count,type,is_retracted,abstract_inverted_index,has_fulltext"
)


@dataclass
class LiteratureRecord:
    """一条文献记录（字段全部来自接口，未做任何推断补全）。"""

    title: str
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    doi: str = ""
    source_url: str = ""
    venue: str = ""
    source: str = ""
    publication_type: str = ""
    cited_by_count: int = 0
    abstract_available: bool = False
    abstract: str = ""
    full_text_available: bool = False
    full_text_url: str = ""
    open_access_status: str = ""
    is_retracted: bool = False
    retraction_note: str = ""
    doi_missing: bool = False
    citable: bool = True
    licence_note: str = ""
    retrieved_at: str = ""
    #: 文献一律是**参考**，不是研究区证据
    scope: str = "reference_only"

    def as_dict(self) -> dict:
        return asdict(self)


# ============================================================
# 配置
# ============================================================


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def is_enabled() -> bool:
    return _env("AEGIS_LITERATURE_ENABLED", "1").lower() not in {"0", "false", "off", "no"}


def contact_email() -> str:
    """真实联系邮箱；没配或配了占位域名就返回空（宁可走公共池，也不用假地址）。"""
    value = _env("AEGIS_LITERATURE_MAILTO")
    if not value or "@" not in value:
        return ""
    domain = value.rsplit("@", 1)[-1].lower()
    return "" if domain in _PLACEHOLDER_DOMAINS else value


def openalex_api_key() -> str:
    """OpenAlex API key——**只从环境变量读**，不写进源码/配置/日志。

    `AEGIS_OPENALEX_API_KEY` 优先，其次 `OPENALEX_API_KEY`（OpenAlex 官方变量名）。
    没有 key 也能用（公共额度很小，实测容易 429），届时如实记为不可用并退到 Crossref。
    """
    return _env("AEGIS_OPENALEX_API_KEY") or _env("OPENALEX_API_KEY")


def timeout_seconds() -> float:
    try:
        return max(3.0, float(_env("AEGIS_LITERATURE_TIMEOUT", "12")))
    except ValueError:
        return 12.0


def cache_dir() -> Path:
    configured = _env("AEGIS_LITERATURE_CACHE_DIR")
    if configured:
        return Path(configured)
    cwd = Path("data/literature_cache")
    if Path("data").exists():
        return cwd
    return Path(__file__).resolve().parents[6] / "data" / "literature_cache"


# ============================================================
# HTTP（标准库；带退避与 403 快速失败）
# ============================================================


def _http_get_json(url: str, *, timeout: float, extra_headers: dict | None = None) -> tuple[dict | None, str]:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    mailto = contact_email()
    if mailto:
        headers["User-Agent"] = f"{USER_AGENT} (mailto:{mailto})"
    if extra_headers:
        headers.update({str(key): str(value) for key, value in extra_headers.items()})
    last_error = ""
    for attempt in range(2):
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8")), ""
        except urllib.error.HTTPError as exc:
            if exc.code == 403:
                return None, "HTTP 403（可能被拒绝访问，停止重试）"
            if exc.code in (429, 503) and attempt == 0:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                try:
                    wait = min(10.0, float(retry_after)) if retry_after else 2.0
                except ValueError:
                    wait = 2.0
                time.sleep(wait)
                last_error = f"HTTP {exc.code}"
                continue
            return None, f"HTTP {exc.code}"
        except Exception as exc:  # 网络不可达/超时/解析失败
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt == 0:
                time.sleep(1.0)
                continue
    return None, last_error or "未知错误"


# ============================================================
# 缓存
# ============================================================


def _cache_path(source: str, query: str) -> Path:
    digest = hashlib.sha1(f"{source}|{query}".encode()).hexdigest()[:16]
    return cache_dir() / f"{source}_{digest}.json"


def _read_cache(source: str, query: str) -> dict | None:
    path = _cache_path(source, query)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    stored_at = float(payload.get("stored_at") or 0)
    if time.time() - stored_at > CACHE_TTL_SECONDS:
        return None
    return payload.get("data") if isinstance(payload.get("data"), dict) else None


def _write_cache(source: str, query: str, data: dict) -> None:
    path = _cache_path(source, query)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"stored_at": time.time(), "data": data}, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:  # 缓存写不进去不影响本次结果
        log.info("[Literature] 缓存写入失败：%s", exc)


# ============================================================
# OpenAlex
# ============================================================


def _abstract_from_inverted(index: dict | None) -> str:
    """OpenAlex 的摘要是倒排索引，还原成文本（不改动内容）。"""
    if not isinstance(index, dict) or not index:
        return ""
    positions: dict[int, str] = {}
    for word, slots in index.items():
        if not isinstance(slots, list):
            continue
        for slot in slots:
            if isinstance(slot, int) and slot not in positions:
                positions[slot] = str(word)
    if not positions:
        return ""
    return " ".join(positions[key] for key in sorted(positions))


def _openalex_record(raw: dict) -> LiteratureRecord:
    doi_url = str(raw.get("doi") or "")
    doi = doi_url.replace("https://doi.org/", "").strip()
    authors = []
    for authorship in raw.get("authorships") or []:
        name = str(((authorship or {}).get("author") or {}).get("display_name") or "").strip()
        if name:
            authors.append(name)
    primary = raw.get("primary_location") or {}
    best_oa = raw.get("best_oa_location") or {}
    open_access = raw.get("open_access") or {}
    abstract = _abstract_from_inverted(raw.get("abstract_inverted_index"))
    full_text_url = str(best_oa.get("pdf_url") or open_access.get("oa_url") or "")
    is_retracted = bool(raw.get("is_retracted"))
    publication_type = str(raw.get("type") or "")
    not_a_paper = publication_type in _NON_CITABLE_TYPES
    return LiteratureRecord(
        title=str(raw.get("title") or raw.get("display_name") or "").strip(),
        authors=authors[:12],
        year=int(raw["publication_year"]) if raw.get("publication_year") else None,
        doi=doi,
        source_url=str(primary.get("landing_page_url") or raw.get("id") or ""),
        venue=str(((primary.get("source") or {}) or {}).get("display_name") or ""),
        source="openalex",
        publication_type=publication_type,
        cited_by_count=int(raw.get("cited_by_count") or 0),
        abstract_available=bool(abstract),
        abstract=abstract[:1200],
        full_text_available=bool(full_text_url) or bool(raw.get("has_fulltext")),
        full_text_url=full_text_url,
        open_access_status=str(open_access.get("oa_status") or ""),
        is_retracted=is_retracted,
        retraction_note="OpenAlex 标记为已撤稿" if is_retracted else "",
        doi_missing=not doi,
        # 没有 DOI、或不是同行评议论文（会议摘要/预印本）的记录不能生成正式引文，只能当线索
        citable=bool(doi) and not is_retracted and not not_a_paper,
        licence_note=(
            "元数据 CC0（OpenAlex）；论文全文版权归出版商/作者"
            + (f"；类型={publication_type}（非同行评议论文，仅作线索）" if not_a_paper else "")
        ),
        retrieved_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )


def search_openalex(query: str, *, limit: int = 8, timeout: float | None = None) -> tuple[list[LiteratureRecord], str]:
    params = {
        # 用 title_and_abstract 过滤而不是 `search`：后者会匹配**全文**，
        # 关键词稍宽就会带回一堆"顺带提到这个词"的无关论文（实测如此）。
        "filter": f"title_and_abstract.search:{query}",
        "per-page": str(max(1, min(25, limit))),
        "select": _OPENALEX_SELECT,
    }
    mailto = contact_email()
    if mailto:
        params["mailto"] = mailto
    url = f"{OPENALEX_WORKS}?{urllib.parse.urlencode(params)}"
    # key 走 Authorization 头（不放进 URL，避免随访问日志/缓存键外泄）
    key = openalex_api_key()
    extra_headers = {"Authorization": f"Bearer {key}"} if key else None
    payload, error = _http_get_json(url, timeout=timeout or timeout_seconds(), extra_headers=extra_headers)
    if payload is None:
        return [], error
    records = [_openalex_record(item) for item in (payload.get("results") or []) if isinstance(item, dict)]
    return records, ""


# ============================================================
# Crossref（按 DOI 校验：撤稿与许可）
# ============================================================


def verify_with_crossref(doi: str, *, timeout: float | None = None) -> dict:
    """按 DOI 查 Crossref：是否被撤稿、许可、类型。查不到就如实返回 `checked=false`。"""
    if not doi:
        return {"checked": False, "reason": "没有 DOI"}
    url = f"{CROSSREF_WORKS}/{urllib.parse.quote(doi, safe='/')}"
    mailto = contact_email()
    if mailto:
        url += f"?mailto={urllib.parse.quote(mailto)}"
    payload, error = _http_get_json(url, timeout=timeout or timeout_seconds())
    if payload is None:
        return {"checked": False, "reason": error}
    message = payload.get("message") or {}
    retracted = any(str(item.get("type") or "") == "retraction" for item in (message.get("updated-by") or []) if isinstance(item, dict))
    licences = [str(item.get("URL") or "") for item in (message.get("license") or []) if isinstance(item, dict)]
    return {
        "checked": True,
        "is_retracted": retracted,
        "type": str(message.get("type") or ""),
        "licences": licences[:4],
        "url": str(message.get("URL") or ""),
        "note": "Crossref 书目元数据可自由使用；摘要版权归出版商/作者",
    }


# ============================================================
# Crossref（免 key 的补充检索；书目元数据可自由使用，摘要版权归出版商）
# ============================================================


def _strip_jats(text: str) -> str:
    """Crossref 的摘要是 JATS XML，去掉标签只留文字（不改写内容）。"""
    import re

    return re.sub(r"<[^>]+>", " ", str(text or "")).strip()


def _crossref_record(raw: dict) -> LiteratureRecord:
    doi = str(raw.get("DOI") or "").strip()
    authors = []
    for author in raw.get("author") or []:
        if not isinstance(author, dict):
            continue
        name = " ".join(part for part in [str(author.get("given") or "").strip(), str(author.get("family") or "").strip()] if part)
        if name:
            authors.append(name)
    issued = ((raw.get("issued") or {}).get("date-parts") or [[None]])[0]
    year = int(issued[0]) if issued and isinstance(issued[0], int) else None
    licences = [str(item.get("URL") or "") for item in (raw.get("license") or []) if isinstance(item, dict)]
    open_licence = next((url for url in licences if "creativecommons.org" in url), "")
    retracted = any(str(item.get("type") or "") == "retraction" for item in (raw.get("updated-by") or []) if isinstance(item, dict))
    abstract = _strip_jats(raw.get("abstract") or "")
    publication_type = str(raw.get("type") or "")
    not_a_paper = publication_type in _NON_CITABLE_TYPES
    return LiteratureRecord(
        title=str((raw.get("title") or [""])[0] or "").strip(),
        authors=authors[:12],
        year=year,
        doi=doi,
        source_url=str(raw.get("URL") or (f"https://doi.org/{doi}" if doi else "")),
        venue=str((raw.get("container-title") or [""])[0] or ""),
        source="crossref",
        publication_type=publication_type,
        cited_by_count=int(raw.get("is-referenced-by-count") or 0),
        abstract_available=bool(abstract),
        abstract=abstract[:1200],
        # Crossref 的 link 不等于开放获取：只有 CC 许可才算"有开放全文"
        full_text_available=bool(open_licence),
        full_text_url="",
        open_access_status="cc_licensed" if open_licence else "",
        is_retracted=retracted,
        retraction_note="Crossref updated-by 标记为撤稿" if retracted else "",
        doi_missing=not doi,
        # 撤稿、没 DOI、或不是同行评议论文（会议摘要/预印本）的记录都不能生成正式引文
        citable=bool(doi) and not retracted and not not_a_paper,
        licence_note=(
            "Crossref 书目元数据可自由使用；摘要版权归出版商/作者，仅作短摘展示"
            + (f"；许可：{open_licence}" if open_licence else "")
            + (f"；类型={publication_type}（非同行评议论文，仅作线索）" if not_a_paper else "")
        ),
        retrieved_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )


def search_crossref(query: str, *, limit: int = 8, timeout: float | None = None) -> tuple[list[LiteratureRecord], str]:
    params = {
        "query.bibliographic": query,
        "rows": str(max(1, min(25, limit))),
        # 只收期刊论文：会议摘要（posted-content）不是同行评议论文，默认不进证据
        "filter": "type:journal-article",
        "select": "DOI,title,author,issued,URL,abstract,license,type,is-referenced-by-count,container-title,updated-by",
    }
    mailto = contact_email()
    if mailto:
        params["mailto"] = mailto
    url = f"{CROSSREF_WORKS}?{urllib.parse.urlencode(params)}"
    payload, error = _http_get_json(url, timeout=timeout or timeout_seconds())
    if payload is None:
        return [], error
    items = ((payload.get("message") or {}).get("items")) or []
    return [_crossref_record(item) for item in items if isinstance(item, dict)], ""


# ============================================================
# DOAJ（开放获取期刊；元数据 CC0）
# ============================================================


def _doaj_record(raw: dict) -> LiteratureRecord:
    bib = raw.get("bibjson") or {}
    doi = ""
    for identifier in bib.get("identifier") or []:
        if isinstance(identifier, dict) and str(identifier.get("type") or "").lower() == "doi":
            doi = str(identifier.get("id") or "").strip()
            break
    links = [
        str(item.get("url") or "")
        for item in (bib.get("link") or [])
        if isinstance(item, dict) and str(item.get("type") or "") == "fulltext"
    ]
    abstract = str(bib.get("abstract") or "").strip()
    return LiteratureRecord(
        title=str(bib.get("title") or "").strip(),
        authors=[
            str(author.get("name") or "").strip() for author in (bib.get("author") or []) if isinstance(author, dict) and author.get("name")
        ][:12],
        year=int(bib["year"]) if str(bib.get("year") or "").isdigit() else None,
        doi=doi,
        source_url=links[0] if links else (f"https://doi.org/{doi}" if doi else ""),
        venue=str(((bib.get("journal") or {}) or {}).get("title") or ""),
        source="doaj",
        publication_type="journal-article",
        cited_by_count=0,
        abstract_available=bool(abstract),
        abstract=abstract[:1200],
        full_text_available=bool(links),
        full_text_url=links[0] if links else "",
        open_access_status="doaj_oa",
        is_retracted=False,
        doi_missing=not doi,
        citable=bool(doi),
        licence_note="DOAJ 文章元数据 CC0；全文版权归各自出版商/作者",
        retrieved_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )


def search_doaj(query: str, *, limit: int = 8, timeout: float | None = None) -> tuple[list[LiteratureRecord], str]:
    url = f"{DOAJ_ARTICLES}{urllib.parse.quote(query)}?pageSize={max(1, min(25, limit))}"
    payload, error = _http_get_json(url, timeout=timeout or timeout_seconds())
    if payload is None:
        return [], error
    return [_doaj_record(item) for item in (payload.get("results") or []) if isinstance(item, dict)], ""


#: 检索源顺序：OpenAlex 字段最全；不可用时退到免 key 的 Crossref 与 DOAJ（都如实记录来源）
SOURCES = ("openalex", "crossref", "doaj")


def query_ladder(query: str) -> list[str]:
    """把检索词从"全量"逐级放宽到"只留灾种"。

    精确检索（OpenAlex 的 title_and_abstract 过滤按 AND）遇到长查询很容易 0 命中；
    与其直接报"没有文献"，不如**逐级放宽并如实记录用了哪一级**，也不做语义扩写。
    """
    parts = [part for part in (query or "").split() if part]
    ladder = [" ".join(parts)] if parts else []
    if len(parts) > 2:
        ladder.append(" ".join(parts[:2]))
    if len(parts) > 1:
        ladder.append(parts[0])
    return [item for item in dict.fromkeys(ladder) if item]


def _relevant(record: LiteratureRecord, terms: list[str]) -> bool:
    """相关性守卫：标题或摘要里至少要出现一个检索词（确定性判断，不打分、不模糊）。"""
    haystack = f"{record.title} {record.abstract}".lower()
    return any(term.lower() in haystack for term in terms if len(term) >= 3)


# ============================================================
# 入口
# ============================================================


class LiteratureResult(TypedDict):
    enabled: bool
    available: bool
    query: str
    queries_tried: NotRequired[list[str]]
    records: list[dict[str, object]]
    sources: list[dict[str, object]]
    notes: list[str]
    scope: Literal["reference_only"]
    scope_note: str
    retrieved_at: str


def search_literature(
    query: str,
    *,
    limit: int = 8,
    verify_limit: int = 3,
    use_cache: bool = True,
    timeout: float | None = None,
    sources: tuple[str, ...] = SOURCES,
) -> LiteratureResult:
    """检索外部文献；不可用时如实返回 `available=false` 与原因（不编造、不留空壳）。

    多来源按顺序尝试：OpenAlex（字段最全）→ Crossref（免 key）→ DOAJ（开放获取）。
    每条记录都带 `source`；某个源不可用就如实记一条，不影响其它源。
    """
    query = (query or "").strip()
    base: LiteratureResult = {
        "enabled": is_enabled(),
        "available": False,
        "query": query,
        "records": [],
        "sources": [],
        "notes": [],
        "scope": "reference_only",
        "scope_note": "文献结论与研究区证据分开；跨区域研究只能作为参考，不能直接成为西藏的定量结论。",
        "retrieved_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    if not is_enabled():
        base["available"] = False
        base["notes"].append("外部文献检索未启用（AEGIS_LITERATURE_ENABLED=0）")
        return base
    if not query:
        base["available"] = False
        base["notes"].append("没有可用的检索词（研究内容为空）")
        return base

    cache_key = "|".join(sources)
    cached = _read_cache(f"multi:{cache_key}", query) if use_cache else None
    if cached is not None:
        base["records"] = [dict(item) for item in cached.get("records") or [] if isinstance(item, dict)]
        base["sources"] = [dict(source, cached=True) for source in (cached.get("sources") or []) if isinstance(source, dict)]
        notes = cached.get("notes")
        queries = cached.get("queries_tried")
        base["notes"] = [note for note in notes if isinstance(note, str)] if isinstance(notes, list) else []
        base["notes"].append("结果来自本地缓存（7 天内）")
        base["queries_tried"] = [q for q in queries if isinstance(q, str)] if isinstance(queries, list) else []
        base["available"] = bool(base["records"])
        return base

    collected: list[LiteratureRecord] = []
    ladder = query_ladder(query)
    base["queries_tried"] = list(ladder)
    for source in sources:
        searcher = {"openalex": search_openalex, "crossref": search_crossref, "doaj": search_doaj}.get(source)
        if searcher is None:
            base["sources"].append({"source": source, "status": "unavailable", "reason": "未登记的检索源"})
            continue
        got: list[LiteratureRecord] = []
        error = ""
        used_query = ""
        for attempt in ladder:
            got, error = searcher(attempt, limit=limit, timeout=timeout)
            if error:
                break
            if got:
                used_query = attempt
                break
        if error:
            base["sources"].append({"source": source, "status": "unavailable", "reason": error})
            base["notes"].append(f"{source} 检索不可用：{error}")
            continue
        # 相关性守卫：命中不等于相关（Crossref 的书目检索偏宽），标题/摘要里没有检索词的不算
        terms = used_query.split() or query.split()
        relevant = [record for record in got if _relevant(record, terms)]
        dropped = len(got) - len(relevant)
        base["sources"].append(
            {
                "source": source,
                "status": "ok",
                "count": len(relevant),
                "query_used": used_query,
                "relaxed": used_query != query,
                "dropped_irrelevant": dropped,
            }
        )
        if used_query and used_query != query:
            base["notes"].append(f"{source} 用放宽后的检索词命中（{used_query}）——原检索词过严没有结果")
        if dropped:
            base["notes"].append(f"{source} 有 {dropped} 条命中与检索词无关（标题/摘要里没有检索词），已剔除")
        collected.extend(relevant)
        if len(collected) >= limit:
            break

    # 按 DOI 去重（先到的优先）；没有 DOI 的不与有 DOI 的合并
    seen_dois: set[str] = set()
    records: list[LiteratureRecord] = []
    for record in collected:
        key = record.doi.lower()
        if key and key in seen_dois:
            continue
        if key:
            seen_dois.add(key)
        records.append(record)
    records = records[: max(limit, 1) * 2]

    # 撤稿/许可校验：只对来自 OpenAlex/DOAJ 的记录按 DOI 查 Crossref（Crossref 自己的记录已带 updated-by）
    verified = 0
    for record in records:
        if verified >= verify_limit or not record.doi or record.is_retracted or record.source == "crossref":
            continue
        verification = verify_with_crossref(record.doi, timeout=timeout)
        if verification.get("checked"):
            verified += 1
            if verification.get("is_retracted"):
                record.is_retracted = True
                record.citable = False
                record.retraction_note = "Crossref updated-by 标记为撤稿"
            if verification.get("licences"):
                record.licence_note = f"{record.licence_note}；Crossref 许可：{'、'.join(verification['licences'][:2])}"
        else:
            record.licence_note = f"{record.licence_note}；Crossref 校验未完成（{verification.get('reason', '未知')}）"
    if verified:
        base["sources"].append({"source": "crossref", "status": "ok", "count": verified, "role": "按 DOI 校验撤稿与许可"})

    base["records"] = [record.as_dict() for record in records]
    base["available"] = bool(records)
    if not records:
        base["notes"].append("检索未取得任何文献（全部来源不可用或无命中）")
    retracted = [record.title for record in records if record.is_retracted]
    if retracted:
        base["notes"].append(f"有 {len(retracted)} 篇被标记为撤稿，已排除出证据链")
    no_doi = [record.title for record in records if record.doi_missing]
    if no_doi:
        base["notes"].append(f"有 {len(no_doi)} 篇没有 DOI，只能当线索、不能生成正式引文")
    no_fulltext = sum(1 for record in records if not record.full_text_available)
    if no_fulltext:
        base["notes"].append(f"有 {no_fulltext} 篇没有开放获取全文链接——本项目不抓取付费墙全文，只记录摘要与来源链接")
    no_abstract = sum(1 for record in records if not record.abstract_available)
    if no_abstract:
        base["notes"].append(f"有 {no_abstract} 篇接口没有返回摘要（只有题录信息）")
    non_papers = [record for record in records if record.publication_type in _NON_CITABLE_TYPES]
    if non_papers:
        base["notes"].append(f"有 {len(non_papers)} 篇不是同行评议论文（会议摘要/预印本等，类型见记录），只作线索、不生成正式引文")

    if use_cache and records:
        _write_cache(
            f"multi:{cache_key}",
            query,
            {
                "records": base["records"],
                "sources": base["sources"],
                "notes": base["notes"],
                "queries_tried": base.get("queries_tried") or [],
            },
        )
    return base


__all__ = [
    "SOURCES",
    "LiteratureRecord",
    "contact_email",
    "is_enabled",
    "openalex_api_key",
    "query_ladder",
    "search_crossref",
    "search_doaj",
    "search_literature",
    "search_openalex",
    "verify_with_crossref",
]
