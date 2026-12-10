# 设计文档：IP 替代文件与 Vivado 原文件分离（`_compat` 方案）

> **实施状态（2026-12-10 18:36）**：第 1～5 步已实现并通过离线验证，第 6 步（文档收口）已完成。
> 待 Vivado 实测的假设见第六节。实现细节与验证结果见 `KNOWN_ISSUES.md` 的 KI-6 / KI-7。

> 2026-12-10 17:31 起草 · 18:36 更新为已实施
> 起因：lab12 在 fpga-compat 里点「生成bit」报 `Re-definition of module clk_wiz_25MHZ`。
> 追查过程中发现这不是单点 bug，而是**一整类问题的共同根**。本文把所有已知项整理在一起，
> 给出统一方案，供你决策。

---

## 一、问题清单（现状）

### KI-5：源列表按路径去重，同名模块两份都进 Yosys（🟢 已修）

| 项 | 内容 |
|---|---|
| 现象 | GUI 生成 bit 报 `ERROR: Re-definition of module clk_wiz_25MHZ` |
| 根因 | lab12 有双 IP 目录：`ip/clk_wiz_25MHZ/` 和 `lab12.srcs/ip/clk_wiz_25MHZ/`，两份 `clk_wiz_25MHZ.v` 内容相同（md5 `8e5815…`） |
| 位置 | `gui/main.py:879 _project_sources()`，去重键是 `f.resolve()`（路径） |
| 已修 | 新增 `_module_name_of()`，按 **module 名** 去重；验证 `22→21`，`hierarchy -check` 通过 |
| 遗留 | **只治了症状**。两份同名文件为什么同时存在、该留哪份，没有回答 |

### KI-1：替换 IP 实现文件，导出与 Vivado 不等价（🔴 未修）

| 项 | 内容 |
|---|---|
| 现象 | 导出包里 `clk_wiz_25MHZ.v` 从 3995 字节 Vivado 原版变成 801 字节寄存器分频器；`clk_wiz_25MHZ_clk_wiz.v`（真实 MMCM）还在，但没人例化 |
| 影响 | ① MMCM 不参与设计；② `locked` 恒为 1（假信号）；③ 时钟走普通布线；④ 导出工程与 Vivado 原工程**行为不等价** |
| 位置 | `compat/replacements.py` 的替换流程 + `compat/ip_templates.py:294 gen_clk_wiz` / `:308 gen_clk_wiz_multi` |
| 现状 | 原版靠 `.orig` 备份救；规则在 12-09 当天翻转过三次，语义至今没理清 |

### KI-2：v1.6 删掉 `clk_wiz_25MHZ.v` 且不还原（🔴 未修）

| 项 | 内容 |
|---|---|
| 现象 | 导出包只有 `.xci`，缺配套 IP 输出 `.v` → **Vivado 打不开工程** |
| 与 KI-1 的关系 | 同一问题的两面：**“替换/删除”与“还原”这套配对逻辑没理清** |
| 位置 | `compat/replacements.py:265 revert_in()` / `:182 _backup_original()` / `:308 _restore_backup()` |

### KI-3：ignore 规则中含斜杠的模式是死规则（🟡 未修）

`*.srcs/.../synth` 这类模式用 `fnmatch` 匹配真实路径时一条都匹配不上。与本次问题无关，但同属清单/导出链路。

### KI-4：工程清单为空时退化为整工程复制（🟡 未修）

`.xpr` 登记为空或源文件全在工程外时，导出回退成 `copytree`，把 `tools/`、`sw/` 也打进去。

---

## 二、共同根因

**KI-1、KI-2、KI-5 是同一个设计缺陷的三种表现：**

> **“Vivado 原文件”和“开源链替代品”挤在同一个文件名上。**

因为挤在一个名字上，所以：
- 替换 = 覆盖 → 原版内容只能靠 `.orig` 备份找回（KI-1、KI-2 的还原逻辑因此变得 fragile）
- 双目录时 = 两份同名 → 重定义（KI-5）
- 导出时必须“记得还原” → 规则复杂、易错、翻转三次

**只要把两者拆成不同文件名，这三个问题同时消失。**

---

## 三、方案：`<原名>_compat.v`

### 3.1 文件布局（工作状态）

```
lab12.srcs/ip/clk_wiz_25MHZ/
├── clk_wiz_25MHZ.xci            ← Vivado IP 定义，保留
├── clk_wiz_25MHZ.v              ← Vivado 原版（3995 字节），保留不动
├── clk_wiz_25MHZ_clk_wiz.v      ← 真实 MMCM，保留不动
└── clk_wiz_25MHZ_compat.v       ← 新增：开源链替代品（801 字节）
                                   module 名仍叫 clk_wiz_25MHZ
```

### 3.2 xpr 条目（工作状态）

| 条目 | 工作状态（开源链用） | 导出状态（Vivado 用） |
|---|---|---|
| `clk_wiz_25MHZ.xci` | **移出** | 登记 |
| `clk_wiz_25MHZ.v` | **移出** | 登记 |
| `clk_wiz_25MHZ_clk_wiz.v` | **移出** | 登记 |
| `clk_wiz_25MHZ_compat.v` | **登记** | 移除 |

**关键：同一时刻只有一份定义进 sources，所以不冲突。**
**module 名不变 → 顶层 `lab12_top.v` 的 `.clk_wiz_25MHZ u_clk_wiz(...)` 一个字都不用改。**

### 3.3 清单（manifest）记录

`replacements.json` 里每条从「生成的覆盖了原来的」改成**显式配对**：

```json
{
  "type": "ip_compat",
  "name": "clk_wiz_25MHZ",
  "compat": "lab12.srcs/ip/clk_wiz_25MHZ/clk_wiz_25MHZ_compat.v",
  "originals": [
    "lab12.srcs/ip/clk_wiz_25MHZ/clk_wiz_25MHZ.xci",
    "lab12.srcs/ip/clk_wiz_25MHZ/clk_wiz_25MHZ.v",
    "lab12.srcs/ip/clk_wiz_25MHZ/clk_wiz_25MHZ_clk_wiz.v"
  ],
  "xpr_swapped": true
}
```

**“哪些 original 被临时移出了 xpr”是可还原的**——这是现在缺的信息。

### 3.4 导出时还原

导出打包流程：
1. 读 manifest
2. 把 `originals` 里的 `.xci` / `.v` 的 **xpr 条目加回去**
3. 把 `_compat.v` 的 xpr 条目去掉
4. 打包时**不包含** `_compat.v`

**导出包 = 干净的 Vivado 工程，与用户原始工程等价。**

---

## 四、实施清单（按依赖顺序）

| # | 位置 | 改动 | 难度 |
|---|---|---|---|
| 1 | `compat/ip_templates.py:294,308` | `gen_clk_wiz()` / `gen_clk_wiz_multi()` 输出文件名 → `<name>_compat.v`；**module 名保持原名** | 小 |
| 2 | `compat/replacements.py:211 record()` | 记录 `compat` + `originals` + `xpr_swapped` 三元组，不再覆盖原文件 | 中 |
| 3 | `compat/xpr.py` | 生成/改写 `.xpr` 时按 manifest 做条目替换 | 中 |
| 4 | `compat/replacements.py:265 revert_in()` | 导出时按 manifest 还原 xpr 条目 + 剔除 `_compat.v` | 中 |
| 5 | `gui/main.py:879 _project_sources()` | 开源链源列表：`_compat.v` 优先，排除同名的原版 | 小（已有去重可复用） |
| 6 | `KNOWN_ISSUES.md` | KI-1、KI-2、KI-5 收口为「由本方案解决」 | 小 |

**工作量估计：半天到一天。** 风险点是第 3、4 步——xpr 条目操作要保证幂等，重复导出不能越改越乱。

---

## 四.5、技术调查结果（2026-12-10 实测）

### A. 支持的 IP 与伴生文件

fpga-compat 当前会替换的 IP（`compat/ip_templates.py`）：

| 函数 | IP | Vivado 的伴生文件 |
|---|---|---|
| `gen_clk_wiz` / `gen_clk_wiz_multi` | clk_wiz | **11 个**（见下） |
| `gen_fifo` / `gen_fifo_generator` | fifo_generator | `<n>.v`、`_stub.v`、`.veo`、`.dcp`、`.xml` |
| `gen_clock_divider` / `gen_debounce` / `gen_clock_enable` | 不是 Vivado IP，纯替代品 | 无 |

**以 `clk_wiz_25MHZ` 为例，实测目录下 21 个文件，但 xpr 只登记 1 个（`.xci`）**：

```
clk_wiz_25MHZ.xci          ← 唯一在 xpr 里的
clk_wiz_25MHZ.v            ← 顶层包装（不在 xpr）
clk_wiz_25MHZ_clk_wiz.v    ← 真正的 MMCM 实现（不在 xpr）
clk_wiz_25MHZ_stub.v / .vhdl
clk_wiz_25MHZ.veo          ← 例化模板
clk_wiz_25MHZ.dcp          ← 综合网表
clk_wiz_25MHZ.xdc / _ooc.xdc / _board.xdc
clk_wiz_25MHZ.xml
clk_wiz_25MHZ_sim_netlist.v / .vhdl
mmcm_pll_drp_func_*.vh     ← 7 个
```

**规则（写进代码注释）**：IP 的伴生文件**不能靠 `.xci` 改名推断**，必须按 「`<xci 同名>.*` 全匹配」+「同目录下所有文件」处理。

**当前 lab12 实际情况**：三份 `.xci`（`lab12.srcs/ip/`、根 `ip/`、还有嵌套的 `lab12/lab12.srcs/ip/`），
其中**两份都在 xpr 里登记了**——这就是 KI-5 的直接来源。

### B. hex / coe：采用「构建记录 + 兜底扫描」（用户方案，已实测验证）

**事实**：
- **hex/coe 一个都不在 xpr 里**（`grep '\.hex' lab12.xpr` 为空），工程里 8 个 hex 全在 `sw/`
- 引用点共 **4 处**：
  ```
  rtl/font_rom.v:20      $readmemh(FONT_FILE, mem)     FONT_FILE = "font.hex"
  rtl/imem_bram.v:30     $readmemh(INIT_FILE, mem)
  rtl/unified_mem.v:35   $readmemh(INIT_FILE, mem)
  rtl/unified_ram.v:24   $readmemh(INIT_FILE, mem)
  ```
- **但只有 `unified_ram` 真被例化**（`lab11_core_v4.v:510`）。`imem_bram`/`unified_mem` 是旧版本，
  静态扫描会扫到 3 个 `INIT_FILE`，实际只用 1 个 → **这正是「构建记录」比静态扫描可靠的理由**

**路径解析规则（实测确认）**：`$readmemh` 的路径**相对「声明该 parameter 的 .v 文件所在目录」**，
不是工程根，也不是 CWD：

| 引用 | 声明位置 | 实测解析 |
|---|---|---|
| `"../sw/v4_image.hex"` | `top/lab12_top.v:35` | `top/../sw/` = `sw/v4_image.hex` ✓（66687 字节） |
| `"font.hex"` | `rtl/font_rom.v:11` | `rtl/font.hex` ✓（16384 字节） |

从工程根解析 `../sw/` 会跑到工程外（`~/sw/`，不存在）——**所以基准必须是声明文件所在目录**。

#### 方案

**第一期：构建时记录**

构建（GUI 出 bit / 命令行）时，扫 RTL 找 `$readmemh/$readmemb` 的第一个实参，
回溯它作为 `parameter` 的声明位置与默认值，按上述规则解析路径，写入
`.fpga-compat/hex_uses.json`：

```json
{
  "build_time": "2026-12-10T18:00:00",
  "uses": [
    {"ref_file": "top/lab12_top.v", "param": "INIT_FILE",
     "value": "../sw/v4_image.hex", "resolved": "sw/v4_image.hex", "exists": true},
    {"ref_file": "rtl/font_rom.v", "param": "FONT_FILE",
     "value": "font.hex", "resolved": "rtl/font.hex", "exists": true}
  ]
}
```

**注意**：`hex_uses.json` 必须**保留在导出包外**（`.fpga-compat/` 本来就被排除），
它只是本地的构建旁证，不进包。

**第二期：导出时的处理**

```
导出流程（在还原 IP 之后）：
1. 读 .fpga-compat/hex_uses.json
   - 存在 → 直接用里面 exists=true 的 resolved 列表
   - 不存在 → 兜底：扫工程内所有 .v/.sv 的 $readmemh 引用，按同样规则解析
2. 把解析到的 hex/coe 复制进导出包，保持相对工程根的目录结构
   （sw/v4_image.hex → 包内 sw/v4_image.hex）
3. 某个引用解析不到文件（exists=false）
   → 警告并列出，不阻断导出（允许用户在 Vivado 里手动补）
```

**为什么不进替换清单**：hex 不是「被本地化替换过的东西」，它只是「xpr 没登记但必须带上的数据文件」。
放进清单会让清单膨胀且语义混乱。**清单只保留 IP 替换这一类。**

#### 这个方案的已知边界

| 情况 | 行为 |
|---|---|
| 用户改了 `INIT_FILE` 但没重新构建就导出 | 构建记录是旧的 → 可能漏/错。**可在记录里存 RTL 的 mtime/hash，导出时对不上就重新扫** |
| `parameter` 在子模块声明、顶层 override | 静态回溯只能拿默认值；**构建记录拿的是实际生效值（更准）** |
| hex 文件名出现在注释里 | 扫到会误判 → 过滤注释行 |
| `$readmemh` 用了拼接表达式（`{DIR, "/a.hex"}`） | 静态扫不了 → 记录为未解析并警告 |

## 五、验证方法（必须全过才算完成）

| 验证 | 方法 | 通过标准 |
|---|---|---|
| A. 开源链能出 bit | GUI 点「生成bit」 | 无重定义；`lab12_top.bit` 生成 |
| B. 上板功能对 | 烧板 | 串口有 banner，shell 可用 |
| C. 导出等价 | 导出后 `diff` 原工程 | `.xpr` 条目与原始一致；不含 `_compat.v`；`.xci` + `.v` + `_clk_wiz.v` 三者俱在 |
| D. 幂等 | 连续导出两次 | 两次导出包内容相同 |
| E. 不侵入用户 RTL | `git diff` / 目录 diff | `rtl/`、`top/`、`sw/` 零改动 |

**C 和 E 是这条方案的核心价值**——现在的实现两条都做不到。

---

## 六、我不确定的地方（需要你判断）

1. **Vivado 会不会自动读目录下的 `_compat.v`？**
   我判断不会（Vivado 只读 `.xpr` 登记的 sources），但**没有 Vivado 无法实测**。如果会，方案要改成把 `_compat.v` 放到 `.xpr` 扫描范围外（比如 `.fpga-compat/ip_compat/`）。
   —— 已实现为「与 .xci 同目录」，未实测。

2. **`.xci` 移出 xpr 后，Vivado 打开会怎样？**
   最坏情况是 IP 变成“未解析”。导出时会还原，所以只影响工作状态。但**工作状态要能正常出 bit**（开源链不care .xci）。

3. **是否所有 IP 都走这套？还是只 clk_wiz？**
   建议**先只做 clk_wiz**，跑通再推广。其他 IP（fifo_generator 等）先不动。

---

## 七、和当前 lab12 状态的关系

**你刚说“能烧，但功能不对”。** 这可能是：

- **A. 这次改动引入的新问题**（KI-5 修复只动了源列表，理论上不影响设计）
- **B. 本来就存在的问题**（`clk_wiz_25MHZ.v` 用的替代品 vs MMCM，reset 极性等）

**在跑通功能之前，不建议动这套 `_compat` 方案**——它是修根，不是通路。**先让 lab12 功能对，再重构。**

如果需要，我可以先做一件事:**对比"能跑的那版 bit"和"现在这版 bit"的差异**，定位功能不对的具体位置。但需要你提供那版能跑的 bit（12-08 20:37 那版）。

---

*本文是设计稿，未改任何代码（KI-5 的修复除外，已单独验证并记录）。*
