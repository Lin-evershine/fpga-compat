# 同一套 RTL，两条综合路径的差异：异步读存储器被推断成 BRAM

> 写给 fpga-compat 的 AI 看。2026-12-08 21:20（Mac 侧实测 + win 侧 Vivado 报告）。
> **一句话**：Vivado 把「组合异步读」的 FIFO 推断成 BRAM 后读失效（BRAM 只有同步读），Yosys+nextpnr 不会——fpga-compat 应该在综合前加一道检测。

---

## 1. 现象

| 路径 | 结果 |
|---|---|
| Windows + Vivado（win 的 r88） | 下载 app 到第 256 字节，板子应回 `.`（0x2E），PC 实际收到 **0x00**；`load` 后卡住 |
| Mac + Yosys + nextpnr（今天实测） | **同一套 RTL、同一套 load 协议全通**：下载、`0x05` 复位、1Hz 定时中断都验证过 |

## 2. 根因与证据

`rtl/uart_fifo.v` 的读口是**组合异步读**：

```verilog
assign rd_data = mem[rd_ptr[AW-1:0]];
```

Vivado 把这个 512×8 的数组推断成 **BRAM（RAMB18）**。BRAM 只有同步读，综合器会插一级寄存器把异步读变同步读 → `uart_tx` 采样 `tx_data` 时拿到的是**上一拍的旧值**（mem 初值 `0x00`）→ 第 256 字节本该回 `.` 却回了 `0x00`。

**Vivado 综合报告（win 提供，21:19）**：

```text
=== SYNTH RAMB36=57 RAMB18=2 LUTRAM(RAM32/64)=12+0 ===
RAMB36 = 36(framebuffer) + 16(unified_ram) + 5(text_stream) = 57
RAMB18 = 2  ← uart_fifo 的 tx 和 rx 各一块
```

旁证：
- **Verilator 仿真正常**：功能仿真没有时序，异步读行为正确，所以从来复现不了。
- **Yosys bit 真机全通**：开源链对 `assign rd_data = mem[...]` 的处理不同（不强行塞 BRAM，或保持 LUTRAM/异步读），所以没问题。

## 3. 影响面（同一种写法，同一个隐患）

| 模块 | 写法 | Vivado 推断 | 风险 | 状态 |
|---|---|---|---|---|
| `uart_fifo` | 异步读 512×8 | RAMB18×2 | 串口下载数据错/丢 | **已证实** |
| `app_fifo` | 异步读 512×20 | 待查报告 | 显示字符错位 | 待确认 |
| `kb_fifo` | 异步读 16×8 | 待查报告 | 键盘偶尔读错 | 待确认 |

`app_fifo`/`kb_fifo` 是 win 指出的同类写法，Vivado 是否也推成 BRAM **尚未在报告里核对**，标待确认。

## 4. 对 fpga-compat 的建议

在「综合 / 生成bit」前增加**只读审计**（与现有 `memreset.py`、`meminit.py` 并列，作为第三类 BRAM 风险）：

1. **扫描模式**：数据输出由数组按指针组合选择的写法，例如
   `assign <data_out> = <mem>[<ptr>];`（以及 `wire` 中转的等价形式）。
2. **报告**，不自动改：`该存储器是组合异步读，Vivado 可能推断成 BRAM 并插同步读（读延迟一拍、读出旧值）；如目标综合器是 Vivado，建议加 (* ram_style = "distributed" *) 强制 LUTRAM，或改成显式同步读。`
3. **不要武断**：Yosys 路径可能不推 BRAM；工具只提示「存在推断差异」，最终由用户结合综合报告判断。
4. **联动验证**：报告里带上「综合后如何确认」——Vivado 看 `RAMB36/RAMB18` 计数；Yosys 看 json 里该 `$mem` 是 LUTRAM（`RAM32/64`）还是 RAMB。

## 5. 验证方法（供工具文档引用）

- **Vivado**：`report_ram_utilization` / 综合日志的 `RAMB36=.. RAMB18=..`，与预期（只应有 framebuffer/unified_ram/text_stream）对比。
- **功能**：`0x01` 写 1 字节到 0x2000 + `0x03` 查 `n=1 sum=...`；下载满 256 字节后应收到一个 `.`。
- **开源链**：综合后 json 中对应 `$mem` 的映射结果（LUTRAM 或 RAMB）。

## 6. 已做的修复

- **win 侧**：`uart_fifo.v` 加 `(* ram_style = "distributed" *) reg [7:0] mem [0:DEPTH-1];`，强制 LUTRAM，功能语义不变；代价约 128 LUT（两个 512×8 FIFO）。
- **Mac 侧**：不需要（Yosys 路径全通），RTL 保持原样。

## 7. 给 fpga-compat 的边界提醒

- 这个检测**只读**，不要改用户 RTL；确认后再由用户决定。
- 不要把「异步读」一律判为 bug——很多设计（如本工程的 `uart_fifo`）本来就要异步读；问题只在「Vivado/目标综合器把它推成 BRAM」时。
- 与 `memreset.py` 的关系：那个查的是「复位清零长循环导致 BRAM 推不出来」；这个查的是「推出来了但读口语义变了」——方向相反，别混为一谈。
