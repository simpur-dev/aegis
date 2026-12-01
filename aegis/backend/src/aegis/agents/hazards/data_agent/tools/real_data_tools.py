"""
五灾种真实数据源工具（薄封装）

每个函数签名与对应 mock 工具一致：`xxx_data_tool(query_params) -> dict`，
内部统一调用 real_data_source.load_real_events，只是固定灾种。

【用途】
  在 hazard_data_registry.py 里把 data_source_tool 从 mock 工具替换为本文件的
  真实工具，即可让 Data Agent 全链路跑真实历史目录数据，无需改动节点。
"""

from aegis.agents.hazards.data_agent.tools.real_data_source import load_real_events


def landslide_data_tool(query_params: dict) -> dict:
    """滑坡真实历史事件目录（NASA GLC 滑坡子集）。"""
    return load_real_events("landslide", query_params)


def rockfall_data_tool(query_params: dict) -> dict:
    """崩塌危岩真实历史事件目录（NASA GLC 岩崩子集）。"""
    return load_real_events("rockfall", query_params)


def debris_flow_data_tool(query_params: dict) -> dict:
    """泥石流真实历史事件目录（NASA GLC 泥石流子集 + PANGAEA 规模目录）。"""
    return load_real_events("debris_flow", query_params)


def avalanche_data_tool(query_params: dict) -> dict:
    """冰岩雪崩真实历史事件目录（NASA GLC 雪崩子集）。"""
    return load_real_events("ice_rock_snow_avalanche", query_params)


def glacial_lake_data_tool(query_params: dict) -> dict:
    """冰湖溃决真实历史事件目录（GLOF Database V3.1）。"""
    return load_real_events("glacial_lake_outburst", query_params)
