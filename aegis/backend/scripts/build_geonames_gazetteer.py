"""把 GeoNames 中国 dump 构建成项目内的**离线地名录**（阶段 19 / P1）。

【为什么】
  研究区解析原来只有 36 个县点（DataV 行政中心点）。要支持省/市/县/乡镇与具体地点，
  需要一份**真实、可追溯、许可清晰**的地名数据。GeoNames 是 CC BY 4.0 的公开地名库，
  中国 dump（`CN.zip`）含 ADM1–ADM4（省/市/县/乡镇）与居民点，带坐标与多语言别名。

【输入】GeoNames dump（`CN.zip` 或解压后的 `CN.txt`），列为：
  geonameid, name, asciiname, alternatenames, lat, lon, feature class, feature code,
  country, cc2, admin1..admin4 codes, population, elevation, dem, timezone, modification date

【输出】一份精简 JSON（默认写到 `backend/data/geocode/geonames_cn_gazetteer.json`）：
  只保留行政区（ADM1–ADM4）与达到人口阈值的居民点；每个条目带
  中文名、别名、坐标、行政层级、**上级行政路径**、来源链接（geonames.org/<id>），
  行政区另带由下级点算出的 **bbox / extent_km**（近似，说明"点+半径"代表性有多大）。

【红线】
  · 只做**筛选与重排**，不修改任何坐标、不推断缺失坐标；
  · 中文名取自 dump 自带的 name/alternatenames；取不到就如实标 `name_zh_missing`，
    **不翻译、不拼音回填**；
  · bbox/extent 由下级点估算，条目里写明是近似，不是行政边界。

【运行】（下载的归档按不可信数据处理：单独目录、隔离模式运行）
    python -I scripts/build_geonames_gazetteer.py --input <CN.zip|CN.txt> --output <json>
"""

from __future__ import annotations

import argparse
import io
import json
import math
import zipfile
from datetime import datetime, timezone
from pathlib import Path

SOURCE_NAME = "GeoNames 中国 dump（CN.zip）"
SOURCE_URL = "https://download.geonames.org/export/dump/CN.zip"
LICENCE = "CC BY 4.0"
LICENCE_URL = "https://creativecommons.org/licenses/by/4.0/"
ATTRIBUTION = "GeoNames (https://www.geonames.org/)"

#: feature code → 本项目的层级口径
_LEVEL_BY_FCODE = {
    "ADM1": "province",
    "ADM2": "city",
    "ADM3": "county",
    "ADM4": "township",
    "ADMD": "district",
}

#: 行政区在本国编码体系里的深度（ADM1=省 … ADM4=乡镇）
_DEPTH_BY_FCODE = {"ADM1": 1, "ADM2": 2, "ADM3": 3, "ADM4": 4}

_CJK_RANGES = ((0x4E00, 0x9FFF), (0x3400, 0x4DBF), (0xF900, 0xFAFF))


def _has_cjk(text: str) -> bool:
    return any(any(start <= ord(ch) <= end for start, end in _CJK_RANGES) for ch in text)


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(a)))


def _open_rows(path: Path):
    """从 zip 或纯文本里逐行读 dump（不落地解压文件）。"""
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as archive:
            member = next(name for name in archive.namelist() if name.upper().endswith("CN.TXT"))
            with archive.open(member) as handle:
                for raw in io.TextIOWrapper(handle, encoding="utf-8", errors="replace"):
                    yield raw.rstrip("\n").split("\t")
    else:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for raw in handle:
                yield raw.rstrip("\n").split("\t")


def _zh_names(name: str, alternates: str) -> list[str]:
    """dump 自带的中文名（name 或 alternatenames 里的 CJK 项）；不翻译。"""
    names: list[str] = []
    if name and _has_cjk(name):
        names.append(name)
    for token in (alternates or "").split(","):
        token = token.strip()
        if token and _has_cjk(token) and token not in names:
            names.append(token)
    return names


def _read_hierarchy(path: Path) -> dict[int, int]:
    """hierarchy.txt（parentId, childId, type）→ child → parent（只取 ADM 关系）。"""
    parents: dict[int, int] = {}
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as archive:
            member = next(name for name in archive.namelist() if name.lower().endswith("hierarchy.txt"))
            with archive.open(member) as handle:
                for raw in io.TextIOWrapper(handle, encoding="utf-8", errors="replace"):
                    columns = raw.rstrip(chr(10)).split(chr(9))
                    if len(columns) >= 3 and columns[2] == "ADM":
                        parents[int(columns[1])] = int(columns[0])
    else:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for raw in handle:
                columns = raw.rstrip(chr(10)).split(chr(9))
                if len(columns) >= 3 and columns[2] == "ADM":
                    parents[int(columns[1])] = int(columns[0])
    return parents


def build(input_path: Path, output_path: Path, min_population: int, hierarchy_path: Path | None = None) -> dict:
    rows: list[dict] = []
    for columns in _open_rows(input_path):
        if len(columns) < 19:
            continue
        feature_class = columns[6]
        feature_code = columns[7]
        if feature_class not in ("A", "P"):
            continue
        if feature_class == "P":
            population = int(columns[14] or 0)
            is_admin_seat = feature_code.startswith("PPLA")
            if not is_admin_seat and population < min_population:
                continue
        try:
            latitude = float(columns[4])
            longitude = float(columns[5])
        except ValueError:
            continue
        names = _zh_names(columns[1], columns[3])
        rows.append(
            {
                "id": int(columns[0]),
                "name": columns[1],
                "ascii": columns[2],
                "zh": names,
                "aliases": [token.strip() for token in (columns[3] or "").split(",") if token.strip()],
                "lat": latitude,
                "lon": longitude,
                "fclass": feature_class,
                "fcode": feature_code,
                "a1": columns[10],
                "a2": columns[11],
                "a3": columns[12],
                "a4": columns[13],
                "pop": int(columns[14] or 0),
                "modified": columns[18],
            }
        )

    # ---------- 行政层级索引 ----------
    # 优先用 hierarchy（parent→child，权威）；没有 hierarchy 时退回 admin 代码回溯
    # （dump 里 ADM4 只带 admin1，父县要靠 hierarchy 才拿得到——拿不到就不猜）。
    by_id = {row["id"]: row for row in rows}
    parent_of = _read_hierarchy(hierarchy_path) if hierarchy_path else {}
    adm_by_code: dict[tuple[str, ...], dict] = {}
    for row in rows:
        if row["fclass"] != "A" or row["fcode"] not in _DEPTH_BY_FCODE:
            continue
        codes = (row["a1"], row["a2"], row["a3"], row["a4"])
        key = tuple(code for code in codes[: _DEPTH_BY_FCODE[row["fcode"]]] if code)
        if key:
            adm_by_code.setdefault(key, row)

    def _path_for(row: dict) -> list[dict]:
        """回溯上级行政区（取不到就停，不猜）。"""
        chain: list[dict] = []
        if parent_of:
            node_id = parent_of.get(row["id"])
            guard = 0
            while node_id is not None and guard < 8:
                node = by_id.get(node_id)
                if node is None:
                    break
                if node["fclass"] == "A" and node["fcode"] != "PCLI" and node is not row:
                    chain.append(node)
                node_id = parent_of.get(node_id)
                guard += 1
            chain.reverse()
            if chain:
                return chain
        codes = [row["a1"], row["a2"], row["a3"], row["a4"]]
        for depth in range(1, 5):
            key = tuple(code for code in codes[:depth] if code)
            if not key:
                continue
            node = adm_by_code.get(key)
            if node is not None and node is not row and node not in chain:
                chain.append(node)
        return chain

    # 每条记录的完整父级链（含推导出来的父级）——范围估算与条目路径都用它
    # ---------- 路径补全（父级缺失时用最近的县中心点，**明确标注为推导**） ----------
    # GeoNames 的中国 ADM4（乡镇）大多不带父级：hierarchy 里只有 73 条有 ADM 关系，
    # admin 代码里也只有极少数填了 admin2/admin3。没有父级就无法做"上级一致性"校验。
    # 这里用**最近的县中心点**补父级，并在条目上写明 `path_method=nearest_county_centre`——
    # 坐标本身仍是 GeoNames 原始值，父级只是推导出来的元数据，调用方据此决定信任度。
    counties = [row for row in rows if row["fclass"] == "A" and row["fcode"] == "ADM3"]
    county_by_id = {row["id"]: row for row in counties}
    _NEAREST_LIMIT_KM = 200.0

    #: 各级行政区"应当有几个上级"（ADM1=0 个上级 … ADM4=3 个上级）
    _EXPECTED_ANCESTORS = {"ADM1": 0, "ADM2": 1, "ADM3": 2, "ADM4": 3}

    def _complete_path(row: dict, chain: list[dict]) -> tuple[list[dict], str]:
        if row["fclass"] == "A" and row["fcode"] in _DEPTH_BY_FCODE:
            # 父级必须**真的齐**才算权威：ADM4 常常只有 admin1，父级缺了就不能当权威路径
            complete = len(chain) >= _EXPECTED_ANCESTORS.get(row["fcode"], 0)
            if parent_of.get(row["id"]) or complete:
                return chain, ("hierarchy" if parent_of.get(row["id"]) else "admin_codes")
        elif chain and any(node["fcode"] == "ADM3" for node in chain):
            return chain, "hierarchy" if parent_of.get(row["id"]) else "admin_codes"
        best = None
        for county in counties:
            gap = _distance_km(row["lat"], row["lon"], county["lat"], county["lon"])
            if gap <= _NEAREST_LIMIT_KM and (best is None or gap < best[0]):
                best = (gap, county)
        if best is None:
            return chain, "partial"
        county_chain = _path_for(best[1])
        return [*county_chain, best[1]], "nearest_county_centre"

    completed = {row["id"]: _complete_path(row, _path_for(row)) for row in rows}

    # ---------- 行政区范围（由下级点估算，标注为近似） ----------
    extents: dict[int, dict] = {}
    for row in rows:
        chain = completed[row["id"]][0]
        for node in chain:
            bucket = extents.setdefault(node["id"], {"lon_min": row["lon"], "lat_min": row["lat"], "lon_max": row["lon"], "lat_max": row["lat"], "children": 0})
            bucket["lon_min"] = min(bucket["lon_min"], row["lon"])
            bucket["lat_min"] = min(bucket["lat_min"], row["lat"])
            bucket["lon_max"] = max(bucket["lon_max"], row["lon"])
            bucket["lat_max"] = max(bucket["lat_max"], row["lat"])
            bucket["children"] += 1

    # 行政单元的名字/别名集合：居民点若带有与行政单元重名的别名（如县城"扎木"带别名"波密县"），
    # 在匹配时会以错误的层级命中，这里在构建期剔除。
    adm_names: set[str] = set()
    for row in rows:
        if row["fclass"] == "A" and row["fcode"] in _LEVEL_BY_FCODE:
            adm_names.add(row["name"])
            adm_names.update(row["zh"])
            adm_names.update(row["aliases"])

    entries: list[dict] = []
    zh_missing = 0
    for row in rows:
        chain, path_method = completed[row["id"]]
        if row["fclass"] == "A" and row["fcode"] in _LEVEL_BY_FCODE:
            level = _LEVEL_BY_FCODE[row["fcode"]]
        else:
            level = "place"
        name = row["zh"][0] if row["zh"] else row["name"]
        if not row["zh"]:
            zh_missing += 1
        aliases = []
        is_adm = row["fclass"] == "A" and row["fcode"] in _LEVEL_BY_FCODE
        for candidate in row["zh"][1:] + row["aliases"]:
            if not candidate or candidate in aliases or candidate == name:
                continue
            if not is_adm and candidate in adm_names:
                continue  # 与行政单元重名的别名不参与匹配（层级会错）
            aliases.append(candidate)
        entry = {
            "id": row["id"],
            "name": name,
            "ascii": row["ascii"],
            "aliases": aliases[:8],
            "lat": round(row["lat"], 6),
            "lon": round(row["lon"], 6),
            "level": level,
            "fcode": row["fcode"],
            "path": [node["zh"][0] if node["zh"] else node["name"] for node in chain] + [name],
            "path_method": path_method,
            "codes": [code for code in (row["a1"], row["a2"], row["a3"], row["a4"]) if code],
            "pop": row["pop"],
            "source_url": f"https://www.geonames.org/{row['id']}",
            "name_zh_missing": not row["zh"],
        }
        extent = extents.get(row["id"])
        if extent and extent["children"] > 1:
            entry["bbox"] = [
                round(extent["lon_min"], 5),
                round(extent["lat_min"], 5),
                round(extent["lon_max"], 5),
                round(extent["lat_max"], 5),
            ]
            entry["extent_km"] = round(
                max(
                    _distance_km(row["lat"], row["lon"], row["lat"], extent["lon_min"]),
                    _distance_km(row["lat"], row["lon"], row["lat"], extent["lon_max"]),
                    _distance_km(row["lat"], row["lon"], extent["lat_min"], row["lon"]),
                    _distance_km(row["lat"], row["lon"], extent["lat_max"], row["lon"]),
                ),
                2,
            )
            entry["children"] = extent["children"]
        entries.append(entry)

    payload = {
        "schema": "aegis.geocode.geonames_cn.v1",
        "source_name": SOURCE_NAME,
        "source_url": SOURCE_URL,
        "licence": LICENCE,
        "licence_url": LICENCE_URL,
        "attribution": ATTRIBUTION,
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "min_population": min_population,
        "note": (
            "只保留行政区（ADM1–ADM4）与行政驻地/人口达标居民点；坐标为 GeoNames 原始坐标，"
            "未做任何修正。bbox/extent_km 由下级点估算，是近似范围，**不是行政边界**。"
        ),
        "entry_count": len(entries),
        "zh_name_missing": zh_missing,
        "entries": entries,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description="GeoNames 中国 dump → 离线地名录")
    parser.add_argument("--input", required=True, help="CN.zip 或 CN.txt 的路径")
    parser.add_argument("--output", required=True, help="输出 JSON 路径")
    parser.add_argument("--min-population", type=int, default=1000, help="居民点人口下限（行政驻地不受此限）")
    parser.add_argument("--hierarchy", default="", help="hierarchy.zip / hierarchy.txt（父级关系；强烈建议提供）")
    args = parser.parse_args()

    payload = build(
        Path(args.input),
        Path(args.output),
        args.min_population,
        Path(args.hierarchy) if args.hierarchy else None,
    )
    levels: dict[str, int] = {}
    for entry in payload["entries"]:
        levels[entry["level"]] = levels.get(entry["level"], 0) + 1
    print(f"entries={payload['entry_count']} zh_missing={payload['zh_name_missing']} levels={levels}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
