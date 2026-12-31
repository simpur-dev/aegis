"""运行配置：环境变量前缀 AEGIS_，指标口径阈值集中在此，供量测与降级策略引用。"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BusBackend = Literal["memory", "nats"]
StoreBackend = Literal["memory", "postgres"]
AnalyticsBackend = Literal["off", "clickhouse", "duckdb"]
RetrievalIndexBackend = Literal["local", "seekdb"]


class LlmModelRoute(BaseModel):
    """单个 LLM 用途（task key）的路由配置：网关 v2 按 task 选模型与生成参数（§4.1 / D3）。

    `model` 留空表示继承全局 `llm_model`（兼容旧的单模型口径）；`fallback_model` 非空时
    主模型连续失败达阈值即切到备用模型——熔断只处理故障，不处理成本（成本走预算告警，§4.8.3）。
    """

    model: str = ""
    fallback_model: str = ""
    temperature: float = 0.3
    max_tokens: int = 2_048


def _default_llm_routes() -> dict[str, LlmModelRoute]:
    """模型路由初值（对齐方案 §3.0 表）——全部**未实测**，联调后回填，不据此声称达标。

    "default" 不写模型名，继承 `llm_model`：没配路由的部署行为与升级前逐字节一致。
    """
    return {
        "default": LlmModelRoute(temperature=0.3, max_tokens=2_048),
        "assess": LlmModelRoute(model="qwen-plus", fallback_model="qwen-max", temperature=0.1, max_tokens=1_024),
        "arbitration": LlmModelRoute(model="qwen-max", temperature=0.0, max_tokens=1_024),
        "perceive": LlmModelRoute(model="qwen-turbo", temperature=0.2, max_tokens=512),
        "feedback": LlmModelRoute(model="qwen-turbo", temperature=0.2, max_tokens=1_024),
        "plan": LlmModelRoute(model="qwen-plus", temperature=0.2, max_tokens=2_048),
        "execute": LlmModelRoute(model="qwen-plus", temperature=0.4, max_tokens=2_048),
        "assistant": LlmModelRoute(model="qwen-plus", temperature=0.1, max_tokens=512),
        "simulation": LlmModelRoute(model="qwen-turbo", temperature=0.5, max_tokens=512),
    }


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AEGIS_", env_file=".env", extra="ignore")

    env: Literal["dev", "test", "prod"] = "dev"
    log_level: str = "INFO"
    http_host: str = "0.0.0.0"
    http_port: int = 8000

    bus_backend: BusBackend = "memory"
    nats_url: str = "nats://127.0.0.1:4222"
    nats_stream_prefix: str = "AEGIS"

    # 运行态存储面：memory 只保留内存读视图；postgres 在同一读视图前加 PostGIS/pgvector 落库。
    # 选 postgres 但连不上时不降级成另一种实现，而是保留读视图 + 有界写缓冲重试（见 integrations）。
    store_backend: StoreBackend = "memory"
    dataset_research_enabled: bool = False
    dataset_live_chain_enabled: bool = False
    # 唯一的 PostgreSQL 连接串入口（asyncpg 口径；SQLAlchemy 的 +asyncpg 后缀由 persistence.dsn 收敛）。
    # store_backend=postgres 而这里留空是配置错误，容器构造即报错——静默回落到内存视图会把
    # "以为在落库、其实没有"变成最难查的一类事故。
    pg_dsn: str = ""
    pg_pool_min_size: int = 1
    pg_pool_max_size: int = 8
    pg_apply_migrations_on_start: bool = True

    # 分析旁路：write-behind 消费者，off 时链路里完全不出现 OLAP 代码路径。
    analytics_backend: AnalyticsBackend = "off"
    clickhouse_host: str = "127.0.0.1"
    clickhouse_port: int = 8123
    clickhouse_database: str = "aegis"
    clickhouse_username: str = "default"
    clickhouse_password: str = ""
    clickhouse_secure: bool = False
    duckdb_path: str = "./data/edge_analytics.duckdb"
    analytics_apply_schema: bool = False
    analytics_close_grace_ms: int = 2_000

    # 基座层：接入网关
    # MQTT 推送腿默认关闭：开启需要 `[iot]` extra（aiomqtt）与一个真 broker；
    # 未开启时链路里完全不出现 MQTT 代码路径（与分析旁路同一套"关掉就没有这层"的口径）。
    mqtt_enabled: bool = False
    mqtt_host: str = "127.0.0.1"
    mqtt_port: int = 1883
    mqtt_topic_prefix: str = "field"
    mqtt_username: str = ""
    mqtt_password: str = ""
    mqtt_qos: int = 1
    mqtt_keepalive_seconds: int = 30
    mqtt_client_id: str = "aegis-platform"
    # 单次摄取轮次之间能攒多少条读数：满了丢最旧并计数，绝不无界吃内存
    mqtt_buffer_limit: int = 5_000
    # 公开气象/水文接口（拉取腿）：留空则该腿在链路里完全不出现
    weather_api_base_url: str = ""
    weather_api_path: str = "/observation"
    weather_api_timeout_ms: int = 4_000
    # 地图天气读面与摄取腿独立。研究演示可用 Open-Meteo，部署时可关闭外部取数。
    weather_map_enabled: bool = True
    weather_map_data_dir: str = ""
    # 外部逐日降水腿（本地派生表）：留空且默认关。这条腿是平台第一个**真实**雨量来源——
    # 派生表由 `scripts/derive_precip_station_daily.py` 从 CHM_PRE V2 原件产出，
    # 落在运行态目录（不进仓库）。默认关：没派生表就不该有这条腿。
    precip_enabled: bool = False
    precip_daily_file: str = ""
    # 外部逐小时降水腿（Open-Meteo archive）：因子引擎的 `rainfall_mm_h` 从这里来。
    # 与逐日腿分工见 `aegis/connectors/precip_hourly.py` 的模块注释；同样默认关。
    precip_hourly_enabled: bool = False
    precip_hourly_file: str = ""
    # 研判证据包落库导出（校准观测采集）：填目录才装配，默认关。
    # 产出给 scripts/calibrate_factor_weights.py 的 --observations 直读；见 pipeline/evidence_export.py。
    evidence_export_dir: str = ""
    # 工作流节点外呼（api_call / device_control）的主机白名单，逗号分隔。
    # 留空 = 这两类节点在产品形态下不可用（装配桥不注入 http_call，节点响亮失败）；
    # 之所以默认关：URL 由编排画布填写，放开就是把平台变成任意内网地址的代理。
    workflow_http_allowed_hosts: str = ""
    workflow_http_timeout_ms: int = 4_000

    # LLM（可选；无密钥时研判走规则引擎降级路径）
    llm_api_key: str = ""
    llm_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    llm_model: str = "qwen-plus"
    llm_timeout_seconds: float = 20.0
    # 网关 v2（§4.1 / D3）：按 task key 的多模型路由表。用 JSON 覆盖
    # （AEGIS_LLM_MODELS='{"assess":{"model":"qwen-max"}}'）；未配的 task 继承全局 llm_model。
    llm_models: dict[str, LlmModelRoute] = Field(default_factory=_default_llm_routes)
    # provider 连续失败到该次数即判定熔断、切备用模型（§4.1.5）。达阈值只处理故障不处理成本。
    llm_breaker_fail_threshold: int = 3
    #: 熔断冷却窗口（秒）：达阈值开闸后，窗口内直接跳过该模型；窗口到期放行**一次**试探，
    #: 成功即恢复。此前平台这份是"一开闸就永久跳过"，上游恢复了也永远用不上（ADR-0017）。
    llm_breaker_cooldown_seconds: float = 60.0
    # 用量台账环形上限：成本/时延按 agent×model 归因的数据源，满了丢最旧、绝不无界吃内存。
    llm_usage_ledger_limit: int = 10_000
    # 每个 agent_id 的月度 token 预算（§4.8.3）。超限【只告警、不熔断】——熔断给故障不给钱。
    # 0 = 不设预算（不控成本，budget_alerts 恒空）。
    llm_monthly_token_budget_default: int = 0

    # 灾种模块（agents/hazards）自己的 LLM 凭据与模型：它有一套独立的 provider 配置面
    # （`agents/hazards/config.py`）。这里登记这些键，是为了让 `.env` 里的值能被 pydantic
    # Settings 读到——`agents/hazards/config.py` 先查进程环境变量，查不到再回落到这几个字段。
    # 不登记的话，`.env` 里的 key 只能靠 `export` 才能生效（pydantic 不会把 .env 写回 os.environ）。
    hazard_llm_api_key: str = ""
    hazard_llm_model: str = "glm-4-flash"
    hazard_llm_base_url: str = "https://open.bigmodel.cn/api/paas/v4/"
    hazard_llm_max_retries: int = 0
    hazard_llm_breaker_threshold: int = 3
    hazard_llm_breaker_cooldown_seconds: float = 60.0
    #: 站点画像文件（灾种模块环境探测腿读它；由 `api/app.py` 桥接到 os.environ）
    site_profile_file: str = ""

    # 外部文献检索（阶段 19 / P5，`agents/hazards/research_agent/literature.py`）。
    # 同样只让灾种模块读 os.environ，所以在这里登记、由 `api/app.py` 桥接过去。
    #: OpenAlex API key（**只从环境变量读**，不入库、不写日志）。没配也能跑（公共额度小）。
    openalex_api_key: str = ""
    #: 文献检索总开关（关掉就如实返回"未启用"，不留空壳）。
    literature_enabled: bool = True
    #: 礼貌使用的联系邮箱（不能是 example.com 之类的占位域，否则 Crossref 会 429）。
    literature_mailto: str = ""

    # 语义交互（完善计划批次 B）：关掉就是"这个出口不存在"（路由一律 503），
    # 不是"看着能用其实不能用"——路由与配置面必须给外部同一个事实。
    assistant_enabled: bool = True
    # S4.2 默认只记录固定比较的候选。隔离验收由服务端显式开启只读查证。
    assistant_research_verification_enabled: bool = False
    assistant_duty_verification_enabled: bool = False
    # Empty is local-only. Only a matching, live PostgreSQL grant can enable one bounded read.
    assistant_decision_batch: str = Field(default="", pattern=r"^[A-Za-z0-9_-]{0,64}$")
    #: 启动回填读视图的条数：只回填最近 N 条，超出走库查询。默认值需在 P0 实测冷启动后定。
    read_backfill_limit: int = 500
    assistant_session_ttl_seconds: float = 1_800.0
    #: 待确认动作的有效期（秒）：写动作落 `control_actions.expires_at`，超时后确认无效。
    assistant_confirm_ttl_seconds: int = 300
    #: 双人复核（升级方案 §3.1 规则 3）：默认**关**，关着就是 D5「指令即执行」——
    #: 操作者本人的一次确认即执行，不额外设审批链。打开后仅四类高危动作（发布预警、批量、
    #: 改规则、设备控制）要求两名不同且达到角色门槛的席位各投一票；这是部署方的安全档位，
    #: 不是助手自己长出来的权限，也不是对操作者能力的削减（见 services/assistant/review.py）。
    assistant_dual_review_enabled: bool = False
    #: 动作台账的周期维护（秒）：过期提案置 expired、卡死 executing 置 failed。
    #: 与启动收尾同一套判据——只在启动跑一次的话，长跑进程里这两类中间态没人再收。
    assistant_maintenance_interval_seconds: float = 60.0
    #: 措辞润色的时限（秒）。润色只改说法、不带新事实，动作结果已经拿到；
    #: 慢模型把 answer 帧拖住等于让"已执行"这个事实等一句可有可无的转述。
    #: 超时按确定性叙述直出（答案内容不变，只是不润色），并记一条降级。
    assistant_polish_timeout_seconds: float = 3.0

    #: 审计流水 `audit_ops` 的热分区保留月数（012 起按月 RANGE 分区）。过期月分区只被
    #: DETACH 成独立归档表，行不删；0 与负数由 SQL 函数拒绝，不会静默把审计抹掉。
    audit_retention_months: int = 24

    # ---------- P4：强认证 + 外部通知（设计 §14.4） ----------
    #: 按人令牌（`X-Aegis-Operator-Key`）是否启用。默认**关**：D2 定的是声明身份，
    #: 强认证是部署方的安全档位——平台不该替他们决定"人要不要先管起来"。
    #: 开启后业务读写均需个人凭证与已登记的人员/项目。生产环境强制启用。
    operator_key_auth_enabled: bool = False

    @property
    def secured_access(self) -> bool:
        return self.operator_key_auth_enabled or self.env == "prod"

    #: 连续认证失败多少次锁定该席位。计数按人存（按哈希存等于换一把随机令牌就清零）。
    operator_key_max_failed_attempts: int = 5
    #: 锁定时长（分钟）。锁定期内一律拒，正确令牌也拒——锁定的目的是拖慢爆破。
    operator_key_lock_minutes: int = 5
    #: 高危动作的二次认证（同一席位再出示一次令牌）。默认**关**，与双人复核正交：
    #: 复核是"两个不同席位各投一票"（横向），二次认证是"本人再亮一次钥匙"（纵向）。
    assistant_step_up_auth_enabled: bool = False
    #: 外部通知的接收端（HTTP webhook）。空 = 不发外发；配合下面的白名单才真正启用。
    notification_webhook_url: str = ""
    #: 外部通知的主机白名单（逗号分隔）。**空 = 整条通道关闭**——没有"默认放开"这种取值。
    #: 刻意不复用工作流那条白名单：工作流外呼的目标由画布编辑者填，通知的目标由部署方定。
    notification_webhook_hosts: str = ""
    notification_webhook_timeout_ms: int = 4_000

    # 告警（P2）：订阅 `platform.alert.>` 的去重落账与处置面。关掉时端点 503、订阅不注册。
    alerts_enabled: bool = True
    #: 超时未确认就升级：这是**默认值**，不是验收数字——要按现场误报率调，避免"狼来了"。
    alert_escalation_minutes: int = 5
    #: 升级扫描周期（秒）：多副本各自跑，靠原子 UPDATE 抢占，无主、无锁。
    alert_escalation_interval_seconds: float = 30.0

    # 人工上报与三路融合解析（批次 B4 + C1）：低于该置信度、或等级不是阈值命中所得 → 转人工核签
    report_review_confidence: float = 0.6
    # 三条腿各自可单独摘除：标定实验要能回答"去掉 LLM 腿准确率掉多少"，
    # 而不是只能整份开或整份关。关掉后解析仍然可用（规则腿是唯一判据来源）。
    report_llm_leg: bool = True
    #: §4.4 推演角色档：默认 `rule`（确定性、离线可复算、零 token 成本）。
    #: 开成 true 且 LLM 腿在位时，每轮四个角色各一次结构化调用（只选预案档位，不产数字）。
    #: 默认关是刻意的：一次 T=5 的推演要 20 次调用，这钱该由部署方按演练需求决定。
    simulation_roles_llm: bool = False
    report_evidence_leg: bool = True

    # 契约 Schema 目录：镜像/离线部署把它指到打包位置（后端镜像里是 /contracts）。留空 = 跟着
    # 源码树走（仓库根 contracts/），本机直接跑进程时不需要配。这个键必须真实存在：Dockerfile 里
    # 写过 `ENV AEGIS_CONTRACTS_DIR=/contracts` 而配置面没有它时，`extra="ignore"` 会把它静默丢掉，
    # 容器于是去找源码树相对路径的 contracts，镜像里没有，就在启动期炸成"契约目录不存在"。
    contracts_dir: str = ""

    # §4.8.1 数据 API 服务令牌（智能体经数据 API 与 MCP 工具取数【共用】的鉴权面）。
    # 空 = 不校验（默认，向后兼容内部装配/演练调用）；非空 = 取数端点与 MCP 面都要带凭据，常量时间比对。
    # 接受的头名有两个：`X-Aegis-Token`（本仓原生）与 `Authorization: Bearer`（智能体客户端与
    # 通用 MCP 客户端实际发的那个）。头名不一致曾让"配了令牌"与"真的在校验"两件事脱钩，见 README 2.3。
    service_token: str = ""

    # §4.2 / D4 / R3 MCP 工具层（可选腿）。两种"没有工具面"是分开的两件事，状态行与 HTTP 码都要能被分辨：
    #   没开（默认）= `/mcp` 这条路径在本进程里不存在（404）；
    #   开着但没装 `mcp` extra = 路径在、一律 503，且 `mcp` 行读成 `driver=absent`。
    # 只暴露【清单里声明过的】能力：默认全是只读工具，写工具（memory.write）必须另开显式开关。
    mcp_enabled: bool = False
    mcp_mount_path: str = "/mcp"
    #: 要暴露的工具名，逗号分隔（与 `delivery_http_channels` 同一形态）。空 = 用清单默认集合（只读那几个）。
    #: 这里【故意】不用 `list[str]`：pydantic-settings 对复杂类型先做 JSON 解码，实测
    #: `AEGIS_MCP_TOOLS=telemetry.query,cases.search` 会抛 SettingsError（"error parsing value for field"），
    #: 而部署里最自然的写法就是逗号分隔——与本仓其它列表键保持一致，别让人去猜两种语法。
    #: 写了不存在的名字会在装配期报错，而不是"配了却没生效"——那是本仓反复踩过的空旋钮形态。
    mcp_tools: str = ""
    #: 放行写工具（memory.write）。默认 False，且写工具是【两把钥匙】：既要开这个闸，还要在
    #: mcp_tools 里点名——只开闸不会把写面暴露出去（§4.8.2"工具默认只读"那一层闸）。
    mcp_allow_write_tools: bool = False

    #: 智能体取数走哪张门面（§4.2 阶段 2 / D4"替换智能体内环裸调 REST 的临时做法"）：
    #:   auto = 本进程装配出工具面就走 MCP，否则走 REST（默认：跟着部署形态走，不需要两处配置手动同步）；
    #:   rest = 永远走 REST 兼容面（灰度回退与 A/B 对照都留这条）；
    #:   mcp  = 必须走 MCP：工具面没开或可选依赖没装就在启动期 ValueError。
    #:          配了 mcp 却静默走 REST，正是本仓最贵的那类错（"配了没生效"）。
    agent_context_face: Literal["auto", "rest", "mcp"] = "auto"

    # §3/§6 MA 智能体运行时三态（互斥，只留一个订阅面）：
    #   real = 真智能体内环上总线（`agents/runtime.py` 装配：越限回规则引擎、漂移走 EWMA、
    #            语义腿委派三路融合解析器、佐证经 REST 取数）；此时【不起】mock，避免两副
    #            同挂 agent_in 抢答同一批请求。
    #   mock = 平台侧联调替身（升级前行为，默认）。
    #   off  = 两副都不起（纯规则链路）。
    # 真模式下缺 LLM/解析器等依赖由内环自己如实降级，装配点不塞会谎报的替身。
    agent_runtime: Literal["mock", "real", "off"] = "mock"

    # 灾种闭环模块（`aegis.agents.hazards`）共享线程池的容量。研判/仿真/预警三条腿都
    # 是阻塞调用（LLM 一次 11–20s）；走默认 asyncio 线程池会和检索/分析旁路的 to_thread
    # 抢同一批线程。专用池把这条线隔离出来，容量按部署并发调。下限 1，避免"配了 0 起不来池"
    # 的静默故障。
    hazard_pool_workers: int = Field(default=8, ge=1)

    # 案例知识层：默认纯内存提供者（零外部依赖，16 条内置预案模板，性质见 knowledge/cases.py）。
    # 给了 graphiti URI 才走图谱主路径，并在图谱不可用时自动回落到内存（降级链由 provider 保证）。
    knowledge_graphiti_uri: str = ""
    knowledge_recall_budget_ms: float = 400.0
    # 图谱凭据与嵌入口径都在配置面里声明：只在这里有一份，compose/.env.example 的键才能被测试校验
    neo4j_user: str = "neo4j"
    neo4j_password: str = ""
    neo4j_database: str = "neo4j"
    knowledge_embedding_model: str = "text-embedding-v3"
    knowledge_embedding_dim: int = 1024

    # 混合检索：稠密腿依赖 pgvector 连接，词法腿零依赖。默认关闭，开启需要模型与库连接都就位。
    retrieval_enabled: bool = False
    # 权重根目录：由仓库根 scripts/fetch_retrieval_models.py 预置（默认写 backend/data/models），
    # 其下按 bge-m3-int8/ 与 bge-reranker-v2-m3-int8/ 分目录。路径基准是后端进程的工作目录。
    retrieval_model_dir: str = "./data/models"
    # 索引引擎：local = pgvector 密集腿 + 进程内 BM25；seekdb = 两腿都进 seekdb
    # （VECTOR + HNSW 余弦 ANN 与 ngram 中文全文同库同表，见 retrieval/seekdb.py 头注释）。
    retrieval_index_backend: RetrievalIndexBackend = "local"
    seekdb_host: str = "127.0.0.1"
    seekdb_port: int = 2881
    seekdb_user: str = "root"
    # 只在驱动里存在，不进任何对外面（状态行只报 host:port/库/表）
    seekdb_password: str = ""
    seekdb_database: str = "test"
    seekdb_table: str = "aegis_knowledge_doc"
    # 预算取自本机实测（int8 ONNX + CPU ExecutionProvider，2026-10-01，语料为真实案例正文 ~305 字）：
    # 查询侧单条短文本嵌入热态 26ms；交叉编码 5 对 4201ms、10 对 8361ms（代价随序列长度接近平方）。
    # 5000ms 让"取回的 5 条全部重排"能在预算内跑完；相对 180s 的预警口径只占 2.8%。
    # 想压到 1s 量级要把 reranker 的 max_length 从 512 降到 128——那是拿正文后半段的排序质量换时延，
    # 必须由现场显式决定，所以这里不默认这么做。
    retrieval_budget_ms: float = 5_000.0

    # 交付通道：默认 mock（演练/压测可复现），真实网关走 delivery_mode=http。
    # http 形态的口径与工作流外呼一致：主机白名单为空就是这条腿没开，绝不"默认能发"；
    # 凭据只在这里出现一次，状态面与日志一律脱敏为 scheme://host。
    delivery_mode: Literal["mock", "http"] = "mock"
    delivery_http_base_url: str = ""
    delivery_http_path: str = "/publish"
    delivery_http_channels: str = "sms,broadcast"
    delivery_http_allowed_hosts: str = ""
    delivery_http_timeout_ms: int = 5_000
    delivery_http_token: str = ""

    # 协同框架
    heartbeat_interval_seconds: float = 3.0
    heartbeat_miss_limit: int = 3
    default_request_deadline_ms: int = 10_000
    gateway_allow_unregistered_action: bool = False
    # 研判证据窗口：随 `assess.v1` 请求推送的遥测聚合窗口（分钟）。
    # 与感知/执行的"本批读数"不同，这是**回看窗口**——因子引擎需要一整窗的雨强与位移趋势。
    assess_window_minutes: int = 60

    # 课题6 考核指标口径（量测阈值，单位见字段名）
    sla_sync_ms: int = 3_000
    sla_schedule_ms: int = 2_000
    sla_reschedule_ms: int = 10_000
    # §5 口径分档：≤2s/≤10s 是"调度口径"（节点就绪→开始），LLM 工作发生在节点执行内部、不进那两个量测点；
    # 段端到端（研判/执行/反馈）另设这一档，并卷入"预警生成 ≤3min"的端到端约束。
    sla_agent_stage_ms: int = 60_000
    # A 案口径（§5）：LLM 段的**协同事务**预算与段预算同档，避免"段按 60s 判、事务按 10s 砍"
    # 这种自相矛盾——实测深言下单次 1.5–3.3s、双盲要 2–3 条串行腿，10s 装不下就只会不断降级。
    # ≤2s/≤10s 仍由调度口径代表（workflow_schedule_ms / workflow_reschedule_ms），不因本档松动。
    sla_agent_txn_ms: int = 60_000
    sla_ingest_seconds: float = 300.0
    sla_warning_gen_seconds: float = 180.0
    sla_reach_seconds: float = 1_200.0
    sla_collaboration_success_rate: float = 0.90
    sla_warning_accuracy: float = 0.80

    # 演示/压测用数据发生器（演练腿）。
    # 默认**关**：surge 场景的 `rain_10min` 落在 32–55 mm/10min，越过规则轨
    # `R-DEBRIS-RAIN-1`（`rain_10min >= 30.0`）的阈值——开着它就是让平台自己给自己发
    # 橙色预警。默认形态不该自带一个持续报警源；演示档由 `scripts/dev.mjs` 显式注入开启。
    simulator_enabled: bool = False
    simulator_interval_seconds: float = 2.0
    simulator_seed: int = 20260929


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
