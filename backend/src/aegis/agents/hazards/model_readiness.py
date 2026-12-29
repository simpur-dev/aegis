"""模型运行条件评估（阶段 15）。

【本模块回答什么】
  在**不安装**外部模拟软件的前提下，逐个模型回答：
    · 需要哪些输入数据与参数；
    · 本项目当前**实际有什么**、差什么；
    · 软件的平台、许可、运行环境与依赖；
    · 有没有可获得的基准案例与验证数据；
    · 结论：现在就能跑 / 授权后能跑 / 仍然只是研究候选。

【红线】
1. 不为了"看起来能跑"而用虚构参数或不完整输入；
2. 结论只描述**运行条件**，不改变任何方法的标定/验证状态；
3. 数据缺口如实列出，缺就是缺。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from aegis.agents.hazards.calibration_requirements import REQUIREMENTS

#: 本项目**实际拥有**的数据（按模型输入口径写，缺什么就写"无"）
PROJECT_DATA: dict[str, str] = {
    "DEM": "SRTM 1″（约 30 m，全球）；Copernicus GLO-30 可达未接入；swissALTI3D 0.5/2 m 可达未接入",
    "DEM ≤10 m": "**仅瑞士/奥地利/法国/意大利/美国/尼泊尔有可核验来源**；青藏高原无免费 ≤10 m DEM",
    "slope_angle": "可由 30 m DEM 计算",
    "soil_texture": "OpenLandMap SoilDB 质地（CC BY 4.0）已接入",
    "bulk_density": "OpenLandMap SoilDB 容重已接入（单位元数据冲突，暂不参与估算）",
    "soil_hydraulic": "ROSETTA v3 model 2/3 pedotransfer **估算**（非实测、非已标定）",
    "soil_strength": "**无**（无钻孔/土工试验）；只有声明区间",
    "rainfall_time_series": "ERA5 再分析（Open-Meteo Archive）可用；站点 ISD 语义未核验，**不得用于标定**",
    "rainfall_station": "ISD 站点可取但语义未核验；MeteoSwiss/DWD 等未接入",
    "land_cover": "ESA WorldCover 2021 v200 已接入",
    "roughness": "MRRpy 默认查表 + NRCS 允许区间（软件默认值，须敏感性分析）",
    "snow_depth": "**无**（无雪深/密度/风漂移观测）",
    "lake_bathymetry": "**无**（无测深、无成湖前 DEM）",
    "dam_geometry": "**无**",
    "breach_parameters": "**无**（先验不可知，只能情景假设）",
    "block_geometry": "**无**（无结构面测绘/点云）",
    "release_area": "雪崩同框数据集有释放区（avaArzl 等）；其余灾种无",
    "event_catalog": "NASA GLC、GLOF DB V3.1；同框数据集：雪崩/泥石流/落石",
    "validation_events": "雪崩同框 1,301 正 / 2,230 负；泥石流 329 / 1,209；落石 1,020 / 440（时间跨度不足）",
}


@dataclass(frozen=True)
class SoftwareProfile:
    platform: str
    license: str
    runtime: str
    dependencies: str
    install_status: str  # installed / not_installed_not_authorized / commercial / not_obtainable
    note: str = ""


#: 候选方法的软件侧档案（核验自公开页面与本轮调研）
SOFTWARE: dict[str, SoftwareProfile] = {
    "trigrs": SoftwareProfile(
        platform="Windows / Linux / macOS（预编译二进制 + Fortran 源码）",
        license="CC0（USGS 模型目录）",
        runtime="命令行；另有 MPI 并行版",
        dependencies="无第三方依赖（自带可执行文件）",
        install_status="not_installed_not_authorized",
        note="本轮不批准安装外部可执行程序",
    ),
    "infinite_slope": SoftwareProfile(
        platform="任意（可自行实现；GIS-TISSA / SPRIn-SL / R geotech 为现成实现）",
        license="自行实现无许可问题；现成实现为开源",
        runtime="Python/GIS",
        dependencies="numpy 即可自行实现",
        install_status="implementable_in_house",
        note="公式简单，但参数不可测——能跑不等于能定量；本轮只做评估，不实现",
    ),
    "rocfall": SoftwareProfile(
        platform="Windows（商业软件）",
        license="商业闭源（RocFall2 约 1,149 美元/年）",
        runtime="GUI",
        dependencies="商业许可",
        install_status="commercial",
        note="不采购",
    ),
    "ramms_rockfall": SoftwareProfile(
        platform="Windows（商业软件）",
        license="商业闭源（约 5,450 瑞士法郎/模块/2 年）",
        runtime="GUI",
        dependencies="商业许可",
        install_status="commercial",
        note="不采购",
    ),
    "ramms_debris": SoftwareProfile(
        platform="Windows（商业软件）",
        license="商业闭源（同上）",
        runtime="GUI",
        dependencies="商业许可",
        install_status="commercial",
        note="不采购；开源替代 r.avaflow / PyDebFlow 未评估",
    ),
    "flo2d": SoftwareProfile(
        platform="Windows",
        license="Basic 免费但不含泥石流；Pro 为报价制年度订阅",
        runtime="GUI",
        dependencies="商业订阅",
        install_status="commercial",
        note="泥石流能力需付费",
    ),
    "ramms_avalanche": SoftwareProfile(
        platform="Windows（商业软件）",
        license="商业闭源；开源替代 AvaFrame（EUPL）",
        runtime="GUI / Python（AvaFrame）",
        dependencies="AvaFrame：numpy<2、scipy、pyshp 等",
        install_status="commercial",
        note="本项目实际使用的是开源替代 AvaFrame（已安装并运行）",
    ),
    "samosat": SoftwareProfile(
        platform="未知",
        license="未公开销售、非开源、无公开申请渠道",
        runtime="未知",
        dependencies="未知",
        install_status="not_obtainable",
        note="软件本身拿不到",
    ),
    "basement": SoftwareProfile(
        platform="Windows / Linux（GUI + CLI，支持 GPU）",
        license="免费（含商用）但闭源，ETH Zurich 专有 EULA",
        runtime="CLI/GUI；网格由 BASEmesh（QGIS 插件）生成",
        dependencies="QGIS + BASEmesh",
        install_status="not_installed_not_authorized",
        note="本轮不批准安装外部可执行程序",
    ),
    "hec_ras": SoftwareProfile(
        platform="Windows 10/11 64 位（另有 Linux 版）",
        license="免费、公有领域（USACE）",
        runtime="GUI + COM 自动化（HECRASController）",
        dependencies="Windows COM（pywin32 等）",
        install_status="not_installed_not_authorized",
        note="本轮不批准安装；USACE 明确不为非 USACE 用户提供技术支持",
    ),
}

#: 已实际运行过的开源替代
OPEN_SOURCE_SUBSTITUTES = {
    "ramms_avalanche": {
        "substitute": "AvaFrame com1DFA",
        "status": "installed_and_ran",
        "evidence": "data/avaframe_runs/dambreak_result.json（溃坝解析解基准）、avaArzl_result.json（情景模拟）",
    }
}

#: 基准案例与验证数据可获得性
BENCHMARKS: dict[str, dict] = {
    "trigrs": {"available": False, "note": "无正式基准；经典验证用 LiDAR+STATSGO+雷达雨量+野外编目"},
    "infinite_slope": {"available": False, "note": "无正式基准"},
    "rocfall": {"available": True, "note": "USGS Whitney Portal（CC0）、Riou-Bourdoux（CC BY 4.0）；无社区基准"},
    "ramms_rockfall": {"available": False, "note": "无公开验证数据发布"},
    "ramms_debris": {"available": True, "note": "USGS Montecito（CC0）、蒋家沟、汶川、NHESS 2015 盲模拟"},
    "flo2d": {"available": True, "note": "与泥石流运动模型共用公开数据集"},
    "ramms_avalanche": {"available": True, "note": "AvaFrameData（Zenodo，CC BY 4.0）+ AvaFrame 基准套件"},
    "samosat": {"available": False, "note": "无公开基准"},
    "basement": {"available": True, "note": "Malpasset（Zenodo 再分发）、BASEMENT 自带案例、GLOF DB 洪峰"},
    "hec_ras": {"available": True, "note": "RD-51/RD-52、Malpasset、Kelly Barnes、Midland、示例工程包"},
}

VERDICT_RUNNABLE_NOW = "runnable_now"
VERDICT_IN_HOUSE = "runnable_in_house_without_external_software"
VERDICT_NEEDS_AUTHORIZATION = "runnable_if_authorized"
VERDICT_RESEARCH_ONLY = "research_candidate_only"


@dataclass(frozen=True)
class ModelReadiness:
    method_id: str
    hazard_type: str
    required_inputs: tuple[str, ...]
    required_parameters: tuple[str, ...]
    project_data: dict = field(default_factory=dict)
    gaps: tuple[str, ...] = ()
    software: SoftwareProfile | None = None
    benchmark: dict = field(default_factory=dict)
    substitute: dict | None = None
    verdict: str = VERDICT_RESEARCH_ONLY
    verdict_reason: str = ""

    def as_dict(self) -> dict:
        return {
            "method_id": self.method_id,
            "hazard_type": self.hazard_type,
            "required_inputs": list(self.required_inputs),
            "required_parameters": list(self.required_parameters),
            "project_data": self.project_data,
            "gaps": list(self.gaps),
            "software": self.software.__dict__ if self.software else None,
            "benchmark": self.benchmark,
            "substitute": self.substitute,
            "verdict": self.verdict,
            "verdict_reason": self.verdict_reason,
            "note": "本评估只描述运行条件，不改变任何方法的标定/验证状态",
        }


def assess_model(method_id: str) -> ModelReadiness:
    requirement = REQUIREMENTS.get(method_id)
    if requirement is None:
        return ModelReadiness(
            method_id=method_id,
            hazard_type="",
            required_inputs=(),
            required_parameters=(),
            verdict=VERDICT_RESEARCH_ONLY,
            verdict_reason="该方法没有标定条件审查记录",
        )

    software = SOFTWARE.get(method_id)
    substitute = OPEN_SOURCE_SUBSTITUTES.get(method_id)
    project_data = {name: PROJECT_DATA.get(name, "未登记") for name in requirement.required_inputs}
    gaps = list(requirement.project_gaps)

    # 数据缺口：模型要求的输入如果本项目根本没有，必须写进 gaps
    for name in requirement.required_inputs:
        status = PROJECT_DATA.get(name, "")
        if status.startswith("**无**") or status.startswith("无"):
            gaps.append(f"输入『{name}』本项目没有：{status}")

    if software is None:
        verdict, reason = VERDICT_RESEARCH_ONLY, "软件侧档案缺失"
    elif software.install_status == "installed_and_ran":
        verdict, reason = VERDICT_RUNNABLE_NOW, "该软件已安装并实际运行"
    elif substitute and substitute.get("status") == "installed_and_ran":
        verdict = VERDICT_RUNNABLE_NOW
        reason = f"开源替代已安装并实际运行：{substitute['substitute']}（{substitute['evidence']}）"
    elif software.install_status == "implementable_in_house":
        verdict = VERDICT_IN_HOUSE
        reason = "无需外部可执行程序，可自行实现；但所需参数本项目测不到，产物只能是声明区间下的相对易发性"
    elif software.install_status == "not_installed_not_authorized":
        verdict = VERDICT_NEEDS_AUTHORIZATION
        reason = "软件免费可得，但安装外部可执行程序本轮未获批准；数据缺口见 gaps"
    elif software.install_status == "commercial":
        verdict = VERDICT_RESEARCH_ONLY
        reason = "商业软件，本项目不采购"
    else:
        verdict = VERDICT_RESEARCH_ONLY
        reason = "软件本身不可获得"

    return ModelReadiness(
        method_id=method_id,
        hazard_type=requirement.hazard_type,
        required_inputs=requirement.required_inputs,
        required_parameters=tuple(item.name for item in requirement.parameters),
        project_data=project_data,
        gaps=tuple(gaps),
        software=software,
        benchmark=BENCHMARKS.get(method_id, {"available": False, "note": "未核验"}),
        substitute=substitute,
        verdict=verdict,
        verdict_reason=reason,
    )


def assess_all() -> list[dict]:
    return [assess_model(method_id).as_dict() for method_id in REQUIREMENTS]


def routes_able_to_run() -> list[dict]:
    """现在**真正**具备运行条件的方法（只有已装好并跑过的开源替代）。"""
    return [
        {
            "method_id": item["method_id"],
            "actually_ran": (item.get("substitute") or {}).get("substitute"),
            "evidence": (item.get("substitute") or {}).get("evidence"),
        }
        for item in assess_all()
        if item["verdict"] == VERDICT_RUNNABLE_NOW
    ]


__all__ = [
    "BENCHMARKS",
    "MODEL_READINESS_NOTE",
    "OPEN_SOURCE_SUBSTITUTES",
    "PROJECT_DATA",
    "SOFTWARE",
    "VERDICT_IN_HOUSE",
    "VERDICT_NEEDS_AUTHORIZATION",
    "VERDICT_RESEARCH_ONLY",
    "VERDICT_RUNNABLE_NOW",
    "ModelReadiness",
    "SoftwareProfile",
    "assess_all",
    "assess_model",
    "routes_able_to_run",
]

MODEL_READINESS_NOTE = "结论只描述运行条件：能跑 ≠ 已标定 ≠ 已验证。任何模型的定量准入仍由 calibration_registry 的四条件把关。"
