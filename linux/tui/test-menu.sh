#!/usr/bin/env bash
set -eu
export VP_TOOLS=$(cd -- "$(dirname -- "$0")" && pwd -P)
t=$(mktemp -d "${TMPDIR:-/tmp}/vulp-menu.XXXXXXXX")
trap 'rm -rf -- "$t"' EXIT
export VP_SESSION="$t/session"
mkdir -p "$VP_SESSION" "$t/src" "$t/dst"
cd "$t/src"
[[ -f $VP_TOOLS/mc-bridge.sh ]] || { echo 'FAIL: missing MC bridge'; exit 1; }
name='-Данные 100% $v'
printf 'sample' > "$name"
if bash "$VP_TOOLS/mc-bridge.sh" copy 'sftp://other/path' "$name";then exit 1;fi
bash "$VP_TOOLS/mc-bridge.sh" copy "$PWD" "$name"
cd "$t/dst"
if bash "$VP_TOOLS/mc-bridge.sh" paste "$t/src" <<< y;then exit 1;fi
bash "$VP_TOOLS/mc-bridge.sh" paste "$PWD" <<< y
cmp -- "$t/src/$name" "$name"
if bash "$VP_TOOLS/mc-bridge.sh" copy "$PWD" ..;then exit 1;fi
if bash "$VP_TOOLS/mc-bridge.sh" copy "$PWD" "../src/$name";then exit 1;fi
mkdir "$t/other"; cd "$t/other"; printf changed >> "$t/src/$name"
if bash "$VP_TOOLS/mc-bridge.sh" paste "$PWD" <<< y;then exit 1;fi
[[ ! -e $name ]]
echo 'PASS: MC bridge arguments, copy/paste, reject parent, traversal and stale source'
cd "$t/src"
mkdir -p 'More files/inner'; printf content > 'More files/inner/test'
bash "$VP_TOOLS/mc-bridge.sh" copy "$PWD" "$name" 'More files' || { echo 'FAIL: marked MC group rejected'; exit 1; }
if bash "$VP_TOOLS/mc-bridge.sh" copy "$PWD" "$name" ../other; then exit 1; fi
cd "$t/other"
bash "$VP_TOOLS/mc-bridge.sh" paste "$PWD" <<< y
cmp -- "$t/src/$name" "$name"
cmp 'More files/inner/test' "$t/src/More files/inner/test"
echo 'PASS: MC multiple argv, invalid last path leaves previous selection intact'
