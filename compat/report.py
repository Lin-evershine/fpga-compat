"""解析 nextpnr 的 .rpt（JSON）和 Yosys 的输出，提取资源/时序信息。"""
from __future__ import annotations

import json
import re
from pathlib import Path


def parse_nextpnr_report(path: Path) -> dict:
    """解析 nextpnr --report 输出的 JSON。

    返回 {fmax: {clock: {achieved, constraint}}, utilization: {type: used}, critical_paths: n}
    """
    try:
        d = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return {}

    out = {"fmax": {}, "utilization": {}, "critical_paths": 0}

    # fmax
    for clk, v in (d.get("fmax") or {}).items():
        if isinstance(v, dict):
            out["fmax"][clk] = {
                "achieved": v.get("achieved"),
                "constraint": v.get("constraint"),
            }

    # utilization（nextpnr 的 rpt 里可能在顶层或 utilization 键下）
    util = d.get("utilization") or d.get("device_utilisation") or {}
    if isinstance(util, dict):
        for k, v in util.items():
            if isinstance(v, dict):
                used = v.get("used", v.get("Used"))
                if used is not None:
                    out["utilization"][k] = used
            elif isinstance(v, int):
                out["utilization"][k] = v

    # critical paths 数量
    cp = d.get("critical_paths") or []
    out["critical_paths"] = len(cp) if isinstance(cp, list) else 0
    out["_raw_keys"] = list(d.keys())
    return out


def parse_yosys_stats(log_text: str) -> dict:
    """从 Yosys 日志里提取资源统计。"""
    stats = {}
    for line in log_text.splitlines():
        m = re.match(r"\s+(Number of cells|Number of wires|Number of public wires):\s+(\d+)", line)
        if m:
            stats[m.group(1)] = int(m.group(2))
        m = re.match(r"\s+(Number of memories|Est\. number of LCs):\s+(\d+)", line)
        if m:
            stats[m.group(1)] = int(m.group(2))
    return stats


def format_report(rep: dict) -> str:
    """格式化成可读文本。"""
    lines = []
    if rep.get("fmax"):
        lines.append("时序（Fmax）:")
        for clk, v in rep["fmax"].items():
            ach, con = v.get("achieved"), v.get("constraint")
            if ach is not None and con is not None:
                ok = "PASS" if ach >= con else "FAIL"
                lines.append(f"  {clk}: {ach:.2f} MHz (约束 {con} MHz) [{ok}]")
            else:
                lines.append(f"  {clk}: {ach}")
    if rep.get("utilization"):
        lines.append("资源占用:")
        want = ("SLICE_LUTX", "SLICE_FFX", "RAMB36E1_RAMB36E1", "CARRY4", "IOB33_OUTBUF", "IOB33_INBUF_EN")
        for k in want:
            if k in rep["utilization"]:
                lines.append(f"  {k}: {rep['utilization'][k]}")
        for k, v in rep["utilization"].items():
            if k not in want:
                lines.append(f"  {k}: {v}")
    if rep.get("critical_paths"):
        lines.append(f"关键路径数: {rep['critical_paths']}")
    return "\n".join(lines) if lines else "（没有可解析的报告）"
