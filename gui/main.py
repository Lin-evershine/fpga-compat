"""FPGA Compat 主窗口。

布局模仿 Vivado：
- 菜单栏（文件/编辑/工程/工具/帮助）
- 工具栏（新建/打开/构建/烧录）
- 左侧工程树
- 右侧编辑器（占位）
- 底部日志
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

# 允许直接运行 gui/main.py（把项目根加入 sys.path）
# 兼容源码运行和 PyInstaller 打包后的 .app
if getattr(sys, "frozen", False):
    # 打包后：__file__ 在 .app/Contents/MacOS/，数据在 Contents/Resources/
    _ROOT = Path(sys._MEIPASS) if hasattr(sys, "_MEIPASS") else Path(sys.executable).parent
    # 工具链在 .app 外面（同目录）
    _APP_DIR = Path(sys.executable).parent.parent.parent.parent  # .app 所在目录
else:
    _ROOT = Path(__file__).resolve().parent.parent
    _APP_DIR = _ROOT
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

def _find_tools():
    """找工具链目录（不硬编码路径）。

    优先级：
    1. 环境变量 FPGA_COMPAT_TOOLS
    2. .app 旁边的 tools/
    3. 项目内 tools/（内部打包）
    4. 项目上一级（开发时）
    """
    env = os.environ.get("FPGA_COMPAT_TOOLS")
    if env and Path(env).exists():
        return Path(env)
    # .app 内：Contents/Resources/tools（_ROOT 是 Contents/Frameworks）
    candidates = [
        _ROOT.parent / "Resources" / "tools",   # .app/Contents/Resources/tools
        _APP_DIR / "tools",
        _ROOT / "tools",
    ]
    for cand in candidates:
        if cand.exists():
            return cand
    return _ROOT.parent


TOOLS = _find_tools()

from PySide6.QtCore import (Qt, QProcess, QSize, QEvent, QThread, QTimer,
                            Signal, QUrl)
from PySide6.QtGui import QAction, QIcon, QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QTreeWidget, QTreeWidgetItem, QTextEdit, QTextBrowser, QSplitter,
    QFileDialog, QMessageBox, QLabel, QPushButton, QTabWidget, QPlainTextEdit,
    QDialog, QToolButton, QMenu, QMenuBar, QFrame,
    QTableWidget, QTableWidgetItem, QHeaderView, QDialogButtonBox, QCheckBox,
    QProgressDialog,
)

ROOT = Path(__file__).resolve().parent.parent

from compat import replacements as replacements_mod
from gui.editor import CodeEditor
from gui.i18n import t, set_lang, current_lang, LANG_NAMES, log_pair



class CollapsibleBar(QWidget):
    """折叠工具栏：横排标题，悬停弹出下拉菜单（竖排）。"""

    def __init__(self, title: str, actions, parent=None):
        super().__init__(parent)
        self.title = title
        self.actions = actions
        self.setMinimumHeight(24)
        self.setMaximumHeight(24)
        self.setStyleSheet("""
            CollapsibleBar { background: #f7f7f7; border-bottom: 1px solid #e0e0e0; }
        """)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 0, 2, 0)
        lay.setSpacing(0)

        self.btn = QToolButton()
        self.btn.setText(title)
        self.btn.setPopupMode(QToolButton.InstantPopup)
        self.btn.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.btn.setStyleSheet("QToolButton { padding: 1px 10px; font-size: 12px; font-weight: bold; border: none; }")
        menu = QMenu(self)
        for a in actions:
            menu.addAction(a)
        self.btn.setMenu(menu)
        # 悬停自动弹出
        self.btn.installEventFilter(self)
        lay.addWidget(self.btn)
        lay.addStretch(1)

    def eventFilter(self, obj, event):
        if obj is self.btn:
            if event.type() == QEvent.Enter:
                # 关掉其他栏的菜单，然后弹出自己的
                win = self.window()
                for bar in getattr(win, "_all_bars", []):
                    if bar is not self and bar.btn.menu().isVisible():
                        bar.btn.menu().hide()
                # popup 不阻塞，菜单显示时鼠标还能移到别处
                pos = self.btn.mapToGlobal(self.btn.rect().bottomLeft())
                self.btn.menu().popup(pos)
            elif event.type() == QEvent.Leave:
                # 鼠标离开按钮时延迟关闭（给菜单留出进入时间）
                from PySide6.QtCore import QTimer
                QTimer.singleShot(150, self._maybe_close_menu)
        return super().eventFilter(obj, event)

    def _maybe_close_menu(self):
        """鼠标既不在按钮上也不在菜单上时关闭菜单。"""
        from PySide6.QtGui import QCursor
        from PySide6.QtCore import QPoint
        menu = self.btn.menu()
        if not menu.isVisible():
            return
        cursor = QCursor.pos()
        on_btn = self.btn.rect().contains(self.btn.mapFromGlobal(cursor))
        on_menu = menu.rect().contains(menu.mapFromGlobal(cursor))
        if not on_btn and not on_menu:
            menu.hide()
class _BramFixDialog(QDialog):
    """逐条勾选要自动修复的「复位清零循环」。

    每一项单独一行、单独勾选——因为静态审查可能有漏判，
    个别项可能不该删，必须让用户逐条确认。
    """

    def __init__(self, items, parent=None):
        super().__init__(parent)
        self.setWindowTitle("发现 BRAM 阻塞写法")
        self.resize(820, 420)
        self._items = list(items)

        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(
            f"检测到 {len(self._items)} 处「复位初始化长循环」"
            "（复位时用 for 循环遍历整个存储阵列清零）。\n"
            "它们会让存储器无法映射成 BRAM：触发器数量暴涨、布局布线变慢甚至失败。\n"
            "勾选要自动删除的项（会先备份为 *.bak_bram，可随时还原）："))

        self.table = QTableWidget(len(self._items), 4)
        self.table.setHorizontalHeaderLabels(["修复", "位置", "存储器", "审查结论"])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.Stretch)
        # 用真正的 QCheckBox 控件：QTableWidgetItem 的原生 checkbox 在
        # macOS 风格下会只渲染第一行，必须用 setCellWidget 才稳定显示。
        self._checks: list[QCheckBox] = []
        for row, it in enumerate(self._items):
            holder = QWidget()
            hb = QHBoxLayout(holder)
            hb.setContentsMargins(0, 0, 0, 0)
            hb.setAlignment(Qt.AlignCenter)
            cb = QCheckBox()
            cb.setChecked(True)
            hb.addWidget(cb)
            self.table.setCellWidget(row, 0, holder)
            self._checks.append(cb)
            self.table.setItem(row, 1, QTableWidgetItem(f"{it.file.name}:{it.line}"))
            self.table.setItem(row, 2,
                                QTableWidgetItem(f"{it.mem_name}[0..{it.depth_expr})"))
            self.table.setItem(row, 3, QTableWidgetItem(it.reason))
        self.table.setRowHeight(0, max(self.table.rowHeight(0), 30))
        lay.addWidget(self.table)

        warn = QLabel(
            "⚠️ 该审查基于静态模式匹配，可能有漏洞。"
            "拿不准的项请取消勾选，改用手工确认。")
        warn.setStyleSheet("color: #b45309; padding: 4px 0;")
        lay.addWidget(warn)

        btns = QHBoxLayout()
        all_btn = QPushButton("全选")
        all_btn.clicked.connect(lambda: self._set_all(True))
        none_btn = QPushButton("全不选")
        none_btn.clicked.connect(lambda: self._set_all(False))
        btns.addWidget(all_btn)
        btns.addWidget(none_btn)
        btns.addStretch()
        bb = QDialogButtonBox()
        fix_btn = bb.addButton("修复勾选项", QDialogButtonBox.AcceptRole)
        fix_btn.setDefault(True)
        skip_btn = bb.addButton("全部跳过", QDialogButtonBox.RejectRole)
        skip_btn.setToolTip("不改任何文件，稍后自己手工处理")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        btns.addWidget(bb)
        lay.addLayout(btns)

    def _set_all(self, on: bool):
        for cb in self._checks:
            cb.setChecked(on)

    def selected(self) -> list:
        """返回勾选的项（按表格顺序）。"""
        return [it for it, cb in zip(self._items, self._checks)
                if cb.isChecked()]


class _UpdateDownloadWorker(QThread):
    """后台下载 + 解压新的 .app（不阻塞 UI）。"""

    progress = Signal(int, int)      # (已下载字节, 总字节)
    done = Signal(object)            # 解压出的 .app 路径
    failed = Signal(str)

    def __init__(self, info, dest: Path, work_dir: Path, parent=None):
        super().__init__(parent)
        self._info = info
        self._dest = dest
        self._work = work_dir

    def run(self):
        from compat import updater
        try:
            updater.download_asset(
                self._info, self._dest,
                progress=lambda d, t: self.progress.emit(d, t))
            if self.isInterruptionRequested():
                return
            app = updater.extract_app(self._dest, self._work / "stage")
            self.done.emit(app)
        except Exception as exc:                 # noqa: BLE001
            self.failed.emit(str(exc))


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("FPGA Compat — 开源 FPGA 工具链")
        self.resize(1280, 820)
        self.project_root: Path | None = None
        self.project_config = None
        self.current_file: Path | None = None
        self.top_module: str | None = None
        from compat.config import get as _cfg
        self.board_id: str = _cfg("board")
        self.proc: QProcess | None = None

        self._build_actions()
        self._build_menu()
        self._build_central()
        self.statusBar().showMessage("就绪")
        self._check_toolchain()

    # ---------- UI 构建 ----------
    def _build_actions(self):
        self.act_new_file = QAction(t("new_file"), self, shortcut="Ctrl+Shift+N", triggered=self.on_new_file)
        self.act_open_file = QAction(t("open_file"), self, shortcut="Ctrl+Shift+O", triggered=self.on_open_file)
        self.act_save = QAction(t("save"), self, shortcut="Ctrl+S", triggered=self.on_save)
        self.act_new = QAction(t("new_project"), self, shortcut="Ctrl+N", triggered=self.on_new)
        self.act_open = QAction(t("open_project"), self, shortcut="Ctrl+O", triggered=self.on_open)
        self.act_flash = QAction(t("flash"), self, shortcut="F8", triggered=self.on_flash)
        self.act_ip = QAction(t("ip_config"), self, triggered=self.on_ip)
        self.act_check = QAction(t("check_syntax"), self, shortcut="F6", triggered=self.on_check_syntax)
        self.act_sim = QAction(t("simulate"), self, shortcut="F5", triggered=self.on_sim)
        self.act_synth = QAction(t("synthesize"), self, shortcut="Ctrl+F7", triggered=self.on_synth)
        self.act_bit = QAction(t("gen_bit"), self, shortcut="Ctrl+B", triggered=self.on_genbit)
        self.act_top = QAction(t("set_top"), self, triggered=self.on_set_top)
        self.act_xpr = QAction(t("export_xpr"), self, triggered=self.on_export_xpr)
        self.act_report = QAction(t("resource_report"), self, triggered=self.on_report)
        self.act_wave = QAction(t("waveform"), self, triggered=self.on_wave)
        self.act_serial = QAction("串口终端", self, triggered=self.on_serial)
        self.act_gen_tb = QAction(t("gen_tb"), self, triggered=self.on_gen_tb)
        self.act_add_file = QAction(t("add_file"), self, triggered=self.on_add_file)
        self.act_rm_file = QAction(t("remove_file"), self, triggered=self.on_remove_file)
        self.act_quit = QAction(t("quit"), self, shortcut="Ctrl+Q", triggered=self.close)
        self.act_help = QAction(t("help"), self, shortcut="F1", triggered=self.on_help)
        self.act_update = QAction("检查更新…", self,
                                  triggered=lambda: self._check_updates(manual=True))
        self.act_lang_zh = QAction("中文", self, triggered=lambda: self.on_set_lang("zh"))
        self.act_lang_en = QAction("English", self, triggered=lambda: self.on_set_lang("en"))
        # action -> i18n key（切换语言时重设文本）
        self._act_keys = {
            self.act_serial: "serial",
            self.act_new_file: "new_file", self.act_open_file: "open_file",
            self.act_save: "save", self.act_new: "new_project", self.act_open: "open_project",
            self.act_add_file: "add_file", self.act_rm_file: "remove_file",
            self.act_gen_tb: "gen_tb", self.act_top: "set_top", self.act_ip: "ip_config",
            self.act_xpr: "export_xpr", self.act_check: "check_syntax", self.act_sim: "simulate",
            self.act_wave: "waveform", self.act_synth: "synthesize", self.act_bit: "gen_bit",
            self.act_report: "resource_report", self.act_flash: "flash",
            self.act_quit: "quit", self.act_help: "help",
        }

    def _build_menu(self):
        mb = self.menuBar()
        mb.setNativeMenuBar(True)
        mb.setStyleSheet("QMenuBar { background: #f7f7f7; } QMenuBar::item { padding: 3px 12px; }")
        m_file = mb.addMenu(t("menu_file"))
        m_file.addActions([self.act_new_file, self.act_open_file, self.act_save])
        m_file.addSeparator()
        m_file.addAction(self.act_quit)

        m_edit = mb.addMenu(t("menu_edit"))
        m_edit.addAction(QAction(t("undo"), self, shortcut="Ctrl+Z"))

        m_proj = mb.addMenu(t("menu_project"))
        m_proj.addActions([self.act_new, self.act_open])
        m_proj.addSeparator()
        m_proj.addAction(self.act_gen_tb)
        m_proj.addActions([self.act_add_file, self.act_rm_file])
        m_proj.addSeparator()
        m_proj.addAction(self.act_top)
        m_proj.addAction(self.act_xpr)
        m_proj.addAction(self.act_ip)

        m_tool = mb.addMenu(t("menu_impl"))
        m_tool.addActions([self.act_check, self.act_sim, self.act_wave, self.act_serial])
        m_tool.addSeparator()
        m_tool.addActions([self.act_synth, self.act_bit, self.act_report])
        m_tool.addSeparator()
        m_tool.addActions([self.act_flash])

        m_help = mb.addMenu(t("menu_help"))
        m_help.addAction(self.act_help)
        m_help.addAction(self.act_update)
        m_lang = m_help.addMenu(t("menu_lang"))
        m_lang.addAction(self.act_lang_zh)
        m_lang.addAction(self.act_lang_en)
        m_help.addAction(QAction(t("about"), self))


    def _build_central(self):
        splitter = QSplitter(Qt.Horizontal)

        # 左：工程树 + 大纲（标签页）
        self.left_tabs = QTabWidget()
        self.tree = QTreeWidget()
        self.tree.setHeaderLabel("工程")
        self.tree.itemDoubleClicked.connect(self.on_tree_double)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.on_tree_context)
        self.left_tabs.addTab(self.tree, "工程")

        self.outline = QTreeWidget()
        self.outline.setHeaderLabel("符号")
        self.outline.itemDoubleClicked.connect(self.on_outline_double)
        self.left_tabs.addTab(self.outline, "大纲")
        splitter.addWidget(self.left_tabs)

        # 右：编辑器 + 日志（垂直分割）
        right = QSplitter(Qt.Vertical)
        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.tabCloseRequested.connect(self._close_tab)
        self.tabs.currentChanged.connect(self._on_tab_changed)
        right.addWidget(self.tabs)

        self.log = QTextBrowser()
        self.log.setOpenExternalLinks(False)
        self.log.anchorClicked.connect(self._on_log_link)
        self.log.append("[FPGA Compat] 就绪。打开工程开始。")

        self._update_worker = None
        # 启动 2.5 秒后检查更新（不阻塞启动，也不打扰立即操作）
        QTimer.singleShot(2500, lambda: self._check_updates(manual=False))
        right.addWidget(self.log)
        right.setSizes([600, 200])

        splitter.addWidget(right)
        splitter.setSizes([300, 980])

        # 窗口内折叠菜单（QMenuBar，保存 self 引用防止被回收）
        tb_row = QWidget()
        tb_row.setStyleSheet("QWidget { background: #f7f7f7; }")
        th = QHBoxLayout(tb_row)
        th.setContentsMargins(0, 0, 0, 0)
        th.setSpacing(0)
        self.inner_menu = QMenuBar(tb_row)
        self.inner_menu.setNativeMenuBar(False)
        self.inner_menu.setStyleSheet(
            "QMenuBar { background: #f7f7f7; }"
            "QMenuBar::item { padding: 2px 14px; }"
            "QMenuBar::item:selected { background: #0a84ff; color: white; }"
            "QMenuBar::item:pressed { background: #0a84ff; color: white; }"
            "QMenu { background: white; border: 1px solid #d0d0d0; }"
            "QMenu::item { padding: 4px 24px; }"
            "QMenu::item:selected { background: #0a84ff; color: white; }")
        mf = self.inner_menu.addMenu("📄 文件")
        mf.addActions([self.act_new_file, self.act_open_file, self.act_save])
        mp = self.inner_menu.addMenu("📁 工程")
        mp.addActions([self.act_new, self.act_open, self.act_add_file, self.act_rm_file,
                       self.act_gen_tb, self.act_top, self.act_ip, self.act_xpr])
        mi = self.inner_menu.addMenu("⚙️ 实现")
        mi.addActions([self.act_check, self.act_sim, self.act_wave, self.act_serial,
                       self.act_synth, self.act_bit, self.act_report, self.act_flash])
        th.addWidget(self.inner_menu)
        th.addStretch(1)

        container = QWidget()
        v = QVBoxLayout(container)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(tb_row)
        v.addWidget(splitter, 1)
        self.setCentralWidget(container)

    # ---------- 文件/工程 ----------
    def on_new(self):
        d = QFileDialog.getExistingDirectory(self, "选择新工程目录")
        if not d:
            return
        root = Path(d)
        (root / "rtl").mkdir(exist_ok=True)
        (root / "constrs").mkdir(exist_ok=True)
        self.project_root = root
        self._xpr_info = None          # 清掉旧工程的文件列表
        self.top_module = "top"
        from compat.xpr import write_xpr
        top = "top"
        xpr = write_xpr(root, top)
        # 重新解析刚生成的 xpr
        from compat.xpr import parse_xpr_files
        try:
            self._xpr_info = parse_xpr_files(xpr)
        except Exception:
            pass
        self._refresh_tree()
        from compat.project import load as _load_cfg
        self.project_config = _load_cfg(root)
        self.project_config.top = top
        from compat.project import save as _save_cfg
        _save_cfg(self.project_config)
        self.log.append(f"[工程] 新建: {root}")
        self.log.append(f"[工程] 已生成 {xpr.name}（顶层暂定 {top}）")

    def on_open(self):
        f, _ = QFileDialog.getOpenFileName(self, "打开工程", str(Path.home()), "Vivado 工程 (*.xpr)")
        if not f:
            return
        from compat.xpr import parse_xpr_files
        # 先清空旧工程状态（解析失败时不能沿用）
        self._xpr_info = None
        self.project_root = None
        self.top_module = None
        self._refresh_tree()
        self.outline.clear()
        try:
            info = parse_xpr_files(Path(f))
            if not info.get("sources") and not info.get("constrs"):
                raise ValueError(
                    "这个 .xpr 里没有可用的源文件（路径可能不对，\n"
                    "或者工程没有添加文件）")
        except Exception as e:
            QMessageBox.warning(self, t("msg_open_failed"), str(e))
            self.log.append(f"[工程] 打开失败: {f} — {e}")
            return
        self.project_root = info["project_dir"]
        self._xpr_info = info
        self.top_module = info.get("top") or None
        # 更新所有已打开编辑器的工程目录
        for i in range(self.tabs.count()):
            w = self.tabs.widget(i)
            if isinstance(w, CodeEditor):
                w.set_root(TOOLS)
                w.set_project(self.project_root)
        self._refresh_tree()
        self._refresh_outline_project()
        from compat.project import load as _load_cfg
        self.project_config = _load_cfg(self.project_root)
        if self.project_config.top:
            # 配置里的顶层可能已失效（改名、删文件、或误存成 IP 生成物）。
            # 直接采用会让综合以错误的模块为顶层，报一屏莫名其妙的端口错误。
            mods = self._project_modules()
            if not mods or self.project_config.top in mods:
                self.top_module = self.project_config.top
            else:
                self.log.append(
                    f"[工程] 配置里的顶层 {self.project_config.top} 在源文件中不存在"
                    f"（现有模块：{', '.join(mods[:6])}…），已忽略")
        self.bar_impl_extra = None
        self.log.append(f"[工程] 打开 {f}")
        self.log.append(f"[工程] 目录={self.project_root} 顶层={self.top_module} part={info.get('part')}")

    def on_new_file(self):
        """新建文件：在当前工程 rtl/ 下创建，或让用户选位置。"""
        start = str(self.project_root / "rtl") if self.project_root else ""
        path, _ = QFileDialog.getSaveFileName(self, "新建文件", start,
                                              "Verilog (*.v *.sv);;约束 (*.xdc);;所有文件 (*)")
        if not path:
            return
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text("", encoding="utf-8")
        self._open_file(Path(path))
        self._manifest_add(Path(path))
        self._refresh_tree()
        self.log.append(f"[文件] 新建 {path}")

    def on_open_file(self):
        start = str(self.project_root) if self.project_root else ""
        path, _ = QFileDialog.getOpenFileName(self, "打开文件", start,
                                              "所有文件 (*);;Verilog (*.v *.sv);;约束 (*.xdc)")
        if path:
            self._open_file(Path(path))

    def on_save(self):
        if not self.current_file:
            QMessageBox.information(self, "提示", t("msg_no_file"))
            return
        try:
            txt = self.editor.toPlainText()
            self.current_file.write_text(txt, encoding="utf-8")
            self.log.append(f"[文件] 保存 {self.current_file}")
            self._refresh_outline(self.current_file, txt)
        except Exception as e:
            QMessageBox.warning(self, t("msg_save_failed"), str(e))

    def _prepare_nextpnr_xdc(self) -> Path | None:
        """生成 nextpnr 用的约束文件（临时目录，不动工程里的 .xdc）。

        - 合并用户所有 .xdc
        - 自动为 clk_wiz 输出补 create_clock（Vivado 会自动建，nextpnr 不会）
        """
        xs = self._project_constrs()
        if not xs:
            return None

        clocks = []
        info = getattr(self, "_xpr_info", None)
        if info:
            from compat.xci import is_clk_wiz, parse_clk_wiz
            ip_clock_ports = {}
            for xci in info.get("ips", []):
                try:
                    if not xci.exists() or not is_clk_wiz(str(xci)):
                        continue
                    parsed = parse_clk_wiz(str(xci))
                except Exception:
                    continue
                if not parsed:
                    continue
                ip_clock_ports[xci.stem] = parsed.get("outputs", [])
            if ip_clock_ports:
                from compat.constraints import find_clock_net
                clocks = find_clock_net(self._project_sources(), ip_clock_ports)

        from compat.constraints import write_temp_xdc
        try:
            path, applied = write_temp_xdc(xs, clocks)
        except Exception as exc:
            self.log.append(f"[约束] 适配失败，直接用原约束：{exc}")
            return xs[0] if len(xs) == 1 else None

        if applied:
            detail = "、".join(f"{c.net}={c.freq_mhz:g}MHz" for c in applied)
            self.log.append(f"[约束] 已为 MMCM 输出补时序：{detail}")
        else:
            self.log.append("[约束] 未发现需要补时序的 MMCM 输出")
        self._temp_xdc = path
        return path

    def _check_bram_blockers(self) -> bool:
        """综合前扫描「复位时用 for 循环清空整个存储阵列」的写法，并可自动修复。

        检测到可安全删除的清零循环时弹窗询问；点「修复」则备份原文件后
        删掉对应行（备份名 *.bak_bram）。返回 True = 继续，False = 用户停止。
        实验数据（lab12）：两个 FIFO 的清零循环让网表多了 18000 个触发器，
        布局布线从 52 秒变成跑不完。
        """
        try:
            from compat.memreset import analyze_project
            sources = [f for f in self._project_sources() if f.suffix in (".v", ".sv")]
            items = [i for i in analyze_project(sources) if i.removable]
        except Exception as exc:
            self.log.append(f"[BRAM] 检查跳过：{exc}")
            return True

        if not items:
            return True

        self.log.append(
            f"[BRAM] 检测到 {len(items)} 处可能的「复位初始化长循环」"
            "——复位时用 for 循环遍历整个存储阵列清零：")
        for it in items:
            self._log_file_link(
                it.file, it.line, f"{it.mem_name}[0..{it.depth_expr})")

        dlg = _BramFixDialog(items, self)
        if dlg.exec() != QDialog.Accepted:
            self.log.append("  已全部跳过（未改任何文件）。")
            self.log.append(
                "  ⚠️ 该审查基于静态模式匹配，可能有漏洞；"
                "若误删，该存储器复位后可能读到未知值。")
            return True

        chosen = dlg.selected()
        if not chosen:
            self.log.append("  没有勾选任何项（未改任何文件）。")
            return True

        from compat.memreset import autofix_file
        total = 0
        for f in {it.file for it in chosen}:
            lines = {it.line for it in chosen if it.file == f}
            bak, n = autofix_file(f, lines)
            if bak and n:
                total += n
                self.log.append(
                    f"  已修复 {f.name}：删除 {n} 行（备份 → {bak.name}）")
        self.log.append(
            f"[BRAM] 共删除 {total} 行，继续综合（触发器数量应大幅减少）。")
        self.log.append(
            "  ⚠️ 该审查基于静态模式匹配，可能有漏洞；"
            "如发现功能异常，用 *.bak_bram 备份还原。")
        return True

    def _check_async_reads(self) -> None:
        """扫描组合异步读的存储阵列（Vivado 可能推成 BRAM 后读晚一拍）。

        只提示不改文件：这是「综合器推断差异」，同一 RTL 在 Yosys 路径
        通常正常、在 Vivado 侧才暴露（BRAM 只有同步读，综合器插寄存器
        把异步读变同步读，下游拿到上一拍的旧值）。
        """
        try:
            from compat.memasyncread import analyze_project
            sources = [f for f in self._project_sources()
                       if f.suffix in (".v", ".sv")]
            items = [i for i in analyze_project(sources)
                     if not i.declared_distributed]
        except Exception as exc:
            self.log.append(f"[BRAM] 异步读检查跳过：{exc}")
            return
        if not items:
            return
        self.log.append(
            f"[BRAM] 另有 {len(items)} 处组合异步读的存储阵列"
            "（Vivado 可能推成 BRAM 后读晚一拍；Yosys 路径通常不受影响）：")
        for it in items:
            self._log_file_link(
                it.file, it.line,
                f"{it.out_name} = {it.mem_name}[{it.index}]")
        self.log.append(
            "  若目标综合器是 Vivado 且出现读旧值/恒 0，给该数组加 "
            '(* ram_style = "distributed" *) 强制 LUTRAM（不改功能语义）。')

    # ---------- 自动更新 ----------

    def _app_bundle(self) -> Path | None:
        """frozen 模式下返回 .app 路径；开发模式返回 None。

        开发模式（python gui/main.py）没有 .app 可替换，只提示去网页下载。
        """
        if not getattr(sys, "frozen", False):
            return None
        for cand in Path(sys.executable).parents:
            if cand.suffix == ".app":
                return cand
        return None

    def _check_updates(self, manual: bool = False) -> None:
        """检查 GitHub Release。

        自动检查（启动时）失败静默；手动检查才提示原因。
        结果缓存 24 小时——未认证 API 限 60 次/小时，频繁重启会撞限流。
        """
        from compat import updater
        from compat import __version__

        if self._update_worker is not None:
            return
        try:
            res = updater.check_latest(use_cache=not manual)
        except Exception as exc:                       # noqa: BLE001
            if manual:
                QMessageBox.warning(self, "检查更新", f"检查失败：{exc}")
            return

        if not res.has_update:
            if manual:
                QMessageBox.information(self, "检查更新",
                                        f"{res.message()}\n\n当前版本 {__version__}")
            return

        info = res.info
        bundle = self._app_bundle()
        if bundle is None:
            if manual:
                QMessageBox.information(
                    self, "发现新版本",
                    f"{info.tag} 可用（当前 {__version__}）。\n\n"
                    f"开发模式下不自动替换，请到网页下载：\n{info.html_url}")
            return

        summary = (info.body or "").strip()
        if len(summary) > 400:
            summary = summary[:400] + "…"

        box = QMessageBox(self)
        box.setWindowTitle("发现新版本")
        box.setIcon(QMessageBox.Information)
        box.setText(f"新版本 {info.tag} 可用（当前 {__version__}）")
        box.setInformativeText(
            f"{summary}\n\n下载大小：{info.size_text()}\n\n"
            "确认后会自动下载、退出并重启为新版本，"
            "不需要手动执行任何命令。")
        btn_install = box.addButton("下载并安装", QMessageBox.AcceptRole)
        btn_web = box.addButton("打开网页", QMessageBox.ActionRole)
        box.addButton("以后再说", QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is btn_web:
            QDesktopServices.openUrl(QUrl(info.html_url))
            return
        if clicked is not btn_install:
            return
        self._start_download(info)

    def _start_download(self, info) -> None:
        """后台下载并在完成后触发替换。"""
        work = Path(tempfile.mkdtemp(prefix="fpga-compat-update-"))
        dest = work / (info.asset_name or "update.tar.gz")

        dlg = QProgressDialog(f"正在下载 {info.tag}…", "取消", 0, 100, self)
        dlg.setWindowTitle("更新")
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.setValue(0)

        worker = _UpdateDownloadWorker(info, dest, work, self)

        def on_progress(done: int, total: int) -> None:
            if total:
                dlg.setValue(int(done * 100 / total))
                dlg.setLabelText(
                    f"正在下载 {info.tag}…  {done / 1048576:.0f} / "
                    f"{total / 1048576:.0f} MB")
            else:
                dlg.setLabelText(f"正在下载 {info.tag}…  {done / 1048576:.0f} MB")

        def on_failed(msg: str) -> None:
            self._update_worker = None
            dlg.close()
            self.log.append(f"[更新] 下载失败：{msg}")
            QMessageBox.warning(self, "下载失败",
                                f"更新下载失败：\n{msg}\n\n"
                                "可以稍后从网页手动下载。")

        def on_done(app_path) -> None:
            self._update_worker = None
            dlg.close()
            self._apply_update(info, Path(app_path))

        worker.progress.connect(on_progress)
        worker.failed.connect(on_failed)
        worker.done.connect(on_done)
        dlg.canceled.connect(worker.requestInterruption)
        # 防被回收：QThread 由属性持有
        self._update_worker = worker
        worker.finished.connect(lambda: setattr(self, "_update_worker", None))
        worker.start()

    def _apply_update(self, info, new_app: Path) -> None:
        """调度「退出后替换 .app」。"""
        from compat import updater

        bundle = self._app_bundle()
        if bundle is None:
            return
        if not updater.writable_in_place(bundle):
            QMessageBox.warning(
                self, "无法自动替换",
                f"当前 App 所在位置不可写：\n{bundle}\n\n"
                f"请手动下载新版本：\n{info.html_url}")
            return
        try:
            script = updater.schedule_replace(bundle, new_app)
        except Exception as exc:                       # noqa: BLE001
            QMessageBox.warning(self, "更新失败", str(exc))
            return

        self.log.append(f"[更新] {info.tag} 已下载完成，退出后自动替换（{script}）")
        QMessageBox.information(
            self, "准备重启",
            "更新已下载完成。\n\n点击确定后应用会退出，"
            "几秒后自动重启为新版本——不需要手动删除 quarantine 属性。")
        QApplication.quit()

    def _prepare_meminit_sources(self, rtl: list[Path]) -> list[Path]:
        """把参数化 $readmemh 固定成绝对路径（临时副本，原文件不动）。

        Yosys 的 $readmemh 在 AST 解析阶段执行，那时层次化参数覆盖还没发生，
        `if (INIT_FILE != "") $readmemh(INIT_FILE, mem)` 会被常数折叠掉——
        BRAM 的 INIT 全零，程序 ROM 空。Vivado 先 elaborate 再综合，没这问题。
        """
        try:
            from compat.meminit import patch_sources
            patched, logs = patch_sources(rtl, self.project_root)
            for line in logs:
                self.log.append(line)
            return patched
        except Exception as exc:
            self.log.append(f"[初始化] $readmemh 路径适配跳过：{exc}")
            return rtl

    def _check_ip_replacements(self) -> bool:
        """实现前检查：有没有可替换但还没生成 .v 的 IP。

        返回 True 表示可以继续，False 表示用户选择停止。
        """
        info = getattr(self, "_xpr_info", None)
        if not info:
            return True
        ips = info.get("ips", [])
        if not ips:
            return True

        from compat.xci import is_blk_mem_gen, is_clk_wiz, is_fifo_generator
        pending = []
        for xci in ips:
            if not xci.exists():
                continue
            v = self._compat_v_path(xci)
            if v.exists() and self._is_our_verilog(v):
                continue    # 已经是本鱼生成的替代品
            if (is_blk_mem_gen(str(xci)) or is_clk_wiz(str(xci))
                    or is_fifo_generator(str(xci))):
                pending.append(xci)

        if not pending:
            return True

        names = "\n".join(f"  • {p.name}" for p in pending)
        r = QMessageBox.question(
            self, "IP 未替换",
            f"发现 {len(pending)} 个可替换但还没生成等价 .v 的 IP：\n\n{names}\n\n"
            "这些 IP 是 Vivado 专有的，开源工具链无法直接综合。\n\n"
            "是 / 一键替换全部\n否 / 停止实现",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
        if r != QMessageBox.Yes:
            self.log.append("[IP] 用户选择停止（有未替换的 IP）")
            return False

        # 一键替换
        ok = 0
        fail = []
        for xci in pending:
            try:
                self._gen_ip_verilog(xci, quiet=True)
                ok += 1
            except Exception as e:
                fail.append(f"{xci.name}: {e}")
        self.log.append(f"[IP] 自动替换 {ok}/{len(pending)} 个")
        if fail:
            QMessageBox.warning(self, "部分失败", "\n".join(fail))
        return True

    @staticmethod
    def _is_our_verilog(v: Path) -> bool:
        """判断 .v 是否由 fpga-compat 生成（而不是 Vivado 的包装）。"""
        try:
            head = v.read_text(encoding="utf-8", errors="replace")[:500]
        except Exception:
            return False
        return "由 fpga-compat 自动生成" in head

    @staticmethod
    def _module_name_of(path: Path) -> str | None:
        """粗读 .v/.sv 的 module 名，用于按模块名去重。

        只认行首（允许前导空白）的 `module <name>`，跳过注释行。
        够用：Vivado/工具生成的文件都是标准写法，不玩花活。
        解析失败返回 None（调用方按「不重复」处理，宁可多读不误删）。
        """
        import re as _re
        try:
            txt = path.read_text(errors="ignore")
        except OSError:
            return None
        for line in txt.splitlines():
            s = line.strip()
            if not s or s.startswith("//") or s.startswith("/*") or s.startswith("*"):
                continue
            m = _re.match(r"\s*module\s+([A-Za-z_][A-Za-z0-9_$]*)", line)
            if m:
                return m.group(1)
        return None

    def _project_sources(self) -> list[Path]:
        """工程源文件：优先 .xpr 列表，否则 rtl/。

        KI-5：必须按**模块名**去重，不能只按路径。
        lab12 这类工程同时有 ip/ 和 lab12.srcs/ip/ 两份同名 clk_wiz_25MHZ.v，
        路径不同但模块名相同，两份都进 Yosys 会报 Re-definition。
        """
        info = getattr(self, "_xpr_info", None)
        if info:
            # .xpr 里的 .v + .xci 旁边生成的 .v（未加入 xpr 的）
            files = []
            seen = set()
            seen_mods = {}
            dup_mods = []

            def _add(path: Path):
                if not (path.exists() and path.suffix in (".v", ".sv")):
                    return
                rp = path.resolve()
                if rp in seen:
                    return
                mod = self._module_name_of(path)
                if mod is not None and mod in seen_mods:
                    dup_mods.append((mod, seen_mods[mod], path))
                    return
                seen.add(rp)
                if mod is not None:
                    seen_mods[mod] = path
                files.append(path)

            for f in list(info.get("sources", [])) + list(info.get("generated", [])):
                _add(f)
            for xci in info.get("ips", []):
                # compat 替代品优先：两者 module 名相同，先到的那份胜出
                for cand in self._ip_verilog_candidates(xci):
                    _add(cand)
            for mod, kept, dropped in dup_mods:
                print(f"[源列表] 跳过重复模块 {mod}: {dropped}（已用 {kept}）")
            if files:
                return files
        rtl = self.project_root / "rtl" if self.project_root else None
        if rtl and rtl.exists():
            return sorted(rtl.glob("*.v")) + sorted(rtl.glob("*.sv"))
        return []

    def _project_tbs(self) -> list[Path]:
        """testbench 文件：优先 .xpr sim 列表，否则 tb/。"""
        info = getattr(self, "_xpr_info", None)
        if info and info.get("sims"):
            return [f for f in info["sims"] if f.exists()]
        tb = self.project_root / "tb" if self.project_root else None
        if tb and tb.exists():
            return sorted(tb.glob("*.v"))
        return []

    def _project_constrs(self) -> list[Path]:
        """约束文件：优先 .xpr 列表，否则 constrs/。"""
        info = getattr(self, "_xpr_info", None)
        if info and info.get("constrs"):
            return [f for f in info["constrs"] if f.exists()]
        c = self.project_root / "constrs" if self.project_root else None
        if c and c.exists():
            return sorted(c.glob("*.xdc"))
        return []

    def _refresh_tree(self):
        """工程树：优先用 .xpr 文件列表，否则扫 rtl/constrs。"""
        self.tree.clear()
        if not self.project_root:
            return
        root_item = QTreeWidgetItem([self.project_root.name])
        self.tree.addTopLevelItem(root_item)

        xpr_info = getattr(self, "_xpr_info", None)
        if xpr_info and (xpr_info.get("sources") or xpr_info.get("constrs")):
            groups = {
                "源文件": [f for f in xpr_info["sources"] if f.exists()],
                "约束": [f for f in xpr_info["constrs"] if f.exists()],
                "仿真": [f for f in xpr_info["sims"] if f.exists()],
                "IP": [f for f in xpr_info["ips"] if f.exists()]
                      + [c for f in xpr_info["ips"]
                         for c in self._ip_verilog_candidates(f) if c.exists()],
            }
            for name, files in groups.items():
                if not files:
                    continue
                node = QTreeWidgetItem([f"{name} ({len(files)})"])
                root_item.addChild(node)
                for f in files:
                    item = QTreeWidgetItem([f.name])
                    item.setData(0, Qt.UserRole, str(f))
                    item.setToolTip(0, str(f))
                    node.addChild(item)
                node.setExpanded(True)
        else:
            # 回退：扫 rtl/、constrs/
            for sub in ("rtl", "constrs", "tb"):
                p = self.project_root / sub
                if not p.exists():
                    continue
                node = QTreeWidgetItem([sub])
                root_item.addChild(node)
                for f in sorted(p.iterdir()):
                    if not f.is_file():
                        continue
                    if f.name.startswith(".") or f.name.endswith((".bak", "~", ".tmp", ".log", ".json", ".fasm", ".frames", ".bit")):
                        continue
                    if sub == "rtl" and f.suffix not in (".v", ".sv", ".vh"):
                        continue
                    if sub == "constrs" and f.suffix != ".xdc":
                        continue
                    item = QTreeWidgetItem([f.name])
                    item.setData(0, Qt.UserRole, str(f))
                    node.addChild(item)
                node.setExpanded(True)
        root_item.setExpanded(True)

    def on_tree_context(self, pos):
        item = self.tree.itemAt(pos)
        if not item:
            return
        path = item.data(0, Qt.UserRole)
        if not path:
            return
        p = Path(path)
        if p.suffix != ".xci":
            return
        menu = QMenu(self)
        act = menu.addAction("生成等价 .v（不加入 .xpr）")
        act.triggered.connect(lambda: self._gen_ip_verilog(p))
        menu.exec(self.tree.mapToGlobal(pos))

    @staticmethod
    def _compat_v_path(xci: Path) -> Path:
        """替代模块的落盘路径：`<IP名>_compat.v`，与 .xci 同目录。

        **不覆盖原名 `<IP名>.v`**：那是 Vivado 从 .xci 生成的顶层包装
        （里面例化 `<IP名>_<impl>.v`，如 clk_wiz 的 `_clk_wiz.v`）。
        覆盖它 = 把 Vivado 的 MMCM 换掉，导出时还得靠备份救回来。
        换成 `_compat` 后缀后两者并存，谁都没被破坏。

        模块名仍是原 IP 名（gen_* 用 xci.stem 当 module 名），
        所以顶层例化不用改。
        """
        return xci.with_name(xci.stem + "_compat.v")

    @classmethod
    def _ip_verilog_candidates(cls, xci: Path) -> list[Path]:
        """该 IP 可能的 Verilog 实现，**按优先级**：compat 替代品在前，Vivado 原生在后。

        为什么顺序重要：两者 module 名相同，同进 yosys 会重定义。
        替代品优先 = 开源链用本鱼的实现；原版只作为「Vivado 生成过」的证据。
        """
        return [cls._compat_v_path(xci), xci.with_suffix(".v")]

    def _write_generated_v(self, xci: Path, code: str,
                           out: Path | None = None) -> Path:
        """写生成模块并登记替换关系。

        **只有写成功才登记**——对不支持的 IP 点一次生成、或在写文件前失败时，
        若先登记会留下一条空记录，让 `has_manifest()` 变真，旧工程的导出
        推断回退永久失效。
        """
        from compat import replacements as _R
        out = out or self._compat_v_path(xci)
        # 顺序：先登记（备份被覆盖的原文件成 .orig），再原子地写。
        #
        # 写用临时文件 + os.replace：中途失败不会把用户原有文件截成半截，
        # 也不会在 manifest/.orig 里留下指向空文件的记录。
        try:
            _R.record(self.project_root, xci, out)
        except Exception as exc:            # 登记失败不影响生成结果
            self.log.append(f"[IP] 替换登记失败（不影响本次生成）：{exc}")
        tmp_out = out.with_name(out.name + ".tmp")
        try:
            tmp_out.write_text(code, encoding="utf-8")
            os.replace(tmp_out, out)
        except OSError as exc:
            tmp_out.unlink(missing_ok=True)
            # 写失败：清掉刚写的记录和备份，保持工程回到替换前的状态
            try:
                _R.forget(self.project_root, xci)
                backup = out.with_name(out.name + ".orig")
                if backup.exists():
                    backup.unlink()
            except Exception:
                pass
            self.log.append(f"[IP] 写入失败，已回滚本次替换：{exc}")
            raise

        # 写成功后再改 .xpr：把 <IP>.xci 及同名的 Vivado 生成物移出，加入本鱼的替代模块。
        # 顺序要紧——先落盘再改 xpr，避免 xpr 指向一个还没写出来的文件。
        self._swap_ip_in_open_xpr(xci, out)
        return out

    def _swap_ip_in_open_xpr(self, xci: Path, compat_v: Path):
        """在工作状态的 .xpr 里做「IP → 替代模块」的条目交换（不碰磁盘文件）。

        失败只告警不抛：工程仍能用（源列表会按 compat 优先收），
        只是 .xpr 里还留着 .xci 条目。
        """
        from compat import xpr as _X
        root = self.project_root
        if not root:
            return
        xpr = root / f"{root.name}.xpr"
        if not xpr.exists():
            cands = sorted(root.glob("*.xpr"))
            if not cands:
                return
            xpr = cands[0]
        try:
            res = _X.swap_ip_in_xpr(xpr, xci, compat_v)
        except Exception as exc:
            self.log.append(f"[IP] 改 .xpr 失败（不影响本次生成）：{exc}")
            return
        removed = res.get("removed") or []
        if removed or res.get("added"):
            parts = []
            if removed:
                parts.append("移出 " + ", ".join(removed))
            if res.get("added"):
                parts.append(f"加入 {compat_v.name}")
            self.log.append(f"[IP] .xpr 条目已更新：{'；'.join(parts)}")

        # .xpr 改了，内存里的快照和文件树必须跟着刷新——
        # 否则界面还显示刚被移出的 .xci / .v，和 .xpr 说的不一致。
        try:
            from compat.xpr import parse_xpr_files
            self._xpr_info = parse_xpr_files(xpr)
            self._refresh_tree()
        except Exception as exc:
            self.log.append(f"[IP] 刷新工程树失败：{exc}")

    def _gen_ip_verilog(self, xci: Path, quiet: bool = False):
        """把 .xci 生成同名同义的 .v，放在它旁边（不进 .xpr）。

        覆盖前先在 .fpga-compat/ 里登记「谁被替换成谁」，导出 Vivado 工程时
        据此精确还原——只靠文件名推断会误删用户手写的同名文件。
        """
        from compat.xci import (is_blk_mem_gen, parse_xci, is_clk_wiz,
                                parse_clk_wiz, is_fifo_generator)
        from compat.bram import generate
        from compat import ip_templates as T

        if is_clk_wiz(str(xci)):
            p = parse_clk_wiz(str(xci))
            try:
                code = T.gen_clk_wiz_multi(
                    xci.stem, p["fin_mhz"], p["outputs"],
                    input_name=p.get("input_name", "clk_in1"),
                    reset_name=p.get("reset_name", "reset"),
                    reset_active_low=p.get("reset_active_low", False))
            except Exception as e:
                QMessageBox.warning(self, "生成失败", f"clk_wiz 转换失败：{e}")
                return
            out = self._compat_v_path(xci)
            self._write_generated_v(xci, code, out)
            info = getattr(self, "_xpr_info", None)
            if info is not None:
                gens = info.setdefault("generated", [])
                if out not in gens:
                    gens.append(out)
            outs = ", ".join(f"{o['name']}={o['fout_mhz']:.0f}MHz" for o in p["outputs"])
            self.log.append(f"[IP] clk_wiz {xci.stem}: {p['fin_mhz']:.0f}MHz -> {outs}")
            self._refresh_tree()
            QMessageBox.information(self, "完成",
                f"已生成 {out.name}\n\n{p['fin_mhz']:.0f}MHz -> {outs}\n"
                f"（用 MMCME2_BASE 原语，时序和原 IP 接近）")
            return

        if is_fifo_generator(str(xci)):
            from compat.xci import parse_fifo_generator
            fp = parse_fifo_generator(str(xci))
            if not fp:
                QMessageBox.warning(self, "生成失败", "无法从 .xci 解析 FIFO 参数")
                return
            try:
                code = T.gen_fifo(xci.stem, width=fp["width"], depth=fp["depth"],
                                  fwft=fp["fwft"], async_clk=not fp["sync"])
            except Exception as e:
                QMessageBox.warning(self, "生成失败", str(e))
                return
            out = self._compat_v_path(xci)
            self._write_generated_v(xci, code, out)
            info = getattr(self, "_xpr_info", None)
            if info is not None:
                gens = info.setdefault("generated", [])
                if out not in gens:
                    gens.append(out)
            self.log.append(f"[IP] fifo {xci.stem}: {fp['width']}x{fp['depth']} -> {out.name}")
            self._refresh_tree()
            if not quiet:
                QMessageBox.information(self, "完成",
                    f"已生成 {out.name}（{fp['width']} 位 x {fp['depth']} 深）")
            return

        if not is_blk_mem_gen(str(xci)):
            QMessageBox.information(self, "提示", "这个 IP 暂时不支持自动生成（支持 RAM/ROM/clk_wiz）")
            return
        try:
            p = parse_xci(str(xci))
            init_hex = None
            if p.init_file_name and p.init_file_name != "no_coe_file_loaded":
                # 找 .coe 并转 .hex
                coe_name = Path(p.init_file_name).name
                coe_path = None
                for cand in (xci.parent / coe_name,):
                    if cand.exists():
                        coe_path = cand
                        break
                if not coe_path and self.project_root:
                    # 在工程里找
                    hits = list(self.project_root.rglob(coe_name))
                    if hits:
                        coe_path = hits[0]
                if coe_path and coe_path.exists():
                    from compat.coe import convert_to_hex
                    hex_path = xci.with_suffix(".hex")
                    convert_to_hex(str(coe_path), str(hex_path))
                    init_hex = hex_path.name
                    self.log.append(f"[IP] {coe_path.name} → {hex_path.name}")
                else:
                    init_hex = Path(p.init_file_name).stem + ".hex"
            code = generate(p, init_hex)
        except Exception as e:
            QMessageBox.warning(self, "生成失败", str(e))
            return
        out = self._compat_v_path(xci)
        self._write_generated_v(xci, code, out)
        # 加入内存里的源文件列表（开源工具链能用），但不写 xpr
        info = getattr(self, "_xpr_info", None)
        if info is not None:
            gens = info.setdefault("generated", [])
            if out not in gens:
                gens.append(out)
        self.log.append(f"[IP] 已生成 {out}")
        self._refresh_tree()
        self._refresh_outline_project()
        QMessageBox.information(self, "完成",
            f"已生成 {out.name}\n\n注意：没有写入 .xpr，Vivado 打开时不会冲突。\n"
            f"开源工具链会自动扫描这个文件。")

    def on_tree_double(self, item, col):
        # 双击文件打开
        if not self.project_root:
            return
        pdata = item.data(0, Qt.UserRole)
        if pdata:
            self._open_file(Path(pdata))
            return
        path = self.project_root / item.parent().text(0) / item.text(0)
        if path.is_file():
            self._open_file(path)

    def _open_file(self, path: Path):
        # 已打开则切换
        for i in range(self.tabs.count()):
            w = self.tabs.widget(i)
            if isinstance(w, CodeEditor) and w.file_path == path:
                self.tabs.setCurrentIndex(i)
                return
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception as e:
            QMessageBox.warning(self, t("msg_open_failed"), str(e))
            return
        ed = CodeEditor()
        ed.set_root(TOOLS)
        ed.set_project(self.project_root)
        ed.set_file(path, text)
        self.tabs.addTab(ed, path.name)
        self.tabs.setCurrentWidget(ed)
        self.current_file = path
        if self.project_config:
            from compat.project import add_recent, save as _save_cfg
            add_recent(self.project_config, path)
            _save_cfg(self.project_config)
        self.log.append(f"[编辑] 打开 {path}")
        # 内容变化后延迟刷新大纲
        if not hasattr(self, "_outline_timer"):
            from PySide6.QtCore import QTimer
            self._outline_timer = QTimer(self)
            self._outline_timer.setSingleShot(True)
            self._outline_timer.setInterval(800)
            self._outline_timer.timeout.connect(self._refresh_outline_from_editor)
        try:
            ed.textChanged.disconnect(self._outline_timer.start)
        except (TypeError, RuntimeError):
            pass
        ed.textChanged.connect(self._outline_timer.start)
        self._refresh_outline_project()

    def on_gen_tb(self):
        """根据顶层/当前模块的端口生成 testbench。"""
        from compat.tb_gen import gen_from_file
        if not self.project_root:
            QMessageBox.information(self, "提示", t("msg_open_project_first"))
            return
        # 选模块：优先当前设置顶层，否则第一个
        top = self._guess_top()
        if not top:
            QMessageBox.information(self, "提示", "没有模块")
            return
        # 找模块所在文件
        target = None
        for f in self._project_sources():
            txt = f.read_text(encoding="utf-8", errors="replace")
            if re.search(rf"^\s*module\s+{re.escape(top)}\b", txt, re.M):
                target = f
                break
        if not target:
            QMessageBox.information(self, "提示", f"找不到模块 {top}")
            return
        try:
            code = gen_from_file(str(target), top)
        except Exception as e:
            QMessageBox.warning(self, t("msg_gen_failed"), str(e))
            return
        tb_dir = self.project_root / "tb"
        tb_dir.mkdir(exist_ok=True)
        out = tb_dir / f"{top}_tb.v"
        out.write_text(code, encoding="utf-8")
        self.log.append(f"[tb] 已生成 {out}")
        self._open_file(out)
        self._refresh_tree()

    def on_add_file(self):
        """选文件复制到工程的 rtl/ 或 constrs/。"""
        if not self.project_root:
            QMessageBox.information(self, "提示", t("msg_open_project_first"))
            return
        files, _ = QFileDialog.getOpenFileNames(self, "加入文件", str(Path.home()),
                                                "Verilog (*.v *.sv *.vh);;约束 (*.xdc);;所有文件 (*)")
        if not files:
            return
        rtl_dir = self.project_root / "rtl"
        cst_dir = self.project_root / "constrs"
        rtl_dir.mkdir(exist_ok=True)
        cst_dir.mkdir(exist_ok=True)
        import shutil
        for f in files:
            src = Path(f)
            dst = cst_dir / src.name if src.suffix == ".xdc" else rtl_dir / src.name
            if dst.exists():
                r = QMessageBox.question(self, "提示", f"{dst.name} " + t("msg_overwrite"))
                if r != QMessageBox.Yes:
                    continue
            shutil.copy2(src, dst)
            self._manifest_add(dst)
            self.log.append(f"[工程] 加入 {dst.name}")
        self._refresh_tree()
        self._refresh_outline_project()

    def on_remove_file(self):
        """从工程移除选中的文件：先试 .xpr，失败则移到 .trash/。"""
        item = self.tree.currentItem()
        if not item or not self.project_root:
            return
        pdata = item.data(0, Qt.UserRole)
        if not pdata:
            return
        src = Path(pdata)
        if not src.exists():
            return

        # 1. 尝试从 .xpr 移除
        xprs = list(self.project_root.glob("*.xpr"))
        removed_from_xpr = False
        if xprs:
            from compat.xpr import remove_file_from_xpr
            removed_from_xpr = remove_file_from_xpr(xprs[0], src)

        if removed_from_xpr:
            # 同步内存列表与工程清单
            info = getattr(self, "_xpr_info", None)
            if info:
                for k in ("sources", "constrs", "sims", "ips"):
                    info[k] = [f for f in info.get(k, []) if f.resolve() != src.resolve()]
            self._manifest_drop(src)
            self.log.append(f"[工程] 从 .xpr 移除 {src.name}（文件保留）")
            self._refresh_tree()
            self._refresh_outline_project()
            return

        # 2. 回退：移到 .trash/
        r = QMessageBox.question(self, t("msg_remove_file"), f"Move {src.name} to .trash/?")
        if r != QMessageBox.Yes:
            return
        import shutil
        trash = self.project_root / ".trash"
        trash.mkdir(exist_ok=True)
        shutil.move(str(src), str(trash / src.name))
        self._manifest_drop(src)
        self.log.append(f"[工程] 移到 .trash/ {src.name}")
        self._refresh_tree()
        self._refresh_outline_project()

    @staticmethod
    def _export_excluded(root: Path, path: Path) -> bool:
        """导出排除规则的模块级版本（白名单路径用）。

        与 `on_export_xpr` 里的闭包版保持同一份规则：工具自有文件、
        构建产物、IP 的 synth/sim 子目录都不给用户。
        """
        import fnmatch as _fm
        _IG = {
            "*.bit", "*.fasm", "*.frames", "*.json", "*.rpt", "*.vvp", "*.vcd",
            ".sim", "__pycache__", ".git", "*.xpr.bak",
            "*.bak_*", "*.bak", ".fpga-compat", "*.orig*",
            "*.tmp", ".DS_Store",
            "*.gen", "*.cache", "*.hw", "*.ip_user_files", "*.runs", "*.sim",
            "*.log", "*.jou", "*.str",
        }
        if any(_fm.fnmatch(path.name, pat) for pat in _IG):
            return True
        try:
            rel = path.resolve().relative_to(root.resolve()).as_posix()
        except (ValueError, OSError):
            return False
        return bool(re.match(r".*ip/[^/]+/(synth|sim)$", rel)
                    or "/synth/" in rel or "/sim/" in rel)

    def _xpr_sync_entries(self, paths, add: bool) -> None:
        """把「加入/移除文件」同步到工作 .xpr。

        .xpr 是唯一真源，任何"工程里多了/少了一个文件"的操作都必须落在这里，
        否则下次导出按 .xpr 重建时会被抹掉（审计 N1）。
        失败只记日志，不打断用户的加/删操作。
        """
        xpr = self._work_xpr_path()
        if xpr is None:
            return
        from compat import xpr as _X
        for f in paths:
            try:
                if add:
                    _X.add_file_to_xpr(xpr, f)
                else:
                    _X.remove_file_from_xpr(xpr, f)
            except Exception as exc:
                self.log.append(f"[工程] 同步 .xpr 失败（{f.name}）：{exc}")

    def _work_xpr_path(self) -> Path | None:
        """当前工程的 .xpr（工作态真源）。"""
        root = self.project_root
        if not root:
            return None
        p = root / f"{root.name}.xpr"
        if p.exists():
            return p
        cands = sorted(root.glob("*.xpr"))
        return cands[0] if cands else None

    def _manifest_add(self, *paths: Path) -> None:
        """把新建/加入的文件登记进工程清单。工程没打开或没清单时静默跳过。"""
        if not self.project_root:
            return
        from compat import project_manifest as pm
        m = self._project_manifest()
        if m is None:
            return
        root = self.project_root.resolve()
        rels = []
        for f in paths:
            try:
                rels.append(f.resolve().relative_to(root).as_posix())
            except (ValueError, OSError):
                continue
        n = pm.add_paths(m, rels)
        if n:
            try:
                pm.save(self.project_root, m)
            except OSError as e:
                self.log.append(f"[工程] 清单保存失败：{e}")
            # 同步写进 .xpr——它是唯一真源。只写清单的话，
            # 下次导出会按 .xpr 重建清单，加入的文件被静默抹掉（审计 N1）。
            self._xpr_sync_entries(paths, add=True)

    def _manifest_drop(self, *paths: Path) -> None:
        """从工程清单移除文件（文件本身保留在磁盘上）。"""
        if not self.project_root:
            return
        from compat import project_manifest as pm
        m = pm.load(self.project_root)
        if m is None:
            return
        root = self.project_root.resolve()
        rels = []
        for f in paths:
            try:
                rels.append(f.resolve().relative_to(root).as_posix())
            except (ValueError, OSError):
                continue
        n = pm.drop_paths(m, rels)
        if n:
            try:
                pm.save(self.project_root, m)
            except OSError as e:
                self.log.append(f"[工程] 清单保存失败：{e}")
            # 同步从 .xpr 移除——否则导出时按 .xpr 重建，删掉的又回来（审计 N1）
            self._xpr_sync_entries(paths, add=False)

    def _project_manifest(self):
        """工程文件清单：有就读，没有就按 `.xpr`（或磁盘）初始化并落盘。

        清单是「工程包含哪些文件」的**显式声明**，比按目录扫描可靠：
        扫描会带上不该带的（试验性 .v），也会漏掉非标准目录里的。
        """
        from compat import project_manifest as pm
        if not self.project_root:
            return None
        m = pm.load(self.project_root)
        if m is not None:
            return m
        info = getattr(self, "_xpr_info", None)
        m = (pm.from_xpr_info(self.project_root, info) if info
             else pm.from_scan(self.project_root))
        if m.is_empty():
            return None
        try:
            pm.save(self.project_root, m)
            self.log.append(
                f"[工程] 已建立文件清单（{len(m.all_files())} 个文件）："
                f"{pm.MANIFEST_DIR}/{pm.MANIFEST_NAME}")
        except OSError as e:
            self.log.append(f"[工程] 清单保存失败：{e}")
        return m

    def _reconcile_manifest(self, m):
        """导出前把清单和磁盘对一遍，差异交给用户决定。返回更新后的清单。"""
        from compat import project_manifest as pm
        d = pm.diff(self.project_root, m)
        if not d.has_diff():
            return m

        changed = False
        if d.orphans:
            # 同名 .xci 只保留清单里已有的那个：lab12 有 ip/ 和
            # lab12.srcs/ip/ 两份 clk_wiz，两个都登记进 .xpr 会让 Vivado
            # 看到重复 IP（审计 F3）。
            existing_ip_names = {Path(x).name for x in m.ips}
            orphans = [x for x in d.orphans
                       if not (x.endswith(".xci")
                               and Path(x).name in existing_ip_names)]
            dup = len(d.orphans) - len(orphans)
            if dup:
                self.log.append(
                    f"[工程] 跳过 {dup} 个与清单重复的同名 IP")
            if orphans:
                names = "\n".join(f"· {x}" for x in orphans[:12])
                more = (f"\n… 共 {len(orphans)} 个"
                        if len(orphans) > 12 else "")
                # 默认 No：加文件是不可逆地改工程，宁可不加也不要误加
                ok = QMessageBox.question(
                    self, "发现未登记的文件",
                    f"磁盘上有这些文件，但不在工程清单里：\n\n{names}{more}\n\n"
                    f"加入工程吗？\n（不加入就不会导出它们）",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
                if ok == QMessageBox.Yes:
                    n = pm.add_paths(m, orphans)
                    self.log.append(f"[工程] 清单新增 {n} 个文件")
                    changed = True
        if d.missing:
            names = "\n".join(f"· {x}" for x in d.missing[:12])
            more = (f"\n… 共 {len(d.missing)} 个"
                    if len(d.missing) > 12 else "")
            ok = QMessageBox.question(
                self, "清单里有文件已不存在",
                f"这些文件在清单里，但磁盘上找不到：\n\n{names}{more}\n\n"
                f"从工程里移除吗？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ok == QMessageBox.Yes:
                n = pm.drop_paths(m, d.missing)
                self.log.append(f"[工程] 清单移除 {n} 个文件")
                changed = True
        if changed:
            try:
                pm.save(self.project_root, m)
            except OSError as e:
                # 不能只写日志：用户会以为选择已保存，下次导出又问一遍
                QMessageBox.warning(
                    self, "清单保存失败",
                    f"工程文件清单没能写入：\n{e}\n\n"
                    f"本次导出会按你的选择进行，但下次导出会再次询问。"
                    f"请检查工程目录是否可写。")
                self.log.append(f"[工程] 清单保存失败：{e}")
        return m

    def _export_whitelist(self):
        """导出的**白名单**来自工程清单：`(whitelist, resolved)`。

        判据是显式清单（`.fpga-compat/project.json`）——它登记了什么，
        包里就有什么。不再按目录名或文件名猜。

        每个 IP 目录整体保留：Vivado 从 `.xci` 生成一整套输出
        （同名的 .v、_clk_wiz.v、.dcp、.xdc、.xml、.vh …），缺一个就打不开。
        """
        from compat import project_manifest as pm
        # xpr 是唯一真源：导出前重新读一次，尊重用户对 .xpr 的任何手改
        # （包括「从工程移除某文件」这种刻意删除，不能被清单回滚）
        m = self._manifest_from_xpr_now()
        if m is None:
            m = self._project_manifest()
            if m is None:
                return None, None
        elif not m.is_empty():
            # 把刚读到的事实写回清单，让下次打开时也一致
            try:
                pm.save(self.project_root, m)
            except OSError:
                pass
        if not m.is_empty():
            m = self._reconcile_manifest(m)
        m = self._manifest_for_export(m)
        resolved = pm.resolve(self.project_root, m)
        keep: set[Path] = set()
        # data（hex/coe）也必须进包：Vivado 综合时 $readmemh / .coe 要用到它们
        for key in ("sources", "tb", "constrs", "ips", "data"):
            for f in resolved[key]:
                try:
                    keep.add(f.resolve())
                except OSError:
                    pass
        for xci in resolved["ips"]:
            ipdir = xci.parent
            if ipdir.is_dir():
                for f in ipdir.rglob("*"):
                    if not f.is_file() or self._export_excluded(self.project_root, f):
                        continue
                    try:
                        keep.add(f.resolve())
                    except OSError:
                        pass
        return keep, resolved

    def _manifest_from_xpr_now(self):
        """**重新读一次 .xpr**，得到「工程现在到底包含什么」。

        为什么不能直接用缓存/落盘清单：用户随时会改 .xpr（Vivado 里移除文件、
        手改 XML），而清单只在打开工程时初始化一次。以清单为导出真源的话，
        用户的删除会被静默回滚——审计 P0-1 就是这么复现出来的。

        返回 Manifest 或 None（没有 .xpr 时由调用方回退到清单）。
        """
        from compat import project_manifest as pm
        from compat.xpr import parse_xpr_files
        root = self.project_root
        if not root:
            return None
        xpr = root / f"{root.name}.xpr"
        if not xpr.exists():
            cands = sorted(root.glob("*.xpr"))
            if not cands:
                return None
            xpr = cands[0]
        try:
            info = parse_xpr_files(xpr)
            return pm.from_xpr_info(root, info)
        except Exception as exc:
            self.log.append(f"[工程] 读 .xpr 失败，回退到清单：{exc}")
            return None

    def _manifest_for_export(self, m):
        """导出用的清单：把「本地化替换」反向还原成 Vivado 视角。

        工作状态的 .xpr 里，被替换的 IP 是 `<IP>_compat.v`、没有 `<IP>.xci`。
        导出给 Vivado 时必须反过来：移出 `_compat.v`、把 `<IP>.xci` 加回来。
        否则包里没有 IP 定义，Vivado 打开就报找不到模块。

        依据是 `.fpga-compat/replacements.json`——只还原「我们动过手脚」的部分，
        用户手动加的/删的文件不动（.xpr 里是什么就是什么）。
        """
        from compat import replacements as _R
        records = _R.load(self.project_root)
        if not records:
            return m

        root = self.project_root.resolve()

        def _rel(p) -> str | None:
            try:
                return str(Path(p).resolve().relative_to(root))
            except (ValueError, OSError):
                return None

        # compat.v 相对路径 → 原 .xci 相对路径
        revert_map: dict[str, str] = {}
        for rec in records:
            gen = getattr(rec, "generated", "")
            xci = getattr(rec, "xci", "")
            if gen and xci:
                revert_map[gen] = xci

        if not revert_map:
            return m

        # 「用户手动删除优先」：只有替代模块**当前还在工程里**时才还原。
        # 用户如果自己把它从 .xpr 移除了，说明他放弃了这个 IP，
        # 导出时再把 .xci 塞回去就是逆着用户意图做。
        present = set(m.sources) | set(m.ips) | set(m.data)

        new_sources, new_ips = [], list(m.ips)
        reverted = []
        skipped = []
        for s in m.sources:
            target = revert_map.get(s)
            if target:
                if s not in present:
                    skipped.append(s)     # 理论不可达（s 本来就来自 m.sources）
                    continue
                # 这个源文件是我们的替代品 → 导出时不要它，改成 .xci
                if target not in new_ips:
                    new_ips.append(target)
                reverted.append((s, target))
            else:
                new_sources.append(s)

        # 另一类「用户手动删除」：替代品已经从工程里消失，但 .xci 也没回来。
        # 这种情况不主动补 .xci——以工程现状为准。
        for gen, xci_rel in revert_map.items():
            if gen not in present and xci_rel not in present:
                skipped.append(gen)

        if reverted:
            for src, xci in reverted:
                print(f"[导出] 还原 IP：{src} → {xci}")
        if skipped:
            for s in dict.fromkeys(skipped):
                print(f"[导出] 跳过还原 {s}（已不在工程里，按用户手动删除处理）")

        return type(m)(sources=new_sources, tb=list(m.tb), constrs=list(m.constrs),
                       ips=new_ips, data=list(m.data))

    def on_export_xpr(self):
        """导出工程包（zip）：含 .xpr、所有工程文件，排除 IP 生成的 .v。"""
        import zipfile, shutil, tempfile
        from compat.xpr import write_xpr
        if not self.project_root:
            QMessageBox.information(self, "提示", t("msg_open_project_first"))
            return
        top = self._guess_top()
        if not top:
            QMessageBox.information(self, "提示", "先设置顶层模块")
            return

        default_name = f"{self.project_root.name}_export.zip"
        out, _ = QFileDialog.getSaveFileName(self, "导出工程（给 Vivado）", str(self.project_root.parent / default_name), "Zip 压缩包 (*.zip)")
        if not out:
            return

        info = getattr(self, "_xpr_info", None)
        ip_verilogs = set()
        if info:
            for xci in info.get("ips", []):
                for cand in self._ip_verilog_candidates(xci):
                    if cand.exists():
                        ip_verilogs.add(cand.resolve())

        try:
            # 1. 临时目录：复制工程（排除生成物）
            tmp = Path(tempfile.mkdtemp())
            dst = tmp / self.project_root.name
            # 兜底黑名单：只在没有清单时使用。
            # 这里只列**格式上**明确的构建产物与工具自有文件，不猜目录名。
            _IG = {
                "*.bit", "*.fasm", "*.frames", "*.json", "*.rpt", "*.vvp", "*.vcd",
                ".sim", "__pycache__", ".git", "*.xpr.bak",
                "*.bak_*", "*.bak",          # fpga-compat 自己生成的备份
                ".fpga-compat", "*.orig*",   # 替换记录与原文件备份（含 .orig.N）
                "*.tmp", ".DS_Store",        # 原子写中间文件 / Finder 元数据
                "*.gen", "*.cache", "*.hw", "*.ip_user_files", "*.runs", "*.sim",
                "*.log", "*.jou", "*.str",
            }

            def _excluded(path: Path) -> bool:
                """某个文件是否该排除出导出包。

                白名单路径和黑名单路径**共用**这一个函数——审计 F4 发现
                IP 目录用 rglob 全收时绕过了黑名单，.orig/.tmp/synth/ 全漏进去。
                """
                import fnmatch as _fm
                if any(_fm.fnmatch(path.name, pat) for pat in _IG):
                    return True
                try:
                    rel = path.resolve().relative_to(
                        self.project_root.resolve()).as_posix()
                except (ValueError, OSError):
                    return False
                return bool(re.match(r".*ip/[^/]+/(synth|sim)$", rel)
                            or "/synth/" in rel or "/sim/" in rel)

            def _export_ignore(d, names):
                """按 basename 忽略；IP 的 synth/sim 子目录按相对路径忽略。

                早先把 `*.srcs/sources_1/ip/*/synth` 直接写进 ignore_patterns，
                但 fnmatch 匹配的是 basename，带 `/` 的模式永远不生效（死规则）。
                """
                ignored = set()
                for n in names:
                    if _excluded(Path(d) / n):
                        ignored.add(n)
                return ignored

            whitelist, resolved = self._export_whitelist()
            # 空集合（.xpr 被清空/损坏）不能走白名单分支——那样 dst 目录
            # 根本不会被创建，后面写 .xpr 直接失败。回落到整目录复制兜底。
            if whitelist:
                # 只复制 .xpr 登记过的文件 + IP 目录配套文件
                copied = 0
                for f in self.project_root.rglob("*"):
                    if not f.is_file():
                        continue
                    try:
                        if f.resolve() not in whitelist:
                            continue
                        rel = f.relative_to(self.project_root)
                    except (OSError, ValueError):
                        continue
                    target = dst / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(f, target)
                    copied += 1
                self.log.append(f"[导出] 按 .xpr 登记清单复制 {copied} 个文件")
            else:
                shutil.copytree(self.project_root, dst, ignore=_export_ignore)
                self.log.append("[导出] 没有 .xpr 信息，按黑名单复制整个工程")

            # 2. 处理外部文件（不在工程目录里的）
            external = []   # [(原路径, 压缩包内相对路径)]
            if info:
                for key in ("sources", "constrs", "sims"):
                    for f in info.get(key, []):
                        try:
                            f.relative_to(self.project_root)
                        except ValueError:
                            # 不在工程目录内
                            rel = Path("external") / f.name
                            dest = dst / rel
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(f, dest)
                            external.append((f, rel))

            # 3. 处理 IP 生成的 .v
            from compat import replacements as _R
            removed = 0
            warnings = []
            if _R.has_manifest(self.project_root):
                # 有记录：按记录精确还原（删除生成物、恢复被覆盖的原文件）
                for action in _R.revert_in(dst, self.project_root):
                    self.log.append(f"[导出] {action}")
                    if "移除生成模块" in action:
                        removed += 1
                    elif "警告" in action:
                        warnings.append(action)
            else:
                # 旧工程（v1.4 之前替换的）：按文件名约定推断
                self.log.append("[导出] 该工程没有替换记录，按 *.xci → *.v 约定推断")
                for v in ip_verilogs:
                    try:
                        # 两边都 resolve：macOS 的 /var 是 /private/var 的软链
                        rel = v.resolve().relative_to(self.project_root.resolve())
                    except ValueError:
                        continue
                    target = dst / rel
                    if not target.exists():
                        continue
                    if _R.is_generated(target):
                        target.unlink()
                        removed += 1
                    else:
                        # 没有替换记录且文件没有我们的首行标记——它是 Vivado
                        # 自己生成的 IP 输出（或用户手写的模块），删掉会导致
                        # Vivado 打不开工程。保留。
                        self.log.append(
                            f"[导出] 保留 {rel}（没有自动生成标记，"
                            f"不当作生成物删除）")

            # 4. 重新生成 .xpr（排除生成的 .v）
            #    先把副本里 copytree 带来的旧 .xpr 删掉——write_xpr 会把
            #    已存在的 .xpr 备份成 .xpr.bak，这个备份会随包泄漏给用户。
            for _old_xpr in dst.glob("*.xpr"):
                _old_xpr.unlink()

            #    IP 显式传入：工程里的 .xci 可能不在 Vivado 标准目录下
            #    （如工程根的 ip/），只靠扫描会漏登记，Vivado 打开后找不到模块
            # .xpr 也按同一份清单生成：清单里登记了什么，Vivado 就看到什么，
            # 与包内文件严格一致（不再是「.xpr 扫一遍、白名单扫一遍」两个来源）。
            dst_files = {}
            if resolved is not None:
                root_abs = self.project_root.resolve()
                for key in ("sources", "tb", "constrs", "ips", "data"):
                    items = []
                    for f in resolved[key]:
                        try:
                            rel_f = f.resolve().relative_to(root_abs)
                        except ValueError:
                            continue        # 工程外文件走 external/ 逻辑
                        cand = dst / rel_f
                        if cand.exists():
                            # 必须 resolve：macOS 上 /var 是指向 /private/var
                            # 的软链，generate_xpr 内部会 resolve project_dir，
                            # 混合未解析路径会让 relative_to 抛 ValueError。
                            items.append(cand.resolve())
                    dst_files[key] = items
            write_xpr(dst, top, exclude_verilogs=None,
                      files=dst_files if dst_files else None)

            # 5. 把外部文件加入 .xpr（指向压缩包内的 external/）
            if external:
                import xml.etree.ElementTree as ET
                xpr_new = dst / f"{dst.name}.xpr"
                tree = ET.parse(str(xpr_new))
                root_el = tree.getroot()
                # 找 sources_1
                target_fs = None
                for fs in root_el.iter("FileSet"):
                    if fs.get("Name") == "sources_1":
                        target_fs = fs
                        break
                if target_fs is None:
                    target_fs = root_el.find(".//FileSet")
                for orig, rel in external:
                    f_el = ET.SubElement(target_fs, "File")
                    f_el.set("Path", "$PPRDIR/" + str(rel).replace("\\", "/"))
                    fi = ET.SubElement(f_el, "FileInfo")
                    ET.SubElement(fi, "Attr", {"Name": "UsedIn", "Val": "synthesis"})
                    ET.SubElement(fi, "Attr", {"Name": "UsedIn", "Val": "simulation"})
                tree.write(str(xpr_new), encoding="UTF-8", xml_declaration=True)

            # 4. 打包
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
                for f in dst.rglob("*"):
                    if f.is_file():
                        z.write(f, f.relative_to(tmp))

            shutil.rmtree(tmp, ignore_errors=True)
            self.log.append(f"[导出] {out}（移除 {removed} 个 IP 生成的 .v，外部文件 {len(external)} 个）")
            if warnings:
                detail = "\n".join(f"· {w}" for w in warnings)
                QMessageBox.warning(self, "导出完成（有警告）",
                    f"已生成：{out}\n\n但以下文件没能完整还原：\n{detail}\n\n"
                    f"建议在 Vivado 里打开后检查这些模块。")
            else:
                QMessageBox.information(self, "导出完成",
                    f"已生成：{out}\n\n"
                    f"包含：.xpr、rtl/srcs、约束、tb、.xci\n"
                    f"排除：{removed} 个 IP 生成的 .v、构建产物（.bit/.fasm 等）")
        except Exception as e:
            QMessageBox.warning(self, "导出失败", str(e))

    def _refresh_outline_project(self):
        """优先按 .xpr 文件列表；否则扫 rtl/。"""
        from gui.symbols import parse_file
        self.outline.clear()
        if not self.project_root:
            return
        # 优先用 .xpr 解析出的文件列表
        src_files = []
        xpr_info = getattr(self, "_xpr_info", None)
        if xpr_info and xpr_info.get("sources"):
            src_files = [f for f in xpr_info["sources"] if f.suffix in (".v", ".sv") and f.exists()]
        if not src_files:
            rtl = self.project_root / "rtl"
            if rtl.exists():
                src_files = sorted(rtl.glob("*.v"))
        if not src_files:
            return
        # 先扫一遍，建立 模块名 -> 文件 映射
        parsed = []
        mod_to_file = {}
        for f in sorted(src_files):
            try:
                mods = parse_file(f)
            except Exception:
                continue
            parsed.append((f, mods))
            for ms in mods:
                mod_to_file[ms.module] = ms.file
        # 修正 instance 的 source 指向模块本体所在文件
        for f, mods in parsed:
            for ms in mods:
                for sym in ms.symbols:
                    if sym.kind == "instance" and sym.name in mod_to_file:
                        sym.source = mod_to_file[sym.name]
                # 重新按新 source 构建
            for ms in mods:
                mod_node = QTreeWidgetItem([f"{ms.module}  ({ms.file})"])
                self.outline.addTopLevelItem(mod_node)
                groups = {}
                for sym in ms.symbols:
                    # module 自己的符号不显示（顶层节点已是模块名）
                    if sym.kind == "module":
                        continue
                    groups.setdefault(sym.kind, []).append(sym)
                order = ("instance", "input", "output", "inout", "wire", "reg", "logic",
                         "parameter", "localparam", "assign")
                for kind in order:
                    if kind not in groups:
                        continue
                    g = QTreeWidgetItem([kind])
                    mod_node.addChild(g)
                    for sym in groups[kind]:
                        child = QTreeWidgetItem([sym.display()])
                        child.setData(0, Qt.UserRole, sym.line)
                        child.setData(0, Qt.UserRole + 1, str(f))
                        child.setToolTip(0, f"{sym.kind} {sym.display()}  行 {sym.line}")
                        g.addChild(child)
                # 默认折叠（工程大时太多）
                mod_node.setExpanded(True)

    @property
    def editor(self):
        w = self.tabs.currentWidget()
        return w if isinstance(w, CodeEditor) else None

    def _close_tab(self, index):
        w = self.tabs.widget(index)
        if w:
            self.tabs.removeTab(index)
            w.deleteLater()
        self._on_tab_changed(self.tabs.currentIndex())

    def _on_tab_changed(self, index):
        w = self.tabs.widget(index)
        if isinstance(w, CodeEditor) and w.file_path:
            self.current_file = w.file_path
            self._refresh_outline_project()

    def _refresh_outline_from_editor(self):
        # 始终用全工程视图（单文件会覆盖掉其他文件）
        if self.project_root:
            self._refresh_outline_project()
        elif self.current_file:
            self._refresh_outline(self.current_file, self.editor.toPlainText())

    def on_outline_double(self, item, col):
        line = item.data(0, Qt.UserRole)
        if line is None:
            return
        fpath = item.data(0, Qt.UserRole + 1)
        if fpath and (not self.current_file or str(self.current_file) != fpath):
            p = Path(fpath)
            if p.exists():
                self._open_file(p)
        cursor = self.editor.textCursor()
        block = self.editor.document().findBlockByNumber(line - 1)
        if block.isValid():
            cursor.setPosition(block.position())
            self.editor.setTextCursor(cursor)
            self.editor.centerCursor()

    # ---------- 构建/烧录 ----------
    def _run_tool(self, cmd: list[str], label: str, cwd=None):
        """运行外部工具，输出到日志。"""
        self.log.append(f"[{label}] {' '.join(cmd)}")
        self.proc = QProcess(self)
        self.proc.setWorkingDirectory(str(cwd or self.project_root or ROOT))
        env = os.environ.copy()
        env["PATH"] = f"{TOOLS / '.toolchain' / 'oss-cad-suite' / 'bin'}:{env.get('PATH','')}"
        env["PYTHONPATH"] = ":".join([str(TOOLS/'.pylib'), str(TOOLS/'prjxray'), env.get('PYTHONPATH','')])
        env["CCACHE_DIR"] = str(TOOLS / '.ccache')
        self.proc.setProcessEnvironment(_to_qenv(env))
        self.proc.readyReadStandardOutput.connect(self._read_out)
        self.proc.readyReadStandardError.connect(self._read_err)
        self.proc.finished.connect(lambda c, s_: self.log.append(f"[{label}] 结束 code={c}"))
        self.proc.start(cmd[0], cmd[1:])

    def on_sim(self):
        """仿真：编译整个工程，自动注入 $dumpfile 生成 VCD。"""
        if not self.project_root:
            QMessageBox.information(self, "提示", t("msg_open_project_first"))
            return
        srcs = self._project_sources()
        tb_srcs = self._project_tbs()
        if not tb_srcs:
            QMessageBox.information(self, "提示",
                "没有 testbench。请在工程里建 tb/ 目录放 testbench 文件。")
            return
        if not srcs:
            QMessageBox.information(self, "提示", t("msg_no_rtl"))
            return
        all_srcs = srcs + tb_srcs

        # 自动注入 VCD dump：给第一个 tb 复制一份加 $dumpfile/$dumpvars
        work_dir = self.project_root / ".sim"
        work_dir.mkdir(exist_ok=True)
        patched = []
        for tb in tb_srcs:
            txt = tb.read_text(encoding="utf-8", errors="replace")
            if "$dumpfile" in txt or "$dumpvars" in txt:
                patched.append(str(tb))
                continue
            # 注入：在 initial begin 后插入 dump
            if "initial begin" in txt:
                idx = txt.find("initial begin") + len("initial begin")
                inject = f'\n        $dumpfile("{self.project_root}/wave.vcd");\n        $dumpvars(0, {tb.stem});'
                txt = txt[:idx] + inject + txt[idx:]
            else:
                txt = txt.replace("endmodule", f'initial begin\n  $dumpfile("{self.project_root}/wave.vcd");\n  $dumpvars(0, {tb.stem});\nend\nendmodule', 1)
            out_tb = work_dir / tb.name
            out_tb.write_text(txt, encoding="utf-8")
            patched.append(str(out_tb))

        out = str(self.project_root / ".sim" / "sim_out.vvp")
        files = " ".join(f'"{p}"' for p in srcs) + " " + " ".join(f'"{p}"' for p in patched)
        vcd = self.project_root / "wave.vcd"
        cmd = ["bash", "-c",
               f"iverilog -g2012 -o {out} {files} && cd {self.project_root} && vvp {out} && "
               f"ls -lh {vcd} 2>/dev/null || true"]
        self._run_tool(cmd, "仿真", cwd=self.project_root)

    def _check_toolchain(self):
        """启动时检测工具链，缺失时提示。"""
        from compat.toolcheck import check, summary
        results = check(TOOLS)
        if all(r.ok for r in results):
            self.log.append(f"[工具链] 就绪（{TOOLS}）")
            return
        text = summary(results)
        self.log.append("[工具链] 有缺失")
        self.log.append(text)

        # 弹窗提示
        from PySide6.QtWidgets import QDialog, QVBoxLayout, QTextBrowser, QPushButton, QHBoxLayout
        dlg = QDialog(self)
        dlg.setWindowTitle(t("dlg_toolchain_missing"))
        dlg.resize(700, 500)
        v = QVBoxLayout(dlg)
        tb = QTextBrowser()
        tb.setPlainText(text + f"\n\n工具链目录: {TOOLS}")
        v.addWidget(tb)
        h = QHBoxLayout()
        btn_dl = QPushButton(t("btn_download"))
        btn_dl.clicked.connect(self._on_download_tools)
        h.addWidget(btn_dl)
        btn_ok = QPushButton(t("btn_ok"))
        btn_ok.clicked.connect(dlg.accept)
        h.addWidget(btn_ok)
        v.addLayout(h)
        dlg.show()

    def _on_download_tools(self):
        """一键下载 oss-cad-suite（主要的工具集合）。"""
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.information(self, "下载",
            "工具链比较大（几百 MB），建议手动配置：\n\n"
            "1. 下载 oss-cad-suite:\n"
            "   https://github.com/YosysHQ/oss-cad-suite-build/releases\n\n"
            "2. 放到 tools/.toolchain/ 下\n\n"
            "3. 或者设置环境变量 FPGA_COMPAT_TOOLS 指向已有工具链目录")

    def on_set_lang(self, lang: str):
        """切换语言：更新所有 action 文本 + 重建菜单。"""
        set_lang(lang)
        # 1. 更新所有 action 文本
        for act, key in getattr(self, "_act_keys", {}).items():
            act.setText(t(key))
        # 2. 重建菜单（标题会变）
        self.menuBar().clear()
        self._build_menu()
        self._rebuild_inner_menu()
        self.log.append(log_pair("log_ready"))

    def _rebuild_inner_menu(self):
        if not hasattr(self, "inner_menu"):
            return
        self.inner_menu.clear()
        mf = self.inner_menu.addMenu("📄 " + ("文件" if current_lang() == "zh" else "File"))
        mf.addActions([self.act_new_file, self.act_open_file, self.act_save])
        mp = self.inner_menu.addMenu("📁 " + ("工程" if current_lang() == "zh" else "Project"))
        mp.addActions([self.act_new, self.act_open, self.act_add_file, self.act_rm_file,
                       self.act_gen_tb, self.act_top, self.act_ip, self.act_xpr])
        mi = self.inner_menu.addMenu("⚙️ " + ("实现" if current_lang() == "zh" else "Implementation"))
        mi.addActions([self.act_check, self.act_sim, self.act_wave, self.act_serial,
                       self.act_synth, self.act_bit, self.act_report, self.act_flash])

    HELP_ZH = """# FPGA Compat 使用说明

## 快速开始
1. 打开工程：工程 → 打开工程，选一个 .xpr 文件
2. 编辑代码：双击左侧工程树的文件，或 文件 → 打开文件
3. 仿真：实现 → 仿真（需要 tb/ 目录里有 testbench）
4. 看波形：实现 → 波形查看器（用 GTKWave 打开 .vcd）
5. 综合：实现 → 综合
6. 生成 bit：实现 → 生成 bit
7. 烧录：实现 → 烧录，选 .bit 文件

## 工程结构

本工具**同时支持**两种工程布局：

**A. 本工具新建的（简洁）**
    <工程目录>/
    ├── <工程名>.xpr          Vivado 工程文件
    ├── rtl/                  Verilog 源码
    ├── constrs/              约束文件（.xdc）
    └── tb/                   testbench

**B. Vivado 导出的（标准）**
    <工程目录>/
    ├── <工程名>.xpr
    └── <工程名>.srcs/
        ├── sources_1/new/    Verilog 源码
        ├── sources_1/ip/     IP 核（.xci）
        └── constrs_1/new/    约束文件

打开工程后，文件列表**按 .xpr 里记录的文件**显示，不管放在哪个目录。

## IP 配置
工程 → IP 配置，支持：
- BRAM（单口/简单双口/真双口/ROM）
- FIFO（同步/异步）
- 时钟分频
- 按键防抖
- 时钟使能（ce）

生成的模块是纯 Verilog，Vivado 和开源工具链都能综合。

**已有的 Vivado IP**：在工程树里右键 `.xci` 文件，选「生成等价 .v」，
会自动生成同名 Verilog 模块（并转换 .coe/.mif 初始化文件），
供开源工具链综合使用。导出的压缩包会自动排除它，避免和 Vivado 冲突。

## 语法检查
- 自动：停止打字 600ms 后自动检查，错误行有红色波浪线
- 悬停：鼠标移到错误行显示错误信息
- 手动：实现 → 检查语法（F6）

## 快捷键
| 快捷键 | 功能 |
|---|---|
| Ctrl+N | 新建工程 |
| Ctrl+O | 打开工程 |
| Ctrl+Shift+N | 新建文件 |
| Ctrl+Shift+O | 打开文件 |
| Ctrl+S | 保存 |
| F6 | 检查语法 |
| F5 | 仿真 |
| Ctrl+F7 | 综合 |
| Ctrl+B | 生成 bit |

## 导出给 Vivado
工程 → 导出工程（给 Vivado），生成一个 **zip 压缩包**，包含：
- `.xpr` 工程文件（路径改为相对）
- 所有源文件、约束、testbench、IP（.xci）
- 工程目录外的文件（放进 `external/`）

**自动排除**：IP 生成的 .v、构建产物（.bit/.fasm/.frames 等）。
解压后可直接用 Vivado 打开、综合、出 bit。

本工具只支持 Nexys A7-100T（xc7a100tcsg324-1）。

## 命令行
    python3 -m compat.cli scan <工程目录>     # 扫描 IP
    python3 -m compat.cli detect              # 探测板子
    python3 -m compat.cli flash <bit>         # 烧录
    python3 -m compat.cli build <工程目录>    # 完整构建
"""

    HELP_EN = """# FPGA Compat User Guide

## Quick Start
1. Open project: Project -> Open Project, select a .xpr file
2. Edit code: double-click files in the project tree
3. Simulate: Implementation -> Simulate (requires a testbench in tb/)
4. View waveform: Implementation -> Waveform Viewer (GTKWave)
5. Synthesize: Implementation -> Synthesize
6. Generate bitstream: Implementation -> Generate Bitstream
7. Program: Implementation -> Program, select a .bit file

## Project Structure

Two layouts are supported:

**A. Created by this tool (simple)**
    <project>/
    |-- <name>.xpr
    |-- rtl/                 Verilog sources
    |-- constrs/             Constraints (.xdc)
    `-- tb/                  Testbenches

**B. Exported by Vivado (standard)**
    <project>/
    |-- <name>.xpr
    `-- <name>.srcs/
        |-- sources_1/new/   Verilog sources
        |-- sources_1/ip/    IP cores (.xci)
        `-- constrs_1/new/   Constraints

Files shown in the project tree come from the .xpr file list, wherever they live.

## IP Configuration
Project -> IP Configuration supports:
- BRAM (single/simple-dual/true-dual/ROM)
- FIFO (sync/async)
- Clock divider
- Debouncer
- Clock enable (ce)

Generated modules are plain Verilog, usable in both Vivado and the open toolchain.

## Syntax Check
- Auto: 600ms after typing stops, red wavy underline on error lines
- Hover: move mouse to error line to see the message
- Manual: Implementation -> Check Syntax (F6)

## Shortcuts
| Key | Action |
|---|---|
| Ctrl+N | New project |
| Ctrl+O | Open project |
| Ctrl+Shift+N | New file |
| Ctrl+Shift+O | Open file |
| Ctrl+S | Save |
| F6 | Check syntax |
| F5 | Simulate |
| Ctrl+F7 | Synthesize |
| Ctrl+B | Generate bitstream |

## Export to Vivado
Project -> Export Project (for Vivado) generates a zip package that opens directly in Vivado.

Only Nexys A7-100T (xc7a100tcsg324-1) is supported.

## Command Line
    python3 -m compat.cli scan <project>     # scan IPs
    python3 -m compat.cli detect             # detect board
    python3 -m compat.cli flash <bit>        # program
    python3 -m compat.cli build <project>    # full build
"""

    def on_help(self):
        """使用说明（跟随语言）。"""
        text = self.HELP_ZH if current_lang() == "zh" else self.HELP_EN
        from PySide6.QtWidgets import QDialog, QVBoxLayout, QTextBrowser, QPushButton
        dlg = QDialog(self)
        dlg.setWindowTitle(t("dlg_help"))
        dlg.resize(750, 650)
        v = QVBoxLayout(dlg)
        tb = QTextBrowser()
        tb.setMarkdown(text)
        v.addWidget(tb)
        btn = QPushButton(t("btn_close"))
        btn.clicked.connect(dlg.accept)
        v.addWidget(btn)
        dlg.show()

    def on_serial(self):
        from gui.serial_dialog import SerialDialog
        dlg = SerialDialog(self)
        dlg.exec()

    def on_wave(self):
        """用 GTKWave 打开波形（专业查看器）。"""
        if not self.project_root:
            QMessageBox.information(self, "提示", t("msg_open_project_first"))
            return
        vcds = sorted(self.project_root.glob("*.vcd")) or sorted(self.project_root.glob("**/*.vcd"))
        if not vcds:
            QMessageBox.information(self, "提示", t("msg_no_vcd"))
            return
        vcd = vcds[-1]
        gtkwave = TOOLS / ".toolchain" / "oss-cad-suite" / "bin" / "gtkwave"
        if gtkwave.exists():
            import subprocess
            self.log.append(f"[波形] GTKWave 打开 {vcd.name}")
            subprocess.Popen([str(gtkwave), str(vcd)])
        else:
            from gui.wave import WaveDialog
            dlg = WaveDialog(self, vcd)
            dlg.exec()

    def on_report(self):
        """显示资源/时序报告（独立对话框，可关闭）。"""
        from compat.report import parse_nextpnr_report, format_report
        if not self.project_root:
            QMessageBox.information(self, "提示", t("msg_open_project_first"))
            return
        rpts = sorted(self.project_root.glob("*.rpt"))
        if not rpts:
            QMessageBox.information(self, "提示", t("msg_no_rpt"))
            return
        rep = parse_nextpnr_report(rpts[-1])
        text = format_report(rep)
        self.log.append(f"[报告] {rpts[-1].name}")
        self.log.append(text)

        dlg = QDialog(self)
        dlg.setWindowTitle("资源/时序报告")
        dlg.resize(700, 500)
        v = QVBoxLayout(dlg)
        tb = QTextBrowser()
        tb.setPlainText(text)
        v.addWidget(tb)
        btn = QPushButton("关闭")
        btn.clicked.connect(dlg.accept)
        v.addWidget(btn)
        dlg.show()

    def on_synth(self):
        """综合：调 build.sh 或直接跑 yosys。"""
        if not self.project_root:
            QMessageBox.information(self, "提示", t("msg_open_project_first"))
            return
        top = self._guess_top()
        if not top:
            QMessageBox.information(self, "提示", "找不到顶层模块（rtl/ 下没有 .v）")
            return
        if not self._check_bram_blockers():
            return
        self._check_async_reads()
        if not self._check_ip_replacements():
            return
        rtl = self._project_sources()
        if not rtl:
            QMessageBox.information(self, "提示", "没有源文件")
            return
        rtl = self._prepare_meminit_sources(rtl)
        files = " ".join(f'"{p}"' for p in rtl)
        cmd = ["bash", "-c",
               f"yosys -p 'read_verilog -sv -unroll-limit 1000000 {files}; synth_xilinx -family xc7 -top {top}; flatten; json -o {top}.json'"]
        self._run_tool(cmd, "综合")

    def on_genbit(self):
        """生成 bit：完整流程（内联，不依赖 build.sh）。"""
        if not self.project_root:
            QMessageBox.information(self, "提示", t("msg_open_project_first"))
            return
        top = self._guess_top()
        if not top:
            QMessageBox.information(self, "提示", "找不到顶层模块")
            return
        if not self._check_bram_blockers():
            return
        self._check_async_reads()
        if not self._check_ip_replacements():
            return
        rtl = self._project_sources()
        if not rtl:
            QMessageBox.information(self, "提示", "没有源文件")
            return
        rtl = self._prepare_meminit_sources(rtl)
        xdc = self._prepare_nextpnr_xdc()
        if not xdc:
            QMessageBox.information(self, "提示", "找不到 .xdc 约束文件")
            return

        from compat.config import get as _cfg
        DEV = _cfg("device"); FAM = _cfg("prjxray_family")
        root = TOOLS
        files = " ".join(f'"{p}"' for p in rtl)
        proj = self.project_root
        script = f"""
set -eo pipefail
cd '{proj}'
export PATH="{root}/.toolchain/oss-cad-suite/bin:$PATH"
export PYTHONPATH="{root}/.pylib:{root}/prjxray:$PYTHONPATH"
export CCACHE_DIR="{root}/.ccache"

echo "=== [1/5] Yosys 综合 ==="
set +e
yosys -p "read_verilog -sv -unroll-limit 1000000 {files}; synth_xilinx -family xc7 -top {top}; flatten; json -o {top}.json" 2>&1
YS_RC=$?
set -e
if [ "$YS_RC" -ne 0 ]; then
    echo "ERROR: Yosys 综合失败（退出码 $YS_RC）"
    exit "$YS_RC"
fi
[ -f "{top}.json" ] || {{ echo "ERROR: 综合失败，没有生成 {top}.json"; exit 1; }}

echo "=== [2/5] nextpnr 布局布线 ==="
set +e
"{root}"/nextpnr/build/nextpnr-himbaechel --device xc7a100tcsg324-1 \
    --json {top}.json --vopt xdc="{xdc}" --vopt fasm={top}.fasm --report {top}.rpt 2>&1 | tee "{top}_nextpnr.log"
NP_RC=${{PIPESTATUS[0]}}
set -e
if [ "$NP_RC" -ne 0 ]; then
    echo "ERROR: 布局布线失败（退出码 $NP_RC），完整输出见上方与 {top}_nextpnr.log"
    exit "$NP_RC"
fi

echo "=== [3/5] FASM -> frames ==="
set +e
python3 "{root}"/prjxray/utils/fasm2frames.py --db-root "{root}"/prjxray-db/artix7 \
    --part {DEV} {top}.fasm {top}.frames 2>&1
FR_RC=$?
set -e
if [ "$FR_RC" -ne 0 ]; then
    echo "ERROR: fasm2frames 失败（退出码 $FR_RC）"
    exit "$FR_RC"
fi

echo "=== [4/5] frames -> bit ==="
set +e
"{root}"/prjxray/build/tools/xc7frames2bit \
    --part_file "{root}"/prjxray-db/{FAM}/{DEV}/part.yaml \
    --frm_file {top}.frames --output_file {top}.bit 2>&1
BT_RC=$?
set -e
if [ "$BT_RC" -ne 0 ]; then
    echo "ERROR: xc7frames2bit 失败（退出码 $BT_RC）"
    exit "$BT_RC"
fi

echo "=== [5/5] 修 bit 头部（补 part 名）==="
python3 - <<'PYEOF'
import struct
p = "{top}.bit"
d = bytearray(open(p, "rb").read())
i = 13
lenA = struct.unpack(">H", d[i+1:i+3])[0]
i2 = i + 3 + lenA
if d[i2] == 0x62:
    lenB = struct.unpack(">H", d[i2+1:i2+3])[0]
    datB = b"7a100tcsg324" + bytes([0])
    d = d[:i2] + bytes([0x62]) + struct.pack(">H", len(datB)) + datB + d[i2+3+lenB:]
    open(p, "wb").write(d)
    print("bit 头部已修复")
PYEOF

echo "=== 完成: {top}.bit ==="
ls -lh {top}.bit
"""
        self._run_tool(["bash", "-c", script], "生成bit")

    def on_set_top(self):
        """让用户从工程里所有模块中选顶层。"""
        from PySide6.QtWidgets import QInputDialog
        if not self.project_root:
            QMessageBox.information(self, "提示", t("msg_open_project_first"))
            return
        # 只列用户源文件里的模块。早先这里扫的是 _project_sources()，
        # 它包含 IP 的生成物——替换过 clk_wiz 之后，对话框里就会多出一个
        # clk_wiz_25MHZ 可选项，手一滑选它就是「拿 IP 当顶层」，综合后
        # 报 unconstrained IO (pad reset)。顶层永远应该是用户的设计模块。
        mods = self._project_modules()
        if not mods:
            QMessageBox.information(self, "提示", t("msg_no_project_modules"))
            return
        cur = self.top_module or (self._guess_top() or mods[0])
        idx = mods.index(cur) if cur in mods else 0
        name, ok = QInputDialog.getItem(self, "设置顶层",
                                        "选择顶层模块：", mods, idx, False)
        if ok and name:
            self.top_module = name
            self.log.append(f"[工程] 顶层 = {self.top_module}")
            if self.project_config:
                self.project_config.top = name
                from compat.project import save as _save_cfg
                _save_cfg(self.project_config)
            # 写回 .xpr（如果有）
            xprs = list(self.project_root.glob("*.xpr"))
            if xprs:
                from compat.xpr import write_xpr
                write_xpr(self.project_root, self.top_module)
                self.log.append(f"[工程] 已更新 {xprs[0].name}")

    def _project_modules(self) -> list[str]:
        """用户源文件里定义的模块名（不含 IP 生成物）。

        用来校验「顶层候选」是否真的存在——只信配置里的字符串是不够的。

        读**工程清单**而不是打开工程时的缓存：用户刚新建了含顶层模块的
        文件、还没重新打开工程，缓存里没有它，顶层就会被静默换掉（审计 F2/S4）。
        清单与导出用同一份，保证「能选作顶层的模块」=「会进 .xpr 的文件」。
        """
        from compat import project_manifest as pm
        files: list[Path] = []
        if self.project_root:
            m = self._project_manifest()
            if m is not None:
                # 过滤掉本鱼生成的 IP 替代模块 `<IP>_compat.v`：
                # 它们的 module 名与原 IP 相同，被选成顶层会直接综合失败（审计 N2）
                files = [f for f in pm.resolve(self.project_root, m)["sources"]
                         if not replacements_mod.is_generated(f)]
        if not files:
            info = getattr(self, "_xpr_info", None)
            files = (info.get("sources") or []) if info else []
        if not files:
            files = [f for f in self._project_sources()
                     if not replacements_mod.is_generated(f)]
        mods: list[str] = []
        for f in files:
            if not f.exists() or f.suffix not in (".v", ".sv"):
                continue
            try:
                txt = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            mods.extend(re.findall(r"^\s*module\s+(\w+)", txt, re.M))
        return mods

    def _guess_top(self) -> str | None:
        """优先：用户指定 > .xpr 记录的顶层 > 第一个用户模块。

        **每个候选都必须真的存在于源文件里**，否则换下一个。

        2026-12-09 的 bug：`.fpga-compat.json` 里存了 `clk_wiz_25MHZ`
        （一个 IP 生成物），`on_open` 不加校验地采用它，综合就以这个
        IP 模块为顶层——它的 clk_in1/reset/clk_out1/locked 全变成顶层
        pad，nextpnr 报 `unconstrained IO not supported (pad reset)`，
        同时 `create_clock [get_ports CLK100MHZ]` 也匹配不到任何端口。
        """
        mods = self._project_modules()
        info = getattr(self, "_xpr_info", None)
        for cand in (self.top_module, (info or {}).get("top")):
            if cand and cand in mods:
                return cand
        # 配置和 .xpr 都给不出有效顶层：退到第一个用户模块
        return mods[0] if mods else None

    def on_build(self):
        if not self.project_root:
            QMessageBox.information(self, "提示", t("msg_open_project_first"))
            return
        self.log.append("[构建] 开始...")
        self.statusBar().showMessage("构建中...")

        self.proc = QProcess(self)
        self.proc.setWorkingDirectory(str(self.project_root))
        env = os.environ.copy()
        env["PATH"] = f"{TOOLS / '.toolchain' / 'oss-cad-suite' / 'bin'}:{env.get('PATH','')}"
        env["PYTHONPATH"] = ":".join([str(TOOLS / '.pylib'), str(TOOLS / 'prjxray'), env.get('PYTHONPATH','')])
        self.proc.setProcessEnvironment(_to_qenv(env))
        self.proc.readyReadStandardOutput.connect(self._read_out)
        self.proc.readyReadStandardError.connect(self._read_err)
        self.proc.finished.connect(self._build_done)
        self.proc.start("bash", ["-c", "./build.sh 2>&1 || true"])

    def _read_out(self):
        data = bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace")
        if data:
            self.log.append(data.rstrip())

    def _read_err(self):
        data = bytes(self.proc.readAllStandardError()).decode("utf-8", "replace")
        if data:
            self.log.append("[stderr] " + data.rstrip())

    def _build_done(self, code, status):
        self.statusBar().showMessage(f"构建结束 (code={code})")
        self.log.append(f"[构建] 结束，退出码 {code}")

    def on_flash(self):
        """烧录：选 bit → 擦除 + 烧录（单流程）→ 报错。"""
        if getattr(self, "_flashing", False):
            QMessageBox.information(self, "提示", t("msg_flash_running"))
            return
        start_dir = str(self.project_root) if self.project_root else str(Path.home())
        bit, _ = QFileDialog.getOpenFileName(self, "选择 bit 文件", start_dir, "Bitstream (*.bit);;所有文件 (*)")
        if not bit:
            return

        from compat.config import get as _cfg
        board = _cfg("board")
        env = os.environ.copy()
        env["PATH"] = f"{TOOLS / '.toolchain' / 'oss-cad-suite' / 'bin'}:{env.get('PATH','')}"

        self._flashing = True
        self.act_flash.setEnabled(False)
        self.log.append(f"[烧录] {Path(bit).name}：擦除 + 烧录...")

        # 默认只烧 SRAM（快）；用户明确要求擦 flash 时才加 --bulk-erase
        from PySide6.QtWidgets import QMessageBox
        erase = QMessageBox.question(self, "烧录方式",
                                     "是否先擦除 SPI flash？（慢，通常不需要）\n\n"
                                     "选 No：只烧 SRAM（快，断电丢失）\n"
                                     "选 Yes：先擦 flash 再烧（慢，持久）",
                                     QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if erase == QMessageBox.Yes:
            shell = (
                f"openFPGALoader -b {board} --bulk-erase 2>&1 || echo '(擦除失败，继续)'; "
                f"echo '--- 烧录 ---'; openFPGALoader -b {board} '{bit}' 2>&1"
            )
            self.log.append("[烧录] 先擦除 flash（慢）")
        else:
            shell = f"openFPGALoader -b {board} '{bit}' 2>&1"
            self.log.append("[烧录] 只烧 SRAM（快）")
        p = QProcess(self)
        p.setProcessEnvironment(_to_qenv(env))
        p.readyReadStandardOutput.connect(lambda: self.log.append(
            bytes(p.readAllStandardOutput()).decode('utf-8', 'replace').rstrip()))
        p.readyReadStandardError.connect(lambda: self.log.append(
            "[stderr] " + bytes(p.readAllStandardError()).decode('utf-8', 'replace').rstrip()))
        p.finished.connect(self._flash_done)
        self._flash_proc = p
        p.start("bash", ["-c", shell])

    def _flash_done(self, code, status):
        self._flashing = False
        self.act_flash.setEnabled(True)
        if code != 0:
            self.log.append(f"[烧录] 失败 code={code}")
            QMessageBox.critical(self, t("msg_flash_failed"), f"openFPGALoader exit {code}")
        else:
            self.log.append("[烧录] 完成（可以继续烧下一个）")
            self.statusBar().showMessage("烧录完成")

    def _on_log_link(self, url):
        """日志里点 文件:行号 跳转。"""
        s_ = url.toString()
        if not s_.startswith("file://"):
            return
        path, _, line = s_[len("file://"):].partition(":")
        p = Path(path)
        try:
            line_no = int(line) if line else 1
        except ValueError:
            line_no = 1
        if not p.exists():
            return
        self._open_file(p)
        ed = self.editor
        if ed:
            block = ed.document().findBlockByNumber(line_no - 1)
            if block.isValid():
                cur = ed.textCursor()
                cur.setPosition(block.position())
                ed.setTextCursor(cur)
                ed.centerCursor()
                ed.setFocus()

    def _log_file_link(self, path: Path, line: int = 0, msg: str = ""):
        """输出可点击的 文件:行 日志。"""
        href = f"file://{path}:{line}"
        name = path.name
        self.log.append(f'<a href="{href}">{name}:{line}</a> {msg}')

    def on_check_syntax(self):
        from gui.syntax import check_file
        if not self.current_file:
            # 检查当前编辑器内容（未保存的文件）
            QMessageBox.information(self, "提示", "先打开或保存一个文件")
            return
        errs = check_file(self.current_file, ROOT)
        if not errs:
            self.log.append(f"[语法] {self.current_file.name}: 通过")
            self.statusBar().showMessage("语法检查通过")
            return
        self.log.append(f"[语法] {self.current_file.name}: {len(errs)} 个问题")
        for e in errs[:20]:
            self.log.append(f"  行 {e['line']}: {e['msg']}")
        self.statusBar().showMessage(f"语法检查: {len(errs)} 个问题")

    def on_ip(self):
        from gui.ip_dialog import IpDialog
        dlg = IpDialog(self, self.project_root)
        if dlg.exec() != QDialog.Accepted:
            return
        code = dlg.generated_code()
        name = dlg.generated_name()
        if not code.strip():
            return
        if self.project_root:
            # 写到工程的实际源目录（优先 sources_1/new，否则 rtl/）
            srcs = self._project_sources()
            if srcs:
                ip_dir = srcs[0].parent
            else:
                ip_dir = self.project_root / "rtl"
            ip_dir.mkdir(parents=True, exist_ok=True)
            out = ip_dir / f"{name}.v"
        else:
            out, _ = QFileDialog.getSaveFileName(self, "保存 IP 模块", f"{name}.v", "Verilog (*.v)")
            if not out:
                return
            out = Path(out)
        out.write_text(code, encoding="utf-8")
        self._open_file(out)
        self._refresh_tree()
        self.log.append(f"[IP] 已生成 {out}")


def _to_qenv(env: dict):
    from PySide6.QtCore import QProcessEnvironment
    qe = QProcessEnvironment()
    for k, v in env.items():
        qe.insert(k, v)
    return qe


def main():
    app = QApplication(sys.argv)
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
