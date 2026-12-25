"""各路线的**关键输入与数据源**核验结果（阶段 16）。

【本模块只记录核验过的事实】
  · 雪崩（AvaFrame）场地级运行所需的输入，逐区域给出口径与阻塞；
  · 滑坡路线的强度参数需求、现有来源、合理区间与能否做相对易发性；
  · 冰湖溃决路线四项关键输入（库容—水位、坝体几何、溃口参数、可验证历史案例）的真实数据源；
  · 滑坡同框负样本的研究结论（**本轮没有找到合格的空间型同框负样本**）。

【红线】
1. 每个输入都标数据口径：实测 / 再分析 / 估算 / 假设 / 缺失。
2. 缺的输入就是缺的，不拿相邻数据顶替。
3. 研究记录里的"最接近可用"不等于"可用"，必须写明失败原因。
"""

from __future__ import annotations

DATA_KIND_MEASURED = "measured"
DATA_KIND_REANALYSIS = "reanalysis"
DATA_KIND_ESTIMATED = "estimated"
DATA_KIND_ASSUMED = "assumed"
DATA_KIND_MISSING = "missing"

# ============================================================
# 雪崩（AvaFrame）场地级输入
# ============================================================

AVALANCHE_SITE_INPUTS: dict[str, dict] = {
    "dem": {"requirement": "DEM；手册预期网格 <5 m（默认 meshCellSize=5）", "why": "30 m 网格无法解析雪崩路径"},
    "release_area": {"requirement": "释放区多边形", "why": "决定物源位置与体积"},
    "release_depth": {"requirement": "释放厚度（m）或重现期+体积等级", "why": "释放体积主导运动距离"},
    "snow_depth_density": {"requirement": "雪深/密度/风漂移（野外雪层剖面）", "why": "释放厚度与体积的直接依据"},
    "return_period": {"requirement": "该路径的重现期与体积等级", "why": "自动 MuXi 摩擦按重现期与体积查表"},
    "friction_parameters": {"requirement": "μ/ξ 或 samosAT 系列参数", "why": "控制停止位置与流速"},
    "forest_resistance": {"requirement": "森林图层（可选）", "why": "森林改变摩擦"},
    "validation_event": {"requirement": "至少一个可核验的历史事件（堆积范围/流速）", "why": "没有它无法做场地级验证"},
}

REGION_AVAILABILITY: dict[str, dict[str, dict]] = {
    "tibet": {
        "dem": {
            "available": "仅 SRTM / Copernicus GLO-30（约 30 m）",
            "data_kind": DATA_KIND_MEASURED,
            "source": "SRTM 1″ / Copernicus GLO-30",
            "blocker": "无免费 ≤10 m DEM；30 m 网格无法解析雪崩路径",
        },
        "release_area": {"available": "无", "data_kind": DATA_KIND_MISSING, "source": "", "blocker": "没有雪崩路径编目或释放区划定"},
        "release_depth": {"available": "无", "data_kind": DATA_KIND_MISSING, "source": "", "blocker": "没有雪层观测"},
        "snow_depth_density": {"available": "无", "data_kind": DATA_KIND_MISSING, "source": "", "blocker": "ERA5 只给降雪，不给坡面积雪"},
        "return_period": {"available": "无", "data_kind": DATA_KIND_MISSING, "source": "", "blocker": "需要该路径的历史雪崩编目"},
        "friction_parameters": {
            "available": "软件默认/文献区间",
            "data_kind": DATA_KIND_ASSUMED,
            "source": "AvaFrame 默认 samosATAuto",
            "blocker": "只能做情景假设，不能当标定",
        },
        "forest_resistance": {
            "available": "ESA WorldCover 2021 林地类别",
            "data_kind": DATA_KIND_MEASURED,
            "source": "ESA WorldCover v200",
            "blocker": "",
        },
        "validation_event": {"available": "无", "data_kind": DATA_KIND_MISSING, "source": "", "blocker": "没有可核验的场地级历史事件"},
    },
    "swiss_alps": {
        "dem": {
            "available": "swissALTI3D 0.5/2 m（匿名 COG，已核验可达）",
            "data_kind": DATA_KIND_MEASURED,
            "source": "swisstopo swissALTI3D",
            "blocker": "",
        },
        "release_area": {
            "available": "AvaFrameData 事件自带释放区",
            "data_kind": DATA_KIND_MEASURED,
            "source": "AvaFrameData（Zenodo，CC BY 4.0）",
            "blocker": "",
        },
        "release_depth": {
            "available": "事件自带释放厚度（如 avaArzl 1.76 m）",
            "data_kind": DATA_KIND_MEASURED,
            "source": "AvaFrameData 释放区属性",
            "blocker": "",
        },
        "snow_depth_density": {
            "available": "无（事件只给释放厚度）",
            "data_kind": DATA_KIND_MISSING,
            "source": "",
            "blocker": "缺雪层剖面",
        },
        "return_period": {"available": "无", "data_kind": DATA_KIND_MISSING, "source": "", "blocker": "事件数据未给重现期"},
        "friction_parameters": {"available": "软件默认", "data_kind": DATA_KIND_ASSUMED, "source": "AvaFrame 默认", "blocker": "未标定"},
        "forest_resistance": {"available": "事件自带森林图层", "data_kind": DATA_KIND_MEASURED, "source": "AvaFrameData", "blocker": ""},
        "validation_event": {
            "available": "事件 README 记载最大运动距离高程（avaArzl 约 945 m a.s.l.）",
            "data_kind": DATA_KIND_MEASURED,
            "source": "AvaFrameData README",
            "blocker": "只有文字记载，没有独立观测的堆积范围/流速数据集",
        },
    },
}


def assess_site_inputs(hazard: str, region: str) -> dict:
    """某区域做**场地级**运行的输入评估（逐项给出口径与阻塞）。"""
    requirements = AVALANCHE_SITE_INPUTS if hazard == "avalanche" else {}
    availability = REGION_AVAILABILITY.get(region, {})
    items = []
    for key, requirement in requirements.items():
        entry = availability.get(
            key,
            {"available": "未核验", "data_kind": DATA_KIND_MISSING, "source": "", "blocker": "未核验"},
        )
        items.append(
            {
                "input": key,
                "requirement": requirement["requirement"],
                "why": requirement["why"],
                "available": entry["available"],
                "data_kind": entry["data_kind"],
                "source": entry["source"],
                "blocker": entry["blocker"],
            }
        )
    blockers = [item["blocker"] for item in items if item["blocker"]]
    return {
        "hazard": hazard,
        "region": region,
        "items": items,
        "site_level_runnable": not blockers,
        "blockers": blockers,
        "note": "本评估只判断**输入是否齐备**；输入齐备也不等于模型已标定或已验证",
    }


# ============================================================
# 滑坡路线参数准备
# ============================================================


def landslide_parameter_plan() -> dict:
    """滑坡路线的参数准备：强度参数需求、来源、合理区间与能否做相对易发性。"""
    from aegis.agents.hazards.physical_parameters import STRENGTH_PARAMETER_RANGES

    return {
        "route": "landslide",
        "model": "无限边坡 / TRIGRS（本轮不安装）",
        "strength_parameters": [
            {
                "name": entry["parameter"],
                "unit": entry["unit"],
                "declared_range": entry["declared_range"],
                "basis": entry["basis"],
                "source_url": entry["source_url"],
                "is_measured": False,
                "note": entry["note"],
            }
            for entry in STRENGTH_PARAMETER_RANGES.values()
        ],
        "available_inputs": {
            "slope_angle": {"data_kind": DATA_KIND_MEASURED, "source": "SRTM 30 m DEM（无限边坡在该分辨率下适用）"},
            "soil_texture": {"data_kind": DATA_KIND_ESTIMATED, "source": "OpenLandMap SoilDB（块预测）"},
            "bulk_density": {"data_kind": DATA_KIND_ESTIMATED, "source": "OpenLandMap SoilDB（块预测）"},
            "soil_hydraulic": {"data_kind": DATA_KIND_ESTIMATED, "source": "ROSETTA pedotransfer（非实测、非已标定）"},
            "rainfall": {"data_kind": DATA_KIND_REANALYSIS, "source": "ERA5（再分析，阈值不可迁移到站点口径）"},
        },
        "missing_inputs": [
            "有效黏聚力 c′、有效内摩擦角 φ′（无钻孔/土工试验）",
            "滑面深度 z 与初始地下水位（不可观测）",
        ],
        "feasible_analysis": {
            "relative_susceptibility": True,
            "absolute_factor_of_safety": False,
            "condition": "只能在**声明参数区间 + 敏感性分析**下给出相对易发性排序；"
            "不得发布绝对安全系数，也不得把 ERA5 标定的阈值迁移到站点口径",
        },
        "note": "本计划不运行任何模型；TRIGRS 安装本轮未获批准",
    }


# ============================================================
# 滑坡同框负样本：研究结论
# ============================================================


def landslide_negative_research() -> dict:
    """阶段 16 调研结论：没有找到合格的**空间型**滑坡同框负样本。"""
    return {
        "conclusion": "没有找到任何数据集能提供『同一观测系统、同一空间单位、显式记录未发生』的滑坡负样本",
        "closest_candidate": {
            "name": "Gradenbach / Eggerberg DSGSD（奥地利克恩顿，BFW）",
            "url": "https://zenodo.org/records/21033259",
            "license": "CC BY 4.0（Zenodo 记录元数据）",
            "machine_access": "匿名 CSV（已核验可下载）",
            "period": "1979-05 至 2024-04（约 45 年）",
            "observation_system": "15 个钻孔（地下水位/温度）+ 1 个钢丝伸长计",
            "negative_unit": "**仅时间域**：某一天伸长计位移近似为零",
            "why_not_usable_now": [
                "负样本只存在于时间域（单场地），不是空间型同框",
                "伸长计在 1996–1999 数据缺口后被重置为零",
                "缺失值编码为 9999，需先处理",
                "没有事件目录；『对岸较稳定』的点是参考锚，不是被监测的负样本",
            ],
            "what_it_could_support": "单场地的阈值/预警训练集，**不是**易发性训练集",
        },
        "rejected": [
            {"source": "SlideNN（Zenodo 17148779）", "reason": "负样本是『没有 ITALICA 记录匹配』= 无记录，不是未发生"},
            {"source": "ITALICA（Zenodo 8009366）", "reason": "纯事件目录（presence-only）"},
            {"source": "Mondini et al. 2023", "reason": "负样本是无上报滑坡；降雨数据属各区域政府"},
            {"source": "EGMS InSAR", "reason": "下载需 EU Login 账号；没有显式稳定区标签"},
            {"source": "台湾 ARDSWC 大规模崩塌开放资料", "reason": "需登录/申请；仅 4 个场地且全为活动滑坡"},
            {"source": "USGS Cleveland Corral / Two Towers", "reason": "ScienceBase 在本机返回 403（Cloudflare），文件层面无法核验"},
            {"source": "阿拉巴马 DOT 测斜仪（DesignSafe PRJ-5979）", "reason": "文件清单需 Tapis 认证，API 返回 401"},
        ],
        "rule": "无事件记录**不得**当作真实负样本；本轮不接入任何滑坡负样本",
    }


# ============================================================
# 冰湖溃决：四项关键输入的真实数据源
# ============================================================


def glof_input_sources() -> dict:
    """冰湖溃决路线四项关键输入的核验结果（阶段 16 调研，均带出处）。"""
    return {
        "volume_level_curve": {
            "status": "可获得",
            "sources": [
                {
                    "name": "Cook & Quincey 2015 补充表（42 个湖实测面积+平均深度；69 个湖测深体积）",
                    "url": "https://esurf.copernicus.org/articles/3/559/2015/",
                    "doi": "10.5194/esurf-3-559-2015",
                    "license": "CC BY 3.0",
                    "machine_access": "全文 XML + 补充 ZIP（可解析）",
                    "note": "论文自述面积—深度相关性弱（r²=0.38），体积—面积 r² 高但自相关；明确列出不适用情形（冰面湖、复杂超深盆地等）",
                },
                {
                    "name": "Zheng et al. 2021（Jinwuco）补充表 S1：16 条湖体积公式，逐条标注适用湖型",
                    "url": "https://tc.copernicus.org/articles/15/3159/2021/",
                    "doi": "10.5194/tc-15-3159-2021",
                    "license": "CC BY 4.0",
                    "machine_access": "补充 PDF 可提取文本",
                    "note": "作者自述不确定度带宽很大",
                },
            ],
            "caveat": "全球 GLOF 数据库里 590 个冰碛坝事件只有 61 个带湖体积，"
            "其中 23 个是『由面积经验关系推算』、仅 1 个来自实测测深——不能拿来建库容曲线",
        },
        "dam_geometry": {
            "status": "**硬阻塞**",
            "sources": [],
            "finding": "全球 GLOF DB v4.2（57 参数）、HMAGLOFDB v1.3.0（57 列）、PANGAEA 高加索清单（32 列）"
            "都**没有**坝顶高程、坝高、坝宽、干舷等几何字段；"
            "npj Natural Hazards 2026 实测了 237 条冰碛坝剖面，但**未公开数据**（且为 CC BY-NC-ND）",
            "workaround": "只能自行用 Copernicus GLO-30 或 HMA 8 m DEM 按已发表方法量测坝高/干舷，"
            "并接受 30 m / 8 m 分辨率对 40–75 m 高坝的误差",
        },
        "breach_parameters": {
            "status": "部分可获得",
            "sources": [
                {
                    "name": "Emmer et al. 2026：26 个冰碛坝溃决的溃后河道几何",
                    "url": "https://nhess.copernicus.org/articles/26/4045/2026/",
                    "license": "CC BY 4.0",
                    "machine_access": "补充表为**嵌入的栅格图片**，需人工转录或 OCR",
                    "note": "给出溃决深度上限与河道坡度统计（2.3°–19.5°，中位 4.9°），且与洪量无相关性",
                },
                {
                    "name": "Jinwuco 2021 补充表 S1：8 条溃决时间公式 + 17 条洪峰公式",
                    "url": "https://tc.copernicus.org/articles/15/3159/2021/",
                    "license": "CC BY 4.0",
                    "note": "25 条公式里只有 2 条标注为冰碛坝（Evans 1986、Popov 1991），其余都是土石坝回归；"
                    "**整个目录里没有溃口宽度公式**",
                },
            ],
            "finding": "不存在冰碛坝专用的溃口宽度回归；任何溃口宽度都只能来自土石坝公式",
        },
        "validation_cases": {
            "status": "很薄",
            "sources": [
                {
                    "name": "Global GLOF Database v4.2",
                    "url": "https://zenodo.org/records/23370149",
                    "license": "CC BY 4.0",
                    "machine_access": "Zenodo 匿名下载 ODS",
                    "finding": "6,287 个事件，但冰碛坝子集 590 个里只有 **3 个**是实测（gaged）洪峰流量；"
                    "其余为估算——用前必须按 `Qp_calculation` 字段过滤",
                },
                {
                    "name": "HMAGLOFDB v1.3.0",
                    "url": "https://zenodo.org/records/18257243",
                    "license": "**不一致**：Zenodo API 写 CC0、仓库 LICENSE 写 CC0、README 与元数据写 CC BY 4.0",
                    "finding": "768 个事件；`Volume` 是**排出体积**而非溃前湖体积；流量字段没有区分实测与估算",
                },
            ],
            "corrections": [
                "Illgraben 是**泥石流**仪器化流域，不是冰湖溃决案例",
                "Aru Co 2016 是**冰崩/冰川脱离**，不是冰湖溃决",
                "Chamoli 2021 是**岩冰崩**，不是冰湖溃决",
            ],
        },
        "negatives": {
            "status": "**不存在已发布数据集**",
            "constructible_route": {
                "description": "Hi-MAG 年度冰湖边界（2008–2017，CC BY 4.0）× HMAGLOFDB 事件，按 `GL_ID` 连接",
                "hi_mag_url": "https://zenodo.org/records/4275164",
                "caveats": [
                    "标签只能表述为『无记录事件』，**不是**『被监测且未溃决』",
                    "同一湖在同一年可能有多边形（2008 年 12,593 个多边形 / 12,288 个 ID），连接前需聚合",
                    "建议加 ±1 年缓冲",
                ],
            },
        },
        "rule": "关键输入缺失时**不运行**伪定量模拟；负样本不得伪造",
    }


__all__ = [
    "AVALANCHE_SITE_INPUTS",
    "DATA_KIND_ASSUMED",
    "DATA_KIND_ESTIMATED",
    "DATA_KIND_MEASURED",
    "DATA_KIND_MISSING",
    "DATA_KIND_REANALYSIS",
    "REGION_AVAILABILITY",
    "assess_site_inputs",
    "glof_input_sources",
    "landslide_negative_research",
    "landslide_parameter_plan",
]
