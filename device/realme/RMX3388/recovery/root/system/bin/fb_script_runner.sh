#!/system/bin/sh
# fb_script_runner.sh - Single-slot Smart Flash planner/executor for RMX3388.
#
# Usage:
#   fb_script_runner.sh plan <folder|.img|.rar|.7z|.sh|.bat>
#   fb_script_runner.sh exec <folder|.img|.rar|.7z|.sh|.bat>
#   fb_script_runner.sh --getvar <name>
#   fb_script_runner.sh --shim <fastboot args...>   (internal)
#
# Pure single-slot (slot-count: 0): no A/B set_active or _a/_b suffixing.
# Critical partitions (preloader*, lk, lk2, seccfg, nvram, nvdata, nvcfg,
# protect1, protect2, persist, proinfo, efuse, ocdt, opporeserve*) are blocked.
set -u

SELF=$0
case "$SELF" in
    /*) ;;
    *) SELF="$(cd "$(dirname "$SELF")" 2>/dev/null && pwd)/${SELF##*/}" ;;
esac

FF_BIN=${FF_BIN:-/system/bin/flash_folder}
LPMETA_BIN=${LPMETA_BIN:-/system/bin/lpmeta}
UNRAR_BIN=${UNRAR_BIN:-/system/bin/7zz}
MKE2FS_BIN=${MKE2FS_BIN:-/system/bin/mke2fs}
MAKEF2FS_BIN=${MAKEF2FS_BIN:-/system/bin/make_f2fs}
BLKDISCARD_BIN=${BLKDISCARD_BIN:-/system/bin/blkdiscard}
UMOUNT_BIN=${UMOUNT_BIN:-}
SH_BIN=${SH_BIN:-$([ -x /system/bin/sh ] && echo /system/bin/sh || command -v sh 2>/dev/null || echo /bin/sh)}
BASH_BIN=${BASH_BIN:-$([ -x /system/bin/bash ] && echo /system/bin/bash || command -v bash 2>/dev/null || echo "$SH_BIN")}
SHIM_BIN=${SHIM_BIN:-/system/bin/fb_shim}
FB_ROOT=${FB_ROOT:-}
FB_STATE_DIR=${FB_STATE_DIR:-}

RUN_MODE=plan
TARGET_PATH=""
GETVAR_VAR=""
RAW_SOURCE_KIND="other"
FF_THREADS=${FF_THREADS:-8}
WORK_DIR=""
SOURCE_TMP=""
EXTRACT_DIR=""
EXTRACT_REASON=""
QUEUE_FILE=""
SCRIPT_DIR=""
HAD_ERROR=0
BATCH_SEQ=0
BATCH_FILE=""
BATCH_HAS_USERDATA=0
BATCH_HAS_SUPER=0
AUTO_WIPE_USERDATA=0

cleanup() {
    if [ -n "${SOURCE_TMP:-}" ] && [ -d "$SOURCE_TMP" ]; then
        rm -rf "$SOURCE_TMP" 2>/dev/null || true
    fi
    if [ -n "${EXTRACT_DIR:-}" ] && [ -d "$EXTRACT_DIR" ]; then
        rm -rf "$EXTRACT_DIR" 2>/dev/null || true
    fi
    if [ -n "${WORK_DIR:-}" ] && [ -d "$WORK_DIR" ]; then
        rm -rf "$WORK_DIR" 2>/dev/null || true
    fi
}
trap cleanup EXIT INT TERM HUP

err() { printf 'ERROR: %s\n' "$*" >&2; }
note() { printf 'NOTE: %s\n' "$*"; }
to_lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }

strip_slot_suffix() {
    case "$1" in
        *_a) printf '%s' "${1%_a}" ;;
        *_b) printf '%s' "${1%_b}" ;;
        *) printf '%s' "$1" ;;
    esac
}

# ---------------- fastboot query helpers ----------------

fb_resolve_dev() {
    frd_part=$1
    frd_prefix=""
    [ -n "$FB_ROOT" ] && frd_prefix="${FB_ROOT%/}"
    frd_base=$(strip_slot_suffix "$frd_part")
    for frd_c in "$frd_part" "$frd_base"; do
        [ -n "$frd_c" ] || continue
        for frd_p in "$frd_prefix/dev/block/by-name/$frd_c" "$frd_prefix/dev/block/mapper/$frd_c"; do
            if [ -e "$frd_p" ]; then
                printf '%s' "$frd_p"
                return 0
            fi
        done
    done
    return 1
}

fb_getvar_value() {
    fgv_var=$1
    case "$fgv_var" in
        current-slot)
            printf ''
            ;;
        product)
            printf 'oppo6833'
            ;;
        slot-count)
            printf '0'
            ;;
        max-download-size)
            printf '0x8000000'
            ;;
        serialno)
            printf 'RMX3388'
            ;;
        unlocked)
            printf 'yes'
            ;;
        is-logical:*)
            fgv_p=$(strip_slot_suffix "${fgv_var#is-logical:}")
            if [ -x "$LPMETA_BIN" ] && LP_SLOT=0 "$LPMETA_BIN" size "$fgv_p" >/dev/null 2>&1; then
                printf 'yes'
            else
                printf 'no'
            fi
            ;;
        partition-size:*)
            fgv_p=${fgv_var#partition-size:}
            fgv_dev=""
            fgv_dev=$(fb_resolve_dev "$fgv_p") || fgv_dev=""
            if [ -n "$fgv_dev" ] && [ -e "$fgv_dev" ]; then
                fgv_sz=""
                fgv_sz=$(stat -c %s "$fgv_dev" 2>/dev/null || wc -c < "$fgv_dev" 2>/dev/null | tr -d ' ')
                if [ -n "$fgv_sz" ]; then printf '0x%x' "$fgv_sz"; fi
            fi
            ;;
        *)
            printf ''
            ;;
    esac
}

fb_print_getvar() {
    fpg_var=$1
    if [ "$fpg_var" = "all" ]; then
        for fpg_v in product slot-count max-download-size serialno unlocked; do
            printf '%s: %s\n' "$fpg_v" "$(fb_getvar_value "$fpg_v")"
        done
    else
        printf '%s: %s\n' "$fpg_var" "$(fb_getvar_value "$fpg_var")"
    fi
    printf 'Finished. Total time: 0.001s\n'
}

# ---------------- queue serialization (POSIX-safe single-quoting) ----------------

queue_record() {
    qr_q=$1
    shift
    qr_line=""
    for qr_a in "$@"; do
        qr_esc=$(printf '%s' "$qr_a" | sed "s/'/'\\\\''/g")
        qr_line="${qr_line} '${qr_esc}'"
    done
    printf '%s\n' "${qr_line# }" >> "$qr_q"
}

# ---------------- fastboot shim (capture mode) ----------------

do_shim() {
    if [ -n "${FB_QUEUE:-}" ]; then
        queue_record "$FB_QUEUE" "$@"
    fi

    ds_cmd=""
    ds_next=""
    while [ $# -gt 0 ]; do
        ds_a=$1; shift
        case "$ds_a" in
            --set-active=*|--slot=*) ;;
            --set-active|--slot|-s|-S|-c|--cmdline|--base|--os-version|--os-patch-level|--kernel-offset|--ramdisk-offset|--tags-offset|--dtb|--dtb-offset|--header-version|--page-size)
                [ $# -gt 0 ] && shift ;;
            -*) ;;
            *)
                ds_cmd=$ds_a
                ds_next=${1:-}
                break
                ;;
        esac
    done

    if [ "$ds_cmd" = "devices" ]; then
        printf 'RMX3388\tfastboot\n'
    elif [ "$ds_cmd" = "getvar" ]; then
        fb_print_getvar "$ds_next"
    fi
    exit 0
}

# ---------------- work directories ----------------

make_work_dir() {
    if [ -n "$FB_STATE_DIR" ]; then
        WORK_DIR=$FB_STATE_DIR
        mkdir -p "$WORK_DIR" || { err "cannot create work dir: $WORK_DIR"; exit 1; }
    else
        WORK_DIR="/tmp/fb_smart_$$"
        rm -rf "$WORK_DIR" 2>/dev/null || true
        mkdir -p "$WORK_DIR" || { err "cannot create work dir: $WORK_DIR"; exit 1; }
    fi
    BATCH_FILE="$WORK_DIR/current_batch.tsv"
    : > "$BATCH_FILE"
}

fb_dir_is_mounted() {
    fdim_d=$1
    if [ -n "$FB_ROOT" ]; then
        [ -d "$fdim_d" ]
        return $?
    fi
    [ -d "$fdim_d" ] || return 1
    fdim_rp=$(cd "$fdim_d" 2>/dev/null && pwd -P) || fdim_rp=$fdim_d
    case "$fdim_rp" in
        /data|/data/*) grep -qE '[[:space:]]/data[[:space:]]' /proc/mounts 2>/dev/null ;;
        /sdcard|/sdcard/*) grep -qE '[[:space:]]/(sdcard|data)[[:space:]]' /proc/mounts 2>/dev/null ;;
        *) return 0 ;;
    esac
}

prepare_extract_dir() {
    ped_archive=$1; ped_need=$2
    ped_adir=$(cd "$(dirname "$ped_archive")" 2>/dev/null && pwd) || ped_adir=$(dirname "$ped_archive")
    if [ -n "$FB_ROOT" ]; then
        ped_cands="${FB_ROOT%/}/sdcard ${FB_ROOT%/}/data/media/0"
    else
        ped_cands="/sdcard /data/media/0"
    fi
    ped_chosen=""; ped_reason=""
    ped_sd_unavail=0; ped_sd_nospace=0
    for ped_cand in $ped_cands; do
        if ! fb_dir_is_mounted "$ped_cand"; then
            ped_sd_unavail=1
            continue
        fi
        if ! mkdir -p "$ped_cand/.ofox_probe_$$" 2>/dev/null; then
            ped_sd_unavail=1
            continue
        fi
        rmdir "$ped_cand/.ofox_probe_$$" 2>/dev/null || true
        if "$FF_BIN" space "$ped_cand" "$ped_need" > "$WORK_DIR/space.out" 2>&1; then
            ped_chosen=$ped_cand
            ped_reason="fast internal storage"
            break
        else
            ped_sd_nospace=1
        fi
    done
    if [ -z "$ped_chosen" ]; then
        if ! "$FF_BIN" space "$ped_adir" "$ped_need" > "$WORK_DIR/space.out" 2>&1; then
            sed 's/^/  /' "$WORK_DIR/space.out" >&2 2>/dev/null || cat "$WORK_DIR/space.out" >&2
            err "not enough free space to extract $ped_archive (need $ped_need bytes)"
            return 1
        fi
        ped_chosen=$ped_adir
        if [ "$ped_sd_nospace" = 1 ]; then
            ped_reason="fallback: insufficient space on /sdcard"
        else
            ped_reason="fallback: /sdcard unmounted or not writable"
        fi
    fi
    SOURCE_TMP="${ped_chosen%/}/.ofox_extract_$$"
    EXTRACT_DIR=$SOURCE_TMP
    EXTRACT_REASON=$ped_reason
    rm -rf "$SOURCE_TMP" 2>/dev/null || true
    if ! mkdir -p "$SOURCE_TMP" 2>/dev/null; then
        err "cannot create extraction directory: $SOURCE_TMP"
        return 1
    fi
    return 0
}

# ---------------- archive helpers ----------------

rar_parse_list() {
    awk '
        /^----------/ { in_files = 1; path = ""; size = 0; is_dir = 0; next }
        !in_files { next }
        /^Path = / {
            if (path != "" && !is_dir) print path "\t" size
            path = substr($0, 8)
            gsub(/\\/, "/", path)
            sub(/\/+$/, "", path)
            size = 0
            is_dir = 0
            next
        }
        /^Size = / { if (path != "") size = substr($0, 8) + 0; next }
        /^Folder = \+/ { if (path != "") is_dir = 1; next }
        /^Attributes = [^ \t]*D/ { if (path != "") is_dir = 1; next }
        END { if (path != "" && !is_dir) print path "\t" size }
    ' "$1" > "$2"
}

archive_kind_label() {
    case "$(to_lower "$1")" in
        *.7z) printf '7Z' ;;
        *) printf 'RAR' ;;
    esac
}

rar_first_basename_match() {
    rfb_list=$1; rfb_pattern=$2
    while IFS='	' read -r rfb_path rfb_size; do
        [ -z "$rfb_path" ] && continue
        rfb_base=$(to_lower "${rfb_path##*/}")
        # shellcheck disable=SC2254
        case "$rfb_base" in
            $rfb_pattern)
                printf '%s' "$rfb_path"
                return 0
                ;;
        esac
    done < "$rfb_list"
    return 1
}

rar_find_script() {
    rfs_list=$1; rfs_found=""
    rfs_found=$(rar_first_basename_match "$rfs_list" "flash_all.sh") || \
    rfs_found=$(rar_first_basename_match "$rfs_list" "flashall.sh") || \
    rfs_found=$(rar_first_basename_match "$rfs_list" "*flash*.sh") || \
    rfs_found=$(rar_first_basename_match "$rfs_list" "flash_all.bat") || \
    rfs_found=$(rar_first_basename_match "$rfs_list" "flashall.bat") || \
    rfs_found=$(rar_first_basename_match "$rfs_list" "*flash*.bat") || rfs_found=""
    printf '%s' "$rfs_found"
}

rar_find_payload() {
    rfp_v=$(rar_first_basename_match "$1" "payload.bin") || rfp_v=""
    printf '%s' "$rfp_v"
}

rar_make_placeholders() {
    rmp_list=$1; rmp_root=$2
    while IFS='	' read -r rmp_path rmp_size; do
        [ -z "$rmp_path" ] && continue
        rmp_target="$rmp_root/$rmp_path"
        mkdir -p "$(dirname "$rmp_target")" 2>/dev/null || true
        [ -e "$rmp_target" ] || : > "$rmp_target" 2>/dev/null || true
    done < "$rmp_list"
}

check_space_for_rar() {
    csfr_archive=$1; csfr_need=$2
    csfr_tdir=${EXTRACT_DIR:-}
    [ -z "$csfr_tdir" ] && csfr_tdir=$(dirname "$csfr_archive") || csfr_tdir=$(dirname "$csfr_tdir")
    if ! "$FF_BIN" space "$csfr_tdir" "$csfr_need" > "$WORK_DIR/space.out" 2>&1; then
        sed 's/^/  /' "$WORK_DIR/space.out" >&2 2>/dev/null || cat "$WORK_DIR/space.out" >&2
        err "not enough free space on $csfr_tdir to extract $csfr_archive (need $csfr_need bytes)"
        return 1
    fi
    return 0
}

# ---------------- capture: shell scripts and bat files ----------------

capture_bat() {
    cb_bat=$1; cb_queue=$2
    cb_sdir=$(cd "$(dirname "$cb_bat")" 2>/dev/null && pwd) || cb_sdir=$(dirname "$cb_bat")
    cb_dp="${cb_sdir%/}/"
    tr -d '\r' < "$cb_bat" | awk -v dp="$cb_dp" '
    function ltrim(s) { sub(/^[ \t]+/, "", s); return s }
    function trim(s)  { sub(/^[ \t]+/, "", s); sub(/[ \t]+$/, "", s); return s }
    function sq(s,    r) { r = s; gsub(/\047/, "\047\\\047\047", r); return "\047" r "\047" }
    function replace_dp0(s,    lo, idx, pre, post) {
        while (1) {
            lo = tolower(s)
            idx = index(lo, "%~dp0")
            if (idx == 0) break
            pre = substr(s, 1, idx - 1)
            post = substr(s, idx + 5)
            s = pre dp post
        }
        return s
    }
    function tokenize(s, arr,    n, i, len, c, q, cur) {
        delete arr
        n = 0; q = ""; cur = ""; len = length(s)
        for (i = 1; i <= len; i++) {
            c = substr(s, i, 1)
            if (q != "") {
                if (c == q) q = ""
                else cur = cur c
            } else if (c == "\"" || c == "\047") {
                q = c
            } else if (c == " " || c == "\t") {
                if (cur != "") { arr[++n] = cur; cur = "" }
            } else {
                cur = cur c
            }
        }
        if (cur != "") arr[++n] = cur
        return n
    }
    {
        line = ltrim($0)
        lo = tolower(line)
        if (line == "" || lo ~ /^(@?echo([. \t]|$)|rem([ \t]|$)|::|pause([ \t]|$)|set[ \t]+|title[ \t]+|cls([ \t]|$))/) next
        line = replace_dp0(line)
        gsub(/\\/, "/", line)
        gsub(/\|\|/, "\001", line)
        gsub(/&&/, "\001", line)
        nseg = split(line, segs, "\001")
        for (si = 1; si <= nseg; si++) {
            seg = trim(segs[si])
            while (substr(seg, 1, 1) == "@") seg = substr(seg, 2)
            if (tolower(substr(seg, 1, 5)) == "call ") seg = ltrim(substr(seg, 6))
            if (seg == "") continue
            ntok = tokenize(seg, toks)
            found = 0
            for (ti = 1; ti <= ntok; ti++) {
                t = toks[ti]
                sub(/^.*\//, "", t)
                tl = tolower(t)
                if (tl == "fastboot" || tl == "fastboot.exe") { found = ti; break }
            }
            if (found == 0) continue
            out = ""
            for (ti = found + 1; ti <= ntok; ti++) {
                t = toks[ti]
                if (t == ">" || t == "1>" || t == "2>" || t == ">>" || t == "1>>" || t == "2>>" || t == "&>") {
                    ti++; continue
                }
                if (t ~ /^%/ || t ~ /^\^/ || t ~ /^(1|2)?>/) continue
                out = (out == "" ? sq(t) : out " " sq(t))
            }
            if (out != "") print out
        }
    }' > "$cb_queue"
}

capture_script() {
    cs_script=$1; cs_kind=$2
    QUEUE_FILE="$WORK_DIR/queue.txt"
    : > "$QUEUE_FILE"
    if [ "$cs_kind" = "bat" ]; then
        capture_bat "$cs_script" "$QUEUE_FILE"
        return 0
    fi
    cs_shimdir="$WORK_DIR/shim"
    mkdir -p "$cs_shimdir"
    if [ -n "$SHIM_BIN" ] && [ -f "$SHIM_BIN" ]; then
        { printf '#!%s\n' "$SH_BIN"; tail -n +2 "$SHIM_BIN"; } > "$cs_shimdir/fastboot"
    else
        printf '#!%s\nexec "%s" --shim "$@"\n' "$SH_BIN" "$SELF" > "$cs_shimdir/fastboot"
    fi
    chmod 755 "$cs_shimdir/fastboot" 2>/dev/null || true
    cs_runscript="$WORK_DIR/run_script.sh"
    tr -d '\r' < "$cs_script" > "$cs_runscript" 2>/dev/null || cp "$cs_script" "$cs_runscript"
    cs_yesfile="$WORK_DIR/yes.txt"
    : > "$cs_yesfile"
    cs_i=0
    while [ "$cs_i" -lt 200 ]; do
        printf 'y\n' >> "$cs_yesfile"
        cs_i=$((cs_i + 1))
    done
    cs_sdir=$(cd "$(dirname "$cs_script")" 2>/dev/null && pwd) || cs_sdir=$(dirname "$cs_script")
    SCRIPT_DIR=$cs_sdir
    export FB_QUEUE="$QUEUE_FILE"
    export FB_RUNNER="$SELF"
    export FB_SH="$SH_BIN"
    export FB_ROOT
    export FB_STATE_DIR="${FB_STATE_DIR:-$WORK_DIR}"
    export FF_BIN LPMETA_BIN UNRAR_BIN MKE2FS_BIN MAKEF2FS_BIN BLKDISCARD_BIN
    cs_rc=0
    (
        cd "$cs_sdir" || exit 1
        PATH="$cs_shimdir:$PATH" "$BASH_BIN" "$cs_runscript" < "$cs_yesfile" \
            > "$WORK_DIR/script.log" 2>&1
    ) || cs_rc=$?
    unset FB_QUEUE FB_RUNNER FB_SH FB_STATE_DIR
    if [ "$cs_rc" -ne 0 ]; then
        note "script exited with status $cs_rc (continuing with captured commands)"
        if [ "$RUN_MODE" = "exec" ] && [ ! -s "$QUEUE_FILE" ]; then
            HAD_ERROR=1
        fi
    fi
    return 0
}

# ---------------- execution helpers ----------------

fb_format_userdata_android() {
    fua_dev=$1
    if [ -x "$MAKEF2FS_BIN" ]; then
        if "$MAKEF2FS_BIN" -f -g android -O extra_attr,project_quota,inode_checksum,sb_checksum "$fua_dev" 2>/dev/null; then
            return 0
        fi
        "$MAKEF2FS_BIN" -f -g android "$fua_dev"
        return $?
    fi
    "$MKE2FS_BIN" -t ext4 -F "$fua_dev"
}

fb_format_dev() {
    case "${2:-ext4}" in
        f2fs) fb_format_userdata_android "$1" ;;
        *)    "$MKE2FS_BIN" -t "${2:-ext4}" -F "$1" ;;
    esac
}

fb_raw_wipe_block() {
    frw_dev=$1
    if [ -n "$BLKDISCARD_BIN" ] && [ -x "$BLKDISCARD_BIN" ]; then
        "$BLKDISCARD_BIN" "$frw_dev" 2>/dev/null && return 0
    fi
    frw_sz=0
    if [ -b "$frw_dev" ] && command -v blockdev >/dev/null 2>&1; then
        frw_sz=$(blockdev --getsize64 "$frw_dev" 2>/dev/null || echo 0)
    elif [ -f "$frw_dev" ]; then
        frw_sz=$(wc -c < "$frw_dev" 2>/dev/null || echo 0)
    fi
    if [ "${frw_sz:-0}" -gt 0 ] && [ "$frw_sz" -le 67108864 ]; then
        frw_cnt=$((frw_sz / 4096))
        if [ "$frw_cnt" -gt 0 ]; then
            dd if=/dev/zero of="$frw_dev" bs=4096 count="$frw_cnt" conv=notrunc 2>/dev/null || return 1
        fi
        frw_rem=$((frw_sz - frw_cnt * 4096))
        if [ "$frw_rem" -gt 0 ]; then
            dd if=/dev/zero of="$frw_dev" bs=1 seek=$((frw_cnt * 4096)) count="$frw_rem" conv=notrunc 2>/dev/null || return 1
        fi
        return 0
    fi
    dd if=/dev/zero of="$frw_dev" bs=65536 count=256 conv=notrunc 2>/dev/null
}

fb_erase_other() {
    fb_umount_part "${2:-}" "$1"
    fb_raw_wipe_block "$1"
}

fb_lpmeta_run() {
    LP_SLOT=0 "$LPMETA_BIN" "$@"
}

fb_is_protected() {
    fip_part=$(strip_slot_suffix "$(to_lower "$1")")
    case "$fip_part" in
        preloader|preloader2|preloader_*|lk|lk2|seccfg|nvram|nvdata|nvcfg|\
        protect1|protect2|persist|proinfo|efuse|ocdt|opporeserve*)
            return 0 ;;
    esac
    return 1
}

fb_classify_path() {
    fcp_p=${1:-}
    [ -z "$fcp_p" ] && { printf 'other'; return 0; }
    if [ -n "$FB_ROOT" ]; then
        fcp_rp=${FB_ROOT%/}
        case "$fcp_p" in
            "$fcp_rp") fcp_p="/" ;;
            "$fcp_rp"/*) fcp_p="${fcp_p#$fcp_rp}" ;;
        esac
    fi
    case "$fcp_p" in
        /sdcard|/sdcard/*|/data|/data/*|/storage/emulated/*)
            printf 'internal'; return 0 ;;
        /sdcard1|/sdcard1/*|/external_sd|/external_sd/*|/usb-otg|/usb-otg/*|/usb_otg|/usb_otg/*)
            printf 'external'; return 0 ;;
    esac
    printf 'other'
}

fb_source_storage_kind() {
    fss_any_ext=0
    for fss_p in "$TARGET_PATH" "$EXTRACT_DIR" "$SOURCE_TMP" "$SCRIPT_DIR"; do
        [ -z "$fss_p" ] && continue
        fss_k=$(fb_classify_path "$fss_p")
        if [ "$fss_k" = "internal" ]; then
            printf 'internal'
            return 0
        fi
        [ "$fss_k" = "external" ] && fss_any_ext=1
    done
    if [ "$fss_any_ext" = 1 ]; then
        printf 'external'
    else
        printf 'other'
    fi
}

fb_umount_part() {
    fup_base=$(strip_slot_suffix "$(to_lower "$1")")
    fup_dev=${2:-}
    fup_mp=""
    case "$fup_base" in
        userdata) fup_mp="/data" ;;
        *) [ -n "$fup_base" ] && fup_mp="/$fup_base" ;;
    esac
    if [ -n "${UMOUNT_BIN:-}" ]; then
        [ -n "$fup_mp" ] && { "$UMOUNT_BIN" "$fup_mp" >/dev/null 2>&1 || true; }
        return 0
    fi
    if [ -n "$fup_mp" ] && grep -qE "[[:space:]]${fup_mp}[[:space:]]" /proc/mounts 2>/dev/null; then
        umount "$fup_mp" >/dev/null 2>&1 || umount -l "$fup_mp" >/dev/null 2>&1 || true
    fi
    if [ -n "$fup_dev" ]; then
        umount "$fup_dev" >/dev/null 2>&1 || umount -l "$fup_dev" >/dev/null 2>&1 || true
    fi
}

fb_teardown_userdata_dm() {
    [ -n "$FB_ROOT" ] && return 0
    if [ -x /system/bin/partdmctl ]; then
        /system/bin/partdmctl remove userdata >/dev/null 2>&1 || true
    fi
    if [ -x /system/bin/dmremove ]; then
        /system/bin/dmremove userdata >/dev/null 2>&1 || true
    fi
}

fb_umount_data() {
    fb_umount_part "userdata" "${1:-}"
    fb_teardown_userdata_dm
}

fb_verify_super() {
    fvs_lbin=""
    for fvs_cand in "$LPMETA_BIN" /system/bin/lpmeta /sbin/lpmeta; do
        [ -n "$fvs_cand" ] && [ -x "$fvs_cand" ] && { fvs_lbin=$fvs_cand; break; }
    done
    [ -z "$fvs_lbin" ] && fvs_lbin=$(command -v lpmeta 2>/dev/null || true)
    [ -n "$fvs_lbin" ] || return 0
    fvs_super_arg=""
    if [ -n "$FB_ROOT" ]; then
        fvs_super_arg=$(fb_resolve_dev "super" 2>/dev/null || true)
    fi
    if [ -n "$fvs_super_arg" ]; then
        fvs_info=$(LP_SUPER="$fvs_super_arg" LP_SLOT=0 "$fvs_lbin" info 2>/dev/null || true)
    else
        fvs_info=$(LP_SLOT=0 "$fvs_lbin" info 2>/dev/null || true)
    fi
    [ -z "$fvs_info" ] && return 0
    fvs_summary=$(printf '%s\n' "$fvs_info" | awk '/^GROUP/{exit} /^PARTITION/{in_p=1; next} in_p && $2 ~ /^[0-9]+MiB$/ && $3 ~ /^[0-9]+$/ { ext=$3+0; sz=$2; gsub(/[^0-9]/,"",sz); if (ext>0 && sz+0>0) { c++; m+=sz } } END { printf "%d %d", c+0, m+0 }')
    fvs_c=${fvs_summary% *}; fvs_m=${fvs_summary#* }
    printf 'SUPER check (single-slot): %s partitions (%s MiB)\n' "$fvs_c" "$fvs_m"
    if [ "$fvs_c" -eq 0 ]; then
        printf 'WARNING: single-slot super has 0 populated logical partitions!\n'
    fi
}

flush_batch() {
    if [ ! -s "$BATCH_FILE" ]; then
        BATCH_HAS_USERDATA=0
        BATCH_HAS_SUPER=0
        return 0
    fi
    if [ "$RUN_MODE" != "exec" ]; then
        : > "$BATCH_FILE"
        BATCH_HAS_USERDATA=0
        BATCH_HAS_SUPER=0
        return 0
    fi
    if [ "$BATCH_HAS_USERDATA" = 1 ] && [ "$(fb_source_storage_kind)" = "external" ]; then
        fb_umount_data
    fi
    BATCH_SEQ=$((BATCH_SEQ + 1))
    fb_mf="$WORK_DIR/batch_${BATCH_SEQ}.tsv"
    cp -f "$BATCH_FILE" "$fb_mf"
    : > "$BATCH_FILE"
    if [ -n "$FB_ROOT" ]; then
        "$FF_BIN" batch --root "$FB_ROOT" "$fb_mf"
        fb_rc=$?
    else
        "$FF_BIN" batch "$fb_mf"
        fb_rc=$?
    fi
    if [ "$fb_rc" -ne 0 ]; then
        err "batch flash failed"
        HAD_ERROR=1
    elif [ "$BATCH_HAS_SUPER" = 1 ]; then
        fb_verify_super
    fi
    BATCH_HAS_USERDATA=0
    BATCH_HAS_SUPER=0
}

run_ff_command() {
    rfc_which=$1; rfc_input=$2
    if [ "$rfc_which" = "plan" ]; then
        if [ -n "$FB_ROOT" ]; then
            "$FF_BIN" scan --root "$FB_ROOT" "$rfc_input"
        else
            "$FF_BIN" scan "$rfc_input"
        fi
        return $?
    fi
    rfc_rc=0
    if [ -n "$FB_ROOT" ]; then
        "$FF_BIN" flash --root "$FB_ROOT" "$rfc_input" || rfc_rc=$?
    else
        "$FF_BIN" flash "$rfc_input" || rfc_rc=$?
    fi
    if [ "$rfc_rc" -eq 0 ]; then
        if [ -f "$rfc_input/super.img" ] || [ -f "$(dirname "$rfc_input")/super.img" ]; then
            fb_verify_super
        fi
    fi
    return "$rfc_rc"
}

run_folder_mode() {
    printf 'MODE Folder IMG batch\n'
    printf 'TARGET single-slot\n'
    if run_ff_command "$RUN_MODE" "$1"; then
        return 0
    fi
    [ "$RUN_MODE" = "exec" ] && HAD_ERROR=1
    return 1
}

# ---------------- command translation ----------------

fb_record_userdata_deferral() {
    if [ "$RAW_SOURCE_KIND" = "internal" ]; then
        printf 'DEFERRED: userdata wipe/flash (working files are on /sdcard — run Wipe -> Format Data after flashing)\n'
        return 0
    fi
    AUTO_WIPE_USERDATA=1
    printf 'DEFERRED (post-flash auto-format queued): userdata F2FS (android+project_quota) & metadata raw-erase after /sdcard temp cleanup\n'
}

fb_post_flash_userdata_cleanup() {
    if [ "$RUN_MODE" != "exec" ] || [ "$AUTO_WIPE_USERDATA" != 1 ]; then
        return 0
    fi
    if [ -n "${SOURCE_TMP:-}" ] && [ -d "$SOURCE_TMP" ]; then
        rm -rf "$SOURCE_TMP" 2>/dev/null || true
    fi
    SOURCE_TMP=""
    if [ -n "${EXTRACT_DIR:-}" ] && [ -d "$EXTRACT_DIR" ]; then
        rm -rf "$EXTRACT_DIR" 2>/dev/null || true
    fi
    EXTRACT_DIR=""

    if [ "$HAD_ERROR" != 0 ]; then
        printf 'DEFERRED: userdata wipe/flash (skipped because earlier flash step reported an error)\n'
        return 0
    fi
    if [ "$RAW_SOURCE_KIND" = "internal" ]; then
        printf 'DEFERRED: userdata wipe/flash (working files are on /sdcard — run Wipe -> Format Data after flashing)\n'
        return 0
    fi

    cd / 2>/dev/null || true
    sync 2>/dev/null || true
    for pfuc_mp in /sdcard /data/media/0 /data/media /data /metadata; do
        if [ -n "${UMOUNT_BIN:-}" ]; then
            "$UMOUNT_BIN" "$pfuc_mp" >/dev/null 2>&1 || true
        else
            umount "$pfuc_mp" >/dev/null 2>&1 || umount -l "$pfuc_mp" >/dev/null 2>&1 || true
        fi
    done

    pfuc_mounts="/proc/mounts"
    [ -n "$FB_ROOT" ] && pfuc_mounts="${FB_ROOT%/}/proc/mounts"
    if [ -r "$pfuc_mounts" ] && grep -qE '[[:space:]]/(data|metadata)([[:space:]]|$)' "$pfuc_mounts" 2>/dev/null; then
        printf 'DEFERRED: userdata wipe/flash (/data or /metadata still mounted — run Wipe -> Format Data after flashing)\n'
        return 0
    fi

    if pfuc_ud_dev=$(fb_resolve_dev "userdata"); then
        fb_teardown_userdata_dm
        fb_raw_wipe_block "$pfuc_ud_dev" || { err "discard/zero userdata failed"; HAD_ERROR=1; return 1; }
        fb_format_userdata_android "$pfuc_ud_dev" || { err "format userdata failed"; HAD_ERROR=1; return 1; }
    else
        printf 'SKIPPED auto-format userdata (no matching partition)\n'
    fi
    if pfuc_md_dev=$(fb_resolve_dev "metadata"); then
        fb_raw_wipe_block "$pfuc_md_dev" || { err "raw-erase metadata failed"; HAD_ERROR=1; return 1; }
    fi
    cd / 2>/dev/null || true
    sync 2>/dev/null || true
    printf 'DONE: userdata formatted (F2FS android+project_quota) & metadata raw-erased — ready to reboot without PC\n'
}

handle_flash() {
    hf_part=${1:-}; hf_file=${2:-}
    if [ -z "$hf_part" ] || [ -z "$hf_file" ]; then
        printf 'SKIPPED flash (missing partition or file argument)\n'
        return 0
    fi
    if fb_is_protected "$hf_part"; then
        hf_base=$(strip_slot_suffix "$(to_lower "$hf_part")")
        printf 'SKIPPED flash %s (protected partition: %s)\n' "$hf_part" "$hf_base"
        return 0
    fi
    hf_base=$(strip_slot_suffix "$(to_lower "$hf_part")")
    if [ "$hf_base" = "userdata" ]; then
        printf 'WARNING: userdata will be wiped\n'
        if [ "$(fb_source_storage_kind)" = "internal" ]; then
            fb_record_userdata_deferral
            return 0
        fi
    fi
    if [ -n "$SCRIPT_DIR" ]; then
        case "$hf_file" in
            /*) ;;
            *) hf_file="${SCRIPT_DIR%/}/$hf_file" ;;
        esac
    fi
    hf_flagstr=""
    [ "$OPT_DV" = 1 ] && hf_flagstr="${hf_flagstr}disable-verity,"
    [ "$OPT_DISABLE" = 1 ] && hf_flagstr="${hf_flagstr}disable-verification,"
    case "$hf_base" in
        vbmeta*) hf_flagstr="${hf_flagstr}patch-vbmeta," ;;
    esac
    hf_flagstr=${hf_flagstr%,}
    [ -z "$hf_flagstr" ] && hf_flagstr="-"

    printf 'FLASH %s flags=%s file=%s\n' "$hf_base" "$hf_flagstr" "$hf_file"
    if [ "$RUN_MODE" = "exec" ]; then
        [ "$hf_base" = "userdata" ] && BATCH_HAS_USERDATA=1
        [ "$hf_base" = "super" ] && BATCH_HAS_SUPER=1
        printf '%s\t-\t%s\t%s\n' "$hf_base" "$hf_flagstr" "$hf_file" >> "$BATCH_FILE"
    fi
}

handle_erase() {
    flush_batch
    he_part=${1:-}
    if [ -z "$he_part" ]; then
        printf 'SKIPPED erase (missing partition)\n'
        return 0
    fi
    if fb_is_protected "$he_part"; then
        he_base=$(strip_slot_suffix "$(to_lower "$he_part")")
        printf 'SKIPPED erase %s (protected partition: %s)\n' "$he_part" "$he_base"
        return 0
    fi
    he_base=$(strip_slot_suffix "$(to_lower "$he_part")")
    if [ "$he_base" = "metadata" ]; then
        printf 'WARNING: metadata will be wiped (raw erase)\n'
        printf 'ERASE %s\n' "$he_base"
        if [ "$RUN_MODE" = "exec" ]; then
            if he_dev=$(fb_resolve_dev "$he_base"); then
                if ! fb_erase_other "$he_dev" "$he_base"; then
                    err "erase metadata failed"; HAD_ERROR=1
                fi
            else
                printf 'SKIPPED erase %s (no matching partition)\n' "$he_base"
            fi
        fi
        return 0
    fi
    if [ "$he_base" = "userdata" ]; then
        printf 'WARNING: userdata will be wiped (clean data format)\n'
        if [ "$(fb_source_storage_kind)" = "internal" ]; then
            fb_record_userdata_deferral
            return 0
        fi
        printf 'ERASE %s\n' "$he_base"
        if [ "$RUN_MODE" = "exec" ]; then
            [ "$(fb_source_storage_kind)" = "external" ] && fb_umount_data
            if he_dev=$(fb_resolve_dev "$he_base"); then
                if ! fb_erase_other "$he_dev" "$he_base"; then
                    err "erase userdata failed"; HAD_ERROR=1
                fi
            else
                printf 'SKIPPED erase %s (no matching partition)\n' "$he_base"
            fi
        fi
        return 0
    fi
    printf 'ERASE %s\n' "$he_base"
    if [ "$RUN_MODE" = "exec" ]; then
        if he_dev=$(fb_resolve_dev "$he_base"); then
            if ! fb_erase_other "$he_dev" "$he_base"; then
                err "erase $he_base failed"; HAD_ERROR=1
            fi
        else
            printf 'SKIPPED erase %s (no matching partition)\n' "$he_base"
        fi
    fi
}

handle_format() {
    flush_batch
    hf_fs=$1; hf_part=${2:-}
    if [ -z "$hf_part" ]; then
        printf 'SKIPPED format (missing partition)\n'
        return 0
    fi
    if fb_is_protected "$hf_part"; then
        hf_base=$(strip_slot_suffix "$(to_lower "$hf_part")")
        printf 'SKIPPED format %s (protected partition: %s)\n' "$hf_part" "$hf_base"
        return 0
    fi
    hf_base=$(strip_slot_suffix "$(to_lower "$hf_part")")
    if [ "$hf_base" = "userdata" ]; then
        printf 'WARNING: userdata will be wiped (clean data format)\n'
        if [ "$(fb_source_storage_kind)" = "internal" ]; then
            fb_record_userdata_deferral
            return 0
        fi
    fi
    if [ "$hf_base" = "metadata" ]; then
        printf 'WARNING: metadata will be wiped (mke2fs -t ext4)\n'
    fi
    printf 'FORMAT %s fs=%s\n' "$hf_base" "$hf_fs"
    if [ "$RUN_MODE" = "exec" ]; then
        [ "$hf_base" = "userdata" ] && [ "$(fb_source_storage_kind)" = "external" ] && fb_umount_data
        if hf_dev=$(fb_resolve_dev "$hf_base"); then
            fb_umount_part "$hf_base" "$hf_dev"
            if ! fb_format_dev "$hf_dev" "$hf_fs"; then
                err "format $hf_base failed"; HAD_ERROR=1
            fi
        else
            printf 'SKIPPED format %s (no matching partition)\n' "$hf_base"
        fi
    fi
}

handle_wipe() {
    flush_batch
    hw_src_kind=$(fb_source_storage_kind)
    printf 'WARNING: userdata will be wiped (clean data format)\n'
    printf 'WARNING: metadata will be wiped (raw erase)\n'
    if [ "$hw_src_kind" = "internal" ]; then
        fb_record_userdata_deferral
    else
        printf 'ERASE userdata\n'
    fi
    printf 'ERASE metadata\n'
    if [ "$RUN_MODE" = "exec" ]; then
        if hw_dev=$(fb_resolve_dev "metadata"); then
            fb_erase_other "$hw_dev" "metadata" || { err "erase metadata failed"; HAD_ERROR=1; }
        else
            printf 'SKIPPED erase metadata (no matching partition)\n'
        fi
        if [ "$hw_src_kind" != "internal" ]; then
            if hw_dev=$(fb_resolve_dev "userdata"); then
                fb_erase_other "$hw_dev" "userdata" || { err "erase userdata failed"; HAD_ERROR=1; }
            else
                printf 'SKIPPED erase userdata (no matching partition)\n'
            fi
        fi
    fi
}

bytes_to_mib() {
    btm_s=${1:-0}
    btm_bytes=0
    case "$btm_s" in
        0[xX]*|*[!0-9]*)
            case "$btm_s" in
                0[xX][0-9a-fA-F]*) btm_bytes=$((btm_s)) ;;
                *) btm_bytes=0 ;;
            esac
            ;;
        "") btm_bytes=0 ;;
        *) btm_bytes=$((btm_s)) ;;
    esac
    btm_mib=$(( (btm_bytes + 1048575) / 1048576 ))
    [ "$btm_mib" -lt 1 ] && btm_mib=1
    printf '%s' "$btm_mib"
}

handle_logical() {
    flush_batch
    hl_cmd=$1; hl_part=${2:-}; hl_sizearg=${3:-}
    if [ -z "$hl_part" ]; then
        printf 'SKIPPED %s (missing partition)\n' "$hl_cmd"
        return 0
    fi
    if fb_is_protected "$hl_part"; then
        hl_base=$(strip_slot_suffix "$(to_lower "$hl_part")")
        printf 'SKIPPED %s %s (protected partition: %s)\n' "$hl_cmd" "$hl_part" "$hl_base"
        return 0
    fi
    hl_base=$(strip_slot_suffix "$(to_lower "$hl_part")")
    case "$hl_cmd" in
        create-logical-partition)
            hl_mib=$(bytes_to_mib "$hl_sizearg")
            printf 'LPMETA grow %s %s (create-logical-partition)\n' "$hl_base" "$hl_mib"
            if [ "$RUN_MODE" = "exec" ]; then
                if ! fb_lpmeta_run grow "$hl_base" "$hl_mib"; then
                    err "lpmeta grow $hl_base failed"; HAD_ERROR=1
                fi
            fi
            ;;
        delete-logical-partition)
            printf 'LPMETA delete %s (delete-logical-partition)\n' "$hl_base"
            if [ "$RUN_MODE" = "exec" ]; then
                if ! fb_lpmeta_run delete "$hl_base"; then
                    err "lpmeta delete $hl_base failed"; HAD_ERROR=1
                fi
            fi
            ;;
        resize-logical-partition)
            hl_mib=$(bytes_to_mib "$hl_sizearg")
            printf 'LPMETA resize %s %s MiB (resize-logical-partition)\n' "$hl_base" "$hl_mib"
            if [ "$RUN_MODE" = "exec" ]; then
                hl_cur=$(fb_lpmeta_run size "$hl_base" 2>/dev/null | tr -dc '0-9' | head -c 12)
                hl_op=grow
                if [ -n "$hl_cur" ] && [ "$hl_mib" -le "$hl_cur" ]; then hl_op=shrink; fi
                if ! fb_lpmeta_run "$hl_op" "$hl_base" "$hl_mib"; then
                    err "lpmeta $hl_op $hl_base failed"; HAD_ERROR=1
                fi
            fi
            ;;
        *)
            printf 'SKIPPED (unsupported: %s)\n' "$hl_cmd"
            ;;
    esac
}

handle_flashall() {
    flush_batch
    hfa_dir=${1:-${SCRIPT_DIR:-$PWD}}
    printf 'BATCH flash_folder flash %s (single-slot)\n' "$hfa_dir"
    if [ "$RUN_MODE" = "exec" ]; then
        if ! run_ff_command exec "$hfa_dir"; then
            HAD_ERROR=1
        fi
    fi
}

handle_invocation() {
    OPT_DV=0
    OPT_DISABLE=0
    OPT_W=0
    OPT_SKIP_REBOOT=0
    hi_setactive=""
    hi_pos_file="$WORK_DIR/pos_args.$$"
    : > "$hi_pos_file"
    hi_npos=0
    hi_cmd=""; hi_p1=""; hi_p2=""; hi_p3=""

    while [ $# -gt 0 ]; do
        hi_a=$1; shift
        case "$hi_a" in
            --set-active=*) hi_setactive=${hi_a#*=} ;;
            --set-active) hi_setactive=${1:-}; [ $# -gt 0 ] && shift ;;
            --slot=*) ;;
            --slot) [ $# -gt 0 ] && shift ;;
            --disable-verity) OPT_DV=1 ;;
            --disable-verification) OPT_DISABLE=1 ;;
            --skip-reboot) OPT_SKIP_REBOOT=1 ;;
            -w) OPT_W=1 ;;
            -s|-S|-c|--cmdline|--base|--os-version|--os-patch-level|--kernel-offset|--ramdisk-offset|--tags-offset|--dtb|--dtb-offset|--header-version|--page-size)
                [ $# -gt 0 ] && shift ;;
            -*) ;;
            *)
                hi_npos=$((hi_npos + 1))
                case "$hi_npos" in
                    1) hi_cmd=$hi_a ;;
                    2) hi_p1=$hi_a ;;
                    3) hi_p2=$hi_a ;;
                    4) hi_p3=$hi_a ;;
                esac
                ;;
        esac
    done
    rm -f "$hi_pos_file" 2>/dev/null || true

    if [ -n "$hi_setactive" ]; then
        flush_batch
        printf 'SKIPPED set-active %s (single-slot device, slot-count=0)\n' "$hi_setactive"
    fi

    if [ "$OPT_W" = 1 ]; then
        handle_wipe
        [ -z "$hi_cmd" ] && return 0
    fi
    [ -z "$hi_cmd" ] && return 0

    case "$hi_cmd" in
        devices|getvar)
            return 0
            ;;
        set_active)
            flush_batch
            printf 'SKIPPED set-active %s (single-slot device, slot-count=0)\n' "$hi_p1"
            ;;
        flash)
            handle_flash "$hi_p1" "$hi_p2"
            ;;
        flash:raw)
            if [ -n "$hi_p3" ]; then
                printf 'SKIPPED flash:raw %s (raw kernel+ramdisk assembly unsupported; pass packed .img)\n' "$hi_p1"
            else
                handle_flash "$hi_p1" "$hi_p2"
            fi
            ;;
        erase)
            handle_erase "$hi_p1"
            ;;
        format|format:*)
            hi_fs=ext4
            case "$hi_cmd" in
                format:*) hi_fs=${hi_cmd#format:} ;;
            esac
            handle_format "$hi_fs" "$hi_p1"
            ;;
        create-logical-partition|delete-logical-partition|resize-logical-partition)
            handle_logical "$hi_cmd" "$hi_p1" "$hi_p2"
            ;;
        update)
            flush_batch
            printf 'SKIPPED update %s (A/B payload update unsupported on single-slot RMX3388)\n' "$hi_p1"
            ;;
        flashall)
            handle_flashall "$SCRIPT_DIR"
            ;;
        reboot|reboot-bootloader|reboot-recovery|reboot-fastboot|reboot-fastbootd)
            flush_batch
            printf 'DEFERRED: reboot (use OrangeFox Reboot menu)\n'
            ;;
        blank|oem|flashing|stage|fetch|parse|snapshot-update|gsi)
            hi_prot=""
            for hi_t in "$hi_p1" "$hi_p2"; do
                if [ -n "$hi_t" ] && fb_is_protected "$hi_t"; then
                    hi_prot=$(strip_slot_suffix "$(to_lower "$hi_t")")
                fi
            done
            if [ -n "$hi_prot" ]; then
                printf 'SKIPPED (protected partition: %s; unsupported: %s)\n' "$hi_prot" "$hi_cmd"
            else
                printf 'SKIPPED (unsupported: %s)\n' "$hi_cmd"
            fi
            ;;
        *)
            if [ -n "$hi_p1" ] && fb_is_protected "$hi_p1"; then
                hi_b=$(strip_slot_suffix "$(to_lower "$hi_p1")")
                printf 'SKIPPED (protected partition: %s; unsupported: %s)\n' "$hi_b" "$hi_cmd"
            else
                printf 'SKIPPED (unsupported: %s)\n' "$hi_cmd"
            fi
            ;;
    esac
}

process_queue() {
    : > "$BATCH_FILE"
    BATCH_SEQ=0
    [ -f "$QUEUE_FILE" ] || return 0
    while IFS= read -r pq_line; do
        [ -z "$pq_line" ] && continue
        eval "set -- $pq_line"
        [ $# -gt 0 ] && handle_invocation "$@"
    done < "$QUEUE_FILE"
    flush_batch
    return 0
}

# ---------------- source modes ----------------

dir_find_script() {
    dfs_dir=$1
    dfs_sh_cand=""; dfs_bat_cand=""
    for dfs_f in "$dfs_dir"/*; do
        [ -f "$dfs_f" ] || continue
        dfs_lb=$(to_lower "${dfs_f##*/}")
        case "$dfs_lb" in
            flash_all.sh|flashall.sh) printf '%s' "$dfs_f"; return 0 ;;
            flash_all.bat|flashall.bat) [ -z "$dfs_bat_cand" ] && dfs_bat_cand=$dfs_f ;;
            *flash*.sh) [ -z "$dfs_sh_cand" ] && dfs_sh_cand=$dfs_f ;;
            *flash*.bat) [ -z "$dfs_bat_cand" ] && dfs_bat_cand=$dfs_f ;;
        esac
    done
    if [ -n "$dfs_sh_cand" ]; then
        printf '%s' "$dfs_sh_cand"; return 0
    fi
    if [ -n "$dfs_bat_cand" ]; then
        printf '%s' "$dfs_bat_cand"; return 0
    fi
    return 1
}

run_script_source() {
    rss_script=$1; rss_label=$2
    SCRIPT_DIR=$(cd "$(dirname "$rss_script")" 2>/dev/null && pwd) || SCRIPT_DIR=$(dirname "$rss_script")
    printf 'MODE %s\n' "$rss_label"
    printf 'TARGET single-slot\n'
    rss_kind=sh
    case "$(to_lower "$rss_script")" in
        *.bat) rss_kind=bat ;;
    esac
    capture_script "$rss_script" "$rss_kind"
    process_queue
    fb_post_flash_userdata_cleanup
    return 0
}

run_rar_script() {
    rrs_rar=$1; rrs_entry=$2; rrs_list=$3; rrs_total=$4
    rrs_base=${rrs_entry##*/}
    rrs_kind_lbl=$(archive_kind_label "$rrs_rar")
    printf 'MODE %s + %s\n' "$rrs_kind_lbl" "$rrs_base"
    printf 'TARGET single-slot\n'
    rrs_kind=sh
    case "$(to_lower "$rrs_base")" in
        *.bat) rrs_kind=bat ;;
    esac
    rrs_extracted="$SOURCE_TMP/$rrs_entry"
    if [ "$RUN_MODE" = "plan" ]; then
        printf 'Extraction target: %s (%s)\n' "$SOURCE_TMP" "$EXTRACT_REASON"
        rar_make_placeholders "$rrs_list" "$SOURCE_TMP"
        mkdir -p "$(dirname "$rrs_extracted")" 2>/dev/null || true
        if ! "$UNRAR_BIN" e -so "-mmt=$FF_THREADS" "$rrs_rar" "$rrs_entry" > "$rrs_extracted" 2>"$WORK_DIR/unrar_err.txt"; then
            if ! "$UNRAR_BIN" x -y "-mmt=$FF_THREADS" -o"$SOURCE_TMP" "$rrs_rar" "$rrs_entry" >/dev/null 2>>"$WORK_DIR/unrar_err.txt"; then
                err "cannot read $rrs_entry from archive"
                sed 's/^/  /' "$WORK_DIR/unrar_err.txt" >&2 2>/dev/null || true
                return 1
            fi
        fi
    else
        rrs_need=$((rrs_total + rrs_total / 100 + 16777216))
        check_space_for_rar "$rrs_rar" "$rrs_need" || return 1
        printf 'Extracting archive to %s (%s)\n' "$SOURCE_TMP" "$EXTRACT_REASON"
        if ! "$UNRAR_BIN" x -y "-mmt=$FF_THREADS" -o"$SOURCE_TMP" "$rrs_rar" > "$WORK_DIR/unrar.log" 2>&1; then
            err "malformed or truncated archive ($rrs_rar): extraction failed"
            tail -n 20 "$WORK_DIR/unrar.log" >&2 2>/dev/null || true
            rm -rf "$SOURCE_TMP" 2>/dev/null || true
            return 1
        fi
        if [ ! -f "$rrs_extracted" ] && [ -f "$SOURCE_TMP/$rrs_base" ]; then
            rrs_extracted="$SOURCE_TMP/$rrs_base"
        fi
        if [ ! -f "$rrs_extracted" ]; then
            err "script $rrs_entry not found after extraction"
            return 1
        fi
    fi
    capture_script "$rrs_extracted" "$rrs_kind"
    process_queue
    fb_post_flash_userdata_cleanup
    return 0
}

run_rar_images() {
    rri_rar=$1; rri_list=$2; rri_total=$3
    rri_kind_lbl=$(archive_kind_label "$rri_rar")
    printf 'MODE %s + images\n' "$rri_kind_lbl"
    printf 'TARGET single-slot\n'
    if [ "$RUN_MODE" = "plan" ]; then
        printf 'Extraction target: %s (%s)\n' "$SOURCE_TMP" "$EXTRACT_REASON"
        while IFS='	' read -r rri_path rri_size; do
            [ -z "$rri_path" ] && continue
            rri_base=${rri_path##*/}
            case "$(to_lower "$rri_base")" in
                *.img) ;;
                *) continue ;;
            esac
            rri_part=$(strip_slot_suffix "$(to_lower "${rri_base%.*}")")
            if [ "$rri_part" = "userdata" ] || [ "$rri_part" = "metadata" ]; then
                printf 'SKIPPED %s (protected partition (userdata/metadata))\n' "$rri_base"
                continue
            fi
            if fb_is_protected "$rri_part"; then
                printf 'SKIPPED %s (protected partition: %s)\n' "$rri_base" "$rri_part"
                continue
            fi
            printf 'FLASH %s flags=- file=%s\n' "$rri_part" "$rri_path"
        done < "$rri_list"
        return 0
    fi
    rri_need=$((rri_total + rri_total / 100 + 16777216))
    check_space_for_rar "$rri_rar" "$rri_need" || return 1
    printf 'Extracting archive to %s (%s)\n' "$SOURCE_TMP" "$EXTRACT_REASON"
    if ! "$UNRAR_BIN" x -y "-mmt=$FF_THREADS" -o"$SOURCE_TMP" "$rri_rar" > "$WORK_DIR/unrar.log" 2>&1; then
        err "archive extraction failed ($rri_rar)"
        tail -n 20 "$WORK_DIR/unrar.log" >&2 2>/dev/null || true
        rm -rf "$SOURCE_TMP" 2>/dev/null || true
        return 1
    fi
    rri_imgdir="$SOURCE_TMP"
    [ -d "$SOURCE_TMP/images" ] && rri_imgdir="$SOURCE_TMP/images"
    rri_first=$(find "$rri_imgdir" -type f -name '*.img' | head -n 1)
    if [ -z "$rri_first" ]; then
        err "no .img files found in archive"
        return 1
    fi
    rri_imgdir=$(dirname "$rri_first")
    if ! run_ff_command exec "$rri_imgdir"; then
        HAD_ERROR=1
    fi
    return 0
}

run_rar() {
    rr_rar=$1
    if [ ! -x "$UNRAR_BIN" ] && ! command -v "$UNRAR_BIN" >/dev/null 2>&1; then
        err "archive extractor not found: $UNRAR_BIN"
        return 1
    fi
    rr_slt="$WORK_DIR/rar_slt.txt"
    rr_list="$WORK_DIR/rar_list.tsv"
    if ! "$UNRAR_BIN" l -slt "$rr_rar" > "$rr_slt" 2>"$WORK_DIR/rar_err.txt"; then
        err "malformed or truncated RAR archive ($rr_rar): cannot list contents"
        sed 's/^/  /' "$WORK_DIR/rar_err.txt" >&2 2>/dev/null || true
        return 1
    fi
    rar_parse_list "$rr_slt" "$rr_list"
    if [ ! -s "$rr_list" ]; then
        err "archive has no files: $rr_rar"
        return 1
    fi
    rr_total=$(awk -F '\t' '{ s += $2 } END { printf "%d", s }' "$rr_list")
    [ -z "$rr_total" ] && rr_total=0
    rr_script=$(rar_find_script "$rr_list") || rr_script=""
    rr_payload=$(rar_find_payload "$rr_list") || rr_payload=""
    if [ -z "$rr_script" ] && [ -n "$rr_payload" ]; then
        err "A/B payload.bin OTA archives are not supported on single-slot RMX3388"
        return 1
    fi
    rr_need=$((rr_total + rr_total / 100 + 16777216))
    prepare_extract_dir "$rr_rar" "$rr_need" || return 1
    if [ -n "$rr_script" ]; then
        run_rar_script "$rr_rar" "$rr_script" "$rr_list" "$rr_total"
    else
        run_rar_images "$rr_rar" "$rr_list" "$rr_total"
    fi
}

run_target() {
    rt_input=$TARGET_PATH
    if [ -d "$rt_input" ]; then
        if rt_script=$(dir_find_script "$rt_input"); then
            run_script_source "$rt_script" "Direct ${rt_script##*/}"
        else
            run_folder_mode "$rt_input"
        fi
        return $?
    fi
    if [ ! -f "$rt_input" ]; then
        err "no such file or folder: $rt_input"
        return 1
    fi
    rt_base=${rt_input##*/}
    case "$(to_lower "$rt_base")" in
        *.rar|*.7z)
            run_rar "$rt_input"
            ;;
        *.sh|*.bat)
            run_script_source "$rt_input" "Direct $rt_base"
            ;;
        *.img)
            rt_dir=$(dirname "$rt_input")
            if rt_script=$(dir_find_script "$rt_dir"); then
                run_script_source "$rt_script" "Direct ${rt_script##*/}"
            else
                run_folder_mode "$rt_input"
            fi
            ;;
        *)
            err "unsupported file type: $rt_input"
            return 1
            ;;
    esac
}

main() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --shim)
                shift
                do_shim "$@"
                exit 0
                ;;
            --getvar)
                shift
                fb_print_getvar "${1:-}"
                exit 0
                ;;
            --root) FB_ROOT=${2:-}; shift 2 ;;
            --flash-folder) FF_BIN=${2:-}; shift 2 ;;
            --lpmeta) LPMETA_BIN=${2:-}; shift 2 ;;
            --unrar) UNRAR_BIN=${2:-}; shift 2 ;;
            --mke2fs) MKE2FS_BIN=${2:-}; shift 2 ;;
            --make-f2fs) MAKEF2FS_BIN=${2:-}; shift 2 ;;
            --umount) UMOUNT_BIN=${2:-}; shift 2 ;;
            --sh|--bash) SH_BIN=${2:-}; BASH_BIN=${2:-}; shift 2 ;;
            --shim-bin) SHIM_BIN=${2:-}; shift 2 ;;
            plan|exec)
                RUN_MODE=$1
                shift
                TARGET_PATH=${1:-}
                [ $# -gt 0 ] && shift
                ;;
            *)
                err "unknown argument: $1"
                exit 2
                ;;
        esac
    done

    if [ -z "$TARGET_PATH" ] || [ ! -e "$TARGET_PATH" ]; then
        err "no such file or folder: ${TARGET_PATH:-<empty>}"
        exit 1
    fi
    make_work_dir
    RAW_SOURCE_KIND=$(fb_classify_path "$TARGET_PATH")
    run_target
    m_rc=$?
    if [ "$RUN_MODE" = "exec" ] && [ "$HAD_ERROR" != 0 ]; then
        exit 1
    fi
    exit "$m_rc"
}

main "$@"
