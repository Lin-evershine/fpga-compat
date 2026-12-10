#!/bin/bash
# 打包 macOS .app
#
# 为什么要这么麻烦：oss-cad-suite 自带一整套 Qt（6.10，130 个 framework），
# PyInstaller 在 Analysis 阶段会顺着 @rpath 依赖链把它捞进 app，
# 盖掉 PySide6 的 Qt 6.8 → 打出来的 .app 一启动就 ImportError（符号对不上）。
#
# spec 里的 datas 已排除 Frameworks 文件，但只排文件不够——依赖解析会从磁盘
# 再找回来（连改名成 Frameworks.hidden 都会被当普通目录收进去）。
# 所以必须打包期间把整个目录移到项目外，打完再放回。
#
# 用法：./build_app.sh
set -euo pipefail

cd "$(dirname "$0")"

PYSIDE_VERSION="6.8.3"
FW="tools/.toolchain/oss-cad-suite/Frameworks"
FW_BACKUP="/tmp/oss_fw_backup_$$"

# 保证无论怎么退出都把 Frameworks 放回原位
restore() {
    if [ -d "$FW_BACKUP" ] && [ ! -d "$FW" ]; then
        mv "$FW_BACKUP" "$FW"
        echo "[打包] Frameworks 已放回"
    fi
}
trap restore EXIT INT TERM

echo "[1/5] 检查依赖"
PYTHONPATH="$HOME/.pylib" python3 -c "import PySide6, PyInstaller" 2>/dev/null || {
    echo "缺依赖。先装："
    echo "  python3 -m pip install --target ~/.pylib 'PySide6==$PYSIDE_VERSION' pyinstaller"
    exit 1
}
ACTUAL=$(PYTHONPATH="$HOME/.pylib" python3 -c "import PySide6; print(PySide6.__version__)")
echo "      PySide6 $ACTUAL"
echo "[1/5] 检查依赖 ✓"

echo "[2/5] 临时移走 oss-cad-suite 的 Qt"
[ -d "$FW" ] && mv "$FW" "$FW_BACKUP" && echo "      $FW → $FW_BACKUP"

echo "[3/5] 清缓存并打包"
rm -rf "$HOME/Library/Application Support/pyinstaller" build "dist/FPGA Compat.app" 2>/dev/null || true
PYTHONPATH="$HOME/.pylib" python3 -m PyInstaller --noconfirm "FPGA Compat.spec"

echo "[4/5] 验收产物"
APP="dist/FPGA Compat.app"
QT_VER=$(/usr/libexec/PlistBuddy -c "Print :CFBundleShortVersionString" \
    "$APP/Contents/Frameworks/QtCore.framework/Versions/A/Resources/Info.plist" 2>/dev/null || echo "?")
APP_VER=$(/usr/libexec/PlistBuddy -c "Print :CFBundleShortVersionString" \
    "$APP/Contents/Info.plist" 2>/dev/null || echo "?")
echo "      app 版本 $APP_VER / 打包进去的 Qt $QT_VER"
if [ "$QT_VER" != "${ACTUAL%.*}" ] && [ "$QT_VER" != "$ACTUAL" ]; then
    echo "      ⚠️  Qt 版本和 PySide6 不一致，启动可能崩溃！"
else
    echo "      Qt 版本匹配 ✓"
fi

echo "[5/5] 打 tar.gz"
# 只删**当前版本**的旧包。早先用 v* 通配，把 dist/ 里 v1.7 的历史发布包
# 一起删了——那是不可恢复的（GitHub Release 上还有，但本地没了）。
rm -f "dist/FPGA_Compat_macOS_v${APP_VER}.tar.gz"
tar czf "dist/FPGA_Compat_macOS_v${APP_VER}.tar.gz" -C dist "FPGA Compat.app"
ls -lh "dist/FPGA_Compat_macOS_v${APP_VER}.tar.gz" | awk '{print "      ", $5, $9}'

echo
echo "完成。验证启动： open '$APP'"
