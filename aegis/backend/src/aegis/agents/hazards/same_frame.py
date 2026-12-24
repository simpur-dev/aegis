"""正负样本**同框**数据集（阶段 14）。

【为什么需要它】
  阶段 13 接入的负样本（达沃斯雪崩、Brienz 落石）与正样本（NASA GLC 全球事件目录）
  在单位、观测系统和空间范围上都对不上——"区域—日未记录到"与"全球点位事件"不是一回事。
  本模块用**同一套监测系统**同时产出正样本与负样本：

    · Brienz/Brinzauls 多普勒雷达：有落石的日子 = 正样本，零检出的日子 = 负样本；
    · SLF 达沃斯逐日雪崩活动：有雪崩活动的日子 = 正样本，零活动的日子 = 负样本。

  两类的空间单位、时间窗口粒度、观测系统完全一致——这才是"同框"。

【红线】
  1. 正样本同样只取**该监测系统自己记录到**的事件，不混入别的目录；
  2. 零活动日的语义照旧写明"未记录到 ≠ 确认未发生"；
  3. 区域级样本没有点位坐标，**不做点值协变量匹配**（降雨/地形），相关准入项标为无法评估，
     不用区域中心点冒充点位去凑匹配率；
  4. 本数据集不因为"同框"就获得任何模型准入——方法仍需标定与独立验证。
"""

from __future__ import annotations

from datetime import UTC, datetime

from aegis.agents.hazards.negative_ingest import (
    BRIENZ_DOI,
    BRIENZ_REGION_AREA_KM2,
    BRIENZ_REGION_ID,
    BRIENZ_SOURCE_ID,
    DAVOS_DOI,
    DAVOS_REGION_AREA_KM2,
    DAVOS_REGION_ID,
    DAVOS_SOURCE_ID,
    _is_zero,
    parse_brienz_daily,
    parse_brienz_spatial,
    parse_davos_rows,
)
from aegis.agents.hazards.negative_samples import (
    EVIDENCE_CONFIRMED,
    build_negative_samples,
    unit_consistency,
)

BRIENZ_SYSTEM = "Brienz-Doppler-radar"
DAVOS_SYSTEM = "SLF-Davos-observer-network"


def _region_sample(
    *,
    sample_id: str,
    hazard_type: str,
    label: str,
    day: str,
    source_id: str,
    doi: str,
    region_id: str,
    area_km2: float,
    sample_unit: str,
    observation_system: str,
    observation_basis: str,
    semantics: str,
    extra: dict | None = None,
) -> dict:
    return {
        "sample_id": sample_id,
        "hazard_type": hazard_type,
        "label": label,
        "time": f"{day}T00:00:00",
        "time_start": f"{day}T00:00:00",
        "time_end": f"{day}T23:59:59",
        "sample_unit": sample_unit,
        "time_window_granularity": "day",
        "observation_system": observation_system,
        "spatial_extent": {
            "kind": "observation_region",
            "region_id": region_id,
            "area_km2": area_km2,
            "area_is_approximate": True,
        },
        "spatial_extent_kind": "observation_region",
        "spatial_cell": f"region:{region_id}",
        "source_id": source_id,
        "source_name": observation_system,
        "source_link": f"https://doi.org/{doi}",
        "observation_record_ref": f"doi:{doi}#{day}",
        "observation_basis": observation_basis,
        "semantics": semantics,
        "evidence_class": EVIDENCE_CONFIRMED,
        "confidence": "medium",
        # 区域级样本没有点位坐标：协变量匹配不适用（见模块红线 3）
        "quality": {
            "has_time": True,
            "has_coords": False,
            "region_level": True,
            "time_precision": "date_only",
            "event_timezone": "unknown",
            "covariate_reliability": "unknown",
            "point_match_error_km": None,
            "point_matchable": False,
        },
        "covariates": {},
        "match": {"rainfall": "not_applicable_region_level", "terrain": "not_applicable_region_level"},
        **(extra or {}),
    }


#: 逐日表与空间表**逐日完全一致**的窗口（阶段 14 核验：2018-01-01→2021-12-30 共 1440 天零差异；
#: 2021-12-31 之后两份文件有 255 天对不上，其中 16 天逐日表为 0 而空间表有事件）。
BRIENZ_VERIFIED_WINDOW = ("2018-01-01", "2021-12-30")


def build_brienz_same_frame(
    daily_path,
    spatial_path=None,
    *,
    max_days: int | None = None,
    window: tuple[str, str] | None = BRIENZ_VERIFIED_WINDOW,
    cross_check: bool = True,
) -> dict:
    """Brienz 雷达：有落石的日子做正样本，零检出的日子做负样本（同一系统、同一单位）。

    【两种口径，必须分清】
    - `cross_check=True`（默认）：用空间表（释放点）逐日交叉核对，只取两份文件完全一致的窗口
      （2018-01-01→2021-12-30，约 4 年）。负样本经过独立核对，但时间跨度不足 5 年。
    - `cross_check=False`：**整坡逐日口径**——只用逐日文件本身（同一雷达、同一空间单位
      "整个坡面·日"、同一时间粒度），覆盖 2018-01-01→2022-12-31 整 5 年。
      代价是负样本**没有**释放点层面的独立核对，且该数据集**没有发布停机掩码**
      （零检出日无法排除雷达停机）。

    两种口径都是同框（同一观测系统、同一空间单位、同一时间粒度），差别只在交叉核对的强度；
    选哪一种必须在报告里写明，不得混用。
    """
    daily_rows = parse_brienz_daily(daily_path)
    spatial_rows = parse_brienz_spatial(spatial_path) if (spatial_path and cross_check) else []
    spatial_dates: set[str] = set()
    for row in spatial_rows:
        stamp = str(row.get("timestamp") or "").strip()
        if len(stamp) >= 10:
            spatial_dates.add(stamp[:10])
    if not cross_check:
        window = None

    positives: list[dict] = []
    negative_candidates: list[dict] = []
    conflicts: list[dict] = []
    seen_days: dict[str, float] = {}
    outside_window = 0

    for row in daily_rows:
        raw_stamp = str(row.get("date") or "").strip()
        day = raw_stamp[:10]
        if not day:
            continue
        if window and not (window[0] <= day <= window[1]):
            outside_window += 1
            continue
        try:
            count = float(str(row.get("rockfall") or "").strip())
        except (TypeError, ValueError):
            continue
        if day in seen_days:
            # 同一天出现多行：计数不一致就整日作废（不猜哪一行对）
            if seen_days[day] != count:
                conflicts.append(
                    {"date": day, "reason": f"同一天出现多行且计数不一致（{seen_days[day]} vs {count}）"}
                )
            continue
        seen_days[day] = count
        # 逐日文件后半段是无时区时间戳（阶段 15 核验：2022-10-07 起 86 行为 naive），
        # 不能默认当 UTC
        timezone = "UTC+00:00" if "+" in raw_stamp or raw_stamp.endswith("Z") else "unknown"

        if count > 0:
            positives.append(
                _region_sample(
                    sample_id=f"brienz:{day}",
                    hazard_type="rockfall",
                    label="event",
                    day=day,
                    source_id=BRIENZ_SOURCE_ID,
                    doi=BRIENZ_DOI,
                    region_id=BRIENZ_REGION_ID,
                    area_km2=BRIENZ_REGION_AREA_KM2,
                    sample_unit="site_day",
                    observation_system=BRIENZ_SYSTEM,
                    observation_basis=f"Brienz/Brinzauls 多普勒雷达当日检出落石事件 {int(count)} 次",
                    semantics="正样本=同一雷达系统当日确实检出落石；与零检出日互为对照",
                    extra={
                        "event_count": int(count),
                        "cross_checked_with_spatial": day in spatial_dates,
                        "timestamp_timezone": timezone,
                    },
                )
            )
        else:
            if day in spatial_dates:
                conflicts.append({"date": day, "reason": "逐日表为 0，但空间表当天有正常事件"})
                continue
            negative_candidates.append(
                _region_sample(
                    sample_id=f"brienz-neg:{day}",
                    hazard_type="rockfall",
                    label="non_event",
                    day=day,
                    source_id=BRIENZ_SOURCE_ID,
                    doi=BRIENZ_DOI,
                    region_id=BRIENZ_REGION_ID,
                    area_km2=BRIENZ_REGION_AREA_KM2,
                    sample_unit="site_day",
                    observation_system=BRIENZ_SYSTEM,
                    observation_basis="Brienz/Brinzauls 多普勒雷达当日检出落石事件数为 0",
                    semantics="『未检出』不等于『确认未发生』：雷达只能检出米/秒量级速度的运动，"
                    "最小可检体积随距离增大（100 m 内约 0.1 m³、1 km 处约 1 m³）；"
                    "该数据集**没有发布停机掩码**，零检出日无法排除雷达停机",
                    extra={
                        "event_count": 0,
                        "cross_checked_with_spatial": day in spatial_dates,
                        "timestamp_timezone": timezone,
                    },
                )
            )
        if max_days is not None and len(positives) + len(negative_candidates) >= max_days:
            break

    negatives = build_negative_samples("rockfall", negative_candidates)
    return {
        "hazard_type": "rockfall",
        "dataset_kind": "same_frame_monitoring",
        "source_id": BRIENZ_SOURCE_ID,
        "observation_system": BRIENZ_SYSTEM,
        "region_id": BRIENZ_REGION_ID,
        "frame_variant": "site_day_with_spatial_crosscheck" if cross_check else "site_day_daily_file_only",
        "verified_window": list(window) if window else None,
        "rows_outside_window": outside_window,
        "spatial_cross_check": cross_check,
        "outage_mask_available": False,
        "positives": positives,
        "negatives": negatives["admitted"],
        "rejected_negatives": negatives["rejected"],
        "cross_file_conflicts": conflicts,
    }


#: 达沃斯表里除日期/年份/危险等级外的所有列都是活动量；"零活动日"必须**每一列都为 0**，
#: 否则就是自相矛盾行（阶段 14 核验：2018-12-13 的 AAI_all=0 但 NATURAL.SIZE_1234=1）。
_DAVOS_NON_ACTIVITY_COLUMNS = ("date", "year", "max.danger.corr")


def _davos_row_is_all_zero(row: dict) -> bool:
    for key, value in row.items():
        if key in _DAVOS_NON_ACTIVITY_COLUMNS:
            continue
        if not _is_zero(value):
            return False
    return True


def build_davos_same_frame(csv_path, *, observations_path=None, max_days: int | None = None) -> dict:
    """达沃斯逐日雪崩活动：有雪崩活动的日子做正样本，零活动的日子做负样本。

    【三条自审规则】
    1. 逐日表里"总量为 0 但分项非 0"的行**自相矛盾**，整行剔除；
    2. 若提供 `data_set_1`（逐条雪崩记录），逐日表说 0 但当天有记录的日期**剔除**
       （阶段 14 核验出 2005-12-16 就是这种假零日）；
    3. 危险等级 `max.danger.corr` 是**用 AAI 修正过的**（论文自述 57 天 3→4、12 天 2→4），
       属于目标泄漏，**不写进样本**。
    """
    rows = parse_davos_rows(csv_path)
    positives: list[dict] = []
    negative_candidates: list[dict] = []
    contradictions: list[dict] = []

    observed_dates: set[str] = set()
    if observations_path:
        import csv as _csv

        with open(observations_path, encoding="utf-8-sig", newline="") as handle:
            for record in _csv.DictReader(handle, delimiter=";"):
                stamp = str(record.get("date_release") or "").strip()[:10]
                if stamp:
                    observed_dates.add(stamp)

    for row in rows:
        day = str(row.get("date") or "").strip()[:10]
        if not day:
            continue
        zero = all(_is_zero(row.get(column)) for column in ("AAI_all", "SIZE_1234"))
        if zero and not _davos_row_is_all_zero(row):
            contradictions.append({"date": day, "reason": "总量为 0 但分项非 0（自相矛盾）"})
            continue
        if zero and day in observed_dates:
            contradictions.append({"date": day, "reason": "逐日表为 0，但逐条记录表当天有雪崩记录"})
            continue
        if zero:
            negative_candidates.append(
                _region_sample(
                    sample_id=f"davos-neg:{day}",
                    hazard_type="avalanche",
                    label="non_event",
                    day=day,
                    source_id=DAVOS_SOURCE_ID,
                    doi=DAVOS_DOI,
                    region_id=DAVOS_REGION_ID,
                    area_km2=DAVOS_REGION_AREA_KM2,
                    sample_unit="region_day",
                    observation_system=DAVOS_SYSTEM,
                    observation_basis="SLF 与滑雪场人员逐日记录；该日 AAI_all=0 且 SIZE_1234=0",
                    semantics="『未记录到雪崩』不等于『确认未发生』：作者自述小规模雪崩可能漏报、"
                    "偏远地区观测一致性较差、逐日计数应视为下限",
                )
            )
        else:
            positives.append(
                _region_sample(
                    sample_id=f"davos:{day}",
                    hazard_type="avalanche",
                    label="event",
                    day=day,
                    source_id=DAVOS_SOURCE_ID,
                    doi=DAVOS_DOI,
                    region_id=DAVOS_REGION_ID,
                    area_km2=DAVOS_REGION_AREA_KM2,
                    sample_unit="region_day",
                    observation_system=DAVOS_SYSTEM,
                    observation_basis="SLF 与滑雪场人员逐日记录；该日记录到雪崩活动（AAI_all>0 或 SIZE_1234>0）",
                    semantics="正样本=同一观测网当日记录到雪崩活动；与零活动日互为对照",
                    extra={
                        "aai_all": row.get("AAI_all"),
                        "size_1234": row.get("SIZE_1234"),
                        # 危险等级不写进来：它按 AAI 修正过，属于目标泄漏
                    },
                )
            )
        if max_days is not None and len(positives) + len(negative_candidates) >= max_days:
            break

    negatives = build_negative_samples("avalanche", negative_candidates)
    return {
        "hazard_type": "avalanche",
        "dataset_kind": "same_frame_monitoring",
        "source_id": DAVOS_SOURCE_ID,
        "observation_system": DAVOS_SYSTEM,
        "region_id": DAVOS_REGION_ID,
        "positives": positives,
        "negatives": negatives["admitted"],
        "rejected_negatives": negatives["rejected"],
        "cross_file_conflicts": contradictions,
        "leakage_note": "危险等级 max.danger.corr 由 AAI 修正得到，不得作为特征使用",
    }


def formal_use_status(source_id: str) -> dict:
    """该数据集来源是否可用于**正式发布 / 正式训练**（许可闸门）。

    阶段 16 用户决定：许可未确认的来源不得作为正式发布或正式训练数据集。
    """
    from aegis.agents.hazards.negative_samples import source_by_id

    source = source_by_id(source_id)
    if source is None:
        return {
            "source_id": source_id,
            "formal_use_allowed": False,
            "reason": "来源未登记，许可无从确认",
        }
    return {
        "source_id": source_id,
        "formal_use_allowed": bool(source.formal_use_allowed),
        "reason": source.formal_use_block_reason,
        "license": source.license,
    }


def assert_formal_use_allowed(source_id: str) -> None:
    """正式发布/训练前的硬闸门：许可未确认就抛错，不让流程悄悄继续。"""
    status = formal_use_status(source_id)
    if not status["formal_use_allowed"]:
        raise PermissionError(
            f"来源 {source_id} 许可未确认，不得用于正式发布或正式训练：{status['reason']}"
        )


def same_frame_dataset(frame: dict) -> dict:
    """把同框正/负样本整理成与验证数据集同构的字典（可交给 split/evaluate 使用）。"""
    from aegis.agents.hazards.validation_dataset import (
        evaluate_admission,
        negative_frame_overlap,
        split_negative_samples,
        split_samples,
    )

    from aegis.agents.hazards.validation_dataset import elapsed_years

    positives = frame["positives"]
    negatives = frame["negatives"]
    years = sorted({str(item.get("time") or "")[:4] for item in positives if str(item.get("time") or "")[:4].isdigit()})
    time_span, span_start, span_end = elapsed_years(positives)

    # 区域级（无点位坐标）还是点位级：决定能不能做点值协变量匹配与空间清洗
    region_level = bool(positives) and all(not item["quality"].get("has_coords") for item in positives)
    source_rainfall = [item for item in positives if (item.get("match") or {}).get("rainfall") == "from_source_table"]

    def _count_reliability(tier: str) -> int:
        return sum(1 for item in positives if item["quality"].get("covariate_reliability") == tier)

    dataset = {
        "hazard_type": frame["hazard_type"],
        "scope": "monitoring_site",
        "dataset_kind": frame["dataset_kind"],
        "source": frame["observation_system"],
        "source_id": frame["source_id"],
        "region_id": frame["region_id"],
        "frame_variant": frame.get("frame_variant"),
        "spatial_cross_check": frame.get("spatial_cross_check"),
        "outage_mask_available": frame.get("outage_mask_available"),
        "frame_caveats": frame.get("frame_caveats") or [],
        "built_at": datetime.now(UTC).isoformat(),
        "samples": positives,
        "negatives": negatives,
        "summary": {
            "event_samples": len(positives),
            "usable_samples": len(positives),
            "time_span_years": float(time_span),
            "time_span_start": span_start,
            "time_span_end": span_end,
            "time_span_definition": "最早样本到最晚样本的实际间隔（天 / 365.25）",
            "year_range": [int(years[0]), int(years[-1])] if years else [],
            "region_level": region_level,
            "covariate_enrichment_applicable": not region_level,
            "covariate_enrichment_note": (
                "区域级样本没有点位坐标，不做点值降雨/地形匹配（不拿区域中心点冒充点位）"
                if region_level
                else "点位级样本：降雨协变量来自源表（同一场暴雨的雨量计记录），不重复联网匹配"
            ),
            # 源表自带降雨的样本：匹配率按"源表有多少行带降雨"计，可信匹配按雨量计距离 ≤10 km 计
            "rainfall_attempted": len(source_rainfall),
            "rainfall_matched": len(source_rainfall),
            "rainfall_matched_reliable": sum(
                1
                for item in source_rainfall
                if item["quality"].get("covariate_reliability") in ("high", "medium")
            ),
            "point_matchable_samples": sum(1 for item in positives if item["quality"].get("point_matchable")),
            "point_match_unknown_samples": sum(
                1 for item in positives if item["quality"].get("point_match_error_km") is None
            ),
            "reliability_high_samples": _count_reliability("high"),
            "reliability_medium_samples": _count_reliability("medium"),
            "reliability_low_samples": _count_reliability("low"),
            "reliability_unknown_samples": _count_reliability("unknown"),
            "negatives_available": bool(negatives),
            "admitted_negative_samples": len(negatives),
            "negatives_reason": (
                f"同一监测系统（{frame['observation_system']}）产出的未发生记录 {len(negatives)} 条"
                if negatives
                else "没有通过校验的负样本"
            ),
            "frame_variant": frame.get("frame_variant"),
            "spatial_cross_check": frame.get("spatial_cross_check"),
            "outage_mask_available": frame.get("outage_mask_available"),
            "frame_caveats": frame.get("frame_caveats") or [],
            "formal_use": formal_use_status(frame["source_id"]),
            "unit_consistency": unit_consistency(positives, negatives),
            "negative_split": split_negative_samples(negatives),
            "negative_frame_overlap": negative_frame_overlap({"samples": positives}, negatives),
            "negative_event_conflicts": len(frame.get("cross_file_conflicts") or []),
        },
    }
    split_samples(dataset, key="split")
    dataset["admission"] = evaluate_admission(dataset)
    # 阶段 17：研究区覆盖与跨区迁移标记（数据集达标 ≠ 适用于研究区）
    from aegis.agents.hazards.study_area import mark_transfer_risk

    mark_transfer_risk(dataset)
    return dataset


__all__ = [
    "BRIENZ_SYSTEM",
    "DAVOS_SYSTEM",
    "build_brienz_same_frame",
    "build_davos_same_frame",
    "assert_formal_use_allowed",
    "formal_use_status",
    "load_same_frame_evidence",
    "same_frame_dataset",
    "save_same_frame_dataset",
]


def _same_frame_dir():
    import os
    from pathlib import Path

    return Path((os.environ.get("AEGIS_VALIDATION_DATA_DIR") or "data/validation").strip())


def save_same_frame_dataset(dataset: dict) -> str:
    """落盘同框数据集 + 摘要（文件名与目录数据集区分开，避免互相覆盖）。"""
    import json

    directory = _same_frame_dir()
    directory.mkdir(parents=True, exist_ok=True)
    hazard = dataset["hazard_type"]
    variant = str(dataset.get("frame_variant") or "").strip()
    stem = f"{hazard}_same_frame" + (f"_{variant}" if variant else "")
    full = directory / f"{stem}_dataset.json"
    summary = directory / f"{stem}_summary.json"
    full.write_text(json.dumps(dataset, ensure_ascii=False, indent=2), encoding="utf-8")
    summary.write_text(
        json.dumps(
            {
                "hazard_type": hazard,
                "dataset_kind": dataset.get("dataset_kind"),
                "frame_variant": dataset.get("frame_variant"),
                "formal_use": (dataset.get("summary") or {}).get("formal_use"),
                "source": dataset.get("source"),
                "region_id": dataset.get("region_id"),
                "built_at": dataset.get("built_at"),
                "summary": dataset.get("summary") or {},
                "threshold_policy": "准入门槛在评估前声明；不达标的灾种保持未准入，"
                "不得为了让它通过而下调门槛或混合不同统计口径的数据",
                "split": {
                    "strategy": (dataset.get("split") or {}).get("strategy"),
                    "train_count": len((dataset.get("split") or {}).get("train") or []),
                    "validation_count": len((dataset.get("split") or {}).get("validation") or []),
                    "test_count": len((dataset.get("split") or {}).get("test") or []),
                },
                "admission": dataset.get("admission"),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return str(full)


def load_same_frame_evidence(hazard_type: str) -> dict | None:
    """读取该灾种**最新**的一份同框证据摘要（同一灾种可能有多个口径变体）。

    落盘文件名带口径后缀（如 `_site_day_daily_file_only`），这里按修改时间取最新的一份，
    并把来源文件名写进返回值，免得看错口径。
    """
    import json

    directory = _same_frame_dir()
    if not directory.exists():
        return None
    candidates = sorted(
        directory.glob(f"{hazard_type}_same_frame*_summary.json"),
        key=lambda item: item.stat().st_mtime,
    )
    for path in reversed(candidates):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(payload, dict):
            payload["_source_file"] = path.name
            return payload
    return None
