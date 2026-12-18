#!/usr/bin/env python3
"""Verify an OrangeFox fox_12.1 recovery.img for Realme 9 5G (RMX3388).

Checks:
- Size <= 134,217,728 bytes (128 MiB GPT recovery partition)
- Boot header v2 layout & RMX3388 memory addresses / pagesize / dtbo / dtb
- Boot header SHA-1 id consistency
- Valid gzip-compressed newc CPIO ramdisk
- Presence & 0755 executable bits for /system/bin/* custom single-slot tooling
- Absence of A/B slot assumptions and forbidden critical-partition writes
"""
import argparse
import gzip
import hashlib
import os
import re
import struct
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)

from unpack_boot import _align, cpio_list, read_header  # noqa: E402

MAX_RECOVERY_BYTES = 134_217_728
DEFAULT_IMG = "/mnt/c/Users/awank/orangefox-rmx3388-out/orangefox-rmx3388.img"

EXPECTED_LAYOUT = dict(
    hdr_version=2,
    pagesize=2048,
    kaddr=0x40080000,
    raddr=0x51100000,
    tags=0x47c80000,
    dtb_addr=0x47c80000,
)

REQUIRED_BINS = (
    "system/bin/partdmctl",
    "system/bin/dmremove",
    "system/bin/flash_folder",
    "system/bin/7zz",
    "system/bin/lpmeta",
    "system/bin/lpfix.sh",
    "system/bin/vbmeta-flash.sh",
    "system/bin/fb_script_runner.sh",
    "system/bin/fb_shim",
    "system/bin/gsi_flash.sh",
    "system/bin/format-data.sh",
    "system/bin/formatdata.sh",
    "system/bin/ofox_touchfix.sh",
)

REQUIRED_DATA = (
    "system/etc/7z-License.txt",
    "init.recovery.mt6833.rc",
)

ADAPTED_SCRIPTS = (
    "system/bin/lpmeta",
    "system/bin/lpfix.sh",
    "system/bin/vbmeta-flash.sh",
    "system/bin/fb_script_runner.sh",
    "system/bin/fb_shim",
    "system/bin/gsi_flash.sh",
    "system/bin/format-data.sh",
    "system/bin/formatdata.sh",
    "system/bin/ofox_touchfix.sh",
)

FORBIDDEN_SLOT_PATTERNS = (
    r"\bpayload_tool\b",
    r"\bmirror_slot0\b",
    r"\bslot_suffix\b",
    r"\b(?:system|vendor|product|odm|boot|dtbo|vbmeta(?:_system|_vendor)?|recovery|super)_(?:a|b)\b",
)

FORBIDDEN_WRITE_RE = re.compile(
    r"(?:\bdd\b[^\n]*?\bof=[^\s]*(?:preloader|lk2?\b|nvram|nvdata|persist|seccfg|proinfo|protect[12]|ocdt|opporeserve))"
    r"|(?:\bflash(?:_partition)?\s+[^\n]*?\b(?:preloader|lk2?\b|nvram|nvdata|persist|seccfg)\b)",
    re.IGNORECASE,
)


def _expected_boot_id(hdr, raw_img):
    page = hdr["pagesize"]
    koff = page
    roff = koff + _align(hdr["ksize"], page)
    soff = roff + _align(hdr["rsize"], page)
    dtoff = soff + _align(hdr["ssize"], page)
    dtboff = dtoff + _align(hdr["rec_dtbo_size"], page)

    sha = hashlib.sha1()
    for off, sz in ((koff, hdr["ksize"]), (roff, hdr["rsize"]), (soff, hdr["ssize"])):
        sha.update(raw_img[off:off + sz])
        sha.update(struct.pack("<I", sz))
    if hdr["hdr_version"] >= 1:
        sha.update(raw_img[dtoff:dtoff + hdr["rec_dtbo_size"]])
        sha.update(struct.pack("<I", hdr["rec_dtbo_size"]))
    if hdr["hdr_version"] >= 2:
        sha.update(raw_img[dtboff:dtboff + hdr["dtb_size"]])
        sha.update(struct.pack("<I", hdr["dtb_size"]))
    return sha.digest()


def verify(img_path, strict_id=True):
    errors = []
    if not os.path.isfile(img_path):
        raise SystemExit(f"Image not found: {img_path}")

    fsize = os.path.getsize(img_path)
    if fsize <= 0 or fsize > MAX_RECOVERY_BYTES:
        errors.append(f"Image size {fsize} outside allowed 1..{MAX_RECOVERY_BYTES} bytes")

    hdr = read_header(img_path)
    for key, exp in EXPECTED_LAYOUT.items():
        if hdr[key] != exp:
            errors.append(f"Header {key}=0x{hdr[key]:x} ({hdr[key]}), expected 0x{exp:x} ({exp})")

    for key in ("ksize", "rsize", "rec_dtbo_size", "dtb_size"):
        if hdr[key] <= 0:
            errors.append(f"Header {key} must be > 0 (got {hdr[key]})")

    with open(img_path, "rb") as f:
        raw_img = f.read()

    if strict_id:
        got_id = raw_img[576:596]
        exp_id = _expected_boot_id(hdr, raw_img)
        if got_id != exp_id:
            errors.append(
                f"Header SHA-1 id mismatch: got {got_id.hex()}, expected {exp_id.hex()}"
            )

    page = hdr["pagesize"]
    roff = page + _align(hdr["ksize"], page)
    ramdisk_gz = raw_img[roff:roff + hdr["rsize"]]
    try:
        ramdisk_cpio = gzip.decompress(ramdisk_gz)
    except OSError as exc:
        raise SystemExit(f"Ramdisk gzip decompression failed: {exc}")

    items = {}
    for name, filesize, data_off, mode in cpio_list(ramdisk_cpio):
        if name == "TRAILER!!!":
            continue
        norm = name.lstrip("/")
        items[norm] = (mode, ramdisk_cpio[data_off:data_off + filesize])

    for path in REQUIRED_BINS:
        if path not in items:
            errors.append(f"Missing required /system/bin entry: {path}")
            continue
        mode, _ = items[path]
        if (mode & 0o777) != 0o755:
            errors.append(f"Binary/script {path} has mode {oct(mode & 0o777)}, expected 0o755")

    for path in REQUIRED_DATA:
        if path not in items:
            errors.append(f"Missing required recovery file: {path}")

    for path in items:
        if not path.startswith("system/bin/"):
            continue
        mode, _ = items[path]
        ftype = mode & 0o170000
        if ftype == 0o100000 and (mode & 0o111) == 0:
            errors.append(f"Non-executable regular file in /system/bin/: {path} ({oct(mode & 0o777)})")

    for script_path in ADAPTED_SCRIPTS:
        if script_path not in items:
            continue
        _, blob = items[script_path]
        text = blob.decode("utf-8", errors="replace")
        if not text.startswith("#!/system/bin/sh\n"):
            errors.append(f"Script {script_path} missing '#!/system/bin/sh' shebang")
        active_text = "\n".join(
            ln for ln in text.splitlines()
            if ln.strip() and not ln.lstrip().startswith("#")
        )
        for pat in FORBIDDEN_SLOT_PATTERNS:
            if re.search(pat, active_text):
                errors.append(f"Script {script_path} matched forbidden A/B pattern: {pat}")
        m = FORBIDDEN_WRITE_RE.search(active_text)
        if m:
            errors.append(f"Script {script_path} matched critical-partition write: {m.group(0)!r}")

    fstab_path = "system/etc/recovery.fstab" if "system/etc/recovery.fstab" in items else (
        "etc/recovery.fstab" if "etc/recovery.fstab" in items else None
    )
    if fstab_path:
        fstab_text = items[fstab_path][1].decode("utf-8", errors="replace")
        active_lines = [ln for ln in fstab_text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        joined = "\n".join(active_lines)
        if "slotselect" in joined or re.search(r"_(?:a|b)\b", joined):
            errors.append(f"{fstab_path} contains A/B slotselect or _a/_b suffix")
        for ln in active_lines:
            if "logical" in ln and "fsflags=ro" not in ln:
                errors.append(f"{fstab_path} logical partition missing fsflags=ro: {ln.strip()}")
    else:
        errors.append("Missing recovery.fstab in ramdisk (system/etc/recovery.fstab or etc/recovery.fstab)")

    if errors:
        for err in errors:
            print(f"[FAIL] {err}", file=sys.stderr)
        raise SystemExit(f"Verification failed with {len(errors)} error(s)")

    print(
        f"PASS: {img_path} ({fsize:,} / {MAX_RECOVERY_BYTES:,} bytes, "
        f"hdr=v{hdr['hdr_version']}, cpio_entries={len(items)})"
    )


def main():
    parser = argparse.ArgumentParser(description="Verify RMX3388 OrangeFox recovery image.")
    parser.add_argument("img_pos", nargs="?", default=None, help="Path to recovery image")
    parser.add_argument("--img", dest="img_opt", default=None, help="Path to recovery image")
    parser.add_argument(
        "--skip-id-check", action="store_true",
        help="Skip header SHA-1 id check (e.g., OEM mkbootimg variants)"
    )
    args = parser.parse_args()
    img = args.img_opt or args.img_pos or DEFAULT_IMG
    verify(img, strict_id=not args.skip_id_check)


if __name__ == "__main__":
    main()
