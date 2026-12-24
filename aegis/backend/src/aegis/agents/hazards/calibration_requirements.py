"""定量方法的**标定条件审查**（阶段 13）。

【它回答什么】
  `calibration_registry` 回答"这个方法现在能不能用"；本模块回答"要让它能用，
  到底缺什么、从哪儿能真的拿到"：

    · 模型原理与适用范围；
    · 所需输入数据；
    · 必需标定参数（逐个列名，附单位与文献/默认值出处）；
    · 参数的**真实获取渠道**（野外试验 / 室内试验 / 公开数据库 / 软件默认）；
    · 本项目当前缺什么（只算项目已接的真实数据源，不假设未来会有）；
    · 是否存在公开验证数据集；
    · 软件可得性与许可。

【红线】
1. 只登记**核验过**的渠道与数据集（带 URL）；没核验到的写 `unverified`，
   不凭印象填参数值、不编造"公开数据集"。
2. 本模块**不改变**任何方法的标定/验证状态——状态只在 `calibration_registry` 里，
   且只能由真实标定与独立验证结果更新。
3. 「可行」判断只针对"没有野外/室内试验数据时能否合法标定"，不为了凑齐五类灾害而硬选模型。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ParameterRequirement:
    """一个必需标定参数。"""

    name: str
    unit: str = ""
    acquisition: str = ""  # 真实获取渠道（试验/数据库/文献）
    source_url: str = ""  # 渠道出处；没核验到就留空
    verifiable: bool = False  # 该渠道是否已核验

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "unit": self.unit,
            "acquisition": self.acquisition,
            "source_url": self.source_url,
            "verifiable": self.verifiable,
        }


@dataclass(frozen=True)
class CalibrationRequirement:
    """一个候选方法的标定条件档案。"""

    method_id: str
    hazard_type: str
    principle: str
    applicability: str
    required_inputs: tuple[str, ...]
    parameters: tuple[ParameterRequirement, ...]
    project_gaps: tuple[str, ...]  # 本项目当前缺什么
    public_validation_dataset: str  # 有/无 + 出处；没有核验到就写 "unverified"
    software_availability: str
    feasible_without_field_data: bool
    feasibility_note: str
    #: 相对可行度名次（1 = 最接近可落地）。**不是**"可以标定"的许可。
    feasibility_rank: int = 99
    #: 在只有公开数据时，本项目**能诚实交付**的东西（如"情景包络""相对易发性"）。
    achievable_product: str = ""
    sources: tuple[str, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict:
        return {
            "method_id": self.method_id,
            "hazard_type": self.hazard_type,
            "principle": self.principle,
            "applicability": self.applicability,
            "required_inputs": list(self.required_inputs),
            "parameters": [item.as_dict() for item in self.parameters],
            "project_gaps": list(self.project_gaps),
            "public_validation_dataset": self.public_validation_dataset,
            "software_availability": self.software_availability,
            "feasible_without_field_data": self.feasible_without_field_data,
            "feasibility_note": self.feasibility_note,
            "feasibility_rank": self.feasibility_rank,
            "achievable_product": self.achievable_product,
            "sources": list(self.sources),
        }


#: method_id → 标定条件档案。
#:
#: 调研时点 2026-12-21（联网核验，逐条带 URL）。**核验不到的一律在文字里明说**，
#: 不写成确定结论（例如 FLO-2D 手册的 α/β 表未核验、RAMMS::ROCKFALL 的 M_E 单位在各来源间不一致）。
#:
#: 十个方法 `feasible_without_field_data` 全部为 False：没有任何一个能在没有野外/室内试验数据
#: 的前提下被**合法标定**。`feasibility_rank` 只表示"哪条路离可落地最近"，不是许可。
REQUIREMENTS: dict[str, CalibrationRequirement] = {
    "trigrs": CalibrationRequirement(
        method_id="trigrs",
        hazard_type="landslide",
        principle="一维瞬态降雨入渗解析解（Iverson 2000；非饱和情形 Srivastava & Yeh 1991）"
        "耦合逐格无限边坡安全系数，输出安全系数时序与不稳定格点",
        applicability="浅层、降雨触发的滑坡；滑面近似平面且远浅于坡长。不模拟运动与堆积。",
        required_inputs=(
            "DEM（高程栅格）",
            "坡度栅格",
            "土层分区栅格",
            "最大土层/坡积层厚度",
            "初始地下水位埋深",
            "初始稳定入渗率",
            "分时段降雨强度序列",
            "分区岩土与水力参数",
        ),
        parameters=(
            ParameterRequirement(
                name="有效黏聚力 c′",
                unit="Pa",
                acquisition="室内直剪/三轴试验；野外原位剪切。公开数据无法反推",
                source_url="https://www.mdpi.com/2073-4441/14/4/524",
                verifiable=True,
            ),
            ParameterRequirement(
                name="有效内摩擦角 φ′",
                unit="°",
                acquisition="室内试验；无试验时可按土壤质地类别取值（HESS 2021 做法）",
                source_url="https://hess.copernicus.org/articles/25/5937/2021",
                verifiable=True,
            ),
            ParameterRequirement(
                name="土体容重 γs",
                unit="N/m³",
                acquisition="由 SoilGrids/OpenLandMap 容重（约 250 m）按土层厚度加权换算",
                source_url="https://pmc.ncbi.nlm.nih.gov/articles/PMC5313206/",
                verifiable=True,
            ),
            ParameterRequirement(
                name="饱和渗透系数 Ksat",
                unit="m/s",
                acquisition="变水头渗透试验；无试验时只能取文献值（不同土类差 1–2 个量级）",
                source_url="https://www.mdpi.com/2073-4441/14/4/524",
                verifiable=True,
            ),
            ParameterRequirement(
                name="水力扩散系数 D0",
                unit="m²/s",
                acquisition="经验取 D0 ≈ 100×Ksat（文献范围 10–500×Ksat）",
                source_url="https://www.mdpi.com/2073-4441/14/4/524",
                verifiable=True,
            ),
            ParameterRequirement(
                name="θsat / θres / van Genuchten α",
                unit="— / 1/m",
                acquisition="土壤传递函数（ROSETTA）+ SoilGrids 质地与容重；全球土壤水力数据集可直接取",
                source_url="https://doi.pangaea.de/10.1594/PANGAEA.870605",
                verifiable=True,
            ),
            ParameterRequirement(
                name="土层厚度",
                unit="m",
                acquisition="没有公开直接观测；只能用坡度/高程代理模型或常数假设（USGS REGOLITH 为官方配套）",
                source_url="https://code.usgs.gov/ghsc/lhp/soil_depth",
                verifiable=True,
            ),
            ParameterRequirement(
                name="初始地下水位埋深",
                unit="m",
                acquisition="最难观测；通常按土层厚度的一定比例设定边界情景",
                source_url="",
                verifiable=False,
            ),
        ),
        project_gaps=(
            "没有钻孔与土工试验：c′、φ′、γ、Ksat 全部不可得",
            "土层厚度与初始地下水位不可观测，只能假设",
            "ERA5/Open-Meteo 降雨对短历时局地极端有系统性低估（多项区域研究证实），"
            "用它标定的触发阈值会系统性偏低",
        ),
        public_validation_dataset="无正式基准。经典验证为 Liao et al. 2011（Macon County, NC，2004 飓风 Ivan），"
        "用的是 6 m LiDAR DEM + USGS STATSGO 土壤 + 雷达/雨量计降雨 + 野外滑坡编目，不是可机读的模型基准。",
        software_availability="免费开源（USGS 模型目录标 CC0），Fortran 源码 + Windows/Linux/macOS 二进制，"
        "有 MPI 并行版；文档 USGS OFR 2008-1159。",
        feasible_without_field_data=False,
        feasibility_note="能跑，但只能产出『相对易发性/相对时序』；不能给出可标定的绝对安全系数。"
        "强度参数无公开来源，降雨强迫还被 ERA5 系统性低估。",
        feasibility_rank=4,
        achievable_product="参数区间声明 + 敏感性分析下的相对易发性排序；不得发布绝对安全系数。",
        sources=(
            "https://code.usgs.gov/usgs/landslides-trigrs",
            "https://data.usgs.gov/modelcatalog/model/dc8785f6-588d-4e97-ac8d-7ee9753c860b",
            "https://pubs.usgs.gov/of/2008/1159",
            "https://pubs.usgs.gov/publication/70036213",
            "https://www.mdpi.com/2073-4441/18/15/1783/htm",
        ),
    ),
    "infinite_slope": CalibrationRequirement(
        method_id="infinite_slope",
        hazard_type="landslide",
        principle="平面滑面安全系数闭式解：FS = [c′ + (γ·z·cos²β − u)·tanφ′] / [γ·z·sinβ·cosβ]",
        applicability="滑面平行于坡面且深度远小于坡长；违反时误差可达约 50%。不模拟入渗，需外部给水位项。",
        required_inputs=("坡度 β", "滑面深度 z", "c′", "φ′", "γ（含饱和）", "γw", "地下水位高度或饱和比 m"),
        parameters=(
            ParameterRequirement(
                name="有效黏聚力 c′",
                unit="Pa",
                acquisition="室内试验，或对已发生滑坡做反分析（里斯本区域研究反分析了 81 处浅层滑坡）",
                source_url="https://www.sciencedirect.com/science/article/pii/S0341816225000906",
                verifiable=True,
            ),
            ParameterRequirement(
                name="有效内摩擦角 φ′",
                unit="°",
                acquisition="室内试验，或按 USDA 土壤质地类别取值；FS 对 φ′ 极敏感",
                source_url="https://hess.copernicus.org/articles/25/5937/2021",
                verifiable=True,
            ),
            ParameterRequirement(
                name="容重 γ",
                unit="kN/m³",
                acquisition="由 SoilGrids/OpenLandMap 容重换算",
                source_url="https://pmc.ncbi.nlm.nih.gov/articles/PMC5313206/",
                verifiable=True,
            ),
            ParameterRequirement(
                name="滑面深度 z",
                unit="m",
                acquisition="无公开观测；常与 c′ 合并为 c/z 反算（如 SHALSTAB 回算 C/z = 2 kPa/m）",
                source_url="https://www.mdpi.com/2072-4292/5/5/2219",
                verifiable=True,
            ),
            ParameterRequirement(
                name="孔压项 u / 饱和比 m",
                unit="Pa / —",
                acquisition="外部水文模型（TOPOG、Green-Ampt）、InSAR，或干/饱和两种边界情景",
                source_url="",
                verifiable=False,
            ),
            ParameterRequirement(
                name="根系黏聚力 Cr",
                unit="kPa",
                acquisition="由土地覆盖/郁闭度赋值（文献 5–22 kPa）",
                source_url="https://hess.copernicus.org/articles/25/5937/2021",
                verifiable=True,
            ),
        ),
        project_gaps=(
            "c′、φ′、γ、z、m 全部未实测；模型是这些参数的函数，参数不可测即无法定量",
            "没有入渗模块，水位项只能外部给或假设",
            "30 m SRTM 的分辨率对该模型是合适的（HESS 2021 刻意用 25 m），这是它唯一贴合本项目数据的地方",
        ),
        public_validation_dataset="无正式基准；只有 USGS 滑坡运动/堆积数据集（CC0，DOI 10.5066/P9QUPO2P）"
        "与 DesignSafe PRJ-3343 经验运动数据集可作旁证，它们验证的是运动距离关系，不是安全系数。",
        software_availability="可自行实现；开源实现有 GIS-TISSA、SPRIn-SL（QGIS）、R geotech 包。",
        feasible_without_field_data=False,
        feasibility_note="最容易跑、最难辩护：整个模型是测不到的参数的函数。诚实表述只能是"
        "『给定假设下的相对易发性』并附敏感性分析。",
        feasibility_rank=3,
        achievable_product="声明参数区间与敏感性分析的相对易发性排序。",
        sources=(
            "https://rdrr.io/cran/geotech/man/slopeStability.html",
            "https://dx.doi.org/10.1016/j.gsf.2020.09.008",
            "https://www.sciencedirect.com/science/article/pii/S1364815222002870/pdf",
            "https://www.sciencebase.gov/catalog/item/65202f23d34e44db0e2e43d8",
            "https://www.designsafe-ci.org/data/browser/public/designsafe.storage.published/PRJ-3343",
        ),
    ),
    "rocfall": CalibrationRequirement(
        method_id="rocfall",
        hazard_type="rockfall",
        principle="2D/3D 落石轨迹模拟：质点法（Lump Mass）或刚体法（Rigid Body），每个输入都可带统计分布",
        applicability="沿落线方向的坡面剖面模拟；块体偏离落线一般不超过约 5%，故 2D 剖面可用。",
        required_inputs=(
            "坡面剖面（2D x–y）",
            "分段坡面材料参数",
            "块体质量/密度/形状",
            "释放点位置与初速度",
            "碎裂参数（仅质点法）",
        ),
        parameters=(
            ParameterRequirement(
                name="法向恢复系数 Rn",
                unit="—",
                acquisition="野外落石试验、反分析或 Rocscience 参考表；Wyllie 2014 指出它近乎与材料无关"
                "（近法向冲击约 0.2，擦射可达 2.5），按材料查表本身物理依据不足",
                source_url="https://www.sciencedirect.com/science/article/abs/pii/S1365160913001640?via%3Dihub",
                verifiable=True,
            ),
            ParameterRequirement(
                name="切向恢复系数 Rt",
                unit="—",
                acquisition="野外试验/反分析；参考表（硬铺面 0.87–0.92、基岩 0.83–0.87 等）",
                source_url="https://www.rocscience.com/help/rocfall/documentation/slope/materials/reference-tables/rocscience-coefficient-of-restitution-table-in-rocfall",
                verifiable=True,
            ),
            ParameterRequirement(
                name="动摩擦 / 滚动摩擦",
                unit="—",
                acquisition="野外试验或反分析；半尺度与中尺度试验有公开数据",
                source_url="https://nhess.copernicus.org/articles/9/1981/2009/nhess-9-1981-2009.pdf",
                verifiable=True,
            ),
            ParameterRequirement(
                name="坡面粗糙度",
                unit="°（表面角标准差）",
                acquisition="由高分辨率 DSM 量测；常取 ±1°",
                source_url="https://pmc.ncbi.nlm.nih.gov/articles/PMC11261587/",
                verifiable=True,
            ),
            ParameterRequirement(
                name="块体体积/形状",
                unit="m³",
                acquisition="岩体结构面测绘或岩体质量分级（RMR/GSI/RMi）",
                source_url="",
                verifiable=False,
            ),
        ),
        project_gaps=(
            "30 m SRTM 远不足以解析控制弹跳的台阶与粗糙度；DSM 分辨率是落石模拟的一阶控制因素",
            "没有块体几何与结构面测绘，也没有可反分析的落石堆积",
            "公开事件目录一般不含逐事件的块石堆积几何",
        ),
        public_validation_dataset="无社区基准。可用的公开事件数据：USGS Whitney Portal 2020（CC0，含 RockyFor3D 输入）、"
        "Riou-Bourdoux 受控抛掷实验（Zenodo，CC BY 4.0）、Mel de la Niva 模型互比。",
        software_availability="商业闭源：RocFall2 约 1,149 美元/年、RocFall3 约 3,799 美元/年（15 天试用）。",
        feasible_without_field_data=False,
        feasibility_note="不可行：只能拿文献表值在 30 m 剖面上跑，产物不具备定量意义。",
        feasibility_rank=8,
        achievable_product="无（在本项目现有数据下不应产出落石定量结果）。",
        sources=(
            "https://www.rocscience.com/help/rocfall/documentation/project-settings/general-settings/analysis-method",
            "https://www.rocscience.com/plans-pricing/price-list",
            "https://www.sciencebase.gov/catalog/item/60f5b06cd34e40d2c47bab04",
            "https://zenodo.org/record/5512399",
            "https://www.mdpi.com/2076-3263/13/7/200",
            "https://www.mdpi.com/2076-3263/13/2/57",
        ),
    ),
    "ramms_rockfall": CalibrationRequirement(
        method_id="ramms_rockfall",
        hazard_type="rockfall",
        principle="三维落石模拟：用接触力学（非光滑接触动力学）替代单纯的恢复系数，"
        "显式解析软土中的刻痕（scarring）与滚动/滑动/弹跳全部运动模式",
        applicability="需要高分辨率 DEM 与真实块体几何的坡面落石模拟。",
        required_inputs=("DEM（手册建议 5 m 或更细）", "释放区（点/线/面）", "块体多面体几何", "地表硬度与粗糙度"),
        parameters=(
            ParameterRequirement(
                name="土壤力学强度 M_E",
                unit="来源间不一致（kN·m⁻² 与 MPa 两种写法并存，未能核验）",
                acquisition="全尺寸单块落石仪器化实验（Caviezel / Ringenbach 等）；无公开获取途径",
                source_url="https://onepetro.org/ARMAUSRMS/proceedings/ARMA19/All-ARMA19/ARMA-2019-0223/124677",
                verifiable=True,
            ),
            ParameterRequirement(
                name="刻痕阻力系数 C_d",
                unit="—",
                acquisition="同上；可由最大贯入深度、刻痕长度与块体特征长度近似反推",
                source_url="https://ramms.ch/?p=3294",
                verifiable=True,
            ),
            ParameterRequirement(
                name="块体形状",
                unit="m³（软件上限 100 m³）",
                acquisition="点云 → 凸包（RockBuilder）或野外实测块体",
                source_url="https://www.mdpi.com/2076-3263/13/7/200",
                verifiable=True,
            ),
        ),
        project_gaps=(
            "M_E 与 C_d 只能来自全尺寸仪器化实验，项目没有",
            "手册建议 DEM ≤5 m，SRTM 30 m 差一个量级以上",
            "块体形状需要点云或野外量测",
        ),
        public_validation_dataset="没有公开的 RAMMS::ROCKFALL 验证数据发布；标定数据集只以论文形式存在。",
        software_availability="商业闭源、仅 Windows：约 5,450 瑞士法郎/模块/2 年，2 周演示版，学生许可免费。",
        feasible_without_field_data=False,
        feasibility_note="不可行：它相对恢复系数模型的优势恰恰在土壤刻痕物理，而那两个参数正是拿不到的。"
        "用文献地形类别默认值硬跑，等于给出一个物理细节丰富但物理无约束的结果。",
        feasibility_rank=9,
        achievable_product="无。",
        sources=(
            "https://ramms.ch/ramms-rockfall/",
            "https://ramms.ch/licenses",
            "https://nhess.copernicus.org/articles/19/1105/2019",
            "https://www.researchgate.net/publication/362239394_Full-scale_experiments_to_examine_the_role_of_deadwood_in_rockfall_dynamics_in_forests",
        ),
    ),
    "ramms_debris": CalibrationRequirement(
        method_id="ramms_debris",
        hazard_type="debris_flow",
        principle="深度平均浅流方程 + Voellmy 摩擦模型（S = μ·ρ·g·cosφ·H + ρ·g·U²/ξ），"
        "低速近停止时库仑项主导、高速时湍流项主导",
        applicability="沟道泥石流与坡面泥石流/浅层滑坡的运动与堆积范围模拟；不模拟侵蚀（除非开侵蚀模块）。",
        required_inputs=("DEM", "释放体（面+厚度）或入流过程线（≤10 点）", "摩擦参数 μ、ξ", "流体密度等常数"),
        parameters=(
            ParameterRequirement(
                name="库仑摩擦系数 μ",
                unit="—",
                acquisition="对已发生事件做反分析（需实测堆积范围与流速）；文献综述表 μ 常见 0.1–0.2，"
                "整体跨度 <0.001–0.7，与规模无显著相关",
                source_url="https://www.frontiersin.org/articles/10.3389/feart.2020.605061",
                verifiable=True,
            ),
            ParameterRequirement(
                name="湍流摩擦系数 ξ",
                unit="m/s²",
                acquisition="同上；文献常见 200–500，跨度 10–2000",
                source_url="https://www.frontiersin.org/articles/10.3389/feart.2020.605061",
                verifiable=True,
            ),
            ParameterRequirement(
                name="释放体积 / 入流过程线",
                unit="m³ / m³·s⁻¹",
                acquisition="物源区实测面积与厚度、实测过程线，或体积—洪峰经验关系",
                source_url="https://ramms.ch/ramms-debrisflow/hydrograph-block-release/",
                verifiable=True,
            ),
            ParameterRequirement(
                name="黏聚力 N0（内聚项）",
                unit="Pa",
                acquisition="雪槽实验与 Illgraben 全尺寸实验；泥石流建议 0–2000 Pa",
                source_url="https://www.ramms.cn/nd.jsp?id=49",
                verifiable=True,
            ),
        ),
        project_gaps=(
            "30 m DEM 低于结果稳定所需分辨率（公开研究显示 30 m 与 5 m 的堆积差异明显）",
            "释放体积是运动距离的主导因素，项目没有物源调查或实测过程线",
            "公开目录通常不含可用来标定 μ 的堆积范围图与前锋流速",
        ),
        public_validation_dataset="有可用公开数据：USGS Montecito 2018（CC0，明确为检验泥石流运动模型而发布）、"
        "蒋家沟 1961–2024 事件数据集、汶川震后泥石流数据集、NHESS 2015 盲模拟对比。",
        software_availability="商业闭源、仅 Windows；约 5,450 瑞士法郎/模块/2 年。开源替代：r.avaflow、PyDebFlow。",
        feasible_without_field_data=False,
        feasibility_note="模型本身好驱动（两个摩擦参数 + DEM + 体积），但三项硬伤：DEM 分辨率、体积未知、"
        "没有场地事件可标定 μ。只能做方法层面的公开基准演练。",
        feasibility_rank=6,
        achievable_product="在 Montecito 等公开数据上做方法标定/基准演练；场地层面只能给"
        "文献 μ/ξ 区间 + 体积敏感性包络的筛查级结果。",
        sources=(
            "https://ramms.ch/ramms-debrisflow/",
            "https://link.springer.com/article/10.1038/s41598-025-20303-3",
            "https://www.usgs.gov/data/debris-flow-inundation-and-damage-data-9-january-2018-montecito-debris-flow-event",
            "https://essd.copernicus.org/articles/17/7331/2025",
            "https://doi.org/10.5281/zenodo.6891244",
            "https://nhess.copernicus.org/articles/15/735/2015/nhess-15-735-2015.pdf",
        ),
    ),
    "flo2d": CalibrationRequirement(
        method_id="flo2d",
        hazard_type="debris_flow",
        principle="方形网格上的二维体积守恒洪水演进 + O'Brien 二次流变模型"
        "（Sf = τy/(γm·h) + K·η·v/(8·γm·h²) + n²v²/h^(4/3)），单相、无侵蚀模块",
        applicability="泥石流/洪水演进与堆积；泥石流模块需要付费 Pro 版。",
        required_inputs=("方形网格 DEM（常见 2–10 m）", "入流过程线（常由清水过程线 × 放大系数）", "7 个流变参数"),
        parameters=(
            ParameterRequirement(
                name="屈服应力系数 α/β（τy = α·e^(β·Cv)）",
                unit="—",
                acquisition="室内流变试验、Wang Yuyi 经验关系或历史事件反算；"
                "手册默认表在授权文档内，未能核验，且各来源对 α₁/β₁ 归属不一致",
                source_url="",
                verifiable=False,
            ),
            ParameterRequirement(
                name="黏度系数 α/β（η = α·e^(β·Cv)）",
                unit="—",
                acquisition="同上",
                source_url="",
                verifiable=False,
            ),
            ParameterRequirement(
                name="曼宁糙率 n",
                unit="s/m^(1/3)",
                acquisition="水力手册 + 土地覆盖赋值——这是 WorldCover 真正能诚实用上的参数",
                source_url="https://jms.imde.ac.cn/en/article/doi/10.1007/s11629-013-2511-1?viewType=HTML",
                verifiable=True,
            ),
            ParameterRequirement(
                name="层流阻力系数 K",
                unit="—",
                acquisition="手册指导与文献值（泥石流常见 2,270–2,500）",
                source_url="",
                verifiable=False,
            ),
            ParameterRequirement(
                name="体积含沙量 Cv",
                unit="—",
                acquisition="现场取样测混合容重，或按泥石流类型假设",
                source_url="",
                verifiable=False,
            ),
        ),
        project_gaps=(
            "7 个流变参数没有一个能从公开数据获得；α/β 关系是样品相关的",
            "免费 Basic 版根本不能算泥石流，Pro 为报价制年度订阅",
            "同样缺 DEM 分辨率、入流过程线与可标定事件",
        ),
        public_validation_dataset="与泥石流运动模型共用公开数据集（Montecito、蒋家沟、汶川）；"
        "2024 年尾矿流互比发现最佳流变参数在模型之间不可迁移。",
        software_availability="Basic 免费但只覆盖清水演进；泥石流/泥流需付费 Pro（年度订阅、报价制）。",
        feasible_without_field_data=False,
        feasibility_note="比 RAMMS 泥石流更差：参数更多、核心模块付费、α/β 无样品即无依据。",
        feasibility_rank=7,
        achievable_product="无（泥石流模块既无许可也无参数来源）。",
        sources=(
            "https://flo-2d.com/flo-2d-pro",
            "https://nhess.copernicus.org/articles/15/735/2015/nhess-15-735-2015.pdf",
            "https://agris.fao.org/search/en/providers/122535/records/65de20810f3e94b9e5cadac6",
        ),
    ),
    "ramms_avalanche": CalibrationRequirement(
        method_id="ramms_avalanche",
        hazard_type="avalanche",
        principle="深度平均浅流求解 + Voellmy(–Salm) 摩擦模型；μ 控制停止与运动距离，ξ 控制流速。"
        "由 SLF 真实尺度雪崩试验场（Vallée de la Sionne）标定",
        applicability="雪崩运动、流深、速度与堆积范围；不适用于小型雪崩（模型会『饿死』，开发者自认是临时修补）。",
        required_inputs=("DEM", "释放区多边形", "释放厚度 d0", "摩擦参数（可由重现期+体积自动生成 MuXi）", "森林图层"),
        parameters=(
            ParameterRequirement(
                name="库仑摩擦 μ",
                unit="—",
                acquisition="瑞士指南表（内嵌于 RAMMS）与事件回算；极端事件回算值约 0.155，"
                "静态值 0.40–0.55，森林 +0.05",
                source_url="https://www.cambridge.org/core/product/FD86839E93E5545E012FC970C3A63635/core-reader",
                verifiable=True,
            ),
            ParameterRequirement(
                name="湍流摩擦 ξ",
                unit="m/s²",
                acquisition="同上；极端事件约 3000，静态 500–700，森林中常降到约 400",
                source_url="https://www.cambridge.org/core/product/B208D1D3E788511860DD2EBC5EA5DC0/core-reader",
                verifiable=True,
            ),
            ParameterRequirement(
                name="释放厚度 d0",
                unit="m",
                acquisition="野外雪层剖面（新雪深度、密度、风漂移）；瑞士指南按释放区平均坡度给断裂深度",
                source_url="",
                verifiable=False,
            ),
            ParameterRequirement(
                name="重现期与体积等级（自动 MuXi 的全局参数）",
                unit="年 / m³",
                acquisition="需要该雪崩路径的历史雪崩编目做频率—规模分析",
                source_url="",
                verifiable=False,
            ),
        ),
        project_gaps=(
            "雪深、密度与风漂移分布是释放体积的主导不确定度，SRTM/Sentinel-2/WorldCover/ERA5 都给不了",
            "自动 MuXi 需要重现期与体积等级，即需要该路径的历史雪崩编目",
            "手册预期网格 <5 m；30 m SRTM 无法解析雪崩路径地形",
            "公开雪崩目录一般缺堆积范围与流速",
        ),
        public_validation_dataset="AvaFrameData（Zenodo，含多个真实事件）与 AvaFrame 基准/验证套件"
        "（理想地形 + 6 个真实案例）是最接近公开基准的东西，但它们是为 AvaFrame 打包的，不是 RAMMS；"
        "Vallée de la Sionne 未见公开下载。",
        software_availability="RAMMS 商业闭源（仅 Windows，约 5,450 瑞士法郎/模块/2 年）；"
        "开源替代 AvaFrame/com1DFA（EUPL，Python/Cython，re-implement SamosAT 密流核）。",
        feasible_without_field_data=False,
        feasibility_note="RAMMS 唯一提供『无野外数据也能自洽运行』路径的模块（自动 MuXi + DEM 自动释放区划分），"
        "但仍缺 ≤5–10 m DEM、释放体积与重现期。可做方法/基准演练，不能做场地雪崩危险图。",
        feasibility_rank=5,
        achievable_product="在 AvaFrame 上做方法与基准演练；场地层面只能给假设情景。",
        sources=(
            "https://ramms.ch/?p=980/",
            "https://ramms.ch/licenses",
            "https://zenodo.org/records/20701552",
            "https://docs.avaframe.org/en/v0.4.1/testing.html",
            "https://gmd.copernicus.org/articles/16/7013/2023/",
        ),
    ),
    "samosat": CalibrationRequirement(
        method_id="samosat",
        hazard_type="avalanche",
        principle="三层模型：密流层（200–300 kg/m³，二维浅流，SPH 数值）、过渡层、"
        "粉雪层（1–10 kg/m³，全三维两相流）",
        applicability="奥地利 WLV 的作业级雪崩危险图编制；自 1999 年起在奥地利与冰岛使用。",
        required_inputs=("DEM", "人工划分的释放子区（多边形+平均雪深+平均密度）", "雪盖参数化 h0 与 h", "卷吸区"),
        parameters=(
            ParameterRequirement(
                name="库仑摩擦 μ / 湍流阻力 ξ / 卷吸能量 e_b",
                unit="— / m/s² / J·kg⁻¹",
                acquisition="开发者对 20–22 个参考雪崩标定，参数固化在软件参考设置里；"
                "公开文献给出 e_b 约 1e3–1e4 J/kg、μ 默认 0.155",
                source_url="https://www.cambridge.org/core/product/B59564D5512A04F6F050D1A39E4D8BD6",
                verifiable=True,
            ),
            ParameterRequirement(
                name="释放子区平均雪深与密度",
                unit="m / kg·m⁻³",
                acquisition="人工划区 + 野外雪层观测；无公开替代",
                source_url="https://www.cambridge.org/core/product/ADCAEA89B5CFBF1FD256296E8452790E",
                verifiable=True,
            ),
            ParameterRequirement(
                name="雪盖参数 h0、h、z_ref",
                unit="m / 1 / m",
                acquisition="雪线观测（站点-specific）",
                source_url="https://nhess.copernicus.org/articles/16/2325/2016/nhess-16-2325-2016.pdf",
                verifiable=True,
            ),
        ),
        project_gaps=(
            "软件本身没有公开许可、下载页或正式申请渠道（未核验到第三方可获得性）",
            "释放区必须人工划分并给平均雪深/密度",
            "参数来自开发者的参考雪崩，新场地无公开获取途径",
        ),
        public_validation_dataset="无公开 SamosAT 基准；参考雪崩只以论文形式存在。"
        "AvaFrame 的基准套件只覆盖密流核（com1DFA 是 SamosAT 密流核的重实现）。",
        software_availability="未公开销售、非开源，实际上是申请制（联系 WLV 或 AVL List）；"
        "第三方能否获得未能核验。",
        feasible_without_field_data=False,
        feasibility_note="十个里最不可行：软件都拿不到。把它当 AvaFrame `com1DFAOrig` 的参照模型，而不是要跑的工具。",
        feasibility_rank=10,
        achievable_product="无。",
        sources=(
            "https://www.researchgate.net/publication/286497193_Avalanche_simulation_with_SAMOS-AT",
            "https://nhess.copernicus.org/articles/16/2325/2016/nhess-16-2325-2016.pdf",
            "https://mearsandwilbur.com/more_topics.html",
            "https://gmd.copernicus.org/articles/16/7013/2023/",
        ),
    ),
    "basement": CalibrationRequirement(
        method_id="basement",
        hazard_type="lake_outburst",
        principle="非结构网格上的二维深度平均浅水方程（BASEMD/BASEHPC），"
        "溃决不是独立模块，而是干初值或溃口过程线边界的浅水计算；另有 BASEbreach 溃决出流工具",
        applicability="溃决洪水/泥石流演进与下游河谷传播；可加泥沙输移。",
        required_inputs=("网格（由 DEM 经 BASEmesh 生成）", "分区糙率", "边界条件与入流过程线", "初始水深"),
        parameters=(
            ParameterRequirement(
                name="糙率（Strickler kst 或 Manning n）",
                unit="m^(1/3)/s 或 s/m^(1/3)",
                acquisition="水力手册 + 土地覆盖赋值（WorldCover 在这里真的好用）；"
                "示例值：河床 34、砾石岸 24、漫滩 14",
                source_url="https://people.ee.ethz.ch/~basement/baseweb/download/documentation/doc_BASEMENT.html",
                verifiable=True,
            ),
            ParameterRequirement(
                name="溃口参数（底宽、形成时间等）",
                unit="m / h",
                acquisition="BASEbreach 模型或经验溃决回归（Froehlich、MacDonald、Von Thun & Gillette 等）；"
                "冰碛坝的溃口参数先验基本不可测",
                source_url="https://basement.ethz.ch/download/tools/basebreach.html",
                verifiable=True,
            ),
            ParameterRequirement(
                name="入流过程线 Q(t)",
                unit="m³/s",
                acquisition="实测或溃决模型出流",
                source_url="",
                verifiable=False,
            ),
            ParameterRequirement(
                name="初始库水位 / 库容—水位关系",
                unit="m",
                acquisition="测深、成湖前 DEM，或由光学影像湖面面积换算（面积→库容关系本次未核验到具体公式）",
                source_url="",
                verifiable=False,
            ),
        ),
        project_gaps=(
            "没有冰湖测深与库容—水位曲线；Sentinel-2 只能给面积不能给水深",
            "溃口参数是任何溃坝研究中最不确定的输入，冰碛坝尤其无法先验测定",
            "30 m SRTM 对河谷尺度洪水演进偏粗，河道过流能力会被低估",
            "场地没有可验证的历史事件",
        ),
        public_validation_dataset="Malpasset 溃坝是经典浅水基准（原始 CADAM 数据未见单一官方下载，"
        "在求解器案例包里再分发：Zenodo 14915444、Zenodo 23163486）；BASEMENT 自带案例库（含溃坝与 Malpasset）；"
        "波茨坦 GLOF 数据库 V4.2 含 4000+ 事件的洪峰流量，可作量级核对。",
        software_availability="免费下载使用（含商用），但闭源、ETH Zurich 专有 EULA：不可再分发、不可修改、"
        "结果须保留 ETH 署名；Windows 与 Linux，支持 GPU。",
        feasible_without_field_data=False,
        feasibility_note="动态模型里最可行的之一：免费、二维几何直接来自 DEM（不依赖实测断面）、糙率可由土地覆盖诚实赋值。"
        "但库容、溃口参数与场地验证事件都缺，只能做情景/参数研究。",
        feasibility_rank=2,
        achievable_product="溃决情景包络（溃口宽度与形成时间做敏感性扫描）+ Malpasset 基准验证；"
        "不得当作场地级已验证危险图。",
        sources=(
            "https://basement.ethz.ch",
            "https://basement.ethz.ch/about/eula/v4-1-0.html",
            "https://github.com/zlbigchief/BASEMENTcases",
            "https://zenodo.org/records/14915444",
            "https://zenodo.org/records/23163486",
            "https://zenodo.org/records/7330344",
        ),
    ),
    "hec_ras": CalibrationRequirement(
        method_id="hec_ras",
        hazard_type="lake_outburst",
        principle="USACE 的 1D/2D 及耦合浅水演进系统，内置溃坝/溃堤模块",
        applicability="溃口洪水与下游河道演进；2D 模式可直接用 DEM 地形，1D 需要断面。",
        required_inputs=("地形（2D 用 DEM，1D 用断面）", "溃口数据（必填）", "分区曼宁糙率", "边界与初始条件"),
        parameters=(
            ParameterRequirement(
                name="溃口最终底宽",
                unit="m",
                acquisition="经验回归（Froehlich 等）、联邦机构范围或公开溃决案例库；"
                "注意文献公式给的是平均宽度，HEC-RAS 要的是底宽",
                source_url="https://www.hec.usace.army.mil/confluence/rasdocs/ras1dtechref/latest/performing-a-dam-break-study-with-hec-ras/estimating-dam-breach-parameters/estimating-breach-parameters",
                verifiable=True,
            ),
            ParameterRequirement(
                name="溃口形成时间",
                unit="h",
                acquisition="同上；USACE 自述它与底宽是『最具推测性也最敏感』的输入，必须做敏感性试验",
                source_url="https://www.hec.usace.army.mil/confluence/rasdocs/rasum/6.7_beta5/performing-a-1d-unsteady-flow-analysis/performing-a-dam-or-levee-breach-analysis-with-hec-ras/user-enter-breach-data",
                verifiable=True,
            ),
            ParameterRequirement(
                name="溃口边坡与堰流系数",
                unit="H:1V / —",
                acquisition="联邦机构范围（土石坝边坡 0–1.0 H:1V；堰流系数常见 2.6）",
                source_url="https://www.hec.usace.army.mil/confluence/rasdocs/ras1dtechref/latest/performing-a-dam-break-study-with-hec-ras/estimating-dam-breach-parameters/estimating-breach-parameters",
                verifiable=True,
            ),
            ParameterRequirement(
                name="曼宁糙率 n",
                unit="s/m^(1/3)",
                acquisition="水力手册 + 土地覆盖（WorldCover 可用）",
                source_url="",
                verifiable=False,
            ),
            ParameterRequirement(
                name="库容—水位关系",
                unit="m",
                acquisition="测深或成湖前 DEM",
                source_url="",
                verifiable=False,
            ),
        ),
        project_gaps=(
            "溃口参数在坝体材料与施工资料缺失时不可先验确定，回归公式自身跨度可达数倍",
            "1D 需要实测断面（本项目没有，只能由 30 m DEM 反推，质量差）；2D 可绕开但仍受 DEM 分辨率限制",
            "库容—水位曲线缺",
            "场地没有可验证事件",
        ),
        public_validation_dataset="公开验证最成熟：RD-51（二维基准）、RD-52（验证与确认）、TD-39（溃坝应用）；"
        "示例工程包（含 Bald Eagle Creek 溃坝教学工程）；真实事件模型有 Kelly Barnes、Midland、Malpasset；"
        "公开溃决案例库有 Froehlich 2026（125 例，Zenodo）与 Hood 2018（108 例）。",
        software_availability="免费、公有领域，USACE 发布；Windows 10/11 64 位；"
        "注意 USACE 明确不为非 USACE 用户提供技术支持。",
        feasible_without_field_data=False,
        feasibility_note="十个里最接近『能落地』，但落地的也只是情景包络：免费、二维不依赖断面、"
        "公开验证体系最成熟、糙率可由土地覆盖诚实赋值。溃口参数不可先验，产物必须表述为"
        "『假定溃决情景 X/Y/Z 下的淹没范围』。",
        feasibility_rank=1,
        achievable_product="溃决情景淹没包络 + Malpasset/Kelly Barnes 求解器基准验证 + 溃口参数敏感性扫描。",
        sources=(
            "https://www.hec.usace.army.mil/software/hec-ras/download.aspx",
            "http://www.hec.usace.army.mil/software/hec-ras/documentation/RD-51_Benchmarking_2D.pdf",
            "http://www.hec.usace.army.mil/software/hec-ras/documentation/RD-52_HEC-RAS%20Verification%20and%20Validation.pdf",
            "http://www.hec.usace.army.mil/publications/TrainingDocuments/TD-39.pdf",
            "https://zenodo.org/records/21753817",
            "https://onlinelibrary.wiley.com/doi/10.1111/1752-1688.12703",
            "https://usace-rmc.github.io/RMC-Software-Documentation/docs/desktop-applications/lifesim/validation-studies/v1.0/kelly-barnes/",
        ),
    ),
}


def requirement_for(method_id: str) -> CalibrationRequirement | None:
    return REQUIREMENTS.get(str(method_id or ""))


def calibration_review(hazard_type: str) -> dict:
    """逐灾种给出候选方法的标定条件审查（与注册表同源，不改注册表状态）。"""
    from aegis.agents.hazards.risk_agent.calibration_registry import METHODS

    methods = METHODS.get(str(hazard_type or ""), ())
    entries = []
    for method in methods:
        requirement = requirement_for(method.method_id)
        entries.append(
            {
                "method_id": method.method_id,
                "name": method.name,
                "calibration_status": method.calibration_status,
                "validation_status": method.validation_status,
                "requirement": requirement.as_dict() if requirement else None,
                "reviewed": requirement is not None,
            }
        )
    return {
        "hazard_type": str(hazard_type or ""),
        "methods": entries,
        "reviewed_count": sum(1 for item in entries if item["reviewed"]),
        "note": "本审查不改变任何方法的标定/验证状态；状态只由真实标定与独立验证结果更新。",
    }


def feasibility_ranking() -> list[dict]:
    """按相对可行度名次排一遍（1 = 最接近可落地）。

    名次只回答"哪条路最接近能落地"，**不表示**任何方法已可标定：
    `feasible_without_field_data` 目前十个方法全部为 False。
    """
    rows = [
        {
            "method_id": requirement.method_id,
            "hazard_type": requirement.hazard_type,
            "feasibility_rank": requirement.feasibility_rank,
            "feasible_without_field_data": requirement.feasible_without_field_data,
            "achievable_product": requirement.achievable_product,
            "feasibility_note": requirement.feasibility_note,
        }
        for requirement in REQUIREMENTS.values()
    ]
    rows.sort(key=lambda row: (row["feasibility_rank"], row["hazard_type"], row["method_id"]))
    return rows


__all__ = [
    "CalibrationRequirement",
    "ParameterRequirement",
    "REQUIREMENTS",
    "calibration_review",
    "feasibility_ranking",
    "requirement_for",
]
