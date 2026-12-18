#!/usr/bin/env python3
"""Unpack an MTK/Android boot or recovery image (header v0/v1/v2) into kernel,
ramdisk (gzip+newc cpio), recovery_dtbo, and dtb."""
import gzip
import os
import struct
import sys


def read_header(path):
    with open(path, "rb") as f:
        d = f.read(4096)
    if len(d) < 64:
        raise SystemExit(f"{path}: file too small ({len(d)} bytes)")
    fields = struct.unpack_from("<8s10I", d, 0)
    magic = fields[0]
    if magic != b"ANDROID!":
        if d == b"\x00" * len(d):
            raise SystemExit(f"{path}: empty all-zero image (no header)")
        raise SystemExit(f"{path}: not an android boot image ({magic!r})")
    (ksize, kaddr, rsize, raddr, ssize, saddr, tags, pagesize) = fields[1:9]
    hdr_version = struct.unpack_from("<I", d, 40)[0]
    os_ver = struct.unpack_from("<I", d, 44)[0]
    cmdline = d[64:64 + 512].split(b"\x00")[0]
    extra = d[608:608 + 1024].split(b"\x00")[0] if hdr_version >= 1 else b""
    rec_dtbo_size, rec_dtbo_off, hdr_size = (
        struct.unpack_from("<IQI", d, 1632) if hdr_version >= 1 else (0, 0, 0)
    )
    dtb_size, dtb_addr = (
        struct.unpack_from("<IQ", d, 1648) if hdr_version >= 2 else (0, 0)
    )
    return dict(
        ksize=ksize,
        kaddr=kaddr,
        rsize=rsize,
        raddr=raddr,
        ssize=ssize,
        saddr=saddr,
        tags=tags,
        pagesize=pagesize,
        hdr_version=hdr_version,
        os_ver=os_ver,
        cmdline=cmdline,
        extra=extra,
        rec_dtbo_size=rec_dtbo_size,
        rec_dtbo_off=rec_dtbo_off,
        hdr_size=hdr_size,
        dtb_size=dtb_size,
        dtb_addr=dtb_addr,
    )


def _align(val, page):
    return ((val + page - 1) // page) * page


def unpack(path, outdir):
    header = read_header(path)
    page = header["pagesize"]
    with open(path, "rb") as f:
        data = f.read()
    koff = page
    roff = koff + _align(header["ksize"], page)
    soff = roff + _align(header["rsize"], page)
    dtoff = soff + _align(header["ssize"], page)
    dtboff = dtoff + _align(header["rec_dtbo_size"], page)

    kernel = data[koff:koff + header["ksize"]]
    ramdisk = data[roff:roff + header["rsize"]]
    os.makedirs(outdir, exist_ok=True)
    with open(os.path.join(outdir, "kernel"), "wb") as f:
        f.write(kernel)
    with open(os.path.join(outdir, "ramdisk.gz"), "wb") as f:
        f.write(ramdisk)
    if header["rec_dtbo_size"] > 0:
        rec_dtbo = data[dtoff:dtoff + header["rec_dtbo_size"]]
        with open(os.path.join(outdir, "recovery_dtbo"), "wb") as f:
            f.write(rec_dtbo)
    if header["dtb_size"] > 0:
        dtb = data[dtboff:dtboff + header["dtb_size"]]
        with open(os.path.join(outdir, "dtb"), "wb") as f:
            f.write(dtb)

    raw = gzip.decompress(ramdisk)
    with open(os.path.join(outdir, "ramdisk.cpio"), "wb") as f:
        f.write(raw)
    print(
        f"{path}: page={page} hdr={header['hdr_version']} kernel={len(kernel)} "
        f"ramdisk={len(ramdisk)} cpio={len(raw)} "
        f"rec_dtbo={header['rec_dtbo_size']} dtb={header['dtb_size']}"
    )
    print("  cmdline:", header["cmdline"].decode(errors="replace"))
    if header["extra"]:
        print("  extra:", header["extra"].decode(errors="replace"))
    return header


def cpio_list(raw):
    """Yield (name, size, offset_of_data, mode) for newc cpio."""
    i = 0
    while i + 110 <= len(raw):
        if raw[i:i + 6] not in (b"070701", b"070702"):
            break
        namesize = int(raw[i + 94:i + 102], 16)
        filesize = int(raw[i + 54:i + 62], 16)
        mode = int(raw[i + 14:i + 22], 16)
        name = raw[i + 110:i + 110 + namesize - 1].decode(errors="replace")
        data_off = i + 110 + namesize
        data_off += (4 - data_off % 4) % 4
        yield name, filesize, data_off, mode
        nxt = data_off + filesize
        nxt += (4 - nxt % 4) % 4
        i = nxt
        if name == "TRAILER!!!":
            break


def cpio_extract(raw, outdir):
    skipped = []
    for name, size, off, mode in cpio_list(raw):
        if name == "TRAILER!!!":
            break
        rel = name.lstrip("/")
        if rel in ("", "."):
            continue
        target = os.path.join(outdir, rel)
        ftype = mode & 0o170000
        if ftype == 0o040000 or name.endswith("/"):
            os.makedirs(target, exist_ok=True)
            continue
        parent = os.path.dirname(target)
        if parent:
            os.makedirs(parent, exist_ok=True)
        if ftype == 0o120000:
            dest = raw[off:off + size].decode(errors="replace")
            if os.path.lexists(target):
                os.unlink(target)
            try:
                os.symlink(dest, target)
            except OSError:
                skipped.append(name)
            continue
        with open(target, "wb") as f:
            f.write(raw[off:off + size])
        try:
            os.chmod(target, mode & 0o777)
        except OSError:
            pass
    print(f"  extracted into {outdir}" + (f" (symlinks failed: {len(skipped)})" if skipped else ""))


if __name__ == "__main__":
    img = sys.argv[1]
    outdir = sys.argv[2]
    hdr = unpack(img, outdir)
    raw = open(os.path.join(outdir, "ramdisk.cpio"), "rb").read()
    if len(sys.argv) > 3 and sys.argv[3] == "--extract":
        cpio_extract(raw, os.path.join(outdir, "root"))
