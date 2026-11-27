"""fpga-compat 命令行：把 Vivado 工程转成开源工具链可用的形式。

用法:
    python3 -m compat.cli scan <project_dir>      # 扫描工程，列出可替换的 IP
    python3 -m compat.cli gen <xci> -o <out.v>    # 生成单个 IP 的替代模块
    python3 -m compat.cli coe <in.coe> -o <out.hex>  # .coe → .hex
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .xci import parse_xci, is_blk_mem_gen
from .bram import generate
from .coe import coe_to_hex, infer_width


def cmd_scan(args) -> int:
    root = Path(args.project_dir)
    if not root.exists():
        print(f"错误: {root} 不存在", file=sys.stderr)
        return 1

    xci_files = sorted(root.rglob("*.xci"))
    if not xci_files:
        print(f"{root} 里没有 .xci 文件（没有 IP）")
        return 0

    print(f"找到 {len(xci_files)} 个 IP:")
    for f in xci_files:
        try:
            if is_blk_mem_gen(str(f)):
                p = parse_xci(str(f))
                kind = {"0": "单口 RAM", "1": "简单双口 RAM", "2": "真双口 RAM",
                        "3": "单口 ROM", "4": "双口 ROM"}.get(p.mem_type, "?")
                print(f"  [BRAM] {p.instance}: {kind}, {p.read_width_a}bit x {p.read_depth_a}")
                if p.init_file_name and p.init_file_name != "no_coe_file_loaded":
                    print(f"         初始化: {p.init_file_name}")
            else:
                print(f"  [其他] {f.name}（暂不支持）")
        except Exception as e:
            print(f"  [错误] {f.name}: {e}")
    return 0


def cmd_gen(args) -> int:
    p = parse_xci(args.xci)
    init_hex = None
    if args.init_hex:
        init_hex = Path(args.init_hex).name
    code = generate(p, init_hex)
    if args.output:
        Path(args.output).write_text(code, encoding="utf-8")
        print(f"已生成: {args.output}")
    else:
        print(code)
    return 0


def cmd_coe(args) -> int:
    pad = args.pad_to
    n = coe_to_hex(args.coe, args.output, pad_to=pad)
    print(f"已转换: {args.coe} → {args.output} ({n} 行)")
    return 0


def _tools_dir():
    """找工具链目录。"""
    import os
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    env = os.environ.get("FPGA_COMPAT_TOOLS")
    if env and Path(env).exists():
        return Path(env)
    inner = root / "tools"
    if inner.exists():
        return inner
    return root.parent


def cmd_detect(args) -> int:
    import subprocess, os
    tools = _tools_dir()
    from compat.config import find_bin
    exe = find_bin("openFPGALoader", tools)
    env = os.environ.copy()
    env["PATH"] = f"{tools/'.toolchain'/'oss-cad-suite'/'bin'}:{env.get('PATH','')}"
    r = subprocess.run([exe, "--detect"], capture_output=True, text=True, timeout=20, env=env)
    print(r.stdout)
    print(r.stderr, file=sys.stderr)
    print(f"退出码: {r.returncode}")
    return r.returncode


def cmd_flash(args) -> int:
    import subprocess, os
    from compat.config import get as _cfg
    tools = _tools_dir()
    from compat.config import find_bin
    exe = find_bin("openFPGALoader", tools)
    env = os.environ.copy()
    env["PATH"] = f"{tools/'.toolchain'/'oss-cad-suite'/'bin'}:{env.get('PATH','')}"
    board = _cfg("board")
    if args.bulk_erase:
        print("=== 擦除 ===")
        r = subprocess.run([exe, "-b", board, "--bulk-erase"], capture_output=True, text=True, timeout=60, env=env)
        print(r.stdout, r.stderr)
    print(f"=== 烧录 {args.bit} ===")
    r = subprocess.run([exe, "-b", board, args.bit], capture_output=True, text=True, timeout=120, env=env)
    print(r.stdout)
    print(r.stderr, file=sys.stderr)
    print(f"退出码: {r.returncode}")
    return r.returncode


def cmd_build(args) -> int:
    """完整构建：综合 → 布线 → bit。"""
    import subprocess, os
    from pathlib import Path
    from compat.config import get as _cfg
    tools = _tools_dir()
    proj = Path(args.project).resolve()
    if not proj.exists():
        print(f"工程不存在: {proj}", file=sys.stderr)
        return 1
    rtl = sorted((proj / "rtl").glob("*.v"))
    if not rtl:
        print("rtl/ 下没有 .v", file=sys.stderr)
        return 1
    top = args.top
    if not top:
        import re
        for f in rtl:
            m = re.search(r"^\s*module\s+(\w+)", f.read_text(encoding="utf-8", errors="replace"), re.M)
            if m:
                top = m.group(1)
                break
    xdcs = sorted((proj / "constrs").glob("*.xdc"))
    xdc = str(xdcs[0]) if xdcs else ""
    dev = _cfg("device")
    fam = _cfg("prjxray_family")

    env = os.environ.copy()
    env["PATH"] = f"{tools/'.toolchain'/'oss-cad-suite'/'bin'}:{env.get('PATH','')}"
    env["PYTHONPATH"] = f"{tools/'.pylib'}:{tools/'prjxray'}:{env.get('PYTHONPATH','')}"
    env["CCACHE_DIR"] = str(tools / ".ccache")

    files = " ".join(str(f) for f in rtl)
    steps = [
        ("综合", [find_bin("yosys", tools), "-p", f"read_verilog -sv {files}; synth_xilinx -family xc7 -top {top} -json {proj}/{top}.json"]),
        ("布线", [find_bin("nextpnr-himbaechel", tools), "--device", dev,
                 "--json", f"{proj}/{top}.json"] +
                 (["--vopt", f"xdc={xdc}"] if xdc else []) +
                 ["--vopt", f"fasm={proj}/{top}.fasm"]),
        ("frames", ["python3", str(tools/"prjxray"/"utils"/"fasm2frames.py"),
                    "--db-root", f"{tools}/prjxray-db/{fam}", "--part", dev,
                    f"{proj}/{top}.fasm", f"{proj}/{top}.frames"]),
        ("bit", [str(tools/"prjxray"/"build"/"tools"/"xc7frames2bit"),
                 "--part_file", f"{tools}/prjxray-db/{fam}/{dev}/part.yaml",
                 "--frm_file", f"{proj}/{top}.frames", "--output_file", f"{proj}/{top}.bit"]),
    ]
    for name, cmd in steps:
        print(f"=== {name} ===")
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600, env=env, cwd=str(proj))
        if r.returncode != 0:
            print(r.stdout[-2000:], r.stderr[-2000:], file=sys.stderr)
            return r.returncode
        print("OK")
    print(f"完成: {proj}/{top}.bit")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="compat", description="Vivado 工程兼容层")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan", help="扫描工程里的 IP")
    p_scan.add_argument("project_dir")
    p_scan.set_defaults(func=cmd_scan)

    p_gen = sub.add_parser("gen", help="生成 IP 替代模块")
    p_gen.add_argument("xci")
    p_gen.add_argument("-o", "--output")
    p_gen.add_argument("--init-hex", help="初始化 hex 文件名（$readmemh 用）")
    p_gen.set_defaults(func=cmd_gen)

    p_coe = sub.add_parser("coe", help=".coe → .hex")
    p_coe.add_argument("coe")
    p_coe.add_argument("-o", "--output", required=True)
    p_coe.add_argument("--pad-to", type=int, help="补 0 到指定行数")
    p_coe.set_defaults(func=cmd_coe)

    p_detect = sub.add_parser("detect", help="探测开发板")
    p_detect.set_defaults(func=cmd_detect)

    p_flash = sub.add_parser("flash", help="烧录 bit")
    p_flash.add_argument("bit")
    p_flash.add_argument("--bulk-erase", action="store_true", help="先擦除")
    p_flash.set_defaults(func=cmd_flash)

    p_build = sub.add_parser("build", help="完整构建")
    p_build.add_argument("project")
    p_build.add_argument("--top")
    p_build.set_defaults(func=cmd_build)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
