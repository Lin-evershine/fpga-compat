"""从 BramParams 生成纯 Verilog 的 BRAM/ROM 模块，替代 Vivado blk_mem_gen IP。

只覆盖课程/学生工程常见的配置：
- 单口 RAM
- 简单双口 RAM（一读一写）
- 真双口 RAM
- ROM（$readmemh 初始化）

不支持：ECC、AXI 接口、异步时钟域跨时钟（C_COMMON_CLK=0 时给出警告）。
"""
from __future__ import annotations

from .xci import BramParams


def _addr_bits(depth: int) -> int:
    n = max(depth - 1, 1)
    bits = n.bit_length()
    return bits


def generate(p: BramParams, init_hex: str | None = None) -> str:
    """生成 Verilog 源码。init_hex 是已转换好的 hex 文件名（可选）。

    宽度不一致时（如 A 口 16 位、B 口 32 位）会抛 ValueError，
    因为 Vivado 的端口宽度必须和 IP 配置一致，生成器不能猜。
    """
    # 一致性检查：读写宽度必须匹配，否则生成的端口和 IP 对不上
    if p.read_width_a > 0 and p.write_width_a > 0 and p.read_width_a != p.write_width_a:
        raise ValueError(f"A 口读写宽度不一致: read={p.read_width_a}, write={p.write_width_a}")
    if p.read_width_b > 0 and p.write_width_b > 0 and p.read_width_b != p.write_width_b:
        raise ValueError(f"B 口读写宽度不一致: read={p.read_width_b}, write={p.write_width_b}")
    if not (p.read_width_b == p.read_width_a == p.write_width_a):
        raise ValueError(
            f"A/B 口宽度不一致: A={p.read_width_a}, B={p.read_width_b}。"
            "多宽度 IP（如 32 写 / 8 读）暂不支持，需要手工适配。"
        )
    # 判断端口模式：用参数推断
    # - 单口：只有一个读/写口（A）
    # - 简单双口：A 写、B 读
    # - 真双口：A/B 都能读写
    # Vivado 的 C_MEM_TYPE：0=RAM, 1=ROM
    # 端口由 C_WRITE_WIDTH_B / C_READ_WIDTH_B 是否为 0 判断
    mt = str(p.mem_type).strip()
    is_rom = mt in ("3", "4")          # 单口 ROM / 双口 ROM
    is_true_dual = mt == "2"           # 真双口 RAM
    is_simple_dual = mt == "1"         # 简单双口 RAM（A 写、B 读）
    has_port_b = is_true_dual or is_simple_dual

    lines: list[str] = []
    lines.append("// 由 fpga-compat 自动生成，替代 Vivado blk_mem_gen IP")
    lines.append("// 原始 IP: %s" % (p.instance or "?"))
    lines.append("`timescale 1ns / 1ps")
    lines.append("")

    if is_rom:
        lines.extend(_gen_rom(p, init_hex))
    elif is_true_dual:
        lines.extend(_gen_true_dual(p, init_hex))
    elif is_simple_dual:
        lines.extend(_gen_simple_dual(p, init_hex))
    else:
        lines.extend(_gen_single(p, init_hex))

    return "\n".join(lines) + "\n"


def _gen_rom(p: BramParams, init_hex: str | None) -> list[str]:
    w = p.read_width_a
    d = p.read_depth_a
    ab = _addr_bits(d)
    depth_pow2 = 1 << ab
    lat = p.read_latency_a

    out = [
        "module %s (" % p.instance,
        "    input  wire        clka,",
    ]
    if p.has_ena:
        out.append("    input  wire        ena,")
    out += [
        "    input  wire [%d:0] addra," % (ab - 1),
        "    output reg  [%d:0] douta" % (w - 1),
        ");",
        "    reg [%d:0] mem [0:%d];" % (w - 1, depth_pow2 - 1),
    ]
    if init_hex:
        out.append('    initial $readmemh("%s", mem);' % init_hex)
    if lat <= 0:
        out.append("    always @(*) douta = mem[addra];")
    elif lat == 1:
        out += [
            "    always @(posedge clka)",
            "        if (%sena) douta <= mem[addra];" % ("" if p.has_ena else "1'b1 && "),
        ]
    else:
        out += [
            "    reg [%d:0] r1;" % (w - 1),
            "    always @(posedge clka) begin",
            "        r1 <= mem[addra];",
            "        douta <= r1;",
            "    end",
        ]
    out.append("endmodule")
    return out


def _gen_single(p: BramParams, init_hex: str | None) -> list[str]:
    w = p.write_width_a
    d = p.write_depth_a
    ab = _addr_bits(d)
    depth_pow2 = 1 << ab
    lat = p.read_latency_a
    bw = w // p.byte_size if w >= p.byte_size else 1

    out = [
        "module %s (" % p.instance,
        "    input  wire        clka,",
        "    input  wire [%d:0] addra," % (ab - 1),
        "    input  wire [%d:0] dina," % (w - 1),
    ]
    if p.has_ena:
        out.append("    input  wire        ena,")
    if bw > 1:
        out.append("    input  wire [%d:0] wea," % (bw - 1))
    else:
        out.append("    input  wire        wea,")
    out.append("    output reg  [%d:0] douta" % (w - 1))
    out.append(");")
    out.append("    reg [%d:0] mem [0:%d];" % (w - 1, depth_pow2 - 1))
    if init_hex:
        out.append('    initial $readmemh("%s", mem);' % init_hex)
    out.append("")
    if bw > 1:
        # 字节使能
        for i in range(bw):
            lo, hi = i * p.byte_size, (i + 1) * p.byte_size - 1
            out.append("    always @(posedge clka) begin")
            out.append("        if (%swea[%d]) mem[addra][%d:%d] <= dina[%d:%d];"
                       % ("ena && " if p.has_ena else "", i, hi, lo, hi, lo))
            out.append("    end")
    else:
        out.append("    always @(posedge clka) begin")
        out.append("        if (%swea) mem[addra] <= dina;" % ("ena && " if p.has_ena else ""))
        out.append("    end")
    if lat <= 0:
        out.append("    always @(*) douta = mem[addra];")
    elif lat == 1:
        out += [
            "    always @(posedge clka)",
            "        douta <= mem[addra];",
        ]
    else:
        out += [
            "    reg [%d:0] r1;" % (w - 1),
            "    always @(posedge clka) begin",
            "        r1 <= mem[addra];",
            "        douta <= r1;",
            "    end",
        ]
    out.append("endmodule")
    return out


def _gen_true_dual(p: BramParams, init_hex: str | None) -> list[str]:
    w = max(p.write_width_a, p.write_width_b)
    d = max(p.write_depth_a, p.write_depth_b)
    ab = _addr_bits(d)
    depth_pow2 = 1 << ab
    lat_a = p.read_latency_a
    lat_b = p.read_latency_b
    bw = w // p.byte_size if w >= p.byte_size else 1

    out = [
        "module %s (" % p.instance,
        "    input  wire        clka,",
        "    input  wire [%d:0] addra," % (ab - 1),
    ]
    if p.has_ena:
        out.append("    input  wire        ena,")
    if bw > 1:
        out.append("    input  wire [%d:0] wea," % (bw - 1))
    else:
        out.append("    input  wire        wea,")
    out.append("    input  wire [%d:0] dina," % (w - 1))
    out.append("    output reg  [%d:0] douta," % (w - 1))
    out.append("    input  wire        clkb,")
    out.append("    input  wire [%d:0] addrb," % (ab - 1))
    if p.has_enb:
        out.append("    input  wire        enb,")
    if bw > 1:
        out.append("    input  wire [%d:0] web," % (bw - 1))
    else:
        out.append("    input  wire        web,")
    out.append("    input  wire [%d:0] dinb," % (w - 1))
    out.append("    output reg  [%d:0] doutb" % (w - 1))
    out.append(");")
    out.append("    reg [%d:0] mem [0:%d];" % (w - 1, depth_pow2 - 1))
    if init_hex:
        out.append('    initial $readmemh("%s", mem);' % init_hex)
    out.append("")

    # 写口（字节使能）
    for port, we, addr, din, en in (("a", "wea", "addra", "dina", "ena"),
                                     ("b", "web", "addrb", "dinb", "enb")):
        out.append("    always @(posedge clk%s) begin" % port)
        if bw > 1:
            for i in range(bw):
                lo, hi = i * p.byte_size, (i + 1) * p.byte_size - 1
                out.append("        if (%s%s[%d]) mem[%s][%d:%d] <= %s[%d:%d];"
                           % ((en + " && ") if (p.has_ena if port == "a" else p.has_enb) else "",
                              we, i, addr, hi, lo, din, hi, lo))
        else:
            out.append("        if (%s%s) mem[%s] <= %s;"
                       % ((en + " && ") if (p.has_ena if port == "a" else p.has_enb) else "",
                          we, addr, din))
        out.append("    end")

    for port, lat in (("a", lat_a), ("b", lat_b)):
        if lat <= 0:
            out.append("    always @(*) dout%s = mem[addr%s];" % (port, port))
        elif lat == 1:
            out += [
                "    always @(posedge clk%s)" % port,
                "        dout%s <= mem[addr%s];" % (port, port),
            ]
    out.append("endmodule")
    return out

def _gen_simple_dual(p: BramParams, init_hex: str | None) -> list[str]:
    """简单双口 RAM：A 口写（字节使能），B 口读。"""
    wa = p.write_width_a
    ra = p.read_width_b
    w = max(wa, ra)
    d = max(p.write_depth_a, p.read_depth_b)
    ab = _addr_bits(d)
    depth_pow2 = 1 << ab
    lat = p.read_latency_b
    bw = w // p.byte_size if w >= p.byte_size else 1

    out = [
        "module %s (" % p.instance,
        "    input  wire        clka,",
        "    input  wire [%d:0] addra," % (ab - 1),
    ]
    if p.has_ena:
        out.append("    input  wire        ena,")
    if bw > 1:
        out.append("    input  wire [%d:0] wea," % (bw - 1))
    else:
        out.append("    input  wire        wea,")
    out.append("    input  wire [%d:0] dina," % (wa - 1))
    out.append("    input  wire        clkb,")
    out.append("    input  wire [%d:0] addrb," % (ab - 1))
    if p.has_enb:
        out.append("    input  wire        enb,")
    out.append("    output reg  [%d:0] doutb" % (ra - 1))
    out.append(");")
    out.append("    reg [%d:0] mem [0:%d];" % (w - 1, depth_pow2 - 1))
    if init_hex:
        out.append('    initial $readmemh("%s", mem);' % init_hex)
    out.append("")
    out.append("    always @(posedge clka) begin")
    if bw > 1:
        for i in range(bw):
            lo, hi = i * p.byte_size, (i + 1) * p.byte_size - 1
            out.append("        if (%swea[%d]) mem[addra][%d:%d] <= dina[%d:%d];"
                       % ("ena && " if p.has_ena else "", i, hi, lo, hi, lo))
    else:
        out.append("        if (%swea) mem[addra] <= dina;" % ("ena && " if p.has_ena else ""))
    out.append("    end")
    if lat <= 0:
        out.append("    always @(*) doutb = mem[addrb];")
    elif lat == 1:
        out += [
            "    always @(posedge clkb)",
            "        doutb <= mem[addrb];",
        ]
    else:
        out += [
            "    reg [%d:0] r1;" % (ra - 1),
            "    always @(posedge clkb) begin",
            "        r1 <= mem[addrb];",
            "        doutb <= r1;",
            "    end",
        ]
    out.append("endmodule")
    return out
