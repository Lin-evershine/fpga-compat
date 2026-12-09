# FPGA Compat

在 macOS 上使用开源工具链开发 FPGA 的图形化工具，兼容 Nexys A7-100T，支持与 Vivado 工程互转。

---

## 这是什么

一个把 Yosys、nextpnr、Project X-Ray 等开源 FPGA 工具串联起来的 GUI，主要目的是解决两个问题：

1. macOS 上没有可用的 Vivado，开源工具链全是命令行，上手成本高
2. 已有的 Vivado 工程难以迁移到开源工具链（IP 核不兼容）

目前**仅验证了 Nexys A7-100T**（xc7a100tcsg324-1）。其他 Xilinx 7 系列板子理论上可以通过改配置使用，但未测试。

---

## 功能

### 编辑
- Verilog 语法高亮、行号、自动缩进
- 语法检查（保存时/停止输入 600ms 后自动触发，错误行红色波浪线，悬停显示错误）
- 符号索引（按模块分组，显示位宽、数组、来源文件，双击跳转）
- 自动补全（Verilog 关键字 + 工程内模块名/信号名）
- 多标签页

### 工程管理
- 新建/打开工程
- 加入/移除文件
- 设置顶层模块
- 打开 Vivado 的 `.xpr` 文件
- 导出 Vivado 兼容的 `.xpr`

### IP 配置

分两件事：

**新建 IP**（图形化生成纯 Verilog）：
- BRAM（单口、简单双口、真双口、ROM）
- FIFO（同步、异步）
- 时钟分频
- 按键防抖
- 时钟使能信号

**替换已有 Vivado IP**（右键 `.xci` → 生成等价 `.v`，或在综合/生成 bit 前自动检查）：

| Vivado IP | 支持 | 说明 |
|---|---|---|
| `blk_mem_gen`（RAM/ROM） | ✅ 完整 | `.coe` / `.mif` 自动转 `.hex` |
| `clk_wiz`（时钟向导） | ✅ 频率准确 | 整数分频 → 计数器；非整数 → `MMCME2_BASE` 原语。**不支持相位/占空比设置** |
| `fifo_generator`（FIFO） | ✅ 核心功能 | 同步/异步（格雷码跨时钟域）、FWFT。**缺 `almost_full` / `prog_full` / `wr_ack` 等标志** |
| 其他（AXI/DDR/PCIe...） | ❌ | 不支持 |

**自动替换**：点「综合」或「生成 bit」时，如果发现有可替换但还没生成 `.v` 的 IP，
会弹窗提示，可选择「停止」或「一键替换全部」。

### 导出给 Vivado

**导出**（工程 → 导出 `.xpr`）会生成给 Vivado 的 zip。规则很简单，而且是刻意的：

> 导出包里只有 **IP 核（`.xci`）**，**不带生成的等价模块**——不管那个生成的
> `.v` 现在还留不在工程里。

因为 Vivado 会从 `.xci` 重新生成 IP 输出；把我们生成的 `.v` 一起放进去，
会和它自己的输出撞名。

实现方式：每次替换 IP 都会记到 `<工程>/.fpga-compat/replacements.json`
（谁被替换成谁、原文件备份在哪）。导出时按记录回放——删生成物、保 IP 核。
生成物首行标记没了（说明用户改过）就**保留并告警**，不删。

早于这套记录的工程会退回旧的 `*.xci` → `*.v` 推断，并在日志里说明。

### 工程文件清单

导出不再靠猜「哪些文件属于这个工程」，而是有一份显式清单：

    <工程>/.fpga-compat/project.json

记录 `sources`、`tb`、`constrs`、`ips` 四类相对路径，并且是**导出 zip 与
`.xpr` 的唯一真源**——不在清单里的文件不会进包。

清单由所有写入口共同维护，所以不会过期：

| 操作 | 维护方 |
|---|---|
| GUI：新建 / 加入 / 移除文件 | `gui/main.py` |
| 命令行：`python3 -m compat.cli files add/remove/sync <目录>` | `compat/cli.py` |
| 替换 IP 核 | `_gen_ip_verilog` |

如果你绕过工具直接往 `rtl/` 里丢文件，导出前会对照磁盘问一次要不要加入
（默认按钮是**否**）。

### 自动更新

应用启动约 2.5 秒后检查 GitHub Release。发现新版本时弹窗显示更新说明和
下载大小，确认后在后台下载（带进度条、可取消），完成后自动替换并重启。

两个值得说明的点：

- **不需要 `xattr -cr`**。只有**浏览器下载**的文件才带 `com.apple.quarantine`
  属性、才会被 Gatekeeper 拦截；程序自己下载的文件不带，所以替换后可直接启动。
- **默认不碰 GitHub API**。检查读的是 `…/releases/latest` 的 302 跳转地址，
  再按 Release 的附件命名规则拼下载链接——两者都不计入未认证 API 的
  60 次/小时配额。只有在网页路径找不到附件时才退到 API。
  v1.6 之前直接查 API，配额一旦耗尽（开发时就发生过）升级通道就彻底失效。
- **检查结果缓存 24 小时**。启动时自动检查失败静默处理，只有手动
  「帮助 → 检查更新…」才会说明原因。

### 存储器推断检查

综合 / 生成 bit 之前，工具会扫描三类 RAM/ROM 推断问题。全部**只读**——只在日志里提示：

| 检查 | 症状 | 常见原因 |
|---|---|---|
| 复位清零长循环 | BRAM **推不出来**，触发器数量暴涨 | `if (rst) for (...) mem[i] <= 0;` —— 存储单元没有复位端，只能展开成触发器。实测删掉后：25237 FF / 47 MB 网表 → 6817 FF / 18 MB |
| 参数化 `$readmemh` | ROM 初值**丢失**，读出来全零 | Yosys 在层次化参数覆盖之前就求值 `if (INIT_FILE != "") $readmemh(...)`，整句被折叠掉；另外前置的 `for` 零初始化也会盖掉读入的数据 |
| 组合异步读 | 数据**晚一拍 / 读到旧值** | `assign d = mem[ptr];` 被 Vivado 推断成 BRAM（BRAM 只有同步读，会插一级寄存器）。Yosys 保持 LUTRAM |

前两类在用户确认后自动修复（带备份）；第三类只报告，因为异步读本身是合法设计选择。

### 构建与验证
- 仿真（Icarus Verilog，自动生成 VCD）
- 波形查看（调用 GTKWave）
- 综合（Yosys）
- 生成 bitstream（nextpnr + Project X-Ray）
- 烧录（openFPGALoader）
- 资源/时序报告

### 其他
- 中英文界面切换
- 命令行工具（`compat.cli`）
- 启动时自动检测工具链

---

## 原理

整体链路：

```
Verilog + XDC
    │
    ▼
  Yosys 综合  ──────────►  网表 (.json)
    │
    ▼
  nextpnr 布局布线  ────►  FASM
    │
    ▼
  prjxray fasm2frames  ─►  配置帧
    │
    ▼
  xc7frames2bit  ──────►  .bit
    │
    ▼
  openFPGALoader  ─────►  开发板
```

Vivado 兼容层做三件事：

1. **解析 `.xci`**（Vivado IP 配置文件），提取 BRAM 的位宽/深度/读延迟等参数
2. **生成纯 Verilog 模块**替代 Vivado IP（Vivado 和开源工具链都能综合）
3. **生成 `.xpr`**（Vivado 工程文件），让工程能被 Vivado 直接打开

---

## 与 Vivado 的对比

以下数据来自实际测试（lab10 流水线 CPU 工程）：

### 速度

| 操作 | Vivado 2020.2 | 本项目 |
|---|---|---|
| 综合（小型设计） | 2-5 分钟 | 5-10 秒 |
| 综合（流水线 CPU） | 约 5 分钟 | 约 1 分钟 |
| 布局布线 | 5-10 分钟 | 2-4 分钟 |
| 应用启动 | 30 秒+ | 约 2 秒 |

**快的原因**：开源工具链的优化程度比 Vivado 低。代价见下一节。

### 资源与质量

以 lab10 流水线 CPU 为例（xc7a100t）：

| 资源 | Vivado 2020.2 | 本项目（nextpnr） | 差异 |
|---|---|---|---|
| LUT | 1208 | 2069 | +71% |
| 触发器 | 594 | 597 | +0.5% |
| BRAM36 | 16 | 16 | 一致 |
| DSP48 | 0 | 0 | 一致 |
| CARRY4 | — | 72 | — |
| BUFG | — | 4 | — |

时序（clk25 约束 25MHz）：

| 指标 | Vivado | 本项目 |
|---|---|---|
| 时序结果 | WNS 3.788ns（PASS） | 33.2MHz（PASS） |
| 余量 | 约 15% | 约 33% |

**结论**：触发器和 BRAM 完全一致（说明逻辑结构正确），LUT 多 71%；时序都能通过，但开源工具链的余量估算可能不如 Vivado 准确。对课程实验和中小设计够用，对资源紧张或高速设计需要谨慎。

### 开源链比 Vivado 好的地方

真实案例（2026-12-08，约 2 万 LC 的 RISC-V/VGA 工程）：**同一套 RTL**，用
Yosys + nextpnr 出的 bit 下载固件一切正常，而 Vivado 出的 bit 在上传第 256
字节时返回了错误的 `0x00`（应为 `0x2E`）。

根因：Vivado 把 FIFO 的组合异步读推断成了 `RAMB18`。BRAM 只有同步读，综合器
插了一级寄存器，下游采到的是**上一拍的旧值**。Vivado 自己的资源报告可以佐证
（512×8 的 FIFO 用了 `RAMB18 = 2`）。工具现在会在综合前提示这类写法；而 Yosys
把它们保持为 LUTRAM，所以开源链不受影响。

### 兼容性

`.xpr` 工程已被 Vivado 2020.2 成功打开、综合、生成 bitstream（需修正 xdc 的 `UsedIn` 属性，本项目已处理）。

---

## 限制

客观列出目前已知的问题：

1. **只支持 Nexys A7-100T**。其他板子需要修改 `device`/`part`/`board` 配置，且未验证。
2. **不支持 VHDL**。Yosys 需要 GHDL 插件，未集成。
3. **已有 IP 的自动替换只覆盖 RAM/ROM、`clk_wiz`、`fifo_generator`**。AXI、DDR、PCIe 等复杂 IP 无法替换。`clk_wiz` 的整数分频用计数器实现，非整数用 MMCM 原语（不支持相位/占空比配置）；FIFO 替换缺少 `almost_full` / `prog_full` / `wr_ack` 等标志。
4. **资源占用比 Vivado 高约 70%**（LUT），时序余量更小。
5. **高速设计未验证**。目前最高只测过 100MHz 左右的时钟。
6. **多时钟域约束支持有限**。XDC 只处理基本的引脚约束和时钟定义。
7. **Vivado 兼容性只验证了 2020.2 一个版本**。其他版本未测试。
8. **macOS 上需要手动移除 quarantine 属性**（因为未做 Apple 公证）。

---

## 后续计划

优先级从高到低：

1. **支持更多开发板**（Arty A7、Basys 3 等，需要整理每个板子的约束和 prjxray 数据库）
2. **完善 Vivado 兼容性**（测试更多 Vivado 版本，支持更多 IP 类型）
3. **多时钟域约束**（支持 `create_generated_clock`、`set_clock_groups` 等）
4. **关键路径可视化**
5. **RTL 电路图**（用 Yosys + Graphviz）
6. **VHDL 支持**（集成 GHDL）
7. **打包体积优化**（当前压缩后约 585MB，主要是工具链）

---

## 安装

### 要求
- macOS（Apple Silicon 或 Intel）
- Nexys A7-100T 开发板（可选，只是不烧录的话不需要）

### 步骤

1. 下载 `FPGA_Compat_macOS_v1.3.tar.gz`（约 585MB）
2. 解压，得到 `FPGA Compat.app`
3. 拖到「应用程序」文件夹
4. 打开终端，执行：

```bash
sudo xattr -cr "/Applications/FPGA Compat.app"
```

5. 输入密码，然后双击运行

> 第 4 步是 macOS 的 Gatekeeper 检查（应用未公证）。不是应用真的损坏。

### 首次启动

应用会自动检测工具链。所有工具已打包在 App 内，正常情况应该全部就绪。

---

## 使用

### 新建工程

```
工程 → 新建工程 → 选择目录
```

生成结构：
```
<工程目录>/
├── <工程名>.xpr      Vivado 工程文件
├── rtl/              Verilog 源码
├── constrs/          约束文件（.xdc）
└── tb/               testbench
```

### 打开已有工程

```
工程 → 打开工程 → 选择 .xpr 文件
```

### 编译和烧录

1. 写代码（双击工程树文件）
2. 仿真：`实现 → 仿真`（需要 `tb/` 目录里有 testbench）
3. 看波形：`实现 → 波形查看器`
4. 综合：`实现 → 综合`
5. 生成 bit：`实现 → 生成 bit`
6. 烧录：`实现 → 烧录`，选择 `.bit` 文件

### 快捷键

| 快捷键 | 功能 |
|---|---|
| Ctrl+N | 新建工程 |
| Ctrl+O | 打开工程 |
| Ctrl+Shift+N | 新建文件 |
| Ctrl+Shift+O | 打开文件 |
| Ctrl+S | 保存 |
| F1 | 使用说明 |
| F5 | 仿真 |
| F6 | 检查语法 |
| Ctrl+F7 | 综合 |
| Ctrl+B | 生成 bit |
| F7 | 构建 |
| F8 | 烧录 |

---

## 命令行

GUI 之外提供命令行工具：

```bash
# 扫描工程里的 IP
python3 -m compat.cli scan <工程目录>

# 探测开发板
python3 -m compat.cli detect

# 烧录
python3 -m compat.cli flash <bit 文件>

# 完整构建
python3 -m compat.cli build <工程目录> --top <顶层模块>

# 单个 IP 生成
python3 -m compat.cli gen <xci 文件> -o ram.v

# .coe 转 .hex
python3 -m compat.cli coe imem.coe -o imem.hex --pad-to 16384
```

---

## 依赖的开源项目

- [Yosys](https://github.com/YosysHQ/yosys) — 综合
- [nextpnr](https://github.com/openXC7/nextpnr) — 布局布线（openXC7 的 Xilinx 后端）
- [Project X-Ray](https://github.com/f4pga/prjxray) — Xilinx 7 系列 bitstream 格式
- [openFPGALoader](https://github.com/trabucayre/openFPGALoader) — 烧录
- [Icarus Verilog](https://github.com/steveicarus/iverilog) — 仿真
- [GTKWave](https://github.com/gtkwave/gtkwave) — 波形查看

本项目的工作是整合和封装，核心算法都是这些项目提供的。

---

## 许可证

MIT

---

## 致谢

感谢开源 FPGA 工具链的所有贡献者。没有这些项目，这个工具不可能存在。
