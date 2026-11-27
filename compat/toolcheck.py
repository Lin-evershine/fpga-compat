"""工具链检测：启动时检查必需的工具是否可用。

如果缺失，给出下载/配置指引。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass
class ToolStatus:
    name: str
    path: Path | None
    ok: bool
    hint: str = ""


def _find_in(tools: Path, rel: str) -> Path | None:
    p = tools / rel
    return p if p.exists() else None


def check(tools_dir: Path) -> list[ToolStatus]:
    """检查工具链是否完整。"""
    results = []

    # yosys
    yosys = _find_in(tools_dir, ".toolchain/oss-cad-suite/bin/yosys")
    results.append(ToolStatus(
        "yosys", yosys, yosys is not None,
        "从 https://github.com/YosysHQ/oss-cad-suite-build/releases 下载 oss-cad-suite"
    ))

    # nextpnr-himbaechel
    npr = _find_in(tools_dir, "nextpnr/build/nextpnr-himbaechel")
    results.append(ToolStatus(
        "nextpnr-himbaechel", npr, npr is not None,
        "编译 openXC7/nextpnr（需要 boost/eigen）"
    ))

    # prjxray fasm2frames
    f2f = _find_in(tools_dir, "prjxray/utils/fasm2frames.py")
    results.append(ToolStatus(
        "prjxray (fasm2frames)", f2f, f2f is not None,
        "git clone https://github.com/f4pga/prjxray"
    ))

    # prjxray-db
    db = tools_dir / "prjxray-db"
    db_ok = (db / "artix7").exists() if db.exists() else False
    results.append(ToolStatus(
        "prjxray-db (artix7)", db if db_ok else None, db_ok,
        "git clone https://github.com/f4pga/prjxray-db"
    ))

    # xc7frames2bit
    f2b = _find_in(tools_dir, "prjxray/build/tools/xc7frames2bit")
    results.append(ToolStatus(
        "xc7frames2bit", f2b, f2b is not None,
        "编译 prjxray 的 C++ 工具（cmake --build build --target xc7frames2bit）"
    ))

    # openFPGALoader
    ofl = _find_in(tools_dir, ".toolchain/oss-cad-suite/bin/openFPGALoader")
    results.append(ToolStatus(
        "openFPGALoader", ofl, ofl is not None,
        "包含在 oss-cad-suite 里"
    ))

    # iverilog
    iver = _find_in(tools_dir, ".toolchain/oss-cad-suite/bin/iverilog")
    results.append(ToolStatus(
        "iverilog", iver, iver is not None,
        "包含在 oss-cad-suite 里"
    ))

    return results


def summary(results: list[ToolStatus]) -> str:
    """生成可读的检测结果。"""
    ok = [r for r in results if r.ok]
    bad = [r for r in results if not r.ok]
    lines = [f"工具链检测：{len(ok)}/{len(results)} 就绪"]
    if bad:
        lines.append("")
        lines.append("缺失：")
        for r in bad:
            lines.append(f"  ✗ {r.name}")
            if r.hint:
                lines.append(f"     {r.hint}")
    return "\n".join(lines)
