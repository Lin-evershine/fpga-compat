"""根据模块端口自动生成 testbench 模板。

从 HTTP 端口声明推断：
- 时钟（名字含 clk/clock）→ 生成时钟驱动
- 复位（名字含 rst/reset）→ 生成复位序列
- 其他输入 → 默认值 + 简单激励
- 输出 → 声明 wire，接到 dump
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class Port:
    name: str
    direction: str       # input/output/inout
    width: str = ""      # 如 "[15:0]"
    depth: str = ""      # 数组深度


@dataclass
class ModulePorts:
    module: str
    ports: list[Port] = field(default_factory=list)


def parse_ports(text: str, module: str | None = None) -> ModulePorts:
    """解析模块端口（ANSI 风格）。"""
    if module is None:
        m = re.search(r"^\s*module\s+(\w+)", text, re.M)
        module = m.group(1) if m else "top"

    mp = ModulePorts(module=module)
    # 只取目标模块的范围
    mods = list(re.finditer(r"^[ \t]*module[ \t]+(\w+)", text, re.M))
    body = text
    for i, m in enumerate(mods):
        if m.group(1) == module:
            start = m.start()
            end = mods[i+1].start() if i+1 < len(mods) else len(text)
            body = text[start:end]
            break
    # ANSI 端口
    pat = re.compile(
        r"^[ \t]*(input|output|inout)\b"
        r"(?:[ \t]+(?:wire|reg|logic))?"
        r"(?:[ \t]*(\[[^\]]+\]))?"
        r"[ \t]+([A-Za-z_]\w*)",
        re.M,
    )
    seen = set()
    for m in pat.finditer(body):
        direction, width, name = m.groups()
        if name in seen:
            continue
        seen.add(name)
        mp.ports.append(Port(name, direction, (width or "").strip()))
    return mp


def _is_clock(name: str) -> bool:
    n = name.lower()
    return "clk" in n or "clock" in n


def _is_reset(name: str) -> bool:
    n = name.lower()
    return "rst" in n or "reset" in n


def gen_testbench(mp: ModulePorts, clk_period_ns: int = 20,
                  stim_cycles: int = 20) -> str:
    """生成 testbench 源码。"""
    mod = mp.module
    tb = f"{mod}_tb"

    # 分离端口
    clocks = [p for p in mp.ports if p.direction == "input" and _is_clock(p.name)]
    resets = [p for p in mp.ports if p.direction == "input" and _is_reset(p.name)]
    inputs = [p for p in mp.ports if p.direction == "input"
              and p not in clocks and p not in resets]
    outputs = [p for p in mp.ports if p.direction == "output"]
    inouts = [p for p in mp.ports if p.direction == "inout"]

    lines = [
        "`timescale 1ns / 1ps",
        f"// {mod} 的 testbench（由 fpga-compat 自动生成）",
        f"module {tb};",
        "",
    ]

    # 信号声明
    for p in clocks:
        lines.append(f"    reg {p.name} = 0;")
    for p in resets:
        lines.append(f"    reg {p.name} = 1;")
    for p in inputs:
        w = p.width or ""
        lines.append(f"    reg {w + ' ' if w else ''}{p.name};")
    for p in outputs:
        w = p.width or ""
        lines.append(f"    wire {w + ' ' if w else ''}{p.name};")
    for p in inouts:
        w = p.width or ""
        lines.append(f"    wire {w + ' ' if w else ''}{p.name};")

    lines.append("")

    # 例化
    lines.append(f"    {mod} u_{mod} (")
    conns = []
    for p in mp.ports:
        conns.append(f"        .{p.name}({p.name})")
    lines.append(",\n".join(conns))
    lines.append("    );")
    lines.append("")

    # 时钟
    half = clk_period_ns // 2
    if clocks:
        c = clocks[0].name
        lines.append(f"    // {clk_period_ns}ns 周期时钟")
        lines.append(f"    always #{half} {c} = ~{c};")
        lines.append("")

    # 激励
    lines.append("    initial begin")
    lines.append(f'        $dumpfile("{tb}.vcd");')
    lines.append(f"        $dumpvars(0, {tb});")
    # 复位
    for p in resets:
        lines.append(f"        {p.name} = 1;")
    # 默认输入值
    for p in inputs:
        lines.append(f"        {p.name} = 0;")
    lines.append("")
    # 释放复位
    if resets:
        lines.append(f"        #{clk_period_ns * 4};")
        for p in resets:
            lines.append(f"        {p.name} = 0;")

    # 简单激励：给第一个输入几个值
    if inputs:
        first = inputs[0]
        lines.append("")
        lines.append(f"        // 给 {first.name} 几个测试值")
        for v in ("0", "1", "2'h1", "2'h2", "4'hF"):
            lines.append(f"        #{clk_period_ns * 4}; {first.name} = {v};")

    lines.append("")
    lines.append(f"        #{clk_period_ns * stim_cycles};")
    lines.append("        $display(\"仿真结束\");")
    lines.append("        $finish;")
    lines.append("    end")
    lines.append("")
    lines.append("endmodule")
    return "\n".join(lines) + "\n"


def gen_from_file(path, module: str | None = None, clk_period_ns: int = 20) -> str:
    """从文件读源码生成 tb。"""
    from pathlib import Path
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    mp = parse_ports(text, module)
    return gen_testbench(mp, clk_period_ns)
