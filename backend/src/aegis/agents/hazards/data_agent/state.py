"""
Data Agent 的共享状态定义（面向西藏五类山地地质灾害）。

使用 TypedDict 保证类型安全，所有 Node 通过读写此 State 进行通信。
灾种标准键与别名统一定义在根目录 hazard_registry.py（本项目不研究地震）。
"""

from typing import NotRequired, TypedDict

#: 静态目录型数据源：文件内容不随重试变化，回环重试只会把 `retry_count` 虚增，
#: 把"数据源性质（目录不含监测矩阵字段）"伪装成"重试后仍不合格"。
#: 命中这些来源时一次通过、如实输出，不做无意义回环。
STATIC_CATALOG_SOURCES = ("historical_catalog", "catalog_missing")


class DataAgentState(TypedDict):
    """Data Agent 的全局状态，贯穿整个处理流程"""

    # === 输入 ===
    task: str  # 上游（Manager Agent）传入的任务描述
    hazard_type: str  # ★ 必填 ★ 灾种（标准键或明确中文名，如 "debris_flow"/"泥石流"）；
    # data_plan_node 归一化后写回标准键（无效灾种会 fail-fast 到输出）
    region: str  # 关注区域（用户输入）。非空时作为数据源的真实过滤条件（见 real_data_source）
    research_intent: dict  # 研究意图（focus/triggers/time_window/data_needs）：驱动证据聚合
    # 阶段 20：用户在研究内容里给出的数据（解析结果；LangGraph 只保留 schema 里声明过的键）
    user_provided: NotRequired[dict]

    # === 计划阶段 ===
    data_requirement: dict  # 数据需求（按灾种注册表组装：hazard_type/required_fields/
    # query_params（仅菜单内参数）/quality_threshold/is_mock 等）
    processing_plan: str  # 数据处理计划（自然语言描述）

    # === 数据阶段 ===
    raw_data: dict  # 灾种数据源工具返回的原始观测数据（当前为五灾种 Mock 构造器）
    processed_data: dict  # 清洗 + 标准化后的数据（events 通用结构 + 灾种观测字段）

    # === 质量检查 ===
    data_quality: dict  # 数据质量检查结果（完整度/异常率，物理合理范围来自灾种注册表）
    missing_data: list  # 缺失的数据项列表
    data_sufficiency: dict  # 数据充分性评估 {sufficient: bool, reason: str}：
    # 当前数据是否足以支撑后续风险评估

    # === 研究证据（定性/定量两条路径的输入）===
    historical_evidence: NotRequired[dict]  # 历史案例聚合（频度/烈度/触发印证/引用案例）
    environment: NotRequired[dict]  # 当前环境数据探测（可用因子 + 不可用项，缺即如实报）
    terrain: NotRequired[dict]  # 共享 DEM 地形指标（按灾种路由；来源/覆盖/质量/不可用项）
    danger_zones: NotRequired[dict]  # 重点危险区域识别（历史区/地形关注区/潜在影响区严格分开）
    quantitative_ready: NotRequired[bool]  # 定量路径是否具备真实监测因子

    # === 控制流 ===
    retry_count: int  # 当前重试次数（防止无限循环）
    next: str  # 路由标识，供 Conditional Edge 使用
    error_message: str  # 错误信息（如果有）
    status: str  # 最终状态: "success" / "failed" / "partial" / "processing" / "pending"
