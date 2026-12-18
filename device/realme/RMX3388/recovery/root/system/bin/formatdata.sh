#!/system/bin/sh
# formatdata.sh - OrangeFox fox_12.1 blocking pre-format hook (non-recursive).
#
# Runs automatically BEFORE OrangeFox formats /data. Only unmounts storage and
# tears down active dm-crypt / dm-default-key mapper nodes holding userdata so
# OrangeFox's built-in Format Data never fails with EBUSY. Never calls back into
# OrangeFox format commands or formats /data itself.

PATH=/sbin:/system/bin:/system/xbin:$PATH
export PATH

LOG=/tmp/formatdata-hook.log
: >"$LOG" 2>/dev/null || true

say() {
    echo "[formatdata] $*" >>"$LOG" 2>/dev/null || true
}

case "${1:-}" in
    --version|-V)
        echo "formatdata-hook 1.0 (RMX3388)"
        exit 0
        ;;
esac

USERDATA=/dev/block/by-name/userdata
if [ -e "$USERDATA" ]; then
    real_ud=$(readlink -f "$USERDATA" 2>/dev/null || echo "$USERDATA")
    ud_base=${real_ud##*/}

    for mp in $(awk '$2 ~ /^\/(storage|sdcard|data)(\/|$)/ {print $2}' /proc/mounts 2>/dev/null | sort -r); do
        say "unmount $mp"
        umount "$mp" 2>/dev/null || umount -l "$mp" 2>/dev/null || true
    done

    for slave in /sys/block/dm-*/slaves/"$ud_base"; do
        [ -e "$slave" ] || continue
        dm_dir=${slave%/slaves/*}
        dm_name=$(cat "$dm_dir/dm/name" 2>/dev/null || true)
        if [ -n "$dm_name" ]; then
            say "removing dm holder $dm_name"
            partdmctl remove "$dm_name" >/dev/null 2>&1 || true
            dmremove "$dm_name" >/dev/null 2>&1 || true
            [ -L "/dev/block/mapper/$dm_name" ] && rm -f "/dev/block/mapper/$dm_name"
        fi
    done

    partdmctl remove userdata >/dev/null 2>&1 || true
    dmremove userdata >/dev/null 2>&1 || true
fi

exit 0
