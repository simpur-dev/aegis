"""阶段 13 回归：候选定量方法的标定条件审查。

覆盖：
  - 注册表里的每个候选方法都必须有标定条件档案（不得漏审）；
  - 档案里的参数必须有单位/获取渠道；未核验的渠道必须如实标 `verifiable=False`；
  - 审查**不改变**任何方法的标定/验证状态；
  - 可行性排序只按"无野外/室内试验数据能否合法标定"，不为了凑灾种硬选模型。
"""

from __future__ import annotations

from aegis.agents.hazards.calibration_requirements import (
    REQUIREMENTS,
    calibration_review,
    feasibility_ranking,
    requirement_for,
)
from aegis.agents.hazards.risk_agent.calibration_registry import METHODS

HAZARDS = ("landslide", "rockfall", "debris_flow", "avalanche", "lake_outburst")


def test_注册表每个候选方法都有标定条件档案():
    missing = []
    for hazard in HAZARDS:
        for method in METHODS.get(hazard, ()):
            if requirement_for(method.method_id) is None:
                missing.append(f"{hazard}:{method.method_id}")
    assert not missing, f"以下方法没有标定条件审查记录：{missing}"


def test_档案内容齐备且参数带获取渠道():
    for method_id, requirement in REQUIREMENTS.items():
        assert requirement.principle.strip(), method_id
        assert requirement.applicability.strip(), method_id
        assert requirement.required_inputs, method_id
        assert requirement.parameters, method_id
        assert requirement.project_gaps, f"{method_id} 必须写明本项目当前缺什么"
        assert requirement.software_availability.strip(), method_id
        assert requirement.feasibility_note.strip(), method_id
        for parameter in requirement.parameters:
            assert parameter.name.strip(), method_id
            assert parameter.acquisition.strip(), f"{method_id}:{parameter.name} 必须写获取渠道"
            # 没核验到出处就必须如实标未核验，不许既无 URL 又自称已核验
            if not parameter.source_url:
                assert parameter.verifiable is False, f"{method_id}:{parameter.name} 没有出处却标为已核验"


def test_审查不改变方法状态():
    for hazard in HAZARDS:
        review = calibration_review(hazard)
        assert review["reviewed_count"] == len(METHODS.get(hazard, ())), hazard
        for entry in review["methods"]:
            assert entry["calibration_status"] == "not_calibrated"
            assert entry["validation_status"] == "not_validated_in_project"


def test_可行度排序按名次且十个方法目前均不可标定():
    rows = feasibility_ranking()
    assert len(rows) == len(REQUIREMENTS) == 10
    ranks = [row["feasibility_rank"] for row in rows]
    assert ranks == sorted(ranks)
    # 没有野外/室内试验数据时，没有任何一个方法能被合法标定
    assert all(row["feasible_without_field_data"] is False for row in rows)
    # 名次最靠前的必须是本项目数据最贴得上的那类（河谷洪水演进 / 坡面稳定性）
    assert rows[0]["hazard_type"] in ("lake_outburst", "landslide")
    assert all(row["achievable_product"] for row in rows), "每个方法都要写明能诚实交付什么"


def test_未知方法不编造档案():
    assert requirement_for("not_a_method") is None
