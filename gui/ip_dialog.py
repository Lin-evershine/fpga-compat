"""IP 配置对话框：图形化配置 BRAM/ROM，实时预览生成的 Verilog。

生成的模块是纯 Verilog，Vivado 和开源工具链都能直接综合。
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QComboBox, QSpinBox,
    QLineEdit, QPushButton, QPlainTextEdit, QLabel, QFileDialog, QDialogButtonBox,
    QGroupBox, QCheckBox,
)

from compat.xci import BramParams
from compat.bram import generate


class IpDialog(QDialog):
    def __init__(self, parent=None, project_root: Path | None = None):
        super().__init__(parent)
        self.setWindowTitle("IP 配置 — 块存储器")
        self.resize(800, 700)
        self.project_root = project_root
        self.result_code = ""

        self._build_ui()
        self._update_preview()

    def _build_ui(self):
        layout = QVBoxLayout(self)

        # --- 基本参数 ---
        gb = QGroupBox("存储器参数")
        form = QFormLayout(gb)

        self.name_edit = QLineEdit("my_ram")
        form.addRow("模块名:", self.name_edit)

        self.type_combo = QComboBox()
        self.type_combo.addItems([
            "0 — 单口 RAM",
            "1 — 简单双口 RAM（一写一读）",
            "2 — 真双口 RAM",
            "3 — 单口 ROM",
            "4 — 双口 ROM",
            "5 — FIFO（同步）",
            "6 — FIFO（异步）",
            "7 — 时钟分频",
            "8 — 按键防抖",
            "9 — 时钟使能（ce）",
        ])
        self.type_combo.setCurrentIndex(1)
        form.addRow("类型:", self.type_combo)

        self.width_spin = QSpinBox()
        self.width_spin.setRange(1, 1024)
        self.width_spin.setValue(32)
        form.addRow("位宽:", self.width_spin)

        self.depth_spin = QSpinBox()
        self.depth_spin.setRange(1, 1 << 24)
        self.depth_spin.setValue(16384)
        form.addRow("深度:", self.depth_spin)

        self.byte_spin = QSpinBox()
        self.byte_spin.setRange(1, 64)
        self.byte_spin.setValue(8)
        form.addRow("字节宽:", self.byte_spin)

        self.latency_spin = QSpinBox()
        self.latency_spin.setRange(0, 2)
        self.latency_spin.setValue(1)
        form.addRow("读延迟:", self.latency_spin)

        self.we_label = QLabel()
        form.addRow("写使能:", self.we_label)

        layout.addWidget(gb)

        # --- 初始化 ---
        gb2 = QGroupBox("初始化（可选）")
        h = QHBoxLayout(gb2)
        self.init_edit = QLineEdit()
        self.init_edit.setPlaceholderText("imem.hex（留空则不初始化）")
        h.addWidget(self.init_edit)
        btn = QPushButton("浏览...")
        btn.clicked.connect(self._pick_init)
        h.addWidget(btn)
        layout.addWidget(gb2)

        # --- 预览 ---
        gb3 = QGroupBox("生成预览")
        v = QVBoxLayout(gb3)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setFont(QFont("Menlo", 11))
        v.addWidget(self.preview)
        layout.addWidget(gb3, 1)

        # --- 按钮 ---
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._on_ok)
        bb.rejected.connect(self.reject)
        layout.addWidget(bb)

        # 信号
        for w in (self.name_edit, self.type_combo, self.width_spin, self.depth_spin,
                  self.byte_spin, self.latency_spin, self.init_edit):
            if isinstance(w, QLineEdit):
                w.textChanged.connect(self._update_preview)
            else:
                w.currentIndexChanged.connect(self._update_preview) if isinstance(w, QComboBox) else w.valueChanged.connect(self._update_preview)

    def _pick_init(self):
        start = str(self.project_root) if self.project_root else ""
        path, _ = QFileDialog.getOpenFileName(self, "选择初始化文件", start, "Hex/COE (*.hex *.coe);;所有文件 (*)")
        if path:
            self.init_edit.setText(path)

    def _params(self) -> BramParams:
        mt = str(self.type_combo.currentIndex())
        if mt in ("5", "6", "7", "8", "9"):
            return None   # 非 BRAM，走模板分支
        w = self.width_spin.value()
        d = self.depth_spin.value()
        return BramParams(
            instance=self.name_edit.text().strip() or "my_ram",
            mem_type=mt,
            read_width_a=w, write_width_a=w,
            read_width_b=w, write_width_b=w,
            read_depth_a=d, write_depth_a=d,
            read_depth_b=d, write_depth_b=d,
            read_latency_a=self.latency_spin.value(),
            read_latency_b=self.latency_spin.value(),
            byte_size=self.byte_spin.value(),
            has_ena=mt not in ("3", "4"),
            has_enb=mt in ("1", "2"),
        )

    def _update_preview(self):
        mt = str(self.type_combo.currentIndex())
        if mt in ("5", "6", "7", "8", "9"):
            self._update_preview_ip(mt)
            return
        p = self._params()
        # 写使能位数
        bw = max(1, p.write_width_a // p.byte_size)
        self.we_label.setText(f"{bw} 位（{p.write_width_a}/{p.byte_size}）")
        try:
            init = Path(self.init_edit.text()).name if self.init_edit.text().strip() else None
            code = generate(p, init)
            self.preview.setPlainText(code)
        except Exception as e:
            self.preview.setPlainText(f"// 错误: {e}")

    def _update_preview_ip(self, mt: str):
        from compat import ip_templates as T
        name = self.name_edit.text().strip() or "my_ip"
        w = self.width_spin.value()
        d = self.depth_spin.value()
        try:
            if mt == "5":
                code = T.gen_fifo(name, width=w, depth=d, fwft=False, async_clk=False)
            elif mt == "6":
                code = T.gen_fifo(name, width=w, depth=d, fwft=False, async_clk=True)
            elif mt == "7":
                code = T.gen_clock_divider(name, div=d)
            elif mt == "8":
                code = T.gen_debounce(name)
            else:
                code = T.gen_clock_enable(name, div=d)
            self.preview.setPlainText(code)
        except Exception as e:
            self.preview.setPlainText(f"// 错误: {e}")

    def _on_ok(self):
        self.result_code = self.preview.toPlainText()
        self.accept()

    def generated_code(self) -> str:
        return self.result_code

    def generated_name(self) -> str:
        return self.name_edit.text().strip() or "my_ram"
