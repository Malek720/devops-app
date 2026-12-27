#!/usr/bin/env bash
# Builds DevOps_Dashboard-x86_64.AppImage from devops_dashboard.py.
# Needs: uv (pip install uv), curl, and internet access to PyPI and GitHub.
set -euo pipefail
cd "$(dirname "$0")"

# Usage: ./build-appimage.sh            -> DevOps Dashboard
#        ./build-appimage.sh setup      -> DevOps Setup (installer + dashboard in one file)
KIND="${1:-dashboard}"
VERSION=1.0.0
PYSIDE=6.7.3                      # manylinux_2_28 wheels: runs on glibc 2.28+ (most distros since 2019)
BUILD=build
if [ "$KIND" = setup ]; then
  NAME="DevOps Setup"; ID=devops-setup; MAIN=devops_setup.py; OUT="DevOps_Setup-${VERSION}-x86_64.AppImage"
else
  NAME="DevOps Dashboard"; ID=devops-dashboard; MAIN=devops_dashboard.py; OUT="DevOps_Dashboard-${VERSION}-x86_64.AppImage"
fi
APPDIR="$BUILD/$ID.AppDir"

rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/app" "$APPDIR/usr/lib" "$BUILD"

echo "==> Portable Python 3.12"
uv python install 3.12 >/dev/null
PY_SRC="$(dirname "$(dirname "$(uv python find 3.12)")")"
cp -a "$(readlink -f "$PY_SRC")" "$APPDIR/usr/python"
PY="$APPDIR/usr/python/bin/python3.12"
rm -f "$APPDIR"/usr/python/lib/python3.12/EXTERNALLY-MANAGED

echo "==> PySide6 $PYSIDE"
"$PY" -m pip install --quiet --no-cache-dir --no-compile "PySide6-Essentials==$PYSIDE"

echo "==> Trim unused parts"
SP="$APPDIR/usr/python/lib/python3.12/site-packages"
Q="$SP/PySide6"
rm -rf "$Q"/{assistant,designer,linguist,lrelease,lupdate,qmlformat,qmllint,qmlls,qmlcachegen,qmltyperegistrar,rcc,uic,balsam,balsamui,svgtoqml} \
       "$Q"/Qt/qml "$Q"/Qt/translations "$Q"/include "$Q"/typesystems "$Q"/glue "$Q"/scripts \
       "$Q"/Qt/libexec "$Q"/Qt/metatypes 2>/dev/null || true
for m in Qml QmlModels QmlWorkerScript QmlMeta QmlCompiler Quick QuickControls2 QuickControls2Impl QuickControls2Basic \
         QuickControls2BasicStyleImpl QuickTemplates2 QuickLayouts QuickShapes QuickTest QuickWidgets QuickParticles \
         Designer DesignerComponents UiTools Help Pdf PdfQuick PdfWidgets Sql Test Concurrent \
         ShaderTools LabsAnimation LabsFolderListModel LabsQmlModels LabsSettings LabsSharedImage LabsWavefrontMesh \
         Svg SvgWidgets OpenGLWidgets Network Xml PrintSupport; do
  rm -f "$Q"/Qt/lib/libQt6${m}.so* "$Q"/Qt${m}.abi3.so "$Q"/Qt${m}.pyi 2>/dev/null || true
done
rm -f "$Q"/Qt/lib/libQt6WaylandCompositor*.so* "$Q"/Qt/lib/libQt6WaylandEglCompositor*.so* "$Q"/libpyside6qml* 2>/dev/null; rm -rf "$Q"/Qt/plugins/wayland-graphics-integration-server "$Q"/Qt/plugins/imageformats/libqpdf.so "$Q"/Qt/plugins/platforminputcontexts/libqtvirtualkeyboardplugin.so "$Q"/Qt/plugins/platforms/libqvnc.so "$Q"/Qt/plugins/egldeviceintegrations/libqeglfs-kms-integration.so 2>/dev/null
rm -f "$Q"/Qt/lib/libQt6Qml*.so* "$Q"/Qt/lib/libQt6Quick*.so* "$Q"/Qt/lib/libQt6Labs*.so* "$Q"/QtQml*.abi3.so "$Q"/QtQuick*.abi3.so 2>/dev/null || true
rm -rf "$Q"/Qt/plugins/imageformats/libqsvg.so "$Q"/Qt/plugins/iconengines 2>/dev/null || true
rm -rf "$Q"/Qt/plugins/{qmltooling,sqldrivers,designer,assetimporters,geometryloaders,sceneparsers,renderers,networkinformation,tls,generic,printsupport} 2>/dev/null || true
rm -rf "$APPDIR"/usr/python/lib/python3.12/{test,idlelib,tkinter,turtledemo,ensurepip,lib2to3} \
       "$APPDIR"/usr/python/lib/{libtcl*,libtk*,tcl*,tk*,itcl*,thread*} "$APPDIR"/usr/python/include "$APPDIR"/usr/python/share 2>/dev/null || true
rm -rf "$SP"/pip* "$SP"/setuptools* 2>/dev/null || true
find "$APPDIR" -name "__pycache__" -type d -prune -exec rm -rf {} +

echo "==> Fallback libxcb-cursor (needed by Qt on X11, missing on some distros)"
if [ -f vendor/libxcb-cursor.so.0 ]; then cp vendor/libxcb-cursor.so.0 "$APPDIR/usr/lib/"; fi

echo "==> App files"
cp devops_dashboard.py devops_setup.py devops-dashboard.png "$APPDIR/usr/app/"
cp devops-dashboard.png "$APPDIR/$ID.png"
cp devops-dashboard.png "$APPDIR/.DirIcon"
cat > "$APPDIR/$ID.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=$NAME
Comment=DevOps CI/CD project
Exec=$ID
Icon=$ID
Categories=Development;
Terminal=false
StartupWMClass=$ID
EOF
cat > "$APPDIR/AppRun" <<'EOF'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
export DEVOPS_DASHBOARD_APPIMAGE=1
export DEVOPS_DASHBOARD_ORIG_LD_LIBRARY_PATH="${LD_LIBRARY_PATH:-}"
# use the bundled libxcb-cursor only when the system has none (Qt needs it on X11)
if ! { /sbin/ldconfig -p 2>/dev/null || ldconfig -p 2>/dev/null; } | grep -q 'libxcb-cursor.so.0'; then
  export LD_LIBRARY_PATH="${LD_LIBRARY_PATH:+$LD_LIBRARY_PATH:}$HERE/usr/lib"
fi
export PYTHONNOUSERSITE=1
unset PYTHONHOME PYTHONPATH
if [ -n "${WAYLAND_DISPLAY:-}" ] && [ -z "${QT_QPA_PLATFORM:-}" ]; then export QT_QPA_PLATFORM="wayland;xcb"; fi
exec "$HERE/usr/python/bin/python3.12" -s "$HERE/usr/app/__MAIN__" "$@"
EOF
sed -i "s/__MAIN__/$MAIN/" "$APPDIR/AppRun"
chmod +x "$APPDIR/AppRun"

echo "==> appimagetool"
if [ ! -x "$BUILD/appimagetool" ]; then
  curl -fsSL -o "$BUILD/appimagetool" \
    https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage
  chmod +x "$BUILD/appimagetool"
fi
ARCH=x86_64 APPIMAGE_EXTRACT_AND_RUN=1 "$BUILD/appimagetool" --no-appstream "$APPDIR" "$OUT"
ls -lh "$OUT"
