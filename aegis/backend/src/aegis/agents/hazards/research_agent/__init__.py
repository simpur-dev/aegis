"""Research Agent（专业研究与证据检索，阶段 18）。

把原先散落在 Data/Risk/Warning 里的研究能力收拢成一条**可调度、可核查、可重试**的腿：
  · 本地证据（研究区内的历史案例）
  · 跨区参考（明确标注 is_local=false）
  · 学术/标准依据（知识库中已核验条目 + 文献判据）
  · 未核实信息（待核验条目、无线上核验的一般做法）
四类**分开呈现**，不混成一个列表。
"""

from aegis.agents.hazards.research_agent.main import run_research_agent

__all__ = ["run_research_agent"]
