"""Vivado .coe → $readmemh 格式转换。

.coe 格式:
    memory_initialization_radix=16;
    memory_initialization_vector=
    00002503,
    00000593,
    ...;

也支持 radix=2 和 radix=10。
"""
from __future__ import annotations

import re


def coe_to_hex(coe_path: str, hex_path: str, pad_to: int | None = None) -> int:
    """转换并返回写入的行数。pad_to 会在末尾补 0 到指定行数（Yosys 需要完整初始化）。"""
    text = open(coe_path, "r", encoding="utf-8", errors="replace").read()

    m = re.search(r"memory_initialization_radix\s*=\s*(\d+)\s*;", text)
    radix = int(m.group(1)) if m else 16
    if radix not in (2, 8, 10, 16):
        raise ValueError(f"不支持的 radix={radix}")

    m = re.search(r"memory_initialization_vector\s*=(.*?);", text, re.S)
    if not m:
        raise ValueError(f"{coe_path}: 找不到 memory_initialization_vector")
    body = m.group(1)

    values = []
    for tok in re.split(r"[,\s]+", body):
        tok = tok.strip()
        if not tok:
            continue
        if radix == 16:
            values.append(tok)
        else:
            values.append(format(int(tok, radix), "x"))

    if pad_to is not None and len(values) < pad_to:
        values += ["0"] * (pad_to - len(values))

    with open(hex_path, "w", encoding="utf-8") as f:
        f.write("\n".join(values) + "\n")
    return len(values)


def infer_width(coe_path: str) -> int:
    """从 .coe 的值的最大宽度推断数据位宽（向上取到 8 的倍数）。"""
    text = open(coe_path, "r", encoding="utf-8", errors="replace").read()
    m = re.search(r"memory_initialization_radix\s*=\s*(\d+)\s*;", text)
    radix = int(m.group(1)) if m else 16
    m = re.search(r"memory_initialization_vector\s*=(.*?);", text, re.S)
    if not m:
        return 32
    best = 0
    for tok in re.split(r"[,\s]+", m.group(1)):
        tok = tok.strip()
        if not tok:
            continue
        try:
            v = int(tok, radix)
        except ValueError:
            continue
        best = max(best, v.bit_length())
    best = max(best, 1)
    return ((best + 7) // 8) * 8


def mif_to_hex(mif_path: str, hex_path: str, pad_to: int | None = None) -> int:
    """Vivado .mif (Memory Initialization File) → $readmemh 格式。

    MIF 格式：
        WIDTH=32;
        DEPTH=65536;
        ADDRESS_RADIX=HEX;
        DATA_RADIX=HEX;
        CONTENT BEGIN
          0000 : 00002503;
          ...
        END;
    """
    import re
    text = open(mif_path, "r", encoding="utf-8", errors="replace").read()

    # 读 WIDTH/DEPTH/DATA_RADIX
    w = re.search(r"WIDTH\s*=\s*(\d+)", text, re.I)
    radix = re.search(r"DATA_RADIX\s*=\s*(\w+)", text, re.I)
    radix_val = (radix.group(1) if radix else "HEX").upper()
    base = {"HEX": 16, "DEC": 10, "BIN": 2, "OCT": 8}.get(radix_val, 16)

    # 读 CONTENT BEGIN...END
    m = re.search(r"CONTENT\s+BEGIN(.*?)END", text, re.S | re.I)
    if m:
        body = m.group(1)
    else:
        # 纯二进制行格式（每行只有数据，无头无地址）
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if lines and all(set(ln) <= {"0", "1"} for ln in lines):
            out = [format(int(ln, 2), "x") for ln in lines]
            if pad_to and len(out) < pad_to:
                out += ["0"] * (pad_to - len(out))
            with open(hex_path, "w", encoding="utf-8") as f:
                f.write("\n".join(out) + "\n")
            return len(out)
        raise ValueError(f"{mif_path}: 找不到 CONTENT BEGIN...END，也不是纯二进制格式")

    values = {}
    for line in body.splitlines():
        line = line.strip()
        if not line or line.startswith("--"):
            continue
        # addr : data ;
        mm = re.match(r"([0-9A-Fa-f]+)\s*:\s*([0-9A-Fa-f?]+)\s*;", line)
        if mm:
            try:
                addr = int(mm.group(1), 16)
                val = mm.group(2)
                if "?" in val:
                    continue
                values[addr] = format(int(val, base), "x")
            except ValueError:
                continue

    if not values:
        raise ValueError(f"{mif_path}: 没有解析到数据")

    max_addr = max(values)
    out = []
    for i in range(max_addr + 1):
        out.append(values.get(i, "0"))
    if pad_to and len(out) < pad_to:
        out += ["0"] * (pad_to - len(out))

    with open(hex_path, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    return len(out)


def convert_to_hex(init_path: str, hex_path: str, pad_to: int | None = None) -> int:
    """自动识别 .coe / .mif 并转换。"""
    from pathlib import Path
    p = Path(init_path)
    if p.suffix.lower() == ".mif":
        return mif_to_hex(init_path, hex_path, pad_to)
    return coe_to_hex(init_path, hex_path, pad_to)
