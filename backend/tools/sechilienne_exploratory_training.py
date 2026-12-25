"""Séchilienne 落石同框数据的**探索性训练**（阶段 17）。

【这是什么】
  一次**可行性探索**：看这份"有落石的日子 vs 有记录但无事件的日子"的数据，
  配上真实可取的气象特征，能不能学出一点信号。

【它不是什么】
  1. **不是正式训练**：来源目录的许可未确认（`formal_use_allowed=False` 保持不变），
     产物不发布、不进入任何模型准入。
  2. **不是已验证模型**：没有独立验证数据集，也不构成场地级危险性结论。
  3. **不能用于西藏**：数据在法国阿尔卑斯，地形与气候都不同。
  4. 模型是**本脚本自实现的最小逻辑回归（numpy）**，不是经过验证的算法库。

【特征口径（必须如实标注）】
  · 气象：Open-Meteo Archive = **ERA5 再分析**（约 31 km 网格），不是站点实测；
  · 目录上下文：只使用**目标日之前**的落石事件计数与间隔，不使用当天的任何目录信息
    （当天的事件就是标签本身，用了就是偷看答案）；
  · 季节性：年积日的正余弦。

【标签口径】
  · 正样本 = 当天目录里有 R 型（落石）事件；
  · 负样本 = 当天台站有 ≥12 小时实际记录，且**任何类型**事件都没有
    （含未知类型事件的日期已被排除，不参与训练）。
"""

from __future__ import annotations

import json
import math
import sys
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np

STATION_LAT = 45.0618
STATION_LON = 5.80942
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
DATASET_PATH = Path("data/validation/rockfall_same_frame_station_day_with_availability_mask_dataset.json")
OUT_PATH = Path("data/validation/sechilienne_exploratory_training.json")

DAILY_VARS = (
    "temperature_2m_max",
    "temperature_2m_min",
    "temperature_2m_mean",
    "precipitation_sum",
    "snowfall_sum",
    "wind_speed_10m_max",
)
TRAIN_END = date(2015, 12, 31)


def fetch_daily_weather(start: date, end: date) -> dict[str, dict[str, float]]:
    query = urllib.parse.urlencode(
        {
            "latitude": f"{STATION_LAT:.4f}",
            "longitude": f"{STATION_LON:.4f}",
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "daily": ",".join(DAILY_VARS),
            "timezone": "UTC",
        }
    )
    request = urllib.request.Request(f"{ARCHIVE_URL}?{query}", headers={"User-Agent": "aegis-explore/1.0"})
    with urllib.request.urlopen(request, timeout=180) as response:
        payload = json.loads(response.read().decode("utf-8"))
    daily = payload.get("daily") or {}
    days = daily.get("time") or []
    out: dict[str, dict[str, float]] = {}
    for index, day in enumerate(days):
        row = {}
        for name in DAILY_VARS:
            values = daily.get(name) or []
            value = values[index] if index < len(values) else None
            row[name] = float(value) if isinstance(value, (int, float)) else float("nan")
        out[str(day)] = row
    return out


def fetch_catalogue_day_counts() -> dict[str, int]:
    """从目录重新统计每天的 R 型（落石）事件数，用于构造"仅过去"的上下文特征。"""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from aegis.agents.hazards.sechilienne import fetch_catalogue

    counts: dict[str, int] = {}
    for row in fetch_catalogue():
        if str(row.get("type") or "").strip().upper() != "R":
            continue
        try:
            day = date(int(row["year"]), int(row["month"]), int(row["day"])).isoformat()
        except (KeyError, TypeError, ValueError):
            continue
        counts[day] = counts.get(day, 0) + 1
    return counts


def build_samples(dataset: dict, weather: dict, counts: dict) -> tuple[np.ndarray, np.ndarray, list[str], list[str]]:
    positives = dataset.get("samples") or []
    negatives = dataset.get("negatives") or []
    rows: list[list[float]] = []
    labels: list[int] = []
    days: list[str] = []

    def context(day_iso: str) -> tuple[float, float, float, float]:
        day = date.fromisoformat(day_iso)
        prev_1 = counts.get((day - timedelta(days=1)).isoformat(), 0)
        prev_3 = sum(counts.get((day - timedelta(days=offset)).isoformat(), 0) for offset in (1, 2, 3))
        prev_7 = sum(counts.get((day - timedelta(days=offset)).isoformat(), 0) for offset in range(1, 8))
        gap = 0.0
        for offset in range(1, 90):
            if counts.get((day - timedelta(days=offset)).isoformat(), 0) > 0:
                gap = float(offset)
                break
        else:
            gap = 90.0
        return float(prev_1), float(prev_3), float(prev_7), gap

    for item, label in [(sample, 1) for sample in positives] + [(sample, 0) for sample in negatives]:
        day_iso = str(item.get("time") or "")[:10]
        row = weather.get(day_iso)
        if not row or any(math.isnan(row[name]) for name in DAILY_VARS):
            continue
        prev_1, prev_3, prev_7, gap = context(day_iso)
        day_of_year = date.fromisoformat(day_iso).timetuple().tm_yday
        rows.append(
            [
                row["temperature_2m_max"],
                row["temperature_2m_min"],
                row["temperature_2m_mean"],
                row["temperature_2m_max"] - row["temperature_2m_min"],
                1.0 if row["temperature_2m_mean"] < 0 else 0.0,
                row["precipitation_sum"],
                row["snowfall_sum"],
                row["wind_speed_10m_max"],
                prev_1,
                prev_3,
                prev_7,
                gap,
                math.sin(2 * math.pi * day_of_year / 365.25),
                math.cos(2 * math.pi * day_of_year / 365.25),
            ]
        )
        labels.append(label)
        days.append(day_iso)

    feature_names = [
        "t2m_max",
        "t2m_min",
        "t2m_mean",
        "t2m_range",
        "freezing_day",
        "precip_sum",
        "snowfall_sum",
        "wind_max",
        "rockfall_prev_1d",
        "rockfall_prev_3d",
        "rockfall_prev_7d",
        "days_since_last_rockfall",
        "doy_sin",
        "doy_cos",
    ]
    return np.array(rows, dtype=float), np.array(labels, dtype=int), days, feature_names


def standardize(train: np.ndarray, test: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    mean = train.mean(axis=0)
    std = train.std(axis=0)
    std[std == 0] = 1.0
    return (train - mean) / std, (test - mean) / std


def fit_logistic(x: np.ndarray, y: np.ndarray, *, lr: float = 0.1, iterations: int = 4000, l2: float = 1e-3):
    """最小逻辑回归（numpy，批量梯度下降，L2 正则，类别均衡权重）。"""
    n_features = x.shape[1]
    weights = np.zeros(n_features)
    bias = 0.0
    positives = max(int(y.sum()), 1)
    negatives = max(int((1 - y).sum()), 1)
    sample_weight = np.where(y == 1, len(y) / (2 * positives), len(y) / (2 * negatives))
    losses: list[float] = []
    for _ in range(iterations):
        logits = x @ weights + bias
        probabilities = 1.0 / (1.0 + np.exp(-np.clip(logits, -30, 30)))
        error = (probabilities - y) * sample_weight
        grad_w = x.T @ error / len(y) + l2 * weights
        grad_b = float(error.mean())
        weights -= lr * grad_w
        bias -= lr * grad_b
        if _ % 500 == 0:
            eps = 1e-9
            loss = float(-np.mean(sample_weight * (y * np.log(probabilities + eps) + (1 - y) * np.log(1 - probabilities + eps))))
            losses.append(round(loss, 5))
    return weights, bias, losses


def roc_auc(scores: np.ndarray, labels: np.ndarray) -> float:
    """Mann-Whitney U 形式的 ROC-AUC（并列取平均秩）。"""
    order = np.argsort(scores)
    ranks = np.empty(len(scores), dtype=float)
    sorted_scores = scores[order]
    index = 0
    while index < len(sorted_scores):
        end = index
        while end + 1 < len(sorted_scores) and sorted_scores[end + 1] == sorted_scores[index]:
            end += 1
        average_rank = (index + end) / 2.0 + 1.0
        ranks[order[index : end + 1]] = average_rank
        index = end + 1
    positives = int(labels.sum())
    negatives = len(labels) - positives
    if positives == 0 or negatives == 0:
        return float("nan")
    rank_sum = float(ranks[labels == 1].sum())
    return round((rank_sum - positives * (positives + 1) / 2.0) / (positives * negatives), 4)


def evaluate(scores: np.ndarray, labels: np.ndarray, threshold: float = 0.5) -> dict:
    predicted = (scores >= threshold).astype(int)
    tp = int(((predicted == 1) & (labels == 1)).sum())
    fp = int(((predicted == 1) & (labels == 0)).sum())
    fn = int(((predicted == 0) & (labels == 1)).sum())
    tn = int(((predicted == 0) & (labels == 0)).sum())
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "threshold": threshold,
        "accuracy": round((tp + tn) / len(labels), 4),
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "confusion": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
        "roc_auc": roc_auc(scores, labels),
    }


def main() -> int:
    dataset = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    start = date.fromisoformat(str(dataset["summary"]["time_span_start"])[:10])
    end = date.fromisoformat(str(dataset["summary"]["time_span_end"])[:10])

    weather = fetch_daily_weather(start, end)
    counts = fetch_catalogue_day_counts()
    features, labels, days, feature_names = build_samples(dataset, weather, counts)

    train_mask = np.array([date.fromisoformat(day) <= TRAIN_END for day in days])
    test_mask = ~train_mask
    x_train, y_train = features[train_mask], labels[train_mask]
    x_test, y_test = features[test_mask], labels[test_mask]
    x_train_std, x_test_std = standardize(x_train, x_test)

    weights, bias, losses = fit_logistic(x_train_std, y_train)
    train_scores = 1.0 / (1.0 + np.exp(-np.clip(x_train_std @ weights + bias, -30, 30)))
    test_scores = 1.0 / (1.0 + np.exp(-np.clip(x_test_std @ weights + bias, -30, 30)))

    # 对照：只用气象 + 季节性（不含"前几天有没有落石"），看气象本身的判别力
    context_names = {"rockfall_prev_1d", "rockfall_prev_3d", "rockfall_prev_7d", "days_since_last_rockfall"}
    weather_idx = [index for index, name in enumerate(feature_names) if name not in context_names]
    x_train_w, x_test_w = standardize(x_train[:, weather_idx], x_test[:, weather_idx])
    w_weights, w_bias, _ = fit_logistic(x_train_w, y_train)
    weather_test_scores = 1.0 / (1.0 + np.exp(-np.clip(x_test_w @ w_weights + w_bias, -30, 30)))

    base_rate_test = float(y_test.mean())
    result = {
        "generated_at": datetime.now(UTC).isoformat(),
        "exploratory": True,
        "formal_use_allowed": False,
        "what_this_is": "可行性探索：这份数据配真实气象特征能否学出信号",
        "what_this_is_not": [
            "不是正式训练（来源目录许可未确认）",
            "不是已验证模型（无独立验证数据集）",
            "不构成场地级危险性结论",
            "不能用于西藏（数据在法国阿尔卑斯）",
        ],
        "cross_region_reference": {
            "allowed": True,
            "label": "跨区参考",
            "policy": "研究区外数据可作为参考使用；产物必须标注为跨区参考并写明迁移假设与风险，不得表述为研究区的结论或研究区的定量依据",
        },
        "dataset": {
            "path": str(DATASET_PATH),
            "positives": len(dataset.get("samples") or []),
            "negatives": len(dataset.get("negatives") or []),
            "note": "负样本 = 当天有 ≥12 小时记录且任何类型事件都没有；含未知类型事件的日期不参与训练",
        },
        "features": {
            "names": feature_names,
            "weather_source": "Open-Meteo Archive（ERA5 再分析，约 31 km 网格，不是站点实测）",
            "context_source": "目录中目标日**之前**的落石事件计数与间隔（不使用当天目录信息）",
            "seasonality": "年积日正余弦",
        },
        "model": {
            "type": "自实现最小逻辑回归（numpy，批量梯度下降，L2，类别均衡权重）",
            "iterations": 4000,
            "learning_rate": 0.1,
            "l2": 1e-3,
            "train_loss_curve": losses,
            "note": "不是经过验证的算法库；仅用于探索",
        },
        "split": {
            "strategy": "按时间切分（训练集日期 ≤ 2015-12-31，测试集在其后）",
            "train_days": int(train_mask.sum()),
            "test_days": int(test_mask.sum()),
            "train_positive_rate": round(float(y_train.mean()), 4),
            "test_positive_rate": round(base_rate_test, 4),
            "leakage_note": "标准化参数只由训练集计算；上下文特征只用目标日之前的信息",
        },
        "metrics": {
            "train": evaluate(train_scores, y_train),
            "test": evaluate(test_scores, y_test),
            "test_weather_only": evaluate(weather_test_scores, y_test),
            "weather_only_note": "只含气象与季节性特征；不含目录上下文。用于判断信号来自天气还是来自『前几天刚发生过落石』这种时间聚集性",
            "baseline_always_no_event": {
                "accuracy": round(1 - base_rate_test, 4),
                "note": "全部预测『当天无落石』时的准确率，用于对照",
            },
        },
        "coefficients": {name: round(float(value), 4) for name, value in zip(feature_names, weights, strict=True)},
        "weather_only_coefficients": {
            name: round(float(value), 4) for name, value in zip([feature_names[i] for i in weather_idx], w_weights, strict=True)
        },
        "limitations": [
            "来源目录许可未确认（官方 CC BY-NC-SA 3.0 vs GitHub 副本 Apache-2.0）",
            "气象特征是再分析、约 31 km 网格，代表性有限",
            "单场地、日粒度；样本量只有两千多天",
            "负样本排除了含未知类型事件的日期，存在选择性",
            "模型未经独立验证，不具备任何准入",
        ],
    }

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "train_days": result["split"]["train_days"],
                "test_days": result["split"]["test_days"],
                "test_metrics": result["metrics"]["test"],
                "test_weather_only": result["metrics"]["test_weather_only"],
                "baseline_accuracy": result["metrics"]["baseline_always_no_event"]["accuracy"],
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
