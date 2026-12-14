# Session-local Readline bindings. Do not source into the login shell.
readonly VP_SESSION VP_TOOLS
unset HISTFILE
source "$VP_TOOLS/files.bash" || exit 1
PS1='\[\e[36m\]\w\[\e[0m\] vp$ '
set -o emacs
ls() { vp_ls "$@"; }
vpmc() (
    command -v mc >/dev/null || { vp_err 'Midnight Commander не установлен.'; return 1; }
    export MC_PROFILE_ROOT="$VP_SESSION/mc-home"
    export XDG_CONFIG_HOME="$MC_PROFILE_ROOT/.config" XDG_CACHE_HOME="$MC_PROFILE_ROOT/.cache" XDG_DATA_HOME="$MC_PROFILE_ROOT/.local/share"
    command mkdir -p -- "$XDG_CONFIG_HOME/mc" || return 1
    command cp -- "$VP_TOOLS/mc.menu" "$XDG_CONFIG_HOME/mc/menu" || return 1
    command mc -u "$@"
)
bind -x '"\C-xc":vp_pick'
bind -x '"\C-xC":vp_pick'
bind -x '"\C-xv":vp_paste'
bind -x '"\C-xV":vp_paste'
