"""
Data Agent 测试套件（面向西藏五类山地地质灾害）

【定位】回归测试。以后改 Data Agent 代码后，跑这个确认没改坏。
        与 main.py 的区别：main.py 是"看输出"，本文件是"自动断言对错"。

【两层设计】
  第一层 test_registry_* / test_clean_* / test_normalize_* / test_validate_* /
         test_retrieve_* ：注册表与工具层测试，不依赖 LLM，没配 API key 也能跑。
  第二层 test_graph_*：端到端图测试（data_plan 的 LLM 有 key 时真实调用，
         无 key / LLM 失败时走菜单默认值兜底——两种情况断言都必须通过）。

【运行】
  cd C:\\Users\\lixin\\Desktop\\地政预警项目
  .venv\\Scripts\\python.exe -m agents.data_agent.test_data_agent
"""

import contextlib
import functools
import hashlib
import sys
from datetime import UTC
from pathlib import Path

import pytest

from aegis.agents.hazards.data_agent.tools import (
    data_clean_tool,
    data_normalize_tool,
    data_validate_tool,
    hazard_data_registry,
    real_data_source,
)
from aegis.agents.hazards.data_agent.tools.hazard_data_registry import (
    HAZARD_DATA_REQUIREMENTS,
    build_query_param_model,
    get_data_source_tool,
    get_hazard_data_requirements,
    list_hazard_data_capabilities,
)
from aegis.agents.hazards.hazard_registry import (
    UnsupportedHazardError,
    normalize_hazard_type,
)

ALL_HAZARDS = ["landslide", "rockfall", "debris_flow", "avalanche", "lake_outburst"]


@pytest.fixture(autouse=True)
def _use_mock_source(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hazard_data_registry, "DATA_SOURCE_MODE", "mock")


def test_imported_catalog_precedes_legacy_without_mixing_versions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AEGIS_HAZARD_DATA_ROOT", raising=False)
    source = tmp_path / "backend/src/aegis/agents/hazards/data_agent/tools/real_data_source.py"
    monkeypatch.setattr(real_data_source, "__file__", str(source))
    relative = Path("data/zip_extract/5类高原典型山地灾害")
    imported = tmp_path / relative
    legacy = tmp_path / "backend" / relative
    legacy.mkdir(parents=True)
    (legacy / "legacy.csv").write_text("key\nold\n", encoding="utf-8")
    assert real_data_source._resolve_extract_root() == legacy
    imported.mkdir(parents=True)
    assert real_data_source._resolve_extract_root() == imported
    monkeypatch.setattr(real_data_source, "EXTRACT_ROOT", imported)
    assert real_data_source._read_rows("legacy.csv")[2]["status"] == "missing"
    for explicit in (legacy.parent, legacy):
        monkeypatch.setenv("AEGIS_HAZARD_DATA_ROOT", str(explicit))
        assert real_data_source._resolve_extract_root() == legacy


def test_real_catalog_keeps_source_and_missing_factors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = tmp_path / "滑坡" / "02_标准化表格"
    directory.mkdir(parents=True)
    (directory / "滑坡事件_NASA_GLC.csv").write_text(
        "event_id,event_date,latitude,longitude,country_name\nfixture-glc,2020-06-01,29.5,95.0,China\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(real_data_source, "EXTRACT_ROOT", tmp_path)
    monkeypatch.setattr(hazard_data_registry, "DATA_SOURCE_MODE", "real")

    result = get_data_source_tool("landslide")({"scope": "china"})
    assert result["data_source"] == "historical_catalog"
    assert result["is_mock"] is False
    assert result["total_count"] == 1
    assert result["catalog_files"][0]["sha256"] == hashlib.sha256((directory / "滑坡事件_NASA_GLC.csv").read_bytes()).hexdigest()
    event = result["events"][0]
    assert event["event_id"] == "fixture-glc"
    assert event["field_source"]["latitude"] == "latitude"
    assert event.get("rainfall_24h") is None


# ============================================================
# 第一层：注册表与工具测试（不依赖 LLM，必跑）
# ============================================================


@contextlib.contextmanager
def mock_data_source():
    """钉住 Mock 数据源模式（用完即还原，避免污染其他用例）。

    这些用例测的是 **Mock 数据源** 管线（mock 事件 id、is_mock=True）；而注册表默认
    已改为真实历史目录（DATA_SOURCE_MODE=real）。只钉数据源模式，不放宽任何断言。
    """
    import aegis.agents.hazards.data_agent.tools.hazard_data_registry as hdr

    original = hdr.DATA_SOURCE_MODE
    hdr.DATA_SOURCE_MODE = "mock"
    try:
        yield
    finally:
        hdr.DATA_SOURCE_MODE = original


def _with_mock_source(func):
    """装饰器：整条用例在 Mock 数据源模式下执行，结束后还原。"""

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        with mock_data_source():
            return func(*args, **kwargs)

    return wrapper


def test_registry_five_hazards():
    """注册表：恰含五个标准灾种键，不含地震。"""
    assert sorted(HAZARD_DATA_REQUIREMENTS.keys()) == sorted(ALL_HAZARDS)
    assert "earthquake" not in HAZARD_DATA_REQUIREMENTS
    for key in ALL_HAZARDS:
        req = HAZARD_DATA_REQUIREMENTS[key]
        assert req["observation_fields"], f"{key} 必须声明观测字段"
        assert req["required_observation_fields"], f"{key} 必须声明必需观测字段"
        assert req["data_source_tool"] is not None
        assert req["missing_capabilities"], f"{key} 必须诚实声明缺失能力"
    print("  √ test_registry_five_hazards")


def test_registry_normalization():
    """注册表：中文名归一化 / 未知灾种拒绝 / 必需字段合成正确。"""
    assert normalize_hazard_type("泥石流") == "debris_flow"
    assert normalize_hazard_type("山体滑坡") == "landslide"
    assert normalize_hazard_type("火山泥流") == ""
    req = get_hazard_data_requirements("泥石流")
    # 必需字段 = 公共必需(event_id/time/lat/lon) + 灾种必需观测
    assert set(req["required_fields"]) == {
        "event_id",
        "time",
        "latitude",
        "longitude",
        "rainfall_mm_h",
        "catchment_area_km2",
        "channel_gradient",
    }
    # 物理范围含公共坐标 + 观测字段
    assert req["valid_ranges"]["latitude"] == (-90.0, 90.0)
    assert req["valid_ranges"]["rainfall_mm_h"] == (0.0, 300.0)
    try:
        get_hazard_data_requirements("火山泥流")
        raise AssertionError("应当抛出 UnsupportedHazardError")
    except UnsupportedHazardError as e:
        assert "landslide" in str(e)
    print("  √ test_registry_normalization")


def test_registry_field_spec_per_hazard():
    """注册表：五灾种必需观测字段互不相同（按各自致灾机理声明）。

    **必需字段 = 风险侧 `required_factors` 那一套**（2026-11-17 对齐）：引擎的覆盖率门控
    按风险侧判"缺必需因子 → 数据不足"，数据侧报另一套会让两条腿对"什么才算够"各说各话。
    雪崩此前要求 `release_volume_m3`/`vertical_drop_m`——那两个字段**引擎根本不消费**，
    要求它们等于向数据侧要一份用不上的数据。
    """
    req_sets = {k: frozenset(HAZARD_DATA_REQUIREMENTS[k]["required_observation_fields"]) for k in ALL_HAZARDS}
    assert req_sets["landslide"] != req_sets["debris_flow"]
    assert req_sets["rockfall"] != req_sets["lake_outburst"]
    assert "lake_volume_m3" in req_sets["lake_outburst"]
    assert "snow_depth_cm" in req_sets["avalanche"]
    assert "block_volume_m3" in req_sets["rockfall"]
    print("  √ test_registry_field_spec_per_hazard")


def test_mock_data_source_contract():
    """数据源工具：五个 Mock 构造器返回统一外层契约 + 正确的灾种来源标记。

    默认数据源已是真实历史目录；本测试显式锁定 mock 模式（try/finally 恢复），
    以继续校验"回退档"的契约不变。
    """
    from aegis.agents.hazards.data_agent.tools import hazard_data_registry as _reg

    _prev = _reg.DATA_SOURCE_MODE
    _reg.DATA_SOURCE_MODE = "mock"
    try:
        for key in ALL_HAZARDS:
            tool = get_data_source_tool(key)
            raw = tool({"region": "西藏", "time_range": "24h"})
            assert raw["data_source"] == "mock"
            assert raw["is_mock"] is True, f"{key} 数据源必须显式标记 Mock"
            assert raw["total_count"] == len(raw["events"]) > 0
            for ev in raw["events"]:
                assert "event_id" in ev and "latitude" in ev and "region" in ev
        # 灾种 → 工具路由正确（data_source_detail 一一对应）
        assert get_data_source_tool("landslide")({"x": 1})["data_source_detail"] == "mock_landslide_constructor"
        assert get_data_source_tool("lake_outburst")({"x": 1})["data_source_detail"] == "mock_glacial_lake_constructor"
    finally:
        _reg.DATA_SOURCE_MODE = _prev
    print("  √ test_mock_data_source_contract")


@_with_mock_source
def test_clean_tool_parameterized():
    """清洗工具：按传入的灾种必需字段去重与标记缺失（以泥石流为例）。"""
    req = get_hazard_data_requirements("debris_flow")
    raw = get_data_source_tool("debris_flow")({"region": "西藏"})
    events = raw["events"] + [dict(raw["events"][0])]  # 复制第一条制造重复
    raw = {"events": events, "data_source": "mock"}
    r = data_clean_tool(raw, required_fields=req["required_fields"])
    assert r["cleaning_report"]["duplicates_removed"] == 1
    assert r["cleaning_report"]["total_output"] == 3
    # 第三条缺 time（公共必需），应被标记
    flagged = [e for e in r["events"] if e.get("_has_missing")]
    assert any(e.get("time") is None for e in flagged)
    print("  √ test_clean_tool_parameterized")


def test_clean_tool_keeps_records_without_event_id():
    """清洗工具：无 event_id（None/空串）的记录必须保留，不得静默丢弃，且账目平衡。"""
    raw = {
        "events": [
            {"event_id": "E1", "time": "2024-01-01T00:00:00Z", "latitude": 29.0, "longitude": 95.0},
            {"event_id": None, "time": "2024-01-01T01:00:00Z", "latitude": 29.1, "longitude": 95.1},
            {"event_id": "", "time": "2024-01-01T02:00:00Z", "latitude": 29.2, "longitude": 95.2},
            {"event_id": None, "time": "2024-01-01T03:00:00Z", "latitude": 29.3, "longitude": 95.3},
        ],
        "data_source": "mock",
    }
    r = data_clean_tool(raw, required_fields=["event_id", "time", "latitude", "longitude"])
    report = r["cleaning_report"]

    # 无 event_id 无法判定重复：4 条全部保留、不计重复，账目平衡
    assert report["total_input"] == 4
    assert report["duplicates_removed"] == 0
    assert report["total_output"] == 4
    assert report["total_input"] == report["total_output"] + report["duplicates_removed"]
    assert len(r["events"]) == 4

    # event_id=None 的记录应标记必需字段缺失，供下游校验发现；正常记录不被误标
    none_records = [e for e in r["events"] if e.get("event_id") is None]
    assert len(none_records) == 2
    assert all(e.get("_has_missing") for e in none_records)
    good = next(e for e in r["events"] if e.get("event_id") == "E1")
    assert good.get("_has_missing") is False
    print("  √ test_clean_tool_keeps_records_without_event_id")


@_with_mock_source
def test_normalize_tool_parameterized():
    """标准化工具：时间/坐标通用 + 观测字段按注册表精度处理（以滑坡为例）。"""
    req = get_hazard_data_requirements("landslide")
    raw = get_data_source_tool("landslide")({"region": "西藏"})
    cleaned = data_clean_tool(raw, required_fields=req["required_fields"])
    r = data_normalize_tool(cleaned, normalize_precision=req["normalize_precision_full"])
    ev1 = next(e for e in r["events"] if e["event_id"] == "LS2024001")
    assert ev1["time"] == "2024-07-08T03:00:00+00:00"  # ISO 8601
    assert ev1["rainfall_mm_h"] == 85.0  # 1 位小数
    assert ev1["soil_moisture_ratio"] == 0.78  # 2 位小数
    assert "time_iso8601" in r["normalization_applied"]
    print("  √ test_normalize_tool_parameterized")


def test_normalize_tool_zero_digits_rounds():
    """标准化工具：精度声明为 0 位小数时必须取整，不得忽略该精度。"""
    cleaned = {
        "events": [
            {"event_id": "E1", "rockfall_history_count": 3.7},
            {"event_id": "E2", "rockfall_history_count": 3.2},
        ],
        "data_source": "mock",
    }
    r = data_normalize_tool(cleaned, normalize_precision={"rockfall_history_count": 0})
    assert [e["rockfall_history_count"] for e in r["events"]] == [4.0, 3.0]
    print("  √ test_normalize_tool_zero_digits_rounds")


def test_validate_tool_ranges():
    """校验工具：物理范围异常被捕获 + 完整度阈值判定（以滑坡为例）。"""
    req = get_hazard_data_requirements("landslide")
    events = [
        {
            "event_id": "E1",
            "time": "t",
            "latitude": 29.0,
            "longitude": 95.0,
            "rainfall_mm_h": 999.0,
            "slope_angle_deg": 45.0,
        },  # 降雨超物理范围
        {"event_id": "E2", "time": "t", "latitude": 29.0, "longitude": 95.0, "rainfall_mm_h": 30.0, "slope_angle_deg": 40.0},
    ]
    r = data_validate_tool(
        {"events": events},
        required_fields=req["required_fields"],
        valid_ranges=req["valid_ranges"],
    )
    assert any(a["field"] == "rainfall_mm_h" for a in r["anomalies"])
    assert r["completeness_ratio"] == 1.0  # 必需字段齐全
    assert r["is_valid"] is False  # 异常率 50% > 10%
    print("  √ test_validate_tool_ranges")


def test_query_param_model_menu_constraint():
    """动态参数菜单模型：缺省可构造；越界值被 pydantic 拒绝（LLM 无法发明参数）。"""
    Model = build_query_param_model("debris_flow")
    ok = Model()  # 全默认
    assert ok.region == "西藏" and ok.time_range == "24h" and ok.min_rainfall_mm_h == 0.0
    try:
        Model(min_rainfall_mm_h=999.0)  # 超出菜单范围 (0, 300)
        raise AssertionError("越界参数应被拒绝")
    except Exception:
        pass
    print("  √ test_query_param_model_menu_constraint")


def test_validate_class_field():
    """校验工具：分类字段取值不在 allowed 集合 → 异常（以泥石流水源类型为例）。"""
    req = get_hazard_data_requirements("debris_flow")
    events = [
        {
            "event_id": "E1",
            "time": "t",
            "latitude": 29.0,
            "longitude": 95.0,
            "rainfall_mm_h": 30.0,
            "catchment_area_km2": 5.0,
            "channel_gradient": 0.2,
            "water_source_type": "volcano",
        }
    ]  # 非法分类取值
    r = data_validate_tool(
        {"events": events},
        required_fields=req["required_fields"],
        valid_ranges=req["valid_ranges"],
        allowed_values=req["allowed_values"],
    )
    assert any(a["field"] == "water_source_type" for a in r["anomalies"])
    # 合法分类值不应报异常
    events[0]["water_source_type"] = "rainstorm"
    r2 = data_validate_tool({"events": events}, req["required_fields"], req["valid_ranges"], req["allowed_values"])
    assert not any(a["field"] == "water_source_type" for a in r2["anomalies"])
    print("  √ test_validate_class_field")


def test_validate_expiry():
    """校验工具：数据过期检查（显式 as_of，避免依赖当前时钟）。"""
    from datetime import datetime

    req = get_hazard_data_requirements("landslide")
    events = [
        {
            "event_id": "E1",
            "time": "2024-01-01T00:00:00Z",
            "latitude": 29.0,
            "longitude": 95.0,
            "rainfall_mm_h": 10.0,
            "slope_angle_deg": 30.0,
        }
    ]
    as_of = datetime(2024, 1, 10, tzinfo=UTC)  # 距记录 9 天 ≈ 216h
    r = data_validate_tool(
        {"events": events},
        req["required_fields"],
        req["valid_ranges"],
        max_age_hours=72.0,
        as_of=as_of,
    )
    assert r["expired_records"] == 1
    assert any("数据过期" in a["reason"] for a in r["anomalies"])
    # 不启用过期检查（默认）→ 不产生过期异常
    r2 = data_validate_tool({"events": events}, req["required_fields"], req["valid_ranges"])
    assert r2["expired_records"] == 0
    print("  √ test_validate_expiry")


def test_registry_class_fields_declared():
    """注册表：分类字段声明了 allowed 集合与监测方式（docx 监测矩阵对齐）。"""
    assert get_hazard_data_requirements("rockfall")["allowed_values"]["failure_mode"] == ["sliding", "toppling", "falling"]
    assert get_hazard_data_requirements("debris_flow")["allowed_values"]["water_source_type"] == [
        "rainstorm",
        "snowmelt",
        "outburst",
        "spring",
    ]
    gl = get_hazard_data_requirements("lake_outburst")["observation_fields"]
    assert gl["ice_avalanche_into_lake"]["type"] == "class"
    assert gl["ice_avalanche_into_lake"]["allowed"] == ["no", "yes"]
    # 新增观测字段的监测方式声明存在（docx 监测矩阵）
    assert get_hazard_data_requirements("landslide")["observation_fields"]["displacement_mm_day"]["monitor"]
    print("  √ test_registry_class_fields_declared")


@_with_mock_source
def test_capabilities_declaration():
    """能力清单：五灾种全部显式声明 Mock 与缺失能力。"""
    caps = list_hazard_data_capabilities()
    assert len(caps) == 5
    for c in caps:
        assert c["is_mock"] is True
        assert c["missing_capabilities"]
    print("  √ test_capabilities_declaration")


# ============================================================
# 第二层：端到端图测试（data_plan 的 LLM 失败时走菜单默认值兜底，
#          两种情况下断言都必须通过）
# ============================================================


def _run_graph(task, hazard_type):
    from aegis.agents.hazards.data_agent.graph import build_data_agent_graph

    initial_state = {
        "task": task,
        "hazard_type": hazard_type,
        "data_requirement": {},
        "processing_plan": "",
        "raw_data": {},
        "processed_data": {},
        "data_quality": {},
        "missing_data": [],
        "data_sufficiency": {},
        "retry_count": 0,
        "next": "",
        "error_message": "",
        "status": "pending",
    }
    return build_data_agent_graph().invoke(initial_state)


@_with_mock_source
def test_graph_normal_per_hazard():
    """五灾种正常流程：数据可获取、灾种写入输出、Mock 标记存在。"""
    for key in ALL_HAZARDS:
        final = _run_graph(f"获取{key}观测数据", key)
        assert final["status"] in ("success", "partial"), f"{key} 正常流程不应 failed: {final.get('error_message')}"
        assert final["hazard_type"] == key
        pd = final["processed_data"]
        assert pd.get("hazard_type") == key
        assert pd.get("is_mock") is True
        assert pd.get("events"), f"{key} 应有观测记录"
        assert "data_sufficiency" in final
        req = get_hazard_data_requirements(key)
        assert final["data_requirement"]["required_fields"] == req["required_fields"]
    print("  √ test_graph_normal_per_hazard（5 灾种）")


def test_graph_alias_cn():
    """中文别名："泥石流" 与 "debris_flow" 归一化结果一致。"""
    a = _run_graph("获取泥石流观测数据", "泥石流")
    b = _run_graph("获取泥石流观测数据", "debris_flow")
    assert a["hazard_type"] == "debris_flow" == b["hazard_type"]
    print("  √ test_graph_alias_cn")


def test_graph_missing_hazard():
    """缺少灾种 → failed + 明确原因（支持清单）。"""
    final = _run_graph("获取观测数据", "")
    assert final["status"] == "failed"
    assert "landslide" in final["error_message"], "原因应包含支持清单"
    assert final["data_requirement"] == {}
    print("  √ test_graph_missing_hazard")


def test_graph_unknown_hazard():
    """未知灾种 → failed + 明确原因，不调用任何数据源工具。"""
    final = _run_graph("获取观测数据", "火山泥流")
    assert final["status"] == "failed"
    assert "火山泥流" in final["error_message"]
    assert not final["processed_data"].get("events"), "未知灾种不应获取任何数据"
    print("  √ test_graph_unknown_hazard")


# ============================================================
# 运行入口
# ============================================================

if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    print("=" * 60)
    print("Data Agent 测试套件（西藏五类山地地质灾害口径，不含地震）")
    print("=" * 60)

    print("\n[第一层] 注册表与工具测试（不依赖 LLM）")
    test_registry_five_hazards()
    test_registry_normalization()
    test_registry_field_spec_per_hazard()
    test_mock_data_source_contract()
    test_clean_tool_parameterized()
    test_normalize_tool_parameterized()
    test_validate_tool_ranges()
    test_validate_class_field()
    test_validate_expiry()
    test_registry_class_fields_declared()
    test_query_param_model_menu_constraint()
    test_capabilities_declaration()

    print("\n[第二层] 端到端图测试（LLM 失败走兜底，断言两种情况都通过）")
    test_graph_normal_per_hazard()
    test_graph_alias_cn()
    test_graph_missing_hazard()
    test_graph_unknown_hazard()

    print("\n" + "=" * 60)
    print("全部测试通过 ✅")
    print("=" * 60)


class TestHistoryIsContextOnly:
    """历史画像（外部数据集聚合）**不是**本次观测：不进完整度、不撑"数据充足"。

    2026-11-21 复检实测：只有 history_* 观测的区划曾得到 completeness=1.0 /
    sufficient=True——85 个只有历史统计的区划会看起来"数据充足"。历史是先验，
    给 LLM 用；确定性门控只认实时观测与站点画像。
    """

    def test_只有历史观测时完整度为0且不充足(self) -> None:
        from aegis.agents.hazards.data_agent.tools.evidence_quality_tool import evidence_quality_tool

        evidence = {
            "region_code": "540121",
            "observations": [
                {
                    "factor": "history_dominant_hazard",
                    "class_value": "泥石流",
                    "samples": 1,
                    "quality": "site",
                    "observed_at": "2026-11-21T00:00:00Z",
                },
                {
                    "factor": "history_debris_flow_events_10y",
                    "max_value": 39.0,
                    "samples": 1,
                    "quality": "site",
                    "observed_at": "2026-11-21T00:00:00Z",
                },
            ],
        }
        report = evidence_quality_tool(evidence, region_code="540121")
        assert report["completeness_ratio"] == 0.0, "历史统计不能算作本次观测覆盖率"
        assert report["sufficient"] is False, "只有先验不足以支撑研判"

    def test_实时观测与历史并存时只按实时算(self) -> None:
        from aegis.agents.hazards.data_agent.tools.evidence_quality_tool import evidence_quality_tool

        evidence = {
            "region_code": "540121",
            "observations": [
                {"factor": "rainfall_mm_h", "max_value": 55.0, "samples": 3, "quality": "ok", "observed_at": "2026-11-21T00:00:00Z"},
                {
                    "factor": "history_dominant_hazard",
                    "class_value": "泥石流",
                    "samples": 1,
                    "quality": "site",
                    "observed_at": "2026-11-21T00:00:00Z",
                },
            ],
        }
        report = evidence_quality_tool(evidence, region_code="540121")
        assert report["completeness_ratio"] == 0.5, "分母含历史观测，但只有实时观测算可用（1/2）"
        assert report["sufficient"] is True, "有实时观测仍可研判"
