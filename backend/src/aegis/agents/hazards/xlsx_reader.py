"""极简 XLSX 读取器（仅用标准库）。

【为什么自己写】
  本环境没有 pandas/openpyxl，且安装第三方包需要用户点名授权；XLSX 本质是
  zip + XML，用标准库就能读出单元格值。本模块只做"读值"，不做格式化/公式计算。

【支持范围】
  · sharedStrings 与 inlineStr 文本；
  · 数值（n）与布尔（b）；
  · 公式单元格取缓存值（`<v>`）；
  · 日期**不做**格式解析——Excel 日期是带数字格式的序列值，调用方需要自己按列判断。
"""

from __future__ import annotations

import re
import zipfile
from xml.etree import ElementTree

_NS = {
    "main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}


def _cell_text(cell, shared: list[str]) -> str:
    cell_type = cell.get("t")
    if cell_type == "s":
        value = cell.find("main:v", _NS)
        if value is None or value.text is None:
            return ""
        return shared[int(value.text)]
    if cell_type == "inlineStr":
        node = cell.find("main:is/main:t", _NS)
        return node.text if node is not None and node.text else ""
    value = cell.find("main:v", _NS)
    return value.text if value is not None and value.text is not None else ""


def _column_index(reference: str) -> int:
    letters = re.match(r"([A-Z]+)", reference or "")
    if not letters:
        return -1
    index = 0
    for char in letters.group(1):
        index = index * 26 + (ord(char) - 64)
    return index - 1


def read_sheet(path, sheet_name: str) -> list[dict]:
    """读指定工作表，返回以首行为表头的字典列表（空单元格补空串）。"""
    with zipfile.ZipFile(path) as archive:
        workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        relations = ElementTree.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        relation_map = {rel.get("Id"): rel.get("Target") for rel in relations}

        target = ""
        for sheet in workbook.findall("main:sheets/main:sheet", _NS):
            if sheet.get("name") == sheet_name:
                relation_id = sheet.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
                target = relation_map.get(relation_id) or ""
                break
        if not target:
            raise ValueError(f"工作表 {sheet_name} 不存在")
        if not target.startswith("xl/"):
            target = f"xl/{target.lstrip('/')}"

        shared: list[str] = []
        if "xl/sharedStrings.xml" in archive.namelist():
            strings_root = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
            for item in strings_root.findall("main:si", _NS):
                shared.append("".join(node.text or "" for node in item.findall(".//main:t", _NS)))

        sheet_root = ElementTree.fromstring(archive.read(target))
        rows: list[list[str]] = []
        for row in sheet_root.findall("main:sheetData/main:row", _NS):
            cells: dict[int, str] = {}
            for cell in row.findall("main:c", _NS):
                index = _column_index(cell.get("r") or "")
                if index < 0:
                    continue
                cells[index] = _cell_text(cell, shared)
            width = max(cells) + 1 if cells else 0
            rows.append([cells.get(position, "") for position in range(width)])

    if not rows:
        return []
    header = rows[0]
    records = []
    for values in rows[1:]:
        record = {}
        for position, name in enumerate(header):
            if not name:
                continue
            record[name] = values[position] if position < len(values) else ""
        records.append(record)
    return records


def sheet_names(path) -> list[str]:
    with zipfile.ZipFile(path) as archive:
        workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        return [name for sheet in workbook.findall("main:sheets/main:sheet", _NS) if (name := sheet.get("name"))]


__all__ = ["read_sheet", "sheet_names"]
