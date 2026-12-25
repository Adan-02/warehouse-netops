#!/bin/sh
# Only run from run.sh after validating the disposable container and root image.
set -eu
test -f /.dockerenv && test "${WAREHOUSE_DISPOSABLE_CONTAINER:-0}" = 1 &&
    test "$(ls /sys/class/net)" = lo && test -f root.ext4 || exit 1
umask 077
manifest=/router/tests/openwrt/vpn-packages.sha256
(cd /vpn && sha256sum -c "$manifest" --quiet)
mkdir guest
debugfs -R 'rdump / guest' root.ext4 >extract.log 2>&1
# Use the original image's apk and trust store. No host-mounted scripts, keys
# or guest package hooks run during the install.
mkdir guest/feed
while read -r digest package; do
    mkdir -p "guest/feed/$(dirname "$package")"
    cp "/vpn/$package" "guest/feed/$package"
done <"$manifest"
printf '%s\n' /feed/base/packages.adb /feed/kmods/packages.adb >guest/etc/apk/repositories.d/distfeeds.list
chroot guest /usr/bin/apk add --no-network --no-scripts wireguard-tools kmod-wireguard

# Copy just the drivers, module autoload entries and user tools to both peers.
{
    for file in guest/feed/kmods/*.apk; do
        name=$(basename -- "$file" -6.12.112-r1.apk)
        awk '/^\/(lib\/modules|etc\/modules.d)\// {print "write guest"$1, $1}' "guest/lib/apk/packages/$name.list"
    done
    echo 'rm /sbin/ip'
    echo 'write guest/usr/libexec/ip-tiny /sbin/ip'
    echo 'write guest/usr/bin/wg /usr/bin/wg'
    echo 'write guest/lib/netifd/proto/wireguard.sh /lib/netifd/proto/wireguard.sh'
} >drivers
grep -q '/wireguard.ko$' drivers
for peer in router wan; do
    chroot guest /usr/bin/wg genkey >"$peer.key"
    chroot guest /usr/bin/wg pubkey <"$peer.key" >"$peer.pub"
done
for peer in router wan; do
    if [ "$peer" = router ]; then other=wan; else other=router; fi
    {
        cat drivers
        echo "write $peer.key /root/wg.key"
        echo "write $other.pub /root/peer.pub"
    } >"$peer.add"
done
