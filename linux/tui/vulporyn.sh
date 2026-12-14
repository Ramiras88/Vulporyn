#!/usr/bin/env bash
# Launch a private Bash session; no system or personal startup files are modified.
if [[ ${BASH_SOURCE[0]} != "$0" ]]; then printf '%s\n' 'Use bash vulporyn.sh' >&2; return 2; fi
set -eu
if (( $# > 1 )) || [[ $# == 1 && $1 != --demo ]]; then
    printf 'Usage: bash vulporyn.sh [--demo]\n' >&2; exit 2
fi
if [[ ! -t 0 || ! -t 1 ]]; then printf '%s\n' 'Use an interactive terminal.' >&2; exit 2; fi
if ((BASH_VERSINFO[0]<4)); then printf '%s\n' 'Bash 4+ required.' >&2; exit 2; fi
export VP_TOOLS
VP_TOOLS=$(CDPATH= cd -P -- "$(dirname -- "$0")" && pwd -P)
for cmd in ls mktemp stat realpath cp mv find sort; do
    command -v "$cmd" >/dev/null || { printf 'Missing %s\n' "$cmd" >&2; exit 2; }
done
root=${TMPDIR:-/tmp}
[[ $root == /* ]] || { printf 'TMPDIR must be absolute.\n' >&2; exit 2; }
VP_SESSION=$(mktemp -d -- "${root%/}/vulporyn.XXXXXXXXXX")
export VP_SESSION
readonly VP_SESSION VP_TOOLS
trap 'command rm -rf -- "$VP_SESSION"' EXIT
trap 'exit 1' TERM HUP
if [[ ${1:-} == --demo ]]; then
    mkdir -p -- "$VP_SESSION/demo/source/project" "$VP_SESSION/demo/dest"
    printf 'Vulporyn demo\n' > "$VP_SESSION/demo/source/example.txt"
    printf 'Leave this one out\n' > "$VP_SESSION/demo/source/middle.txt"
    printf 'Nested file\n' > "$VP_SESSION/demo/source/project/notes.txt"
    printf 'Vulporyn 0.0.18 · Временные примеры удалятся при выходе.\n'
    printf 'ls source → Ctrl+X, C → Insert, ↓, Insert → Enter → cd dest → Ctrl+X, V → y, Enter\n'
    export HOME="$VP_SESSION/demo"
    unset CDPATH PROMPT_COMMAND
    cd -- "$HOME"
fi
HISTFILE=/dev/null INPUTRC=/dev/null "$BASH" --noprofile --rcfile "$VP_TOOLS/rc.bash" -i
