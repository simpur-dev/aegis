"""阶段 2 回归：历史案例检索升级（跨区域相似案例）。

覆盖：
  - `events`（本区口径）语义不变，候选池**不进入** events / case_count / reference_cases；
  - 本区零命中时能给出跨区域相似案例（雪崩在中国 GLC 0 条，靠 SLF 目录补位）；
  - 相似度依据逐项可核验、缺字段不参与、且明确标注"不是概率"；
  - 候选池目录缺失如实进 unavailable；
  - 危险区识别不受候选池影响；
  - 区间字符串（如坡度 "35_40"）不被静默误解析。

不联网；目录不存在时相关用例 skip（不伪造数据）。
"""

from __future__ import annotations

import pytest

from aegis.agents.hazards.data_agent.tools import real_data_source as rds
from aegis.agents.hazards.data_agent.tools.case_similarity import (
    SIMILARITY_NOTE,
    rank_cases,
    score_case,
)
from aegis.agents.hazards.data_agent.tools.historical_evidence import build_historical_evidence

AVALANCHE = "ice_rock_snow_avalanche"


def _catalog_available(hazard_key: str) -> bool:
    return (rds.EXTRACT_ROOT / "冰岩雪崩").is_dir() if hazard_key == AVALANCHE else rds.EXTRACT_ROOT.is_dir()


def _local_context() -> dict:
    return {
        "triggers": ["snowmelt"],
        "terrain": {
            "available": True,
            "elevation_statistics": {"elevation_m": {"min": 2688.0, "max": 5308.0}},
            "terrain_features": {"slope": {"mean_deg": 31.4}, "aspect": {"dominant": "SW"}},
        },
    }


# ============================================================
# 解析器：区间字符串不得被静默误读
# ============================================================


def test_区间字符串不被误解析():
    """Python 的 float() 接受下划线字面量：float("40_45") == 4045.0。"""
    assert rds._to_float("40_45") is None
    assert rds._to_float("35_40") is None
    assert rds._to_float_range("35_40") == (35.0, 40.0)
    assert rds._to_float_range("45_90") == (45.0, 90.0)
    assert rds._to_float_range("12.5") == (12.5, 12.5)
    assert rds._to_float_range("") == (None, None)
    assert rds._to_float("12.5") == 12.5


# ============================================================
# 相似度打分
# ============================================================


def test_相似度依据逐项可核验():
    case = {
        "case_id": "C-1",
        "trigger": "snowmelt",
        "elevation_m": 3000.0,
        "slope_deg": 32.0,
        "aspect_deg": "SW",
    }
    result = score_case(case, _local_context())

    assert result["similarity_score"] is not None
    assert set(result["features_used"]) == {"trigger", "elevation_m", "slope_deg", "aspect_deg"}
    assert result["features_missing"] == []
    for item in result["similarity_basis"]:
        assert {"feature", "local_value", "case_value", "score", "note"} <= set(item)
    assert result["is_local"] is False
    assert "不是发生概率" in result["note"]


def test_缺字段不参与且如实记录():
    case = {"case_id": "C-2", "trigger": "", "elevation_m": None, "slope_deg": None, "aspect_deg": None}
    result = score_case(case, _local_context())

    assert result["similarity_score"] is None, "没有任何可比特征时不得给分"
    assert result["features_used"] == []
    assert set(result["features_missing"]) == {"trigger", "elevation_m", "slope_deg", "aspect_deg"}
    assert "不参与排序" in result["note"]


def test_相似度不是概率且排序确定():
    cases = [
        {"case_id": "A", "elevation_m": 3000.0, "slope_deg": 32.0, "aspect_deg": 225.0},
        {"case_id": "B", "elevation_m": 3000.0, "slope_deg": 60.0, "aspect_deg": 10.0},
        {"case_id": "C", "elevation_m": None, "slope_deg": None, "aspect_deg": None},
    ]
    ranked = rank_cases(cases, _local_context(), top_n=5)

    assert [item["case_id"] for item in ranked] == ["A", "B"], "无可比特征的案例不参与排序"
    assert ranked[0]["similarity_score"] >= ranked[1]["similarity_score"]
    assert all(item["note"] == SIMILARITY_NOTE for item in ranked)
    assert all(item["is_local"] is False for item in ranked)


# ============================================================
# 候选池
# ============================================================


def test_候选池不改变本区events():
    if not _catalog_available(AVALANCHE):
        pytest.skip("本机没有历史目录数据")
    local = rds.load_real_events(AVALANCHE, {"region": "波密"})
    pool = rds.load_analog_candidates(AVALANCHE)

    assert local["data_source"] == "historical_catalog"
    assert pool["pool_size"] > len(local["events"]), "跨区域池应显著大于本区命中"
    assert all(case.get("is_local") is False for case in pool["candidates"])
    assert pool["kept"] <= pool["limit"]
    assert pool["cap_rule"], "截断规则必须写明"


def test_候选池目录缺失如实报不可用(tmp_path, monkeypatch):
    monkeypatch.setattr(rds, "EXTRACT_ROOT", tmp_path)
    pool = rds.load_analog_candidates(AVALANCHE)

    assert pool["candidates"] == []
    assert pool["unavailable"], "目录文件缺失必须逐条列出"
    assert all("不存在" in str(item["reason"]) for item in pool["unavailable"])


# ============================================================
# 证据聚合：本区统计与跨区域案例严格分开
# ============================================================


def test_本区零命中仍给跨区域案例():
    if not _catalog_available(AVALANCHE):
        pytest.skip("本机没有历史目录数据")
    pool = rds.load_analog_candidates(AVALANCHE)
    evidence = build_historical_evidence(
        [],
        triggers=["snowmelt"],
        focus="case_comparison",
        analog_candidates=pool["candidates"],
        local_context=_local_context(),
        analog_pool=pool,
    )

    assert evidence["case_count"] == 0, "本区命中数不得被跨区域案例撑大"
    assert evidence["reference_cases"] == []
    assert evidence["cross_region_analogs"], "本区零命中时应给出跨区域相似案例"
    assert evidence["analog_top_n"] == 10
    assert len(evidence["cross_region_analogs"]) <= 10
    assert all(item["is_local"] is False for item in evidence["cross_region_analogs"])
    assert any("不代表本区风险" in note for note in evidence["analog_notes"])


def test_默认TopN为5():
    if not _catalog_available(AVALANCHE):
        pytest.skip("本机没有历史目录数据")
    pool = rds.load_analog_candidates(AVALANCHE)
    evidence = build_historical_evidence(
        [], triggers=["snowmelt"], analog_candidates=pool["candidates"], local_context=_local_context()
    )

    assert evidence["analog_top_n"] == 5
    assert len(evidence["cross_region_analogs"]) <= 5


def test_既有字段语义不变():
    """回归护栏：不传候选池时，输出必须与阶段 2 之前一致（不新增本区口径字段）。"""
    events = [
        {
            "event_id": "684",
            "time": "2008-08-01T00:00:00",
            "region": "Shaanxi",
            "trigger": "rain",
            "size": "large",
            "fatality_count": 11,
        }
    ]
    evidence = build_historical_evidence(events, triggers=["rainfall"], focus="risk_level")

    assert evidence["case_count"] == 1
    assert evidence["reference_cases"]
    assert evidence["cross_region_analogs"] == []
    assert evidence["analog_pool_stats"] == {}
    # 旧的"本区触发匹配案例 id"字段不得被跨区域 id 污染
    assert evidence["analog_case_ids"] == [item["event_id"] for item in evidence["reference_cases"] if item["trigger_matched"]]


# ============================================================
# 端到端：危险区不受候选池影响
# ============================================================


def test_危险区不因候选池产生历史区(monkeypatch):
    """雪崩在中国 GLC 0 条：即使候选池有 1.8 万条，危险区也不能出现"历史发生区"。"""
    if not _catalog_available(AVALANCHE):
        pytest.skip("本机没有历史目录数据")
    from aegis.agents.hazards.data_agent.main import run_data_agent

    monkeypatch.setenv("AEGIS_TERRAIN_ENABLED", "1")
    monkeypatch.setenv("AEGIS_ZONES_ENABLED", "1")
    monkeypatch.setenv("AEGIS_PRECIP_LIVE_ENABLED", "0")

    state = run_data_agent("x", hazard_type=AVALANCHE, region="波密", research_intent={"triggers": ["snowmelt"]})
    zones = state.get("danger_zones") or {}
    evidence = state.get("historical_evidence") or {}

    assert (zones.get("zone_counts") or {}).get("historical", 0) == 0, "异区案例不得被画成本区历史发生区"
    assert evidence.get("cross_region_analogs"), "跨区域参考仍应提供"
