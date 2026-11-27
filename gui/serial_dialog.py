"""串口终端：打开串口、收发数据。

用 pyserial（已打包在 .pylib 里）+ QTimer 轮询。
"""
from __future__ import annotations

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QFont, QTextCursor
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QComboBox, QPushButton, QLabel,
    QPlainTextEdit, QLineEdit, QCheckBox,
)

try:
    import serial
    import serial.tools.list_ports
    HAS_SERIAL = True
except ImportError:
    HAS_SERIAL = False


BAUDRATES = ["9600", "19200", "38400", "57600", "115200", "230400", "460800", "921600"]


class SerialDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("串口终端 / Serial Terminal")
        self.resize(800, 600)
        self.ser = None
        self.timer = QTimer(self)
        self.timer.setInterval(30)
        self.timer.timeout.connect(self._poll)
        self._build_ui()
        self._refresh_ports()

    def _build_ui(self):
        v = QVBoxLayout(self)

        # 顶部：端口/波特率/连接
        h = QHBoxLayout()
        h.addWidget(QLabel("端口:"))
        self.port_combo = QComboBox()
        self.port_combo.setMinimumWidth(200)
        h.addWidget(self.port_combo)

        btn_refresh = QPushButton("刷新")
        btn_refresh.clicked.connect(self._refresh_ports)
        h.addWidget(btn_refresh)

        h.addWidget(QLabel("波特率:"))
        self.baud_combo = QComboBox()
        self.baud_combo.addItems(BAUDRATES)
        self.baud_combo.setCurrentText("115200")
        h.addWidget(self.baud_combo)

        self.btn_connect = QPushButton("打开")
        self.btn_connect.clicked.connect(self._toggle)
        h.addWidget(self.btn_connect)
        h.addStretch(1)
        v.addLayout(h)

        # 显示区
        self.display = QPlainTextEdit()
        self.display.setReadOnly(True)
        self.display.setFont(QFont("Menlo", 12))
        self.display.setStyleSheet("background: #1e1e1e; color: #d4d4d4;")
        v.addWidget(self.display)

        # 发送区
        h2 = QHBoxLayout()
        self.send_edit = QLineEdit()
        self.send_edit.setPlaceholderText("输入要发送的内容，回车或点发送")
        self.send_edit.returnPressed.connect(self._send)
        h2.addWidget(self.send_edit)
        self.hex_check = QCheckBox("HEX")
        h2.addWidget(self.hex_check)
        btn_send = QPushButton("发送")
        btn_send.clicked.connect(self._send)
        h2.addWidget(btn_send)
        btn_clear = QPushButton("清空")
        btn_clear.clicked.connect(self.display.clear)
        h2.addWidget(btn_clear)
        v.addLayout(h2)

        # 状态
        self.status = QLabel("未连接")
        v.addWidget(self.status)

    def _refresh_ports(self):
        self.port_combo.clear()
        if not HAS_SERIAL:
            self.status.setText("pyserial 未安装")
            return
        ports = serial.tools.list_ports.comports()
        for p in ports:
            self.port_combo.addItem(f"{p.device} — {p.description}", p.device)
        if not ports:
            self.port_combo.addItem("（没有检测到串口）", None)
            self.status.setText("没有检测到串口设备")
        else:
            self.status.setText(f"检测到 {len(ports)} 个串口")

    def _toggle(self):
        if self.ser and self.ser.is_open:
            self._close()
        else:
            self._open()

    def _open(self):
        if not HAS_SERIAL:
            self.status.setText("pyserial 未安装")
            return
        dev = self.port_combo.currentData()
        if not dev:
            self.status.setText("没有可用的串口")
            return
        try:
            self.ser = serial.Serial(dev, int(self.baud_combo.currentText()), timeout=0.05)
            self.timer.start()
            self.btn_connect.setText("关闭")
            self.status.setText(f"已连接 {dev} @ {self.baud_combo.currentText()}")
            self.display.appendPlainText(f"=== 已连接 {dev} @ {self.baud_combo.currentText()} ===")
        except Exception as e:
            self.status.setText(f"打开失败: {e}")
            self.ser = None

    def _close(self):
        self.timer.stop()
        if self.ser:
            try:
                self.ser.close()
            except Exception:
                pass
            self.ser = None
        self.btn_connect.setText("打开")
        self.status.setText("未连接")
        self.display.appendPlainText("=== 已断开 ===")

    def _poll(self):
        if not (self.ser and self.ser.is_open):
            return
        try:
            n = self.ser.in_waiting
            if n:
                data = self.ser.read(n)
                text = data.decode("utf-8", "replace")
                self.display.moveCursor(QTextCursor.End)
                self.display.insertPlainText(text)
                self.display.moveCursor(QTextCursor.End)
        except Exception as e:
            self.status.setText(f"读取错误: {e}")
            self._close()

    def _send(self):
        if not (self.ser and self.ser.is_open):
            return
        text = self.send_edit.text()
        if not text:
            return
        try:
            if self.hex_check.isChecked():
                data = bytes.fromhex(text.replace(" ", ""))
            else:
                data = text.encode("utf-8")
            self.ser.write(data)
        except Exception as e:
            self.status.setText(f"发送失败: {e}")
        self.send_edit.clear()

    def closeEvent(self, event):
        self._close()
        super().closeEvent(event)
