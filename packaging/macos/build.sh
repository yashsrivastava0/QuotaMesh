#!/bin/sh
# Build dist/QuotaMesh.app and a disk image. Run on a Mac, from anywhere:
#   python3 -m venv .venv && .venv/bin/python -m pip install ".[mac]"
#   PYTHON=.venv/bin/python packaging/macos/build.sh
set -eu
cd "$(dirname "$0")/../.."
python="${PYTHON:-python3}"
version=$("$python" -c "import quotamesh; print(quotamesh.__version__)")
rm -rf dist/QuotaMesh dist/QuotaMesh.app
"$python" -m PyInstaller --noconfirm --distpath dist --workpath build packaging/macos/QuotaMesh.spec
rm -rf dist/QuotaMesh # The loose files; the app has its own copy.
codesign --verify --deep --strict dist/QuotaMesh.app

image="dist/QuotaMesh-$version-$(uname -m).dmg"
staging=$(mktemp -d)
trap 'rm -rf "$staging"' EXIT
ditto dist/QuotaMesh.app "$staging/QuotaMesh.app"
ln -s /Applications "$staging/Applications"
hdiutil create -quiet -ov -volname QuotaMesh -srcfolder "$staging" -format UDZO "$image"
echo "$image"
