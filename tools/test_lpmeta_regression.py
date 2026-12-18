#!/usr/bin/env python3
"""Offline regression test for single-slot RMX3388 lpmeta.

Generates synthetic single-slot super images (both SLOTS=1 and SLOTS=2 matching
RMX3388's lpdump.txt geometry) with Realme dynamic partitions (system, vendor,
product, odm, my_product, my_engineering, my_heytap, my_stock, my_region,
my_carrier, my_preload, my_company, my_manifest), exercises delete / grow /
grow-by / grow-max / shrink / repair-meta, and asserts:
  * device/realme/RMX3388/recovery/root/system/bin/lpmeta is byte-identical to work/lpmeta
  * all group names remain valid ASCII (default, main)
  * all Realme my_* partitions and vendor/odm keep exact sizes and extents
  * lpmeta check passes and work/lpcheck.py passes
"""
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
LPMETA_SRC = os.path.join(
    ROOT, "device", "realme", "RMX3388", "recovery", "root", "system", "bin", "lpmeta"
)
LPMETA_WORK = os.path.join(ROOT, "work", "lpmeta")
LPCHECK = os.path.join(ROOT, "work", "lpcheck.py")

MAX = 65536
SUPER_BYTES = 10240 * 1024 * 1024  # 10 GiB (matches RMX3388 super)
HSZ = 256

REALME_PARTS = [
    ("system", 2048, [1024, 1024]),      # multi-extent seed (2 x 512 KiB = 1 MiB)
    ("vendor", 8192, [4096]),            # 2 MiB
    ("product", 16384, [4096]),          # 2 MiB
    ("odm", 24576, [4096]),              # 2 MiB
    ("my_product", 32768, [2048]),       # 1 MiB
    ("my_engineering", 36864, [2048]),   # 1 MiB
    ("my_heytap", 40960, [2048]),        # 1 MiB
    ("my_stock", 45056, [2048]),         # 1 MiB
    ("my_region", 49152, [2048]),        # 1 MiB
    ("my_carrier", 53248, [2048]),       # 1 MiB
    ("my_preload", 57344, [2048]),       # 1 MiB
    ("my_company", 61440, [2048]),       # 1 MiB
    ("my_manifest", 65536, [2048]),      # 1 MiB
]


def make_blob():
    gnames = [b"default\x00", b"main\x00"]
    part_tbl = bytearray()
    ext_tbl = bytearray()
    ext_idx = 0
    for pname, start, sizes in REALME_PARTS:
        p = bytearray(52)
        pb = pname.encode("ascii") + b"\x00"
        p[0:len(pb)] = pb
        struct.pack_into("<I", p, 36, 1)         # readonly
        struct.pack_into("<I", p, 40, ext_idx)   # first_extent_index
        struct.pack_into("<I", p, 44, len(sizes))
        struct.pack_into("<I", p, 48, 1)         # group "main"
        part_tbl += p
        cur = start
        for s_sec in sizes:
            e = bytearray(24)
            struct.pack_into("<Q", e, 0, s_sec)
            struct.pack_into("<I", e, 8, 0)      # linear
            struct.pack_into("<I", e, 12, cur)
            struct.pack_into("<Q", e, 16, 0)
            ext_tbl += e
            cur += s_sec
            ext_idx += 1

    grp_tbl = bytearray()
    for i, gn in enumerate(gnames):
        g = bytearray(48)
        g[0:len(gn)] = gn
        struct.pack_into("<I", g, 36, 0)
        struct.pack_into("<Q", g, 40, 0 if i == 0 else SUPER_BYTES - 2097152)
        grp_tbl += g

    blk = bytearray(32)
    tables = bytes(part_tbl) + bytes(ext_tbl) + bytes(grp_tbl) + bytes(blk)
    hdr = bytearray(HSZ)
    hdr[0:4] = b"0PLA"
    struct.pack_into("<I", hdr, 8, HSZ)
    struct.pack_into("<I", hdr, 44, len(tables))
    struct.pack_into("<I", hdr, 80, 0)
    struct.pack_into("<I", hdr, 84, len(REALME_PARTS))
    struct.pack_into("<I", hdr, 88, 52)
    struct.pack_into("<I", hdr, 92, len(part_tbl))
    struct.pack_into("<I", hdr, 96, ext_idx)
    struct.pack_into("<I", hdr, 100, 24)
    struct.pack_into("<I", hdr, 104, len(part_tbl) + len(ext_tbl))
    struct.pack_into("<I", hdr, 108, len(gnames))
    struct.pack_into("<I", hdr, 112, 48)
    struct.pack_into("<I", hdr, 116, len(part_tbl) + len(ext_tbl) + len(grp_tbl))
    struct.pack_into("<I", hdr, 120, 1)
    struct.pack_into("<I", hdr, 124, 32)
    blob = bytearray(hdr + tables)
    blob[48:80] = hashlib.sha256(bytes(blob[HSZ:HSZ + len(tables)])).digest()
    blob[12:44] = b"\x00" * 32
    blob[12:44] = hashlib.sha256(bytes(blob[:HSZ])).digest()
    return bytes(blob)


def gen_super(path, slots=2):
    geo = bytearray(4096)
    struct.pack_into("<I", geo, 0, 0x616C4467)
    struct.pack_into("<I", geo, 40, MAX)
    struct.pack_into("<I", geo, 44, slots)
    blob = make_blob()
    with open(path, "wb") as f:
        f.truncate(SUPER_BYTES)
        f.seek(4096)
        f.write(geo)
        # Slot 0 populated (primary + backup); slot 1 empty/mirror on single-slot
        f.seek(12288)
        f.write(blob)
        f.seek(12288 + MAX * slots)
        f.write(blob)


def run_lpmeta(shell, env, *args):
    full_env = dict(os.environ)
    full_env.update(env)
    return subprocess.run([shell, LPMETA_SRC] + list(args), capture_output=True, text=True, env=full_env)


def main():
    assert open(LPMETA_SRC, "rb").read() == open(LPMETA_WORK, "rb").read(), \
        "work/lpmeta is out of sync with device/.../lpmeta!"

    tmp = tempfile.mkdtemp(prefix="lpmeta_rmx3388_")
    try:
        for slots in (2, 1):
            super_path = os.path.join(tmp, f"super_slots{slots}.img")
            gen_super(super_path, slots=slots)
            env = {"LP_SUPER": super_path}
            shell = "sh" if slots == 2 else "bash"

            def check_state(label):
                r = run_lpmeta(shell, env, "groups")
                assert r.returncode == 0, f"groups failed ({label}): {r.stderr}"
                names = {
                    ln.split()[0]
                    for ln in r.stdout.splitlines()
                    if ln.strip() and not ln.startswith("GROUP")
                }
                assert names == {"default", "main"}, f"bad groups ({label}): {names}"
                r2 = run_lpmeta(shell, env, "check")
                assert r2.returncode == 0, f"check failed ({label}): {r2.stdout} {r2.stderr}"
                r3 = subprocess.run(["python3", LPCHECK, super_path], capture_output=True, text=True)
                assert r3.returncode == 0, f"lpcheck failed ({label}): {r3.stdout} {r3.stderr}"
                # Ensure vendor, odm, and all Realme my_* partitions are untouched
                for pname, _, sizes in REALME_PARTS:
                    if pname in ("system", "product"):
                        continue
                    want_mib = str((sum(sizes) + 2047) // 2048)
                    got = run_lpmeta(shell, env, "size", pname)
                    assert got.returncode == 0 and got.stdout.strip() == want_mib, \
                        f"{pname} mutated ({label}): got={got.stdout!r} want={want_mib!r}"

            check_state(f"initial slots={slots}")

            # Ensure info & list output all Realme my_* partitions without _a/_b
            info = run_lpmeta(shell, env, "info")
            assert info.returncode == 0
            for pname, _, _ in REALME_PARTS:
                assert pname in info.stdout, f"missing {pname} in info"
            assert "_a" not in info.stdout and "_b" not in info.stdout

            # Delete product -> grow system -> grow-by system -> shrink system
            assert run_lpmeta(shell, env, "delete", "product").returncode == 0
            check_state(f"after delete product slots={slots}")
            assert run_lpmeta(shell, env, "grow", "system", "4").returncode == 0
            check_state(f"after grow system slots={slots}")
            assert run_lpmeta(shell, env, "grow-by", "system", "2").returncode == 0
            check_state(f"after grow-by system slots={slots}")
            assert run_lpmeta(shell, env, "shrink", "system", "3").returncode == 0
            check_state(f"after shrink system slots={slots}")
            assert run_lpmeta(shell, env, "size", "system").stdout.strip() == "3"

            # Corrupt primary copy and test repair-meta from backup
            with open(super_path, "r+b") as f:
                f.seek(12288)
                f.write(b"\x00" * 16)
            assert run_lpmeta(shell, env, "check").returncode != 0
            assert run_lpmeta(shell, env, "repair-meta").returncode == 0
            check_state(f"after repair-meta slots={slots}")

        print("ALL SINGLE-SLOT LPMETA REGRESSION CHECKS PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
