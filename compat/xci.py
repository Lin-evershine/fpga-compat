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


def parse_clk_wiz(path: str) -> dict | None:
    """解析 clk_wiz 的 .xci。

    返回 {fin_mhz, outputs: [{fout_mhz, name}], input_name, reset_name}。
    """
    import re
    from pathlib import Path
    txt = Path(path).read_text(encoding="utf-8", errors="replace")
    if "clk_wiz" not in txt:
        return None

    def get(key: str) -> str | None:
        m = re.search(r'referenceId="MODELPARAM_VALUE\.' + key + r'">([^<]*)<', txt)
        return m.group(1) if m else None

    period = get("C_MMCM_CLKIN1_PERIOD") or get("C_PRIM_IN_FREQ")
    if not period:
        return None
    try:
        if get("C_MMCM_CLKIN1_PERIOD"):
            fin = 1000.0 / float(period)
        else:
            fin = float(period)       # PRIM_IN_FREQ 是 MHz
    except ValueError:
        return None

    outputs = []
    # Vivado 的编号从 CLKOUT1 开始
    for i in range(1, 9):
        used = get(f"C_CLKOUT{i}_USED")
        freq = get(f"C_CLKOUT{i}_REQUESTED_OUT_FREQ")
        # CLKOUT1 总是存在（默认输出），CLKOUT2+ 需要 USED=1
        if i == 1 or (used and used.strip() == "1"):
            if freq:
                try:
                    outputs.append({"fout_mhz": float(freq), "name": f"clk_out{i}"})
                except ValueError:
                    pass
    if not outputs:
        # 回退：用 MMCM 参数算 CLKOUT0
        mult = get("C_MMCM_CLKFBOUT_MULT_F")
        div = get("C_MMCM_CLKOUT0_DIVIDE_F")
        if mult and div:
            try:
                outputs.append({"fout_mhz": fin * float(mult) / float(div),
                                "name": "clk_out1"})
            except ValueError:
                pass
    if not outputs:
        return None

    # Vivado clk_wiz 默认低有效复位（端口名 resetn）
    reset_name = "reset" if get("C_RESET_ACTIVE_LOW") == "0" else "resetn"
    return {
        "fin_mhz": fin,
        "outputs": outputs,
        "input_name": "clk_in1" if get("C_PRIM_SOURCE") != "No buffer" else "clk_in1",
        "reset_name": reset_name,
    }


def is_clk_wiz(path: str) -> bool:
    return parse_clk_wiz(path) is not None


def is_fifo_generator(path: str) -> bool:
    from pathlib import Path
    txt = Path(path).read_text(encoding="utf-8", errors="replace")
    return "fifo_generator" in txt


def parse_fifo_generator(path: str) -> dict | None:
    """解析 fifo_generator 的 .xci。

    返回 {width, depth, sync, fwft}，失败返回 None。
    """
    import re
    from pathlib import Path
    txt = Path(path).read_text(encoding="utf-8", errors="replace")
    if "fifo_generator" not in txt:
        return None

    def get(key: str, default=None):
        m = re.search(r'referenceId="MODELPARAM_VALUE\.' + key + r'">([^<]*)<', txt)
        return m.group(1) if m else default

    din = get("C_DIN_WIDTH")
    dout = get("C_DOUT_WIDTH", din)
    wr_depth = get("C_WR_DEPTH")
    rd_depth = get("C_RD_DEPTH", wr_depth)
    common = get("C_COMMON_CLOCK", "1")
    fwft = get("C_FIRST_WORD_FALL_THROUGH", "0")

    try:
        width = int(dout or din or 8)
        depth = int(rd_depth or wr_depth or 16)
    except (TypeError, ValueError):
        return None
    return {
        "width": width,
        "depth": depth,
        "sync": str(common).strip() in ("1", "true", "TRUE"),
        "fwft": str(fwft).strip() in ("1", "true", "TRUE"),
    }
