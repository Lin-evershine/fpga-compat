"""clk_wiz（.xci）解析与时钟约束生成的回归测试。

核心陷阱（2026-12-08 实测踩到）：Vivado 的 clk_wiz 参数是 **0-based**
（`C_CLKOUT0_*` .. `C_CLKOUT7_*`），而端口是 **1-based**
（`clk_out1` .. `clk_out8`）。用错基准会让 nextpnr 拿到错误频率的时钟约束，
时序优化方向全错 → 布局失败。
另外 `REQUESTED_OUT_FREQ`（用户请求值）可能与 `ACTUAL_FREQ`（实际值）
矛盾，必须以 ACTUAL 为准。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from compat.constraints import find_clock_net  # noqa: E402
from compat.xci import parse_clk_wiz  # noqa: E402

NS = "http://www.spiritconsortium.org/XMLSchema/SPIRIT/1685-2009"


def make_xci(params: dict[str, str], comp: str = "clk_wiz") -> str:
    """构造最小可解析的 .xci（正则只认 referenceId 属性）。"""
    body = "\n".join(
        f'<spirit:configurableElementValue spirit:referenceId="MODELPARAM_VALUE.{k}">'
        f"{v}</spirit:configurableElementValue>"
        for k, v in params.items()
    )
    return f"""<?xml version="1.0"?>
<spirit:component xmlns:spirit="{NS}">
  <spirit:componentRef spirit:name="{comp}"/>
  <spirit:configurableElementValues>
{body}
  </spirit:configurableElementValues>
</spirit:component>
"""


class TestParseClkWiz(unittest.TestCase):
    def _parse(self, params: dict[str, str]) -> dict | None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "clk.xci"
            p.write_text(make_xci(params))
            return parse_clk_wiz(str(p))

    def test_zero_based_params_map_to_one_based_ports(self):
        """C_CLKOUT0 → clk_out1，C_CLKOUT1 → clk_out2。"""
        r = self._parse({
            "C_MMCM_CLKIN1_PERIOD": "10.0",
            "C_NUM_OUT_CLKS": "2",
            "C_CLKOUT0_ACTUAL_FREQ": "25.0",
            "C_CLKOUT1_ACTUAL_FREQ": "100.0",
            "C_CLKOUT2_USED": "0",
        })
        self.assertIsNotNone(r)
        ports = {o["port"]: o["fout_mhz"] for o in r["outputs"]}
        self.assertEqual(ports.get("clk_out1"), 25.0, "C_CLKOUT0 必须映射到 clk_out1")
        self.assertEqual(ports.get("clk_out2"), 100.0, "C_CLKOUT1 必须映射到 clk_out2")

    def test_actual_freq_beats_requested(self):
        """ACTUAL_FREQ 与 REQUESTED 矛盾时，用 ACTUAL。"""
        r = self._parse({
            "C_MMCM_CLKIN1_PERIOD": "10.0",
            "C_CLKOUT0_ACTUAL_FREQ": "25.0",
            "C_CLKOUT0_REQUESTED_OUT_FREQ": "999.0",   # 过期值
        })
        self.assertEqual(r["outputs"][0]["fout_mhz"], 25.0)

    def test_requested_used_only_as_fallback(self):
        """没有 ACTUAL 时才退回 REQUESTED。"""
        r = self._parse({
            "C_MMCM_CLKIN1_PERIOD": "10.0",
            "C_CLKOUT0_REQUESTED_OUT_FREQ": "50.0",
        })
        self.assertEqual(r["outputs"][0]["fout_mhz"], 50.0)

    def test_input_freq_from_period(self):
        """C_MMCM_CLKIN1_PERIOD=10ns → 100MHz。"""
        r = self._parse({"C_MMCM_CLKIN1_PERIOD": "10.0", "C_CLKOUT0_ACTUAL_FREQ": "25"})
        self.assertEqual(r["fin_mhz"], 100.0)

    def test_input_freq_from_prim_in_freq(self):
        """没有 PERIOD 时用 C_PRIM_IN_FREQ（直接是 MHz）。"""
        r = self._parse({"C_PRIM_IN_FREQ": "200.0", "C_CLKOUT0_ACTUAL_FREQ": "25"})
        self.assertEqual(r["fin_mhz"], 200.0)

    def test_ports_include_all_interface(self):
        """返回的 ports 要含输入/复位/锁定/所有输出。"""
        r = self._parse({
            "C_MMCM_CLKIN1_PERIOD": "10.0",
            "C_CLKOUT0_ACTUAL_FREQ": "25",
            "C_CLKOUT1_USED": "1",
            "C_CLKOUT1_ACTUAL_FREQ": "100",
        })
        self.assertIn("clk_in1", r["ports"])
        self.assertIn("reset", r["ports"])
        self.assertIn("locked", r["ports"])
        self.assertEqual(r["ports"]["clk_in1"], "input")
        self.assertEqual(r["ports"]["locked"], "output")
        self.assertEqual(r["ports"]["clk_out1"], "output")

    def test_reset_active_low(self):
        """C_RESET_LOW=1 → resetn 低有效。"""
        r = self._parse({
            "C_MMCM_CLKIN1_PERIOD": "10.0",
            "C_CLKOUT0_ACTUAL_FREQ": "25",
            "C_RESET_LOW": "1",
        })
        self.assertTrue(r["reset_active_low"])
        self.assertEqual(r["reset_name"], "resetn")

    def test_not_clk_wiz_returns_none(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bram.xci"
            p.write_text(make_xci({"C_CLKOUT0_ACTUAL_FREQ": "25"}, comp="blk_mem_gen"))
            self.assertIsNone(parse_clk_wiz(str(p)))

    def test_missing_freq_returns_none(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "clk.xci"
            p.write_text(make_xci({"C_CLKOUT0_USED": "1"}))   # 无周期无频率
            self.assertIsNone(parse_clk_wiz(str(p)))


class TestAuditCounterexamples(unittest.TestCase):
    """独立审计（2026-12-08）发现的真实穿透。"""

    def _parse(self, params: dict[str, str]):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "clk.xci"
            p.write_text(make_xci(params))
            return parse_clk_wiz(str(p))

    def test_physical_beats_stale_text_fields(self):
        """文本字段全错时用物理参数（lab12 真实情况）。

        MULT=9.125 / DIVCLK=1 / CLKIN=10ns → VCO=912.5MHz
        CLKOUT1_DIVIDE=1 → 912.5MHz，但 ACTUAL=100 / OUT=25 / REQ=25 全错。
        """
        r = self._parse({
            "C_PRIM_IN_FREQ": "100.0",
            "C_MMCM_CLKFBOUT_MULT_F": "9.125",
            "C_MMCM_DIVCLK_DIVIDE": "1",
            "C_NUM_OUT_CLKS": "1",
            "C_MMCM_CLKOUT0_DIVIDE_F": "36.5",
            "C_CLKOUT0_ACTUAL_FREQ": "25.0",
            "C_CLKOUT0_OUT_FREQ": "25.0",
            "C_MMCM_CLKOUT1_DIVIDE": "1",
            "C_CLKOUT1_ACTUAL_FREQ": "100.0",     # 陈旧值
            "C_CLKOUT1_OUT_FREQ": "25.0",
            "C_CLKOUT1_REQUESTED_OUT_FREQ": "25.0",
        })
        self.assertAlmostEqual(r["vco_mhz"], 912.5, places=2)
        self.assertAlmostEqual(r["outputs"][0]["fout_mhz"], 25.0, places=2)
        self.assertEqual(r["outputs"][0]["freq_source"], "physical")

    def test_num_out_clks_bounds_outputs(self):
        """C_NUM_OUT_CLKS=1 时只应输出 clk_out1（即使 CLKOUT1_USED 缺失）。"""
        r = self._parse({
            "C_PRIM_IN_FREQ": "100.0",
            "C_MMCM_CLKFBOUT_MULT_F": "9.125",
            "C_MMCM_DIVCLK_DIVIDE": "1",
            "C_NUM_OUT_CLKS": "1",
            "C_MMCM_CLKOUT0_DIVIDE_F": "36.5",
        })
        ports = [o["port"] for o in r["outputs"]]
        self.assertEqual(ports, ["clk_out1"],
                         "NUM_OUT_CLKS=1 时不能凭空多出 clk_out2")

    def test_conflicting_text_fields_produce_warning(self):
        """物理值与文本字段矛盾时要记 warning。"""
        r = self._parse({
            "C_PRIM_IN_FREQ": "100.0",
            "C_MMCM_CLKFBOUT_MULT_F": "9.125",
            "C_MMCM_DIVCLK_DIVIDE": "1",
            "C_NUM_OUT_CLKS": "1",
            "C_MMCM_CLKOUT0_DIVIDE_F": "36.5",
            "C_CLKOUT0_ACTUAL_FREQ": "999.0",     # 与物理 25MHz 矛盾
        })
        self.assertTrue(any("矛盾" in w for w in r["warnings"]),
                        f"应有矛盾告警，实际: {r['warnings']}")

    def test_primary_port_field(self):
        """输入端口用 C_PRIMARY_PORT。"""
        r = self._parse({
            "C_PRIMARY_PORT": "clk_in2",
            "C_PRIM_IN_FREQ": "50.0",
            "C_NUM_OUT_CLKS": "1",
            "C_MMCM_CLKFBOUT_MULT_F": "2",
            "C_MMCM_DIVCLK_DIVIDE": "1",
            "C_MMCM_CLKOUT0_DIVIDE_F": "1",
        })
        self.assertEqual(r["input_name"], "clk_in2")

    def test_bram_file_not_misdetected_as_clk_wiz(self):
        """BRAM 的 xci 提到 clk_wiz 字样也不能被当成 clk_wiz。"""
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bram.xci"
            p.write_text(make_xci({
                "C_PRIM_IN_FREQ": "100",
                "C_CLKOUT0_ACTUAL_FREQ": "25",
                "C_INIT_FILE": "clk_wiz_rom.hex",
            }, comp="blk_mem_gen"))
            self.assertIsNone(parse_clk_wiz(str(p)))

    def test_zero_period_does_not_crash(self):
        """CLKIN1_PERIOD=0 不能抛异常（曾抛 ZeroDivisionError）。"""
        r = self._parse({
            "C_MMCM_CLKIN1_PERIOD": "0.000",
            "C_CLKOUT0_ACTUAL_FREQ": "25",
        })
        self.assertIsNone(r)


class TestXdcDedup(unittest.TestCase):
    """用户 xdc 已约束同一 net 时，不能重复生成 create_clock。"""

    def test_user_constraint_skips_auto(self):
        from compat.constraints import build_merged_xdc, ClockNet
        clocks = [ClockNet(net="clk25", freq_mhz=25.0, origin="t")]
        with tempfile.TemporaryDirectory() as d:
            x = Path(d) / "user.xdc"
            x.write_text("create_clock -period 40.000 [get_nets clk25];\n")
            merged = build_merged_xdc([x], clocks)
            n = merged.count("create_clock -period 40.000 [get_nets clk25];")
            self.assertEqual(n, 1, "同一 net 只能有一条 create_clock")
            self.assertIn("跳过自动补充", merged)

    def test_no_user_constraint_still_adds(self):
        from compat.constraints import build_merged_xdc, ClockNet
        clocks = [ClockNet(net="clk25", freq_mhz=25.0, origin="t")]
        with tempfile.TemporaryDirectory() as d:
            x = Path(d) / "user.xdc"
            x.write_text("set_property PACKAGE_PIN A1 [get_ports x];\n")
            merged = build_merged_xdc([x], clocks)
            self.assertEqual(merged.count("[get_nets clk25]"), 1)


class TestResetPolarity(unittest.TestCase):
    """复位极性：MMCME2_BASE 的 RST 是高有效，不能无条件取反。

    旧实现在 `reset_name="reset"`（Vivado C_RESET_LOW=0，高有效）时也生成
    `.RST(~reset)`，导致顶层接 `1'b0` 时 RST 恒为 1 → MMCM 永远复位、
    时钟不输出。这是「使能位反了」的实际症状。
    """

    def test_mmcm_high_active_reset_not_inverted(self):
        """高有效 reset → .RST(reset)，不能出现 ~。"""
        from compat import ip_templates as T
        code = T.gen_clk_wiz_multi(
            "x", 100.0, [{"name": "clk_out1", "fout_mhz": 33.0}],  # 非整数→MMCM
            reset_name="reset", reset_active_low=False)
        rst_lines = [l for l in code.splitlines() if ".RST" in l]
        self.assertTrue(rst_lines)
        self.assertIn(".RST(reset)", rst_lines[0])
        self.assertNotIn("~reset", rst_lines[0])

    def test_mmcm_low_active_reset_inverted(self):
        """低有效 resetn → .RST(~resetn)。"""
        from compat import ip_templates as T
        code = T.gen_clk_wiz_multi(
            "x", 100.0, [{"name": "clk_out1", "fout_mhz": 33.0}],
            reset_name="resetn", reset_active_low=True)
        rst_lines = [l for l in code.splitlines() if ".RST" in l]
        self.assertIn(".RST(~resetn)", rst_lines[0])

    def test_divider_high_active_reset(self):
        """整数分频分支：高有效 → posedge reset / if (reset)。"""
        from compat import ip_templates as T
        code = T.gen_clk_wiz_multi(
            "x", 100.0, [{"name": "clk_out1", "fout_mhz": 25.0}],  # 4 分频
            reset_name="reset", reset_active_low=False)
        self.assertIn("or posedge reset", code)
        self.assertIn("if (reset)", code)
        self.assertNotIn("!reset", code)

    def test_divider_low_active_reset(self):
        """整数分频分支：低有效 → negedge resetn / if (!resetn)。"""
        from compat import ip_templates as T
        code = T.gen_clk_wiz_multi(
            "x", 100.0, [{"name": "clk_out1", "fout_mhz": 25.0}],
            reset_name="resetn", reset_active_low=True)
        self.assertIn("or negedge resetn", code)
        self.assertIn("if (!resetn)", code)


class TestFindClockNet(unittest.TestCase):
    """RTL 例化 → net 名的映射；只有实际连接的端口才生成约束。"""

    def _run(self, verilog: str, outputs: list[dict]) -> list:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "top.v"
            p.write_text(verilog)
            return find_clock_net([p], {"clk_wiz_25MHZ": outputs})

    def _outs(self) -> list[dict]:
        return [
            {"port": "clk_out1", "name": "clk_out1", "fout_mhz": 25.0, "used": True},
            {"port": "clk_out2", "name": "clk_out2", "fout_mhz": 100.0, "used": True},
            {"port": "clk_out3", "name": "clk_out3", "fout_mhz": 200.0, "used": False},
        ]

    def test_only_connected_ports(self):
        """只连了 clk_out1 → 只生成 1 条约束，不因 used=True 而多生成。"""
        v = """
module top;
    wire clk25;
    clk_wiz_25MHZ u_clk_wiz (
        .clk_in1 (CLK100MHZ),
        .reset   (1'b0),
        .clk_out1(clk25),
        .locked  (mmcm_locked)
    );
endmodule
"""
        clocks = self._run(v, self._outs())
        self.assertEqual(len(clocks), 1)
        self.assertEqual(clocks[0].net, "clk25")
        self.assertEqual(clocks[0].freq_mhz, 25.0)

    def test_two_outputs_connected(self):
        v = """
module top;
    wire clk25, clk100;
    clk_wiz_25MHZ u_clk_wiz (
        .clk_out1(clk25),
        .clk_out2(clk100)
    );
endmodule
"""
        clocks = self._run(v, self._outs())
        got = {c.net: c.freq_mhz for c in clocks}
        self.assertEqual(got.get("clk25"), 25.0)
        self.assertEqual(got.get("clk100"), 100.0, "clk_out2 的 100MHz 必须被识别")

    def test_spaces_and_newlines(self):
        """`.clk_out1 ( clk25 )` 带空格也要匹配。"""
        v = """
module top;
    clk_wiz_25MHZ u_clk_wiz (
        .clk_out1
            (
             clk25
            )
    );
endmodule
"""
        clocks = self._run(v, self._outs())
        self.assertEqual(len(clocks), 1)
        self.assertEqual(clocks[0].net, "clk25")

    def test_constant_connection_ignored(self):
        """`.clk_out1(1'b0)` 不是 net，不生成约束。"""
        v = """
module top;
    clk_wiz_25MHZ u_clk_wiz (
        .clk_out1(1'b0)
    );
endmodule
"""
        self.assertEqual(self._run(v, self._outs()), [])

    def test_duplicate_net_kept_once(self):
        """同一 net 被多个输出连接时只保留一条（nextpnr 重复约束会报错）。"""
        v = """
module top;
    wire c;
    clk_wiz_25MHZ u_clk_wiz (
        .clk_out1(c),
        .clk_out2(c)
    );
endmodule
"""
        clocks = self._run(v, self._outs())
        self.assertEqual(len(clocks), 1)


if __name__ == "__main__":
    unittest.main()
