# FPGA Compat

**一个能在 macOS 上跑的开源 FPGA 开发工具，兼容 Nexys A7-100T，界面类似 Vivado。**

不用装 Vivado，不用买 Windows 电脑，从写代码到烧板子，一个 App 全搞定。

---

## 为什么需要它

现在学数字逻辑、做 FPGA 实验，几乎都要求用 Vivado。但 Vivado：

- **只支持 Windows 和 Linux**，Mac 用户要么装虚拟机（卡），要么借电脑（麻烦）
- **安装包 20GB+**，装完占 50GB 硬盘
- **启动慢、综合慢**，一个小工程综合要几分钟
- **命令行和图形界面割裂**，想写脚本自动化很麻烦

而开源工具链（Yosys + nextpnr + prjxray）其实早就存在，但：

- **全是命令行**，学生上手门槛高
- **和 Vivado 工程不兼容**，没法直接迁移
- **缺 IP 核**，Vivado 的 BRAM/时钟模块用不了

**FPGA Compat 解决的就是这三件事**：把开源工具链包成 GUI、兼容 Vivado 工程、自动替换 IP 核。

---

## 核心链路

```
Verilog/XDC  →  Yosys 综合  →  nextpnr 布局布线  →  prjxray 出 bit  →  openFPGALoader 烧录
```

| 环节 | 工具 | 说明 |
|---|---|---|
| 综合 | **Yosys** | 开源综合器，5-10 秒出结果 |
| 布局布线 | **nextpnr-himbaechel** | openXC7 的 Xilinx 7 系列后端 |
| 生成 bitstream | **prjxray** | Project X-Ray 的 bitstream 工具 |
| 烧录 | **openFPGALoader** | 支持 Digilent JTAG |
| 仿真 | **Icarus Verilog** | 编译 + 仿真，自动生成 VCD |
| 波形 | **GTKWave** | 专业波形查看器 |

全部工具已打包进 App，**开箱即用**。

---

## 支持范围

### 开发板

| 开发板 | 状态 |
|---|---|
| **Nexys A7-100T**（xc7a100tcsg324-1） | ✅ **完全支持**（默认） |
| Arty A7-35T / A7-100T | ⚠️ 理论可用（同系列芯片，需改配置） |
| 其他 Xilinx 7 系列（Spartan-7 / Kintex-7） | ⚠️ 理论可用（需改配置和 prjxray 数据库） |
| 非 Xilinx（Altera/Lattice） | ❌ 不支持 |

**当前默认配置只针对 Nexys A7-100T。** 换板子需要改 `device`、`part`、`board` 配置（环境变量或 `config.json`）。

### 软件格式

| 格式 | 支持 |
|---|---|
| Verilog (.v / .sv) | ✅ |
| VHDL | ❌（Yosys 需要 GHDL 插件，未集成） |
| XDC 约束 | ✅ |
| Vivado .xpr 工程 | ✅ **可直接打开** |
| Vivado .xci IP | ⚠️ **自动替换成纯 Verilog 等价模块** |

---

## 特色

### 🍎 macOS 原生运行

不用虚拟机、不用装 X11、不用命令行。**双击 App 就能用**。

### ⚡ 比 Vivado 快很多

| 操作 | Vivado | FPGA Compat |
|---|---|---|
| 综合（小型设计） | 2-5 分钟 | **5-10 秒** |
| 综合（流水线 CPU） | 5-10 分钟 | **1 分钟** |
| 启动 | 30 秒+ | **2 秒** |
| 安装 | 20GB+ | **2.4GB（含全部工具）** |

**注**：快的原因是开源工具链不做激进优化，代价是资源占用比 Vivado 高约 70%（LUT），时序余量稍小。**对课程实验、中小设计完全够用。**

### 🔄 和 Vivado 双向兼容

**Vivado → FPGA Compat**：
- 直接打开 `.xpr` 工程文件
- 自动识别 rtl/、constrs/、tb/ 文件
- IP 核（.xci）自动生成等价纯 Verilog 模块

**FPGA Compat → Vivado**：
- 「导出 .xpr」生成标准 Vivado 工程
- 复制整个工程目录，Vivado 能直接打开、综合、出 bit
- **已在 Vivado 2020.2 上验证**

### 🧩 图形化 IP 配置

不用写模板代码，点几下生成：

| IP | 说明 |
|---|---|
| BRAM | 单口 / 简单双口 / 真双口 / 单口ROM / 双口ROM |
| FIFO | 同步 / 异步（跨时钟域，格雷码指针） |
| 时钟分频 | 50% 占空比，可选 BUFG |
| 按键防抖 | 两级同步 + 20 位计数器 |
| 时钟使能 | ce 脉冲（推荐代替分频时钟） |

生成的模块是**纯 Verilog**，Vivado 和开源工具链都能综合。

### 📝 智能编辑

- **语法检查**：停止打字 600ms 自动检查，错误行红色波浪线，悬停显示错误
- **符号索引**：大纲视图，按模块分组，显示位宽/数组/来源文件，双击跳转
- **自动补全**：Verilog 关键字 + 工程内模块/信号名
- **自动缩进**：回车保持缩进
- **多标签页**：同时编辑多个文件

### 🌊 仿真 + 波形

- 一键仿真，自动生成 VCD
- 用 GTKWave 看波形（专业查看器）
- 自动识别 tb/ 目录的 testbench

### 🌏 中英文切换

菜单、工具栏、弹窗、用户手册全部支持中英文。

---

## 快速开始

### 安装

1. 下载 `FPGA Compat.app`（约 2.4GB）
2. 拖到「应用程序」文件夹
3. 双击运行

**首次启动**会自动检测工具链，全部就绪即可使用。

> **⚠️ 如果提示「已损坏，无法打开」**
>
> 这是 macOS 的 Gatekeeper 拦截（应用未经过 Apple 公证，不是真的损坏）。
>
> **先把 App 拖到「应用程序」文件夹**，然后打开终端执行：
>
> ```bash
> sudo xattr -cr "/Applications/FPGA Compat.app"
> ```
>
> 输入密码后，就能正常双击运行了。

### 新建工程

```
工程 → 新建工程 → 选一个目录
```

会自动创建：
```
<工程目录>/
├── <工程名>.xpr      Vivado 工程文件
├── rtl/              Verilog 源码
├── constrs/          约束文件
└── tb/               testbench
```

### 打开已有工程

```
工程 → 打开工程 → 选 .xpr 文件
```

### 编写 + 仿真 + 综合 + 烧录

1. **写代码**：双击工程树文件，或「文件 → 打开文件」
2. **仿真**：`实现 → 仿真`（先放 testbench 到 tb/）
3. **看波形**：`实现 → 波形查看器`
4. **综合**：`实现 → 综合`
5. **生成 bit**：`实现 → 生成 bit`
6. **烧录**：`实现 → 烧录`，选 .bit 文件

---

## 快捷键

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

GUI 之外也提供命令行工具，适合脚本化：

```bash
# 扫描工程里的 IP
python3 -m compat.cli scan <工程目录>

# 探测开发板
python3 -m compat.cli detect

# 烧录（--bulk-erase 先擦 flash，较慢）
python3 -m compat.cli flash <bit 文件>

# 完整构建（综合 → 布线 → bit）
python3 -m compat.cli build <工程目录> --top <顶层模块>

# 单个 IP 生成
python3 -m compat.cli gen <xci 文件> -o ram.v

# .coe 转 .hex
python3 -m compat.cli coe imem.coe -o imem.hex --pad-to 16384
```

---

## 结构

```
fpga-compat/
├── compat/               # 核心逻辑
│   ├── xci.py            # .xci IP 解析
│   ├── bram.py           # BRAM/ROM 生成
│   ├── ip_templates.py   # FIFO/分频/防抖模板
│   ├── coe.py            # .coe → .hex
│   ├── xpr.py            # .xpr 生成（Vivado 兼容）
│   ├── project.py        # 工程配置
│   ├── tb_gen.py         # testbench 生成器
│   ├── vcd.py            # VCD 解析
│   ├── report.py         # 资源/时序报告解析
│   ├── toolcheck.py      # 工具链检测
│   └── cli.py            # 命令行
├── gui/                  # 图形界面
│   ├── main.py           # 主窗口
│   ├── editor.py         # 编辑器（语法检查/补全/行号）
│   ├── ip_dialog.py      # IP 配置对话框
│   ├── wave.py           # 波形查看器（备用）
│   ├── symbols.py        # 符号索引
│   ├── syntax.py         # 语法检查
│   └── i18n.py           # 国际化
└── dist/                 # 打包输出
```

---

## 已知限制

| 限制 | 说明 |
|---|---|
| **只支持 Nexys A7-100T** | 其他板子需要改配置 |
| **不支持 VHDL** | 需要 GHDL 插件 |
| **不支持复杂 IP** | AXI、DDR、PCIe 等无法替换 |
| **资源占用比 Vivado 高** | LUT 多约 70%，时序余量稍小 |
| **不支持高速设计** | 100MHz 以上没有验证 |
| **暂不支持多时钟域约束** | XDC 只处理基本引脚和时钟 |

---

## 技术背景

底层依赖三大开源项目：

- **[Yosys](https://github.com/YosysHQ/yosys)** —— 开源综合框架
- **[nextpnr](https://github.com/openXC7/nextpnr)** —— 开源布局布线（openXC7 的 Xilinx 后端）
- **[Project X-Ray](https://github.com/f4pga/prjxray)** —— Xilinx 7 系列 bitstream 逆向工程
- **[openFPGALoader](https://github.com/trabucayre/openFPGALoader)** —— 开源烧录工具

本项目的工作是把它们**串起来、包成 GUI、加上 Vivado 兼容层**。

---

## 许可证

MIT

---

## 致谢

- openXC7 团队（nextpnr Xilinx 后端）
- Project X-Ray 团队（bitstream 逆向）
- YosysHQ（综合框架和 oss-cad-suite）
- 以及所有开源 FPGA 工具链的贡献者
