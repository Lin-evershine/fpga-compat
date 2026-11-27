"""工程配置：保存/读取顶层、板型、最近文件。

和 Vivado 的 .xpr 格式保持一致：
- 顶层：`<Option Name="TopModule" Val="..."/>`
- 器件：`<Option Name="Part" Val="..."/>`
- 板卡：`<Option Name="BoardPart" Val="..."/>`

额外信息（最近文件、板型）存在工程根目录的 .fpga-compat.json 里，
不污染 .xpr（Vivado 会忽略未知文件）。
"""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class ProjectConfig:
    project_dir: Path
    name: str = ""
    top: str = ""
    part: str = "xc7a100tcsg324-1"
    board: str = "arty_a7_100t"          # openFPGALoader 板型
    board_part: str = ""                  # Vivado 板卡名（不影响烧录）
    recent_files: list[str] = field(default_factory=list)

    @property
    def config_file(self) -> Path:
        return self.project_dir / ".fpga-compat.json"

    @property
    def xpr_file(self) -> Path:
        return self.project_dir / f"{self.name or self.project_dir.name}.xpr"


def load(project_dir: Path) -> ProjectConfig:
    """读工程配置：先 .xpr，再 .fpga-compat.json 覆盖。"""
    project_dir = project_dir.resolve()
    cfg = ProjectConfig(project_dir=project_dir, name=project_dir.name)

    # 1. 从 .xpr 读
    xprs = sorted(project_dir.glob("*.xpr"))
    if xprs:
        try:
            tree = ET.parse(str(xprs[0]))
            root = tree.getroot()
            for opt in root.iter("Option"):
                name = opt.get("Name", "")
                val = opt.get("Val", "")
                if name == "TopModule" and val:
                    cfg.top = val
                elif name == "Part" and val:
                    cfg.part = val
                elif name == "BoardPart" and val:
                    cfg.board_part = val
            cfg.name = xprs[0].stem
        except Exception:
            pass

    # 2. 从 .fpga-compat.json 覆盖（额外信息）
    jf = cfg.config_file
    if jf.exists():
        try:
            d = json.loads(jf.read_text(encoding="utf-8"))
            for k in ("top", "part", "board", "board_part", "name"):
                if d.get(k):
                    setattr(cfg, k, d[k])
            if isinstance(d.get("recent_files"), list):
                cfg.recent_files = d["recent_files"]
        except Exception:
            pass

    return cfg


def save(cfg: ProjectConfig):
    """保存配置：写 .fpga-compat.json，同时更新 .xpr 里的 TopModule。"""
    # 1. .fpga-compat.json
    data = {
        "name": cfg.name,
        "top": cfg.top,
        "part": cfg.part,
        "board": cfg.board,
        "board_part": cfg.board_part,
        "recent_files": cfg.recent_files[-20:],
    }
    cfg.config_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    # 2. 更新 .xpr 里的 TopModule
    xpr = cfg.xpr_file
    if xpr.exists():
        try:
            tree = ET.parse(str(xpr))
            root = tree.getroot()
            for opt in root.iter("Option"):
                if opt.get("Name") == "TopModule":
                    opt.set("Val", cfg.top)
            tree.write(str(xpr), encoding="UTF-8", xml_declaration=True)
        except Exception:
            pass


def add_recent(cfg: ProjectConfig, path: Path):
    """记录最近打开的文件。"""
    s = str(path.resolve())
    if s in cfg.recent_files:
        cfg.recent_files.remove(s)
    cfg.recent_files.append(s)
    cfg.recent_files = cfg.recent_files[-20:]
