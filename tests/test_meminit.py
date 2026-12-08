"""meminit（参数化 $readmemh 兼容层）的回归测试。

核心场景：Yosys 的 `$readmemh` 在 AST 解析阶段执行，那时层次化参数覆盖
还没发生，`if (INIT_FILE != "") $readmemh(...)` 会被常数折叠掉；而且
紧邻的 `for` 零初始化会展开成 N 个零赋值，压过 readmemh 的数据。
两者都会让 BRAM 的 INIT 全零——程序 ROM 空，上板 CPU 取指全 0。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from compat.meminit import (  # noqa: E402
    _param_strings,
    find_readmemh_issues,
    patch_sources,
)


class TestParamStrings(unittest.TestCase):
    def test_localparam_beats_parameter(self):
        """top 的 localparam 覆盖必须优先于模块内 parameter 旧默认值。"""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "mod.v").write_text(
                'module m #(parameter INIT_FILE = "../sw/old.hex") (); endmodule\n')
            (root / "top.v").write_text(
                'module t; localparam INIT_FILE = "../sw/new.hex"; endmodule\n')
            (root / "new.hex").write_text("00\n")
            localp, paramp = _param_strings([root / "mod.v", root / "top.v"])
            self.assertEqual(localp.get("INIT_FILE"), "../sw/new.hex")
            self.assertEqual(paramp.get("INIT_FILE"), "../sw/old.hex")


class TestPatchSources(unittest.TestCase):
    def _make(self, root: Path, body: str, hex_name: str = "prog.hex") -> Path:
        (root / "sw").mkdir(exist_ok=True)
        (root / "sw" / hex_name).write_text("00000001\n00000002\n")
        p = root / "rtl" / "ram.v"
        p.parent.mkdir(exist_ok=True)
        p.write_text(body)
        return p

    def test_if_wrapped_readmemh_gets_absolute_path(self):
        """`if (P != "") $readmemh(P, mem)` → 无条件 + 绝对路径。"""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            p = self._make(root, '''
module ram #(parameter INIT_FILE = "") ();
    reg [31:0] mem [0:1023];
    integer i;
    initial begin
        for (i = 0; i < 1024; i = i + 1) mem[i] = 32'd0;
        if (INIT_FILE != "") $readmemh(INIT_FILE, mem);
    end
endmodule
''')
            (root / "top.v").write_text(
                'module top; localparam INIT_FILE = "../sw/prog.hex"; endmodule\n')
            patched, logs = patch_sources([p, root / "top.v"], root)
            new = [x for x in patched if x.parent != p.parent][0]
            text = new.read_text()
            self.assertIn('$readmemh("' + str((root / "sw/prog.hex").resolve()), text)
            self.assertNotIn('if (INIT_FILE != "")', text)
            self.assertTrue(any("INIT_FILE" in l for l in logs))

    def test_for_zero_loop_removed(self):
        """紧邻 readmemh 的 for 零初始化要被删掉（否则压过 readmemh）。"""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            p = self._make(root, '''
module ram #(parameter INIT_FILE = "") ();
    reg [31:0] mem [0:1023];
    integer i;
    initial begin
        for (i = 0; i < 1024; i = i + 1) mem[i] = 32'd0;
        if (INIT_FILE != "") $readmemh(INIT_FILE, mem);
    end
endmodule
''')
            (root / "top.v").write_text(
                'module top; localparam INIT_FILE = "../sw/prog.hex"; endmodule\n')
            patched, _ = patch_sources([p, root / "top.v"], root)
            new = [x for x in patched if "meminit" in str(x)][0]
            text = new.read_text()
            self.assertNotIn("for (i = 0; i < 1024", text,
                             "for 零初始化必须删除，否则 BRAM INIT 全零")
            self.assertIn('$readmemh("', text)

    def test_unresolvable_path_leaves_file_alone(self):
        """hex 找不到时原文件原样返回，不改写。"""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            p = root / "ram.v"
            p.write_text('''
module ram #(parameter F = "missing.hex") ();
    reg [7:0] mem [0:3];
    initial $readmemh(F, mem);
endmodule
''')
            patched, logs = patch_sources([p], root)
            self.assertEqual(patched, [p])
            self.assertEqual(logs, [])

    def test_plain_readmemh_gets_absolute_path(self):
        """无 if 包裹的 $readmemh(PARAM, mem) 也固定成绝对路径。"""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "font.hex").write_text("00\n")
            p = root / "rom.v"
            p.write_text('''
module rom #(parameter FONT_FILE = "font.hex") ();
    reg [7:0] mem [0:3];
    initial $readmemh(FONT_FILE, mem);
endmodule
''')
            patched, logs = patch_sources([p], root)
            new = [x for x in patched if "meminit" in str(x)][0]
            self.assertIn('$readmemh("' + str((root / "font.hex").resolve()),
                          new.read_text())

    def test_no_readmemh_files_untouched(self):
        """不含 $readmemh 的文件完全不动。"""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            p = root / "plain.v"
            p.write_text("module m; endmodule\n")
            patched, logs = patch_sources([p], root)
            self.assertEqual(patched, [p])
            self.assertEqual(logs, [])


class TestNormalizeHex(unittest.TestCase):
    """64 位格式 hex（每 @ 两块、第 2 行全 0）→ 32 位连续格式。"""

    def test_sixty_four_bit_hex_normalized(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            hexp = root / "prog.hex"
            hexp.write_text(
                "@00000000\n00010137\n00000000\n"
                "@00000001\n80010113\n00000000\n"
                "@00000002\n134000ef\n00000000\n")
            from compat.meminit import _normalize_hex
            out = _normalize_hex(hexp)
            self.assertIsNotNone(out, "64 位格式应被规范化")
            lines = [l for l in out.read_text().splitlines() if l.strip()]
            self.assertEqual(lines[0], "@00000000")
            self.assertEqual(lines[1:], ["00010137", "80010113", "134000ef"],
                             "应只保留每块第一行、连续排列")

    def test_standard_hex_untouched(self):
        """标准格式（单个 @0 + 连续数据）不该被改写。"""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            hexp = root / "std.hex"
            hexp.write_text("@00000000\n00010137\n80010113\n134000ef\n")
            from compat.meminit import _normalize_hex
            self.assertIsNone(_normalize_hex(hexp))

    def test_second_row_not_zero_untouched(self):
        """每块两行但第二行非零 —— 不是 64 位格式，不动。"""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            hexp = root / "x.hex"
            hexp.write_text(
                "@00000000\n00010137\nDEADBEEF\n@00000001\n80010113\n12345678\n")
            from compat.meminit import _normalize_hex
            self.assertIsNone(_normalize_hex(hexp))


class TestFindIssues(unittest.TestCase):
    def test_reports_param_without_default(self):
        """参数没有非空字符串默认值 → 报告 Yosys 会丢弃该初始化。"""
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "ram.v"
            p.write_text('''
module ram #(parameter INIT_FILE = "") ();
    reg [7:0] mem [0:3];
    initial begin
        if (INIT_FILE != "") $readmemh(INIT_FILE, mem);
    end
endmodule
''')
            issues = find_readmemh_issues([p])
            self.assertEqual(len(issues), 1)
            self.assertIn("INIT_FILE", issues[0])


if __name__ == "__main__":
    unittest.main()
