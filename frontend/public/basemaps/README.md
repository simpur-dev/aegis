# public/basemaps —— 离线底图与本区地理底册（「一张图」的同源数据源）

页面按 `components/map/basemap.ts` 的降级链取底图，**只连同源路径**：

```
PMTiles 单文件  →  XYZ 瓦片金字塔  →  不挂影像（只画地形 + 矢量要素）
```

三条路都不通也只是"没有影像"，不会白屏（`chooseBasemapSource()` 返回 `kind:'none'`，
Viewer 收到 `baseLayer: false`，地球用深色底色）。任何指向非同源的地址都会在
`offline.isLocalAssetUrl()` 这一步被拒（`basemap.spec.ts` 与 `guard.spec.ts` 钉住了这条约束）。

## 0) 仓库里现在带着什么（以及它不是什么）

`aegis.pmtiles` 是 `python scripts/build_offline_tiles.py --max-zoom 2` 烘的 **PMTiles v3 栅格归档**：
`minZoom=0 / maxZoom=2`、21 张 256×256 PNG、44,921 字节。**像素是合成高程的分层设色 + 经纬网，
不是影像数据**，用途是让"底图能不能真被读"这件事在拿到合规底图之前就可验证——
`offline-assets.spec.ts` 用仓库里装的 `pmtiles@4.5.0` 经一次真实 HTTP（含 Range）打开它、按 z/x/y 取瓦，
并断言取回的字节就是归档里那段 PNG、超出烘焙层级取不到瓦而不是报错。

自烘时有两条格式约束只有真读取器会拒绝（替身测试一概发现不了），生成器里已按 `pmtiles` 源码对齐：
根目录必须整个落在**首个 16384 字节**里（`getHeaderAndRoot` 只从这一块切根目录），
目录用四段式 varint、tile_id 走 Hilbert 序号、偏移段里 `0` 表示"接在前一条之后"。
仓库中的 `region-anchors.json` 和 `hazard-zones.geojson` 默认显式标记为未配置——未核对的位置不能当成真值。

### 全球视野

地球视角使用 Cesium 随包提供的 [Natural Earth II](https://www.naturalearthdata.com/downloads/50m-raster-data/50m-natural-earth-2/) 地形影像。该地理坐标瓦片覆盖经度 ±180°、纬度 ±90°。开发和构建时自动拷贝到 `public/cesium`，运行时与区域底图一起从本地服务读取。

西藏全域 3D 视图叠加 `tibet-blue-marble.jpg`，由 [NASA Blue Marble / GIBS](https://science.nasa.gov/earth/earth-observatory/blue-marble-next-generation/base-topography-bathymetry/) 的 `BlueMarble_ShadedRelief_Bathymetry` 地理坐标瓦片（500m 瓦片集，级别 6）拼接并裁切至东经 77.5°–100°、北纬 26.5°–37°。这是展示用的历史合成影像，由本地部署提供。

`src/components/map/tibet-display-boundary.json` 将 [Natural Earth 1:10m Admin 1 v5.1.1](https://www.naturalearthdata.com/downloads/10m-cultural-vectors/10m-admin-1-states-provinces/)（公共领域，`CHN-1662`）与 [geoBoundaries gbOpen CHN ADM2](https://www.geoboundaries.org/api/current/gbOpen/CHN/ADM2/)（2017 年数据，源数据 PDDL 1.0）提取并简化为 3D 展示线条。此文件仅用于几何展示，业务要素定位仍使用区域锚点和站点台账。

### 吉隆案例地形

`gyirong-relief.png` 由 [Mapzen Terrain Tiles](https://registry.opendata.aws/terrain-tiles/) 的 z12 高程生成，包含 500 米等高线。`gyirong-surroundings.png` 用 z10 高程覆盖口岸周边。全域 `relief.pmtiles` 在西藏区域加密到 z8，高层缺瓦时使用父瓦对应区域。三层使用同一套海拔色阶和光向。范围、分辨率和色阶由 `src/components/map/gyirong-relief.json` 定义。高德卫星影像由网页按需加载。

`src/components/map/gyirong-geography.json` 取自 [OpenStreetMap](https://www.openstreetmap.org/copyright)，包含吉隆藏布、东林藏布、波达柯西河及吉隆口岸附近 G216 的 WGS84 线位和原始要素编号。该数据以 [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) 发布。

`gyirong-closeup.webp` 是 [2026-11-20 Sentinel‑2 L2A 真彩景](https://earth-search.aws.element84.com/v1/collections/sentinel-2-l2a/items/S2C_45RUM_20261120_0_L2A) 的 10 米口岸裁切，署名 `Contains modified Copernicus Sentinel data [2026]`。再放大时显示 `gyirong-street.webp`，它来自 [2026-09-07 Vantor 灾后影像](https://s3.amazonaws.com/vantor-opendata/events/Nepal-Flooding-Aug-2026/B1300011011E5610.json)，局部裁切的交付分辨率约 0.8 米，按 [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/) 用于非商业用途。两张影像均重投影为 WGS84，并做亮度和边缘渐变处理。口岸近景另绘现有 OSM 道路、建筑和河面，几何保留原始要素编号。

在 `frontend/` 下用 `uv run --with rasterio --with pillow python scripts/bake-gyirong-closeup.py --osm <extract.osm>` 重建。可用 `--product closeup` 或 `--product street` 选择影像，也可用 `--raster` 指定对应 GeoTIFF 的本地副本。

在 `frontend` 运行下面的命令即可重新生成。源瓦片已缓存时可以追加 `--offline`。

```bash
node scripts/bake-real-relief.mjs --gyirong
node scripts/bake-real-relief.mjs --basemap-only
```

## 1) 底图：两种可烘焙形态

### 形态 A（推荐）：栅格 PMTiles 单文件

```
public/basemaps/aegis.pmtiles
```

* 格式：**PMTiles v3**，`TileType` 必须是**栅格**（PNG=2 / JPEG=3 / WebP=4 / AVIF=5）。
  矢量 MVT(=1) 不能当影像用，代码会直接拒收并提示走形态 C；
* 切片方案：EPSG:3857（`WebMercatorTilingScheme`），`minZoom=0`，`maxZoom` 建议 12–14；
* 边界：可写西藏范围；写成全 0 会被当作全世界（`describePmtilesHead()` 的退化分支）。
  **纬度必须留在 ±85.05112877980659°（Web Mercator 上界）以内**：头部经纬度是 1e7 定点 int32，
  四舍五入会把 85.05112877980659 写成 850511288（读回 85.0511288，越界 2e-8°），而 Cesium 要求
  影像 provider 的矩形被切片方案完全包含，越界不是"显示不全"而是渲染循环直接崩（浏览器实测）。
  `scripts/build_offline_tiles.py` 因此把边界量化写成**只往框内缩**；运行时 `PmtilesImageryProvider`
  还会再取一次交集，不信任上游工具写什么。
* 应用探针：`HEAD /basemaps/aegis.pmtiles`。运行时只按 Range 取需要的字节，弱网友好。

生成（本地，不连任何第三方瓦片服务）：

```bash
# 1. 先用自备数据出目录金字塔：planetiler（矢量）不适用，这里要栅格
#    常用组合：Natural Earth / 自采影像 + GDAL
gdal2tiles.py -z 0-12 -w none --xyz -t none -g none dem_or_rgb.tif tiles_png

# 2. 目录 → PMTiles（go-pmtiles 是纯本地工具）
go-pmtiles directory-to-pmtiles tiles_png aegis.pmtiles

# 3. 校验（不需要网络）
go-pmtiles overview aegis.pmtiles
```

### 形态 B：XYZ 瓦片目录金字塔

```
public/basemaps/{z}/{x}/{y}.png          # 默认模板，见 MAP_ASSET_PATHS.basemapTemplate
```

* 与形态 A 的第 1 步产物完全一致，直接拷进来即可（不转 PMTiles 也能跑）；
* 缺点：数万个小文件，拷盘/校验慢；优点：最直白，任何静态服务器都能供。

#### 2026-10-17 落地：`scripts/bake_osm_basemap.py`（真 OSM 数据走的就是这一档）

```bash
# 1) 取源（Geofabrik 分区；这台机器直连不通，要挂代理）
curl -x http://127.0.0.1:10090 -L -o tibet-latest.osm.pbf \
     https://download.geofabrik.de/asia/china/tibet-latest.osm.pbf          # 48 MB
# 2) 烘焙（依赖装在仓库外的独立 venv：pyogrio + shapely + matplotlib + pillow + geopandas）
python scripts/bake_osm_basemap.py --pbf tibet-latest.osm.pbf \
       --out frontend/public/basemaps --min-zoom 0 --max-zoom 10
# 3) 事后复核（不重烘，只审计已有瓦树：等距抽样数非透明像素）
python scripts/bake_osm_basemap.py --pbf tibet-latest.osm.pbf --verify-only
```

* **探针要 z0**：`tileUrlForTemplate` 探的是 `/basemaps/0/0/0.png`，所以 `--min-zoom` 必须从 0 起，
  否则真瓦永远判"不可达"、页面静默退回合成 PMTiles；
* **`maximumLevel` 要与烘焙档位一致**（`MapView.vue` 传 10）：写 14 而瓦只到 z10，
  Cesium 会去要 z11–z14 并吃一串 404；
* **瓦片树不入库**（本目录 `.gitignore` 已收）：z0–z10 是几千个小文件，git 里既膨胀也没法 review，
  交付形态是"跑一次烘焙"或"随镜像带上"，仓库继续只带脚本与合成档；
* **署名跟着实际加载的源走**：`chooseBasemapSource` 按源类型给 attribution——真 OSM 瓦记
  `© OpenStreetMap contributors (ODbL)`，合成档不冒领（那里面没有一个 OSM 字节）；
* **v1 的边界（如实说明，别当成完整底图）**：只画主干路/次干路/水系/铁路 + 市与镇的分级注记，
  **不画行政界线、不画 landuse 大面**——GDAL 默认 OSM 配置把 boundary 与面要素放在
  `multipolygons`，v1 不读大面层（几十分钟级的裁剪开销）。区域级视野下线条很细，
  要看清得放大到 z8 以上；要更接近 OSM Carto 的观感，得配自定义 tags 文件或换 Mapnik 渲染同一套瓦目录；
* **注记字体**：字形被烤进栅格，脚本按许可顺序探测（Noto Sans SC → Source Han → SimHei，
  **不收 .ttc**：`msyh.ttc` 能被注册也能被 `findfont` 解析，但渲出来是豆腐块），
  判据是直接读 cmap 而非看像素，实际用了哪支写进 `bake-meta.json`。

### 形态 C：同源瓦片服务（矢量底图的正路）

矢量 PMTiles 想要好看的中文注记与分级符号，就让 **Martin / Tegola / tileserver-gl** 在同一站点下反代出
`/tiles/{z}/{x}/{y}.png`（或让网关出 PNG 栅格），然后把模板传进页面即可（改 `MapView.vue` 里
`createMapScene` 的 `basemap.template`，或后端补一个配置接口）。仍然是同源路径，不算外链。

## 2) `region-anchors.json` —— 区划锚点（决定预警/站点能不能落到图上）

`npm run prepare:overlays -- --from <已核验目录>` 可在 frontend 下导入一份或两份 WGS84 图层。开发和构建前会校验编号、经纬度和面环，缺文件会生成标有 `status=unconfigured` 的空文件。发布环境设置 `AEGIS_REQUIRE_OVERLAYS=1` 时，两份文件均需包含有效要素。部署者应核实坐标出处、许可和业务区划映射。请勿把演示降水代理点用作现场位置。

监测站点优先使用站点台账的经纬度。只有区划编号的预警需查这份底册，无坐标的记录保留在未定位清单。

```json
{
  "items": [
    { "code": "540121", "name_zh": "林周县", "lon": 91.287, "lat": 30.041 },
    { "code": "540221", "name_zh": "南木林县", "lon": 89.066, "lat": 29.632 }
  ]
}
```

* `code`：与后端一致的 6 位县级以上行政区划代码（`region_code` 的取值，如模拟器用的 `540121/540221/540321`）；
* `lon/lat`：区县政府驻地（WGS84，十进制度，经度在前）。**必须自备合规数据**（天地图/民政公布区划/自采底册），
  本仓库刻意不预置任何坐标，避免把未核对的位置当成真值；
* 顶层也接受裸数组；形状不合规的条目会被 `normalizeAnchors()` 逐条丢弃；
* 想按面而不是按点画行政区划：把它们烘成 GeoJSON 走下一节的灾害面通道，或另开一个面图层。

## 3) `hazard-zones.geojson` —— 灾害分区面（贴地渲染，可点选）

```json
{
  "type": "FeatureCollection",
  "features": [
    {
      "type": "Feature",
      "properties": { "id": "zone-540121-01", "name": "擦巴拉沟泥石流重点区",
                       "region_code": "540121", "risk_level": 2, "hazard_type": "debris_flow" },
      "geometry": { "type": "Polygon", "coordinates": [[[91.10,30.02],[91.20,30.02],[91.20,30.12],[91.10,30.12],[91.10,30.02]]] }
    }
  ]
}
```

* 几何只支持 `Polygon` / `MultiPolygon`（MultiPolygon 会拆成多个可点选面，id 追加 `#序号`）；
* `properties` 可缺 `risk_level`/`hazard_type`：缺省时按 `region_code` 用链路评估（`/api/v1/events` 的 `risk`）兜底；
* 坐标必须是 `[lon, lat]` 且**不能是 (0,0)**：坏几何不静默丢，会进面板的「未渲染的几何」列表并写明理由
  （`buildHazardZoneLayer()` 的 `rejected[]`，已在 `entities.spec.ts` 覆盖）；
* 使用同源 `GET /basemaps/hazard-zones.geojson`。未配置、读取失败和有效的空集合在图层状态中分别标示。

## 4) 配套：地图引擎的静态资源（一次性拷贝，不是可选项）

引擎需要 Workers / Assets / ThirdParty / Widgets 四类静态目录，打包后无法从 `node_modules` 自动带入：

```bash
mkdir -p public/cesium
cp -r node_modules/cesium/Build/Cesium/{Workers,Assets,ThirdParty,Widgets} public/cesium/
```

`viewer.ts` 在建场前会把 `window.CESIUM_BASE_URL` 指到 `<BASE_URL>cesium/`（已设置则不覆盖）。
若希望这步自动化，允许我改 `vite.config.ts` 的话，加 `vite-plugin-static-copy`（或
`vite-plugin-cesium`）把上述目录在构建期拷进 `dist/cesium/` 即可 —— 见交付报告里的"需要你接线"清单。

## 5) 离线验收（现场合上网络也要过）

```bash
npm run build && npm run preview -- --port 4173
# 关掉 Wi-Fi 后：
#   1. /map 能出图（影像来自 PMTiles 或 XYZ；地形没烘则面板显示"使用椭球面"）
#   2. 浏览器 Network 面板里除 127.0.0.1 外零请求
#   3. 右上状态标签为「离线/不可达」或「降级运行」，而不是崩溃
```
