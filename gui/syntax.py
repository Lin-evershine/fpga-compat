"""Verilog 语法检查：调用 iverilog 编译，解析错误行号。

iverilog 的错误输出格式：
    file.v:12: syntax error near ...
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path


def find_iverilog(root: Path | None = None) -> str | None:
    """找 iverilog 可执行文件。"""
    # 1. 环境变量
    if os.environ.get("IVERILOG"):
        return os.environ["IVERILOG"]
    # 2. 项目内置工具链
    if root:
        from compat.config import find_bin
        hit = find_bin("iverilog", root)
        p = Path(hit) if hit else (root / ".toolchain" / "oss-cad-suite" / "bin" / "iverilog")
        if p.exists():
            return str(p)
    # 3. PATH
    for d in os.environ.get("PATH", "").split(os.pathsep):
        p = Path(d) / "iverilog"
        if p.exists() and os.access(p, os.X_OK):
            return str(p)
    return None


def check_file(path: Path, root: Path | None = None, include_dirs: list[Path] | None = None) -> list[dict]:
    """检查单个 Verilog 文件。返回 [{line, msg, severity}]。

    只做语法检查（-t null），不做完整编译。
    """
    iv = find_iverilog(root)
    if not iv:
        return [{"line": 0, "msg": "找不到 iverilog（需要 oss-cad-suite）", "severity": "error"}]

    cmd = [iv, "-g2012", "-t", "null", "-Wall"]
    for d in (include_dirs or []):
        cmd += ["-I", str(d)]
    cmd.append(str(path))

    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return [{"line": 0, "msg": "语法检查超时", "severity": "error"}]
    except OSError as e:
        return [{"line": 0, "msg": f"无法执行 iverilog: {e}", "severity": "error"}]

    return parse_errors(r.stderr + r.stdout, path)


def parse_errors(output: str, path: Path) -> list[dict]:
    """解析 iverilog 输出里的错误。"""
    errors: list[dict] = []
    name = path.name
    pat = re.compile(rf"{re.escape(name)}:(\d+):\s*(.*)")
    for line in output.splitlines():
        m = pat.search(line)
        if m:
            errors.append({
                "line": int(m.group(1)),
                "msg": m.group(2).strip(),
                "severity": "error",
            })
        elif "error" in line.lower() and "Unable to bind" in line:
            errors.append({"line": 0, "msg": line.strip(), "severity": "error"})
    return errors


def check_project(project_dir: Path, root: Path | None = None) -> list[dict]:
    """编译工程里所有 .v（跨文件模块才能找到）。"""
    iv = find_iverilog(root)
    if not iv:
        return [{"line": 0, "msg": "找不到 iverilog", "severity": "error"}]
    rtl = project_dir / "rtl"
    if not rtl.exists():
        return []
    srcs = sorted(rtl.glob("*.v")) + sorted(rtl.glob("*.sv"))
    if not srcs:
        return []
    cmd = [iv, "-g2012", "-t", "null", "-Wall"] + [str(p) for p in srcs]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except Exception as e:
        return [{"line": 0, "msg": str(e), "severity": "error"}]
    out = r.stderr + r.stdout
    errors = []
    for line in out.splitlines():
        for src in srcs:
            import re as _re
            m = _re.search(rf"{_re.escape(src.name)}:(\d+):\s*(.*)", line)
            if m:
                errors.append({"line": int(m.group(1)), "msg": m.group(2).strip(),
                               "severity": "error", "file": src.name})
                break
        else:
            if "error" in line.lower():
                errors.append({"line": 0, "msg": line.strip(), "severity": "error"})
    return errors
