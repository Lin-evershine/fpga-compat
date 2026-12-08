"""自更新模块的回归测试（全部离线，用 mock 代替真实 API）。

真实 API 的坑（2026-12-08 实测）：未认证请求限 60 次/小时/IP。
开发时反复调用会把额度耗尽（HTTP 403 rate limit exceeded），
所以测试必须 mock，不能依赖网络。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from compat import updater  # noqa: E402


def fake_response(payload: dict):
    """构造一个可作为 urlopen 返回值的上下文管理器。"""

    class Resp:
        headers = {"Content-Length": "1234"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n=-1):
            return b""

        def __iter__(self):
            return iter([])

    def urlopen(req, timeout=None):
        return mock.MagicMock(
            __enter__=lambda s: mock.MagicMock(
                read=lambda n=-1: json.dumps(payload).encode(),
                headers={"Content-Length": "0"}),
            __exit__=lambda *a: False)

    return urlopen


class TestVersionCompare(unittest.TestCase):
    def test_numeric_not_lexicographic(self):
        """1.10 必须大于 1.9（字符串比较会判错）。"""
        self.assertTrue(updater.is_newer("v1.10", "1.9"))

    def test_same_version(self):
        self.assertFalse(updater.is_newer("v1.3", "1.3"))
        self.assertFalse(updater.is_newer("1.3", "v1.3"))

    def test_patch_bump(self):
        self.assertTrue(updater.is_newer("v1.3.1", "1.3"))

    def test_garbage(self):
        self.assertFalse(updater.is_newer("abc", "1.3"))
        self.assertFalse(updater.is_newer("", "1.3"))

    def test_parse(self):
        self.assertEqual(updater.parse_version("v1.10.2"), (1, 10, 2))
        self.assertEqual(updater.parse_version("nope"), (0,))


class TestCheckLatest(unittest.TestCase):
    def _call(self, payload: dict, current: str = "1.2",
              use_cache: bool = False):
        """在隔离的临时缓存目录下调用 check_latest。"""
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.dict("os.environ", {"FPGA_COMPAT_CACHE_DIR": d}), \
             mock.patch.object(updater.urllib.request, "urlopen",
                               fake_response(payload)):
            return updater.check_latest(current, use_cache=use_cache)

    def _payload(self, tag="v1.3", assets=None, name="v1.3 — 标题",
                 body="修复内容"):
        return {
            "tag_name": tag,
            "name": name,
            "body": body,
            "html_url": f"https://example.com/{tag}",
            "assets": assets if assets is not None else [
                {"name": "FPGA_Compat_macOS_v1.3.tar.gz", "size": 544 * 1024 * 1024,
                 "browser_download_url": "https://example.com/a.tar.gz"},
            ],
        }

    def test_update_found(self):
        r = self._call(self._payload())
        self.assertTrue(r.has_update)
        self.assertEqual(r.info.tag, "v1.3")
        self.assertEqual(r.info.asset_size, 544 * 1024 * 1024)
        self.assertIn("544 MB", r.info.size_text())

    def test_up_to_date(self):
        r = self._call(self._payload(tag="v1.3"), current="1.3")
        self.assertFalse(r.has_update)
        self.assertEqual(r.status, updater.CheckResult.UP_TO_DATE)

    def test_older_release_ignored(self):
        """旧版本不算更新。"""
        r = self._call(self._payload(tag="v1.2"), current="1.3")
        self.assertFalse(r.has_update)

    def test_no_matching_asset(self):
        r = self._call(self._payload(assets=[
            {"name": "source.zip", "size": 1, "browser_download_url": "x"},
        ]))
        self.assertFalse(r.has_update)
        self.assertEqual(r.status, updater.CheckResult.NO_ASSET)

    def test_prefers_targz(self):
        """同时有 zip 和 tar.gz 时优先 tar.gz。"""
        p = self._payload(assets=[
            {"name": "FPGA_Compat_macOS_v1.3.zip", "size": 1,
             "browser_download_url": "https://example.com/a.zip"},
            {"name": "FPGA_Compat_macOS_v1.3.tar.gz", "size": 2,
             "browser_download_url": "https://example.com/a.tar.gz"},
        ])
        r = self._call(p)
        self.assertTrue(r.info.asset_url.endswith(".tar.gz"))

    def test_rate_limited(self):
        """403 要判别为限流而不是普通网络错误。"""
        import urllib.error

        def boom(req, timeout=None):
            raise urllib.error.HTTPError("u", 403, "rate limit", {}, None)

        with tempfile.TemporaryDirectory() as d, \
             mock.patch.dict("os.environ", {"FPGA_COMPAT_CACHE_DIR": d}), \
             mock.patch.object(updater.urllib.request, "urlopen", boom):
            r = updater.check_latest("1.2", use_cache=False)
        self.assertEqual(r.status, updater.CheckResult.RATE_LIMITED)
        self.assertIn("限流", r.message())

    def test_network_error(self):
        def boom(req, timeout=None):
            raise OSError("connection refused")

        with tempfile.TemporaryDirectory() as d, \
             mock.patch.dict("os.environ", {"FPGA_COMPAT_CACHE_DIR": d}), \
             mock.patch.object(updater.urllib.request, "urlopen", boom):
            r = updater.check_latest("1.2", use_cache=False)
        self.assertEqual(r.status, updater.CheckResult.NETWORK)


class TestCache(unittest.TestCase):
    def test_cache_hit_skips_request(self):
        """第二次检查应命中缓存，不再发请求。"""
        payload = {
            "tag_name": "v1.3", "name": "x", "body": "", "html_url": "",
            "assets": [{"name": "FPGA_Compat_macOS_v1.3.tar.gz", "size": 10,
                        "browser_download_url": "https://e/a.tar.gz"}],
        }
        calls = {"n": 0}

        def counting(req, timeout=None):
            calls["n"] += 1
            return mock.MagicMock(
                __enter__=lambda s: mock.MagicMock(
                    read=lambda n=-1: json.dumps(payload).encode(),
                    headers={"Content-Length": "0"}),
                __exit__=lambda *a: False)

        with tempfile.TemporaryDirectory() as d, \
             mock.patch.dict("os.environ", {"FPGA_COMPAT_CACHE_DIR": d}), \
             mock.patch.object(updater.urllib.request, "urlopen", counting):
            r1 = updater.check_latest("1.2")
            r2 = updater.check_latest("1.2")
        self.assertEqual(calls["n"], 1, "第二次应走缓存，不该再请求")
        self.assertEqual(r2.status, updater.CheckResult.CACHED)
        self.assertTrue(r1.has_update and r2.has_update)

    def test_cache_invalid_when_version_changes(self):
        """当前版本变化后缓存失效。"""
        payload = {
            "tag_name": "v1.4", "name": "x", "body": "", "html_url": "",
            "assets": [{"name": "FPGA_Compat_macOS_v1.4.tar.gz", "size": 10,
                        "browser_download_url": "https://e/a.tar.gz"}],
        }
        calls = {"n": 0}

        def counting(req, timeout=None):
            calls["n"] += 1
            return mock.MagicMock(
                __enter__=lambda s: mock.MagicMock(
                    read=lambda n=-1: json.dumps(payload).encode(),
                    headers={"Content-Length": "0"}),
                __exit__=lambda *a: False)

        with tempfile.TemporaryDirectory() as d, \
             mock.patch.dict("os.environ", {"FPGA_COMPAT_CACHE_DIR": d}), \
             mock.patch.object(updater.urllib.request, "urlopen", counting):
            updater.check_latest("1.2")
            updater.check_latest("1.3")     # 版本变了 → 应重新请求
        self.assertEqual(calls["n"], 2)


class TestReplaceScript(unittest.TestCase):
    def test_script_content(self):
        """替换脚本要包含等退出、备份、回滚、去 quarantine、启动。"""
        with tempfile.TemporaryDirectory() as d:
            work = Path(d)
            script = updater.build_replace_script(
                Path("/Applications/FPGA Compat.app"),
                work / "new/FPGA Compat.app",
                pid=12345, work_dir=work)
            body = script.read_text()
        self.assertIn("PID=12345", body)
        self.assertIn("kill -0", body)
        self.assertIn("BACKUP", body)
        self.assertIn("mv \"$BACKUP\" \"$TARGET\"", body)   # 回滚
        self.assertIn("xattr -dr com.apple.quarantine", body)
        self.assertIn('open "$TARGET"', body)

    def test_paths_with_spaces_quoted(self):
        with tempfile.TemporaryDirectory() as d:
            work = Path(d)
            script = updater.build_replace_script(
                Path("/Applications/My App.app"), work / "n.app",
                pid=1, work_dir=work)
            body = script.read_text()
        self.assertIn('TARGET="/Applications/My App.app"', body)

    def test_script_is_executable(self):
        with tempfile.TemporaryDirectory() as d:
            script = updater.build_replace_script(
                Path("/a.app"), Path("/b.app"), pid=1, work_dir=Path(d))
            self.assertTrue(script.stat().st_mode & 0o111)


class TestWritable(unittest.TestCase):
    def test_writable_temp(self):
        with tempfile.TemporaryDirectory() as d:
            app = Path(d) / "Test.app"
            app.mkdir()
            self.assertTrue(updater.writable_in_place(app))

    def test_missing_path(self):
        self.assertFalse(updater.writable_in_place(Path("/nonexistent/x.app")))


class TestExtract(unittest.TestCase):
    def test_extract_finds_app(self):
        import tarfile
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "stage"
            app = src / "FPGA Compat.app" / "Contents"
            app.mkdir(parents=True)
            (app / "Info.plist").write_text("<plist/>")
            archive = Path(d) / "a.tar.gz"
            with tarfile.open(archive, "w:gz") as tf:
                tf.add(src / "FPGA Compat.app",
                       arcname="FPGA Compat.app")
            out = Path(d) / "out"
            got = updater.extract_app(archive, out)
            self.assertEqual(got.name, "FPGA Compat.app")
            self.assertTrue((got / "Contents" / "Info.plist").exists())

    def test_no_app_raises(self):
        import tarfile
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "x.txt"
            f.write_text("hi")
            archive = Path(d) / "a.tar.gz"
            with tarfile.open(archive, "w:gz") as tf:
                tf.add(f, arcname="x.txt")
            with self.assertRaises(RuntimeError):
                updater.extract_app(archive, Path(d) / "out")


if __name__ == "__main__":
    unittest.main()
