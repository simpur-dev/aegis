# 区域风险简报数据

`county_terrain.json` 是区域风险简报里「驻地周边地形」一节的数据源：36 个县区行政中心点
周边 8 km 窗口的海拔与坡度统计。

| 项目 | 口径 |
| --- | --- |
| 高程来源 | Mapzen Terrain Tiles / Skadi（AWS Open Data，1 角秒约 30 m，`.hgt.gz`） |
| 窗口 | 以 `data/precip/county_points.json` 的县域行政中心点为圆心、半径 8 km；**不是全县范围** |
| 坡度 | 共享 Horn 3×3 差分（度）；窗口内全部有效格点参与统计，空洞不插值、不补 0 |
| 高程统计 | 窗口内有效格点最小/最大/均值/中位（米） |
| 坡度分布 | `<15°`、`15–30°`、`30–45°`、`≥45°` 四档面积占比 |
| 生成时间 | 见文件 `computed_at`；原始瓦片不入仓库 |

## 来源与署名

- 地形数据由 [Mapzen Terrain Tiles](https://github.com/tilezen/joerd/blob/master/docs/attribution.md) 提供（AWS Open Data Registry，Skadi 桶）。
- 地方瓦片清单与 SHA-256 见 `backend/scripts/terrain_skadi.json`；高程原件与缓存留在运行态目录
  `backend/data/terrain/dem_cache/` 与 `backend/data/terrain/dem_supplement/`，不进 Git。
- 行政中心点来源见 `backend/data/precip/README.md`（DataV GeoAtlas 行政中心点，仅用于定位）。

## 重新生成

在 `backend/` 下运行（需要本机已有高程瓦片缓存或补充瓦片）：

```bash
uv run python scripts/build_region_terrain.py
uv run python scripts/build_region_terrain.py --only 540402 540424
```

脚本对每个县区读取 1 角秒瓦片、用共享的 `terrain_analysis` 统计，任一县区失败时以非零状态退出。
