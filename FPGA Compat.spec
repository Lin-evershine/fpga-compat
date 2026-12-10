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


a = Analysis(
    ['gui/main.py'],
    pathex=_EXTRA_PATHS,
    binaries=[],
    # 工具链跟着 app 一起分发——用户双击就能用，不需要另装。
    # 目标路径必须是 Contents/Resources/tools：gui/main.py 的 _find_tools()
    # 第一优先级就是这里（_ROOT.parent / "Resources" / "tools"）。
    datas=[('compat', 'compat'), ('gui', 'gui'),
           ('dist_tools', 'tools')],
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
