"""Descriptive study outputs. Measured values, cross-region references and gaps stay separate."""

from __future__ import annotations

from collections import Counter
from math import ceil, floor

from aegis.agents.hazards.data_agent.tools.terrain_dem import tile_name
from aegis.agents.hazards.hazard_registry import HAZARD_CN_NAME
from aegis.agents.hazards.literature import retrieve
from aegis.agents.hazards.study_kind import STUDIES

LABELS = {
    "ready": "已完成",
    "partial": "部分完成",
    "empty": "未检索到记录",
    "unavailable": "资料不可用",
    "skipped": "已跳过",
    "review": "需复核",
}


def empty_study(kind: str, hazard: str, region: str, reason: str = "") -> dict:
    skipped = kind == "live"
    return {
        "kind": kind,
        "title": STUDIES[kind],
        "hazard": HAZARD_CN_NAME.get(hazard, hazard),
        "region": region,
        "status": "skipped" if skipped else "unavailable",
        "label": LABELS["skipped" if skipped else "unavailable"],
        "summary": "缺少现场实时数据，已跳过本次研判。" if skipped else reason or "未取得可复核的研究资料。",
        "metrics": [],
        "timeline": [],
        "sources": [],
        "findings": [],
        "limitations": [],
        "audit": [],
        "live_assessment": "skipped",
        "formal_grade": None,
    }


def _add(study: dict, label: str, value, unit: str = "") -> None:
    if value is not None:
        study["metrics"].append({"label": label, "value": value, "unit": unit})


def _terrain(study: dict, data: dict, evidence: dict) -> bool:
    terrain = data.get("terrain") or {}
    boxes = evidence.get("boxes")
    if boxes:
        study["sources"].extend(evidence["vectors"])
        study["findings"].append(
            f"研究中心周围 10 km 的外接矩形命中 {boxes['hydrorivers']} 个河段、{boxes['rgi']} 个冰川要素的包围盒。此项只核对空间覆盖。"
        )
    if not terrain.get("available") or terrain.get("is_mock") or not evidence.get("dem"):
        study["limitations"].append(terrain.get("reason") or "无可核验的地形数据。")
        return False
    dem = evidence["dem"]
    mosaic = (terrain.get("coverage") or {}).get("mosaic")
    if mosaic:
        study["terrain_window"] = mosaic
        study["terrain_manifest"] = dem.get("supplement_sha256", "")
        for tile, part in mosaic["tiles"].items():
            source = dem["sources"][tile]
            study["sources"].append({"file": tile + ".hgt.gz", "sha256": part["sha256"], "supplement": source["supplement"]})
        study["findings"].append(
            f"按 1 角秒原始格网读取 {len(mosaic['tiles'])} 张高程瓦片，去重 {mosaic['duplicate_posts']} 个边界点，"
            f"有效 {mosaic['valid']} / {mosaic['cells']} 点。"
        )
        if mosaic["void"]:
            study["limitations"].append(f"窗口有 {mosaic['void']} 个无效高程点，未插值填充。")
    else:
        study["sources"].append({"file": dem["tile"] + ".hgt.gz", "sha256": dem["sha256"]})
    elev = terrain["elevation_statistics"]["elevation_m"]
    slope = terrain["terrain_features"].get("slope", {})
    hydrology = terrain.get("hydrological_features") or {}
    basin = hydrology.get("basin") or {}
    channel = hydrology.get("channel") or {}
    _add(study, "地形起伏", elev.get("relief_m"), "m")
    _add(study, "平均坡度", slope.get("mean_deg"), "°")
    _add(study, "有效高程格点", terrain["data_quality"]["valid_cells"], "个")
    _add(study, "局部汇水面积", basin.get("area_km2"), "km²")
    _add(study, "主沟道长度", channel.get("main_length_km"), "km")
    radius = (terrain.get("processing_parameters") or {}).get("radius_km")
    window = f"地形窗口半径 {radius} km" if radius else "地形窗口"
    study["findings"].append(f"{window}，海拔 {elev['min']} 至 {elev['max']} m。局部高程统计不能外推到整个行政区。")
    if channel.get("gradient", {}).get("m_per_km") is not None:
        study["findings"].append(f"采用填洼和 D8 汇流算法提取局部沟道，平均比降 {channel['gradient']['m_per_km']} m/km。")
    coverage = terrain.get("coverage") or {}
    if coverage.get("clipped"):
        note = "当前瓦片仅覆盖部分请求范围。"
        ratio = coverage.get("coverage_ratio")
        if isinstance(ratio, (int, float)) and 0 <= ratio <= 1:
            note = f"当前瓦片覆盖请求窗口的 {ratio:.2%}，仅统计覆盖区域。"
        box = coverage.get("requested_bbox") or {}
        if all(k in box for k in ("lat_min", "lat_max", "lon_min", "lon_max")):
            other = {
                tile_name(lat, lon)
                for lat in range(floor(box["lat_min"]), ceil(box["lat_max"]))
                for lon in range(floor(box["lon_min"]), ceil(box["lon_max"]))
            } - (set(mosaic["tiles"]) if mosaic else {dem["tile"]})
            if mosaic:
                other = set(mosaic["missing_tiles"])
            if other:
                note += "未纳入计算的相邻瓦片为 " + "、".join(name + ".hgt.gz" for name in sorted(other)) + "。"
        study["limitations"].append(note)
    return True


def _susceptibility(study: dict, data: dict, evidence: dict) -> None:
    zones = data.get("danger_zones") or {}
    sample = evidence.get("samples")
    if sample:
        study["sources"].append({"file": sample["path"], "sha256": sample["sha256"]})
        yes, no = sample["event"], sample["non_event"]
        study["reference"] = {"title": sample["title"], "positive": yes["count"], "negative": no["count"], "local": False}
        study["findings"].append(f"跨区参照 · {sample['title']}，事件样本 {yes['count']} 组，无事件样本 {no['count']} 组。仅供方法对照。")
        if "median_mm" in yes and "median_mm" in no:
            study["findings"].append(
                f"参考暴雨场次累计雨量中位数分别为 {yes['median_mm']} mm（事件组 {yes['storm_n']} 条）"
                f"和 {no['median_mm']} mm（无事件组 {no['storm_n']} 条），不能用作本地触发阈值。"
            )
    else:
        study["limitations"].append("当前灾种没有接入可比的正负样本组。")
    if zones.get("available") and not zones.get("is_mock"):
        entries = zones.get("zones") or []
        study["zones"] = [
            {k: z.get(k) for k in ("area_id", "area_label", "historical_event_ids", "center_coordinates", "category")} for z in entries[:12]
        ]
        counts = Counter(z["area_label"] for z in entries)
        if counts:
            study["findings"].append("候选区清单 · " + "、".join(f"{name} {n} 处" for name, n in counts.items()))
        _add(study, "候选区", len(entries), "处")
    study["limitations"].append("缺少本地同口径无事件样本与独立验证，未训练本地模型，不估计发生概率或划分易发等级。")


def _replay(study: dict, evidence: dict, events: list[dict]) -> bool:
    rain = evidence.get("rain") or {}
    day = rain.get("date")
    if not day:
        study["limitations"].append(rain.get("reason") or "缺少可核验的事件日期和位置。")
        return False
    study["date"] = day
    if evidence.get("latest"):
        study["findings"].append(f"未指定日期，采用研究区最近的目录事件日期 {day}。")
    if rain.get("reason"):
        study["limitations"].append(rain["reason"])
        return False
    study["sources"].append({"file": rain["file"], "sha256": rain["sha256"]})
    study["findings"].append(rain["note"])
    study["rain"] = rain
    if rain.get("series"):
        for site in rain["series"]:
            total = site["total_mm"]
            _add(study, site["name"] + "日累计", total, "mm")
            if total is None:
                study["limitations"].append(site["name"] + "小时记录有缺测，不计算日总量。")
        study["limitations"].append("口岸和上游参考点的降水不能独立证明灾害发生或成因。")
        return False
    valid = [r for r in rain.get("readings", []) if r["mm"] is not None]
    _add(study, "同期日雨量匹配", len(valid), "条")
    for row in valid[:8]:
        study["findings"].append(f"事件 {row['event_id']} · 格点 {row['lon']}°E、{row['lat']}°N，当日累计 {row['mm']} mm。")
    if len(valid) < len(events):
        study["limitations"].append("部分事件无同日有效格点，未将缺测记为零。")
    return bool(events) and len(valid) == len(events)


def analyze(kind: str, hazard: str, region: str, data: dict) -> dict:
    study = empty_study(kind, hazard, region)
    proc = data.get("processed_data") or {}
    evidence = (data.get("environment") or {}).get("offline") or {}
    study["version"] = evidence.get("version")
    study["sources"] = list(evidence.get("files") or [])
    study["limitations"] = list(evidence.get("issues") or [])
    filt = proc.get("region_filter") or {}
    area = filt.get("study_area") or {}
    if (
        proc.get("is_mock") is not False
        or proc.get("data_source") != "historical_catalog"
        or not study["sources"]
        or evidence.get("issues")
    ):
        study["summary"] = "目录未通过真实来源核验，不能形成研究结论。"
        return study
    if not region or filt.get("mode") != "spatial" or not area.get("resolved"):
        study["summary"] = "请提供可定位的研究区域，未将全局记录作为本地样本。"
        return study
    study["radius_km"] = area.get("radius_km")
    study["inventory"] = evidence.get("inventory", [])
    study.update(retrieve(evidence, hazard, kind))
    for entry in study["inventory"]:
        study["sources"].append({"file": entry["file"], "sha256": entry["sha256"]})
    events = list(proc.get("events") or [])
    events.sort(key=lambda e: str(e.get("time") or ""), reverse=True)
    if kind == "reconstruction":
        from aegis.agents.hazards.offline_assets import event_day

        day = evidence.get("rain", {}).get("date")
        if any(not event_day(e) for e in events):
            study["limitations"].append("已排除无法确定具体日期的目录记录。")
        events = [e for e in events if day and event_day(e) == day]
    study["event_count"] = len(events)
    study["timeline"] = [
        {key: e.get(key) for key in ("event_id", "time", "latitude", "longitude", "trigger", "source_name")} for e in events[:20]
    ]
    _add(study, "目录事件", len(events), "条")
    status = "ready"
    if kind == "history":
        dates = [str(e["time"])[:10] for e in events if e.get("time")]
        study["years"] = dict(sorted(Counter(v[:4] for v in dates).items()))
        names = {
            "rain": "降雨",
            "downpour": "强降雨",
            "continuous_rain": "持续降雨",
            "earthquake": "地震",
            "unknown": "未知",
            "snowfall_snowmelt": "降雪或融雪",
        }
        triggers = Counter(names.get(e.get("trigger"), e.get("trigger") or "未知") for e in events)
        _add(study, "有日期记录", len(dates), "条")
        _add(study, "记录年份", len(study["years"]), "年")
        if dates:
            study["findings"].append(f"可追溯日期从 {min(dates)} 至 {max(dates)}。目录缺报和收集口径会影响年度比较。")
        if triggers:
            study["findings"].append("目录触发因素 · " + "、".join(f"{k} {n} 条" for k, n in triggers.most_common(5)))
        status = "empty" if not events else "ready" if len(dates) == len(events) else "partial"
        study["summary"] = f"研究区内检索到 {len(events)} 条历史事件。" if events else "事件主目录未命中同类记录，不能据此判定没有风险。"
        if status == "partial":
            study["summary"] += f"其中 {len(events) - len(dates)} 条缺少日期，不参与年度分布统计。"
    elif kind in ("terrain", "susceptibility"):
        terrain_ok = _terrain(study, data, evidence)
        status = "ready" if terrain_ok and not study["limitations"] else "partial" if events or evidence.get("boxes") else "unavailable"
        study["summary"] = "已计算研究区地形指标。" if terrain_ok else "缺少对应的有效地形，已保留可用的区域资料。"
        if terrain_ok and (data["terrain"].get("coverage") or {}).get("clipped"):
            study["summary"] = study["limitations"][-1]
        elif not evidence.get("dem") and evidence.get("required_dem"):
            study["summary"] = f"研究中心缺少已核验高程瓦片 {evidence['required_dem']}，已保留可用的区域资料。"
        if kind == "susceptibility":
            _susceptibility(study, data, evidence)
            status = "partial" if terrain_ok or events or evidence.get("samples") else "unavailable"
            study["summary"] = "已整理易发性研究所需的样本与环境条件，本地定量建模条件尚不齐备。"
    elif kind == "reconstruction":
        ok = _replay(study, evidence, events)
        status = "ready" if ok and not study["limitations"] else "partial" if events or study.get("rain") else "unavailable"
        study["summary"] = f"目标日匹配 {len(events)} 条目录事件。" + ("已按日对齐降水背景。" if ok else "现有资料不足以复原完整事件过程。")
    study.update(status=status, label=LABELS[status])
    return study
