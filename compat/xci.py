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
    """解析 clk_wiz 的 .xci，返回接口全集与每个输出的频率。

    ## 为什么频率必须用物理参数算

    Vivado 的文本频率字段在 IP 未重新生成/被手改时会互相矛盾：
    lab12 实测 `CLKOUT1_ACTUAL_FREQ=100`、`OUT_FREQ=25`、`REQUESTED=25`，
    而 MMCM 物理参数 MULT_F=9.125 / DIVCLK=1 / CLKIN1=10ns（100MHz）
    → VCO=912.5MHz，`CLKOUT1_DIVIDE=1` → 真实 912.5MHz。三个文本全错。

    所以：**物理参数优先**
        fout = fin × CLKFBOUT_MULT_F / DIVCLK_DIVIDE / CLKOUT{i}_DIVIDE(_F)
    文本字段只作交叉校验，冲突时记 warning。

    ## 编号规则

    - 参数 0-based：`C_CLKOUT0_*` .. `C_CLKOUT7_*`
    - 端口 1-based：`clk_out1` .. `clk_out8`
    - `C_NUM_OUT_CLKS` 决定真正存在几个输出（lab12 = 1）

    返回 dict（含 interface 全集、outputs、unused_outputs、warnings）；
    不是 clk_wiz 或无有效输入频率时返回 None。
    """
    import re
    from pathlib import Path

    txt = Path(path).read_text(encoding="utf-8", errors="replace")
    if "clk_wiz" not in txt:
        return None

    # 精确判型：componentRef name 必须是 clk_wiz
    m = re.search(r'componentRef[^>]*name="([^"]+)"', txt)
    if not m or m.group(1) != "clk_wiz":
        return None

    params: dict[str, str] = {}
    for mm in re.finditer(
            r'referenceId="MODELPARAM_VALUE\.([A-Z0-9_]+)">([^<]*)<', txt):
        params[mm.group(1)] = mm.group(2).strip()

    def fnum(key: str) -> float | None:
        raw = params.get(key)
        if not raw:
            return None
        try:
            v = float(raw)
        except ValueError:
            return None
        return v if v > 0 else None

    # ---- 输入频率 ----
    fin = fnum("C_PRIM_IN_FREQ")
    period = fnum("C_MMCM_CLKIN1_PERIOD")
    if fin is None and period:
        fin = 1000.0 / period
    if fin is None or fin <= 0:
        return None

    warnings: list[str] = []
    if fin and period and abs(fin - 1000.0 / period) > 0.01:
        warnings.append(
            f"C_PRIM_IN_FREQ={fin} 与 CLKIN1_PERIOD={period}ns "
            f"({1000.0 / period:.3f}MHz) 矛盾，用前者")

    # ---- VCO ----
    mult = fnum("C_MMCM_CLKFBOUT_MULT_F")
    divclk = fnum("C_MMCM_DIVCLK_DIVIDE") or 1.0
    vco = (fin * mult / divclk) if mult else None

    # ---- 输出个数（C_NUM_OUT_CLKS 才是权威）----
    n_out = 1
    raw_n = params.get("C_NUM_OUT_CLKS")
    if raw_n:
        try:
            n_out = int(float(raw_n))
        except ValueError:
            pass
    n_out = max(1, min(8, n_out))

    outputs = []
    for i in range(n_out):                       # 只有前 n_out 个输出存在
        port = f"clk_out{i + 1}"                  # 端口 1-based
        used_raw = params.get(f"C_CLKOUT{i}_USED")
        if used_raw is not None and used_raw != "1":
            continue                              # 显式标了不用就跳过

        # 物理频率
        div = fnum(f"C_MMCM_CLKOUT{i}_DIVIDE_F") or fnum(f"C_MMCM_CLKOUT{i}_DIVIDE")
        phys = (vco / div) if (vco and div) else None

        # 文本字段（仅交叉校验/后备）
        texts: dict[str, float] = {}
        for key in ("ACTUAL_FREQ", "OUT_FREQ", "REQUESTED_OUT_FREQ"):
            v = fnum(f"C_CLKOUT{i}_{key}")
            if v:
                texts[key] = v

        if phys:
            fout, source = phys, "physical"
            bad = [f"{k}={v:g}" for k, v in texts.items()
                   if abs(v - phys) > max(0.01, phys * 0.001)]
            if bad:
                warnings.append(
                    f"{port}: 物理值 {phys:.3f}MHz 与文本字段 "
                    f"{'、'.join(bad)} 矛盾，用物理值")
        elif texts:
            # 没有 MMCM 物理参数（如 PLL 另一套参数），退回文本
            for key, src in (("ACTUAL_FREQ", "actual"),
                             ("OUT_FREQ", "out"),
                             ("REQUESTED_OUT_FREQ", "requested")):
                if key in texts:
                    fout, source = texts[key], src
                    break
            else:
                continue
        else:
            continue

        outputs.append({
            "port": port,
            "name": port,
            "fout_mhz": round(fout, 4),
            "used": True,
            "freq_source": source,
        })

    if not outputs:
        return None

    # ---- 端口全集 ----
    input_name = params.get("C_PRIMARY_PORT") or "clk_in1"
    reset_low = params.get("C_RESET_LOW") == "1"
    reset_name = params.get("C_RESET_PORT") or ("resetn" if reset_low else "reset")
    locked_name = params.get("C_LOCKED_PORT") or "locked"

    interface = {input_name: "input", reset_name: "input",
                 locked_name: "output"}
    for o in outputs:
        interface[o["port"]] = "output"

    unused = [f"clk_out{i + 1}" for i in range(n_out)
              if f"clk_out{i + 1}" not in {o["port"] for o in outputs}]

    return {
        "module": Path(path).stem,
        "component": "clk_wiz",
        "fin_mhz": round(fin, 4),
        "vco_mhz": round(vco, 3) if vco else None,
        "input_name": input_name,
        "reset_name": reset_name,
        "reset_active_low": reset_low,
        "locked_name": locked_name,
        "outputs": outputs,
        "unused_outputs": unused,
        "ports": interface,
        "warnings": warnings,
    }


def is_clk_wiz(path: str) -> bool:
    """精确判断：componentRef name == clk_wiz（不靠子串，避免误判 BRAM 等）。"""
    try:
        from pathlib import Path
        import re
        txt = Path(path).read_text(encoding="utf-8", errors="replace")
        m = re.search(r'componentRef[^>]*name="([^"]+)"', txt)
        return bool(m and m.group(1) == "clk_wiz")
    except Exception:
        return False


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
