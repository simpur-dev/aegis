"""真实执行进度上报（阶段 19 / P2：异步研判任务）。

【为什么】
  闭环原本是同步的：一次 POST 等全部腿跑完才返回。要做"创建任务 → 后台执行 → 查状态"，
  就必须让 Manager 在**真实执行到某一步时**把进度报出来——而不是事后编一个时间线，
  也不是靠定时器假装"正在执行"。

【怎么做】
  按 `event_id` 登记一个接收器（sink）；Manager 的调度/核验/返工节点在**真实发生**时
  调用 `emit_progress`。没登记接收器就是空操作，不影响既有同步链路。

【红线】
  · 只上报**已经发生**的事实：谁开始跑、谁跑完、返回了什么、谁被判失败；
  · 上报失败绝不反过来影响工作流（内部吞掉异常，只记日志）；
  · 交付物随进度带出，是为了让"部分完成/失败时已完成的结果不丢"。
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

log = logging.getLogger("aegis.agents.hazards.manager_agent.progress")

ProgressSink = Callable[[dict], None]

_SINKS: dict[str, ProgressSink] = {}
_LOCK = threading.Lock()


def register_progress_sink(event_id: str, sink: ProgressSink) -> None:
    """登记某个任务的进度接收器（同一 event_id 后登记的覆盖先登记的）。"""
    if not event_id:
        return
    with _LOCK:
        _SINKS[event_id] = sink


def unregister_progress_sink(event_id: str) -> None:
    with _LOCK:
        _SINKS.pop(event_id, None)


def emit_progress(event_id: str, event: dict) -> None:
    """上报一条真实进度；没有接收器或接收器出错都不影响工作流。"""
    if not event_id:
        return
    with _LOCK:
        sink = _SINKS.get(event_id)
    if sink is None:
        return
    try:
        sink(event)
    except Exception as exc:  # 进度上报是旁路，绝不能把主流程带崩
        log.warning("[Progress] 上报失败（不影响工作流）：%s", exc)


__all__ = ["ProgressSink", "emit_progress", "register_progress_sink", "unregister_progress_sink"]
