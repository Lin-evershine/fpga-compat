"""端到端跑真实的 `on_export_xpr`。

2026-12-09 教训：导出链路长期零测试覆盖（审计明确指出），所以像
`_export_ignore` 里漏 `import re` 这种错误只能等用户点导出才发现。
这个文件让整条链路在测试里真跑一遍：复制 → 还原 → 写 .xpr → 打包。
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

from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])

import gui.main as gui_main  # noqa: E402
from compat import replacements as R  # noqa: E402

GENERATED = ("// 由 fpga-compat 自动生成，替代 Vivado clk_wiz IP：x\n"
             "module clk_wiz_25MHZ (...);\nendmodule\n")
VIVADO_V = ("// file: clk_wiz_25MHZ.v\n"
            "// (c) Copyright 2008 - 2013 Xilinx, Inc. All rights reserved.\n"
            "module clk_wiz_25MHZ (...);\nendmodule\n")


def _make_project(tmp: Path) -> Path:
    """最小工程：rtl/top.v + ip/clk_wiz/… + 工具与软件目录（不该进包）"""
    proj = tmp / "proj"
    (proj / "rtl").mkdir(parents=True)
    (proj / "ip" / "clk_wiz_25MHZ").mkdir(parents=True)
    (proj / "tools").mkdir()
    (proj / "sw").mkdir()
    (proj / "rtl" / "top.v").write_text("module top; endmodule\n")
    (proj / "rtl" / "sw").mkdir()                      # 嵌套的 sw 不该被误伤
    (proj / "rtl" / "sw" / "nested.v").write_text("module nested; endmodule\n")
    (proj / "tools" / "merge_hex.py").write_text("print(1)\n")
    (proj / "sw" / "shell.c").write_text("int main(){}\n")
    (proj / "build.log").write_text("noise\n")

    xci = proj / "ip" / "clk_wiz_25MHZ" / "clk_wiz_25MHZ.xci"
    xci.write_text("<x/>")
    v = xci.with_suffix(".v")
    v.write_text(VIVADO_V)                             # Vivado 原版
    R.record(proj, xci, v)                             # 记录 + 备份 .orig
    v.write_text(GENERATED)                            # 我们覆盖
    return proj


class TestExportEndToEnd(unittest.TestCase):
    def _run_export(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, True))
        proj = _make_project(tmp)
        out_zip = tmp / "export.zip"

        w = gui_main.MainWindow()
        w.project_root = proj
        w._xpr_info = {
            "sources": [proj / "rtl/top.v", proj / "rtl/sw/nested.v"],
            "generated": [],
            "constrs": [],
            "sims": [],
            "ips": [proj / "ip/clk_wiz_25MHZ/clk_wiz_25MHZ.xci"],
            "top": "top",
            "part": "xc7a100tcsg324-1",
        }
        w.top_module = "top"

        boxes = []
        with mock.patch.object(gui_main.QFileDialog, "getSaveFileName",
                               return_value=(str(out_zip), "")), \
             mock.patch.object(gui_main.QMessageBox, "information",
                               side_effect=lambda *a, **k: boxes.append(("info", a))), \
             mock.patch.object(gui_main.QMessageBox, "warning",
                               side_effect=lambda *a, **k: boxes.append(("warn", a))), \
             mock.patch.object(gui_main.QMessageBox, "question",
                               return_value=gui_main.QMessageBox.No):
            w.on_export_xpr()
        return proj, out_zip, boxes

    def test_export_produces_zip_without_failure(self):
        proj, out_zip, boxes = self._run_export()
        failed = [b for b in boxes if b[0] == "warn" and "导出失败" in str(b[1])]
        self.assertFalse(failed, f"导出报错：{failed}")
        self.assertTrue(out_zip.exists(), "没有生成 zip")

    def test_ip_output_restored_and_generated_dropped(self):
        proj, out_zip, boxes = self._run_export()
        with zipfile.ZipFile(out_zip) as z:
            names = z.namelist()
            vs = [n for n in names if n.endswith("clk_wiz_25MHZ.v")]
            self.assertTrue(vs, "Vivado 的 IP 输出 .v 必须还在包里")
            body = z.read(vs[0]).decode(errors="replace")
            self.assertIn("Xilinx", body, "还原出来的不是 Vivado 原版")
            self.assertNotIn("由 fpga-compat 自动生成", body,
                             "我们生成的等价模块不该进包")
            self.assertTrue(any(n.endswith("clk_wiz_25MHZ.xci") for n in names),
                            "IP 核 .xci 必须保留")

    def test_excluded_noise(self):
        proj, out_zip, boxes = self._run_export()
        with zipfile.ZipFile(out_zip) as z:
            names = z.namelist()
        self.assertFalse(any("/tools/" in n for n in names), "tools/ 不该进包")
        self.assertFalse(any(n.endswith("shell.c") for n in names), "sw/ 不该进包")
        self.assertFalse(any(n.endswith(".log") for n in names), "*.log 不该进包")
        self.assertFalse(any(n.endswith(".xpr.bak") for n in names),
                         ".xpr.bak 不该进包")
        self.assertFalse(any(".fpga-compat" in n for n in names))
        self.assertFalse(any(".orig" in n for n in names))

    def test_file_added_before_export_is_included(self):
        """导出前新加的文件必须进包 —— 这是「顺序对不对」的核心检验。

        GUI 里 `_xpr_info` 是打开工程那一刻的缓存。用户在编辑器里新建
        rtl/new_module.v 之后直接导出，如果白名单读缓存就会漏掉它。
        现在白名单扫磁盘，`.xpr` 也由同一份扫描生成，两边一致。
        """
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, True))
        proj = _make_project(tmp)
        out_zip = tmp / "export.zip"

        w = gui_main.MainWindow()
        w.project_root = proj
        # 模拟「打开工程时的旧缓存」：只有 top.v，没有新文件
        w._xpr_info = {
            "sources": [proj / "rtl/top.v"],
            "generated": [], "constrs": [], "sims": [],
            "ips": [proj / "ip/clk_wiz_25MHZ/clk_wiz_25MHZ.xci"],
            "top": "top", "part": "xc7a100tcsg324-1",
        }
        w.top_module = "top"

        # 用户在这之后新建了一个模块
        (proj / "rtl" / "new_module.v").write_text("module new_module; endmodule\n")

        # 用户对「发现未登记文件，加入工程吗？」答「是」
        with mock.patch.object(gui_main.QFileDialog, "getSaveFileName",
                               return_value=(str(out_zip), "")), \
             mock.patch.object(gui_main.QMessageBox, "information"), \
             mock.patch.object(gui_main.QMessageBox, "warning"), \
             mock.patch.object(gui_main.QMessageBox, "question",
                               return_value=gui_main.QMessageBox.Yes):
            w.on_export_xpr()

        with zipfile.ZipFile(out_zip) as z:
            names = z.namelist()
            xpr = [n for n in names if n.endswith(".xpr")][0]
            xpr_text = z.read(xpr).decode(errors="replace")
        self.assertTrue(any(n.endswith("new_module.v") for n in names),
                        f"导出前新增的文件没进包：{names}")
        self.assertIn("new_module.v", xpr_text,
                      ".xpr 没登记新增文件，Vivado 看不到它")

    def test_unregistered_file_excluded_when_user_says_no(self):
        """用户答「不加入」→ 该文件既不进包也不进 .xpr。

        这条保证「磁盘上有、但不属于工程」的 .v 不会偷偷混进来。
        """
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, True))
        proj = _make_project(tmp)
        out_zip = tmp / "export.zip"

        w = gui_main.MainWindow()
        w.project_root = proj
        w._xpr_info = {
            "sources": [proj / "rtl/top.v"],
            "generated": [], "constrs": [], "sims": [], "ips": [],
            "top": "top", "part": "xc7a100tcsg324-1",
        }
        w.top_module = "top"
        # 试验性模块：用户不想让它进工程
        (proj / "rtl" / "experimental.v").write_text("module experimental; endmodule\n")

        with mock.patch.object(gui_main.QFileDialog, "getSaveFileName",
                               return_value=(str(out_zip), "")), \
             mock.patch.object(gui_main.QMessageBox, "information"), \
             mock.patch.object(gui_main.QMessageBox, "warning"), \
             mock.patch.object(gui_main.QMessageBox, "question",
                               return_value=gui_main.QMessageBox.No):
            w.on_export_xpr()

        with zipfile.ZipFile(out_zip) as z:
            names = z.namelist()
            xpr = [n for n in names if n.endswith(".xpr")][0]
            xpr_text = z.read(xpr).decode(errors="replace")
        self.assertFalse(any(n.endswith("experimental.v") for n in names),
                         "用户拒绝加入的文件不该进包")
        self.assertNotIn("experimental.v", xpr_text,
                         "用户拒绝加入的文件不该进 .xpr")

    def test_file_deleted_before_export_is_dropped(self):
        """反过来：导出前删掉的文件不该出现在包里或 .xpr 里。"""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, True))
        proj = _make_project(tmp)
        (proj / "rtl" / "old.v").write_text("module old; endmodule\n")
        out_zip = tmp / "export.zip"

        w = gui_main.MainWindow()
        w.project_root = proj
        w._xpr_info = {
            "sources": [proj / "rtl/top.v", proj / "rtl/old.v"],
            "generated": [], "constrs": [], "sims": [], "ips": [],
            "top": "top", "part": "xc7a100tcsg324-1",
        }
        w.top_module = "top"
        (proj / "rtl" / "old.v").unlink()          # 用户删掉了

        with mock.patch.object(gui_main.QFileDialog, "getSaveFileName",
                               return_value=(str(out_zip), "")), \
             mock.patch.object(gui_main.QMessageBox, "information"), \
             mock.patch.object(gui_main.QMessageBox, "warning"), \
             mock.patch.object(gui_main.QMessageBox, "question",
                               return_value=gui_main.QMessageBox.No):
            w.on_export_xpr()

        with zipfile.ZipFile(out_zip) as z:
            names = z.namelist()
            xpr = [n for n in names if n.endswith(".xpr")][0]
            xpr_text = z.read(xpr).decode(errors="replace")
        self.assertFalse(any(n.endswith("old.v") for n in names),
                         "已删除的文件还在包里")
        self.assertNotIn("old.v", xpr_text, ".xpr 还登记着已删除的文件")

    def test_unregistered_files_excluded_even_in_source_dirs(self):
        """反向验证：放在 rtl/ 下但没登记进 .xpr 的杂物也不带。

        证明规则不是「按目录名猜」，而是「按 .xpr 登记」。
        """
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, True))
        proj = _make_project(tmp)
        (proj / "rtl" / "stray_backup.v.bak2").write_text("junk\n")
        (proj / "rtl" / "notes.txt").write_text("junk\n")
        out_zip = tmp / "export.zip"

        w = gui_main.MainWindow()
        w.project_root = proj
        w._xpr_info = {
            "sources": [proj / "rtl/top.v"],
            "generated": [], "constrs": [], "sims": [],
            "ips": [proj / "ip/clk_wiz_25MHZ/clk_wiz_25MHZ.xci"],
            "top": "top", "part": "xc7a100tcsg324-1",
        }
        w.top_module = "top"
        with mock.patch.object(gui_main.QFileDialog, "getSaveFileName",
                               return_value=(str(out_zip), "")), \
             mock.patch.object(gui_main.QMessageBox, "information"), \
             mock.patch.object(gui_main.QMessageBox, "warning"), \
             mock.patch.object(gui_main.QMessageBox, "question",
                               return_value=gui_main.QMessageBox.No):
            w.on_export_xpr()
        with zipfile.ZipFile(out_zip) as z:
            names = z.namelist()
        self.assertFalse(any(n.endswith(".bak2") for n in names))
        self.assertFalse(any(n.endswith("notes.txt") for n in names))
        self.assertTrue(any(n.endswith("top.v") for n in names))

    def test_xpr_is_regenerated(self):
        proj, out_zip, boxes = self._run_export()
        with zipfile.ZipFile(out_zip) as z:
            xprs = [n for n in z.namelist() if n.endswith(".xpr")]
            self.assertEqual(len(xprs), 1, f"应恰好一个 .xpr，实际 {xprs}")
            text = z.read(xprs[0]).decode(errors="replace")
            self.assertIn("TopModule", text)
            self.assertIn("top", text)
            self.assertIn(".xci", text)


if __name__ == "__main__":
    unittest.main()
