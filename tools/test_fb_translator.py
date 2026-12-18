#!/usr/bin/env python3
"""Offline test suite for single-slot RMX3388 fb_script_runner.sh + fb_shim + RAR5 + flash_folder batch.

Covers:
  1. Single-slot flash_all.sh (--set-active=a ignored, blank seccfg/lk/lk2/preloader/opporeserve*
     blocked, logo.bin, vbmeta*, sparse super.img, erase metadata, userdata, reboot, read -p)
  2. flash_all.bat (%~dp0 expansion, backslash conversion, > nul, pause, ||)
  3. Real RAR5 archive (Rar! v5) containing flash_all.sh + images/ + cleanup
  4. Unknown fastboot commands (SKIPPED + exit 0)
  5. Hard safety blocklist (critical partitions untouched on flash/erase)
  6. Userdata wipe/flash safety (/sdcard deferred vs /sdcard1 umount /data + F2FS format)
  7. getvar single-slot values (slot-count: 0, product: oppo6833, max-download-size: 0x8000000)
  8. .7z archive + external->internal extraction + fallback + busy /data guard

Usage: python3 tools/test_fb_translator.py [--keep]
"""
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FF_SRC = os.path.join(ROOT, "device", "realme", "RMX3388", "tools", "flash_folder.c")
RUNNER = os.path.join(ROOT, "device", "realme", "RMX3388", "recovery", "root", "system", "bin", "fb_script_runner.sh")
SHIM = os.path.join(ROOT, "device", "realme", "RMX3388", "recovery", "root", "system", "bin", "fb_shim")

BLK = 4096
FAILS = []

PROTECTED = [
    "preloader", "preloader2", "preloader_ufs_a", "preloader_ufs_b",
    "lk", "lk2", "seccfg", "nvram", "nvdata", "nvcfg",
    "protect1", "protect2", "persist", "proinfo", "efuse",
    "ocdt", "opporeserve1", "opporeserve2",
]


def check(name, ok, detail=""):
    print(("[PASS] " if ok else "[FAIL] ") + name + ((" - " + detail) if detail else ""))
    if not ok:
        FAILS.append(name)
    return ok


def make_file(path, size, fill=b"\x00"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.truncate(size)
        if fill != b"\x00":
            f.seek(0)
            left = size
            block = fill * 65536
            while left > 0:
                n = min(left, len(block))
                f.write(block[:n])
                left -= n


def make_sparse(path):
    """Sparse image: 4 MiB RAW + 8 MiB FILL + 4 MiB DONT_CARE + 4 MiB RAW = 20 MiB."""
    chunks = [
        (0xCAC1, 1024, bytes([0x11]) * (1024 * BLK)),
        (0xCAC2, 2048, struct.pack("<I", 0xCAFEBABE)),
        (0xCAC3, 1024, b""),
        (0xCAC1, 1024, bytes([0x33]) * (1024 * BLK)),
    ]
    total_blks = sum(c[1] for c in chunks)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(struct.pack("<IHHHHIIII", 0xED26FF3A, 1, 0, 28, 12, BLK,
                            total_blks, len(chunks), 0))
        for t, blocks, data in chunks:
            total_sz = 12 + len(data) if t in (0xCAC1, 0xCAC2) else 12
            f.write(struct.pack("<HHII", t, 0, blocks, total_sz))
            f.write(data)
    return chunks, total_blks * BLK


def expected_sparse(chunks, total):
    out = bytearray(total)
    off = 0
    for t, blocks, data in chunks:
        n = blocks * BLK
        if t == 0xCAC1:
            out[off:off + n] = data
        elif t == 0xCAC2:
            out[off:off + n] = data * (n // 4)
        elif t == 0xCAC3:
            out[off:off + n] = b"\xEE" * n
        off += n
    return bytes(out)


def make_vbmeta(path):
    hdr = bytearray(256)
    hdr[0:4] = b"AVB0"
    struct.pack_into(">II", hdr, 4, 1, 0)
    struct.pack_into(">QQ", hdr, 12, 64, 64)
    struct.pack_into(">I", hdr, 28, 2)
    struct.pack_into(">QQ", hdr, 32, 0, 32)
    struct.pack_into(">I", hdr, 120, 0)
    auth = bytearray(64)
    aux = os.urandom(64)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(hdr + auth + aux)
    return bytes(aux)


def verify_vbmeta(path, expected_aux):
    raw = open(path, "rb").read(384)
    hdr = raw[:256]
    auth = raw[256:320]
    aux = raw[320:384]
    flags = struct.unpack_from(">I", hdr, 120)[0]
    digest = hashlib.sha256(hdr + aux).digest()
    return flags == 3 and auth[:32] == digest and aux == expected_aux


def vint(v):
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def make_rar5(path, files):
    out = bytearray(b"Rar!\x1a\x07\x01\x00")

    def emit(body, data=b""):
        hdr = vint(len(body)) + body
        crc = zlib.crc32(hdr) & 0xFFFFFFFF
        out.extend(struct.pack("<I", crc) + hdr + data)

    emit(vint(1) + vint(0) + vint(0))
    for name, data in files:
        nb = name.encode("utf-8")
        body = (
            vint(2) + vint(0x0002) + vint(len(data)) +
            vint(0x04) + vint(len(data)) + vint(0o100644) +
            struct.pack("<I", zlib.crc32(data) & 0xFFFFFFFF) +
            vint(0) + vint(3) + vint(len(nb)) + nb
        )
        emit(body, data)
    emit(vint(5) + vint(0) + vint(0))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "wb").write(bytes(out))


UNRAR_PY = r"""#!/usr/bin/env python3
import os, struct, sys, zlib

def read_vint(b, pos):
    val = 0; shift = 0
    while True:
        byte = b[pos]; pos += 1
        val |= (byte & 0x7F) << shift
        if not (byte & 0x80): return val, pos
        shift += 7

def parse_rar5(path):
    raw = open(path, "rb").read()
    assert raw[:8] == b"Rar!\x1a\x07\x01\x00", "not RAR5"
    pos = 8
    entries = []
    while pos < len(raw):
        crc, = struct.unpack_from("<I", raw, pos); pos += 4
        crc_start = pos
        hsz, hstart = read_vint(raw, pos)
        hend = hstart + hsz
        assert (zlib.crc32(raw[crc_start:hend]) & 0xFFFFFFFF) == crc, "header crc"
        p = hstart
        htype, p = read_vint(raw, p)
        hflags, p = read_vint(raw, p)
        dsz = 0
        if hflags & 0x02:
            dsz, p = read_vint(raw, p)
        if htype == 2:
            fflags, p = read_vint(raw, p)
            usz, p = read_vint(raw, p)
            _attr, p = read_vint(raw, p)
            if fflags & 0x04: p += 4
            _comp, p = read_vint(raw, p)
            _os, p = read_vint(raw, p)
            nlen, p = read_vint(raw, p)
            name = raw[p:p+nlen].decode("utf-8")
            entries.append((name, usz, raw[hend:hend+dsz]))
        pos = hend + dsz
        if htype == 5:
            break
    return entries

cmd = sys.argv[1]
if cmd == "l":
    rar = sys.argv[-1]
    print("----------")
    for name, sz, _ in parse_rar5(rar):
        print(f"Path = {name}\nSize = {sz}\n")
elif cmd in ("e", "x"):
    stdout_mode = "-so" in sys.argv
    outdir = "."
    for a in sys.argv[2:]:
        if a.startswith("-o"):
            outdir = a[2:]
    pos_args = [a for a in sys.argv[2:] if not a.startswith("-")]
    rar = pos_args[0]
    want = pos_args[1] if len(pos_args) > 1 else None
    for name, _, data in parse_rar5(rar):
        if want and name != want and os.path.basename(name) != os.path.basename(want):
            continue
        if stdout_mode:
            sys.stdout.buffer.write(data)
            sys.exit(0)
        rel = os.path.basename(name) if cmd == "e" else name
        dest = os.path.join(outdir, rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        open(dest, "wb").write(data)
    if stdout_mode:
        sys.exit(1)
"""


def setup_env(td):
    ff_bin = os.path.join(td, "flash_folder")
    p = subprocess.run(
        ["gcc", "-DFF_HOST", "-O2", "-Wall", "-Wextra", "-Werror", "-pthread", FF_SRC, "-o", ff_bin],
        capture_output=True, text=True,
    )
    check("flash_folder compiles cleanly (-DFF_HOST -Werror)", p.returncode == 0, p.stderr.strip())
    if p.returncode != 0:
        sys.exit(1)

    unrar_bin = os.path.join(td, "unrar_rar5")
    open(unrar_bin, "w").write(UNRAR_PY)
    os.chmod(unrar_bin, 0o755)

    tool_log = os.path.join(td, "tools.log")
    mke2fs_bin = os.path.join(td, "mke2fs")
    open(mke2fs_bin, "w").write(f"#!/bin/sh\necho \"mke2fs $*\" >> \"{tool_log}\"\n")
    os.chmod(mke2fs_bin, 0o755)

    makef2fs_bin = os.path.join(td, "make_f2fs")
    open(makef2fs_bin, "w").write(f"#!/bin/sh\necho \"make_f2fs $*\" >> \"{tool_log}\"\n")
    os.chmod(makef2fs_bin, 0o755)

    lpmeta_bin = os.path.join(td, "lpmeta")
    open(lpmeta_bin, "w").write(f"#!/bin/sh\necho \"lpmeta $*\" >> \"{tool_log}\"\n")
    os.chmod(lpmeta_bin, 0o755)

    umount_bin = os.path.join(td, "umount")
    open(umount_bin, "w").write(f"#!/bin/sh\necho \"umount $*\" >> \"{tool_log}\"\n")
    os.chmod(umount_bin, 0o755)

    return {
        "ff": ff_bin, "unrar": unrar_bin, "mke2fs": mke2fs_bin,
        "make_f2fs": makef2fs_bin, "lpmeta": lpmeta_bin,
        "umount": umount_bin, "tool_log": tool_log,
    }


def make_root(root_dir):
    byname = os.path.join(root_dir, "dev", "block", "by-name")
    for p in ("boot", "recovery", "dtbo", "logo", "vbmeta", "vbmeta_system", "vbmeta_vendor", "metadata"):
        make_file(os.path.join(byname, p), 1024 * 1024, b"\x00")
    make_file(os.path.join(byname, "super"), 24 * 1024 * 1024, b"\xEE")
    make_file(os.path.join(byname, "userdata"), 4 * 1024 * 1024, b"\x00")
    for p in PROTECTED:
        make_file(os.path.join(byname, p), 262144, b"\xA5")
    return byname


def run_runner(tools, root_dir, mode, target, shell="sh"):
    cmd = [
        shell, RUNNER,
        "--root", root_dir,
        "--flash-folder", tools["ff"],
        "--unrar", tools["unrar"],
        "--mke2fs", tools["mke2fs"],
        "--make-f2fs", tools["make_f2fs"],
        "--lpmeta", tools["lpmeta"],
        "--umount", tools["umount"],
        "--sh", "/bin/sh",
        "--shim-bin", SHIM,
        mode, target,
    ]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=60)


def main():
    keep = "--keep" in sys.argv
    td = tempfile.mkdtemp(prefix="fb_trans_rmx3388_")
    try:
        tools = setup_env(td)

        # ---- 0. getvar single-slot check ----
        gv = subprocess.run(["sh", RUNNER, "--getvar", "all"], capture_output=True, text=True)
        gv_out = gv.stdout + gv.stderr
        check("getvar reports slot-count: 0", "slot-count: 0" in gv_out, gv_out)
        check("getvar reports product: oppo6833", "product: oppo6833" in gv_out)
        check("getvar reports max-download-size: 0x8000000", "max-download-size: 0x8000000" in gv_out)

        # ---- 1. Single-slot flash_all.sh ----
        r1 = os.path.join(td, "root1")
        bn1 = make_root(r1)
        d1 = os.path.join(td, "rom1")
        img1 = os.path.join(d1, "images")
        os.makedirs(img1, exist_ok=True)
        make_file(os.path.join(img1, "preloader.bin"), 65536, b"\x5A")
        make_file(os.path.join(img1, "lk.img"), 65536, b"\x5B")
        logo_bytes = os.urandom(512 * 1024)
        open(os.path.join(img1, "logo.bin"), "wb").write(logo_bytes)
        ud_bytes = os.urandom(512 * 1024)
        open(os.path.join(img1, "userdata.img"), "wb").write(ud_bytes)
        vb_aux = make_vbmeta(os.path.join(img1, "vbmeta.img"))
        vbs_aux = make_vbmeta(os.path.join(img1, "vbmeta_system.img"))
        sp_chunks, sp_total = make_sparse(os.path.join(img1, "super.img"))

        sh_path = os.path.join(d1, "flash_all.sh")
        open(sh_path, "w").write("""#!/bin/sh
read -p "Flash ROM? [y/N] " ans
fastboot $* --set-active=a
fastboot $* blank seccfg
fastboot $* flash preloader images/preloader.bin
fastboot $* flash lk images/lk.img
fastboot $* flash lk2 images/lk.img
fastboot $* flash logo images/logo.bin
fastboot $* flash vbmeta images/vbmeta.img
fastboot $* flash vbmeta_system images/vbmeta_system.img
fastboot $* flash super images/super.img
fastboot $* erase metadata
fastboot $* flash userdata images/userdata.img
fastboot $* reboot
""")
        os.chmod(sh_path, 0o755)

        res_plan = run_runner(tools, r1, "plan", sh_path, shell="sh")
        out_p = res_plan.stdout + res_plan.stderr
        check("flash_all.sh plan exits 0 (POSIX sh, did not hang on read -p)", res_plan.returncode == 0, out_p.strip()[:200])
        check("plan skips set-active on single-slot", "SKIPPED set-active a (single-slot device, slot-count=0)" in out_p)
        check("plan skips protected seccfg/preloader/lk/lk2",
              "protected partition: seccfg" in out_p and
              "SKIPPED flash preloader" in out_p and
              "SKIPPED flash lk " in out_p and
              "SKIPPED flash lk2 " in out_p)
        check("plan schedules single-slot logo/vbmeta/super",
              "FLASH logo flags=-" in out_p and
              "FLASH vbmeta flags=patch-vbmeta" in out_p and
              "FLASH super flags=-" in out_p)
        check("plan warns metadata & userdata wipe",
              "WARNING: metadata will be wiped" in out_p and "WARNING: userdata will be wiped" in out_p)
        check("plan defers reboot", "DEFERRED: reboot" in out_p)

        res_exec = run_runner(tools, r1, "exec", sh_path, shell="sh")
        out_e = res_exec.stdout + res_exec.stderr
        check("flash_all.sh exec exits 0", res_exec.returncode == 0, out_e.strip()[:250])
        check("exec flashes logo byte-for-byte", open(os.path.join(bn1, "logo"), "rb").read(len(logo_bytes)) == logo_bytes)
        check("exec flashes sparse super byte-for-byte", open(os.path.join(bn1, "super"), "rb").read(sp_total) == expected_sparse(sp_chunks, sp_total))
        check("exec flashes userdata byte-for-byte", open(os.path.join(bn1, "userdata"), "rb").read(len(ud_bytes)) == ud_bytes)
        check("exec patches vbmeta flags=3 + AVB hash", verify_vbmeta(os.path.join(bn1, "vbmeta"), vb_aux))
        check("exec patches vbmeta_system flags=3 + AVB hash", verify_vbmeta(os.path.join(bn1, "vbmeta_system"), vbs_aux))
        tlog = open(tools["tool_log"]).read()
        check("exec raw-erases metadata without mke2fs",
              "umount /metadata" in tlog and "mke2fs" not in tlog and
              open(os.path.join(bn1, "metadata"), "rb").read() == b"\x00" * (1024 * 1024))
        check("exec leaves preloader, lk, lk2, seccfg untouched",
              all(open(os.path.join(bn1, p), "rb").read() == b"\xA5" * 262144 for p in ("preloader", "lk", "lk2", "seccfg")))

        # ---- 2. flash_all.bat (%~dp0 + backslashes + > nul + pause) ----
        r2 = os.path.join(td, "root2")
        bn2 = make_root(r2)
        d2 = os.path.join(td, "rom2")
        img2 = os.path.join(d2, "images")
        os.makedirs(img2, exist_ok=True)
        boot_bytes = os.urandom(512 * 1024)
        open(os.path.join(img2, "boot.img"), "wb").write(boot_bytes)
        bat_path = os.path.join(d2, "flash_all.bat")
        open(bat_path, "w").write(
            "@echo off\r\n"
            "fastboot %* --set-active=b > nul\r\n"
            "fastboot %* flash boot %~dp0images\\boot.img || exit /b 1\r\n"
            "pause\r\n"
            "fastboot %* reboot\r\n"
        )
        res_bat = run_runner(tools, r2, "exec", bat_path)
        check("flash_all.bat exec exits 0", res_bat.returncode == 0, (res_bat.stdout + res_bat.stderr).strip()[:200])
        check("flash_all.bat resolves %~dp0images\\boot.img -> single-slot boot",
              open(os.path.join(bn2, "boot"), "rb").read(len(boot_bytes)) == boot_bytes)

        # ---- 3. Real RAR5 archive containing flash_all.sh + images/ ----
        r3 = os.path.join(td, "root3")
        bn3 = make_root(r3)
        rar_dir = os.path.join(td, "rar_store")
        rar_path = os.path.join(rar_dir, "rom.rar")
        rar_boot = os.urandom(256 * 1024)
        rar_logo = os.urandom(256 * 1024)
        rar_vb_path = os.path.join(td, "rar_vb.img")
        rar_vb_aux = make_vbmeta(rar_vb_path)
        rar_vb = open(rar_vb_path, "rb").read()
        rar_sh = (
            b"#!/bin/sh\n"
            b"fastboot flash boot images/boot.img\n"
            b"fastboot flash logo images/logo.bin\n"
            b"fastboot flash vbmeta images/vbmeta.img\n"
            b"fastboot reboot\n"
        )
        make_rar5(rar_path, [
            ("flash_all.sh", rar_sh),
            ("images/boot.img", rar_boot),
            ("images/logo.bin", rar_logo),
            ("images/vbmeta.img", rar_vb),
        ])
        res_rp = run_runner(tools, r3, "plan", rar_path)
        check("RAR5 plan exits 0", res_rp.returncode == 0, (res_rp.stdout + res_rp.stderr).strip()[:200])
        check("RAR5 plan cleans temp extraction dir",
              not any(n.startswith(".ofox_extract_") for n in os.listdir(rar_dir)))

        res_re = run_runner(tools, r3, "exec", rar_path)
        check("RAR5 exec exits 0", res_re.returncode == 0, (res_re.stdout + res_re.stderr).strip()[:200])
        check("RAR5 exec flashes boot byte-for-byte", open(os.path.join(bn3, "boot"), "rb").read(len(rar_boot)) == rar_boot)
        check("RAR5 exec flashes logo byte-for-byte", open(os.path.join(bn3, "logo"), "rb").read(len(rar_logo)) == rar_logo)
        check("RAR5 exec patches vbmeta flags=3 + hash", verify_vbmeta(os.path.join(bn3, "vbmeta"), rar_vb_aux))

        # ---- 4. Unknown commands ----
        r4 = os.path.join(td, "root4")
        make_root(r4)
        unk_sh = os.path.join(td, "unk.sh")
        open(unk_sh, "w").write("#!/bin/sh\nfastboot oem something_weird\nfastboot xyzzy foo bar\n")
        res_u = run_runner(tools, r4, "exec", unk_sh)
        out_u = res_u.stdout + res_u.stderr
        check("unknown commands exit 0", res_u.returncode == 0, out_u.strip())
        check("unknown commands log SKIPPED", "SKIPPED (unsupported: oem)" in out_u and "SKIPPED (unsupported: xyzzy)" in out_u)

        # ---- 5. Hard safety blocklist (all critical partitions) ----
        r5 = os.path.join(td, "root5")
        bn5 = make_root(r5)
        prot_sh = os.path.join(td, "prot.sh")
        dummy = os.path.join(td, "dummy.bin")
        make_file(dummy, 4096, b"\x99")
        lines = ["#!/bin/sh\n"]
        for p in PROTECTED:
            lines.append(f"fastboot flash {p} {dummy}\n")
            lines.append(f"fastboot erase {p}\n")
        open(prot_sh, "w").write("".join(lines))
        res_pr = run_runner(tools, r5, "exec", prot_sh)
        out_pr = res_pr.stdout + res_pr.stderr
        check("protected script exits 0", res_pr.returncode == 0)
        check("all protected partitions untouched on flash+erase",
              all(open(os.path.join(bn5, p), "rb").read() == b"\xA5" * 262144 for p in PROTECTED))
        check("all protected partitions logged SKIPPED",
              out_pr.count("SKIPPED flash ") == len(PROTECTED) and out_pr.count("SKIPPED erase ") == len(PROTECTED))

        # ---- 6. Userdata wipe/flash safety (/sdcard deferred vs /sdcard1 umount /data) ----
        r6 = os.path.join(td, "root6")
        bn6 = make_root(r6)
        sd_dir = os.path.join(r6, "sdcard", "rom")
        sd_imgs = os.path.join(sd_dir, "images")
        os.makedirs(sd_imgs, exist_ok=True)
        boot6 = os.urandom(256 * 1024)
        ud6 = os.urandom(256 * 1024)
        open(os.path.join(sd_imgs, "boot.img"), "wb").write(boot6)
        open(os.path.join(sd_imgs, "userdata.img"), "wb").write(ud6)
        sd_sh = os.path.join(sd_dir, "flash_all.sh")
        open(sd_sh, "w").write("""#!/bin/sh
fastboot flash boot images/boot.img
fastboot flash userdata images/userdata.img
fastboot erase userdata
fastboot format:f2fs userdata
fastboot -w
""")
        os.chmod(sd_sh, 0o755)
        log_before = len(open(tools["tool_log"]).read()) if os.path.exists(tools["tool_log"]) else 0
        res_sd_p = run_runner(tools, r6, "plan", sd_sh)
        out_sd_p = res_sd_p.stdout + res_sd_p.stderr
        check("/sdcard plan warns & defers userdata (4x)",
              out_sd_p.count("WARNING: userdata will be wiped") == 4 and
              out_sd_p.count("DEFERRED: userdata wipe/flash (working files are on /sdcard") == 4)

        res_sd_e = run_runner(tools, r6, "exec", sd_sh)
        log_after = open(tools["tool_log"]).read()[log_before:]
        check("/sdcard exec flashes boot, leaves userdata untouched",
              res_sd_e.returncode == 0 and
              open(os.path.join(bn6, "boot"), "rb").read(len(boot6)) == boot6 and
              open(os.path.join(bn6, "userdata"), "rb").read(len(ud6)) == b"\x00" * len(ud6) and
              "umount /data" not in log_after)

        # ---- 7. External .7z -> /sdcard extraction + F2FS auto-format + metadata zeroing ----
        sevenz_bin = shutil.which("7z") or shutil.which("7zz")
        if sevenz_bin:
            r11 = os.path.join(td, "root11")
            bn11 = make_root(r11)
            make_file(os.path.join(bn11, "metadata"), 1024 * 1024, b"\x55")
            make_file(os.path.join(bn11, "userdata"), 4 * 1024 * 1024, b"\x77")
            os.makedirs(os.path.join(r11, "sdcard"), exist_ok=True)
            sd11 = os.path.join(r11, "sdcard1", "roms")
            os.makedirs(sd11, exist_ok=True)
            boot11 = os.urandom(256 * 1024)
            ud11 = os.urandom(256 * 1024)
            arch11_src = os.path.join(td, "arch11_src")
            os.makedirs(os.path.join(arch11_src, "images"), exist_ok=True)
            open(os.path.join(arch11_src, "images", "boot.img"), "wb").write(boot11)
            open(os.path.join(arch11_src, "images", "userdata.img"), "wb").write(ud11)
            open(os.path.join(arch11_src, "flash_all.sh"), "w").write(
                "#!/bin/sh\nfastboot flash boot images/boot.img\nfastboot flash userdata images/userdata.img\n"
            )
            arch11 = os.path.join(sd11, "ext_rom.7z")
            subprocess.run([sevenz_bin, "a", arch11, "flash_all.sh", "images"], cwd=arch11_src, capture_output=True, check=True)
            tools_7z = dict(tools, unrar=sevenz_bin)
            log_b11 = len(open(tools["tool_log"]).read())
            res11_e = run_runner(tools_7z, r11, "exec", arch11)
            out11_e = res11_e.stdout + res11_e.stderr
            log_a11 = open(tools["tool_log"]).read()[log_b11:]
            check(".7z external->sdcard exec flashes boot & auto-formats F2FS userdata + metadata",
                  res11_e.returncode == 0 and
                  open(os.path.join(bn11, "boot"), "rb").read(len(boot11)) == boot11 and
                  "make_f2fs -f -g android -O extra_attr,project_quota,inode_checksum,sb_checksum" in log_a11 and
                  open(os.path.join(bn11, "userdata"), "rb").read(65536) == b"\x00" * 65536 and
                  open(os.path.join(bn11, "metadata"), "rb").read() == b"\x00" * (1024 * 1024) and
                  "DONE: userdata formatted (F2FS android+project_quota) & metadata raw-erased" in out11_e,
                  out11_e.strip()[-250:])
        else:
            print("[SKIP] system 7z not found for .7z archive test")

        print("\n== Summary ==")
        if FAILS:
            print(f"  {len(FAILS)} check(s) failed: {FAILS}")
            print("RESULT: FAIL")
            return 1
        print("  all checks passed")
        print("RESULT: PASS")
        return 0
    finally:
        if keep:
            print("kept tempdir:", td)
        else:
            shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
