"""记录 IP 替换关系，导出 Vivado 工程时精确还原。

## 为什么需要「记录」而不是「推断」

工具会把 Vivado 的 IP（`.xci`）替换成等价的纯 Verilog 模块（同名 `.v`）。
导出 Vivado 工程时，必须把**我们生成的 `.v`** 去掉，让 Vivado 从 `.xci`
重新生成 IP 输出。

早期实现靠**推断**：`foo.xci` 存在就删 `foo.v`。这会误伤：

| 场景 | 推断的后果 |
|---|---|
| 用户手写了同名 `.v`（不是 IP 输出） | 被当成生成物删掉，用户代码丢失 |
| 生成的等价模块换了文件名（`foo_gen.v`） | 漏删，导出包里留孤儿文件 |
| 用户原本的 `.v` 被覆盖后想恢复原版 | 不知道原版长什么样 |

所以改成**记录事实**：替换时把「谁被替换成谁、原文件备份在哪」写进
`<工程>/.fpga-compat/replacements.json`，导出时按记录还原。

## 兼容旧工程

没有 manifest 的工程（v1.4 之前替换过的）退回调用方的推断逻辑，
不会因为本模块不存在而失效。
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

MANIFEST_DIR = ".fpga-compat"
MANIFEST_NAME = "replacements.json"
MANIFEST_VERSION = 1

# 生成文件的首行标记（ip_templates.py / bram.py 都会写这一句）
# 实际文件里前面还带注释符（"// 由 fpga-compat 自动生成"），匹配前会剥掉
GENERATED_MARKERS = ("由 fpga-compat 自动生成",)

_COMMENT_PREFIXES = ("//", "/*", "*", "--", "#")


def _strip_comment(line: str) -> str:
    """去掉行首的注释符，便于用统一标记匹配。"""
    s = line.strip()
    for pre in _COMMENT_PREFIXES:
        if s.startswith(pre):
            return s[len(pre):].lstrip()
    return s


@dataclass
class Replacement:
    """一次 IP 替换记录。路径都是相对工程根目录的 posix 字符串。"""

    xci: str                    # 被替换的 IP 配置
    generated: str              # 我们生成的等价模块
    original: str | None = None  # 原文件备份；None 表示替换前不存在
    kind: str = ""              # clk_wiz / blk_mem_gen / fifo_generator
    at: str = ""

    def generated_path(self, root: Path) -> Path:
        return root / self.generated

    def original_path(self, root: Path) -> Path | None:
        return (root / self.original) if self.original else None


def project_root(project_dir: Path) -> Path:
    return Path(project_dir).resolve()


def manifest_path(project_dir: Path) -> Path:
    return project_root(project_dir) / MANIFEST_DIR / MANIFEST_NAME


def is_generated(path: Path) -> bool:
    """文件是否由本工具生成。

    只认**首行**以标记开头。早期实现是「前 5 行任意位置包含标记」，用户
    写一句「这个文件不是由 fpga-compat 自动生成」的注释就会被误判成生成物，
    导出时直接删掉。

    判定不了（读不到/不是文本）时返回 False——宁可当作「不是我们的」，
    也不能误删用户文件。
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            first = f.readline(4096)
    except OSError:
        return False
    first = _strip_comment(first.lstrip("\ufeff"))
    return any(first.startswith(m) for m in GENERATED_MARKERS)


def _rel(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root).as_posix()


def _key(rel: str) -> str:
    """记录的匹配键。macOS 上 APFS 默认大小写不敏感，`Foo.xci` 与
    `foo.xci` 是同一个文件——不用 normcase 会留下两条记录，备份关联丢失。"""
    return os.path.normcase(rel)


def _safe_join(root: Path, rel: str | None) -> Path | None:
    """把 manifest 里的相对路径安全拼到 root 下；越界（../ 或绝对路径）返回 None。

    manifest 是工程里的普通文本文件，可能被手改，也可能是别人工程的副本。
    不校验的话一个 `generated: "../../x"` 就能删掉工程外的任意文件。
    """
    if not rel:
        return None
    p = Path(rel)
    if p.is_absolute():
        return None
    try:
        root_r = root.resolve()
        target = (root_r / p).resolve()
        target.relative_to(root_r)
    except (ValueError, OSError):
        return None
    return target


def load(project_dir: Path) -> list[Replacement]:
    """读 manifest；不存在或损坏时返回空列表。"""
    p = manifest_path(project_dir)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    # 顶层必须是对象：手改成数组/字符串时不能抛 AttributeError 让导出整体失败
    if not isinstance(data, dict):
        return []
    if data.get("version") != MANIFEST_VERSION:
        return []
    raw_items = data.get("replacements")
    if not isinstance(raw_items, list):
        return []
    out: list[Replacement] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        # 字段必须是字符串：手改过的 manifest 可能塞进数字/列表，
        # 不加校验会让 _safe_join 在导出时抛 TypeError，整个导出失败。
        bad = any(not isinstance(raw.get(k), str)
                  for k in ("xci", "generated"))
        if bad or (raw.get("original") is not None
                   and not isinstance(raw.get("original"), str)):
            continue
        try:
            out.append(Replacement(
                xci=raw["xci"], generated=raw["generated"],
                original=raw.get("original"), kind=raw.get("kind", ""),
                at=raw.get("at", ""),
            ))
        except (KeyError, TypeError):
            continue
    return out


def save(project_dir: Path, items: list[Replacement]) -> Path:
    p = manifest_path(project_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": MANIFEST_VERSION,
        "tool": "fpga-compat",
        "replacements": [asdict(i) for i in items],
    }
    # 原子替换：先写临时文件再 rename，避免并发/断电写出半个 JSON
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False),
                   encoding="utf-8")
    os.replace(tmp, p)
    return p


def _backup_original(generated: Path, root: Path) -> str:
    """把用户手写的目标文件备份成 `.orig`（已有内容不同则再存一份带序号）。

    为什么要带序号：用户可能「替换 → 把生成物挪走 → 自己又写一版 → 再替换」。
    只保留第一份会让中间那版永久消失；每次覆盖已有的 `.orig` 又会丢掉最初的
    原始版本。所以每发现一个新的手写版本就存一份，manifest 指向**最新**的那份
    —— 导出时还原用户最后一次的手写状态。
    """
    base = generated.with_name(generated.name + ".orig")
    if not base.exists():
        shutil.copy2(generated, base)
        return _rel(base, root)

    if base.read_bytes() == generated.read_bytes():
        return _rel(base, root)          # 内容没变，用现有的

    n = 1
    while True:
        cand = generated.with_name(generated.name + f".orig.{n}")
        if not cand.exists():
            shutil.copy2(generated, cand)
            return _rel(cand, root)
        if cand.read_bytes() == generated.read_bytes():
            return _rel(cand, root)      # 这个版本已经存过了
        n += 1
        if n > 20:                       # 防御：异常情况不要无限循环
            return _rel(base, root)


def record(project_dir: Path, xci: Path, generated: Path,
           kind: str = "") -> Replacement:
    """登记一次替换。**必须在覆盖生成的 .v 之前调用。**

    行为：
    - 目标文件不存在 → `original = None`（撤销时直接删）
    - 目标文件存在且是我们上次生成的 → 沿用旧记录的 `original`，
      不重复备份（否则备份会被本次生成物覆盖）
    - 目标文件存在且不是我们生成的（用户手写的）→ 备份成 `*.orig`
    - 同一 xci 已有记录 → 更新而不是追加
    """
    root = project_root(project_dir)
    existing = {_key(r.xci): r for r in load(project_dir)}
    xci_rel = _rel(xci, root)
    prev = existing.get(_key(xci_rel))

    orig_rel: str | None = None
    if generated.exists():
        if is_generated(generated):
            # 上次生成物：沿用旧备份信息，不把它当原文件
            orig_rel = prev.original if prev else None
        else:
            # 目标文件不是我们生成的 → 它是用户的手写文件，备份后才会被覆盖
            orig_rel = _backup_original(generated, root)
    else:
        # 生成的 .v 已被用户删掉。此时旧记录里的备份仍然有效——
        # 「删掉再重新生成」是常见操作，不能因此丢失原始文件
        if prev and prev.original and (root / prev.original).exists():
            orig_rel = prev.original

    entry = Replacement(
        xci=xci_rel,
        generated=_rel(generated, root),
        original=orig_rel,
        kind=kind,
        at=datetime.now().isoformat(timespec="seconds"),
    )
    existing[_key(xci_rel)] = entry
    save(project_dir, list(existing.values()))
    return entry


def forget(project_dir: Path, xci: Path) -> bool:
    """删除一条记录（替换被撤销时调用）。"""
    root = project_root(project_dir)
    key = _key(_rel(xci, root))
    items = load(project_dir)
    rest = [r for r in items if _key(r.xci) != key]
    if len(rest) == len(items):
        return False
    save(project_dir, rest)
    return True


def revert_in(dst_root: Path, project_dir: Path) -> list[str]:
    """在**导出副本** dst_root 上按记录还原；返回给人看的动作列表。

    导出给 Vivado 的标准：

    > 包里不能有**我们生成的**等价模块，但 Vivado 自己生成的文件必须还在。

    这两件事要分开处理，因为它们是完全不同的东西：

    - `clk_wiz_25MHZ.v` 原本由 Vivado 从 `.xci` 生成（首行是 Xilinx 版权头）。
      我们替换 IP 时把它覆盖掉，并备份成 `.v.orig`。导出时**必须把 Vivado
      原版还回去**——`.xci` 和它的输出 `.v` 是配套的，缺了 Vivado 打不开工程。
    - 如果原本没有这个文件（我们第一次生成时目标不存在），导出时删掉就好，
      什么都不用还。

    所以规则是：**删我们生成的，还原本存在的**。
    """
    dst_root = Path(dst_root).resolve()
    src_root = project_root(project_dir)
    actions: list[str] = []

    for item in load(project_dir):
        target = _safe_join(dst_root, item.generated)
        if target is None:
            actions.append(f"跳过越界路径 {item.generated}（不在工程目录内）")
            continue

        if target.exists():
            if is_generated(target):
                target.unlink()
                actions.append(f"移除生成模块 {item.generated}")
            else:
                actions.append(
                    f"保留 {item.generated}（首行没有自动生成标记，"
                    f"可能被手动改过，不当作生成物删除）")
                continue

        # 原本这里有一个文件（Vivado 的 IP 输出）→ 还回去
        actions.extend(_restore_backup(dst_root, src_root, item, target))

    return actions


def _restore_backup(dst_root: Path, src_root: Path,
                    item: Replacement, target: Path) -> list[str]:
    """把 manifest 记录的原始备份还原到 target 位置。

    优先用副本里的备份；副本里没有（导出时被 ignore 排除）就从原工程复制。
    """
    if not item.original:
        return []
    backup = _safe_join(dst_root, item.original)
    if backup is not None and backup.exists():
        backup.replace(target)
        return [f"还原原始文件 {item.generated}"]
    src_backup = _safe_join(src_root, item.original)
    if src_backup is not None and src_backup.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_backup, target)
        return [f"还原原始文件 {item.generated}（取自工程内备份）"]
    return [f"警告：备份 {item.original} 不存在，{item.generated} 未还原"]

def has_manifest(project_dir: Path) -> bool:
    """是否有**可用**的替换记录。

    只看文件存在是不够的：manifest 可能损坏、版本不符、或残留了一条
    生成失败的空记录。那时 `load()` 返回空列表，导出既不走记录还原、
    也不走旧工程的推断——两边都不删，导出包里 `.v` 和 `.xci` 打架。
    所以这里要求至少有一条能解析的记录。
    """
    return bool(load(project_dir))
