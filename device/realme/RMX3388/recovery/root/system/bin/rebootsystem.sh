#!/system/bin/sh
# OrangeFox "Reboot > System" hook.
# On this MT6833 lk, a "boot-recovery" command in the misc BCB (written when
# Android boots into recovery, e.g. "adb reboot recovery") makes the next boot
# enter recovery even after OrangeFox requests a normal reboot. Clear the BCB
# command field so lk boots the normal boot partition.
MISC=/dev/block/by-name/misc
if [ -b "$MISC" ]; then
    dd if=/dev/zero of="$MISC" bs=1 count=32 conv=notrunc 2>/dev/null
    sync
fi
exit 0
