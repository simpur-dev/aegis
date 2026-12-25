# 历史降水数据

地图启动后从本目录读取日雨量和县域小时回放。两类历史数据都保留原始日期与缺测，单位和来源随图层显示。

| 文件 | 日期 | 内容 |
| --- | --- | --- |
| `map_rain/2020.json` 至 `map_rain/2024.json` | 2020–2024 | 从 CHM_PRE V2.1.1 裁出的吉隆 0.1° 格网，保留缺测，按年存放 |
| `station_daily.csv` | 2020–2022 | 三个县域代表点所在最近格点的逐日累计降水，单位 mm |
| `openmeteo/openmeteo_hourly.csv` | 2026-11-19 至 2026-11-20 UTC | Open-Meteo Historical Weather API 的小时累计降水，保留三个代表点的原始取样时间 |
| `map_rain/case/gyirong-era5.json` | 2026-08-24 至 28（UTC+8） | 吉隆案例的 ERA5 同期气象背景，120 个小时与 2 个参考位置，包含处理回执 |
| `stations.csv`、`stations.provenance.jsonl` | — | 县域代表点坐标、标识和来源，供地图定位与取样复现 |
| `county_points.json` | 2026-12-13 抓取 | 西藏 36 个县域的**行政中心点**坐标（DataV 行政区划边界），供在线降水按区域取数；`center` 不是县域面平均 |

逐日日期表示该日北京时间 20:00 结束的 24 小时累计。吉隆格网沿用原始间距，数值四舍五入到 0.01 mm。县域代表点统一用最近格点取样。

## 来源与许可

- **CHM_PRE V2.1.1** 由 Jinlong Hu、Chiyuan Miao、Qi Zhang 发布，原始数据及本项目的裁切和派生表按 CC BY 4.0 使用。 [Zenodo 原始数据与引用](https://doi.org/10.5281/zenodo.20378336) · [数据论文](https://doi.org/10.5194/essd-17-3987-2025) · [许可条款](https://creativecommons.org/licenses/by/4.0/)
- **Open-Meteo** 小时降水取自 Historical Weather API 的 `precipitation`，使用 UTC 时间并汇总为 CSV，数据许可为 CC BY 4.0。 [Open-Meteo 历史天气](https://open-meteo.com/en/docs/historical-weather-api) · [数据许可](https://open-meteo.com/en/terms)
- **县域代表点** 来自 Wikidata，按 CC0 1.0 发布。逐点来源见 `stations.provenance.jsonl`。 [Wikidata 数据许可](https://www.wikidata.org/wiki/Wikidata:Licensing)
- **在线逐小时降水** 走 Open-Meteo `forecast` 接口的 `past_days`（近期回算，不是气象站实测、也不是预报），`rain` 单位 mm，许可 CC BY 4.0。 [Open-Meteo 预报接口](https://open-meteo.com/en/docs) · [许可条款](https://open-meteo.com/en/terms)
- **县域行政中心点** 来自 DataV GeoAtlas 行政区划边界（阿里云），仅用于把区域名对到可查询坐标，不是降水观测；记录见 `county_points.json` 的 `source_urls` 与 `fetched_at`。

## 重新生成吉隆格网

五份原始 NetCDF 和 `SHA256SUMS.txt` 可在 [GitHub Releases](https://github.com/simpur-dev/aegis/releases/tag/chm-pre-v2-2020-2024) 下载。将原件放在 `backend/data/precip/chm_pre_v2/daily/` 即可运行派生脚本。

从仓库根目录运行下列命令。派生脚本需要后端 Python 环境的 `[data]` 扩展。

```bash
python backend/scripts/fetch_precip_chmpre.py --files daily --years 2020-2024 --channel zenodo
python backend/scripts/derive_map_rain.py
```

## 吉隆案例同期降水

在 `backend/` 下运行：

```bash
uv run python scripts/derive_gyirong_case_rain.py
uv run --extra data python scripts/derive_gyirong_case_rain.py --imerg-dir /path/to/authorized-subsets
```

ERA5 由 Open-Meteo 提供，保留原始 JSON、请求与实际格点坐标，以及每个小时的时段。使用 `--era5-raw` 可用已保存的原始响应复算。

IMERG 使用 NASA GES DISC 的 `GPM_3IMERGHHL.07`。通过 Earthdata Login 获取吉隆范围 `85.0–86.0°E, 27.9–28.7°N` 的 `precipitation` NetCDF/HDF5 子集，保留上游文件名。按 UTC 选取 2026-08-23 16:00（含）到 2026-08-28 16:00（开区间）的 240 个半小时帧。脚本核对时间、单位和格网后发布归档。原件可留在采集环境，部署前可将规范化产物放入运行目录。 [NASA 数据入口](https://gpm.nasa.gov/node/3322)

地图读取 `GET /api/v1/map/rain/case/gyirong`。IMERG 格网暂不可用时，地图使用已核验的同期 ERA5 点位曲线。两种资料均按气象背景展示。
