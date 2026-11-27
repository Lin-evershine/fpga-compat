"""波形查看器：显示 VCD 波形。

左侧信号列表，右侧波形绘制（简化版：标量画高低电平，向量画值变化）。
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QPainter, QColor, QPen, QFont, QBrush
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QSplitter, QListWidget, QListWidgetItem,
    QWidget, QPushButton, QLabel, QFileDialog, QScrollArea,
)

from compat.vcd import parse_vcd, Waveform, value_at


class WaveCanvas(QWidget):
    """波形绘制区。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.wf: Waveform | None = None
        self.selected_ids: list[str] = []
        self.setMinimumHeight(300)
        self.row_h = 28
        self.label_w = 0
        self.time_scale = 8   # 每时间单位多少像素
        self.setStyleSheet("background: #ffffff;")

    def set_waveform(self, wf: Waveform, selected_ids: list[str]):
        self.wf = wf
        self.selected_ids = selected_ids
        n = len(selected_ids)
        self.setMinimumHeight(max(200, n * self.row_h + 40))
        self.resize(self.parent().width() if self.parent() else self.width(), max(200, n * self.row_h + 40))
        self.update()
        self.repaint()

    def paintEvent(self, event):
        if not self.wf:
            p = QPainter(self)
            p.drawText(20, 30, "没有波形。点「打开 VCD」加载文件。")
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)

        total_t = max(self.wf.end_time, 1)
        w = max(100, self.width() - 20)
        x0 = 10
        # 自适应缩放（整个时间范围映射到宽度）
        px_per_t = w / total_t

        # 时间轴
        p.setPen(QPen(QColor("#cccccc"), 1))
        p.drawLine(x0, 22, x0 + w, 22)
        p.setPen(QColor("#666666"))
        p.setFont(QFont("Menlo", 9))
        for i in range(0, 11):
            t = total_t * i / 10.0
            x = x0 + t * px_per_t
            p.drawLine(int(x), 12, int(x), 20)
            label = f"{t:.0f}" if t == int(t) else f"{t:.1f}"
            p.drawText(int(x) - 12, 10, label)

        y = 30
        for sid in self.selected_ids:
            sig = next((s for s in self.wf.signals if s.id == sid), None)
            if not sig:
                continue
            # 信号名
            p.setPen(QColor("#222222"))
            p.setFont(QFont("Menlo", 10))
            name = f"{sig.scope}.{sig.name}" if sig.scope else sig.name
            p.drawText(x0, y + 16, name[:40])

            # 波形
            draw_y = y + 20
            changes = self.wf.changes.get(sid, [])
            if not changes:
                p.setPen(QPen(QColor("#bbbbbb"), 1, Qt.DashLine))
                p.drawLine(x0, draw_y, x0 + w, draw_y)
            elif sig.width == 1:
                # 标量：画高低电平
                p.setPen(QPen(QColor("#1a73e8"), 1.5))
                prev_x = x0
                prev_val = "x"
                prev_y = draw_y if prev_val == "1" else draw_y + 12
                for ct, val in changes:
                    x = x0 + ct * px_per_t
                    new_y = draw_y if val == "1" else draw_y + 12
                    p.drawLine(int(prev_x), int(prev_y), int(x), int(prev_y))
                    if new_y != prev_y:
                        p.drawLine(int(x), int(prev_y), int(x), int(new_y))
                    prev_x, prev_y = x, new_y
                p.drawLine(int(prev_x), int(prev_y), int(x0 + w), int(prev_y))
            else:
                # 向量：画成方波（两个电平，值变化时跳变），并在跳变处标十六进制值
                p.setPen(QPen(QColor("#1a73e8"), 1))
                hi = draw_y          # 高电平
                lo = draw_y + 14     # 低电平
                prev_x = x0
                prev_val = None
                segs = []
                # 收集段（起点、终点、值）
                for ct, val in changes:
                    x = x0 + ct * px_per_t
                    if prev_val is not None:
                        segs.append((prev_x, x, prev_val))
                    prev_x, prev_val = x, val
                segs.append((prev_x, x0 + w, prev_val if prev_val is not None else "x"))

                # 画方波：段之间跳变
                last_x = None
                for i, (sx, ex, val) in enumerate(segs):
                    is_one = val not in ("0", "x", "z", "")
                    yy = hi if is_one else lo
                    if last_x is not None:
                        # 跳变竖线
                        p.drawLine(int(last_x), int(last_x_y), int(last_x), int(yy))
                    p.drawLine(int(sx), int(yy), int(ex), int(yy))
                    last_x, last_x_y = ex, yy
                    # 值文本（转十六进制）
                    if ex - sx > 26:
                        try:
                            hexv = format(int(val, 2), 'X') if val not in ("x","z") else val
                        except ValueError:
                            hexv = val[-4:]
                        p.drawText(int(sx) + 2, int(yy) - 2, hexv)

            y += self.row_h


class WaveDialog(QDialog):
    def __init__(self, parent=None, vcd_path: Path | None = None):
        super().__init__(parent)
        self.setWindowTitle("波形查看器")
        self.resize(1100, 700)
        self.wf: Waveform | None = None
        self._build_ui()
        if vcd_path and vcd_path.exists():
            self.load_vcd(vcd_path)

    def _build_ui(self):
        lay = QVBoxLayout(self)

        top = QHBoxLayout()
        self.path_label = QLabel("（未加载）")
        top.addWidget(self.path_label, 1)
        btn_open = QPushButton("打开 VCD")
        btn_open.clicked.connect(self._pick_vcd)
        top.addWidget(btn_open)
        lay.addLayout(top)

        split = QSplitter(Qt.Horizontal)
        self.list = QListWidget()
        self.list.setSelectionMode(QListWidget.MultiSelection)
        self.list.itemSelectionChanged.connect(self._refresh_canvas)
        split.addWidget(self.list)

        self.canvas = WaveCanvas()
        scroll = QScrollArea()
        scroll.setWidget(self.canvas)
        scroll.setWidgetResizable(True)
        split.addWidget(scroll)
        split.setSizes([320, 780])
        lay.addWidget(split, 1)

        self.info = QLabel("")
        lay.addWidget(self.info)

    def _pick_vcd(self):
        f, _ = QFileDialog.getOpenFileName(self, "打开 VCD", str(Path.home()), "VCD (*.vcd);;所有文件 (*)")
        if f:
            self.load_vcd(Path(f))

    def load_vcd(self, path: Path):
        try:
            self.wf = parse_vcd(path)
        except Exception as e:
            self.info.setText(f"解析失败: {e}")
            return
        self.path_label.setText(str(path))
        self.list.clear()
        for s in self.wf.signals:
            name = f"{s.scope}.{s.name}" if s.scope else s.name
            it = QListWidgetItem(f"{name}  [{s.width}]")
            it.setData(Qt.UserRole, s.id)
            self.list.addItem(it)
        # 默认选前 8 个
        for i in range(min(8, self.list.count())):
            self.list.item(i).setSelected(True)
        self.info.setText(f"信号 {len(self.wf.signals)} 个，时间范围 0..{self.wf.end_time} {self.wf.timescale}")
        self._refresh_canvas()

    def _refresh_canvas(self):
        if not self.wf:
            return
        ids = [it.data(Qt.UserRole) for it in self.list.selectedItems()]
        self.canvas.set_waveform(self.wf, ids)
