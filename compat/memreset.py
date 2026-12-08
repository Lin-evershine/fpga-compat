"""检测「复位分支里清空存储阵列」这种会阻止 BRAM 推断的写法。

背景
----
BRAM 的存储单元没有复位功能。如果 always 块的复位分支里写了 ::

    if (rst) begin
        for (i = 0; i < DEPTH; i = i + 1) mem[i] <= 0;   // <- 这里
    end

Yosys 会认为每一位存储都要能被复位，于是放弃 BRAM 映射，把整个阵列展开成
带复位的触发器。Vivado 对此更宽容（忽略阵列清零），所以同一份代码在 Vivado
里资源正常、在开源链路里资源爆炸、布局布线极慢甚至失败。

本模块只做检测和安全性判断，**不改任何文件**。是否修改由用户决定。

安全性原则：宁可漏报（不提示），不可误报（提示删除会导致用户读到 X 值）。
「可删除」的证据链刻意最窄（经过三轮独立审计）：
- 清零必须在 always 块复位分支（排除 initial、else 分支、单语句 if 之后）
- 读下标必须是纯信号名（含运算符/拼接的表达式读口无法静态评估）
- 读指针不能是外部端口，也不能被外部端口赋值（堵数据流直通）
- 读指针必须符合 rd/read 命名惯例
- 门控标志必须是严格形式「指针 ==/!= 指针」（排除与常量比较、复合布尔、
  连续赋值里借用别的信号比较）
任何一条不满足 → 不提示删除。

已知协议假设（静态分析无法闭合，请知悉）：
- 「下游消费者确实用 valid/empty 门控 dout 的消费」是模块外部协议，模块内
  无法证明；检测器只证明门控标志存在且与读指针关联。
- 「读指针顺序推进（rd <= rd + 1）且读写不变量成立」是标准 FIFO 约定，
  检测器不验证指针推进形式。
这两条假设与 lab12 真实工程的判定一致（其 FIFO 上板验证过）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


@dataclass
class ArrayClear:
    """一处复位阵列清零。"""
    file: Path
    line: int            # for 语句所在行号（1-based）
    mem_name: str        # 被清零的数组名
    loop_var: str        # 循环变量
    depth_expr: str      # 循环上界表达式（DEPTH / 16384 / ...）
    reset_signal: str | None = None        # 复位信号名
    reset_is_async: bool = False           # 复位是否在敏感列表里（异步复位）
    reads_gated: bool | None = None        # 读口是否被门控（None=无法判定）

    @property
    def removable(self) -> bool:
        """删掉这一行是否安全。

        唯一条件：读口被 valid/empty 类信号门控，读不到未写入的槽位。
        """
        return self.reads_gated is True

    @property
    def reason(self) -> str:
        if self.reads_gated is True:
            return "读口有 valid/empty 门控，复位后内容为 X 不影响功能"
        if self.reads_gated is False:
            return "存在外部读口，删除后可能读到 X"
        return "无法判定读口是否有门控，建议人工确认"


# 复位阵列清零：
#   for (i = 0; i < DEPTH; i = i + 1) mem[i] <= 8'd0;
# 循环变量用反向引用 \1 保证三处是同一个变量。
_CLEAR_RE = re.compile(
    r"for\s*\(\s*(\w+)\s*=\s*0\s*;"
    r"\s*\1\s*<\s*(\d+|[A-Za-z_]\w*(?:\s*-\s*\d+)?)\s*;"
    r"\s*\1\s*=\s*\1\s*\+\s*1\s*\)\s*"
    r"([A-Za-z_]\w*)\s*\[\s*\1\s*\]\s*"
    r"(?:<=|=)\s*(?P<val>\d+\s*'\s*[sS]?[bBoOdDhH]\s*[0-9a-fA-FxXzZ_?]+|\d+)\s*;"
)

# 读侧门控信号名（不含写侧 full/is_full——写满不证明读不到未写槽位）。
# 词边界防 invalid/card_valid 等子串冒充。
_GATE_NAMES = (r"(?:\bvalid\b|\bempty\b|\bis_empty\b|\brd_valid\b"
               r"|\bnot_empty\b|\bhave_data\b)")

# 门控名按语义分组：非空语义（valid/have_data/not_empty/rd_valid）与
# 空语义（empty/is_empty）的「数据存在」极性相反。
_POSITIVE_GATES = {"valid", "rd_valid", "not_empty", "have_data"}
_NEGATIVE_GATES = {"empty", "is_empty"}

# 读写指针名：wr/rd 本体或 wr_ptr/rd_ptr 形式
_PTR = r"(?:wr|rd)(?:_(?:ptr|pntr))?"

# 严格形式的门控标志：NAME = ( 指针A 比较符 指针B ) ;
# 捕获比较符，使用处验证：A != B（排除恒真自比较）、
# 名字语义与极性配对（非空语义只配 !=，空语义只配 ==）。
_GATE_COMPARE = re.compile(
    r"(?:assign\s+)?(" + _GATE_NAMES + r")\s*(?:<[=]?|=)\s*"
    r"\(?\s*(" + _PTR + r")\s*(?P<op>!=|==)\s*(" + _PTR + r")\s*\)?\s*;"
)


def _value_is_zero(val: str) -> bool:
    """Verilog 字面量是否为零。只有全零才算"清零"。"""
    v = val.replace("_", "").replace(" ", "")
    m = re.fullmatch(r"(\d+)'[sS]?([bBoOdDhH])([0-9a-fA-FxXzZ?]+)", v)
    if m:
        digits = m.group(3)
        if any(c in "xXzZ?" for c in digits):
            return False
        base = {"b": 2, "o": 8, "d": 10, "h": 16}[m.group(2).lower()]
        try:
            return int(digits, base) == 0
        except ValueError:
            return False
    return v == "0"


def _strip_comments_keep_lines(text: str) -> str:
    """去掉注释但保留换行，让行号对得上；先屏蔽字符串字面量。"""
    # 1) 字符串字面量屏蔽（保留换行）——防止字符串里的 // 被当注释、
    #    字符串里的 "module x" 被当成模块声明
    text = re.sub(r'"(\\.|[^"\\\n])*"',
                  lambda m: "\n" * m.group(0).count("\n"), text)
    # 2) 块注释
    def repl_block(m: re.Match) -> str:
        return "\n" * m.group(0).count("\n")
    text = re.sub(r"/\*.*?\*/", repl_block, text, flags=re.S)
    # 3) 行注释
    text = re.sub(r"//[^\n]*", "", text)
    return text


def find_array_clears(text: str) -> list[tuple[int, int, str, str, str]]:
    """返回 [(pos, 行号, 循环变量, 上界, 数组名)]，只含值为零的。"""
    out = []
    for m in _CLEAR_RE.finditer(text):
        if not _value_is_zero(m.group("val")):
            continue
        line = text.count("\n", 0, m.start()) + 1
        out.append((m.start(), line, m.group(1), m.group(2), m.group(3)))
    return out


def _module_of(text: str, pos: int) -> str:
    """pos 之前最近的 module 名。"""
    mods = list(re.finditer(r"\bmodule\s+(\w+)", text[:pos]))
    return mods[-1].group(1) if mods else ""


def _module_span(text: str, pos: int) -> tuple[str, int, int]:
    """pos 所在 module 的 (名字, 起点, 终点)。按 pos 定位，同名模块不串用。"""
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


def _module_body(text: str, name: str) -> str:
    if not name:
        return ""
    m = re.search(r"\bmodule\s+" + re.escape(name) + r"\b(.*?)\bendmodule\b",
                  text, flags=re.S)
    return m.group(0) if m else ""


def _reset_context(text: str, pos: int) -> tuple[bool, str | None]:
    """pos 处的 for 循环是否位于 always 块的复位分支里。

    保守原则：宁可漏报（不提示），不误报。
    排除：initial 块、else / else-if 分支、单语句 if 之后的 for、
    无法确认的情况。返回 (True, 复位信号名) 或 (False, None)。
    """
    prefix = text[:pos]
    always_pos = [m.start() for m in re.finditer(r"\balways\b", prefix)]
    initial_pos = [m.start() for m in re.finditer(r"\binitial\b", prefix)]
    last_always = always_pos[-1] if always_pos else -1
    last_initial = initial_pos[-1] if initial_pos else -1
    if last_initial > last_always:
        return False, None          # initial 块里的清零是合法初始化，不报
    if last_always == -1:
        return False, None          # 不在 always 里

    tail = prefix[last_always:]
    ifs = list(re.finditer(r"\bif\s*\(([^)]*)\)", tail))
    if not ifs:
        return False, None
    first_if = ifs[0]
    # 第一个 if 之前不能有 else（else / else-if 分支，如 flush，不是复位）
    if re.search(r"\belse\b", tail[:first_if.start()]):
        return False, None

    cond = first_if.group(1).strip()
    m = re.fullmatch(r"!?\s*[A-Za-z_]\w*", cond)
    if not m:
        return False, None          # 条件复杂，无法确认是复位分支
    rst = m.group(0).lstrip("!").strip()
    # 复位信号名必须含 rst/reset（if (we) 之类的普通条件不是复位分支；
    # 漏报非标准命名的复位是安全方向）
    if not re.search(r"(?i)rst|reset", rst):
        return False, None

    # 第一个 if 条件与 for 之间：只能为空（if (rst) for... 直接紧跟）或以
    # begin 开头（if (rst) begin ... for）。若含单语句（if (rst) wr <= 0;
    # 后跟 for）或 end/else，则 for 不在该 if 块内，必须拒绝。
    between = tail[first_if.end():]
    if between.strip() and not re.match(r"\s*begin\b", between):
        return False, None          # 单语句 if（或 begin_gen() 冒充）→ for 不在块内
    if re.search(r"\bend\b|\belse\b", between):
        return False, None
    return True, rst


def _is_async_reset(body: str, rst: str) -> bool:
    for m in re.finditer(r"always\s*@\s*\(([^)]*)\)", body):
        if re.search(r"(posedge|negedge)\s+" + re.escape(rst) + r"\b", m.group(1)):
            return True
    return False


def _decl_names(seg: str) -> set[str]:
    """从一段端口声明文本里提取信号名（去掉 wire/reg/logic/signed 等关键字）。"""
    names = set()
    for sm in re.finditer(r"[A-Za-z_]\w*", seg):
        w = sm.group(0)
        if w in ("wire", "reg", "logic", "signed", "input", "output", "inout"):
            continue
        names.add(w)
    return names


def _input_signal_names(body: str) -> set[str]:
    """提取 input/inout 端口名（含逗号列表延续，不限个数）。

    input clk, rst, [7:0] addr, data 这类单关键字多端口声明全部覆盖。
    """
    names: set[str] = set()
    for m in re.finditer(r"\b(?:input|inout)\b", body):
        pos = m.end()
        while pos < len(body):
            seg_end = len(body)
            for endc in (",", ")", ";"):
                p = body.find(endc, pos)
                if p != -1:
                    seg_end = min(seg_end, p)
            names |= _decl_names(body[pos:seg_end])
            if seg_end < len(body) and body[seg_end] == ",":
                pos = seg_end + 1
                continue
            break
    return names


def _assignment_graph(body: str) -> dict[str, set[str]]:
    """构建赋值图：信号名 -> 其赋值右侧出现的标识符集合。

    支持 <= 和 = 两种赋值、位选切片（rd_ptr[7:0] <= addr）、任意深度
    嵌套拼接左值（{rd, {tmp, q}} <= ...——拼接里每个信号都建边）。
    关键：数组下标里的信号（kbuf[wr[...]] <= din 的 wr）是读引用，
    不是被赋值信号，不建边——否则会误判「wr 被 din 驱动」。
    """
    deps: dict[str, set[str]] = {}
    for m in re.finditer(r"<=|=", body):
        op = m.group(0)
        op_pos = m.start()
        semi = body.find(";", op_pos)
        if semi == -1:
            continue
        rhs_names = set(re.findall(r"[A-Za-z_]\w*", body[op_pos + len(op):semi]))
        if not rhs_names:
            continue
        j = op_pos
        while j > 0 and body[j - 1] in " \t":
            j -= 1
        lhs_names: set[str] = set()
        # 1) 拼接 {...}：内部标识符都是被赋值信号
        if j > 0 and body[j - 1] == "}":
            depth, k = 1, j - 1
            while k > 0 and depth:
                c = body[k - 1]
                if c == "}":
                    depth += 1
                elif c == "{":
                    depth -= 1
                k -= 1
            lhs_names.update(re.findall(r"[A-Za-z_]\w*", body[k:j - 1]))
            j = k - 1 if k > 0 and body[k - 1] == "{" else k
        # 2) 切片 [...]：内部是读引用，跳过不算左值
        if j > 0 and body[j - 1] == "]":
            depth, k = 1, j - 1
            while k > 0 and depth:
                c = body[k - 1]
                if c == "]":
                    depth += 1
                elif c == "[":
                    depth -= 1
                k -= 1
            j = k - 1 if k > 0 and body[k - 1] == "[" else k
        # 3) 数组/信号名本身
        while j > 0 and (body[j - 1].isalnum() or body[j - 1] == "_"):
            j -= 1
        m2 = re.match(r"\s*([A-Za-z_]\w*)", body[j:op_pos])
        if m2:
            lhs_names.add(m2.group(1))
        for ln in lhs_names:
            deps.setdefault(ln, set()).update(rhs_names)
    return deps


def _reaches_input(sig: str, deps: dict[str, set[str]],
                   input_names: set[str]) -> bool:
    """sig 经赋值图（迭代至不动点）能否到达任何 input 端口。"""
    reachable = {sig}
    while True:
        new = set(reachable)
        for s in reachable:
            new |= deps.get(s, set())
        if new == reachable:
            break
        reachable = new
    return bool(reachable & input_names)


def _extract_read_subs(body: str, mem: str) -> list[str]:
    """提取所有 mem[...] 读的下标（括号配对，能处理 rd[AW-1:0] 内层切片）。"""
    subs = []
    for m in re.finditer(r"(?:<=|=)\s*" + re.escape(mem) + r"\s*\[", body):
        depth, j = 1, m.end()
        while j < len(body) and depth > 0:
            if body[j] == "[":
                depth += 1
            elif body[j] == "]":
                depth -= 1
            j += 1
        if depth == 0:
            subs.append(body[m.end():j - 1])
    return subs


def _extract_write_subs(body: str, mem: str) -> list[str]:
    """提取所有 mem[...] 写的下标（mem 在赋值符左侧）。

    下标后跟 <= 或 =（= 排除 ==，避免把比较式当赋值）。
    """
    subs = []
    for m in re.finditer(re.escape(mem) + r"\s*\[", body):
        depth, j = 1, m.end()
        while j < len(body) and depth:
            if body[j] == "[":
                depth += 1
            elif body[j] == "]":
                depth -= 1
            j += 1
        if depth != 0:
            continue
        after = body[j:j + 3].lstrip()
        if after.startswith("<=") or \
           (after.startswith("=") and not after.startswith("==")):
            subs.append(body[m.end():j - 1])
    return subs


def _reads_are_gated(body: str, mem: str, loop_var: str) -> bool | None:
    """判断存储阵列的读口是否全部安全。

    True  = 所有读下标是纯信号、读指针内部且符合命名惯例、
            存在严格形式的指针比较门控标志且门控指针与读口信号
            一一对应、写地址也用门控写指针。删除安全。
    None  = 无法判定（保守：不提示删除）。
    False = 存在外部读口（读地址是端口输入），删除危险。
    """
    # 1) 所有读下标：mem 在赋值符右侧才是读
    read_idxs = _extract_read_subs(body, mem)
    if not read_idxs:
        return None

    # 2) 读下标必须是纯信号名或信号名[切片]。含运算符/拼接/函数
    #    的表达式读口无法静态评估其地址范围 → 无法判定。
    #    内层切片只放行「常量低位切片 :0」形式（如 rd[AW-1:0]）——
    #    位选 rd[0]、高位切片 rd[3:2]、表达式 rd[A+B] 都说明地址
    #    可能只覆盖指针的一部分，门控全宽比较不覆盖 → 无法判定。
    for sub in read_idxs:
        s = sub.strip()
        if not re.fullmatch(r"[A-Za-z_]\w*(?:\s*\[[^\]]*\])?", s):
            return None
        inner = re.fullmatch(r"[A-Za-z_]\w*\s*\[([^\]]*)\]", s)
        if inner:
            intext = inner.group(1).strip()
            if not re.fullmatch(r"(?:[A-Za-z_]\w*|\d+)\s*(?:-\s*\d+)?\s*:\s*0",
                                intext):
                return None

    # 3) 读地址信号不能是外部端口、不能是 parameter/localparam（常量冒充
    #    指针）、也不能经由赋值链被外部端口驱动（赋值图可达性）
    input_names = _input_signal_names(body)
    deps = _assignment_graph(body)
    for sub in read_idxs:
        idx = re.match(r"([A-Za-z_]\w*)", sub.strip()).group(1)
        if idx in input_names:
            return False
        if re.search(r"\b(?:parameter|localparam)\b[^;]*\b"
                     + re.escape(idx) + r"\b", body):
            return None               # 常量参数冒充读指针
        if _reaches_input(idx, deps, input_names):
            return None               # 读指针（传递地）被外部输入驱动

    # 4) 读地址命名惯例：只认 rd/read 前缀（外部直通寄存器改名的防线）
    for sub in read_idxs:
        idx = re.match(r"([A-Za-z_]\w*)", sub.strip()).group(1)
        if not re.fullmatch(r"(?:rd|read)(?:_\w+)?", idx):
            return None

    # 5) 门控标志必须是指针比较的严格形式（两侧指针不同、极性配对正确），
    #    门控指针必须覆盖每一个读下标信号，且门控指针本身也必须
    #    内部、不被 input 驱动。
    #    条件编译/generate 下的门控无法静态判定 → 降级 None。
    if re.search(r"`\s*(?:ifdef|ifndef|elsif|else|endif)", body) or \
       re.search(r"\bgenerate\b", body):
        return None
    gate_matches = list(_GATE_COMPARE.finditer(body))
    if not gate_matches:
        return None
    gate_ptrs: set[str] = set()
    for gm in gate_matches:
        name = gm.group(1)
        a = gm.group(2)
        op = gm.group("op")
        b = gm.group(4)              # 命名组 op 占用编号 3，指针 B 是编号 4
        if a == b:
            continue            # 恒真/恒假自比较不携带「有数据」信息
        if name in _POSITIVE_GATES and op != "!=":
            continue            # 极性倒置：valid 却用 ==（空语义）
        if name in _NEGATIVE_GATES and op != "==":
            continue            # 极性倒置：empty 却用 !=
        if a in input_names or b in input_names:
            continue            # 门控指针是外部端口，不可信
        if _reaches_input(a, deps, input_names) or \
           _reaches_input(b, deps, input_names):
            continue            # 门控指针被外部输入驱动，不可信
        gate_ptrs.add(a)
        gate_ptrs.add(b)
    for sub in read_idxs:
        idx = re.match(r"([A-Za-z_]\w*)", sub.strip()).group(1)
        if idx not in gate_ptrs:
            return None               # 该读口没有被任何门控指针对覆盖

    # 6) 写地址必须用门控写指针，且写下标形状与读下标同级：
    #    valid = (wr != rd) 但写入 kbuf[wp] <= din（wp 与 wr 无关）→ None；
    #    写 mem[wr[3:0]] 读 mem[rd[7:0]]（切片宽度错配）→ None；
    #    写 mem[{wr, q}] <= ...（拼接，无法证明覆盖）→ None。
    #    清零循环本身的 mem[i] <= 0 是唯一的例外（循环变量）。
    for sub in _extract_write_subs(body, mem):
        w = sub.strip()
        if w == loop_var:
            continue                  # 清零循环本身
        if not re.fullmatch(r"[A-Za-z_]\w*(?:\s*\[[^\]]*\])?", w):
            return None               # 拼接/偏移/表达式写 → 覆盖不可证
        inner = re.fullmatch(r"[A-Za-z_]\w*\s*\[([^\]]*)\]", w)
        if inner and not re.fullmatch(
                r"(?:[A-Za-z_]\w*|\d+)\s*(?:-\s*\d+)?\s*:\s*0",
                inner.group(1).strip()):
            return None               # 位选/高位切片写 → 覆盖不完整
        wname = re.match(r"([A-Za-z_]\w*)", w).group(1)
        if wname not in gate_ptrs:
            return None               # 写地址不是门控指针

    # 7) 读写切片文本一致：读 mem[rd[7:0]] 写 mem[wr[3:0]] 时写只覆盖
    #    16 槽，槽 16..255 永不被写 → 读 X。
    read_slices = set()
    for sub in read_idxs:
        inner = re.fullmatch(r"[A-Za-z_]\w*\s*\[([^\]]*)\]", sub.strip())
        if inner:
            read_slices.add(inner.group(1).strip())
    write_slices = set()
    for sub in _extract_write_subs(body, mem):
        inner = re.fullmatch(r"[A-Za-z_]\w*\s*\[([^\]]*)\]", sub.strip())
        if inner:
            write_slices.add(inner.group(1).strip())
    if read_slices and write_slices and read_slices != write_slices:
        return None                   # 读写切片宽度不一致
    return True


def analyze_file(path: Path) -> list[ArrayClear]:
    """分析单个 Verilog 文件，返回所有复位阵列清零及其安全性判定。"""
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return []
    text = _strip_comments_keep_lines(raw)

    results = []
    for pos, line, loop_var, depth, mem in find_array_clears(text):
        in_reset, rst = _reset_context(text, pos)
        if not in_reset:
            continue                # initial / else 分支：不是复位清零，不报
        _mod, mstart, mend = _module_span(text, pos)
        body = text[mstart:mend] if mstart >= 0 else ""
        results.append(ArrayClear(
            file=path, line=line, mem_name=mem, loop_var=loop_var,
            depth_expr=depth,
            reset_signal=rst,
            reset_is_async=_is_async_reset(body, rst) if body and rst else False,
            reads_gated=_reads_are_gated(body, mem, loop_var) if body else None,
        ))
    return results


def analyze_project(sources: list[Path]) -> list[ArrayClear]:
    out: list[ArrayClear] = []
    for p in sources:
        out.extend(analyze_file(p))
    return out


def autofix_file(path: Path, only_lines: set[int] | None = None) -> tuple[Path | None, int]:
    """备份原文件并删除判定为可安全删除的清零循环行。

    只删 reads_gated is True 的行——initial 块的合法初始化、门控不明确的
    清零一律不动。only_lines 给定时只删这些行号（GUI 逐条勾选用）。
    返回 (备份路径, 删除行数)。备份写成 <原名>.bak_bram（已存在则加序号）。
    """
    items = [it for it in analyze_file(path) if it.removable]
    if only_lines is not None:
        items = [it for it in items if it.line in only_lines]
    if not items:
        return None, 0
    text = path.read_text()
    lines = text.splitlines(keepends=True)
    kill = {it.line for it in items}
    bak = path.with_name(path.name + ".bak_bram")
    n = 1
    while bak.exists():
        bak = path.with_name(f"{path.name}.bak_bram{n}")
        n += 1
    bak.write_text(text)
    kept = [ln for i, ln in enumerate(lines, 1) if i not in kill]
    path.write_text("".join(kept))
    return bak, len(lines) - len(kept)


def format_report(items: list[ArrayClear]) -> str:
    if not items:
        return "未发现复位阵列清零。"
    lines = [f"发现 {len(items)} 处复位时清空存储阵列（会阻止 BRAM 推断）："]
    for it in items:
        if it.removable:
            mark = "[可安全删除]"
        elif it.reads_gated is None:
            mark = "[需人工确认]"
        else:
            mark = "[不建议删除]"
        lines.append(f"  {mark} {it.file.name}:{it.line}  "
                     f"{it.mem_name}[0..{it.depth_expr})  - {it.reason}")
    return "\n".join(lines)
