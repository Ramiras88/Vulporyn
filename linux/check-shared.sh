#!/bin/sh
# Optional development tests. No network, installations or user SSH settings.
set -eu
cd -P "$(dirname "$0")/.."
for tool in c++ rustc python3; do
  command -v "$tool" >/dev/null 2>&1 || { printf 'Missing: %s. No changes made.\n' "$tool"; exit 2; }
done
umask 077
work=$(mktemp -d "$PWD/.vulp-check.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
trap 'exit 1' INT TERM HUP
export TMPDIR="$work"
c++ -std=c++17 -Wall -Wextra -pedantic shared/queue_test.cpp -o "$work/queue"
"$work/queue"
rustc --edition 2021 --test shared/palette.rs -o "$work/palette"
"$work/palette"
python3 -B -m unittest discover -s linux -v
