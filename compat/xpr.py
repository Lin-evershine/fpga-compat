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


# 数据文件扩展名（hex/coe/mif）：寄存器/ROM 的初值来源。
# **不认 .txt**——太宽泛，会把 README 之类误当内存初值收进包。
# 必须与 project_manifest.DATA_EXTS 保持一致（有测试盯着）。
DATA_FILE_EXTS = (".hex", ".coe", ".mif")


def _esc(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;")
             .replace(">", "&gt;").replace('"', "&quot;"))


def collect_project_files(project_dir: Path,
                          exclude_verilogs: set | None = None,
                          ips: list[Path] | None = None) -> dict:
    """扫描磁盘，返回属于这个 Vivado 工程的文件清单。

    这是**唯一**的扫描来源：`generate_xpr` 用它写 `.xpr`，导出白名单也用它
    决定包内文件。两者共用一份规则，才不会出现「.xpr 登记的和打包的不一致」。

    关键是它**只看磁盘现状**，不读 GUI 里打开工程时缓存的旧解析结果——
    用户加了/删了文件之后导出，必须反映当前状态。

    返回 {"rtl", "sv", "tb", "constrs", "ips"}，元素都是 Path。
    """
    project_dir = project_dir.resolve()
    name = project_dir.name

    # ------------------------------------------------------------------
    # 优先：以 .xpr 为唯一真源
    #
    # .xpr 里登记了什么就是工程里有什么——包含 hex/coe 这类数据文件。
    # 早先这里只按目录扫 rtl/constrs/tb/ip，导致 xxpr 登记的数据文件
    # （init/*.hex、*.coe）永远收不到，导出包缺文件、Vivado 综合报找不到。
    # 扫描只在「没有 .xpr」时作为兜底。
    # ------------------------------------------------------------------
    xpr_path = project_dir / f"{name}.xpr"
    if not xpr_path.exists():
        cands = sorted(project_dir.glob("*.xpr"))
        xpr_path = cands[0] if cands else None
    if xpr_path is not None and xpr_path.exists():
        try:
            info = parse_xpr_files(xpr_path)
        except Exception:
            info = None
        if info:
            exclude_r = {q.resolve() for q in (exclude_verilogs or set())}

            def _inside(f: Path) -> Path | None:
                """只收工程目录内、且磁盘上真实存在的文件。

                .xpr 里可能登记 `$PPRDIR/../shared/lib.v` 这类工程外路径
                （Vivado "Add Files" 不拷贝时的常见写法），或早被删掉的文件。
                不在这里拦，下游 `relative_to` 会抛 ValueError，整个导出直接失败。
                工程外文件的正确归宿是导出时的 `external/` 逻辑，不该混进这里。
                """
                try:
                    r = f.resolve()
                    r.relative_to(project_dir)
                except (ValueError, OSError):
                    return None
                return r if r.is_file() else None

            rtl_f, sv_f, data_f = [], [], []
            for f in info.get("sources", []):
                rf = _inside(f)
                if rf is None or rf in exclude_r:
                    continue
                suf = rf.suffix.lower()
                if suf == ".v":
                    rtl_f.append(rf)
                elif suf in (".sv", ".vhd", ".vhdl", ".vh", ".svh"):
                    # VHDL 与头文件也进 sv 桶：generate_xpr 会并进 sources_1，
                    # 而 _project_sources 只取 .v/.sv，不影响 yosys 输入（审计 E3）
                    sv_f.append(rf)
                elif suf in DATA_FILE_EXTS:
                    data_f.append(rf)
                # 其余（.tcl/.vh/.vhd 等）暂不收，避免改变既有行为
            tb_f = []
            for f in info.get("sims", []):
                rf = _inside(f)
                if rf is not None and rf.suffix.lower() in (".v", ".sv") and rf not in exclude_r:
                    tb_f.append(rf)

            def _keep(paths) -> list[Path]:
                return sorted({r for r in (_inside(f) for f in paths) if r is not None})

            return {
                "rtl": sorted(set(rtl_f)),
                "sv": sorted(set(sv_f)),
                "tb": sorted(set(tb_f)),
                "constrs": _keep(info.get("constrs", [])),
                "ips": _keep(info.get("ips", [])),
                "data": sorted(set(data_f)),
            }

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
    # 递归扫描：Vivado 的 Add Sources 默认把文件复制到
    # <name>.srcs/sources_1/imports/ 这类子目录，用户也会用 rtl/sub/ 分组。
    # 早先用 glob("*.v") 不递归，这些文件永远扫不到，既不进 .xpr
    # 也不会被提示加入（审计 F5）。ip/synth/sim/.gen 是工具产物目录，
    # 不是用户源文件，要跳过。
    _SKIP_PARTS = {"ip", "synth", "sim", ".gen", ".ip_user_files", ".runs", "__pycache__"}

    def _walk(d: Path, suffix: str) -> list[Path]:
        out = []
        if not d.exists():
            return out
        for f in sorted(d.rglob(f"*{suffix}")):
            if f.resolve() in exclude or f.resolve() in seen:
                continue
            rel_parts = set(f.relative_to(d).parts[:-1])
            if rel_parts & _SKIP_PARTS:
                continue
            seen.add(f.resolve())
            out.append(f)
        return out

    rtl_files = []
    seen = set()
    for d in rtl_dirs:
        rtl_files.extend(_walk(d, ".v"))
    sv_files = ([f for f in sorted((project_dir / "rtl").rglob("*.sv"))
                 if not (set(f.relative_to(project_dir / "rtl").parts[:-1]) & _SKIP_PARTS)]
                if (project_dir / "rtl").exists() else [])
    # 约束：多个约束目录并存时全部收集，不再先到先得（审计 F1 子场景）
    xdc_files = []
    seen_xdc = set()
    for d in (project_dir / "constrs", project_dir / "constraints",
              project_dir / "constr", srcs_dir / "constrs_1" / "new", srcs_dir / "constrs_1"):
        if d.exists():
            for f in sorted(d.rglob("*.xdc")):
                if f.resolve() not in seen_xdc:
                    seen_xdc.add(f.resolve())
                    xdc_files.append(f)
    tb_files = ([f for f in sorted((project_dir / "tb").rglob("*.v"))
                 if not (set(f.relative_to(project_dir / "tb").parts[:-1]) & _SKIP_PARTS)]
                if (project_dir / "tb").exists() else [])

    # IP（.xci）
    #
    # Vivado 标准布局是 <proj>.srcs/sources_1/ip/，但工程也常把 IP 放在
    # 根目录的 ip/ 下（lab12 就是这种）。只认标准位置会让 .xpr 漏登记 IP，
    # Vivado 打开后报「找不到模块」。
    if ips:
        # 只接受位于 project_dir 之内的路径——.xpr 里用 $PPRDIR 相对路径登记。
        # 用 `if ips`（真值）而非 `is not None`：空列表时回退到目录扫描，
        # 否则 .xpr 里既没有 .xci 也没有生成 .v。
        inside: list[Path] = []
        for ip in ips:
            if ip.suffix != ".xci":
                continue
            try:
                r = ip.resolve()
            except OSError:
                continue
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
                  srcs_dir / "ip",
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

    return {"rtl": rtl_files, "sv": sv_files, "tb": tb_files,
            "constrs": xdc_files, "ips": ip_files,
            # 扫描兜底拿不到数据文件（它们可能在任意目录），显式给空
            "data": []}


def generate_xpr(project_dir: Path, top: str, part: str = "xc7a100tcsg324-1",
                  exclude_verilogs: set | None = None,
                  ips: list[Path] | None = None,
                  files: dict | None = None) -> str:
    """生成 `.xpr`。

    `files` 给了就直接用（来自工程清单 `.fpga-compat/project.json`），
    没给才回退到按目录扫描。清单是显式声明，扫描是猜——能声明就别猜。
    """
    project_dir = project_dir.resolve()
    name = project_dir.name

    if files is not None:
        rtl_files = list(files.get("sources") or [])
        sv_files = []
        xdc_files = list(files.get("constrs") or [])
        tb_files = list(files.get("tb") or [])
        ip_files = list(files.get("ips") or [])
        data_files = list(files.get("data") or [])
    else:
        scanned = collect_project_files(project_dir, exclude_verilogs, ips)
        rtl_files = scanned["rtl"]
        sv_files = scanned["sv"]
        xdc_files = scanned["constrs"]
        tb_files = scanned["tb"]
        data_files = scanned.get("data") or []
        ip_files = scanned["ips"]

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

    ip_entries = "".join(src_entry(p) for p in ip_files)

    # 数据文件（hex/coe）：**Vivado 用 SFType="MIF" 标记它是内存初始化文件**，
    # 且 UsedIn 只给 synthesis + simulation（不给 implementation）。
    # 套用 src_entry 会让 Vivado 认不出它是初值文件——综合时 $readmemh 找不到源。
    def _data_entry(p: Path) -> str:
        return (f'      <File Path="{_esc(rel(p))}">\n'
                f'        <FileInfo SFType="MIF">\n'
                f'          <Attr Name="UsedIn" Val="synthesis"/>\n'
                f'          <Attr Name="UsedIn" Val="simulation"/>\n'
                f'        </FileInfo>\n'
                f'      </File>\n')

    data_entries = "".join(_data_entry(p) for p in data_files)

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
{ip_entries}{src_entries}{data_entries}      <Config>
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
              ips: list[Path] | None = None,
              files: dict | None = None) -> Path:
    project_dir = project_dir.resolve()
    content = generate_xpr(project_dir, top, part, exclude_verilogs, ips, files)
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
    """从 .xpr 的 FileSet 里移除指定文件（磁盘文件保留）。

    **按完整相对路径匹配**，不按 basename：工程里常有
    `rtl/foo.v` 与 `rtl/sub/foo.v` 同名不同目录，按 basename 会一次删两个。
    """
    import xml.etree.ElementTree as ET
    try:
        tree = ET.parse(str(xpr_path))
        root = tree.getroot()
    except Exception:
        return False

    project_dir = xpr_path.parent.resolve()
    try:
        rel = str(file_to_remove.resolve().relative_to(project_dir)).replace("\\", "/")
    except (ValueError, OSError):
        return False
    # $PSRCDIR 解析到 <工程>.srcs/，所以若文件在其下，还要匹配那种写法
    want = {"$PPRDIR/" + rel, rel}
    srcs_dir = project_dir / f"{project_dir.name}.srcs"
    try:
        rel_srcs = str(file_to_remove.resolve().relative_to(srcs_dir.resolve())).replace("\\", "/")
        want.add("$PSRCDIR/" + rel_srcs)
    except (ValueError, OSError):
        pass

    removed = False
    for fs in root.iter("FileSet"):
        for f in list(fs.findall("File")):
            path = (f.get("Path") or "").replace("\\", "/")
            if path in want:
                fs.remove(f)
                removed = True
    if removed:
        tree.write(str(xpr_path), encoding="UTF-8", xml_declaration=True)
    return removed


def _fileset_for(path: Path) -> str:
    """按扩展名决定该进哪个 FileSet。

    **必须分开**：.xdc 进 sources_1 的话，Vivado 不会当约束用，
    而重新读 .xpr 时按扩展名分类会把它丢掉——用户的约束静默消失（审计 E1）。
    """
    suf = path.suffix.lower()
    if suf in (".xdc", ".tcl"):
        return "constrs_1"
    if suf in (".v", ".sv", ".vh", ".svh", ".vhd", ".vhdl", ".xci",
               ".hex", ".coe", ".mif"):
        return "sources_1"
    return "sources_1"


def add_file_to_xpr(xpr_path: Path, file_to_add: Path,
                    fileset_name: str | None = None) -> bool:
    """把文件加入 .xpr 的 FileSet（已在则跳过）。返回是否新增。

    `fileset_name` 省略时按扩展名自动选择（.xdc → constrs_1，其余 → sources_1）。
    UsedIn 按 Vivado 对自己的 .v 的写法给三个（synthesis/implementation/
    simulation）——少写会让 Vivado 只做综合不做实现，或反之。
    """
    if fileset_name is None:
        fileset_name = _fileset_for(file_to_add)
    import xml.etree.ElementTree as ET
    try:
        tree = ET.parse(str(xpr_path))
        root = tree.getroot()
    except Exception:
        return False

    project_dir = xpr_path.parent.resolve()
    try:
        rel = "$PPRDIR/" + str(file_to_add.resolve().relative_to(project_dir)).replace("\\", "/")
    except ValueError:
        return False

    # 找目标 FileSet；没有就放弃（不擅自创建新 FileSet）
    target_fs = None
    for fs in root.iter("FileSet"):
        if fs.get("Name") == fileset_name:
            target_fs = fs
            break
    if target_fs is None:
        return False

    rel_norm = rel.replace("\\", "/")
    for f in target_fs.findall("File"):
        if (f.get("Path") or "").replace("\\", "/") == rel_norm:
            return False          # 已登记，幂等

    new_f = ET.SubElement(target_fs, "File")
    new_f.set("Path", rel)
    info_el = ET.SubElement(new_f, "FileInfo")
    for used in ("synthesis", "implementation", "simulation"):
        a = ET.SubElement(info_el, "Attr")
        a.set("Name", "UsedIn")
        a.set("Val", used)
    # 把新条目挪到 <Config> 之前，保持 Vivado 的书写顺序（Config 必须在最后）
    cfg = target_fs.find("Config")
    if cfg is not None:
        target_fs.remove(new_f)
        target_fs.insert(list(target_fs).index(cfg), new_f)

    tree.write(str(xpr_path), encoding="UTF-8", xml_declaration=True)
    return True


def swap_ip_in_xpr(xpr_path: Path, xci: Path, compat_v: Path) -> dict:
    """把某个 IP 在 .xpr 里「换成」开源链替代模块。

    动作（幂等）：
      1. 移出 `<IP>.xci`
      2. 移出 `<IP>.v` 与 `<IP>_*.v`（Vivado 从 .xci 生成的包装与实现，若登记过）
      3. 加入 `<IP>_compat.v`

    **不删磁盘文件**，只改 .xpr 条目。导出时按清单反向还原。

    返回 {"removed": [...], "added": bool}。
    """
    import xml.etree.ElementTree as ET
    try:
        tree = ET.parse(str(xpr_path))
        root = tree.getroot()
    except Exception:
        return {"removed": [], "added": False}

    stem = xci.stem
    # 只移除**精确同名**的两个：<IP>.xci 与 <IP>.v。
    #
    # 早先用过 `<IP>_*.v` 前缀通配，会连用户手写的
    # `<IP>_wrapper.v`、`<IP>_tb.v` 一起删掉——那些文件的 module 名与替代品
    # 不同名，本来就不冲突，删了只会让工程永久缺文件。
    # Vivado 的实现文件 `<IP>_clk_wiz.v` 同理：module 叫 `<IP>_clk_wiz`，
    # 与替代品 `<IP>` 不冲突，留着无害。
    want_remove = {f"{stem}.xci".lower(), f"{stem}.v".lower()}
    removed: list[str] = []
    # 只在 sources_1 里动：sim_1 放的是 testbench，不该被 IP 替换影响
    for fs in root.iter("FileSet"):
        if fs.get("Name") != "sources_1":
            continue
        for f in list(fs.findall("File")):
            path = (f.get("Path") or "").replace("\\", "/")
            base = path.rsplit("/", 1)[-1].lower()
            # 替代模块自己不能被移除（否则第 2 次调用会先删后加，add 失败就丢了）
            if base == compat_v.name.lower():
                continue
            if base in want_remove:
                fs.remove(f)
                removed.append(base)
    if removed:
        tree.write(str(xpr_path), encoding="UTF-8", xml_declaration=True)

    added = add_file_to_xpr(xpr_path, compat_v)
    return {"removed": removed, "added": added}
