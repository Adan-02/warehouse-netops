#!/bin/sh
# Run from the root-only COM1 staging directory; never restart network or fw4.
set -eu
umask 077
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
die() { printf '%s\n' "$1" >&2; exit 1; }
for program in flock fw4 uci ubus jsonfilter sha256sum timeout nft awk cmp mktemp; do
    command -v "$program" >/dev/null || die "Missing required command: $program"
done
[ "$(id -u)" = 0 ] || die 'Root required'
exec 9>/var/lock/warehouse-firewall-trial.lock
flock -x 9
pending=/etc/warehouse-firewall-trial/pending
[ ! -e "$pending" ] && [ ! -L "$pending" ] || die 'A firewall trial is pending'
owned=/etc/warehouse-firewall-trial-install
if [ ! -e "$owned" ] && [ ! -L "$owned" ]; then
    tmp=$(mktemp -d /etc/.warehouse-trial-install.XXXXXX)
    printf '%s\n' 'warehouse-firewall-trial-installer-v1' > "$tmp/.owner"
    mv "$tmp" "$owned"
fi
[ -d "$owned" ] && [ ! -L "$owned" ] && [ "$(cat "$owned/.owner")" = warehouse-firewall-trial-installer-v1 ] || die 'Foreign installer directory'
transaction=/usr/libexec/warehouse-firewall-trial
forced=/usr/libexec/warehouse-firewall-trial-command
init=/etc/init.d/warehouse-firewall-trial
keys=/etc/dropbear/authorized_keys
link=/etc/rc.d/S18warehouse-firewall-trial
if [ -e "$link" ] || [ -L "$link" ]; then
    [ -L "$link" ] || die 'Boot recovery path is occupied'
    case "$(readlink "$link")" in ../init.d/warehouse-firewall-trial|/etc/init.d/warehouse-firewall-trial) ;;
        *) die 'Boot recovery path is occupied' ;;
    esac
fi
[ -d /etc/dropbear ] && [ ! -L "$keys" ] || die 'Expected Dropbear key file'
key=$(cat service.pub)
expected="command=\"$forced\",no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-pty $key warehouse-firewall-trial-site"
# A second unrestricted entry for the same key would defeat the forced command.
matches=''
if [ -e "$keys" ]; then
    [ -f "$keys" ] || die 'Invalid Dropbear key file'
    matches=$(awk -v key="${key#* }" 'index($0,key) || $NF=="warehouse-firewall-trial-site"' "$keys")
    [ -z "$matches" ] || [ "$matches" = "$expected" ] || die 'Conflicting trial key'
fi

digest() { sha256sum "$1" | cut -d ' ' -f 1; }
check_path() {
    dest=$1; index=$2
    [ ! -L "$dest" ] || die 'Destination is a symlink'
    if [ -e "$dest" ]; then
        [ -f "$dest" ] && [ -f "$owned/$index" ] && grep -Fxq "$(digest "$dest")" "$owned/$index" || die 'Refusing to overwrite an unmanaged file'
    fi
}
install_file() {
    input=$1; dest=$2; index=$3; wanted=$(digest "$input")
    if [ -f "$dest" ] && [ "$(digest "$dest")" = "$wanted" ]; then return; fi
    # Journal both hashes before replacement so an interrupted install can resume.
    { [ ! -f "$dest" ] || digest "$dest"; printf '%s\n' "$wanted"; } > "$owned/$index.part"
    mv "$owned/$index.part" "$owned/$index"
    tmp=$(mktemp "${dest}.XXXXXX")
    cp "$input" "$tmp" && chmod 700 "$tmp" && mv "$tmp" "$dest"
}
mkdir -p /usr/libexec
check_path "$transaction" transaction
check_path "$forced" forced
check_path "$init" init
install_file transaction.sh "$transaction" transaction
install_file router-command.sh "$forced" forced
install_file boot-recover "$init" init

watch_running() {
    ubus -t 5 call service list '{"name":"warehouse-firewall-trial"}' |
        jsonfilter -e '@["warehouse-firewall-trial"].instances.watchdog.running' | grep -qx true
}
"$init" enable
if watch_running; then "$init" restart; else "$init" start; fi
"$init" enabled || die 'Boot recovery is disabled'
for attempt in 1 2 3 4 5; do watch_running && break; sleep 1; done
watch_running || die 'Local watchdog did not start'
if [ -z "$matches" ]; then
    printf '\n%s\n' "$expected" >> "$keys"
    chmod 600 "$keys"
fi
printf '%s\n' 'Warehouse trial guard ready'
