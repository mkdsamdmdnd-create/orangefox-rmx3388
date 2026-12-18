#!/usr/bin/env python3
"""Offline regression suite for single-slot RMX3388 One-Tap GSI Flash (gsi_flash.sh).

Verifies:
  1. probe detection (raw ext4, Android sparse, .img.gz vs non-GSI boot/my_product/lk/.tar.gz/vendor-labeled)
  2. super resize with optional product reclamation while preserving vendor, odm, and all Realme my_* partitions
  3. status_fd protocol ("progress 1.0 0" before monotonic "set_progress" to "1.0000")
  4. strict safety order: wipe never runs if write or ext4 verification fails
  5. single-slot vbmeta/vbmeta_system/vbmeta_vendor flags=3 patching + F2FS format + metadata raw erase
  6. vbmeta-flash.sh safety allowlist (refuses /lk, /preloader, /seccfg, /dev/block/by-name/lk)
"""

import gzip
import hashlib
import os
import re
import shutil
import struct
import subprocess
import tempfile
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
GSI_SCRIPT = os.path.join(REPO_ROOT, "device", "realme", "RMX3388", "recovery", "root", "system", "bin", "gsi_flash.sh")
LPMETA_SCRIPT = os.path.join(REPO_ROOT, "device", "realme", "RMX3388", "recovery", "root", "system", "bin", "lpmeta")
VBMETA_SCRIPT = os.path.join(REPO_ROOT, "device", "realme", "RMX3388", "recovery", "root", "system", "bin", "vbmeta-flash.sh")
FF_SRC = os.path.join(REPO_ROOT, "device", "realme", "RMX3388", "tools", "flash_folder.c")

MAX_META = 65536
HSZ = 256


def make_ext4_img(size_bytes: int, fill: int = 0x33) -> bytes:
    buf = bytearray([fill]) * size_bytes
    struct.pack_into("<H", buf, 1080, 0xEF53)
    return bytes(buf)


def make_sparse_raw(raw: bytes, blk_sz: int = 4096) -> bytes:
    assert len(raw) % blk_sz == 0
    total_blks = len(raw) // blk_sz
    hdr = struct.pack("<IHHHHIIII", 0xED26FF3A, 1, 0, 28, 12, blk_sz, total_blks, 1, 0)
    ch = struct.pack("<HHII", 0xCAC1, 0, total_blks, 12 + len(raw))
    return hdr + ch + raw


def make_avb_vbmeta(flags: int = 0, size: int = 65536) -> bytes:
    buf = bytearray(size)
    auth_sz = 128
    aux_sz = 128
    buf[0:4] = b"AVB0"
    struct.pack_into(">QQIQQ", buf, 12, auth_sz, aux_sz, 2, 0, 32)
    struct.pack_into(">I", buf, 120, flags)
    buf[256 + auth_sz : 256 + auth_sz + aux_sz] = b"\xC3" * aux_sz
    digest = hashlib.sha256(buf[:256] + buf[256 + auth_sz : 256 + auth_sz + aux_sz]).digest()
    buf[256 : 256 + 32] = digest
    return bytes(buf)


def make_slot_blob(total_mib: int, parts_spec: list) -> bytes:
    gnames = [b"default\x00", b"main\x00"]
    part_tbl = bytearray()
    ext_tbl = bytearray()
    ext_idx = 0
    for name, st_mib, sz_mib in parts_spec:
        nm = name.encode()[:36]
        p = bytearray(52)
        p[0 : len(nm)] = nm
        struct.pack_into("<I", p, 36, 1)
        struct.pack_into("<I", p, 40, ext_idx)
        n_ext = 1 if sz_mib > 0 else 0
        struct.pack_into("<I", p, 44, n_ext)
        struct.pack_into("<I", p, 48, 1)
        part_tbl += p
        if n_ext:
            e = bytearray(24)
            struct.pack_into("<Q", e, 0, sz_mib * 2048)
            struct.pack_into("<I", e, 8, 0)
            struct.pack_into("<I", e, 12, st_mib * 2048)
            struct.pack_into("<Q", e, 16, 0)
            ext_tbl += e
            ext_idx += 1

    grp_tbl = bytearray()
    for i, gn in enumerate(gnames):
        g = bytearray(48)
        g[0 : len(gn)] = gn
        struct.pack_into("<Q", g, 40, 0 if i != 1 else (total_mib - 2) * 1024 * 1024)
        grp_tbl += g

    blk = bytearray(32)
    tables = bytes(part_tbl) + bytes(ext_tbl) + bytes(grp_tbl) + bytes(blk)
    hdr = bytearray(HSZ)
    hdr[0:4] = b"0PLA"
    struct.pack_into("<I", hdr, 8, HSZ)
    struct.pack_into("<I", hdr, 44, len(tables))
    struct.pack_into("<I", hdr, 80, 0)
    struct.pack_into("<I", hdr, 84, len(parts_spec))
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
    blob[48:80] = hashlib.sha256(bytes(blob[HSZ : HSZ + len(tables)])).digest()
    blob[12:44] = b"\x00" * 32
    blob[12:44] = hashlib.sha256(bytes(blob[:HSZ])).digest()
    return bytes(blob)


def build_super_img(path: str, total_mib: int, slot0: list, slots: int = 2) -> None:
    geo = bytearray(4096)
    struct.pack_into("<I", geo, 0, 0x616C4467)
    struct.pack_into("<I", geo, 40, MAX_META)
    struct.pack_into("<I", geo, 44, slots)
    b0 = make_slot_blob(total_mib, slot0)
    with open(path, "wb") as f:
        f.truncate(total_mib * 1024 * 1024)
        f.seek(4096)
        f.write(geo)
        f.seek(12288)
        f.write(b0)
        f.seek(12288 + MAX_META * slots)
        f.write(b0)


class GsiFlashSingleSlotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmpdir = tempfile.mkdtemp(prefix="test_gsi_rmx3388_")
        cls.ff_bin = os.path.join(cls.tmpdir, "flash_folder")
        res = subprocess.run(
            ["clang", "-DFF_HOST", "-O2", "-Wall", "-Wextra", "-Werror", "-o", cls.ff_bin, FF_SRC],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            raise RuntimeError(f"flash_folder compile failed:\n{res.stderr}")
        cls.has_7z = shutil.which("7zz") or shutil.which("7z")

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def _make_mock_env(self, tag: str, total_mib: int, parts_spec: list):
        cdir = os.path.join(self.tmpdir, tag)
        root = os.path.join(cdir, "root")
        bins = os.path.join(cdir, "bins")
        log_f = os.path.join(cdir, "calls.log")
        os.makedirs(os.path.join(root, "proc"), exist_ok=True)
        os.makedirs(os.path.join(root, "dev", "block", "by-name"), exist_ok=True)
        os.makedirs(os.path.join(root, "dev", "block", "mapper"), exist_ok=True)
        os.makedirs(os.path.join(root, "sdcard"), exist_ok=True)
        os.makedirs(os.path.join(root, "sdcard1"), exist_ok=True)
        os.makedirs(bins, exist_ok=True)

        with open(os.path.join(root, "proc", "cmdline"), "w") as f:
            f.write("bootopt=64S3,32N2,64N2 buildvariant=user\n")
        with open(os.path.join(root, "proc", "mounts"), "w") as f:
            f.write("tmpfs /tmp tmpfs rw 0 0\n")

        super_p = os.path.join(root, "dev", "block", "by-name", "super")
        build_super_img(super_p, total_mib, parts_spec, slots=2)

        for p, st_mib, sz_mib in parts_spec:
            if sz_mib > 0:
                mp = os.path.join(root, "dev", "block", "mapper", p)
                with open(mp, "wb") as f:
                    f.truncate(sz_mib * 1024 * 1024)
        for vp in ("vbmeta", "vbmeta_system", "vbmeta_vendor"):
            with open(os.path.join(root, "dev", "block", "by-name", vp), "wb") as f:
                f.write(make_avb_vbmeta(0))

        with open(os.path.join(root, "dev", "block", "by-name", "userdata"), "wb") as f:
            f.write(b"\xA5" * (16 * 1024 * 1024))
        with open(os.path.join(root, "dev", "block", "by-name", "metadata"), "wb") as f:
            f.write(b"\x5A" * (16 * 1024 * 1024))
        with open(os.path.join(root, "dev", "block", "by-name", "lk"), "wb") as f:
            f.write(b"\x4C" * 65536)

        dmctl_bin = os.path.join(bins, "partdmctl")
        with open(dmctl_bin, "w") as f:
            f.write(
                f"""#!/usr/bin/env python3
import os, sys
with open({log_f!r}, "a") as lf:
    lf.write("DMCTL " + " ".join(sys.argv[1:]) + "\\n")
cmd = sys.argv[1] if len(sys.argv) > 1 else ""
if cmd == "map" and len(sys.argv) >= 5:
    name = sys.argv[2]
    total_sec = sum(int(spec.rsplit(":", 2)[2]) for spec in sys.argv[4:])
    mp = os.path.join({root!r}, "dev", "block", "mapper", name)
    with open(mp, "r+b" if os.path.exists(mp) else "wb") as out:
        out.truncate(total_sec * 512)
sys.exit(0)
"""
            )
        os.chmod(dmctl_bin, 0o755)

        f2fs_bin = os.path.join(bins, "make_f2fs")
        with open(f2fs_bin, "w") as f:
            f.write(f"#!/bin/sh\necho \"MAKEF2FS $*\" >> {log_f!r}\nexit 0\n")
        os.chmod(f2fs_bin, 0o755)

        env = os.environ.copy()
        env["GSI_ROOT"] = root
        env["LPMETA_BIN"] = LPMETA_SCRIPT
        env["VBMETA_BIN"] = VBMETA_SCRIPT
        env["FF_BIN"] = self.ff_bin
        env["DMCTL_BIN"] = dmctl_bin
        env["DMREMOVE_BIN"] = os.path.join(bins, "none")
        env["MAKEF2FS_BIN"] = f2fs_bin
        env["BLKDISCARD_BIN"] = os.path.join(bins, "none")
        env["UMOUNT_BIN"] = "true"
        if self.has_7z:
            env["SEVENZ_BIN"] = self.has_7z
        return cdir, root, log_f, env

    def test_probe_detection_and_rejections(self) -> None:
        cdir = os.path.join(self.tmpdir, "probe")
        os.makedirs(cdir, exist_ok=True)
        gsi_raw = os.path.join(cdir, "Lineage21-gsi.img")
        with open(gsi_raw, "wb") as f:
            f.write(make_ext4_img(2 * 1024 * 1024))

        gsi_sparse = os.path.join(cdir, "PixelOS_gsi.img")
        with open(gsi_sparse, "wb") as f:
            f.write(make_sparse_raw(make_ext4_img(1024 * 1024)))

        boot_img = os.path.join(cdir, "boot.img")
        with open(boot_img, "wb") as f:
            f.write(b"ANDROID!" + b"\x00" * 4096)

        my_prod = os.path.join(cdir, "my_product.img")
        with open(my_prod, "wb") as f:
            f.write(make_ext4_img(2 * 1024 * 1024))

        bad_img = os.path.join(cdir, "corrupt_gsi.img")
        with open(bad_img, "wb") as f:
            f.write(b"\x00" * (2 * 1024 * 1024))

        gz_img = os.path.join(cdir, "GSI.img.gz")
        with gzip.open(gz_img, "wb") as f:
            f.write(make_ext4_img(1024 * 1024))

        self.assertNotEqual(subprocess.run(["sh", GSI_SCRIPT, "probe", gsi_raw]).returncode, 0)
        self.assertNotEqual(subprocess.run(["sh", GSI_SCRIPT, "probe", gz_img]).returncode, 0)

        big_sparse = os.path.join(cdir, "BigSparseGSI.img")
        with open(big_sparse, "wb") as f:
            hdr = struct.pack("<IHHHHIIII", 0xED26FF3A, 1, 0, 28, 12, 4096, 150000, 1, 0)
            ch = struct.pack("<HHII", 0xCAC1, 0, 1, 12 + 4096)
            f.write(hdr + ch + make_ext4_img(4096))
        self.assertEqual(subprocess.run(["sh", GSI_SCRIPT, "probe", big_sparse]).returncode, 0)

        vendor_ext4 = bytearray(make_ext4_img(2 * 1024 * 1024))
        vendor_ext4[1160:1168] = b"/vendor\x00"
        vendor_labeled = os.path.join(cdir, "renamed_part.img")
        with open(vendor_labeled, "wb") as f:
            f.write(vendor_ext4)

        tar_gz = os.path.join(cdir, "logs.tar.gz")
        with gzip.open(tar_gz, "wb") as f:
            f.write(b"not an image" * 100)

        env = os.environ.copy()
        env["GSI_MIN_BYTES"] = str(1024 * 1024)
        self.assertEqual(subprocess.run(["sh", GSI_SCRIPT, "probe", gsi_raw], env=env).returncode, 0)
        self.assertEqual(subprocess.run(["sh", GSI_SCRIPT, "probe", gsi_sparse], env=env).returncode, 0)
        self.assertEqual(subprocess.run(["sh", GSI_SCRIPT, "probe", gz_img], env=env).returncode, 0)
        self.assertNotEqual(subprocess.run(["sh", GSI_SCRIPT, "probe", my_prod], env=env).returncode, 0)
        self.assertNotEqual(subprocess.run(["sh", GSI_SCRIPT, "probe", vendor_labeled], env=env).returncode, 0)
        self.assertNotEqual(subprocess.run(["sh", GSI_SCRIPT, "probe", tar_gz], env=env).returncode, 0)
        self.assertNotEqual(subprocess.run(["sh", GSI_SCRIPT, "probe", boot_img], env=env).returncode, 0)
        self.assertNotEqual(subprocess.run(["sh", GSI_SCRIPT, "probe", bad_img], env=env).returncode, 0)
        self.assertNotEqual(subprocess.run(["sh", GSI_SCRIPT, "probe", cdir], env=env).returncode, 0)

    def test_resize_preserving_realme_my_partitions_and_wipe(self) -> None:
        parts = [
            ("system", 1, 2),
            ("vendor", 3, 2),
            ("odm", 5, 2),
            ("my_product", 7, 1),
            ("my_stock", 8, 1),
            ("my_heytap", 9, 1),
            ("product", 10, 8),
        ]
        cdir, root, log_f, env = self._make_mock_env("grow_flash", 20, parts)

        gsi_raw = make_ext4_img(10 * 1024 * 1024, fill=0x7B)
        gsi_path = os.path.join(root, "sdcard1", "RMX3388_gsi.img")
        with open(gsi_path, "wb") as f:
            f.write(gsi_raw)

        r_fd, w_fd = os.pipe()
        cmd = ["sh", GSI_SCRIPT, f"--status_fd={w_fd}", "flash", gsi_path, "1", "1", "0"]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(w_fd,), env=env)
        os.close(w_fd)
        pipe_bytes = b""
        while True:
            b = os.read(r_fd, 4096)
            if not b:
                break
            pipe_bytes += b
        os.close(r_fd)
        out_b, err_b = proc.communicate(timeout=60)
        out_txt = out_b.decode()
        err_txt = err_b.decode()
        self.assertEqual(proc.returncode, 0, msg=f"STDOUT:\n{out_txt}\nSTDERR:\n{err_txt}")

        lines = [ln for ln in pipe_bytes.decode().splitlines() if ln.strip()]
        self.assertGreaterEqual(len(lines), 4, msg=lines)
        self.assertEqual(lines[0], "progress 1.0 0", msg=lines)
        vals = [float(re.match(r"^set_progress (\d\.\d{4})$", ln).group(1)) for ln in lines[1:]]
        self.assertEqual(vals[0], 0.0)
        self.assertEqual(vals[-1], 1.0)
        for p, c in zip(vals, vals[1:]):
            self.assertGreater(c, p, msg=vals)

        sys_dev = os.path.join(root, "dev", "block", "mapper", "system")
        with open(sys_dev, "rb") as f:
            self.assertEqual(f.read(len(gsi_raw)), gsi_raw)

        super_p = os.path.join(root, "dev", "block", "by-name", "super")
        lp_env = os.environ.copy()
        lp_env["LP_SUPER"] = super_p
        for keep_p, want in (("vendor", "2"), ("odm", "2"), ("my_product", "1"), ("my_stock", "1"), ("my_heytap", "1")):
            self.assertEqual(subprocess.check_output(["sh", LPMETA_SCRIPT, "size", keep_p], env=lp_env, text=True).strip(), want)
        self.assertEqual(subprocess.check_output(["sh", LPMETA_SCRIPT, "size", "product"], env=lp_env, text=True).strip(), "0")
        self.assertEqual(subprocess.check_output(["sh", LPMETA_SCRIPT, "size", "system"], env=lp_env, text=True).strip(), "10")

        for vp in ("vbmeta", "vbmeta_system", "vbmeta_vendor"):
            with open(os.path.join(root, "dev", "block", "by-name", vp), "rb") as f:
                self.assertEqual(struct.unpack_from(">I", f.read(256), 120)[0], 3)

        with open(log_f) as f:
            calls = f.read()
        self.assertIn("DMCTL remove userdata", calls)
        self.assertIn("MAKEF2FS -f -g android -O extra_attr,project_quota,inode_checksum,sb_checksum", calls)
        self.assertNotIn("PAYLOAD", calls)
        with open(os.path.join(root, "dev", "block", "by-name", "metadata"), "rb") as f:
            self.assertEqual(f.read(65536), b"\x00" * 65536)

    def test_vendor_odm_and_my_partitions_protected_when_super_full(self) -> None:
        parts = [("system", 1, 2), ("vendor", 3, 4), ("odm", 7, 3), ("my_stock", 10, 2)]
        _, root, log_f, env = self._make_mock_env("full_super", 14, parts)

        gsi_path = os.path.join(root, "sdcard1", "Big_GSI.img")
        with open(gsi_path, "wb") as f:
            f.write(make_ext4_img(8 * 1024 * 1024))

        res = subprocess.run(["sh", GSI_SCRIPT, "flash", gsi_path, "1", "1", "0"], capture_output=True, text=True, env=env)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("vendor/odm/system_ext/my_* protected", res.stderr)

        super_p = os.path.join(root, "dev", "block", "by-name", "super")
        lp_env = os.environ.copy()
        lp_env["LP_SUPER"] = super_p
        self.assertEqual(subprocess.check_output(["sh", LPMETA_SCRIPT, "size", "vendor"], env=lp_env, text=True).strip(), "4")
        self.assertEqual(subprocess.check_output(["sh", LPMETA_SCRIPT, "size", "odm"], env=lp_env, text=True).strip(), "3")
        self.assertEqual(subprocess.check_output(["sh", LPMETA_SCRIPT, "size", "my_stock"], env=lp_env, text=True).strip(), "2")
        self.assertFalse(os.path.exists(log_f))

    def test_wipe_never_runs_if_verify_fails(self) -> None:
        parts = [("system", 1, 4), ("vendor", 5, 2)]
        _, root, log_f, env = self._make_mock_env("bad_ext4", 12, parts)

        bad_sparse = make_sparse_raw(b"\x00" * (2 * 1024 * 1024))
        gsi_path = os.path.join(root, "sdcard1", "BadPayload_gsi.img")
        with open(gsi_path, "wb") as f:
            f.write(bad_sparse)

        res = subprocess.run(["sh", GSI_SCRIPT, "flash", gsi_path, "1", "1", "0"], capture_output=True, text=True, env=env)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("ext4 magic missing", res.stderr)
        with open(os.path.join(root, "dev", "block", "by-name", "userdata"), "rb") as f:
            self.assertEqual(f.read(4096), b"\xA5" * 4096)
        with open(os.path.join(root, "dev", "block", "by-name", "metadata"), "rb") as f:
            self.assertEqual(f.read(4096), b"\x5A" * 4096)
        if os.path.exists(log_f):
            with open(log_f) as f:
                self.assertNotIn("MAKEF2FS", f.read())

    def test_gz_extract_and_nowipe_toggles_and_vbmeta_allowlist(self) -> None:
        parts = [("system", 1, 4), ("vendor", 5, 2)]
        _, root, _, env = self._make_mock_env("gz_nowipe", 12, parts)

        raw = make_ext4_img(2 * 1024 * 1024, fill=0x44)
        gz_path = os.path.join(root, "sdcard1", "GSI_Single.img.gz")
        with gzip.open(gz_path, "wb") as f:
            f.write(raw)

        plan = subprocess.run(["sh", GSI_SCRIPT, "plan", gz_path], capture_output=True, text=True, env=env)
        self.assertEqual(plan.returncode, 0, msg=plan.stderr)
        self.assertIn("Target: system", plan.stdout)
        self.assertIn("vendor=2 MiB", plan.stdout)

        res = subprocess.run(["sh", GSI_SCRIPT, "flash", gz_path, "0", "0", "0"], capture_output=True, text=True, env=env)
        self.assertEqual(res.returncode, 0, msg=res.stderr)
        with open(os.path.join(root, "dev", "block", "mapper", "system"), "rb") as f:
            self.assertEqual(f.read(len(raw)), raw)
        with open(os.path.join(root, "dev", "block", "by-name", "vbmeta"), "rb") as f:
            self.assertEqual(struct.unpack_from(">I", f.read(256), 120)[0], 0)
        with open(os.path.join(root, "dev", "block", "by-name", "userdata"), "rb") as f:
            self.assertEqual(f.read(4096), b"\xA5" * 4096)
        self.assertFalse(any(n.startswith(".ofox_extract_gsi_") for n in os.listdir(os.path.join(root, "sdcard"))))

        # vbmeta-flash.sh strictly refuses /lk and /dev/block/by-name/lk
        vb_env = os.environ.copy()
        vb_env["VB_ROOT"] = root
        dummy_vb = os.path.join(root, "sdcard", "vb.img")
        with open(dummy_vb, "wb") as f:
            f.write(make_avb_vbmeta(0))
        for bad_tgt in ("/lk", "/preloader", "/seccfg", "/dev/block/by-name/lk"):
            r_bad = subprocess.run(["sh", VBMETA_SCRIPT, bad_tgt, os.path.dirname(dummy_vb), "vb.img"], capture_output=True, text=True, env=vb_env)
            self.assertNotEqual(r_bad.returncode, 0)
        with open(os.path.join(root, "dev", "block", "by-name", "lk"), "rb") as f:
            self.assertEqual(f.read(), b"\x4C" * 65536)


if __name__ == "__main__":
    unittest.main(verbosity=2)
