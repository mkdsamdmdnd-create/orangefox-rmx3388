#!/usr/bin/env python3
"""Repack a CI-built OrangeFox fox_12.1 recovery.img for Realme 9 5G (RMX3388).

Overlays local device/realme/RMX3388/recovery/root updates onto a CI-built
OrangeFox boot/recovery v2 image, updates boot header ID + ramdisk-files lists
(if present), strips any stale AVB footer, verifies size <= 134,217,728 bytes,
and writes the output image to the Windows flashing drop-folder.
"""
import argparse
import gzip
import hashlib
import os
import posixpath
import struct
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, ".."))
sys.path.insert(0, SCRIPT_DIR)

from unpack_boot import _align, cpio_list, read_header  # noqa: E402

MAX_RECOVERY_BYTES = 134_217_728  # 128 MiB exact GPT partition size
DEFAULT_OUT = "/mnt/c/Users/awank/orangefox-rmx3388-out/orangefox-rmx3388.img"
DEFAULT_OVERLAY = os.path.join(REPO_ROOT, "device", "realme", "RMX3388", "recovery", "root")
DEFAULT_FSTAB = os.path.join(REPO_ROOT, "device", "realme", "RMX3388", "recovery.fstab")


def _parse_cpio_entries(raw):
    """Parse newc CPIO entries into an ordered list of metadata dicts."""
    entries = []
    i = 0
    while i + 110 <= len(raw):
        magic = raw[i:i + 6]
        if magic not in (b"070701", b"070702"):
            raise SystemExit(f"Unsupported CPIO entry magic at {i}: {magic!r}")
        fields = [int(raw[i + off:i + off + 8], 16) for off in range(6, 110, 8)]
        ino, mode, uid, gid, nlink, mtime, filesize, devmajor, devminor, rdevmajor, rdevminor, namesize, check = fields
        name = raw[i + 110:i + 110 + namesize - 1].decode("utf-8", errors="surrogateescape")
        data_off = i + 110 + namesize
        data_off += (4 - data_off % 4) % 4
        data = raw[data_off:data_off + filesize]
        nxt = data_off + filesize
        nxt += (4 - nxt % 4) % 4
        i = nxt
        if name == "TRAILER!!!":
            break
        entries.append(dict(
            ino=ino,
            mode=mode,
            uid=uid,
            gid=gid,
            nlink=nlink,
            mtime=mtime,
            devmajor=devmajor,
            devminor=devminor,
            rdevmajor=rdevmajor,
            rdevminor=rdevminor,
            name=name,
            data=data,
        ))
    return entries


def _pack_cpio_entry(name, data, mode, uid=0, gid=0, nlink=1, ino=1, mtime=0,
                     devmajor=0, devminor=0, rdevmajor=0, rdevminor=0):
    name_b = name.encode("utf-8", errors="surrogateescape") + b"\x00"
    hdr = (
        f"070701"
        f"{ino:08x}{mode:08x}{uid:08x}{gid:08x}"
        f"{nlink:08x}{mtime:08x}{len(data):08x}"
        f"{devmajor:08x}{devminor:08x}{rdevmajor:08x}{rdevminor:08x}"
        f"{len(name_b):08x}{0:08x}"
    ).encode("ascii")
    out = bytearray(hdr)
    out.extend(name_b)
    out.extend(b"\x00" * ((4 - len(out) % 4) % 4))
    out.extend(data)
    out.extend(b"\x00" * ((4 - len(out) % 4) % 4))
    return bytes(out)


def _build_cpio(entries):
    out = bytearray()
    next_ino = max((e["ino"] for e in entries), default=1) + 1
    for e in entries:
        ino = e["ino"] or next_ino
        if e["ino"] == 0:
            next_ino += 1
        out.extend(_pack_cpio_entry(
            name=e["name"],
            data=e["data"],
            mode=e["mode"],
            uid=e["uid"],
            gid=e["gid"],
            nlink=e["nlink"],
            ino=ino,
            mtime=e["mtime"],
            devmajor=e["devmajor"],
            devminor=e["devminor"],
            rdevmajor=e["rdevmajor"],
            rdevminor=e["rdevminor"],
        ))
    out.extend(_pack_cpio_entry("TRAILER!!!", b"", mode=0, nlink=1, ino=0))
    pad = (512 - len(out) % 512) % 512
    out.extend(b"\x00" * pad)
    return bytes(out)


def _looks_like_custom_recovery(entries):
    names = {e["name"].lstrip("/") for e in entries}
    if "init_AKM4.0.rc" in names and "twres" not in {n.split("/")[0] for n in names}:
        return False, "Detected stock Realme recovery ramdisk (init_AKM4.0.rc without OrangeFox/TWRP tree)"
    custom_markers = ("twres", "sbin/recovery", "system/bin/recovery", "FOX", "orangefox", "prop.default")
    if any(any(n == m or n.startswith(m + "/") for m in custom_markers) for n in names):
        return True, ""
    return False, "Base image ramdisk lacks TWRP/OrangeFox markers (twres / recovery binary)"


def _collect_overlay(overlay_dir, fstab_path):
    """Return dict of cpio_rel_path -> (is_dir, data, unix_mode)."""
    items = {}
    if overlay_dir and os.path.isdir(overlay_dir):
        for root, dirs, files in os.walk(overlay_dir):
            rel_root = os.path.relpath(root, overlay_dir).replace(os.sep, "/")
            for d in sorted(dirs):
                rel = d if rel_root == "." else f"{rel_root}/{d}"
                items[rel] = (True, b"", 0o040755)
            for fn in sorted(files):
                full = os.path.join(root, fn)
                rel = fn if rel_root == "." else f"{rel_root}/{fn}"
                with open(full, "rb") as f:
                    data = f.read()
                if rel.startswith("system/bin/") or os.access(full, os.X_OK):
                    mode = 0o100755
                else:
                    mode = 0o100644
                items[rel] = (False, data, mode)
    if fstab_path and os.path.isfile(fstab_path):
        with open(fstab_path, "rb") as f:
            fstab_data = f.read()
        items["system/etc"] = (True, b"", 0o040755)
        items["system/etc/recovery.fstab"] = (False, fstab_data, 0o100644)
    return items


def _ensure_parent_dirs(by_name, order, rel_path):
    parts = rel_path.split("/")
    for idx in range(1, len(parts)):
        d = "/".join(parts[:idx])
        if d not in by_name:
            by_name[d] = dict(
                ino=0, mode=0o040755, uid=0, gid=0, nlink=2, mtime=0,
                devmajor=0, devminor=0, rdevmajor=0, rdevminor=0,
                name=d, data=b"",
            )
            order.append(d)


def _apply_overlay(entries, overlay_items):
    by_name = {}
    order = []
    for e in entries:
        norm = e["name"].lstrip("/")
        e["name"] = norm
        by_name[norm] = e
        order.append(norm)

    for rel, (is_dir, data, mode) in sorted(overlay_items.items()):
        rel = posixpath.normpath(rel).lstrip("/")
        if rel in ("", "."):
            continue
        _ensure_parent_dirs(by_name, order, rel)
        if rel in by_name:
            existing = by_name[rel]
            if is_dir:
                existing["mode"] = mode
            else:
                existing["data"] = data
                existing["mode"] = mode
                existing["nlink"] = 1
        else:
            by_name[rel] = dict(
                ino=0, mode=mode, uid=0, gid=0,
                nlink=2 if is_dir else 1, mtime=0,
                devmajor=0, devminor=0, rdevmajor=0, rdevminor=0,
                name=rel, data=data,
            )
            order.append(rel)

    # Local repack fallback: never freeze prop.default, but keep ADB on in the
    # base image's prop.default (CI builds get this from device system.prop).
    prop_entry = by_name.get("prop.default")
    if prop_entry is not None and (prop_entry["mode"] & 0o170000) != 0o040000:
        raw = prop_entry["data"]
        text = raw.decode("utf-8", errors="surrogateescape")
        out_lines = []
        seen_usb = False
        for line in text.splitlines():
            if line.startswith("persist.sys.usb.config="):
                if not seen_usb:
                    out_lines.append("persist.sys.usb.config=adb")
                    seen_usb = True
                continue
            out_lines.append(line)
        if not seen_usb:
            out_lines.append("persist.sys.usb.config=adb")
        new_text = "\n".join(out_lines)
        if text.endswith("\n"):
            new_text += "\n"
        prop_entry["data"] = new_text.encode("utf-8", errors="surrogateescape")

    # Refresh ramdisk-files.txt / ramdisk-files.sha256sum if base image includes them
    file_names = sorted(n for n in order if (by_name[n]["mode"] & 0o170000) != 0o040000)
    if "ramdisk-files.txt" in by_name:
        txt = ("\n".join("/" + n for n in file_names) + "\n").encode("utf-8")
        by_name["ramdisk-files.txt"]["data"] = txt
    if "ramdisk-files.sha256sum" in by_name:
        lines = []
        for n in file_names:
            if n in ("ramdisk-files.txt", "ramdisk-files.sha256sum"):
                continue
            digest = hashlib.sha256(by_name[n]["data"]).hexdigest()
            lines.append(f"{digest}  /{n}")
        by_name["ramdisk-files.sha256sum"]["data"] = ("\n".join(lines) + "\n").encode("utf-8")

    return [by_name[n] for n in order]


def _compute_boot_id(hdr_version, kernel, ramdisk, second, rec_dtbo, dtb):
    sha = hashlib.sha1()
    for part in (kernel, ramdisk, second):
        sha.update(part)
        sha.update(struct.pack("<I", len(part)))
    if hdr_version >= 1:
        sha.update(rec_dtbo)
        sha.update(struct.pack("<I", len(rec_dtbo)))
    if hdr_version >= 2:
        sha.update(dtb)
        sha.update(struct.pack("<I", len(dtb)))
    digest = sha.digest()
    return digest + b"\x00" * (32 - len(digest))


def repack(base_img, out_img, overlay_dir, fstab_path=None, allow_stock_test=False, cmdline=None):
    if not os.path.isfile(base_img):
        raise SystemExit(f"Base recovery image not found: {base_img}")

    hdr = read_header(base_img)
    page = hdr["pagesize"]
    hdr_ver = hdr["hdr_version"]
    if hdr_ver > 2:
        raise SystemExit(f"Unsupported boot header version {hdr_ver} (expected <= 2)")

    with open(base_img, "rb") as f:
        raw_img = f.read()

    koff = page
    roff = koff + _align(hdr["ksize"], page)
    soff = roff + _align(hdr["rsize"], page)
    dtoff = soff + _align(hdr["ssize"], page)
    dtboff = dtoff + _align(hdr["rec_dtbo_size"], page)

    kernel = raw_img[koff:koff + hdr["ksize"]]
    ramdisk_gz = raw_img[roff:roff + hdr["rsize"]]
    second = raw_img[soff:soff + hdr["ssize"]]
    rec_dtbo = raw_img[dtoff:dtoff + hdr["rec_dtbo_size"]]
    dtb = raw_img[dtboff:dtboff + hdr["dtb_size"]]

    try:
        ramdisk_cpio = gzip.decompress(ramdisk_gz)
    except OSError as exc:
        raise SystemExit(f"Failed to gzip-decompress ramdisk from {base_img}: {exc}") from exc

    entries = _parse_cpio_entries(ramdisk_cpio)
    is_custom, reason = _looks_like_custom_recovery(entries)
    if not is_custom and not allow_stock_test:
        raise SystemExit(
            f"Refusing to repack {base_img}: {reason}. "
            "Always repack from a CI-built OrangeFox recovery.img "
            "(pass --allow-stock-test only for synthetic/harness testing)."
        )

    overlay_items = _collect_overlay(overlay_dir, fstab_path)
    updated_entries = _apply_overlay(entries, overlay_items)
    new_cpio = _build_cpio(updated_entries)
    new_ramdisk = gzip.compress(new_cpio, compresslevel=6, mtime=0)

    # Rebuild boot header page preserving all stock addresses, flags, cmdline, extra
    hdr_page = bytearray(raw_img[:page])
    if cmdline is not None:
        cmd_b = cmdline.encode("utf-8")
        if len(cmd_b) >= 512:
            raise SystemExit(f"--cmdline too long ({len(cmd_b)} >= 512 bytes)")
        hdr_page[64:576] = cmd_b + b"\x00" * (512 - len(cmd_b))
    struct.pack_into("<I", hdr_page, 16, len(new_ramdisk))
    new_rec_dtbo_off = hdr["rec_dtbo_off"]
    if hdr_ver >= 1 and len(rec_dtbo) > 0:
        new_dtoff = koff + _align(len(kernel), page) + _align(len(new_ramdisk), page) + _align(len(second), page)
        delta = new_dtoff - dtoff
        new_rec_dtbo_off = hdr["rec_dtbo_off"] + delta
        struct.pack_into("<Q", hdr_page, 1636, new_rec_dtbo_off)

    boot_id = _compute_boot_id(hdr_ver, kernel, new_ramdisk, second, rec_dtbo, dtb)
    hdr_page[576:608] = boot_id

    def _pad(blob):
        rem = len(blob) % page
        return blob + (b"\x00" * (page - rem) if rem else b"")

    out_buf = bytearray()
    out_buf.extend(hdr_page)
    out_buf.extend(_pad(kernel))
    out_buf.extend(_pad(new_ramdisk))
    if second:
        out_buf.extend(_pad(second))
    if rec_dtbo:
        out_buf.extend(_pad(rec_dtbo))
    if dtb:
        out_buf.extend(_pad(dtb))

    if len(out_buf) > MAX_RECOVERY_BYTES:
        over = len(out_buf) - MAX_RECOVERY_BYTES
        raise SystemExit(
            f"Repacked recovery image exceeds 128 MiB limit: "
            f"{len(out_buf)} > {MAX_RECOVERY_BYTES} (+{over} bytes)"
        )

    out_dir = os.path.dirname(os.path.abspath(out_img))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(out_img, "wb") as f:
        f.write(out_buf)

    md5 = hashlib.md5(out_buf).hexdigest()
    sha256 = hashlib.sha256(out_buf).hexdigest()
    free_bytes = MAX_RECOVERY_BYTES - len(out_buf)
    print(f"Wrote {out_img}")
    print(f"  Size     : {len(out_buf):,} bytes ({len(out_buf) / (1024 * 1024):.2f} MiB)")
    print(f"  Headroom : {free_bytes:,} bytes ({free_bytes / (1024 * 1024):.2f} MiB free below 128 MiB)")
    print(f"  MD5      : {md5}")
    print(f"  SHA256   : {sha256}")
    return len(out_buf)


def main():
    parser = argparse.ArgumentParser(
        description="Repack CI-built OrangeFox recovery.img with local RMX3388 overlays."
    )
    parser.add_argument(
        "base_img_pos", nargs="?", default=None,
        help="Path to CI-built OrangeFox recovery.img"
    )
    parser.add_argument(
        "--base-img", dest="base_img_opt", default=None,
        help="Path to CI-built OrangeFox recovery.img"
    )
    parser.add_argument(
        "--ramdisk-overlay", default=DEFAULT_OVERLAY,
        help=f"Overlay directory (default: {DEFAULT_OVERLAY})"
    )
    parser.add_argument(
        "--fstab", default=DEFAULT_FSTAB,
        help=f"recovery.fstab path to embed (default: {DEFAULT_FSTAB})"
    )
    parser.add_argument(
        "--no-fstab", action="store_true",
        help="Do not inject recovery.fstab from --fstab"
    )
    parser.add_argument(
        "--out", default=DEFAULT_OUT,
        help=f"Output image path (default: {DEFAULT_OUT})"
    )
    parser.add_argument(
        "--allow-stock-test", action="store_true",
        help="Allow repacking non-OrangeFox test images (harness use only)"
    )
    parser.add_argument(
        "--cmdline", default=None,
        help="Optional replacement kernel cmdline (<= 511 bytes)"
    )
    args = parser.parse_args()
    base_img = args.base_img_opt or args.base_img_pos
    if not base_img:
        parser.error("Provide path to CI-built OrangeFox recovery.img via positional arg or --base-img")

    repack(
        base_img=base_img,
        out_img=args.out,
        overlay_dir=args.ramdisk_overlay,
        fstab_path=None if args.no_fstab else args.fstab,
        allow_stock_test=args.allow_stock_test,
        cmdline=args.cmdline,
    )


if __name__ == "__main__":
    main()
