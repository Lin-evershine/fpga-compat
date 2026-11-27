"""VCD（Value Change Dump）解析。

VCD 是 iverilog/vvp 生成的波形格式。这里只解析常用部分：
- 时间刻度（timescale）
- 变量声明（$var）
- 值变化（标量/向量）

输出结构：
    Waveform = {
        "timescale": "1ns",
        "signals": [{"name": "...", "id": "!", "width": 32, "scope": "tb.cpu"}],
        "changes": {signal_id: [(time, value), ...]},
        "end_time": int,
    }
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Signal:
    name: str
    id: str
    width: int
    scope: str = ""


@dataclass
class Waveform:
    timescale: str = "1ns"
    signals: list[Signal] = field(default_factory=list)
    changes: dict[str, list[tuple[int, str]]] = field(default_factory=dict)
    end_time: int = 0

    def signal_names(self) -> list[str]:
        return [f"{s.scope}.{s.name}" if s.scope else s.name for s in self.signals]


def parse_vcd(path: Path, max_signals: int = 500) -> Waveform:
    wf = Waveform()
    text = path.read_text(encoding="utf-8", errors="replace")

    # 时间刻度
    m = re.search(r"\$timescale\s+([^\s$]+)\s*\$end", text)
    if m:
        wf.timescale = m.group(1)

    # 变量声明
    scope_stack: list[str] = []
    var_pat = re.compile(r"\$var\s+(\w+)\s+(\d+)\s+(\S+)\s+([^\s$]+)")
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("$scope"):
            parts = line.split()
            if len(parts) >= 3:
                scope_stack.append(parts[2])
        elif line.startswith("$upscope"):
            if scope_stack:
                scope_stack.pop()
        elif line.startswith("$enddefinitions"):
            break
    # 重新扫描 $var（带 scope 上下文）
    scope_stack = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("$scope"):
            parts = line.split()
            if len(parts) >= 3:
                scope_stack.append(parts[2])
            continue
        if line.startswith("$upscope"):
            if scope_stack:
                scope_stack.pop()
            continue
        m = var_pat.match(line)
        if m:
            kind, width, sid, name = m.groups()
            if len(wf.signals) < max_signals:
                wf.signals.append(Signal(name, sid, int(width), ".".join(scope_stack)))

    known = {s.id for s in wf.signals}

    # 值变化
    cur_time = 0
    time_pat = re.compile(r"#(\d+)")
    scalar_pat = re.compile(r"([01xzXZ])(\S+)")
    vector_pat = re.compile(r"b([01xzXZ]+)\s+(\S+)")

    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        mt = time_pat.match(line)
        if mt:
            cur_time = int(mt.group(1))
            if cur_time > wf.end_time:
                wf.end_time = cur_time
            continue
        if line.startswith("$") or line.startswith("#"):
            continue
        mv = vector_pat.match(line)
        if mv:
            val, sid = mv.groups()
            if sid in known:
                wf.changes.setdefault(sid, []).append((cur_time, val))
            continue
        ms = scalar_pat.match(line)
        if ms:
            val, sid = ms.groups()
            if sid in known:
                wf.changes.setdefault(sid, []).append((cur_time, val))

    return wf


def value_at(wf: Waveform, sig_id: str, t: int) -> str:
    """取某信号在时刻 t 的值。"""
    changes = wf.changes.get(sig_id, [])
    last = "x"
    for ct, val in changes:
        if ct <= t:
            last = val
        else:
            break
    return last
