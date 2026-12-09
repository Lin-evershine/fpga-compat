"""生成 Vivado .xpr 工程文件（Vivado 2020.2 可直接打开）。

根据 win 在 Vivado 2020.2 上实测的诊断修复了三个致命问题：
1. <Runs> 必须带 Version/Minor 和 <Strategy>（否则 OPEN_PROJECT_FAILED: Unknown exception）
2. 文件路径不能用 $PSRCDIR（它解析成 <工程>.srcs/），要用 $PPRDIR
3. <Configuration> 里不能有 TopModule/TopAutoSet（Project 1-505 Unrecognized Option Name）
   —— top 放在 FileSet 的 <Config> 里

文件按标准结构引用：工程目录/rtl/、constrs/、tb/。
"""
from __future__ import annotations

import uuid
from pathlib import Path


def _esc(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;")
             .replace(">", "&gt;").replace('"', "&quot;"))


def generate_xpr(project_dir: Path, top: str, part: str = "xc7a100tcsg324-1",
                  exclude_verilogs: set | None = None,
                  ips: list[Path] | None = None) -> str:
    project_dir = project_dir.resolve()
    name = project_dir.name

    exclude = {p.resolve() for p in (exclude_verilogs or set())}
    # 支持多种目录结构：rtl/、src/、<name>.srcs/sources_1/new/
    srcs_dir = project_dir / f"{name}.srcs"
    rtl_dirs = [
        project_dir / "rtl",
        project_dir / "src",
        project_dir / "top",
        project_dir / "srcs",
        srcs_dir / "sources_1" / "new",
        srcs_dir / "sources_1",
    ]
    rtl_files = []
    seen = set()
    for d in rtl_dirs:
        if not d.exists():
            continue
        for f in sorted(d.glob("*.v")):
            if f.resolve() in exclude or f.resolve() in seen:
                continue
            seen.add(f.resolve())
            rtl_files.append(f)
    sv_files = sorted((project_dir / "rtl").glob("*.sv")) if (project_dir / "rtl").exists() else []
    xdc_files = []
    for d in (project_dir / "constrs", project_dir / "constraints",
              project_dir / "constr", srcs_dir / "constrs_1" / "new", srcs_dir / "constrs_1"):
        if d.exists():
            xdc_files = sorted(d.glob("*.xdc"))
            if xdc_files:
                break
    tb_files = sorted((project_dir / "tb").glob("*.v")) if (project_dir / "tb").exists() else []

    def rel(p: Path) -> str:
        # 用 $PPRDIR（工程目录），不是 $PSRCDIR（它会解析到 <工程>.srcs/）
        return "$PPRDIR/" + str(p.relative_to(project_dir)).replace("\\", "/")

    def src_entry(p: Path) -> str:
        """源文件 / IP：与 Vivado 自己生成的 .xpr 一致，三个 UsedIn。

        缺 implementation 会让 Vivado 在实现阶段看不到该文件。
        """
        return (f'      <File Path="{_esc(rel(p))}">\n'
                f'        <FileInfo>\n'
                f'          <Attr Name="UsedIn" Val="synthesis"/>\n'
                f'          <Attr Name="UsedIn" Val="implementation"/>\n'
                f'          <Attr Name="UsedIn" Val="simulation"/>\n'
                f'        </FileInfo>\n'
                f'      </File>\n')

    def tb_entry(p: Path) -> str:
        """测试平台：只用于仿真。"""
        return (f'      <File Path="{_esc(rel(p))}">\n'
                f'        <FileInfo>\n'
                f'          <Attr Name="UsedIn" Val="simulation"/>\n'
                f'        </FileInfo>\n'
                f'      </File>\n')

    src_entries = "".join(src_entry(p) for p in rtl_files + sv_files)
    constr_entries = "".join(
        f'      <File Path="{_esc(rel(p))}">\n'
        f'        <FileInfo>\n'
        f'          <Attr Name="UsedIn" Val="synthesis"/>\n'
        f'          <Attr Name="UsedIn" Val="implementation"/>\n'
        f'        </FileInfo>\n'
        f'      </File>\n'
        for p in xdc_files
    )
    tb_entries = "".join(tb_entry(p) for p in tb_files)

    # IP（.xci）
    #
    # Vivado 标准布局是 <proj>.srcs/sources_1/ip/，但工程也常把 IP 放在
    # 根目录的 ip/ 下（lab12 就是这种：ip/clk_wiz_25MHZ/clk_wiz_25MHZ.xci）。
    # 只认标准位置会让导出的 .xpr 漏登记 IP，Vivado 打开后报「找不到模块」。
    if ips:
        # 只接受位于 project_dir 之内的路径——.xpr 里用 $PPRDIR 相对路径
        # 登记，工程外的 IP 无法这样引用（调用方应先复制进来）
        #
        # 注意用 `if ips`（真值）而非 `if ips is not None`：调用方可能传空
        # 列表（工程没有 .xpr、拿不到 IP 列表），此时必须回退到目录扫描，
        # 否则 .xpr 里既没有 .xci 也没有生成 .v，Vivado 报找不到模块。
        inside: list[Path] = []
        for ip in ips:
            if ip.suffix != ".xci":
                continue
            r = ip.resolve()
            if not r.exists():
                continue
            try:
                r.relative_to(project_dir)
            except ValueError:
                continue
            inside.append(ip)
        ip_files = sorted({p.resolve() for p in inside})
    else:
        ip_files = []
        seen_ip: set[Path] = set()
        for d in (srcs_dir / "sources_1" / "ip",
                  project_dir / "ip",
                  project_dir / "rtl" / "ip",
                  project_dir / "srcs" / "ip"):
            if not d.exists():
                continue
            for f in sorted(d.rglob("*.xci")):
                r = f.resolve()
                if r not in seen_ip:
                    seen_ip.add(r)
                    ip_files.append(f)
    ip_entries = "".join(src_entry(p) for p in ip_files)

    proj_id = uuid.uuid4().hex
    xpr_path = "$PPRDIR/" + f"{name}.xpr"

    return f'''<?xml version="1.0" encoding="UTF-8"?>
<!-- 由 fpga-compat 生成（Vivado 2020.2 兼容） -->

<Project Version="7" Minor="54" Path="{_esc(xpr_path)}">
  <DefaultLaunch Dir="$PRUNDIR"/>
  <Configuration>
    <Option Name="Id" Val="{proj_id}"/>
    <Option Name="Part" Val="{_esc(part)}"/>
    <Option Name="SourceMgmtMode" Val="None"/>
    <Option Name="ActiveSimSet" Val="sim_1"/>
    <Option Name="DefaultLib" Val="xil_defaultlib"/>
    <Option Name="ProjectType" Val="Default"/>
    <Option Name="TargetLanguage" Val="Verilog"/>
    <Option Name="EnableCoreContainer" Val="FALSE"/>
  </Configuration>
  <FileSets Version="1" Minor="31">
    <FileSet Name="sources_1" Type="DesignSrcs" RelSrcDir="$PSRCDIR" RelGenDir="$PGENDIR/sources_1">
      <Filter Type="Srcs"/>
{ip_entries}{src_entries}      <Config>
        <Option Name="DesignMode" Val="RTL"/>
        <Option Name="TargetLanguage" Val="Verilog"/>
        <Option Name="TopModule" Val="{_esc(top)}"/>
        <Option Name="TopLib" Val="xil_defaultlib"/>
          </Config>
    </FileSet>
    <FileSet Name="constrs_1" Type="Constrs" RelSrcDir="$PSRCDIR" RelGenDir="$PGENDIR/constrs_1">
      <Filter Type="Constrs"/>
{constr_entries}    </FileSet>
    <FileSet Name="sim_1" Type="SimulationSrcs" RelSrcDir="$PSRCDIR" RelGenDir="$PGENDIR/sim_1">
      <Filter Type="SimulationSrcs"/>
{tb_entries}      <Config>
        <Option Name="TopModule" Val="{_esc(top)}"/>
        <Option Name="TopLib" Val="xil_defaultlib"/>
      </Config>
    </FileSet>
  </FileSets>
  <Runs Version="1" Minor="15">
    <Run Id="synth_1" Type="Ft3:Synth" SrcSet="sources_1" Part="{_esc(part)}"
         ConstrsSet="constrs_1" Description="Default Synthesis Run"
         State="Not started" Reset="Current Run">
      <Strategy Version="1" Minor="2">
        <StratHandle Name="Vivado Synthesis Defaults" Flow="Vivado Synthesis 2020"/>
        <Step Id="synth_design"/>
      </Strategy>
      <ReportStrategy Version="1" Minor="2">
        <StratHandle Name="Vivado Synthesis Default Reports" Flow="Vivado Synthesis 2020"/>
      </ReportStrategy>
    </Run>
    <Run Id="impl_1" Type="Ft2:EntireDesign" Part="{_esc(part)}"
         ConstrsSet="constrs_1" Description="Default Implementation Run"
         State="Not started" Reset="Current Run" SynthRun="synth_1">
      <Strategy Version="1" Minor="2">
        <StratHandle Name="Vivado Implementation Defaults" Flow="Vivado Implementation 2020"/>
        <Step Id="opt_design"/>
        <Step Id="init_design"/>
        <Step Id="place_design"/>
        <Step Id="route_design"/>
      </Strategy>
      <ReportStrategy Version="1" Minor="2">
        <StratHandle Name="Vivado Implementation Default Reports" Flow="Vivado Implementation 2020"/>
      </ReportStrategy>
    </Run>
  </Runs>
  <Simulators Version="1" Minor="0">
    <Simulator Name="XSim" Type="XSim">
      <Option Name="InstallDir" Val="$XSIM_VIVADO"/>
    </Simulator>
  </Simulators>
</Project>
'''


def write_xpr(project_dir: Path, top: str, part: str = "xc7a100tcsg324-1",
              exclude_verilogs: set | None = None,
              ips: list[Path] | None = None) -> Path:
    project_dir = project_dir.resolve()
    content = generate_xpr(project_dir, top, part, exclude_verilogs, ips)
    out = project_dir / f"{project_dir.name}.xpr"
    # 覆盖前备份原文件
    if out.exists():
        import shutil
        bak = out.with_suffix(".xpr.bak")
        shutil.copy2(out, bak)
    out.write_text(content, encoding="utf-8")
    return out


def parse_xpr(path: Path) -> dict:
    """解析 .xpr，返回 {project_dir, name, part, top}。"""
    import xml.etree.ElementTree as ET
    tree = ET.parse(str(path))
    root = tree.getroot()
    project_dir = path.parent.resolve()

    part = ""
    top = ""
    for opt in root.iter("Option"):
        if opt.get("Name") == "Part" and not part:
            part = opt.get("Val", "")
        if opt.get("Name") == "TopModule" and not top:
            top = opt.get("Val", "")
    return {"project_dir": project_dir, "name": path.stem, "part": part, "top": top}


def parse_xpr_files(path: Path) -> dict:
    """解析 .xpr 的文件列表（支持 $PSRCDIR / $PPRDIR）。

    返回 {project_dir, srcs_dir, part, top,
          sources: [Path], constrs: [Path], sims: [Path], ips: [Path]}
    """
    import xml.etree.ElementTree as ET
    tree = ET.parse(str(path))
    root = tree.getroot()

    # 以 .xpr 实际所在目录为准（Path 属性可能是别的机器的绝对路径）
    project_dir = path.parent.resolve()

    # .srcs 目录：优先 <xpr名>.srcs，否则找任何 .srcs
    srcs_dir = project_dir / f"{path.stem}.srcs"
    if not srcs_dir.exists():
        cands = sorted(project_dir.glob("*.srcs"))
        if cands:
            srcs_dir = cands[0]

    part = ""
    top = ""
    for opt in root.iter("Option"):
        n = opt.get("Name")
        v = opt.get("Val", "")
        if n == "Part" and not part:
            part = v
        if n == "TopModule" and not top:
            top = v

    def resolve(p: str) -> Path:
        p = p.replace("\\", "/")
        p = p.replace("$PSRCDIR", str(srcs_dir))
        p = p.replace("$PPRDIR", str(project_dir))
        p = p.replace("$PGENDIR", str(project_dir / f"{project_dir.name}.gen"))
        p = p.replace("$PCACHEDIR", str(project_dir / f"{project_dir.name}.cache"))
        result = Path(p)
        if result.exists():
            return result
        # 回退 1：把 "$PPRDIR/../" 去掉（有些工程的 xpr 路径多跳一级）
        if "/../" in p:
            cand = Path(p.replace("/../", "/", 1))
            if cand.exists():
                return cand
        # 回退 2：按文件名在工程目录里找
        if p.startswith(str(project_dir)):
            hits = list(project_dir.rglob(Path(p).name))
            if len(hits) == 1:
                return hits[0]
        return result

    sources, constrs, sims, ips = [], [], [], []
    for fs in root.findall(".//FileSet"):
        fname = fs.get("Name", "")
        bucket = sims if fname.startswith("sim") else (constrs if fname.startswith("constr") else sources)
        for f in fs.findall("File"):
            fp = f.get("Path", "")
            if not fp:
                continue
            real = resolve(fp)
            if real.suffix == ".xci":
                ips.append(real)
            else:
                bucket.append(real)

    # 回退：如果 FileSet 为空，扫 .srcs 目录
    if not sources and not constrs:
        for sub in ("sources_1/new", "sources_1"):
            d = srcs_dir / sub
            if d.exists():
                sources = sorted([f for f in d.glob("*.v") if f.is_file()])
                if sources:
                    break
        for sub in ("constrs_1/new", "constrs_1"):
            d = srcs_dir / sub
            if d.exists():
                constrs = sorted([f for f in d.glob("*.xdc") if f.is_file()])
                if constrs:
                    break
        for sub in ("sim_1/new", "sim_1"):
            d = srcs_dir / sub
            if d.exists():
                sims = sorted([f for f in d.glob("*.v") if f.is_file()])
                if sims:
                    break
        ip_dir = srcs_dir / "sources_1" / "ip"
        if ip_dir.exists():
            ips = sorted(ip_dir.rglob("*.xci"))

    return {
        "project_dir": project_dir,
        "srcs_dir": srcs_dir,
        "part": part,
        "top": top,
        "sources": sources,
        "constrs": constrs,
        "sims": sims,
        "ips": ips,
    }


def remove_file_from_xpr(xpr_path: Path, file_to_remove: Path) -> bool:
    """从 .xpr 的 FileSet 里移除指定文件（磁盘文件保留）。"""
    import xml.etree.ElementTree as ET
    try:
        tree = ET.parse(str(xpr_path))
        root = tree.getroot()
    except Exception:
        return False

    target = file_to_remove.name
    removed = False
    for fs in root.iter("FileSet"):
        for f in list(fs.findall("File")):
            path = f.get("Path", "")
            if Path(path.replace("\\", "/")).name == target:
                fs.remove(f)
                removed = True
    if removed:
        tree.write(str(xpr_path), encoding="UTF-8", xml_declaration=True)
    return removed
