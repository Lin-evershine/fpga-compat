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
