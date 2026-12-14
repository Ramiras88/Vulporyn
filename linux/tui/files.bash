# Sourced only by the disposable shell or the MC bridge. Bash 4.4+, GNU tools.
# User-visible names are never parsed as commands or read from rendered columns.
vp_err() { printf 'Vulporyn: %s\n' "$1" >&2; return 1; }
vp_real() { IFS= read -r -d '' "$2" < <(command realpath -ze -- "$1"); }
vp_stamp() { command stat -c '%d:%i:%f:%s:%y:%z' -- "$1"; }
vp_plain() { [[ $1 != *[[:cntrl:]]* && $1 != *[$'\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069']* ]]; }
vp_ls() {
    local arg dir=. seen=0 ends=0 hidden=0 supported=1 base rc=0
    VP_LAST=; VP_SHOW_ALL=0; VP_SINGLE=
    for arg in "$@"; do
        if (( !ends )) && [[ $arg == -- ]]; then ends=1; continue; fi
        if (( !ends )) && [[ $arg == -* ]]; then
            case $arg in
                --color|--color=auto|--color=never|--color=always) ;;
                *) [[ $arg =~ ^-[1laAhF]+$ ]] || supported=0
                   [[ $arg != *[aA]* ]] || hidden=1 ;;
            esac
        else
            (( seen==0 )) || supported=0
            seen=1; dir=$arg
        fi
    done
    command ls "$@" || rc=$?
    (( rc==0 && supported )) || return "$rc"
    [[ ! -L $dir && ( -d $dir || -f $dir ) ]] || return 0
    vp_real "$dir" base && vp_plain "$base" || return 0
    # Keep the directory and its identity, not a path relative to the next prompt.
    if [[ -f $base ]]; then
        VP_SINGLE=${base##*/}; base=${base%/*}; base=${base:-/}
    fi
    VP_STAMP=$(vp_stamp "$base") || return 0
    VP_LAST=$base; VP_SHOW_ALL=$hidden
}
vp_take() {
    local src id tmp actual
    local -a records=()
    (( $# )) || return 1
    for src in "$@"; do
        [[ $src == /* && $src != / && ! -L $src && ( -f $src || -d $src ) ]] && vp_plain "$src" || { vp_err 'Нужен обычный файл или каталог без ссылок.'; return 1; }
        vp_real "$src" actual && [[ $actual == "$src" ]] || { vp_err 'Путь изменился.'; return 1; }
        id=$(vp_stamp "$src") || return 1
        records+=("$src" "$id")
    done
    tmp=$(command mktemp -- "$VP_SESSION/pick.XXXXXXXX") || return 1
    printf '%s\0' "${records[@]}" > "$tmp" && command mv -fT -- "$tmp" "$VP_SESSION/clip" || return 1
    if (( $# == 1 )); then printf 'В буфере: %s\n' "$1"; else printf 'В буфере: %d\n' "$#"; fi
}
vp_pick() (
    local base=${VP_LAST:-} name active=0 first=0 i key seq end count total=0 suffix
    local -a names=() marks=() picked=()
    [[ -n $base ]] || { vp_err 'Сначала выполните ls или ls -la для одной папки.'; return 1; }
    [[ $(vp_stamp "$base") == "$VP_STAMP" ]] || { vp_err 'Папка изменилась. Повторите ls.'; return 1; }
    # NUL-delimited names, not `ls -l` columns. Skip unsafe display names, links and special files.
    while IFS= read -r -d '' name; do
        if [[ -n ${VP_SINGLE:-} ]]; then
            [[ $name == "$VP_SINGLE" ]] || continue
        else
            (( VP_SHOW_ALL )) || [[ $name != .* ]] || continue
        fi
        vp_plain "$name" || continue
        names+=("$name")
        if (( ${#names[@]} > 20000 )); then vp_err 'Слишком много объектов. Укажите подкаталог.'; return 1; fi
    done < <(command find "$base" -mindepth 1 -maxdepth 1 \( -type f -o -type d \) -printf '%f\0' | command sort -z)
    count=${#names[@]}
    (( count )) || { vp_err 'Нет доступных файлов или папок.'; return 1; }
    trap 'printf "\033[0m\033[?25h\033[?1049l"' EXIT
    trap 'exit 130' INT TERM HUP
    printf '\033[?1049h\033[?25l'
    while :; do
        (( active>=first )) || first=$active
        (( active<first+8 )) || first=$((active-7))
        end=$((first+8)); ((end<=count)) || end=$count
        printf '\033[H\033[2J\033[36m%s\033[0m  %d/%d  ✓ %d\r\n' "$base" "$((active+1))" "$count" "$total"
        for ((i=first;i<end;i++)); do
            name=${names[i]}; [[ ! -d ${base%/}/$name ]] || name+=/
            if [[ ${marks[i]:-} ]]; then name="* $name"; else name="  $name"; fi
            if (( i==active )); then printf '\033[48;2;34;86;97m\033[97m> %s\033[0m\r\n' "$name"; else printf '  %s\r\n' "$name"; fi
        done
        printf '\033[90m↑ ↓  ·  Ins / пробел отметить  ·  Enter взять  ·  Esc отмена\033[0m'
        IFS= read -rsN1 key || return 1
        if [[ $key == $'\e' ]]; then
            IFS= read -rsN2 -t 0.25 seq || return 0
            case $seq in
                '[A'|OA) key=k;; '[B'|OB) key=j;;
                '[2') IFS= read -rsN1 -t 0.25 suffix && [[ $suffix == '~' ]] || continue; key=' ';;
                *) continue;;
            esac
        fi
        case $key in
            j) active=$(((active+1)%count));;
            k) active=$(((active+count-1)%count));;
            ' ')
                if [[ ${marks[active]:-} ]]; then
                    marks[active]=''; total=$((total-1))
                else
                    marks[active]=1; total=$((total+1))
                fi
                if (( active+1 < count )); then active=$((active+1)); fi;;
            q|$'\003') return 0;;
            $'\r'|$'\n') break;;
        esac
    done
    printf '\033[0m\033[?25h\033[?1049l'; trap - EXIT
    [[ $(vp_stamp "$base") == "$VP_STAMP" ]] || { vp_err 'Папка изменилась. Повторите ls.'; return 1; }
    if (( total )); then
        for i in "${!marks[@]}"; do
            [[ ${marks[i]} ]] && picked+=("${base%/}/${names[i]}")
        done
    else
        picked+=("${base%/}/${names[active]}")
    fi
    vp_take "${picked[@]}"
)
vp_check_pair() {
    local src=$1 id=$2 dest=$3 actual out=${3%/}/${1##*/}
    [[ $src == /* && $src != / && ! -L $src && ( -f $src || -d $src ) && . -ef $dest ]] && vp_plain "$src" && vp_real "$src" actual && [[ $actual == "$src" && -n $id && $(vp_stamp "$src") == "$id" ]] || { vp_err 'Источник или папка назначения изменились. Выберите заново.'; return 1; }
    [[ $dest != "$src" && $dest != "$src/"* ]] || { vp_err 'Нельзя копировать папку в себя.'; return 1; }
    [[ ! -e $out && ! -L $out ]] || { vp_err "Уже существует: $out. Замены не будет."; return 1; }
}
vp_paste() (
    local src id dest answer hazard key= i n
    local -a paths=() stamps=()
    [[ -f $VP_SESSION/clip && ! -L $VP_SESSION/clip ]] || { vp_err 'Буфер файлов пуст.'; return 1; }
    vp_real . dest && vp_plain "$dest" || return 1
    # Snapshot all records before prompting. A collision anywhere blocks the batch.
    while IFS= read -r -d '' src; do
        IFS= read -r -d '' id || return 1
        vp_check_pair "$src" "$id" "$dest" || return 1
        paths+=("$src"); stamps+=("$id")
    done < "$VP_SESSION/clip"
    n=${#paths[@]}
    [[ -z $src && $n -gt 0 ]] || return 1
    for src in "${paths[@]}"; do printf '  %s → %s\n' "$src" "${dest%/}/${src##*/}"; done
    printf 'Копировать (%d)? [y/N] ' "$n"
    answer=
    while IFS= read -rsN1 key; do
        case $key in
            $'\r'|$'\n') printf '\n'; break;;
            $'\033'|$'\003') printf '\nОтменено.\n'; return 0;;
            *) answer+=$key;;
        esac
    done
    [[ $key == $'\r' || $key == $'\n' ]] || return 1
    case $answer in y|Y|д|Д) ;; *) printf 'Отменено.\n'; return 0;; esac
    vp_stage=$(command mktemp -d -- './.vulporyn.XXXXXXXX') || return 1
    trap '[[ ${vp_stage:-} == ./.vulporyn.???????? ]] && command rm -rf -- "$vp_stage"' EXIT
    trap 'exit 130' INT TERM HUP
    for i in "${!paths[@]}"; do
        src=${paths[i]}
        vp_check_pair "$src" "${stamps[i]}" "$dest" || return 1
        if [[ -d $src ]]; then
            hazard=$(command find "$src" ! -type f ! -type d -printf x -quit) || return 1
            [[ -z $hazard ]] || { vp_err 'Внутри обнаружены ссылки или специальные файлы.'; return 1; }
        fi
        (umask 077; command cp -RP -- "$src" "$vp_stage/$i") || return 1
    done
    for i in "${!paths[@]}"; do
        vp_check_pair "${paths[i]}" "${stamps[i]}" "$dest" || return 1
    done
    for i in "${!paths[@]}"; do
        src=${paths[i]}
        [[ . -ef $dest && ! -L $vp_stage/$i ]] && command mv -nT -- "$vp_stage/$i" "./${src##*/}" && [[ ! -e $vp_stage/$i && ! -L $vp_stage/$i ]] || { vp_err "Остановлено. Скопировано: $i из $n. Проверьте конфликт имён."; return 1; }
    done
    printf 'Скопировано: %d → %s\n' "$n" "$dest"
)
