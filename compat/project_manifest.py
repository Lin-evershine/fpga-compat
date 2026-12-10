"""工程文件清单：显式记录「这个工程包含哪些文件」。

## 为什么需要它

按目录规则扫描（`rtl/*.v`、`top/*.v`、`constrs/*.xdc`）是**猜**，猜不准两种情况：

1. **磁盘上有、但不属于工程** —— 试验中的 `rtl/experimental.v` 会被带上，
   进了 `.xpr` 就可能和别的模块冲突，或污染综合。
2. **属于工程、但不在标准目录** —— `rtl/sub/foo.v` 扫不到，被漏掉。

所以「工程包含什么」必须是**声明**，不是推断。这份清单就是那个声明。

## 放在哪

    <工程>/.fpga-compat/project.json

与 IP 替换记录（`replacements.json`）同目录，一起打包时被排除。

## 谁维护它

- 打开工程 / 新建工程：从 `.xpr` 或磁盘扫描**初始化**一次
- 用户在 GUI 里加文件、删文件：更新清单
- **导出前**：与磁盘对照，有差异就告诉人（见 `diff()`），让人确认

## 与 `.xpr` 的关系（2026-12-10 变更）

**`.xpr` 是唯一真源**，清单只是它的衍生物：

- 打开工程 / 导出前：从 `.xpr` 重建清单（`from_xpr_info`）
- GUI 加/删文件：先改清单，**同时写回 `.xpr`**（`.xpr` 不同步就等于没改）
- 导出：以 `.xpr` 为准，清单只提供缓存

早先的写法是「清单是真源、`.xpr` 由清单生成」，已被放弃——它会让用户
手改 `.xpr` 的删除被静默回滚（审计 P0-1）。**不要再按旧方向改回去。**
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

MANIFEST_VERSION = 1

# 数据文件扩展名：寄存器/ROM 的初值来源。
# **唯一真源**——xpr.py 的 data 分类与这里的 from_xpr_info 都用它，
# 避免"收集时算 data、清单里算 sources"的分裂（P1-2）。
DATA_EXTS = (".hex", ".coe", ".mif")
MANIFEST_DIR = ".fpga-compat"
MANIFEST_NAME = "project.json"


def manifest_path(project_dir: Path) -> Path:
    return Path(project_dir).resolve() / MANIFEST_DIR / MANIFEST_NAME


@dataclass
class Manifest:
    """工程文件清单。路径都是相对工程根目录的 POSIX 字符串。"""

    sources: list[str] = field(default_factory=list)   # rtl/*.v, *.sv, top/*.v
    tb: list[str] = field(default_factory=list)        # 测试平台
    constrs: list[str] = field(default_factory=list)   # *.xdc
    ips: list[str] = field(default_factory=list)       # *.xci
    # 数据文件：hex/coe/mif —— $readmemh 的初值来源。
    # 它们不在 .xpr 之外单独存在，但必须进包，否则 Vivado 综合报找不到文件。
    data: list[str] = field(default_factory=list)

    def all_files(self) -> list[str]:
        return self.sources + self.tb + self.constrs + self.ips + self.data

    def is_empty(self) -> bool:
        return not self.all_files()


def _rel(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def load(project_dir: Path) -> Manifest | None:
    """读清单；不存在或损坏返回 None（调用方应初始化）。"""
    p = manifest_path(project_dir)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != MANIFEST_VERSION:
        return None

    def _strs(key: str) -> list[str]:
        raw = data.get(key)
        if not isinstance(raw, list):
            return []
        return [x for x in raw if isinstance(x, str) and x]

    m = Manifest(sources=_strs("sources"), tb=_strs("tb"),
                 constrs=_strs("constrs"), ips=_strs("ips"),
                 data=_strs("data"))
    return None if m.is_empty() else m


def save(project_dir: Path, m: Manifest) -> Path:
    p = manifest_path(project_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": MANIFEST_VERSION, "tool": "fpga-compat",
               **asdict(m)}
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False),
                   encoding="utf-8")
    os.replace(tmp, p)
    return p


def resolve(project_dir: Path, m: Manifest) -> dict[str, list[Path]]:
    """把相对路径清单解析成绝对路径；不存在与越界的条目被跳过。"""
    root = Path(project_dir).resolve()

    def _paths(items: list[str]) -> list[Path]:
        out: list[Path] = []
        for s in items:
            if Path(s).is_absolute() or ".." in Path(s).parts:
                continue                      # 不信清单里的越界路径
            p = root / s
            try:
                p.resolve().relative_to(root)
            except (ValueError, OSError):
                continue
            if p.is_file():
                out.append(p)
        return out

    return {"sources": _paths(m.sources), "tb": _paths(m.tb),
            "constrs": _paths(m.constrs), "ips": _paths(m.ips),
            "data": _paths(m.data)}


def from_xpr_info(project_dir: Path, info: dict) -> Manifest:
    """用打开工程时解析 `.xpr` 的结果初始化清单。"""
    root = Path(project_dir).resolve()

    def _rel_list(items) -> list[str]:
        out: list[str] = []
        for f in items or []:
            try:
                out.append(_rel(Path(f), root))
            except (ValueError, OSError):
                continue
        return out

    # .xpr 的 sources 里混着 .v 和 .hex/.coe，按扩展名拆开——
    # hex 混进 sources 会被当成 Verilog 送去 yosys，直接报解析错
    src_all = _rel_list(info.get("sources"))
    # .xpr 的 sources_1 里混着 Verilog、数据文件、以及 .txt/.tcl 等杂项。
    # 只有 .v/.sv 是真源文件——其余一律不当 RTL（Vivado 会把 .txt 当源处理，
    # 综合报语法错）。数据文件单独归 data。
    def _is_src(s: str) -> bool:
        # .vh/.svh 是 `include 的依赖，必须算源；.vhd/.vhdl 同理。
        # 早先只认 .v/.sv/.vhd/.vhdl，把 .vh/.svh 一起丢了（审计 E3）。
        low = s.lower()
        return low.endswith((".v", ".sv", ".vh", ".svh", ".vhd", ".vhdl"))

    sources = [s for s in src_all if _is_src(s)]
    data = [s for s in src_all if s.lower().endswith(DATA_EXTS)]

    return Manifest(sources=sources,
                    tb=_rel_list(info.get("sims")),
                    constrs=_rel_list(info.get("constrs")),
                    ips=_rel_list(info.get("ips")),
                    data=data)


def from_scan(project_dir: Path) -> Manifest:
    """没有 `.xpr` 时，按目录规则扫一次作为初始清单（之后由用户维护）。"""
    from compat.xpr import collect_project_files
    root = Path(project_dir).resolve()
    files = collect_project_files(root)
    return Manifest(
        sources=[_rel(f, root) for f in files["rtl"] + files["sv"]],
        tb=[_rel(f, root) for f in files["tb"]],
        constrs=[_rel(f, root) for f in files["constrs"]],
        ips=[_rel(f, root) for f in files["ips"]],
        data=[_rel(f, root) for f in files.get("data", [])],
    )


def add_paths(m: Manifest, rels: list[str]) -> int:
    """把若干相对路径按扩展名归入清单，返回实际新增条数。"""
    known = set(m.all_files())
    added = 0
    for s in rels:
        if s in known:
            continue
        low = s.lower()
        if low.endswith((".v", ".sv")):
            # tb/ 下的归测试平台：testbench 的 UsedIn 只有 simulation，
            # 混进 sources 会让它参与综合（审计 S1）
            if low.startswith("tb/"):
                m.tb.append(s)
            else:
                m.sources.append(s)
        elif low.endswith(".xdc"):
            m.constrs.append(s)
        elif low.endswith(".xci"):
            m.ips.append(s)
        elif low.endswith(DATA_EXTS):
            # hex/coe/mif：寄存器初值来源。漏了它们，导出包缺文件、
            # Vivado 综合时 $readmemh / .coe 找不到源。
            m.data.append(s)
        else:
            continue
        known.add(s)
        added += 1
    for attr in ("sources", "tb", "constrs", "ips", "data"):
        setattr(m, attr, sorted(set(getattr(m, attr))))
    return added


def drop_paths(m: Manifest, rels: list[str]) -> int:
    """从清单里移除若干相对路径，返回实际移除条数。"""
    drop = set(rels)
    removed = 0
    for attr in ("sources", "tb", "constrs", "ips", "data"):
        cur = getattr(m, attr)
        keep = [x for x in cur if x not in drop]
        removed += len(cur) - len(keep)
        setattr(m, attr, keep)
    return removed


@dataclass
class Diff:
    """清单与磁盘的差异。"""

    orphans: list[str] = field(default_factory=list)   # 磁盘扫到、清单里没有
    missing: list[str] = field(default_factory=list)   # 清单里有、磁盘上没了

    def has_diff(self) -> bool:
        return bool(self.orphans or self.missing)


def diff(project_dir: Path, m: Manifest) -> Diff:
    """对照清单与磁盘，找出差异。

    `orphans` 是**可能想加**的文件（例如用户新建了一个模块但还没登记）；
    `missing` 是**已删除**的文件。两者都只报告，不自动改动清单——
    加不加、删不删应该由人决定。
    """
    scanned = from_scan(project_dir)
    known = set(m.all_files())
    found = set(scanned.all_files())

    # `missing` 必须按**磁盘**判定，不能用「扫描没扫到」代替「文件不存在」。
    # 扫描只覆盖约定目录；清单里登记的 rtl/sub/x.v 扫不到但明明在磁盘上，
    # 若按 `known - found` 算就会被报成 missing，默认按钮又是 Yes，
    # 用户一回车就把真实文件从工程里剔掉了（审计 F1）。
    root = Path(project_dir).resolve()
    missing = []
    for s in known:
        if Path(s).is_absolute() or ".." in Path(s).parts:
            continue
        if not (root / s).is_file():
            missing.append(s)
    return Diff(orphans=sorted(found - known),
                missing=sorted(missing))
