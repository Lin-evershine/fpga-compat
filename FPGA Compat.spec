# -*- mode: python ; coding: utf-8 -*-
#
# 打包依赖（装到 ~/.pylib）：
#   PySide6==6.8.3    ← **不要用 6.10.x**：它的 QtCore.framework 版本号是
#                       "6.10"，而 QtCore.abi3.so 引用的符号是 QtPrivate_6_10_3，
#                       打出来的 .app 一启动就 ImportError: Symbol not found。
#                       6.8.3 实测正常。
#   pyinstaller>=6
#
import os

# 依赖可能装在用户目录的 .pylib（而非 site-packages），需显式加入搜索路径。
# 用环境变量 FPGA_COMPAT_PYLIB 覆盖；默认 ~/.pylib，不存在就留空。
_pylib = os.environ.get("FPGA_COMPAT_PYLIB") or os.path.join(
    os.path.expanduser("~"), ".pylib")
_EXTRA_PATHS = [_pylib] if os.path.isdir(_pylib) else []


def _tool_data():
    """把 tools/ 收进 app —— **跟随符号链接**，因为 tools/ 里全是指向真库的链接。

    为什么用 tools/ 而不是 dist_tools/：
      dist_tools/ 里 nextpnr 只有可执行文件、没有 build/share/（158M 器件数据库），
      打出来的 app 能过 yosys、到 nextpnr 就报
        ERROR: init_share_dirname: unable to determine share/ directory!
      tools/ 是开发时真正在用的那套（nextpnr / prjxray / prjxray-db / .toolchain
      都指向 ~/大肥鱼/ 下的完整真库），照它打才是完整可用的。

    排除 .ccache（编译缓存）。
    **保留 .pylib** —— 里面是 fasm / yaml 这些 prjxray 脚本的依赖，
    没有它们 fasm2frames.py 会在第 3 步 import 失败。
    但要排掉 .pylib 里的 PySide6 / shiboken6 / PyInstaller：
    app 已经自带一套 PySide6（6.8，和打包进去的 Qt 匹配），
    两套混在一起会重演版本撞车。

    ⚠️ oss-cad-suite 的 Frameworks 由 build_app.sh 在打包期间物理移走，
       不能只在这里跳过（PyInstaller 会顺着 @rpath 从磁盘回收 Qt 6.10，
       覆盖 PySide6 的 6.8，导致 app 启动即崩溃）。
    """
    base = 'tools'
    items = []
    for root, dirs, files in os.walk(base, followlinks=True):
        # .ccache 是编译缓存；PySide6 等已由 PyInstaller 自带，不能重复打
        dirs[:] = [d for d in dirs
                   if d not in ('.ccache', 'PySide6', 'shiboken6', 'PyInstaller',
                                '__pycache__')]
        for f in files:
            src = os.path.join(root, f)
            rel = os.path.relpath(root, base)
            dst = 'tools' if rel == '.' else os.path.join('tools', rel)
            items.append((src, dst))
    return items


a = Analysis(
    ['gui/main.py'],
    pathex=_EXTRA_PATHS,
    binaries=[],
    # 工具链跟着 app 一起分发——用户双击就能用，不需要另装。
    # 目标路径必须是 Contents/Resources/tools：gui/main.py 的 _find_tools()
    # 第一优先级就是这里（_ROOT.parent / "Resources" / "tools"）。
    datas=[('compat', 'compat'), ('gui', 'gui')] + _tool_data(),
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='FPGA Compat',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['icon.icns'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='FPGA Compat',
)
app = BUNDLE(
    coll,
    name='FPGA Compat.app',
    icon='icon.icns',
    bundle_identifier='com.fpga-compat.app',
    version='2.0',
)
