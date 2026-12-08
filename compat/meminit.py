"""把参数化的 $readmemh 固定成可解析的绝对路径（Yosys 兼容层）。

## 问题

```verilog
module unified_ram #(parameter INIT_FILE = "") (...);
    initial begin
        for (i = 0; i < 16384; i = i + 1) mem[i] = 32'd0;
        if (INIT_FILE != "") $readmemh(INIT_FILE, mem);
    end
```

Yosys 的 `$readmemh` 在 `read_verilog` 的 AST 解析阶段就执行，那时层次化参数
覆盖（`lab11_core_v4 #(.INIT_FILE("../sw/v4_image.hex"))`）还没发生，模块内
`INIT_FILE` 仍是默认值 `""`。于是 `if ("" != "")` 被常数折叠成假，整句
`$readmemh` 被消除——BRAM 的 INIT 全零，程序 ROM 空。

Vivado 先 elaborate（参数传播）再综合，所以没有这个问题。

## 做法

综合前把源文件复制到临时目录并改写：

- `if (INIT_FILE != "") $readmemh(INIT_FILE, mem);`
  → `$readmemh("/abs/path/v4_image.hex", mem);`
- `$readmemh(FONT_FILE, mem);`（无 if 包裹，参数默认值非空）
  → `$readmemh("/abs/path/font.hex", mem);`

路径解析按 Vivado 语义：先相对**声明该 $readmemh 的文件目录**探测，再相对
**工程根**探测，取第一个存在的文件。原文件一个字节不改，临时文件只在本次
综合内有效。
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

# if (PARAM != "") $readmemh(PARAM, mem)
_IF_READMEMH = re.compile(
    r'if\s*\(\s*(\w+)\s*!=\s*""\s*\)\s*(\$readmemh\s*\(\s*)\1\s*,')

# $readmemh(PARAM, mem) —— 无 if 包裹
_PLAIN_READMEMH = re.compile(r'\$readmemh\s*\(\s*(\w+)\s*,')

# for (i = 0; i < N; i = i + 1) mem[i] = 0;   ← 紧邻 readmemh 前的零初始化
_FOR_ZERO = re.compile(
    r'for\s*\(\s*(\w+)\s*=\s*0\s*;\s*\1\s*<\s*[^;)]+;\s*\1\s*=\s*\1\s*\+\s*1\s*\)'
    r'\s*[A-Za-z_]\w*\s*\[\s*\1\s*\]\s*=[^;]*;')


def _param_strings(sources: list[Path]) -> tuple[dict[str, str], dict[str, str]]:
    """收集工程里 参数名 -> 非空字符串默认值。

    返回 (localparam_map, parameter_map)。localparam 是顶层实例化处的
    覆盖值（如 top 里 `localparam INIT_FILE = "../sw/v4_image.hex"`），
    优先级必须高于模块内 `parameter INIT_FILE = "../sw/shell.hex"` 的旧默认值。
    """
    localp: dict[str, str] = {}
    param: dict[str, str] = {}
    pat = re.compile(
        r'\b(parameter|localparam)\b[^=;]*?\b(\w+)\s*=\s*"([^"]*)"')
    for p in sources:
        try:
            text = p.read_text()
        except OSError:
            continue
        for m in pat.finditer(text):
            kw, name, val = m.group(1), m.group(2), m.group(3)
            if not val:
                continue
            if kw == "localparam":
                localp.setdefault(name, val)
            else:
                param.setdefault(name, val)
    return localp, param


def _resolve(value: str, decl_dir: Path, project_root: Path) -> Path | None:
    """按 Vivado 语义探测 .hex 的真实位置。

    依次尝试：相对声明文件目录、相对工程根、相对声明文件目录的父目录。
    """
    cand = Path(value)
    if cand.is_absolute():
        return cand if cand.exists() else None
    for base in (decl_dir, project_root, decl_dir.parent):
        try:
            p = (base / cand).resolve()
        except OSError:
            continue
        if p.is_file():
            return p
    return None


def _normalize_hex(path: Path) -> Path | None:
    """把 64 位格式的 hex 规范成 32 位连续格式。

    Vivado 某些流程为 64 位 mem 生成的 hex 形如：

        @00000000
        00010137      ← 低 32 位（指令）
        00000000      ← 高 32 位（全 0）
        @00000001
        80010113
        00000000

    读进 32 位 mem 时，`@N` 块的第二行会写到 N+1，而 `@N+1` 的第一行又
    覆盖 N+1——Vivado 靠「后写覆盖」恰好得到正确的连续程序，但 Yosys 处理
    上千个重叠的 meminit 单元时会错乱（INIT 全 1/数据扩散）。

    这里把它改写成标准的连续格式（只有一个 @0 + 每块第一行），Yosys 就能
    正确提取。返回临时文件路径；不是这种格式则返回 None。
    """
    try:
        raw = path.read_text()
    except OSError:
        return None
    lines = [l.strip() for l in raw.splitlines() if l.strip()]
    if not lines or not lines[0].startswith("@"):
        return None

    blocks: list[tuple[int, list[str]]] = []
    cur: tuple[int, list[str]] | None = None
    for l in lines:
        if l.startswith("@"):
            try:
                addr = int(l[1:], 16)
            except ValueError:
                return None
            cur = (addr, [])
            blocks.append(cur)
        elif cur is not None:
            cur[1].append(l)
    if len(blocks) < 2:
        return None

    two_row = [b for b in blocks if len(b[1]) == 2]
    if len(two_row) < len(blocks) * 0.9:
        return None                      # 不是「每块两行」格式
    if not all(set(b[1][1]) <= {"0"} for b in two_row):
        return None                      # 第二行不全是 0，不是 64 位高位
    addrs = [b[0] for b in blocks]
    if addrs != list(range(len(blocks))):
        return None                      # 地址不连续，不处理（保守）

    out = ["@00000000"] + [b[1][0] for b in blocks]
    tmpdir = Path(tempfile.mkdtemp(prefix="fpga-compat-hex-"))
    target = tmpdir / f"{path.stem}_norm.hex"
    target.write_text("\n".join(out) + "\n")
    return target


def _resolve_hex(value: str, decl_dir: Path, project_root: Path) -> tuple[Path | None, bool]:
    """解析 .hex 路径并（必要时）规范化。返回 (路径, 是否规范化过)。"""
    found = _resolve(value, decl_dir, project_root)
    if not found:
        return None, False
    norm = _normalize_hex(found)
    if norm is not None:
        return norm, True
    return found, False


def patch_sources(sources: list[Path], project_root: Path,
                  tag: str = "meminit") -> tuple[list[Path], list[str]]:
    """把参数化 $readmemh 改写成绝对路径，返回 (新文件列表, 日志行)。

    没有 $readmemh 或无法解析路径的文件原样返回，不做任何改动。
    临时文件写在系统临时目录，调用方退出即弃。
    """
    localp, paramp = _param_strings(sources)
    tmpdir = Path(tempfile.mkdtemp(prefix="fpga-compat-meminit-"))
    out: list[Path] = []
    logs: list[str] = []

    for p in sources:
        try:
            text = p.read_text()
        except OSError:
            out.append(p)
            continue
        if "$readmemh" not in text:
            out.append(p)
            continue

        changed: list[str] = []
        local_pat = re.compile(
            r'\b(?:parameter|localparam)\b[^=;]*?\b(\w+)\s*=\s*"([^"]*)"')
        local_params = {m.group(1): m.group(2) for m in local_pat.finditer(text)}

        def value_of(name: str) -> str:
            # 优先级：本文件默认值 > 顶层 localparam 覆盖 > 模块 parameter
            return (local_params.get(name)
                    or localp.get(name)
                    or paramp.get(name) or "")

        # 1) if (P != "") $readmemh(P, ...) → $readmemh("abs", ...)
        def repl_if(m: re.Match) -> str:
            name = m.group(1)
            val = value_of(name)
            if not val:
                return m.group(0)
            resolved, normalized = _resolve_hex(val, p.parent, project_root)
            if not resolved:
                return m.group(0)
            changed.append(f"{name}={resolved}" + ("（已规范化）" if normalized else ""))
            return f'{m.group(2)}"{resolved}",'

        text2 = _IF_READMEMH.sub(repl_if, text)

        # 2) 剩下的裸 $readmemh(P, ...)（参数默认值非空时）
        def repl_plain(m: re.Match) -> str:
            name = m.group(1)
            val = value_of(name)
            if not val:
                return m.group(0)
            resolved, normalized = _resolve_hex(val, p.parent, project_root)
            if not resolved:
                return m.group(0)
            changed.append(f"{name}={resolved}" + ("（已规范化）" if normalized else ""))
            return f'$readmemh("{resolved}",'

        text2 = _PLAIN_READMEMH.sub(repl_plain, text2)

        # 3) 删掉 readmemh 之前紧邻的 for 零初始化循环。
        #    Yosys 会把 for 展开成 N 个零赋值，压过 $readmemh 的数据，
        #    导致 BRAM INIT 全零。删掉它：readmemh 未覆盖的尾部区域
        #    本来就是 BRAM 默认值 0，语义等价。
        if changed and '$readmemh("' in text2:
            rm_pos = text2.find('$readmemh("')
            last_for = None
            for mm in _FOR_ZERO.finditer(text2):
                if mm.end() <= rm_pos:
                    last_for = mm
            if last_for is not None:
                text2 = text2[:last_for.start()] + text2[last_for.end():]
                logs_extra = "（并移除等价的 for 零初始化）"
            else:
                logs_extra = ""
        else:
            logs_extra = ""

        if not changed:
            out.append(p)
            continue

        target = tmpdir / p.name
        n = 1
        while target.exists():
            target = tmpdir / f"{p.stem}.{n}{p.suffix}"
            n += 1
        target.write_text(text2)
        out.append(target)
        logs.append(f"[初始化] {p.name}: " + "、".join(changed) + logs_extra)

    return out, logs


def find_readmemh_issues(sources: list[Path]) -> list[str]:
    """只检查不修改：列出会被 Yosys 丢弃初始化的 $readmemh。"""
    localp, paramp = _param_strings(sources)
    issues: list[str] = []
    for p in sources:
        try:
            text = p.read_text()
        except OSError:
            continue
        if "$readmemh" not in text:
            continue
        local_pat = re.compile(
            r'\b(?:parameter|localparam)\b[^=;]*?\b(\w+)\s*=\s*"([^"]*)"')
        local_params = {m.group(1): m.group(2) for m in local_pat.finditer(text)}
        for m in _IF_READMEMH.finditer(text):
            name = m.group(1)
            v = (local_params.get(name)
                 or localp.get(name)
                 or paramp.get(name) or "")
            if not v:
                issues.append(
                    f"{p.name}: if ({name} != \"\") $readmemh —— "
                    f"参数无字符串默认值，Yosys 会丢弃该初始化")
    return issues
