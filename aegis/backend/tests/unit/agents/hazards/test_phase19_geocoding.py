"""阶段 19 回归：地区解析能力扩展（产品化 P1）。

覆盖：
  - 省 / 市 / 县 / 乡镇 / 具体地点 五级都能定位；
  - 定位精度如实区分（精确=既有行政中心点表；近似=GeoNames 行政点/居民点）；
  - 结果带来源与许可（可追溯），两个来源坐标冲突时如实记录；
  - 无法定位时明确提示，且**不给任何坐标**、不退化成全国目录；
  - 同名歧义不猜：返回候选清单，由用户写全上级行政区；
  - 省级用外接矩形做空间过滤（不是"省级就不筛"）。
"""

from __future__ import annotations

from aegis.agents.hazards.data_agent.tools.gazetteer import load_gazetteer
from aegis.agents.hazards.data_agent.tools.real_data_source import load_real_events
from aegis.agents.hazards.data_agent.tools.request_area import (
    PRECISION_APPROXIMATE,
    PRECISION_EXACT,
    PRECISION_UNRESOLVED,
    _pick,
    resolve_study_area,
)


def _gazetteer_available() -> bool:
    return load_gazetteer() is not None


# ============================================================
# 五级都能定位
# ============================================================


def test_省级可定位且用外接矩形():
    area = resolve_study_area("西藏自治区")

    assert area.resolved is True
    assert area.level == "province"
    assert area.shape == "bbox"
    assert area.bbox and len(area.bbox) == 4
    assert area.spatial_filter_active is True
    assert area.precision == PRECISION_APPROXIMATE
    assert area.licence  # 许可随结果给出
    assert area.source_url


def test_市级可定位():
    area = resolve_study_area("林芝市")

    assert area.resolved is True
    assert area.level == "city"
    assert area.radius_km > 50.0
    assert area.match_method == "geonames_gazetteer"


def test_县级优先用既有行政中心点表():
    """36 个县点的兼容性：命中即"精确定位"，坐标与原来一致。"""
    area = resolve_study_area("西藏林芝市波密县")

    assert area.resolved is True
    assert area.level == "county"
    assert area.match_method == "county_points_table"
    assert area.precision == PRECISION_EXACT
    assert area.coordinate_semantics == "administrative_center"
    assert area.radius_km == 50.0


def test_点表之外的县用地名录并标近似():
    area = resolve_study_area("西藏自治区那曲市尼玛县")

    assert area.resolved is True
    assert area.level == "county"
    assert area.match_method == "geonames_gazetteer"
    assert area.precision == PRECISION_APPROXIMATE
    assert area.coordinate_semantics == "geonames_adm_point"
    assert area.admin_path


def test_乡镇可定位():
    area = resolve_study_area("波密县易贡乡")

    assert area.resolved is True
    assert area.level == "township"
    assert area.match_method == "geonames_gazetteer"
    assert area.radius_km < 50.0
    assert any("波密" in name for name in area.admin_path)


def test_具体地点可定位且半径最小():
    area = resolve_study_area("波密县扎木镇")

    assert area.resolved is True
    assert area.level in ("place", "township")
    assert area.radius_km <= 15.0


# ============================================================
# 精度、来源与冲突
# ============================================================


def test_两个来源的坐标差异被如实记录():
    """波密县：行政中心点表与 GeoNames 行政点相差数十公里——必须摊开，不能悄悄选一个。"""
    area = resolve_study_area("西藏林芝市波密县")

    assert area.match_method == "county_points_table"
    assert area.coordinate_conflict_km is not None and area.coordinate_conflict_km > 1.0
    assert area.alternate_point and area.alternate_point["source"] == "GeoNames"
    assert any("相差" in warning for warning in area.warnings)


def test_结果带可追溯来源与许可():
    area = resolve_study_area("西藏自治区那曲市尼玛县")

    assert "GeoNames" in area.source_name
    assert area.source_url.startswith("https://www.geonames.org/")
    assert area.licence == "CC BY 4.0"
    assert area.licence_url


def test_行政单元范围大于研究区半径时给提醒():
    area = resolve_study_area("西藏自治区那曲市尼玛县")

    assert area.extent_km is not None
    assert any("边缘区域" in warning for warning in area.warnings)


# ============================================================
# 不猜地点
# ============================================================


def test_无法定位时不给坐标并说明查过哪些来源():
    area = resolve_study_area("火星上的某个地方")

    assert area.resolved is False
    assert area.precision == PRECISION_UNRESOLVED
    assert area.center_latitude is None and area.center_longitude is None
    assert area.spatial_filter_active is False
    assert "县点表" in area.reason and "GeoNames" in area.reason


def test_同名歧义不猜而是列出候选():
    """同层级多个实体、且匹配强度一样时必须判歧义（不挑一个）。"""

    class _Entry:
        def __init__(self, gid: int, name: str):
            self.geoname_id = gid
            self.name = name
            self.level = "county"
            self.path = (name,)
            self.source_url = f"https://www.geonames.org/{gid}"

    class _Match:
        def __init__(self, entry, alias: str):
            self.entry = entry
            self.alias = alias
            self.matched_stem = False

        @property
        def score(self):
            return (1, len(self.alias), 2)

    matches = [_Match(_Entry(1, "甲县"), "甲县"), _Match(_Entry(2, "乙县"), "乙县")]
    chosen, ambiguous = _pick(matches, ("county",))

    assert chosen is None
    assert len(ambiguous) == 2


def test_匹配强度明显更高时才采用():
    class _Entry:
        def __init__(self, gid: int, name: str):
            self.geoname_id = gid
            self.name = name
            self.level = "county"
            self.path = (name,)
            self.source_url = ""

    class _Match:
        def __init__(self, entry, alias: str, stem: bool):
            self.entry = entry
            self.alias = alias
            self.matched_stem = stem

        @property
        def score(self):
            return (0 if self.matched_stem else 1, len(self.alias), 2)

    strong = _Match(_Entry(1, "波密县"), "波密县", False)
    weak = _Match(_Entry(2, "波密"), "波密", True)
    chosen, ambiguous = _pick([strong, weak], ("county",))

    assert chosen is strong and ambiguous == []


# ============================================================
# 空间过滤：省级用外接矩形
# ============================================================


def test_省级研究区按外接矩形过滤目录():
    area = resolve_study_area("西藏自治区")
    result = load_real_events("landslide", {"scope": "china", "region": "西藏自治区", "study_area": area.as_dict()})

    assert result["region_filter"]["mode"] == "spatial"
    assert result["region_filter"]["study_area"]["shape"] == "bbox"
    lon_min, lat_min, lon_max, lat_max = area.bbox
    for event in result["events"]:
        assert lon_min <= event["longitude"] <= lon_max
        assert lat_min <= event["latitude"] <= lat_max


def test_无法定位时目录不产出事件():
    area = resolve_study_area("火星上的某个地方")
    result = load_real_events("landslide", {"scope": "china", "region": "火星上的某个地方", "study_area": area.as_dict()})

    assert result["data_source"] == "region_unresolved"
    assert result["total_count"] == 0


# ============================================================
# 地名录本身
# ============================================================


def test_地名录可装载且带许可信息():
    gazetteer = load_gazetteer()

    assert gazetteer is not None
    meta = gazetteer.describe()
    assert meta["licence"] == "CC BY 4.0"
    assert meta["source_url"].startswith("https://download.geonames.org/")
    assert meta["entry_count"] > 10000
    assert gazetteer.is_administrative_name("林芝市") is True
