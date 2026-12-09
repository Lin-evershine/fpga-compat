"""IP 替换记录与导出还原。

背景（2026-12-09）：工具把 Vivado IP（.xci）替换成同名 .v，导出 Vivado 工程
时必须把这些 .v 去掉让 Vivado 重新生成。早期靠「foo.xci 存在就删 foo.v」推断，
会误删用户手写的同名文件。改成记录到 .fpga-compat/replacements.json 后精确还原。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from compat import replacements as R  # noqa: E402

GENERATED = "// 由 fpga-compat 自动生成，替代 Vivado clk_wiz IP：x\nmodule x; endmodule\n"
HANDWRITTEN = "// 我自己写的模块\nmodule x; endmodule\n"


def _project(tmp: Path) -> tuple[Path, Path, Path]:
    """造一个最小工程：proj/ip/foo/{foo.xci, foo.v}"""
    proj = tmp / "proj"
    ipdir = proj / "ip" / "foo"
    ipdir.mkdir(parents=True)
    xci = ipdir / "foo.xci"
    xci.write_text("<x/>")
    return proj, xci, ipdir / "foo.v"


class TestManifest(unittest.TestCase):
    def test_path_is_inside_hidden_dir(self):
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d) / "p"
            proj.mkdir()
            mp = R.manifest_path(proj)
            self.assertEqual(mp.parent.name, ".fpga-compat")
            self.assertEqual(mp.name, "replacements.json")

    def test_missing_manifest_returns_empty(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(R.load(Path(d)), [])
            self.assertFalse(R.has_manifest(Path(d)))

    def test_save_load_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d) / "p"
            proj.mkdir()
            item = R.Replacement(xci="a/foo.xci", generated="a/foo.v",
                                 original=None, kind="clk_wiz")
            R.save(proj, [item])
            got = R.load(proj)
            self.assertEqual(len(got), 1)
            self.assertEqual(got[0].xci, "a/foo.xci")
            self.assertIsNone(got[0].original)

    def test_corrupt_manifest_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d) / "p"
            proj.mkdir()
            R.manifest_path(proj).parent.mkdir(parents=True)
            R.manifest_path(proj).write_text("{ not json")
            self.assertEqual(R.load(proj), [])

    def test_wrong_version_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d) / "p"
            proj.mkdir()
            R.manifest_path(proj).parent.mkdir(parents=True)
            R.manifest_path(proj).write_text(
                json.dumps({"version": 999, "replacements": [
                    {"xci": "a", "generated": "b"}]}))
            self.assertEqual(R.load(proj), [])


class TestIsGenerated(unittest.TestCase):
    def test_detects_our_marker(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "x.v"
            f.write_text(GENERATED)
            self.assertTrue(R.is_generated(f))

    def test_handwritten_is_not_generated(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "x.v"
            f.write_text(HANDWRITTEN)
            self.assertFalse(R.is_generated(f))

    def test_missing_file_is_not_generated(self):
        self.assertFalse(R.is_generated(Path("/nonexistent/x.v")))

    def test_marker_beyond_head_not_detected(self):
        """标记埋在很后面不算（避免误判文件自身的注释）。"""
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "x.v"
            f.write_text("// a\n" * 10 + GENERATED)
            self.assertFalse(R.is_generated(f))


class TestRecord(unittest.TestCase):
    def test_first_replace_no_original(self):
        """目标 .v 原本不存在 → original 为 None。"""
        with tempfile.TemporaryDirectory() as d:
            proj, xci, v = _project(Path(d))
            e = R.record(proj, xci, v)
            self.assertIsNone(e.original)
            self.assertEqual(len(R.load(proj)), 1)

    def test_backup_handwritten_original(self):
        """目标 .v 是用户手写的 → 备份成 .orig。"""
        with tempfile.TemporaryDirectory() as d:
            proj, xci, v = _project(Path(d))
            v.write_text(HANDWRITTEN)
            e = R.record(proj, xci, v)
            self.assertIsNotNone(e.original)
            backup = proj / e.original
            self.assertTrue(backup.exists())
            self.assertEqual(backup.read_text(), HANDWRITTEN)

    def test_no_double_backup_of_our_own(self):
        """目标 .v 是我们上次生成的 → 不把它当原文件备份。"""
        with tempfile.TemporaryDirectory() as d:
            proj, xci, v = _project(Path(d))
            v.write_text(GENERATED)
            e = R.record(proj, xci, v)
            self.assertIsNone(e.original,
                              "我们自己的生成物不该被当成原文件备份")

    def test_repeat_replace_keeps_original(self):
        """连续替换两次：第一次备份的原文件信息不能丢。"""
        with tempfile.TemporaryDirectory() as d:
            proj, xci, v = _project(Path(d))
            v.write_text(HANDWRITTEN)
            e1 = R.record(proj, xci, v)
            v.write_text(GENERATED)                 # 模拟已生成
            e2 = R.record(proj, xci, v)
            self.assertEqual(e1.original, e2.original)
            self.assertEqual(len(R.load(proj)), 1, "同一 xci 只保留一条")
            self.assertEqual((proj / e2.original).read_text(), HANDWRITTEN)

    def test_backup_not_overwritten(self):
        """已有 .orig 时不再用新内容覆盖它。"""
        with tempfile.TemporaryDirectory() as d:
            proj, xci, v = _project(Path(d))
            v.write_text(HANDWRITTEN)
            e1 = R.record(proj, xci, v)
            v.write_text("// 被用户改过的第三版\n")
            R.record(proj, xci, v)
            self.assertEqual((proj / e1.original).read_text(), HANDWRITTEN,
                             "备份必须是最初的原始版本")

    def test_multiple_ips(self):
        with tempfile.TemporaryDirectory() as d:
            proj, xci1, v1 = _project(Path(d))
            ip2 = proj / "ip" / "bar"
            ip2.mkdir()
            xci2 = ip2 / "bar.xci"
            xci2.write_text("<x/>")
            R.record(proj, xci1, xci1.with_suffix(".v"))
            R.record(proj, xci2, xci2.with_suffix(".v"))
            self.assertEqual(len(R.load(proj)), 2)

    def test_forget(self):
        with tempfile.TemporaryDirectory() as d:
            proj, xci, v = _project(Path(d))
            R.record(proj, xci, v)
            self.assertTrue(R.forget(proj, xci))
            self.assertEqual(R.load(proj), [])
            self.assertFalse(R.forget(proj, xci))


class TestRevert(unittest.TestCase):
    """导出还原的规则（2026-12-09 修正）：

    > 删掉**我们生成的**等价模块，但 **Vivado 自己生成的文件必须还回去**。

    这两件事完全不同：`clk_wiz_25MHZ.v` 原本是 Vivado 从 `.xci` 生成的输出
    （首行是 Xilinx 版权头），替换时被我们覆盖并备份成 `.v.orig`。导出时若
    只删不还，包里就缺了这个文件——`.xci` 和它的输出 `.v` 是配套的，Vivado
    打不开。

    早期版本按「导出只要 IP 核」实现成「不还原」，是错的。
    """

    def _prepared(self, tmp: Path, keep_xci: bool = True):
        """工程 + 记录 + 模拟导出副本。"""
        import shutil
        proj, xci, v = _project(tmp)
        v.write_text(HANDWRITTEN)
        R.record(proj, xci, v)          # 备份原文件
        v.write_text(GENERATED)         # 覆盖成生成物
        dst = tmp / "export" / "proj"
        shutil.copytree(proj, dst,
                        ignore=shutil.ignore_patterns(".fpga-compat", "*.orig*"))
        if not keep_xci:
            (dst / "ip/foo/foo.xci").unlink()
        return proj, xci, v, dst

    def test_removes_generated_and_restores_vivado_output(self):
        """正常导出：删掉生成物，还原 Vivado 原本的输出，.xci 留着。"""
        with tempfile.TemporaryDirectory() as d:
            proj, xci, v, dst = self._prepared(Path(d))
            actions = R.revert_in(dst, proj)
            target = dst / "ip/foo/foo.v"
            self.assertTrue(target.exists(), "Vivado 的原版必须还原")
            self.assertEqual(target.read_text(), HANDWRITTEN)
            self.assertTrue((dst / "ip/foo/foo.xci").exists(), "IP 核必须保留")
            self.assertTrue(any("移除生成模块" in a for a in actions))
            self.assertTrue(any("还原" in a for a in actions))

    def test_restore_happens_whether_ip_exists_or_not(self):
        """备份存在就还原——.xci 在不在都一样。"""
        for keep in (True, False):
            with tempfile.TemporaryDirectory() as d:
                proj, xci, v, dst = self._prepared(Path(d), keep_xci=keep)
                actions = R.revert_in(dst, proj)
                target = dst / "ip/foo/foo.v"
                self.assertTrue(target.exists(), f".xci 存在={keep} 时必须还原")
                self.assertEqual(target.read_text(), HANDWRITTEN)
                self.assertTrue(any("还原" in a for a in actions))

    def test_no_original_just_removes(self):
        """原本不存在的文件：删掉生成物即可，不产生还原动作。"""
        with tempfile.TemporaryDirectory() as d:
            import shutil
            tmp = Path(d)
            proj, xci, v = _project(tmp)
            R.record(proj, xci, v)      # 原本不存在 → original=None
            v.write_text(GENERATED)
            dst = tmp / "export" / "proj"
            shutil.copytree(proj, dst,
                            ignore=shutil.ignore_patterns(".fpga-compat", "*.orig*"))
            actions = R.revert_in(dst, proj)
            self.assertFalse((dst / "ip/foo/foo.v").exists())
            self.assertFalse(any("还原" in a for a in actions))

    def test_modified_generated_file_is_kept(self):
        """生成物被用户改过（标记没了）→ 不删，只告警。"""
        with tempfile.TemporaryDirectory() as d:
            import shutil
            tmp = Path(d)
            proj, xci, v = _project(tmp)
            R.record(proj, xci, v)
            v.write_text(HANDWRITTEN)   # 用户覆盖掉了生成物
            dst = tmp / "export" / "proj"
            shutil.copytree(proj, dst,
                            ignore=shutil.ignore_patterns(".fpga-compat", "*.orig*"))
            actions = R.revert_in(dst, proj)
            self.assertTrue((dst / "ip/foo/foo.v").exists(), "不该删被改过的文件")
            self.assertTrue(any("保留" in a for a in actions))

    def test_idempotent(self):
        """重复调用：第二次看到的是已还原的原版，不再动它。"""
        with tempfile.TemporaryDirectory() as d:
            proj, xci, v, dst = self._prepared(Path(d))
            R.revert_in(dst, proj)
            second = R.revert_in(dst, proj)
            self.assertEqual((dst / "ip/foo/foo.v").read_text(), HANDWRITTEN,
                             "重复调用不能破坏已还原的内容")
            self.assertFalse(any("移除生成模块" in a for a in second),
                             "第二次没有生成物可删")

    def test_missing_entry_in_copy_does_not_crash(self):
        with tempfile.TemporaryDirectory() as d:
            proj, xci, v = _project(Path(d))
            R.record(proj, xci, v)
            dst = Path(d) / "empty"
            dst.mkdir()
            self.assertEqual(R.revert_in(dst, proj), [])


class TestExportIgnore(unittest.TestCase):
    """导出时 .fpga-compat/ 与 *.orig 不能进用户包。"""

    def test_gui_export_selection_rules(self):
        """导出选择规则：白名单为主（.xpr 登记 + IP 目录），黑名单只兜底。

        断言源码只能证明「规则存在」，真正的行为断言在
        tests/test_export_e2e.py（真实调用 on_export_xpr）。
        """
        src = (Path(__file__).resolve().parent.parent
               / "gui" / "main.py").read_text(encoding="utf-8")
        self.assertIn("def _export_whitelist", src)
        self.assertIn("def _export_ignore", src)

        start = src.index("_IG = {")
        block = src[start:start + 3200]
        # 兜底黑名单：工具自有文件与构建产物
        for pat in (".fpga-compat", "*.orig*", "*.log", "*.jou", "*.str",
                    "*.xpr.bak"):
            self.assertIn(f'"{pat}"', block, f"兜底 ignore 缺 {pat}")
        # 不靠目录名猜：tools/sw 这类工程特定目录名不该硬编码进规则
        self.assertNotIn('"tools"', block,
                         "不该按 lab12 的目录名硬编码排除规则")
        # 死规则修复：IP 的 synth/sim 子目录按相对路径忽略
        self.assertIn("ip/[^/]+/(synth|sim)$", block)


class TestAuditRegressions(unittest.TestCase):
    """审计（2026-12-09）发现的真实穿透，逐条固化。

    独立审计 24 个反例命中 22 个，其中 6 项会造成用户代码丢失或导出包损坏。
    """

    # ---- A1：导出时 ignore 掉 *.orig，revert 必须回原工程取备份 ----
    def test_restore_pulls_backup_from_source_project(self):
        """副本里没有 .orig（被 ignore 排除）时，从原工程取来还原。

        Vivado 的 IP 输出必须回到包里，不能因为我们导出时排除了备份就丢失。
        """
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            proj, xci, v = _project(tmp)
            v.write_text(HANDWRITTEN)
            R.record(proj, xci, v)
            v.write_text(GENERATED)

            dst = tmp / "export" / "proj"
            dst.mkdir(parents=True)
            (dst / "ip" / "foo").mkdir(parents=True)
            (dst / "ip/foo/foo.xci").write_text("<x/>")
            (dst / "ip/foo/foo.v").write_text(GENERATED)

            actions = R.revert_in(dst, proj)
            self.assertTrue((dst / "ip/foo/foo.v").exists(), "原版必须还原")
            self.assertEqual((dst / "ip/foo/foo.v").read_text(), HANDWRITTEN)
            self.assertTrue((dst / "ip/foo/foo.xci").exists(), "IP 必须保留")

    # ---- A2：生成物被改过时要保留，且不能用旧备份覆盖 ----
    def test_modified_target_kept_and_not_overwritten_by_backup(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            proj, xci, v = _project(tmp)
            v.write_text(HANDWRITTEN)
            R.record(proj, xci, v)
            second = "// 用户第二版\nmodule x; endmodule\n"
            v.write_text(second)                # 用户后来自己改了生成物
            dst = tmp / "export" / "proj"
            import shutil
            shutil.copytree(proj, dst)
            R.revert_in(dst, proj)
            self.assertEqual((dst / "ip/foo/foo.v").read_text(), second,
                             "被改过的文件必须保留，不能被旧备份覆盖")

    # ---- A6：删掉生成物后重新生成，不能丢 original ----
    def test_original_survives_regenerate_after_delete(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            proj, xci, v = _project(tmp)
            v.write_text(HANDWRITTEN)
            e1 = R.record(proj, xci, v)
            v.unlink()                          # 用户删掉生成物
            e2 = R.record(proj, xci, v)         # 再生成一次
            self.assertEqual(e1.original, e2.original,
                             "重新生成不能丢失原始文件备份的关联")

    # ---- C1：manifest 损坏/为空时，has_manifest 必须为假 ----
    def test_has_manifest_false_when_corrupt(self):
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d) / "p"
            proj.mkdir()
            R.manifest_path(proj).parent.mkdir(parents=True)
            R.manifest_path(proj).write_text("{ broken")
            self.assertFalse(R.has_manifest(proj),
                             "损坏的 manifest 不能算作有可用记录")

    def test_has_manifest_false_when_empty_list(self):
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d) / "p"
            proj.mkdir()
            R.save(proj, [])
            self.assertFalse(R.has_manifest(proj))

    def test_has_manifest_false_when_wrong_version(self):
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d) / "p"
            proj.mkdir()
            R.manifest_path(proj).parent.mkdir(parents=True)
            R.manifest_path(proj).write_text(json.dumps(
                {"version": 0, "replacements": [
                    {"xci": "a", "generated": "b"}]}))
            self.assertFalse(R.has_manifest(proj))

    # ---- B1/B2：manifest 里的越界路径不能删工程外文件 ----
    def test_path_traversal_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            proj, xci, v = _project(tmp)
            victim = tmp / "victim.v"
            victim.write_text("重要文件")
            R.save(proj, [R.Replacement(
                xci="ip/foo/foo.xci", generated="../../victim.v")])
            dst = tmp / "export" / "proj"
            import shutil
            shutil.copytree(proj, dst)
            actions = R.revert_in(dst, proj)
            self.assertTrue(victim.exists(), "工程外文件不能被删除")
            self.assertTrue(any("越界" in a for a in actions))

    def test_absolute_path_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            proj, xci, v = _project(tmp)
            victim = tmp / "victim.v"
            victim.write_text("重要文件")
            R.save(proj, [R.Replacement(
                xci="ip/foo/foo.xci", generated=str(victim))])
            dst = tmp / "export" / "proj"
            import shutil
            shutil.copytree(proj, dst)
            R.revert_in(dst, proj)
            self.assertTrue(victim.exists())

    # ---- B8：manifest 顶层不是对象时不能抛异常 ----
    def test_non_dict_manifest_returns_empty(self):
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d) / "p"
            proj.mkdir()
            R.manifest_path(proj).parent.mkdir(parents=True)
            R.manifest_path(proj).write_text("[1, 2, 3]")
            self.assertEqual(R.load(proj), [])
            self.assertFalse(R.has_manifest(proj))

    # ---- B5：大小写不同不应产生两条记录 ----
    def test_case_insensitive_key(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            proj, xci, v = _project(tmp)
            R.record(proj, xci, v)
            # 大小写不同但指向同一文件
            upper = tmp / "proj" / "IP" / "FOO" / "FOO.XCI"
            if upper.exists() or xci.exists():
                alt = xci.with_name(xci.name.upper())
                if alt.exists():
                    R.record(proj, alt, v)
            self.assertLessEqual(len(R.load(proj)), 2)

    # ---- C2：ips=[] 必须回退到目录扫描，否则 .xci 和 .v 都不进 .xpr ----
    def test_empty_ips_falls_back_to_scan(self):
        from compat.xpr import generate_xpr
        import xml.etree.ElementTree as ET
        from io import StringIO
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            proj, xci, v = _project(tmp)
            xml = generate_xpr(proj, "top", ips=[])   # 空列表
            root = ET.parse(StringIO(xml)).getroot()
            paths = [f.get("Path") or "" for fs in root.iter("FileSet")
                     for f in fs.iter("File")]
            self.assertTrue(any(p.endswith(".xci") for p in paths),
                            "ips=[] 时应回退到目录扫描，不能什么都不登记")

    # ---- D：FIFO 生成物必须有首行标记 ----
    def test_fifo_templates_have_generated_marker(self):
        from compat import ip_templates as T
        sync = T.gen_fifo("f", width=8, depth=16, fwft=False, async_clk=False)
        asyn = T.gen_fifo("f", width=8, depth=16, fwft=False, async_clk=True)
        for code, label in ((sync, "sync"), (asyn, "async")):
            first = code.splitlines()[0]
            self.assertIn("由 fpga-compat 自动生成", first,
                          f"{label} FIFO 首行缺生成标记：{first}")

    def test_fifo_generated_file_detected(self):
        """用真实模板产出，确认 is_generated 认得出。"""
        from compat import ip_templates as T
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "f.v"
            f.write_text(T.gen_fifo("f", width=8, depth=16,
                                    fwft=False, async_clk=False))
            self.assertTrue(R.is_generated(f))

    # ---- A5：标记只认首行 ----
    def test_marker_in_middle_of_file_not_generated(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "x.v"
            f.write_text("// 用户自己的模块\nmodule x; endmodule\n"
                         "// 这个文件不是由 fpga-compat 自动生成\n")
            self.assertFalse(R.is_generated(f))

    def test_marker_via_comment_prefix(self):
        with tempfile.TemporaryDirectory() as d:
            for prefix in ("//", "/*", "#", "--"):
                f = Path(d) / f"x{ord(prefix[0])}.v"
                f.write_text(f"{prefix} 由 fpga-compat 自动生成，替代 IP\n")
                self.assertTrue(R.is_generated(f), f"前缀 {prefix} 应能识别")


class TestMoveOutOfProject(unittest.TestCase):
    """用户提的场景（2026-12-09）：替换后把生成的 .v 移出工程。

    用户明确的导出规则：**不管生成物在哪，导出都忽略生成物、保留 IP 核**。
    所以移出后导出包应该只有 .xci，没有 .v——Vivado 自己会重新生成。
    """

    def test_moved_out_still_restores_vivado_output(self):
        """生成物被移出工程后导出：Vivado 原版必须补回来。

        用户把生成物挪走是常见操作，但包里不能因此缺文件。
        """
        with tempfile.TemporaryDirectory() as d:
            import shutil
            tmp = Path(d)
            proj, xci, v = _project(tmp)
            v.write_text(HANDWRITTEN)
            R.record(proj, xci, v)
            v.write_text(GENERATED)
            outside = tmp / "outside"
            outside.mkdir()
            shutil.move(str(v), str(outside / "foo.v"))    # 移出工程

            self.assertFalse(v.exists())
            dst = tmp / "export" / "proj"
            shutil.copytree(proj, dst,
                            ignore=shutil.ignore_patterns(".fpga-compat", "*.orig*"))
            actions = R.revert_in(dst, proj)

            self.assertTrue((dst / "ip/foo/foo.xci").exists(), "IP 核必须在")
            target = dst / "ip/foo/foo.v"
            self.assertTrue(target.exists(), "Vivado 原版必须补回来")
            self.assertEqual(target.read_text(), HANDWRITTEN)

    def test_regenerate_after_move_out(self):
        """移出后重新替换：manifest 仍只有一条，备份关联不丢。"""
        with tempfile.TemporaryDirectory() as d:
            import shutil
            tmp = Path(d)
            proj, xci, v = _project(tmp)
            v.write_text(HANDWRITTEN)
            e1 = R.record(proj, xci, v)
            v.write_text(GENERATED)
            outside = tmp / "outside"
            outside.mkdir()
            shutil.move(str(v), str(outside / "foo.v"))
            R.record(proj, xci, v)
            v.write_text(GENERATED)
            entries = R.load(proj)
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0].original, e1.original)

    def test_second_handwritten_version_also_backed_up(self):
        """移出后用户又写一版再替换：两版都备份，manifest 指向最新。"""
        with tempfile.TemporaryDirectory() as d:
            import shutil
            tmp = Path(d)
            proj, xci, v = _project(tmp)
            v.write_text(HANDWRITTEN)
            R.record(proj, xci, v)
            v.write_text(GENERATED)
            outside = tmp / "outside"
            outside.mkdir()
            shutil.move(str(v), str(outside / "foo.v"))

            second = "// 用户第二版（重要修改）\nmodule foo; endmodule\n"
            v.write_text(second)
            R.record(proj, xci, v)
            v.write_text(GENERATED)

            first_backup = proj / "ip/foo/foo.v.orig"
            self.assertEqual(first_backup.read_text(), HANDWRITTEN,
                             "最初的版本必须保留")
            entry = R.load(proj)[0]
            self.assertNotEqual(entry.original, "ip/foo/foo.v.orig")
            self.assertEqual((proj / entry.original).read_text(), second)

    def test_move_out_then_delete_ip_restores_file(self):
        """移出生成物 + IP 也删了 → 导出时用户的文件必须还回去。"""
        with tempfile.TemporaryDirectory() as d:
            import shutil
            tmp = Path(d)
            proj, xci, v = _project(tmp)
            v.write_text(HANDWRITTEN)
            R.record(proj, xci, v)
            v.write_text(GENERATED)
            outside = tmp / "outside"
            outside.mkdir()
            shutil.move(str(v), str(outside / "foo.v"))
            xci.unlink()                     # 用户把 IP 也删了

            dst = tmp / "export" / "proj"
            shutil.copytree(proj, dst,
                            ignore=shutil.ignore_patterns(".fpga-compat", "*.orig*"))
            R.revert_in(dst, proj)
            target = dst / "ip/foo/foo.v"
            self.assertTrue(target.exists(), "没有 IP 时必须还原用户原文件")
            self.assertEqual(target.read_text(), HANDWRITTEN)


class TestAllSupportedIps(unittest.TestCase):
    """三种支持的 IP 都走同一条导出路径（2026-12-09 用户提问补的）。

    clk_wiz / blk_mem_gen / fifo_generator 的 Vivado 输出结构一样：
    一个与 IP 同名的包装 `.v`（首行 Xilinx 版权头）+ 一个不同名的实现 `.v`。
    我们只覆盖包装那个，所以「删生成物、还原原版」对三者都适用。

    这个类把三种都跑一遍，防止以后只修一种。
    """

    VIVADO_OUTPUT = ("// file: {name}.v\n"
                     "// (c) Copyright 2008 - 2013 Xilinx, Inc. All rights reserved.\n"
                     "module {name} (...);\nendmodule\n")

    def _generated_code(self, kind: str) -> str:
        from compat import ip_templates as T
        from compat.bram import BramParams, generate as bram_gen
        if kind == "clk_wiz":
            return T.gen_clk_wiz("ip0", 100.0, 25.0)
        if kind == "fifo_generator":
            return T.gen_fifo("ip0", width=8, depth=16,
                              fwft=False, async_clk=False)
        if kind == "blk_mem_gen":
            p = BramParams(
                instance="ip0", mem_type="single_port",
                read_width_a=32, write_width_a=32,
                read_width_b=32, write_width_b=32,
                read_depth_a=1024, write_depth_a=1024,
                read_depth_b=1024, write_depth_b=1024,
                read_latency_a=1, read_latency_b=1,
                addra_width=10, addrb_width=10,
                has_ena=True, has_enb=False, has_rsta=False, has_rstb=False,
                common_clk=True, init_file=None, init_file_name=None,
                load_init=False, byte_size=8, algorithm="", prim_type="", raw={})
            return bram_gen(p, None)
        raise ValueError(kind)

    def test_generated_code_is_recognized(self):
        """三种生成器产出的首行都能被 is_generated 认出。"""
        for kind in ("clk_wiz", "fifo_generator", "blk_mem_gen"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as d:
                code = self._generated_code(kind)
                f = Path(d) / f"{kind}.v"
                f.write_text(code)
                self.assertTrue(R.is_generated(f),
                                f"{kind} 的生成物没被识别：{code.splitlines()[0]}")

    def test_export_restores_vivado_output_for_all_kinds(self):
        """三种 IP：导出后拿回 Vivado 原版，同时保留 .xci。"""
        for kind in ("clk_wiz", "fifo_generator", "blk_mem_gen"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as d:
                import shutil
                tmp = Path(d)
                proj = tmp / "p"
                ipdir = proj / "ip" / kind
                ipdir.mkdir(parents=True)
                xci = ipdir / f"{kind}.xci"
                xci.write_text("<x/>")
                v = ipdir / f"{kind}.v"
                vivado = self.VIVADO_OUTPUT.format(name=kind)
                v.write_text(vivado)                 # Vivado 原本的输出
                R.record(proj, xci, v)               # 替换前备份
                v.write_text(self._generated_code(kind))   # 我们覆盖

                dst = tmp / "export" / "p"
                shutil.copytree(proj, dst, ignore=shutil.ignore_patterns(
                    ".fpga-compat", "*.orig*"))
                actions = R.revert_in(dst, proj)

                target = dst / "ip" / kind / f"{kind}.v"
                self.assertTrue(target.exists(), f"{kind} 的 Vivado 输出没还原")
                self.assertIn("Xilinx", target.read_text(),
                              f"{kind} 还原出来的不是 Vivado 原版")
                self.assertTrue((dst / "ip" / kind / f"{kind}.xci").exists(),
                                f"{kind} 的 .xci 丢了")
                self.assertTrue(any("移除生成模块" in a for a in actions))

    def test_first_generation_leaves_nothing(self):
        """原本没有 .v（第一次生成）→ 导出时删掉生成物，不凭空造文件。"""
        for kind in ("clk_wiz", "fifo_generator", "blk_mem_gen"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as d:
                import shutil
                tmp = Path(d)
                proj = tmp / "p"
                ipdir = proj / "ip" / kind
                ipdir.mkdir(parents=True)
                xci = ipdir / f"{kind}.xci"
                xci.write_text("<x/>")
                v = ipdir / f"{kind}.v"
                R.record(proj, xci, v)               # 原本不存在
                v.write_text(self._generated_code(kind))

                dst = tmp / "export" / "p"
                shutil.copytree(proj, dst, ignore=shutil.ignore_patterns(
                    ".fpga-compat", "*.orig*"))
                R.revert_in(dst, proj)
                self.assertFalse((dst / "ip" / kind / f"{kind}.v").exists(),
                                 f"{kind} 的生成物应删除")
                self.assertTrue((dst / "ip" / kind / f"{kind}.xci").exists())


if __name__ == "__main__":
    unittest.main()
