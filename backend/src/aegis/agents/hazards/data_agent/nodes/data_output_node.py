"""
DataOutput 节点（面向西藏五类山地地质灾害）

职责：
  - 组装最终结构化输出（携带 hazard_type / 数据来源 / Mock 标记 / 数据充分性）
  - 标记成功/失败状态
  - 将结果写入共享 State，供下游 Risk Agent 使用

设计思想：
  Data Agent 不生成自然语言报告，只输出结构化数据。
  下游 Agent 自行决定如何使用这些数据。
"""

import logging
import os
from typing import Any

from aegis.agents.hazards.data_agent.state import DataAgentState

log = logging.getLogger("aegis.agents.hazards.data_agent.nodes.data_output_node")


def data_output_node(state: DataAgentState) -> dict[str, Any]:
    """数据输出节点：组装结构化结果（含灾种与数据充分性标记）。"""

    data_quality = state.get("data_quality", {})
    processed_data = state.get("processed_data", {})
    missing_data = state.get("missing_data", [])
    error_message = state.get("error_message", "")
    hazard_type = state.get("hazard_type", "")

    # ---------- 判断最终状态 ----------
    is_valid = data_quality.get("is_valid", False)
    data_source = processed_data.get("data_source", "") if isinstance(processed_data, dict) else ""
    if is_valid:
        status = "success"
    elif error_message:
        status = "failed"
    else:
        status = "partial"  # 数据部分可用

    # ---------- 数据充分性评估（是否足以支撑后续风险评估）----------
    if is_valid:
        data_sufficiency = {
            "sufficient": True,
            "reason": data_quality.get("validation_reason", "数据质量合格"),
        }
    elif error_message:
        data_sufficiency = {"sufficient": False, "reason": f"数据获取失败: {error_message}"}
    elif data_source == "catalog_missing":
        # 历史目录文件根本没装：既不能当"真实目录可用"，也不能当"该区域无记录"。
        # 报不足 → Manager 走 partial+不足 → MISSING_REQUIRED_DATA → 终态 insufficient_data，
        # 而不是带着一个空目录继续往下游研判。
        status = "partial"
        data_sufficiency = {
            "sufficient": False,
            "reason": (f"历史事件目录文件缺失（catalog_missing）：{str(processed_data.get('observation_note') or '')[:200]}"),
        }
        missing_data = [*list(missing_data), "historical_catalog: 目录文件缺失（catalog_missing）"]
    elif data_source == "region_unresolved":
        # 区域无法定位（阶段 18）：既不猜相似地点，也不退化成全国目录。
        status = "partial"
        data_sufficiency = {
            "sufficient": False,
            "reason": (f"研究区域无法定位（region_unresolved）：{str(processed_data.get('observation_note') or '')[:200]}"),
        }
        missing_data = [*list(missing_data), "study_area: 区域无法定位，未产出本地证据"]
    elif data_source == "historical_catalog":
        # 真实历史事件目录：监测矩阵字段（降雨/坡度等）缺失是数据源性质（历史目录无实时监测），
        # 不是数据质量问题。事件/时间/位置等目录字段可用，足以支撑下游有限分析（risk 降级为低置信）。
        status = "partial"
        data_sufficiency = {
            "sufficient": True,
            "reason": (
                f"真实历史事件目录部分可用: {data_quality.get('validation_reason', '质量未达标')}；"
                f"监测矩阵字段缺失为数据源性质所致（历史目录无实时监测），"
                f"目录字段（事件/时间/位置）可用，支撑事件级有限分析"
            ),
        }
    else:
        data_sufficiency = {
            "sufficient": False,
            "reason": (
                f"数据部分可用: {data_quality.get('validation_reason', '质量未达标')}；缺失: {missing_data if missing_data else '无明细'}"
            ),
        }

    # ---------- processed_data 自描述化（下游可独立读取灾种与 Mock 标记）----------
    processed_data_out = dict(processed_data) if isinstance(processed_data, dict) else {}
    # 目录可用性字段在清洗/标准化链里会被丢掉（data_clean_tool / data_normalize_tool
    # 只透传固定白名单键）。这里从原始取数结果补回：Feedback 与报告要靠它区分
    # "历史目录文件缺失"与"该区域检索零命中"——两者在 events=[] 上长得一样。
    raw_data = state.get("raw_data") or {}
    if isinstance(raw_data, dict):
        for key in ("catalog_status", "catalog_files", "unavailable", "region_filter"):
            if key not in processed_data_out and key in raw_data:
                processed_data_out[key] = raw_data[key]
    processed_data_out["hazard_type"] = hazard_type
    # 【诚实性】只有明确的真实目录来源才算非 mock；`unknown`/空值一律按 mock 对待，
    # 免得将来某个来源漏写 data_source 时被静默当成真实观测（现状审计发现的口子）。
    _REAL_DATA_SOURCES = {"historical_catalog", "catalog_missing", "region_unresolved"}
    processed_data_out["is_mock"] = processed_data_out.get("data_source") not in _REAL_DATA_SOURCES

    # ---------- 研究证据：历史案例聚合 + 当前环境探测（定性/定量两条路径的输入）----------
    # 这两块是"研究请求真正影响分析"的落点：历史案例按用户意图的触发因素标注印证强度，
    # 当前环境数据只报平台真实接上的源，缺失即如实列不可用。
    intent = state.get("research_intent") or {}

    # 阶段 20：用户在研究内容里给出的数据——解析出来随交付物带下去（只解析、不推断）
    try:
        from aegis.agents.hazards.user_data import parse_user_provided_data

        user_provided = parse_user_provided_data(str(state.get("task") or "") + " " + str(state.get("user_request") or ""))
    except Exception as exc:  # 解析失败不影响主链路
        log.warning("[DataOutput] 用户数据解析失败: %s", exc)
        user_provided = {"provided": False, "is_simulated": False, "fields": {}, "notes": [], "caveats": []}
    events = processed_data_out.get("events") or []
    kind = intent.get("study_kind")
    terrain_options: dict[str, Any] = {}
    if kind:
        from aegis.agents.hazards.offline_assets import cached_dem, local_environment

        environment = local_environment(processed_data_out, intent, hazard_type, str(state.get("region") or ""))
        from functools import partial

        sources = (environment["offline"].get("dem") or {}).get("sources", {})
        terrain_options["loader"] = partial(cached_dem, sources=sources)
    # 历史案例聚合放到地形之后做：跨区域相似案例要用本区地形做可比条件（见下方聚合块）。

    if not kind:
        try:
            from aegis.agents.hazards.data_agent.tools.environment_probe import probe_current_environment

            environment = probe_current_environment(
                str(state.get("region") or ""),
                window_hours=min(int(intent.get("time_window_days") or 0) * 24, 720),
            )
        except Exception as exc:
            environment = {
                "region": str(state.get("region") or ""),
                "available": False,
                "factors": {},
                "sources": [],
                "unavailable": [],
                "notes": [f"环境探测失败：{type(exc).__name__}: {exc}"],
            }
            log.warning("[DataOutput] 环境探测失败: %s", exc)

    # ---------- 共享地形：同一份 SRTM DEM，按灾种只返回所需指标 ----------
    terrain_enabled = os.environ.get("AEGIS_TERRAIN_ENABLED", "1").strip().lower() not in ("0", "false", "off", "no")
    if kind and not (environment.get("offline") or {}).get("dem"):
        terrain = {
            "available": False,
            "reason": "本地没有对应的已核验地形瓦片" if kind in ("terrain", "susceptibility") else "当前研究不需要地形计算",
            "is_mock": False,
        }
    elif terrain_enabled:
        try:
            from aegis.agents.hazards.data_agent.tools.terrain_features import build_terrain

            options = dict(terrain_options)
            if kind:
                area = (processed_data_out.get("region_filter") or {})["study_area"]
                options["study_point"] = {
                    "latitude": area["center_latitude"],
                    "longitude": area["center_longitude"],
                    "name": state.get("region"),
                    "adcode": area.get("adcode"),
                    "source_name": area.get("source_name"),
                }
            terrain = build_terrain(str(state.get("region") or ""), hazard_type, intent, **options)
        except Exception as exc:  # 地形失败不阻断历史/环境链路：如实标记不可用
            terrain = {"available": False, "reason": f"地形处理失败：{type(exc).__name__}: {exc}", "is_mock": False}
            log.warning("[DataOutput] 地形处理失败: %s", exc)
    else:
        terrain = {"available": False, "reason": "未启用地形取数（AEGIS_TERRAIN_ENABLED=0）", "is_mock": False}

    # ---------- 重点危险区域识别：历史事件 + DEM + 可用空间数据 ----------
    zones_enabled = os.environ.get("AEGIS_ZONES_ENABLED", "1").strip().lower() not in ("0", "false", "off", "no")
    if kind and (kind != "susceptibility" or not terrain.get("available")):
        danger_zones = {"available": False, "zones": [], "reason": "未开展候选区计算", "is_mock": False}
    elif zones_enabled:
        try:
            from aegis.agents.hazards.data_agent.tools.danger_zones import identify_danger_zones

            _area = (processed_data_out.get("region_filter") or {}).get("study_area") or {}
            danger_zones = identify_danger_zones(
                hazard_type,
                str(state.get("region") or ""),
                events if isinstance(events, list) else [],
                terrain,
                environment,
                max_event_distance_km=float(_area.get("radius_km") or 0) or None,
                **terrain_options,
            )
        except Exception as exc:
            danger_zones = {"available": False, "zones": [], "reason": f"重点区域识别失败：{type(exc).__name__}: {exc}", "is_mock": False}
            log.warning("[DataOutput] 重点区域识别失败: %s", exc)
    else:
        danger_zones = {"available": False, "zones": [], "reason": "未启用重点区域识别（AEGIS_ZONES_ENABLED=0）", "is_mock": False}

    # ---------- 历史案例聚合（本区统计 + 跨区域相似案例）----------
    # 跨区域候选池**不进入 events**：events 仍是本区口径，危险区识别与因子观测都不受影响。
    analog_pool: dict = {}
    try:
        from aegis.agents.hazards.data_agent.tools.real_data_source import load_analog_candidates

        if not kind:
            analog_pool = load_analog_candidates(hazard_type)
    except Exception as exc:  # 候选池失败不阻断链路：如实记一条说明
        analog_pool = {"candidates": [], "unavailable": [{"name": "analog_pool", "reason": f"{type(exc).__name__}: {exc}"}]}
        log.warning("[DataOutput] 跨区域候选池加载失败: %s", exc)

    try:
        from aegis.agents.hazards.data_agent.tools.historical_evidence import build_historical_evidence

        historical_evidence = build_historical_evidence(
            events if isinstance(events, list) else [],
            triggers=list(intent.get("triggers") or []),
            time_window_days=intent.get("time_window_days"),
            focus=str(intent.get("focus") or ""),
            analog_candidates=list(analog_pool.get("candidates") or []),
            local_context={"triggers": list(intent.get("triggers") or []), "terrain": terrain},
            analog_pool=analog_pool,
            # 阶段 18：把研究区传下去，剔除"落在研究区内"的假跨区案例
            study_area=(processed_data_out.get("region_filter") or {}).get("study_area"),
            # 区域口径：让下游判据知道这些案例是不是"本区"的
            region_scope={
                "mode": (processed_data_out.get("region_filter") or {}).get("mode") or "unspecified",
                "region": str(state.get("region") or ""),
            },
        )
    except Exception as exc:  # 证据聚合失败不阻断链路：如实记一条空证据 + 原因
        historical_evidence = {"case_count": 0, "evidence_notes": [f"历史案例聚合失败：{type(exc).__name__}: {exc}"]}
        log.warning("[DataOutput] 历史案例聚合失败: %s", exc)

    # 定量路径可用性：真实监测因子齐备才允许；历史目录本身永远不含监测矩阵字段。
    real_factor_count = len(environment.get("factors") or {})
    quantitative_ready = bool(real_factor_count) and not bool(processed_data_out.get("is_mock"))
    if kind and status != "failed" and data_source == "historical_catalog" and not processed_data_out.get("is_mock"):
        # 历史记录按目录字段评价，单独保留监测矩阵缺口。
        data_sufficiency = {"sufficient": True, "reason": "已按研究范围检索目录，现场观测不参与本次数据质量评价。", "scope": "research"}
        status = "success" if processed_data_out.get("catalog_status") == "ok" else "partial"

    log.info(
        f"[DataOutput] status={status} hazard_type={hazard_type} sufficient={data_sufficiency['sufficient']} "
        f"cases={historical_evidence.get('case_count')} env_factors={real_factor_count} quant_ready={quantitative_ready}"
    )

    return {
        "hazard_type": hazard_type,  # >>> 归一化标准键透传给下游 Risk Agent
        "processed_data": processed_data_out,
        "data_quality": data_quality,
        "missing_data": missing_data,
        "data_sufficiency": data_sufficiency,  # >>> 数据是否足以支撑风险评估
        "research_intent": intent,
        "user_provided": user_provided,
        "historical_evidence": historical_evidence,
        "environment": environment,
        "terrain": terrain,
        "danger_zones": danger_zones,
        "quantitative_ready": quantitative_ready,
        "status": status,
        "error_message": error_message,
        "next": "end",
    }
