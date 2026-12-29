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
backend/.venv/Scripts/python.exe -X utf8 backend/scripts/verify_offline_research.py
```

索引写入 `backend/data/research_v1/index.sqlite`。临时数据库通过校验后整体替换。运行时只读打开，目录和地形原件按 SHA-256 核对。更新资料需重新登记、复核和建索引。索引及隔离回执仅留本地，受限资料遵循对应清单的科研许可。

启动本地后端时，在同一个终端设置以下变量，再使用原来的启动命令。已有服务需要重新启动才能读取环境变量。

```powershell
$env:AEGIS_AGENT_RUNTIME = 'real'
$env:AEGIS_HAZARD_DATA_SOURCE_MODE = 'real'
```

模拟运行时不会将空交付标记为专题研究成功。离线专题采用本地确定性处理，不请求外部模型。报告中的文件名、哈希及统计可复核。PDF 与 DOC 仅作为延伸阅读登记，未把正文视作分析证据。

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
