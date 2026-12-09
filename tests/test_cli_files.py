"""命令行入口也维护同一份工程清单。

清单是 GUI 与 CLI 的**共用真源**：不管从哪边增删文件，另一侧都看得到。
这条保证「清单只在 GUI 里维护」的说法不成立——命令行是一等公民。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from compat import cli  # noqa: E402
from compat import project_manifest as pm  # noqa: E402


def _proj(tmp: Path) -> Path:
    p = tmp / "proj"
    (p / "rtl").mkdir(parents=True)
    (p / "constrs").mkdir()
    (p / "rtl" / "top.v").write_text("module top; endmodule\n")
    (p / "constrs" / "a.xdc").write_text("create_clock -period 10 [get_ports clk]\n")
    return p


def _run(args: list[str]) -> int:
    return cli.main(args)


class TestCliFiles(unittest.TestCase):
    def test_sync_creates_manifest(self):
        with tempfile.TemporaryDirectory() as d:
            proj = _proj(Path(d))
            self.assertIsNone(pm.load(proj))
            self.assertEqual(_run(["files", "sync", str(proj)]), 0)
            m = pm.load(proj)
            self.assertIsNotNone(m, "sync 应建立清单")
            self.assertIn("rtl/top.v", m.sources)
            self.assertIn("constrs/a.xdc", m.constrs)

    def test_add_registers_file(self):
        with tempfile.TemporaryDirectory() as d:
            proj = _proj(Path(d))
            (proj / "rtl" / "extra.v").write_text("module extra; endmodule\n")
            self.assertEqual(_run(["files", "add", str(proj), "rtl/extra.v"]), 0)
            self.assertIn("rtl/extra.v", pm.load(proj).sources)

    def test_remove_drops_but_keeps_file(self):
        with tempfile.TemporaryDirectory() as d:
            proj = _proj(Path(d))
            _run(["files", "sync", str(proj)])
            self.assertEqual(_run(["files", "remove", str(proj), "rtl/top.v"]), 0)
            self.assertNotIn("rtl/top.v", pm.load(proj).sources)
            self.assertTrue((proj / "rtl/top.v").exists(), "只改清单，不删文件")

    def test_list_reports_missing_on_disk(self):
        with tempfile.TemporaryDirectory() as d:
            proj = _proj(Path(d))
            _run(["files", "sync", str(proj)])
            (proj / "rtl" / "gone.v").write_text("module gone; endmodule\n")
            _run(["files", "add", str(proj), "rtl/gone.v"])
            (proj / "rtl" / "gone.v").unlink()
            # 清单里还留着，但磁盘上没了 → load 仍能读，resolve 会跳过
            m = pm.load(proj)
            self.assertIn("rtl/gone.v", m.sources)
            got = pm.resolve(proj, m)
            self.assertNotIn(proj / "rtl/gone.v", got["sources"])

    def test_cli_and_module_share_same_manifest(self):
        """CLI 写的清单，模块 API 读得到；反之亦然。"""
        with tempfile.TemporaryDirectory() as d:
            proj = _proj(Path(d))
            _run(["files", "sync", str(proj)])
            m = pm.load(proj)
            m.tb.append("tb/tb.v")
            pm.save(proj, m)
            data = json.loads(pm.manifest_path(proj).read_text())
            self.assertIn("tb/tb.v", data["tb"])


class TestManifestPathConstants(unittest.TestCase):
    def test_path_is_under_project(self):
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d)
            p = pm.manifest_path(proj)
            self.assertEqual(p.parent.name, ".fpga-compat")
            self.assertEqual(p.name, "project.json")


if __name__ == "__main__":
    unittest.main()
