#!/usr/bin/env python3
"""Offline regression suite for RMX3388 OrangeFox fox_12.1 device tree & tooling."""
import gzip
import hashlib
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import unittest

import yaml

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(TOOLS_DIR, ".."))
DT_DIR = os.path.join(REPO_ROOT, "device", "realme", "RMX3388")
BIN_DIR = os.path.join(DT_DIR, "recovery", "root", "system", "bin")
WORK_DIR = os.path.join(REPO_ROOT, "work")

sys.path.insert(0, WORK_DIR)
import repack_rmx3388  # noqa: E402
import verify_rmx3388  # noqa: E402

SUPER_LOGICAL_PARTS = (
    "system",
    "vendor",
    "product",
    "odm",
    "my_product",
    "my_engineering",
    "my_heytap",
    "my_stock",
    "my_region",
    "my_carrier",
    "my_preload",
    "my_company",
    "my_manifest",
)

SHELL_SCRIPTS = (
    "lpmeta",
    "lpfix.sh",
    "vbmeta-flash.sh",
    "fb_script_runner.sh",
    "fb_shim",
    "gsi_flash.sh",
    "format-data.sh",
    "formatdata.sh",
    "ofox_touchfix.sh",
    "ofox_tee.sh",
)

PREBUILT_ELFS = (
    "partdmctl",
    "dmremove",
    "flash_folder",
    "7zz",
)


def _read(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def _make_synthetic_boot_v2(path, entries, kaddr=0x40080000, raddr=0x51100000,
                            tags=0x47c80000, dtb_addr=0x47c80000, pagesize=2048):
    kernel = b"\x00\x00\xa0\xe1" * 128
    cpio = repack_rmx3388._build_cpio(entries)
    ramdisk = gzip.compress(cpio, mtime=0)
    second = b""
    rec_dtbo = b"DTBO_TEST" * 64
    dtb = b"\xd0\x0d\xfe\xed" + b"\x00" * 508

    def _pad(b):
        rem = len(b) % pagesize
        return b + (b"\x00" * (pagesize - rem) if rem else b"")

    def _align(v):
        return ((v + pagesize - 1) // pagesize) * pagesize

    dtbo_off = pagesize + _align(len(kernel)) + _align(len(ramdisk)) + _align(len(second))
    hdr = bytearray(pagesize)
    struct.pack_into(
        "<8s10I",
        hdr,
        0,
        b"ANDROID!",
        len(kernel),
        kaddr,
        len(ramdisk),
        raddr,
        len(second),
        0,
        tags,
        pagesize,
        2,  # hdr_version
        (11 << 25) | 0x165,
    )
    cmdline = b"bootopt=64S3,32N2,64N2 buildvariant=user"
    hdr[64:64 + len(cmdline)] = cmdline
    struct.pack_into("<IQI", hdr, 1632, len(rec_dtbo), dtbo_off, 1660)
    struct.pack_into("<IQ", hdr, 1648, len(dtb), dtb_addr)
    hdr[576:608] = repack_rmx3388._compute_boot_id(2, kernel, ramdisk, second, rec_dtbo, dtb)

    with open(path, "wb") as f:
        f.write(hdr)
        f.write(_pad(kernel))
        f.write(_pad(ramdisk))
        f.write(_pad(rec_dtbo))
        f.write(_pad(dtb))


class TestRMX3388OrangeFox(unittest.TestCase):
    def test_board_config_and_mk_hygiene(self):
        board_cfg = _read(os.path.join(DT_DIR, "BoardConfig.mk"))
        required_tokens = (
            "BOARD_RECOVERYIMAGE_PARTITION_SIZE := 134217728",
            "BOARD_SUPER_PARTITION_SIZE := 10737418240",
            "BOARD_SUPER_PARTITION_GROUPS := main",
            "BOARD_MAIN_SIZE := 10735321088",
            "TARGET_OTA_ASSERT_DEVICE := RMX3388,RE54F3L1,oppo6833",
            "BOARD_BOOTIMG_HEADER_VERSION := 2",
            "BOARD_KERNEL_BASE := 0x40000000",
            "BOARD_KERNEL_OFFSET := 0x00080000",
            "BOARD_KERNEL_PAGESIZE := 2048",
            "BOARD_RAMDISK_OFFSET := 0x11100000",
            "BOARD_KERNEL_TAGS_OFFSET := 0x07c80000",
            "BOARD_DTB_OFFSET := 0x07c80000",
            "TW_THEME := portrait_hdpi",
            "TW_MAX_BRIGHTNESS := 4095",
            "TW_DEFAULT_BRIGHTNESS := 2048",
            "TW_INCLUDE_CRYPTO := true",
            "TW_INCLUDE_CRYPTO_FBE := true",
            "TW_INCLUDE_FBE_METADATA_DECRYPT := true",
        )
        for tok in required_tokens:
            self.assertIn(tok, board_cfg, f"Missing in BoardConfig.mk: {tok}")

        for part in SUPER_LOGICAL_PARTS:
            self.assertRegex(
                board_cfg,
                rf"\b{re.escape(part)}\b",
                f"Logical partition {part} missing in BoardConfig.mk",
            )

        # Ensure BOARD_MAIN_PARTITION_LIST only uses AOSP-allowed names (config.mk check)
        m = re.search(
            r"BOARD_MAIN_PARTITION_LIST\s*:=\s*((?:[^\n#\\]*\\\n)*[^\n#]*)",
            board_cfg,
        )
        self.assertIsNotNone(m, "BOARD_MAIN_PARTITION_LIST missing")
        main_parts = [p for p in m.group(1).replace("\\", " ").split() if p]
        valid_aosp = {"system", "vendor", "product", "system_ext", "odm", "vendor_dlkm", "odm_dlkm"}
        self.assertTrue(
            set(main_parts).issubset(valid_aosp),
            f"Invalid AOSP partition(s) in BOARD_MAIN_PARTITION_LIST: {set(main_parts) - valid_aosp}",
        )

        # No A/B recovery-as-boot flags
        for forbidden in (
            "AB_OTA_UPDATER",
            "BOARD_USES_RECOVERY_AS_BOOT",
        ):
            for line in board_cfg.splitlines():
                active = line.split("#", 1)[0]
                self.assertNotIn(forbidden, active, f"Unexpected {forbidden} in BoardConfig.mk")

        # Audit ALL .mk files for zero FOX_* or OF_* assignments/variables
        for root, _, files in os.walk(DT_DIR):
            for fn in files:
                if not fn.endswith(".mk"):
                    continue
                path = os.path.join(root, fn)
                for lineno, line in enumerate(_read(path).splitlines(), 1):
                    active = line.split("#", 1)[0]
                    self.assertNotRegex(
                        active,
                        r"\b(?:FOX|OF)_[A-Z0-9_]+",
                        f"Found FOX_*/OF_* variable in {path}:{lineno}: {line}",
                    )

        # Verify prebuilt blobs exist and zero .img files exist under device/
        for name in ("kernel", "dtbo", "dtb/RMX3388.dtb"):
            p = os.path.join(DT_DIR, "prebuilt", name)
            self.assertTrue(os.path.isfile(p) and os.path.getsize(p) > 0, f"Missing prebuilt {p}")

        for root, _, files in os.walk(DT_DIR):
            for fn in files:
                self.assertFalse(fn.endswith(".img"), f"Tracked .img file forbidden under device/: {fn}")

        self.assertFalse(
            os.path.exists(os.path.join(DT_DIR, "tools", "Android.bp")),
            "tools/Android.bp would conflict with prebuilt binaries in recovery/root/system/bin",
        )

    def test_fox_env_scripts_and_single_slot_vars(self):
        fox_sh = os.path.join(DT_DIR, "fox_RMX3388.sh")
        vendor_sh = os.path.join(DT_DIR, "vendorsetup.sh")
        for script in (fox_sh, vendor_sh):
            raw = _read_bytes(script)
            self.assertNotIn(b"\r\n", raw, f"CRLF detected in {script}")
            for shell in ("sh", "bash"):
                res = subprocess.run([shell, "-n", script], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, f"{shell} -n failed on {script}: {res.stderr}")

        # Verify FOX_AB_DEVICE, FOX_VIRTUAL_AB_DEVICE, and obsolete OF_TARGET_DEVICES become unset even if pre-set
        probe_cmd = (
            "export FOX_AB_DEVICE=1 FOX_VIRTUAL_AB_DEVICE=1 OF_TARGET_DEVICES=old FOX_VERSION=old; "
            ". ./device/realme/RMX3388/vendorsetup.sh; "
            'printf "AB=%s\\nVAB=%s\\nMAINT=%s\\nPATCH=%s\\nOFDEV=%s\\nFOXDEV=%s\\nINST=%s\\nVAN=%s\\nVER=%s\\n" '
            '"${FOX_AB_DEVICE+SET}" "${FOX_VIRTUAL_AB_DEVICE+SET}" '
            '"$OF_MAINTAINER" "$FOX_MAINTAINER_PATCH_VERSION" '
            '"${OF_TARGET_DEVICES+SET}" "$FOX_TARGET_DEVICES" '
            '"$FOX_RECOVERY_INSTALL_PARTITION" "$FOX_VANILLA_BUILD" "${FOX_VERSION+SET}"'
        )
        res = subprocess.run(["sh", "-c", probe_cmd], cwd=REPO_ROOT, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        vals = dict(line.split("=", 1) for line in res.stdout.strip().splitlines())
        self.assertEqual(vals["AB"], "", "FOX_AB_DEVICE must be unset")
        self.assertEqual(vals["VAB"], "", "FOX_VIRTUAL_AB_DEVICE must be unset")
        self.assertEqual(vals["MAINT"], "Ayanokoji")
        self.assertEqual(vals["PATCH"], "1")
        self.assertEqual(vals["OFDEV"], "", "OF_TARGET_DEVICES is obsolete in fox_12.1 and must remain unset")
        self.assertEqual(vals["FOXDEV"], "RMX3388,RE54F3L1,oppo6833")
        self.assertEqual(vals["INST"], "/dev/block/by-name/recovery")
        self.assertEqual(vals["VAN"], "1")

        self.assertNotRegex(
            "\n".join(l.split("#", 1)[0] for l in _read(fox_sh).splitlines()),
            r"\bexport\s+FOX_VERSION\b",
            "Obsolete FOX_VERSION must not be exported",
        )

    def test_recovery_fstab_and_init_rc(self):
        fstab = _read(os.path.join(DT_DIR, "recovery.fstab"))
        active_lines = [l.strip() for l in fstab.splitlines() if l.strip() and not l.strip().startswith("#")]
        joined = "\n".join(active_lines)
        self.assertNotIn("slotselect", joined)
        self.assertNotRegex(joined, r"_(?:a|b)\b")
        self.assertNotIn("fileencryption=", joined)
        self.assertRegex(joined, re.compile(r"^/data\s+f2fs\s+/dev/block/by-name/userdata\b", re.MULTILINE))
        self.assertRegex(joined, re.compile(r"^/cache\s+ext4\s+/dev/block/by-name/cache\b", re.MULTILINE))
        self.assertRegex(joined, re.compile(r"^/metadata\s+ext4\s+/dev/block/by-name/metadata\b", re.MULTILINE))
        for p in ("/boot", "/recovery", "/dtbo", "/vbmeta", "/vbmeta_system", "/vbmeta_vendor", "/external_sd", "/usb-otg"):
            self.assertIn(p, joined)
        for part in SUPER_LOGICAL_PARTS:
            self.assertRegex(
                joined,
                re.compile(
                    rf"^/{re.escape(part)}\s+ext4\s+{re.escape(part)}\b.*logical;fsflags=ro",
                    re.MULTILINE,
                ),
            )

        rc = _read(os.path.join(DT_DIR, "recovery", "root", "init.recovery.mt6833.rc"))
        self.assertIn("sys.usb.configfs 1", rc)
        self.assertIn('sys.usb.controller "musb-hdrc"', rc)
        self.assertIn("symlink /system/bin/partdmctl /system/bin/dmctl", rc)
        self.assertIn("/sys/class/leds/lcd-backlight/brightness", rc)
        self.assertIn("start ofox_touchfix", rc)
        self.assertIn("mkdir /mnt/vendor/persist/mcRegistry 0771 system system", rc)
        self.assertIn("export LD_LIBRARY_PATH /system/lib64:/vendor/lib64:/vendor/lib64/hw:/system/lib64/hw", rc)
        self.assertIn("start ofox_tee", rc)
        self.assertIn("service ofox_tee /system/bin/ofox_tee.sh", rc)
        self.assertNotIn("ofox_diag", rc)
        for legacy in ("nvt-touch-resume", "touch_probe", "mirror_slot0", "payload_tool"):
            self.assertNotIn(legacy, rc)

        usb_rc = _read(os.path.join(DT_DIR, "recovery", "root", "init.recovery.usb.rc"))
        self.assertIn("functions/mtp.gs0", usb_rc)
        self.assertIn("idProduct 0x4ee2", usb_rc)
        self.assertIn("functions/ffs.adb", usb_rc)
        self.assertIn("functions/ffs.fastboot", usb_rc)
        self.assertIn("device/cmode 1", usb_rc)
        self.assertIn("write /config/usb_gadget/g1/os_desc/use 1", usb_rc)
        self.assertIn("write /config/usb_gadget/g1/os_desc/b_vendor_code 0x1", usb_rc)
        self.assertIn('write /config/usb_gadget/g1/os_desc/qw_sign "MSFT100"', usb_rc)
        self.assertIn(
            "symlink /config/usb_gadget/g1/configs/b.1 /config/usb_gadget/g1/os_desc/b.1",
            usb_rc,
        )
        self.assertIn("setprop sys.usb.ffs.mtp.ready 1", usb_rc)

        # Composite mtp,adb must bind MTP as f1 and ADB as f2 (Windows order)
        m = re.search(
            r"on property:sys\.usb\.ffs\.ready=1 && property:sys\.usb\.config=mtp,adb && property:sys\.usb\.configfs=1\n"
            r"((?:[ \t]+.*\n?)*)",
            usb_rc,
        )
        self.assertIsNotNone(m, "Missing mtp,adb configfs trigger block")
        block = m.group(1)
        self.assertIn(
            "symlink /config/usb_gadget/g1/functions/mtp.gs0 /config/usb_gadget/g1/configs/b.1/f1",
            block,
        )
        self.assertIn(
            "symlink /config/usb_gadget/g1/functions/ffs.adb /config/usb_gadget/g1/configs/b.1/f2",
            block,
        )
        self.assertNotIn("functions/ffs.adb /config/usb_gadget/g1/configs/b.1/f1", block)
        self.assertIn("setprop sys.usb.ffs.mtp.ready 1", block)

        # Device tree must carry the verified init.rc/prop.default overrides for CI
        init_rc = _read(os.path.join(
            DT_DIR, "recovery", "root", "system", "etc", "init", "hw", "init.rc"
        ))
        self.assertIn("import /init.recovery.usb.rc", init_rc)
        self.assertIn("setprop sys.usb.configfs 1", init_rc)
        self.assertNotIn("setprop sys.usb.configfs 0", init_rc)
        self.assertIn(
            "service adbd /system/bin/adbd --root_seclabel=u:r:recovery:s0", init_rc
        )
        prop_default = _read(os.path.join(DT_DIR, "recovery", "root", "prop.default"))
        self.assertIn("persist.sys.usb.config=adb", prop_default)
        for prop in (
            "ro.hardware.kmsetkey=trustonic",
            "ro.vendor.mtk_trustonic_tee_support=1",
            "fbe.metadata.wrappedkey=true",
            "ro.crypto.volume.filenames_mode=aes-256-cts",
            "ro.crypto.metadata.enabled=true",
            "ro.crypto.support_metadata_encrypt=true",
            "ro.crypto.uses_fs_ioc_add_encryption_key=true",
            "ro.crypto.volume.metadata.method=dm-default-key",
            "ro.crypto.dm_default_key.options_format.version=2",
            "ro.crypto.volume.options=::v2",
        ):
            self.assertIn(prop, prop_default, f"Missing crypto property: {prop}")

        root_dir = os.path.join(DT_DIR, "recovery", "root")
        tee_sh = _read(os.path.join(root_dir, "system", "bin", "ofox_tee.sh"))
        self.assertIn("mcDriverDaemon --P1 /mnt/vendor/persist/mcRegistry", tee_sh)
        self.assertNotIn("*.drbin", tee_sh, "Do not pass all -r drbins: it exhausts Trustonic sessions")
        vendor_manifest = _read(os.path.join(root_dir, "vendor", "etc", "vintf", "manifest.xml"))
        self.assertIn("@1.0::IGatekeeper/default", vendor_manifest)
        self.assertIn("@4.0::IKeymasterDevice/default", vendor_manifest)
        self.assertTrue(os.path.islink(os.path.join(root_dir, "vendor", "lib64", "hw", "gatekeeper.mt6833.so")))
        for rel in (
            "system/bin/android.hardware.keymaster@4.0-service.trustonic",
            "vendor/bin/mcDriverDaemon",
            "vendor/bin/hw/android.hardware.gatekeeper@1.0-service",
            "vendor/lib64/libMcClient.so",
            "vendor/lib64/hw/libMcGatekeeper.so",
            "system/lib64/libTEECommon.so",
            "system/lib64/libkeymaster4support.so",
            "system/lib64/libkeystore_parcelables.so",
            "system/lib64/libsoft_attestation_cert.so",
        ):
            p = os.path.join(root_dir, rel)
            self.assertTrue(os.path.isfile(p) and os.path.getsize(p) > 0, f"Missing TEE asset: {rel}")
        mc_dir = os.path.join(root_dir, "vendor", "app", "mcRegistry")
        mc_names = os.listdir(mc_dir)
        for suffix in (".drbin", ".tlbin", ".tabin"):
            self.assertTrue(any(n.endswith(suffix) for n in mc_names), f"mcRegistry missing {suffix} files")
        for exe in (
            "system/bin/android.hardware.keymaster@4.0-service.trustonic",
            "system/bin/ofox_tee.sh",
            "vendor/bin/mcDriverDaemon",
            "vendor/bin/hw/android.hardware.gatekeeper@1.0-service",
        ):
            p = os.path.join(root_dir, exe)
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o755, f"{exe} must be executable")

    def test_mtp_patch_and_ci_wiring(self):
        patch_path = os.path.join(
            REPO_ROOT, "patches", "bootable_recovery", "0003-fix-mtp-dev-handle.patch"
        )
        self.assertTrue(os.path.isfile(patch_path), "Missing MTP fix patch")
        patch = _read(patch_path)
        for token in (
            "MtpDevHandle.cpp",
            "mFd.reset();",
            "open(mtp_dev_path, O_RDWR)",
            "MTPE(\"cannot open %s: %s\", mtp_dev_path, strerror(errno))",
            "MtpServer.cpp",
            "twmtp_MtpServer::start()",
            "open(mtp_device, O_RDWR)",
        ):
            self.assertIn(token, patch, f"MTP patch missing token: {token}")
        self.assertIn(
            "-            mHandle = aio_compat ? new MtpFfsCompatHandle(controlFd) : new MtpFfsHandle(controlFd);",
            patch,
        )

        workflow = _read(os.path.join(REPO_ROOT, ".github", "workflows", "build.yml"))
        data = yaml.safe_load(workflow)
        self.assertIn("build-orangefox", data["jobs"])
        run_text = "\n".join(
            step.get("run", "")
            for step in data["jobs"]["build-orangefox"]["steps"]
        )
        self.assertIn("patches/bootable_recovery/0003-fix-mtp-dev-handle.patch", run_text)
        self.assertIn('git -C "${OFOX_SRC}/bootable/recovery" apply', run_text)

    def test_bin_scripts_permissions_syntax_and_hooks(self):
        for name in SHELL_SCRIPTS + PREBUILT_ELFS:
            p = os.path.join(BIN_DIR, name)
            self.assertTrue(os.path.isfile(p), f"Missing {p}")
            mode = stat.S_IMODE(os.stat(p).st_mode)
            self.assertEqual(mode, 0o755, f"{p} has mode {oct(mode)}, expected 0o755")

        for name in SHELL_SCRIPTS:
            p = os.path.join(BIN_DIR, name)
            raw = _read_bytes(p)
            self.assertNotIn(b"\r\n", raw, f"CRLF in {p}")
            text = raw.decode("utf-8")
            self.assertTrue(text.startswith("#!/system/bin/sh\n"), f"{p} missing #!/system/bin/sh")
            for shell in ("sh", "bash"):
                res = subprocess.run([shell, "-n", p], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, f"{shell} -n failed on {p}: {res.stderr}")

        # Verify OrangeFox blocking pre-format hook formatdata.sh is non-recursive
        hook_active = "\n".join(
            l.split("#", 1)[0]
            for l in _read(os.path.join(BIN_DIR, "formatdata.sh")).splitlines()
        )
        self.assertNotIn("make_f2fs", hook_active)
        self.assertNotRegex(hook_active, r"(?:/system/bin/|twrp\s+)format(?:data|-data)")
        self.assertIn("dmremove", hook_active)

    def test_single_slot_script_dry_runs(self):
        # lpmeta & lpfix versions
        lpmeta = os.path.join(BIN_DIR, "lpmeta")
        self.assertEqual(_read_bytes(lpmeta), _read_bytes(os.path.join(WORK_DIR, "lpmeta")))
        res = subprocess.run(["sh", lpmeta, "--version"], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0)
        self.assertIn("RMX3388", res.stdout)

        res = subprocess.run(["sh", os.path.join(BIN_DIR, "lpfix.sh"), "--version"], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0)
        self.assertIn("RMX3388", res.stdout)

        # vbmeta-flash.sh strict single-slot allowlist
        vbf = os.path.join(BIN_DIR, "vbmeta-flash.sh")
        for bad_target in ("/lk", "/preloader", "/vbmeta_a", "/vbmeta_b", "/boot_a"):
            r = subprocess.run(["sh", vbf, bad_target, "0"], capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0, f"vbmeta-flash.sh unexpectedly accepted {bad_target}")

        # fb_script_runner.sh single-slot variables, set_active skip, and critical-partition block
        fb_runner = os.path.join(BIN_DIR, "fb_script_runner.sh")
        r = subprocess.run(["sh", fb_runner, "--getvar", "slot-count"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("0", r.stdout + r.stderr)
        with tempfile.TemporaryDirectory() as td:
            fb_env = dict(
                os.environ,
                SHIM_BIN=os.path.join(BIN_DIR, "fb_shim"),
                LPMETA_BIN=os.path.join(BIN_DIR, "lpmeta"),
                FF_BIN=os.path.join(BIN_DIR, "flash_folder"),
                UNRAR_BIN=os.path.join(BIN_DIR, "7zz"),
            )
            setactive_sh = os.path.join(td, "flash_setactive.sh")
            with open(setactive_sh, "w", encoding="utf-8") as f:
                f.write("fastboot set_active a\n")
            r = subprocess.run(["sh", fb_runner, "plan", setactive_sh], env=fb_env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("SKIPPED set-active", r.stdout + r.stderr)

            lk_sh = os.path.join(td, "flash_lk.sh")
            with open(lk_sh, "w", encoding="utf-8") as f:
                f.write("fastboot flash lk lk.img\n")
            r = subprocess.run(["sh", fb_runner, "plan", lk_sh], env=fb_env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            out_txt = r.stdout + r.stderr
            self.assertIn("SKIPPED flash lk (protected partition: lk)", out_txt)
            self.assertNotIn("FLASH lk", out_txt)

            # gsi_flash.sh probe checks sparse/ext4 images cleanly
            gsi_sh = os.path.join(BIN_DIR, "gsi_flash.sh")
            bad_txt = os.path.join(td, "not_gsi.txt")
            with open(bad_txt, "wb") as f:
                f.write(b"hello")
            r = subprocess.run(["sh", gsi_sh, "probe", bad_txt], env=fb_env, capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0)

            ext4_img = os.path.join(td, "synthetic_gsi.img")
            buf = bytearray(8192)
            struct.pack_into("<H", buf, 1080, 0xEF53)
            with open(ext4_img, "wb") as f:
                f.write(buf)
            gsi_env = dict(fb_env, GSI_MIN_BYTES="4096")
            r = subprocess.run(["sh", gsi_sh, "probe", ext4_img], env=gsi_env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_synthetic_repack_and_verify_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            stock_img = os.path.join(td, "stock.img")
            _make_synthetic_boot_v2(
                stock_img,
                [
                    dict(ino=1, mode=0o100750, uid=0, gid=0, nlink=1, mtime=0,
                         devmajor=0, devminor=0, rdevmajor=0, rdevminor=0,
                         name="init_AKM4.0.rc", data=b"# stock\n"),
                ],
            )
            out_img = os.path.join(td, "out.img")
            with self.assertRaises(SystemExit):
                repack_rmx3388.repack(
                    base_img=stock_img,
                    out_img=out_img,
                    overlay_dir=os.path.join(DT_DIR, "recovery", "root"),
                    fstab_path=os.path.join(DT_DIR, "recovery.fstab"),
                    allow_stock_test=False,
                )

            ofox_base = os.path.join(td, "ofox_base.img")
            _make_synthetic_boot_v2(
                ofox_base,
                [
                    dict(ino=1, mode=0o040755, uid=0, gid=0, nlink=2, mtime=0,
                         devmajor=0, devminor=0, rdevmajor=0, rdevminor=0,
                         name="twres", data=b""),
                    dict(ino=2, mode=0o100644, uid=0, gid=0, nlink=1, mtime=0,
                         devmajor=0, devminor=0, rdevmajor=0, rdevminor=0,
                         name="twres/ui.xml", data=b"<recovery/>\n"),
                    dict(ino=3, mode=0o100644, uid=0, gid=0, nlink=1, mtime=0,
                         devmajor=0, devminor=0, rdevmajor=0, rdevminor=0,
                         name="ramdisk-files.txt", data=b""),
                    dict(ino=4, mode=0o100644, uid=0, gid=0, nlink=1, mtime=0,
                         devmajor=0, devminor=0, rdevmajor=0, rdevminor=0,
                         name="ramdisk-files.sha256sum", data=b""),
                ],
            )
            size = repack_rmx3388.repack(
                base_img=ofox_base,
                out_img=out_img,
                overlay_dir=os.path.join(DT_DIR, "recovery", "root"),
                fstab_path=os.path.join(DT_DIR, "recovery.fstab"),
            )
            self.assertLessEqual(size, 134_217_728)
            verify_rmx3388.verify(out_img, strict_id=True)

            # Confirm ramdisk-files.sha256sum refreshed cleanly
            hdr = verify_rmx3388.read_header(out_img)
            with open(out_img, "rb") as f:
                data = f.read()
            roff = hdr["pagesize"] + verify_rmx3388._align(hdr["ksize"], hdr["pagesize"])
            cpio = gzip.decompress(data[roff:roff + hdr["rsize"]])
            entries = {
                name.lstrip("/"): cpio[off:off + fsz]
                for name, fsz, off, _ in verify_rmx3388.cpio_list(cpio)
                if name != "TRAILER!!!"
            }
            sha_lines = entries["ramdisk-files.sha256sum"].decode("utf-8").splitlines()
            expected_lpfix = hashlib.sha256(entries["system/bin/lpfix.sh"]).hexdigest()
            self.assertIn(f"{expected_lpfix}  /system/bin/lpfix.sh", sha_lines)

    def test_gitignore_blocks_dumps_and_outputs(self):
        gi = _read(os.path.join(REPO_ROOT, ".gitignore"))
        for pat in (
            "dumps/", "out/", "tmp/", "*.img", "*.bin", "*.zip",
            "*.tar", "*.xz", "*.gz", "*.7z", "__pycache__/", "*.pyc", ".DS_Store",
        ):
            self.assertIn(pat, gi, f".gitignore missing pattern: {pat}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
