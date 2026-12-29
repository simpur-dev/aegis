"""**本次请求的研究区**解析与空间约束（阶段 18 / P0-1；阶段 19 / P1 扩展）。

注意与 `aegis.agents.hazards.study_area` 区分：那个模块讲的是**项目研究区**
（青藏高原）的数据条件结论；本模块讲的是**用户这一次输入的地区**怎么变成明确范围。

【为什么需要】
  现状审计发现：目录的区域过滤是**纯文本包含匹配**，而 NASA GLC / GLOF 的区域字段是
  **省级**的。实测「西藏林芝市波密县」：
    · 滑坡命中 22 条，其中真正波密只有 1 条；
    · 冰湖溃决命中 19 条，分布在 82–95°E，**没有一条在波密**；
  这些远在尼泊尔、四川的事件随后被危险区识别标成「西藏林芝市波密县 历史灾害发生区」。

【解析来源（按优先级，全部真实可追溯）】
  1. `data/precip/county_points.json`——既有 36 个县点（DataV 行政中心点）。
     **保留不变**，命中即"精确定位"（行政中心点）。
  2. `data/geocode/geonames_cn_gazetteer.json`——GeoNames 中国地名录（CC BY 4.0），
     覆盖省/市/县/乡镇与主要居民点，每条带 `https://www.geonames.org/<id>`。
     GeoNames 的行政点与官方驻地可能相差数十公里（实测波密县约 35 km），
     因此一律标"近似定位"，并记录 `coordinate_semantics`。

【红线】
  1. 空间约束是**主口径**；文本匹配只能作为补充说明，不得单独把事件算作本地证据；
  2. 只做确定性匹配：**不模糊匹配、不按距离挑一个、不猜相似地点**；
     同名歧义时如实返回 `ambiguous` 与候选清单，由用户写全上级行政区；
  3. 解析失败不得静默退化成「全国目录」；
  4. 定位精度必须随结果一起给出（精确/近似、坐标语义、来源与许可）。
"""

from __future__ import annotations

import math
import os
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .gazetteer import GazetteerMatch

#: 各级行政单元的默认研究半径（公里）。
#: 依据：县域面积差异极大（波密约 1.6 万 km²），这里取"能覆盖县城及主要乡镇"的量级，
#: 不是行政区面积；实际范围以结果里的 `representativeness` / `extent_km` 为准。
DEFAULT_RADIUS_KM = {
    "township": 15.0,
    "place": 10.0,  # 具体居民点：范围最小
    "county": 50.0,
    "city": 120.0,
    "province": 0.0,  # 省级不用点+半径，改用外接矩形（见 shape）
}

#: 层级标记词（长的在前：匹配时按"被更长标记覆盖"剔除短标记，
#: 否则"自治区"里的"区"会把省级误判成县级）
_LEVEL_HINTS = (
    ("province", ("特别行政区", "自治区", "省")),
    ("city", ("自治州", "地区", "市", "州")),
    ("county", ("自治县", "自治旗", "县", "区", "旗")),
    ("township", ("办事处", "街道", "乡", "镇", "村", "沟")),
)

#: 地名录层级 → 与本模块一致的层级口径
_GAZETTEER_LEVELS = ("province", "city", "county", "township", "place")

#: 精度取值
PRECISION_EXACT = "exact"
PRECISION_APPROXIMATE = "approximate"
PRECISION_UNRESOLVED = "unresolved"


@dataclass
class StudyArea:
    """一个明确的研究区：中心点（或外接矩形）+ 依据 + 代表性说明 + 定位精度。"""

    region_input: str
    resolved: bool
    reason: str = ""
    matched_name: str = ""
    adcode: str = ""
    point_kind: str = ""
    level: str = "unknown"
    center_latitude: float | None = None
    center_longitude: float | None = None
    radius_km: float = 0.0
    radius_basis: str = ""
    representativeness: str = ""
    source_name: str = ""
    source_url: str = ""
    warnings: list[str] = field(default_factory=list)

    # ---- 阶段 19：定位精度与可追溯性 ----
    precision: str = PRECISION_UNRESOLVED
    match_method: str = ""
    coordinate_semantics: str = ""
    admin_path: list[str] = field(default_factory=list)
    shape: str = "circle"  # circle | bbox
    bbox: list[float] | None = None  # [lon_min, lat_min, lon_max, lat_max]
    extent_km: float | None = None
    licence: str = ""
    licence_url: str = ""
    source_version: str = ""
    ambiguous_candidates: list[dict] = field(default_factory=list)
    alternate_point: dict | None = None
    coordinate_conflict_km: float | None = None

    def as_dict(self) -> dict:
        return asdict(self)

    @property
    def spatial_filter_active(self) -> bool:
        if not self.resolved:
            return False
        if self.shape == "bbox" and self.bbox:
            return True
        return bool(self.radius_km > 0 and self.center_latitude is not None and self.center_longitude is not None)

    def contains(self, latitude, longitude) -> bool:
        """事件是否落在研究区内（无坐标一律判为不在——不能凭空算本地）。"""
        if not self.spatial_filter_active:
            return False
        try:
            lat = float(latitude)
            lon = float(longitude)
        except (TypeError, ValueError):
            return False
        if self.shape == "bbox" and self.bbox:
            lon_min, lat_min, lon_max, lat_max = self.bbox
            return lon_min <= lon <= lon_max and lat_min <= lat <= lat_max
        if self.center_latitude is None or self.center_longitude is None:
            return False
        try:
            return distance_km(self.center_latitude, self.center_longitude, lat, lon) <= self.radius_km
        except (TypeError, ValueError):
            return False


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """球面大圆距离（公里）。"""
    radius = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)
    a = math.sin(delta_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(a)))


def infer_level(region_text: str, matched_level: str = "") -> str:
    """从用户输入推断行政层级（用于选默认半径）。

    **用户原话里最具体的层级优先**：写了"林芝市"就按市算（哪怕坐标表只给到区），
    写了"波密县易贡乡"就按乡镇算。原话里没有任何层级词时，才退回到命中的层级。

    复合后缀按整词算：「自治区」是省级，不是「区」（县级）；「地区」是地市级。
    """
    text = (region_text or "").strip()
    occurrences: list[tuple[int, int, str]] = []
    for level, markers in _LEVEL_HINTS:
        for marker in markers:
            start = text.find(marker)
            while start != -1:
                occurrences.append((start, len(marker), level))
                start = text.find(marker, start + 1)
    # 被更长的标记覆盖的短标记不算（"自治区"覆盖"区"）
    kept = [
        item
        for item in occurrences
        if not any(other is not item and other[1] > item[1] and other[0] <= item[0] < other[0] + other[1] for other in occurrences)
    ]
    if kept:
        order = {"township": 3, "county": 2, "city": 1, "province": 0}
        return max(kept, key=lambda item: order[item[2]])[2]
    if matched_level in ("district", "county"):
        return "county"
    if matched_level in ("city", "prefecture"):
        return "city"
    if matched_level == "province":
        return "province"
    if matched_level in ("township", "place"):
        return "township"
    return "county"


def _env_radius_override() -> float | None:
    raw = (os.environ.get("AEGIS_STUDY_AREA_RADIUS_KM") or "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if value > 0 else None


# ============================================================
# 来源 1：既有 36 县点表（DataV 行政中心点）
# ============================================================


def _table_point(text: str, *, allow_online: bool = True) -> dict | None:
    """按既有口径在县点表里找点；找不到返回 None（不抛、不猜）。"""
    from aegis.agents.hazards.data_agent.tools.live_precipitation import PrecipError, resolve_point

    try:
        # 只查既有县点表：地名录由本模块自己查（否则"精确/近似"的口径就分不出来了）
        return resolve_point(text, allow_gazetteer=False, allow_online=allow_online)
    except PrecipError:
        return None
    except Exception as exc:  # 解析器异常同样不得变成"随便挑一个地点"
        raise RuntimeError(f"区域解析失败：{type(exc).__name__}: {exc}") from exc


# ============================================================
# 来源 2：GeoNames 地名录
# ============================================================


def _drop_place_shadows(matches: list, gazetteer) -> list:
    """居民点若以**行政单元的名字**命中（如"八一"带别名"林芝市"），不作为候选：
    那个名字属于行政单元，由行政单元承接。"""
    if gazetteer is None:
        return matches
    return [m for m in matches if m.entry.level != "place" or not gazetteer.is_administrative_name(m.alias)]


def _consistent_matches(matches: list) -> list:
    """上级一致性过滤：候选的上级必须与输入里出现的上级一致。

    例：输入「四川省雅安市…」，若某外省也有个"雅安"村，它的上级路径里没有
    「四川」，就被剔除——宁可少命中，也不把别处的地方当成本地。
    """
    by_level: dict[str, list] = {}
    for match in matches:
        by_level.setdefault(match.entry.level, []).append(match)

    def _rank(level: str) -> int:
        return _GAZETTEER_LEVELS.index(level) if level in _GAZETTEER_LEVELS else len(_GAZETTEER_LEVELS)

    kept = []
    for match in matches:
        entry = match.entry
        # 父级路径是权威来源（hierarchy / admin 代码）时，按"上级必须一致"硬校验；
        # 父级是推导出来的（最近的县中心点）或缺失时，改用**地理邻近**做合理性检查，
        # 避免因为推导父级不准而把正确候选误杀。
        strict = entry.path_method in ("hierarchy", "admin_codes")
        conflict = False
        for other_level, others in by_level.items():
            if _rank(other_level) >= _rank(entry.level):
                continue  # 只看更粗的层级
            for other in others:
                if other.entry.geoname_id == entry.geoname_id:
                    continue
                if strict:
                    if other.entry.name not in entry.path:
                        conflict = True
                        break
                else:
                    limit = max(150.0, float(other.entry.extent_km or 0.0) * 2.0)
                    gap = distance_km(
                        entry.latitude,
                        entry.longitude,
                        other.entry.latitude,
                        other.entry.longitude,
                    )
                    if gap > limit:
                        conflict = True
                        break
            if conflict:
                break
        if not conflict:
            kept.append(match)
    return kept


def _pick(matches: list[GazetteerMatch], levels: tuple[str, ...]) -> tuple[GazetteerMatch | None, list[GazetteerMatch]]:
    """在指定层级里挑候选。

    · 0 个 → None；
    · 只有一个实体 → 采用；
    · 多个实体时，只有当**最优候选的匹配强度严格高于其余**（整名匹配 vs 词干匹配、
      或名字明显更长）才采用；否则如实判为歧义，交给用户写全上级行政区。
    """
    bucket = [m for m in matches if m.entry.level in levels]
    if not bucket:
        return None, []
    best = bucket[0]
    others = [m for m in bucket if m.entry.geoname_id != best.entry.geoname_id]
    if not others:
        return best, []
    best_score = best.score
    runner_up = max(other.score for other in others)
    if best_score > runner_up:
        return best, []
    return None, bucket


def _ambiguous_payload(bucket: list) -> list[dict]:
    return [
        {
            "name": m.entry.name,
            "level": m.entry.level,
            "admin_path": list(m.entry.path),
            "source_url": m.entry.source_url,
        }
        for m in bucket[:8]
    ]


# ============================================================
# 入口
# ============================================================


def resolve_study_area(region_text: str, *, radius_km: float | None = None, allow_online: bool = True) -> StudyArea:
    """把用户输入的地区解析成明确的研究区；解析不出来就如实说明，不猜地点。"""
    text = (region_text or "").strip()
    if not text:
        return StudyArea(
            region_input="",
            resolved=False,
            reason="未提供研究地区；没有地区就无法确定研究范围，也不会退化成全国目录",
        )

    try:
        table = _table_point(text, allow_online=allow_online)
    except RuntimeError as exc:
        return StudyArea(region_input=text, resolved=False, reason=str(exc))

    gazetteer = None
    try:
        from aegis.agents.hazards.data_agent.tools.gazetteer import load_gazetteer

        gazetteer = load_gazetteer()
    except Exception as exc:  # 地名录不可用不影响既有 36 县点
        import logging

        logging.getLogger(__name__).warning("[StudyArea] 地名录不可用：%s", exc)

    matches = _consistent_matches(_drop_place_shadows(gazetteer.match(text), gazetteer)) if gazetteer is not None else []
    requested = infer_level(text, str((table or {}).get("level") or ""))

    # ---------- 按"用户要的那一级"选来源 ----------
    chosen = None
    ambiguous: list = []
    source = ""
    if requested == "province":
        chosen, ambiguous = _pick(matches, ("province",))
        source = "gazetteer"
    elif requested == "city":
        chosen, ambiguous = _pick(matches, ("city",))
        source = "gazetteer" if chosen is not None else ""
        if chosen is None and not ambiguous and table is not None:
            chosen, source = None, "table"
    elif requested == "county":
        if table is not None:
            source = "table"
        else:
            chosen, ambiguous = _pick(matches, ("county",))
            source = "gazetteer"
    else:  # township / place
        chosen, ambiguous = _pick(matches, ("township", "place"))
        source = "gazetteer" if chosen is not None else ""

    if ambiguous:
        return StudyArea(
            region_input=text,
            resolved=False,
            reason=(f"『{text}』在地名录里命中多个同级候选，无法唯一定位；请写全上级行政区（如『XX市XX县XX乡』）——本系统不替你挑一个"),
            precision=PRECISION_UNRESOLVED,
            ambiguous_candidates=_ambiguous_payload(ambiguous),
        )

    # ---------- 县点表命中（保留既有行为；乡镇级落到县城算近似） ----------
    if source in ("table", "") and table is not None and chosen is None:
        matched_level = str(table.get("level") or "")
        level = requested if requested != "county" or matched_level else "county"
        warnings: list[str] = []
        precision = PRECISION_EXACT
        if level == "township":
            precision = PRECISION_APPROXIMATE
            warnings.append("输入的是乡镇/村级地点，但县点表只到县级；研究区按县城中心点处理，范围可能偏大")
        if level == "city" and matched_level in ("district", "county"):
            precision = PRECISION_APPROXIMATE
            warnings.append("输入的是地市级，但县点表只给到县级；研究区按地市驻地的县中心点处理")
        override = radius_km if radius_km and radius_km > 0 else _env_radius_override()
        if override:
            radius = float(override)
            basis = f"调用方/环境变量指定半径 {radius} km"
        else:
            radius = DEFAULT_RADIUS_KM.get(level, DEFAULT_RADIUS_KM["county"])
            basis = f"按行政层级『{level}』取默认半径 {radius} km" if radius else "省级范围不做点+半径的空间过滤"

        area = StudyArea(
            region_input=text,
            resolved=True,
            matched_name=str(table.get("matched_name") or ""),
            adcode=str(table.get("adcode") or ""),
            point_kind=str(table.get("point_kind") or "administrative_center"),
            level=level,
            center_latitude=float(table["latitude"]),
            center_longitude=float(table["longitude"]),
            radius_km=radius,
            radius_basis=basis,
            representativeness=(
                "研究区 = 行政中心点（县城/驻地）+ 半径的近似圆，**不是行政区面**；山区孕灾条件空间差异大，结论只代表该圆范围内的情况。"
            ),
            source_name=str(table.get("source_name") or "DataV GeoAtlas 行政区划中心点"),
            source_url=str(table.get("source_url") or ""),
            warnings=warnings,
            precision=precision,
            match_method="county_points_table",
            coordinate_semantics="administrative_center",
        )
        _attach_conflict(area, matches)
        _warn_extent(area, matches)
        return area

    # ---------- 地名录命中 ----------
    if chosen is None:
        consulted = ["县点表（36 个县点）"]
        if gazetteer is not None:
            consulted.append(f"GeoNames 地名录（{len(gazetteer.entries)} 条）")
        else:
            consulted.append("GeoNames 地名录（未装载）")
        return StudyArea(
            region_input=text,
            resolved=False,
            reason=f"『{text}』没有可追溯的坐标点；已查：{'、'.join(consulted)}。不猜相似地点，也不会退化成全国目录",
            precision=PRECISION_UNRESOLVED,
        )

    entry = chosen.entry
    meta = gazetteer.describe() if gazetteer is not None else {}
    level = entry.level if entry.level in _GAZETTEER_LEVELS else "place"
    warnings = []
    # 地名录的行政点与官方驻地可能不一致 → 一律近似
    precision = PRECISION_APPROXIMATE
    if entry.level == "place":
        warnings.append("命中的是居民点而非行政单元；研究区按该居民点 + 半径处理")

    override = radius_km if radius_km and radius_km > 0 else _env_radius_override()
    shape = "circle"
    bbox = list(entry.bbox) if entry.bbox else None
    if level == "province" and bbox and not override:
        # 省级用外接矩形（由下级点估算的近似范围），点+半径对省级没有意义
        shape = "bbox"
        radius = 0.0
        basis = "省级范围用外接矩形（由下级行政点估算的近似范围，不是行政边界）"
        warnings.append("省级研究区的范围是近似外接矩形，边界处可能略有出入")
    else:
        if override:
            radius = float(override)
            basis = f"调用方/环境变量指定半径 {radius} km"
        else:
            radius = DEFAULT_RADIUS_KM.get(level, DEFAULT_RADIUS_KM["county"]) or DEFAULT_RADIUS_KM["county"]
            basis = f"按行政层级『{level}』取默认半径 {radius} km"
        if level == "province" and not bbox:
            radius = max(radius, float(entry.extent_km or 0.0) * 1.05)
            basis = f"省级无外接矩形，退回中心点 + 由下级点估算的半径 {radius:.0f} km（近似）"

    area = StudyArea(
        region_input=text,
        resolved=True,
        matched_name=entry.name,
        adcode="",
        point_kind="geonames_point",
        level=level,
        center_latitude=entry.latitude,
        center_longitude=entry.longitude,
        radius_km=radius,
        radius_basis=basis,
        representativeness=(
            "研究区 = GeoNames 行政点/居民点 + 半径的近似圆（省级用外接矩形），**不是行政区面**；"
            "GeoNames 的行政点与官方驻地可能相差数十公里，结论只代表该范围内的情况。"
        ),
        source_name=str(meta.get("source_name") or "GeoNames"),
        source_url=entry.source_url or str(meta.get("source_url") or ""),
        warnings=warnings,
        precision=precision,
        match_method="geonames_gazetteer",
        coordinate_semantics="geonames_adm_point" if entry.level != "place" else "geonames_populated_place",
        admin_path=list(entry.path),
        shape=shape,
        bbox=bbox if shape == "bbox" else None,
        extent_km=entry.extent_km,
        licence=str(meta.get("licence") or ""),
        licence_url=str(meta.get("licence_url") or ""),
        source_version=str(meta.get("built_at") or ""),
    )
    _attach_conflict(area, matches)
    _warn_extent(area, matches)
    return area


def _same_unit(name_a: str, entry) -> bool:
    """两个来源是否指向同一个行政单元（按词干/别名比，不做模糊猜测）。"""
    from aegis.agents.hazards.data_agent.tools.gazetteer import _normalize, _stem

    a = _normalize(name_a)
    candidates = {_normalize(entry.name), *(_normalize(alias) for alias in entry.aliases)}
    if a in candidates:
        return True
    stem_a = _normalize(_stem(a))
    return bool(stem_a) and any(_normalize(_stem(candidate)) == stem_a for candidate in candidates)


def _attach_conflict(area: StudyArea, matches: list) -> None:
    """两个来源都命中同一实体时，如实记录坐标差异（不替用户选，只摊开）。"""
    if not matches or area.center_latitude is None or area.center_longitude is None:
        return
    for match in matches:
        entry = match.entry
        if entry.level != area.level:
            continue
        if not _same_unit(area.matched_name, entry):
            continue
        gap = distance_km(area.center_latitude, area.center_longitude, entry.latitude, entry.longitude)
        if gap >= 1.0:
            area.coordinate_conflict_km = round(gap, 2)
            area.alternate_point = {
                "source": "GeoNames",
                "latitude": entry.latitude,
                "longitude": entry.longitude,
                "source_url": entry.source_url,
            }
            area.warnings.append(
                f"两个来源对该地点的坐标相差约 {gap:.0f} km（当前采用 {area.source_name}；"
                "GeoNames 行政点与官方驻地可能不一致，已如实记录备查）"
            )
        return


def _warn_extent(area: StudyArea, matches: list) -> None:
    """研究区半径明显小于该行政单元范围时提醒（不擅自放大半径）。"""
    if area.shape != "circle" or not matches or area.radius_km <= 0:
        return
    for match in matches:
        entry = match.entry
        if entry.level != area.level or not entry.extent_km:
            continue
        if entry.extent_km > area.radius_km:
            area.extent_km = entry.extent_km
            area.warnings.append(
                f"该行政单元的范围约 {entry.extent_km:.0f} km，大于研究区半径 {area.radius_km:.0f} km；边缘区域可能落在研究区外"
            )
        return


def from_query_params(query_params: dict | None) -> StudyArea | None:
    """从 `load_real_events` 的 query_params 里取出研究区（没有就返回 None）。"""
    if not isinstance(query_params, dict):
        return None
    payload = query_params.get("study_area")
    if not isinstance(payload, dict):
        return None
    bbox = payload.get("bbox")
    return StudyArea(
        region_input=str(payload.get("region_input") or ""),
        resolved=bool(payload.get("resolved")),
        reason=str(payload.get("reason") or ""),
        matched_name=str(payload.get("matched_name") or ""),
        adcode=str(payload.get("adcode") or ""),
        point_kind=str(payload.get("point_kind") or ""),
        level=str(payload.get("level") or "unknown"),
        center_latitude=payload.get("center_latitude"),
        center_longitude=payload.get("center_longitude"),
        radius_km=float(payload.get("radius_km") or 0.0),
        radius_basis=str(payload.get("radius_basis") or ""),
        representativeness=str(payload.get("representativeness") or ""),
        source_name=str(payload.get("source_name") or ""),
        source_url=str(payload.get("source_url") or ""),
        warnings=list(payload.get("warnings") or []),
        precision=str(payload.get("precision") or PRECISION_UNRESOLVED),
        match_method=str(payload.get("match_method") or ""),
        coordinate_semantics=str(payload.get("coordinate_semantics") or ""),
        admin_path=list(payload.get("admin_path") or []),
        shape=str(payload.get("shape") or "circle"),
        bbox=[float(v) for v in bbox] if isinstance(bbox, list) and len(bbox) == 4 else None,
        extent_km=float(payload["extent_km"]) if payload.get("extent_km") is not None else None,
        licence=str(payload.get("licence") or ""),
        licence_url=str(payload.get("licence_url") or ""),
        source_version=str(payload.get("source_version") or ""),
        ambiguous_candidates=list(payload.get("ambiguous_candidates") or []),
        alternate_point=payload.get("alternate_point"),
        coordinate_conflict_km=float(payload["coordinate_conflict_km"]) if payload.get("coordinate_conflict_km") is not None else None,
    )


__all__ = [
    "DEFAULT_RADIUS_KM",
    "PRECISION_APPROXIMATE",
    "PRECISION_EXACT",
    "PRECISION_UNRESOLVED",
    "StudyArea",
    "distance_km",
    "from_query_params",
    "infer_level",
    "resolve_study_area",
]
