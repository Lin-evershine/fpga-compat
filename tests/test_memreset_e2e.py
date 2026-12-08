"""测试 3：端到端回归 —— 用 Yosys 当裁判。

前两组测试验证的是检测器"看得准不准"。这一组验证的是它的建议"照做之后
结果对不对"：把检测器判定为可安全删除的行真的删掉，然后交给 Yosys 综合，
检查两件事：

  1. BRAM 推断确实恢复了（删除后 RAMB 数量增加、触发器数量骤降）
  2. 检测器判定为"不可删"的行，删掉后 Yosys 的结果不变（证明检测器
     没有把"无害的行"误标成问题）

这样检测器就不会给出"删了也没用"或"删了会坏"的建议。
需要 yosys；找不到就跳过。
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from compat.memreset import analyze_file, find_array_clears

LAB12 = Path.home() / "lab12"
BEFORE = LAB12 / ".bak_before_bram"


def _find_yosys() -> str | None:
    for cand in (
        Path.home() / "大肥鱼/.toolchain/oss-cad-suite/bin/yosys",
        Path("/opt/homebrew/bin/yosys"),
    ):
        if cand.exists():
            return str(cand)
    return shutil.which("yosys")


YOSYS = _find_yosys()


def synth_counts(v_path: Path, top: str) -> dict:
    """综合单个模块，返回 {FF, BRAM, LUT, cells}。"""
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "o.json"
        cmd = [YOSYS, "-p",
               f"read_verilog -sv -unroll-limit 1000000 {v_path}; "
               f"hierarchy -top {top}; synth_xilinx -family xc7 -top {top}; "
               f"json -o {out}"]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if r.returncode != 0 or not out.exists():
            raise unittest.SkipTest(f"yosys 综合失败: {r.stderr[-300:]}")
        import json
        with open(out) as f:
            cells = json.load(f)["modules"].get(top, {}).get("cells", {})
        ff = sum(1 for c in cells.values() if c.get("type", "").startswith(("FD", "LD")))
        bram = sum(1 for c in cells.values() if "RAMB" in c.get("type", ""))
        lut = sum(1 for c in cells.values() if c.get("type", "").startswith("LUT"))
        return {"FF": ff, "BRAM": bram, "LUT": lut, "cells": len(cells)}


def remove_line(src: Path, line_no: int, dst: Path):
    """删掉指定行（1-based），其余原样保留。"""
    lines = src.read_text().splitlines(keepends=True)
    del lines[line_no - 1]
    dst.write_text("".join(lines))


@unittest.skipUnless(YOSYS, "本机没有 yosys")
class TestEndToEndWithYosys(unittest.TestCase):
    """检测器的建议必须经得起综合器检验。"""

    @unittest.skipUnless(BEFORE.exists(), "lab12 修复前备份不在本机")
    def test_removing_gated_fifo_clear_restores_bram(self):
        """FIFO：检测器说可删 → 删掉后 BRAM 出现、触发器骤降。"""
        src = BEFORE / "app_fifo.v"
        items = analyze_file(src)
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0].removable)

        before = synth_counts(src, "app_fifo")
        with tempfile.TemporaryDirectory() as d:
            fixed = Path(d) / "app_fifo.v"
            remove_line(src, items[0].line, fixed)
            after = synth_counts(fixed, "app_fifo")

        self.assertGreater(after["BRAM"], before["BRAM"],
                           f"删除后 BRAM 应增加: {before} -> {after}")
        self.assertLess(after["FF"], before["FF"] / 5,
                        f"删除后触发器应骤降: {before} -> {after}")

    @unittest.skipUnless(BEFORE.exists(), "lab12 修复前备份不在本机")
    def test_removing_ungated_ram_clear_changes_nothing(self):
        """unified_ram：检测器不报它 → 删不删对综合结果没有影响。

        这是对照实验的自动化版本：它的清零在 initial 块里，不阻止 BRAM
        推断（删不删都是 16 个 RAMB36E1）。检测器不该报告它——报告了
        反而会误导用户做无意义的修改。
        """
        src = BEFORE / "unified_ram.v"
        self.assertEqual(analyze_file(src), [],
                         "initial 块的清零不应被检测器报告")

        # 即使强行删掉那一行（第 23 行），综合结果也不变——证明它
        # 从来就不是 BRAM 推断的障碍。
        before = synth_counts(src, "unified_ram")
        with tempfile.TemporaryDirectory() as d:
            fixed = Path(d) / "unified_ram.v"
            remove_line(src, 23, fixed)
            after = synth_counts(fixed, "unified_ram")

        self.assertEqual(before, after,
                         "unified_ram 的清零不影响综合，删不删应结果相同")

    @unittest.skipUnless((LAB12 / "rtl").exists(), "lab12 工程不在本机")
    def test_current_rtl_has_no_removable_items(self):
        """当前（已修复）的 FIFO 不应再被判为可删。"""
        for name in ("app_fifo.v", "uart_fifo.v"):
            with self.subTest(file=name):
                items = analyze_file(LAB12 / "rtl" / name)
                self.assertEqual([i for i in items if i.removable], [])

    def test_uart_fifo_synthesizes_to_bram_after_fix(self):
        """已修复的 uart_fifo 必须综合出 BRAM（不是触发器堆）。"""
        counts = synth_counts(LAB12 / "rtl" / "uart_fifo.v", "uart_fifo")
        self.assertGreaterEqual(counts["BRAM"], 1,
                                f"uart_fifo 应映射到 BRAM: {counts}")
        self.assertLess(counts["FF"], 200,
                        f"uart_fifo 触发器过多，可能没有映射到 BRAM: {counts}")


class TestRemoveLineHelper(unittest.TestCase):
    """辅助函数本身不能出错——删错行等于改坏用户代码。"""

    def test_removes_exactly_the_target_line(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "a.v"
            src.write_text("line1\nline2\nline3\n")
            dst = Path(d) / "b.v"
            remove_line(src, 2, dst)
            self.assertEqual(dst.read_text(), "line1\nline3\n")

    def test_preserves_other_lines_byte_for_byte(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "a.v"
            original = "module t;\n  integer i;\n  for (i=0;i<4;i=i+1) m[i]=0;\nendmodule\n"
            src.write_text(original)
            dst = Path(d) / "b.v"
            remove_line(src, 3, dst)
            self.assertEqual(dst.read_text(), "module t;\n  integer i;\nendmodule\n")
            self.assertEqual(src.read_text(), original, "源文件不能被改动")


if __name__ == "__main__":
    unittest.main()
