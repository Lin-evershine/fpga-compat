"""带语法检查的 Verilog 编辑器。

- 自动检查：文本变化后 600ms 防抖触发（像 Vivado）
- 红色波浪线标错误行
- 鼠标悬停在错误行显示提示
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QTimer, Qt, QEvent, QPoint, QRect, QSize
from PySide6.QtGui import (
    QSyntaxHighlighter, QTextCharFormat, QColor, QFont, QTextCursor,
)
from PySide6.QtCore import QStringListModel
from PySide6.QtWidgets import QPlainTextEdit, QToolTip, QTextEdit, QWidget, QCompleter

from gui.syntax import check_file, check_project


class VerilogHighlighter(QSyntaxHighlighter):
    """Verilog 基础语法高亮 + 关键字。"""

    KEYWORDS = (
        "module endmodule input output inout wire reg assign always initial "
        "if else case endcase begin end for while repeat forever function task "
        "posedge negedge or and not parameter localparam integer genvar generate "
        "endgenerate default unique casez casex signed unsigned"
    ).split()

    def __init__(self, doc):
        super().__init__(doc)
        self.fmt_kw = QTextCharFormat()
        self.fmt_kw.setForeground(QColor("#0a7d8c"))
        self.fmt_kw.setFontWeight(QFont.Bold)

        self.fmt_num = QTextCharFormat()
        self.fmt_num.setForeground(QColor("#8a2be2"))

        self.fmt_comment = QTextCharFormat()
        self.fmt_comment.setForeground(QColor("#6a9955"))

        self.fmt_string = QTextCharFormat()
        self.fmt_string.setForeground(QColor("#ce9178"))

    def highlightBlock(self, text: str):
        import re
        for kw in self.KEYWORDS:
            for m in re.finditer(rf"\b{kw}\b", text):
                self.setFormat(m.start(), len(kw), self.fmt_kw)
        # 数字
        for m in re.finditer(r"\b\d+['hbd]\w+|\b\d+\b", text):
            self.setFormat(m.start(), m.end() - m.start(), self.fmt_num)
        # 注释 //
        idx = text.find("//")
        if idx >= 0:
            self.setFormat(idx, len(text) - idx, self.fmt_comment)
        # 字符串
        for m in re.finditer(r'"[^"]*"', text):
            self.setFormat(m.start(), m.end() - m.start(), self.fmt_string)


class LineNumberArea(QWidget):
    """编辑器左侧行号栏。"""

    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor

    def sizeHint(self):
        return QSize(self.editor.line_number_width(), 0)

    def paintEvent(self, event):
        self.editor.paint_line_numbers(event)


class CodeEditor(QPlainTextEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.line_area = LineNumberArea(self)
        self.blockCountChanged.connect(self.update_line_area_width)
        self.updateRequest.connect(self.update_line_area)
        self.cursorPositionChanged.connect(self.highlight_current_line)
        self.update_line_area_width(0)
        self.highlight_current_line()
        self.file_path: Path | None = None
        self.project_dir: Path | None = None
        self.root_dir: Path | None = None
        self.errors: list[dict] = []      # [{line, msg}]

        self.highlighter = VerilogHighlighter(self.document())

        # 防抖定时器
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(600)
        self.timer.timeout.connect(self.run_check)
        self.textChanged.connect(self.timer.start)

        self.setMouseTracking(True)

        # 自动补全：Verilog 关键字 + 当前文件里的标识符
        self._completer = QCompleter(self)
        self._completer.setCaseSensitivity(Qt.CaseInsensitive)
        self._completer.setWidget(self)
        self._completer.setCompletionMode(QCompleter.PopupCompletion)
        self._completer.activated.connect(self._insert_completion)


    def line_number_width(self) -> int:
        digits = max(2, len(str(self.blockCount())))
        return 12 + self.fontMetrics().horizontalAdvance("9") * digits

    def update_line_area_width(self, _=0):
        self.setViewportMargins(self.line_number_width(), 0, 0, 0)

    def update_line_area(self, rect, dy):
        if dy:
            self.line_area.scroll(0, dy)
        else:
            self.line_area.update(0, rect.y(), self.line_area.width(), rect.height())
        if rect.contains(self.viewport().rect()):
            self.update_line_area_width()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        cr = self.contentsRect()
        self.line_area.setGeometry(QRect(cr.left(), cr.top(),
                                         self.line_number_width(), cr.height()))

    def paint_line_numbers(self, event):
        from PySide6.QtGui import QPainter, QColor
        painter = QPainter(self.line_area)
        painter.fillRect(event.rect(), QColor("#f5f5f5"))
        painter.setPen(QColor("#888888"))

        block = self.firstVisibleBlock()
        block_num = block.blockNumber()
        top = round(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
        bottom = top + round(self.blockBoundingRect(block).height())

        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                painter.drawText(0, top, self.line_area.width() - 4,
                                 self.fontMetrics().height(),
                                 Qt.AlignRight | Qt.AlignTop,
                                 str(block_num + 1))
            block = block.next()
            top = bottom
            bottom = top + round(self.blockBoundingRect(block).height())
            block_num += 1

    def highlight_current_line(self):
        if self.isReadOnly():
            return
        sel = QTextEdit.ExtraSelection()
        sel.format.setBackground(QColor("#eef4ff"))
        sel.format.setProperty(QTextCharFormat.FullWidthSelection, True)
        sel.cursor = self.textCursor()
        sel.cursor.clearSelection()
        cur = getattr(self, "_error_sels", [])
        self.setExtraSelections([sel] + cur)

    def _word_list(self) -> list[str]:
        from gui.symbols import parse_text
        from pathlib import Path
        words = set("""
        module endmodule input output inout wire reg logic assign always initial
        if else case endcase begin end for while repeat forever function task
        posedge negedge parameter localparam integer generate endgenerate
        signed unsigned default unique casez casex
        """.split())
        try:
            txt = self.toPlainText()
            mods = parse_text(txt, Path(self.file_path.name if self.file_path else "x.v"))
            for ms in mods:
                for sym in ms.symbols:
                    words.add(sym.name)
        except Exception:
            pass
        return sorted(words)

    def _insert_completion(self, text: str):
        cursor = self.textCursor()
        prefix = self._completer.completionPrefix()
        cursor.movePosition(QTextCursor.Left, QTextCursor.KeepAnchor, len(prefix))
        cursor.insertText(text)
        self.setTextCursor(cursor)

    def _update_completer(self, text_under_cursor: str):
        if len(text_under_cursor) < 2:
            self._completer.popup().hide()
            return
        words = self._word_list()
        self._completer.model()  # ensure model
        self._completer.setModel(QStringListModel(words, self._completer))
        self._completer.setCompletionPrefix(text_under_cursor)
        if self._completer.completionCount() == 0:
            self._completer.popup().hide()
            return
        rect = self.cursorRect()
        rect.setWidth(self._completer.popup().sizeHintForColumn(0) + 20)
        self._completer.complete(rect)

    def keyPressEvent(self, event):
        """回车自动缩进 + 自动补全。"""
        if self._completer.popup().isVisible():
            if event.key() in (Qt.Key_Enter, Qt.Key_Return, Qt.Key_Escape, Qt.Key_Tab):
                event.ignore()
                return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            cursor = self.textCursor()
            block = cursor.block()
            text = block.text()
            indent = len(text) - len(text.lstrip(" \t"))
            # 如果光标在行首，不缩进
            pos_in_block = cursor.positionInBlock()
            if pos_in_block <= indent:
                indent = pos_in_block
            self.insertPlainText("\n" + " " * indent)
            return
        super().keyPressEvent(event)
        # 补全触发：字母/数字/下划线
        tc = self.textCursor()
        block = tc.block().text()
        pos = tc.positionInBlock()
        i = pos - 1
        while i >= 0 and (block[i].isalnum() or block[i] == "_"):
            i -= 1
        prefix = block[i + 1:pos]
        if event.text() and (event.text()[-1].isalnum() or event.text() == "_"):
            self._update_completer(prefix)

    def set_root(self, root: Path | None):
        self.root_dir = root

    def set_project(self, project_dir: Path | None):
        self.project_dir = project_dir

    def set_file(self, path: Path | None, text: str):
        self.file_path = path
        self.blockSignals(True)
        self.setPlainText(text)
        self.blockSignals(False)
        self.timer.stop()
        self.run_check()

    def run_check(self):
        if not self.file_path or not self.file_path.exists():
            self._clear_errors()
            return
        # 先把编辑器内容写回文件（否则检查的是磁盘旧内容）
        try:
            self.file_path.write_text(self.toPlainText(), encoding="utf-8")
        except OSError:
            self._clear_errors()
            return
        if self.project_dir and self.project_dir.exists():
            errs = check_project(self.project_dir, self.root_dir)
        else:
            errs = check_file(self.file_path, self.root_dir)
        # 只保留有行号的错误
        self.errors = [e for e in errs if e.get("line", 0) > 0]
        self._error_sels = []
        self._apply_marks()

    def _clear_errors(self):
        self.errors = []
        self._error_sels = []
        self.highlight_current_line()   # 保留当前行高亮

    def _apply_marks(self):
        sels = []
        for e in self.errors:
            line_no = e["line"] - 1
            block = self.document().findBlockByNumber(line_no)
            if not block.isValid():
                continue
            cursor = QTextCursor(block)
            cursor.select(QTextCursor.LineUnderCursor)
            sel = QTextEdit.ExtraSelection()
            fmt = QTextCharFormat()
            fmt.setUnderlineStyle(QTextCharFormat.WaveUnderline)
            fmt.setUnderlineColor(Qt.red)
            sel.format = fmt
            sel.cursor = cursor
            sels.append(sel)
        self._error_sels = sels
        self.highlight_current_line()

    def mouseMoveEvent(self, event):
        pos = event.pos()
        cursor = self.cursorForPosition(pos)
        line_no = cursor.blockNumber() + 1
        for e in self.errors:
            if e["line"] == line_no:
                QToolTip.showText(self.mapToGlobal(pos), f"第 {line_no} 行: {e['msg']}", self)
                break
        else:
            QToolTip.hideText()
        super().mouseMoveEvent(event)
