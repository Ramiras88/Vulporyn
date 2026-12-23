#!/bin/bash
# Build only on a fresh macOS runner, from the checkout root.
set -euo pipefail
[[ $(uname -s) == Darwin && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
root=$PWD
work=$(mktemp -d "$RUNNER_TEMP/vulp-build.XXXXXX")
out="$root/dist"
mkdir -p "$out"
app="$out/Vulporyn.app"
name="Vulporyn-0.1.2-preview-macos-$(uname -m)"
export HOMEBREW_NO_ANALYTICS=1 HOMEBREW_NO_INSTALL_CLEANUP=1
brew install --force-bottle python@3.14 pygobject3 vte3 gobject-introspection
"$(brew --prefix python@3.14)/bin/python3.14" -m venv --system-site-packages "$work/env"
py="$work/env/bin/python"
"$py" -Im pip install --only-binary=:all: pyinstaller==6.22.3
export GI_TYPELIB_PATH="$(brew --prefix)/lib/girepository-1.0"
export XDG_DATA_DIRS="$(brew --prefix)/share:/usr/share"
export LANG=en_US.UTF-8
"$py" -IB linux/desktop/vulporyn.py --check
"$py" -IBu macos/gui_smoke.py
icons="$work/jade.iconset"
mkdir "$icons"
for size in 16 32 128 256 512; do
  sips -z "$size" "$size" linux/desktop/jade.png --out "$icons/icon_${size}x${size}.png" >/dev/null
  sips -z "$((size*2))" "$((size*2))" linux/desktop/jade.png --out "$icons/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$icons" -o "$work/jade.icns"
"$py" -Im PyInstaller --windowed --onedir --name Vulporyn --osx-bundle-identifier com.ramiras88.vulporyn \
  --icon "$work/jade.icns" --additional-hooks-dir macos --hidden-import gi.repository.Vte \
  --add-data linux/desktop/jade.png:. --add-data linux/desktop/jade.css:. \
  --add-data linux/desktop/suggestions.tsv:. --add-data LICENSE:. \
  --workpath "$work/build" --distpath "$out" linux/desktop/vulporyn.py
plutil -replace CFBundleShortVersionString -string 0.1.2 "$app/Contents/Info.plist"
plutil -replace CFBundleVersion -string 0.1.2 "$app/Contents/Info.plist"
codesign --force --sign - "$app"
codesign --verify --deep --strict --verbose=2 "$app"
mkdir "$work/image"
ditto "$app" "$work/image/Vulporyn.app"
ln -s /Applications "$work/image/Applications"
cp LICENSE "$work/image/"
hdiutil create -quiet -volname Vulporyn -srcfolder "$work/image" -format UDZO "$out/$name.dmg"
hdiutil verify "$out/$name.dmg"
hdiutil attach -nobrowse -readonly -mountpoint "$work/disk" "$out/$name.dmg"
trap 'hdiutil detach "$work/disk"' EXIT
ditto "$work/disk/Vulporyn.app" "$work/Installed Copy.app"
exe="$work/Installed Copy.app/Contents/MacOS/Vulporyn"
codesign --verify --deep --strict "$work/Installed Copy.app"
mkdir "$work/home"
cd "$work/home"
export HOME=$PWD SHELL=/bin/zsh ZDOTDIR=$PWD
unset GI_TYPELIB_PATH XDG_DATA_DIRS PYTHONPATH
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
"$exe" --check
printf '%s\n' '[[ -t 0 && -n $ZSH_VERSION && $TERM_PROGRAM == Vulporyn ]] && print -r -- "$TERM_PROGRAM_VERSION" > "$HOME/ready"' 'exit' > .zshrc
"$exe" &
pid=$!
for ((i=0;i<150;i++)); do
  if ! kill -0 "$pid" 2>/dev/null; then break; fi
  sleep 0.2
done
if kill -0 "$pid" 2>/dev/null; then kill "$pid"; exit 1; fi
wait "$pid"
[[ $(<ready) == 0.1.2 ]]
cd "$out"
shasum -a 256 "$name.dmg" | tee "$name.sha256"
printf 'VP_MAC_DMG_PASS: copied app, Zsh PTY and clean exit\n'
