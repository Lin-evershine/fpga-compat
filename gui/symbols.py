"""Verilog 符号索引：从源码提取模块、端口、信号、参数，供大纲视图使用。

按模块分组，每个符号带位宽、数组深度、来源文件。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Symbol:
    name: str
    kind: str              # module/input/output/inout/wire/reg/parameter/localparam/assign
    line: int
    width: str = ""        # 例如 "16" 或 "[15:0]"
    depth: str = ""        # 数组深度，例如 "0:1023"
    source: str = ""       # 来源文件名
    detail: str = ""       # 附加信息（如例化名）

    def display(self) -> str:
        parts = [self.name]
        if self.detail:
            parts.append(f"as {self.detail}")
        if self.width:
            parts.append(f"[{self.width}]")
        if self.depth:
            parts.append(f"[{self.depth}]")
        if self.source:
            parts.append(f"({self.source})")
        return " ".join(parts)


@dataclass
class ModuleSymbols:
    module: str
    file: str
    symbols: list[Symbol] = field(default_factory=list)


# ---- 解析用的正则 ----

# module 声明（可能带参数列表）
_RE_MODULE = re.compile(r"^[ \t]*module[ \t]+(\w+)", re.M)

# ANSI 端口：input [15:0] switch, 或 input wire [7:0] a,b
_RE_PORT = re.compile(
    r"^\s*(input|output|inout)\b"
    r"(?:[ \t]+(?:wire|reg|logic))?"
    r"(?:\s*\[([^\]]+)\])?"
    r"[ \t]+([A-Za-z_]\w*(?:[ \t]*,[ \t]*[A-Za-z_]\w*)*)",
    re.M,
)

# 非 ANSI 端口：input a;
_RE_PORT_PLAIN = re.compile(r"^\s*(input|output|inout)\s+([A-Za-z_]\w*)\s*[;,]", re.M)

# wire/reg：wire [7:0] a, b;  reg [0:1023] mem [0:15];
_RE_NET = re.compile(
    r"^\s*(wire|reg|logic)\b"
    r"(?:\s*\[([^\]]+)\])?"
    r"[ \t]+([A-Za-z_]\w*(?:[ \t]*,[ \t]*[A-Za-z_]\w*)*)"
    r"(?:[ \t]*\[([^\]]+)\])?",
    re.M,
)

# parameter/localparam：parameter WIDTH = 8;
_RE_PARAM = re.compile(r"^[ \t]*(parameter|localparam)\b[ \t]+(\w+)[ \t]*=", re.M)

# assign
_RE_ASSIGN = re.compile(r"^[ \t]*assign[ \t]+([A-Za-z_]\w*)", re.M)

# 模块例化：module_name instance_name (
_RE_INST = re.compile(r"^[ \t]*([A-Za-z_]\w*)[ \t]+([A-Za-z_]\w*)[ \t]*\(", re.M)

# 例化时要排除的关键字（不是模块名）
_NOT_MODULE = {
    "module", "endmodule", "input", "output", "inout", "wire", "reg", "logic",
    "always", "initial", "assign", "if", "else", "case", "endcase", "for",
    "while", "repeat", "forever", "function", "task", "begin", "end",
    "parameter", "localparam", "generate", "endgenerate", "genvar",
    "posedge", "negedge", "or", "and", "not", "default", "unique",
}


def parse_file(path: Path) -> list[ModuleSymbols]:
    text = path.read_text(encoding="utf-8", errors="replace")
    return parse_text(text, path)


def parse_text(text: str, path: Path) -> list[ModuleSymbols]:
    """按模块切分，返回每个模块的符号列表。"""
    src = path.name
    modules: list[ModuleSymbols] = []

    # 找所有 module 的位置
    mod_matches = list(_RE_MODULE.finditer(text))
    if not mod_matches:
        return modules

    for idx, m in enumerate(mod_matches):
        mod_name = m.group(1)
        start = m.start()
        end = mod_matches[idx + 1].start() if idx + 1 < len(mod_matches) else len(text)
        body = text[start:end]

        ms = ModuleSymbols(module=mod_name, file=src)
        ms.symbols.append(Symbol("module " + mod_name, "module", _line_of(text, start), source=src))

        # 端口（ANSI）
        for pm in _RE_PORT.finditer(body):
            kind = pm.group(1)
            width = (pm.group(2) or "").strip()
            names = [n.strip() for n in pm.group(3).split(",")]
            line = _line_of(text, start + pm.start())
            for n in names:
                if n:
                    ms.symbols.append(Symbol(n, kind, line, width=width, source=src))

        # 端口（非 ANSI）
        for pm in _RE_PORT_PLAIN.finditer(body):
            if any(s.name == pm.group(2) for s in ms.symbols):
                continue
            ms.symbols.append(Symbol(pm.group(2), pm.group(1),
                                      _line_of(text, start + pm.start()), source=src))

        # 信号
        for nm in _RE_NET.finditer(body):
            kind = nm.group(1)
            width = (nm.group(2) or "").strip()
            names = [n.strip() for n in nm.group(3).split(",")]
            depth = (nm.group(4) or "").strip()
            line = _line_of(text, start + nm.start())
            for n in names:
                if not n:
                    continue
                # 跳过端口重复
                if any(s.name == n and s.kind in ("input", "output", "inout") for s in ms.symbols):
                    continue
                ms.symbols.append(Symbol(n, kind, line, width=width, depth=depth, source=src))

        # 参数
        for pm in _RE_PARAM.finditer(body):
            ms.symbols.append(Symbol(pm.group(2), pm.group(1),
                                      _line_of(text, start + pm.start()), source=src))

        # assign
        for am in _RE_ASSIGN.finditer(body):
            ms.symbols.append(Symbol(am.group(1), "assign",
                                      _line_of(text, start + am.start()), source=src))

        # 例化（module 组显示被引用的模块）
        for im in _RE_INST.finditer(body):
            mname, iname = im.group(1), im.group(2)
            if mname in _NOT_MODULE:
                continue
            # 跳过 module 声明行
            if im.start() <= 12 and mname == mod_name:
                continue
            ms.symbols.append(Symbol(mname, "instance",
                                      _line_of(text, start + im.start()),
                                      source=src, detail=iname))

        ms.symbols.sort(key=lambda s: (s.line, s.kind))
        modules.append(ms)

    return modules


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1
