"""阶段 19 回归：外部文献检索（产品化 P5）。

覆盖：
  · 记录字段齐全（标题/作者/年份/DOI/来源链接）且**全部来自接口**（不编造）；
  · 摘要与全文分开标记；没有开放获取链接时如实说明，不抓付费墙全文；
  · 撤稿论文被标出且不进入证据链；没有 DOI 的记录不能生成正式引文；
  · 检索不可用时如实返回 `available=false`（不留空壳冒充查过）；
  · 结果一律 `scope=reference_only`（文献与研究区证据分开）；
  · 缓存命中不重复请求；
  · 研究腿把文献作为独立一类证据；证据核查认可文献的 DOI/链接。
"""

from __future__ import annotations

import pytest

from aegis.agents.hazards.research_agent import literature as lit


def _openalex_payload(*, retracted: bool = False, doi: str | None = "https://doi.org/10.1234/abc") -> dict:
    record = {
        "id": "https://openalex.org/W1",
        "doi": doi,
        "title": "Rainfall thresholds for shallow landslides in the Tibetan Plateau",
        "publication_year": 2021,
        "authorships": [
            {"author": {"display_name": "Zhang San"}},
            {"author": {"display_name": "Li Si"}},
        ],
        "primary_location": {
            "landing_page_url": "https://doi.org/10.1234/abc",
            "source": {"display_name": "Journal of Mountain Science"},
        },
        "best_oa_location": {"pdf_url": "https://example.org/paper.pdf"},
        "open_access": {"is_oa": True, "oa_status": "gold", "oa_url": "https://example.org/paper.pdf"},
        "cited_by_count": 12,
        "type": "article",
        "is_retracted": retracted,
        "abstract_inverted_index": {"Rainfall": [0], "thresholds": [1], "for": [2], "landslides": [3]},
        "has_fulltext": True,
    }
    return {"results": [record]}


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch, tmp_path):
    monkeypatch.setenv("AEGIS_LITERATURE_ENABLED", "1")
    monkeypatch.setenv("AEGIS_LITERATURE_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("AEGIS_LITERATURE_MAILTO", "")


def test_未启用时如实说明(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("AEGIS_LITERATURE_ENABLED", "0")

    result = lit.search_literature("landslide Tibet")

    assert result["available"] is False
    assert result["records"] == []
    assert any("未启用" in note for note in result["notes"])


def test_记录字段齐全且摘要全文分开(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(lit, "_http_get_json", lambda url, timeout=None, extra_headers=None: (_openalex_payload(), ""))

    result = lit.search_literature("landslide Tibet", verify_limit=0)

    assert result["available"] is True
    record = result["records"][0]
    assert record["title"].startswith("Rainfall thresholds")
    assert record["authors"] == ["Zhang San", "Li Si"]
    assert record["year"] == 2021
    assert record["doi"] == "10.1234/abc"
    assert record["source_url"] == "https://doi.org/10.1234/abc"
    assert record["venue"] == "Journal of Mountain Science"
    # 摘要与全文分开
    assert record["abstract_available"] is True
    assert record["abstract"] == "Rainfall thresholds for landslides"
    assert record["full_text_available"] is True
    assert record["full_text_url"] == "https://example.org/paper.pdf"
    assert record["scope"] == "reference_only"
    assert record["citable"] is True


def test_撤稿论文不进证据链(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(lit, "_http_get_json", lambda url, timeout=None, extra_headers=None: (_openalex_payload(retracted=True), ""))

    result = lit.search_literature("landslide", verify_limit=0)

    record = result["records"][0]
    assert record["is_retracted"] is True
    assert record["citable"] is False
    assert any("撤稿" in note for note in result["notes"])


def test_没有DOI的记录不能生成正式引文(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(lit, "_http_get_json", lambda url, timeout=None, extra_headers=None: (_openalex_payload(doi=None), ""))

    result = lit.search_literature("landslide", verify_limit=0)

    record = result["records"][0]
    assert record["doi"] == ""
    assert record["doi_missing"] is True
    assert record["citable"] is False


def test_没有开放获取全文时如实说明(monkeypatch: pytest.MonkeyPatch):
    payload = _openalex_payload()
    payload["results"][0]["best_oa_location"] = {}
    payload["results"][0]["open_access"] = {"is_oa": False, "oa_status": "closed"}
    payload["results"][0]["has_fulltext"] = False
    monkeypatch.setattr(lit, "_http_get_json", lambda url, timeout=None, extra_headers=None: (payload, ""))

    result = lit.search_literature("landslide", verify_limit=0)

    record = result["records"][0]
    assert record["full_text_available"] is False
    assert any("不抓取付费墙全文" in note for note in result["notes"])


def test_检索不可用时不编造(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(lit, "_http_get_json", lambda url, timeout=None, extra_headers=None: (None, "HTTP 500"))

    result = lit.search_literature("landslide")

    assert result["available"] is False
    assert result["records"] == []
    assert all(source["status"] == "unavailable" for source in result["sources"])
    assert any("检索不可用" in note for note in result["notes"])
    assert any("未取得任何文献" in note for note in result["notes"])


def test_crossref校验标出撤稿(monkeypatch: pytest.MonkeyPatch):
    def fake_http(url, timeout=None, extra_headers=None):
        if "openalex" in url:
            return _openalex_payload(), ""
        return {
            "message": {
                "type": "journal-article",
                "updated-by": [{"type": "retraction"}],
                "license": [{"URL": "https://creativecommons.org/licenses/by/4.0/"}],
            }
        }, ""

    monkeypatch.setattr(lit, "_http_get_json", fake_http)

    result = lit.search_literature("landslide", verify_limit=1)

    record = result["records"][0]
    assert record["is_retracted"] is True
    assert record["citable"] is False
    assert "Crossref" in record["retraction_note"]
    assert any(source["source"] == "crossref" for source in result["sources"])


def test_结果缓存不重复请求(monkeypatch: pytest.MonkeyPatch):
    calls = {"n": 0}

    def fake_http(url, timeout=None, extra_headers=None):
        calls["n"] += 1
        return _openalex_payload(), ""

    monkeypatch.setattr(lit, "_http_get_json", fake_http)

    first = lit.search_literature("landslide", verify_limit=0, sources=("openalex",))
    second = lit.search_literature("landslide", verify_limit=0, sources=("openalex",))

    assert calls["n"] == 1
    assert second["sources"][0].get("cached") is True
    assert len(second["records"]) == len(first["records"])


def test_占位邮箱不会被使用(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("AEGIS_LITERATURE_MAILTO", "research@example.com")

    assert lit.contact_email() == ""
    monkeypatch.setenv("AEGIS_LITERATURE_MAILTO", "team@aegis.org")
    assert lit.contact_email() == "team@aegis.org"


# ============================================================
# 研究腿与证据核查
# ============================================================


def test_研究腿把文献作为独立一类(monkeypatch: pytest.MonkeyPatch):
    from aegis.agents.hazards.research_agent import main as research_main

    monkeypatch.setattr(
        research_main,
        "_search_literature",
        lambda *args, **kwargs: {
            "enabled": True,
            "available": True,
            "records": [{"title": "T", "doi": "10.1/x", "citable": True, "scope": "reference_only"}],
            "sources": [{"source": "openalex", "status": "ok", "count": 1}],
            "notes": [],
            "scope": "reference_only",
        },
    )

    result = research_main.run_research_agent("研究", "landslide", "波密县")
    literature = result["evidence_classes"]["literature"]

    assert literature["available"] is True
    assert literature["scope"] == "reference_only"


def test_文献不可用时研究腿记缺口(monkeypatch: pytest.MonkeyPatch):
    from aegis.agents.hazards.research_agent import main as research_main

    monkeypatch.setattr(
        research_main,
        "_search_literature",
        lambda *args, **kwargs: {"enabled": True, "available": False, "records": [], "sources": [], "notes": ["HTTP 500"]},
    )

    result = research_main.run_research_agent("研究", "landslide", "波密县")

    assert any("外部文献检索未取得结果" in gap for gap in result["gaps"])


def test_证据核查认可文献的DOI与链接():
    from aegis.agents.hazards.feedback_agent.tools.evidence_audit import _known_sources

    research = {
        "evidence_classes": {
            "literature": {
                "records": [
                    {"doi": "10.1234/abc", "source_url": "https://doi.org/10.1234/abc", "full_text_url": "https://example.org/p.pdf"}
                ]
            }
        }
    }

    known = _known_sources("landslide", {}, research)

    assert "10.1234/abc" in known["dois"]
    assert "https://doi.org/10.1234/abc" in known["urls"]
    assert "https://example.org/p.pdf" in known["urls"]


# ============================================================
# 补充来源：Crossref / DOAJ
# ============================================================


def test_crossref记录解析(monkeypatch: pytest.MonkeyPatch):
    payload = {
        "message": {
            "items": [
                {
                    "DOI": "10.12911/22998993/155023",
                    "title": ["Rainfall Threshold for Landslide Warning"],
                    "author": [{"given": "San", "family": "Zhang"}],
                    "issued": {"date-parts": [[2022, 5, 1]]},
                    "URL": "https://doi.org/10.12911/22998993/155023",
                    "container-title": ["Journal of X"],
                    "abstract": "<jats:p>Short abstract</jats:p>",
                    "license": [{"URL": "https://creativecommons.org/licenses/by/4.0/"}],
                    "type": "journal-article",
                    "is-referenced-by-count": 4,
                    "updated-by": [],
                }
            ]
        }
    }
    monkeypatch.setattr(lit, "_http_get_json", lambda url, timeout=None, extra_headers=None: (payload, ""))

    records, error = lit.search_crossref("landslide")

    assert error == ""
    record = records[0]
    assert record.source == "crossref"
    assert record.doi == "10.12911/22998993/155023"
    assert record.authors == ["San Zhang"]
    assert record.year == 2022
    assert record.abstract == "Short abstract"  # JATS 标签已去掉，内容未改写
    assert record.full_text_available is True  # CC 许可才算开放全文
    assert record.citable is True


def test_crossref撤稿标记(monkeypatch: pytest.MonkeyPatch):
    payload = {"message": {"items": [{"DOI": "10.1/x", "title": ["T"], "updated-by": [{"type": "retraction"}]}]}}
    monkeypatch.setattr(lit, "_http_get_json", lambda url, timeout=None, extra_headers=None: (payload, ""))

    records, _ = lit.search_crossref("landslide")

    assert records[0].is_retracted is True
    assert records[0].citable is False


def test_doaj记录解析(monkeypatch: pytest.MonkeyPatch):
    payload = {
        "results": [
            {
                "bibjson": {
                    "title": "Ensemble Predictions of Rainfall-Induced Landslide Risk",
                    "year": "2024",
                    "author": [{"name": "Li Si"}],
                    "identifier": [{"type": "doi", "id": "10.3390/atmos15081013"}],
                    "abstract": "An abstract",
                    "journal": {"title": "Atmosphere"},
                    "link": [{"type": "fulltext", "url": "https://example.org/pdf"}],
                }
            }
        ]
    }
    monkeypatch.setattr(lit, "_http_get_json", lambda url, timeout=None, extra_headers=None: (payload, ""))

    records, error = lit.search_doaj("landslide")

    assert error == ""
    record = records[0]
    assert record.source == "doaj"
    assert record.doi == "10.3390/atmos15081013"
    assert record.full_text_available is True
    assert record.abstract_available is True


def test_多来源按顺序尝试并去重(monkeypatch: pytest.MonkeyPatch):
    def fake_http(url, timeout=None, extra_headers=None):
        if "openalex" in url:
            return None, "HTTP 429"
        if "crossref" in url:
            return {
                "message": {
                    "items": [
                        {"DOI": "10.1/dup", "title": ["Landslide rainfall threshold A"], "issued": {"date-parts": [[2020]]}},
                        {"DOI": "10.1/other", "title": ["Landslide rainfall threshold B"], "issued": {"date-parts": [[2021]]}},
                    ]
                }
            }, ""
        return {
            "results": [{"bibjson": {"title": "Landslide rainfall threshold dup", "identifier": [{"type": "doi", "id": "10.1/dup"}]}}]
        }, ""

    monkeypatch.setattr(lit, "_http_get_json", fake_http)

    result = lit.search_literature("landslide", verify_limit=0)

    assert result["available"] is True
    statuses = {source["source"]: source["status"] for source in result["sources"]}
    assert statuses["openalex"] == "unavailable"
    assert statuses["crossref"] == "ok"
    dois = [record["doi"] for record in result["records"]]
    assert dois.count("10.1/dup") == 1  # 同 DOI 只留一条


# ============================================================
# OpenAlex key 与文献类型把关
# ============================================================


def test_openalex_key走请求头且不进URL(monkeypatch: pytest.MonkeyPatch):
    """key 只能出现在请求头里：放进 URL 会随访问日志/缓存键外泄。"""
    captured: dict = {}

    def fake_http(url, timeout=None, extra_headers=None):
        captured["url"] = url
        captured["headers"] = extra_headers or {}
        return _openalex_payload(), ""

    monkeypatch.setenv("AEGIS_OPENALEX_API_KEY", "test-key-not-real")
    monkeypatch.setattr(lit, "_http_get_json", fake_http)

    lit.search_openalex("landslide")

    assert "api_key" not in captured["url"]
    assert "test-key-not-real" not in captured["url"]
    assert captured["headers"].get("Authorization") == "Bearer test-key-not-real"


def test_没有key时不带鉴权头(monkeypatch: pytest.MonkeyPatch):
    captured: dict = {}

    def fake_http(url, timeout=None, extra_headers=None):
        captured["headers"] = extra_headers
        return _openalex_payload(), ""

    monkeypatch.setenv("AEGIS_OPENALEX_API_KEY", "")
    monkeypatch.setenv("OPENALEX_API_KEY", "")
    monkeypatch.setattr(lit, "_http_get_json", fake_http)

    lit.search_openalex("landslide")

    assert captured["headers"] is None


def test_会议摘要与预印本不作为正式引文(monkeypatch: pytest.MonkeyPatch):
    payload = _openalex_payload()
    payload["results"][0]["type"] = "conference-abstract"
    monkeypatch.setattr(lit, "_http_get_json", lambda url, timeout=None, extra_headers=None: (payload, ""))

    result = lit.search_literature("landslide", verify_limit=0, sources=("openalex",))

    record = result["records"][0]
    assert record["publication_type"] == "conference-abstract"
    assert record["citable"] is False
    assert any("不是同行评议论文" in note for note in result["notes"])


# ============================================================
# 检索词构造（中文任务 → 英文检索词，可复核）
# ============================================================


def test_检索词用英文灾种与触发因素():
    from aegis.agents.hazards.research_agent.main import build_literature_query

    query = build_literature_query("分析波密县滑坡的形成条件", "landslide", "西藏自治区林芝市波密县", {"triggers": ["降雨", "地震"]})

    assert "landslide" in query
    assert "rainfall" in query and "earthquake" in query
    assert "Tibet" in query
    assert "波密" not in query  # 中文原词不进检索式（文献库以英文为主）


def test_检索词保留用户写的英文与跨区域地名():
    from aegis.agents.hazards.research_agent.main import build_literature_query

    query = build_literature_query("参考达沃斯 SLF 雪崩案例", "avalanche", "波密县", {"triggers": []})

    assert "snow avalanche" in query
    assert "Davos" in query
    assert "SLF" in query


def test_认不出的触发因素不硬翻():
    from aegis.agents.hazards.research_agent.main import build_literature_query

    query = build_literature_query("研究", "debris_flow", "西藏", {"triggers": ["某种没见过的触发"]})

    assert query == "debris flow Tibet"


def test_检索词过长时逐级放宽并如实记录(monkeypatch: pytest.MonkeyPatch):
    """精确检索 0 命中时逐级放宽（去掉区域等词），并记录用了哪一级——不做语义扩写。"""
    seen: list[str] = []

    def fake_http(url, timeout=None, extra_headers=None):
        from urllib.parse import parse_qs, urlparse

        params = parse_qs(urlparse(url).query)
        if "openalex" in url:
            query = (params.get("filter") or [""])[0].replace("title_and_abstract.search:", "")
            seen.append(query)
            if len(query.split()) > 2:
                return {"results": []}, ""  # 长查询过严：0 命中
            return _openalex_payload(), ""
        return {"message": {"items": []}}, ""

    monkeypatch.setattr(lit, "_http_get_json", fake_http)

    result = lit.search_literature("landslide rainfall Tibet Nyingchi", verify_limit=0, sources=("openalex", "crossref"))

    assert result["available"] is True
    assert result["queries_tried"][0] == "landslide rainfall Tibet Nyingchi"
    openalex = next(source for source in result["sources"] if source["source"] == "openalex")
    assert openalex["relaxed"] is True
    assert openalex["query_used"] == "landslide rainfall"
    assert any("放宽" in note for note in result["notes"])


def test_与检索词无关的命中被剔除(monkeypatch: pytest.MonkeyPatch):
    """命中不等于相关：标题/摘要里没有检索词的记录不计入（确定性判断，不打分）。"""

    def fake_http(url, timeout=None, extra_headers=None):
        if "crossref" in url:
            return {
                "message": {
                    "items": [
                        {"DOI": "10.1/x", "title": ["Bacterial community diversity of yak milk"], "issued": {"date-parts": [[2021]]}},
                        {"DOI": "10.1/y", "title": ["Landslide rainfall threshold in Tibet"], "issued": {"date-parts": [[2022]]}},
                    ]
                }
            }, ""
        return {"results": []}, ""

    monkeypatch.setattr(lit, "_http_get_json", fake_http)

    result = lit.search_literature("landslide rainfall", verify_limit=0, sources=("crossref",))

    titles = [record["title"] for record in result["records"]]
    assert titles == ["Landslide rainfall threshold in Tibet"]
    crossref = next(source for source in result["sources"] if source["source"] == "crossref")
    assert crossref["dropped_irrelevant"] == 1
    assert any("无关" in note for note in result["notes"])


def test_调度描述里的噪声词不进检索式():
    """调度器拼的任务描述带 `[Manager调度|evt_…]` 前缀——直接检索会把结果带偏。"""
    from aegis.agents.hazards.research_agent.main import build_literature_query

    query = build_literature_query(
        "[Manager调度|evt_123456789abc] 检索并分类研究依据；关注区域：波密县",
        "landslide",
        "波密县",
        {},
        user_request="分析波密县滑坡风险",
    )

    assert "Manager" not in query and "evt" not in query.lower()
    assert query == "landslide Bomi"


def test_用户原话优先于调度描述():
    from aegis.agents.hazards.research_agent.main import build_literature_query

    query = build_literature_query(
        "[Manager调度|evt_x] 检索",
        "avalanche",
        "",
        {},
        user_request="参考达沃斯 SLF 案例",
    )

    assert "Davos" in query and "SLF" in query
