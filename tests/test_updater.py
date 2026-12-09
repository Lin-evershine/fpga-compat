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
import urllib.error
import urllib.request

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
             mock.patch.object(updater, "latest_tag_via_web",
                               return_value=None), \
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
             mock.patch.object(updater, "latest_tag_via_web", return_value=None), \
             mock.patch.object(updater.urllib.request, "urlopen", boom):
            r = updater.check_latest("1.2", use_cache=False)
        self.assertEqual(r.status, updater.CheckResult.RATE_LIMITED)
        self.assertIn("限流", r.message())

    def test_network_error(self):
        def boom(req, timeout=None):
            raise OSError("connection refused")

        with tempfile.TemporaryDirectory() as d, \
             mock.patch.dict("os.environ", {"FPGA_COMPAT_CACHE_DIR": d}), \
             mock.patch.object(updater, "latest_tag_via_web", return_value=None), \
             mock.patch.object(updater.urllib.request, "urlopen", boom):
            r = updater.check_latest("1.2", use_cache=False)
        self.assertEqual(r.status, updater.CheckResult.NETWORK)


class TestCache(unittest.TestCase):
    def test_cache_hit_skips_request(self):
        """第二次检查应命中缓存，不再发请求。"""
        payload = {
            "tag_name": "v1.3", "name": "x", "body": "", "html_url": "",
            "assets": [{"name": "FPGA_Compat_macOS_v1.3.tar.gz", "size": 10,
                        "browser_download_url":
                        f"https://github.com/{updater.REPO}/releases/download/v1.3/a.tar.gz"}],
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
             mock.patch.object(updater, "latest_tag_via_web", return_value=None), \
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
             mock.patch.object(updater, "latest_tag_via_web", return_value=None), \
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
        self.assertIn("TARGET='/Applications/My App.app'", body)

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


class TestZeroQuotaDetection(unittest.TestCase):
    """2026-12-09 事故：匿名 API 额度 0/60 时，v1.4 的更新检查彻底失效。

    升级通道被自己的检查堵死。修法是主路径改走网页重定向 + 按命名规则拼
    下载地址，都不消耗 API 配额。
    """

    def test_latest_tag_via_web_parses_location(self):
        """302 的 Location 里能取出 tag。"""
        import urllib.error

        def fake_open(url, timeout=None):
            raise urllib.error.HTTPError(
                url, 302, "Found",
                {"Location": "https://github.com/o/r/releases/tag/v9.9"}, None)

        with mock.patch.object(urllib.request, "build_opener") as bo:
            bo.return_value.open = fake_open
            tag = updater.latest_tag_via_web()
        self.assertEqual(tag, "v9.9")

    def test_latest_tag_via_web_returns_none_on_failure(self):
        def boom(url, timeout=None):
            raise OSError("no network")

        with mock.patch.object(urllib.request, "build_opener") as bo:
            bo.return_value.open = boom
            self.assertIsNone(updater.latest_tag_via_web())

    def test_asset_url_follows_naming_convention(self):
        url = updater.asset_url_for("v1.6")
        self.assertTrue(url.endswith("/releases/download/v1.6/"
                                    "FPGA_Compat_macOS_v1.6.tar.gz"))

    def test_check_latest_uses_web_path_when_available(self):
        """网页路径可用时，完全不碰 API。"""
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.dict("os.environ", {"FPGA_COMPAT_CACHE_DIR": d}), \
             mock.patch.object(updater, "latest_tag_via_web",
                               return_value="v1.6"), \
             mock.patch.object(updater, "url_exists", return_value=True), \
             mock.patch.object(updater.urllib.request, "urlopen") as api:
            r = updater.check_latest("1.5", use_cache=False)
        self.assertTrue(r.has_update)
        self.assertEqual(r.info.tag, "v1.6")
        api.assert_not_called()

    def test_check_latest_falls_back_to_api_when_web_fails(self):
        """网页路径失败时，退回 API。"""
        payload = {
            "tag_name": "v1.6", "name": "x", "body": "说明", "html_url": "",
            "assets": [{"name": "FPGA_Compat_macOS_v1.6.tar.gz", "size": 10,
                        "browser_download_url": "https://e/a.tar.gz"}],
        }
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.dict("os.environ", {"FPGA_COMPAT_CACHE_DIR": d}), \
             mock.patch.object(updater, "latest_tag_via_web", return_value=None), \
             mock.patch.object(updater.urllib.request, "urlopen",
                               fake_response(payload)):
            r = updater.check_latest("1.5", use_cache=False)
        self.assertTrue(r.has_update)
        self.assertEqual(r.info.tag, "v1.6")

    def test_check_latest_web_says_up_to_date(self):
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.dict("os.environ", {"FPGA_COMPAT_CACHE_DIR": d}), \
             mock.patch.object(updater, "latest_tag_via_web",
                               return_value="v1.5"):
            r = updater.check_latest("1.5", use_cache=False)
        self.assertFalse(r.has_update)
        self.assertEqual(r.status, updater.CheckResult.UP_TO_DATE)

    def test_missing_asset_falls_through_to_api(self):
        """网页给的附件名不存在（命名改了）→ 退回 API 找真实 asset。"""
        payload = {
            "tag_name": "v1.6", "name": "x", "body": "", "html_url": "",
            "assets": [{"name": "FPGA_Compat_macOS_v1.6.zip", "size": 10,
                        "browser_download_url": "https://e/a.zip"}],
        }
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.dict("os.environ", {"FPGA_COMPAT_CACHE_DIR": d}), \
             mock.patch.object(updater, "latest_tag_via_web",
                               return_value="v1.6"), \
             mock.patch.object(updater, "url_exists", return_value=False), \
             mock.patch.object(updater.urllib.request, "urlopen",
                               fake_response(payload)):
            r = updater.check_latest("1.5", use_cache=False)
        self.assertTrue(r.has_update)
        self.assertTrue(r.info.asset_name.endswith(".zip"))


if __name__ == "__main__":
    unittest.main()
