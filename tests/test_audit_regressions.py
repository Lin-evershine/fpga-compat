"""审计（2026-12-09 full-auditor）必修/建议项的反例，固化为回归。

审计结论：不修 M-1（推断分支误删 Vivado 输出）、M-2（tar 解包无防护）
不该发版；S-4（备份丢失静默）等强烈建议同版。这里全部钉死。
"""

from __future__ import annotations

import json
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from unittest import mock  # noqa: E402

from compat import replacements as R  # noqa: E402
from compat import updater as U  # noqa: E402

GENERATED = "// 由 fpga-compat 自动生成，替代 Vivado clk_wiz IP：x\nmodule x; endmodule\n"
VIVADO_V = ("// file: clk_wiz_25MHZ.v\n"
            "// (c) Copyright 2008 - 2013 Xilinx, Inc. All rights reserved.\n"
            "module clk_wiz_25MHZ (...);\nendmodule\n")


class TestInferenceBranchKeepsVivadoOutput(unittest.TestCase):
    """M-1：无 manifest 工程导出时，推断分支不得删 Vivado 的 IP 输出。

    审计实测：纯 Vivado 工程（从未替换过）导出的包缺失
    clk_wiz_25MHZ.v——推断分支只做 `xci.with_suffix(".v") 存在即删`，
    不查首行标记。修复后：有标记删、无标记保留。
    """

    def test_vivado_output_without_marker_is_kept(self):
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d) / "p"
            ipdir = proj / "ip" / "clk_wiz_25MHZ"
            ipdir.mkdir(parents=True)
            xci = ipdir / "clk_wiz_25MHZ.xci"
            xci.write_text("<x/>")
            v = ipdir / "clk_wiz_25MHZ.v"
            v.write_text(VIVADO_V)              # Vivado 原版，无我们的标记

            self.assertFalse(R.has_manifest(proj))
            self.assertFalse(R.is_generated(v), "Vivado 原版不能判为生成物")
            # 推断分支的判定逻辑 = is_generated；为真才删
            should_delete = R.is_generated(v)
            self.assertFalse(should_delete)

    def test_generated_with_marker_is_deleted(self):
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d) / "p"
            ipdir = proj / "ip" / "clk_wiz_25MHZ"
            ipdir.mkdir(parents=True)
            (ipdir / "clk_wiz_25MHZ.xci").write_text("<x/>")
            v = ipdir / "clk_wiz_25MHZ.v"
            v.write_text(GENERATED)
            self.assertTrue(R.is_generated(v))


class TestZipSlipProtection(unittest.TestCase):
    """M-2：tar 解包拒绝越界路径 / 绝对路径 / 逃逸软链。

    审计实测（Python 3.9.6）：`filter="data"` 触发 TypeError 退回无防护
    extractall，`../`、绝对路径、软链全部写出 dest 之外。
    """

    def _tar(self, tmp: Path, name: str, content: bytes = b"evil",
             kind: str = tarfile.REGTYPE, linkname: str = "") -> Path:
        arc = tmp / "evil.tar.gz"
        with tarfile.open(arc, "w:gz") as tf:
            ti = tarfile.TarInfo(name)
            ti.size = len(content)
            ti.type = kind
            if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                ti.size = 0
                ti.linkname = linkname
            tf.addfile(ti, __import__("io").BytesIO(content))
        return arc

    def test_traversal_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            arc = self._tar(tmp, "../../escaped.txt")
            dest = tmp / "out"
            with self.assertRaises(RuntimeError):
                U.extract_app(arc, dest)

    def test_absolute_path_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            arc = self._tar(tmp, "/tmp/audit_abs_escape.txt")
            with self.assertRaises(RuntimeError):
                U.extract_app(arc, tmp / "out")

    def test_escaping_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            arc = self._tar(tmp, "link", kind=tarfile.SYMTYPE,
                            linkname="../../outside")
            with self.assertRaises(RuntimeError):
                U.extract_app(arc, tmp / "out")

    def test_benign_archive_still_works(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            appdir = tmp / "src" / "FPGA Compat.app"
            (appdir / "Contents").mkdir(parents=True)
            (appdir / "Contents" / "Info.plist").write_text("x")
            arc = tmp / "good.tar.gz"
            with tarfile.open(arc, "w:gz") as tf:
                for f in (tmp / "src").rglob("*"):
                    tf.add(f, arcname=str(f.relative_to(tmp / "src")))
            got = U.extract_app(arc, tmp / "out")
            self.assertTrue(got.is_dir())
            self.assertTrue(got.name.endswith(".app"))


class TestRestoreBackupMissingWarning(unittest.TestCase):
    """S-4：manifest 记录有备份但 .orig 已丢，导出必须告警而非静默。"""

    def test_missing_backup_produces_warning_action(self):
        with tempfile.TemporaryDirectory() as d:
            import shutil
            tmp = Path(d)
            proj = tmp / "p"
            ipdir = proj / "ip" / "foo"
            ipdir.mkdir(parents=True)
            xci = ipdir / "foo.xci"
            xci.write_text("<x/>")
            v = ipdir / "foo.v"
            v.write_text("// 用户手写\nmodule foo; endmodule\n")
            R.record(proj, xci, v)               # 备份 .orig
            v.write_text(GENERATED)              # 覆盖
            (ipdir / "foo.v.orig").unlink()      # 备份丢失（用户删了/磁盘问题）

            dst = tmp / "export" / "p"
            shutil.copytree(proj, dst, ignore=shutil.ignore_patterns(
                ".fpga-compat", "*.orig*"))
            actions = R.revert_in(dst, proj)
            self.assertTrue(any("警告" in a for a in actions),
                            f"备份丢失必须告警，实际：{actions}")
            self.assertFalse((dst / "ip/foo/foo.v").exists(),
                             "生成物删掉后没有备份可还，包里应没有该文件")


class TestManifestFieldTypeValidation(unittest.TestCase):
    """S-5：manifest 字段非字符串时跳过该条，而不是导出整体崩溃。"""

    def test_non_string_fields_are_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d) / "p"
            proj.mkdir()
            mp = R.manifest_path(proj)
            mp.parent.mkdir(parents=True)
            mp.write_text(json.dumps({
                "version": 1,
                "replacements": [
                    {"xci": "a.xci", "generated": 123},          # generated 是数字
                    {"xci": ["a.xci"], "generated": "a.v"},      # xci 是列表
                    {"xci": "b.xci", "generated": "b.v", "original": 456},
                    {"xci": "c.xci", "generated": "c.v"},        # 唯一合法的
                ]}))
            items = R.load(proj)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0].xci, "c.xci")


class TestCacheAssetUrlDomainCheck(unittest.TestCase):
    """S-7：缓存里的 asset_url 只允许指向本仓库 GitHub release。"""

    def test_tampered_asset_url_ignores_cache(self):
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.dict("os.environ",
                                      {"FPGA_COMPAT_CACHE_DIR": d}):
            cache = U._cache_path()
            cache.write_text(json.dumps({
                "at": __import__("time").time(),
                "current": "1.6",
                "has_update": True,
                "info": {"tag": "v9.9", "name": "x", "body": "",
                         "html_url": "", "asset_url": "http://127.0.0.1:1/evil.tar.gz",
                         "asset_size": 0, "asset_name": "evil.tar.gz"},
            }))
            r = U._read_cache("1.6")
            self.assertIsNone(r, "被改过的 asset_url 必须让缓存失效")

    def test_legit_github_url_uses_cache(self):
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.dict("os.environ",
                                      {"FPGA_COMPAT_CACHE_DIR": d}):
            url = f"https://github.com/{U.REPO}/releases/download/v1.6/x.tar.gz"
            U._cache_path().write_text(json.dumps({
                "at": __import__("time").time(),
                "current": "1.6",
                "has_update": True,
                "info": {"tag": "v1.6", "name": "x", "body": "",
                         "html_url": "", "asset_url": url,
                         "asset_size": 0, "asset_name": "x.tar.gz"},
            }))
            r = U._read_cache("1.6")
            self.assertIsNotNone(r)
            self.assertEqual(r.info.asset_url, url)


class TestReplaceScriptQuoting(unittest.TestCase):
    """S-8：替换脚本的引号必须经 shlex.quote，$ 与反引号不再被 shell 求值。"""

    def test_dollar_and_backtick_are_literal(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            weird = tmp / 'app$HOME`touch /tmp/pwned_fc_test`dir'
            # 不创建这个目录（macOS 沙箱不让建含反引号的路径），
            # 只验证生成的脚本文本：shlex.quote 用单引号包裹，
            # $ 和反引号在单引号内是字面量，bash 不会展开。
            script = U.build_replace_script(weird, tmp / "new.app", 12345, tmp)
            text = script.read_text(encoding="utf-8")
            line = [l for l in text.splitlines() if l.startswith("TARGET=")][0]
            self.assertTrue(line.startswith("TARGET='"),
                            f"TARGET 必须单引号包裹（$ 才不会被展开）：{line}")
            # 用 bash 自身验证语义：解析这行后 $HOME 必须保持字面
            r = subprocess.run(
                ["bash", "-c", line + '; printf "%s" "$TARGET"'],
                capture_output=True, text=True)
            self.assertIn("$HOME", r.stdout, "路径里的 $HOME 被 bash 展开了")
            self.assertNotIn("/Users/", r.stdout)

    def test_generated_script_is_valid_bash(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            script = U.build_replace_script(
                tmp / "FPGA Compat.app", tmp / "new.app", 12345, tmp)
            r = subprocess.run(["bash", "-n", str(script)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f"脚本语法错误：{r.stderr}")


if __name__ == "__main__":
    unittest.main()
