"""研究区（青藏高原）的数据条件与结论固化（阶段 17）。

【为什么要有这个模块】
  阶段 16 之前，我们建成的同框数据集全部在欧洲与美国；阶段 17 的调研确认：
  **研究区内五类灾害都没有同框数据**（只有事件正样本，没有"确认未发生"的负样本）。
  这条结论如果不固化，很容易在后续工作中被"模型跑通了"的说法盖过去。

【本模块做什么】
  1. 定义研究区范围（与项目判定西藏的口径一致）；
  2. 统计每个数据集有多少样本落在研究区内；
  3. 给出**研究区是否具备定量建模数据条件**的明确结论与依据；
  4. 给跨区（研究区外）数据集打上"跨区迁移"标记与风险说明。

【红线】
  1. 结论不得为了"让路线看起来可行"而放松；
  2. 跨区数据训练的模型，不得被表述为适用于研究区；
  3. 研究区内的"没有记录"仍然不得当作负样本。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TypedDict


class StudyBounds(TypedDict):
    name: str
    lon_west: float
    lon_east: float
    lat_south: float
    lat_north: float


#: 研究区范围（与 `real_data_source._in_tibet` 同口径）
STUDY_AREA: StudyBounds = {
    "name": "青藏高原",
    "lon_west": 76.0,
    "lon_east": 102.0,
    "lat_south": 26.0,
    "lat_north": 37.0,
}

#: 数据集与调研记录落盘位置（相对后端工作目录）
VALIDATION_DIR = Path("data/validation")
COVERAGE_RECORD = VALIDATION_DIR / "study_area_coverage.json"
RESEARCH_RECORD = VALIDATION_DIR / "study_area_same_frame_research.json"

#: 研究区结论（阶段 17 调研 + 覆盖统计共同支撑）
STUDY_AREA_CONCLUSION = (
    "研究区（青藏高原）目前不具备定量建模的数据条件：五类灾害均无正负样本同框数据，"
    "研究区内只有事件正样本、没有确认未发生的负样本；现有可用的同框数据全部位于阿尔卑斯与美国。"
)

STUDY_AREA_RULE = "不得用研究区外数据训练后直接声称适用于研究区；跨区迁移必须显式声明假设与风险，研究区内的『没有记录』仍不得当作负样本。"

#: 项目规定的五类灾害（阶段 17 用户决定：**不新增灾种**）
PROJECT_HAZARDS = ("landslide", "rockfall", "debris_flow", "avalanche", "lake_outburst")
NEW_HAZARD_TYPES_ALLOWED = False
NEW_HAZARD_TYPES_NOTE = (
    "灾种固定为五类（滑坡/崩塌危岩/泥石流/冰岩雪崩/冰湖溃决），这是项目规定；研究区内的其他灾种（如热融滑塌）**不纳入**本项目范围。"
)

#: 研究区外数据的用法（阶段 17 用户决定：**可以作参考**）
CROSS_REGION_REFERENCE_ALLOWED = True
CROSS_REGION_POLICY = (
    "研究区外的数据**可以作为参考**使用；使用时的任何产物都必须标注为『跨区参考』，"
    "写明迁移假设与风险，并且**不得**被表述为研究区的结论或研究区的定量依据。"
)

TRANSFER_RISK_NOTE = (
    "跨区迁移风险：该数据集位于研究区之外，其地形、气候与孕灾条件与青藏高原不同；用它训练或标定的模型不得被表述为适用于研究区。"
)


def project_scope() -> dict:
    """项目范围与数据使用政策（灾种固定五类；研究区外数据可作参考）。"""
    return {
        "project_hazards": list(PROJECT_HAZARDS),
        "new_hazard_types_allowed": NEW_HAZARD_TYPES_ALLOWED,
        "new_hazard_types_note": NEW_HAZARD_TYPES_NOTE,
        "cross_region_reference_allowed": CROSS_REGION_REFERENCE_ALLOWED,
        "cross_region_policy": CROSS_REGION_POLICY,
        "study_area": STUDY_AREA,
    }


def in_study_area(latitude, longitude) -> bool:
    try:
        return (
            STUDY_AREA["lon_west"] <= float(longitude) <= STUDY_AREA["lon_east"]
            and STUDY_AREA["lat_south"] <= float(latitude) <= STUDY_AREA["lat_north"]
        )
    except (TypeError, ValueError):
        return False


def _load_json(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def sample_in_study_area(sample: dict) -> bool:
    """一个样本是否落在研究区内（目录事件看经纬度，同框样本看空间范围）。"""
    extent = sample.get("spatial_extent") or {}
    latitude = sample.get("latitude", extent.get("latitude"))
    longitude = sample.get("longitude", extent.get("longitude"))
    return in_study_area(latitude, longitude)


def dataset_coverage(dataset: dict) -> dict:
    """统计一个数据集里有多少样本落在研究区内。"""
    positives = dataset.get("samples") or []
    negatives = dataset.get("negatives") or []
    return {
        "positives": len(positives),
        "negatives": len(negatives),
        "positives_in_study_area": sum(1 for item in positives if sample_in_study_area(item)),
        "negatives_in_study_area": sum(1 for item in negatives if sample_in_study_area(item)),
    }


def study_area_readiness() -> dict:
    """研究区是否具备定量建模的数据条件（结论 + 依据）。"""
    coverage = _load_json(COVERAGE_RECORD) or {}
    research = _load_json(RESEARCH_RECORD) or {}

    catalog = coverage.get("catalog_datasets") or {}
    same_frame = coverage.get("same_frame_datasets") or {}

    positives_in_area = sum(int(row.get("usable_in_tibet_box") or 0) for row in catalog.values())
    negatives_in_area = sum(int(row.get("negatives_in_tibet_box") or 0) for row in catalog.values())
    same_frame_positives_in_area = sum(int(row.get("positives_in_tibet_box") or 0) for row in same_frame.values())
    same_frame_negatives_in_area = sum(int(row.get("negatives_in_tibet_box") or 0) for row in same_frame.values())

    return {
        "study_area": STUDY_AREA,
        "event_positives_in_study_area": positives_in_area,
        "negatives_in_study_area": negatives_in_area,
        "same_frame_positives_in_study_area": same_frame_positives_in_area,
        "same_frame_negatives_in_study_area": same_frame_negatives_in_area,
        "quantitative_data_conditions_met": False,
        "conclusion": STUDY_AREA_CONCLUSION,
        "rule": STUDY_AREA_RULE,
        "cross_region_reference_allowed": CROSS_REGION_REFERENCE_ALLOWED,
        "cross_region_policy": CROSS_REGION_POLICY,
        "new_hazard_types_allowed": NEW_HAZARD_TYPES_ALLOWED,
        "evidence": {
            "coverage_record": str(COVERAGE_RECORD),
            "research_record": str(RESEARCH_RECORD),
            "coverage_loaded": bool(coverage),
            "research_loaded": bool(research),
            "research_verdict": research.get("verdict"),
        },
        "blockers": [
            "研究区内五类灾害均无同框数据（同一观测系统同时记录发生与未发生）",
            "研究区内只有事件正样本，负样本为 0",
            "研究区内编目普遍不发布逐年观测覆盖掩码，『没画多边形』无法区分『没发生』与『没拍到』",
        ],
        "note": "本结论描述的是**数据条件**，不评价模型本身；数据条件不成立时不得输出研究区定量结论。",
    }


def mark_transfer_risk(dataset: dict) -> dict:
    """给研究区外的数据集打上跨区标记（同框数据集落盘时用）。"""
    coverage = dataset_coverage(dataset)
    inside = coverage["positives_in_study_area"] + coverage["negatives_in_study_area"]
    total = coverage["positives"] + coverage["negatives"]
    dataset.setdefault("summary", {})
    dataset["summary"]["study_area"] = STUDY_AREA["name"]
    dataset["summary"]["study_area_coverage"] = coverage
    dataset["summary"]["study_area_match"] = bool(total and inside == total)
    dataset["summary"]["transfer_risk_note"] = "" if dataset["summary"]["study_area_match"] else TRANSFER_RISK_NOTE
    return dataset


__all__ = [
    "COVERAGE_RECORD",
    "CROSS_REGION_POLICY",
    "CROSS_REGION_REFERENCE_ALLOWED",
    "NEW_HAZARD_TYPES_ALLOWED",
    "NEW_HAZARD_TYPES_NOTE",
    "PROJECT_HAZARDS",
    "RESEARCH_RECORD",
    "STUDY_AREA",
    "STUDY_AREA_CONCLUSION",
    "STUDY_AREA_RULE",
    "TRANSFER_RISK_NOTE",
    "dataset_coverage",
    "in_study_area",
    "mark_transfer_risk",
    "project_scope",
    "sample_in_study_area",
    "study_area_readiness",
]
