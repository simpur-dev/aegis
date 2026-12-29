"""Research objectives and legacy execution modes are independent contracts."""

from typing import Literal

StudyKind = Literal["auto", "history", "terrain", "susceptibility", "reconstruction", "live", "standard"]
STUDIES = {
    "history": "历史灾害分析",
    "terrain": "地形与孕灾环境",
    "susceptibility": "易发性研究",
    "reconstruction": "历史事件复原",
    "live": "实时风险研判",
}


def classify_study(text: str, choice: str = "auto") -> str:
    if choice != "auto":
        return choice
    if any(w in text for w in ("实时研判", "实时风险", "现场实时", "实时预警", "当前风险", "当前预警")):
        return "live"
    if any(w in text for w in ("复原", "复盘", "还原", "重建事件", "历史回放", "事件回放", "灾害回放")):
        return "reconstruction"
    if any(w in text for w in ("易发性", "易发区", "正负样本", "易发程度", "建模条件")):
        return "susceptibility"
    if any(w in text for w in ("预警", "防范建议", "模拟推演", "发布")):
        return "standard"
    if any(w in text for w in ("地形", "坡度", "坡向", "流域分析", "沟谷", "河网", "孕灾环境", "地貌", "高程分析")):
        return "terrain"
    if any(w in text for w in ("历史", "历年", "年际分布", "事件分布", "灾害分布", "发生频次", "时空分布")):
        return "history"
    if "研究" in text and not any(w in text for w in ("风险", "推演", "模拟", "研判", "评估", "成因", "机制")):
        return "history"
    return "standard"
