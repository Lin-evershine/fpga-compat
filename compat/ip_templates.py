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
    assign rd_data = mem[rd_ptr[AWM1:0]];
    always @(posedge clk) begin
        if (rd_en && !empty) begin
            rd_ptr <= rd_ptr + 1'b1;
        end
    end"""
    else:
        rdata_logic = """    // 标准模式：先出旧值，读请求后更新
    always @(posedge clk) begin
        if (rd_en && !empty) begin
            rd_data_q <= mem[rd_ptr[AWM1:0]];
            rd_ptr <= rd_ptr + 1'b1;
        end
    end
    assign rd_data = rd_data_q;"""

    regs = "" if fwft else "    reg [%d:0] rd_data_q;\n" % (width - 1)
    rdata_logic = rdata_logic.replace("AWM1", str(aw - 1))

    return f'''// FIFO（同步，深度 {depth}，位宽 {width}）
module {name} (
    input  wire           clk,
    input  wire           rst,
    input  wire           wr_en,
    input  wire [{width-1}:0] wr_data,
    output wire           full,
    input  wire           rd_en,
    output wire [{width-1}:0] rd_data,
    output wire           empty
);
    localparam AW = {aw};
    reg [{width-1}:0] mem [0:{depth-1}];
{regs}    reg [AW:0] wr_ptr, rd_ptr;

    assign full  = (wr_ptr[AW] != rd_ptr[AW]) && (wr_ptr[AW-1:0] == rd_ptr[AW-1:0]);
    assign empty = (wr_ptr == rd_ptr);

    always @(posedge clk or posedge rst) begin
        if (rst) begin
            wr_ptr <= 0;
        end else if (wr_en && !full) begin
            mem[wr_ptr[AW-1:0]] <= wr_data;
            wr_ptr <= wr_ptr + 1'b1;
        end
    end

{rdata_logic}
endmodule
'''


def _gen_fifo_async(name, width, depth, aw, ptr_bits) -> str:
    return f'''// FIFO（异步，深度 {depth}，位宽 {width}，读写不同时钟）
module {name} (
    // 写侧
    input  wire           wr_clk,
    input  wire           wr_rst,
    input  wire           wr_en,
    input  wire [{width-1}:0] wr_data,
    output wire           full,
    // 读侧
    input  wire           rd_clk,
    input  wire           rd_rst,
    input  wire           rd_en,
    output reg  [{width-1}:0] rd_data,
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
    always @(posedge wr_clk or posedge wr_rst) begin
        if (wr_rst) begin
            wr_ptr <= 0;
            wr_ptr_gray <= 0;
            rd_ptr_gray_sync1 <= 0;
            rd_ptr_gray_sync2 <= 0;
        end else begin
            rd_ptr_gray_sync1 <= rd_ptr_gray;
            rd_ptr_gray_sync2 <= rd_ptr_gray_sync1;
            if (wr_en && !full) begin
                mem[wr_ptr[AW-1:0]] <= wr_data;
                wr_ptr <= wr_ptr_next;
                wr_ptr_gray <= wr_ptr_gray_next;
            end
        end
    end

    // 读侧
    always @(posedge rd_clk or posedge rd_rst) begin
        if (rd_rst) begin
            rd_ptr <= 0;
            rd_ptr_gray <= 0;
            wr_ptr_gray_sync1 <= 0;
            wr_ptr_gray_sync2 <= 0;
        end else begin
            wr_ptr_gray_sync1 <= wr_ptr_gray;
            wr_ptr_gray_sync2 <= wr_ptr_gray_sync1;
            if (rd_en && !empty) begin
                rd_data <= mem[rd_ptr[AW-1:0]];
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

    always @(posedge clk_in or posedge rst) begin
        if (rst) begin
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

    always @(posedge clk_in or posedge rst) begin
        if (rst) begin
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
    always @(posedge clk or posedge rst) begin
        if (rst) begin
            btn_sync1 <= 1'b{"1" if active_low else "0"};
            btn_sync2 <= 1'b{"1" if active_low else "0"};
        end else begin
            btn_sync1 <= btn_in;
            btn_sync2 <= btn_sync1;
        end
    end

    // 计数去抖
    always @(posedge clk or posedge rst) begin
        if (rst) begin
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

    always @(posedge clk or posedge rst) begin
        if (rst) cnt <= 0;
        else if (cnt == DIV - 1) cnt <= 0;
        else cnt <= cnt + 1'b1;
    end
endmodule
'''
