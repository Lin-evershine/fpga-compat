"""解析 Vivado .xci 文件，提取 Block Memory Generator 参数。

.xci 是 SPIRIT XML 格式，参数在 configurableElementValue 里，
referenceId 形如 MODELPARAM_VALUE.C_READ_WIDTH_A。
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field


@dataclass
class BramParams:
    """Block Memory Generator 的关键参数。"""

    instance: str = ""
    mem_type: str = "0"            # C_MEM_TYPE: 0=单口RAM 1=简单双口RAM 2=真双口RAM 3=单口ROM 4=双口ROM
    read_width_a: int = 32
    write_width_a: int = 32
    read_width_b: int = 32
    write_width_b: int = 32
    read_depth_a: int = 16384
    write_depth_a: int = 16384
    read_depth_b: int = 16384
    write_depth_b: int = 16384
    read_latency_a: int = 1
    read_latency_b: int = 1
    addra_width: int = 14
    addrb_width: int = 14
    has_ena: bool = True
    has_enb: bool = True
    has_rsta: bool = False
    has_rstb: bool = False
    common_clk: bool = False
    init_file: str = ""            # C_INIT_FILE 的路径
    init_file_name: str = ""       # C_INIT_FILE_NAME（.coe/.mif）
    load_init: bool = False
    byte_size: int = 8
    algorithm: str = ""
    prim_type: str = ""
    raw: dict = field(default_factory=dict)


def _get(params: dict, key: str, default=None):
    return params.get(key, default)


def _bool(v) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes")


def parse_xci(path: str) -> BramParams:
    """解析 .xci，返回 BramParams。非 blk_mem_gen 的 IP 会抛 ValueError。"""
    tree = ET.parse(path)
    root = tree.getroot()
    ns = {
        "spirit": "http://www.spiritconsortium.org/XMLSchema/SPIRIT/1685-2009",
    }

    # 找 componentRef，确认是 blk_mem_gen
    comp = root.find(".//spirit:componentRef", ns)
    if comp is None:
        raise ValueError(f"{path}: 找不到 componentRef")
    comp_name = comp.get("{http://www.spiritconsortium.org/XMLSchema/SPIRIT/1685-2009}name", "")
    if comp_name != "blk_mem_gen":
        raise ValueError(f"{path}: 不是 blk_mem_gen（实际是 {comp_name}）")

    # 收集所有参数
    params: dict[str, str] = {}
    for el in root.iter("{http://www.spiritconsortium.org/XMLSchema/SPIRIT/1685-2009}configurableElementValue"):
        rid = el.get("{http://www.spiritconsortium.org/XMLSchema/SPIRIT/1685-2009}referenceId", "")
        if rid.startswith("MODELPARAM_VALUE."):
            params[rid[len("MODELPARAM_VALUE."):]] = (el.text or "").strip()

    inst_el = root.find(".//spirit:instanceName", ns)

    def num(key, default):
        v = params.get(key, "")
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return default

    return BramParams(
        instance=inst_el.text if inst_el is not None else "",
        mem_type=str(num("C_MEM_TYPE", 0)),
        read_width_a=num("C_READ_WIDTH_A", 32),
        write_width_a=num("C_WRITE_WIDTH_A", 32),
        read_width_b=num("C_READ_WIDTH_B", 32),
        write_width_b=num("C_WRITE_WIDTH_B", 32),
        read_depth_a=num("C_READ_DEPTH_A", 16384),
        write_depth_a=num("C_WRITE_DEPTH_A", 16384),
        read_depth_b=num("C_READ_DEPTH_B", 16384),
        write_depth_b=num("C_WRITE_DEPTH_B", 16384),
        read_latency_a=num("C_READ_LATENCY_A", 1),
        read_latency_b=num("C_READ_LATENCY_B", 1),
        addra_width=num("C_ADDRA_WIDTH", 14),
        addrb_width=num("C_ADDRB_WIDTH", 14),
        has_ena=_bool(params.get("C_HAS_ENA", "1")),
        has_enb=_bool(params.get("C_HAS_ENB", "1")),
        has_rsta=_bool(params.get("C_HAS_RSTA", "0")),
        has_rstb=_bool(params.get("C_HAS_RSTB", "0")),
        common_clk=_bool(params.get("C_COMMON_CLK", "0")),
        init_file=params.get("C_INIT_FILE", ""),
        init_file_name=params.get("C_INIT_FILE_NAME", ""),
        load_init=_bool(params.get("C_LOAD_INIT_FILE", "0")),
        byte_size=num("C_BYTE_SIZE", 8),
        algorithm=params.get("C_ALGORITHM", ""),
        prim_type=params.get("C_PRIM_TYPE", ""),
        raw=params,
    )


def is_blk_mem_gen(path: str) -> bool:
    """快速判断是不是 blk_mem_gen。"""
    try:
        tree = ET.parse(path)
    except ET.ParseError:
        return False
    ns = {"spirit": "http://www.spiritconsortium.org/XMLSchema/SPIRIT/1685-2009"}
    comp = tree.getroot().find(".//spirit:componentRef", ns)
    if comp is None:
        return False
    return comp.get("{http://www.spiritconsortium.org/XMLSchema/SPIRIT/1685-2009}name", "") == "blk_mem_gen"
