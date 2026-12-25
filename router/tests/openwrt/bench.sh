#!/bin/sh
# Exercise the wired transaction and boot recovery. No radio or WG data plane.
set -eu
test -f /etc/openwrt_release && test ! -f /.dockerenv && test -f /root/qemu-isolated-audit || exit 1
test "$(cat /sys/class/net/eth0/address)" = 02:50:56:11:00:00 || exit 1
trap 'rc=$?; echo "QCHECK END rc=$rc"; sync; poweroff -f' EXIT
echo 'QCHECK START bench'
grep DISTRIB_DESCRIPTION /etc/openwrt_release
sha256sum /root/lab-router.sh /etc/init.d/warehouse-netops-guard
sleep 5
active=/etc/warehouse-netops-guard/active
lab() { sh /root/lab-router.sh "$@"; }
assert_restored() {
    test "$(cat "$stage/state")" = restored
    test ! -e "$active"
    for name in network wireless dhcp firewall; do cmp -s "/etc/config/$name" "$stage/backup/$name"; done
    ip -4 addr show dev br-lan | grep -F 'inet 192.168.1.1/24 '
    nft list chain inet fw4 forward_lan >/dev/null
    if SSH_CONNECTION='192.168.1.10 44001 192.168.1.1 22' lab apply "$stage"; then exit 1; fi
    test ! -e "$active"
}

if [ -f /root/reboot-test ]; then
    stage=$(cat /root/reboot-test)
    test "$(cat "$stage/boot")" != "$(cat /proc/sys/kernel/random/boot_id)"
    assert_restored
    fw4 check
    echo 'QCHECK BOOT recovered, four originals, LAN and fw4 verified, reuse rejected'
    exit 0
fi

# The x86 image has no classroom radio, WireGuard package or SSH client.
# Keep the fixtures local to prepare. The worker uses native OpenWrt services.
ip -4 addr show dev br-lan | grep -F 'inet 192.168.1.1/24 '
uci set network.wan=interface
uci set network.wan.device=eth1
uci set network.wan.proto=dhcp
uci commit network
printf '%s\n' "config wifi-device 'radio0'" "    option type 'mac80211'" "    option band '2g'" \
    "    option disabled '1'" >/etc/config/wireless
mkdir /tmp/fixture
for cmd in iw modprobe; do printf '%s\n' '#!/bin/sh' 'exit 0' >"/tmp/fixture/$cmd"; done
printf '%s\n' '#!/bin/sh' 'if [ "$1" = pubkey ]; then cat >/dev/null; fi' 'echo offline-guest-only' >/tmp/fixture/wg
printf '%s\n' '#!/bin/sh' 'cat >/dev/null' 'echo offline-guest-only' >/tmp/fixture/base64
chmod 700 /tmp/fixture/*
/etc/init.d/warehouse-netops-guard enable
/etc/init.d/warehouse-netops-guard start
sleep 2

start_change() {
    output=$(PATH="/tmp/fixture:$PATH" lab prepare)
    stage=$(echo "$output" | sed -n 's/^Prepared //p')
    test -d "$stage"
    old_ip=$(uci get network.lan.ipaddr)
    new_ip=$(uci -c "$stage/config" get network.lan.ipaddr)
    echo "QCHECK UCI $old_ip -> $new_ip"
    test "${old_ip%/24}" = 192.168.1.1
    test "$new_ip" = 192.168.30.1
    SSH_CONNECTION='192.168.1.10 44001 192.168.1.1 22' lab apply "$stage"
    for t in $(seq 1 65); do
        [ "$(cat "$stage/state")" = pending ] && break
        [ -f "$active" ] || break
        sleep 1
    done
    if [ "$(cat "$stage/state")" != pending ]; then
        cat "$stage/state"
        tail -12 "$stage/apply.log"
        exit 1
    fi
    test "$(cat "$active")" = "$stage"
    ip -4 addr show dev br-lan | grep -F 'inet 192.168.30.1/24 '
    nft list chain inet fw4 forward_iot | grep -F 'IoT-MQTT'
    echo 'QCHECK PENDING changed LAN and fw4 on disk and in kernel'
}

start_change
SSH_CONNECTION='192.168.30.10 44002 192.168.30.1 22' lab confirm
test "$(cat "$stage/state")" = confirmed
test ! -e "$active"
lab rollback "$stage"
assert_restored
echo 'QCHECK CONFIRM and manual rollback verified'

start_change
deadline=$(cat "$stage/deadline")
for t in $(seq 1 110); do
    test -e "$active" || break
    sleep 2
done
assert_restored
read -r up rest </proc/uptime
delay=$(( ${up%%.*} - deadline ))
test "$delay" -ge 0 && test "$delay" -lt 35
echo "QCHECK TIMEOUT restored $delay seconds after 180 s deadline"

start_change
printf '%s\n' "$stage" >/root/reboot-test
echo 'QCHECK SHUTDOWN with pending bench'
