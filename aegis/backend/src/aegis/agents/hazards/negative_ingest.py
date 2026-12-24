"""负样本接入（阶段 13）。

【只接入什么】
  截至 2026-12-21 的调研结论：五类灾害里**同时满足**「有同期观测记录 + 明确监测范围与时段 +
  明确记录未发生 + 许可已核验 + 本机可下载」的来源只有一个——
  **SLF 达沃斯逐日雪崩活动数据**（EnviDat，ODbL + DbCL）。

【为什么其他来源没接】
  · Illgraben 降雨事件表：确认未触发，但没有日期也没有坐标 → 落不到本项目的样本结构上；
  · Piton de la Fournaise 落石目录：零检出日必须先剔除喷发期，本项目没有喷发期掩码；
  · NWS APRFC 冰湖观测：许可未核验，且样本量只有个位数；
  · USGS 火后泥石流清单 / Two Towers 滑坡 / HMAGLOFDB：本环境访问 ScienceBase、Zenodo 返回 403；
  · DesignSafe 阿拉巴马测斜仪：文件清单在认证之后，未能枚举；
  · 其余来源是 no_record_only 或 undeterminable，按口径不得产出负样本。

【红线】
  1. 只把**枚举在表内**的零活动日当负样本；缺失的日期不是负样本。
  2. 每条样本写明语义：这是"观测网未记录到雪崩"，**不是**"确认没有发生任何雪崩"。
  3. 负样本单位是"区域—日"，不是点位样本，不能与点值协变量配对。
"""

from __future__ import annotations

import csv
import json
import logging
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from aegis.agents.hazards.negative_samples import (
    EVIDENCE_CONFIRMED,
    build_negative_samples,
    negative_sample_path,
)

log = logging.getLogger("aegis.agents.hazards.negative_ingest")

ENVIDAT_PACKAGE_API = "https://www.envidat.ch/api/3/action/package_show?id={package_id}"
DAVOS_PACKAGE_ID = "snow-avalanche-data-davos"
DAVOS_RESOURCE_NAME = "data_set_2_danger_avalanches.csv"
DAVOS_SOURCE_ID = "slf_davos_daily"
DAVOS_DOI = "10.16904/ENVIDAT.134"
USER_AGENT = "aegis-negative-ingest/1.0"

#: 达沃斯观测区面积（论文口径"约 300 km²"）——是近似值，样本里如实标注
DAVOS_REGION_ID = "SLF-Davos"
DAVOS_REGION_AREA_KM2 = 300.0

#: 区域中心点（近似，仅用于"负样本与事件目录是否矛盾"的一致性核对，不用于定位样本）
REGION_CENTERS: dict[str, tuple[float, float]] = {
    DAVOS_REGION_ID: (46.80, 9.83),
    "Brienz-Brinzauls-radar": (46.676, 9.593),
}

# ---------------------------------------------------------------- 落石：Brienz 多普勒雷达
BRIENZ_SOURCE_ID = "brienz_doppler_radar"
BRIENZ_DOI = "10.3929/ethz-b-000605062"
BRIENZ_REGION_ID = "Brienz-Brinzauls-radar"
#: 论文原文："The monitored area covers about 0.5 km², with a maximum distance of approximately 1 km."
BRIENZ_REGION_AREA_KM2 = 0.5

#: 零活动判据：雪崩活动指数与各规模计数同时为 0
_ZERO_COLUMNS = ("AAI_all", "SIZE_1234")


def fetch_davos_csv(dest_dir: str | Path) -> Path:
    """经 EnviDat CKAN API 取资源直链并下载（无需登录）。"""
    destination = Path(dest_dir)
    destination.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(
        ENVIDAT_PACKAGE_API.format(package_id=DAVOS_PACKAGE_ID), headers={"User-Agent": USER_AGENT}
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        package = json.loads(response.read().decode("utf-8"))["result"]

    url = ""
    for resource in package.get("resources") or []:
        if str(resource.get("name") or "").strip() == DAVOS_RESOURCE_NAME or DAVOS_RESOURCE_NAME in str(
            resource.get("url") or ""
        ):
            url = str(resource.get("url") or "")
            break
    if not url:
        raise RuntimeError(f"EnviDat 包 {DAVOS_PACKAGE_ID} 里找不到资源 {DAVOS_RESOURCE_NAME}")

    target = destination / DAVOS_RESOURCE_NAME
    with urllib.request.urlopen(
        urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=180
    ) as response:
        target.write_bytes(response.read())
    return target


def parse_davos_rows(path: str | Path) -> list[dict]:
    """读取分号分隔的达沃斯雪崩活动表。"""
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle, delimiter=";"))


def _is_zero(value) -> bool:
    try:
        return float(str(value).strip()) == 0.0
    except (TypeError, ValueError):
        return False


def build_davos_negatives(rows, *, max_rows: int | None = None) -> list[dict]:
    """把零活动日转成候选负样本（尚未校验，校验在 `build_negative_samples` 里做）。"""
    samples: list[dict] = []
    for row in rows:
        date = str(row.get("date") or "").strip()
        if not date:
            continue
        if not all(_is_zero(row.get(column)) for column in _ZERO_COLUMNS):
            continue
        samples.append(
            {
                "source_id": DAVOS_SOURCE_ID,
                "hazard_type": "avalanche",
                "sample_unit": "region_day",
                "time_window_granularity": "day",
                "observation_system": "SLF-Davos-observer-network",
                "time_start": f"{date}T00:00:00",
                "time_end": f"{date}T23:59:59",
                "timezone": "unknown",
                "spatial_extent": {
                    "kind": "observation_region",
                    "region_id": DAVOS_REGION_ID,
                    "area_km2": DAVOS_REGION_AREA_KM2,
                    "area_is_approximate": True,
                },
                "observation_basis": "SLF 与滑雪场人员逐日记录；该日雪崩活动指数 AAI_all=0 且各规模计数 SIZE_1234=0，"
                "即观测网未记录到任何雪崩",
                "observation_record_ref": f"doi:{DAVOS_DOI}#{date}",
                "confidence": "medium",
                "evidence_class": EVIDENCE_CONFIRMED,
                "danger_level": str(row.get("max.danger.corr") or "").strip(),
                "semantics": "『未记录到雪崩』不等于『确认未发生』：作者自述小规模雪崩可能漏报、"
                "偏远地区观测一致性较差、逐日计数应视为下限",
            }
        )
        if max_rows is not None and len(samples) >= max_rows:
            break
    return samples


def ingest_davos(csv_path: str | Path, *, max_rows: int | None = None, save: bool = True) -> dict:
    """读表 → 造候选 → 逐条校验 → （可选）落盘。返回统计与被拒明细。"""
    rows = parse_davos_rows(csv_path)
    candidates = build_davos_negatives(rows, max_rows=max_rows)
    result = build_negative_samples("avalanche", candidates)

    if save and result["admitted"]:
        path = negative_sample_path("avalanche")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "hazard_type": "avalanche",
                    "source_id": DAVOS_SOURCE_ID,
                    "source_csv": str(csv_path),
                    "generated_at": datetime.now(UTC).isoformat(),
                    "count": result["admitted_count"],
                    "samples": result["admitted"],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        result["saved_to"] = str(path)

    result.update(
        {
            "source_id": DAVOS_SOURCE_ID,
            "rows_in_file": len(rows),
            "candidate_count": len(candidates),
        }
    )
    return result


__all__ = [
    "BRIENZ_DOI",
    "BRIENZ_VERIFIED_WINDOW",
    "BRIENZ_REGION_ID",
    "BRIENZ_SOURCE_ID",
    "DAVOS_DOI",
    "REGION_CENTERS",
    "DAVOS_PACKAGE_ID",
    "DAVOS_RESOURCE_NAME",
    "DAVOS_SOURCE_ID",
    "BRIENZ_BITSTREAMS",
    "build_brienz_negatives",
    "fetch_brienz_csv",
    "build_davos_negatives",
    "fetch_davos_csv",
    "ingest_brienz",
    "ingest_davos",
    "parse_brienz_daily",
    "parse_brienz_spatial",
    "parse_davos_rows",
]


def parse_brienz_daily(path: str | Path) -> list[dict]:
    """读取 `daily_rockfall.csv`（列：`date;rockfall`）。"""
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle, delimiter=";"))


def parse_brienz_spatial(path: str | Path) -> list[dict]:
    """读取 `spatial_rockfall_dataset.csv`（列：`timestamp;cat;GIS_class;lat;lon`）。"""
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle, delimiter=";"))


def _is_normal_event(row: dict) -> bool:
    """空间表里的"正常事件"：README 定义 cat=True 且 GIS_class=1。"""
    return str(row.get("cat") or "").strip().lower() == "true" and str(row.get("GIS_class") or "").strip() == "1"


#: 逐日表与空间表逐日完全一致的窗口（阶段 14 核验：2018-01-01→2021-12-30 零差异；
#: 之后 255 天对不上，其中 16 天逐日表为 0 而空间表有事件）
BRIENZ_VERIFIED_WINDOW = ("2018-01-01", "2021-12-30")


def build_brienz_negatives(
    daily_rows,
    spatial_rows=None,
    *,
    max_rows: int | None = None,
    window: tuple[str, str] | None = BRIENZ_VERIFIED_WINDOW,
) -> tuple[list[dict], list[dict]]:
    """把"当日检出数为 0"的日子转成候选负样本。

    返回 `(候选样本, 矛盾日)`。矛盾日 = 逐日表说 0，但空间表当天有正常事件——这种日子
    直接剔除，不进候选（两份数据自相矛盾时不得当负样本）。

    默认只取两份文件逐日一致的窗口；窗口外的数据不进负样本集合。
    """
    spatial_dates: set[str] = set()
    spatial_all_dates: set[str] = set()
    for row in spatial_rows or []:
        stamp = str(row.get("timestamp") or "").strip()
        if len(stamp) >= 10:
            spatial_all_dates.add(stamp[:10])
            if _is_normal_event(row):
                spatial_dates.add(stamp[:10])
    # 空间表只覆盖"2018 年末—2022-10"，范围外的日子**没法**做交叉核对；
    # 样本上如实标 `cross_checked_with_spatial`，不假装核对过。
    spatial_span = (min(spatial_all_dates), max(spatial_all_dates)) if spatial_all_dates else None

    samples: list[dict] = []
    conflicts: list[dict] = []
    for row in daily_rows:
        stamp = str(row.get("date") or "").strip()
        day = stamp[:10]
        if not day:
            continue
        if window and not (window[0] <= day <= window[1]):
            continue
        try:
            count = float(str(row.get("rockfall") or "").strip())
        except (TypeError, ValueError):
            continue
        if count != 0.0:
            continue
        if day in spatial_dates:
            conflicts.append({"date": day, "reason": "逐日表为 0，但空间表当天有正常事件"})
            continue
        samples.append(
            {
                "source_id": BRIENZ_SOURCE_ID,
                "hazard_type": "rockfall",
                "sample_unit": "site_day",
                "time_window_granularity": "day",
                "observation_system": "Brienz-Doppler-radar",
                "time_start": f"{day}T00:00:00",
                "time_end": f"{day}T23:59:59",
                "timezone": "unknown",
                "spatial_extent": {
                    "kind": "observation_region",
                    "region_id": BRIENZ_REGION_ID,
                    "area_km2": BRIENZ_REGION_AREA_KM2,
                    "area_is_approximate": True,
                },
                "observation_basis": "Brienz/Brinzauls 多普勒雷达连续监测（数据由 Geopraevent AG 采集提供）；"
                "该日检出落石事件数为 0",
                "observation_record_ref": f"doi:{BRIENZ_DOI}#{day}",
                "cross_checked_with_spatial": bool(
                    spatial_span and spatial_span[0] <= day <= spatial_span[1]
                ),
                "confidence": "medium",
                "evidence_class": EVIDENCE_CONFIRMED,
                "semantics": "『未检出』不等于『确认未发生』：雷达只能检出米/秒量级速度的运动，"
                "更慢的蠕滑不检出；最小可检体积随距离增大（100 m 内约 0.1 m³）；"
                "论文未说明停机时段，README 的数据期间（至 2022-10）与文件内容（至 2022-12）不一致",
            }
        )
        if max_rows is not None and len(samples) >= max_rows:
            break
    return samples, conflicts


def ingest_brienz(
    daily_path: str | Path,
    spatial_path: str | Path | None = None,
    *,
    max_rows: int | None = None,
    save: bool = True,
    window: tuple[str, str] | None = BRIENZ_VERIFIED_WINDOW,
) -> dict:
    """读逐日表（可选空间表做矛盾核对）→ 造候选 → 逐条校验 → （可选）落盘。"""
    daily_rows = parse_brienz_daily(daily_path)
    spatial_rows = parse_brienz_spatial(spatial_path) if spatial_path else None
    candidates, conflicts = build_brienz_negatives(daily_rows, spatial_rows, max_rows=max_rows, window=window)
    result = build_negative_samples("rockfall", candidates)

    if save and result["admitted"]:
        path = negative_sample_path("rockfall")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "hazard_type": "rockfall",
                    "source_id": BRIENZ_SOURCE_ID,
                    "source_csv": str(daily_path),
                    "spatial_csv": str(spatial_path) if spatial_path else "",
                    "generated_at": datetime.now(UTC).isoformat(),
                    "count": result["admitted_count"],
                    "samples": result["admitted"],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        result["saved_to"] = str(path)

    result.update(
        {
            "source_id": BRIENZ_SOURCE_ID,
            "rows_in_file": len(daily_rows),
            "candidate_count": len(candidates),
            "cross_file_conflicts": conflicts,
            "verified_window": list(window) if window else None,
        }
    )
    return result


#: ETH Research Collection 上该数据集的 bitstream（本机核实：直链、无需登录）
BRIENZ_BITSTREAMS = {
    "daily_rockfall.csv": "33652db6-e498-4d64-8def-3a95ac4ee92a",
    "spatial_rockfall_dataset.csv": "1d712ed5-013a-4afc-b77c-9fda0a90f511",
}
BRIENZ_BITSTREAM_URL = "https://www.research-collection.ethz.ch/bitstreams/{uuid}/download"


def fetch_brienz_csv(dest_dir: str | Path) -> dict[str, Path]:
    """下载 Brienz 逐日表与空间表到指定目录（bitstream UUID 为本机核实值）。"""
    destination = Path(dest_dir)
    destination.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    for name, uuid in BRIENZ_BITSTREAMS.items():
        request = urllib.request.Request(
            BRIENZ_BITSTREAM_URL.format(uuid=uuid), headers={"User-Agent": USER_AGENT}
        )
        with urllib.request.urlopen(request, timeout=180) as response:
            target = destination / name
            target.write_bytes(response.read())
        paths[name] = target
    return paths
