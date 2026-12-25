#!/bin/sh
set -eu
test -f /etc/openwrt_release && test -f /root/epcode && test ! -f /.dockerenv || exit 1
echo "ENDPOINT START"
sleep 4
tool() { /root/mq/ld-musl-x86_64.so.1 --library-path /root/mq /root/mq/"$@"; }
for t in $(seq 1 50); do ip link show dev br-lan >/dev/null 2>&1 && break; sleep 1;done
if [ -f /root/matrix ]; then . /root/matrix; exit 0; fi
if [ -f /root/service ]; then addr=6; else addr=5; fi
test "$(cat /sys/class/net/eth0/address)" = "02:50:56:11:00:0$addr" || exit 1
if [ -f /root/service ]; then
  ip addr add 192.168.30.10/24 dev br-lan
  ip route add 192.168.20.0/24 via 192.168.30.1
  printf '%s\n' 'listener 1883 192.168.30.10' 'allow_anonymous true' 'log_type all' 'user root' >/tmp/lab.conf
  echo "BROKER READY"
  tool mosquitto -c /tmp/lab.conf
else
  ip addr add 192.168.20.100/24 dev br-lan
  ip addr add 192.168.20.101/24 dev br-lan
  ip route add 192.168.30.0/24 via 192.168.20.1
  echo "IOT READY"
  for t in $(seq 1 300); do
    for last in 100 101;do
      if /root/ld-linux-x86-64.so.2 --library-path /root /root/timeout.bin 2 \
         /root/mq/ld-musl-x86_64.so.1 --library-path /root/mq /root/mq/mosquitto_pub \
         -A "192.168.20.$last" -h 192.168.30.10 -p 1883 -q 1 -t warehouse/cabinet-01/telemetry \
         -m "{\"temperature_c\":23.00,\"humidity_pct\":55.0,\"seq\":$t}" -i "lab-guest-$last"; then
        echo "FLOW $(date +%s) $last ACK"
      else
        rc=$?
        if [ "$rc" = 124 ]; then result=TIMEOUT; else result="ERROR-$rc"; fi
        echo "FLOW $(date +%s) $last $result"
      fi
    done
    sleep 1
  done
fi
