#!/bin/bash
# Build only on a fresh macOS runner, from the checkout root.
set -euo pipefail
[[ $(uname -s) == Darwin ]]
if [[ ${RUNNER_ENVIRONMENT:-} != github-hosted ]]; then
  # Alternative disposable runner: only the dedicated arm64 DMG workflow.
  [[ ${CI:-} == true && -n ${CM_BUILD_ID:-} && ${CM_BUILD_DIR:-} == "$PWD" ]]
  [[ ${CM_BRANCH:-} == ci/codemagic-macos && ${VP_DMG_ONLY:-} == true && $(uname -m) == arm64 ]]
  RUNNER_TEMP=${TMPDIR:-/tmp}
fi
if [[ ${VP_DMG_ONLY:-false} == true ]]; then
  printf 'VP_MAC_DMG_ONLY: packaging and installed copy only\n'
else
  python3 -IB macos/zsh_smoke.py
fi
root=$PWD
work=$(mktemp -d "$RUNNER_TEMP/vulp-build.XXXXXX")
out="$root/dist"
mkdir -p "$out"
app="$out/Vulporyn.app"
version=0.1.2-beta.1
name="Vulporyn-$version-macos-$(uname -m)"
export HOMEBREW_NO_ANALYTICS=1 HOMEBREW_NO_INSTALL_CLEANUP=1
if [[ $(uname -m) == x86_64 ]]; then
  # Last known complete Intel bottle set. Only in this disposable runner.
  export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALL_FROM_API=1
  export HOMEBREW_NO_INSTALLED_DEPENDENTS_CHECK=1
  brew_repo=$(brew --repository)
  core="$brew_repo/Library/Taps/homebrew/homebrew-core"
  pin() {
    local dir=$1 repo=$2 rev=$3
    if [[ ! -d "$dir/.git" ]]; then git init "$dir"; fi
    git -C "$dir" fetch --no-tags --depth=1 "https://github.com/Homebrew/$repo.git" "$rev"
    git -C "$dir" checkout --detach "$rev"
    test "$(git -C "$dir" rev-parse HEAD)" = "$rev"
  }
  pin "$brew_repo" brew 7b335b6267964663b5dfcefd09ec394747caab05
  pin "$core" homebrew-core fbb6990e8a9d2d0409e14eb9d0c6d728ddf4b1ab
fi
brew install --force-bottle python@3.14 pygobject3 vte3 gobject-introspection
if [[ $(uname -m) == x86_64 ]]; then
  # VTE 0.84.1 needs ABI 34. Hosted images may already have simdutf 9.1
  # for Node. Keep it intact and add only the missing 9.0 runtime alongside.
  abi="$(brew --prefix simdutf)/lib/libsimdutf.34.dylib"
  if [[ ! -f "$abi" ]]; then
    brew fetch --bottle-tag=sonoma simdutf
    bottle=$(brew --cache --bottle-tag=sonoma simdutf)
    printf '%s  %s\n' 4f593577ae6fd8b39823ee31614b4680c231294120e57ebcdb1ec2541ec44b85 "$bottle" | shasum -a 256 -c -
    tar -xzf "$bottle" -C "$work" simdutf/9.0.0/lib
    lib="$work/simdutf/9.0.0/lib/libsimdutf.34.dylib"
    lipo "$lib" -verify_arch x86_64
    test ! -L "$abi"
    cp -nL "$lib" "$abi"
    cmp "$lib" "$abi"
  fi
  otool -L "$(brew --prefix vte3)/lib/libvte-2.91.0.dylib" | grep -F 'libsimdutf.34.dylib'
fi
"$(brew --prefix python@3.14)/bin/python3.14" -m venv --system-site-packages "$work/env"
py="$work/env/bin/python"
"$py" -Im pip install --only-binary=:all: pyinstaller==6.22.3
export GI_TYPELIB_PATH="$(brew --prefix)/lib/girepository-1.0"
export XDG_DATA_DIRS="$(brew --prefix)/share:/usr/share"
export LANG=en_US.UTF-8
export VP_BUILD_CRYPTO="$(brew --prefix openssl@3)/lib/libcrypto.3.dylib"
test -s "$VP_BUILD_CRYPTO"
if [[ ${VP_DMG_ONLY:-false} != true ]]; then
  "$py" -IB macos/portable_smoke.py
  "$py" -IB macos/test_updates_mac.py
  "$py" -IB linux/desktop/vulporyn.py --check
  "$py" -IBu macos/gui_smoke.py
fi
icons="$work/jade.iconset"
mkdir "$icons"
for size in 16 32 128 256 512; do
  sips -z "$size" "$size" linux/desktop/jade.png --out "$icons/icon_${size}x${size}.png" >/dev/null
  sips -z "$((size*2))" "$((size*2))" linux/desktop/jade.png --out "$icons/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$icons" -o "$work/jade.icns"
"$py" -Im PyInstaller --windowed --onedir --name Vulporyn --osx-bundle-identifier com.ramiras88.vulporyn \
  --icon "$work/jade.icns" --additional-hooks-dir macos --hidden-import gi.repository.Vte \
  --hidden-import cairo --hidden-import cairo._cairo --hidden-import gi._gi_cairo \
  --add-binary "$(brew --prefix vte3)/lib/libvte-2.91.0.dylib:." \
  --add-binary "$VP_BUILD_CRYPTO:." \
  --add-data linux/desktop/jade.png:. --add-data linux/desktop/jade.css:. \
  --add-data linux/desktop/suggestions.tsv:. --add-data LICENSE:. \
  --workpath "$work/build" --distpath "$out" linux/desktop/vulporyn.py
test -s "$app/Contents/Frameworks/libcrypto.3.dylib"
test -s "$app/Contents/Frameworks/cairo/"_cairo*.so
test -s "$app/Contents/Frameworks/gi/"_gi_cairo*.so
test -s "$app/Contents/Frameworks/libvte-2.91.0.dylib"
test -s "$app/Contents/Resources/gi_typelibs/Vte-2.91.typelib"
otool -L "$app/Contents/Frameworks/libvte-2.91.0.dylib"
plutil -replace CFBundleShortVersionString -string "${version%%-*}" "$app/Contents/Info.plist"
plutil -replace CFBundleVersion -string "${version%%-*}b${version##*.}" "$app/Contents/Info.plist"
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
unset GI_TYPELIB_PATH XDG_DATA_DIRS PYTHONPATH VP_BUILD_CRYPTO
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
"$exe" --check
printf '%s\n' '[[ -t 0 && -n $ZSH_VERSION && $TERM_PROGRAM == Vulporyn ]] && print -r -- "$TERM_PROGRAM_VERSION" > "$HOME/ready"' 'exit' > .zshrc
"$exe" 2>"$work/gui.stderr" &
pid=$!
for ((i=0;i<150;i++)); do
  if ! kill -0 "$pid" 2>/dev/null; then break; fi
  sleep 0.2
done
if kill -0 "$pid" 2>/dev/null; then kill "$pid"; exit 1; fi
wait "$pid"
if grep -Eq 'Traceback|[[:alpha:]]+Error:|foreign struct converter|Failed to execute script' "$work/gui.stderr"; then
  printf 'Installed copy raised an exception during GUI startup\n' >&2
  exit 1
fi
[[ $(<ready) == "$version" ]]
printf 'VP_MAC_CAIRO_PASS: bundled bindings, no GUI startup exception\n'
cd "$out"
shasum -a 256 "$name.dmg" | tee "$name.sha256"
printf 'VP_MAC_DMG_PASS: copied app, Zsh PTY and clean exit\n'
