"""离线地名录（阶段 19 / P1）：GeoNames 中国 dump 的精简版 + 确定性匹配。

【为什么】
  研究区解析原来只有 36 个县点。地名录把覆盖面扩到省/市/县/乡镇与主要居民点，
  数据来自 GeoNames（CC BY 4.0），每条都带来源链接（`https://www.geonames.org/<id>`），
  可追溯、可复核。

【匹配口径（不许猜）】
  1. 只做**确定性子串匹配**：地名录里的名字/别名（或去掉行政后缀的词干）出现在
     用户输入里才算命中；不做模糊、不做"最近似"、不按距离挑一个。
  2. 同名歧义不猜：过滤后仍有多个同级候选时，返回 `ambiguous`，由上层如实提示
     "请写全上级行政区"，而不是随便挑一个。
  3. 上级一致性：候选的上级行政单元必须与输入里出现的上级一致，否则剔除
     （防止"林芝"这个地名在外省也有时被误命中）。

【坐标口径】
  GeoNames 的行政点与官方驻地**可能相差数十公里**（实测波密县相差约 35 km），
  因此地名录命中的行政点一律标 `coordinate_semantics="geonames_adm_point"`，
  上层据此判为"近似定位"；只有既有的 36 县点表（DataV 行政中心点）算"精确定位"。
"""

from __future__ import annotations

import json
import logging
import math
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("aegis.agents.hazards.data_agent.tools.gazetteer")

#: 行政后缀（用于"词干"匹配：用户写"林芝市"、库里有"林芝地区"也能对上）
_ADMIN_SUFFIXES = (
    "特别行政区",
    "自治区",
    "自治州",
    "自治县",
    "自治旗",
    "地区",
    "省",
    "市",
    "州",
    "县",
    "区",
    "旗",
    "乡",
    "镇",
    "街道",
    "办事处",
    "村",
    "沟",
)

#: 层级顺序（越靠后越具体）
LEVEL_ORDER = ("province", "city", "county", "township", "place")


def _normalize(text: str) -> str:
    """全角→半角、去空白；不做任何语义改写。"""
    return "".join(unicodedata.normalize("NFKC", str(text or "")).split())


def _stem(name: str) -> str:
    """去掉行政后缀的词干（长度不足 2 就返回空串——太短的词干不参与匹配）。"""
    for suffix in _ADMIN_SUFFIXES:
        if name.endswith(suffix) and len(name) - len(suffix) >= 2:
            return name[: -len(suffix)]
    return ""


@dataclass(frozen=True)
class GazetteerEntry:
    """一条地名记录（GeoNames 原始字段，未做任何坐标修正）。"""

    geoname_id: int
    name: str
    ascii_name: str
    aliases: tuple[str, ...]
    latitude: float
    longitude: float
    level: str
    feature_code: str
    path: tuple[str, ...]
    #: 父级路径怎么来的：hierarchy / admin_codes（权威）/ nearest_county_centre（推导）/ partial（缺父级）
    path_method: str = ""
    bbox: tuple[float, float, float, float] | None = None
    extent_km: float | None = None
    population: int = 0
    source_url: str = ""
    name_zh_missing: bool = False

    @property
    def ancestors(self) -> tuple[str, ...]:
        """上级行政单元名（不含自身）。"""
        return self.path[:-1] if len(self.path) > 1 else ()


@dataclass
class GazetteerMatch:
    entry: GazetteerEntry
    alias: str
    matched_stem: bool = False

    @property
    def score(self) -> tuple[int, int, int]:
        """排序键：整名优先于词干、长名优先、层级越具体越优先。"""
        return (
            0 if self.matched_stem else 1,
            len(self.alias),
            LEVEL_ORDER.index(self.entry.level) if self.entry.level in LEVEL_ORDER else 0,
        )


@dataclass
class Gazetteer:
    entries: list[GazetteerEntry] = field(default_factory=list)
    source_name: str = ""
    source_url: str = ""
    licence: str = ""
    licence_url: str = ""
    attribution: str = ""
    built_at: str = ""
    _alias_index: dict[str, list[int]] = field(default_factory=dict, repr=False)
    _stem_index: dict[str, list[int]] = field(default_factory=dict, repr=False)
    #: 行政单元（省/市/县/乡镇）的名字、别名与词干——居民点若以这些名字出现，
    #: 应当由行政单元承接，而不是以"居民点"层级命中（如林芝市驻地"八一"带别名"林芝市"）。
    _adm_names: set[str] = field(default_factory=set, repr=False)

    # ------------------------------------------------------------------ 装载
    @classmethod
    def from_payload(cls, payload: dict) -> Gazetteer:
        entries: list[GazetteerEntry] = []
        for raw in payload.get("entries") or []:
            if not isinstance(raw, dict):
                continue
            try:
                latitude = float(raw["lat"])
                longitude = float(raw["lon"])
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if not (math.isfinite(latitude) and math.isfinite(longitude) and abs(latitude) <= 90 and abs(longitude) <= 180):
                continue
            bbox = raw.get("bbox")
            entries.append(
                GazetteerEntry(
                    geoname_id=int(raw.get("id") or 0),
                    name=str(raw.get("name") or ""),
                    ascii_name=str(raw.get("ascii") or ""),
                    aliases=tuple(str(a) for a in (raw.get("aliases") or []) if a),
                    latitude=latitude,
                    longitude=longitude,
                    level=str(raw.get("level") or "place"),
                    feature_code=str(raw.get("fcode") or ""),
                    path=tuple(str(p) for p in (raw.get("path") or []) if p),
                    path_method=str(raw.get("path_method") or ""),
                    bbox=(float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
                    if isinstance(bbox, list) and len(bbox) == 4
                    else None,
                    extent_km=float(raw["extent_km"]) if raw.get("extent_km") is not None else None,
                    population=int(raw.get("pop") or 0),
                    source_url=str(raw.get("source_url") or ""),
                    name_zh_missing=bool(raw.get("name_zh_missing")),
                )
            )
        gazetteer = cls(
            entries=entries,
            source_name=str(payload.get("source_name") or ""),
            source_url=str(payload.get("source_url") or ""),
            licence=str(payload.get("licence") or ""),
            licence_url=str(payload.get("licence_url") or ""),
            attribution=str(payload.get("attribution") or ""),
            built_at=str(payload.get("built_at") or ""),
        )
        gazetteer._build_index()
        return gazetteer

    def _build_index(self) -> None:
        alias_index: dict[str, list[int]] = {}
        stem_index: dict[str, list[int]] = {}
        adm_names: set[str] = set()
        for index, entry in enumerate(self.entries):
            names = {entry.name, entry.ascii_name, *entry.aliases}
            if entry.level != "place":
                for name in names:
                    normalized = _normalize(name)
                    if len(normalized) >= 2:
                        adm_names.add(normalized)
                    stem = _normalize(_stem(normalized))
                    if stem:
                        adm_names.add(stem)
            for name in names:
                normalized = _normalize(name)
                if len(normalized) < 2:
                    continue
                alias_index.setdefault(normalized, []).append(index)
                stem = _normalize(_stem(normalized))
                if stem and len(stem) >= 2:
                    stem_index.setdefault(stem, []).append(index)
        self._alias_index = alias_index
        self._stem_index = stem_index
        self._adm_names = adm_names

    def is_administrative_name(self, alias: str) -> bool:
        """这个名字（或它的词干）是不是某个行政单元的名字。"""
        normalized = _normalize(alias)
        if normalized in self._adm_names:
            return True
        stem = _normalize(_stem(normalized))
        return bool(stem) and stem in self._adm_names

    # ------------------------------------------------------------------ 查询
    def match(self, text: str) -> list[GazetteerMatch]:
        """输入文本里出现了哪些地名（确定性匹配；不做模糊、不猜）。"""
        normalized = _normalize(text)
        if not normalized:
            return []
        matches: list[GazetteerMatch] = []
        seen: set[tuple[int, str]] = set()
        for alias, indices in self._alias_index.items():
            if alias not in normalized:
                continue
            for index in indices:
                key = (index, alias)
                if key in seen:
                    continue
                seen.add(key)
                matches.append(GazetteerMatch(entry=self.entries[index], alias=alias, matched_stem=False))
        for stem, indices in self._stem_index.items():
            if stem not in normalized:
                continue
            for index in indices:
                key = (index, stem)
                if key in seen:
                    continue
                seen.add(key)
                matches.append(GazetteerMatch(entry=self.entries[index], alias=stem, matched_stem=True))
        matches.sort(key=lambda item: item.score, reverse=True)
        return matches

    def describe(self) -> dict:
        """来源与许可（写进解析结果，供报告引用）。"""
        return {
            "source_name": self.source_name,
            "source_url": self.source_url,
            "licence": self.licence,
            "licence_url": self.licence_url,
            "attribution": self.attribution,
            "built_at": self.built_at,
            "entry_count": len(self.entries),
        }


# ---------------------------------------------------------------------- 装载入口
_CACHE: Gazetteer | None = None
_CACHE_PATH: Path | None = None


def default_path() -> Path:
    import os

    configured = (os.environ.get("AEGIS_GEOCODE_GAZETTEER_FILE") or "").strip()
    if configured:
        return Path(configured)
    cwd_path = Path("data/geocode/geonames_cn_gazetteer.json")
    if cwd_path.exists():
        return cwd_path
    # src/aegis/agents/hazards/data_agent/tools → backend
    return Path(__file__).resolve().parents[6] / "data" / "geocode" / "geonames_cn_gazetteer.json"


def load_gazetteer(path: Path | None = None) -> Gazetteer | None:
    """懒装载 + 进程内缓存；文件不存在或损坏时返回 None（由调用方如实记为不可用）。"""
    global _CACHE, _CACHE_PATH
    target = path or default_path()
    if _CACHE is not None and target == _CACHE_PATH:
        return _CACHE
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        log.info("[Gazetteer] 地名录不存在：%s", target)
        return None
    except (OSError, ValueError) as exc:
        log.warning("[Gazetteer] 地名录读取失败：%s", exc)
        return None
    gazetteer = Gazetteer.from_payload(payload)
    _CACHE, _CACHE_PATH = gazetteer, target
    return gazetteer


def reset_cache() -> None:
    """测试用：清掉进程内缓存。"""
    global _CACHE, _CACHE_PATH
    _CACHE, _CACHE_PATH = None, None


__all__ = [
    "LEVEL_ORDER",
    "Gazetteer",
    "GazetteerEntry",
    "GazetteerMatch",
    "default_path",
    "load_gazetteer",
    "reset_cache",
]
