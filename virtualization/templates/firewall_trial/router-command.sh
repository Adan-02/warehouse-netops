#!/bin/sh
# Fixed Dropbear command. Parse whole, canonical requests without eval.
set -efu
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
[ "$#" = 0 ] || exit 64
set -- ${SSH_CONNECTION:-}
[ "$#" = 4 ] && [ "$1" = 192.168.30.10 ] && [ "$3" = 192.168.30.1 ] || exit 65
request=${SSH_ORIGINAL_COMMAND:-}
set -- $request
case "${1:-}:${3:-}:$#" in
    start:sensor-only:3|start:demo-block:3|confirm::2|status::2) ;;
    *) exit 64 ;;
esac
[ "$*" = "$request" ] && [ "${#2}" -eq 32 ] || exit 64
case "$2" in *[!0-9a-f]*) exit 64 ;; esac
exec /usr/libexec/warehouse-firewall-trial "$@"
