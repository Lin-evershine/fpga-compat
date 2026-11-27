"""项目配置：从环境变量或 config.json 读取，避免硬编码。

优先级：环境变量 > config.json > 默认值。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULTS = {
    "device": "xc7a100tcsg324-1",   # FPGA 器件
    "part": "xc7a100tcsg324-1",     # Vivado part
    "board": "arty_a7_100t",        # openFPGALoader 板型
    "prjxray_family": "artix7",     # prjxray-db 里的系列
}


def _load():
    cfg = dict(DEFAULTS)
    env_keys = {
        "FPGA_COMPAT_DEVICE": "device",
        "FPGA_COMPAT_PART": "part",
        "FPGA_COMPAT_BOARD": "board",
        "FPGA_COMPAT_PRJXRAY_FAMILY": "prjxray_family",
    }
    for ek, ck in env_keys.items():
        v = os.environ.get(ek)
        if v:
            cfg[ck] = v
    # config.json（项目根或用户目录）
    for p in (Path.cwd() / "config.json", Path.home() / ".fpga-compat.json"):
        if p.exists():
            try:
                cfg.update(json.loads(p.read_text()))
            except Exception:
                pass
            break
    return cfg


CFG = _load()


def get(key: str) -> str:
    return CFG.get(key, DEFAULTS.get(key, ""))


def find_bin(name: str, tools_dir) -> str:
    """找工具：先 PATH，再内置工具链。

    这样系统装了 yosys/iverilog 也能用，不硬依赖打包布局。
    """
    import shutil
    from pathlib import Path

    # 1. 内置工具链（版本可控，优先）
    t = Path(tools_dir)
    candidates = [
        t / ".toolchain" / "oss-cad-suite" / "bin" / name,
        t / ".toolchain" / "oss-cad-suite" / "bin" / (name + "s"),  # 兼容
        t / "oss-cad-suite" / "bin" / name,
        t / "bin" / name,
    ]
    for c in candidates:
        if c.exists():
            return str(c)

    # 2. PATH
    hit = shutil.which(name)
    if hit:
        return hit
    return name
