"""负样本框架（阶段 13）。

【负样本是什么】
  一个负样本必须回答："在**明确的空间范围**、**明确的时间段**内，**有据可查的观测**
  表明该灾种**没有发生**"。三者缺一不可。

【三分类（本模块的核心口径）】
  · `confirmed_non_event` —— 有同期观测记录，明确监测范围与时段，且明确记录"未发生"；
  · `no_record_only` —— 只是"目录/清单里没有记录"（**不等于未发生**，禁止当负样本）；
  · `undeterminable` —— 有观测但不足以排除事件（例如卫星重访太稀、传感器未覆盖该类型事件）。

【红线】
1. 历史事件目录里的"无记录区域"**一律不构造负样本**。
2. 无法确认的样本不进负样本集合，保留拒绝原因。
3. 每条负样本必须带来源、时间段、空间范围、观测依据、观测记录引用与可信度。
4. 只有 `confirmed_non_event` 且可信度为 high/medium 的样本可以进入集合。
5. 落盘文件在读取时**重新校验**——被改坏的样本进不来。
"""

from __future__ import annotations

import json
import logging
import math
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

log = logging.getLogger("aegis.agents.hazards.negative_samples")

EVIDENCE_CONFIRMED = "confirmed_non_event"
EVIDENCE_NO_RECORD = "no_record_only"
EVIDENCE_UNDETERMINABLE = "undeterminable"
EVIDENCE_CLASSES = (EVIDENCE_CONFIRMED, EVIDENCE_NO_RECORD, EVIDENCE_UNDETERMINABLE)

#: 允许进入负样本集合的可信度（low 一律拒绝：证据不足就不该当负样本）。
ADMISSIBLE_CONFIDENCE = ("high", "medium")

#: 空间范围必须落在这几种可核验的表达里，且带具体数值。
EXTENT_KINDS = ("point_radius", "bbox", "polygon", "station_basin", "observation_region")

#: 时间窗口粒度（阶段 14 声明）：正负样本必须落在同一粒度上，
#: 否则"同一天没发生"与"某一小时没发生"根本不是一回事。
TIME_WINDOW_GRANULARITIES = ("hour", "day", "event")


@dataclass(frozen=True)
class NegativeSource:
    """一个候选负样本来源的档案。

    `evidence_class` 决定它**能不能**产出负样本：
    只有 `confirmed_non_event` 的来源才允许进入集合，其余两类只作为"已研究过、不可用"留档。
    """

    source_id: str
    name: str
    provider: str
    url: str
    hazard_types: tuple[str, ...]
    observation_basis: str  # 观测什么、凭什么判断"没发生"
    monitored_extent: str  # 监测范围如何界定
    observation_period: str  # 观测时段
    evidence_class: str
    evidence_note: str
    license: str = ""
    machine_accessible: bool = False
    access_note: str = ""
    confidence: str = "low"  # 对上面分类结论的把握
    verified_at: str = ""
    verified_via: str = ""
    limitations: tuple[str, ...] = field(default_factory=tuple)
    #: 许可是否已确认到可以用于**正式发布 / 正式训练**。默认 True；
    #: 许可未确认的来源必须显式置 False 并写明原因（阶段 16 用户决定）。
    formal_use_allowed: bool = True
    formal_use_block_reason: str = ""

    def covers(self, hazard_type: str) -> bool:
        return str(hazard_type) in self.hazard_types


#: 候选负样本来源注册表。
#: **只登记经核验（有 URL、有观测依据、有分类结论）的来源**；没核验过的一律不写进来。
#: 调研时点 2026-12-21；每条的 `confidence` 是对**分类结论**的把握，不是对数据质量的打分。
#: `machine_accessible` 记的是**本机实测**能否拿到（ScienceBase / Zenodo 在本环境返回 403）。
NEGATIVE_SOURCES: tuple[NegativeSource, ...] = (
    # ---------------- 冰岩雪崩 ----------------
    NegativeSource(
        source_id="slf_davos_daily",
        name="Snow avalanche data Davos, Switzerland, 1999–2019（EnviDat）",
        provider="WSL 雪与雪崩研究所 SLF（经 EnviDat 发布）",
        url="https://www.envidat.ch/#/metadata/snow-avalanche-data-davos",
        hazard_types=("avalanche",),
        observation_basis="SLF 与滑雪场人员**逐日**记录雪崩（Schweizer et al. 2020）；"
        "数据表为有公开危险等级的日子逐日一行，AAI_all=0 且 SIZE_1234=0 即该日未记录到任何雪崩",
        monitored_extent="达沃斯地区（瑞士东阿尔卑斯，约 300 km²，海拔 1200–3200 m）",
        observation_period="1998-10-01 至 2019-09-30（21 个冬季；仅含发布过危险等级的日子）",
        evidence_class=EVIDENCE_CONFIRMED,
        evidence_note="零行表示『该日观测网未记录到雪崩』，不是『确认没有发生任何雪崩』；"
        "作者自述：偏远地区观测一致性较差、小型雪崩可能漏报、逐日计数应视为下限",
        license="ODbL + DbCL（EnviDat CKAN 元数据核实）",
        machine_accessible=True,
        access_note="CKAN API + 直链 CSV 下载，无需登录（本机实测可用）",
        confidence="medium",
        verified_at="2026-12-21",
        verified_via="联网调研 + 本机实际下载并统计",
        limitations=(
            "负样本单位是『区域—日』，不是点位样本，无法与点值协变量（降雨/地形）配对",
            "日期序列存在间隔，**缺失的日期不是负样本**，只有表内枚举的行才算",
            "对规模 ≥2 的雪崩较可靠，对规模 1 不可靠",
        ),
    ),
    NegativeSource(
        source_id="slf_mayer2023_avalanche_day",
        name="Mayer et al. 2023 雪崩日数据集（EnviDat）",
        provider="SLF（EnviDat）",
        url="https://nhess.copernicus.org/articles/23/3445/2023/",
        hazard_types=("avalanche",),
        observation_basis="约 80 名 SLF 观测员冬季逐日上报；Y=0 的判据是全国尺度 AAI 全为 0",
        monitored_extent="88 个站点 × 4 坡向 × 高程带；判据却是**全瑞士**观测网同时无上报",
        observation_period="2019-12-13 至 2022-04-30",
        evidence_class=EVIDENCE_UNDETERMINABLE,
        evidence_note="作者自述：即使在常规观测区，『无上报』也可能是持续降雪导致能见度差，而不是真的没有雪崩；按严格口径归为不可判定",
        license="CC-BY-SA",
        machine_accessible=True,
        access_note="直链 CSV，无需登录",
        confidence="medium",
        verified_at="2026-12-21",
        verified_via="联网调研 + 本机下载统计",
    ),
    NegativeSource(
        source_id="slf_hendrick2023_wet_snow",
        name="Hendrick et al. 2023 湿雪雪崩日数据集（EnviDat）",
        provider="SLF（EnviDat）",
        url="https://www.envidat.ch/#/metadata/wet-snow-avalanche-days",
        hazard_types=("avalanche",),
        observation_basis="同一 SLF 观测网的 AAI 判据；66 个 IMIS 站 × 4 坡向",
        monitored_extent="站点—坡向—高程带",
        observation_period="2001-12-04 至 2020-04-30，但只有 200 个不同日期（抽样，不是连续逐日）",
        evidence_class=EVIDENCE_UNDETERMINABLE,
        evidence_note="判据与 Mayer 相同（全国无上报），且**许可未核验**（WSL Data Policy 链接 404）",
        license="未核验（EnviDat 标注为 WSL Data Policy，条款未能取得）",
        machine_accessible=True,
        access_note="直链 CSV，无需登录",
        confidence="low",
        verified_at="2026-12-21",
        verified_via="联网调研 + 本机下载统计",
    ),
    NegativeSource(
        source_id="slf_bulletin_caaml",
        name="SLF 雪崩公报 CAAML GeoJSON API",
        provider="SLF",
        url="https://aws.slf.ch/api/bulletin/caaml/v4/en/geojson",
        hazard_types=("avalanche",),
        observation_basis="公报只有危险等级与雪崩问题，**没有『实测雪崩活动』字段**",
        monitored_extent="瑞士微分区",
        observation_period="按日",
        evidence_class=EVIDENCE_UNDETERMINABLE,
        evidence_note="可作为采样框（哪些区当天在预报范围内），不能据此判断未发生",
        license="未核验",
        machine_accessible=True,
        access_note="本机实测 HTTP 200",
        confidence="high",
        verified_at="2026-12-21",
        verified_via="联网调研 + 本机实测",
    ),
    # ---------------- 泥石流 ----------------
    NegativeSource(
        source_id="wsl_illgraben_rainfall_events",
        name="Illgraben 降雨事件数据集（Hirschberg et al. 2021，EnviDat）",
        provider="WSL（EnviDat）",
        url="https://www.envidat.ch/#/metadata/debris-flow-prediction-based-on-rainfall",
        hazard_types=("debris_flow",),
        observation_basis="WSL 自 2000 年在 Illgraben 布设观测网：雨量计（2001 起）、检波器、"
        "深度传感器与力板；泥石流由下游拦砂坝上的检波器识别",
        monitored_extent="Illgraben 子流域 4.83 km²（瓦莱州罗讷河谷，最高 2645 m）",
        observation_period="2001–2017（17 年）",
        evidence_class=EVIDENCE_CONFIRMED,
        evidence_note="论文明确写了 1657 场未触发降雨事件；**公开的示例 CSV 没有日期也没有坐标**，"
        "无法把任何一条负样本落到具体时间与位置。正样本侧反而有日期"
        "（EnviDat 173/378/630：2000–2023 共 117 场带日期与体积），但仍凑不成同框",
        license="GNU GPL v3.0",
        machine_accessible=True,
        access_note="直链 ZIP，无需登录",
        confidence="high",
        verified_at="2026-12-21",
        verified_via="联网调研 + 本机下载统计",
        limitations=(
            "文件只有降雨历时/强度与标签，没有日期与坐标 → 本项目样本结构要求时间与空间范围，无法接入",
            "论文与示例文件的未触发事件数不一致（1657 vs 1753），未能核对",
        ),
    ),
    NegativeSource(
        source_id="wsl_illgraben_event_lists",
        name="Illgraben 泥石流事件清单 2000–2017 / 2019–2022（EnviDat）",
        provider="WSL（EnviDat）",
        url="https://www.envidat.ch/#/metadata/debris-flow-volumes-at-the-illgraben-2000-2017",
        hazard_types=("debris_flow",),
        observation_basis="事件起点 = 泥石流到达 29 号拦砂坝力板的时刻；两期事件之间即『仪器确认没有泥石流到达』",
        monitored_extent="29 号拦砂坝处的沟道断面（46.31081N, 7.63294E）",
        observation_period="2000–2017；2019–2022",
        evidence_class=EVIDENCE_CONFIRMED,
        evidence_note="**没有发布缺口掩码**：2019–2022 说明里就写着某次事件『观测站因技术问题提前关机』；"
        "在拿到缺口掩码之前，事件之间的日期不能直接算负样本",
        license="CC BY 4.0",
        machine_accessible=True,
        access_note="直链 CSV/ZIP，无需登录",
        confidence="medium",
        verified_at="2026-12-21",
        verified_via="联网调研 + 本机下载统计",
        limitations=("只能检出到达 29 号坝的泥石流，上游消亡的小规模流动不会被记录",),
    ),
    NegativeSource(
        source_id="usgs_postfire_17_fires",
        name="USGS 17 场火后径流型泥石流清单",
        provider="USGS",
        url="https://data.usgs.gov/datacatalog/data/USGS:6452c08ed34eefd5da82fe85",
        hazard_types=("debris_flow",),
        observation_basis="逐条记录某场暴雨后某观测点是否发生泥石流（Response=1/0）；"
        "摘要原文：0 表示未观测到泥石流（但可能有含沙量较低的水文响应）",
        monitored_extent="逐流域，带经纬度与河段编号",
        observation_period="2012-01-21 至 2022-09-14",
        evidence_class=EVIDENCE_CONFIRMED,
        evidence_note="每条 0 都是一次有记录的未发生观测；但采样框不系统，作者明确说不应视为所有流域所有火后暴雨的完整记录",
        license="美国政府公有领域（SDC 页面核实）",
        machine_accessible=False,
        access_note="本环境访问 ScienceBase 返回 HTTP 403，未能下载核对文件内容",
        confidence="medium",
        verified_at="2026-12-21",
        verified_via="联网核验元数据；文件内容未核验",
    ),
    NegativeSource(
        source_id="usgs_czu_postfire_field_verified",
        name="USGS CZU/River/Camel/Dolan 火后水文响应清单（野外核实）",
        provider="USGS",
        url="https://data.usgs.gov/datacatalog/data/USGS:62421d7dd34e915b67eae200",
        hazard_types=("debris_flow",),
        observation_basis="野外核实的火后水文响应三分类：a) 无响应 b) 轻微响应 c) 重大响应",
        monitored_extent="4 个火场（37.9179, −120.5090 附近）",
        observation_period="2021-01-28 至 2022-01-15",
        evidence_class=EVIDENCE_CONFIRMED,
        evidence_note="『无响应』就是为降雨阈值评估设计的负类",
        license="美国政府公有领域（SDC 页面核实）",
        machine_accessible=False,
        access_note="本环境访问 ScienceBase 返回 HTTP 403",
        confidence="high",
        verified_at="2026-12-21",
        verified_via="联网核验元数据；文件内容未核验",
    ),
    NegativeSource(
        source_id="usgs_chalk_cliffs_2014",
        name="USGS Chalk Cliffs 2014 泥石流监测数据",
        provider="USGS",
        url="https://data.usgs.gov/datacatalog/data/USGS:5e30a148e4b0a79317d62738",
        hazard_types=("debris_flow",),
        observation_basis="1 分钟雨量、10 Hz 激光水位（**仅在降雨时采集**）、333 Hz 地面振动与基底法向力",
        monitored_extent="0.3 km² 试验流域内三个站点（0.06/0.16/0.24 km²）",
        observation_period="2014 年一个汛期",
        evidence_class=EVIDENCE_CONFIRMED,
        evidence_note="有水位记录而无流量过程的降雨时段即仪器确认的未发生；"
        "但下游雨量计被陡崖遮挡、只作触发用——触发失效就没有水位记录，**无记录≠未发生**",
        license="美国政府公有领域（SDC 页面核实）",
        machine_accessible=False,
        access_note="本环境访问 ScienceBase 返回 HTTP 403",
        confidence="medium",
        verified_at="2026-12-21",
        verified_via="联网核验元数据；文件内容未核验",
    ),
    NegativeSource(
        source_id="usgs_postfire_ofr20161106",
        name="USGS Open-File Report 2016-1106 附表 1：火后泥石流野外核实清单",
        provider="USGS",
        url="https://pubs.usgs.gov/of/2016/1106/ofr20161106_appx-1.xlsx",
        hazard_types=("debris_flow",),
        observation_basis="野外核实的火后水文响应：Response=1 发生泥石流、Response=0 未发生泥石流；"
        "同一场暴雨、同一火场流域段、同一核实流程——正负样本天然同框",
        monitored_extent="火场流域段（汇水面积 0.02–7.9 km²），每行带 UTM 坐标与雨量计距离",
        observation_period="2000-07-16 至 2014-02-28（附表 1 的 StormDate）",
        evidence_class=EVIDENCE_CONFIRMED,
        evidence_note="工作簿自带数据字典写明『0 = no debris flow』；但作者同时提示："
        "0 只表示未发生泥石流，仍可能有含沙量较低的水文响应；且清单时空范围有限",
        license="美国政府作品（公有领域惯例）；**页面未见明确许可声明，措辞未核验**",
        machine_accessible=True,
        access_note="匿名 XLSX 直链；本项目用标准库解析（无 pandas/openpyxl）",
        confidence="medium",
        verified_at="2026-12-21",
        verified_via="联网调研 + 本机下载并解析（1,550 行，Response 0=1,216 / 1=334）",
        limitations=("经纬度由 UTM 换算，不是实测经纬度", "许可措辞未核验"),
        formal_use_allowed=False,
        formal_use_block_reason="附表 1 的许可尚待核实，当前仅用于科研核验。",
    ),
    NegativeSource(
        source_id="usgs_oregon_debris_inventory",
        name="USGS 俄勒冈西部泥石流清单（2020–2022 火后 / 1995–2020 未火）",
        provider="USGS（data.gov）",
        url="https://catalog.data.gov/dataset/inventory-of-debris-flows-in-burned-2020-2022-and-unburned-1995-2020-areas-in-the-western-",
        hazard_types=("debris_flow",),
        observation_basis="只登记泥石流起始位置与推断过程",
        monitored_extent="俄勒冈西部山区",
        observation_period="1995–2022",
        evidence_class=EVIDENCE_NO_RECORD,
        evidence_note="事件清单，没有未发生记录",
        machine_accessible=True,
        confidence="high",
        verified_at="2026-12-21",
        verified_via="联网核验",
    ),
    # ---------------- 滑坡 ----------------
    NegativeSource(
        source_id="designsafe_alabama_inclinometers",
        name="阿拉巴马州 DOT 测斜仪清单（DesignSafe PRJ-5979）",
        provider="Auburn University / DesignSafe",
        url="https://www.designsafe-ci.org/data/browser/public/designsafe.storage.published/PRJ-5979",
        hazard_types=("landslide",),
        observation_basis="测斜仪位移：读数间隔内位移变化 <1 mm 的场次定义为非滑坡事件；"
        "1–5 mm 的模糊场次被作者剔除，只保留『确认的滑坡与非滑坡事件』",
        monitored_extent="19 个场地共 56 支测斜仪（沿阿拉巴马州公路）",
        observation_period="2015–2021",
        evidence_class=EVIDENCE_CONFIRMED,
        evidence_note="**语义要紧**：这些负样本是『已判定不稳定的场地上没有再次位移』，"
        "不是『稳定场地没有发生滑坡』；单测斜仪场地的非触发事件已被作者剔除",
        license="ODC-BY（页面 JSON-LD 核实）",
        machine_accessible=False,
        access_note="文件清单在 JS 应用/需 Tapis 认证之后，未能枚举与下载",
        confidence="medium",
        verified_at="2026-12-21",
        verified_via="联网核验项目页、DOI、许可与论文；文件内容未核验",
    ),
    NegativeSource(
        source_id="gradenbach_eggerberg_dsgsd",
        name="Gradenbach / Eggerberg DSGSD 监测（奥地利克恩顿，BFW）",
        provider="BFW（奥地利联邦森林与自然危害研究中心）",
        url="https://zenodo.org/records/21033259",
        hazard_types=("landslide",),
        observation_basis="15 个钻孔（地下水位/温度）+ 1 个钢丝伸长计；负样本 = 某一天伸长计位移近似为零（**仅时间域**）",
        monitored_extent="Gradenbach 沟谷的单个监测场地（对岸较稳定处只是参考锚，不是被监测的负样本）",
        observation_period="1979-05 至 2024-04（约 45 年；1996–1999 有主要数据缺口）",
        evidence_class=EVIDENCE_CONFIRMED,
        evidence_note="**不是空间型同框**：负样本只存在于时间域（单场地）。伸长计在缺口后被重置为零；缺失值编码 9999；没有事件目录",
        license="CC BY 4.0（Zenodo 记录元数据）",
        machine_accessible=True,
        access_note="匿名 CSV（已核验可下载）",
        confidence="medium",
        verified_at="2026-12-22",
        verified_via="联网调研（阶段 16）",
        limitations=(
            "只能支撑单场地的阈值/预警训练，**不能**支撑易发性训练",
            "接入前必须处理 9999 缺失码与缺口后的零点重置",
        ),
    ),
    NegativeSource(
        source_id="usgs_two_towers_landslide",
        name="USGS Two Towers 滑坡原位监测（加州 Trinity 县）",
        provider="USGS",
        url="https://data.usgs.gov/datacatalog/data/USGS:59767913e4b0ec1a4887871b",
        hazard_types=("landslide",),
        observation_basis="逐小时降雨、地下水位、总应力/有效应力、竖向土体变形与地下位移；停电时段显式记为 NAN（**有缺口掩码**）",
        monitored_extent="Zenia 附近的 Two Towers 滑坡（单场地）",
        observation_period="2014-11-11 至 2017-07-22",
        evidence_class=EVIDENCE_CONFIRMED,
        evidence_note="零位移时段即仪器确认的未发生；单场地、逐小时",
        license="美国政府公有领域（SDC 页面核实）",
        machine_accessible=False,
        access_note="本环境访问 ScienceBase 返回 HTTP 403",
        confidence="medium",
        verified_at="2026-12-21",
        verified_via="联网核验元数据；文件内容未核验",
    ),
    NegativeSource(
        source_id="nasa_glc_catalog",
        name="NASA Global Landslide Catalog（本项目正在使用的事件目录）",
        provider="NASA",
        url="https://catalog.data.gov/dataset/global-landslide-catalog-export-75464",
        hazard_types=("landslide", "debris_flow", "rockfall", "avalanche"),
        observation_basis="只登记发生过的滑坡事件（presence-only）",
        monitored_extent="全球，无监测范围定义",
        observation_period="不定期",
        evidence_class=EVIDENCE_NO_RECORD,
        evidence_note="**本项目正样本就来自这里**；目录里没有记录的区域一律不得当负样本",
        machine_accessible=True,
        confidence="high",
        verified_at="2026-12-21",
        verified_via="本项目已有实现 + 联网核验",
    ),
    # ---------------- 崩塌危岩 ----------------
    NegativeSource(
        source_id="sechilienne_omiv_resif",
        name="Séchilienne 落石：RESIF MT.THE 地震台 + OMIV 事件目录",
        provider="RESIF / OMIV（波形 CC BY 4.0）；目录为第三方 GitHub 副本（Apache-2.0），官方目录记录为 CC BY-NC-SA 3.0",
        url="https://www.fdsn.org/networks/detail/MT/",
        hazard_types=("rockfall",),
        observation_basis="MT.THE 台站 250 Hz 连续波形 + OMIV 事件目录；"
        "负样本 = RESIF availability 显示当天确有记录、且目录当日**任何类型**事件都没有",
        monitored_extent="Séchilienne 滑坡体上的 THE 台（45.0618N, 5.80942E, 874 m）",
        observation_period="波形 2009-05-29 → 2018-07-11；目录 2009-01-13 → 2018-12-31；"
        "availability 覆盖 2009-06-03 → 2018-07-10（约 9.1 年，实际覆盖 88.0%）",
        evidence_class=EVIDENCE_CONFIRMED,
        evidence_note="**唯一核验到同时满足 ≥5 年 + 同系统正负样本 + 已发布缺口掩码的落石来源**；"
        "但目录类型码只有 R（落石）与 Q（微震）含义已核验，S/N/I 未核验——"
        "因此负样本要求当天**任何类型**事件都没有（含未知类型事件的日期一律排除）",
        license="波形 CC BY 4.0（DOI 10.15778/RESIF.MT）；目录许可存在分歧："
        "GitHub 副本 Apache-2.0、官方记录 CC BY-NC-SA 3.0（非商业）——使用前必须确认",
        machine_accessible=True,
        access_note="FDSN dataselect/availability/station 匿名可用；目录经 GitHub raw 匿名下载",
        confidence="medium",
        verified_at="2026-12-22",
        verified_via="联网调研（两轮）+ 本机实际抓取核对",
        limitations=(
            "检出阈值与目录完备性未公开",
            "官方 OMIV 目录站点 ano-omiv.cnrs.fr 本机不可达，未能比对权威目录",
            "目录前 4.5 个月（2009-01 至 2009-05）没有对应波形",
        ),
        formal_use_allowed=False,
        formal_use_block_reason=(
            "正样本依赖的 OMIV 事件目录许可未确认：官方记录（DOI 10.25666/DATAOSU-2018-12-03-02）"
            "为 **CC BY-NC-SA 3.0**（非商业 + 相同方式共享），而本项目使用的是第三方 GitHub 副本"
            "（仓库 LICENSE 为 Apache-2.0）。仓库自身的许可不能把上游数据改授为 Apache-2.0，"
            "两者存在冲突；且官方下载站点本机不可达，无法确认副本来源与授权。"
            "在许可确认之前不得用于正式发布或正式训练"
        ),
    ),
    NegativeSource(
        source_id="ipgp_piton_fournaise_rockfall",
        name="Piton de la Fournaise 落石目录 2007–2017（IPGP Dataverse）",
        provider="IPGP / OVPF",
        url="https://dataverse.ipgp.fr/dataset.xhtml?persistentId=doi:10.18715/IPGP.2023.ljofdfqx",
        hazard_types=("rockfall",),
        observation_basis="10 年连续地震监测（10 个台站，BOR 台自 2007 年连续记录）+ 火山口周围 3 台连续摄像机；"
        "由波形与能量检出、定位并估算体积",
        monitored_extent="Piton de la Fournaise 火山口（Dolomieu），每条事件带经纬度与高程",
        observation_period="2007-01-02 至 2017-12-31",
        evidence_class=EVIDENCE_CONFIRMED,
        evidence_note="**有条件**：作者明确说喷发期地震噪声大、落石信号更易被淹没，"
        "因此喷发期的『零检出日』是检出假象，必须先剔除喷发期；检出算法与最小可检体积未在论文中说明",
        license="Licence Ouverte / Open Licence 2.0（Dataverse API 核实）",
        machine_accessible=True,
        access_note="直链下载，无需登录（本机实测下载成功，39,143 条事件）",
        confidence="medium",
        verified_at="2026-12-21",
        verified_via="联网调研 + 本机下载并统计",
        limitations=("需要喷发期掩码才能把零检出日当负样本；本项目目前没有该掩码",),
    ),
    NegativeSource(
        source_id="brienz_doppler_radar",
        name="Brienz/Brinzauls 多普勒雷达逐日落石计数（ETH Research Collection）",
        provider="ETH Zurich（原始数据由 Geopraevent AG 采集提供）",
        url="https://www.research-collection.ethz.ch/handle/20.500.11850/605062",
        hazard_types=("rockfall",),
        observation_basis="多普勒雷达连续监测 + 触发式光学相机；逐日表给出每天检出的落石事件数，计数为 0 的日子即当天未检出落石",
        monitored_extent="论文原文：监测区约 0.5 km²，最大作用距离约 1 km（20 m 空间分辨率）",
        observation_period="逐日表 2018-01-01 至 2022-12-31（README 写的是至 2022-10，与文件不一致）；"
        "两份文件逐日完全一致的窗口只有 **2018-01-01 至 2021-12-30**，同框样本只取这个窗口",
        evidence_class=EVIDENCE_CONFIRMED,
        evidence_note="论文明确写出『共 439 天未检出任何落石事件』；但未检出≠未发生："
        "雷达只能检出米/秒量级速度的运动，最小可检体积随距离增大，论文也未说明停机时段",
        license="CC BY 4.0（本机核实条目元数据）",
        machine_accessible=True,
        access_note="DSpace 页面 + bitstream 直链，无需登录（本机实测下载成功）",
        confidence="medium",
        verified_at="2026-12-21",
        verified_via="联网调研 + 本机下载核对 + 论文原文核验监测范围",
        limitations=(
            "零检出日共 498 天；其中 16 天逐日表为 0 但空间表有事件（2021-12-31 之后），同框构建时按核验窗口整体排除",
            "逐日表 2022-10-07 重复出现两行且计数不一致",
            "检出算法为 Geopraevent 商业机密，阈值不可审计",
            "单场地、活动性远高于一般边坡，可迁移性有限",
        ),
    ),
    NegativeSource(
        source_id="sechilienne_labelled_windows",
        name="Séchilienne 落石/非落石 60 秒波形样本集（Wang et al. 2026）",
        provider="GFZ / Zenodo",
        url="https://doi.org/10.5281/zenodo.20822190",
        hazard_types=("rockfall",),
        observation_basis="THE 台连续地震记录；9,874 个落石样本与 61,208 个非落石样本（比例约 1:6），"
        "非落石样本从 2013 年全年连续记录中随机抽取",
        monitored_extent="Séchilienne 滑坡体（法国伊泽尔省），单台站 THE",
        observation_period="2013 年全年（样本集）；事件目录 2009–2018",
        evidence_class=EVIDENCE_CONFIRMED,
        evidence_note="严格构造需要『可用性记录显示在录 + 目录该时段无事件』两条件同时成立；"
        "标签通道顺序在 Zenodo 说明与代码 README 之间互相矛盾，类型码 R/S/Q/N/I 未定义",
        license="CC BY 4.0（论文）；Zenodo 记录许可需复核",
        machine_accessible=True,
        access_note="Zenodo 直链（本机复测 API 可达）；完整数组约 27.7 GB",
        confidence="medium",
        verified_at="2026-12-21",
        verified_via="联网调研（子代理下载并核对数组形状）",
        limitations=("样本集 27.7 GB，接入成本高", "事件目录是检出目录，完备性未知", "前 4.5 个月无公开波形"),
    ),
    NegativeSource(
        source_id="aimon_trier_tls",
        name="AImon5.0 Trier 永久 TLS 变化事件集（Heidelberg 3DGeo）",
        provider="3DGeo Research Group, Heidelberg University",
        url="https://github.com/3dgeo-heidelberg/AImon",
        hazard_types=("rockfall",),
        observation_basis="13,106 个变化事件；其中 6 个时间段内重力块体运动事件为 0，"
        "同时段仍有其他类型变化事件（证明处理流程确实覆盖了该范围）",
        monitored_extent="Trier 试验场（UTM 32N 扫描坐标）",
        observation_period="2021-06 至 2021-08 的 50 个时间段（间隔 12–93 小时）",
        evidence_class=EVIDENCE_CONFIRMED,
        evidence_note="零事件时间段是可信的未发生记录；但 `undefined` 类别不等于『确认不是落石』",
        license="MIT",
        machine_accessible=True,
        access_note="GitHub 仓库直接下载",
        confidence="medium",
        verified_at="2026-12-21",
        verified_via="联网调研（子代理下载并解析）",
        limitations=("数据在软件仓库的 test_data 目录，没有 DOI", "事件坐标在局部扫描坐标系", "时间粒度粗，不能排除亚阈值落石"),
    ),
    NegativeSource(
        source_id="fourdgeo_trier_demo",
        name="4DGeo 演示数据：逐小时落石监测结果",
        provider="4DGeo / Zenodo",
        url="https://doi.org/10.5281/zenodo.16153369",
        hazard_types=("rockfall",),
        observation_basis="5 个逐小时条目，其中 4 个的 geoObjects 为空——即在受监测范围内明确发布了空结果",
        monitored_extent="Trier 试验场",
        observation_period="仅 5 小时",
        evidence_class=EVIDENCE_CONFIRMED,
        evidence_note="结构完全对口，但记录只有 5 小时",
        license="CC BY-SA 4.0",
        machine_accessible=True,
        confidence="high",
        verified_at="2026-12-21",
        verified_via="联网调研（子代理下载并解析）",
    ),
    NegativeSource(
        source_id="montserrat_degotalls_tls",
        name="Montserrat Degotalls 重复 TLS 点云与变化检测产品",
        provider="UPC / Dataverse",
        url="https://doi.org/10.34810/data201",
        hazard_types=("rockfall",),
        observation_basis="19 期 TLS 点云；处理日志给出 2,479,626 个量测点位的差值与噪声分类",
        monitored_extent="Degotalls 边坡断面",
        observation_period="2007-05-15 至 2021-01",
        evidence_class=EVIDENCE_CONFIRMED,
        evidence_note="点位级『无变化』是明确的未发生记录；时间上是 13 年 19 期，『无净变化』不等于『期间没有落石』",
        license="CC BY 4.0",
        machine_accessible=True,
        confidence="medium",
        verified_at="2026-12-21",
        verified_via="联网调研（子代理下载并阅读处理日志）",
    ),
    NegativeSource(
        source_id="envidat_das_brienz",
        name="EnviDat Brienz 分布式声波传感（DAS）标注集",
        provider="WSL / EnviDat",
        url="https://www.envidat.ch/#/metadata/distributed-acoustic-sensing-brienz",
        hazard_types=("rockfall",),
        observation_basis="2023-05-16 至 2023-06-30 连续 DAS 记录（2.276 小时间隔、零缺口）；标注集含 1,106 个与边坡失稳无关的信号",
        monitored_extent="沿 Albula 河/州道/铁路约 2 km 的光纤（通道 200–712）——是一维线，不是面",
        observation_period="2023-05-16 至 2023-06-30",
        evidence_class=EVIDENCE_CONFIRMED,
        evidence_note="标注的『非失稳信号』是信号类别，不是区域未发生记录；论文自述雷达真值是**部分标注**，短于 5 秒或低于阈值的事件被过滤",
        license="CC0 1.0",
        machine_accessible=True,
        access_note="S3 前缀可匿名列举与下载",
        confidence="medium",
        verified_at="2026-12-21",
        verified_via="联网调研（子代理下载并核对）",
    ),
    NegativeSource(
        source_id="envidat_graubuenden_rockfall_events",
        name="Graubünden 州落石事件清单（EnviDat）",
        provider="Amt für Wald und Naturgefahren Graubünden（EnviDat）",
        url="https://www.envidat.ch/#/metadata/documented-events-for-regional-rockfall-model-validation",
        hazard_types=("rockfall",),
        observation_basis="从州自然灾害事件清单 StorMe 中抽取的 169 条有记录落石事件",
        monitored_extent="格劳宾登州",
        observation_period="未说明",
        evidence_class=EVIDENCE_NO_RECORD,
        evidence_note="事件清单，没有未发生记录",
        license="CC BY 4.0",
        machine_accessible=True,
        confidence="high",
        verified_at="2026-12-21",
        verified_via="联网核验元数据",
    ),
    # ---------------- 冰湖溃决 ----------------
    NegativeSource(
        source_id="nws_aprfc_glacier_dammed_lakes",
        name="NWS 阿拉斯加—太平洋河流预报中心『冰川堵塞湖』观测",
        provider="NOAA/NWS APRFC",
        url="https://www.weather.gov/source/aprfc/gdlLocs.json",
        hazard_types=("lake_outburst",),
        observation_basis="民用航空巡逻队（CAP）航拍斜视照片、美国林务局照片与下游水文站；"
        "观测记录里直接写明『水位低于…，远未到溃决』之类的结论",
        monitored_extent="按湖给出点位（24 个湖，其中只有 8 个有观测表）",
        observation_period="Snow 湖为 2005–2023 的逐次观测",
        evidence_class=EVIDENCE_CONFIRMED,
        evidence_note="明确写了『未接近溃决』的观测才是负样本；其余逐次水位观测只是时点记录，"
        "不能排除两次观测之间发生过溃决。**不是同框来源**：事件行与零散观测备注并存，"
        "观测间隔中位数 49–68 天、最大 752–1096 天，『间隔 = 未溃决』不成立",
        license="公有领域（NOAA/NWS 免责声明原文：NWS 网页信息属公有领域，可免费用于任何合法用途，"
        "不得声称是自己的、不得暗示官方背书、不得改内容后冒充官方材料）",
        machine_accessible=True,
        access_note="纯 JSON over HTTPS，无需登录；注意路径是 /source/aprfc/，"
        "错误路径会返回 HTTP 200 的 HTML（软 404），接入必须校验 Content-Type",
        confidence="high",
        verified_at="2026-12-21",
        verified_via="联网调研 + 本机实际抓取并逐条阅读",
        limitations=(
            "样本量极小（8 个湖共 84 条观测备注）",
            "卫星对比研究指出 APRFC 事件数可能低估约 30%，正负两侧都未经验证",
        ),
    ),
    NegativeSource(
        source_id="hmaglofdb_removed",
        name="HMAGLOFDB 剔除表（Steiner & Shrestha 2023）",
        provider="ETH / Zenodo",
        url="https://doi.org/10.5281/zenodo.7271187",
        hazard_types=("lake_outburst",),
        observation_basis="对已上报的洪水逐条核验，判定『确定不是冰湖溃决』或『无法确定』",
        monitored_extent="高山区；**单位是被上报的洪水事件，不是湖—时段**",
        observation_period="1833–2022",
        evidence_class=EVIDENCE_CONFIRMED,
        evidence_note="单位与本项目的『湖在某时段未溃决』不同；Certainty 字段区分确定与不可确定",
        license="论文 CC BY 4.0；Zenodo 记录许可未核验",
        machine_accessible=False,
        access_note="本环境访问 zenodo.org 返回 HTTP 403",
        confidence="medium",
        verified_at="2026-12-21",
        verified_via="联网核验论文原文引用；文件内容未核验",
    ),
    NegativeSource(
        source_id="glof_database_v4",
        name="Global GLOF Database V4.2",
        provider="波茨坦大学",
        url="https://zenodo.org/records/7330344",
        hazard_types=("lake_outburst",),
        observation_basis="只登记发生过的冰湖溃决事件",
        monitored_extent="全球，无监测范围定义",
        observation_period="850–2024",
        evidence_class=EVIDENCE_NO_RECORD,
        evidence_note="**本项目正样本就来自这里**；其『未确认』附件属不可判定，不得当负样本",
        license="CC BY 4.0",
        machine_accessible=False,
        access_note="本环境访问 zenodo.org 返回 HTTP 403（项目本地已有 V3.1 副本）",
        confidence="high",
        verified_at="2026-12-21",
        verified_via="本项目已有实现 + 联网核验",
    ),
    NegativeSource(
        source_id="emmer_vilimek_2014_lakes",
        name="Emmer & Vilímek 2014：十座『尚未发生溃决』的冰湖",
        provider="HESS（CC BY 3.0）",
        url="https://hess.copernicus.org/articles/18/3461/2014/",
        hazard_types=("lake_outburst",),
        observation_basis="对比十座已溃决湖与十座未溃决湖的孕灾条件；补充材料标题即『尚未发生溃决的湖』",
        monitored_extent="秘鲁安第斯若干冰湖（具名）",
        observation_period="未说明监测区间",
        evidence_class=EVIDENCE_NO_RECORD,
        evidence_note="没有给出监测范围与观测时段，按口径只能算『无记录』",
        license="CC BY 3.0",
        machine_accessible=True,
        confidence="high",
        verified_at="2026-12-21",
        verified_via="联网核验论文",
    ),
    NegativeSource(
        source_id="glacial_lake_observatory_outlines",
        name="Glacial Lake Observatory 多时相湖面边界（尼泊尔及跨境）",
        provider="ESSD / Zenodo",
        url="https://doi.org/10.5281/zenodo.17802333",
        hazard_types=("lake_outburst",),
        observation_basis="逐年 Sentinel-1 / Sentinel-2 湖面边界，**没有溃决属性**",
        monitored_extent="尼泊尔及跨境地区",
        observation_period="2017–2024",
        evidence_class=EVIDENCE_UNDETERMINABLE,
        evidence_note="只能做派生负样本（左连接事件库），且结果只能表述为『无溃决记录』",
        license="未核验",
        machine_accessible=False,
        access_note="本环境访问 zenodo.org 返回 HTTP 403",
        confidence="high",
        verified_at="2026-12-21",
        verified_via="联网核验",
    ),
)


def sources_for(hazard_type: str) -> list[NegativeSource]:
    return [source for source in NEGATIVE_SOURCES if source.covers(hazard_type)]


def source_by_id(source_id: str) -> NegativeSource | None:
    for source in NEGATIVE_SOURCES:
        if source.source_id == source_id:
            return source
    return None


def _parse_time(value) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _extent_is_concrete(extent) -> bool:
    if not isinstance(extent, dict):
        return False
    kind = str(extent.get("kind") or "")
    if kind not in EXTENT_KINDS:
        return False
    if kind == "point_radius":
        return all(isinstance(extent.get(key), (int, float)) for key in ("latitude", "longitude", "radius_km"))
    if kind == "bbox":
        values = []
        for key in ("west", "south", "east", "north"):
            value = extent.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                return False
            values.append(value)
        return values[0] < values[2] and values[1] < values[3]
    if kind == "polygon":
        points = extent.get("points")
        return isinstance(points, list) and len(points) >= 3
    if kind == "station_basin":
        return bool(extent.get("station_id")) and isinstance(extent.get("area_km2"), (int, float))
    if kind == "observation_region":
        # 区域级观测（如 SLF 达沃斯观测区）：给区域标识与面积；面积是否近似由调用方如实标注
        return bool(extent.get("region_id")) and isinstance(extent.get("area_km2"), (int, float))
    return False


def admit_negative(sample: dict) -> dict:
    """逐条判定一个候选负样本能否进入集合。

    返回 `{"admitted": bool, "reasons": [...]}`；`reasons` 非空即拒绝，且每条都是具体原因。
    """
    reasons: list[str] = []
    if not isinstance(sample, dict):
        return {"admitted": False, "reasons": ["样本不是对象"]}

    source_id = str(sample.get("source_id") or "")
    source = source_by_id(source_id)
    if source is None:
        reasons.append(f"来源 '{source_id}' 不在已核验的候选来源注册表里")
    hazard = str(sample.get("hazard_type") or "")
    if source is not None and not source.covers(hazard):
        reasons.append(f"来源 '{source_id}' 不覆盖灾种 '{hazard}'")

    declared = sample.get("evidence_class")
    declared_class = str(declared if declared not in (None, "") else (source.evidence_class if source else ""))
    if declared_class == EVIDENCE_NO_RECORD:
        reasons.append("证据类型是 no_record_only：目录里没有记录不等于确认未发生，禁止作为负样本")
    elif declared_class == EVIDENCE_UNDETERMINABLE:
        reasons.append("证据类型是 undeterminable：观测不足以排除事件，不能作为负样本")
    elif declared_class != EVIDENCE_CONFIRMED:
        reasons.append(f"证据类型 '{declared_class}' 不是 confirmed_non_event")
    if source is not None and source.evidence_class != EVIDENCE_CONFIRMED:
        reasons.append(f"来源 '{source_id}' 的证据类型是 {source.evidence_class}，该来源不产出负样本")

    start, end = _parse_time(sample.get("time_start")), _parse_time(sample.get("time_end"))
    if start is None or end is None:
        reasons.append("缺少可解析的观测时段（time_start/time_end）")
    elif end <= start:
        reasons.append("观测时段不成立：time_end 必须晚于 time_start")

    if not _extent_is_concrete(sample.get("spatial_extent")):
        reasons.append("空间范围不可核验：需要 kind ∈ point_radius/bbox/polygon/station_basin/observation_region 且带具体数值")

    if not str(sample.get("observation_basis") or "").strip():
        reasons.append("缺少观测依据（observation_basis）")
    if not str(sample.get("observation_record_ref") or "").strip():
        reasons.append("缺少观测记录引用（observation_record_ref）：无法回到原始记录核验")

    confidence = str(sample.get("confidence") or "").lower()
    if confidence not in ADMISSIBLE_CONFIDENCE:
        reasons.append(f"可信度 '{confidence}' 不足（只接受 {ADMISSIBLE_CONFIDENCE}）")

    # 阶段 14 起，负样本必须自带"单位口径"三要素，供正负样本单位一致性检查使用。
    # 这三个字段在**任何新样本进入数据集之前**就已声明为必填——旧样本必须重新接入。
    if not str(sample.get("sample_unit") or "").strip():
        reasons.append("缺少样本单位（sample_unit）：正负样本单位一致性检查需要它")
    if not str(sample.get("observation_system") or "").strip():
        reasons.append("缺少观测系统（observation_system）：正负样本必须来自同一观测条件")
    granularity = str(sample.get("time_window_granularity") or "").strip()
    if granularity not in TIME_WINDOW_GRANULARITIES:
        reasons.append(f"时间窗口粒度 '{granularity}' 不在允许集合 {TIME_WINDOW_GRANULARITIES} 内")

    return {"admitted": not reasons, "reasons": reasons}


def build_negative_samples(hazard_type: str, candidates=()) -> dict:
    """判定一批候选负样本：通过的进集合，被拒的保留原因。"""
    admitted: list[dict] = []
    rejected: list[dict] = []
    for candidate in candidates or ():
        verdict = admit_negative(candidate)
        if verdict["admitted"]:
            admitted.append(dict(candidate))
        else:
            rejected.append({"sample": candidate, "reasons": verdict["reasons"]})
    return {
        "hazard_type": str(hazard_type),
        "admitted": admitted,
        "rejected": rejected,
        "admitted_count": len(admitted),
        "rejected_count": len(rejected),
    }


def _negative_dir() -> Path:
    return Path((os.environ.get("AEGIS_VALIDATION_DATA_DIR") or "data/validation").strip())


def negative_sample_path(hazard_type: str) -> Path:
    return _negative_dir() / f"{hazard_type}_negative_samples.json"


def load_negative_samples(hazard_type: str) -> dict:
    """读取已落盘的负样本；**读取时重新逐条校验**，改坏的样本进不来。"""
    path = negative_sample_path(hazard_type)
    if not path.exists():
        return {"hazard_type": hazard_type, "admitted": [], "rejected": [], "admitted_count": 0, "rejected_count": 0, "loaded": False}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {
            "hazard_type": hazard_type,
            "admitted": [],
            "rejected": [{"sample": None, "reasons": [f"负样本文件不可读：{type(exc).__name__}"]}],
            "admitted_count": 0,
            "rejected_count": 1,
            "loaded": False,
        }
    candidates = payload.get("samples") if isinstance(payload, dict) else payload
    result = build_negative_samples(hazard_type, candidates if isinstance(candidates, list) else [])
    result["loaded"] = True
    return result


def negative_availability(hazard_type: str) -> dict:
    """该灾种的负样本可用性摘要（给验证数据集与准入评估用）。"""
    candidates = sources_for(hazard_type)
    loaded = load_negative_samples(hazard_type)
    admitted = loaded["admitted_count"]
    confirmed_sources = [s for s in candidates if s.evidence_class == EVIDENCE_CONFIRMED]
    accessible = [s for s in confirmed_sources if s.machine_accessible]

    if admitted > 0:
        reason = f"已有 {admitted} 条通过校验的确认未发生样本"
    elif not candidates:
        reason = "没有登记任何经核验的负样本来源；目录中『没有记录』不等于确认未发生，本模块不构造负样本"
    elif not confirmed_sources:
        reason = "已研究的候选来源都不是 confirmed_non_event（无记录或不可判定），不得作为负样本；目录中『没有记录』不等于确认未发生"
    elif not accessible:
        reason = "存在 confirmed_non_event 来源，但当前没有可机读取用的通道，未接入任何样本"
    else:
        reason = "有可用的 confirmed_non_event 来源，但尚未接入任何样本"

    return {
        "negatives_available": admitted > 0,
        "admitted_negative_samples": admitted,
        "candidate_source_count": len(candidates),
        "confirmed_non_event_source_count": len(confirmed_sources),
        "machine_accessible_confirmed_source_count": len(accessible),
        "reason": reason,
        "sources": [
            {
                "source_id": s.source_id,
                "name": s.name,
                "provider": s.provider,
                "url": s.url,
                "evidence_class": s.evidence_class,
                "machine_accessible": s.machine_accessible,
                "confidence": s.confidence,
                "formal_use_allowed": s.formal_use_allowed,
                "formal_use_block_reason": s.formal_use_block_reason,
            }
            for s in candidates
        ],
    }


def source_table() -> list[dict]:
    """全部候选来源的可读表（调研留档用）。"""
    return [asdict(source) for source in NEGATIVE_SOURCES]


def probe_source_access(url: str, *, timeout: float = 20.0, opener=None) -> dict:
    """实测某个来源在本环境是否**可达**（只探可达性，不抓取/不落盘数据）。

    调研结论里的"可机读"是**文档层面**的判断；这一函数给出**本机层面**的事实：
    能不能连上、返回什么类型。两者不一致时以本函数为准。
    """
    import urllib.error
    import urllib.request

    open_url = opener or urllib.request.urlopen
    request = urllib.request.Request(str(url), headers={"User-Agent": "aegis-negative-sample-probe/1.0"})
    try:
        with open_url(request, timeout=timeout) as response:
            content_type = ""
            try:
                content_type = response.headers.get("Content-Type", "")
            except AttributeError:
                content_type = ""
            status = getattr(response, "status", None) or getattr(response, "code", None)
            return {"url": str(url), "reachable": True, "status": status, "content_type": content_type, "note": ""}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return {
            "url": str(url),
            "reachable": False,
            "status": None,
            "content_type": "",
            "note": f"{type(exc).__name__}: {exc}",
        }


__all__ = [
    "ADMISSIBLE_CONFIDENCE",
    "EVIDENCE_CLASSES",
    "EVIDENCE_CONFIRMED",
    "EVIDENCE_NO_RECORD",
    "EVIDENCE_UNDETERMINABLE",
    "EXTENT_KINDS",
    "NEGATIVE_SOURCES",
    "TIME_WINDOW_GRANULARITIES",
    "NegativeSource",
    "admit_negative",
    "build_negative_samples",
    "load_negative_samples",
    "negative_availability",
    "negative_sample_path",
    "probe_source_access",
    "source_by_id",
    "source_table",
    "sources_for",
    "unit_consistency",
]


def _unit_of(sample: dict) -> dict:
    extent = sample.get("spatial_extent") or {}
    return {
        "sample_unit": str(sample.get("sample_unit") or "").strip(),
        "time_window_granularity": str(sample.get("time_window_granularity") or "").strip(),
        "observation_system": str(sample.get("observation_system") or "").strip(),
        "spatial_extent_kind": str(extent.get("kind") or sample.get("spatial_extent_kind") or "").strip(),
    }


def unit_consistency(positive_samples, negatives) -> dict:
    """正负样本单位一致性检查（阶段 14 预先声明）。

    要求四件事同时成立，否则"负样本"与"正样本"说的不是同一件事：
      1. 样本单位一致（sample_unit）；
      2. 时间窗口粒度一致（time_window_granularity）；
      3. 观测系统一致（observation_system）——同框意味着同一套观测条件；
      4. 空间范围表达一致（spatial_extent.kind）。
    """
    keys = ("sample_unit", "time_window_granularity", "observation_system", "spatial_extent_kind")
    positive_units = [_unit_of(sample) for sample in positive_samples or []]
    negative_units = [_unit_of(sample) for sample in negatives or []]

    def _values(items, key):
        return sorted({item[key] for item in items if item[key]})

    positive = {key: _values(positive_units, key) for key in keys}
    negative = {key: _values(negative_units, key) for key in keys}
    result = {
        "positive_count": len(positive_units),
        "negative_count": len(negative_units),
        "positive": positive,
        "negative": negative,
    }
    mismatches = []
    for key, label in (
        ("sample_unit", "样本单位"),
        ("time_window_granularity", "时间窗口粒度"),
        ("observation_system", "观测系统"),
        ("spatial_extent_kind", "空间范围表达"),
    ):
        if positive[key] != negative[key]:
            mismatches.append(f"{label}不一致：正样本 {positive[key]} vs 负样本 {negative[key]}")
    result["consistent"] = not mismatches
    result["mismatches"] = mismatches
    return result
