# AEGIS 离线科研任务

在「多智能体研究 → 流程编排 → 智能体研究」里选研究目标。默认打开历史灾害，填写研究区域并选择灾种。「后台运行并保存报告」会生成任务编号，支持刷新后查回。同步运行直接展示结果，不写入最近任务列表。历史验收归档保持原有口径，未自动重算。

## 从本地资料重建

在仓库根目录执行。需要装好 agents 依赖的后端虚拟环境和 20261229 导入清单所列的本地原件。

```powershell
if (-not (Test-Path -LiteralPath 'data/intake/20261229/manifest.json')) { throw '缺少已核验的导入清单' }
backend/.venv/Scripts/python.exe -X utf8 data/intake/20261229/verify_import.py
if ($LASTEXITCODE -ne 0) { throw '导入校验失败' }
backend/.venv/Scripts/python.exe -X utf8 backend/scripts/build_research_index.py
if ($LASTEXITCODE -ne 0) { throw '索引构建失败' }
uv run --no-project backend/scripts/build_research_literature.py
if ($LASTEXITCODE -ne 0) { throw '文献索引构建失败' }
backend/.venv/Scripts/python.exe -X utf8 backend/scripts/verify_offline_research.py --require-citations
```

索引写入 `backend/data/research_v1/index.sqlite`。临时数据库通过校验后整体替换。运行时只读打开，目录和地形原件按 SHA-256 核对。更新资料需重新登记、复核和建索引。索引及隔离回执仅留本地，受限资料遵循对应清单的科研许可。

启动本地后端时，在同一个终端设置以下变量，再使用原来的启动命令。已有服务需要重新启动才能读取环境变量。

```powershell
$env:AEGIS_AGENT_RUNTIME = 'real'
$env:AEGIS_HAZARD_DATA_SOURCE_MODE = 'real'
```

模拟运行时不会将空交付标记为专题研究成功。离线专题采用本地确定性处理，不请求外部模型。报告中的文件名、哈希及统计可复核。

## 补充地形与逐点核验

2026-12-31 从 [AWS 开放数据目录的 Mapzen Terrain Tiles](https://registry.opendata.aws/terrain-tiles/) 获取 [Skadi 高程瓦片](https://github.com/tilezen/joerd/blob/master/docs/formats.md)。来源含 USGS 分发的 SRTM 等开放高程资料，见[提供方署名说明](https://github.com/tilezen/joerd/blob/master/docs/attribution.md)。仅供地形背景研究，不能据此推断某次灾害发生时的地表状态。

已登记的 36 个中心各取半径参数 8 km 的外接矩形，共涉及 32 张瓦片，其中 7 张在原始导入包中。补充的 25 张压缩文件约 402 MiB。原始缓存 `backend/data/terrain/dem_cache` 和原始研究索引都保持只读。补充包在 `backend/data/terrain/dem_supplement`，不进入 Git。锁定的文件长度、SHA-256、来源和下载时间保存在 [terrain_skadi.json](../backend/scripts/terrain_skadi.json)。

先完成原始研究资料的[登记核验](智能助手_S2权限与证据.md)。从仓库根目录进入后端执行下列命令，最后一步指定一个尚不存在的报告文件。只复核已下载的本地补充包时可省去 `--download`。

```powershell
Set-Location backend
$env:PYTHONPATH = (Resolve-Path src).Path
.venv/Scripts/python.exe scripts/prepare_terrain.py --download
if ($LASTEXITCODE -ne 0) { throw '高程补充包未通过核验' }
.venv/Scripts/python.exe scripts/verify_terrain_windows.py --out ../reports/terrain-windows.json
```

- 下载器仅从登记的 AWS 路径取数。校验压缩摘要、解压尺寸、研究窗口和接缝后，原子发布补充清单。中途退出可重跑，不会把暂存文件作为可用数据。
- `terrain_dem.mosaic` 采用 3601 × 3601 的有符号大端整数网格，西北起算，间隔 1 角秒。对齐到同一经纬度格点，只读取交叠窗口。同位置等值去重，一侧缺测时保留另一侧的有效值，双方缺测保持空洞。有效值冲突时停止地形计算。不会平滑或插值。缺少相邻瓦片时，报告保留缺口和实际覆盖率。
- 独立核验程序用 `struct.unpack_from` 直接读取原始文件，逐行逐点复核并再次检查共用边界。8 km 覆盖结论仅适用于登记窗口。其他半径、中心和行政区全境需要另验。
- 例句为「发起八宿县崩塌危岩地形研究，关注坡度」。完成两次同口径研究后，发送「对比八宿县最近两次已完成的崩塌危岩地形研究任务」，再点「查看本次处理批次」。原始资料和补充清单共同确定新地形研究的版本。旧记录只按当时保存的窗口核验，不重新计算。

## 文献检索与核对

在研究请求中写下关注的因素。选择波密县和雪崩，输入「关注风运雪对雪层的影响」。运行后在「文献与方法依据」查看摘录、所在章节和刊页，展开「出版信息与原件校验」查看 DOI 和原件路径。选择冰湖溃决时可试「NDWI 与人工目视解译」，泥石流可试「对照 3.2 气象水文，核实降雨资料」。研究报告、Markdown 和 HTML 使用同一组编号。旧报告保留运行时的资料版本，重新运行才会生成新引文。

- 数据智能体将已登记的文献和导入版本交给研究智能体。两篇论文分别用于雪崩、冰湖溃决，试行技术要求供五个灾种对照。依据研究目标、问题中的因素和条款号在核对过的段落中排序，每份选一段。没有指定因素时提供与研究目标对应的方法参考。
- 反馈智能体从只读索引重新定位摘录，核对出处、页码、原文指纹和版本。未通过核验的摘录会隐藏。文献保持 `reference_only`，不增加本地样本量，不参与定级。试行文本不作现行规范认定。
- 「查找原文页码」调用 `GET /api/v1/hazards/literature/pages?q=NDWI&version=<报告的导入清单 SHA-256>`。按字面查找 2–64 个字符，优先展示命中已核对摘录的页，其余按命中次数排列。查页涵盖正文、目录和参考文献。OCR 可能漏字，命中页需回原件确认。检索不改动报告，也不提供原件下载。

### 本地构建条件

文献构建器使用 Python 3.11 以上版本及脚本头部依赖。此批次的转换环境为 Windows、系统简体中文 OCR、Windows PowerShell 5.1 和 PATH 中的 LibreOffice（soffice）。只有建索引需要这些工具。服务端读取 `backend/data/research_v1/literature.sqlite`，无需启动 Office 或 OCR。没有索引时仍可生成区域统计和登记书目，运行普通验收时可省略 `--require-citations`。

| 本地原件 | 处理路径 | 核对范围 |
| --- | --- | --- |
| 雪崩综述 | PDFium 按页提取文本层 | 16 页，7 段 |
| 新藏公路冰湖研究 | PDF 字体编码异常，改用 PDFium 渲染和系统中文 OCR | 13 页，7 段 |
| 西藏地质灾害评估技术要求 | LibreOffice 将 DOC 的临时副本转为 PDF 再按页提取 | 49 页，10 段。以章条为准，转换页码可能随排版变化 |

建索引先核对导入清单与三份副本的 SHA-256。段落位置与合并空白后的指纹在 `literature_catalog.py` 登记。新增或修订摘录须对照原页，不能仅根据 OCR 结果更新指纹。构建失败保留上一版。临时页图与转换件随构建目录清理，原件、索引和隔离报告不提交。

## 入口与取数范围

`POST /api/v1/hazards/workflow`、`POST /api/v1/hazards/workflow/multi` 和 `POST /api/v1/hazards/runs` 均支持 `study_kind`。专题任务使用 `task_type=full_analysis`，关闭强制推演。单灾种用 `hazard_type`，多灾种用 `hazard_types`。保留 `auto` 自动识别与 `standard` 原有执行流程。

| study_kind | 可复核内容 | 限制 |
| --- | --- | --- |
| history | 按中心和半径筛选主目录，输出日期、坐标、记录号和来源，另列同类辅助清单 | 主目录统计与清单命中数分开。页面至多展示 20 条事件及每份清单最近 3 个编号 |
| terrain | SRTM 高程、坡度和该灾种可用的地形指标，河网和冰川包围盒覆盖 | 目录范围、地形窗口和矢量检索窗口分别标注。矩形相交仅表明覆盖 |
| susceptibility | 当地候选区和跨区正负样本对照 | 缺本地同口径负样本与独立验证时不训练模型，不给概率或等级 |
| reconstruction | 通过 analysis_time 指定日期，留空取最近一次能确定日期的事件。匹配 CHM_PRE 日累计，吉隆同期可查看 ERA5 两个格点的小时累计 | 无法确定事发日的记录不匹配。缺测保留为空。仅有降水时报告标为部分完成 |
| live | 返回跳过原因 | 本轮不执行现场研判、模拟和预警 |

数据智能体交付区域检索结果与版本，研究智能体生成专题指标，反馈智能体核对事件、来源和实际使用的资料。任务管理器汇总报告。复核不通过时保留核查结果。报告结构位于 `final_report.study`，新版文档段落为 `study`。后台任务通过 `GET /api/v1/hazards/runs/{run_id}/report` 回查，通过同路径的 `export?format=markdown` 或 `export?format=html` 导出。

```json
{"hazard_type":"debris_flow","region":"吉隆县","study_kind":"reconstruction","analysis_time":"2026-08-26"}
```

助手示例可用「发起波密县泥石流易发性研究」「发起吉隆县2026年8月26日泥石流事件复原研究」「查询波密最近的泥石流地形研究任务」。创建沿用确认与席位校验。查询先按区域、灾种和明确的研究目标筛选，再限制返回条数。

## 验证边界

验证脚本启用真实智能体、进程内消息总线、隔离的 SQLite 任务库和测试席位，关闭外部联网与现场通知。原始资料来自已导入文件。验证覆盖五类灾害的历史和地形研究、三类同口径样本对照、两次事件复原、现场跳过、同步与异步一致性、报告导出、助手查询和确认。结果保存在 `reports/research-offline-v1/<运行时间>/`。该目录包含本地研究资料与任务编号，请按来源授权范围使用。
