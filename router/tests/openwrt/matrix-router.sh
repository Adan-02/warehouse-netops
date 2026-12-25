# Sourced by the isolated router guest after applying the normal template.
test -f /root/qemu-isolated-audit && test -f /root/matrix && test ! -f /.dockerenv || exit 1
# Restart deletes the fw4 table before re-creating it. Even when a
# short gap eludes the clients, a changed handle must fail the test.
echo "QCHECK fw4 table after $(fw4_handle)"
counters() {
    label=$1
    shift
    for zone do
        nft list chain inet fw4 "forward_$zone" >/tmp/zone.nft
        packets=$(awk -v rule="Warehouse-$zone-forward-deny" '
            index($0,rule) && / drop / {
                for(i=1;i<=NF;i++) if ($i=="packets") {print $(i+1); found++}
            }
            END {if(found!=1) exit 1}' /tmp/zone.nft) || { cat /tmp/zone.nft; exit 1; }
        echo "COUNT $label $zone $packets"
    done
}
# Count each tested path just before and after fw4's filter hook. These
# rules have no verdicts and do not edit any existing chain.
monitor() {
    {
        echo 'table inet wh_measure {'
        for side in pre post; do
            if [ "$side" = pre ]; then priority=-1; else priority=1; fi
            echo "chain $side { type filter hook forward priority $priority; policy accept;"
            for zone in $zones; do
                case "$zone" in
                    office) src=192.168.10.100; peer=192.168.20.100 ;;
                    iot) src=192.168.20.100; peer=192.168.10.100 ;;
                    wan) src=192.168.200.254; peer= ;;
                    vpn) src=10.89.0.1; peer= ;;
                esac
                for port in 22 1883 8080; do
                    echo "ip saddr $src ip daddr 192.168.30.10 tcp dport $port counter comment \"$side-$zone-$port\""
                done
                if [ -n "$peer" ]; then
                    echo "ip saddr $src ip daddr $peer tcp dport 22 counter comment \"$side-$zone-peer\""
                fi
            done
            echo '}'
        done
        echo '}'
    } >/tmp/monitor.nft
    nft -f /tmp/monitor.nft
}
measure() {
    fw4 check
    zones='office iot wan'
    if [ "$remote" = vpn ]; then zones="$zones vpn"; fi
    counters "$1-start" $zones
    monitor
    echo "PHASE $(date +%s) $1"
    sleep 48
    echo "PHASE $(date +%s) $1-end"
    counters "$1-end" $zones
    nft list table inet wh_measure >/tmp/flows
    awk -v phase="$1" '
        /counter packets/ && /comment/ {
            gsub(/"/,"",$NF)
            for(i=1;i<=NF;i++) if ($i=="packets") print "FLOW",phase,$NF,$(i+1)
        }' /tmp/flows
    nft delete table inet wh_measure
}
wan_state() {
    for n in $(seq 1 25); do
        if [ "$(ifstatus wan | jsonfilter -e '@.up')" = "$1" ]; then
            sleep 5
            if [ "$1" = true ]; then
                ip route get 192.168.200.254 | grep -F 'dev eth0' | grep -F 'src 192.168.200.50'
            elif ip route get 192.168.200.254 2>/dev/null; then
                exit 1
            fi
            echo "QCHECK WAN up=$1"
            return
        fi
        sleep 1
    done
    exit 1
}
if [ "$remote" = vpn ]; then
    test "$(wg show wg_warehouse peers)" = "$(cat /root/peer.pub)"
    for n in $(seq 1 60); do
        wg show wg_warehouse latest-handshakes | awk '$2>0 {ok=1} END{exit !ok}' && break
        sleep 1
    done
    wg show wg_warehouse latest-handshakes | awk '$2>0 {ok=1} END{exit !ok}'
    ip route get 10.89.0.1 | grep -F 'dev wg_warehouse'
    echo 'QCHECK WireGuard authenticated'
    sleep 5
fi
measure BASE
if [ "$remote" = vpn ]; then
    ifdown wan
    wan_state false
    measure OUTAGE
    ifup wan
    wan_state true
    # Permit a new persistent keepalive on the restored WAN.
    sleep 25
    measure RESTORED
    test "$(fw4_handle)" = "$before"
fi
