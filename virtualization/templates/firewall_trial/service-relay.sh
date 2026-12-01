#!/bin/sh
# Used by the existing Guangzhou maintenance account on the warehouse service VM.
set -efu
case "${1:-}:${3:-}:$#" in
    start:sensor-only:3|start:demo-block:3|confirm::2|status::2) ;;
    *) exit 64 ;;
esac
[ "${#2}" -eq 32 ] || exit 64
case "$2" in *[!0-9a-f]*) exit 64 ;; esac
private=/var/lib/warehouse-firewall-trial-relay
exec /usr/bin/ssh -F /dev/null -T -b 192.168.30.10 -i "$private/ed25519" \
    -o BatchMode=yes -o IdentitiesOnly=yes -o IdentityAgent=none -o ConnectTimeout=6 \
    -o ServerAliveInterval=5 -o ServerAliveCountMax=2 -o PreferredAuthentications=publickey \
    -o UserKnownHostsFile="$private/known_hosts" -o GlobalKnownHostsFile=/dev/null \
    -o HostKeyAlgorithms=ssh-ed25519 -o StrictHostKeyChecking=yes -o UpdateHostKeys=no \
    -o ClearAllForwardings=yes root@192.168.30.1 "$@"
