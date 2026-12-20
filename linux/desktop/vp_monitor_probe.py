# The Windows client embeds this exact literal at build time. No interpolation:
# one dedicated non-PTY channel, one snapshot per request, no remote timer.
PROBE = r"""/bin/sh -c 'PATH=/usr/bin:/bin; LC_ALL=C; export PATH LC_ALL
while IFS= read -r request && [ "$request" = 1 ]; do
  df -Pk / 2>/dev/null | awk '\''
  BEGIN {
    up=total=idle=cores=mem=avail=disk=used=rx=tx="-"
    if ((getline < "/proc/uptime") > 0) up=sprintf("%.0f", $1*100)
    while ((getline < "/proc/stat") > 0) {
      if ($1=="cpu" && NF>=5) {
        total=sprintf("%.0f",$2+$3+$4+$5+$6+$7+$8+$9)
        idle=sprintf("%.0f",$5+$6)
      } else if ($1 ~ /^cpu[0-9]+$/) cores=++n
      else break
    }
    while ((getline < "/proc/meminfo") > 0) {
      if ($1=="MemTotal:") mem=$2
      if ($1=="MemAvailable:") avail=$2
    }
    while ((getline < "/proc/net/dev") > 0) {
      sub(/:/, ": ")
      if (NF==17 && $1 ~ /:$/ && $1!="lo:") { r+=$2; t+=$10; links++ }
    }
    if (links) { rx=sprintf("%.0f",r); tx=sprintf("%.0f",t) }
  }
  NF>=6 && $NF=="/" { disk=$(NF-4); used=$(NF-3) }
  END { print "VP1",up,total,idle,cores,mem,avail,disk,used,rx,tx }
  '\'' || exit 1
done'"""
