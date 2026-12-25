#!/bin/sh
# Deterministic service, route and clock fixtures. Always a new offline container.
set -eu
[ -f /.dockerenv ] && [ "${WAREHOUSE_DISPOSABLE_CONTAINER:-}" = 1 ] && [ "$(ls /sys/class/net)" = lo ] ||
    { echo 'Use a disposable --network none container.' >&2; exit 2; }
umask 077
script=/root/lab-router.sh
active=/etc/warehouse-netops-guard/active
legacy=/tmp/warehouse-netops-active
configs='network wireless dhcp firewall'
mkdir -p /etc/config /etc/init.d /etc/rc.d /tmp/testbin /var/lock
cp "${1:-/router/lab-router.sh}" "$script"
export PATH="/tmp/testbin:$PATH" SSH_CONNECTION="192.168.30.10 41002 192.168.30.1 22"
stub() { printf '%s\n' '#!/bin/sh' "$2" >"/tmp/testbin/$1"; chmod 700 "/tmp/testbin/$1"; }
stub uci 'if [ "$1" = changes ]; then echo "${EDITS:-}"; else echo br-lan; fi'
stub ip 'if [ "$2" = route ]; then echo "192.168.30.10 dev br-lan"; else echo "inet 192.168.30.1/24 scope global br-lan"; fi'
stub ubus 'echo "${GUARD:-true}"'
stub jsonfilter 'cat'
stub fw4 'test "${FAIL_FW4:-0}" = 0'
stub nft 'zone=${6#forward_}
if [ "$zone" = office ]; then port=8080; else port=${IOT_PORT:-1883}; fi
echo "chain forward_$zone {"
echo "ip daddr 192.168.30.10 tcp dport $port counter packets 0 bytes 0 jump accept_to_service comment \"IoT-MQTT\""
echo "counter packets 3 bytes 100 drop"
echo "jump drop_to_$zone"
echo "}"'
for name in network dnsmasq odhcpd firewall; do
    printf '#!/bin/sh\necho "%s $1" >> /tmp/calls\n' "$name" >"/etc/init.d/$name"
done
echo 'test "${FAIL_NETWORK:-0}" = 0' >>/etc/init.d/network
echo 'test "$1" = reload' >>/etc/init.d/firewall
touch /etc/init.d/warehouse-netops-guard
chmod 700 /etc/init.d/*
ln -s ../init.d/warehouse-netops-guard /etc/rc.d/S18warehouse-netops-guard
lab() { sh "$script" "$@"; }
reject() { if lab "$@" >/tmp/test-output 2>&1; then echo "Unexpected success: $*" >&2; exit 1; fi; }
stage_for() {
    stage=/root/warehouse-netops-stages/$1
    mkdir -p "$stage/backup" "$stage/config"
    cp "$script" "$stage/lab-router.sh"
    for name in $configs; do
        printf 'original-%s\n' "$name" > "$stage/backup/$name"
        printf 'changed-%s\n' "$name" > "$stage/config/$name"
        cp "$stage/backup/$name" "/etc/config/$name"
        (cd "$stage"; sha256sum "backup/$name" "config/$name") >>"$stage/files.sha256"
    done
    echo prepared >"$stage/state"
}
expect() {
    test "$(cat "$stage/state")" = "$1"
    for name in $configs; do cmp -s "/etc/config/$name" "$stage/$2/$name"; done
}
pending() { lab apply "$stage"; lab reconcile; expect pending config; }
restored() { expect restored backup; test ! -e "$active"; test ! -d "$legacy"; }

stage_for timeout
GUARD=false reject apply "$stage"
EDITS=dirty reject apply "$stage"
mkdir "$legacy"
reject apply "$stage"
rmdir "$legacy"
pending
reject apply "$stage"
test -f "$legacy/v2"
echo 0 >"$stage/deadline"
lab reconcile
restored
reject apply "$stage"
reject confirm
echo 'PASS: guard, legacy lock, timeout, single use and late confirmation'

stage_for failure
FAIL_FW4=1 lab apply "$stage"
FAIL_FW4=1 lab reconcile
restored
stage_for reload
pending
: >/tmp/calls
FAIL_NETWORK=1 reject rollback "$stage"
expect recovery_failed backup
test -f "$active"
for name in network dnsmasq odhcpd firewall; do grep -q "^$name " /tmp/calls; done
grep -qx 'firewall reload' /tmp/calls
lab rollback "$stage"
restored
echo 'PASS: invalid firewall, all services attempted, failed recovery recorded, retry'

stage_for confirmed
pending
IOT_PORT=22 reject confirm
expect pending config
lab confirm
expect confirmed config
test ! -e "$active"
reject apply "$stage"
mkdir -p /etc/warehouse-firewall-trial
touch /etc/warehouse-firewall-trial/pending
reject rollback "$stage"
rm /etc/warehouse-firewall-trial/pending
lab rollback "$stage"
restored
echo 'PASS: confirmed rollback and trial exclusion'

stage_for drift
pending
echo manual >/etc/config/dhcp
reject confirm
reject rollback "$stage"
grep -qx manual /etc/config/dhcp
cmp -s /etc/config/network "$stage/config/network"
cp "$stage/config/dhcp" /etc/config/dhcp
cp "$stage/backup/firewall" "$stage/original"
echo damaged >"$stage/backup/firewall"
reject rollback "$stage"
expect recovery_failed config
cp "$stage/original" "$stage/backup/firewall"
rm "$stage/config/dhcp"
lab rollback "$stage"
restored
echo 'PASS: manual edits and damaged backup preserved, missing candidate does not block recovery'

stage_for interrupted
lab apply "$stage"
echo applying >"$stage/state"
cp "$stage/config/network" /etc/config/network
cp "$stage/config/wireless" /etc/config/wireless
: >/tmp/calls
lab boot-recover
restored
test ! -s /tmp/calls
stage_for boot
pending
lab boot-recover
restored
reject apply "$stage"
echo 'PASS: partial update and pending boot recovery before services'
