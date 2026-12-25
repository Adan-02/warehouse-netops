#!/bin/sh
# OpenWrt 23.05+ / firewall4, dedicated classroom router.
set -eu
umask 077

STAGES=/root/warehouse-netops-stages
JOURNAL=/etc/warehouse-netops-guard
ACTIVE=$JOURNAL/active
LEGACY=/tmp/warehouse-netops-active
CONFIGS='network wireless dhcp firewall'

die() { printf '%s\n' "ERROR: $*" >&2; exit 1; }
need() { command -v "$1" >/dev/null 2>&1 || die "Missing command: $1"; }
read_uci() { uci -q get "$1" 2>/dev/null || :; }
u() { uci -c "$CONFIG" -t "$DELTA" "$@"; }
delete() { u -q delete "$1" 2>/dev/null || :; }

check_stage() {
    [ -d "$1" ] || die 'Stage directory not found'
    stage=$(readlink -f "$1")
    [ "$(dirname "$stage")" = "$STAGES" ] || die "Stage must be beneath $STAGES"
    # A v1 rollback script must never recognize a v2 stage.
    [ ! -e "$stage/.prepared" ] && [ -f "$stage/state" ] && [ -f "$stage/files.sha256" ] ||
        die 'Incomplete or legacy stage. Keep its backup and prepare a new stage.'
    state=$(cat "$stage/state")
}

manifest() (
    cd "$stage"
    for name in $CONFIGS; do
        sha256sum "backup/$name" "config/$name" || exit 1
    done
)

write_record() {
    tmp=$(mktemp "$1.XXXXXX")
    printf '%s\n' "$2" > "$tmp"
    sync
    mv -f "$tmp" "$1"
    sync
}

set_state() { write_record "$stage/state" "$1"; }

check_tools() {
    for cmd in uci ubus jsonfilter ip iw wg fw4 nft dnsmasq base64 dd readlink cmp flock sha256sum mktemp timeout; do need "$cmd"; done
    [ -x /etc/init.d/network ] || die 'OpenWrt netifd is required'
    [ -x /etc/init.d/firewall ] || die 'OpenWrt firewall4 is required'
    [ -f /etc/openwrt_release ] || die 'Run this script on OpenWrt'
    [ "$(id -u)" = 0 ] || die 'Run as root on the dedicated lab router'
    modprobe wireguard 2>/dev/null || die 'Install the matching kmod-wireguard package first'
    [ -z "$(uci changes)" ] || die 'Save or revert pending LuCI/UCI edits before preparing'
}

prepare() {
    check_tools
    radio=${1:-}
    lan_device=$(read_uci network.lan.device)
    [ -n "$lan_device" ] || die 'network.lan.device is missing; this script requires a modern bridge LAN'
    wan_device=$(read_uci network.wan.device)
    [ -n "$wan_device" ] || die 'network.wan.device is missing; confirm the WAN device in LuCI first'
    [ "$wan_device" != "$lan_device" ] || die 'LAN and WAN cannot share the same device'
    for name in $CONFIGS; do [ -f "/etc/config/$name" ] || die "Missing /etc/config/$name"; done
    # Preserve real switch/DSA VLAN mappings and ports. Avoid silently discarding extra networks.
    for section in $(uci show network | sed -n "s/^network\.\([^.=]*\)=interface$/\1/p"); do
        case "$section" in loopback|lan|wan|wan6) ;; *) die "Extra network interface '$section' exists; use a dedicated lab configuration" ;; esac
    done
    bridges=$(uci show network | sed -n "s/^network\.\([^.=]*\)=device$/\1/p")
    lan_bridge=
    for item in $bridges; do
        if [ "$(read_uci "network.$item.name")" = "$lan_device" ]; then
            [ "$(read_uci "network.$item.type")" = bridge ] || die 'LAN device must be an existing wired bridge'
            lan_bridge=$item
        fi
    done
    [ -n "$lan_bridge" ] || die 'Could not identify existing LAN bridge; device-specific review is needed'
    radios=$(uci show wireless | sed -n "s/^wireless\.\([^.=]*\)=wifi-device$/\1/p")
    candidates=
    for item in $radios; do
        band=$(read_uci "wireless.$item.band")
        hwmode=$(read_uci "wireless.$item.hwmode")
        if [ "$band" = 2g ] || [ "$hwmode" = 11g ]; then candidates="$candidates $item"; fi
    done
    if [ -z "$radio" ]; then
        set -- $candidates
        [ "$#" = 1 ] || die 'Specify --radio with the verified 2.4 GHz radio name from uci show wireless'
        radio=$1
    else
        case " $candidates " in *" $radio "*) ;; *) die 'Selected radio is not configured for 2.4 GHz' ;; esac
    fi
    iw phy >/dev/null 2>&1 || die 'Wireless driver is unavailable; inspect iw phy before continuing'
    for section in warehouse_office warehouse_iot; do
        [ -z "$(read_uci "wireless.$section")" ] || die 'Already has warehouse wireless sections'
    done
    mkdir -p "$STAGES"
    stage="$STAGES/$(date +%Y%m%d-%H%M%S)-$$"
    mkdir "$stage"
    mkdir "$stage/config" "$stage/backup" "$stage/delta" "$stage/private"
    CONFIG="$stage/config"; DELTA="$stage/delta"
    for name in $CONFIGS; do
        cp -p "/etc/config/$name" "$stage/backup/$name"
        cp "/etc/config/$name" "$CONFIG/$name"
    done
    cp "$0" "$stage/lab-router.sh"
    chmod 700 "$stage/lab-router.sh"
    wg genkey > "$stage/private/router.key"
    wg pubkey < "$stage/private/router.key" > "$stage/private/router.pub"
    wg genkey > "$stage/private/client.key"
    wg pubkey < "$stage/private/client.key" > "$stage/private/client.pub"
    office_key=$(dd if=/dev/urandom bs=18 count=1 2>/dev/null | base64)
    iot_key=$(dd if=/dev/urandom bs=18 count=1 2>/dev/null | base64)
    printf 'Warehouse-Office=%s\nWarehouse-IoT=%s\n' "$office_key" "$iot_key" > "$stage/private/wifi-passwords.txt"
    cat > "$stage/private/warehouse-admin.conf" <<EOF
[Interface]
PrivateKey = $(cat "$stage/private/client.key")
Address = 10.66.66.2/32

[Peer]
PublicKey = $(cat "$stage/private/router.pub")
Endpoint = 172.31.250.1:51820
AllowedIPs = 192.168.30.10/32
PersistentKeepalive = 25
EOF

    u set network.lan.proto=static
    u set network.lan.ipaddr=192.168.30.1
    u set network.lan.netmask=255.255.255.0
    delete network.lan.gateway
    delete network.lan.dns
    delete network.lan.ip6assign
    delete network.lan.ip6addr
    delete network.lan.ip6hint
    delete network.globals.ula_prefix
    u set network.lan.delegate=0
    u set network.wan.proto=static
    u set network.wan.ipaddr=172.31.250.1
    u set network.wan.netmask=255.255.255.0
    delete network.wan.gateway
    delete network.wan.dns
    delete network.wan.ip6assign
    delete network.wan.ip6addr
    u set network.wan.delegate=0
    delete network.wan6
    for spec in 'office 192.168.10.1 br-office' 'iot 192.168.20.1 br-iot'; do
        set -- $spec; name=$1; address=$2; bridge=$3
        u set "network.warehouse_${name}_bridge=device"
        u set "network.warehouse_${name}_bridge.name=$bridge"
        u set "network.warehouse_${name}_bridge.type=bridge"
        u set "network.warehouse_${name}_bridge.bridge_empty=1"
        u set "network.$name=interface"
        u set "network.$name.device=$bridge"
        u set "network.$name.proto=static"
        u set "network.$name.ipaddr=$address"
        u set "network.$name.netmask=255.255.255.0"
        u set "network.$name.delegate=0"
    done
    u set network.wg_admin=interface
    u set network.wg_admin.proto=wireguard
    u set "network.wg_admin.private_key=$(cat "$stage/private/router.key")"
    u set network.wg_admin.listen_port=51820
    u add_list network.wg_admin.addresses=10.66.66.1/24
    u set network.warehouse_admin_peer=wireguard_wg_admin
    u set "network.warehouse_admin_peer.public_key=$(cat "$stage/private/client.pub")"
    u add_list network.warehouse_admin_peer.allowed_ips=10.66.66.2/32
    u set network.warehouse_admin_peer.route_allowed_ips=1

    # Replace BSS sections while keeping device-specific radio paths, channels and country settings.
    while :; do
        item=$(u show wireless | sed -n "s/^wireless\.\([^.=]*\)=wifi-iface$/\1/p" | head -n 1)
        [ -n "$item" ] || break
        u delete "wireless.$item"
    done
    for item in $radios; do u set "wireless.$item.disabled=1"; done
    u set "wireless.$radio.disabled=0"
    for spec in 'office Warehouse-Office' 'iot Warehouse-IoT'; do
        set -- $spec; name=$1; ssid=$2
        u set "wireless.warehouse_$name=wifi-iface"
        u set "wireless.warehouse_$name.device=$radio"
        u set "wireless.warehouse_$name.mode=ap"
        u set "wireless.warehouse_$name.network=$name"
        u set "wireless.warehouse_$name.ssid=$ssid"
        u set "wireless.warehouse_$name.encryption=psk2"
        u set "wireless.warehouse_$name.isolate=1"
        case "$name" in office) key=$office_key ;; iot) key=$iot_key ;; esac
        u set "wireless.warehouse_$name.key=$key"
    done
    cat > "$CONFIG/dhcp" <<'EOF'
config dnsmasq
    option domainneeded '1'
    option boguspriv '1'
    option localservice '1'
    option domain 'warehouse.lab'
    option local '/warehouse.lab/'
    option expandhosts '1'
    option authoritative '1'
    option leasefile '/tmp/dhcp.leases'
    option resolvfile '/tmp/resolv.conf.d/resolv.conf.auto'
    list address '/warehouse.lab/192.168.30.10'

config dhcp 'lan'
    option interface 'lan'
    option ignore '1'
    option ra 'disabled'
    option dhcpv6 'disabled'
    option ndp 'disabled'

config dhcp 'office'
    option interface 'office'
    option start '100'
    option limit '50'
    option leasetime '4h'
    option ra 'disabled'
    option dhcpv6 'disabled'
    option ndp 'disabled'

config dhcp 'iot'
    option interface 'iot'
    option start '100'
    option limit '50'
    option leasetime '4h'
    option ra 'disabled'
    option dhcpv6 'disabled'
    option ndp 'disabled'
EOF
    cat > "$CONFIG/firewall" <<'EOF'
config defaults
    option input 'DROP'
    option output 'ACCEPT'
    option forward 'DROP'
    option synflood_protect '1'
    option drop_invalid '1'

config zone
    option name 'service'
    list network 'lan'
    option input 'ACCEPT'
    option output 'ACCEPT'
    option forward 'DROP'

config zone
    option name 'office'
    list network 'office'
    option input 'DROP'
    option output 'ACCEPT'
    option forward 'DROP'

config zone
    option name 'iot'
    list network 'iot'
    option input 'DROP'
    option output 'ACCEPT'
    option forward 'DROP'

config zone
    option name 'wan'
    list network 'wan'
    option input 'DROP'
    option output 'ACCEPT'
    option forward 'DROP'

config zone
    option name 'vpn'
    list network 'wg_admin'
    option input 'DROP'
    option output 'ACCEPT'
    option forward 'DROP'

config rule
    option name 'Allow-WireGuard-from-classroom-WAN'
    option src 'wan'
    option proto 'udp'
    option dest_port '51820'
    option family 'ipv4'
    option target 'ACCEPT'

config rule
    option name 'Office-dashboard'
    option src 'office'
    option dest 'service'
    option dest_ip '192.168.30.10'
    option proto 'tcp'
    option dest_port '8080'
    option family 'ipv4'
    option target 'ACCEPT'

config rule
    option name 'IoT-MQTT'
    option src 'iot'
    option dest 'service'
    option dest_ip '192.168.30.10'
    option proto 'tcp'
    option dest_port '1883'
    option family 'ipv4'
    option target 'ACCEPT'

config rule
    option name 'VPN-dashboard-SSH'
    option src 'vpn'
    option dest 'service'
    option dest_ip '192.168.30.10'
    option proto 'tcp'
    option dest_port '22 8080'
    option family 'ipv4'
    option target 'ACCEPT'
EOF
    for name in office iot; do
        cat >> "$CONFIG/firewall" <<EOF

config rule
    option name '$name-DHCP'
    option src '$name'
    option proto 'udp'
    option dest_port '67'
    option family 'ipv4'
    option target 'ACCEPT'

config rule
    option name '$name-DNS'
    option src '$name'
    option proto 'tcp udp'
    option dest_port '53'
    option family 'ipv4'
    option target 'ACCEPT'
EOF
    done
    # Count otherwise silent cross-zone policy drops, as in the virtual lab.
    for role in office iot wan vpn; do
        cat >> "$CONFIG/firewall" <<EOF

config rule 'warehouse_${role}_forward_deny'
    option name 'Warehouse-$role-forward-deny'
    option src '$role'
    option dest '*'
    option proto 'all'
    option target 'DROP'
EOF
    done
    for name in $CONFIGS; do u commit "$name"; done
    printf '%s\n' "radio=$radio" "service_device=$lan_device" "wan_device=$wan_device" > "$stage/summary.txt"
    manifest > "$stage/files.sha256"
    set_state prepared
    printf 'Prepared %s\n' "$stage"
    printf 'Inspect staged files and private/ locally. Apply with: sh %s apply %s\n' "$0" "$stage"
    printf 'Service PC must be statically 192.168.30.10/24, gateway 192.168.30.1.\n'
}

uptime_seconds() { read -r up rest < /proc/uptime; printf '%s\n' "${up%%.*}"; }
within_window() {
    [ "$(cat "$stage/boot")" = "$(cat /proc/sys/kernel/random/boot_id)" ] &&
        [ "$(uptime_seconds)" -lt "$(cat "$stage/deadline")" ]
}

guard_running() {
    [ -x /etc/rc.d/S18warehouse-netops-guard ] &&
        [ "$(readlink -f /etc/rc.d/S18warehouse-netops-guard)" = /etc/init.d/warehouse-netops-guard ] &&
        [ "$(ubus -t 5 call service list '{"name":"warehouse-netops-guard"}' |
            jsonfilter -e '@["warehouse-netops-guard"].instances.watchdog.running')" = true ]
}

wired_session() {
    [ -n "${SSH_CONNECTION:-}" ] || die 'Use a wired SSH session'
    client_ip=${SSH_CONNECTION%% *}
    lan_device=$(uci -q get network.lan.device)
    route=$(ip -4 route get "$client_ip")
    case " $route " in *" dev $lan_device "*) ;; *) die 'SSH must arrive through the LAN bridge' ;; esac
    case " $route " in *' via '*) die 'Use a directly attached management host' ;; esac
}

# The marker and each disposition are durable before changing the next file.
arm() {
    [ ! -e "$ACTIVE" ] && [ ! -e /etc/warehouse-firewall-trial/pending ] &&
        mkdir "$LEGACY" 2>/dev/null || die 'Another change requires recovery or confirmation'
    # Older apply programs only recognize this directory as a lock.
    printf '%s\n' "$stage" > "$LEGACY/v2"
    mkdir -p "$JOURNAL"
    # Until the second record commits, prepared/confirmed is still safe to retry.
    write_record "$ACTIVE" "$stage"
    set_state "$1"
}

finish() {
    set_state "$1"
    if [ -f "$LEGACY/v2" ] && [ "$(cat "$LEGACY/v2")" = "$stage" ]; then
        rm -f "$LEGACY/v2"
        rmdir "$LEGACY"
    fi
    rm -f "$ACTIVE"
    sync
}

matches_record() {
    [ -f "$2" ] && [ ! -L "$2" ] || return 1
    hash=$(sha256sum "$2") || return 1
    grep -qxF "${hash%% *}  $1" "$stage/files.sha256"
}

check_files() {
    if [ "$2" != boot ]; then
        changes=$(uci changes) && [ -z "$changes" ] || return 1
    fi
    for name in $CONFIGS; do
        live=/etc/config/$name
        [ -f "$live" ] && [ ! -L "$live" ] || return 1
        matches_record "backup/$name" "$stage/backup/$name" || return 1
        case "$1" in
            # Do not depend on candidate files still existing during recovery.
            either) cmp -s "$live" "$stage/backup/$name" || matches_record "config/$name" "$live" || return 1 ;;
            restored) cmp -s "$live" "$stage/backup/$name" || return 1 ;;
            backup|config) matches_record "config/$name" "$stage/config/$name" &&
                           cmp -s "$live" "$stage/$1/$name" || return 1 ;;
            *) return 1 ;;
        esac
    done
}

install_files() {
    for name in $CONFIGS; do
        temp=$(mktemp "/etc/config/.$name.warehouse.XXXXXX") || return 1
        if ! { cp -p "$stage/$1/$name" "$temp" && cmp -s "$stage/$1/$name" "$temp" &&
               sync && mv -f "$temp" "/etc/config/$name"; }; then
            rm -f "$temp"
            return 1
        fi
    done
    sync
}

reload_services() {
    failed=0
    timeout 25 /etc/init.d/network reload || failed=1
    timeout 25 /etc/init.d/dnsmasq restart || failed=1
    if [ -x /etc/init.d/odhcpd ]; then timeout 25 /etc/init.d/odhcpd restart || failed=1; fi
    # fw4 restart would delete the live table before installing its replacement.
    timeout 25 /etc/init.d/firewall reload || failed=1
    [ "$failed" = 0 ]
}

restore() {
    set_state restoring
    if check_files either "$1" && install_files backup &&
        { [ "$1" = boot ] || reload_services; } && check_files restored "$1"; then
        finish restored
        printf 'Original files restored from %s/backup\n' "$stage"
    else
        set_state recovery_failed
        die "Recovery blocked or incomplete. Keep $stage and inspect from the console."
    fi
}

apply() {
    check_stage "$1"
    [ "$state" = prepared ] || die 'This stage has already been used; prepare a new stage'
    cmp -s "$stage/lab-router.sh" /root/lab-router.sh && cmp -s "$0" /root/lab-router.sh &&
        guard_running || die 'Install and enable the matching recovery guard before applying'
    wired_session
    check_files backup runtime || die 'Live or staged files changed; prepare a new stage'
    cat /proc/sys/kernel/random/boot_id > "$stage/boot"
    echo "$(( $(uptime_seconds) + 180 ))" > "$stage/deadline"
    arm armed
    printf 'Queued. Reconnect from wired 192.168.30.10 to 192.168.30.1 and confirm within 180 seconds.\n'
    printf 'Check %s/state and apply.log before confirming.\n' "$stage"
}

activate() {
    guard_running && check_files backup runtime && install_files config &&
        timeout 15 fw4 check && reload_services && check_files config runtime
}

# Only the supervised worker activates. A killed worker in "applying" must
# restore on its next invocation, never continue from partially written files.
reconcile() {
    [ -f "$ACTIVE" ] || return 0
    check_stage "$(cat "$ACTIVE")"
    case "$state" in
        prepared|confirmed|restored) finish "$state"; return ;;
        recovery_failed) [ "$1" = boot ] || return 0 ;;
        armed)
            if [ "$1" = runtime ] && within_window; then
                set_state applying
                if activate >"$stage/apply.log" 2>&1 && within_window; then
                    set_state pending
                    return
                fi
            fi ;;
        pending) if [ "$1" = runtime ] && within_window; then return; fi ;;
        applying|restoring) ;;
        *) die 'Unknown pending transaction; inspect locally' ;;
    esac
    restore "$1"
}

live_grant() {
    # A matching comment alone is insufficient. Verify the destination,
    # TCP port and target, followed by this zone's explicit final drop.
    chain=$(timeout 5 nft -n list chain inet fw4 "forward_$1") || return 1
    actual=$(printf '%s\n' "$chain" | awk -v zone="$1" '
        { sub(/^[ \t]+/, ""); sub(/[ \t]+$/, "")
          gsub(/counter packets [0-9]+ bytes [0-9]+/, "counter") }
        $0 == "chain forward_" zone " {" { body=1; next }
        body && $0 == "}" { body=0; next }
        body { sub(/ comment ".*"$/, ""); print }
        END { exit body }') || return 1
    [ "$actual" = "ip daddr 192.168.30.10 tcp dport $2 counter jump accept_to_service
counter drop
jump drop_to_$1" ]
}

confirm() {
    [ -f "$ACTIVE" ] || die 'No active change to confirm'
    check_stage "$(cat "$ACTIVE")"
    [ "$state" = pending ] || die 'Application is not ready for confirmation'
    wired_session
    case "$client_ip" in 192.168.30.*) ;; *) die 'Confirm from the wired service network' ;; esac
    guard_running && check_files config runtime && timeout 15 fw4 check &&
        ip -4 addr show dev "$lan_device" | grep -qF 'inet 192.168.30.1/24 ' &&
        live_grant office 8080 && live_grant iot 1883 ||
        die 'Live configuration or recovery guard could not be verified'
    within_window || { restore runtime; die 'Confirmation window closed'; }
    finish confirmed
    printf 'Confirmed. Saved original configuration at %s/backup\n' "$stage"
}

rollback() {
    check_stage "$1"
    if [ -f "$ACTIVE" ]; then
        [ "$(cat "$ACTIVE")" = "$stage" ] || die 'A different transaction is pending'
    else
        [ "$state" = confirmed ] || die 'No applied configuration to restore'
        check_files config runtime || die 'Live configuration changed; reconcile from the console'
        arm restoring
    fi
    restore runtime
}

status() {
    if [ -f "$ACTIVE" ]; then
        check_stage "$(cat "$ACTIVE")"
        printf 'Unfinished transaction: %s (%s)\n' "$stage" "$state"
    fi
    printf '\nInterface summary\n'
    for interface in lan office iot wan wg_admin; do
        ubus call "network.interface.$interface" status 2>/dev/null | jsonfilter -e '@.interface' -e '@.up' -e '@.ipv4_address[*].address' || :
    done
    printf '\nWireGuard public state\n'
    wg show wg_admin 2>/dev/null || :
    printf '\nWireless status\n'
    wifi status | jsonfilter -e '@.*.up' -e '@.*.interfaces[*].config.ssid'
    printf '\nRecent DHCP leases\n'
    cat /tmp/dhcp.leases 2>/dev/null || :
}

case "${1:-}" in
    watch)
        while :; do
            if [ -f "$ACTIVE" ]; then sh "$0" reconcile || :; fi
            sleep 2
        done ;;
    apply|confirm|rollback|boot-recover|reconcile)
        # The virtual trial refuses this journal while active. Share its lock
        # so admission decisions cannot race on a mixed test installation.
        exec 9>/var/lock/warehouse-firewall-trial.lock
        flock -x 9 ;;
esac
case "${1:-}" in
    prepare)
        shift
        case "$#" in 0) prepare ;; 2) [ "$1" = --radio ] || die 'Expected --radio radioN'; prepare "$2" ;; *) die 'Usage: prepare [--radio radioN]' ;; esac ;;
    apply) [ "$#" = 2 ] || die 'Usage: apply STAGE_DIRECTORY'; apply "$2" ;;
    boot-recover) reconcile boot ;;
    reconcile) reconcile runtime ;;
    confirm) confirm ;;
    rollback) [ "$#" = 2 ] || die 'Usage: rollback STAGE_DIRECTORY'; rollback "$2" ;;
    status) status ;;
    *) printf 'Usage: sh lab-router.sh prepare [--radio radioN] | apply STAGE_DIR | confirm | rollback STAGE_DIR | status\n'; exit 2 ;;
esac
