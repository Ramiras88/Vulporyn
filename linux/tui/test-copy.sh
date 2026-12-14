#!/usr/bin/env bash
set -eu
here=$(cd -- "$(dirname -- "$0")" && pwd -P)
t=$(mktemp -d "${TMPDIR:-/tmp}/vulp-test.XXXXXXXX")
trap 'rm -rf -- "$t"' EXIT
mkdir -p "$t/src" "$t/dst" "$t/state"
export VP_SESSION="$t/state" VP_TOOLS="$here"
cd "$t/src"
name='01 Отчёт $(echo INJECTION); 100%.txt'
printf 'real bytes\0\377' > "$name"
mkdir -p '02 Папка/empty';printf secret > '02 Папка/.dot'
printf 'private' >.hidden
[[ -r $here/files.bash ]] || { echo 'FAIL: missing ls picker' >&2; exit 1; }
source "$here/files.bash"
vp_ls > "$t/out"
cd "$t/dst"
vp_pick <<< '' > "$t/chosen"
[[ ! -e $name ]]
vp_paste <<< n > "$t/cancel" || :
[[ ! -e $name ]]
vp_paste <<< y > "$t/success"
cmp -- "$t/src/$name" "$name"
printf keep > "$name"
if vp_paste <<< y; then exit 1; fi
[[ $(<"$name") == keep ]]
echo 'PASS: ls snapshot survives cd, confirm, decline, metacharacters, binary contents, no overwrite'
vp_pick < <(printf '\033[B\r') > "$t/folder"
vp_paste <<< y
cmp "$t/src/02 Папка/.dot" '02 Папка/.dot'
[[ -d '02 Папка/empty' ]]
echo 'PASS: arrow selection, recursive tree, dot file, empty directory'
mkdir "$t/other"; cd "$t/other"
vp_ls -- "$t/src/$name" > "$t/out"
vp_pick <<< '' > "$t/one"
vp_paste <<< y > "$t/result"
cmp -- "$t/src/$name" "$name"
vp_ls -la "$t/src" > "$t/out"
printf new > "$t/src/added"
if vp_pick <<< ''; then exit 1; fi
[[ -z $(find "$t" -name '.vulporyn.*' -print -quit) ]]
echo 'PASS: explicit ls file, stale listing blocked, no staging residue'

# Insert moves down, arrows preserve marks, the middle row stays untouched.
mkdir -p "$t/batch/03 папка/empty" "$t/result-dir" "$t/collision"
printf 'A\0B' > "$t/batch/01 файл"
printf skip > "$t/batch/02 skip"
printf nested > "$t/batch/03 папка/.hidden"
vp_ls "$t/batch" > "$t/out"
cd "$t/result-dir"
vp_pick < <(printf '\033[2~\033[B\033[2~\r') > "$t/multi"
vp_paste <<< n > "$t/decline"
[[ ! -e '01 файл' && ! -e '03 папка' ]]
vp_paste <<< y > "$t/success"
[[ -f '01 файл' && -d '03 папка/empty' && ! -e '02 skip' ]] || { echo 'FAIL: expected file and folder, not the middle row' >&2; exit 1; }
cmp -- '01 файл' "$t/batch/01 файл"
cmp -- '03 папка/.hidden' "$t/batch/03 папка/.hidden"
[[ $(command grep -Fc '[y/N]' "$t/success") == 1 ]]
echo 'PASS: two nonadjacent marks, one confirmation, decline, exact bytes and empty folder'
cd "$t/collision"
printf keep > '03 папка'
if vp_paste <<< y; then exit 1; fi
[[ ! -e '01 файл' && $(< '03 папка') == keep ]]
mkdir "$t/toggle"; cd "$t/toggle"
vp_pick < <(printf '  \033[A \r') > "$t/toggle-log"
vp_paste <<< y > "$t/toggle-result"
[[ -e '01 файл' && ! -e '02 skip' && ! -e '03 папка' ]]
mkdir "$t/stale"; cd "$t/stale"
vp_pick < <(printf '  \r') > "$t/stale-log"
printf changed >> "$t/batch/02 skip"
if vp_paste <<< y; then exit 1; fi
[[ ! -e '01 файл' && ! -e '02 skip' ]]
[[ -z $(find "$t" -name '.vulporyn.*' -print -quit) ]]
echo 'PASS: collision or stale last file blocks group, Space toggles individual marks'
