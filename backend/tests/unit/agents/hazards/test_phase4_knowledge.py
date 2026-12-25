"""阶段 4 回归：五类灾害知识库与可核验判据。

覆盖：
  - 文献候选判据"只支持、不否定"（低于阈值一律 unknown，绝不产生 not_supported）；
  - 判据依据必须带可核验来源（DOI / URL）；
  - 知识库新增条目带条文定位、证据类型、适用限制与核验日期；
  - 建议依据标签必须区分 一般性做法 / 文献候选 / 国际框架 / 规范；
  - professional 层登记已核实来源，且不改变"定量方法未就绪"的口径。
"""

from __future__ import annotations

from aegis.agents.hazards import response_kb
from aegis.agents.hazards.advice import _basis_label
from aegis.agents.hazards.risk_agent.hazard_criteria import (
    NOT_SUPPORTED,
    SUPPORTED,
    UNKNOWN,
    build_conditions,
)
from aegis.agents.hazards.risk_agent.professional import build_professional_assessment


def _conditions(hazard: str, environment: dict, historical: dict | None = None) -> dict:
    return {c["key"]: c for c in build_conditions(hazard, historical or {}, environment, {})}


def _env_with_rain(hours: float, total_mm: float) -> dict:
    return {
        "factors": {"rainfall_mm_h": round(total_mm / hours, 2)},
        "precipitation": {
            "window_hours": 72,
            "continuous_rain": {"hours": hours, "sum_mm": total_mm},
            "data_kind": "recent_model_past",
            "is_observation": False,
        },
    }


# ============================================================
# 降雨：Caine (1980) 下限包络
# ============================================================


def test_无连续降雨段时仍为unknown():
    """回归护栏：没有可用的连续降雨段时不得凭空判定（阶段 0 语义保持）。"""
    conditions = _conditions("landslide", {"factors": {"rainfall_mm_h": 0.0}})

    assert conditions["rainfall_now"]["status"] == UNKNOWN


def test_达到下限包络判支持():
    # D=6h，I=120/6=20 mm/h；阈值 14.82·6^-0.39 ≈ 7.37 mm/h
    conditions = _conditions("landslide", _env_with_rain(6, 120.0))

    assert conditions["rainfall_now"]["status"] == SUPPORTED
    assert "Caine" in conditions["rainfall_now"]["criterion_basis"]
    assert "10.1080/04353676.1980.11879996" in conditions["rainfall_now"]["criterion_basis"]


def test_低于阈值不否定():
    """低于全球下限包络只能说明"未达到该文献下限"，不足以否定本地触发条件。"""
    conditions = _conditions("debris_flow", _env_with_rain(6, 12.0))

    assert conditions["rainfall_now"]["status"] == UNKNOWN
    assert conditions["rainfall_now"]["status"] != NOT_SUPPORTED


def test_超出有效区间不适用():
    conditions = _conditions("landslide", _env_with_rain(300, 3000.0))

    assert conditions["rainfall_now"]["status"] == UNKNOWN
    assert "有效区间" in conditions["rainfall_now"]["evidence"]


# ============================================================
# 新雪：NHESS (2023)
# ============================================================


def test_新雪达到中位阈值判支持():
    conditions = _conditions("avalanche", {"factors": {"new_snow_24h_cm": 15.0}})

    assert conditions["new_snow"]["status"] == SUPPORTED
    assert "nhess.copernicus.org" in conditions["new_snow"]["criterion_basis"]


def test_新雪低于阈值不否定():
    conditions = _conditions("avalanche", {"factors": {"new_snow_24h_cm": 5.0}})

    assert conditions["new_snow"]["status"] == UNKNOWN
    assert conditions["new_snow"]["status"] != NOT_SUPPORTED


def test_文献判据不产生not_supported():
    """扫描一组环境：文献候选判据只允许 supported / unknown，不得出现 not_supported。"""
    environments = [
        _env_with_rain(6, 120.0),
        _env_with_rain(6, 12.0),
        _env_with_rain(0.5, 5.0),
        {"factors": {"new_snow_24h_cm": 20.0, "snow_depth_cm": 80.0}},
        {"factors": {"new_snow_24h_cm": 2.0}},
        {},
    ]
    for hazard in ("landslide", "debris_flow", "avalanche"):
        for environment in environments:
            for condition in build_conditions(hazard, {}, environment, {}):
                assert condition["status"] != NOT_SUPPORTED, (hazard, condition)


# ============================================================
# 知识库
# ============================================================


def test_新增条目带核验字段与来源():
    kb = response_kb._load_kb()
    by_id = {entry["id"]: entry for entry in kb["entries"]}
    new_ids = (
        "kb_avalanche_eaws_matrix",
        "kb_avalanche_new_snow_literature",
        "kb_landslide_caine_limits",
        "kb_debris_caine_limits",
        "kb_glof_huggel_indicators",
    )

    for entry_id in new_ids:
        assert entry_id in by_id, f"缺少新增条目 {entry_id}"
        entry = by_id[entry_id]
        assert entry["clause"], "必须给出条文/表号定位"
        assert entry["evidence_type"], "必须标注证据类型"
        assert entry["applicable_limits"], "必须写明适用限制"
        assert entry["last_verified"] == "2026-12-20"
        assert "verified" in entry["verification_status"]
        assert entry["source_url"].startswith("http")


def test_新增条目可被检索到():
    entries = response_kb.search_knowledge("avalanche", "新雪 危险等级", limit=8)
    ids = {entry["id"] for entry in entries}

    assert "kb_avalanche_eaws_matrix" in ids or "kb_avalanche_new_snow_literature" in ids


def test_引用块透传新字段():
    entries = response_kb.search_knowledge("lake_outburst", "冰碛坝", limit=8)
    references = [response_kb.as_reference(entry) for entry in entries]
    huggel = [ref for ref in references if ref["id"] == "kb_glof_huggel_indicators"]

    assert huggel, "应能检索到 Huggel 条目"
    assert huggel[0]["clause"]
    assert huggel[0]["last_verified"] == "2026-12-20"


def test_依据标签区分来源类型():
    assert _basis_label("general_practice", "行业做法") == "一般性研究建议"
    assert "文献候选" in _basis_label("literature", "Caine (1980)")
    assert "国际框架" in _basis_label("international_framework", "EAWS")
    assert _basis_label("standard", "DZ/T 0438—2023").startswith("依据：")


# ============================================================
# professional 层
# ============================================================


def test_professional登记已核实来源():
    expected = {
        "landslide": "doi:10.1080/04353676.1980.11879996",
        "debris_flow": "doi:10.1080/04353676.1980.11879996",
        "avalanche": "https://nhess.copernicus.org/articles/23/3445/2023",
        "lake_outburst": "doi:10.1139/t04-053",
    }
    for hazard, code in expected.items():
        result = build_professional_assessment(hazard, region="波密", context={}, qualitative={})
        codes = {str(source.get("code") or "") for source in result["standard_or_model_source"]}
        assert code in codes, (hazard, codes)
        # 登记来源不改变"定量方法未就绪"的口径
        assert result["quantitative"]["method_ready"] is False
        assert result["risk_level"] == "undetermined"
