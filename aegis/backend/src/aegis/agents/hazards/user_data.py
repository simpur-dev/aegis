"""用户自带的研判数据解析（阶段 20）。

【为什么】
  用户在"研究内容"里常常直接给出数据（降雨、坡度、历史记录、水位…），并要求
  "基于这些信息开展研判"。此前系统**完全忽略**这些数据，只读自己接的源，于是
  无论用户写了什么都只能得到"证据不足"。

【怎么用（诚实口径）】
  1. 只做**确定性解析**：正则能从原文里读出数字就读，读不出就不读——不推断、不补全；
  2. 用户数据一律标记 `provenance=user_provided`，并且：
     · 原文出现"模拟/测试/人工构造/假设"等词 → `is_simulated=True`（**不得当真实观测引用**）；
     · 未核实/资料缺失/精度较低等说法原样记进 `caveats`；
  3. 用户数据可以**支撑**条件（让结论出得来），但永远不冒充站点观测或模型结果；
  4. 历史记录只作为"历史背景"，不得当作当前发生的证据。

【输出】
  {
    "provided": bool, "is_simulated": bool, "fields": {...}, "caveats": [...],
    "rainfall_events": [{label, duration_h, sum_mm, intensity_mm_h}],
    "historical_counts": {hazard: n}, "notes": [...], "unrecognized": [...]
  }
"""

from __future__ import annotations

import re
from typing import Any

#: 出现这些词，说明用户明说数据是模拟/构造的——必须原样标记，不得当真实观测
_SIMULATED_MARKERS = ("模拟", "测试数据", "人工构造", "人为构造", "假设数据", "假定数据", "虚构")
#: 这些词说明用户自己提示了不可靠/缺失
_CAVEAT_MARKERS = {
    "尚未核实": "岩性等描述尚未核实",
    "未核实": "部分描述未核实",
    "资料缺失": "部分资料缺失",
    "精度较低": "部分记录位置精度较低",
    "位置精度较低": "部分记录位置精度较低",
    "缺少": "存在用户明说的缺失项",
    "暂无": "存在用户明说暂缺的项",
    "初步": "部分结论为初步判断",
    "疑似": "部分识别结果为疑似",
}

_NUMBER = r"([0-9]+(?:\.[0-9]+)?)"


def _search(pattern: str, text: str) -> tuple[str, ...] | None:
    match = re.search(pattern, text)
    return match.groups() if match else None


def parse_user_provided_data(text: str) -> dict[str, Any]:
    """从用户原文里解析出可用的数值/事实（确定性；读不到就不读）。"""
    raw = str(text or "")
    fields: dict[str, Any] = {}
    unrecognized: list[str] = []

    # ---------- 降雨 ----------
    # 多个时长各读一条（24h / 72h / 7d 可能同时出现，不能只取第一条）
    for hours, amount in re.findall(rf"过去\s*{_NUMBER}\s*小时降雨量\s*{_NUMBER}\s*(?:mm|毫米)", raw):
        fields[f"rain_{int(float(hours))}h_mm"] = float(amount)
    for days, amount in re.findall(rf"过去\s*{_NUMBER}\s*天(?:累计)?降雨量\s*{_NUMBER}\s*(?:mm|毫米)", raw):
        fields[f"rain_{int(float(days))}d_mm"] = float(amount)
    found = _search(rf"最大\s*{_NUMBER}\s*小时降雨量\s*{_NUMBER}\s*(?:mm|毫米)", raw)
    if found:
        fields["rain_max_1h_mm"] = float(found[1])
        fields["rain_max_hours"] = float(found[0])
    found = _search(rf"连续降雨\s*{_NUMBER}\s*天", raw)
    if found:
        fields["consecutive_rain_days"] = float(found[0])

    # ---------- 气象 ----------
    found = _search(rf"(?:当前)?气温\s*(-?{_NUMBER})\s*(?:℃|度|摄氏度)", raw)
    if found:
        fields["temperature_c"] = float(found[0])
    found = _search(rf"(?:24\s*小时|24h)\s*新雪\s*{_NUMBER}\s*(?:cm|厘米)", raw)
    if found:
        fields["new_snow_24h_cm"] = float(found[0])
    found = _search(rf"积雪(?:厚度)?\s*{_NUMBER}\s*(?:cm|厘米)", raw)
    if found:
        fields["snow_depth_cm"] = float(found[0])

    # ---------- 地形 ----------
    found = _search(rf"坡度范围\s*{_NUMBER}\s*[°度]?\s*[—\-–~至到]\s*{_NUMBER}\s*[°度]", raw)
    if found:
        fields["slope_min_deg"] = float(found[0])
        fields["slope_max_deg"] = float(found[1])
    found = _search(rf"平均坡度\s*{_NUMBER}\s*[°度]", raw)
    if found:
        fields["slope_mean_deg"] = float(found[0])
    found = _search(rf"海拔[^0-9]{{0,6}}{_NUMBER}\s*[—\-–~至到]\s*{_NUMBER}\s*米", raw)
    if found:
        fields["elevation_min_m"] = float(found[0])
        fields["elevation_max_m"] = float(found[1])
    found = _search(rf"植被覆盖率[^0-9]{{0,6}}{_NUMBER}\s*%", raw)
    if found:
        fields["vegetation_cover_pct"] = float(found[0])

    # ---------- 地质/水文 ----------
    found = _search(rf"河道水位[^0-9]{{0,16}}上升[^0-9]{{0,6}}{_NUMBER}\s*%", raw)
    if found:
        fields["river_level_rise_pct"] = float(found[0])
    found = _search(rf"{_NUMBER}\s*个[^，。；]{{0,8}}冰湖", raw)
    if found:
        fields["glacial_lake_count"] = int(float(found[0]))
    for label, pattern in (
        ("lithology", r"岩性[^。；]{{0,40}}"),
        ("weathering", r"风化[^。；]{{0,30}}"),
        ("river_scour", r"冲刷[^。；]{{0,30}}"),
    ):
        match = re.search(pattern, raw)
        if match:
            fields[label] = match.group(0).strip()

    # ---------- 历史记录（只作历史背景，不是当前发生的证据） ----------
    historical_counts: dict[str, int] = {}
    for hazard, keywords in (
        ("landslide", ("滑坡",)),
        ("debris_flow", ("泥石流",)),
        ("rockfall", ("崩塌", "落石", "危岩")),
        ("avalanche", ("雪崩",)),
        ("lake_outburst", ("冰湖溃决",)),
    ):
        for keyword in keywords:
            # 数字与灾种之间不允许再出现数字（否则"7次泥石流和9处崩塌"会把 7 算给崩塌）
            found = _search(rf"{_NUMBER}\s*(?:处|次|条|起|个)?[^，。；、0-9]{{0,6}}{keyword}", raw)
            if found:
                historical_counts[hazard] = int(float(found[0]))
                break

    # ---------- 标记 ----------
    is_simulated = any(marker in raw for marker in _SIMULATED_MARKERS)
    caveats = [text for marker, text in _CAVEAT_MARKERS.items() if marker in raw]

    # ---------- 降雨事件（供 Caine 判据逐条对照） ----------
    rainfall_events: list[dict[str, Any]] = []
    for key, value in fields.items():
        if key.startswith("rain_") and key.endswith("_mm") and "max" not in key:
            if key.endswith("h_mm"):
                hours = float(key.split("_")[1].rstrip("h"))
                label = f"过去 {int(hours)} 小时降雨 {value:g} mm"
            else:
                days = float(key.split("_")[1].rstrip("d"))
                hours = days * 24.0
                label = f"过去 {int(days)} 天累计降雨 {value:g} mm"
            if hours > 0:
                rainfall_events.append(
                    {
                        "label": label,
                        "duration_h": hours,
                        "sum_mm": float(value),
                        "intensity_mm_h": round(float(value) / hours, 3),
                        "provenance": "user_provided",
                    }
                )
    if fields.get("rain_max_1h_mm"):
        hours = float(fields.get("rain_max_hours") or 1.0)
        rainfall_events.append(
            {
                "label": f"最大 {int(hours)} 小时降雨 {fields['rain_max_1h_mm']:g} mm",
                "duration_h": hours,
                "sum_mm": float(fields["rain_max_1h_mm"]),
                "intensity_mm_h": round(float(fields["rain_max_1h_mm"]) / hours, 3),
                "provenance": "user_provided",
            }
        )

    provided = bool(fields or historical_counts)
    notes: list[str] = []
    if provided:
        notes.append("以下数值来自**用户原文**，不是平台观测，也不是模型结果。")
    if is_simulated:
        notes.append("用户明示这些数据为**模拟/构造的测试数据**——不得当作真实观测引用。")
    if historical_counts:
        notes.append("用户提供的历史记录只作历史背景，不能作为当前发生灾害的证据；没有记录也不等于没有风险。")

    return {
        "provided": provided,
        "is_simulated": is_simulated,
        "provenance": "user_provided",
        "fields": fields,
        "historical_counts": historical_counts,
        "rainfall_events": rainfall_events,
        "caveats": sorted(set(caveats)),
        "notes": notes,
        "unrecognized": unrecognized,
    }


def user_data_summary(user_data: dict | None) -> dict:
    """给报告/前端看的摘要（只复述解析结果）。"""
    data = user_data or {}
    fields = data.get("fields") or {}
    return {
        "provided": bool(data.get("provided")),
        "is_simulated": bool(data.get("is_simulated")),
        "provenance": "user_provided",
        "field_count": len(fields),
        "fields": fields,
        "historical_counts": data.get("historical_counts") or {},
        "caveats": data.get("caveats") or [],
        "notes": data.get("notes") or [],
        "banner": (
            "本次研判使用了**用户提供的模拟/构造数据**，不代表真实观测结果；"
            "结论仅在该假设下成立，需以实测数据复核。"
            if data.get("is_simulated")
            else ("本次研判使用了**用户提供的数据**（未经平台核验）。" if data.get("provided") else "")
        ),
    }


__all__ = ["parse_user_provided_data", "user_data_summary"]
