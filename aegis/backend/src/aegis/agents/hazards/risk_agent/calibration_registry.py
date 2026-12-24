"""定量方法准入注册表（阶段 5）。

【为什么需要它】
  过去 `professional.py` 里 `method_ready` 是**写死的 False**——"能不能做定量"只是一句断言，
  没人能回答"缺什么才能做"。本模块把它变成**可核验的准入检查**。

【准入四条件（缺一即 not_ready，并给出具体原因）】
  ① 有明确算法与参数清单；
  ② 标定状态为 `calibrated`；
  ③ 验证状态为 `validated`，且有验证数据集与指标；
  ④ 所需输入数据齐备（按调用方给定的可用指标集合判断）。

【当前状态（诚实）】
  五类灾害登记的都是**候选方法**（与 `simulation_agent/professional.py:MODEL_REGISTRY`
  同源，方法 id 保持一致，由测试守着不漂移）。它们的标定与验证状态均为
  `not_calibrated` / `not_validated_in_project`——项目没有钻孔/试验参数，也没有验证数据集。
  因此 `ready` 目前恒为 False：这是事实，不是占位。

【红线】
  本模块只回答"能不能做定量、缺什么"，**不产出任何风险数值**；
  未通过准入的方法不得用于定级（见 risk_assess_node 的引擎门控）。
  阶段 12 起，验证数据集的证据摘要（`validation_evidence`）会一并回给调用方，
  但它只用于说明"数据集侧还缺什么"，**不会**把任何方法的标定/验证状态改成通过。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class QuantitativeMethod:
    """一个候选定量方法的准入档案。"""

    method_id: str
    name: str
    algorithm: str
    required_inputs: tuple[str, ...]
    required_parameters: tuple[str, ...]
    calibration_status: str  # not_calibrated / calibrated
    validation_status: str  # not_validated_in_project / validated
    validation_dataset: str = ""
    validation_metrics: dict = field(default_factory=dict)
    source: str = ""
    limitations: tuple[str, ...] = ()

    def blockers(self, available_indicators: set[str]) -> list[str]:
        """未达准入的原因（空列表 = 通过）。"""
        reasons: list[str] = []
        if self.calibration_status != "calibrated":
            reasons.append(f"标定状态={self.calibration_status}（需 calibrated）")
        if self.validation_status != "validated":
            reasons.append(f"验证状态={self.validation_status}（需 validated）")
        if not self.validation_dataset:
            reasons.append("没有验证数据集")
        elif not self.validation_metrics:
            reasons.append("没有验证指标")
        missing = [item for item in self.required_inputs if item not in available_indicators]
        if missing:
            reasons.append(f"缺输入数据：{missing}")
        return reasons


#: 灾种 → 候选定量方法（与 simulation_agent/professional.py:MODEL_REGISTRY 同源）。
METHODS: dict[str, tuple[QuantitativeMethod, ...]] = {
    "landslide": (
        QuantitativeMethod(
            method_id="trigrs",
            name="TRIGRS（降雨入渗栅格边坡稳定性）",
            algorithm="瞬态降雨入渗 + 无限边坡稳定性的栅格化求解，输出安全系数时序与不稳定格点",
            required_inputs=("DEM", "soil_depth", "hydraulic_conductivity", "rainfall_time_series"),
            required_parameters=("cohesion", "friction_angle", "unit_weight", "initial_groundwater"),
            calibration_status="not_calibrated",
            validation_status="not_validated_in_project",
            source="USGS 公开模型",
            limitations=("需要土体力学与水文参数；项目当前没有钻孔/试验数据", "模型输出依赖参数率定，不能直接迁移到西藏"),
        ),
        QuantitativeMethod(
            method_id="infinite_slope",
            name="无限边坡降雨入渗稳定性分析",
            algorithm="简化坡体安全系数随孔压/地下水位变化",
            required_inputs=("slope_angle", "soil_depth", "rainfall_infiltration"),
            required_parameters=("cohesion", "friction_angle", "unit_weight", "pore_pressure_ratio"),
            calibration_status="not_calibrated",
            validation_status="not_validated_in_project",
            source="经典岩土力学方法",
            limitations=("忽略三维滑面与结构面", "无 c/φ/孔压数据不能计算"),
        ),
    ),
    "rockfall": (
        QuantitativeMethod(
            method_id="rocfall",
            name="RocFall（落石轨迹模拟）",
            algorithm="落石运动轨迹、弹跳/滚动与堆积范围的质点模拟",
            required_inputs=("slope_profile", "release_point", "block_geometry"),
            required_parameters=("restitution", "friction", "block_mass", "block_shape"),
            calibration_status="not_calibrated",
            validation_status="not_validated_in_project",
            source="Rocscience（商业软件）",
            limitations=("商业软件、无项目许可", "需要岩块几何与坡面恢复系数"),
        ),
        QuantitativeMethod(
            method_id="ramms_rockfall",
            name="RAMMS::ROCKFALL",
            algorithm="三维落石运动与影响范围",
            required_inputs=("DEM", "release_area", "block_geometry"),
            required_parameters=("restitution", "friction", "block_mass"),
            calibration_status="not_calibrated",
            validation_status="not_validated_in_project",
            source="WSL/SLF",
            limitations=("未获得软件与许可", "需要岩块/结构面参数", "未在西藏案例校准"),
        ),
    ),
    "debris_flow": (
        QuantitativeMethod(
            method_id="ramms_debris",
            name="RAMMS::DEBRIS FLOW",
            algorithm="泥石流运动、流深、流速与堆积范围",
            required_inputs=("DEM", "channel_cross_sections", "inflow_hydrograph", "sediment_volume"),
            required_parameters=("rheology", "roughness", "solid_fraction", "fluid_density"),
            calibration_status="not_calibrated",
            validation_status="not_validated_in_project",
            source="WSL/SLF",
            limitations=("需要沟道横断面与流变参数", "项目没有物源储量与堵塞调查", "未取得软件许可"),
        ),
        QuantitativeMethod(
            method_id="flo2d",
            name="FLO-2D（泥石流/洪水二维模拟）",
            algorithm="泥石流/洪水二维演进与堆积",
            required_inputs=("DEM", "inflow", "roughness_map"),
            required_parameters=("yield_stress", "viscosity", "sediment_concentration"),
            calibration_status="not_calibrated",
            validation_status="not_validated_in_project",
            source="FLO-2D Software（商业软件）",
            limitations=("商业许可", "需要流变与来流过程"),
        ),
    ),
    "avalanche": (
        QuantitativeMethod(
            method_id="ramms_avalanche",
            name="RAMMS::AVALANCHE",
            algorithm="雪崩运动、流深、速度与堆积范围",
            required_inputs=("DEM", "release_area", "snow_depth"),
            required_parameters=("friction", "density", "entrainment"),
            calibration_status="not_calibrated",
            validation_status="not_validated_in_project",
            source="WSL/SLF",
            limitations=("缺雪深/积雪稳定性/冰体几何", "无法区分冰崩/雪崩/岩崩", "未在西藏校准"),
        ),
        QuantitativeMethod(
            method_id="samosat",
            name="SamosAT（雪崩模拟系统）",
            algorithm="雪崩动力学与堆积",
            required_inputs=("DEM", "release_area", "snow_properties"),
            required_parameters=("friction", "density", "entrainment"),
            calibration_status="not_calibrated",
            validation_status="not_validated_in_project",
            source="BFW 等",
            limitations=("需要雪体参数与释放区", "未接入"),
        ),
    ),
    "lake_outburst": (
        QuantitativeMethod(
            method_id="basement",
            name="BASEMENT（溃决洪水/泥石流演进）",
            algorithm="溃决洪水/泥石流演进与下游河谷传播",
            required_inputs=("lake_bathymetry", "dam_geometry", "downstream_channel", "breach_parameters"),
            required_parameters=("dam_material", "breach_width", "roughness", "inflow"),
            calibration_status="not_calibrated",
            validation_status="not_validated_in_project",
            source="ETH Zurich",
            limitations=("缺冰湖面/坝体几何/下游断面", "不能虚构冰湖与坝体", "未接入"),
        ),
        QuantitativeMethod(
            method_id="hec_ras",
            name="HEC-RAS（溃坝/洪水演进）",
            algorithm="溃口洪水与下游河道演进",
            required_inputs=("reservoir_geometry", "dam_breach", "cross_sections", "boundary_conditions"),
            required_parameters=("breach_geometry", "roughness", "dam_material"),
            calibration_status="not_calibrated",
            validation_status="not_validated_in_project",
            source="USACE",
            limitations=("需要湖/坝/河道几何", "项目当前没有这些真实空间数据"),
        ),
    ),
}


def validation_evidence(hazard_type: str) -> dict | None:
    """读取该灾种已落盘的**验证数据集证据摘要**（阶段 12 产出）；没有 → None。

    只读小体积摘要文件，不在请求路径上解析逐条样本。
    """
    try:
        from aegis.agents.hazards.validation_dataset import load_validation_evidence
    except ImportError:  # pragma: no cover - 验证数据集模块缺失时按"无证据"处理
        return None
    try:
        return load_validation_evidence(hazard_type)
    except Exception:  # 证据读取失败不得影响准入判断本身
        return None


def method_readiness(hazard_type: str, available_indicators=()) -> dict:
    """该灾种的定量方法是否通过准入。

    参数:
        hazard_type: 标准灾种键
        available_indicators: 当前真实可用的指标/输入集合（用于判断输入是否齐备）

    返回:
        {"ready": bool, "methods": [...], "reasons": [...], "hazard_type": str,
         "validation_evidence": dict | None}

    【验证证据的作用】
      证据只用来**说明数据集侧缺什么**，不会把任何方法的标定/验证状态改成通过——
      状态只能由真实标定与独立验证结果更新，本函数不做这件事。
    """
    key = str(hazard_type or "")
    methods = METHODS.get(key, ())
    available = {str(item) for item in (available_indicators or ())}
    if not methods:
        return {
            "hazard_type": key,
            "ready": False,
            "methods": [],
            "reasons": [f"灾种 '{key}' 未登记任何定量方法"],
            "validation_evidence": None,
            "same_frame_evidence": None,
        }

    evidence = validation_evidence(key)
    entries: list[dict] = []
    reasons: list[str] = []
    ready = False
    for method in methods:
        blockers = method.blockers(available)
        entries.append(
            {
                "method_id": method.method_id,
                "name": method.name,
                "algorithm": method.algorithm,
                "required_inputs": list(method.required_inputs),
                "required_parameters": list(method.required_parameters),
                "calibration_status": method.calibration_status,
                "validation_status": method.validation_status,
                "validation_dataset": method.validation_dataset,
                "validation_metrics": dict(method.validation_metrics),
                "source": method.source,
                "limitations": list(method.limitations),
                "ready": not blockers,
                "blockers": blockers,
            }
        )
        if blockers:
            reasons.append(f"{method.method_id}：{'；'.join(blockers)}")
        else:
            ready = True

    if evidence is None:
        reasons.append("验证数据集：尚未落盘任何验证证据（不等于已验证）")
    else:
        admission = evidence.get("admission") or {}
        if not admission.get("admitted"):
            blocking = "、".join(admission.get("blocking") or []) or "未知"
            reasons.append(f"验证数据集未达预先声明的准入标准：{blocking}")
        else:
            # 数据集侧达标**不等于**模型可用：这句话必须跟着结论一起出现，
            # 否则"数据集 admitted=True"会被读成"可以出定量结果"。
            reasons.append("验证数据集侧条件已满足（仅数据集层面）；方法仍需完成标定与独立验证才能准入")
    # 同框数据集证据（阶段 14）：**仅供查阅**，不参与 ready 判定。
    same_frame = None
    try:
        from aegis.agents.hazards.same_frame import load_same_frame_evidence

        same_frame = load_same_frame_evidence(key)
    except Exception:  # 读取失败不得影响准入判断
        same_frame = None

    if same_frame is not None:
        formal = ((same_frame.get("summary") or {}).get("formal_use") or {})
        if formal.get("formal_use_allowed") is False:
            reasons.append(
                "同框数据集的来源许可未确认，不得用于正式发布或正式训练："
                f"{formal.get('reason', '许可未核验')}"
            )
        coverage = ((same_frame.get("summary") or {}).get("study_area_coverage") or {})
        if coverage and not (coverage.get("positives_in_study_area") or coverage.get("negatives_in_study_area")):
            reasons.append(
                "同框数据集不在研究区（青藏高原）内：其中的正负样本研究区内均为 0，"
                "不得把它当作研究区的定量依据"
            )

    return {
        "hazard_type": key,
        "ready": ready,
        "methods": entries,
        "reasons": reasons,
        "validation_evidence": evidence,
        "same_frame_evidence": same_frame,
        "same_frame_note": "同框数据集只说明正负样本口径一致、数据够用；它不改变任何方法的标定/验证状态，"
        "也不代表任何模型已可使用。",
    }


__all__ = ["METHODS", "QuantitativeMethod", "method_readiness", "validation_evidence"]
