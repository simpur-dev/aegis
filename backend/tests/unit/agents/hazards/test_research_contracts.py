"""交付对象在不完整输入和历史版本下仍给出可解释结果。"""

from dataclasses import replace

import pytest

from aegis.agents.hazards import model_readiness
from aegis.agents.hazards.data_agent.tools.data_clean_tool import data_clean_tool
from aegis.agents.hazards.data_agent.tools.data_validate_tool import data_validate_tool
from aegis.agents.hazards.data_agent.tools.gazetteer import Gazetteer
from aegis.agents.hazards.manager_agent.nodes.result_check_node import result_check_node
from aegis.agents.hazards.manager_agent.report_document import _projection_section
from aegis.agents.hazards.manager_agent.state import AGENT_DATA, ERROR_INVALID_OUTPUT
from aegis.agents.hazards.research_agent import literature


@pytest.mark.parametrize("bad", [None, ["timeout"], "upstream error", 503, {"error": "unavailable"}])
def test_invalid_delivery_is_a_failed_check(bad):
    changes = result_check_node({"current_agent": AGENT_DATA, "data_result": bad})
    assert changes["check_result"]["verdict"] == "failed"
    assert changes["error_history"][-1]["error_type"] == ERROR_INVALID_OUTPUT
    assert AGENT_DATA not in changes["completed_agents"]


def test_quality_receipt_distinguishes_zero_missing_and_duplicate():
    raw = {"events": [{"event_id": "a", "rain": 0}, {"event_id": "a", "rain": 1}, {"event_id": "b", "rain": None}]}
    data = data_clean_tool(raw, ["rain"])
    receipt = data["cleaning_report"]
    assert receipt["duplicates_removed"] == 1
    assert receipt["null_fields_found"] == [{"event_id": "b", "missing_fields": ["rain"]}]
    quality = data_validate_tool(data, ["rain"], {"rain": (0, 100)})
    assert quality["complete_records"] == quality["incomplete_records"] == 1
    assert quality["missing_fields_summary"] == {"rain": 1}
    assert quality["completeness_ratio"] == 0.5


def test_bad_gazetteer_coordinates_do_not_hide_other_matches():
    entries = [{"lat": 31}, {"lat": "nan", "lon": 94}, {"lat": 93, "lon": 32}, {"lat": "30", "lon": "91", "name": "测试点"}]
    gazetteer = Gazetteer.from_payload({"entries": entries})
    assert [(row.name, row.latitude, row.longitude) for row in gazetteer.entries] == [("测试点", 30, 91)]


def test_software_already_verified_without_alternative(monkeypatch):
    profiles = model_readiness.SOFTWARE
    monkeypatch.setitem(profiles, "trigrs", replace(profiles["trigrs"], install_status="installed_and_ran"))
    monkeypatch.delitem(model_readiness.OPEN_SOURCE_SUBSTITUTES, "trigrs", raising=False)
    result = model_readiness.assess_model("trigrs")
    assert result.verdict == model_readiness.VERDICT_RUNNABLE_NOW
    assert result.substitute is None
    assert "替代" not in result.verdict_reason


def test_legacy_cache_keeps_only_usable_metadata(monkeypatch):
    cache = {"records": [None, {"title": "A", "extension": 2}], "notes": [None, "原始注记"], "sources": [None], "queries_tried": "bad"}
    monkeypatch.setattr(literature, "is_enabled", lambda: True)
    monkeypatch.setattr(literature, "_read_cache", lambda *_: cache)
    result = literature.search_literature("history")
    assert result["records"] == [{"title": "A", "extension": 2}]
    assert result["notes"][0] == "原始注记"
    assert result["sources"] == result["queries_tried"] == []
    assert result["scope"] == "reference_only"


def test_projection_handles_both_legacy_and_nested_scenarios():
    rows = [
        {"title": "旧记录", "qualitative": None, "premise": "旧条件"},
        {"qualitative": {"title": "新记录", "premise": "新条件", "missing_data": ["降水"]}},
    ]
    result = _projection_section({"simulation_result": {"simulation_results": rows}}, {}, {})
    assert [(row["title"], row["trigger"]) for row in result["items"]] == [("旧记录", "旧条件"), ("新记录", "新条件")]
    assert result["items"][1]["missing"] == ["降水"]
