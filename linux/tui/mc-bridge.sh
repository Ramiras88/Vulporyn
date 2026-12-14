#!/usr/bin/env bash
set -u
[[ ${VP_SESSION:-} == /* && -d $VP_SESSION && ! -L $VP_SESSION && -O $VP_SESSION ]] || exit 2
here=$(cd -P -- "$(dirname -- "$0")" && pwd -P) || exit 2
source "$here/files.bash" || exit 2
[[ ${2:-} == /* && -d $2 && . -ef $2 ]] || { vp_err 'Не удалось проверить локальный каталог панели MC.'; exit 2; }
case ${1:-} in
    copy)
        (( $# >= 3 )) || exit 2
        vp_real . base || exit 2
        shift 2
        paths=()
        for item in "$@"; do
            item=${item#./}
            [[ -n $item && $item != . && $item != .. && $item != */* ]] || exit 2
            paths+=("${base%/}/$item")
        done
        vp_take "${paths[@]}";;
    paste) [[ $# == 2 ]] || exit 2; vp_paste;;
    *) exit 2;;
esac
