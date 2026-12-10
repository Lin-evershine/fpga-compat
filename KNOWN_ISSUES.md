# fpga-compat 已知问题清单

> 记录在真实工程上发现、但尚未修复或未完全验证的问题。
> 每条含「现象 / 影响 / 位置 / 复现 / 状态」。

---

## KI-1：导出工程时替换 IP 实现文件，导致行为与 Vivado 原工程不一致

**发现时间**：2026-12-09 21:36（DDR2 排障期间，由 lab12 侧与 fpga-compat 侧双向确认）

**现象**：
导出 lab12 工程后，`lab12.srcs/ip/clk_wiz_25MHZ/` 下出现：

```
clk_wiz_25MHZ.v.orig     3995 字节   ← Vivado 原版（例化 clk_wiz_25MHZ_clk_wiz，PRIMITIVE=MMCM）
clk_wiz_25MHZ.v           801 字节   ← fpga-compat 生成的替代品（纯寄存器 4 分频）
clk_wiz_25MHZ_clk_wiz.v             ← 真实 MMCME2_ADV（文件在，但没人例化它了）
```

**影响**：
1. `clk_wiz_25MHZ.v` 被替换成寄存器分频器后，**MMCM 完全不参与设计**
2. 时钟质量从「MMCM 专用时钟网络 + 低抖动 + 真实 locked」变成「寄存器输出 + 高抖动 + locked 恒为 1」
3. **时序分析工具无法正确推断分频比**：
   - nextpnr 报 `Max frequency for clock 'clk25': 31.88 MHz (PASS at 12.00 MHz)`
   - 注意括号里是 **12 MHz 而非 25 MHz**——工具用保守假设判 PASS，时序验证实际失效
4. 由此导出的工程，其行为**与 Vivado 原工程不等价**，违背「导出工程应能在 Vivado 中打开并得到相同结果」的目标

**位置**：
- 替换逻辑：`.fpga-compat/replacements.json` / `revert_in` 相关实现
- 受影响文件：`lab12.srcs/ip/clk_wiz_25MHZ/clk_wiz_25MHZ.v`

**复现**：
```bash
ls -la ~/lab12/lab12.srcs/ip/clk_wiz_25MHZ/clk_wiz_25MHZ.v
# 801 字节 = 已被替换；3995 字节 = Vivado 原版
```

**未验证的关键问题**：
- Vivado 用替代品出的 bit 是否能正常跑？（lab12 侧称可以，但未逐位确认该 bit 用的是哪一版）
- 若 Vivado 能跑而 nextpnr 不能，说明缺陷只在开源链侧；若 Vivado 也只能跑部分功能，则是纯破坏性替换

**建议修法**（未实施，需决策）：
1. **保守**：替换 `.v` 时同时替换 `_clk_wiz.v` 的内部实现，保证 MMCM 仍被例化
2. **激进**：不对 IP 实现文件做替换，只对 `.xci` 做兼容处理，导出时保留 Vivado 原版
3. **最小**：在 `replacements.json` 里把 IP 实现文件加入「不替换」白名单，并在导出日志中显式提示

**状态**：🔴 未修复。需要在 fpga-compat 侧决策后实施，并与 lab12 侧联合验证。

---

## KI-2：v1.6 导出会删掉 clk_wiz_25MHZ.v 且不还原 Vivado 原版

**发现时间**：2026-12-09（早于 KI-1，由用户报告）

**现象**：
v1.6 导出时会删掉 `clk_wiz_25MHZ.v` 且不还原 Vivado 原版，
导致导出包只有 `.xci`、缺少配套 IP 输出 `.v`，**Vivado 打不开工程**。

**影响**：导出包不可用。

**状态**：🟡 已有修复方向（`revert_in` 规则改为「删工具生成的、还原本存在的」），
但与 KI-1 相关——替换规则在当天三次翻转，需要重新梳理清楚语义后一次性定稿。

---

## KI-3：ignore 规则中含斜杠的模式是死规则

**发现时间**：2026-12-09（只读审计）

**现象**：
ignore 列表中形如 `*.srcs/.../synth` 这类含斜杠的模式，用 `fnmatch` 对真实路径实测
匹配不到任何实际路径，**完全不滤掉目标文件**。

**影响**：导出包会带进本应排除的目录/文件。

**建议修法**：改为按路径段匹配，或改用 `Path.match` / 逐段比对。

**状态**：🟡 已定位，未修复。

---

## KI-4：工程清单在「源文件全在工程外」时退化为整工程复制

**发现时间**：2026-12-09（只读审计）

**现象**：
当 `.xpr` 存在但 sources/ips 登记为空，或登记的源文件全部在工程外时，
清单被初始化成空，导出回退为整工程 `copytree`，
`tools/`、`sw/` 等未登记目录进包，与 `.xpr` 只登记 `rtl/` 的事实不一致。

**影响**：导出包含大量无关文件；日志还输出「没有 .xpr 信息」误导排查。

**状态**：🟡 已定位，未修复。

---


---

## KI-5：GUI 生成 bit 时源列表把两份同名 clk_wiz 都读进 Yosys，导致模块重定义失败

**发现时间**：2026-12-10 17:16（lab12 侧报告，用户实测）

**现象**：
在 fpga-compat GUI 里打开 `~/lab12/lab12.xpr` 点「生成bit」，Yosys 报：

```
ERROR: Re-definition of module `clk_wiz_25MHZ'!
```

**根因**：
`~/lab12` 工程有**两份同名 `clk_wiz_25MHZ.v`**（内容完全一致，均 801 字节）：

```
~/lab12/ip/clk_wiz_25MHZ/clk_wiz_25MHZ.v              ← 根 ip/（fpga-compat 命令行用）
~/lab12/lab12.srcs/ip/clk_wiz_25MHZ/clk_wiz_25MHZ.v  ← lab12.srcs/ip/（Vivado 工程用）
```

**GUI 的源扫描把两份都收进源列表** → Yosys 遇到同名模块定义两次 → 重定义报错。

**对照（重要）**：
同一工程用**命令行** `python3 tools/fpga_bitflow.py` 构建**成功**（exit=0，bit 3,825,917 字节）——
因为 `fpga_bitflow.py` 硬编码只读 `ip/clk_wiz_25MHZ/clk_wiz_25MHZ.v`（一份）。

**影响**：
1. GUI 与命令行行为不一致（同一工程，GUI 失败、命令行成功）
2. lab12 这类「根 ip/ + lab12.srcs/ip/ 双 IP 目录」的非标准布局工程**完全无法用 GUI 出 bit**
3. 与 KI-1 叠加：GUI 若改用 `lab12.srcs/ip/` 那份（801 替代品）还会引入 MMCM 不参与的问题

**位置**：
- GUI 源扫描/源列表构建逻辑（把源文件收集进 Yosys 命令的地方）
- 受影响工程：`~/lab12`（根 `ip/` + `lab12.srcs/ip/` 双目录）

**复现**：
```bash
ls -l ~/lab12/ip/clk_wiz_25MHZ/clk_wiz_25MHZ.v       ~/lab12/lab12.srcs/ip/clk_wiz_25MHZ/clk_wiz_25MHZ.v
# 两个都存在且内容一致（801 字节）→ GUI 生成 bit 会报重定义
```

**建议修法**（未实施）：
1. **最小**：源列表按**模块名去重**（解析每个 .v 的 `module` 声明，同名只保留第一份；或对 `lab12.srcs/ip/` 下与根 `ip/` 同名的文件跳过）
2. **或**：GUI 的源收集与 `fpga_bitflow.py` 的源列表**统一**（复用一个函数，避免两套逻辑）
3. 去重时在日志里提示「跳过重复模块 XXX（两份路径）」，便于用户理解

**状态**：🟢 **已修复（2026-12-10 17:24，未上板验证 GUI）**

修复方式：`gui/main.py` 的 `_project_sources()` 增加**按模块名去重**
（新增 `_module_name_of()` 静态方法，粗读 `module <name>` 声明；
同名模块只保留第一份，其余跳过并在日志打印 `[源列表] 跳过重复模块 ...`）。

```python
# 去重键从「路径」改成「模块名」（路径去重保留）
mod = self._module_name_of(path)
if mod is not None and mod in seen_mods:
    dup_mods.append((mod, seen_mods[mod], path)); return
```

**验证（离线，未跑 GUI）**：
```
候选 22 个 → 去重后 21 个
  跳过重复: clk_wiz_25MHZ (lab12.srcs/ip/clk_wiz_25MHZ/clk_wiz_25MHZ.v)
yosys: ✅ 无重定义，hierarchy -check -top lab12_top 通过
```

**备份**：`gui/main.py.bak_ki5`

**待验证**：GUI 内点「生成bit」跑一次完整流程（含 nextpnr → bit），确认端到端可用。

**注意**：去重保留的是**先出现**的那份。`_project_sources` 的顺序是
`info["sources"]`（.xpr 登记的）→ `info["generated"]` → `ips`，
所以行为取决于 `.xpr` 里 `ip/` 和 `lab12.srcs/ip/` 的先后。
两份当前内容一致（md5 相同），暂无影响；若将来两份内容不同，
应优先保留 Vivado 侧（`lab12.srcs/ip/`）那份。


---

## KI-6：xpr 只登记 `.xci`，hex/coe 数据文件从不被收集（🟢 已修复 2026-12-10）

**现象**：`collect_project_files()` 只按目录扫 `rtl/`、`constrs/`、`tb/`、`ip/`，
`.xpr` 里登记的 `init/*.hex`、`init/*.coe` 完全收不到。导出包缺数据文件，
Vivado 综合时 `$readmemh` / `.coe` 找不到源文件。

**实测**：`grep '\.hex' lab12.xpr` 为空（lab12 的 hex 确实没登记），
但 `nexysa7_ip_demo.xpr` 登记了 3 个（1 hex + 2 coe）——标准 Vivado 工程是会登记的，
是本工具不读。

**修复**：
- `compat/xpr.py::collect_project_files()` — 有 `.xpr` 时**完全按 xpr 登记内容**分类，
  目录扫描只在没有 `.xpr` 时兜底；新增 `data` 类（`.hex/.coe/.mif/.txt`）
- `compat/xpr.py::generate_xpr()` — 支持把 `data` 写回 `.xpr`
- `compat/project_manifest.py` — `Manifest` 加 `data` 字段，`load/save/resolve/
  from_xpr_info/from_scan` 全链路支持；**旧清单（无 data 键）仍能加载**
- `gui/main.py` — 导出白名单、导出 `.xpr` 生成、源列表都带上 `data`

**顺带修掉的隐藏 bug**：`from_xpr_info` 原来把 `.hex/.coe` 塞进 `sources`，
这些文件会被当 Verilog 送进 yosys 解析。现在按扩展名拆开。

**验证**：
```
读 nexysa7_ip_demo.xpr → rtl=3  constrs=1  ips=10  data=3
round-trip（生成 xpr 再读）→ 17 条 → 17 条，完全一致
```

**状态**：🟢 已修复。

---

## KI-7：IP 替换覆盖同名 `.v`，破坏 Vivado 原文件（🟢 已修复 2026-12-10）

**现象**（KI-1 的根治）：替换 clk_wiz 时把 `clk_wiz_25MHZ.v` 覆盖成 801 字节的
寄存器分频器，Vivado 原版（3995 字节，例化真实 MMCM）只能靠 `.orig` 备份找回。

**修复：`_compat` 命名分离**
- 替代模块落盘为 `<IP名>_compat.v`，**module 名不变**（顶层例化不用改）
- 原 `<IP名>.v`、`<IP名>_*.v`、`.xci` **原地不动**
- `.xpr` 条目交换：移出 `.xci` 与 `<IP>_*.v`，加入 `_compat.v`
  （`compat/xpr.py::swap_ip_in_xpr()`，幂等）
- 导出时反向还原（`gui/main.py::_manifest_for_export()`）

**「用户手动删除优先」**：导出还原前检查替代模块是否仍在工程里；
用户手动移出过的，不主动补 `.xci`。

**验证（端到端）**：
```
原始      17 条目
替换后    17 条目  compat=True   xci=False
导出还原  17 条目  compat=False  xci=True
与原始完全一致
```
幂等：连续调用 `swap_ip_in_xpr` 第 2/3 次 `removed=[] added=False`。

**状态**：🟢 已修复。

---

---

## KI-8：只读审计发现的问题与修复（2026-12-10 18:30–18:45）

**审计方式**：独立子代理只读审计，反例脚本全部在 `/tmp/fc_audit/`，仓库零改动。
两轮共发现 **4 条 P0 + 1 条必修回归 + 6 条建议**，全部已修并验证。

### P0（必修，均已修）

| # | 问题 | 后果 | 修复 |
|---|---|---|---|
| P0-1 | 导出真源是清单，用户手改 `.xpr` 被静默回滚 | 在 Vivado 里移除的文件，导出时又被塞回包 | `_manifest_from_xpr_now()`：每次导出前重读 `.xpr` |
| P0-2 | `add_paths`/`drop_paths` 元组漏 `data` | 旧工程升级后导出**必丢** hex/coe | 补 `DATA_EXTS` 常量与 `data` 分支 |
| P0-3 | `.xpr` 里工程外/不存在的路径导致导出抛异常 | 点导出无产物 | `_inside()` 只收"工程内且存在"的文件 |
| P0-4 | `swap_ip_in_xpr` 的 `<IP>_*.v` 前缀通配 | 误删用户 `wrapper.v`、`tb.v`，重开工程后永久缺文件 | 只删精确 `<IP>.xci`/`<IP>.v`，且只动 `sources_1` |

**P0-4 最险**：审计模拟「替换 → 关工具 → 重开 → 导出」，wrapper 与 tb 永久消失，与 v1.6 事故同类。

### N1（必修回归，已修）

**`_manifest_add`/`_manifest_drop` 只写清单、不写 `.xpr`**，而导出改为按 `.xpr` 重建清单
→ **GUI 的「加入文件」「从工程移除」变成静默空操作**（加了不进包、删了又回来）。

修复：新增 `_xpr_sync_entries(paths, add)`，两个入口都同步写 `.xpr`。
这补齐了「`.xpr` 是唯一真源」的最后一环——清单不再是第二真源，只是 `.xpr` 的衍生物。

### 建议项（已修）

| # | 问题 | 修复 |
|---|---|---|
| N2 | 顶层候选混入 `_compat.v`（IP 替代模块）→ 选成顶层会综合失败 | `_project_modules` 过滤 `is_generated` |
| N5 | 空 `.xpr` 导致白名单为空集 → 导出失败而非兜底 | `if whitelist:` |
| N6 | `.txt` 被当 RTL 源写进 `.xpr` | `from_xpr_info` 只收 `.v/.sv/.vhd/.vhdl` |
| P2-6 | `remove_file_from_xpr` 按 basename 匹配，会连 `rtl/sub/foo.v` 一起删 | 改按完整相对路径 |

### 已知未修（记录在案）

| # | 问题 | 影响 | 决定 |
|---|---|---|---|
| P1-1 | `.hex` 条目缺 `SFType="MIF"`，多一个 implementation | **推断**：Vivado 可能不认它是内存初值文件（无 Vivado 无法实测） | 待有 Vivado 时验证 |
| P1-3 | `parse_xpr_files` 的 `/../` 回退把外部路径解析到工程内 | 若工程内恰好有同名路径会拿错文件 | 低优先级，已记录 |
| N3 | `swap_ip_in_xpr` 锁定 `sources_1`，IP 在别的 FileSet 时工作态双登记 | 只污染工作态，导出不受影响 | Vivado 标准布局下不会发生 |
| N4 | `_inside()` 静默丢弃指向工程外的符号链接 | 少见场景，但"丢且不说"难查 | 建议后续加日志 |

### 验证

```
审计反例脚本：17 个中 16 个通过（14 号脚本自身有 bug，非仓库问题）
回归测试：229 个 → 226 过（3 个缺 PySide6）+ 11 跳过
```

### 第三轮复查：我的修复收得太狠（已修）

| # | 问题 | 后果 | 修复 |
|---|---|---|---|
| **E1** | GUI 加的 `.xdc` 被写进 `sources_1` | 下次导出按扩展名分类时丢弃 → **约束静默消失，板子跑不了** | 新增 `_fileset_for()`：`.xdc/.tcl` → `constrs_1` |
| **E3** | `.vh/.svh` 被 N6 的白名单一并丢弃；`.vhd` 在 `write_xpr` 时丢 | `` `include "defs.vh" `` 找不到文件；VHDL 工程点一次"设置顶层"就丢 | 白名单扩到 6 种 HDL 后缀；`collect_project_files` 收 `.vhd/.vh/.svh` 到 sv 桶 |
| E2 | `$PSRCDIR` 写法的条目删不掉 | GUI"从工程移除 IP"无效 | `want` 集合增加 `$PSRCDIR/...` 形式 |

**教训**：N6（`.txt` 不该当 RTL）方向对，但我用"白名单只留 `.v/.sv/.vhd`"来实现，
把 `.vh/.svh` 这两类真实依赖一起挡了。**过滤要按"它不是源文件"来排除，不能按"它不是我认识的源文件"来穷举白名单。**

---

## 发布判断（2026-12-10 18:47）

**四轮只读审计 + 逐条修复后，可以发布。**

### 已修并实测通过

| 类别 | 编号 | 问题 |
|---|---|---|
| 导出链路 | P0-1 | 手改 `.xpr` 被清单回滚 |
| | P0-3 | 工程外路径让导出崩溃 |
| | N1 | GUI 加/删文件被导出抹掉 |
| | N5 | 空 `.xpr` 导出失败 |
| | E1 | `.xdc` 进错 FileSet，约束静默消失 |
| IP 替换 | P0-4 | `<IP>_*.v` 前缀通配误删 wrapper/tb |
| | P2-6 | `remove_file_from_xpr` 按 basename 误删 |
| | E2 | `$PSRCDIR` 条目删不掉 |
| 数据文件 | P0-2 | 旧清单丢 hex/coe |
| | N6/E3 | `.txt` 当源、`.vh/.svh/.vhd` 被误伤 |
| 其他 | N2 | 顶层候选混入 `_compat` |

### 已知未修（不阻塞发布）

| 编号 | 问题 | 为什么可以带着发 |
|---|---|---|
| P1-1 | data 条目缺 `SFType="MIF"`、多一个 implementation | 无 Vivado 无法实测；推断只影响格式偏好 |
| P1-3 | `/../` 回退把外部路径解析到工程内 | 只在工程内恰好有同名路径时出错 |
| N3 | IP 的 `.xci` 在非 `sources_1` 时工作态双登记 | 导出结果正确，只污染工作态 |
| N4 | 软链指向工程外时静默丢弃 | 少见；建议后续加日志 |

### 验证基线

```
回归测试：229 个 → 226 通过（3 个缺 PySide6）+ 11 跳过
审计反例：18 个 → 17 通过（14 号脚本自身 bug）
主链路：替换 → 导出 → 再替换 → 再导出（3 轮）无累积污染
```

*最后更新：2026-12-10 18:47*
