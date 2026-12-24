"""跨区域相似案例打分（确定性、可解释、无 LLM）。

【它是什么】
  一个**检索排序辅助**：把"本区已知条件"与"异区案例自带字段"逐项比对，给出可核验的
  相似度依据，用于在本地历史目录零命中时提供机理参考。

【它不是什么（红线）】
  1. 相似度**不是发生概率**，不构成风险等级，也不得进入预警判定；
  2. 不做加权标定：所有参与特征**等权平均**（无标定依据就不假装有权重）；
  3. 案例缺字段就**不参与**该特征，并在 `features_missing` 里如实列出——不补值、不猜；
  4. 只做排序，不产出任何风险结论。

【特征来源】
  本地侧：研究意图触发因素、DEM 地形（高程范围/平均坡度/主导坡向）。
  案例侧：各目录自带的触发、规模、高程、坡度、坡向字段（由 real_data_source 归一化）。
"""

from __future__ import annotations

#: 相似度语义声明（随每条结果一起带出，避免被误读成概率）。
SIMILARITY_NOTE = "相似度为可核验特征比对的等权平均得分，仅用于案例排序；不是发生概率，不构成风险等级。"

#: 坡度差达到该值时得分归零（度）。
_SLOPE_SPAN_DEG = 30.0
#: 坡向差达到该值时得分归零（度）。
_ASPECT_SPAN_DEG = 180.0
#: 高程越出本区范围多少米时得分归零的下限（米）；实际取 max(本区高差, 该值)。
_MIN_ELEVATION_SPAN_M = 500.0

_ASPECT_LABEL_DEG = {
    "N": 0.0,
    "NE": 45.0,
    "E": 90.0,
    "SE": 135.0,
    "S": 180.0,
    "SW": 225.0,
    "W": 270.0,
    "NW": 315.0,
}


def _num(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _aspect_deg(value) -> float | None:
    """坡向统一成角度：目录里既有角度也有八方位标签。"""
    number = _num(value)
    if number is not None:
        return number % 360.0
    text = str(value or "").strip().upper()
    return _ASPECT_LABEL_DEG.get(text)


def _angle_diff(a: float, b: float) -> float:
    diff = abs(a - b) % 360.0
    return min(diff, 360.0 - diff)


def _local_terrain(local_context: dict) -> dict:
    terrain = (local_context or {}).get("terrain") or {}
    elevation = ((terrain.get("elevation_statistics") or {}).get("elevation_m")) or {}
    features = terrain.get("terrain_features") or {}
    slope = features.get("slope") or {}
    aspect = features.get("aspect") or {}
    return {
        "available": bool(terrain.get("available")),
        "elevation_min": _num(elevation.get("min")),
        "elevation_max": _num(elevation.get("max")),
        "slope_mean": _num(slope.get("mean_deg")),
        "aspect_deg": _aspect_deg(aspect.get("dominant")),
    }


def _basis(feature: str, local_value, case_value, score: float, note: str) -> dict:
    return {
        "feature": feature,
        "local_value": local_value,
        "case_value": case_value,
        "score": round(float(score), 3),
        "note": note,
    }


def score_case(case: dict, local_context: dict | None = None) -> dict:
    """给一条异区案例打相似度分。

    返回:
        {"similarity_score", "similarity_basis", "features_used", "features_missing",
         "is_local": False, "note"}
      - `similarity_basis` 逐项写明"比的是哪个特征、本地值、案例值、得分"；
      - 案例或本地缺该特征时，该特征**不参与**，并记入 `features_missing`。
    """
    local_context = local_context or {}
    triggers = [str(t) for t in (local_context.get("triggers") or [])]
    terrain = _local_terrain(local_context)

    basis: list[dict] = []
    used: list[str] = []
    missing: list[str] = []

    # ---- 1) 触发因素 ----
    case_trigger = str(case.get("trigger") or "").strip()
    if triggers and case_trigger and case_trigger.lower() not in ("unknown", "none", "no_apparent_trigger"):
        hit = case_trigger in triggers
        basis.append(
            _basis("trigger", triggers, case_trigger, 1.0 if hit else 0.0, "研究意图关注的触发因素是否与案例触发一致")
        )
        used.append("trigger")
    else:
        missing.append("trigger")

    # ---- 2) 高程 ----
    case_elev = _num(case.get("elevation_m"))
    case_range = case.get("elevation_range_m")
    if isinstance(case_range, (list, tuple)) and len(case_range) == 2:
        low, high = _num(case_range[0]), _num(case_range[1])
        if low is not None and high is not None:
            case_elev = (low + high) / 2.0
    if terrain["available"] and terrain["elevation_min"] is not None and terrain["elevation_max"] is not None and case_elev is not None:
        low, high = terrain["elevation_min"], terrain["elevation_max"]
        if low <= case_elev <= high:
            score = 1.0
            note = "案例高程落在本区 DEM 高程范围内"
        else:
            distance = low - case_elev if case_elev < low else case_elev - high
            span = max(high - low, _MIN_ELEVATION_SPAN_M)
            score = max(0.0, 1.0 - distance / span)
            note = f"案例高程越出本区范围 {distance:.0f} m，按本区高差 {span:.0f} m 线性衰减"
        basis.append(_basis("elevation_m", [low, high], case_elev, score, note))
        used.append("elevation_m")
    else:
        missing.append("elevation_m")

    # ---- 3) 坡度 ----
    case_slope = _num(case.get("slope_deg"))
    if terrain["available"] and terrain["slope_mean"] is not None and case_slope is not None:
        diff = abs(case_slope - terrain["slope_mean"])
        score = max(0.0, 1.0 - diff / _SLOPE_SPAN_DEG)
        basis.append(
            _basis("slope_deg", terrain["slope_mean"], case_slope, score, f"坡度差 {diff:.1f}°（{_SLOPE_SPAN_DEG:.0f}° 归零）")
        )
        used.append("slope_deg")
    else:
        missing.append("slope_deg")

    # ---- 4) 坡向 ----
    case_aspect = _aspect_deg(case.get("aspect_deg"))
    if terrain["available"] and terrain["aspect_deg"] is not None and case_aspect is not None:
        diff = _angle_diff(case_aspect, terrain["aspect_deg"])
        score = max(0.0, 1.0 - diff / _ASPECT_SPAN_DEG)
        basis.append(
            _basis("aspect_deg", terrain["aspect_deg"], case_aspect, score, f"坡向夹角 {diff:.0f}°（{_ASPECT_SPAN_DEG:.0f}° 归零）")
        )
        used.append("aspect_deg")
    else:
        missing.append("aspect_deg")

    # 等权平均：无标定依据就不引入权重。
    score = round(sum(item["score"] for item in basis) / len(basis), 3) if basis else None

    return {
        "similarity_score": score,
        "similarity_basis": basis,
        "features_used": used,
        "features_missing": missing,
        "is_local": False,
        "note": SIMILARITY_NOTE if score is not None else "没有任何可比特征（案例与本区均缺字段），不参与排序",
    }


def rank_cases(cases: list, local_context: dict | None = None, *, top_n: int = 5) -> list:
    """对候选案例打分并取 Top-N。

    排序口径（确定性）：
      1. 有相似度分的排在前面（没有任何可比特征的案例不参与排序）；
      2. 同分按"用上的特征数"多者优先；
      3. 再按 case_id 字典序，保证结果可复现。
    """
    scored: list[dict] = []
    for case in cases or []:
        if not isinstance(case, dict):
            continue
        result = score_case(case, local_context)
        if result["similarity_score"] is None:
            continue
        scored.append({**case, **result})

    scored.sort(
        key=lambda item: (
            -float(item["similarity_score"]),
            -len(item["features_used"]),
            str(item.get("case_id") or ""),
        )
    )
    return scored[: max(0, int(top_n))]
