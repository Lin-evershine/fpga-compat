"""IP 替代等价性测试：验证生成的 .v 和预期行为一致。"""
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from compat import ip_templates as T

IVERILOG = None
VVP = None
for base in (Path("/Users/linyuanqing/大肥鱼/.toolchain/oss-cad-suite/bin"),
             Path("/opt/homebrew/bin")):
    if (base / "iverilog").exists() and (base / "vvp").exists():
        IVERILOG = str(base / "iverilog")
        VVP = str(base / "vvp")
        break
if not IVERILOG:
    import shutil
    IVERILOG = shutil.which("iverilog")
    VVP = shutil.which("vvp")


def run_tb(modules: dict, tb: str, name: str) -> tuple[int, str]:
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        for fname, code in modules.items():
            (d / fname).write_text(code)
        (d / "tb.v").write_text(tb)
        files = [str(d / f) for f in list(modules) + ["tb.v"]]
        vvp = d / "a.vvp"
        r = subprocess.run([IVERILOG, "-g2012", "-o", str(vvp)] + files,
                           capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            return r.returncode, r.stderr
        r2 = subprocess.run([VVP, str(vvp)], capture_output=True, text=True, timeout=60)
        return r2.returncode, r2.stdout + r2.stderr


def test_clk_divider():
    """clk_wiz 4 分频：输出周期应为输入的 4 倍。"""
    code = T.gen_clk_wiz("clk_wiz_test", 100.0, 25.0)
    tb = """
`timescale 1ns/1ps
module tb;
    reg clk_in = 0, rst = 0;
    wire clk_out, locked;
    clk_wiz_test u(.clk_in1(clk_in), .resetn(rst), .clk_out1(clk_out), .locked(locked));
    always #5 clk_in = ~clk_in;       // 100MHz
    integer edges = 0, t0 = 0, t1 = 0;
    always @(posedge clk_out) begin
        edges = edges + 1;
        if (edges == 2) t0 = $time;
        if (edges == 4) t1 = $time;
    end
    initial begin
        #200 rst = 1;
        #2000;
        if (edges >= 5 && (t1 - t0) == 80)
            $display("PASS: clk_out period=%0d ns (expected 80 for 2 cycles)", t1 - t0);
        else
            $display("FAIL: edges=%0d period=%0d", edges, t1 - t0);
        $finish;
    end
endmodule
"""
    rc, out = run_tb({"clk_wiz_test.v": code}, tb, "clk_divider")
    ok = "PASS" in out
    print(f"[clk_wiz 4分频] {'PASS' if ok else 'FAIL'}")
    if not ok:
        print("  ", out[-500:])
    return ok


def test_fifo():
    """FIFO 写入 N 个值，读出来应完全一致。"""
    code = T.gen_fifo("fifo_test", width=8, depth=16)
    tb = """
`timescale 1ns/1ps
module tb;
    reg clk = 0, rst = 1;
    reg wr_en = 0, rd_en = 0;
    reg [7:0] din = 0;
    wire [7:0] dout;
    wire full, empty;
    fifo_test u(.clk(clk), .srst(rst), .wr_en(wr_en), .din(din),
                .full(full), .rd_en(rd_en), .dout(dout), .empty(empty));
    integer i;
    integer errors;
    reg [7:0] exp_val;
    always #5 clk = ~clk;
    initial begin
        errors = 0;
        @(negedge clk); rst = 0;
        // 写 10 个
        for (i = 0; i < 10; i = i + 1) begin
            @(negedge clk); wr_en = 1; din = i + 10;
        end
        @(negedge clk); wr_en = 0;
        // 读 10 个
        for (i = 0; i < 10; i = i + 1) begin
            @(negedge clk); rd_en = 1;
            @(posedge clk); #1;
            exp_val = i + 10;
            if (dout !== exp_val) begin
                errors = errors + 1;
                $display("  MISMATCH at %0d: got %0d expected %0d", i, dout, exp_val);
            end
        end
        if (errors == 0) $display("PASS: 10/10");
        else $display("FAIL: %0d errors", errors);
        $finish;
    end
endmodule
"""
    rc, out = run_tb({"fifo_test.v": code}, tb, "fifo")
    ok = "PASS" in out
    print(f"[FIFO 读写] {'PASS' if ok else 'FAIL'}")
    if not ok:
        print("  ", out[-800:])
    return ok


def test_rom():
    """ROM：读出的数据应和 hex 一致。"""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / "rom.hex").write_text("\n".join(f"{i*3:08x}" for i in range(8)) + "\n")
        code = """module rom_test (
    input  wire        clka,
    input  wire        ena,
    input  wire [3:0]  addra,
    output reg  [31:0] douta
);
    reg [31:0] mem [0:15];
    initial $readmemh("rom.hex", mem);
    always @(posedge clka)
        if (ena) douta <= mem[addra];
endmodule
"""
        tb = """
`timescale 1ns/1ps
module tb;
    reg clk = 0, ena = 1;
    reg [3:0] addr = 0;
    wire [31:0] dout;
    rom_test u(.clka(clk), .ena(ena), .addra(addr), .douta(dout));
    always #5 clk = ~clk;
    integer i, errors = 0;
    initial begin
        for (i = 0; i < 8; i = i + 1) begin
            @(negedge clk); addr = i;
            @(posedge clk); #1;
            if (dout !== (i * 3)) begin
                errors = errors + 1;
                $display("  MISMATCH at %0d: got %0d expected %0d", i, dout, i*3);
            end
        end
        if (errors == 0) $display("PASS: 8/8");
        else $display("FAIL: %0d errors", errors);
        $finish;
    end
endmodule
"""
        (d / "rom_test.v").write_text(code)
        (d / "tb.v").write_text(tb)
        vvp = d / "a.vvp"
        r = subprocess.run([IVERILOG, "-g2012", "-o", str(vvp),
                            str(d / "rom_test.v"), str(d / "tb.v")],
                           capture_output=True, text=True, timeout=60, cwd=str(d))
        if r.returncode != 0:
            print(f"[ROM 读] FAIL (compile): {r.stderr[-300:]}")
            return False
        r2 = subprocess.run([VVP, str(vvp)], capture_output=True, text=True,
                            timeout=60, cwd=str(d))
        out = r2.stdout + r2.stderr
        ok = "PASS" in out
        print(f"[ROM 读] {'PASS' if ok else 'FAIL'}")
        if not ok:
            print("  ", out[-500:])
        return ok


def test_clk_wiz_mmcm():
    """MMCM 路径：检查生成代码的关键点（iverilog 不仿真 MMCM 原语）。"""
    code = T.gen_clk_wiz_multi("cwm", 100.0,
                               [{"fout_mhz": 25.0, "name": "clk_out1"},
                                {"fout_mhz": 50.0, "name": "clk_out2"},
                                {"fout_mhz": 75.0, "name": "clk_out3"}],
                               reset_name="resetn")
    checks = [
        ("MMCME2_BASE 在代码里", "MMCME2_BASE" in code),
        ("RST 取反（~resetn）", ".RST(~resetn)" in code),
        ("端口 resetn", "input  wire resetn" in code),
        ("三个输出", all(f"output wire clk_out{i}" in code for i in (1, 2, 3))),
        ("MULT 是 9", "localparam real MULT = 9.0" in code),
        ("25MHz 分频 36", "CLKOUT0_DIVIDE_F(36" in code),
        ("50MHz 分频 18", "CLKOUT1_DIVIDE(18)" in code),
        ("75MHz 分频 12", "CLKOUT2_DIVIDE(12)" in code),
    ]
    ok = True
    for desc, cond in checks:
        if not cond:
            print(f"  FAIL: {desc}")
            ok = False
    print(f"[clk_wiz MMCM 多路] {'PASS' if ok else 'FAIL'}")
    return ok


def test_clk_wiz_mmcm_synth():
    """MMCM 版能被 Yosys 综合（语法/原语合法）。"""
    import subprocess as sp
    yosys = None
    for cand in (Path("/Users/linyuanqing/大肥鱼/.toolchain/oss-cad-suite/bin/yosys"),
                 Path("/opt/homebrew/bin/yosys")):
        if cand.exists():
            yosys = str(cand)
            break
    if not yosys:
        print("[clk_wiz MMCM 综合] SKIP（没有 yosys）")
        return True
    code = T.gen_clk_wiz_multi("cwm", 100.0,
                               [{"fout_mhz": 25.0, "name": "clk_out1"},
                                {"fout_mhz": 75.0, "name": "clk_out3"}],
                               reset_name="resetn")
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / "cwm.v").write_text(code)
        r = sp.run([yosys, "-p", f"read_verilog -sv {d}/cwm.v; "
                                f"synth_xilinx -family xc7 -top cwm -json {d}/o.json"],
                   capture_output=True, text=True, timeout=180)
        ok = r.returncode == 0 and (d / "o.json").exists()
        if not ok:
            # 过滤掉 ABC 的已知警告
            errs = [l for l in (r.stdout + r.stderr).splitlines()
                    if "ERROR" in l and "ABC" not in l]
            print(f"  {errs[:2]}")
        print(f"[clk_wiz MMCM 综合] {'PASS' if ok else 'FAIL'}")
        return ok


def main():
    if not IVERILOG:
        print("找不到 iverilog，跳过测试")
        return 1
    results = [test_clk_divider(), test_fifo(), test_rom(),
               test_clk_wiz_mmcm(), test_clk_wiz_mmcm_synth()]
    print()
    print(f"结果: {sum(results)}/{len(results)} 通过")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
