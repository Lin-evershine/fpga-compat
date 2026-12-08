"""组合异步读检测的回归测试。

场景来自 lab12 真实事故（2026-12-08）：`uart_fifo` 的
`assign rd_data = mem[rd_ptr[AW-1:0]];` 被 Vivado 推断成 RAMB18 后，
BRAM 只有同步读 → 综合器插一级寄存器 → 下游拿到上一拍的旧值（0x00）。
Yosys + nextpnr 不这么干，所以同一 RTL 在开源链上正常。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from compat.memasyncread import analyze_file, format_report  # noqa: E402


def _scan(code: str) -> list:
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "t.v"
        p.write_text(code)
        return analyze_file(p)


class TestDetection(unittest.TestCase):
    def test_nested_index_bracket(self):
        """mem[rd_ptr[AW-1:0]] —— 内层 ] 不能把下标截断。"""
        items = _scan("""
module f;
    reg [7:0] mem [0:511];
    reg [8:0] rd_ptr;
    wire [7:0] rd_data;
    assign rd_data = mem[rd_ptr[AW-1:0]];
endmodule
""".replace("AW-1:0", "8:0"))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].mem_name, "mem")
        self.assertEqual(items[0].out_name, "rd_data")

    def test_simple_index(self):
        items = _scan("""
module f;
    reg [7:0] buf [0:15];
    reg [3:0] head;
    wire [7:0] d;
    assign d = buf[head];
endmodule
""")
        self.assertEqual(len(items), 1)

    def test_bit_select_is_not_array_read(self):
        """assign x = y[3]; —— y 不是数组，不该报。"""
        items = _scan("""
module f;
    reg [7:0] y;
    wire x;
    assign x = y[3];
endmodule
""")
        self.assertEqual(items, [])

    def test_slice_of_array(self):
        """assign d = buf[head[3:0]]; —— 数组 + 内层切片。"""
        items = _scan("""
module f;
    reg [7:0] kbbuf [0:15];
    reg [7:0] head;
    wire [7:0] d;
    assign d = kbbuf[head[3:0]];
endmodule
""")
        self.assertEqual(len(items), 1)

    def test_ram_style_distributed_excluded_from_report(self):
        """已声明 ram_style=distributed → 不算风险。"""
        items = _scan("""
module f;
    (* ram_style = "distributed" *) reg [7:0] mem [0:511];
    reg [8:0] rd_ptr;
    wire [7:0] rd_data;
    assign rd_data = mem[rd_ptr];
endmodule
""")
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0].declared_distributed)
        self.assertNotIn("可能推断成 BRAM", format_report(items))

    def test_ram_style_block_is_flagged(self):
        """显式 block 仍提示（用户要 BRAM，但异步读语义需自证）。"""
        items = _scan("""
module f;
    (* ram_style = "block" *) reg [7:0] mem [0:511];
    reg [8:0] rd_ptr;
    wire [7:0] rd_data;
    assign rd_data = mem[rd_ptr];
endmodule
""")
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0].declared_block)

    def test_write_port_not_flagged(self):
        """写口 mem[wr] <= d; 不是 assign，不报。"""
        items = _scan("""
module f;
    reg [7:0] mem [0:511];
    reg [8:0] wr;
    always @(posedge clk) mem[wr] <= 8'h00;
endmodule
""")
        self.assertEqual(items, [])

    def test_comment_not_flagged(self):
        items = _scan("""
module f;
    reg [7:0] mem [0:511];
    wire [7:0] d;
    // assign d = mem[0];
    /* assign d = mem[1]; */
endmodule
""")
        self.assertEqual(items, [])

    def test_unbalanced_bracket_no_crash(self):
        """括号不配对不能崩，也不能误报。"""
        items = _scan("""
module f;
    reg [7:0] mem [0:511];
    wire [7:0] d;
    assign d = mem[0;
endmodule
""")
        self.assertEqual(items, [])


class TestReport(unittest.TestCase):
    def test_report_mentions_both_paths(self):
        items = _scan("""
module f;
    reg [7:0] mem [0:511];
    reg [8:0] p;
    wire [7:0] d;
    assign d = mem[p];
endmodule
""")
        r = format_report(items)
        self.assertIn("Vivado", r)
        self.assertIn("Yosys", r)
        self.assertIn("ram_style", r)

    def test_empty_report(self):
        self.assertIn("未发现", format_report([]))


if __name__ == "__main__":
    unittest.main()
