"""国际化：中文 / 英文切换。

用法：
    from gui.i18n import t, set_lang, current_lang
    t("file")          # 返回当前语言的文本
    set_lang("en")     # 切换语言

日志双语用：
    from gui.i18n import log_pair
    log_pair("打开工程", "Open project")   # 返回 (zh, en)
"""
from __future__ import annotations

LANG = "zh"   # zh / en


def current_lang() -> str:
    return LANG


def set_lang(lang: str):
    global LANG
    if lang in ("zh", "en"):
        LANG = lang


# 翻译表：key -> (中文, 英文)
T = {
    # 菜单
    "menu_file": ("文件", "File"),
    "menu_edit": ("编辑", "Edit"),
    "menu_project": ("工程", "Project"),
    "menu_impl": ("实现", "Implementation"),
    "menu_help": ("帮助", "Help"),
    "menu_lang": ("语言", "Language"),
    "lang_zh": ("中文", "Chinese"),
    "lang_en": ("English", "English"),

    # 文件
    "new_file": ("新建文件", "New File"),
    "open_file": ("打开文件", "Open File"),
    "save": ("保存", "Save"),
    "quit": ("退出", "Quit"),
    "undo": ("撤销", "Undo"),
    "about": ("关于", "About"),
    "help": ("使用说明", "User Guide"),

    # 工程
    "new_project": ("新建工程", "New Project"),
    "open_project": ("打开工程", "Open Project"),
    "add_file": ("加入文件", "Add Files"),
    "remove_file": ("移除文件", "Remove File"),
    "gen_tb": ("生成 testbench", "Generate Testbench"),
    "set_top": ("设置顶层", "Set Top Module"),
    "ip_config": ("IP 配置", "IP Configuration"),
    "export_xpr": ("导出工程（给 Vivado）", "Export Project (for Vivado)"),

    # 实现
    "check_syntax": ("检查语法", "Check Syntax"),
    "simulate": ("仿真", "Simulate"),
    "waveform": ("波形查看器", "Waveform Viewer"),
    "serial": ("串口终端", "Serial Terminal"),
    "synthesize": ("综合", "Synthesize"),
    "gen_bit": ("生成 bit", "Generate Bitstream"),
    "resource_report": ("资源/时序报告", "Resource/Timing Report"),
    "build": ("构建", "Build"),
    "flash": ("烧录", "Program"),

    # 日志（双语）
    "log_ready": ("就绪。打开工程开始。", "Ready. Open a project to begin."),
    "log_open_project": ("打开工程", "Open project"),
    "log_new_project": ("新建工程", "New project"),
    "log_open_file": ("打开文件", "Open file"),
    "log_save": ("保存", "Saved"),
    "log_gen_tb": ("生成 testbench", "Generate testbench"),
    "log_export_xpr": ("导出工程", "Export project"),
    "log_flash": ("烧录", "Programming"),
    "log_flash_ok": ("烧录成功", "Programming succeeded"),
    "log_flash_fail": ("烧录失败", "Programming failed"),
    "log_sim": ("仿真", "Simulate"),
    "log_synth": ("综合", "Synthesize"),
    "log_gen_bit": ("生成 bit", "Generate bitstream"),
    "log_syntax_ok": ("语法检查通过", "Syntax check passed"),
    "log_syntax_fail": ("语法检查发现问题", "Syntax check found issues"),
    "log_ip_gen": ("已生成 IP 模块", "IP module generated"),
    "log_top_set": ("顶层设为", "Top set to"),

    # 对话框标题
    "dlg_open_project": ("打开工程", "Open Project"),
    "dlg_open_file": ("打开文件", "Open File"),
    "dlg_save_file": ("保存文件", "Save File"),
    "dlg_select_bit": ("选择 bit 文件", "Select Bitstream"),
    "dlg_report": ("资源/时序报告", "Resource/Timing Report"),
    "dlg_wave": ("波形查看器", "Waveform Viewer"),
    "dlg_ip": ("IP 配置 — 块存储器", "IP Configuration — Block Memory"),
    "dlg_help": ("使用说明", "User Guide"),
    "dlg_error": ("错误", "Error"),
    "dlg_warning": ("警告", "Warning"),
    "btn_close": ("关闭", "Close"),
    "btn_download": ("一键下载", "Download"),
    "dlg_toolchain_missing": ("工具链缺失", "Toolchain Missing"),
    "btn_cancel": ("取消", "Cancel"),
    "btn_ok": ("确定", "OK"),

    # 弹窗内容
    "msg_open_project_first": ("先打开工程", "Open a project first"),
    "msg_no_bit": ("没有 .bit 文件，请先「生成 bit」", "No .bit file. Run \"Generate Bitstream\" first."),
    "msg_flash_running": ("正在烧录，稍等", "Programming in progress, please wait"),
    "msg_select_bit_title": ("选择 bit 文件", "Select Bitstream"),
    "msg_syntax_ok": ("语法检查通过", "Syntax check passed"),
    "msg_no_rpt": ("没有 .rpt 文件，先「生成 bit」", "No .rpt file. Run \"Generate Bitstream\" first."),
    "msg_no_vcd": ("没有 .vcd 文件，先「仿真」", "No .vcd file. Run \"Simulate\" first."),
    "msg_no_tb": ("没有 testbench。请在工程里建 tb/ 目录放 testbench 文件。", "No testbench. Create a tb/ directory with your testbench."),
    "msg_no_rtl": ("rtl/ 里没有 .v 文件", "No .v files in rtl/"),
    "msg_no_module": ("找不到模块", "Module not found"),
    "msg_no_file": ("没有打开的文件", "No file is open"),
    "msg_already_running": ("已有任务在跑", "A task is already running"),
    "msg_overwrite": ("已存在，覆盖？", "already exists. Overwrite?"),
    "msg_remove_file": ("把文件移到 .trash/？", "Move the file to .trash/?"),
    "msg_open_failed": ("打开失败", "Open failed"),
    "msg_save_failed": ("保存失败", "Save failed"),
    "msg_gen_failed": ("生成失败", "Generation failed"),
    "msg_export_failed": ("导出失败", "Export failed"),
    "msg_flash_failed": ("烧录失败", "Programming failed"),
    "msg_flash_timeout": ("探测超时：板子不在线或 USB 没连好", "Detection timeout: board offline or USB not connected"),
    "msg_flash_no_device": ("没检测到 FPGA。检查 USB/电源/驱动。", "No FPGA detected. Check USB/power/driver."),
    "msg_no_project_modules": ("rtl/ 里没有模块", "No modules in rtl/"),
    "msg_no_kicad": ("", ""),
    "dlg_select_top": ("选择顶层模块", "Select Top Module"),
    "dlg_erase_confirm": ("烧录方式", "Programming Mode"),
    "dlg_erase_msg": ("是否先擦除 SPI flash？（慢，通常不需要）\n\n选 No：只烧 SRAM（快，断电丢失）\n选 Yes：先擦 flash 再烧（慢，持久）",
                      "Erase SPI flash first? (slow, usually not needed)\n\nNo: SRAM only (fast, volatile)\nYes: erase flash then program (slow, persistent)"),
}

# 语言显示名
LANG_NAMES = {"zh": "中文", "en": "English"}


def t(key: str) -> str:
    """取当前语言的文本。"""
    entry = T.get(key)
    if not entry:
        return key
    return entry[0] if LANG == "zh" else entry[1]


def log_pair(key: str) -> str:
    """日志双语：返回 "中文 / English" 格式（当前语言在前）。"""
    entry = T.get(key)
    if not entry:
        return key
    zh, en = entry
    if zh == en:
        return zh
    return f"{zh} / {en}" if LANG == "zh" else f"{en} / {zh}"


def log_pair_text(zh: str, en: str) -> str:
    """任意中英文对，返回双语。"""
    if zh == en:
        return zh
    return f"{zh} / {en}" if LANG == "zh" else f"{en} / {zh}"
