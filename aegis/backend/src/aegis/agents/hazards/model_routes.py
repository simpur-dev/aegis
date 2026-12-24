"""三条定量研究路线的**实际运行状态**（阶段 14）。

【本模块只记录事实】
  每条路线写明：能不能跑、跑了什么、结果属于哪一类、缺什么。
  三类结果必须分清：
    · `solver_benchmark` —— 数值解与解析解/基准解对照（只说明求解器正确）；
    · `scenario_simulation` —— 情景模拟（参数未标定，不是场地级结论）；
    · `relative_susceptibility` —— 相对易发性排序（不是绝对安全系数）；
    · `validated_site_hazard` —— 经过独立验证的场地级危险性结果（**本项目目前一条都没有**）。

【红线】
  前三类**不会**自动获得定量模型准入；任何产物都不得当作场地级危险图。
"""

from __future__ import annotations

import json
from pathlib import Path

#: 路线登记（状态以本轮实际运行/核验为准）
MODEL_ROUTES: tuple[dict, ...] = (
    {
        "route": "avalanche",
        "model": "AvaFrame com1DFA（密流层）",
        "software": "PyPI avaframe 2.2.1（隔离虚拟环境 .venv-avaframe）",
        "status": "ran",
        "runs": [
            {
                "run_kind": "solver_benchmark",
                "case": "avaDamBreak（斜面溃坝解析解对照）",
                "result_file": "data/avaframe_runs/dambreak_result.json",
                "finding": "12 组分辨率下误差随粒子数收敛：流深 L2 误差 0.121→0.053，"
                "流速-流深组合误差 1.096→0.457（粒子数 9,537→60,777）",
                "config_overrides": ["GENERAL:iniStep=False"],
                "note": "iniStep=True 在该版本不被支持，改为 False（改动记入结果 JSON）",
            },
            {
                "run_kind": "scenario_simulation",
                "case": "avaArzl（2019-01 奥地利事件，5 m DEM + 释放区/卷吸区/森林）",
                "result_file": "data/avaframe_runs/avaArzl_result.json",
                "finding": "两条模拟（null / entres）跑通，输出峰值栅格与报告图；"
                "参数取数据自带配置与软件默认摩擦模型，未做场地标定",
                "note": "事件 README 记载最大运动距离到达约 945 m a.s.l.，本轮未做定量对照",
            },
        ],
        "blocked": [],
        "next_step": "若要往场地级走，需要该路径的雪深/重现期与独立验证事件",
    },
    {
        "route": "landslide",
        "model": "TRIGRS（USGS，CC0）",
        "software": "Fortran 源码 + 预编译二进制（GitHub usgs/landslides-trigrs / USGS 模型目录）",
        "status": "not_run",
        "runs": [],
        "blocked": [
            "用户决定本轮暂不批准安装外部可执行程序（TRIGRS/HEC-RAS/BASEMENT）；先完成输入与参数差距分析",
            "强度参数（c′、φ′）无钻孔/土工试验，只能声明区间做敏感性分析 → 产物只能是相对易发性",
            "触发雨强只能用 ERA5（再分析，对短历时极端系统性偏低），阈值不可迁移到站点口径",
            "土壤水力参数是 ROSETTA pedotransfer 估算（非实测、非已标定）",
            "没有合格的滑坡同框负样本（阶段 16 调研结论：最接近的 Gradenbach 只有时间域负样本）",
        ],
        "next_step": "获授权后：30 m DEM（TRIGRS 适用）+ 声明参数区间 + 敏感性分析，只出相对易发性",
    },
    {
        "route": "lake_outburst",
        "model": "HEC-RAS / BASEMENT",
        "software": "HEC-RAS（USACE，免费公有领域，Windows GUI/COM）；BASEMENT（ETH，免费闭源 EULA）",
        "status": "not_run",
        "runs": [],
        "blocked": [
            "用户决定本轮暂不批准安装外部可执行程序；HEC-RAS 为 GUI + COM 自动化，BASEMENT 需先生成网格",
            "**坝体几何是硬阻塞**：全球 GLOF DB / HMAGLOFDB / PANGAEA 清单都没有坝顶高程、坝高、干舷字段；"
            "唯一实测 237 条冰碛坝剖面的研究未公开数据",
            "库容—水位曲线可由 Cook & Quincey 2015 补充表（42/69 湖实测）与 Jinwuco 16 条公式近似，"
            "但都是经验关系，不是本项目目标湖泊的实测",
            "溃口宽度没有任何冰碛坝专用回归，只能借用土石坝公式；溃口深度可用 Emmer 2026 的 26 例统计",
            "可验证案例极薄：GLOF DB v4.2 的 590 个冰碛坝事件里只有 3 个是实测洪峰流量",
            "负样本数据集不存在（Hi-MAG × HMAGLOFDB 只能得到『无记录事件』的弱标签）",
        ],
        "next_step": "获授权后：Malpasset 基准（Zenodo 可达）验证求解器 + 溃口参数敏感性扫描，"
        "产物只能是情景淹没包络",
    },
)

#: 结果类别说明（写给使用者看，避免把情景模拟读成场地结论）
RESULT_KINDS = {
    "solver_benchmark": "数值解与解析解/基准解对照——只说明求解器实现正确",
    "scenario_simulation": "情景模拟——参数未标定，不是场地级危险性结论",
    "relative_susceptibility": "相对易发性排序——不是绝对安全系数",
    "validated_site_hazard": "经过独立验证的场地级危险性结果——本项目目前没有任何一条",
}


def routes_status() -> list[dict]:
    """各路线状态，并统一附上**研究区数据条件**结论。

    阶段 17 起，任何路线都不得被表述为"可用于研究区"——研究区没有同框数据。
    """
    from aegis.agents.hazards.study_area import study_area_readiness

    readiness = study_area_readiness()
    routes = []
    for route in MODEL_ROUTES:
        entry = dict(route)
        entry["study_area_ready"] = bool(readiness["quantitative_data_conditions_met"])
        entry["study_area_conclusion"] = readiness["conclusion"]
        entry["study_area_rule"] = readiness["rule"]
        entry["cross_region_reference_allowed"] = readiness["cross_region_reference_allowed"]
        entry["cross_region_policy"] = readiness["cross_region_policy"]
        entry["new_hazard_types_allowed"] = readiness["new_hazard_types_allowed"]
        routes.append(entry)
    return routes


def run_result(path: str | Path) -> dict | None:
    """读取某次运行落盘的结果 JSON（没有就返回 None，不编造）。"""
    target = Path(path)
    if not target.exists():
        return None
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


__all__ = ["MODEL_ROUTES", "RESULT_KINDS", "routes_status", "run_result"]
