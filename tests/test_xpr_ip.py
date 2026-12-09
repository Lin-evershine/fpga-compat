"""导出 .xpr 时 IP（.xci）登记的正确性。

2026-12-09 真实事故：lab12 导出后在 Vivado 里报「找不到 clk_wiz_25MHZ 模块」。

根因有两层：
1. IP 扫描只认 Vivado 标准布局 <proj>.srcs/sources_1/ip/，而 lab12 的 IP 在
   工程根的 ip/ 下 → .xpr 里没有 IP 条目
2. 源文件/IP 的 UsedIn 少了 implementation（Vivado 自己生成 .xpr 时写三个：
   synthesis + implementation + simulation）

导出流程还会删掉 IP 生成的 .v（让 Vivado 从 .xci 重新生成），所以 IP 一旦漏登记，
Vivado 里就既没有 IP 定义也没有 .v，模块彻底找不到。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from compat.xpr import generate_xpr  # noqa: E402


def _make_project(tmp: Path, ip_layout: str = "root") -> tuple[Path, Path]:
    """造一个最小工程。ip_layout: root | srcs | none"""
    proj = tmp / "proj"
    (proj / "rtl").mkdir(parents=True)
    (proj / "rtl" / "top.v").write_text(
        "module top; clk_wiz_25MHZ u(.clk_in1(1'b0)); endmodule\n")
    if ip_layout == "none":
        return proj, None
    if ip_layout == "root":
        ip = proj / "ip" / "clk_wiz_25MHZ"
    else:
        ip = proj / f"{proj.name}.srcs" / "sources_1" / "ip" / "clk_wiz_25MHZ"
    ip.mkdir(parents=True)
    xci = ip / "clk_wiz_25MHZ.xci"
    xci.write_text("<x/>")
    return proj, xci


def _filesets(xml: str) -> dict[str, list[tuple[str, tuple[str, ...]]]]:
    root = ET.parse(StringIO(xml)).getroot()
    out: dict[str, list] = {}
    for fs in root.iter("FileSet"):
        items = []
        for f in fs.iter("File"):
            used = tuple(a.get("Val") for a in f.iter("Attr")
                         if a.get("Name") == "UsedIn")
            items.append((f.get("Path") or "", used))
        out[fs.get("Name")] = items
    return out


class TestIpDiscovery(unittest.TestCase):
    def test_ip_in_project_root(self):
        """lab12 布局：ip/ 在工程根下。"""
        with tempfile.TemporaryDirectory() as d:
            proj, xci = _make_project(Path(d), "root")
            xml = generate_xpr(proj, "top")
        paths = [p for p, _ in _filesets(xml)["sources_1"]]
        self.assertTrue(any(p.endswith("clk_wiz_25MHZ.xci") for p in paths),
                        f"IP 未被登记，实际文件: {paths}")

    def test_ip_in_vivado_standard_location(self):
        """Vivado 标准布局：<proj>.srcs/sources_1/ip/。"""
        with tempfile.TemporaryDirectory() as d:
            proj, xci = _make_project(Path(d), "srcs")
            xml = generate_xpr(proj, "top")
        paths = [p for p, _ in _filesets(xml)["sources_1"]]
        self.assertTrue(any(p.endswith(".xci") for p in paths))

    def test_no_ip_no_entry(self):
        with tempfile.TemporaryDirectory() as d:
            proj, _ = _make_project(Path(d), "none")
            xml = generate_xpr(proj, "top")
        paths = [p for p, _ in _filesets(xml)["sources_1"]]
        self.assertFalse(any(p.endswith(".xci") for p in paths))

    def test_explicit_ips_argument(self):
        """显式传入优先于目录扫描。"""
        with tempfile.TemporaryDirectory() as d:
            proj, xci = _make_project(Path(d), "root")
            xml = generate_xpr(proj, "top", ips=[xci])
        paths = [p for p, _ in _filesets(xml)["sources_1"]]
        self.assertTrue(any(p.endswith(".xci") for p in paths))

    def test_outside_project_ip_skipped_not_crash(self):
        """工程外的 .xci 无法用 $PPRDIR 相对路径表示，应跳过而不是抛异常。"""
        with tempfile.TemporaryDirectory() as d:
            proj, _ = _make_project(Path(d), "none")
            outside = Path(d) / "elsewhere.xci"
            outside.write_text("<x/>")
            xml = generate_xpr(proj, "top", ips=[outside])
        paths = [p for p, _ in _filesets(xml)["sources_1"]]
        self.assertFalse(any(p.endswith(".xci") for p in paths))


class TestUsedInAttributes(unittest.TestCase):
    def test_source_files_have_three_usedin(self):
        """源文件必须是 synthesis + implementation + simulation。"""
        with tempfile.TemporaryDirectory() as d:
            proj, _ = _make_project(Path(d), "root")
            xml = generate_xpr(proj, "top")
        for path, used in _filesets(xml)["sources_1"]:
            if path.endswith(".v"):
                self.assertEqual(used, ("synthesis", "implementation", "simulation"),
                                 f"{path} 的 UsedIn 不对: {used}")

    def test_ip_has_three_usedin(self):
        """IP 同样需要三个（缺 implementation 会让 Vivado 实现阶段看不到它）。"""
        with tempfile.TemporaryDirectory() as d:
            proj, _ = _make_project(Path(d), "root")
            xml = generate_xpr(proj, "top")
        for path, used in _filesets(xml)["sources_1"]:
            if path.endswith(".xci"):
                self.assertEqual(used, ("synthesis", "implementation", "simulation"))

    def test_constraints_have_two_usedin(self):
        """约束只要 synthesis + implementation（Vivado 原始 .xpr 就是这样）。"""
        with tempfile.TemporaryDirectory() as d:
            proj, _ = _make_project(Path(d), "root")
            (proj / "constraints").mkdir()
            (proj / "constraints" / "a.xdc").write_text("# x\n")
            xml = generate_xpr(proj, "top")
        for path, used in _filesets(xml)["constrs_1"]:
            if path.endswith(".xdc"):
                self.assertEqual(used, ("synthesis", "implementation"))

    def test_testbench_simulation_only(self):
        with tempfile.TemporaryDirectory() as d:
            proj, _ = _make_project(Path(d), "root")
            (proj / "tb").mkdir()
            (proj / "tb" / "t.v").write_text("module t; endmodule\n")
            xml = generate_xpr(proj, "top")
        for path, used in _filesets(xml)["sim_1"]:
            self.assertEqual(used, ("simulation",))


class TestVivadoParity(unittest.TestCase):
    """与真实 Vivado 生成的 .xpr 做结构对齐（用 lab12 的原始文件）。"""

    def test_matches_lab12_structure(self):
        lab = Path.home() / "lab12"
        xpr = lab / "lab12.xpr"
        if not xpr.exists():
            self.skipTest("没有 lab12 工程")
        root = ET.parse(str(xpr)).getroot()
        orig: dict[str, set] = {}
        for fs in root.iter("FileSet"):
            orig[fs.get("Name")] = {
                (f.get("Path") or "").split("/")[-1]
                for f in fs.iter("File")
            }
        ours = _filesets(generate_xpr(lab, "lab12_top"))
        # 原始 .xpr 里已有的文件，我们必须全部登记
        missing = orig.get("sources_1", set()) - {p.split("/")[-1]
                                                  for p, _ in ours["sources_1"]}
        self.assertEqual(missing, set(), f"漏登记: {missing}")


if __name__ == "__main__":
    unittest.main()
