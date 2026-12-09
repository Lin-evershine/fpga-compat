"""顶层模块的选择与校验。

2026-12-09 真机 bug：`.fpga-compat.json` 里存了 `clk_wiz_25MHZ`（一个 IP 生成物），
`on_open` 不加校验地采用它 → 综合以这个 IP 模块为顶层 → 它的
`clk_in1 / reset / clk_out1 / locked` 全变成顶层 pad，nextpnr 报：

    ERROR: FIXME: unconstrained IO not supported (pad reset)
    Warning: create_clock: target [get_ports {CLK100MHZ}] matched nothing

同时 `create_clock [get_nets clk25]` 也匹配不到——因为根本不是那个设计。

修法：任何顶层候选都必须**真的存在于用户源文件里**，否则换下一个。
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])

from gui.main import MainWindow  # noqa: E402


def _project(tmp: Path):
    """造一个最小工程：rtl/a.v + top/lab12_top.v + 一个 IP 生成物"""
    proj = tmp / "p"
    (proj / "rtl").mkdir(parents=True)
    (proj / "top").mkdir()
    (proj / "ip" / "clk_wiz").mkdir(parents=True)
    (proj / "rtl" / "a.v").write_text("module a; endmodule\n")
    (proj / "top" / "lab12_top.v").write_text(
        "module lab12_top; wire x; a u_a(); endmodule\n")
    gen = proj / "ip" / "clk_wiz" / "clk_wiz_25MHZ.v"
    gen.write_text("// 由 fpga-compat 自动生成，替代 Vivado clk_wiz IP：x\n"
                   "module clk_wiz_25MHZ;\nendmodule\n")
    return proj, gen


def _window(proj: Path, sources: list, top_from_xpr: str | None):
    w = MainWindow()
    w.project_root = proj
    w._xpr_info = {"sources": sources, "top": top_from_xpr}
    return w


class TestTopSelection(unittest.TestCase):
    def test_project_modules_only_lists_user_sources(self):
        """列模块时不该把 IP 生成物算进去。"""
        with tempfile.TemporaryDirectory() as d:
            proj, gen = _project(Path(d))
            w = _window(proj, [proj / "rtl/a.v", proj / "top/lab12_top.v"],
                        "lab12_top")
            self.assertEqual(sorted(w._project_modules()), ["a", "lab12_top"])
            self.assertNotIn("clk_wiz_25MHZ", w._project_modules())

    def test_invalid_configured_top_is_rejected(self):
        """配置里是 clk_wiz_25MHZ（IP 生成物）→ 必须回退，不能拿它当顶层。"""
        with tempfile.TemporaryDirectory() as d:
            proj, _ = _project(Path(d))
            w = _window(proj, [proj / "rtl/a.v", proj / "top/lab12_top.v"],
                        "lab12_top")
            w.top_module = "clk_wiz_25MHZ"
            self.assertEqual(w._guess_top(), "lab12_top")

    def test_valid_configured_top_is_used(self):
        with tempfile.TemporaryDirectory() as d:
            proj, _ = _project(Path(d))
            w = _window(proj, [proj / "rtl/a.v", proj / "top/lab12_top.v"],
                        "lab12_top")
            w.top_module = "a"
            self.assertEqual(w._guess_top(), "a")

    def test_falls_back_to_xpr_top(self):
        with tempfile.TemporaryDirectory() as d:
            proj, _ = _project(Path(d))
            w = _window(proj, [proj / "rtl/a.v", proj / "top/lab12_top.v"],
                        "lab12_top")
            w.top_module = None
            self.assertEqual(w._guess_top(), "lab12_top")

    def test_falls_back_to_first_module_when_nothing_valid(self):
        with tempfile.TemporaryDirectory() as d:
            proj, _ = _project(Path(d))
            w = _window(proj, [proj / "rtl/a.v"], None)
            w.top_module = "不存在的模块"
            self.assertEqual(w._guess_top(), "a")

    def test_no_xpr_info_falls_back_to_rtl_scan(self):
        """工程没有 .xpr 信息时，退回扫 rtl/ —— 但仍不采用无效的配置值。"""
        with tempfile.TemporaryDirectory() as d:
            proj, _ = _project(Path(d))
            w = _window(proj, [], None)
            w.top_module = "clk_wiz_25MHZ"      # IP 生成物，不该被采用
            self.assertEqual(w._guess_top(), "a")   # rtl/ 里的第一个模块

    def test_empty_project_returns_none(self):
        """什么都没有 → 返回 None，让调用方提示用户。"""
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d) / "empty"
            proj.mkdir()
            w = _window(proj, [], None)
            w.top_module = "clk_wiz_25MHZ"
            self.assertIsNone(w._guess_top())

    def test_deleted_module_in_config_is_ignored(self):
        """配置里的顶层文件被删了 → 不能再用它。"""
        with tempfile.TemporaryDirectory() as d:
            proj, _ = _project(Path(d))
            w = _window(proj, [proj / "rtl/a.v"], "a")
            w.top_module = "已经被删掉的模块"
            self.assertEqual(w._guess_top(), "a")


class TestIpGeneratedFilesDoNotPolluteTop(unittest.TestCase):
    """替换 IP 之后，「设置顶层」的候选里不能冒出 IP 生成物。

    2026-12-09 的完整链路：

        _gen_ip_verilog 把生成的 .v 追加进 info["sources"]
            ↓
        设置顶层的候选列表扫 sources → 多出 clk_wiz_25MHZ
            ↓
        手滑选中它 → 顶层变成 IP 模块
            ↓
        综合后它的 clk_in1/reset/clk_out1/locked 全成 pad
            ↓
        ERROR: unconstrained IO not supported (pad reset)

    修法：生成物存到 info["generated"]，与用户源文件分开。
    """

    def _window_after_ip(self, tmp: Path):
        proj = tmp / "p"
        (proj / "rtl").mkdir(parents=True)
        (proj / "ip").mkdir()
        (proj / "rtl" / "lab12_top.v").write_text("module lab12_top; endmodule\n")
        (proj / "rtl" / "bus.v").write_text("module bus; endmodule\n")
        gen = proj / "ip" / "clk_wiz_25MHZ.v"
        gen.write_text("// 由 fpga-compat 自动生成，替代 Vivado clk_wiz IP：x\n"
                       "module clk_wiz_25MHZ; endmodule\n")
        w = MainWindow()
        w.project_root = proj
        w._xpr_info = {
            "sources": [proj / "rtl/lab12_top.v", proj / "rtl/bus.v"],
            "generated": [gen],
            "top": "lab12_top",
        }
        return w, gen

    def test_top_candidates_exclude_generated(self):
        with tempfile.TemporaryDirectory() as d:
            w, gen = self._window_after_ip(Path(d))
            mods = w._project_modules()
            self.assertNotIn("clk_wiz_25MHZ", mods,
                             "IP 生成物不能出现在顶层候选里")
            self.assertEqual(sorted(mods), ["bus", "lab12_top"])

    def test_synthesis_input_still_includes_generated(self):
        """综合时**必须**带上生成的 .v，否则链不出时钟。"""
        with tempfile.TemporaryDirectory() as d:
            w, gen = self._window_after_ip(Path(d))
            names = {f.name for f in w._project_sources()}
            self.assertIn("clk_wiz_25MHZ.v", names)
            self.assertIn("lab12_top.v", names)

    def test_guess_top_never_returns_ip_module(self):
        with tempfile.TemporaryDirectory() as d:
            w, gen = self._window_after_ip(Path(d))
            # 即使配置里被写脏了，也不能返回 IP 模块
            w.top_module = "clk_wiz_25MHZ"
            self.assertNotEqual(w._guess_top(), "clk_wiz_25MHZ")
            self.assertEqual(w._guess_top(), "lab12_top")

    def test_generated_key_missing_is_tolerated(self):
        """老工程没有 generated 键（.xpr 刚解析出来）也要正常工作。"""
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d) / "p"
            (proj / "rtl").mkdir(parents=True)
            (proj / "rtl" / "lab12_top.v").write_text("module lab12_top; endmodule\n")
            w = MainWindow()
            w.project_root = proj
            w._xpr_info = {"sources": [proj / "rtl/lab12_top.v"], "top": "lab12_top"}
            self.assertEqual(w._project_modules(), ["lab12_top"])
            self.assertEqual(w._guess_top(), "lab12_top")


class TestNextpnrSymptoms(unittest.TestCase):
    """把用户贴的三条报错翻译成人话，防止以后又走一遍弯路。

    三条同时出现，说明综合顶层是个只有 clk_in1/reset/clk_out1/locked 的模块：
      - pad reset 无约束
      - get_ports CLK100MHZ 匹配不到
      - get_nets clk25 匹配不到
    """

    def test_symptom_points_at_wrong_top(self):
        ip_ports = {"clk_in1", "reset", "clk_out1", "locked"}
        top_ports = {"CLK100MHZ", "rst", "ps2_clk", "ps2_data", "uart_txd_in",
                     "uart_rxd_out", "vga_r", "vga_g", "vga_b", "vga_hs",
                     "vga_vs", "aud_pwm", "aud_sd"}
        self.assertIn("reset", ip_ports)
        self.assertNotIn("CLK100MHZ", ip_ports)
        self.assertIn("CLK100MHZ", top_ports)
        # 也就是说：只要看到「pad reset + CLK100MHZ 找不到」，
        # 就该先怀疑顶层被换成了 clk_wiz，而不是去查约束文件语法。


if __name__ == "__main__":
    unittest.main()
