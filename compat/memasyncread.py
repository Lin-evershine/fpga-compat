"""检测「组合异步读」的存储阵列（Vivado 可能推断成 BRAM 后读语义改变）。

## 问题

```verilog
assign rd_data = mem[rd_ptr];      // 组合异步读
```

Vivado 可能把这个数组推断成 **BRAM**。BRAM 只有**同步读**，综合器会插一级
寄存器把异步读变同步读——下游采样时拿到的是**上一拍的旧值**（通常是存储
初值），表现为「读出的数据晚一拍 / 恒为 0」。

Yosys + nextpnr 通常不强行推 BRAM（或保持 LUTRAM），所以**同一套 RTL 在
两条路径上行为不同**：开源链正常，Vivado 侧出错。

lab12 真实案例（2026-12-08）：`uart_fifo` 的 512×8 组合异步读被 Vivado 推成
RAMB18×2，串口下载到第 256 字节本该回 `.`（0x2E）却回了 0x00；同一 RTL 走
Yosys+nextpnr 则下载/复位/定时中断全通。

## 与另外两类 BRAM 风险的关系

- `memreset.py`：复位清零长循环 → **BRAM 推不出来**（触发器暴涨）
- `meminit.py`：参数化 `$readmemh` → **INIT 读不到**（ROM 全零）
- 本模块：组合异步读 → **推出来了但读语义变了**（读晚一拍/旧值）

三者方向不同，不要混为一谈。本模块**只读**，报而不改。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

# 数组声明：reg [7:0] mem [0:511];  /  reg [7:0] mem [512];  /  logic ...
_DECL_RE = re.compile(
    r"\b(?:reg|logic|wire)\s*(?:\[[^\]]*\]\s*)?(\w+)\s*\[\s*([^\]]+?)\s*\]\s*;")

# 组合异步读的**起点**：assign <out> = <mem> [
# 下标内容用括号配对提取（mem[rd_ptr[AW-1:0]] 的内层 ] 不能用正则截断）
_ASYNC_READ_HEAD = re.compile(r"\bassign\s+(\w+)\s*=\s*(\w+)\s*\[")

# RamStyle 属性：(* ram_style = "distributed" *) reg [7:0] mem [0:511];
_RAM_STYLE_RE = re.compile(
    r'\(\*\s*ram_style\s*=\s*"(\w+)"\s*\*\)\s*(?:reg|logic)\s*(?:\[[^\]]*\]\s*)?(\w+)')


@dataclass
class AsyncRead:
    """一处组合异步读。"""

    file: Path
    line: int
    mem_name: str
    out_name: str
    index: str
    ram_style: str = ""        # "" / "distributed" / "block"
    depth_expr: str = ""

    @property
    def declared_distributed(self) -> bool:
        """已显式声明 ram_style="distributed" → Vivado 不会推 BRAM。"""
        return self.ram_style == "distributed"

    @property
    def declared_block(self) -> bool:
        """显式声明 block → 用户自己知道会推 BRAM。"""
        return self.ram_style == "block"

    @property
    def reason(self) -> str:
        if self.declared_distributed:
            return "已声明 ram_style=distributed，Vivado 不推 BRAM，无此风险"
        if self.declared_block:
            return "已声明 ram_style=block，用户已明确要 BRAM（异步读语义需自证）"
        return ("组合异步读：Vivado 可能推断成 BRAM 并插同步读，"
                "下游会读到上一拍的旧值")


def _strip_comments(text: str) -> str:
    """只去注释、保留字符串与换行（行号不变）。"""
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"),
                  text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


def _blank_strings(text: str) -> str:
    """把字符串内容换成空格（防字符串里的伪代码被误当语法），保留长度。"""
    return re.sub(r'"(?:\\.|[^"\\])*"',
                  lambda m: '"' + " " * (len(m.group(0)) - 2) + '"', text)


def _module_span(text: str, pos: int) -> tuple[str, int, int]:
    """pos 所在 module 的 (名字, 起点, 终点)。"""
    mods = list(re.finditer(r"\bmodule\s+(\w+)", text))
    start = None
    for m in mods:
        if m.start() < pos:
            start = m
    if not start:
        return "", -1, -1
    em = re.search(r"\bendmodule\b", text[start.end():])
    end = start.end() + em.end() if em else len(text)
    return start.group(1), start.start(), end


def analyze_file(path: Path) -> list[AsyncRead]:
    """扫描一个文件，返回组合异步读列表（不含已声明 distributed 的）。"""
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    # ram_style 是字符串属性值，必须在「清空字符串」之前提取
    uncommented = _strip_comments(raw)
    styles: dict[str, str] = {}      # 名字 → ram_style
    for m in _RAM_STYLE_RE.finditer(uncommented):
        styles[m.group(2)] = m.group(1).lower()

    text = _blank_strings(uncommented)

    # 收集所有数组声明
    arrays: dict[str, str] = {}      # 名字 → depth 表达式
    for m in _DECL_RE.finditer(text):
        arrays[m.group(1)] = m.group(2).strip()

    out: list[AsyncRead] = []
    for m in _ASYNC_READ_HEAD.finditer(text):
        out_name, mem_name = m.group(1), m.group(2)
        if mem_name not in arrays:
            continue                  # 不是数组下标（可能是普通位选）
        # 括号配对提取 mem[...] 的下标内容
        depth, j = 1, m.end()
        while j < len(text) and depth:
            if text[j] == "[":
                depth += 1
            elif text[j] == "]":
                depth -= 1
            j += 1
        if depth != 0:
            continue                  # 括号不配对，放弃
        idx = text[m.end():j - 1].strip()
        # 下标后必须紧跟 ;（否则不是纯组合异步读，可能是别的东西）
        if not re.match(r"\s*;", text[j:]):
            continue
        style = styles.get(mem_name, "")
        line = text.count("\n", 0, m.start()) + 1
        out.append(AsyncRead(
            file=path, line=line, mem_name=mem_name, out_name=out_name,
            index=idx, ram_style=style, depth_expr=arrays[mem_name],
        ))
    return out


def analyze_project(sources: list[Path]) -> list[AsyncRead]:
    out: list[AsyncRead] = []
    for p in sources:
        out.extend(analyze_file(p))
    return out


def format_report(items: list[AsyncRead], show_ok: bool = False) -> str:
    """生成给人看的报告。默认只列有风险的（未声明 distributed 的）。"""
    risky = [it for it in items if not it.declared_distributed]
    if not show_ok:
        items = risky
    if not items:
        return "未发现组合异步读的存储阵列。"
    lines = [f"发现 {len(items)} 处组合异步读的存储阵列（Vivado 可能推成 BRAM）："]
    for it in items:
        mark = "⚠️" if not it.declared_distributed else "·"
        lines.append(f"  {mark} {it.file.name}:{it.line}  "
                     f"{it.out_name} = {it.mem_name}[{it.index}]  "
                     f"（深度 {it.depth_expr}）")
        lines.append(f"      {it.reason}")
    if risky:
        lines.append("")
        lines.append("  为什么只在 Vivado 侧出问题：BRAM 只有同步读，综合器会插一级")
        lines.append("  寄存器把异步读变同步读，下游拿到的是上一拍的旧值；")
        lines.append("  Yosys + nextpnr 通常保持 LUTRAM/异步读，所以开源链可能正常。")
        lines.append("  处理方式（二选一，由你决定）：")
        lines.append('    · 加 (* ram_style = "distributed" *) 强制 LUTRAM（不改功能语义）')
        lines.append("    · 改成显式同步读（读地址打一拍，功能要相应调整）")
    return "\n".join(lines)
