#!/bin/sh
# Offline test in a disposable amd64 Linux container, never on the host or a router.
set -eu
test -f /.dockerenv && test "${WAREHOUSE_DISPOSABLE_CONTAINER:-0}" = 1 &&
    test "$(ls /sys/class/net)" = lo || { echo "Need a disposable --network none container." >&2; exit 1; }
mode=${1:-trial}
requested=$mode
test "$#" -le 1 || { echo "Expected one test mode." >&2; exit 2; }
case "$mode" in
    trial) roles='client service' ;;
    matrix|vpn) roles='client service office wan' ;;
    bench) roles='' ;;
    *) echo "Usage: run.sh [trial|matrix|vpn|bench]" >&2; exit 2 ;;
esac
cd "$(mktemp -d)"
for dep in debugfs timeout qemu-system-x86_64; do command -v "$dep" >/dev/null; done
# Partition offsets below are specific to this OpenWrt 25.12.6 ext4 image.
test "$(sha256sum /base.img.gz | cut -d' ' -f1)" = f8538784d0288b4133a99ac2a68443e4922ffde6343e80df56a5882364b9d499
qemu-system-x86_64 --version | head -1
gzip -dc /base.img.gz > fresh.img
dd if=fresh.img bs=512 skip=33792 count=212992 of=root.ext4 status=none
vpn=0
if [ "$mode" = vpn ]; then
    sh /router/tests/openwrt/vpn-prepare.sh
    mode=matrix
    vpn=1
fi
make_endpoints() {
    cp root.ext4 endpoint.ext4
    printf '%s\n' '#!/bin/sh' 'sh /root/epcode >/dev/ttyS0 2>&1 &' 'exit 0' >rc
    (
    echo "mkdir /root/mq"
    echo "write /usr/bin/timeout /root/timeout.bin"
    echo "write /lib64/ld-linux-x86-64.so.2 /root/ld-linux-x86-64.so.2"
    echo "write /lib/x86_64-linux-gnu/libc.so.6 /root/libc.so.6"
    echo "set_inode_field /root/ld-linux-x86-64.so.2 mode 0100755"
    echo "set_inode_field /root/timeout.bin mode 0100755"
    for n in ld-musl-x86_64.so.1 libcrypto.so.3 libmosquitto.so.1 libssl.so.3 libwebsockets.so.19 mosquitto mosquitto_pub; do
      file="/mq/$n"
      test -f "$file"
      echo "write $file /root/mq/$n"
      echo "set_inode_field /root/mq/$n mode 0100755"
    done
    echo "write /router/tests/openwrt/endpoint.sh /root/epcode"
    if [ "$mode" = matrix ]; then
      echo "write /usr/bin/bash /root/bash.bin"
      echo "set_inode_field /root/bash.bin mode 0100755"
      echo "write /lib/x86_64-linux-gnu/libtinfo.so.6 /root/libtinfo.so.6"
      echo "write /router/tests/openwrt/matrix.sh /root/matrix"
    fi
    echo "rm /etc/rc.local"
    echo "write rc /etc/rc.local"
    echo "set_inode_field /etc/rc.local mode 0100755"
    ) >epcmd
    debugfs -w -f epcmd endpoint.ext4 >epout
    cp fresh.img client.img
    cp fresh.img service.img
    dd if=endpoint.ext4 of=client.img bs=512 seek=33792 conv=notrunc status=none
    if [ "$mode" = matrix ]; then
        cp client.img office.img
        cp client.img wan.img
        if [ "$vpn" = 1 ]; then
            cp endpoint.ext4 wan.ext4
            debugfs -w -f wan.add wan.ext4 >wan.write
            dd if=wan.ext4 of=wan.img bs=512 seek=33792 conv=notrunc status=none
        fi
    fi
    debugfs -w -R 'write rc /root/service' endpoint.ext4
    dd if=endpoint.ext4 of=service.img bs=512 seek=33792 conv=notrunc status=none
}
if [ -n "$roles" ]; then make_endpoints; fi
printf '%s\n' '#!/bin/sh' 'exec /root/ld-linux-x86-64.so.2 --library-path /root /root/timeout.bin "$@"' >shim
printf '%s\n' '#!/bin/sh' 'sh /root/qemu-isolated-audit >/dev/ttyS0 2>&1 &' 'exit 0' >rc
cat >add <<'EOF'
write /usr/bin/timeout /root/timeout.bin
write /lib64/ld-linux-x86-64.so.2 /root/ld-linux-x86-64.so.2
write /lib/x86_64-linux-gnu/libc.so.6 /root/libc.so.6
write shim /usr/bin/timeout
rm /etc/rc.local
write rc /etc/rc.local
set_inode_field /root/ld-linux-x86-64.so.2 mode 0100755
set_inode_field /root/timeout.bin mode 0100755
set_inode_field /usr/bin/timeout mode 0100755
set_inode_field /etc/rc.local mode 0100755
EOF
if [ "$mode" = bench ]; then
    cat >>add <<'EOF'
write /router/lab-router.sh /root/lab-router.sh
write /router/warehouse-netops-guard /etc/init.d/warehouse-netops-guard
set_inode_field /etc/init.d/warehouse-netops-guard mode 0100755
write /router/tests/openwrt/bench.sh /root/qemu-isolated-audit
EOF
else
    cat >>add <<'EOF'
write /router/virtual-router.sh /root/virtual-router.sh
write /router/trial/transaction.sh /usr/libexec/warehouse-firewall-trial
write /router/trial/boot-recover /etc/init.d/warehouse-firewall-trial
write /router/tests/openwrt/router.sh /root/qemu-isolated-audit
set_inode_field /etc/init.d/warehouse-firewall-trial mode 0100755
set_inode_field /usr/libexec/warehouse-firewall-trial mode 0100755
EOF
fi
if [ "$mode" = matrix ]; then echo 'write /router/tests/openwrt/matrix-router.sh /root/matrix' >>add; fi
if [ "$vpn" = 1 ]; then cat router.add >>add; fi
debugfs -w -f add root.ext4 >dbg
dd if=root.ext4 of=fresh.img bs=512 seek=33792 conv=notrunc status=none

# All links terminate inside this container. No QEMU user-mode WAN or host NIC.
boot() {
    image=$1
    ram=$2
    shift 2
    timeout 450 qemu-system-x86_64 -machine pc,accel=tcg -cpu max -smp 1 -m "$ram" \
        -nodefaults -display none -serial stdio -monitor none -no-reboot \
        -drive "file=$image.img,format=raw,if=ide" "$@" </dev/null >"$image.log" 2>&1
}
set --
for i in 0 1 2 3; do
    if [ "$mode" = bench ] || { [ "$mode" = trial ] && [ "$i" -lt 2 ]; }; then
        link="hubport,id=n$i,hubid=$i"
    else
        link="socket,id=n$i,listen=127.0.0.1:3890$i"
    fi
    set -- "$@" -netdev "$link" -device "e1000,netdev=n$i,mac=02:50:56:11:00:0$i,romfile="
done
boot fresh 384 "$@" &
router=$!
for role in $roles; do
    case "$role" in
        wan) i=0; addr=7 ;;
        office) i=1; addr=4 ;;
        client) i=2; addr=5 ;;
        service) i=3; addr=6 ;;
    esac
    # Observe the listening socket without connecting to QEMU's single peer.
    port=$(printf '%04X' "3890$i")
    tries=0
    until awk -v p="0100007F:$port" '$2==p && $4=="0A"{ok=1} END{exit !ok}' /proc/net/tcp; do
        tries=$((tries+1))
        if ! kill -0 "$router" 2>/dev/null || [ "$tries" -ge 100 ]; then
            echo "QEMU link for $role did not start" >&2
            exit 1
        fi
        sleep 0.1
    done
    boot "$role" 232 -netdev "socket,id=one,connect=127.0.0.1:3890$i" \
        -device "e1000,netdev=one,mac=02:50:56:11:00:0$addr,romfile=" &
done
# The disposable container exits with this script, terminating the endpoints.
if ! wait "$router" || ! grep -q '^QCHECK END rc=0' fresh.log; then
    tail -60 fresh.log
    exit 1
fi
tr -d '\r' <fresh.log | grep -E '^(QCHECK |PHASE |LIVE-UCI |firewall\.iot_mqtt|DISTRIB_DESCRIPTION|[0-9a-f]{64}  /)'
if [ "$mode" = matrix ]; then
    tr -d '\r' <fresh.log >matrix.log
    for role in $roles; do tr -d '\r' <"$role.log" >>matrix.log; done
    phases=BASE
    if [ "$vpn" = 1 ]; then phases='BASE OUTAGE RESTORED'; fi
    for phase in $phases; do
        echo "MEASURE $phase"
        if ! awk -v vpn="$vpn" -v phase="$phase" -f /router/tests/openwrt/matrix.awk matrix.log; then
            for role in $roles; do echo "$role"; tail -16 "$role.log"; done
            exit 1
        fi
    done
    echo "VERIFIED $requested"
    exit 0
elif [ "$mode" = trial ]; then
    tr -d '\r' <client.log >flow
    awk -f /router/tests/openwrt/verify.awk fresh.log flow
fi

# Boot the same scratch disk with four unconnected NICs. The guest verifies the
# previous pending operation was restored by procd without a management client.
grep -q "^QCHECK SHUTDOWN with pending $mode" fresh.log
set --
for i in 0 1 2 3; do
    set -- "$@" -netdev "hubport,id=n$i,hubid=$i" -device "e1000,netdev=n$i,mac=02:50:56:11:00:0$i,romfile="
done
if ! boot fresh 384 "$@" || ! grep -q '^QCHECK BOOT recovered' fresh.log ||
        ! grep -q '^QCHECK END rc=0' fresh.log; then
    tail -60 fresh.log
    exit 1
fi
tr -d '\r' <fresh.log | grep '^QCHECK BOOT'
echo "VERIFIED $requested"
