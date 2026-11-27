# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['gui/main.py'],
    pathex=['/Users/linyuanqing/大肥鱼/.pylib'],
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
