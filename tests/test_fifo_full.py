"""FIFO 边界测试：写满/读空/复位/异步跨时钟。"""
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from compat import ip_templates as T

def _find_bin_dir(*names):
    """优先 PATH，其次 ~/.toolchain/oss-cad-suite/bin 与 Homebrew。"""
    import shutil
    for n in names:
        found = shutil.which(n)
        if found:
            return Path(found).parent
    for cand in (Path.home() / ".toolchain/oss-cad-suite/bin",
                 Path("/opt/homebrew/bin")):
        if all((cand / n).exists() for n in names):
            return cand
    return None


BASE = _find_bin_dir("iverilog", "vvp")
IVERILOG = str(BASE / "iverilog") if BASE else "iverilog"
VVP = str(BASE / "vvp") if BASE else "vvp"


def sim(files: dict, tb: str) -> str:
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        for n, c in files.items():
            (d / n).write_text(c)
        (d / "tb.v").write_text(tb)
        r = subprocess.run([IVERILOG, "-g2012", "-o", str(d / "a.vvp")]
                           + [str(d / n) for n in files] + [str(d / "tb.v")],
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            return "COMPILE_ERR\n" + r.stderr
        r2 = subprocess.run([VVP, str(d / "a.vvp")], capture_output=True,
                            text=True, timeout=120)
        return r2.stdout + r2.stderr


def test_full_empty():
    """写满 16 个后 full=1，再写应被忽略；读空后 empty=1。"""
    code = T.gen_fifo("fifo_t", width=8, depth=16)
    tb = """
`timescale 1ns/1ps
module tb;
    reg clk=0, srst=1, wr_en=0, rd_en=0;
    reg [7:0] din=0;
    wire [7:0] dout; wire full, empty;
    fifo_t u(.clk(clk),.srst(srst),.wr_en(wr_en),.din(din),.full(full),
             .rd_en(rd_en),.dout(dout),.empty(empty));
    always #5 clk = ~clk;
    integer i, errors;
    initial begin
        errors = 0;
        @(negedge clk); srst = 0;
        if (empty !== 1'b1) begin errors=errors+1; $display("FAIL: 上电 empty!=1"); end
        if (full !== 1'b0) begin errors=errors+1; $display("FAIL: 上电 full!=0"); end
        // 写满 16 个
        for (i=0;i<16;i=i+1) begin
            @(negedge clk); wr_en=1; din=i;
        end
        @(negedge clk); wr_en=0;
        if (full !== 1'b1) begin errors=errors+1; $display("FAIL: 写满后 full!=1"); end
        if (empty !== 1'b0) begin errors=errors+1; $display("FAIL: 写满后 empty!=0"); end
        // 再写（应被忽略）
        @(negedge clk); wr_en=1; din=8'hAA;
        @(negedge clk); wr_en=0;
        // 读空 16 个
        for (i=0;i<16;i=i+1) begin
            @(negedge clk); rd_en=1;
            @(posedge clk); #1;
            if (dout !== i[7:0]) begin errors=errors+1; $display("FAIL: 读 %0d 得 %0d", i, dout); end
        end
        @(negedge clk); rd_en=0;
        if (empty !== 1'b1) begin errors=errors+1; $display("FAIL: 读空后 empty!=1"); end
        if (errors == 0) $display("PASS: 满/空/边界全对");
        else $display("FAIL: %0d 处错", errors);
        $finish;
    end
endmodule
"""
    out = sim({"fifo_t.v": code}, tb)
    ok = "PASS" in out
    print(f"[FIFO 满/空/边界] {'PASS' if ok else 'FAIL'}")
    if not ok:
        print("  ", out[-600:])
    return ok


def test_srst():
    """srst 应该清空 FIFO。"""
    code = T.gen_fifo("fifo_t", width=8, depth=16)
    tb = """
`timescale 1ns/1ps
module tb;
    reg clk=0, srst=1, wr_en=0, rd_en=0;
    reg [7:0] din=0;
    wire [7:0] dout; wire full, empty;
    fifo_t u(.clk(clk),.srst(srst),.wr_en(wr_en),.din(din),.full(full),
             .rd_en(rd_en),.dout(dout),.empty(empty));
    always #5 clk = ~clk;
    integer i, errors;
    initial begin
        errors = 0;
        @(negedge clk); srst = 0;
        // 写 5 个
        for (i=0;i<5;i=i+1) begin @(negedge clk); wr_en=1; din=i; end
        @(negedge clk); wr_en=0;
        if (empty !== 1'b0) begin errors=errors+1; $display("FAIL: 写 5 个后 empty!=0"); end
        // 复位
        @(negedge clk); srst = 1;
        @(negedge clk); srst = 0;
        if (empty !== 1'b1) begin errors=errors+1; $display("FAIL: 复位后 empty!=1"); end
        if (errors == 0) $display("PASS: 复位清空正确");
        else $display("FAIL");
        $finish;
    end
endmodule
"""
    out = sim({"fifo_t.v": code}, tb)
    ok = "PASS" in out
    print(f"[FIFO 复位] {'PASS' if ok else 'FAIL'}")
    if not ok:
        print("  ", out[-600:])
    return ok


def test_async_fifo():
    """异步 FIFO：写 25MHz、读 75MHz，跨时钟域数据正确。"""
    code = T.gen_fifo("fifo_t", width=16, depth=64, async_clk=True)
    tb = """
`timescale 1ns/1ps
module tb;
    reg wr_clk=0, rd_clk=0, srst=1;
    reg wr_en=0, rd_en=0;
    reg [15:0] din=0;
    wire [15:0] dout; wire full, empty;
    fifo_t u(.wr_clk(wr_clk), .rd_clk(rd_clk), .srst(srst),
             .wr_en(wr_en), .din(din), .full(full),
             .rd_en(rd_en), .dout(dout), .empty(empty));
    always #20 wr_clk = ~wr_clk;   // 25MHz
    always #6.67 rd_clk = ~rd_clk; // 75MHz
    integer i, errors;
    initial begin
        errors = 0;
        @(negedge wr_clk); srst = 0;
        // 写 8 个（每次写一个，wr_en 只保持一个周期）
        for (i=0;i<8;i=i+1) begin
            @(negedge wr_clk); wr_en=1; din=16'h1000+i;
            @(negedge wr_clk); wr_en=0;
            repeat(3) @(negedge wr_clk);
        end
        repeat(10) @(negedge rd_clk);
        // 读 8 个
        for (i=0;i<8;i=i+1) begin
            @(negedge rd_clk); rd_en=1;
            @(posedge rd_clk); #1;
            if (dout !== (16'h1000+i)) begin
                errors=errors+1;
                $display("FAIL: 读 %0d 得 %h 期望 %h", i, dout, 16'h1000+i);
            end
        end
        if (errors == 0) $display("PASS: 8/8 跨时钟数据正确");
        else $display("FAIL: %0d 处错", errors);
        $finish;
    end
endmodule
"""
    out = sim({"fifo_t.v": code}, tb)
    ok = "PASS" in out
    print(f"[FIFO 异步跨时钟] {'PASS' if ok else 'FAIL'}")
    if not ok:
        print("  ", out[-800:])
    return ok


def main():
    results = [test_full_empty(), test_srst(), test_async_fifo()]
    print()
    print(f"结果: {sum(results)}/{len(results)} 通过")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
