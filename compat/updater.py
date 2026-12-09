"""GitHub Release 自动更新：检查 → 下载 → 原地替换 .app。

## 为什么不需要 `sudo xattr -cr`

从**浏览器**下载的文件会被 macOS 打上 `com.apple.quarantine` 扩展属性，
Gatekeeper 据此拦截未公证的应用——所以手动安装要执行 `xattr -cr`。

但**程序自己用 HTTP 下载的文件不带 quarantine**。实测（2026-12-08）：

```
$ curl -sL -o rel.tar.gz <release asset>
$ xattr -l rel.tar.gz
com.apple.provenance:          ← macOS 14+ 的来源记录，不触发 Gatekeeper
$ tar -xzf rel.tar.gz && xattr -l "FPGA Compat.app"
com.apple.provenance:          ← 解压后同样只有这个
```

所以自更新链路天然绕过 Gatekeeper，替换后可直接启动。

## 替换流程

正在运行的程序不能覆盖自己（文件被占用 + 进程未退出），所以：

1. 下载 + 解压到临时目录，得到新的 `FPGA Compat.app`
2. 写一个 shell 脚本，脱离子进程运行
3. 脚本等本进程退出 → 把旧 app 改名备份 → 复制新 app → 失败则回滚 → 启动

本模块只负责 1、2，第 3 步由脚本完成。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tarfile
import shlex
import time
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

REPO = "Lin-evershine/fpga-compat"
# 允许覆盖 API 地址：本地联调/测试时指向 mock 服务，避免消耗 GitHub 限额
API_LATEST = (os.environ.get("FPGA_COMPAT_API_LATEST")
              or f"https://api.github.com/repos/{REPO}/releases/latest")
# Release 附件名的共同前缀，用来在多个 asset 中挑出 macOS 包
ASSET_PREFIX = "FPGA_Compat_macOS"
APP_NAME = "FPGA Compat.app"


@dataclass
class ReleaseInfo:
    """一个可用的新版本。"""

    tag: str                     # "v1.4"
    name: str                    # "v1.4 — 标题"
    body: str                    # Release 说明（Markdown）
    html_url: str
    asset_url: str               # tar.gz 下载地址
    asset_size: int = 0          # 字节；0 表示服务端没给
    asset_name: str = ""

    @property
    def version(self) -> str:
        return self.tag.lstrip("vV")

    def size_text(self) -> str:
        if not self.asset_size:
            return "未知大小"
        return f"{self.asset_size / 1024 / 1024:.0f} MB"


def parse_version(text: str) -> tuple[int, ...]:
    """把 "v1.10" / "1.3.0" 解析成可比较的元组。

    用元组而非字符串比较，否则 "1.10" < "1.9"（字典序）。
    """
    nums = re.findall(r"\d+", text or "")
    return tuple(int(x) for x in nums) if nums else (0,)


def is_newer(remote: str, current: str) -> bool:
    """remote 是否比 current 新。"""
    return parse_version(remote) > parse_version(current)


class CheckResult:
    """一次更新检查的结果。

    区分「无更新」和「检查失败」——自动检查时失败要静默，
    但用户手动点「检查更新」时需要知道是网络问题还是限流。
    """

    OK = "ok"                 # 有新版本
    UP_TO_DATE = "up_to_date"  # 已是最新
    RATE_LIMITED = "rate_limited"
    NETWORK = "network"
    NO_ASSET = "no_asset"
    CACHED = "cached"         # 用缓存结果，本次未请求

    def __init__(self, status: str, info: ReleaseInfo | None = None,
                 detail: str = ""):
        self.status = status
        self.info = info
        self.detail = detail

    @property
    def has_update(self) -> bool:
        return self.info is not None

    def message(self) -> str:
        if self.status == self.OK and self.info:
            return f"发现新版本 {self.info.tag}"
        if self.status == self.UP_TO_DATE:
            return "已是最新版本"
        if self.status == self.RATE_LIMITED:
            return ("GitHub API 限流（未认证每小时 60 次），"
                    "请稍后再试")
        if self.status == self.NETWORK:
            return f"网络请求失败：{self.detail}"
        if self.status == self.NO_ASSET:
            return "新版本没有找到可下载的 macOS 包"
        return "未知状态"


# 检查结果缓存：避免每次启动都请求（未认证 API 限 60 次/小时）
_CACHE_TTL = 24 * 3600


def _cache_path() -> Path:
    base = os.environ.get("FPGA_COMPAT_CACHE_DIR")
    root = Path(base) if base else (Path.home() / ".fpga-compat")
    return root / "update_check.json"


def _read_cache(current: str) -> CheckResult | None:
    try:
        data = json.loads(_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if data.get("current") != current:
        return None                      # 版本变了，缓存无效
    if time.time() - float(data.get("at", 0)) > _CACHE_TTL:
        return None
    info = None
    if data.get("has_update"):
        try:
            info = ReleaseInfo(**data["info"])
        except TypeError:
            return None
        # 缓存文件是本地明文 JSON，可能被改。下载地址只允许指向本仓库的
        # GitHub release，否则一个被改过的缓存就能诱导下载任意 URL。
        expect = f"https://github.com/{REPO}/releases/download/"
        if not (info.asset_url or "").startswith(expect):
            return None
    return CheckResult(CheckResult.CACHED,
                       info,
                       "使用 24 小时内的缓存结果")


def _write_cache(current: str, result: CheckResult) -> None:
    try:
        path = _cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {"at": time.time(), "current": current,
                "has_update": result.has_update}
        if result.info:
            data["info"] = result.info.__dict__
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def latest_tag_via_web(timeout: float = 8.0) -> str | None:
    """从网页重定向拿最新 tag，**不消耗 GitHub API 配额**。

    `https://github.com/<owner>/<repo>/releases/latest` 会 302 到
    `.../releases/tag/vX.Y`。这个请求走的是网页，不受匿名 API 的
    60 次/小时限制——2026-12-09 实测：额度 0/60 时它照样返回 302。

    拿不到（网络问题、仓库不存在）返回 None。
    """
    if API_LATEST.endswith("/releases/latest"):
        web = API_LATEST[: -len("/releases/latest")].replace(
            "https://api.github.com/repos/", "https://github.com/")
    else:
        web = f"https://github.com/{REPO}"

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **kw):
            return None          # 不跟随，我们要读 Location

    opener = urllib.request.build_opener(_NoRedirect)
    try:
        opener.open(f"{web}/releases/latest", timeout=timeout)
    except urllib.error.HTTPError as e:
        # 302/301 会以 HTTPError 形式抛出（因为不跟随）
        loc = e.headers.get("Location") or ""
        if "/releases/tag/" in loc:
            return loc.rstrip("/").rsplit("/", 1)[-1]
        return None
    except (urllib.error.URLError, OSError, TimeoutError):
        return None
    return None


def asset_url_for(tag: str) -> str:
    """按 GitHub 的固定命名规则拼下载地址（无需查 API）。

    Release 附件名一直是 `<prefix>_<tag>.tar.gz`，所以确认有更新后可以
    直接拼 URL，不必再问一次 API。
    """
    return (f"https://github.com/{REPO}/releases/download/"
            f"{tag}/{ASSET_PREFIX}_{tag}.tar.gz")


def url_exists(url: str, timeout: float = 8.0) -> bool:
    """HEAD 一下看下载地址在不在（同样不消耗 API 配额）。"""
    try:
        req = urllib.request.Request(
            url, method="HEAD", headers={"User-Agent": "fpga-compat-updater"})
        with urllib.request.urlopen(req, timeout=timeout):
            return True
    except urllib.error.HTTPError as e:
        return e.code in (200, 302)
    except (urllib.error.URLError, OSError, TimeoutError):
        return False


def check_latest(current: str | None = None,
                 timeout: float = 8.0,
                 use_cache: bool = True) -> CheckResult:
    """查询最新 Release。

    公开仓库无需 token；未认证的 API 限 60 次/小时/IP，所以结果缓存 24 小时。
    """
    if current is None:
        from . import __version__
        current = __version__

    if use_cache:
        cached = _read_cache(current)
        if cached:
            return cached

    # ---- 主路径：网页重定向，不消耗 API 配额 ----
    #
    # 匿名 API 每小时只有 60 次，反复启动应用很容易耗尽（2026-12-09 实测
    # 0/60，导致升级通道被自己的检查堵死）。网页重定向和附件下载地址都
    # 不受这个限制，所以优先走它们，只有需要 Release 说明时才碰 API。
    tag = latest_tag_via_web(timeout=timeout)
    if tag:
        if not is_newer(tag, current):
            result = CheckResult(CheckResult.UP_TO_DATE)
            _write_cache(current, result)
            return result
        url = asset_url_for(tag)
        if url_exists(url, timeout=timeout):
            info = ReleaseInfo(
                tag=tag, name=tag, body="",
                html_url=f"https://github.com/{REPO}/releases/tag/{tag}",
                asset_url=url, asset_size=0,
                asset_name=f"{ASSET_PREFIX}_{tag}.tar.gz")
            result = CheckResult(CheckResult.OK, info)
            _write_cache(current, result)
            return result
        # 附件名不符合约定 → 退到 API 查真实 asset（这时才消耗一次配额）

    # ---- 备用：API（可能限流）----
    try:
        req = urllib.request.Request(
            API_LATEST,
            headers={"Accept": "application/vnd.github+json",
                     "User-Agent": "fpga-compat-updater"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            return CheckResult(CheckResult.RATE_LIMITED,
                               detail=f"HTTP {e.code}")
        return CheckResult(CheckResult.NETWORK, detail=f"HTTP {e.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return CheckResult(CheckResult.NETWORK, detail=str(e)[:120])
    except ValueError:
        return CheckResult(CheckResult.NETWORK, detail="响应不是合法 JSON")

    tag = data.get("tag_name") or ""
    if not tag or not is_newer(tag, current):
        result = CheckResult(CheckResult.UP_TO_DATE)
        _write_cache(current, result)
        return result

    # 挑 macOS 包（优先 .tar.gz）
    best = None
    for a in data.get("assets") or []:
        name = a.get("name") or ""
        if not name.startswith(ASSET_PREFIX):
            continue
        if name.endswith((".tar.gz", ".tgz")):
            best = a
            break
        best = best or a          # 退而求其次，任何同前缀附件
    if not best:
        result = CheckResult(CheckResult.NO_ASSET)
        _write_cache(current, result)
        return result

    info = ReleaseInfo(
        tag=tag,
        name=data.get("name") or tag,
        body=data.get("body") or "",
        html_url=data.get("html_url") or "",
        asset_url=best.get("browser_download_url") or "",
        asset_size=int(best.get("size") or 0),
        asset_name=best.get("name") or "",
    )
    result = CheckResult(CheckResult.OK, info)
    _write_cache(current, result)
    return result


def download_asset(info: ReleaseInfo, dest: Path,
                   progress=None, timeout: float = 900.0) -> Path:
    """流式下载 Release 附件。

    progress(done_bytes, total_bytes)：total 为 0 时表示长度未知。
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(
        info.asset_url, headers={"User-Agent": "fpga-compat-updater"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        total = int(r.headers.get("Content-Length") or info.asset_size or 0)
        done = 0
        with open(dest, "wb") as f:
            while True:
                chunk = r.read(1024 * 256)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
    return dest


def writable_in_place(app_path: Path) -> bool:
    """当前 .app 所在目录是否可写（决定能否原地替换）。

    /Applications 里用户自己拖进去的 app 属主是用户 → 可写；
    如果是从 dmg 安装且属主为 root，则需要管理员权限，此时不该自动更新。
    """
    try:
        parent = app_path.resolve().parent
        return os.access(parent, os.W_OK) and os.access(app_path, os.W_OK)
    except OSError:
        return False


def _checked_members(tf: tarfile.TarFile, dest_dir: Path) -> list:
    """校验 tar 成员：任何可能写到 dest_dir 之外的成员都拒绝。

    Python 3.9 的 TarFile.extractall 没有 filter 参数（3.12+ 才有），
    `filter="data"` 在低版本会 TypeError 退回无防护的解包——恶意 tar.gz
    可以靠 `../`、绝对路径或软链把文件写到目标目录外。所以自己逐条校验。
    """
    dest = dest_dir.resolve()
    checked = []
    for m in tf.getmembers():
        if m.name.startswith("/") or ".." in Path(m.name).parts:
            raise RuntimeError(f"更新包内含越界路径：{m.name!r}")
        try:
            (dest / m.name).resolve().relative_to(dest)
        except ValueError:
            raise RuntimeError(f"更新包内含越界路径：{m.name!r}")
        if m.issym() or m.islnk():
            # 软链/硬链的 linkname 也不能指到解包目录之外
            link_target = Path(m.name).parent / m.linkname
            try:
                (dest / link_target).resolve().relative_to(dest)
            except ValueError:
                raise RuntimeError(f"更新包内含越界链接：{m.name!r} -> {m.linkname!r}")
        checked.append(m)
    return checked


def extract_app(archive: Path, dest_dir: Path) -> Path:
    """解开 tar.gz，返回其中的 .app 路径。"""
    dest_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:gz") as tf:
        for m in _checked_members(tf, dest_dir):
            tf.extract(m, dest_dir)
    for p in dest_dir.rglob("*.app"):
        if p.is_dir():
            return p
    raise RuntimeError("下载的压缩包里没有找到 .app")


def build_replace_script(current_app: Path, new_app: Path,
                         pid: int, work_dir: Path) -> Path:
    """生成「等退出 → 替换 → 启动」的 shell 脚本。

    用改名 + 复制而不是直接覆盖：先 `mv` 旧 app 到 `.old`，
    复制新 app 成功才删备份，失败就回滚——避免中途出错留下一个残缺的 app。
    """
    script = work_dir / "apply_update.sh"

    def q(p: Path) -> str:
        # shlex.quote 同时处理空格、双引号、$、反引号等所有 shell 元字符
        return shlex.quote(str(p))

    script.write_text(f"""#!/bin/bash
# 由 fpga-compat 自动生成：等旧进程退出后替换 .app
set -u
PID={pid}
TARGET={q(current_app)}
NEW={q(new_app)}
BACKUP="${{TARGET}}.old"

# 1. 等旧进程退出（最多 2 分钟）
for _ in $(seq 1 240); do
    kill -0 "$PID" 2>/dev/null || break
    sleep 0.5
done

# 2. 替换：先备份，复制成功才删备份，否则回滚
rm -rf "$BACKUP"
if mv "$TARGET" "$BACKUP" 2>/dev/null; then
    if cp -R "$NEW" "$TARGET" 2>/dev/null; then
        rm -rf "$BACKUP"
    else
        rm -rf "$TARGET"
        mv "$BACKUP" "$TARGET"
        echo "复制失败，已回滚" >&2
        exit 1
    fi
else
    # 无法改名（权限/跨卷），退化为原地覆盖
    cp -Rf "$NEW/." "$TARGET/" 2>/dev/null || {{ echo "无写权限" >&2; exit 1; }}
fi

# 3. 保险：去掉可能存在的 quarantine（程序自下载通常没有，但手动下载的包会有）
xattr -dr com.apple.quarantine "$TARGET" 2>/dev/null

# 4. 启动新版本
open "$TARGET"
""", encoding="utf-8")
    script.chmod(0o755)
    return script


def schedule_replace(current_app: Path, new_app: Path,
                     work_dir: Path | None = None) -> Path:
    """生成替换脚本并以脱离当前进程的方式启动它。

    调用方随后应立即退出应用；脚本会等本进程消失再动手。
    返回脚本路径（供日志/排查）。
    """
    work_dir = work_dir or (Path(tempfile.gettempdir())
                            / "fpga-compat-update")
    work_dir.mkdir(parents=True, exist_ok=True)
    script = build_replace_script(current_app, new_app, os.getpid(), work_dir)
    # start_new_session=True：脱离本进程的进程组，父进程退出后继续运行
    subprocess.Popen(["/bin/bash", str(script)],
                     start_new_session=True,
                     stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
    return script


def cleanup(work_dir: Path) -> None:
    """清理临时文件（替换失败时由下次启动回收）。"""
    try:
        shutil.rmtree(work_dir, ignore_errors=True)
    except OSError:
        pass
