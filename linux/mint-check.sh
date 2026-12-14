#!/bin/sh
# Vulporyn: read-only local compatibility check, stdout only.
export LC_ALL=C
PATH=/usr/bin:/bin
export PATH
if [ ! -r /etc/os-release ] || [ "$(uname -s)" != Linux ]; then
  printf '%s\n' 'Please run on Linux Mint using sh mint-check.sh'; exit 1
fi
awk -F= '/^(ID|VERSION_ID|UBUNTU_CODENAME)=/{gsub(/"/,"",$2); if($2 ~ /^[A-Za-z0-9._-]+$/) print $1 "=" $2}' /etc/os-release
printf 'arch=%s\n' "$(uname -m)"
case ${XDG_SESSION_TYPE:-} in x11|wayland) echo "session=$XDG_SESSION_TYPE";; *) echo session=unknown;; esac
case ${XDG_CURRENT_DESKTOP:-} in *Cinnamon*) echo desktop=Cinnamon;; *MATE*) echo desktop=MATE;; *XFCE*|*Xfce*) echo desktop=Xfce;; *GNOME*) echo desktop=GNOME;; *KDE*) echo desktop=KDE;; *) echo desktop=unknown;; esac
if [ -r /proc/meminfo ]; then awk '/^MemTotal:/ {printf "RAM_GiB=%.1f\n", $2/1048576}' /proc/meminfo; fi
printf 'cores=%s\n' "$(getconf _NPROCESSORS_ONLN)"
if command -v dpkg-query >/dev/null 2>&1; then
 for pkg in libc6 openssh-client libgtk-3-0 libgtk-3-0t64 libgtk-4-1 libvte-2.91-0 libvte-2.91-gtk4-0 nemo caja thunar rustc cargo g++; do
  dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\n' "$pkg" 2>/dev/null | awk '$1=="ii" {print $2 "=" $3}'
 done
fi
printf '%s\n' 'End of local check.'
