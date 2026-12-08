"""测试 2：安全性判定的边界。

这是最重要的一组测试。检测器报"可安全删除"如果报错了，用户删掉那行后
硬件会读到 X 值——这是真实的功能 bug。所以每种"不该删"的情况都要有测试守住。

每个用例都是一段最小的 Verilog，覆盖一种读口写法。
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from compat.memreset import analyze_file


def analyze(code: str):
    """把一段 Verilog 写到临时文件再分析（analyze_file 是唯一的公开入口）。"""
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "uut.v"
        p.write_text(code)
        return analyze_file(p)


def fifo(reset_body: str, read_logic: str, ports: str = "",
         always_head: str = "always @(posedge clk)") -> str:
    """拼一个带清零循环的最小存储模块。"""
    return f"""
module uut (
    input  wire clk,
    input  wire rst,
    input  wire wr_en,
    input  wire [7:0] din,
    input  wire [7:0] raddr,
    output wire [7:0] dout{ports}
);
    reg [7:0] mem [0:255];
    integer i;
    {always_head} begin
        if (rst) begin
            for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
            wr_ptr <= 0;
        end else if (wr_en) begin
            mem[wr_ptr[7:0]] <= din;
            wr_ptr = wr_ptr + 1'b1;
        end
    end
    reg [7:0] wr_ptr;
    {read_logic}
endmodule
"""


class TestSafeCases(unittest.TestCase):
    """这些写法删掉清零循环是安全的，必须判定为 removable=True。"""

    def test_comb_read_with_valid_from_pointers(self):
        """最常见：组合读 + valid 由指针比较得出。lab12 的 app_fifo 就是这种。"""
        code = """
module uut (input wire clk, input wire rst, input wire wr_en,
             input wire rd_en, output wire valid, output wire [7:0] rd_data);
    reg [7:0] kbuf [0:511];
    reg [9:0] wr, rd;
    integer i;
    assign valid = (wr != rd);
    assign rd_data = kbuf[rd[8:0]];
    always @(posedge clk) begin
        if (rst) begin
            for (i = 0; i < 512; i = i + 1) kbuf[i] <= 8'd0;
            wr <= 0; rd <= 0;
        end else if (wr_en) begin
            kbuf[wr[8:0]] <= 8'hAA;
            wr <= wr + 1'b1;
        end
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0].removable, items[0].reason)

    def test_sync_read_gated_by_not_empty(self):
        """同步读，读条件里带 !empty。"""
        code = fifo("", """
    reg [7:0] rd_ptr;
    wire empty = (wr_ptr == rd_ptr);
    always @(posedge clk)
        if (rd_en && !empty) begin
            dout_r <= mem[rd_ptr]; rd_ptr <= rd_ptr + 1'b1;
        end
    reg [7:0] dout_r; assign dout = dout_r;
""", ports=", input wire rd_en")
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0].removable, items[0].reason)

    def test_empty_flag_but_external_read_addr_is_not_safe(self):
        """模块里有 empty 标志，但读地址是外部端口 raddr——不能判可删。

        这是审计反例的核心：标志存在 ≠ 标志门控了读。读地址来自外部
        端口，删掉清零后外部随时可能读到未写入的槽位。
        """
        code = fifo("", """
    assign dout = mem[raddr];
    wire is_empty = (wr_ptr == 8'd0);
""", ports=", output wire is_empty")
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable,
                         "读地址是外部端口时不能判为可删除 — " + items[0].reason)


class TestUnsafeCases(unittest.TestCase):
    """这些写法删掉清零循环会出问题，绝不能判定为 removable=True。"""

    def test_nonzero_init_value_is_not_clear(self):
        """清成非零值（text_stream 的空格 9'h020）不算"清零"，检测器不应报它。"""
        code = """
module uut (input wire clk, input wire rst);
    reg [8:0] mem [0:1023];
    integer i;
    always @(posedge clk) begin
        if (rst) begin
            for (i = 0; i < 1024; i = i + 1) mem[i] <= 9'h020;
        end
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(items, [], "填非零初值不应被当成清零")

    def test_no_gating_signal_at_all(self):
        """裸组合读，没有任何 valid/empty → 无法判定，不能说可删。"""
        code = fifo("", "assign dout = mem[raddr];")
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertIsNotNone(items[0])
        self.assertFalse(items[0].removable, "无门控信号时不能判定为可删除")

    def test_rom_read_before_write(self):
        """ROM 式：只读不写，上电就读——删了清零就全是 X。"""
        code = """
module uut (input wire clk, input wire rst, input wire [7:0] addr, output reg [7:0] dout);
    reg [7:0] rom [0:255];
    integer i;
    always @(posedge clk) begin
        if (rst) begin
            for (i = 0; i < 256; i = i + 1) rom[i] <= 8'd0;
        end else begin
            dout <= rom[addr];
        end
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable, "无门控的 ROM 读不能判定为可删除")

    # ---- 以下是独立审计（2026-12-08）发现的 4 个误判反例的回归测试 ----

    def test_audit_a_unrelated_valid_port_is_not_gating(self):
        """审计反例 A：模块里有无关的 valid 端口，读是裸组合读。

        门控标志存在 ≠ 标志门控了读。删掉清零后外部随时读到 X。
        """
        code = """
module uut(input wire clk, input wire rst, input wire valid,
           input wire [7:0] raddr, output wire [7:0] dout);
    reg [7:0] mem [0:255]; integer i;
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
    assign dout = mem[raddr];
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable,
                         "无关 valid 端口不能当门控 — " + items[0].reason)

    def test_audit_b_identical_clear_in_two_modules(self):
        """审计反例 B：同文件两个模块的清零语句一字不差。

        第二个模块（裸读）不能借用第一个模块（有门控）的判定。
        """
        code = """
module gated_fifo(input wire clk, input wire rst, output wire valid, output wire [7:0] rd_data);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; integer i;
    assign valid = (wr != rd);
    assign rd_data = mem[rd[7:0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
module bare_ram2(input wire clk, input wire rst, input wire [7:0] raddr, output wire [7:0] dout);
    reg [7:0] mem [0:255]; integer i;
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
    assign dout = mem[raddr];
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 2)
        by_line = {i.line: i.removable for i in items}
        gated_lines = [ln for ln, ok in by_line.items() if ok]
        self.assertEqual(len(gated_lines), 1,
                         f"应恰好 1 处可删（gated_fifo），实际 {by_line}")
        # 可删的那处必须在第一个模块里（行号更小）
        self.assertEqual(gated_lines[0], min(by_line.keys()))

    def test_audit_c_initial_clear_is_not_reported(self):
        """审计反例 C：initial 块里的清零不阻止 BRAM 推断，不该报告。"""
        code = """
module uut(input wire clk, input wire valid, input wire [7:0] raddr, output wire [7:0] dout);
    reg [7:0] mem [0:255]; integer i;
    initial for (i = 0; i < 256; i = i + 1) mem[i] = 8'd0;
    assign dout = mem[raddr];
endmodule
"""
        self.assertEqual(analyze(code), [])

    def test_audit_d_flush_branch_is_not_removable(self):
        """审计反例 D：else-if 分支里的运行时清零（如清屏）不是复位清零。

        第五版起：非复位分支的清零一律不报（语义统一——检测器只报告
        复位分支里的清零，那是唯一能安全删除的模式）。
        """
        code = """
module uut(input wire clk, input wire rst, input wire flush,
           input wire [7:0] addr, output wire [7:0] dout, output wire full);
    reg [7:0] mem [0:255]; integer i; reg [8:0] cnt;
    always @(posedge clk) begin
        if (rst) cnt <= 0;
        else if (flush) begin
            for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
        end
    end
    assign dout = mem[addr];
    assign full = (cnt == 9'd256);
endmodule
"""
        self.assertEqual(analyze(code), [])

    # ---- 第二轮审计（2026-12-08）发现的误判反例 ----

    def test_audit_h1_fifo_write_port_is_not_gated_read(self):
        """审计反例 H1：FIFO 教科书写法——写口在门控 if 里，读口是外部裸读。

        `if (!full && wr_en) mem[wr_ptr] <= din;` 是**写**语句（mem 在
        赋值符左侧），不能当成"读口被门控"的证据。真正的读口
        `dout = mem[raddr]` 用外部端口地址，删掉清零后外部读到 X。
        """
        code = """
module uut(input wire clk, input wire rst, input wire wr_en,
           input wire [7:0] din, input wire [7:0] raddr,
           output wire full, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr_ptr; integer i;
    assign full = (wr_ptr == 9'hFF);
    always @(posedge clk) begin
        if (rst) begin
            for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
            wr_ptr <= 0;
        end else if (!full && wr_en) begin
            mem[wr_ptr[7:0]] <= din;
            wr_ptr <= wr_ptr + 1'b1;
        end
    end
    assign dout = mem[raddr];
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable,
                         "写口门控不是读口门控，外部裸读不能判可删 — " + items[0].reason)

    def test_audit_h3_multiple_read_ports_all_checked(self):
        """审计反例 H3：两个读口，一个内部指针、一个外部端口。

        只要有一个读口地址是外部 input，整个判定就是不可删——
        不能只看第一个读口。
        """
        code = """
module uut(input wire clk, input wire rst, input wire [7:0] raddr,
           output wire valid, output wire [7:0] dbg, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; integer i;
    assign valid = (wr != rd);
    assign dbg = mem[rd[7:0]];
    assign dout = mem[raddr];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable,
                         "存在外部地址读口时不能判可删 — " + items[0].reason)

    def test_audit_h7_ready_is_not_a_pointer_flag(self):
        """审计反例 H7：valid 由 ready 握手信号得出，与存储无关。"""
        code = """
module uut(input wire clk, input wire rst, input wire ready,
           output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] rd_ptr; integer i;
    assign valid = (ready == 1'b1);
    assign dout = mem[rd_ptr[7:0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable,
                         "ready 握手不是指针比较门控，不能判可删 — " + items[0].reason)

    # ---- 第三轮自查（2026-12-08）发现的残余误判路径 ----

    def test_audit_x_external_addr_passed_through_internal_reg(self):
        """自查反例 X：外部地址经寄存器直通后读（addr_r <= addr）。

        addr_r 是内部 reg，端口检查查不到它，但数据流来自外部 input，
        删掉清零后外部仍能读到任意未写入槽位。读地址命名不符合
        rd/read 指针惯例，判 None（不提示删除）。
        """
        code = """
module uut(input wire clk, input wire rst, input wire [7:0] addr,
           output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; integer i;
    reg [7:0] addr_r;
    assign valid = (wr != rd);
    assign dout = mem[addr_r];
    always @(posedge clk) begin
        addr_r <= addr;
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable,
                         "外部地址直通的读口不能判可删 — " + items[0].reason)

    def test_audit_y_rd_prefixed_status_signal_is_not_pointer(self):
        """自查反例 Y：rd_almost_full 这类 rd 开头的状态信号不是指针比较。"""
        code = """
module uut(input wire clk, input wire rst, input wire rd_almost_full,
           output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] rd_ptr; integer i;
    assign valid = (rd_almost_full == 1'b1);
    assign dout = mem[rd_ptr[7:0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable,
                         "rd 前缀状态信号不是指针比较，不能判可删 — " + items[0].reason)

    # ---- 第三轮独立审计（2026-12-08）发现的 9 个穿透反例 ----

    def test_audit3_c_single_statement_if_then_for(self):
        """单语句 if (rst) stmt; 之后紧跟 for——for 根本不在 if 块里。

        这个 for 每周期无条件执行，不是复位清零。检测器不应报它。
        """
        code = """
module uut(input wire clk, input wire rst, output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; integer i;
    assign valid = (wr != rd);
    assign dout = mem[rd[7:0]];
    always @(posedge clk) begin
        if (rst) wr <= 0;
        for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        self.assertEqual(analyze(code), [])

    def test_audit3_d_full_flag_is_write_side(self):
        """full 是写侧信号，写满不证明读不到未写槽位。"""
        code = """
module uut(input wire clk, input wire rst, output wire full, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [9:0] wr_ptr; reg [8:0] rd_ptr; integer i;
    assign full = (wr_ptr == 9'h100);
    assign dout = mem[rd_ptr[7:0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_audit3_e_continuous_assign_borrows_compare(self):
        """连续赋值：valid 实际等于 ready，指针比较在 junk 里。"""
        code = """
module uut(input wire clk, input wire rst, input wire ready,
           output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; integer i;
    assign valid = ready, junk = (wr != rd);
    assign dout = mem[rd[7:0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_audit3_a1_compound_boolean_flag(self):
        """复合布尔：(wr != rd) || x 不是纯指针比较。"""
        code = """
module uut(input wire clk, input wire rst, output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; integer i;
    assign valid = (wr != rd) || 1'b0;
    assign dout = mem[rd[7:0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_audit3_a2_compare_with_constant(self):
        """与常量比较：rd != 8'd0 只说明指针动过，不证明槽位已写。"""
        code = """
module uut(input wire clk, input wire rst, output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] rd; integer i;
    assign valid = (rd != 8'd0);
    assign dout = mem[rd[7:0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_audit3_p1_expression_read_index(self):
        """读下标含运算符（mem[rd + 1]）无法静态评估地址范围。"""
        code = """
module uut(input wire clk, input wire rst, output wire valid, output wire [7:0] dout2);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; integer i;
    assign valid = (wr != rd);
    assign dout2 = mem[rd[7:0] + 8'd1];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_audit3_x2_external_addr_renamed_to_rd_ptr(self):
        """外部地址直通寄存器恰好命名为 rd_ptr——命名惯例被穿透。

        数据流检查：读指针被外部 input 赋值 → 判 None。
        """
        code = """
module uut(input wire clk, input wire rst, input wire [7:0] addr,
           output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; integer i;
    reg [7:0] rd_ptr;
    assign valid = (wr != rd);
    assign dout = mem[rd_ptr];
    always @(posedge clk) begin
        rd_ptr <= addr;
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable,
                         "外部输入驱动的读指针不能判可删 — " + items[0].reason)

    def test_audit3_g_string_cannot_hijack_module_name(self):
        """字符串里的 'module evil' 不能被当成模块声明。"""
        code = """
module evil(input wire clk, input wire rst, output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; integer i;
    assign valid = (wr != rd);
    assign dout = mem[rd[7:0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
module victim(input wire clk, input wire rst, input wire [7:0] raddr, output wire [7:0] dout);
    reg tag; initial tag = "module evil";
    reg [7:0] mem [0:255]; integer i;
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
    assign dout = mem[raddr];
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 2)
        by_line = {i.line: i.removable for i in items}
        lines = sorted(by_line)
        self.assertTrue(by_line[lines[0]],
                        "evil 有完整门控（valid=指针比较、rd 内部），应判可删")
        self.assertFalse(by_line[lines[1]],
                         "victim 的裸读不能借用 evil 的门控判定")

    def test_audit3_p3_empty_compare_with_constant(self):
        """empty = (rd == 8'd0) 与常量比较，不是指针比较。"""
        code = """
module uut(input wire clk, input wire rst, output wire empty, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] rd; integer i;
    assign empty = (rd == 8'd0);
    assign dout = mem[rd[7:0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)


class TestParserEdgeCases(unittest.TestCase):
    """解析器本身不能出错：不误报、不漏报、不崩。"""

    def test_loop_in_comment_is_ignored(self):
        code = """
module uut;
    // for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    /* for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0; */
endmodule
"""
        self.assertEqual(analyze(code), [])

    def test_for_loop_outside_reset_is_not_flagged(self):
        """for 循环不在复位分支里（比如在 initial 里做有用初始化）不应报。"""
        code = """
module uut (input wire clk);
    reg [7:0] mem [0:255];
    integer i;
    initial begin
        for (i = 0; i < 256; i = i + 1) mem[i] = 8'h55;
    end
    always @(posedge clk) mem[0] <= 8'd1;
endmodule
"""
        self.assertEqual(analyze(code), [])

    def test_multiple_arrays_in_one_reset(self):
        """一个复位分支清两个阵列，应报两处。"""
        code = """
module uut (input wire clk, input wire rst, output wire [7:0] a, output wire [7:0] b);
    reg [7:0] ma [0:15]; reg [7:0] mb [0:15];
    integer i;
    always @(posedge clk) begin
        if (rst) begin
            for (i = 0; i < 16; i = i + 1) ma[i] <= 8'd0;
            for (i = 0; i < 16; i = i + 1) mb[i] <= 8'd0;
        end
    end
    assign a = ma[0]; assign b = mb[0];
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 2)

    def test_numeric_depth(self):
        """上界是数字字面量（16384）而不是参数名。"""
        code = """
module uut (input wire clk, input wire rst);
    reg [31:0] mem [0:16383];
    integer i;
    always @(posedge clk) begin
        if (rst) begin
            for (i = 0; i < 16384; i = i + 1) mem[i] = 32'd0;
        end
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].depth_expr, "16384")

    def test_blocking_assignment_form(self):
        """阻塞赋值 `=` 形式（unified_ram 用的是 = 不是 <=）。"""
        code = """
module uut (input wire clk, input wire rst);
    reg [31:0] mem [0:16383];
    integer i;
    always @(posedge clk) begin
        if (rst) begin
            for (i = 0; i < 16384; i = i + 1) mem[i] = 32'd0;
        end
    end
endmodule
"""
        self.assertEqual(len(analyze(code)), 1)

    def test_empty_or_broken_file_does_not_crash(self):
        self.assertEqual(analyze(""), [])
        self.assertEqual(analyze("module uut; endmodule"), [])
        self.assertEqual(analyze("this is not verilog at all {"), [])

    def test_readonly_no_file_modification(self):
        """检测器绝不能修改被分析的文件。"""
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "uut.v"
            original = """
module uut (input wire clk, input wire rst, output wire [7:0] dout);
    reg [7:0] mem [0:255]; integer i;
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
    assign dout = mem[0];
endmodule
"""
            p.write_text(original)
            analyze_file(p)
            self.assertEqual(p.read_text(), original, "检测器修改了被分析文件")
            self.assertEqual(list(Path(d).iterdir()), [p], "检测器产生了额外文件")


class TestAsyncResetVariant(unittest.TestCase):
    """异步复位（posedge rst 在敏感列表里）的写法同样要能识别。"""

    def test_async_reset_fifo_detected(self):
        code = fifo("", "assign dout = mem[raddr]; wire valid = 1'b1;",
                    ports=", output wire valid",
                    always_head="always @(posedge clk or posedge rst)")
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0].reset_is_async)


# ---- 第四轮独立审计（2026-12-08）发现的 9 个穿透反例 ----

AUDIT4_TEMPLATE_HEAD = """
module uut(input wire clk, input wire rst, {extra_ports}output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; {extra_decls}integer i;
    assign valid = {gate_expr};
    assign dout = mem[{read_idx}];
    always @(posedge clk) begin
{extra_stmt}        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""


def audit4_case(gate_expr, read_idx, extra_ports="", extra_decls="", extra_stmt=""):
    """拼一个第四轮审计风格的最小用例。"""
    code = AUDIT4_TEMPLATE_HEAD.format(
        extra_ports=extra_ports, extra_decls=extra_decls,
        gate_expr=gate_expr, read_idx=read_idx, extra_stmt=extra_stmt)
    items = analyze(code)
    return items


class TestAudit4(unittest.TestCase):
    """第四轮审计：门控关联、数据流穿透、多 if 复位判定。"""

    def test_a1_gate_pointers_must_match_read_index(self):
        """门控用 wr_ptr/rd_ptr，读口用 rd——两个信号不相关。"""
        items = audit4_case("(wr_ptr != rd_ptr)", "rd[7:0]",
                            extra_decls="reg [8:0] wr_ptr, rd_ptr, rd; ")
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_a2_every_read_port_must_be_gated(self):
        """两个读口 rd 和 rd_ptr，门控只覆盖 rd。"""
        code = """
module uut(input wire clk, input wire rst, output wire valid,
           output wire [7:0] d1, output wire [7:0] d2);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd, rd_ptr; integer i;
    assign valid = (wr != rd);
    assign d1 = mem[rd[7:0]];
    assign d2 = mem[rd_ptr[7:0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_a3_near_miss_pointer_names_do_not_gate(self):
        """门控用 rd_pntr，读口用 rd_ptr——拼写近似但不是同一信号。"""
        items = audit4_case("(wr_pntr != rd_pntr)", "rd_ptr[7:0]",
                            extra_decls="reg [8:0] wr_pntr, rd_pntr, rd_ptr; ")
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_b1_blocking_assign_passthrough(self):
        """组合逻辑阻塞赋值 rd_ptr = addr 把外部地址直通。"""
        code = """
module uut(input wire clk, input wire rst, input wire [7:0] addr,
           output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; reg [7:0] rd_ptr; integer i;
    assign valid = (wr != rd);
    assign dout = mem[rd_ptr];
    always @(*) rd_ptr = addr;
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_b2_multi_stage_passthrough(self):
        """两级打拍 tmp <= addr; rd_ptr <= tmp。"""
        code = """
module uut(input wire clk, input wire rst, input wire [7:0] addr,
           output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; reg [7:0] rd_ptr, tmp; integer i;
    assign valid = (wr != rd);
    assign dout = mem[rd_ptr];
    always @(posedge clk) begin
        tmp <= addr; rd_ptr <= tmp;
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_b3_comma_port_list_second_name(self):
        """input [7:0] addr, data——逗号列表第二个名字 data 也是端口。"""
        code = """
module uut(input wire clk, input wire rst, input wire [7:0] addr, data,
           output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; reg [7:0] rd_ptr; integer i;
    assign valid = (wr != rd);
    assign dout = mem[rd_ptr];
    always @(posedge clk) begin
        rd_ptr <= data;
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_b4_partial_bit_assignment(self):
        """rd_ptr[7:0] <= addr 位选赋值。"""
        code = """
module uut(input wire clk, input wire rst, input wire [7:0] addr,
           output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; reg [7:0] rd_ptr; integer i;
    assign valid = (wr != rd);
    assign dout = mem[rd_ptr];
    always @(posedge clk) begin
        rd_ptr[7:0] <= addr;
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_d1_two_independent_ifs(self):
        """双独立 if：第二个 if (flush) 里的清零不是复位清零。"""
        code = """
module uut(input wire clk, input wire rst, input wire flush,
           output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; integer i;
    assign valid = (wr != rd);
    assign dout = mem[rd[7:0]];
    always @(posedge clk) begin
        if (rst) begin
            wr <= 0; rd <= 0;
        end
        if (flush) begin
            for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
        end
    end
endmodule
"""
        self.assertEqual(analyze(code), [])

    def test_d2_nested_if_in_else(self):
        """else begin if (go) for... 的嵌套 if 不是复位分支。"""
        code = """
module uut(input wire clk, input wire rst, input wire go,
           output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; integer i;
    assign valid = (wr != rd);
    assign dout = mem[rd[7:0]];
    always @(posedge clk) begin
        if (rst) wr <= 0;
        else begin
            if (go) begin
                for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
            end
        end
    end
endmodule
"""
        self.assertEqual(analyze(code), [])


# ---- 第五轮独立审计（2026-12-08）发现的 P1-P5 反例 ----

class TestAudit5(unittest.TestCase):
    """第五轮审计：拼接 lhs、逗号端口第三名、恒真自比较、名单词边界、复位名。"""

    def test_p1_concat_lhs_passthrough(self):
        """{rd_ptr, q} <= {addr, d}——拼接左值的直通边不能丢。"""
        code = """
module uut(input wire clk, input wire rst, input wire [7:0] addr,
           output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; reg [7:0] rd_ptr, q; integer i;
    assign valid = (wr != rd);
    assign dout = mem[rd_ptr];
    always @(posedge clk) begin
        {rd_ptr, q} <= {addr, 8'd0};
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable,
                         "拼接左值的直通不能被漏掉 — " + items[0].reason)

    def test_p2_comma_port_list_third_name(self):
        """单 input 关键字三名声明（input clk, rst, [7:0] addr）第三名漏检。"""
        code = """
module uut(input clk, rst, [7:0] addr,
           output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; reg [7:0] rd_ptr; integer i;
    assign valid = (wr != rd);
    assign dout = mem[rd_ptr];
    always @(posedge clk) begin
        rd_ptr <= addr;
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_p3_self_comparison_is_not_gating(self):
        """恒真自比较 valid = (rd == rd) 不携带「有数据」信息。"""
        code = """
module uut(input wire clk, input wire rst, output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] rd; integer i;
    assign valid = (rd == rd);
    assign dout = mem[rd[7:0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable,
                         "恒真自比较不是门控证据 — " + items[0].reason)

    def test_p4_invalid_substring_is_not_gating(self):
        """invalid 里的 valid 子串不是门控标志。"""
        code = """
module uut(input wire clk, input wire rst, output wire invalid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; integer i;
    assign invalid = (wr != rd);
    assign dout = mem[rd[7:0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_p4b_card_valid_substring_is_not_gating(self):
        """card_valid 里的 valid 子串不是门控标志。"""
        code = """
module uut(input wire clk, input wire rst, output wire card_valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; integer i;
    assign card_valid = (wr != rd);
    assign dout = mem[rd[7:0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_p5_we_is_not_a_reset_signal(self):
        """if (we) 里的清零不是复位清零——we 不含 rst/reset 命名。"""
        code = """
module uut(input wire clk, input wire we, output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; integer i;
    assign valid = (wr != rd);
    assign dout = mem[rd[7:0]];
    always @(posedge clk) begin
        if (we) begin
            for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
        end
    end
endmodule
"""
        self.assertEqual(analyze(code), [])


# ---- 第六轮独立审计（2026-12-08）发现的 P1-P6 反例 ----

class TestAudit6(unittest.TestCase):
    """第六轮审计：极性配对、门控指针数据流、条件编译、深流水、嵌套拼接、常量指针。"""

    def test_p1_polarity_inversion_valid_eq(self):
        """valid = (wr == rd) 极性倒置：valid=1 时恰好是空。"""
        code = """
module uut(input wire clk, input wire rst, output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; integer i;
    assign valid = (wr == rd);
    assign dout = mem[rd[7:0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable,
                         "极性倒置的门控不能判可删 — " + items[0].reason)

    def test_p2_gate_pointer_is_input_port(self):
        """input [8:0] wr 当写指针——门控指针本身是外部端口，不可信。"""
        code = """
module uut(input wire clk, input wire rst, input wire [8:0] wr,
           output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] rd; integer i;
    assign valid = (wr != rd);
    assign dout = mem[rd[7:0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_p3_deep_pipeline_20_stages(self):
        """20 级打拍直通——传递闭包迭代至不动点，不能有轮数上限。"""
        stages = "".join(
            f"    reg [7:0] s{i};\n" for i in range(1, 21))
        shifts = "".join(
            f"        s{i} <= {'addr' if i == 1 else f's{i-1}'};\n"
            for i in range(1, 21))
        code = f"""
module uut(input wire clk, input wire rst, input wire [7:0] addr,
           output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; integer i;
    reg [7:0] rd_ptr;
{stages}    assign valid = (wr != rd);
    assign dout = mem[rd_ptr];
    always @(posedge clk) begin
{shifts}        rd_ptr <= s20;
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable,
                         "深流水直通不能判可删 — " + items[0].reason)

    def test_p4_nested_concat_lhs(self):
        """嵌套拼接左值 {rd_ptr, {tmp, q}} <= ... 的直通边不能丢。"""
        code = """
module uut(input wire clk, input wire rst, input wire [7:0] addr,
           output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; integer i;
    reg [7:0] rd_ptr, tmp, q;
    assign valid = (wr != rd);
    assign dout = mem[rd_ptr];
    always @(posedge clk) begin
        {rd_ptr, {tmp, q}} <= {addr, 16'd0};
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_p5_preprocessor_directive_downgrades(self):
        """`ifdef 条件编译下的门控无法静态判定 → 降级 None。"""
        code = """
module uut(input wire clk, input wire rst, output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; integer i;
`ifdef FAST
    assign valid = (wr != rd);
`else
    assign valid = 1'b1;
`endif
    assign dout = mem[rd[7:0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_p6_parameter_impersonates_pointer(self):
        """parameter rd = 9'd0 冒充读指针——常量地址，永读槽位 0。"""
        code = """
module uut(input wire clk, input wire rst, output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; integer i;
    parameter [8:0] rd = 9'd0;
    reg [8:0] wr;
    assign valid = (wr != rd);
    assign dout = mem[rd[7:0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable,
                         "parameter 冒充的指针不能判可删 — " + items[0].reason)


# ---- 第七轮独立审计（2026-12-08）发现的 e/d/f/g 反例 ----

class TestAudit7(unittest.TestCase):
    """第七轮审计：内层切片、begin 词边界、深层拼接、写地址一致性。"""

    def test_e1_bit_select_read_index(self):
        """位选 rd[0]——地址只有 2 个取值，门控全宽比较不覆盖。"""
        code = """
module uut(input wire clk, input wire rst, output wire valid, output wire [7:0] dout);
    reg [7:0] kbuf [0:255]; reg [8:0] wr, rd; integer i;
    assign valid = (wr != rd);
    assign dout = kbuf[rd[0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) kbuf[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable,
                         "位选读口不能判可删 — " + items[0].reason)

    def test_e2_high_slice_read_index(self):
        """高位切片 rd[3:2]。"""
        code = """
module uut(input wire clk, input wire rst, output wire valid, output wire [7:0] dout);
    reg [7:0] kbuf [0:255]; reg [8:0] wr, rd; integer i;
    assign valid = (wr != rd);
    assign dout = kbuf[rd[3:2]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) kbuf[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_e3_expression_read_index(self):
        """表达式下标 rd[A+B]。"""
        code = """
module uut(input wire clk, input wire rst, input wire [3:0] A, input wire [3:0] B,
           output wire valid, output wire [7:0] dout);
    reg [7:0] kbuf [0:255]; reg [8:0] wr, rd; integer i;
    assign valid = (wr != rd);
    assign dout = kbuf[rd[A+B]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) kbuf[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_d1_begin_gen_function_call_impersonation(self):
        """if (rst) begin_gen(); 后跟 for——begin_gen 不是 begin 块。"""
        code = """
module uut(input wire clk, input wire rst, output wire valid, output wire [7:0] dout);
    reg [7:0] kbuf [0:255]; reg [8:0] wr, rd; integer i;
    assign valid = (wr != rd);
    assign dout = kbuf[rd[7:0]];
    always @(posedge clk) begin
        if (rst) begin_gen();
        for (i = 0; i < 256; i = i + 1) kbuf[i] <= 8'd0;
    end
endmodule
"""
        self.assertEqual(analyze(code), [])

    def test_f1_two_level_nested_concat(self):
        """两层嵌套拼接左值 {rd_ptr, {tmp, {q, r}}} 的直通边不能丢。"""
        code = """
module uut(input wire clk, input wire rst, input wire [7:0] ext,
           output wire valid, output wire [7:0] dout);
    reg [7:0] mem [0:255]; reg [8:0] wr, rd; integer i;
    reg [7:0] rd_ptr, tmp, q, r;
    assign valid = (wr != rd);
    assign dout = mem[rd_ptr];
    always @(posedge clk) begin
        {rd_ptr, {tmp, {q, r}}} <= {ext, 24'd0};
        if (rst) for (i = 0; i < 256; i = i + 1) mem[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_g_write_address_must_use_gate_pointer(self):
        """写地址 wp 与门控写指针 wr 无关——门控标志与实际写入脱节。"""
        code = """
module uut(input wire clk, input wire rst, input wire [7:0] din,
           output wire valid, output wire [7:0] dout);
    reg [7:0] kbuf [0:255]; reg [8:0] wr, rd, wp; integer i;
    assign valid = (wr != rd);
    assign dout = kbuf[rd[7:0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) kbuf[i] <= 8'd0;
        else begin
            kbuf[wp[7:0]] <= din;
            wp <= wp + 1'b1;
        end
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable,
                         "写地址与门控指针脱节不能判可删 — " + items[0].reason)


# ---- 第八轮独立审计（2026-12-08）发现的 P-F1/P-F2 反例 ----

class TestAudit8(unittest.TestCase):
    """第八轮审计：= 组合写、写下标形状、读写切片宽度一致。"""

    def test_pf1_blocking_write_is_checked(self):
        """= 组合写 mem[wp] = din 也必须过写地址检查（排除 ==）。"""
        code = """
module uut(input wire clk, input wire rst, input wire [7:0] din,
           output wire valid, output wire [7:0] dout);
    reg [7:0] kbuf [0:255]; reg [8:0] wr, rd, wp; integer i;
    assign valid = (wr != rd);
    assign dout = kbuf[rd[7:0]];
    always @(*) kbuf[wp[7:0]] = din;
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) kbuf[i] <= 8'd0;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable,
                         "= 写同样要过写地址检查 — " + items[0].reason)

    def test_pf2_write_slice_width_mismatch(self):
        """写 wr[3:0]（4 位）读 rd[7:0]（8 位）——写只覆盖 16 槽。"""
        code = """
module uut(input wire clk, input wire rst, input wire [7:0] din,
           output wire valid, output wire [7:0] dout);
    reg [7:0] kbuf [0:255]; reg [8:0] wr, rd; integer i;
    assign valid = (wr != rd);
    assign dout = kbuf[rd[7:0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) kbuf[i] <= 8'd0;
        else kbuf[wr[3:0]] <= din;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable,
                         "读写切片宽度不一致不能判可删 — " + items[0].reason)

    def test_pf2b_offset_write_index(self):
        """写 wr[7:0] + 8'd1——偏移写，槽 0 永不被写。"""
        code = """
module uut(input wire clk, input wire rst, input wire [7:0] din,
           output wire valid, output wire [7:0] dout);
    reg [7:0] kbuf [0:255]; reg [8:0] wr, rd; integer i;
    assign valid = (wr != rd);
    assign dout = kbuf[rd[7:0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) kbuf[i] <= 8'd0;
        else kbuf[wr[7:0] + 8'd1] <= din;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)

    def test_pf2c_bit_select_write_index(self):
        """写 wr[0]——位选写只覆盖 2 槽。"""
        code = """
module uut(input wire clk, input wire rst, input wire [7:0] din,
           output wire valid, output wire [7:0] dout);
    reg [7:0] kbuf [0:255]; reg [8:0] wr, rd; integer i;
    assign valid = (wr != rd);
    assign dout = kbuf[rd[7:0]];
    always @(posedge clk) begin
        if (rst) for (i = 0; i < 256; i = i + 1) kbuf[i] <= 8'd0;
        else kbuf[wr[0]] <= din;
    end
endmodule
"""
        items = analyze(code)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].removable)


if __name__ == "__main__":
    unittest.main()
