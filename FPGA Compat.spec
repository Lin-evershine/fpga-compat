# -*- mode: python ; coding: utf-8 -*-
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
    datas=[('compat', 'compat'), ('gui', 'gui')],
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
    bundle_identifier=None,
)
