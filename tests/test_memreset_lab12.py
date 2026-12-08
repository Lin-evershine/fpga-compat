"""测试 1：用 lab12 的真实 RTL 做基准。

基准来源：~/lab12/.bak_before_bram/（修复前的原始文件）和 ~/lab12/rtl/（修复后）。
这些是真实工程代码，不是本工具自己生成的样例——用它来验证检测器
在真实代码上的行为，避免"自己写 TB 测自己编的样子"。

如果 lab12 不在本机，测试跳过（不是失败）。
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from compat.memreset import analyze_file, analyze_project, format_report

LAB12 = Path.home() / "lab12"
BEFORE = LAB12 / ".bak_before_bram"      # 修复前（有清零循环）
AFTER = LAB12 / "rtl"                    # 修复后（循环已删）


@unittest.skipUnless(BEFORE.exists(), "lab12 修复前的备份不在本机")
class TestLab12Baseline(unittest.TestCase):
    """在真实的 lab12 代码上验证：该报的报、不该报的不报。"""

    def test_app_fifo_before_is_detected(self):
        items = analyze_file(BEFORE / "app_fifo.v")
        self.assertEqual(len(items), 1, "app_fifo 修复前应检测到 1 处清零")
        it = items[0]
        self.assertEqual(it.mem_name, "kbuf")
        self.assertEqual(it.depth_expr, "DEPTH")

    def test_uart_fifo_before_is_detected(self):
        items = analyze_file(BEFORE / "uart_fifo.v")
        self.assertEqual(len(items), 1, "uart_fifo 修复前应检测到 1 处清零")
        self.assertEqual(items[0].mem_name, "mem")

    def test_unified_ram_initial_clear_is_not_reported(self):
        """unified_ram 的清零在 initial 块里，是 Yosys 合法的 BRAM 初始化。

        对照实验（Yosys 综合）已证实它不阻止 BRAM 推断（删不删都是 16 个
        RAMB36E1），所以检测器根本不该报告它——报告了反而是误导。
        """
        items = analyze_file(BEFORE / "unified_ram.v")
        self.assertEqual(items, [], "initial 块里的清零不应被报告")

    def test_three_fifos_are_safe_to_remove(self):
        """两个 UART/app FIFO 的读口有 valid/empty 门控，应判定为可安全删除。

        unified_ram 不在此列：它的清零在 initial 块里（不阻止 BRAM 推断，
        对照实验已证实），且读口是裸读无门控——检测器判它"不可删"是对的。
        """
        for name in ("app_fifo.v", "uart_fifo.v"):
            with self.subTest(file=name):
                items = analyze_file(BEFORE / name)
                self.assertTrue(items[0].removable,
                                f"{name}: 应判定为可删除 — {items[0].reason}")

    def test_text_stream_is_not_flagged_as_removable(self):
        """text_stream 的循环是把显示缓冲区填成空格（9'h020），不是清零。

        删了它屏幕会乱码，所以检测器要么不报它，要么报但判定为不可删。
        """
        items = analyze_file(AFTER / "text_stream.v")
        for it in items:
            self.assertFalse(it.removable,
                             f"text_stream 的循环不能被判定为可删除 — {it.reason}")

    def test_after_fix_reports_nothing_removable(self):
        """修复后，FIFO 文件不应再有可删除项。"""
        for name in ("app_fifo.v", "uart_fifo.v"):
            with self.subTest(file=name):
                items = analyze_file(AFTER / name)
                removable = [i for i in items if i.removable]
                self.assertEqual(removable, [], f"{name} 修复后不应还有可删除的清零")

    def test_whole_project_before(self):
        """整个 rtl/ 目录（修复前）：应恰好找到 2 处可删除（两个 FIFO）。

        unified_ram 的清零在 initial 块里，不阻止 BRAM 推断，不算在内。
        """
        sources = sorted(BEFORE.glob("*.v"))
        # text_stream 不在备份里（它没被改），从 rtl/ 补上
        sources.append(AFTER / "text_stream.v")
        items = analyze_project(sources)
        removable = [i for i in items if i.removable]
        self.assertEqual(len(removable), 2,
                         f"应恰好 2 处可删除，实际 {[ (i.file.name, i.line) for i in removable ]}")
        names = {i.file.name for i in removable}
        self.assertEqual(names, {"app_fifo.v", "uart_fifo.v"})

    def test_line_numbers_match_real_file(self):
        """行号要和真实文件对得上（用户要靠它定位）。"""
        items = analyze_file(BEFORE / "app_fifo.v")
        line_no = items[0].line
        actual = (BEFORE / "app_fifo.v").read_text().splitlines()[line_no - 1]
        self.assertIn("for (i", actual, f"第 {line_no} 行不是 for 循环: {actual!r}")
        self.assertIn("kbuf[i]", actual)

    def test_report_is_human_readable(self):
        items = analyze_project(sorted(BEFORE.glob("*.v")))
        text = format_report(items)
        self.assertIn("2 处", text)      # unified_ram（initial 块）不报
        self.assertIn("app_fifo.v", text)
        self.assertIn("可安全删除", text)


if __name__ == "__main__":
    unittest.main()
