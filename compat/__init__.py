"""fpga-compat: 把 Vivado 工程转成开源工具链可用的 RTL。"""

# 应用版本号（自更新时与 GitHub Release 的 tag 比较）
__version__ = "1.6"
from .xci import parse_xci, is_blk_mem_gen, BramParams
from .bram import generate
from .coe import coe_to_hex, infer_width

__all__ = ["__version__", "parse_xci", "is_blk_mem_gen", "BramParams", "generate", "coe_to_hex", "infer_width"]
