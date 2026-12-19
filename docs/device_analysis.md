# Realme 9 5G (`RMX3388`) — Device & Stock Image Analysis

> **Sanitized reference document.** Contains zero serial numbers, IMEIs, MAC addresses, or secrets. Derived strictly from the stock partition dumps in `dumps/` and live root ADB telemetry in `dumps/telemetry/`.

## 1. Device Identity & Platform
- **Commercial Model:** Realme 9 5G (`RMX3388`)
- **Codename / Device:** `RE54F3L1`
- **Board / Bootloader Product:** `oppo6833` / `RM6833`
- **Project / Hardware ID:** `21747` (`ro.boot.prjname=21747`, `ro.boot.dtbo_idx=3`)
- **Required OTA Assert:** `RMX3388,RE54F3L1,oppo6833`
- **SoC:** MediaTek Dimensity 810 (`MT6833` / `mt6833`, `arm64-v8a` + `armeabi-v7a`)
- **Storage:** UFS 2.1 (`logical-block-size: 0x1000` / 4096 bytes, `bootdevice -> 11270000.ufshci`)
- **Stock OS:** Android 11 (Realme UI 2.0 / `V11.1`, `RMX3388_11_A.05`, SDK 30, VNDK 30, `first_api_level=30`)
- **Slot Architecture:** Pure **single-slot (non-A/B)** (`slot-count: 0`, dedicated `recovery` partition, `BOARD_USES_RECOVERY_AS_BOOT` is **not** used)
- **Bootloader & Verified Boot:**
  - Bootloader unlocked (`ro.boot.flash.locked=0`, `ro.boot.verifiedbootstate=orange`)
  - Preloader `SBC enabled: True`
  - `lk` already patched and wrapped-signed (`lk-patched2-signed.bin`) with fastboot enabled, Orange State bypassed, `dm-verity` warning bypassed

## 2. Boot / Recovery / Vendor Boot / DTBO Header Analysis
Inspected from `dumps/recovery.img`, `dumps/boot.img`, `dumps/vendor_boot.img`, and `dumps/dtbo.img`:

| Field | `dumps/recovery.img` | `dumps/boot.img` |
|---|---|---|
| Partition size | `134,217,728` bytes (`0x08000000`, 128 MiB) | `33,554,432` bytes (`0x02000000`, 32 MiB) |
| Header magic / version | `ANDROID!` / v2 (`header_size = 1660`) | `ANDROID!` / v2 (`header_size = 1660`) |
| Page size | `2048` bytes | `2048` bytes |
| Base (`BOARD_KERNEL_BASE`) | `0x40000000` | `0x40000000` |
| Kernel load addr / offset | `0x40080000` (`0x00080000`) | `0x40080000` (`0x00080000`) |
| Ramdisk load addr / offset | `0x51100000` (`0x11100000`) | `0x51100000` (`0x11100000`) |
| Second load addr / size | `0x00000000` / `0` bytes | `0x00000000` / `0` bytes |
| Tags load addr / offset | `0x47c80000` (`0x07c80000`) | `0x47c80000` (`0x07c80000`) |
| DTB load addr / offset | `0x47c80000` (`0x07c80000`) | `0x47c80000` (`0x07c80000`) |
| Kernel size (`Image.gz`) | `11,738,514` bytes | `11,738,514` bytes (byte-identical) |
| Kernel SHA-256 | `7b3dba24196eecbef4f052b8c2c716764278002e831250f0df4f139bae9544ed` | identical |
| Ramdisk size (gzip cpio) | `30,811,851` bytes (`78,926,080` cpio) | `1,020,399` bytes |
| `recovery_dtbo` size / offset | `679,654` bytes / `0x2895000` | `0` / `0x0` |
| DTB size | `141,239` bytes | `141,239` bytes (byte-identical) |
| DTB SHA-256 | `58535431a4580ccb03818bfa2210955d3d6cda170a21e4ed7be732c3e4843511` | identical |
| OS version / Patch level | `11.0.0` / `2022-05` (`0x16000165`) | `11.0.0` / `2022-05` (`0x16000165`) |
| Kernel cmdline | `bootopt=64S3,32N2,64N2 buildvariant=user` | `bootopt=64S3,32N2,64N2 buildvariant=user` |
| AVB footer (`AVBf`) | `orig_sz=43,374,592 (0x295d800)`, `vb_off=0x295e000`, `vb_sz=1792`, `alg=1` | `orig_sz=12,904,448 (0xc4e800)`, `vb_off=0xc4f000`, `vb_sz=1664`, `alg=1` |

- **Cross-check with `dumps/dtbo.img`:** `dtbo.img` is `8,388,608` bytes (`0x00800000`), DTBO header magic `0xd7b7ab1e`, `total_size = 679,654`, 7 entries (`id=0..6`). The first `679,654` bytes of `dumps/dtbo.img` are byte-identical to `recovery_dtbo` inside `dumps/recovery.img` (SHA-256 `621b9a7c5e20af7d9d0a3d26465c2835eed0574138060ed9cc7661004da597ed`).
- **Cross-check with `dumps/vendor_boot.img`:** `67,108,864` bytes (`0x04000000`), **100% zero-filled** (`0` non-zero bytes). Android 11 header v2 on MT6833 does not use `vendor_boot`.
- **Kernel build string:** `Linux version 4.14.186+ (nobody@android-build) (Android (6443078 based on r383902) clang version 11.0.1)`

## 3. AVB / `vbmeta` Partition Flags
Inspected from live root `dd` pulls (`8,388,608` bytes each, `AVB0` v1.0.0, `alg=1` `SHA256_RSA2048`, `avbtool 1.1.0`):

| Partition | `flags` (offset `120`) | Decoded State | Descriptors Present |
|---|---|---|---|
| `vbmeta` | `3` (`0x03`) | `HASHTREE_DISABLED \| VERIFICATION_DISABLED` | Chain partitions (`rb_idx` 2, 3, 4), `dtbo` hash (`683,360` bytes), build props |
| `vbmeta_system` | `0` (`0x00`) | Flags clear (bypassed via root `vbmeta` `flags=3`) | Hashtrees (`system`, `product`), build props |
| `vbmeta_vendor` | `0` (`0x00`) | Flags clear (bypassed via root `vbmeta` `flags=3`) | Hashtree (`vendor`), build props |

## 4. Dynamic Partition (`super`) Layout (`dumps/telemetry/lpdump.txt`)
- **Physical `super` partition:** `/dev/block/by-name/super` -> `/dev/block/sdc50`, `10,737,418,240` bytes (`0x280000000` / 10 GiB), first sector `2048`
- **liblp metadata:** Version `10.0`, Metadata size `1276` bytes, max size `65536` bytes, metadata slot count `2` (liblp header field; **all logical partitions are un-suffixed single-slot**)
- **Group:** `main` (Maximum size: `10,735,321,088` bytes) and `default` (`0` bytes)

| Logical Partition | Group | Sector Range (`super`) | Sectors (512B) | Size (Bytes) |
|---|---|---|---|---|
| `system` | `main` | `2048 .. 4170736` | `4,168,688` | `2,134,368,256` (~2035.5 MiB) |
| `vendor` | `main` | `4170752 .. 5161504` | `990,752` | `507,265,024` (~483.8 MiB) |
| `product` | `main` | `5161728 .. 5165928` | `4,200` | `2,150,400` (~2.05 MiB) |
| `odm` | `main` | `5166080 .. 7005232` | `1,839,152` | `941,645,824` (~898.0 MiB) |
| `my_product` | `main` | `7005440 .. 7050528` | `45,088` | `23,085,056` (~22.0 MiB) |
| `my_engineering` | `main` | `7050752 .. 7051432` | `680` | `348,160` (~0.33 MiB) |
| `my_heytap` | `main` | `7051520 .. 9347640` | `2,296,120` | `1,175,613,440` (~1121.2 MiB) |
| `my_stock` | `main` | `9347840 .. 11429000` | `2,081,160` | `1,065,553,920` (~1016.2 MiB) |
| `my_region` | `main` | `11429120 .. 13378320` | `1,949,200` | `997,990,400` (~951.8 MiB) |
| `my_carrier` | `main` | `13378560 .. 13379240` | `680` | `348,160` (~0.33 MiB) |
| `my_preload` | `main` | `13379328 .. 14676488` | `1,297,160` | `664,145,920` (~633.4 MiB) |
| `my_company` | `main` | `14676736 .. 14677416` | `680` | `348,160` (~0.33 MiB) |
| `my_manifest` | `main` | `14677504 .. 14679544` | `2,040` | `1,044,480` (~1.00 MiB) |

Total allocated: `14,677,368` sectors (~`6.999 GiB` out of `10 GiB`; ~`3.0 GiB` unallocated free space in `super`).

## 5. Display, Backlight, Touchscreen & Kernel Modules
- **Display Resolution & Density:** `1080x2400` IPS LCD, `ro.sf.lcd_density=480` (`persist.oppo.drag.displaymetrics=1080,2400`)
- **Punch-hole Geometry (Stock Props):** `ro.oppo.screenhole.positon=72,39:138,105:9`, `ro.oplus.screenhole.border=16`, `ro.oplus.lcd.display.screen.underlightsensor.region=656,2,692,38`
  - Milestone 1 initial OrangeFox UI estimates: `OF_STATUS_H=100`, `OF_STATUS_INDENT_LEFT=110`, `OF_STATUS_INDENT_RIGHT=48` (to fine-tune after first boot).
- **Backlight Sysfs (`dumps/telemetry/backlight.txt`):**
  - Path: `/sys/class/leds/lcd-backlight/brightness` (device `../../../disp_leds`)
  - `max_brightness`: `4095`
  - BoardConfig settings: `TW_BRIGHTNESS_PATH := /sys/class/leds/lcd-backlight/brightness`, `TW_MAX_BRIGHTNESS := 4095`, `TW_DEFAULT_BRIGHTNESS := 2048`
- **Touchscreen & Input (`dumps/telemetry/input_devices.txt`, DTBO idx 3):**
  - `event0`: `ACCDET` (`/devices/virtual/input/input0`)
  - `event1`: `mtk-kpd` (`/devices/platform/10010000.kp/input/input1`)
  - `event2`: `touchpanel` (`/devices/virtual/input/input2`, `PROP=2` `INPUT_PROP_DIRECT`, `EV=b`, `ABS=665800000000000`)
  - `event3`: `touchpanel_kpd` (`/devices/virtual/input/input3`)
  - `event4`: `uinput-fpc` (`/devices/virtual/input/input4`)
  - DTBO entry 3 (`ro.boot.dtbo_idx=3`) defines `oppo,tp_noflash` (`HNF_NT36672C` / `NF_ILI7807S` / `oppo20609,tianma,nt36672c,cphy,vdo` / `oppo20609,tianma,ili7807s,cphy,vdo`, plus `goodix,gt9886` / `goodix,gt9896s` nodes). Touch drivers (`oplus_touchpanel` framework) are **built directly into the kernel**.
- **Kernel Modules in Stock `recovery.img`:**
  - `/vendor/lib/modules/`: `wmt_drv.ko`, `bt_drv.ko`, `wlan_drv_gen4m.ko`, `wmt_chrdev_wifi.ko` (connectivity only).
  - **Zero** display or touchscreen `.ko` modules exist in `recovery.img` or `vendor_boot.img`, so `TW_LOAD_VENDOR_MODULES` is **not** required for Milestone 1.
- **USB Gadget Controller:** `sys.usb.controller=musb-hdrc`, `sys.usb.configfs=1`, `sys.usb.ffs.ready=1`.

## 6. Stock `fstab` & FBE Encryption Details
From `dumps/telemetry/fstab_dump.txt` and stock `recovery.img` `system/etc/recovery.fstab`:
- **`/userdata` (`/data`):**
  - Block device: `/dev/block/by-name/userdata` (`/dev/block/sdc52`), mapped via `/dev/block/mapper/userdata -> /dev/block/dm-13` when unlocked in Android.
  - Filesystem: `f2fs`
  - Mount options: `noatime,nosuid,nodev,discard,noflush_merge,fsync_mode=nobarrier,reserve_root=134217,resgid=1065,inlinecrypt`
  - `fs_mgr` & encryption flags: `wait,check,formattable,quota,reservedsize=128m,latemount,resize,checkpoint=fs,fileencryption=aes-256-xts:aes-256-cts:v2+inlinecrypt_optimized,keydirectory=/metadata/vold/metadata_encryption,fsverity`
- **`/metadata`:** `/dev/block/by-name/metadata` (`/dev/block/sdc15`), `ext4`, `noatime,nosuid,nodev,discard`, `wait,check,formattable,first_stage_mount`
- **`/cache`:** `/dev/block/by-name/cache` (`/dev/block/sdc51`), `ext4`, `noatime,nosuid,nodev,noauto_da_alloc,discard`, `wait,check,formattable`
- **Stock TEE / Keymaster / Gatekeeper stack found in `recovery.img`:**
  - Trustonic Kinibi TEE (`ro.vendor.mtk_trustonic_tee_support=1`): `/vendor/bin/mcDriverDaemon`, `/mnt/vendor/persist/mcRegistry` + `/vendor/app/mcRegistry/*.drbin/*.tlbin/*.tabin`
  - `/system/bin/android.hardware.keymaster@4.0-service.trustonic`
  - `/vendor/bin/hw/android.hardware.gatekeeper@1.0-service` (`gatekeeper.oppo6833.so`, `libMcGatekeeper.so`)
  - `/system/bin/hw/vendor.oplus.hardware.cryptoeng@1.0-service`
- **Implemented FBE / Dalvik wipe fix:**
  - `BoardConfig.mk` enables `TW_INCLUDE_CRYPTO := true`, `TW_INCLUDE_CRYPTO_FBE := true`, and `TW_INCLUDE_FBE_METADATA_DECRYPT := true`. The old Milestone 1 recovery binary had no compiled-in crypto (`no_crypto_support`), so `/data` could not be decrypted/mounted and Wipe -> Dalvik/ART Cache failed with `Failed to mount '/data' (Invalid argument)` / `Failed to wipe dalvik`.
  - The ramdisk now carries the stock Trustonic TEE stack (keymaster 4.0 HAL, `mcDriverDaemon`, gatekeeper HAL, required keymaster/gatekeeper/McClient libs, and `mcRegistry`). `init.recovery.mt6833.rc` starts `ofox_tee` in `on fs` so the Trustonic daemon and keymaster HAL initialize early enough for the kernel RPMB session before `/data` decrypt. Secure storage `mcRegistry` uses `/mnt/vendor/persist/mcRegistry` on tmpfs only; the `persist` partition is never mounted or written.
  - `system.prop` (included via `TARGET_SYSTEM_PROP += $(DEVICE_PATH)/system.prop`) sets `persist.sys.usb.config=adb`, the stock FBE metadata crypto properties (`fbe.metadata.wrappedkey`, `ro.crypto.metadata.enabled`, `dm-default-key`, etc.) and `ro.hardware.kmsetkey=trustonic`. The frozen build-artifact `recovery/root/prop.default` was removed so CI build dates/IDs are not overwritten.
  - `recovery.fstab` sets the stock `/data` FBE flags directly (`fileencryption=aes-256-xts:aes-256-cts:v2+inlinecrypt_optimized;keydirectory=/metadata/vold/metadata_encryption;wrappedkey`) so metadata decryption does not depend on `/vendor` being mounted for `/etc/additional.fstab`.
  - Stock Android 11 TEE/HAL libraries (`keymaster`, `gatekeeper`, `McClient`, `TEECommon`, `keystore`, `Gatekeeper` `*.so`) live under `recovery/root/vendor/lib64/`; `recovery/root/system/lib64/` is kept empty for CI-built Android 12 system libraries. The keymaster service is at `vendor/bin/hw/android.hardware.keymaster@4.0-service.trustonic` and `ofox_tee.sh` launches the TEE services with `LD_LIBRARY_PATH=/vendor/lib64:/vendor/lib64/hw:/system/lib64:/system/lib64/hw`.
  - The ramdisk carries stock `vendor/etc/vintf/manifest.xml` (keymaster 4.0 + gatekeeper 1.0 entries) and minimal `system/etc/vintf/manifest.xml` so HIDL registration succeeds before `/vendor` is mounted; large `system/etc/vintf/compatibility_matrix.*.xml` files are not included.
  - `ofox_tee.sh` starts `mcDriverDaemon` **without** the stock `-r` driver list. Loading all stock `.drbin` files fills the Trustonic session table and causes keymaster `mcOpenTrustlet` to fail with `NO_FREE_INSTANCES (rc 0x27)` / `mcp_cmd: open session: res 4`; without `-r`, keymaster `TEE_Configure` exits `0`.
- Security patch level is pinned to the stock ROM value `2022-05-05` in `BoardConfig.mk` (`PLATFORM_SECURITY_PATCH` / `BOOT_SECURITY_PATCH` / `VENDOR_SECURITY_PATCH`) and `system.prop` (`ro.build.version.security_patch` / `ro.vendor.build.security_patch`), and the recovery boot image header carries `--os_patch_level 2022-05-05`. The Trustonic keymaster TEE refuses the metadata/FBE key blob unless the recovery reports the same patch level as the stock system (2022-05-05); a mismatch makes `tlCryptoHandler` reject the blob (`vendor_patchlevel == bootinfo.vendor_patchlevel` false, `I_OS_PATCHLEVEL <= bootinfo.os_patchlevel` false). Update these values if the device receives a newer OTA.
  - **Hardware-verified on the early-boot test image (old recovery binary, without compiled crypto yet):** `ofox_tee` runs in `on fs`; `mcDriverDaemon`, keymaster 4.0 HAL and gatekeeper 1.0 HAL stay alive; keymaster logs `TEE_Configure exiting with 0` and `Trustonic Keymaster 4.0 Service registered`; gatekeeper logs `Registered android.hardware.gatekeeper@1.0::IGatekeeper/default`; kernel `rpmb_open` logs `rpmb_gp_open_session end, mc_ret = 0`; `persist` is not mounted (`/mnt/vendor/persist/mcRegistry` is tmpfs only).
- **Verified on the CI-built recovery (commit `4e810a8`):** `/data` FBE decrypts (`User 0 Decrypted Successfully`, mounted on `/dev/block/dm-13`, no keymaster `-62`/`-38` errors) and `twrp wipe dalvik` removes `/data/dalvik-cache` without errors.
- **Reboot to system fix:** on this MT6833 `lk`, the `misc` partition bootloader control block (BCB) keeps `boot-recovery` written when Android enters recovery (e.g. `adb reboot recovery`). OrangeFox `Reboot > System` only calls `sys.powerctl=reboot,` and does not clear the BCB, so the device re-enters recovery. OrangeFox runs the hook `/system/bin/rebootsystem.sh` before that reboot if it exists; `recovery/root/system/bin/rebootsystem.sh` zeros the first 32 bytes of `/dev/block/by-name/misc` so `lk` boots the normal boot partition.

## 7. Borrowed Static Binary Linking Audit (from `/home/ayanokoji/terp`)
Verified via `file` and `readelf -d`:
- `partdmctl` (copied from `terp/work/dmctl`): `ELF 64-bit LSB executable, ARM aarch64, version 1 (SYSV), statically linked, no section header` — **0 shared library dependencies (`There is no dynamic section`)**.
- `dmremove` (copied from `terp/work/dmremove`): `ELF 64-bit LSB executable, ARM aarch64, version 1 (SYSV), statically linked, no section header` — **0 shared library dependencies**.
- `flash_folder` (copied from `terp/work/flash_folder`): `ELF 64-bit LSB executable, ARM aarch64, version 1 (SYSV), statically linked, no section header` — **0 shared library dependencies**.
- `7zz` (copied from `terp/device/xiaomi/camellia/prebuilt/7zz`): `ELF 64-bit LSB executable, ARM aarch64, version 1 (SYSV), statically linked, for GNU/Linux 3.7.0, stripped` — **0 shared library dependencies**.
- Additionally, C sources (`dmctl.c`, `dmremove.c`, `flash_folder.c`) and freestanding build scripts (`work/src/build_dmremove.py`, `work/src/build_payload_tool.py`) are retained for CI compile-checking and optional Soong builds (`Android.bp`).

## 8. Recovery Hardware Fixes (Replaced Panel, MTP, Read-Only Partitions)

### 8.1 Replaced display panel and touch (`ILI7807S` Tianma)
- The replacement panel is a **Tianma ILI7807S No-Flash TDDI** panel. Live `/proc/devinfo/tp` reports:
  - `Device version: RA627_TM_ILIA1`
  - `Device manufacture: TIANMA`
  - `Device fw_path: tp/20609/FW_NF_ILI7807S_TIANMA.bin`
- The built-in kernel touch driver already probes the panel, loads the ILITEK firmware (`Firmware version = 104.0.161.0`, `RA627_TM_ILIA1`, `Panel info: width = 1080, height = 2400`, `Transfer touch coordinate = ON`), and creates `/dev/input/event2` (`touchpanel`).
- **Root cause of dead touch in recovery:** the MT6833 4.14 driver leaves the touch IRQ disabled after OrangeFox's boot screen-blank/unblank cycle. `/proc/touchpanel/irq_depth` reports `depth:1, state:1` on a clean boot (where `state` is the IRQ GPIO level, not power state). With depth > 0 the touch IRQ never fires (`/proc/interrupts` count stays 0).
- **Verified live fix:** writing `1` to `/proc/touchpanel/irq_depth` decrements the IRQ disable depth; at `depth:0`, `getevent -lt /dev/input/event2` receives normal `ABS_MT_POSITION_X/Y`, `BTN_TOUCH` and `SYN_REPORT` events while tapping.
- **Implemented fix:** `/system/bin/ofox_touchfix.sh` run as a root recovery service (`ofox_touchfix`, started on `post-fs`). While `/sys/class/leds/lcd-backlight/brightness` is > 0, it reads the current depth from `/proc/touchpanel/irq_depth` and writes `1` once per pending disable. This fixes both the boot blank/unblank imbalance and screen-off/wake cycles. Live verification after flashing: kernel log shows `[TP]touchpanel: proc_irq_status_write 1, enable ts->irq=50`, and `depth:1` returns only when the backlight drops to `0` on screen sleep.
- Stock `tp/20609/` and `tp/21625/` firmware exist on the vendor partition (`/tmp/v/firmware/tp/...`); the driver already loads the correct firmware in recovery, so no extra firmware blob is bundled in the ramdisk.

### 8.2 MTP (`/dev/mtp_usb` ENOENT and double-open `-EBUSY`)
- Live telemetry showed `E:[MTP] could not open MTP driver, errno: 2` because `/dev/mtp_usb` did not exist.
- `libtwrpmtp-ffs.so` opens `/dev/mtp_usb` for kernel MTP (or `/dev/usb-ffs/mtp/ep0` for FunctionFS). The MT6833 kernel registers the MTP function and creates `/dev/mtp_usb` as soon as `/config/usb_gadget/g1/functions/mtp.gs0` is created in configfs (verified live: `mkdir .../functions/mtp.gs0` creates `/dev/mtp_usb`).
- After creating `/dev/mtp_usb`, live recovery still logged `I:[MTP] created new mtpserver object` / `E:[MTP] Failed to start usb driver!`. Root cause: `bootable/recovery/mtp/ffs/` opens `/dev/mtp_usb` twice (`twmtp_MtpServer::start()` keeps a write-only handle, then `MtpDevHandle::start()` reopens it read-write). The exclusive device node returns `-EBUSY` on the second open.
- **Implemented fixes:**
  - `init.recovery.usb.rc` creates `functions/mtp.gs0` with `os_desc/interface.MTP/compatible_id = "MTP"`, sets `os_desc/use = 1`, `b_vendor_code = 0x1`, `qw_sign = "MSFT100"`, and symlinks `os_desc/b.1 -> configs/b.1` in `on fs`. The `sys.usb.config=mtp,adb` handler binds `mtp.gs0` to `f1` and `ffs.adb` to `f2` with VID/PID `0x18d1:0x4ee2`, and sets `sys.usb.ffs.mtp.ready 1`; the `mtp`-only handler binds `mtp.gs0` with `0x18d1:0x4ee1` and sets the same property. `adb` / `sideload` still bind `ffs.adb` only (`0x18d1:0xd001`), keeping ADB-first behavior.
  - `patches/bootable_recovery/0003-fix-mtp-dev-handle.patch` (adapted from the read-only `terp` reference) releases the stale handle before reopening `/dev/mtp_usb`, drops the retry fallback in `MtpServer.cpp`, and opens the MTP device read-write in `twmtp_MtpServer::start()`. The CI `build-orangefox` job applies this patch to `bootable/recovery` after sync.
- The device tree also carries the verified `system/etc/init/hw/init.rc` (`sys.usb.configfs=1`, recovery `adbd` context) override inside `recovery/root/`, and `system.prop` (`persist.sys.usb.config=adb`, crypto/TEE props) included via `TARGET_SYSTEM_PROP`, so CI builds match the live-verified image without freezing `prop.default`.
- The CI MTP patch step first tries `git apply patches/bootable_recovery/0003-fix-mtp-dev-handle.patch`; if the fox_12.1 context differs, `patches/apply_mtp_fix.py` strictly validates and patches the same three target blocks and fails loudly if any is missing.

### 8.3 Logical partition mount errors (`/vendor`, `/odm`)
- Live mounts show all dynamic partitions are `ext4` (`/dev/block/dm-0..12`).
- The 4.14 kernel refuses RW ext4 mounts on these images (`EXT4-fs (dm-1): couldn't mount RDWR because of unsupported optional features (4000)`), and TWRP logs `Failed to mount '/vendor' (Permission denied)` when it tries RW first; the kernel accepts read-only mounts.
- **Implemented fix:** all 13 logical partition entries in `recovery.fstab` now include `fsflags=ro` (TWRP parses this as `Mount_Read_Only`). Partitions mount cleanly read-only; FBE decryption works through the stock metadata keymaster path. Live ADB verification: `mount /vendor`, `mount /odm`, `mount /product`, and `mount /system_root` all succeed read-only (`ro,seclabel,relatime`), and each unmounts cleanly.
