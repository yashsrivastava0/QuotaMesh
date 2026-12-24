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

# Every bundled program and library must run on the oldest macOS the app says it supports.
oldest=$(/usr/libexec/PlistBuddy -c "Print :LSMinimumSystemVersion" dist/QuotaMesh.app/Contents/Info.plist)
find dist/QuotaMesh.app -type f \( -name '*.so' -o -name '*.dylib' -o -perm +111 \) |
  while IFS= read -r file; do
    vtool -show-build "$file" 2>/dev/null | awk -v file="$file" '
      $1 == "cmd" { old = ($2 == "LC_VERSION_MIN_MACOSX") }
      $1 == "minos" || (old && $1 == "version") { print $2, file }'
  done | awk -v oldest="$oldest" '
    { seen++; split($1, needs, "."); split(oldest, has, ".")
      if (needs[1] + 0 > has[1] + 0 || (needs[1] + 0 == has[1] + 0 && needs[2] + 0 > has[2] + 0)) {
        print "needs macOS " $1 ", newer than " oldest ": " $2; bad = 1 } }
    END { if (!seen) print "found no programs or libraries to check"; else if (!bad) print seen " files run on macOS " oldest
          exit bad || !seen }'

image="dist/QuotaMesh-$version-$(uname -m).dmg"
staging=$(mktemp -d)
trap 'rm -rf "$staging"' EXIT
ditto dist/QuotaMesh.app "$staging/QuotaMesh.app"
ln -s /Applications "$staging/Applications"
hdiutil create -quiet -ov -volname QuotaMesh -srcfolder "$staging" -format UDZO "$image"
echo "$image"
