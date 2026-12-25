#!/bin/sh
# Root-only on the warehouse OpenWrt. The SSH entry point exposes only
# start/status/confirm. watch, expire, and boot-recover belong to procd.
set -eu
umask 077

BASE=/etc/warehouse-firewall-trial
PENDING=$BASE/pending
FIREWALL=/etc/config/firewall
SELF=/usr/libexec/warehouse-firewall-trial
LOCK=/var/lock/warehouse-firewall-trial.lock
WINDOW=180

die() { printf '%s\n' "$1" >&2; exit 1; }
valid_id() {
    [ "${#1}" = 32 ] || return 1
    case "$1" in *[!0-9a-f]*) return 1 ;; esac
}
uptime_seconds() { read -r up rest < /proc/uptime; printf '%s\n' "${up%%.*}"; }
utc() { date -u +%Y-%m-%dT%H:%M:%SZ; }
read_optional() { if [ -f "$1" ]; then cat "$1"; fi; }
check_journal() {
    if [ -e "$BASE" ] || [ -L "$BASE" ]; then
        [ -d "$BASE" ] && [ ! -L "$BASE" ] &&
            [ ! -L "$BASE/.owner" ] &&
            [ "$(cat "$BASE/.owner" 2>/dev/null)" = warehouse-firewall-trial-v1 ] ||
            die 'Unrecognized trial journal; inspect locally'
    fi
}
put() { printf '%s\n' "$2" > "$1.new" && mv -f "$1.new" "$1"; }
json_string() { if [ -n "$1" ]; then printf '"%s"' "$1"; else printf null; fi; }

report() {
    state=$(read_optional "$record/state")
    printf '{"id":"%s","state":"%s","candidate":%s,"applied_at":%s,"restored_at":%s,"verified_policy":%s}\n' \
        "$id" "${state:-unknown}" "$(json_string "$(read_optional "$record/candidate")")" \
        "$(json_string "$(read_optional "$record/applied_at")")" \
        "$(json_string "$(read_optional "$record/restored_at")")" \
        "$(json_string "$(read_optional "$record/verified_policy")")"
}

# The stage, intent marker and terminal disposition are flushed in order.
# A crash at any point after publishing the marker is handled by early boot.
finish() {
    put "$record/state" "$1"
    sync
    rm -f "$PENDING"
    sync
}

same_boot_before_deadline() {
    [ "$(cat "$record/boot")" = "$(cat /proc/sys/kernel/random/boot_id)" ] &&
        [ "$(uptime_seconds)" -lt "$(cat "$record/deadline")" ]
}

copy_firewall() {
    cp -p "$1" "$FIREWALL.warehouse-trial" &&
        mv -f "$FIREWALL.warehouse-trial" "$FIREWALL" && sync
}

reload_firewall() {
    timeout 15 fw4 check >/dev/null 2>&1 &&
        timeout 20 fw4 reload >/dev/null 2>&1
}

restore() {
    # A manual edit during the trial requires a human merge. Never overwrite it.
    if { [ "$1" = boot ] || { changes=$(uci changes firewall) && [ -z "$changes" ]; }; } &&
       [ -f "$FIREWALL" ] && [ ! -L "$FIREWALL" ] &&
       { cmp -s "$record/new/firewall" "$FIREWALL" || cmp -s "$record/original" "$FIREWALL"; } &&
       copy_firewall "$record/original" &&
       { [ "$1" = boot ] || { reload_firewall && runtime_matches "$(read_optional "$record/baseline")"; }; }; then
        put "$record/restored_at" "$(utc)"
        finish rolled_back
    else
        put "$record/state" recovery_failed
        sync
        # Retain the marker and backup; prevent a second transaction.
    fi
}

guard_running() {
    [ -x /etc/rc.d/S18warehouse-firewall-trial ] || return 1
    running=$(ubus -t 5 call service list '{"name":"warehouse-firewall-trial"}' |
        jsonfilter -e '@["warehouse-firewall-trial"].instances.watchdog.running')
    [ "$running" = true ]
}

# Verify the subset of the fw4 layout owned by virtual-router.sh. Ignore only
# counter values, indentation and comments. Unknown layouts fail closed.
chain_body() {
    dump=$(timeout 5 nft -n list chain inet fw4 "$1") || return 1
    printf '%s\n' "$dump" | awk -v chain="$1" '
        { sub(/^[ \t]+/, ""); sub(/[ \t]+$/, "") }
        $0 == "chain " chain " {" { active=1; next }
        active && $0 == "}" { exit }
        active {
            sub(/ comment ".*"$/, "")
            gsub(/counter packets [0-9]+ bytes [0-9]+/, "counter")
            print
        }'
}

runtime_matches() {
    forward=$(chain_body forward) || return 1
    printf '%s\n' "$forward" | awk '
        $0 == "type filter hook forward priority 0; policy drop;" { policy++; next }
        $0 == "ct state vmap { 0x1 : drop, 0x2 : accept, 0x4 : accept }" { next }
        $0 == "iifname \"br-iot\" jump forward_iot" { dispatch++; next }
        /^iifname "[a-zA-Z0-9_.-]+" jump forward_[a-zA-Z0-9_]+$/ && $2 != "\"br-iot\"" { next }
        { bad=1 }
        END { exit (bad || policy != 1 || dispatch != 1) }' || return 1
    expected='counter drop
jump drop_to_iot'
    case "$1" in
        all-iot|sensor-only)
            service=$(chain_body accept_to_service) || return 1
            [ "$service" = 'oifname "br-service" counter accept' ] || return 1
            source=''
            if [ "$1" = sensor-only ]; then source='ip saddr 192.168.20.100 '; fi
            expected="$source""ip daddr 192.168.30.10 tcp dport 1883 counter jump accept_to_service
$expected" ;;
        demo-block) ;;
        *) return 1 ;;
    esac
    actual=$(chain_body forward_iot) || return 1
    [ "$actual" = "$expected" ]
}

# Read through a fresh, empty change directory. Never mistake a saved
# delta for the file which will actually be installed.
file_policy() (
    get() { uci -q -c "$dir" -t "$empty" get "firewall.iot_mqtt$1"; }
    dir=$1
    empty=$(mktemp -d /tmp/warehouse-uci.XXXXXX) || exit 1
    trap 'rmdir "$empty" 2>/dev/null || :' EXIT
    for option in '=rule' name=Warehouse-IoT-MQTT src=iot dest=service \
                  dest_ip=192.168.30.10 proto=tcp dest_port=1883 family=ipv4 target=ACCEPT; do
        field=${option%%=*}
        [ "$(get "${field:+.$field}")" = "${option#*=}" ] || exit 1
    done
    case "$(get .src_ip || :)" in
        '') policy=all-iot ;;
        192.168.20.100|192.168.20.100/32) policy=sensor-only ;;
        *) exit 1 ;;
    esac
    case "$(get .enabled || :)" in
        ''|1) ;;
        0) policy=demo-block ;;
        *) exit 1 ;;
    esac
    printf '%s\n' "$policy"
)

clean_uci() {
    edits=$(uci changes) && [ -z "$edits" ]
}

matches_live() {
    clean_uci && [ ! -L "$FIREWALL" ] && cmp -s "$record/new/firewall" "$FIREWALL" &&
        [ "$(file_policy /etc/config)" = "$1" ] && runtime_matches "$1"
}

stage_rule() {
    clean_uci || die 'Resolve pending UCI edits first'
    [ -f "$FIREWALL" ] && [ ! -L "$FIREWALL" ] || die 'Expected regular firewall config'
    mkdir -p "$stage/new" "$stage/delta"
    cp -p "$FIREWALL" "$stage/original"
    cp -p "$FIREWALL" "$stage/new/firewall"
    prior=$(file_policy "$stage/new") || die 'Unexpected IoT MQTT rule'
    [ "$prior" != demo-block ] || die 'MQTT rule is disabled'
    runtime_matches "$prior" || die 'Live fw4 policy does not match the supported baseline'
    put "$stage/baseline" "$prior"
    if [ "$prior" = "$candidate" ]; then return; fi
    # UCI -P disables commits. -t isolates changes and permits commit.
    u() { uci -q -c "$stage/new" -t "$stage/delta" "$@"; }
    case "$candidate" in
        sensor-only) u set firewall.iot_mqtt.src_ip=192.168.20.100 ;;
        demo-block) u set firewall.iot_mqtt.enabled=0 ;;
    esac
    u commit firewall
    [ "$(file_policy "$stage/new")" = "$candidate" ] &&
        ! cmp -s "$stage/original" "$stage/new/firewall" || die 'Candidate did not persist'
}

start_trial() {
    [ -z "$(read_optional "$PENDING")" ] || die 'A firewall trial is active or needs recovery'
    [ ! -e /etc/warehouse-netops-guard/active ] && [ ! -d /tmp/warehouse-netops-active ] ||
        die 'A lab configuration is pending'
    guard_running || die 'Early-boot recovery and the running watchdog are required'
    if [ ! -d "$BASE" ]; then
        initial=$(mktemp -d /etc/.warehouse-firewall-journal.XXXXXX)
        put "$initial/.owner" warehouse-firewall-trial-v1
        mv "$initial" "$BASE"
    fi
    stage=$(mktemp -d "$BASE/.prepare.XXXXXX")
    trap 'if [ -d "$stage" ]; then rm -rf "$stage"; fi' EXIT
    stage_rule
    put "$stage/candidate" "$candidate"
    clean_uci && cmp -s "$stage/original" "$FIREWALL" || die 'Firewall changed while staging'
    if [ "$prior" = "$candidate" ]; then
        put "$stage/verified_policy" "$candidate"
        put "$stage/state" unchanged
        mv "$stage" "$record"
        sync
        return
    fi
    put "$stage/state" pending
    put "$stage/boot" "$(cat /proc/sys/kernel/random/boot_id)"
    put "$stage/deadline" "$(($(uptime_seconds) + WINDOW))"
    mv "$stage" "$record"
    sync
    put "$PENDING" "$id"
    sync
    if clean_uci && cmp -s "$record/original" "$FIREWALL" &&
       copy_firewall "$record/new/firewall" && reload_firewall &&
       matches_live "$candidate" && same_boot_before_deadline; then
        put "$record/verified_policy" "$candidate"
        put "$record/applied_at" "$(utc)"
        sync
    else
        restore runtime
    fi
}

reconcile() {
    active=$(read_optional "$PENDING")
    [ -n "$active" ] || return 0
    valid_id "$active" || die 'Invalid trial marker; console recovery required'
    id=$active
    record=$BASE/$id
    case "$(cat "$record/state")" in
        confirmed|rolled_back) rm -f "$PENDING"; sync ;;
        pending)
            if [ "$1" = boot ] || ! same_boot_before_deadline; then restore "$1"; fi ;;
        recovery_failed)
            # A reboot is a new recovery opportunity; do not retry each tick.
            if [ "$1" = boot ]; then restore boot; fi ;;
        *) die 'Invalid trial journal; console recovery required' ;;
    esac
}

mode=${1:-}
if [ "$mode" = watch ]; then
    while :; do
        if [ -f "$PENDING" ]; then "$SELF" expire || :; fi
        sleep 2
    done
fi

case "$mode" in
    start) [ "$#" = 3 ] || die 'Expected start ID CANDIDATE'
        candidate=$3
        case "$candidate" in sensor-only|demo-block) ;; *) die 'Unknown candidate' ;; esac ;;
    status|confirm) [ "$#" = 2 ] || die 'Expected ID' ;;
    boot-recover|expire) [ "$#" = 1 ] || die 'Unexpected internal arguments' ;;
    *) die 'Unknown firewall trial command' ;;
esac
if [ "$#" -ge 2 ]; then valid_id "$2" || die 'Invalid firewall trial ID'; fi
exec 9>"$LOCK"
flock -x 9
check_journal
case "$mode" in
    boot-recover) reconcile boot; exit ;;
    expire) reconcile runtime; exit ;;
esac

# Queries read the durable result. Only the watchdog and explicit mutations
# may change state. A boot/power loss between publishing the record directory
# and publishing the intent marker leaves an unapplied, abandoned record.
if [ "$mode" != status ]; then reconcile runtime; fi
id=$2
record=$BASE/$id
state=$(read_optional "$record/state")
if [ "$state" = pending ] && [ "$(read_optional "$PENDING")" != "$id" ]; then
    # No marker + pending is possible only before config publication.
    state=rolled_back
    if [ "$mode" = status ]; then
        printf '{"id":"%s","state":"rolled_back","candidate":"%s","applied_at":null,"restored_at":null,"verified_policy":null}\n' \
            "$id" "$(cat "$record/candidate")"
        exit
    fi
    put "$record/state" "$state"
fi
case "$mode" in
    start)
        if [ -z "$state" ]; then start_trial
        elif [ "$(cat "$record/candidate")" != "$candidate" ]; then die 'ID already used for another candidate'; fi ;;
    confirm)
        [ -n "$state" ] || die 'Unknown firewall trial'
        if [ "$state" = pending ]; then
            [ -f "$record/applied_at" ] || die 'Candidate application incomplete'
            [ "$(cat "$record/candidate")" = sensor-only ] || die 'Demonstration fault cannot be committed'
            [ "$(read_optional "$record/verified_policy")" = sensor-only ] &&
                matches_live sensor-only || die 'Live candidate is not verified'
            guard_running || die 'Recovery guard is not running'
            if same_boot_before_deadline; then finish confirmed; else restore runtime; fi
        fi ;;
esac
report
