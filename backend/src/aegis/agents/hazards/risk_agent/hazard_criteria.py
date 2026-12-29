"""分灾种评价条件库（证据化定性研判的判据来源）。

【为什么要有这个文件】
  旧实现 `qualitative.py` 用 R1–R5 **固定加分 + 自拟阈值**（案例数×0.2、规模 +0.2、
  触发 +0.15…）算出一个分数再切 low/medium/high。那套权重与阈值没有任何专业出处，
  已按要求取消。取而代之的是**分灾种的形成条件清单**：逐条判断
  "该条件在当前区域是否得到证据支持"，用条件本身说话，不用加权分数。

【判据从哪来（每条都标注来源）】
  - 形成机理与因子体系：`hazard_data_registry.py` 的观测字段与机理描述，
    其规范依据是 DZ/T 0438—2023《地质灾害风险调查评价规范(1:50000)》（转引）；
  - 冰雪雪崩：沈丹祎等，2026《雪崩形成机制及危险性评价方法综述》，
    地球科学 51(4):1513-1528（坡度 30°~45°、海拔、坡向等为文献候选指标）；
  - 冰湖溃决：DZ/T 0438—2023 6.3.8.2（冰碛坝溃决机理）与 GLOF DB 字段
    （湖容/坝高/水位比/冰崩入湖/渗漏）。

【三态判据（关键：不把"没数据"当"没问题"）】
  - `supported`  ：有真实证据支持该条件存在；
  - `not_supported`：有真实数据且证据不支持该条件；
  - `unknown`    ：缺少可判定的真实数据 —— **不得**因此判为"低风险"。

【红线】
  1. 没有专业阈值的量，只记录原始值，不擅自判"是否危险"（标 `unknown` 并说明缺阈值依据）；
  2. 阈值只采用有出处的（如雪崩坡度带引自综述），并在 `criterion_basis` 写明；
  3. 本文件不产出风险等级，只产出"条件证据"；等级由 `qualitative.py` 按条件组合判定。
"""

from __future__ import annotations

from typing import Any, TypedDict


class RainCriterion(TypedDict):
    name: str
    citation: str
    doi: str
    expression: str
    valid_duration_h: tuple[float, float]
    limitations: list[str]


class SlopeCriterion(TypedDict):
    citation: str
    doi: str
    limits: str


class SlopeBands(SlopeCriterion):
    landslide_lower_deg: float
    rockfall_lower_deg: float


class CriticalSlope(SlopeCriterion):
    critical_slope_deg: float


#: 判定状态三态。
SUPPORTED = "supported"
NOT_SUPPORTED = "not_supported"
UNKNOWN = "unknown"

#: 条件角色：decisive=决定性（决定可否给出等级）；supporting=支持性（增强/减弱证据强度）。
ROLE_DECISIVE = "decisive"
ROLE_SUPPORTING = "supporting"


def _condition(key: str, label: str, role: str, status: str, evidence: str, basis: str) -> dict:
    return {
        "key": key,
        "label": label,
        "role": role,
        "status": status,
        "evidence": evidence,
        "criterion_basis": basis,
    }


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _env_factor(environment: dict, key: str) -> float | None:
    """从当前环境探测结果里取某个真实因子值（无则 None）。"""
    factors = (environment or {}).get("factors") or {}
    return _num(factors.get(key))


def _user_field(user_provided: dict | None, key: str) -> float | None:
    """取用户在研究内容里给出的数值（没有就 None；不做任何推断）。"""
    fields = (user_provided or {}).get("fields") or {}
    return _num(fields.get(key))


def _user_mark(user_provided: dict | None) -> str:
    """用户数据的来源标记——模拟数据必须明示，不得当真实观测引用。"""
    if not user_provided or not user_provided.get("provided"):
        return ""
    if user_provided.get("is_simulated"):
        return "（用户提供，用户明示为模拟/构造数据，不得当真实观测）"
    return "（用户提供，未经平台核验）"


def _user_history_condition(hazard_type: str, user_provided: dict | None) -> dict | None:
    """用户提供的历史记录：只作历史背景，不能作为当前发生的证据。"""
    counts = (user_provided or {}).get("historical_counts") or {}
    if not counts:
        return None
    mark = _user_mark(user_provided)
    count = counts.get(hazard_type)
    if count:
        return _condition(
            "user_history",
            "用户提供的历史记录",
            ROLE_SUPPORTING,
            SUPPORTED,
            f"用户记录该区域历史上有 {count} 处/次同类事件{mark}；这是历史背景，不能作为当前发生的证据",
            "用户原文",
        )
    return _condition(
        "user_history",
        "用户提供的历史记录",
        ROLE_SUPPORTING,
        UNKNOWN,
        f"用户未提供该灾种的历史记录{mark}；没有记录不等于没有风险",
        "用户原文",
    )


def _user_caine_condition(label: str, role: str, user_provided: dict | None) -> dict | None:
    """用用户提供的降雨事件逐条对照 Caine(1980) 下限包络（只支持、不否定）。"""
    events = (user_provided or {}).get("rainfall_events") or []
    if not events:
        return None
    mark = _user_mark(user_provided)
    low, high = CAINE_1980["valid_duration_h"]
    basis = f"{CAINE_1980['citation']} doi:{CAINE_1980['doi']}；{CAINE_1980['expression']}"
    evaluations: list[str] = []
    supported = False
    for event in events:
        duration = float(event.get("duration_h") or 0)
        total = float(event.get("sum_mm") or 0)
        if duration <= 0:
            continue
        intensity = total / duration
        if not (low <= duration <= high):
            evaluations.append(f"{event.get('label')}：历时 {duration:.0f}h 超出判据有效区间，不适用")
            continue
        threshold = 14.82 * duration**-0.39
        hit = intensity >= threshold
        supported = supported or hit
        evaluations.append(f"{event.get('label')}：平均雨强 {intensity:.2f} mm/h {'≥' if hit else '<'} Caine 下限 {threshold:.2f} mm/h")
    detail = "；".join(evaluations)
    if supported:
        return _condition(
            "rainfall_now",
            label,
            role,
            SUPPORTED,
            f"{detail}{mark}（文献候选判据，非本地阈值；超过阈值≠必然发生）",
            basis,
        )
    return _condition(
        "rainfall_now",
        label,
        role,
        UNKNOWN,
        f"{detail}{mark}；低于包络不足以否定触发条件（还取决于前期降雨/物源/沟道条件），故保持未知",
        basis,
    )


def _historical_trigger(historical: dict, trigger: str) -> tuple[int, int]:
    """历史案例中某触发因素出现的次数 / 案例总数。"""
    profile = (historical or {}).get("trigger_profile") or {}
    total = int((historical or {}).get("case_count") or 0)
    return int(profile.get(trigger) or 0), total


def _has_historical(historical: dict) -> tuple[str, str]:
    """本地史实印证。

    【阶段 18】只有**空间口径**的案例才算本区史实：
      · spatial   → 研究区内的案例，可以印证；
      · text      → 文本匹配（目录区域字段多为省级），不能确认是本区；
      · none      → 未指定区域，用的是全国目录；
      · unresolved/unspecified → 区域口径缺失或无法定位。
    后三种一律 unknown——不把"全国/省级/口径不明"的案例说成"该区域有历史案例"。
    """
    total = int((historical or {}).get("case_count") or 0)
    if total <= 0:
        return UNKNOWN, "该区域历史目录无同类案例，无法用本地史实印证"
    scope = (historical or {}).get("region_scope") or {}
    mode = str(scope.get("mode") or "unspecified")
    span = (historical or {}).get("time_span") or {}
    years = f"（{span.get('earliest_year')}–{span.get('latest_year')}）"
    if mode == "spatial":
        return SUPPORTED, f"研究区内有 {total} 条同类历史案例{years}"
    if mode == "text":
        return UNKNOWN, (f"按文本匹配到 {total} 条同类历史案例{years}，但目录区域字段多为省级，无法确认是本区史实，不作为本地印证")
    if mode == "unresolved":
        return UNKNOWN, "研究区域无法定位，没有可用的本地史实"
    return UNKNOWN, (f"未提供区域口径（当前按{'全国目录' if mode == 'none' else '口径不明'}统计到 {total} 条{years}），不能视为本区史实")


def _env_text(environment: dict, key: str) -> str | None:
    """分类/文本型因子的取值。

    数值读取器 `_num` 会把字符串一律变成 None，导致 `aspect` / `glacier_activity` /
    `ice_avalanche_into_lake` 这类因子永远读不到值、永远 unknown——连"读到了什么"
    都没写进证据里。
    """
    value = ((environment or {}).get("factors") or {}).get(key)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


#: "有读数但没有可核验判据"的统一依据说明（与 professional.py 的定量准入口径一致：
#: DZ/T 0449—2023 的本地化阈值表未获取，因子权重为 MOCK，均不能当判据用）。
_NO_CRITERION_BASIS = (
    "项目未取得可核验的本地阈值/判据（见 risk_agent/professional.py：定量方法 method_unavailable、DZ/T 0449—2023 本地化阈值表未获取）"
)


def _no_criterion(key: str, label: str, role: str, value_text: str, basis: str = "") -> dict:
    """有观测值但**没有可核验阈值/判据** → 一律 unknown。

    这是本文件红线 #1 的实现：有数据 ≠ 条件成立。把"读到了坡度 5°"判成
    "高陡斜坡条件成立"、把"读到了 0 mm/h"判成"降雨触发成立"，都会把证据不足
    伪装成结论；缺判据时只能如实记录读数并标 unknown。
    """
    return _condition(
        key,
        label,
        role,
        UNKNOWN,
        f"{value_text}；没有可核验的专业阈值/判据依据，不能判定该条件是否成立",
        basis or _NO_CRITERION_BASIS,
    )


# ============================================================
# 已核验的文献候选判据（阶段 4）
# ============================================================
# 【统一原则：只支持、不否定】
#   下面两条都是"下限包络 / 统计最优阈值"，**不是充分必要条件**：
#     · Caine (1980) 是全球**下限**包络——低于它"不太可能"，但它区域依赖、
#       不含前期土壤含水，不能用来否定本地触发条件；
#     · NHESS (2023) 是区分有/无雪崩日的**统计最优**阈值——低于它仍有假阴性，
#       且存在持续弱层时所需新雪更少。
#   因此本模块只在"达到阈值"时判 supported，低于阈值一律 unknown（绝不判 not_supported），
#   与"证据不足不得转成低风险"一致。正式风险等级仍由 professional 层保留 undetermined。

#: 浅层滑坡/泥石流的降雨强度—历时下限包络。
CAINE_1980: RainCriterion = {
    "name": "Caine (1980) 降雨强度—历时下限包络",
    "citation": (
        "Caine, N. (1980). The Rainfall Intensity–Duration Control of Shallow Landslides "
        "and Debris Flows. Geografiska Annaler: Series A, Physical Geography, 62(1-2), 23-27."
    ),
    "doi": "10.1080/04353676.1980.11879996",
    "expression": "I = 14.82 · D^-0.39（I: mm/h，D: h）",
    "valid_duration_h": (1.0 / 6.0, 240.0),  # 10 分钟 ~ 10 天（作者自述的最佳定义区间）
    "limitations": [
        "全球下限包络（73 个事件），非本地阈值；区域与场地依赖性强",
        "不含前期土壤含水/入渗条件",
        "超过阈值≠必然发生；低于阈值≠不会发生",
        "本项目降雨为模型近期回算，不是雨量计实测",
    ],
}

#: 自然干雪雪崩日的 24h 新雪统计最优阈值。
NHESS_2023_NEW_SNOW: dict[str, Any] = {
    "name": "NHESS (2023) 自然干雪雪崩日 24h 新雪阈值",
    "citation": (
        "Prediction of natural dry-snow avalanche activity using physics-based snowpack simulations. "
        "Natural Hazards and Earth System Sciences, 23, 3445 (2023)."
    ),
    "url": "https://nhess.copernicus.org/articles/23/3445/2023",
    "range_cm": (9.0, 17.0),
    "median_cm": 12.0,
    "limitations": [
        "统计最优阈值，不是官方危险等级规则（EAWS 用稳定性/频率/规模矩阵，不按新雪深度单独定级）",
        "区域差异明显（论文指出 inner-alpine 与其他区域阈值不同）",
        "存在持续弱层时所需新雪更少",
        "本项目新雪来自模型回算，不是实测",
    ],
}

#: 冰碛坝溃决概率的**定性**指标（无数值阈值，故本模块仍只能给 unknown）。
HUGGEL_2004 = {
    "name": "Huggel et al. (2004) 冰碛坝溃决概率定性指标",
    "citation": (
        "Huggel, C., Haeberli, W., Kääb, A., Bieri, D., & Richardson, S. (2004). "
        "An assessment procedure for glacial hazards in the Swiss Alps. "
        "Canadian Geotechnical Journal, 41(6), 1068-1083."
    ),
    "doi": "10.1139/t04-053",
    "indicators": "坝体类型、freeboard/坝高比、坝宽/坝高比、冰崩/落石入湖涌浪、极端气象事件",
    "limitations": ["指标为定性分级（low/medium/high），未给出可直接套用的数值阈值"],
}


def _rainfall_event(environment: dict) -> dict | None:
    """从环境探测结果取"最长连续降雨段"的历时与雨量（Caine 阈值的两项输入）。

    只用 `environment.precipitation.continuous_rain`（live_precipitation 按整点窗口算出的
    最长连续有雨段）；没有就不给——不自己从逐小时序列重算，避免两处口径不一致。
    """
    precip = (environment or {}).get("precipitation") or {}
    run = precip.get("continuous_rain")
    if not isinstance(run, dict):
        return None
    hours = _num(run.get("hours"))
    total = _num(run.get("sum_mm"))
    if hours is None or total is None or hours <= 0:
        return None
    return {
        "duration_h": float(hours),
        "rainfall_mm": float(total),
        "intensity_mm_h": float(total) / float(hours),
        "data_kind": precip.get("data_kind"),
        "is_observation": precip.get("is_observation"),
    }


def _caine_rainfall_condition(label: str, role: str, environment: dict, user_provided: dict | None = None) -> dict:
    """当前降雨触发：Caine (1980) 下限包络；**只支持、不否定**。"""
    reading = _env_factor(environment, "rainfall_mm_h")
    reading_text = f"当前雨强读数 {reading:g} mm/h" if reading is not None else "缺少当前降雨读数"
    basis = f"{CAINE_1980['citation']} doi:{CAINE_1980['doi']}；{CAINE_1980['expression']}"

    event = _rainfall_event(environment)
    # 用户在研究内容里给了降雨数据 → **按用户数据研判**（来源标记随证据给出）；
    # 平台实时探测与用户数据不一致时，两者都写进证据，不悄悄挑一个。
    user_condition = _user_caine_condition(label, role, user_provided)
    if user_condition is not None:
        if event is not None:
            user_condition["evidence"] += (
                f"；平台实时探测到的最长连续降雨段为 {event['duration_h']:.1f}h/{event['rainfall_mm']:.1f} mm"
                f"（平均 {event['intensity_mm_h']:.2f} mm/h），与用户提供的数据不一致——"
                "本条按用户提供的数据研判，冲突已如实记录"
            )
            user_condition["platform_conflict"] = True
        return user_condition
    if event is None:
        return _no_criterion("rainfall_now", label, role, reading_text, basis)

    duration = event["duration_h"]
    low, high = CAINE_1980["valid_duration_h"]
    if not (low <= duration <= high):
        return _condition(
            "rainfall_now",
            label,
            role,
            UNKNOWN,
            f"{reading_text}；连续降雨段 {duration:.1f}h 超出 Caine(1980) 的有效区间"
            f"（{low * 60:.0f} 分钟–{high / 24:.0f} 天），该判据不适用",
            basis,
        )

    intensity = event["intensity_mm_h"]
    threshold = 14.82 * duration**-0.39
    if intensity >= threshold:
        return _condition(
            "rainfall_now",
            label,
            role,
            SUPPORTED,
            f"连续降雨 {duration:.1f}h 累计 {event['rainfall_mm']:.1f} mm，平均雨强 "
            f"{intensity:.2f} mm/h ≥ Caine(1980) 下限包络 {threshold:.2f} mm/h"
            "（文献候选判据，非本地阈值；超过阈值≠必然发生）",
            basis,
        )
    return _condition(
        "rainfall_now",
        label,
        role,
        UNKNOWN,
        f"{reading_text}；连续降雨 {duration:.1f}h 平均雨强 {intensity:.2f} mm/h 低于 Caine(1980) "
        f"下限包络 {threshold:.2f} mm/h——该阈值是全球下限且区域依赖，低于它不足以否定本地触发条件",
        basis,
    )


def _new_snow_condition(label: str, role: str, environment: dict, user_provided: dict | None = None) -> dict:
    """新增降雪加载：NHESS (2023) 24h 新雪阈值；**只支持、不否定**。"""
    platform_snow = _env_factor(environment, "new_snow_24h_cm")
    new_snow = platform_snow
    mark = ""
    user_snow = _user_field(user_provided, "new_snow_24h_cm")
    if user_snow is not None:
        new_snow = user_snow
        mark = _user_mark(user_provided)
        if platform_snow is not None and abs(platform_snow - user_snow) > 0.5:
            mark += f"；平台探测 24h 新雪为 {platform_snow:g} cm，与用户提供不一致，已如实记录"
    basis = f"{NHESS_2023_NEW_SNOW['citation']} {NHESS_2023_NEW_SNOW['url']}"
    if new_snow is None:
        return _no_criterion("new_snow", label, role, "缺少新雪观测", basis)
    low, high = NHESS_2023_NEW_SNOW["range_cm"]
    median = NHESS_2023_NEW_SNOW["median_cm"]
    if new_snow >= median:
        return _condition(
            "new_snow",
            label,
            role,
            SUPPORTED,
            f"24h 新雪 {new_snow:g} cm ≥ 文献中位阈值 {median:g} cm"
            f"（文献阈值区间 {low:g}–{high:g} cm；统计最优阈值，不是官方危险等级规则）{mark}",
            basis,
        )
    return _condition(
        "new_snow",
        label,
        role,
        UNKNOWN,
        f"24h 新雪 {new_snow:g} cm 低于文献中位阈值 {median:g} cm（区间 {low:g}–{high:g} cm）{mark}；"
        "该阈值是统计最优值、存在假阴性且受弱层影响，不足以否定加载条件",
        basis,
    )


# ============================================================
# 五类灾害各自的条件清单（互不复用同一套因子/判据）
# ============================================================


#: 坡度分带候选阈值（Pollock et al. 2019, MethodsX, doi:10.1016/j.mex.2019.04.005）：
#: 该文按破坏方式做坡度分带——<15° 认为任何滑坡模式都不太可能；15–50° 浅层平面滑动；
#: >35° 落石。**这是方法论文中的分带假设，不是普适阈值**（存在反例：如意大利 Benevento
#: 的土流在 9–14° 即有峰值），因此本模块只在"达到下限"时判 supported，低于下限时保持
#: unknown（不判 not_supported）。
POLLOCK_2019: SlopeBands = {
    "citation": (
        "Pollock, W., Grant, A., Wartman, J., & Abou-Jaoude, G. (2019). "
        "Multimodal method for landslide risk analysis. MethodsX, 6, 584-592."
    ),
    "doi": "10.1016/j.mex.2019.04.005",
    "landslide_lower_deg": 15.0,
    "rockfall_lower_deg": 35.0,
    "limits": "方法论文的分带假设，区域与岩性依赖；不得作为普适充分必要条件",
}

#: 泥石流起动临界坡度（Du et al. 2021 综述转引 Takahashi 1978/2007 的理论临界坡度 ≈14.5°）。
DU_2021: CriticalSlope = {
    "citation": (
        "Du, C., et al. (2021). Research Progress of Initial Mechanism on Debris Flow and Related "
        "Discrimination Methods: A Review. Frontiers in Earth Science, 9, 629567."
    ),
    "doi": "10.3389/feart.2021.629567",
    "critical_slope_deg": 14.5,
    "limits": "理论临界坡度（转引），随物源粒径与含水量变化；不得作为普适充分必要条件",
}


def _terrain_slope_deg(terrain: dict | None) -> float | None:
    """DEM 窗口平均坡度（度）。没有地形就返回 None，不猜。"""
    features = (terrain or {}).get("terrain_features") or {}
    slope = features.get("slope") or {}
    value = _num(slope.get("mean_deg"))
    return value


def _terrain_channel_gradient_ratio(terrain: dict | None) -> float | None:
    """DEM 主沟纵比降（无量纲）。数据源给的是 m/km，这里换算成比降。"""
    hydro = (terrain or {}).get("hydrological_features") or {}
    channel = hydro.get("channel") or {}
    gradient = channel.get("gradient") or {}
    value = _num(gradient.get("m_per_km"))
    return None if value is None else value / 1000.0


def _slope_condition(
    key: str,
    label: str,
    role: str,
    *,
    threshold_deg: float,
    basis: str,
    mode_note: str,
    environment: dict,
    terrain: dict | None,
    user_provided: dict | None = None,
) -> dict:
    """坡度候选判据：达到文献候选下限 → supported；低于下限或无读数 → unknown。

    低于下限时**不判 not_supported**：候选阈值区域/岩性依赖且存在反例，
    不足以否定形成条件（与本模块"证据不足不判低风险"一致）。
    """
    platform_slope = _terrain_slope_deg(terrain)
    platform_origin = "SRTM DEM 窗口平均坡度"
    if platform_slope is None:
        platform_slope = _env_factor(environment, "slope_angle_deg")
        platform_origin = "环境探测/站点画像坡度"
    value = platform_slope
    origin = platform_origin
    mark = ""
    user_slope = _user_field(user_provided, "slope_mean_deg")
    if user_slope is not None:
        value = user_slope
        origin = "用户提供的平均坡度"
        mark = _user_mark(user_provided)
        if platform_slope is not None and abs(platform_slope - user_slope) > 2.0:
            mark += f"；平台 {platform_origin} 为 {platform_slope:.1f}°，与用户提供不一致，已如实记录"
    if value is None:
        return _no_criterion(key, label, role, "缺少坡度读数（DEM 地形不可用或未取数）", basis)
    if value >= threshold_deg:
        return _condition(
            key,
            label,
            role,
            SUPPORTED,
            f"坡度 {value:.1f}°（{origin}）≥ 文献候选下限 {threshold_deg:.0f}°：{mode_note}{mark}",
            basis,
        )
    return _condition(
        key,
        label,
        role,
        UNKNOWN,
        f"坡度 {value:.1f}°（{origin}）低于文献候选下限 {threshold_deg:.0f}°{mark}；"
        "该阈值区域/岩性依赖且存在反例，低于它不足以否定形成条件，故不判 not_supported",
        basis,
    )


def _channel_gradient_condition(label: str, role: str, environment: dict, terrain: dict | None) -> dict:
    """沟道纵比降候选判据（泥石流）：达到理论临界坡度 → supported；否则 unknown。"""
    basis = f"{DU_2021['citation']} doi:{DU_2021['doi']}（转引 Takahashi 理论临界坡度 ≈{DU_2021['critical_slope_deg']}°）"
    ratio = _terrain_channel_gradient_ratio(terrain)
    origin = "SRTM DEM 主沟纵比降（m/km→比降）"
    if ratio is None:
        ratio = _env_factor(environment, "channel_gradient")
        origin = "环境探测/站点画像纵比降"
    if ratio is None:
        return _no_criterion("channel_gradient", label, role, "缺少沟道纵比降读数（DEM 水文不可用或未取数）", basis)
    import math

    threshold = math.tan(math.radians(DU_2021["critical_slope_deg"]))
    if ratio >= threshold:
        return _condition(
            "channel_gradient",
            label,
            role,
            SUPPORTED,
            f"主沟纵比降 {ratio:.3f}（{origin}）≥ 理论临界坡度 {DU_2021['critical_slope_deg']}° 对应的 {threshold:.3f}",
            basis,
        )
    return _condition(
        "channel_gradient",
        label,
        role,
        UNKNOWN,
        f"主沟纵比降 {ratio:.3f}（{origin}）低于理论临界坡度对应的 {threshold:.3f}；"
        "该临界值随物源粒径与含水量变化，低于它不足以否定形成条件，故不判 not_supported",
        basis,
    )


def _glacier_presence_condition(environment: dict) -> dict:
    """冰湖溃决的**支持性**空间证据：窗口内是否存在 RGI 冰川边界要素。

    只陈述空间证据，不构成冰湖识别或溃决结论。
    """
    vectors = (environment or {}).get("vectors") or {}
    rgi = (vectors.get("sources") or {}).get("rgi") or {}
    count = rgi.get("feature_count_in_window")
    basis = "RGI 6.0 冰川边界（空间证据）；不构成冰湖识别或溃决结论"
    if not rgi.get("available") or count is None:
        return _no_criterion(
            "glacier_presence",
            "窗口内冰川要素",
            ROLE_SUPPORTING,
            f"冰川矢量不可用：{rgi.get('reason') or '未探测'}",
            basis,
        )
    if int(count) > 0:
        return _condition(
            "glacier_presence",
            "窗口内冰川要素",
            ROLE_SUPPORTING,
            SUPPORTED,
            f"窗口内 RGI 6.0 冰川边界要素 {int(count)} 条（空间证据；不等于存在冰湖，也不构成溃决结论）",
            basis,
        )
    return _condition(
        "glacier_presence",
        "窗口内冰川要素",
        ROLE_SUPPORTING,
        UNKNOWN,
        "窗口内没有 RGI 冰川要素；受数据覆盖与窗口半径限制，不据此否定冰川存在",
        basis,
    )


def _water_presence_condition(environment: dict) -> dict:
    """冰湖溃决的**支持性**遥感证据：窗口内是否存在产品分类的水体像元。

    SCL 水体 ≠ 冰湖；本条件只陈述遥感证据，不做冰湖识别或溃决判断。
    """
    remote = (environment or {}).get("remote_sensing") or {}
    fractions = remote.get("scl_class_fractions") or {}
    water = fractions.get("water")
    basis = "Sentinel-2 L2A 产品自带 SCL 分类（遥感证据）；SCL 水体≠冰湖，不构成冰湖识别或溃决结论"
    if not remote or water is None:
        return _no_criterion(
            "water_presence",
            "窗口内水体像元",
            ROLE_SUPPORTING,
            "遥感指标不可用（未取数/无有效像元）",
            basis,
        )
    if float(water) > 0:
        return _condition(
            "water_presence",
            "窗口内水体像元",
            ROLE_SUPPORTING,
            SUPPORTED,
            f"窗口内产品分类水体像元占比 {float(water):.4f}（遥感证据；不等于冰湖，不构成溃决结论）",
            basis,
        )
    return _condition(
        "water_presence",
        "窗口内水体像元",
        ROLE_SUPPORTING,
        UNKNOWN,
        "窗口内未检出产品分类水体像元；受云/阴影/窗口限制，不据此否定冰湖存在",
        basis,
    )


def _landslide_conditions(
    historical: dict, environment: dict, intent: dict, terrain: dict | None = None, user_provided: dict | None = None
) -> list[dict]:
    """滑坡：降雨入渗 + 高陡松散斜坡（DZ/T 0438—2023 6.4.1）。"""
    out: list[dict] = []
    # 当前降雨触发：Caine (1980) 下限包络，只支持不否定（见 CAINE_1980 说明）。
    out.append(_caine_rainfall_condition("当前降雨触发", ROLE_DECISIVE, environment, user_provided))
    rain_hist, rain_total = _historical_trigger(historical, "rainfall")
    if rain_total and rain_hist:
        # 历史触发分布是**关于历史**的真实证据，但它不能代表"当前正在下雨"，
        # 因此只能作为支持性条件，不能顶替决定性的当前触发条件。
        out.append(
            _condition(
                "rainfall_history",
                "历史降雨触发占主导",
                ROLE_SUPPORTING,
                SUPPORTED,
                f"历史案例中 {rain_hist}/{rain_total} 条由降雨触发（历史证据，非当前降雨实况）",
                "NASA GLC / 历史目录 trigger 字段",
            )
        )

    out.append(
        _slope_condition(
            "steep_slope",
            "高陡斜坡地形",
            ROLE_SUPPORTING,
            threshold_deg=POLLOCK_2019["landslide_lower_deg"],
            basis=f"{POLLOCK_2019['citation']} doi:{POLLOCK_2019['doi']}（坡度分带：<15° 认为任何滑坡模式都不太可能；15–50° 浅层平面滑动）",
            mode_note="坡度达到浅层滑坡候选下限（区域/岩性依赖，不是普适阈值）",
            environment=environment,
            terrain=terrain,
            user_provided=user_provided,
        )
    )

    moisture = _env_factor(environment, "soil_moisture_ratio")
    out.append(
        _no_criterion(
            "soil_moisture",
            "土壤含水率",
            ROLE_SUPPORTING,
            f"体积含水率读数 {moisture:g}" if moisture is not None else "缺少土壤含水率观测",
        )
    )

    status, evidence = _has_historical(historical)
    out.append(_condition("historical", "本区历史滑坡", ROLE_SUPPORTING, status, evidence, "NASA GLC / 历史目录"))
    user_history = _user_history_condition("landslide", user_provided)
    if user_history is not None:
        out.append(user_history)
    return out


def _rockfall_conditions(
    historical: dict, environment: dict, intent: dict, terrain: dict | None = None, user_provided: dict | None = None
) -> list[dict]:
    """崩塌危岩：高陡坡体危岩按滑移/倾倒/坠落失稳（DZ/T 0438—2023 表E.2）。"""
    out: list[dict] = []
    out.append(
        _slope_condition(
            "steep_slope",
            "高陡坡体",
            ROLE_DECISIVE,
            threshold_deg=POLLOCK_2019["rockfall_lower_deg"],
            basis=f"{POLLOCK_2019['citation']} doi:{POLLOCK_2019['doi']}（坡度分带：>35° 落石）",
            mode_note="坡度达到落石候选下限（区域/岩性依赖，不是普适阈值）",
            environment=environment,
            terrain=terrain,
            user_provided=user_provided,
        )
    )
    crack = _env_factor(environment, "crack_width_mm")
    out.append(
        _no_criterion(
            "crack",
            "危岩裂隙",
            ROLE_SUPPORTING,
            f"裂缝开度读数 {crack:g} mm" if crack is not None else "缺少裂缝观测",
        )
    )
    # 旧实现读 `freeze_thaw_cycles`——数据注册表里根本没有这个字段，永远读不到值。
    # 改为读注册表真实声明的 `vibration_level`（分类字段，用文本读取器）。
    vibration = _env_text(environment, "vibration_level")
    out.append(
        _no_criterion(
            "freeze_thaw",
            "冻融/振动扰动",
            ROLE_SUPPORTING,
            f"振动等级读数 {vibration}" if vibration is not None else "缺少冻融/振动观测",
            "hazard_data_registry.vibration_level（注册表未声明冻融循环字段）",
        )
    )
    status, evidence = _has_historical(historical)
    out.append(_condition("historical", "本区历史崩塌", ROLE_SUPPORTING, status, evidence, "NASA GLC / 历史目录"))
    user_history = _user_history_condition("rockfall", user_provided)
    if user_history is not None:
        out.append(user_history)
    return out


def _debris_flow_conditions(
    historical: dict, environment: dict, intent: dict, terrain: dict | None = None, user_provided: dict | None = None
) -> list[dict]:
    """泥石流：暴雨/冰雪融水/溃决/泉水四型，大比降沟道 + 丰富物源（DZ/T 0438—2023 表E.3）。"""
    out: list[dict] = []
    # 当前降雨触发：Caine (1980) 下限包络，只支持不否定。
    # 旧实现 `SUPPORTED if rainfall > 0 else NOT_SUPPORTED`：没有本地降雨阈值时，
    # "当前没下雨"同样不能否定触发条件（起动还取决于前期降雨/物源/沟道条件）。
    out.append(_caine_rainfall_condition("当前降雨触发", ROLE_DECISIVE, environment, user_provided))
    rain_hist, rain_total = _historical_trigger(historical, "rainfall")
    if rain_total and rain_hist:
        out.append(
            _condition(
                "rainfall_history",
                "历史暴雨型触发占主导",
                ROLE_SUPPORTING,
                SUPPORTED,
                f"历史案例中 {rain_hist}/{rain_total} 条由降雨触发（历史证据，非当前雨情）",
                "DZ/T 0438—2023 表E.3 + 历史目录 trigger 字段",
            )
        )

    out.append(_channel_gradient_condition("沟道纵比降", ROLE_SUPPORTING, environment, terrain))
    catchment = _env_factor(environment, "catchment_area_km2")
    out.append(
        _no_criterion(
            "catchment",
            "汇水面积",
            ROLE_SUPPORTING,
            f"汇水面积读数 {catchment:g} km²" if catchment is not None else "缺少汇水面积读数",
        )
    )
    sediment = _env_factor(environment, "sediment_supply_index")
    out.append(
        _no_criterion(
            "sediment",
            "物源补给",
            ROLE_SUPPORTING,
            f"物源补给指数读数 {sediment:g}" if sediment is not None else "缺少物源补给评估",
        )
    )
    status, evidence = _has_historical(historical)
    out.append(_condition("historical", "本区历史泥石流", ROLE_SUPPORTING, status, evidence, "NASA GLC / PANGAEA"))
    user_history = _user_history_condition("debris_flow", user_provided)
    if user_history is not None:
        out.append(user_history)
    return out


def _avalanche_conditions(
    historical: dict, environment: dict, intent: dict, terrain: dict | None = None, user_provided: dict | None = None
) -> list[dict]:
    """冰雪雪崩：坡度 30°~45°、雪线附近高海拔、北坡、新增降雪/快速升温（综述文献候选指标）。"""
    paper = "沈丹祎等，2026《雪崩形成机制及危险性评价方法综述》，地球科学 51(4):1513-1528"

    out: list[dict] = []
    # 优先用 DEM 窗口平均坡度（真实地形），否则退回环境探测/站点画像
    slope = _terrain_slope_deg(terrain)
    if slope is None:
        slope = _env_factor(environment, "slope_angle_deg")
    slope_mark = ""
    if slope is None:
        slope = _user_field(user_provided, "slope_mean_deg")
        slope_mark = _user_mark(user_provided)
    if slope is None:
        out.append(
            _condition("slope_band", "陡坡带（30°~45°）", ROLE_DECISIVE, UNKNOWN, "缺少坡度读数，无法判定是否落在文献候选陡坡带", paper)
        )
    else:
        # 陡坡带是本模块**唯一**带文献出处区间值的判据，保留三态判定。
        in_band = 30.0 <= slope <= 45.0
        out.append(
            _condition(
                "slope_band",
                "陡坡带（30°~45°）",
                ROLE_DECISIVE,
                SUPPORTED if in_band else NOT_SUPPORTED,
                f"坡度 {slope:g}°，{'落在' if in_band else '不在'}文献候选带 30°~45°{slope_mark}",
                paper,
            )
        )

    snow_depth = _env_factor(environment, "snow_depth_cm")
    # 新增降雪加载：NHESS (2023) 24h 新雪阈值，只支持不否定。
    out.append(_new_snow_condition("新增降雪加载", ROLE_DECISIVE, environment, user_provided))
    out.append(
        _no_criterion(
            "snow_depth",
            "积雪厚度",
            ROLE_SUPPORTING,
            f"积雪厚度读数 {snow_depth:g} cm" if snow_depth is not None else "缺少积雪厚度观测",
            paper,
        )
    )

    temp = _env_factor(environment, "air_temp_c")
    out.append(
        _no_criterion(
            "temperature",
            "气温（升温/弱层）",
            ROLE_SUPPORTING,
            f"气温读数 {temp:g} ℃" if temp is not None else "缺少气温观测",
            paper,
        )
    )

    aspect = _env_text(environment, "aspect")
    out.append(
        _no_criterion(
            "aspect",
            "坡向（文献候选北坡）",
            ROLE_SUPPORTING,
            f"坡向读数 {aspect}" if aspect is not None else "缺少坡向数据",
            f"{paper}（只给候选方向，没有可核验判据）",
        )
    )
    status, evidence = _has_historical(historical)
    out.append(_condition("historical", "本区历史雪崩", ROLE_SUPPORTING, status, evidence, "NASA GLC / 历史目录"))
    user_history = _user_history_condition("avalanche", user_provided)
    if user_history is not None:
        out.append(user_history)
    return out


def _lake_outburst_conditions(
    historical: dict, environment: dict, intent: dict, terrain: dict | None = None, user_provided: dict | None = None
) -> list[dict]:
    """冰湖溃决：冰碛坝在冰崩涌浪/水位上涨/渗漏管涌下溃决（DZ/T 0438—2023 6.3.8.2）。"""
    out: list[dict] = []
    volume = _env_factor(environment, "lake_volume_m3")
    out.append(
        _no_criterion(
            "lake_volume",
            "冰湖库容",
            ROLE_SUPPORTING,
            f"库容读数 {volume:g} m³" if volume is not None else "缺少冰湖库容",
            "GLOF DB / 冰湖清单（库容分级阈值未获取）",
        )
    )
    platform_ratio = _env_factor(environment, "water_level_ratio")
    ratio = platform_ratio
    ratio_mark = ""
    user_ratio = _user_field(user_provided, "water_level_ratio")
    if user_ratio is not None:
        ratio = user_ratio
        ratio_mark = _user_mark(user_provided)
        if platform_ratio is not None and abs(platform_ratio - user_ratio) > 0.05:
            ratio_mark += f"；平台读数 {platform_ratio:g}，与用户提供不一致，已如实记录"
    out.append(
        _no_criterion(
            "water_level",
            "水位/坝高比",
            ROLE_DECISIVE,
            (f"水位坝高比读数 {ratio:g}{ratio_mark}" if ratio is not None else "缺少水位与坝高，无法判定漫顶风险"),
            f"{HUGGEL_2004['citation']} doi:{HUGGEL_2004['doi']}——"
            f"该文献给出的是定性指标（{HUGGEL_2004['indicators']}），"
            "未提供可直接套用的数值阈值，故仍不能判定",
        )
    )
    # 这两个是分类字段：旧实现用数值读取器，永远读不到值。
    activity = _env_text(environment, "glacier_activity")
    ice_in = _env_text(environment, "ice_avalanche_into_lake")
    combo = activity if activity is not None else ice_in
    out.append(
        _no_criterion(
            "ice_dynamics",
            "冰川活跃/冰崩入湖",
            ROLE_SUPPORTING,
            f"冰川/冰崩标志读数 {combo}" if combo is not None else "缺少冰川活跃与冰崩入湖判定",
            "DZ/T 0438—2023 6.3.8.2（框架性引用，判据未获取）",
        )
    )
    # 空间证据（支持性）：冰川要素与水体像元。只陈述证据，不做冰湖识别或溃决判断。
    out.append(_glacier_presence_condition(environment))
    out.append(_water_presence_condition(environment))

    status, evidence = _has_historical(historical)
    out.append(_condition("historical", "本区历史溃决", ROLE_SUPPORTING, status, evidence, "GLOF DB V3.1"))
    user_history = _user_history_condition("lake_outburst", user_provided)
    if user_history is not None:
        out.append(user_history)
    return out


#: 灾种 → 条件构造函数（五类各一套，不共用）。
_CONDITION_BUILDERS = {
    "landslide": _landslide_conditions,
    "rockfall": _rockfall_conditions,
    "debris_flow": _debris_flow_conditions,
    "avalanche": _avalanche_conditions,
    "lake_outburst": _lake_outburst_conditions,
}

#: 各灾种形成机理（供报告说明）。
MECHANISM = {
    "landslide": "降雨入渗抬升孔隙水压力、软化结构面，高陡松散斜坡失稳滑动（DZ/T 0438—2023 6.4.1，转引）",
    "rockfall": "高陡坡体危岩按滑移/倾倒/坠落三种破坏方式失稳（DZ/T 0438—2023 表E.2）",
    "debris_flow": "暴雨/冰雪融水/溃决/泉水四型，大比降沟道 + 丰富松散物源为先天前提（DZ/T 0438—2023 表E.3）",
    "avalanche": "积雪在陡坡（文献候选 30°~45°）加载/升温/弱层下失稳，沿坡面或沟槽高速下滑（综述文献）",
    "lake_outburst": "冰碛坝在冰崩涌浪、水位上涨、渗漏管涌等作用下溃决（DZ/T 0438—2023 6.3.8.2）",
}


def build_conditions(
    hazard_type: str,
    historical: dict,
    environment: dict,
    intent: dict,
    terrain: dict | None = None,
    user_provided: dict | None = None,
) -> list[dict]:
    """按灾种构造条件清单；未知灾种返回空（由调用方处理）。

    `terrain` 是 Data Agent 的 DEM 地形结果（坡度/沟道比降等真实数据）；
    不传时退回环境探测因子，行为与旧调用方一致。
    """
    builder = _CONDITION_BUILDERS.get(hazard_type)
    if builder is None:
        return []
    return builder(historical or {}, environment or {}, intent or {}, terrain, user_provided)


__all__ = [
    "MECHANISM",
    "NOT_SUPPORTED",
    "ROLE_DECISIVE",
    "ROLE_SUPPORTING",
    "SUPPORTED",
    "UNKNOWN",
    "build_conditions",
]
