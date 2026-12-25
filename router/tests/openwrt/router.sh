#!/bin/sh
set -eu
[ -f /etc/openwrt_release ] && [ ! -f /.dockerenv ] && [ -f /root/qemu-isolated-audit ] || exit 1
test "$(cat /sys/class/net/eth0/address)" = 02:50:56:11:00:00 || exit 1
trap 'rc=$?; echo "QCHECK END rc=$rc"; sync; poweroff -f' EXIT
echo "QCHECK START"
grep DISTRIB_DESCRIPTION /etc/openwrt_release
uname -r
for dep in timeout uci fw4 nft jsonfilter flock; do command -v "$dep"; done
timeout 3 true
sleep 4
T=/usr/libexec/warehouse-firewall-trial
J=/etc/warehouse-firewall-trial
d=44444444444444444444444444444444
if [ -f /root/reboot-test ]; then
    # Early-boot hook must have recovered before fw4. Do not call recover manually.
    test "$(cat /root/reboot-test)" != "$(cat /proc/sys/kernel/random/boot_id)"
    test "$(cat "$J/$d/state")" = rolled_back
    test ! -e "$J/pending"
    cmp -s /etc/config/firewall "$J/$d/original"
    test "$(uci get firewall.iot_mqtt.src_ip)" = 192.168.20.100
    "$T" start 55555555555555555555555555555555 sensor-only
    test "$(cat "$J/55555555555555555555555555555555/state")" = unchanged
    echo "QCHECK BOOT recovered, fw4 verified"
    exit 0
fi
/etc/init.d/warehouse-firewall-trial enable
/etc/init.d/warehouse-firewall-trial start
sleep 2
ip link show | grep -e 'eth' -e '02:50:56:11'
sha256sum "$T" /root/virtual-router.sh
set -- --wan-mac 02:50:56:11:00:00 --office-mac 02:50:56:11:00:01 --iot-mac 02:50:56:11:00:02 \
    --service-mac 02:50:56:11:00:03 --office-client-mac 02:50:56:11:00:04 --iot-client-mac 02:50:56:11:00:05
remote=wan
if [ -f /root/wg.key ]; then
    remote=vpn
    set -- "$@" --wg-endpoint 192.168.200.254 --wg-private-key-file /root/wg.key --wg-peer-public-key-file /root/peer.pub
fi
sh /root/virtual-router.sh prepare "$@"
set -- /root/warehouse-virtual-stages/*
test "$#" -eq 1
fw4_handle() {
    nft -a list table inet fw4 | awk '$1=="table" && $3=="fw4" && $(NF-1)=="handle" {print $NF}'
}
if [ -f /root/matrix ]; then
    before=$(fw4_handle)
    test -n "$before"
    echo "QCHECK fw4 table before $before"
fi
sh /root/virtual-router.sh apply "$1" || { cat "$1/firewall-check.log"; exit 4; }
sleep 4
if [ -f /root/matrix ]; then
    . /root/matrix
    exit 0
fi
snap() {
   echo "QCHECK $1"
   fw4 check
   printf 'LIVE-UCI '
   sha256sum /etc/config/firewall
   uci show firewall.iot_mqtt
   nft list chain inet fw4 forward_iot >/tmp/iot.nft
   cat /tmp/iot.nft
   sha256sum /tmp/iot.nft
}
echo "PHASE $(date +%s) BASE";sleep 24
snap BEFORE
mkdir /tmp/read
a=11111111111111111111111111111111
b=22222222222222222222222222222222
"$T" start "$a" sensor-only
uci -c "$J/$a/new" -t /tmp/read get firewall.iot_mqtt.src_ip
test "$(uci get firewall.iot_mqtt.src_ip)" = 192.168.20.100
test "$(cat "$J/$a/verified_policy")" = sensor-only
snap PENDING
echo "PHASE $(date +%s) SENSOR";sleep 22
"$T" confirm "$a"
test "$(cat "$J/$a/state")" = confirmed
snap CONFIRM
c=33333333333333333333333333333333
"$T" start "$c" sensor-only
test "$(cat "$J/$c/state")" = unchanged
"$T" start "$b" demo-block
uci -c "$J/$b/new" -t /tmp/read get firewall.iot_mqtt.enabled
test "$(uci get firewall.iot_mqtt.enabled)" = 0
test "$(cat "$J/$b/verified_policy")" = demo-block
snap SECOND_PENDING
echo "PHASE $(date +%s) BLOCK";sleep 23
echo "QCHECK WAIT"
for i in $(seq 1 102); do
   test -f "$J/pending" || break
   sleep 2
done
"$T" status "$b"
test "$(cat "$J/$b/state")" = rolled_back
test "$(uci get firewall.iot_mqtt.src_ip)" = 192.168.20.100
snap FINAL
echo "PHASE $(date +%s) RESTORED";sleep 22
echo "PHASE $(date +%s) DONE"
echo "QCHECK DONE"
"$T" start "$d" demo-block
test "$(cat "$J/$d/state")" = pending
test "$(cat "$J/pending")" = "$d"
cat /proc/sys/kernel/random/boot_id >/root/reboot-test
echo "QCHECK SHUTDOWN with pending trial"
