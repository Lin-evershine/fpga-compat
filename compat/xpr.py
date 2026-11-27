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


def generate_xpr(project_dir: Path, top: str, part: str = "xc7a100tcsg324-1") -> str:
    project_dir = project_dir.resolve()
    name = project_dir.name

    rtl_files = sorted((project_dir / "rtl").glob("*.v")) if (project_dir / "rtl").exists() else []
    sv_files = sorted((project_dir / "rtl").glob("*.sv")) if (project_dir / "rtl").exists() else []
    xdc_files = sorted((project_dir / "constrs").glob("*.xdc")) if (project_dir / "constrs").exists() else []
    tb_files = sorted((project_dir / "tb").glob("*.v")) if (project_dir / "tb").exists() else []

    def rel(p: Path) -> str:
        # 用 $PPRDIR（工程目录），不是 $PSRCDIR（它会解析到 <工程>.srcs/）
        return "$PPRDIR/" + str(p.relative_to(project_dir)).replace("\\", "/")

    def file_entry(p: Path, used_in: str) -> str:
        return (f'      <File Path="{_esc(rel(p))}">\n'
                f'        <FileInfo>\n'
                f'          <Attr Name="UsedIn" Val="{used_in}"/>\n'
                f'          <Attr Name="UsedIn" Val="simulation"/>\n'
                f'        </FileInfo>\n'
                f'      </File>\n')

    src_entries = "".join(file_entry(p, "synthesis") for p in rtl_files + sv_files)
    constr_entries = "".join(
        f'      <File Path="{_esc(rel(p))}">\n'
        f'        <FileInfo>\n'
        f'          <Attr Name="UsedIn" Val="synthesis"/>\n'
        f'          <Attr Name="UsedIn" Val="implementation"/>\n'
        f'        </FileInfo>\n'
        f'      </File>\n'
        for p in xdc_files
    )
    tb_entries = "".join(file_entry(p, "simulation") for p in tb_files)

    proj_id = uuid.uuid4().hex
    xpr_path = str(project_dir / f"{name}.xpr")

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
{src_entries}      <Config>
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


def write_xpr(project_dir: Path, top: str, part: str = "xc7a100tcsg324-1") -> Path:
    project_dir = project_dir.resolve()
    content = generate_xpr(project_dir, top, part)
    out = project_dir / f"{project_dir.name}.xpr"
    out.write_text(content, encoding="utf-8")
    return out
