"""清单机制审计（2026-12-09 manifest-auditor）反例固化。

审计结论：F1「默认 Yes + 扫不到当不存在」会让用户一回车丢文件；
F3 lab12 两份同名 .xci 会同时进 .xpr；F4 IP 目录绕过排除规则；
F5 子目录源文件永远不被提示。这里逐条钉死。
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402
_app = QApplication.instance() or QApplication([])

import gui.main as gui_main  # noqa: E402

from compat import project_manifest as pm  # noqa: E402


def _proj(tmp: Path) -> Path:
    p = tmp / "proj"
    (p / "rtl").mkdir(parents=True)
    (p / "rtl" / "top.v").write_text("module top; endmodule\n")
    return p


def _window(proj: Path, out: Path, sources=None, ips=None, answer=QMessageBox.No):
    w = gui_main.MainWindow()
    w.project_root = proj
    w._xpr_info = {"sources": sources or [proj / "rtl/top.v"],
                   "generated": [], "constrs": [], "sims": [],
                   "ips": ips or [], "top": "top", "part": "xc7a100tcsg324-1"}
    w.top_module = "top"
    asked = []

    def _q(*a, **k):
        asked.append(a[1])
        return answer
    with mock.patch.object(gui_main.QFileDialog, "getSaveFileName",
                           return_value=(str(out), "")), \
         mock.patch.object(gui_main.QMessageBox, "information"), \
         mock.patch.object(gui_main.QMessageBox, "warning"), \
         mock.patch.object(gui_main.QMessageBox, "question", side_effect=_q):
        w.on_export_xpr()
    return w, asked


def _zip_names(out: Path) -> list[str]:
    with zipfile.ZipFile(out) as z:
        return z.namelist()


class TestF1_MissingByDiskNotScan(unittest.TestCase):
    """清单里有、磁盘上在、但扫描扫不到的文件，绝不能被报成 missing。"""

    def test_subdir_file_not_reported_missing(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            proj = _proj(tmp)
            (proj / "rtl" / "sub").mkdir()
            (proj / "rtl" / "sub" / "x.v").write_text("module x; endmodule\n")
            m = pm.Manifest(sources=["rtl/top.v", "rtl/sub/x.v"])
            dd = pm.diff(proj, m)
            self.assertEqual(dd.missing, [], f"扫不到≠不存在：{dd.missing}")
            self.assertEqual(dd.orphans, [], "清单已登记，不该再问加入")

    def test_deleted_file_still_reported_missing(self):
        with tempfile.TemporaryDirectory() as d:
            proj = _proj(Path(d))
            m = pm.Manifest(sources=["rtl/top.v", "rtl/gone.v"])
            dd = pm.diff(proj, m)
            self.assertEqual(dd.missing, ["rtl/gone.v"])


class TestF5_SubdirSourcesAreDiscovered(unittest.TestCase):
    """rtl/sub/ 和 Vivado imports/ 布局都要被扫到、被提示、能进包。"""

    def test_rtl_subdir_discovered_and_exported(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            proj = _proj(tmp)
            (proj / "rtl" / "sub").mkdir()
            (proj / "rtl" / "sub" / "x.v").write_text("module x; endmodule\n")
            out = tmp / "e.zip"
            w, asked = _window(proj, out, answer=QMessageBox.Yes)
            names = _zip_names(out)
            self.assertTrue(any(n.endswith("sub/x.v") for n in names), names)
            self.assertTrue(any("未登记" in a for a in asked), "子目录文件该被提示")

    def test_srcs_imports_layout_discovered(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            proj = tmp / "proj"
            imp = proj / "proj.srcs" / "sources_1" / "imports"
            imp.mkdir(parents=True)
            (imp / "y.v").write_text("module y; endmodule\n")
            (proj / "rtl").mkdir()
            (proj / "rtl" / "top.v").write_text("module top; endmodule\n")
            out = tmp / "e.zip"
            _window(proj, out, answer=QMessageBox.Yes)
            names = _zip_names(out)
            self.assertTrue(any(n.endswith("imports/y.v") for n in names), names)

    def test_ip_dir_not_scanned_as_source(self):
        """rtl/ip/ 下的东西是 IP 目录，不能被当成用户源文件。"""
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            proj = _proj(tmp)
            (proj / "rtl" / "ip").mkdir()
            (proj / "rtl" / "ip" / "gen.v").write_text("module gen; endmodule\n")
            out = tmp / "e.zip"
            w, asked = _window(proj, out, answer=QMessageBox.Yes)
            names = _zip_names(out)
            self.assertFalse(any(n.endswith("rtl/ip/gen.v") for n in names), names)


class TestF3_DuplicateIpNotAdded(unittest.TestCase):
    """清单已有一个 clk_wiz.xci，磁盘另一处同名 .xci 不能被加进去。"""

    def test_second_same_name_xci_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            proj = _proj(tmp)
            a = proj / "ip" / "clk_wiz"; a.mkdir(parents=True)
            (a / "clk_wiz.xci").write_text("<a/>")
            b = proj / "proj.srcs" / "ip" / "clk_wiz"; b.mkdir(parents=True)
            (b / "clk_wiz.xci").write_text("<b/>")
            out = tmp / "e.zip"
            w, asked = _window(proj, out, ips=[a / "clk_wiz.xci"],
                               answer=QMessageBox.Yes)
            with zipfile.ZipFile(out) as z:
                xpr = z.read([n for n in z.namelist() if n.endswith(".xpr")][0]).decode()
            self.assertEqual(xpr.count("clk_wiz.xci"), 1,
                             f"同名 .xci 进了两次：\n{xpr}")
            self.assertFalse(any("clk_wiz.xci" in a for a in asked),
                             "重复 IP 不该弹窗问用户")


class TestF4_IpDirRespectsExclusion(unittest.TestCase):
    """IP 目录整包进白名单时，.orig/.tmp/.bak/synth/sim 仍要排除。"""

    def test_ip_dir_junk_excluded(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            proj = _proj(tmp)
            ipd = proj / "ip" / "foo"; ipd.mkdir(parents=True)
            (ipd / "foo.xci").write_text("<x/>")
            for junk in ("foo.v.orig", "foo.v.tmp", "foo.v.bak", ".DS_Store"):
                (ipd / junk).write_text("junk\n")
            (ipd / "synth").mkdir(); (ipd / "synth" / "s.v").write_text("module s; endmodule\n")
            (ipd / "foo.v").write_text("// Vivado 原版\nmodule foo; endmodule\n")
            out = tmp / "e.zip"
            _window(proj, out, ips=[ipd / "foo.xci"], answer=QMessageBox.Yes)
            names = _zip_names(out)
            for junk in ("foo.v.orig", "foo.v.tmp", "foo.v.bak", ".DS_Store", "synth/s.v"):
                self.assertFalse(any(n.endswith(junk) for n in names), f"{junk} 进了包：{names}")
            self.assertTrue(any(n.endswith("ip/foo/foo.v") for n in names), "Vivado 原版要在")
            self.assertTrue(any(n.endswith("foo.xci") for n in names))


class TestGuiEntriesSyncManifest(unittest.TestCase):
    """GUI 的增删入口必须同步清单——这是清单不过期的前提。

    用户观察：改文件数量只有 GUI / 命令行 / 一键替换三种途径，前两种都在
    GUI 里，只要入口都登记了，清单就不会过期。导出前的「要不要加入」
    弹窗只该在用户绕过 GUI（Finder 拖文件进来）时才出现。
    """

    def _w(self, proj):
        w = gui_main.MainWindow()
        w.project_root = proj
        w._xpr_info = {"sources": [proj / "rtl/top.v"], "generated": [],
                       "constrs": [], "sims": [], "ips": [],
                       "top": "top", "part": "xc7a100tcsg324-1"}
        w.top_module = "top"
        return w

    def test_new_file_registers(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d); proj = _proj(tmp)
            w = self._w(proj)
            with mock.patch.object(gui_main.QFileDialog, "getSaveFileName",
                                   return_value=(str(proj / "rtl/new.v"), "")), \
                 mock.patch.object(gui_main.QMessageBox, "information"), \
                 mock.patch.object(gui_main.QMessageBox, "warning"):
                w.on_new_file()
            m = pm.load(proj)
            self.assertIsNotNone(m)
            self.assertIn("rtl/new.v", m.sources)

    def test_add_file_registers(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d); proj = _proj(tmp)
            src = tmp / "ext.v"; src.write_text("module ext; endmodule\n")
            w = self._w(proj)
            with mock.patch.object(gui_main.QFileDialog, "getOpenFileNames",
                                   return_value=([str(src)], "")), \
                 mock.patch.object(gui_main.QMessageBox, "information"), \
                 mock.patch.object(gui_main.QMessageBox, "warning"):
                w.on_add_file()
            m = pm.load(proj)
            self.assertIn("rtl/ext.v", m.sources)

    def test_remove_file_drops(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d); proj = _proj(tmp)
            (proj / "rtl/old.v").write_text("module old; endmodule\n")
            w = self._w(proj)
            w._manifest_add(proj / "rtl/old.v")
            self.assertIn("rtl/old.v", pm.load(proj).sources)
            w._manifest_drop(proj / "rtl/old.v")
            self.assertNotIn("rtl/old.v", pm.load(proj).sources)
            self.assertTrue((proj / "rtl/old.v").exists(), "只删清单，不删文件")

    def test_export_after_gui_add_has_no_prompt(self):
        """GUI 加完直接导出：清单已同步，不该再弹「未登记」。"""
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d); proj = _proj(tmp)
            w = self._w(proj)
            (proj / "rtl/new.v").write_text("module new; endmodule\n")
            w._manifest_add(proj / "rtl/new.v")
            out = tmp / "e.zip"
            _, asked = _window(proj, out, answer=QMessageBox.No)
            self.assertEqual(asked, [], f"GUI 加过的文件不该再问：{asked}")
            self.assertTrue(any(n.endswith("rtl/new.v") for n in _zip_names(out)))


class TestDefaultsAreNo(unittest.TestCase):
    """加文件/删文件两个弹窗的默认按钮都该是 No。"""

    def test_default_button_is_no(self):
        src = (Path(__file__).resolve().parent.parent / "gui" / "main.py").read_text()
        # 粗检：两处 question 调用的最后一个参数
        import re
        for title in ("发现未登记的文件", "清单里有文件已不存在"):
            i = src.index(title)
            call = src[i:src.index(")", src.index("QMessageBox.Yes | QMessageBox.No", i)) + 1]
            self.assertTrue(call.rstrip().endswith("QMessageBox.No)"),
                            f"「{title}」的默认按钮不是 No")


if __name__ == "__main__":
    unittest.main()
