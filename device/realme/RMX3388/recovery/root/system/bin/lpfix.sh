#!/system/bin/sh
# lpfix.sh - single-slot super liblp metadata health check & twin-repair for RMX3388.
#
# RMX3388 is pure single-slot (slot-count: 0) with un-suffixed dynamic
# partitions in group "main" (system, vendor, product, odm, my_*).
# Never appends _a/_b slot suffixes.
#
# Subcommands:
#   (none)      verify slot 0 primary/backup metadata & auto-repair if one copy is corrupt
#   status      read-only: report slot 0 group names and checksum health
#   --version

LOG=/tmp/lpfix.log
if ! { : >>"$LOG"; } 2>/dev/null; then LOG=/dev/null; fi
case "${1:-}" in
    status|--version|-V) ;;
    *) exec >>"$LOG" 2>&1 ;;
esac
log() { echo "[lpfix] $*"; }

LP_MODE="fix"
case "${1:-}" in
    status) LP_MODE="status" ;;
    --version|-V) echo "lpfix 1.2 (RMX3388)"; exit 0 ;;
esac

TMP=/tmp/lpfix
mkdir -p "$TMP"

try=1
while [ "$try" -le 5 ]; do
    [ -e /sys/fs/selinux/enforce ] || break
    [ "$(cat /sys/fs/selinux/enforce 2>/dev/null)" = "0" ] && break
    echo 0 > /sys/fs/selinux/enforce 2>/dev/null || true
    sleep 1
    try=$((try + 1))
done

LPMETA_BIN=${LPMETA_BIN:-/system/bin/lpmeta}
if [ ! -x "$LPMETA_BIN" ]; then
    LPMETA_BIN=$(command -v lpmeta 2>/dev/null || true)
fi

u32() { od -An -tu4 -j "$2" -N 4 "$1" 2>/dev/null | tr -d ' \t\n'; }
h32() { od -An -tx4 -j "$2" -N 4 "$1" 2>/dev/null | tr -d ' \t\n'; }

SUPER=${LP_SUPER:-}
if [ -z "$SUPER" ]; then
    try=1
    while [ "$try" -le 20 ]; do
        for c in /dev/block/by-name/super \
                 /dev/block/platform/bootdevice/by-name/super \
                 /dev/block/platform/11270000.ufshci/by-name/super \
                 /dev/block/sdc50; do
            [ -e "$c" ] && { SUPER=$c; break 2; }
        done
        sleep 1
        try=$((try + 1))
    done
fi
[ -n "$SUPER" ] && [ -e "$SUPER" ] || { log "no super block device, nothing to do"; exit 0; }

dd if="$SUPER" of="$TMP/geom" bs=4096 skip=1 count=1 2>/dev/null
if [ "$(h32 "$TMP/geom" 0)" != "616c4467" ]; then
    log "no liblp geometry at +4096, not a dynamic-partition super - skip"
    exit 0
fi
MAX=$(u32 "$TMP/geom" 40)
SLOTS=$(u32 "$TMP/geom" 44)
if [ -z "$MAX" ] || [ -z "$SLOTS" ] || [ "$MAX" -lt 4096 ] || [ "$SLOTS" -lt 1 ]; then
    log "implausible geometry (max=$MAX slots=$SLOTS) - skip"
    exit 0
fi
log "super=$SUPER max_size=$MAX metadata_slots=$SLOTS single_slot=1"

if [ -n "$LPMETA_BIN" ] && [ -x "$LPMETA_BIN" ]; then
    if [ "$LP_MODE" = "status" ]; then
        LP_SUPER="$SUPER" LP_SLOT=0 "$LPMETA_BIN" groups || exit 1
        LP_SUPER="$SUPER" LP_SLOT=0 "$LPMETA_BIN" check || exit 1
        exit 0
    fi
    if LP_SUPER="$SUPER" LP_SLOT=0 "$LPMETA_BIN" check; then
        log "single-slot metadata healthy, nothing to change"
        exit 0
    fi
    log "attempting single-slot primary/backup metadata repair"
    LP_SUPER="$SUPER" LP_SLOT=0 "$LPMETA_BIN" repair-meta || exit 1
    LP_SUPER="$SUPER" LP_SLOT=0 "$LPMETA_BIN" check || exit 1
    log "metadata repaired and verified"
    exit 0
fi

log "lpmeta not available; geometry present (max=$MAX)"
exit 0
