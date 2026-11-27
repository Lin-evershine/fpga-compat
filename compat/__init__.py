"""fpga-compat: 把 Vivado 工程转成开源工具链可用的 RTL。"""
from .xci import parse_xci, is_blk_mem_gen, BramParams
from .bram import generate
from .coe import coe_to_hex, infer_width

__all__ = ["parse_xci", "is_blk_mem_gen", "BramParams", "generate", "coe_to_hex", "infer_width"]
