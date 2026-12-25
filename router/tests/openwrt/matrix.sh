# Sourced only by endpoint.sh on a disposable guest. All addresses are static.
test -f /etc/openwrt_release && test -f /root/epcode && test ! -f /.dockerenv || exit 1
case "$(cat /sys/class/net/eth0/address)" in
    02:50:56:11:00:04) role=office; src=192.168.10.100; gw=192.168.10.1; peer=192.168.20.100 ;;
    02:50:56:11:00:05) role=iot; src=192.168.20.100; gw=192.168.20.1; peer=192.168.10.100 ;;
    02:50:56:11:00:06) role=service; src=192.168.30.10; gw=192.168.30.1 ;;
    02:50:56:11:00:07) role=wan; src=192.168.200.254; gw=192.168.200.50 ;;
    *) exit 1 ;;
esac
ip addr add "$src/24" dev br-lan
route_to() {
    ip route add "$1/32" via "$gw" src "$src"
    ip route get "$1" | grep -F "via $gw dev br-lan" | grep -F "src $src"
}
if [ "$role" = service ]; then
    test -f /root/service
    for host in 192.168.10.100 192.168.20.100 192.168.200.254 10.89.0.1; do route_to "$host"; done
    mkdir /tmp/web
    echo warehouse-test >/tmp/web/index.html
    uhttpd -f -h /tmp/web -p "$src:8080" >/tmp/http.log 2>&1 &
    printf '%s\n' "listener 1883 $src" 'allow_anonymous true' 'log_type error' 'user root' >/tmp/lab.conf
    tool mosquitto -c /tmp/lab.conf >/tmp/mqtt.log 2>&1 &
else
    test ! -f /root/service
    route_to 192.168.30.10
    if [ "$role" != wan ]; then route_to "$peer"; fi
fi
echo "ENDPOINT $role $src $gw"

# Each attempt opens a new socket. Refusal and local errors are never a pass.
probe() {
    if LC_ALL=C /root/ld-linux-x86-64.so.2 --library-path /root /root/timeout.bin 2 \
         /root/ld-linux-x86-64.so.2 --library-path /root /root/bash.bin \
         -c 'exec 3<>"/dev/tcp/$1/$2"' probe "$1" "$2" 2>/tmp/probe.log; then
        result=CONNECT
    else
        rc=$?
        if [ "$rc" = 124 ]; then
            result=TIMEOUT
        elif [ "$rc" = 1 ] && grep -q 'No route to host$' /tmp/probe.log; then
            result=UNREACHABLE
        else
            result="ERROR-$rc"
        fi
    fi
    echo "TCP $(date +%s) $role $3 $result"
}
if [ -f /root/wg.key ]; then
    test "$role" = wan
    ip link add wg_test type wireguard
    ip addr add 10.89.0.1/32 dev wg_test
    ip link set wg_test mtu 1420 up
    wg set wg_test private-key /root/wg.key listen-port 51830 peer "$(cat /root/peer.pub)" \
        allowed-ips 10.89.0.2/32,192.168.30.10/32
    # The router must initiate. No endpoint is preconfigured on this peer.
    for n in $(seq 1 80); do
        wg show wg_test latest-handshakes | awk '$2>0 {ok=1} END{exit !ok}' && break
        sleep 1
    done
    wg show wg_test endpoints | grep -q '192\.168\.200\.50:'
    echo 'ENDPOINT vpn 10.89.0.1 10.89.0.2'
fi
ports() { for port in 22 1883 8080; do probe 192.168.30.10 "$port" "$port"; done; }
while :; do
    if [ -f /root/wg.key ]; then
        # Alternate both paths throughout the run, including after WAN recovery.
        role=wan
        ip route replace 192.168.30.10/32 via "$gw" dev br-lan src "$src"
        ip route get 192.168.30.10 | grep -F "via $gw dev br-lan" | grep -qF "src $src"
        ports
        role=vpn
        ip route replace 192.168.30.10/32 dev wg_test src 10.89.0.1
        ip route get 192.168.30.10 | grep -F 'dev wg_test' | grep -qF 'src 10.89.0.1'
    fi
    ports
    if [ "$role" = office ] || [ "$role" = iot ]; then
        probe "$src" 22 self
        probe "$peer" 22 peer
    fi
    sleep 1
done
