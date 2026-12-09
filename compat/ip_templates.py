"""常用 IP 模板：FIFO、时钟分频、按键防抖。

生成的模块都是纯 Verilog，Vivado 和开源工具链都能综合。
"""
from __future__ import annotations


def gen_fifo(name: str, width: int = 8, depth: int = 16,
             fwft: bool = False, async_clk: bool = False) -> str:
    """同步/异步 FIFO。

    fwft=True: first-word-fall-through（读请求时立刻出数）
    async_clk=True: 读写用不同时钟（需要格雷码指针同步）
    """
    aw = max(1, (depth - 1).bit_length())
    ptr_bits = aw + 1   # 多一位判断空满

    if async_clk:
        return _gen_fifo_async(name, width, depth, aw, ptr_bits)
    return _gen_fifo_sync(name, width, depth, aw, ptr_bits, fwft)


def _gen_fifo_sync(name, width, depth, aw, ptr_bits, fwft) -> str:
    if fwft:
        rdata_logic = """    // FWFT：读请求时直接出数（组合旁路）
    assign dout = empty ? {WIDTH{1'b0}} : mem[rd_ptr[AWM1:0]];
    always @(posedge clk or posedge srst) begin
        if (srst) begin
            rd_ptr <= 0;
        end else if (rd_en && !empty) begin
            rd_ptr <= rd_ptr + 1'b1;
        end
    end"""
    else:
        rdata_logic = """    // 标准模式：先出旧值，读请求后更新
    always @(posedge clk or posedge srst) begin
        if (srst) begin
            rd_ptr <= 0;
            dout_q <= 0;
        end else if (rd_en && !empty) begin
            dout_q <= mem[rd_ptr[AWM1:0]];
            rd_ptr <= rd_ptr + 1'b1;
        end
    end
    assign dout = dout_q;"""

    regs = "" if fwft else "    reg [%d:0] dout_q;\n" % (width - 1)
    rdata_logic = rdata_logic.replace("AWM1", str(aw - 1)).replace("WIDTH", str(width))

    return f'''// 由 fpga-compat 自动生成，替代 Vivado fifo_generator IP：{name}
// FIFO（同步，深度 {depth}，位宽 {width}）
// 端口名和 Vivado fifo_generator 一致（din/dout/srst）
module {name} (
    input  wire           clk,
    input  wire           srst,
    input  wire           wr_en,
    input  wire [{width-1}:0] din,
    output wire           full,
    input  wire           rd_en,
    output wire [{width-1}:0] dout,
    output wire           empty
);
    localparam AW = {aw};
    reg [{width-1}:0] mem [0:{depth-1}];
{regs}    reg [AW:0] wr_ptr, rd_ptr;

    assign full  = (wr_ptr[AW] != rd_ptr[AW]) && (wr_ptr[AW-1:0] == rd_ptr[AW-1:0]);
    assign empty = (wr_ptr == rd_ptr);

    always @(posedge clk or posedge srst) begin
        if (srst) begin
            wr_ptr <= 0;
        end else if (wr_en && !full) begin
            mem[wr_ptr[AW-1:0]] <= din;
            wr_ptr <= wr_ptr + 1'b1;
        end
    end

{rdata_logic}
endmodule
'''


def _gen_fifo_async(name, width, depth, aw, ptr_bits) -> str:
    return f'''// 由 fpga-compat 自动生成，替代 Vivado fifo_generator IP：{name}
// FIFO（异步，深度 {depth}，位宽 {width}，读写不同时钟）
module {name} (
    // 写侧
    input  wire           wr_clk,
    input  wire           srst,
    input  wire           wr_en,
    input  wire [{width-1}:0] din,
    output wire           full,
    // 读侧
    input  wire           rd_clk,
    input  wire           rd_en,
    output reg  [{width-1}:0] dout,
    output wire           empty
);
    localparam AW = {aw};
    reg [{width-1}:0] mem [0:{depth-1}];

    // 写侧指针（二进制 + 格雷码）
    reg [AW:0] wr_ptr, wr_ptr_gray;
    reg [AW:0] rd_ptr_gray_sync1, rd_ptr_gray_sync2;

    // 读侧指针
    reg [AW:0] rd_ptr, rd_ptr_gray;
    reg [AW:0] wr_ptr_gray_sync1, wr_ptr_gray_sync2;

    wire [AW:0] wr_ptr_next = wr_ptr + 1'b1;
    wire [AW:0] rd_ptr_next = rd_ptr + 1'b1;
    wire [AW:0] wr_ptr_gray_next = (wr_ptr_next >> 1) ^ wr_ptr_next;
    wire [AW:0] rd_ptr_gray_next = (rd_ptr_next >> 1) ^ rd_ptr_next;

    // 写侧
    always @(posedge wr_clk) begin
        if (srst) begin
            wr_ptr <= 0;
            wr_ptr_gray <= 0;
            rd_ptr_gray_sync1 <= 0;
            rd_ptr_gray_sync2 <= 0;
        end else begin
            rd_ptr_gray_sync1 <= rd_ptr_gray;
            rd_ptr_gray_sync2 <= rd_ptr_gray_sync1;
            if (wr_en && !full) begin
                mem[wr_ptr[AW-1:0]] <= din;
                wr_ptr <= wr_ptr_next;
                wr_ptr_gray <= wr_ptr_gray_next;
            end
        end
    end

    // 读侧
    always @(posedge rd_clk) begin
        if (srst) begin
            rd_ptr <= 0;
            rd_ptr_gray <= 0;
            wr_ptr_gray_sync1 <= 0;
            wr_ptr_gray_sync2 <= 0;
        end else begin
            wr_ptr_gray_sync1 <= wr_ptr_gray;
            wr_ptr_gray_sync2 <= wr_ptr_gray_sync1;
            if (rd_en && !empty) begin
                dout <= mem[rd_ptr[AW-1:0]];
                rd_ptr <= rd_ptr_next;
                rd_ptr_gray <= rd_ptr_gray_next;
            end
        end
    end

    // 空满判断（格雷码比较高两位）
    assign empty = (rd_ptr_gray == wr_ptr_gray_sync2);
    assign full  = (wr_ptr_gray == {{~rd_ptr_gray_sync2[AW:AW-1],
                                     rd_ptr_gray_sync2[AW-2:0]}});
endmodule
'''


def gen_clock_divider(name: str, div: int = 4, use_bufg: bool = True) -> str:
    """整数分频器（50% 占空比，仅偶数）。"""
    if div < 2:
        div = 2
    half = div // 2
    cnt_bits = max(1, (half - 1).bit_length()) if half > 1 else 1
    buf_line = f"    BUFG u_bufg(.I(clk_out_raw), .O(clk_out));\n" if use_bufg else "    assign clk_out = clk_out_raw;\n"
    if use_bufg:
        return f'''// 时钟分频：{div} 分频（{half} 拍翻转，50% 占空比）
module {name} (
    input  wire clk_in,
    input  wire rst,
    output wire clk_out
);
    localparam HALF = {half};
    reg [{cnt_bits-1}:0] cnt;
    reg clk_out_raw;

    always @(posedge clk_in or posedge srst) begin
        if (srst) begin
            cnt <= 0;
            clk_out_raw <= 1'b0;
        end else if (cnt == HALF - 1) begin
            cnt <= 0;
            clk_out_raw <= ~clk_out_raw;
        end else begin
            cnt <= cnt + 1'b1;
        end
    end

{buf_line}endmodule
'''
    return f'''// 时钟分频：{div} 分频（{half} 拍翻转，50% 占空比）
module {name} (
    input  wire clk_in,
    input  wire rst,
    output wire clk_out
);
    localparam HALF = {half};
    reg [{cnt_bits-1}:0] cnt;
    reg clk_out_r;

    always @(posedge clk_in or posedge srst) begin
        if (srst) begin
            cnt <= 0;
            clk_out_r <= 1'b0;
        end else if (cnt == HALF - 1) begin
            cnt <= 0;
            clk_out_r <= ~clk_out_r;
        end else begin
            cnt <= cnt + 1'b1;
        end
    end

    assign clk_out = clk_out_r;
endmodule
'''


def gen_debounce(name: str, cnt_bits: int = 20, active_low: bool = True) -> str:
    """按键防抖：输入稳定约 2^cnt_bits 个时钟周期后输出才变。

    cnt_bits=20 在 100MHz 下约 10ms。
    """
    return f'''// 按键防抖（{cnt_bits} 位计数器，约 {2**cnt_bits} 个时钟周期）
// active_low={active_low}：按键按下为低电平
module {name} (
    input  wire clk,
    input  wire rst,
    input  wire btn_in,
    output reg  btn_out
);
    localparam CNT_MAX = {2**cnt_bits - 1};

    reg [{cnt_bits-1}:0] cnt;
    reg btn_sync1, btn_sync2;

    // 两级同步（防亚稳态）
    always @(posedge clk or posedge srst) begin
        if (rst) begin
            btn_sync1 <= 1'b{"1" if active_low else "0"};
            btn_sync2 <= 1'b{"1" if active_low else "0"};
        end else begin
            btn_sync1 <= btn_in;
            btn_sync2 <= btn_sync1;
        end
    end

    // 计数去抖
    always @(posedge clk or posedge srst) begin
        if (srst) begin
            cnt <= 0;
            btn_out <= 1'b{"1" if active_low else "0"};
        end else if (btn_sync2 != btn_out) begin
            if (cnt == CNT_MAX) begin
                btn_out <= btn_sync2;
                cnt <= 0;
            end else begin
                cnt <= cnt + 1'b1;
            end
        end else begin
            cnt <= 0;
        end
    end
endmodule
'''


def gen_clock_enable(name: str, div: int = 4, width: int = 8) -> str:
    """时钟使能脉冲发生器（比时钟分频更安全，避免跨时钟域问题）。

    每 div 个时钟周期产生一个宽 1 拍的使能脉冲。
    """
    cnt_bits = max(1, (div - 1).bit_length())
    return f'''// 时钟使能：每 {div} 拍产生一个 1 拍宽的 ce 脉冲
// 用它代替分频时钟（避免跨时钟域问题，所有逻辑仍在原时钟域）
module {name} (
    input  wire clk,
    input  wire rst,
    output wire ce
);
    localparam DIV = {div};
    reg [{cnt_bits-1}:0] cnt;
    assign ce = (cnt == DIV - 1);

    always @(posedge clk or posedge srst) begin
        if (rst) cnt <= 0;
        else if (cnt == DIV - 1) cnt <= 0;
        else cnt <= cnt + 1'b1;
    end
endmodule
'''


def gen_clk_wiz(name: str, fin_mhz: float, fout_mhz: float,
                input_name: str = "clk_in1", output_name: str = "clk_out1") -> str:
    """单路输出（转调 gen_clk_wiz_multi，保持端口名和 Vivado 一致）。"""
    return gen_clk_wiz_multi(name, fin_mhz,
                             [{"fout_mhz": fout_mhz, "name": output_name}],
                             input_name=input_name, reset_name="resetn")


def gen_fifo_generator(name: str, width: int, depth: int,
                       sync: bool = True, fwft: bool = False) -> str:
    """Vivado fifo_generator 的等价实现（复用 gen_fifo）。"""
    return gen_fifo(name, width=width, depth=depth, fwft=fwft, async_clk=not sync)


def gen_clk_wiz_multi(name: str, fin_mhz: float, outputs: list,
                      input_name: str = "clk_in1",
                      reset_name: str = "resetn",
                      reset_active_low: bool = True) -> str:
    """clk_wiz 多路输出等价实现。

    整数分频用分频器（无 MMCM），非整数用 MMCME2_BASE 原语。
    outputs: [{"fout_mhz": 25.0, "name": "clk_out1"}, ...]

    reset_active_low 必须与原 IP 一致：MMCME2_BASE 的 RST 是**高有效**，
    端口若是高有效（Vivado 的 `C_RESET_LOW=0`）就直接接，不能取反——
    取反会让 RST 恒为 1，MMCM 永远复位、时钟不输出。
    """
    # 逐个判断是否整数分频
    plans = []
    use_mmcm = False
    for o in outputs:
        fout = o["fout_mhz"]
        ratio = fin_mhz / fout if fout else 0
        ratio_r = round(ratio)
        if ratio_r >= 1 and abs(ratio - ratio_r) / ratio < 0.02 and ratio_r % 2 == 0:
            plans.append({"kind": "div", "name": o["name"], "ratio": ratio_r})
        else:
            use_mmcm = True
            plans.append({"kind": "mmcm", "name": o["name"], "fout": fout})

    lines = []
    lines.append(f"// 由 fpga-compat 自动生成，替代 Vivado clk_wiz IP：{name}")
    lines.append(f"// 输入 {fin_mhz}MHz")
    for o in outputs:
        lines.append(f"//   输出 {o['name']} = {o['fout_mhz']}MHz")
    lines.append("`timescale 1ns / 1ps")
    lines.append("")
    lines.append(f"module {name} (")

    ports = [f"    input  wire {input_name}"]
    if reset_name:
        ports.append(f"    input  wire {reset_name}")
    for o in outputs:
        ports.append(f"    output wire {o['name']}")
    ports.append("    output wire locked")
    lines.append(",\n".join(ports))
    lines.append(");")

    if use_mmcm:
        # 用 MMCME2_BASE 覆盖全部输出
        mult = max(2.0, min(64.0, round(fin_mhz and (fin_mhz / min(o["fout_mhz"] for o in outputs)) or 8)))
        # 找一个 MULT，使所有输出都是整数分频
        MULT = 8.0
        for cand_mult in range(8, 65):
            ok = True
            for o in outputs:
                div = fin_mhz * cand_mult / o["fout_mhz"]
                if abs(div - round(div)) > 0.01:
                    ok = False
                    break
            if ok:
                MULT = float(cand_mult)
                break
        lines.append(f"    localparam real MULT = {MULT};")
        lines.append("    wire clkfb;")
        lines.append("    MMCME2_BASE #(")
        lines.append(f"        .CLKIN1_PERIOD({1000.0/fin_mhz}),")
        lines.append("        .CLKFBOUT_MULT_F(MULT),")
        lines.append("        .DIVCLK_DIVIDE(1),")
        idx = 0
        for i, p in enumerate(plans):
            fout = p.get("fout", fin_mhz * MULT / max(1, round(fin_mhz * MULT / fin_mhz)))
            fout = p.get("fout") or (fin_mhz / p.get("ratio", 1))
            div = fin_mhz * MULT / fout
            if i == 0:
                lines.append(f"        .CLKOUT0_DIVIDE_F({div:.3f}),")
            else:
                lines.append(f"        .CLKOUT{i}_DIVIDE({max(1, round(div))}),")
        lines.append("        .CLKOUT0_PHASE(0.0),")
        lines.append("        .CLKOUT0_DUTY_CYCLE(0.5)")
        lines.append("    ) u_mmcm (")
        lines.append(f"        .CLKIN1({input_name}), .CLKFBIN(clkfb), .CLKFBOUT(clkfb),")
        # MMCME2_BASE 的 RST 是高有效：低有效端口才取反，
        # 高有效端口直接接（否则 RST 恒 1，时钟不出）
        if not reset_name:
            rst_expr = "1'b0"
        elif reset_active_low:
            rst_expr = f"~{reset_name}"
        else:
            rst_expr = reset_name
        lines.append(f"        .LOCKED(locked), .RST({rst_expr}), .PWRDWN(1'b0),")
        conns = []
        for i, o in enumerate(outputs):
            conns.append(f"        .CLKOUT{i}({o['name']})")
        lines.append(",\n".join(conns))
        lines.append("    );")
    else:
        # 全整数分频
        for p in plans:
            ratio = p["ratio"]
            half = ratio // 2
            cnt_bits = max(1, (half - 1).bit_length()) if half > 1 else 1
            lines.append(f"    // {p['name']}: {ratio} 分频")
            lines.append(f"    reg [{cnt_bits-1}:0] cnt_{p['name']};")
            lines.append(f"    reg {p['name']}_r;")
            edge = "negedge" if reset_active_low else "posedge"
            lvl = f"!{reset_name}" if reset_active_low else reset_name
            lines.append(f"    always @(posedge {input_name} or {edge} {reset_name}) begin")
            lines.append(f"        if ({lvl}) begin")
            lines.append(f"            cnt_{p['name']} <= 0;")
            lines.append(f"            {p['name']}_r <= 1'b0;")
            lines.append(f"        end else if (cnt_{p['name']} == {half} - 1) begin")
            lines.append(f"            cnt_{p['name']} <= 0;")
            lines.append(f"            {p['name']}_r <= ~{p['name']}_r;")
            lines.append(f"        end else begin")
            lines.append(f"            cnt_{p['name']} <= cnt_{p['name']} + 1'b1;")
            lines.append(f"        end")
            lines.append(f"    end")
            lines.append(f"    assign {p['name']} = {p['name']}_r;")
        lines.append("")
        lines.append("    assign locked = 1'b1;   // 分频器没有 lock 概念")

    lines.append("endmodule")
    return "\n".join(lines) + "\n"
