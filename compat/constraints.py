"""约束适配：把 Vivado 工程里的约束「翻译」成 nextpnr 能理解的样子。

背景：
- nextpnr-himbaechel 的 XDC 解析器只认 `set_property` / `create_clock` /
  `set_multicycle_path`；`set_clock_groups`、`set_false_path` 会被忽略（无害）。
- 更关键：Vivado 会为 MMCM 输出自动生成时钟（`clk_out1_clk_wiz_*`），
  nextpnr 不会——于是 clk_wiz 的输出被当成默认 12MHz 时序，时序驱动布局
  会往错误的方向优化，甚至布局失败。

本模块的做法：
1. 从工程 RTL 里找出 clk_wiz 例化的输出端口 → 顶层 net 名；
2. 从 .xci 解析出每个输出的真实频率（本工具已有该信息）；
3. 把用户所有 .xdc + 自动生成的 create_clock 合并到**临时目录**的
   一个文件里，只喂给 nextpnr。

**用户的 .xdc 一个字节都不改**，临时文件在工程目录外，
导出的 zip 里自然不会包含它，Vivado 侧完全不受影响。
"""
from __future__ import annotations

import re
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass
class ClockNet:
    net: str
    freq_mhz: float
    origin: str          # 来源说明，写进注释方便排查

    @property
    def period_ns(self) -> float:
        return 1000.0 / self.freq_mhz


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    text = re.sub(r"//[^\n]*", "", text)
    return text


def _find_instance_body(text: str, module: str) -> list[str]:
    """找出 `<module> <inst> ( ... );` 的括号内文本（可能多个实例）。"""
    bodies = []
    # 模块名后跟实例名再跟左括号；允许参数化 `#(...)` 形式
    pat = re.compile(
        r"\b" + re.escape(module) + r"\b\s*(?:#\s*\([^;]*?\)\s*)?(\w+)\s*\(",
        re.S,
    )
    for m in pat.finditer(text):
        start = text.find("(", m.end() - 1)
        if start < 0:
            continue
        # 括号配对
        depth = 0
        for i in range(start, len(text)):
            ch = text[i]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    bodies.append(text[start + 1:i])
                    break
    return bodies


def _port_connections(body: str) -> dict[str, str]:
    """解析 `.port(net)` 形式的连接。"""
    conns = {}
    for m in re.finditer(r"\.(\w+)\s*\(\s*([^()]*?)\s*\)", body):
        conns[m.group(1)] = m.group(2).strip()
    return conns


def find_clock_net(user_sources: list[Path],
                   ip_clock_ports: dict[str, list[dict]],
                   warnings: list[str] | None = None) -> list[ClockNet]:
    """找出 clk_wiz 输出在顶层连接到的 net 名。

    ip_clock_ports: {模块名: [{"port": "clk_out1", "fout_mhz": 25.0}, ...]}

    `.xci` 文件名与 RTL 里的模块名不一定相同（例化名更不一定）。精确匹配
    失败时退回「模块名含 clk_wiz + 端口名匹配」的启发式，并记一条 warning，
    避免静默漏掉时钟约束。
    """
    warn = warnings if warnings is not None else []
    found: dict[str, ClockNet] = {}

    def _take(module_label: str, ports: list[dict], body: str, src: Path) -> None:
        conns = _port_connections(body)
        for p in ports:
            if not p.get("used", True):
                continue
            name = p.get("port") or p.get("name")
            net = conns.get(name)
            if not net:
                continue
            # 只接受简单标识符（不是 1'b0、不是表达式、不是位选）
            if not re.fullmatch(r"[A-Za-z_]\w*", net):
                continue
            freq = float(p.get("fout_mhz") or 0)
            if freq <= 0:
                continue
            if net not in found:
                found[net] = ClockNet(
                    net=net, freq_mhz=freq,
                    origin=f"{module_label}.{name}（{src.name}）",
                )

    for src in user_sources:
        try:
            text = _strip_comments(src.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue

        for module, ports in ip_clock_ports.items():
            # 1) 精确按模块名找例化
            hit = False
            if module in text:
                for body in _find_instance_body(text, module):
                    _take(module, ports, body, src)
                    hit = True
            if hit:
                continue
            # 2) 降级：模块名含 clk_wiz（不区分大小写）的例化
            for m in re.finditer(r"\b([A-Za-z_]\w*clk_wiz\w*)\b", text, re.I):
                cand = m.group(1)
                if cand in ip_clock_ports:
                    continue
                bodies = _find_instance_body(text, cand)
                for body in bodies:
                    before = len(found)
                    _take(cand, ports, body, src)
                    if len(found) > before:
                        warn.append(
                            f"clk_wiz 模块名'{module}'在{src.name}里没找到，"
                            f"已按'{cand}'匹配")
                        hit = True
                        break
                if hit:
                    break
    return list(found.values())


def build_merged_xdc(xdc_files: list[Path], clocks: list[ClockNet]) -> str:
    """把用户约束 + 自动时钟约束拼成一份 nextpnr 可读的 XDC 文本。

    自动补充的 create_clock 会跳过「用户 xdc 里已经约束过的同 net」——
    nextpnr 对同一 net 的重复 create_clock 会报 error。
    """
    parts = [
        "## 由 fpga-compat 合并生成（仅供 nextpnr 使用，不写回工程）",
        f"## 来源约束文件：{', '.join(p.name for p in xdc_files)}",
        "",
    ]
    user_nets: set[str] = set()
    for f in xdc_files:
        try:
            body = f.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:      # 读不到就跳过，不让构建因此失败
            parts.append(f"## ---- {f.name} ----")
            parts.append(f"## (读取失败: {exc})")
            parts.append("")
            continue
        parts.append(f"## ---- {f.name} ----")
        parts.append(body)
        parts.append("")
        # 记录用户已约束的 net，避免重复 create_clock
        for m in re.finditer(
                r"create_clock[^;\n]*\[\s*get_nets\s+"
                r"(?:\{[^}]*\}|([A-Za-z_][\w.]*(?:\[\d+\])?))",
                body):
            if m.group(1):
                user_nets.add(m.group(1))

    if clocks:
        skipped = [c for c in clocks if c.net in user_nets]
        clocks = [c for c in clocks if c.net not in user_nets]
        if skipped:
            parts.append(
                "## 用户 xdc 已约束，跳过自动补充："
                + "、".join(c.net for c in skipped))
            parts.append("")

    if clocks:
        parts.append("## ---- 自动补充：Vivado 会为 MMCM 输出建时钟，nextpnr 不会 ----")
        for c in clocks:
            parts.append(
                f"## {c.origin}: {c.net} @ {c.freq_mhz:g} MHz"
            )
            parts.append(f"create_clock -period {c.period_ns:.3f} [get_nets {c.net}];")
        parts.append("")

    return "\n".join(parts)


def write_temp_xdc(xdc_files: list[Path], clocks: list[ClockNet],
                   tag: str = "nextpnr") -> tuple[Path, list[ClockNet]]:
    """写到系统临时目录（不在工程里），返回路径和实际注入的时钟。"""
    content = build_merged_xdc(xdc_files, clocks)
    outdir = Path(tempfile.mkdtemp(prefix="fpga-compat-"))
    out = outdir / f"{tag}.xdc"
    out.write_text(content, encoding="utf-8")
    return out, clocks
