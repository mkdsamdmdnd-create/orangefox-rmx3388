#!/system/bin/sh
# gsi_flash.sh - One-Tap GSI Flash for single-slot Realme 9 5G (RMX3388).
#
# Pure single-slot (slot-count: 0, zero fastbootd, zero A/B slot switching,
# zero payload_tool calls). Preserves vendor, odm, system_ext, and all Realme
# my_* logical partitions inside super during any resize.
#
# Subcommands:
#   gsi_flash.sh probe <file>
#     Exit 0 if <file> looks like a single GSI (.img/.img.xz/.img.gz/.7z), else 1.
#   gsi_flash.sh plan <file>
#     Dry-run preflight: prints image info, vendor check, super resize plan & warnings.
#   gsi_flash.sh [--status_fd=FD] flash <file> [disable_vbmeta] [wipe_data] [auto_reboot]
#     Executes super resize (no fastbootd), live dm remap, 8-worker flash_folder
#     batch / simg2img / dd flash, ext4 verification, single-slot vbmeta flags=3
#     patching, and userdata F2FS + metadata wipe strictly last.

set -u

PATH=/sbin:/system/bin:/system/xbin:/system/sbin:$PATH
export PATH

GSI_ROOT=${GSI_ROOT:-${FB_ROOT:-}}
LPMETA_BIN=${LPMETA_BIN:-/system/bin/lpmeta}
DMCTL_BIN=${DMCTL_BIN:-/system/bin/partdmctl}
DMREMOVE_BIN=${DMREMOVE_BIN:-/system/bin/dmremove}
VBMETA_BIN=${VBMETA_BIN:-/system/bin/vbmeta-flash.sh}
FF_BIN=${FF_BIN:-/system/bin/flash_folder}
SIMG2IMG_BIN=${SIMG2IMG_BIN:-/system/bin/simg2img}
SEVENZ_BIN=${SEVENZ_BIN:-/system/bin/7zz}
MAKEF2FS_BIN=${MAKEF2FS_BIN:-/system/bin/make_f2fs}
MKE2FS_BIN=${MKE2FS_BIN:-/system/bin/mke2fs}
BLKDISCARD_BIN=${BLKDISCARD_BIN:-/system/bin/blkdiscard}
UMOUNT_BIN=${UMOUNT_BIN:-}
SH_BIN=${SH_BIN:-$([ -x /system/bin/sh ] && echo /system/bin/sh || command -v sh 2>/dev/null || echo /bin/sh)}
GSI_REBOOT_BIN=${GSI_REBOOT_BIN:-reboot}
GSI_STATUS_FD=${GSI_STATUS_FD:-}
GSI_MIN_BYTES=${GSI_MIN_BYTES:-536870912}

WORK_DIR="/tmp/gsi_flash_$$"
EXTRACT_DIR=""
PIPE_BROKEN=0
STATUS_INITED=0
LAST_PCT=-1

cleanup() {
    if [ -n "${EXTRACT_DIR:-}" ] && [ -d "$EXTRACT_DIR" ]; then
        rm -rf "$EXTRACT_DIR" 2>/dev/null || true
    fi
    if [ -n "${WORK_DIR:-}" ] && [ -d "$WORK_DIR" ]; then
        rm -rf "$WORK_DIR" 2>/dev/null || true
    fi
}
trap cleanup EXIT INT TERM HUP

log() { printf '%s\n' "$*"; }
err() { printf 'ERROR: %s\n' "$*" >&2; }
to_lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }

emit_progress() {
    ep_pct=${1:-0}
    [ "$ep_pct" -lt 0 ] 2>/dev/null && ep_pct=0
    [ "$ep_pct" -gt 100 ] 2>/dev/null && ep_pct=100
    [ "$ep_pct" -le "$LAST_PCT" ] && return 0
    LAST_PCT=$ep_pct
    printf 'progress=%d\n' "$ep_pct"
    if [ -n "${GSI_STATUS_FD:-}" ] && [ "$PIPE_BROKEN" -eq 0 ]; then
        if [ "$STATUS_INITED" -eq 0 ]; then
            if ! eval "printf 'progress 1.0 0\n' >&$GSI_STATUS_FD" 2>/dev/null; then
                PIPE_BROKEN=1
                return 0
            fi
            STATUS_INITED=1
        fi
        if [ "$ep_pct" -ge 100 ]; then
            ep_frac="1.0000"
        else
            ep_frac=$(printf '0.%02d00' "$ep_pct")
        fi
        if ! eval "printf 'set_progress %s\n' \"\$ep_frac\" >&$GSI_STATUS_FD" 2>/dev/null; then
            PIPE_BROKEN=1
        fi
    fi
}

file_bytes() {
    fb_f=$1
    fb_sz=""
    if [ -b "$fb_f" ] && command -v blockdev >/dev/null 2>&1; then
        fb_sz=$(blockdev --getsize64 "$fb_f" 2>/dev/null || echo "")
    fi
    [ -z "$fb_sz" ] && fb_sz=$(stat -c %s "$fb_f" 2>/dev/null || echo "")
    [ -z "$fb_sz" ] && fb_sz=$(wc -c < "$fb_f" 2>/dev/null | tr -d '[:space:]' || echo "")
    printf '%s' "${fb_sz:-0}"
}

hex_at() {
    dd if="$1" bs=1 skip="$2" count="$3" 2>/dev/null | od -An -v -t x1 | tr -d ' \t\r\n'
}

u32_le_at() {
    uh=$(hex_at "$1" "$2" 4)
    [ "${#uh}" -eq 8 ] || { echo 0; return; }
    b0=$(printf '%s' "$uh" | cut -c1-2)
    b1=$(printf '%s' "$uh" | cut -c3-4)
    b2=$(printf '%s' "$uh" | cut -c5-6)
    b3=$(printf '%s' "$uh" | cut -c7-8)
    echo $(( 0x$b3 * 16777216 + 0x$b2 * 65536 + 0x$b1 * 256 + 0x$b0 ))
}

classify_path_kind() {
    cpk_p=${1:-}
    if [ -n "$GSI_ROOT" ]; then
        cpk_rp=${GSI_ROOT%/}
        case "$cpk_p" in
            "$cpk_rp") cpk_p="/" ;;
            "$cpk_rp"/*) cpk_p="${cpk_p#$cpk_rp}" ;;
        esac
    fi
    case "$cpk_p" in
        /sdcard|/sdcard/*|/data|/data/*|/storage/emulated/*) echo internal ;;
        /sdcard1|/sdcard1/*|/external_sd|/external_sd/*|/usb-otg|/usb-otg/*|/usb_otg|/usb_otg/*) echo external ;;
        *) echo other ;;
    esac
}

is_known_non_gsi_img_name() {
    kn_b=$(to_lower "${1##*/}")
    case "$kn_b" in
        super.img|super_*.img|boot.img|init_boot*.img|vendor_boot*.img|recovery.img|\
        vendor.img|odm.img|product.img|system_ext.img|my_*.img|\
        vbmeta.img|vbmeta_*.img|dtbo.img|odmdtbo.img|userdata.img|metadata.img|persist.img|\
        logo.img|preloader*.img|lk.img|lk2.img|tee*.img|scp*.img|spmfw*.img|\
        dpm*.img|mcupm*.img|sspm*.img|gz*.img|pi_img*.img|cam_vpu*.img|\
        md1img*.img|audio_dsp*.img|cache.img|misc.img|frp.img|nvram.img|nvdata.img|nvcfg.img|\
        protect1.img|protect2.img|proinfo.img|seccfg.img|efuse.img|ocdt.img|opporeserve*.img)
            return 0 ;;
    esac
    return 1
}

# Echoes: "ext4 <bytes>" or "sparse <uncompressed_bytes>" or returns 1.
inspect_img_header() {
    iih_f=$1
    [ -f "$iih_f" ] || return 1
    iih_sz=$(file_bytes "$iih_f")
    [ "${iih_sz:-0}" -ge 2048 ] || return 1
    iih_m0=$(hex_at "$iih_f" 0 4)
    case "$iih_m0" in
        414e4452|564e4452|41564230|d00dfeed|43724155) return 1 ;; # ANDROID!, VNDRBOOT, AVB0, DTB, CrAU
    esac
    if [ "$iih_m0" = "3aff26ed" ]; then
        iih_blk_sz=$(u32_le_at "$iih_f" 12)
        iih_total_blks=$(u32_le_at "$iih_f" 16)
        [ "$iih_blk_sz" -ge 512 ] && [ "$iih_total_blks" -gt 0 ] || return 1
        echo "sparse $(( iih_blk_sz * iih_total_blks ))"
        return 0
    fi
    iih_m1080=$(hex_at "$iih_f" 1080 2)
    if [ "$iih_m1080" = "53ef" ]; then
        iih_m4096=$(hex_at "$iih_f" 4096 4)
        # Reject super/liblp geometry misnamed as .img
        [ "$iih_m4096" = "67446c61" ] || [ "$iih_m4096" = "616c4467" ] && return 1
        iih_vol=$(dd if="$iih_f" bs=1 skip=1144 count=16 2>/dev/null | tr -d '\000' | tr '[:upper:]' '[:lower:]')
        iih_mnt=$(dd if="$iih_f" bs=1 skip=1160 count=64 2>/dev/null | tr -d '\000' | tr '[:upper:]' '[:lower:]')
        case "$iih_vol" in
            vendor*|product*|system_ext*|odm*|my_*|userdata|data|metadata|persist|cache) return 1 ;;
        esac
        case "$iih_mnt" in
            /vendor*|/product*|/system_ext*|/odm*|/my_*|/data*|/metadata*|/persist*|/cache*) return 1 ;;
        esac
        echo "ext4 $iih_sz"
        return 0
    fi
    return 1
}

archive_tool_avail() {
    [ -x "$SEVENZ_BIN" ] || command -v "$SEVENZ_BIN" >/dev/null 2>&1
}

# Outputs: "<mode> <uncompressed_bytes> <entry_name>"
# mode is one of: raw_ext4, raw_sparse, arc_7z, arc_xz, arc_gz
inspect_source() {
    is_src=$1
    [ -f "$is_src" ] || return 1
    is_lb=$(to_lower "$is_src")
    case "$is_lb" in
        *.img.xz|*.xz)
            if archive_tool_avail; then
                is_slt=$("$SEVENZ_BIN" l -slt "$is_src" 2>/dev/null || true)
                is_usz=$(printf '%s\n' "$is_slt" | awk -F ' = ' '/^Size = /{s=$2+0; exit} END{printf "%d", s+0}')
                [ "${is_usz:-0}" -le 0 ] && is_usz=$(( $(file_bytes "$is_src") * 3 ))
                echo "arc_xz $is_usz ${is_src##*/}"
                return 0
            fi
            return 1
            ;;
        *.img.gz|*.gz)
            is_usz=0
            if archive_tool_avail; then
                is_slt=$("$SEVENZ_BIN" l -slt "$is_src" 2>/dev/null || true)
                is_usz=$(printf '%s\n' "$is_slt" | awk -F ' = ' '/^Size = /{s=$2+0; exit} END{printf "%d", s+0}')
            elif command -v gzip >/dev/null 2>&1; then
                is_usz=$(gzip -l "$is_src" 2>/dev/null | awk 'NR==2{print $2+0}')
            fi
            [ "${is_usz:-0}" -le 0 ] && is_usz=$(( $(file_bytes "$is_src") * 3 ))
            echo "arc_gz $is_usz ${is_src##*/}"
            return 0
            ;;
        *.7z)
            archive_tool_avail || return 1
            is_slt=$("$SEVENZ_BIN" l -slt "$is_src" 2>/dev/null) || return 1
            mkdir -p "$WORK_DIR" 2>/dev/null || true
            is_parsed_f="$WORK_DIR/7z_parsed.$$"
            printf '%s\n' "$is_slt" | awk -F ' = ' '
                /^Path = / { p=$2; sz=0; dir=0 }
                /^Size = / { sz=$2+0 }
                /^Folder = \+/ { dir=1 }
                /^Attributes = .*D/ { dir=1 }
                /^$/ { if (p != "" && !dir) printf "%s\t%d\n", p, sz; p="" }
                END { if (p != "" && !dir) printf "%s\t%d\n", p, sz }
            ' > "$is_parsed_f"
            is_has_rom=0; is_nimg=0; is_img_entry=""; is_img_sz=0
            while IFS='	' read -r is_path is_sz; do
                [ -z "$is_path" ] && continue
                is_base=${is_path##*/}
                is_lbb=$(to_lower "$is_base")
                case "$is_lbb" in
                    payload.bin|flash_all*.sh|flashall*.sh|flash_all*.bat|flashall*.bat|*flash*.sh|*flash*.bat)
                        is_has_rom=1; break ;;
                    *.img)
                        if is_known_non_gsi_img_name "$is_base"; then
                            is_has_rom=1; break
                        fi
                        is_nimg=$((is_nimg + 1))
                        is_img_entry=$is_path
                        is_img_sz=$is_sz
                        ;;
                esac
            done < "$is_parsed_f"
            rm -f "$is_parsed_f" 2>/dev/null || true
            [ "$is_has_rom" -eq 0 ] && [ "$is_nimg" -eq 1 ] && [ "${is_img_sz:-0}" -gt 0 ] || return 1
            echo "arc_7z $is_img_sz $is_img_entry"
            return 0
            ;;
    esac
    is_info=$(inspect_img_header "$is_src") || return 1
    is_kind=${is_info%% *}
    is_bytes=${is_info#* }
    if [ "$is_kind" = "sparse" ]; then
        echo "raw_sparse $is_bytes ${is_src##*/}"
    else
        echo "raw_ext4 $is_bytes ${is_src##*/}"
    fi
    return 0
}

peek_compressed_magic_ok() {
    pcm_src=$1
    pcm_lb=$(to_lower "$pcm_src")
    pcm_tmp="/tmp/gsi_probe_hdr_$$.bin"
    rm -f "$pcm_tmp" 2>/dev/null || true
    if archive_tool_avail; then
        "$SEVENZ_BIN" e -y -so "$pcm_src" 2>/dev/null | dd of="$pcm_tmp" bs=4096 count=2 2>/dev/null || true
    else
        case "$pcm_lb" in
            *.gz)
                if command -v gzip >/dev/null 2>&1; then
                    gzip -dc "$pcm_src" 2>/dev/null | dd of="$pcm_tmp" bs=4096 count=2 2>/dev/null || true
                fi
                ;;
        esac
    fi
    if [ ! -s "$pcm_tmp" ]; then
        rm -f "$pcm_tmp" 2>/dev/null || true
        return 1
    fi
    pcm_ok=1
    pcm_m0=$(hex_at "$pcm_tmp" 0 4)
    pcm_m1080=$(hex_at "$pcm_tmp" 1080 2)
    if [ "$pcm_m0" = "3aff26ed" ] || [ "$pcm_m1080" = "53ef" ]; then
        pcm_ok=0
    fi
    rm -f "$pcm_tmp" 2>/dev/null || true
    return "$pcm_ok"
}

cmd_probe() {
    cp_src=${1:-}
    [ -f "$cp_src" ] || return 1
    cp_base=${cp_src##*/}
    cp_lb=$(to_lower "$cp_src")
    cp_base_lb=$(to_lower "$cp_base")
    case "$cp_lb" in
        *.tar.xz|*.tar.gz|*.tgz)
            return 1
            ;;
        *.img.xz|*.img.gz)
            cp_meta=$(inspect_source "$cp_src") || return 1
            cp_rest=${cp_meta#* }
            cp_sz=${cp_rest%% *}
            [ "${cp_sz:-0}" -ge "$GSI_MIN_BYTES" ] || return 1
            peek_compressed_magic_ok "$cp_src"
            return $?
            ;;
        *.7z)
            cp_meta=$(inspect_source "$cp_src") || return 1
            cp_rest=${cp_meta#* }
            cp_sz=${cp_rest%% *}
            [ "${cp_sz:-0}" -ge "$GSI_MIN_BYTES" ] || return 1
            return 0
            ;;
        *.img)
            is_known_non_gsi_img_name "$cp_base" && [ "$cp_base_lb" != "system.img" ] && return 1
            cp_meta=$(inspect_source "$cp_src") || return 1
            cp_rest=${cp_meta#* }
            cp_sz=${cp_rest%% *}
            [ "${cp_sz:-0}" -ge "$GSI_MIN_BYTES" ] || return 1
            if [ "$cp_base_lb" = "system.img" ]; then
                cp_dir=$(dirname "$cp_src")
                if [ -f "$cp_dir/boot.img" ] || [ -f "$cp_dir/super.img" ]; then
                    return 1
                fi
            fi
            return 0
            ;;
    esac
    return 1
}

resolve_dev() {
    rd_name=$1
    if [ -n "$GSI_ROOT" ]; then
        rd_rp=${GSI_ROOT%/}
        for rd_r in "$rd_rp/dev/block/by-name" "$rd_rp/dev/block/mapper" "$rd_rp/dev/block"; do
            [ -e "$rd_r/$rd_name" ] && { printf '%s' "$rd_r/$rd_name"; return 0; }
        done
    else
        for rd_r in /dev/block/by-name /dev/block/platform/bootdevice/by-name /dev/block/platform/11270000.ufshci/by-name /dev/block/mapper /dev/block; do
            [ -e "$rd_r/$rd_name" ] && { printf '%s' "$rd_r/$rd_name"; return 0; }
        done
    fi
    return 1
}

run_lpmeta() {
    if [ -n "$GSI_ROOT" ]; then
        rl_super=$(resolve_dev super) || rl_super=""
        LP_SUPER="$rl_super" LP_SLOT=0 "$SH_BIN" "$LPMETA_BIN" "$@"
    else
        LP_SLOT=0 "$SH_BIN" "$LPMETA_BIN" "$@"
    fi
}

lp_part_mib() {
    run_lpmeta size "$1" 2>/dev/null || echo ""
}

lp_largest_gap_mib() {
    llg_out=$(run_lpmeta free 2>/dev/null || true)
    printf '%s\n' "$llg_out" | awk '/^free:/ { g=$2; gsub(/[^0-9]/,"",g); if (g+0 > m) m=g+0 } END { printf "%d", m+0 }'
}

EXTRACT_WHERE=""

pick_extract_dir() {
    ped_src=$1
    ped_need_bytes=$2
    EXTRACT_DIR=""
    EXTRACT_WHERE=""
    if [ -n "$GSI_ROOT" ]; then
        ped_sd="${GSI_ROOT%/}/sdcard"
    else
        ped_sd="/sdcard"
    fi
    ped_need_kb=$(( (ped_need_bytes + 33554432 + 1023) / 1024 ))
    if [ -d "$ped_sd" ] && [ -w "$ped_sd" ]; then
        ped_mounted=1
        if [ -z "$GSI_ROOT" ] && ! grep -qE '[[:space:]]/(sdcard|data)([[:space:]]|$)' /proc/mounts 2>/dev/null; then
            ped_mounted=0
        fi
        if [ "$ped_mounted" -eq 1 ]; then
            ped_avail_kb=$(df -k "$ped_sd" 2>/dev/null | awk 'NR==2{print $4+0}')
            if [ "${ped_avail_kb:-0}" -ge "$ped_need_kb" ]; then
                EXTRACT_DIR="$ped_sd/.ofox_extract_gsi_$$"
                EXTRACT_WHERE="internal"
                return 0
            fi
        fi
    fi
    ped_sdir=$(dirname "$ped_src")
    if [ -d "$ped_sdir" ] && [ -w "$ped_sdir" ]; then
        ped_avail_kb=$(df -k "$ped_sdir" 2>/dev/null | awk 'NR==2{print $4+0}')
        if [ "${ped_avail_kb:-0}" -ge "$ped_need_kb" ]; then
            EXTRACT_DIR="$ped_sdir/.ofox_extract_gsi_$$"
            EXTRACT_WHERE="source_dir"
            return 0
        fi
    fi
    return 1
}

teardown_userdata_dm() {
    if [ -x "$DMCTL_BIN" ] || command -v "$DMCTL_BIN" >/dev/null 2>&1; then
        "$DMCTL_BIN" remove userdata >/dev/null 2>&1 || true
    fi
    if [ -x "$DMREMOVE_BIN" ] || command -v "$DMREMOVE_BIN" >/dev/null 2>&1; then
        "$DMREMOVE_BIN" userdata >/dev/null 2>&1 || true
    fi
}

unmount_system_paths() {
    for usp_mp in /system_root /system; do
        if [ -n "${UMOUNT_BIN:-}" ]; then
            "$UMOUNT_BIN" "$usp_mp" >/dev/null 2>&1 || true
        else
            umount "$usp_mp" >/dev/null 2>&1 || umount -l "$usp_mp" >/dev/null 2>&1 || true
        fi
    done
}

unmount_data_paths() {
    for udp_mp in /sdcard /data/media/0 /data/media /data /metadata; do
        if [ -n "${UMOUNT_BIN:-}" ]; then
            "$UMOUNT_BIN" "$udp_mp" >/dev/null 2>&1 || true
        else
            umount "$udp_mp" >/dev/null 2>&1 || umount -l "$udp_mp" >/dev/null 2>&1 || true
        fi
    done
}

raw_wipe_block() {
    rwb_dev=$1
    if [ -n "$BLKDISCARD_BIN" ] && [ -x "$BLKDISCARD_BIN" ]; then
        "$BLKDISCARD_BIN" "$rwb_dev" 2>/dev/null && return 0
    fi
    rwb_sz=$(file_bytes "$rwb_dev")
    if [ "${rwb_sz:-0}" -gt 0 ] && [ "$rwb_sz" -le 67108864 ]; then
        rwb_cnt=$((rwb_sz / 4096))
        rwb_rem=$((rwb_sz % 4096))
        [ "$rwb_cnt" -gt 0 ] && { dd if=/dev/zero of="$rwb_dev" bs=4096 count="$rwb_cnt" conv=notrunc 2>/dev/null || return 1; }
        [ "$rwb_rem" -gt 0 ] && { dd if=/dev/zero of="$rwb_dev" bs=1 seek=$((rwb_cnt * 4096)) count="$rwb_rem" conv=notrunc 2>/dev/null || return 1; }
        sync 2>/dev/null || true
        return 0
    fi
    dd if=/dev/zero of="$rwb_dev" bs=65536 count=256 conv=fsync 2>/dev/null || dd if=/dev/zero of="$rwb_dev" bs=65536 count=256 conv=notrunc 2>/dev/null
    sync 2>/dev/null || true
}

format_userdata_f2fs() {
    fuf_dev=$1
    if [ -x "$MAKEF2FS_BIN" ] || command -v "$MAKEF2FS_BIN" >/dev/null 2>&1; then
        if "$MAKEF2FS_BIN" -f -g android -O extra_attr,project_quota,inode_checksum,sb_checksum "$fuf_dev" 2>/dev/null; then
            return 0
        fi
        "$MAKEF2FS_BIN" -f -g android "$fuf_dev"
        return $?
    fi
    "$MKE2FS_BIN" -t ext4 -F "$fuf_dev"
}

check_vendor_and_plan() {
    cv_need_mib=$1
    cv_mode=$2

    cv_v_mib=$(lp_part_mib "vendor")
    if [ -z "$cv_v_mib" ] || [ "$cv_v_mib" -le 0 ] 2>/dev/null; then
        err "vendor does not exist or is empty in super (flash base ROM before GSI)"
        return 1
    fi

    cv_cur_mib=$(lp_part_mib "system")
    if [ -z "$cv_cur_mib" ]; then
        err "system not found in super"
        return 1
    fi

    log "Target: system (current ${cv_cur_mib} MiB, vendor=${cv_v_mib} MiB, single-slot)"
    log "Needed: ${cv_need_mib} MiB"

    if [ "$cv_cur_mib" -ge "$cv_need_mib" ]; then
        log "Super plan: system already fits (${cv_cur_mib} >= ${cv_need_mib} MiB)"
        return 0
    fi

    cv_add_mib=$((cv_need_mib - cv_cur_mib))
    cv_gap_mib=$(lp_largest_gap_mib)
    log "Super plan: grow system by +${cv_add_mib} MiB (largest gap=${cv_gap_mib} MiB)"

    # Only product (never vendor, odm, system_ext, or Realme my_*) may be reclaimed if needed.
    if [ "$cv_gap_mib" -lt "$cv_add_mib" ]; then
        cv_prod_mib=$(lp_part_mib "product")
        if [ "${cv_prod_mib:-0}" -gt 0 ] 2>/dev/null; then
            log "  - Delete product (${cv_prod_mib} MiB) to free space (vendor/odm/system_ext/my_* protected)"
            if [ "$cv_mode" = "exec" ]; then
                run_lpmeta delete "product" || return 1
                cv_gap_mib=$(lp_largest_gap_mib)
            else
                cv_gap_mib=$((cv_gap_mib + cv_prod_mib))
            fi
        fi
    fi

    if [ "$cv_gap_mib" -lt "$cv_add_mib" ]; then
        err "Insufficient free gap in super (${cv_gap_mib} MiB available, need +${cv_add_mib} MiB); vendor/odm/system_ext/my_* protected"
        return 1
    fi

    if [ "$cv_mode" = "exec" ]; then
        run_lpmeta grow "system" "$cv_need_mib" || return 1
        run_lpmeta check || return 1
    fi
    return 0
}

cmd_plan() {
    cp_src=${1:-}
    [ -f "$cp_src" ] || { err "file not found: $cp_src"; return 1; }
    cp_meta=$(inspect_source "$cp_src") || { err "not a valid raw ext4 / sparse / .img.xz / .img.gz / .7z GSI"; return 1; }
    cp_kind=${cp_meta%% *}
    cp_rest=${cp_meta#* }
    cp_bytes=${cp_rest%% *}
    cp_entry=${cp_rest#* }
    cp_mib=$(( (cp_bytes + 1048575) / 1048576 ))
    log "GSI Image: ${cp_src##*/} ($cp_kind, $((cp_bytes / 1048576)) MiB / $cp_bytes bytes)"
    [ "$cp_kind" = "arc_7z" ] && log "Archive Entry: $cp_entry"
    check_vendor_and_plan "$cp_mib" plan || return 1
    if [ "$(classify_path_kind "$cp_src")" = "internal" ]; then
        log "WARNING: GSI is on internal /sdcard — GSI will flash & verify FIRST, then Format Data runs strictly last"
    fi
    log "AVB vbmeta flags=3 + F2FS userdata + metadata wipe ready (single-slot, zero fastbootd)"
    return 0
}

WORK_IMG=""

extract_compressed_gsi() {
    ecg_src=$1; ecg_kind=$2; ecg_entry=$3; ecg_need=$4
    WORK_IMG=""
    pick_extract_dir "$ecg_src" "$ecg_need" || {
        err "not enough free space on /sdcard or source storage to extract GSI"
        return 1
    }
    ecg_where=$EXTRACT_WHERE
    mkdir -p "$EXTRACT_DIR" || { err "cannot create extract dir: $EXTRACT_DIR"; return 1; }
    log "Extracting compressed GSI to $EXTRACT_DIR ($ecg_where)..."
    ecg_out="$EXTRACT_DIR/gsi_extracted.img"
    case "$ecg_kind" in
        arc_7z)
            "$SEVENZ_BIN" x -y -mmt=8 -o"$EXTRACT_DIR" "$ecg_src" "$ecg_entry" >/dev/null 2>"$WORK_DIR/7z.err" || {
                err "7zz extraction failed for $ecg_src"
                cat "$WORK_DIR/7z.err" >&2 2>/dev/null || true
                return 1
            }
            if [ -f "$EXTRACT_DIR/$ecg_entry" ]; then
                ecg_out="$EXTRACT_DIR/$ecg_entry"
            else
                ecg_found=$(find "$EXTRACT_DIR" -type f -name '*.img' | head -n 1)
                [ -n "$ecg_found" ] && [ -f "$ecg_found" ] && ecg_out="$ecg_found"
            fi
            ;;
        arc_xz)
            "$SEVENZ_BIN" e -y -so "$ecg_src" > "$ecg_out" 2>"$WORK_DIR/7z.err" || {
                err "xz decompression failed for $ecg_src"
                cat "$WORK_DIR/7z.err" >&2 2>/dev/null || true
                return 1
            }
            ;;
        arc_gz)
            if archive_tool_avail; then
                "$SEVENZ_BIN" e -y -so "$ecg_src" > "$ecg_out" 2>"$WORK_DIR/7z.err" || {
                    err "gz decompression failed for $ecg_src"
                    return 1
                }
            else
                gzip -dc "$ecg_src" > "$ecg_out" || { err "gzip decompression failed"; return 1; }
            fi
            ;;
    esac
    [ -f "$ecg_out" ] || { err "extracted GSI image missing"; return 1; }
    WORK_IMG="$ecg_out"
}

write_gsi_image() {
    wgi_img=$1; wgi_dev=$2; wgi_bytes=$3
    if [ -x "$FF_BIN" ] || command -v "$FF_BIN" >/dev/null 2>&1; then
        wgi_mf="$WORK_DIR/gsi_batch.tsv"
        printf 'system\t-\t-\t%s\n' "$wgi_img" > "$wgi_mf"
        wgi_fifo="$WORK_DIR/ff.fifo"
        rm -f "$wgi_fifo" 2>/dev/null || true
        mkfifo "$wgi_fifo"
        if [ -n "$GSI_ROOT" ]; then
            "$FF_BIN" batch --root "$GSI_ROOT" "$wgi_mf" > "$wgi_fifo" 2>&1 &
        else
            "$FF_BIN" batch "$wgi_mf" > "$wgi_fifo" 2>&1 &
        fi
        wgi_pid=$!
        while IFS= read -r wgi_line; do
            case "$wgi_line" in
                progress=*)
                    wgi_rp=${wgi_line#progress=}
                    case "$wgi_rp" in
                        *[!0-9]*|"") ;;
                        *)
                            wgi_sc=$(( (wgi_rp * 85) / 100 ))
                            [ "$wgi_sc" -gt 85 ] && wgi_sc=85
                            [ "$wgi_sc" -lt 1 ] && wgi_sc=1
                            emit_progress "$wgi_sc"
                            ;;
                    esac
                    ;;
                *)
                    printf '%s\n' "$wgi_line"
                    ;;
            esac
        done < "$wgi_fifo"
        rm -f "$wgi_fifo"
        wait "$wgi_pid" || return 1
        emit_progress 85
        return 0
    fi

    wgi_m0=$(hex_at "$wgi_img" 0 4)
    if [ "$wgi_m0" = "3aff26ed" ]; then
        "$SIMG2IMG_BIN" "$wgi_img" "$wgi_dev" || return 1
        emit_progress 85
        return 0
    fi

    wgi_chunk_bytes=$((32 * 1048576))
    wgi_total_chunks=$(( (wgi_bytes + wgi_chunk_bytes - 1) / wgi_chunk_bytes ))
    wgi_i=0
    while [ "$wgi_i" -lt "$wgi_total_chunks" ]; do
        dd if="$wgi_img" of="$wgi_dev" bs=4194304 skip=$((wgi_i * 8)) seek=$((wgi_i * 8)) count=8 conv=notrunc 2>/dev/null || return 1
        wgi_i=$((wgi_i + 1))
        wgi_pct=$(( (wgi_i * 85) / wgi_total_chunks ))
        [ "$wgi_pct" -lt 1 ] && wgi_pct=1
        emit_progress "$wgi_pct"
    done
    sync 2>/dev/null || true
    return 0
}

cmd_flash() {
    cf_src=${1:-}
    [ -f "$cf_src" ] || { err "GSI file not found: $cf_src"; return 1; }
    cf_disable_vbmeta=${2:-1}
    cf_wipe_data=${3:-1}
    cf_auto_reboot=${4:-0}

    mkdir -p "$WORK_DIR" || return 1
    emit_progress 0

    cf_meta=$(inspect_source "$cf_src") || { err "unsupported or invalid GSI file: $cf_src"; return 1; }
    cf_kind=${cf_meta%% *}
    cf_rest=${cf_meta#* }
    cf_bytes=${cf_rest%% *}
    cf_entry=${cf_rest#* }

    cf_work_img="$cf_src"
    if [ "$cf_kind" = "arc_7z" ] || [ "$cf_kind" = "arc_xz" ] || [ "$cf_kind" = "arc_gz" ]; then
        extract_compressed_gsi "$cf_src" "$cf_kind" "$cf_entry" "$cf_bytes" || return 1
        cf_work_img="$WORK_IMG"
        cf_post=$(inspect_img_header "$cf_work_img") || {
            err "extracted file is neither raw ext4 nor Android sparse: $cf_work_img"
            return 1
        }
        cf_bytes=${cf_post#* }
    fi

    cf_need_mib=$(( (cf_bytes + 1048575) / 1048576 ))
    log "[1/5] Pre-flight & super resize for system (${cf_need_mib} MiB, single-slot)..."
    check_vendor_and_plan "$cf_need_mib" exec || return 1
    emit_progress 5

    unmount_system_paths

    # Live-remap system via partdmctl (no fastbootd)
    if [ -x "$DMCTL_BIN" ] || command -v "$DMCTL_BIN" >/dev/null 2>&1; then
        cf_dm_args=$(run_lpmeta dm-args "system" 2>/dev/null || true)
        if [ -n "$cf_dm_args" ]; then
            "$DMCTL_BIN" remove "system" >/dev/null 2>&1 || true
            if [ -x "$DMREMOVE_BIN" ] || command -v "$DMREMOVE_BIN" >/dev/null 2>&1; then
                "$DMREMOVE_BIN" "system" >/dev/null 2>&1 || true
            fi
            # shellcheck disable=SC2086
            "$DMCTL_BIN" map "system" rw $cf_dm_args || {
                err "partdmctl map system failed"
                return 1
            }
        fi
    fi

    cf_target_dev=$(resolve_dev "system") || {
        err "target mapper device missing for system"
        return 1
    }
    cf_dev_sz=$(file_bytes "$cf_target_dev")
    if [ "${cf_dev_sz:-0}" -lt "$cf_bytes" ]; then
        err "target $cf_target_dev ($cf_dev_sz bytes) is smaller than GSI ($cf_bytes bytes)"
        return 1
    fi

    log "[2/5] Flashing GSI to $cf_target_dev..."
    write_gsi_image "$cf_work_img" "$cf_target_dev" "$cf_bytes" || {
        err "failed writing GSI to $cf_target_dev"
        return 1
    }
    sync 2>/dev/null || true

    log "[3/5] Verifying written ext4 superblock on system..."
    cf_m1080=$(hex_at "$cf_target_dev" 1080 2)
    if [ "$cf_m1080" != "53ef" ]; then
        err "ext4 magic missing at offset 1080 on $cf_target_dev (got '$cf_m1080' != 53ef); aborting before wipe"
        return 1
    fi
    cf_gsi_ver="Android"
    cf_gsi_id=""
    if [ -z "$GSI_ROOT" ]; then
        mkdir -p "$WORK_DIR/syschk"
        if mount -o ro "$cf_target_dev" "$WORK_DIR/syschk" 2>/dev/null; then
            cf_gsi_ver=$(grep -m1 '^ro\.system\.build\.version\.release=' \
                "$WORK_DIR/syschk/system/build.prop" "$WORK_DIR/syschk/build.prop" 2>/dev/null | cut -d= -f2 || true)
            cf_gsi_id=$(grep -m1 '^ro\.build\.display\.id=' \
                "$WORK_DIR/syschk/system/build.prop" "$WORK_DIR/syschk/build.prop" 2>/dev/null | cut -d= -f2 || true)
            umount "$WORK_DIR/syschk" 2>/dev/null || umount -l "$WORK_DIR/syschk" 2>/dev/null || true
            [ -n "$cf_gsi_ver" ] || cf_gsi_ver="Android"
        fi
    fi
    log "  Verified ext4 on system (Android $cf_gsi_ver${cf_gsi_id:+ / $cf_gsi_id})"
    emit_progress 87

    if [ "$cf_disable_vbmeta" = "1" ]; then
        log "[4/5] Disabling AVB on single-slot vbmeta partitions (flags=3)..."
        if [ -x "$VBMETA_BIN" ] || command -v "$VBMETA_BIN" >/dev/null 2>&1; then
            mkdir -p "$WORK_DIR/vbm"
            for cf_vpart in vbmeta vbmeta_system vbmeta_vendor; do
                cf_vdev=$(resolve_dev "$cf_vpart") || continue
                dd if="$cf_vdev" of="$WORK_DIR/vbm/${cf_vpart}.img" bs=4096 count=16 2>/dev/null || continue
                VB_ROOT="${GSI_ROOT:-}" "$SH_BIN" "$VBMETA_BIN" "/$cf_vpart" "$WORK_DIR/vbm" "${cf_vpart}.img" || {
                    err "vbmeta-flash failed on $cf_vpart"
                    return 1
                }
            done
            VB_ROOT="${GSI_ROOT:-}" "$SH_BIN" "$VBMETA_BIN" status || true
        else
            log "  NOTE: $VBMETA_BIN not available; skipping vbmeta"
        fi
    else
        log "[4/5] AVB vbmeta patching skipped (unchecked)"
    fi
    emit_progress 92

    # Clean extraction temp folder before touching /data
    if [ -n "${EXTRACT_DIR:-}" ] && [ -d "$EXTRACT_DIR" ]; then
        rm -rf "$EXTRACT_DIR" 2>/dev/null || true
        EXTRACT_DIR=""
    fi

    if [ "$cf_wipe_data" = "1" ]; then
        log "[5/5] Formatting userdata (F2FS android+project_quota) & raw-erasing metadata..."
        cd / 2>/dev/null || true
        sync 2>/dev/null || true
        unmount_data_paths
        teardown_userdata_dm

        if cf_ud_dev=$(resolve_dev "userdata"); then
            raw_wipe_block "$cf_ud_dev" || { err "userdata discard/zero failed"; return 1; }
            format_userdata_f2fs "$cf_ud_dev" || { err "userdata F2FS format failed"; return 1; }
        else
            err "userdata block device not found"
            return 1
        fi
        if cf_md_dev=$(resolve_dev "metadata"); then
            raw_wipe_block "$cf_md_dev" || { err "metadata raw-erase failed"; return 1; }
        fi
    else
        log "[5/5] Format Data / metadata erase skipped (unchecked)"
    fi
    emit_progress 100

    sync 2>/dev/null || true
    log "DONE: GSI flashed to system (single-slot) | Android=${cf_gsi_ver} | AVB=${cf_disable_vbmeta} | Wipe=${cf_wipe_data}"

    if [ "$cf_auto_reboot" = "1" ]; then
        log "Rebooting to System..."
        "$GSI_REBOOT_BIN"
    fi
    return 0
}

while [ $# -gt 0 ]; do
    case "$1" in
        --status_fd=*) GSI_STATUS_FD=${1#--status_fd=}; shift ;;
        --status_fd) GSI_STATUS_FD=${2:-}; shift 2 ;;
        --root=*) GSI_ROOT=${1#--root=}; shift ;;
        --root) GSI_ROOT=${2:-}; shift 2 ;;
        *) break ;;
    esac
done

case "${1:-}" in
    probe) shift; cmd_probe "$@" ;;
    plan)  shift; cmd_plan "$@" ;;
    flash) shift; cmd_flash "$@" ;;
    --version|-V) echo "gsi_flash 1.2 (RMX3388)"; exit 0 ;;
    *)
        echo "Usage: gsi_flash.sh [--status_fd=N] probe|plan|flash <file> [args...]" >&2
        exit 1
        ;;
esac
