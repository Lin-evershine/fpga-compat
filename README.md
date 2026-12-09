# FPGA Compat

A GUI for developing FPGA on macOS with the open-source toolchain, compatible with Nexys A7-100T and able to open/export Vivado projects.

中文文档: [README.zh.md](README.zh.md)

---

## What is this

A desktop application that wraps the open-source FPGA toolchain (Yosys, nextpnr, Project X-Ray) into a GUI. It solves two problems:

1. **Vivado does not run on macOS**, and the open-source toolchain is command-line only.
2. **Existing Vivado projects are hard to migrate** to the open-source toolchain (IP cores incompatible).

**Only Nexys A7-100T (xc7a100tcsg324-1) is verified.** Other Xilinx 7-series boards may work with configuration changes, but are untested.

---

## Features

### Editing
- Verilog syntax highlighting, line numbers, auto-indent
- Syntax checking (auto after 600ms idle, red wavy underline, hover for details)
- Symbol outline (by module, with width/array/source file, double-click to jump)
- Autocomplete (keywords + project identifiers)
- Multiple tabs

### Project management
- Create / open projects
- Add / remove files
- Set top module
- Open Vivado `.xpr` files
- Export Vivado-compatible `.xpr`

### IP configuration

Two separate things:

**Creating new IPs** (Generate plain Verilog from GUI):
- BRAM (single / simple-dual / true-dual / ROM)
- FIFO (sync / async)
- Clock divider
- Button debouncer
- Clock enable

**Replacing existing Vivado IPs** (right-click a `.xci` → generate equivalent `.v`,
or let the tool do it automatically before synthesis/bitstream):

| Vivado IP | Support | Notes |
|---|---|---|
| `blk_mem_gen` (RAM/ROM) | ✅ Full | `.coe` / `.mif` converted to `.hex` automatically |
| `clk_wiz` (clock wizard) | ✅ Frequency-accurate | Integer division → counter; non-integer → `MMCME2_BASE` primitive. Phase/duty cycle not supported |
| `fifo_generator` (FIFO) | ✅ Core function | Sync/async (gray-code CDC), FWFT. Missing `almost_full` / `prog_full` / `wr_ack` flags |
| Others (AXI/DDR/PCIe...) | ❌ | Not supported |

**Auto-replacement**: before synthesis or bitstream generation, the tool checks for
un-replaced `.xci` files and offers "stop" or "replace all".

### Exporting to Vivado

**Export** (Project → Export `.xpr`) produces a zip for Vivado. The rule is
simple and deliberate:

> The exported project contains the **IP cores** (`.xci`) and **no generated
> modules** — regardless of whether a generated `.v` is still in the project.

That is because Vivado regenerates IP output from `.xci`. Shipping our
equivalent `.v` alongside it would collide with Vivado's own output.

How it works: every IP replacement is recorded in
`<project>/.fpga-compat/replacements.json` (which `.xci` was replaced, by which
`.v`, and where the original file was backed up). Export replays that record:
generated modules are dropped, IP cores are kept. A generated file whose
first-line marker is gone (i.e. the user edited it) is **kept and reported**
rather than deleted.

Projects that predate the record fall back to the old `*.xci` → `*.v` guess
and say so in the log.

### Project file manifest

Exports don't guess which files belong to the project — there's an explicit list:

    <project>/.fpga-compat/project.json

It records `sources`, `tb`, `constrs` and `ips` as project-relative paths, and
it is the single source of truth for both the exported `.xpr` and the zip
contents. Everything not in that list stays out of the package.

The list is maintained by every write path, so it does not go stale:

| Action | Updated by |
|---|---|
| GUI: new / add / remove file | `gui/main.py` |
| CLI: `python3 -m compat.cli files add/remove/sync <dir>` | `compat/cli.py` |
| IP replacement | `_gen_ip_verilog` |

If you drop a file into `rtl/` outside the tool, export compares the manifest
against what it can scan and asks once (default answer: **no**) before adding
anything.

### Auto-update

The app checks the GitHub release feed ~2.5 s after launch. When a newer
version exists it shows a dialog with the release notes and size; confirming
downloads the package in the background (with progress and cancel), then
replaces itself and relaunches.

Two details worth knowing:

- **No `xattr -cr` needed.** Only files downloaded *by a browser* carry the
  `com.apple.quarantine` attribute that Gatekeeper checks. Downloads performed
  by the app itself do not, so the replaced bundle launches directly.
- **The check doesn't use the GitHub API by default.** It reads the 302 that
  `…/releases/latest` redirects to, then builds the asset URL from the release
  naming convention — neither counts against the 60/h unauthenticated API
  quota. The API is only touched when the web path can't find the asset.
  Before v1.6 the check went straight to the API, so exhausting the quota
  (which happened during development) left the upgrade channel dead.
- **Results are cached for 24 h.** Startup checks are silent on failure; only
  the manual *Help → Check for updates…* reports the reason.

### Memory inference checks

Before synthesis / bitstream generation, the tool scans for three classes of
RAM/ROM inference problems. All are **read-only** — they only print to the log:

| Check | Symptom | Typical cause |
|---|---|---|
| Reset-clear loop | BRAM inference **fails**, thousands of flip-flops appear | `if (rst) for (...) mem[i] <= 0;` — storage has no reset, so it expands to FFs. Deleting it cut a 20k-LC design from 25237 FF / 47 MB netlist to 6817 FF / 18 MB |
| Parameterized `$readmemh` | ROM init **lost**, contents read back as zero | Yosys evaluates `if (INIT_FILE != "") $readmemh(...)` before hierarchy parameter override, so the whole statement is folded away; a preceding `for` zero-loop also overrides loaded data |
| Combinational async read | Data **one cycle late / stale** | `assign d = mem[ptr];` is inferred as BRAM by Vivado (BRAM has no async read, so a register is inserted). Yosys keeps it as LUTRAM |

The first two are handled automatically (with backup) after confirmation; the
third is report-only, since async read is a legitimate design choice.

### Build & verify
- Simulation (Icarus Verilog, auto VCD)
- Waveform (GTKWave)
- Synthesis (Yosys)
- Bitstream (nextpnr + Project X-Ray)
- Programming (openFPGALoader)
- Resource / timing report
- Serial terminal

### Other
- Chinese / English UI
- CLI (`compat.cli`)
- Toolchain auto-detection on startup

---

## How it works

```
Verilog + XDC
    |
    v
  Yosys synthesis  --> netlist (.json)
    |
    v
  nextpnr place & route --> FASM
    |
    v
  prjxray fasm2frames --> configuration frames
    |
    v
  xc7frames2bit --> .bit
    |
    v
  openFPGALoader --> board
```

The Vivado compatibility layer does three things:

1. Parse `.xci` (Vivado IP config) and extract BRAM parameters
2. Generate equivalent plain-Verilog modules (usable in both Vivado and the open toolchain)
3. Generate `.xpr` files that Vivado can open directly

---

## Compared with Vivado

Data from a real project (lab10 pipelined CPU):

### Speed

| Operation | Vivado 2020.2 | This project |
|---|---|---|
| Synthesis (small design) | 2-5 min | 5-10 s |
| Synthesis (pipelined CPU) | ~5 min | ~1 min |
| Place & route | 5-10 min | 2-4 min |
| App startup | 30 s+ | ~2 s |

**Why faster**: the open toolchain performs fewer optimizations. The cost is shown below.

### Resource & quality

| Resource | Vivado | This project | Delta |
|---|---|---|---|
| LUT | 1208 | 2069 | +71% |
| Flip-flops | 594 | 597 | +0.5% |
| BRAM36 | 16 | 16 | same |
| DSP48 | 0 | 0 | same |

Timing (25 MHz constraint):

| | Vivado | This project |
|---|---|---|
| Result | WNS 3.788ns (PASS) | 33.2MHz (PASS) |
| Margin | ~15% | ~33% |

**Conclusion**: FF and BRAM counts match (logic structure is correct), but LUT usage is 71% higher. Fine for coursework and small designs; be cautious for resource-tight or high-speed designs.

### Where the open toolchain is *better* than Vivado

Real case (2026-12-08, a ~20k-LC RISC-V/VGA project): the **same RTL** downloads
firmware correctly with Yosys + nextpnr, but the Vivado bitstream returns a wrong
byte (`0x00` instead of `0x2E`) at upload offset 256.

Root cause: Vivado inferred the FIFO's combinational async read as `RAMB18`.
BRAM has no async read, so the synthesizer inserted a register and downstream
logic sampled the *previous* value. Vivado's own RAM report confirms it
(`RAMB18 = 2` for a 512×8 FIFO). The tool now flags this pattern before you
synthesize, and Yosys leaves such arrays as LUTRAM — so the open toolchain is
unaffected.

### Compatibility

The exported `.xpr` has been successfully opened, synthesized and bitstream-generated by Vivado 2020.2.

---

## Limitations

1. **Only Nexys A7-100T** verified.
2. **No VHDL** (needs GHDL plugin).
3. **Automatic IP replacement covers RAM/ROM, `clk_wiz`, and `fifo_generator` only.** AXI, DDR, PCIe, and other complex IPs cannot be replaced. `clk_wiz` uses a counter for integer division and an `MMCME2_BASE` primitive otherwise (no phase/duty-cycle support). FIFO replacement omits `almost_full` / `prog_full` / `wr_ack` flags.
4. **~70% more LUTs** than Vivado.
5. **High-speed designs untested** (up to ~100 MHz only).
6. **Limited multi-clock constraint support**.
7. **Vivado compatibility tested on 2020.2 only**.
8. **macOS requires manual quarantine removal** (not notarized).

---

## Roadmap

1. More boards (Arty A7, Basys 3, ...)
2. Better Vivado compatibility (more versions, more IP types)
3. Multi-clock constraints (`create_generated_clock`, `set_clock_groups`)
4. Critical path visualization
5. RTL schematic (Yosys + Graphviz)
6. VHDL support (GHDL)
7. Smaller bundle (currently ~585 MB compressed, mostly toolchain)

---

## Install

### Requirements
- macOS (Apple Silicon or Intel)
- Nexys A7-100T board (optional)

### Steps

1. Download `FPGA_Compat_macOS_v1.3.tar.gz` (~585 MB)
2. Extract, get `FPGA Compat.app`
3. Move to `/Applications`
4. Open Terminal:

```bash
sudo xattr -cr "/Applications/FPGA Compat.app"
```

5. Double-click to run.

> Step 4 is needed because macOS Gatekeeper blocks unnotarized apps. The app is not corrupted.

---

## Usage

### New project

```
Project -> New Project -> choose a directory
```

Structure:
```
<project>/
|-- <name>.xpr      Vivado project file
|-- rtl/            Verilog sources
|-- constrs/        Constraints (.xdc)
`-- tb/             Testbenches
```

### Open existing project

```
Project -> Open Project -> choose .xpr
```

### Build & program

1. Write code
2. Simulate: `Implementation -> Simulate`
3. Waveform: `Implementation -> Waveform Viewer`
4. Synthesize: `Implementation -> Synthesize`
5. Bitstream: `Implementation -> Generate Bitstream`
6. Program: `Implementation -> Program`

### Shortcuts

| Key | Action |
|---|---|
| Ctrl+N | New project |
| Ctrl+O | Open project |
| Ctrl+Shift+N | New file |
| Ctrl+Shift+O | Open file |
| Ctrl+S | Save |
| F1 | Help |
| F5 | Simulate |
| F6 | Check syntax |
| Ctrl+F7 | Synthesize |
| Ctrl+B | Generate bitstream |
| F7 | Build |
| F8 | Program |

---

## Command line

```bash
python3 -m compat.cli scan <project>          # scan IPs
python3 -m compat.cli detect                  # detect board
python3 -m compat.cli flash <bit>             # program
python3 -m compat.cli build <project> --top <module>  # full build
python3 -m compat.cli gen <xci> -o ram.v      # generate one IP
python3 -m compat.cli coe imem.coe -o imem.hex --pad-to 16384
```

---

## Dependencies

- [Yosys](https://github.com/YosysHQ/yosys) — synthesis
- [nextpnr](https://github.com/openXC7/nextpnr) — place & route (openXC7 Xilinx backend)
- [Project X-Ray](https://github.com/f4pga/prjxray) — Xilinx 7-series bitstream format
- [openFPGALoader](https://github.com/trabucayre/openFPGALoader) — programming
- [Icarus Verilog](https://github.com/steveicarus/iverilog) — simulation
- [GTKWave](https://github.com/gtkwave/gtkwave) — waveform viewer

This project focuses on integration and packaging. All core algorithms come from these projects.

---

## License

MIT
