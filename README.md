# AEGIS

**Adaptive Emergency Geo-hazard Intelligence System**
西藏山地灾害多智能体协同调控技术与平台 —— 平台侧（后端 + Web）

面向西藏高原 5 类典型山地灾害（滑坡、崩塌危岩、泥石流、冰雪雪崩、冰湖溃决），
构建"感知—研判—决策—执行—反馈"全链条协同调控平台。

- 应用形态：**纯 Web 平台**（响应式，不含原生移动端）
- 分工边界：**平台侧**（L1 接入 / L2 数据 / L4 服务 / L5 应用 / 基座）与 **L3 智能体层**
  均由本仓库承载——智能体住在 `backend/src/aegis/agents/`（agentkit 契约壳 + 能力矩阵 + 本体 +
  共享 LLM 内核 `core/`），按 `contracts/AGENT_INTEGRATION_SPEC.v1.md` 接入总线；`docs/agents/` 是接入指引
- **L3 是一套统一的智能体层**（2026-11-11 起）：平台自建五段内环（感知/研判/决策/执行/反馈）
  + 灾种闭环六体（数据质量门/因子引擎/情景仿真/预警素材/链内审计/闭环编排，LangGraph 图编排，
  住在 `agents/hazards/`）**同挂一条总线**，共 **11 个本体**；能力与归属的单一真源是
  `backend/src/aegis/agents/capabilities.py`（每项能力恰好一个主人），机器门禁在
  `tests/unit/agents/test_capability_matrix.py` 与 `tests/unit/test_hazards_boundaries.py`。
  **不存在实现选择开关**——`AEGIS_AGENT_IMPL` 已删，灾种六体随 `AEGIS_AGENT_RUNTIME=real`
  一并装配（可选 extra `agents` 没装时如实留痕跳过，平台五段不受影响）
- **LLM 通路也是一套**（2026-11-11 起）：熔断、提示词注册表、调用台账、调用元数据都在
  `backend/src/aegis/agents/core/`（L3 的契约面，与 `agentkit.py`/`capabilities.py` 同级），
  平台网关与灾种 provider **共用一份实现**；各留的只是厂商 quirks（`json_object` 修复轮 /
  GLM 的 `function_calling` 双通道）。提示词唯一注册表 **20 条**（平台 6 + 灾种 14），
  灾种正文逐字迁移且带版本号，回执带 `model_info`（D10）。决策记录 `docs/adr/0017`
- 灾种结论目前是 demo 级：因子权重 MOCK、公式原型候选，输出带 `source=hazard.factor_engine`、
  `data_provenance.is_mock=true`、人工核签标记，置信度封顶 0.60——不冒充平台实测结论
  详见 `docs/architecture.md` §3.1 与 `docs/adr/0011`、`docs/adr/0012`、`docs/adr/0016`
- 架构依据：五层+一基座（实现态见 `docs/architecture.md`），融合"一张图 + 一总线 + 四预"扩展；
  LLM 智能体化升级（对齐 MA-RIAEW）见 `docs/课题6_架构升级方案.md`，决策记录 `docs/adr/0007`；
  模块边界与分层归位（2026-10-16 P1–P6）见决策记录 `docs/adr/0008`
- 理论框架：MA-RIAEW（多智能体协同赋能的突发事件风险情报感知及预警模式）
- 所有验收数字与"还没测到的"都记在 `docs/REPORT.md`（含可复跑的取证命令），不写进本文件；REPORT 按批次追加，
  最新一批实测是 2026-11-10 的四批性能取证（外部实现 LLM 熔断、后端观测/存储热点两轮、取数门面客户端复用），
  2026-11-11 统一智能体层与 LLM 通路的决策与实测证据在 `docs/adr/0016`、`docs/adr/0017`；
  当前状态与未清项见 `docs/AGENT_PROGRESS.md`

---

## 1. 目录结构

```
aegis/
├── contracts/                 # 平台与智能体的唯一接口契约（版本化）
│   ├── agent_message.v1.schema.json
│   ├── stu.v1.schema.json
│   └── AGENT_INTEGRATION_SPEC.v1.md
├── archive/                   # 存档区（不进主线构建）：外部模块并入前的原始物料与占位说明的溯源副本
├── data/                      # 外部公开数据（7 套：NASA GLC public domain / PANGAEA 泥石流规模 CC BY 3.0 / GLOF 溃决事件 CC BY 4.0 / 公路地灾普查 CC BY-NC / TPDC 喜马拉雅 CC BY-NC-SA / Zenodo 滑坡与冰湖 CC BY；许可与校验见 data/external/README.md）
├── backend/
│   ├── src/aegis/
│   │   ├── config.py          # 运行配置与考核指标阈值口径（唯一配置面）
│   │   ├── contracts.py       # 契约校验器（读仓库根 contracts/*.schema.json），与 errors.py 同级
│   │   ├── integrations/      # 可选子系统的唯一装配点（一条腿一个模块）：内核不 import 任何可选后端
│   │   ├── container.py       # 平台装配与指标量测出口
│   │   ├── logging.py         # 结构化 JSON 日志 + trace_id 上下文
│   │   ├── errors.py          # 类型化错误码（与规范 §5 对齐）
│   │   ├── domain/            # 枚举与契约的 Python 镜像（AgentMessage / STU / 领域记录）
│   │   ├── bus/               # 总线传输抽象、内存实现、NATS JetStream 实现、网关、能力注册中心
│   │   ├── connectors/        # 数据接入：模拟场站、公开气象 API、MQTT 推送腿、摄取服务
│   │   ├── storage/           # 运行态存储协议与内存实现（遥测/预警/任务/链路）
│   │   ├── persistence/       # PostgreSQL+PostGIS+pgvector 实现、幂等 DDL、写缓冲与回放量测
│   │   ├── analytics/         # 分析旁路：ClickHouse 分钟物化 / DuckDB 边缘离线分析
│   │   ├── knowledge/         # 预案案例库 + Graphiti 时序图谱（读路径不含 LLM）
│   │   ├── retrieval/         # 混合检索：bge-m3 + reranker（ONNX int8 CPU），缺权重时按腿降级
│   │   ├── pipeline/          # 灾害响应链路（智能体优先、平台降级）、人工上报接入腿（`report_intake.py`）、预警发布唯一实现（`publisher.py`，主链路/工作流/助手动作共用）
│   │   ├── services/          # 按耦合分组：`rules/`（触发条件·定级·标定·阈值建议）`llm/`（平台 provider：网关·提示注入围栏·评测·模型卡片；提示词注册表已上移 `agents/core/prompts.py`）`interpret/`（三路融合解析·数字闸）`response/`（预警·触达·任务拆解）`memory/`（共享记忆·标注飞轮·待办）；助手升级新增 `assistant/`（动作注册表 + 统一执行器 + 动作集）、`alerting/`（告警与站内通知）、`collab/`（处置任务状态机）、`operators.py`（席位）；`simulation.py` 平铺（推演沙盒）
│   │   ├── workflow/          # 自研 DAG 引擎（19 类节点，面板可拖 18 类）与 5 灾种内置模板（含案例驱动推演节点）
│   │   ├── edge/              # 站端↔网关弱网链路（Eclipse Zenoh POC：有界缓冲 + 按序重放）
│   │   ├── observability/     # 时延账本、OpenTelemetry 埋点与导出、Prometheus 导出
│   │   ├── agents/            # 统一智能体层（11 本体）：agentkit 契约壳 + 能力矩阵 + 五段内环 + `core/`（LLM 共享内核：熔断/提示词注册表/台账/meta）+ 三态运行时（real 与 mock 互斥；mock 留作契约门禁对照）
│   │   │   └── hazards/       # 灾种闭环六体（并入自 hazard-landslide-agent，LangGraph 图编排）：数据质量门/因子引擎/情景仿真/预警素材/链内审计/闭环编排，各占一项能力，随 AEGIS_AGENT_RUNTIME=real 与平台五段同装
│   │   └── api/               # FastAPI HTTP/SSE 接口：`app.py` 只做装配（闸/lifespan/异常/MCP 挂载），端点在 `routers/` 按资源分文件；另有工作流接口与语义交互（助手 SSE + 人工确认）
│   ├── scripts/               # drill / metrics_report / accuracy_replay / eval_report_parsing / quality_gate / emit_model_cards / load_curve / zenoh_poc / import_stations / import_site_profiles / ingest_cases / external_data（外部公开数据目录的统一抓取入口）
│   ├── tests/                 # unit / contract / integration / e2e / api / perf / load
│   └── pyproject.toml         # extras：postgres / iot / graph / retrieval / analytics / edge / agents / mcp / objectstore / seekdb / perf / dev
├── frontend/                  # Vue 3 + Vite；Cesium 一张图、Vue Flow 编排画布
├── deploy/                    # docker-compose（含 profile）、镜像构建、Prometheus/Alertmanager 配置
├── docs/                      # 现行文档：实现态架构、架构升级方案、ADR、实测记录、进度看板、选型与许可证清单
│   ├── archive/               # 归档只读留痕：一次性任务书、立项前调研（见下方"文档地图"）
│   ├── adr/                   # 决策记录（不可变，被取代的也保留）
│   ├── agents/                # L3 智能体的接入指引与交付落点索引（外部实现按契约接入；
│   │                          #   自建本体在 backend/src/aegis/agents/，灾种闭环模块在 backend/src/aegis/agents/hazards/）
│   └── audit/                 # 第三方迁移与合规盘点
└── scripts/                   # dev.mjs（npm run dev 五步编排）/ fetch_retrieval_models.py（检索权重预置）/ build_offline_tiles.py 与 bake_osm_basemap.py（离线底图与地形烘焙）
```

> **文档地图（2026-11-04 归档整理）**：`docs/` 只放现行文档——`architecture.md`（实现态）、
> `REPORT.md`（唯一验收取证）、`AGENT_PROGRESS.md`（唯一进度事实来源）、`课题6_架构升级方案.md`、
> `课题6_西藏山地灾害多智能体协同调控技术与平台研究.md`（mandate 与考核指标）、`技术选型与许可证清单.md`、
> `UI_UX_REDESIGN_BRIEF.md`（历史台账，仍被源码注释与颜色棘轮门禁引用，故保留在主目录）、
> `智能助手升级方案.md`（助手的需求与设计基线，含代码链路与验收判据）、
> `智能助手_Agent框架选型调研.md`（是否引入开源 Agent 框架的调研与决策）、
> `智能助手_设计文档.md`（动作注册表、统一执行器、接口改造与死代码清单）、
> `agents/`（五段智能体的接入指引与交付落点索引，外部团队按契约接入时读这一份）、`adr/`、`audit/`。
> （`docs/agents/` 由仓库根的 `agents/` 于 2026-11-10 移入：它只有文档、不含代码，放在 `docs/` 下才归位。）
> **归档判据** = 一次性 / 阶段性输入材料 + 结论已被现行文档取代 + 全仓零引用；已归档
> `docs/archive/PROMPT_dashboard_spike.md`（10-17 spike 任务书）与
> `docs/archive/课题6_类似项目架构调研报告.md`（9-20 前期调研），原文保留、仅顶部加归档说明。
> ADR 按惯例不移动；`docs/` 下的外部论文 PDF 是参考文献，无过时性。

> **两类数据目录别混**：`data/external/` 放**外部公开数据**（随仓库发布，每个数据集带
> `manifest.json` / `schema.json` / 可复跑抓取脚本）。共 7 套：NASA GLC（public domain）、PANGAEA 泥石流规模目录（**CC BY 3.0**）、
> GLOF DB 全球冰湖溃决事件库（**CC BY 4.0**）、
> 公路地灾普查（**CC BY-NC 4.0**）、TPDC 喜马拉雅调查（**CC BY-NC-SA 4.0**）、
> Zenodo 滑坡与冰湖清单（**CC BY 4.0**）。默认只收许可允许再分发的数据；**NC 两套是
> 经批准的唯一例外**——独立目录、独立许可文件、manifest 标 `commercial_use: false`，
> **商用发行前必须整目录移除**。运行态数据（遥测、预警、模型权重、反馈记忆）在
> `backend/data/`，不入库。NC/ND/需登录的数据默认不收，只在 `data/external/README.md`
> 的"未收清单"里记录原因（触发因子降水走**运行态目录**、不入本目录）。

## 2. 部署与运行

两条路径，命令都在本机逐条跑过（2026-10-12 全链路取证，Windows 11 + Docker Desktop/WSL2；
2026-10-17 复核：2.2 第 2 步 `config --quiet` 默认档与 app/iot/observability 四档在 docker 29.8.1 / compose v5.5.1 上仍通过，
前端 `npm run build` 25.6s 通过）：

- **路径 A · 本机进程 + Docker 中间件**（日常开发）：`npm run dev` 一条命令起 nats/postgres/neo4j、
  本地后端（连容器那份 postgres）与 vite；**只有一份数据**，2026-10-24 起不再有 memory 形态的本地后端。
- **路径 B · Docker 起后端与依赖**（真总线 + 真库 + 图谱 + 检索权重），**Web 端仍在宿主机跑**：
  `deploy/docker-compose.yml` 里没有前端服务，容器只编排后端与其依赖（如实写清，见 2.2 末）。

### 2.0 先决条件（本机实测版本）

| 需要 | 实测到的版本 | 说明 |
| --- | --- | --- |
| `uv` | 0.12.19 | 后端唯一依赖管理器；它会自建虚拟环境，**不必**先装 Python |
| Python | 虚拟环境里 3.12.13（`requires-python = ">=3.11"`） | 系统里那台 `python -V` 是 3.13.15，与项目无关，别用它跑 `uv run` |
| `node` / `npm` | v24.11.1 / 11.6.2 | 前端与仓库根的 `npm run dev` 编排 |
| `docker` + `docker compose` | 29.8.1 / v5.5.1 | 两条路径都需要（A 要 postgres/neo4j 容器，`npm run dev` 会自己拉起 Docker Desktop）；compose 版本要支持 `--env-file` 与 `profiles` |
| 磁盘 | 镜像合计 ~1.6GB（后端 688MB + postgres 892MB）＋检索权重 1.1GB | 权重不烧进镜像，靠只读卷挂进容器（见 2.2） |
| 网络 | 构建期需要 pypi/apt 可达 | 内网/离线见 2.2 的"离线或内网"一段 |

### 2.1 路径 A · 本机进程 + Docker 中间件

```bash
# 1) 配置：LLM 与图谱项可留空，平台按规则引擎与内存案例库降级运行
#    注意：`Settings` 的 env_file 按进程工作目录解析，`backend/.env` 会被 pytest 一起读走。
#    本机实验请用一次性环境变量，别写进 .env——否则"全绿"量到的是你个人的机器偏好：
#      AEGIS_RETRIEVAL_ENABLED=true AEGIS_RETRIEVAL_INDEX_BACKEND=seekdb uv run python -m aegis.main
cp .env.example backend/.env

# 2) 依赖（三处：仓库根的 dev 编排、后端 uv、前端 npm）
npm install                       # 根：只装 concurrently 一个开发依赖，专为下面那条 `npm run dev`
cd backend && uv sync --extra dev --extra postgres --extra graph --extra retrieval
#    ↑ `npm run dev` 的本地后端连的是容器里那份 postgres（要 asyncpg/pgvector），知识层连容器 neo4j
#      （要 neo4j/graphiti），检索权重腿要 onnxruntime；缺哪个 extra，对应那条腿就静默降级——
#      状态以 `/api/v1/integrations` 为准。装 dev 能跑服务，但**跑不齐门禁**：其余驱动在别的 extra 里
#      （aiomqtt 在 iot、pymysql 在 seekdb……）。
#      要把整棵 tests/ 跑到与 CI 同集合，用下面这一句（`--extra` 是整表替换，必须一次列全）：
#      uv sync --extra dev --extra perf --extra postgres --extra iot --extra analytics \
#              --extra retrieval --extra edge --extra graph --extra seekdb --extra mcp
cd ../frontend && npm install
#    可选：一张图的「高德在线」底图档要配 key——frontend/.env.local 写 VITE_AMAP_KEY=…（该文件已 gitignore）。
#    配置后吉隆案例和西藏全域默认用高德。不配置时使用自托管地形。修改后重启 Vite。

# 3) 全量测试：范围是 tests/ 整棵树（含 tests/perf 与 tests/integration）
#    只跑 tests/unit 那一档子集不算门禁：2026-10-12 就是"本机子集全绿、CI 红"，
#    红在一个本机从没进过命令的 perf 用例上。
#    与 CI 的同集合=三条：`--frozen` 装齐全 extras、`PYTHONHASHSEED=0`（hypothesis 那条随 seed 抖，
#    mock 的随机种子也曾随进程变）、`--junitxml` 留计数（`-q` 叠 addopts 的 `-q` 是 `-qq`，汇总行会被吞）。
#    只装 dev 时 integration 里 2 个无环境门的文件会真跑、其余按缺 DSN/URL 自行跳过（这是实测，不是推断）。
cd ../backend && PYTHONHASHSEED=0 uv run pytest -q --junitxml=reports/junit-local.xml
uv run python scripts/ci_junit_guard.py reports/junit-local.xml   # 计数守卫：全体 skip 也算红（CI 三条 job 都跑它）

# 4) 前端类型检查与单测
cd ../frontend && npm run typecheck && npm run test

# 5) 起服务：仓库根一条命令 = Docker 基础设施 + 本地后端 + 前端（一份数据）
cd .. && npm run dev              # API http://127.0.0.1:8001/docs ｜ Web http://localhost:5173
#
#    顺序是固定的，脚本自己做完这五步（`scripts/dev.mjs`）：
#      1. Docker 引擎没起就先拉起 Docker Desktop（最多等 4 分钟，超时直接报错，不静默降级）；
#      2. `docker compose ... up -d` 起默认档：nats / postgres / neo4j；
#      3. 等 postgres healthy，停掉容器里的 aegis-backend / aegis-frontend——
#         本地后端接管，两个后端同时写同一个库会互相踩；
#      4. 起本地后端：AEGIS_STORE_BACKEND=postgres、DSN 指向容器那个库，知识层连容器 neo4j，
#         backend/data/models 在位时自动开检索权重；端口真源只有一个 AEGIS_DEV_PORT（默认 8001）；
#      5. 起 vite，/api 代理到同一个端口。
#
#    所以本地后端与容器后端读写的是**同一份 postgres**，不存在"两边各存一份"。
#    Ctrl+C 只停本地两端，容器保持运行；回到全容器形态：docker start aegis-backend aegis-frontend
#    换端口：AEGIS_DEV_PORT=8321 npm run dev
#    只起一端：npm run dev:backend / npm run dev:frontend
#    （前端要显式指到容器后端：AEGIS_API_TARGET=http://127.0.0.1:8000 npm run dev:frontend）

# 6) L3 智能体运行时三态：AEGIS_AGENT_RUNTIME = mock（默认，演练/压测对照）| real | off。
#    real 需配 LLM key，且与 mock 互斥——一个订阅面只挂一副，杜绝双跑抢答。
#    含 LLM 的协同事务走 LLM 档 deadline（AEGIS_SLA_AGENT_TXN_MS，默认 60s），
#    与调度档 ≤2s/≤10s（工作流量测点，禁入 LLM）分档并报表，见《课题6_架构升级方案》§5。
#
# 7) 灾种闭环六体（backend/src/aegis/agents/hazards/）：随 AEGIS_AGENT_RUNTIME=real 与
#    平台五段**同时装配**（没有实现选择开关），需要可选依赖 `uv sync --extra agents`（镜像里已带）；
#    没装则装配点如实留 warning 并只跑平台五段，平台照常起来。
#    六体各占一项能力（能力矩阵见 backend/src/aegis/agents/capabilities.py）：数据质量门
#    assess.data_quality / 因子引擎 assess.factor_risk / 情景仿真 assess.scenario_sim（闭环内腿）/
#    预警素材 execute.warn_content / 链内审计 feedback.chain_audit（闭环内腿）/ 闭环编排
#    plan.hazard_workflow（入口 POST /api/v1/hazards/workflow）。
#    它们的模型凭据只从环境变量读：AEGIS_HAZARD_LLM_API_KEY（留空则 LLM 腿降级为确定性模板）；
#    LLM 自带熔断（AEGIS_HAZARD_LLM_BREAKER_THRESHOLD=3 / _COOLDOWN_SECONDS=60），
#    熔断/台账/提示词注册表与平台**共用一份实现**（backend/src/aegis/agents/core/，见 docs/adr/0017）；
#    调用落共享台账，用量/首过率/时延在 GET /api/v1/metrics/latency 的治理出口里
#    与平台网关那本合并统计。
#    环境变量族 2026-11-11 改名 AEGIS_EXT_* → AEGIS_HAZARD_*（旧名仍可读，命中旧名记
#    deprecation 日志；部署面迁移完再删兼容分支，见 docs/adr/0017 后续项）。
#    结论是 demo 级：因子权重 MOCK、公式原型候选，输出带 source=hazard.factor_engine、
#    data_provenance.is_mock=true、human_review_suggested=true，置信度封顶 0.60。
#    数据面：研判段由平台推送证据包（窗口观测 + 区域画像）；出进程部署可配
#    AEGIS_HAZARD_DATA_API_URL/_TOKEN 经数据 API 拉取。
#    已知限制（图取消不掉、LLM 不回平台的提示注入围栏与模型路由、共享记忆未打通、
#    冰湖事件标志暂无遥测来源等）见 docs/adr/0011、docs/adr/0012、docs/adr/0013 的
#    "已知限制"一节与 docs/architecture.md §3.1。
```

跑起来后按这几条自查（都不需要额外工具）：

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8001/healthz    # 200
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8001/readyz     # 200
curl -s http://127.0.0.1:8001/api/v1/integrations | head -c 400           # 每条腿的 driver，见 2.3
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:5173/dashboard  # 200（vite 代理到后端）
```

`npm run dev` 起来的是**一份数据**的形态：`store=postgres`、`memory=postgres`、
`retrieval=bge-m3-int8`（`backend/data/models` 在位时）、`knowledge=graphiti`（没有 LLM key 时建索引失败、
回退 16 条内置预案，状态行如实标 `degraded`——与容器版同形）、`tracing=otlp→jaeger`（observability 档起着时）、
`analytics=off`、`delivery=mock`。这些腿接没接上以 `/api/v1/integrations` 为准，别把"200"读成"接上了"。

要跑"完全离线"的规则引擎形态（不碰 Docker、`store=memory`、`bus=memory`、`retrieval=off`），
手工 `cd backend && uv run python -m aegis.main` 即可（`backend/.env` 就是那套配置）。但那是**另一份数据**，
别和 `npm run dev` 混着用——两套各存一份，正是 2026-10-24 之前"越用越乱"的来源。

### 2.2 路径 B · Docker：后端与依赖进容器（Web 端仍在宿主机）

**先把形态说准**：`deploy/docker-compose.yml` 里**没有前端服务**——容器只编排后端与它依赖的中间件。
路径 B 与路径 A 的差别只在"后端跑在哪"：路径 A（`npm run dev`）后端跑本机、连着容器里的同一份 postgres；
路径 B 是后端也进容器（`--profile app`），**同一份数据，不是两份**。
要让 vite 配容器后端：`AEGIS_API_TARGET=http://127.0.0.1:8000 npm run dev:frontend`
（别直接 `npm run dev`——它会停掉容器后端让本地后端接管，见 2.1 步骤 5）。
容器 healthy 时宿主机 `curl :8000/readyz` 与 `:8000/api/v1/integrations` 都回 200。
要静态托管就 `npm run build`（实测 51.8s，产出 `frontend/dist` 约 50MB，含 Cesium/底图/地形资产），
但得**自备反向代理**转发 `/api`、`/metrics`、`/healthz`、`/readyz` 四个前缀到后端——本仓不提供站点配置，
`vite preview` 也不带代理（代理只配在 `server` 段），拿它当部署用会一路 404。

profile 分层（本机实测：用模板作 `--env-file`、四条 profile 一起 `config --quiet` 通过；不带 `--env-file` 则当场报 5 个必填项，见 2.3 第 1 条）：

| profile | 起什么 | 谁在用 |
| --- | --- | --- |
| 默认（不带 `--profile`） | `nats`、`postgres`、`neo4j` | 总线 / 关系+空间+向量主存 / 图谱腿 |
| `app` | `backend` | 平台 API 与链路（`env_file: ../.env`，服务名走 compose 网络） |
| `iot` | `emqx` | MQTT 推送腿；默认 `AEGIS_MQTT_ENABLED=false`，不开这条腿 |
| `observability` | `prometheus`、`alertmanager`、`jaeger` | 指标抓取、告警链路、跨度取证（**先起它**，应用才不会把跨度只留在本地）。本轮重写文档时这一档只做到 `config` 解析通过，没有重新起栈取证；起过并量过的记录在 `deploy/observability/README.md` 与 `docs/REPORT.md` |
| `reserved` | `minio`、`redis` | **目前没有消费方**（配置面没有对应键，代码里 0 处 import），所以移出默认档。移出还有一层硬原因：`minio/minio:latest` 已不可拉取（本机实测 `pull access denied`），留在默认档会让每个照文档做的人在 `up` 的第一条命令上失败 |

2026-10-17 复核：`.env.example` 的占位与 compose 里五处 `${VAR:?}` 必填项逐一对得上；两个 Dockerfile 都自带
`HEALTHCHECK`（backend 打 `/healthz`、postgres 打 `pg_isready`），所以 backend 的
`depends_on: condition: service_healthy` 链成立——compose 文件的服务段里没写 postgres 的 healthcheck 不是缺漏。

```bash
# 1) 配置落点：仓库根这份给 compose 插值与容器 env_file；backend/.env 只给本机直接跑的进程
cp .env.example .env
$EDITOR .env        # 上生产前逐个改掉占位口令；要真智能体再填 AEGIS_LLM_API_KEY 并把 AEGIS_AGENT_RUNTIME 改成 real
#    注意 compose 会**整个文件**插值，不只你选中的 profile：实测只删掉 MINIO_ROOT_PASSWORD 一项，
#    哪怕只带 `--profile app` 也会失败（`required variable MINIO_ROOT_PASSWORD is missing a value`）。
#    模板里这四项都给了占位值——POSTGRES_PASSWORD / NEO4J_PASSWORD / MINIO_ROOT_PASSWORD /
#    EMQX_DASHBOARD_PASSWORD——所以照上面 cp 完直接跑就能过解析，但别把占位值留到现场。
#    两份 .env 各有用途，别把实验开关写进 backend/.env——pytest 也会读它（见 2.1 的提醒）。

# 2) 先只解析不启动：这一步会把"必填变量没给"当场暴露出来
docker compose --env-file .env -f deploy/docker-compose.yml --profile app --profile iot --profile observability config --quiet

# 3) 可观测栈先起
docker compose --env-file .env -f deploy/docker-compose.yml --profile observability up -d

# 4) 应用栈：首次会构建镜像，再起容器。本机实测构建耗时——postgres `--no-cache` 冷构建 13.5s
#    （基座镜像已在本地时；全新机器还要先拉 ~892MB 的 postgis 基座），backend 约 13 分钟（688MB，
#    绝大部分时间在下依赖）。起好后用 ps 看 backend 到 healthy 再往下走，别只看 Started。
docker compose --env-file .env -f deploy/docker-compose.yml --profile app up -d
docker compose --env-file .env -f deploy/docker-compose.yml ps        # backend 的 STATUS 要读到 healthy
```

```bash
# 5) 检索权重不烧进镜像（1.1GB）：在能联网的机器上预置到 backend/data/models/，compose 以只读卷挂进 /models
python scripts/fetch_retrieval_models.py
docker compose --env-file .env -f deploy/docker-compose.yml restart backend   # 挂上权重后重启，密集腿才换成真模型

# 6) 图谱腿起来之后把 16 条内置预案灌进去（容器 workdir 就是 /app/backend，脚本随镜像一起装好）。
#    不灌这一句，召回照样有命中，但命中的全是容器里的内存兜底库，图谱那侧一条事实都没有——
#    实测到的表现场原文是链路里的这一行：`案例召回降级: NotFoundError`。
#    逐条落点由命令自己报（exit 3 = 有降级、4 = 写得进去却召回不到），别只看它有没有跑完：
docker compose --env-file .env -f deploy/docker-compose.yml exec backend python -m scripts.ingest_cases
```

起好之后按这几条判读，**不要只看 `/readyz`**（它 200 只说明进程活着）：

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/readyz
curl -s http://127.0.0.1:8000/api/v1/integrations | python -m json.tool | head -40
docker exec aegis-postgres psql -U aegis -d aegis -tAc \
  "select extname, extversion from pg_extension where extname in ('postgis','vector');"
docker compose --env-file .env -f deploy/docker-compose.yml exec backend python -m scripts.drill --scenario surge
docker compose --env-file .env -f deploy/docker-compose.yml exec backend python -m scripts.metrics_report --rounds 5
```

| 看哪 | 本机实测读回的值 | 读到别的值意味着什么 |
| --- | --- | --- |
| `store` 行 | `driver=postgres`、`connected=true`、`target=postgres:5432/aegis` | 服务名解析不到 ⇒ 依赖容器与后端不在同一网络（2.3 第 2 条） |
| `retrieval` 行 | `driver=bge-m3-int8`、`dense_leg=true`、`degraded=""` | `hashing-ngram-1024` ⇒ 权重没挂上，或被 `.env` 里的相对路径盖掉了 `AEGIS_RETRIEVAL_MODEL_DIR` |
| `knowledge` 行 | `driver=graphiti`（neo4j 在栈里时） | `in_memory` ⇒ 图谱腿没连上（neo4j 未起 / 凭据不符 / 索引初始化超时） |
| `memory` 行 | `driver=postgres` | `memory` ⇒ 共享记忆命名空间所在库没接上（007 迁移没跑到） |
| `delivery` / `tracing` 行 | `mock` / `local` | 这两条默认就不是真的；触达时间与链路取证都属于演练口径 |
| psql 扩展 | `postgis 3.5.2`、`vector 0.8.6` | 报 `extension not available` ⇒ 镜像不是本仓 `deploy/postgres` 构建出来的（2.3 第 5 条） |
| 链路各段 mode | 容器内 `POST /api/v1/reports` 实测：`assess/plan/execute = agent`（53/1903/3313ms），`perceive/feedback = local`——这一档是 2026-10-15 反馈腿派发接通**之前**的形状。接通后本机真栈（NATS + scratch Postgres + real 运行时，一条上报链）从库里读回：`feedback = agent`、19.538ms、note `触达回执已归档｜效果分 0.820｜归因腿 local｜建议 none`，同轮 `agent_memory` 落 1 行 `lesson`（refs 挂本次 `warning_id`）；该轮 `assess/plan/execute` 因供应商 503 落本地轨 | 全 `local` 而 `/api/v1/agents` 又 `online=0` ⇒ 智能体没注册或已停跳（看下一行）；只有 `feedback=local` 而别段是 `agent` ⇒ 反馈内环报错或归因不合契约，去看 `degradations` 里"反馈…"那一条 |
| `mcp` 行 | 模板默认 `AEGIS_MCP_ENABLED=false` ⇒ `driver=disabled`，此时 `/mcp/` 是 404（容器形态已于 2026-10-16 实测：改成 true 后 `driver=streamable-http`，独立客户端与 SDK 客户端都握到手，配令牌时无/错令牌=401、对令牌=200） | 改成 true 后读到 `absent` ⇒ 镜像里的 extras 少了 `mcp`（`deploy/Dockerfile` 那行 `uv sync` 会整表替换 extras，列漏一个就静默降级）。**注意镜像过期也是这一格**：本轮实测那台现成镜像是改动之前构建的，`find_spec("mcp")` 为 None，而读 Dockerfile 文本的守卫用例照样绿——改过 extras 必须重建镜像并从容器里读这一行确认 |
| 智能体注册 | `GET /api/v1/agents` 实测回 `online=5`、id 是 `assess.mock01` 等五条 | 后缀就是档位：`.mock01` 是替身、`.real01` 是真内环；`online=0` 而 items 仍有五条 ⇒ 心跳停更但条目在册（见 2.3 第 8 条） |

容器里的智能体档由**仓库根 `.env`** 的 `AEGIS_AGENT_RUNTIME` 决定（模板给的是 `mock`，所以实测那五条是
`*.mock01`）：要跑真智能体就改成 `real`，再
`docker compose --env-file .env -f deploy/docker-compose.yml restart backend`；`real` 与 `mock` 互斥，
一个订阅面只挂一副。注意容器读的是**仓库根那份 `.env`**（`env_file: ../.env`），
改 `backend/.env` 对容器没有任何作用。

停机与清数据（**只有 `-v` 会删数据**，这条差别值得写在这里）：

```bash
docker compose --env-file .env -f deploy/docker-compose.yml --profile app --profile observability down   # 删容器与网络，卷留着（pg_data 等原样保住）
docker compose --env-file .env -f deploy/docker-compose.yml --profile app down -v                          # 连卷一起删＝回到干净环境，重装前确认一遍
```

### 2.3 这几处会咬人（每一条都是本机撞到的）

1. **省掉 `--env-file .env` 就起不来**。compose 的变量插值默认只去 compose 文件所在目录（`deploy/`）找 `.env`，
   而模板在仓库根。实测原文报错：
   `error while interpolating services.postgres.environment.POSTGRES_PASSWORD: required variable POSTGRES_PASSWORD is missing a value`
   ——一次性报 5 处必填插值（**4 个不同变量**：POSTGRES / NEO4J / MINIO / EMQX；`NEO4J_PASSWORD`
   出现两次，一次灌给 neo4j 的 `NEO4J_AUTH`、一次灌给 backend 的 `AEGIS_NEO4J_PASSWORD`），
   所以每条 compose 命令都得带上这个开关。
2. **`docker run` 起的依赖容器不在 compose 网络上**：backend 里 `nats`/`postgres`/`neo4j` 三个服务名全都解析不到，
   而每条腿仍然各自优雅降级——`/readyz` 照旧 200，于是"什么都没接上"被读成"部署成功"。
   要么整个栈都用这一份 compose 起，要么先把依赖挂进同一网络并带别名：
   `docker network connect --alias nats <compose 网络> aegis-nats`（postgres/neo4j 同理）。
   **反方向的坑也实测到了**：用 `docker compose up --no-deps backend` 去复用外来容器，服务名在启动窗口内可能还没就绪，
   后端会卡在 `nats: no servers available for connection`（`NoServersError`）反复重试、`/healthz` 始终连接被拒——
   别把这条捷径当文档路径。
3. **外来容器的名字会挡 compose 的路**：
   `Error response from daemon: Conflict. The container name "/aegis-neo4j" is already in use by container "4b32e2..."`。
   先 `docker rename aegis-neo4j legacy-neo4j`（或删掉旧容器）再 `up`；改名是安全做法，数据卷不动。
4. **`nats` 的 `-m 8222` 不是可选项**：它的 healthcheck 打的正是 8222，缺了它 backend 的
   `depends_on: service_healthy` 永远不满足。`docker compose config` 查不出这种错（它只看语法）。
5. **postgres 镜像的构建源已经换过位置**：基座 `postgis/postgis:17-3.5` 是 Debian 11(bullseye)，
   而 PGDG 撤掉了 `bullseye-pgdg` 的当前发布目录（`dists/bullseye-pgdg/Release` 现在 404，apt 报
   `does not have a Release file` ⇒ 构建退出码 100）。`deploy/postgres/Dockerfile` 现在把源指到
   `apt-archive.postgresql.org`，**保住的是本仓量过的那一版数据面**（PostgreSQL 17.5 / PostGIS 3.5.2 / pgvector 0.8.6）；
   归档源不再跟安全更新，这是明知故犯的取舍，升级条件与复跑清单写在那个文件的注释里。
6. **权重目录要在 compose 里钉死成挂载点**：`environment`/`env_file` 的优先级高于镜像 `ENV`，
   镜像里的 `AEGIS_RETRIEVAL_MODEL_DIR=/models` 会被 `.env` 的 `./data/models` 盖掉 ⇒ 容器去
   `/app/backend/data/models` 找权重，找不到就把密集腿静默换成词面近似，状态行只剩一个不同的 `driver` 值。
7. **重启后列表页能看见最近的历史，但看不全**。`store` 这条腿的读模型仍是进程内视图
   （`self._read = read_model or PlatformStore()`），但**启动时会把最近 N 条
   warnings/tasks 从库里回填**（`read_backfill_limit`，默认 500，`container._backfill_read_model`；
   失败只记日志、不影响读写）。所以重启后 `GET /api/v1/warnings` 能看到最近 500 条，
   **超出的历史查不到**；`chains` 不回填（没有行反序列化函数），`chain.list` 按需查库。
   要看全量历史用直查库的那批出口（`psql`、`/api/v1/geo/*`、`scripts.accuracy_replay --from-store`）。
8. **`/api/v1/agents` 的 `online` 与 `items` 可能各说各话**。本机跑了两小时后读到 `online=0`，
   而 `items` 里 `assess.real01` 等五条仍在册（`healthy=false`、`idle_seconds≈7255`、`served=1`、`failed=1`），
   同时 `gateway_counters.no_agent` 仍是 0——"这副耳朵已经不跳了"与"请求被派给了谁"没对上。
   判读时把 `healthy`/`idle_seconds`/`served` 一起看，别只拿 `online` 当在线证明（已单列待修；
   2026-10-31 `da621bf` 已做注册心跳自愈与盘面去重，是否覆盖本条尚未复测）。
9. **`uv sync` 的 `--extra` 是整表替换，不是增量**。本机实测：在已装齐 extras 的虚拟环境上跑
   `uv sync --extra dev --extra mcp`，它把没点名的 `postgres/iot/analytics/graph/retrieval` 一并**卸掉**了，
   并在删除被运行中进程占用的 `.pyd` 时中断，留下一个 `import asyncpg` 直接崩的半残环境。
   加一条腿要把已点名的 extras 一起写上（`--extra dev --extra postgres --extra iot ... --extra mcp`），
   改完用 `python -c "import asyncpg"` 这类真导入确认，而不是只看命令退出码 0。
10. **MCP 握手 URL 要带尾斜杠**（`/mcp/`）：`/mcp` 由框架发 307，是否跟随由客户端决定，配错的表现代码是"连上了但没回应"。
    另外这一面读到的数与 REST 同源，也**继承同一个待修缺陷**：新起的进程 `telemetry.query` 回 `count=0`
    （第 7 条那个"读视图不回填"；同一进程、同一参数的 `GET /api/v1/telemetry` 也回 0，而库里 `telemetry_readings` 有 453628 行），
    所以别把工具面的 0 读成"MCP 没接上库"。
11. **配了 `AEGIS_SERVICE_TOKEN` 之后，业务 API 整面都要凭据，前端也带得上**。闸是一条 HTTP 中间件，
    口径只有一句"路径在 `/api/` 下就要凭据"，认 `X-Aegis-Token` 与 `Authorization: Bearer` 两种头；
    MCP 工具面 `/mcp/` 自成一闸、共用同一枚令牌。`/healthz`、`/readyz`、`/metrics`、`/docs` 不吃闸——
    容器探针与 Prometheus 不该带业务凭据。上一版是在 11 条路由上手工挂 `dependencies=`，
    于是"配了令牌"与"真的在拦"其实是两件事（`/api/v1/warnings`、`/api/v1/rules/*`、`/api/v1/reports`
    谁都能读写）；现在判据从路由表取路径逐条指认，新增端点默认被覆盖。
    前端在每页内容底部的"服务令牌"一行粘贴一次（存本机 localStorage），此后取数请求、事件流、
    智能体 SSE 全部带上；被 401 时那一行会红着提示重新粘贴。**令牌明文存在这台浏览器里**，
    共用机器上别拿高权限令牌去填——取舍与替代方案见 `docs/REPORT.md` 的 §4.8.1 一节。
    改了鉴权面之后跑 `backend/scripts/smoke_service_token.py`（真进程真端口，19 项检查，不进 CI）。
12. **重启后 `GET /api/v1/events` 是空的，但审计端点不是**：前者读进程内视图（第 7 条同源），后者
    `GET /api/v1/audit/chain/{trace_id}` 直读 `chain_runs`。要查"这条预警当时是哪个模型、哪版 prompt 产的"，
    用后者——2026-10-12 实测：重启后事件列表读到 0 条，同一 trace 经审计端点仍 `found=true` 且五段凭证齐全。

### 2.4 出口一览

> 端口口径：Docker 栈（路径 B）发布在 **8000**，本地 `npm run dev`（路径 A）起在 **8001**
> （`AEGIS_DEV_PORT` 可改）。下面统一按 8000 写，本地开发时把端口换成 8001 即可。

接口文档 `http://localhost:8000/docs`　指标 `http://localhost:8000/metrics`
装配事实（哪条腿在跑、哪条腿是瘸的）`http://localhost:8000/api/v1/integrations`——`/dashboard` 页底有同源面板
告警台账与处置空间（P2 面，2026-11-04 起）：`GET /api/v1/alerts`（在案告警，分级打断）与
`POST /api/v1/alerts/{id}/ack|transfer|snooze`（接手/转派/稍后，ack 幂等）、`GET /api/v1/spaces`
（一预警一处置空间）与 `POST /api/v1/spaces/{id}/tasks/{task_id}/claim|ack|transfer`（认领/回执/移交，
`expected_version` 乐观锁）、`GET /api/v1/notifications`（站内通知）——三面共用一条 SSE 流按 subject 分流
四类记忆门面的读出口 `http://localhost:8000/api/v1/memory/categories?q=`（每类分开说"这条腿没接"与"接了但没命中"；
`memory` 那一行的 `detail.categories` 是不查询就能看见的接没接）
告警链路取证口径 `deploy/observability/README.md`
阈值建议闭环（§3.5 后半截，要 postgres 才有）：`GET /api/v1/feedback/suggestions` 看待确认清单、
`POST .../{id}/confirm` 由人给出新阈值并长出 `trigger_rules` 新版本（`reviewer`=签字人、`calibration_basis` 回指建议号）、
`POST .../{id}/reject` 驳回留痕。确认的载荷里**数字由人给**，模型那条只是理由；`expected_version` 对不上是 409（防"凭三周前看到的那一屏覆盖掉别人刚改的判断"）。
没接 Postgres 时三条一律 503 并说清缺哪条腿。
低置信护栏的读者（§3.5 的另一半）：`GET /api/v1/review/pending` 把"智能体建议人工核签"的那些链路
捞成待办，出处是 `chain_runs.risk` 里的 `human_review_suggested` 一列事实（此前它只活在 `rationale`
那句文本里，而文本不能查、不能数、不能变成待办）。`already_reviewed` 认的是 D9 那张真表
`warning_truth_labels`（`case_id` 即 `event_id`）；没接标注面时这一格是 **null** 而不是 false——
把"查不到"说成"没签过"，值班员会去重签一遍已经签过的。
推演沙盒（§3.6/§4.4，演示口径非 SLA）：`POST /api/v1/simulation/run` 交 K×T 报告，MCP 侧同名工具 `simulation.run`
（非默认面，要在 `AEGIS_MCP_TOOLS` 里点名）。两个门面给的是**同一份确定性模型**的结果，`roles.policy`
说清这一份是 `rule` 档还是 `llm` 档；开 LLM 档要 `AEGIS_SIMULATION_ROLES_LLM=true` 且有模型凭据
（一次 T=5 要点 20 次模型，这钱由部署方按演练需求决定）。
MCP 工具面（默认关）`http://localhost:8000/mcp/`——**尾斜杠是必需的**（`/mcp` 由框架发 307，是否跟随由客户端决定）；
开启要两步：装可选依赖 `uv sync --extra dev --extra mcp`（extras 整表替换，已有的要列全）+ `AEGIS_MCP_ENABLED=true`。配了 `AEGIS_SERVICE_TOKEN` 时这一面与数据 API
共用同一个令牌，`X-Aegis-Token` 与 `Authorization: Bearer` 两种头都认。
真智能体的佐证取数走哪张门面由 `AEGIS_AGENT_CONTEXT_FACE` 决定（`auto`（默认）/ `rest` / `mcp`，见 `.env.example`）：
`auto` 跟着部署形态走——本进程装得出工具面就走 MCP，否则继续走 REST 兼容面；显式点 `mcp` 而没有工具面时**启动当场失败**，
不静退回 REST。当前生效的那一张写在 `/api/v1/integrations` 的 `mcp` 行 `detail.agent_context_face`。
工具面清单共 7 项，默认只送 5 项只读（`simulation.run` 与唯一的写工具 `memory.write` 要显式点名，后者还要 `AEGIS_MCP_ALLOW_WRITE_TOOLS=true` 这把第二钥匙）；
§4.3 那四类记忆经 `memory.categories` 出得来，`connected`/`items`/`note` 三种现场是分开的三个字段——**"这条腿没接"与"接了但没命中"不是一回事**。
每次调用都留时延：状态行 `detail.latency_ms[工具]` 给 count/p50/p95/max，账本另有一条聚合线 `mcp_tool_ms`（失败的调用也算一次，`outcome=error`）。
2026-10-16 容器形态实测（规则档、各工具 15 次；同一台容器另用 MCP Inspector 2.11.0 的 CLI 列出同样 5 项工具并调到真读数——第三方客户端只测到这一种产品）：服务端 p50 0.010—0.178 ms，而客户端墙钟 p50 6.27—7.33 ms——
**差值几乎全在往返与协议握手，不在取数本身**，所以要给智能体换门面之前先想清楚这一毫秒数换不换得起。


### Web 页面（纯 Web，响应式，无原生移动端）

> 本节口径截至 **2026-11-14 `dd5b576`**；页面形态的逐批改动记在 `docs/AGENT_PROGRESS.md` 工作日志。

外壳是**透明顶栏**（2026-10-30 `46bf57a` 起，10-17 那版可折叠侧栏已整块退役）：导航横向一排，
按 `router.ts` 的 `NAV_GROUPS` 分组渲染（值班主线 4：态势总览/监测预警/一张图/流程编排；系统 1：指标量测），
当前项是半透明白色圆角胶囊；顶栏右列自左向右固定为「状态胶囊 → 浅/深主题 → AEGIS 品牌」，
主题只留浅/深两档（老用户 `aegis.theme=system` 的偏好仍按系统解析）。分组数据仍是导航真源，
只是渲染形态从侧栏换成横排，窄屏由顶栏自身横向滚动承接。
**顶栏下方另有一条Ⅰ/Ⅱ级告警常驻横幅**（未确认条数 + 在案条数 + 处置入口指引）——抽屉关着也看得见。
**智能助手是全站右下角的悬浮图标**（56px，可竖直拖拽）：点开是右侧抽屉，打开时主内容让位而不是被盖住，
宽度可拖 320–480px 并持久化；`/assistant` 路由保留但标 `nav:false`。`/warnings` 与 `/simulation`
同样标 `nav:false`、顶栏无入口（深链直达），这是有意的信息架构决定，不是遗漏。
`/workflow` 是沉浸式页面：顶栏/服务令牌条/页脚整块不渲染，改用 56px 编辑器头；一张图铺满顶栏以下全屏，
工具条与状态/图层面板浮在图上。以下按页面路由说明各页内容：

| 页面 | 路由 | 入口 | 内容 |
| --- | --- | --- | --- |
| 态势总览 | `/dashboard` | 顶栏·值班处置 | 待办与监测摘要、可联动的风险地图和区域详情。手机点击地图入口后加载底图，历史读数和完整告警按需打开。查询参数 `region`、`station`、`warning` 保存当前选中对象。 |
| 监测预警 | `/monitor` | 顶栏·值班主线 | 遥测明细与时序曲线、劣化读数缺口显示、一键发起激增/背景演练；**人工上报入口**（群防群治表单 → 三路解析 → 同一条链路，回显等级/置信/`decided_by`/是否转人工核签与三腿留痕；低置信度由平台自动开出 `human_review` 核签工单，回执带回实例号与待签节点） |
| 区域风险地图 | `/map` | 态势总览内嵌与全屏 | 配置 `frontend/.env.local` 的 `VITE_AMAP_KEY` 后，吉隆案例和西藏全域使用高德卫星与路网。吉隆在高德底图上支持高程剖面和双时刻降水切换，本地地形支持降水分屏。在线加载失败或断网时使用本地地形。链接可用 `?view=tibet&basemap=offline` 指定离线底图。站点与预警点位共用渲染计划，高德档按 WGS84→GCJ-02 纠偏。 |
| 热海伊豆山三维复原 | `/map/cases/atami-izusan` | 态势总览·历史案例 | 灾前和灾后实测裸地、经核验的高程差、源头至沟道的测线及网代站小时雨量。分享地址可固定产物版本。 |
| 流程编排 | `/workflow` | 顶栏·值班主线 | **沉浸式外壳**（顶栏/服务令牌条/页脚整块不渲染，56px 编辑器头）；Vue Flow 画布：面板可拖 18 类、引擎注册 19 类（`chain_stage` 是内部原语；每一类都有引擎级分派证据，见 `tests/unit/test_workflow_node_dispatch_matrix.py`）、版本化定义与实例运行、试运行与实例图、人工决策/改参/旁路。配置里点名的 `upstream` 必须是画布上的连线，定义期就校验 |
| 指标量测 | `/metrics` | 顶栏·系统 | 运行时埋点的 P50/P95/最大时延 vs 阈值判定、协同成功率、越限项；2026-11-03 起上排两卡 50/50、柱状图圆角渐变与 P95 峰值高亮 |
| 智能助手 | `/assistant` | 全站悬浮图标（抽屉）＋顶栏末项 | 对话式界面：用户气泡靠右、回答为主回复，过程帧折进「过程 ｜ N 帧」一行（点开才是 meta/intent/status/result 等帧记录）；**页面态是值班台布局**（2026-11-13 `84f1a65` 起：左会话占满全高、右栏告警/处置竖排互补拉杆，左:右 ≈ 2:1，整页可滚并带整页拉杆），**抽屉态是会话优先**（下条）。动作注册表是能力唯一真源，LLM 只有规划/选择权、执行权在服务端按席位角色判。**指令即执行、助手不放大权限**：操作者角色内本来能做的即执行，仅发布/批量/改规则/设备控制四类保留本人一次确认（提案卡内嵌会话流）；整体批量指令与注册表外动作一律拒绝并留痕。除预警/任务/通知动作外，还可按 `name=…` 启动工作流、对 `wfi_…` 做人工决策或中止、用显式 `rule_id/metric/threshold/version` 确认或调整阈值、按白名单下发设备指令——这七个 L4 动作同样受席位角色与提案确认闸约束，阈值数字一律由操作者给出、不由模型生成。抽屉形态是**会话优先**（2026-11-14 `dd5b576` 起）：问答框常驻抽屉底，「在案告警」与「处置空间」收进两枚图标（带实时计数徽标），点开滑出、一次只开一块、Esc 先收层再关抽屉；站内通知随告警面板呈现。三者共用同一条 SSE 流按 subject 分流，断线重连按台账对账。告警卡带分级打断与接手/转派/稍后，处置空间是一预警一空间（任务认领/回执/移交走 `/spaces`，`expected_version` 乐观锁、409 即"已被他人处置"并自动对账）。高安全部署可开 `AEGIS_ASSISTANT_DUAL_REVIEW_ENABLED`：四类不可逆动作（发布预警/批量/改规则/设备控制）要求两名不同且达到角色门槛的席位各投一票，默认关闭时仍是本人一次确认。经助手执行的每条写动作都落 `audit_ops` 审计流水（意图在执行前、结果在执行后，与状态迁移同事务；越权尝试记 `unknown` 并留拒绝原因），`AEGIS_AUDIT_RETENTION_MONTHS=24` 控制热分区保留期。未配 LLM 时如实显示"语义服务未配置"而不是装可用。抽屉打开时主内容让位，宽度可拖 320–480px |
| 预警发布 | `/warnings` | 深链（顶栏无入口） | 预警列表与详情、藏汉双语正文（待译显式标注）、通道投递回执、关联任务单元 |
| 推演沙盒 | `/simulation` | 深链（顶栏无入口） | §3.6/§4.4 的报告出口：K 情景 × T 轮 → 次生灾害概率矩阵、关键时间线（**每个在场角色一列票** + 本轮汇聚生效的预案）、预案对比、成本降档说明；页顶写"角色档位"是 `rule` 还是 `llm`、实问几次回落几次，缺键报告在边界上判读失败而不是画空表；未点"发起推演"时页面一个概率数字都不出现 |

### 热海历史案例的离线复现

在 `backend` 目录用 Python 3.12 及 PDAL 2.10.2 CLI 生成案例。可单独安装 Python 环境，运行服务时只需要派生产物。

```powershell
uv venv ../.tmp-data/atami-env --python 3.12
$python = '../.tmp-data/atami-env/Scripts/python.exe'
uv pip install --python $python "numpy==2.5.5" "rasterio==1.5.2" "pyproj==3.8.0" "trimesh==5.2.2" "laspy==2.7.0" "pillow==13.0.0" "scipy==1.18.1" "beautifulsoup4==4.15.0"
& $python -m scripts.derive_atami_scene --input ../.tmp-data/atami-izusan/originals --fetch
```

- PDAL 需要可在终端直接运行，也可以用 `--pdal` 指定路径。原件约 1 GB，建议留出 3 GB 工作空间。已下载的输入文件在再次运行时会复用。
- 灾前 LAS 只取第 2 类地面点。灾后使用静冈县公开的地面点云。PDAL 和 rasterio 在 JGD2011 平面直角坐标系第 VIII 区生成对齐的 1 米格网。稳定地面留出检验、东日独立航测复核和差分阈值见处理回执。差分覆盖国土地理院解译范围内的双期有效格点，发布的 GLB 使用 GSIGEO2011 配准显示高度。原件与署名详见[静冈县资料](https://www.pref.shizuoka.jp/bosaikinkyu/saigai/atamidosha/1035911.html)、[国土地理院灾情调查](https://www.gsi.go.jp/BOUSAI/R3_0701_heavyrain.html)和[日本气象厅逐小时记录](https://www.data.jma.go.jp/stats/etrn/view/hourly_s1.php?block_no=47668&day=3&month=7&prec_no=50&view=&year=2021)。
- 通过核验后，脚本把 3D Tiles、读数索引、清单和回执写入 `backend/data/cases/atami-izusan/<version>/`，最后更新 `current.json`。旧版本可继续通过历史分享链接访问。标准 Docker 部署以只读方式挂载 `backend/data/cases`。静态托管前端时，将同源 `/api/` 和 `/case-assets/` 转发到后端。

## 3. 可选子系统：接得上、退得掉、看得见

平台内核（总线/网关/链路/工作流）不 import 任何可选后端；`integrations/` 包是唯一装配点。
"没装 extra / 连不上后端 / 配置关闭"三种情况都不改变链路语义，只改变状态表里的一行事实——
**"装配时跳过"与"跑起来后降级"必须是两行不同的事实**，否则运维只能靠猜。

下表是 `/api/v1/integrations` 报出的**十四条装配腿**（store / analytics / knowledge / retrieval /
memory / mcp / mqtt / weather / **precip** / **precip_hourly** / **simulator** / outbound / delivery / tracing）——前端有一道对账门禁钉住这组名字。
**`agents` 不在其中**：它是**运行时三态**（`mock` / `real` / `off`），不是装配腿——
`real` 装配真实本体（LLM 凭据可留空——平台与灾种各自独立，缺凭据的那一腿走确定性兜底）且与 mock
互斥（同一订阅面只挂一副）；智能体缺位/超时/产出不合契约时按段降级规则轨并写入 `degradations`；
`off` 时五段全部走平台降级轨。

`precip`（外部逐日降水腿，2026-11-17 起）是平台**第一个真实雨量来源**：读
`scripts/derive_precip_station_daily.py` 产出的站点逐日表，只产 `rain_cumulative_24h`
（24 小时累计，喂规则轨），**不产** `rainfall_mm_h`（日累计与小时雨强口径不同，禁止近似折算）。
默认关，填 `AEGIS_PRECIP_DAILY_FILE` 且文件在位才有这条腿。

`precip_hourly`（外部逐小时降水腿，2026-11-20 起）补的正是因子引擎的 `rainfall_mm_h`：
读 `scripts/fetch_precip_hourly_openmeteo.py` 从 Open-Meteo archive API（**CC BY 4.0**，
匿名可调）合并出的站点逐小时表，只产 `precip_mm_h`（经派生表恒等换算成因子，连接器不绕开口径）。
两条腿一个口径一件事：24h 累计归逐日腿、小时雨强归这条腿，不重叠、不双计。
同样默认关，填 `AEGIS_PRECIP_HOURLY_FILE` 且文件在位才有；源停更超过 6 小时整轮不产读数
（陈年数据冒充当前雨情比没数据更危险），状态面用 `stale_rounds` 如实报。

地图「天气与雨情」有独立的只读接口。当前天气由后端从 Open-Meteo 取吉隆口岸和上游两个参考点的模式数据，界面展示有效时间、降雨和未来 6 小时预报。回放使用本地 CHM_PRE V2 逐日网格和已有 Open-Meteo 县域小时表，保留缺测，不参与遥测摄取。Open-Meteo 公共接口供非商业用途，可通过 `AEGIS_WEATHER_MAP_ENABLED=false` 关闭外部取数。

地图可直接读取仓库随附的历史降水数据。数据来源、日期范围和重新生成方法见[历史降水数据说明](backend/data/precip/README.md)。部署可用 `AEGIS_WEATHER_MAP_DATA_DIR` 指向包含 `map_rain/`、`stations.csv` 和 `openmeteo/openmeteo_hourly.csv` 的目录。

| 腿 | 驱动取值 | 关闭 / 降级时的行为 |
| --- | --- | --- |
| `store` | `memory` \| `postgres` | 落库失败不换实现：内存读视图照常服务，写侧进有界缓冲重试并按计数暴露。读视图是进程内的，但**启动时回填最近 N 条**（`read_backfill_limit`，默认 500）；超出的历史与 `chains` 仍查不到，需走直查库的出口，见 2.3 第 7 条 |
| `analytics` | `off` \| `clickhouse` \| `duckdb` | `off` 时链路里根本不出现 OLAP 代码路径；启用时只 write-behind 入队，热路径永不等 OLAP |
| `knowledge` | `in_memory` \| `graphiti` | 图谱缺位时召回自动落到内置预案库（性质与逐条出处随召回结果一起外显），预案生成照旧完成。写入侧有生产调用点：单条 `POST /api/v1/knowledge/cases` 与整批 `scripts.ingest_cases`，两者响应里的 `driver/degraded/reason` 说清这条案例究竟落在图谱还是只在内存；启动期建一次图谱索引（失败作为 `schema_error`），停服期关一次图谱连接（关不上作为 `close_error`），两件事都出现在这一行 |
| `retrieval` | `off` \| `hybrid` | 权重缺失时稠密腿换确定性词面近似并在 `driver/degraded` 上标出；该分数不得进任何准确率汇报。索引引擎可切 `local`（pgvector + 进程内 BM25）或 `seekdb`（向量 ANN 与 ngram 中文全文同库），切换只改装配，两腿语义与凭证结构不变。**默认是 `local`**：2026-10-02 实测过 seekdb 的几何/约束/LATERAL 能力后，它仍只作为显式 POC 打开，`tests/unit/test_retrieval_wiring.py::TestSeekdbIsNotInTheDefaultShape` 用双向变异把"local 装配去碰 seekdb 代码路径"钉成红 |
| `mqtt` | `off` \| `mqtt` | 推送腿未起不阻断平台；broker 连接状态、读数与溢出计数、`last_error` 全部外显 |
| `weather` | `off` \| `http` | 拉取腿未配 base_url 时完全不存在；启用时按源隔离失败，轮次/条数/失败次数进状态行 |
| `outbound` | `off` \| `http` | 工作流外呼（`api_call` / `device_control` 的出口）：主机白名单为空时整条不接入，节点按"缺少依赖服务"响亮失败；开着时调用/拒发/失败三个计数与 `last_error` 全进状态行，白名单命中的拒发会把这条腿标成降级运行 |
| `tracing` | `local` \| `otlp` | 无 OTLP 端点时跨度只落本地——这一行必须说真话，否则"接了 Jaeger"是假的 |
| `mcp` | `disabled` \| `absent` \| `streamable-http` | 标准 MCP 工具面（§4.2，官方 SDK 的 streamable HTTP）。关着时 `/mcp` 这条路径**不存在**（404），而不是"在但一律 503"；开着但没装可选依赖时路径在、一律 503，且这一行读成 `driver=absent` 并附那条 `--extra mcp` 安装提示——两种"没有工具面"必须能被分辨。装配起来后 `detail` 里同时给 `exposed_tools` 与 `absent_tools`：某条腿没装配（如检索关）时对应工具**不注册**而记入缺席，不留一个"列得到却调不动"的假工具。调用数/失败数/`last_error` 每次读这一行时从运行期台账重取（读数由 `tests/api/test_mcp_api.py::test_腿断了过线报工具错误并把成因带进状态行` 断言：一次失败调用后 `calls={"telemetry.query":1}`、`failures` 同值、成因原样带出）。`detail.agent_context_face` 另说清**研判取数当前走哪张门面**：`mcp` = 真智能体经这张工具面取佐证，`rest` = 走 REST 兼容面，`未起真运行时` = `agent_runtime` 不是 real——"面开着"与"取数切过去了"是两件事，只看前者会读成后者 |

案例入库有两条入口，走的是同一个装配点：单条 `POST /api/v1/knowledge/cases`，整批
`uv run python -m scripts.ingest_cases`（内置 16 条预案模板，或 `--source cases.json` 换外部库）。

```bash
curl -s -X POST http://localhost:8000/api/v1/knowledge/cases \
  -H 'Content-Type: application/json' -d @case.json
# {"case_id":"case_…","driver":"graphiti","degraded":false,"reason":"","title":"…"}

uv run python -m scripts.ingest_cases --dry-run    # 只看要灌哪些条
uv run python -m scripts.ingest_cases              # 整库回填，逐条报落点并回读验证
# {"total":16,"landed":16,"degraded":0,"by_driver":{"graphiti":16},"recall_checked":16,…}
```

两条入口的响应都必须回答"落在哪一侧"，因为图谱写失败时降级链仍会把案例收进进程内库——只看
200 会读成"案例时序知识已更新"，而图其实是空的。批量命令因此还做一次回读（`--no-verify` 可跳过）：
写入返回成功只说明驱动收了字节，能被召回查回来才说明预案真的进了回路；写进去了却召回不到会以
退出码 4 单独报出来。内存形态默认拒绝（`--allow-memory` 才灌，结果里写明 `durable=false`）。
这条写路径刻意不挂进任何自动链路：Graphiti 的一次 `add_episode` ≈ 4—7 次 LLM 调用，塞进预警/研判路径就直接把 ≤3min 指标买掉。

工作流里的 `api_call` / `device_control` 两类节点要向**画布上填写的 URL** 发请求，因此它们由一条
独立的闸管着：`AEGIS_WORKFLOW_HTTP_ALLOWED_HOSTS`（逗号分隔的主机白名单，默认空）与
`AEGIS_WORKFLOW_HTTP_TIMEOUT_MS`。留空即整条外呼腿不接入，这两类节点按"缺少依赖服务"响亮失败；
配上白名单后仍只放行 http/https、不跟随重定向、拒绝 URL 内嵌凭据，且异常与状态里只留
`scheme://host`。这条腿本身就是 `GET /api/v1/integrations` 上的一行 `outbound`：`enabled`/`driver`
与白名单（已收敛成主机名，凭据进不来）、`calls`/`rejected`/`failures` 三个计数、`last_error`
全都在里面；白名单命中（画布上填了不放行的主机）会把它标成"降级运行"，因为那正是
"节点为什么一直失败"的第一现场。

凭据一律不出现在状态接口与日志里：DSN/URI/端点都先脱敏（只留 `scheme://host[:port]/path`）再出口，
客户端与导出器仍拿到完整值。

## 4. 一键演练

> **演练腿默认关**（2026-11-17 起）：`AEGIS_SIMULATOR_ENABLED` 代码默认与 `.env.example`、
> compose 一处为 `false`。开着它按 surge 场景自产读数时，雨量会越过规则轨
> `R-DEBRIS-RAIN-1` 的阈值——平台会**自己给自己发橙色预警**。本机跑演示用 `npm run dev`
> （本地编排显式注入开启），或手动 `AEGIS_SIMULATOR_ENABLED=true`；
> 开没开由 `/api/v1/integrations` 的 `simulator` 行说明。
> 下面的 `scripts.drill` 自己造读数，不依赖这条腿的开关。

```bash
cd backend
uv run python -m scripts.drill --scenario surge     # 注入激增监测数据并跑通全链路
uv run python -m scripts.metrics_report             # 打印时延/成功率实测报告（对齐考核指标）
uv run python -m scripts.zenoh_poc                  # 站端↔网关弱网链路 POC（需要 zenoh 与本机端口）
uv run python -m scripts.load_curve --levels 1,10,30,60 --duration 25s
                                                    # 并发曲线：自己起服务、按梯度跑 Locust、报出拐点
uv run python -m scripts.emit_model_cards          # 各智能体模型卡片（模型/Prompt 版本/评测分；未评测如实 None）
uv run python -m scripts.quality_gate --baseline baselines/quality_baseline.json
                                                    # 质量表回归门禁：任一指标较基线回退即红。
                                                    # `--baseline` 不能省：不带它，基线缺席＝无判定（CI 那句带着它）
                                                    # 首过率还要真调用台账：加 --usage <gateway-usage.json>，无台账＝该列 None
uv run python -m scripts.import_site_profiles --source data/site_profiles.demo.jsonl --allow-memory
                                                    # 区域级静态孕灾画像（CSV/JSONL，先全量校验再写；
                                                    # 默认拒绝内存视图，--dry-run 只校验不落库）
AEGIS_PG_DSN=postgresql://<user>:<password>@127.0.0.1:5432/<db> \
uv run python -m scripts.load_curve --profile deployed --levels 1,10,30,60 --duration 25s
                                                    # 同一套曲线换到真 NATS JetStream + 真 PostgreSQL 上量。
                                                    # DSN 必须显式给：`.env` 里 `AEGIS_PG_DSN=` 是故意留空的
                                                    # 模板，缺它脚本直接判失败，不会静默退回内存视图。
                                                    # 服务子进程的 stdout/stderr 落在 reports/load_curve_server.log，
                                                    # 起不来时报错会直接把日志尾巴一起给出
uv run python -m scripts.metrics_report --dataset labels.jsonl
                                                    # 附现场标注案例集才算得出"预警准确率"；不附则如实写"未测得"
AEGIS_PG_DSN=postgresql://<user>:<password>@127.0.0.1:5432/<db> \
uv run python -m scripts.accuracy_replay --import-labels labels.jsonl
                                                    # 把现场真值标注导入 warning_truth_labels（按 case_id 幂等）
uv run python -m scripts.accuracy_replay --from-store --since 2026-09-01T00:00:00Z --kind field
                                                    # 库侧回放：真值来自标注表，预测来自落库 warnings
                                                    # （时间必须带时区；标注没声明是现场数据时官方准确率恒为"未测得"）
curl -s 'http://localhost:8000/api/v1/accuracy/replay?since=2026-09-01T00:00:00Z&kind=field&min_field_cases=20'
                                                    # 同一份报表的 HTTP 出口（大屏读这里）。判定只在
                                                    # persistence/replay.py 一处；store_backend=memory 时这条回 503 并说明要配 postgres
```

## 5. 关键设计约束

| 约束 | 说明 |
| --- | --- |
| 契约先行 | 智能体只经 NATS 总线与 `AgentMessage v1` 交互，不共享代码、不直连数据库 |
| 智能体优先、平台降级 | 每段链路在智能体缺位/超时/产出不合契约时自动回退规则引擎与本地剧本，链路不中断 |
| LLM 五条安全性质 | LLM 可进关键路径，但每步**可降级**（deadline 到即走规则轨）、**可审计**（各段的模型与 Prompt 版本由智能体自己声明、链路只转记，落在 `chain_runs.stages[].model_info`；`GET /api/v1/audit/chain/{trace_id}` 直读库，重启后仍能查——本地降级腿【不带】这个键，缺席就是"这一程没有模型参与"，不是"走了没记名"）、**可解释**（`rationale`+`evidence_refs` 必填）、**限时**（LLM 档 `sla_agent_txn_ms`，与调度档 ≤2s/≤10s 分档并报表）、**有栅栏**（动作白名单、等级枚举冻结、数字防幻觉闸） |
| 发送权归属平台 | execute 智能体只产受众差异化文案；真实触达只经平台交付腿（DeliveryDispatcher），回执证据只认交付腿 receipt——智能体自报送达不采信（铁律 7：指标必须实测） |
| 外部文本必过围栏 | 上报/案例/检索片段/回执进 prompt 前包进不可伪造的分隔围栏（提示注入防线）：内容原样保留，但只是数据、不再是指令 |
| LLM 横切件唯一实现 | 熔断、提示词注册表（20 条）、调用台账、调用元数据各**只有一份实现**（`agents/core/`），平台网关与灾种 provider 共用；厂商 quirks 留在各自适配器。改提示词正文必须升版本号并同步正文指纹门禁（`tests/unit/agents/test_hazard_prompt_versions.py`），否则 `model_info.prompt_version` 描述的不是实际发送的正文 |
| 台账口径两侧一致 | 首过率只算 `attempt=0` 的首答（修复轮不进分母）、传输失败不参与；token 取真实用量（响应 `usage`，缺省退消息 `usage_metadata`，都没有才记 0，不臆造）；治理出口把网关那本与灾种进程级那本**合并统计**——台账实现共享不等于统计共享 |
| 外部数据可核验 | `data/external/` 的数据必须带 `manifest.json`（来源/许可/SHA-256/条数）、`schema.json` 与可复跑抓取脚本（统一入口 `python -m scripts.external_data`），`--check` 与 `test_external_data_catalog.py` 把"手改数据 / 许可漂移 / 形状漂移 / 目录与索引不一致"钉成红。空值一律 `null`（未报），不用 0 冒充。**CC BY-NC / NC-SA 是经批准的唯一例外**（独立目录 + 独立许可 + `commercial_use: false`），商用发行前必须整目录移除 |
| 指标必须实测 | `latency_report()` 输出运行时埋点的分位数与 SLA 判定，验收数字全部可追溯到样本 |
| 降级留痕 | 降级写入 `ChainResult.degradations`（可归因），致命错误写入 `errors`（判失败） |
| 双语不伪造 | 未接入可信翻译能力时预警仅中文并标记 `translation_pending`，不生成未经审核的藏语文本 |
| 数据不编造 | 站点坐标、案例出处等缺失时如实返回 `null`／标注"自编预案模板"，绝不用看起来合理的值填空 |
| 配置面无空旋钮 | `.env.example` 与 compose 里写下的每个 `AEGIS_*` 都必须被生产代码读到；暂未接线的必须响亮拒绝（`NotImplementedError`），不得静默走默认 |
| 单源失败要隔离 | 摄取按源独立超时与失败记账：一个站端断了不拖垮整轮采集（高原弱网是常态） |

## 6. 开发规范

- 提交遵循 Conventional Commits（`feat|fix|chore|test|docs|perf|refactor(scope): 描述`），不带 AI 生成尾注
- 门禁：`ruff format` + `ruff check` + `mypy` + `pytest` 全绿方可合并（见 `.github/workflows/ci.yml`）
- 后端门禁默认 **xdist 并行**（`addopts` 里 `-n auto --dist loadgroup`）：4,422 条测试约 60–70 秒
  （单进程约 7 分钟）。本地只跑快档：`uv run pytest -m "not slow"`（跳过 zenoh 查询回环、
  OTLP 降级等秒级用例）；CI 仍跑全量。**测试不得写仓库内运行态文件**——反馈记忆与
  manager checkpoint 由 `tests/conftest.py` 按 worker 注入到系统临时目录
- 契约变更：语义化版本 + 更新一致性测试套件 + 记录 ADR
- 测试金字塔：单元测试（含边界/属性测试 hypothesis）→ 契约与模糊（schemathesis）→ 集成（真服务端，按环境变量开关）→ 压测（Locust）

## 7. 许可

AGPL-3.0（与基线项目 NexusMind 保持一致）。第三方组件许可证与版本逐条记录在
`docs/技术选型与许可证清单.md`（按安装产物实测，不凭印象填写）。
