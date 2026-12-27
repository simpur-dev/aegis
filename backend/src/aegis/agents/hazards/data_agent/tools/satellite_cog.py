"""最小 COG（Cloud Optimized GeoTIFF）窗口读取器（阶段 8）。

【为什么自己实现】
  本机 GDAL 的 `/vsicurl/` 走 HTTPS 时 TLS 校验失败（错误信息是本地化中文，rasterio
  解码异常，掩盖真实原因），而关闭 TLS 校验或降级到 HTTP 都属于**削弱传输安全**，
  不做。rasterio 读 Python 文件对象又会触发海量小请求（实测超时）。
  因此这里用标准库 + numpy 只做一件事：**按需取瓦片、解压、还原预测器、裁出窗口**。

【它只支持什么（不满足就报错，不猜）】
  · TIFF（magic 42）、单波段、uint8 或 uint16；
  · 瓦片存储（Tiled），Compression=8（Deflate），Predictor=1 或 2（水平差分）；
  · GeoTIFF 地理参考用 ModelPixelScale + ModelTiepoint。

【诚实边界】
  只读，不改文件；每次取数都记录请求数与字节数，供上层如实披露成本。
"""

from __future__ import annotations

import re
import struct
import urllib.request
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

# TIFF 标签
_T_IMAGE_WIDTH = 256
_T_IMAGE_LENGTH = 257
_T_BITS_PER_SAMPLE = 258
_T_COMPRESSION = 259
_T_SAMPLES_PER_PIXEL = 277
_T_PREDICTOR = 317
_T_TILE_WIDTH = 322
_T_TILE_LENGTH = 323
_T_TILE_OFFSETS = 324
_T_TILE_BYTE_COUNTS = 325
_T_MODEL_PIXEL_SCALE = 33550
_T_MODEL_TIEPOINT = 33922
_T_GEO_KEY_DIRECTORY = 34735

_TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 11: 4, 12: 8, 16: 8, 17: 8, 18: 8}
_TYPE_FMT = {1: "B", 3: "H", 4: "I", 11: "f", 12: "d", 16: "Q", 17: "q", 18: "Q"}


class CogError(Exception):
    """COG 读取失败：message 直接作为对用户的失败原因。"""


@dataclass(frozen=True)
class _TileTable:
    """大型 COG 的偏移或长度表。按瓦片编号读取单个表项，不整表下载。"""

    read: Callable[[int, int], bytes]
    offset: int
    count: int
    entry: struct.Struct

    def __len__(self) -> int:
        return self.count

    def __getitem__(self, index: int) -> int:
        if not 0 <= index < self.count:
            raise IndexError(index)
        start = self.offset + self.entry.size * index
        raw = self.read(start, start + self.entry.size - 1)
        if len(raw) != self.entry.size:
            raise CogError("瓦片索引被截断")
        return int(self.entry.unpack(raw)[0])


@dataclass
class CogHeader:
    width: int
    height: int
    tile_width: int
    tile_length: int
    bits_per_sample: int
    compression: int
    predictor: int
    samples_per_pixel: int
    tile_offsets: list[int] | _TileTable = field(default_factory=list)
    tile_byte_counts: list[int] | _TileTable = field(default_factory=list)
    pixel_scale: tuple[float, float] | None = None
    tiepoint: tuple[float, float, float, float, float, float] | None = None
    epsg: int | None = None
    endian: str = "<"

    @property
    def tiles_across(self) -> int:
        return (self.width + self.tile_width - 1) // self.tile_width

    @property
    def tiles_down(self) -> int:
        return (self.height + self.tile_length - 1) // self.tile_length

    def origin(self) -> tuple[float, float]:
        """左上角坐标（模型坐标系）。"""
        if self.tiepoint is None or len(self.tiepoint) != 6 or self.pixel_scale is None:
            raise CogError("缺少地理参考（ModelTiepoint/ModelPixelScale），无法定位窗口")
        i, j, _k, x, y, _z = self.tiepoint
        sx, sy = self.pixel_scale
        return x - i * sx, y + j * sy

    def pixel_of(self, x: float, y: float) -> tuple[int, int]:
        """模型坐标 → 像素行列。"""
        if self.pixel_scale is None:
            raise CogError("缺少 ModelPixelScale")
        ox, oy = self.origin()
        sx, sy = self.pixel_scale
        col = int((x - ox) / sx)
        row = int((oy - y) / sy)
        return col, row


def range_size(status: int, content_range: str, start: int, end: int) -> int:
    """校验分段响应，允许文件末尾截短。"""
    match = re.fullmatch(r"bytes ([0-9]+)-([0-9]+)/([0-9]+|[*])", content_range, re.I)
    if status != 206 or not match:
        raise CogError("COG 服务未返回有效的分段响应")
    first, last = int(match[1]), int(match[2])
    expected_end = end if match[3] == "*" else min(end, int(match[3]) - 1)
    if first != start or last != expected_end or last < first:
        raise CogError("COG 服务返回的字节范围与请求不符")
    return last - first + 1


class HttpRangeReader:
    """按需取字节的 HTTPS 读取器（TLS 由 Python 证书库校验，不降级）。"""

    def __init__(self, url: str, *, timeout: float = 30.0, user_agent: str = "aegis-satellite/1.0") -> None:
        self.url = url
        self.timeout = timeout
        self.user_agent = user_agent
        self.requests = 0
        self.bytes_fetched = 0

    def read_range(self, start: int, end: int) -> bytes:
        """闭区间 [start, end]。"""
        if end < start:
            return b""
        request = urllib.request.Request(
            self.url,
            headers={"User-Agent": self.user_agent, "Accept-Encoding": "identity", "Range": f"bytes={start}-{end}"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                # 有些代理忽略 Range 返回整个对象。不得把数十 GB 的栅格当作文件头读取。
                size = range_size(response.status, response.headers.get("Content-Range", ""), start, end)
                data = response.read(size + 1)
                if len(data) != size:
                    raise CogError("COG 分段长度与声明不符")
        except CogError:
            raise
        except Exception as exc:  # 网络/协议错误一律如实抛出，不静默返回空数据
            raise CogError(f"COG 读取失败（{type(exc).__name__}: {str(exc)[:120]}）") from exc
        self.requests += 1
        self.bytes_fetched += len(data)
        return data


def parse_header(data: bytes, *, read_range: Callable[[int, int], bytes] | None = None) -> CogHeader:
    """解析 TIFF 头与首个 IFD（只支持本模块声明的结构）。"""
    if len(data) < 8:
        raise CogError("COG 头部数据不足")
    byte_order = data[:2]
    if byte_order not in (b"II", b"MM"):
        raise CogError(f"不是 TIFF（byte order={byte_order!r}）")
    endian = "<" if byte_order == b"II" else ">"
    magic = struct.unpack(endian + "H", data[2:4])[0]
    if magic == 42:
        ifd_offset = struct.unpack(endian + "I", data[4:8])[0]
        # 经典 TIFF：IFD 条目数 2 字节；条目内 count 4 字节、值/偏移 4 字节
        entry_size, entry_count_fmt, entry_count_size, value_size = 12, "I", 4, 4
        ifd_count_fmt, ifd_count_size = "H", 2
    elif magic == 43:
        # BigTIFF：偏移与计数都是 64 位；条目 20 字节。
        # 阶段 14 接土壤参数（OpenLandMap SoilDB）时发现这些 COG 是 BigTIFF。
        if len(data) < 16:
            raise CogError("BigTIFF 头部数据不足")
        # BigTIFF 头：magic(43) | 偏移宽度(8) | 保留(0) | 首个 IFD 偏移(8 字节)
        offset_size, reserved = struct.unpack(endian + "HH", data[4:8])
        if offset_size != 8:
            raise CogError(f"不支持的 BigTIFF 偏移宽度（offset_size={offset_size}, reserved={reserved}）")
        ifd_offset = struct.unpack(endian + "Q", data[8:16])[0]
        # BigTIFF：IFD 条目数 8 字节；条目内 count 8 字节、值/偏移 8 字节
        entry_size, entry_count_fmt, entry_count_size, value_size = 20, "Q", 8, 8
        ifd_count_fmt, ifd_count_size = "Q", 8
    else:
        raise CogError(f"不支持的 TIFF magic={magic}（仅支持 42 / BigTIFF 43）")

    def read_values(offset: int, type_code: int, count: int) -> list:
        size = _TYPE_SIZES.get(type_code)
        fmt = _TYPE_FMT.get(type_code)
        if size is None or fmt is None:
            raise CogError(f"不支持的 TIFF 字段类型 {type_code}")
        total = size * count
        if offset + total > len(data):
            raise CogError("TIFF 字段超出已读取的头部范围")
        return list(struct.unpack(endian + fmt * count, data[offset : offset + total]))

    if ifd_offset + ifd_count_size > len(data):
        raise CogError("IFD 偏移超出头部范围")
    entry_count = struct.unpack(endian + ifd_count_fmt, data[ifd_offset : ifd_offset + ifd_count_size])[0]
    values: dict[int, list] = {}
    tables: dict[int, _TileTable] = {}
    position = ifd_offset + ifd_count_size
    # 只解析本模块用得到的标签；其余（如 Software/ImageDescription 等 ASCII 字段）直接跳过，
    # 不因为"用不到的字段类型不支持"而整体失败。
    relevant = {
        _T_IMAGE_WIDTH,
        _T_IMAGE_LENGTH,
        _T_BITS_PER_SAMPLE,
        _T_COMPRESSION,
        _T_SAMPLES_PER_PIXEL,
        _T_PREDICTOR,
        _T_TILE_WIDTH,
        _T_TILE_LENGTH,
        _T_TILE_OFFSETS,
        _T_TILE_BYTE_COUNTS,
        _T_MODEL_PIXEL_SCALE,
        _T_MODEL_TIEPOINT,
        _T_GEO_KEY_DIRECTORY,
    }
    for _ in range(entry_count):
        if position + entry_size > len(data):
            raise CogError("IFD 条目超出头部范围")
        tag, type_code = struct.unpack(endian + "HH", data[position : position + 4])
        count = struct.unpack(endian + entry_count_fmt, data[position + 4 : position + 4 + entry_count_size])[0]
        value_offset = struct.unpack(
            endian + ("Q" if value_size == 8 else "I"),
            data[position + 4 + entry_count_size : position + entry_size],
        )[0]
        position += entry_size
        if tag not in relevant:
            continue
        size = _TYPE_SIZES.get(type_code)
        if size is None or _TYPE_FMT.get(type_code) is None:
            raise CogError(f"标签 {tag} 的字段类型 {type_code} 不支持")
        if size * count <= value_size:
            raw = data[position - value_size : position]
            values[tag] = list(struct.unpack(endian + _TYPE_FMT[type_code] * count, raw[: size * count]))
        else:
            if count > 50_000_000:
                raise CogError(f"标签 {tag} 的元素个数 {count} 过大，拒绝解析")
            if tag in (_T_TILE_OFFSETS, _T_TILE_BYTE_COUNTS) and read_range is not None and value_offset + size * count > len(data):
                tables[tag] = _TileTable(read_range, value_offset, count, struct.Struct(endian + _TYPE_FMT[type_code]))
            else:
                values[tag] = read_values(value_offset, type_code, count)

    def one(tag: int, default=None):
        got = values.get(tag)
        return got[0] if got else default

    width, height = one(_T_IMAGE_WIDTH), one(_T_IMAGE_LENGTH)
    tile_width, tile_length = one(_T_TILE_WIDTH), one(_T_TILE_LENGTH)
    if not (width and height and tile_width and tile_length):
        raise CogError("缺少尺寸/瓦片标签（仅支持瓦片存储的 TIFF）")

    header = CogHeader(
        width=int(width),
        height=int(height),
        tile_width=int(tile_width),
        tile_length=int(tile_length),
        bits_per_sample=int(one(_T_BITS_PER_SAMPLE, 16)),
        compression=int(one(_T_COMPRESSION, 1)),
        predictor=int(one(_T_PREDICTOR, 1)),
        samples_per_pixel=int(one(_T_SAMPLES_PER_PIXEL, 1)),
        tile_offsets=tables.get(_T_TILE_OFFSETS) or [int(v) for v in values.get(_T_TILE_OFFSETS, [])],
        tile_byte_counts=tables.get(_T_TILE_BYTE_COUNTS) or [int(v) for v in values.get(_T_TILE_BYTE_COUNTS, [])],
        pixel_scale=tuple(values[_T_MODEL_PIXEL_SCALE][:2]) if _T_MODEL_PIXEL_SCALE in values else None,
        tiepoint=tuple(values[_T_MODEL_TIEPOINT][:6]) if _T_MODEL_TIEPOINT in values else None,
        endian=endian,
    )
    if header.samples_per_pixel != 1:
        raise CogError(f"仅支持单波段（samples_per_pixel={header.samples_per_pixel}）")
    if header.bits_per_sample not in (8, 16):
        raise CogError(f"仅支持 8/16 位（bits_per_sample={header.bits_per_sample}）")
    if header.compression != 8:
        raise CogError(f"仅支持 Deflate 压缩（compression={header.compression}）")
    if header.predictor not in (1, 2):
        raise CogError(f"仅支持 Predictor 1/2（predictor={header.predictor}）")
    if not header.tile_offsets or len(header.tile_offsets) != header.tiles_across * header.tiles_down:
        raise CogError("瓦片偏移表缺失或长度不符")
    if len(header.tile_byte_counts) != len(header.tile_offsets):
        raise CogError("瓦片长度表缺失或长度不符")
    geo_keys = values.get(_T_GEO_KEY_DIRECTORY)
    if geo_keys:
        # GeoKeyDirectory: [版本, 修订, 键数, ...]；找 ProjectedCSTypeGeoKey(3072) 或 GeographicTypeGeoKey(2048)
        for index in range(4, len(geo_keys) - 3, 4):
            key_id, tiff_tag_location, key_count, value_offset = geo_keys[index : index + 4]
            if key_id in (3072, 2048) and tiff_tag_location == 0 and key_count == 1:
                header.epsg = int(value_offset)
                break
    return header


def _undo_predictor(array: np.ndarray, predictor: int, bits_per_sample: int) -> np.ndarray:
    if predictor == 1:
        return array
    # Predictor=2：水平差分；还原 = 沿行累加（模 2^位深）
    modulus = 256 if bits_per_sample == 8 else 65536
    accumulated = np.cumsum(array.astype(np.uint32), axis=1)
    return (accumulated % modulus).astype(array.dtype)


def read_window(
    reader,
    header: CogHeader,
    col_off: int,
    row_off: int,
    width: int,
    height: int,
) -> np.ndarray:
    """读取像素窗口（uint16，未做辐射换算）。"""
    if width <= 0 or height <= 0:
        raise CogError("窗口尺寸必须为正")
    col_off = max(0, min(col_off, header.width - 1))
    row_off = max(0, min(row_off, header.height - 1))
    width = min(width, header.width - col_off)
    height = min(height, header.height - row_off)

    out = np.zeros((height, width), dtype=np.uint16)
    tile_col_start = col_off // header.tile_width
    tile_col_end = (col_off + width - 1) // header.tile_width
    tile_row_start = row_off // header.tile_length
    tile_row_end = (row_off + height - 1) // header.tile_length

    for tile_row in range(tile_row_start, tile_row_end + 1):
        for tile_col in range(tile_col_start, tile_col_end + 1):
            index = tile_row * header.tiles_across + tile_col
            offset = header.tile_offsets[index]
            count = header.tile_byte_counts[index]
            raw = reader.read_range(offset, offset + count - 1)
            try:
                payload = zlib.decompress(raw)
            except zlib.error as exc:
                raise CogError(f"瓦片解压失败（index={index}）：{exc}") from exc
            dtype = header.endian + ("u1" if header.bits_per_sample == 8 else "u2")
            pixels = np.frombuffer(payload, dtype=dtype)
            expected = header.tile_width * header.tile_length
            if pixels.size != expected:
                raise CogError(f"瓦片尺寸异常：{pixels.size} != {expected}")
            tile = pixels.reshape(header.tile_length, header.tile_width)

            # 瓦片内偏移与裁剪
            src_row0 = max(0, row_off - tile_row * header.tile_length)
            src_col0 = max(0, col_off - tile_col * header.tile_width)
            dst_row0 = max(0, tile_row * header.tile_length - row_off)
            dst_col0 = max(0, tile_col * header.tile_width - col_off)
            copy_h = min(header.tile_length - src_row0, height - dst_row0)
            copy_w = min(header.tile_width - src_col0, width - dst_col0)
            if copy_h <= 0 or copy_w <= 0:
                continue
            # 水平差分每行从头累加。单点查询无需为整张 2048² 瓦片分配累加数组。
            rows = tile[src_row0 : src_row0 + copy_h, : src_col0 + copy_w]
            decoded = _undo_predictor(rows, header.predictor, header.bits_per_sample)
            out[dst_row0 : dst_row0 + copy_h, dst_col0 : dst_col0 + copy_w] = decoded[:, src_col0:]
    return out


def open_header(reader, *, head_bytes: int = 1 << 17, max_head_bytes: int = 1 << 22) -> CogHeader:
    """读取并解析头部。

    先取 128 KiB。较大的瓦片索引按需取表项，其余头部字段最多扩展到 4 MiB。
    """
    size = head_bytes
    while True:
        try:
            return parse_header(reader.read_range(0, size - 1), read_range=reader.read_range)
        except CogError as exc:
            if "超出" not in str(exc) or size >= max_head_bytes:
                raise
            size = min(size * 4, max_head_bytes)


__all__ = [
    "CogError",
    "CogHeader",
    "HttpRangeReader",
    "open_header",
    "parse_header",
    "read_window",
]
