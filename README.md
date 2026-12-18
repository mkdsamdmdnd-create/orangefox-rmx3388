# OrangeFox Recovery (`fox_12.1`) — Realme 9 5G (`RMX3388`)

Device tree, single-slot recovery CLI tooling, local repack/verification scripts, offline regression tests, and hardened GitHub Actions CI for **Realme 9 5G (`RMX3388` / `RE54F3L1` / `oppo6833`, MediaTek `MT6833`)**.

## Hardware & Partition Profile (Verified from Live Dumps)
- **Device / Codename / Bootloader Product:** `RMX3388` / `RE54F3L1` / `oppo6833`
- **SoC / Storage:** MediaTek Dimensity 810 (`MT6833`), UFS 2.1 (`4096`-byte logical blocks)
- **Slot Architecture:** Pure **single-slot** (`slot-count: 0`, no `_a`/`_b` suffixes) with a **dedicated `recovery` partition** (`0x08000000` / `134,217,728` bytes / 128 MiB)
- **Dynamic `super` Partition:** `10,737,418,240` bytes (`main` group `10,735,321,088` bytes; logical partitions: `system`, `vendor`, `product`, `odm`, `my_product`, `my_engineering`, `my_heytap`, `my_stock`, `my_region`, `my_carrier`, `my_preload`, `my_company`, `my_manifest`)
- **Boot / Recovery Header:** `v2`, `pagesize=2048`, `base=0x40000000`, `kernel_offset=0x00080000`, `ramdisk_offset=0x11100000`, `tags_offset=0x07c80000`, `dtb_offset=0x07c80000`, cmdline `bootopt=64S3,32N2,64N2 buildvariant=user`
- **Display / Backlight:** 6.5" IPS LCD `1080x2400`, top-left punch-hole, `/sys/class/leds/lcd-backlight/brightness` (`max_brightness=4095`)
- **Security State:** Unlocked bootloader, `lk-patched2-signed.bin`, `vbmeta` flashed with `--disable-verity --disable-verification` (`flags=3`), Preloader SBC enabled (never overwrite `preloader`, `lk`, `lk2`, `seccfg`, `nvram`, `nvdata`, or `persist`).

Detailed hardware analysis is documented in [docs/device_analysis.md](docs/device_analysis.md).

## Hybrid Build Model
1. **Full C++ / Soong Build (GitHub Actions CI):** [.github/workflows/build.yml](.github/workflows/build.yml) runs offline static/regression verification (`verify`) and then syncs OrangeFox `fox_12.1` via `OrangeFox/sync.git` with 16 GiB `/mnt/swapfile` + `GOGC=50` + `GOMAXPROCS=2` hardening (`build-orangefox`), outputting `recovery.img` (`<= 134,217,728` bytes).
2. **Fast Local Repacking (WSL2 Ubuntu 22.04):** Download the CI-built `recovery.img` and overlay local script/rc updates directly without compiling AOSP locally:
   ```bash
   python3 work/repack_rmx3388.py --base-img /path/to/ci-recovery.img \
     --out /mnt/c/Users/awank/orangefox-rmx3388-out/orangefox-rmx3388.img
   python3 work/verify_rmx3388.py /mnt/c/Users/awank/orangefox-rmx3388-out/orangefox-rmx3388.img
   ```
   `work/repack_rmx3388.py` refuses stock Realme recovery images unless `--allow-stock-test` is passed.

## Milestones
- **Milestone 1 (Current):** Bootable stock-UI `fox_12.1` recovery with working display, touch, single-slot dynamic `super` mounting, ADB/MTP, single-slot CLI utilities (`/system/bin/{partdmctl,dmremove,flash_folder,7zz,lpmeta,lpfix.sh,vbmeta-flash.sh,fb_script_runner.sh,fb_shim,gsi_flash.sh,format-data.sh,formatdata.sh}`), CI, and 5 passing offline test suites. Android 11 FBE decryption (`keymaster`/`gatekeeper`/TEE) flags are intentionally deferred in `BoardConfig.mk` and `recovery.fstab` so first boot cannot hang on TEE handshake.
- **Milestone 2 (Deferred):** Enable and tune Android 11 FBE decryption (`docs/device_analysis.md`) and any OrangeFox Material Design 2 XML extensions after Milestone 1 boots cleanly.

## First Flash & Log Capture (Windows)
> [!NOTE]
> If `fastboot reboot recovery` boots Android instead of recovery on this MT6833 `lk`, hold **Power + Vol Down** to enter OrangeFox.

```bat
fastboot flash recovery C:\Users\awank\orangefox-rmx3388-out\orangefox-rmx3388.img
fastboot reboot recovery
REM If MT6833 lk boots Android instead of recovery, hold Power + Vol Down
adb pull /tmp/recovery.log C:\Users\awank\orangefox-rmx3388-out\recovery.log
adb shell dmesg > C:\Users\awank\orangefox-rmx3388-out\dmesg.txt
```

## Rollback to Stock Recovery
Via Fastboot:
```bat
fastboot flash recovery "C:\Users\awank\Desktop\unbrick_camellia\MTKClient GUI 2.0\mtkclient\recovery.img"
```
Or via MediaTek BROM (`mtkclient`) if needed:
```bat
python mtk w recovery recovery.img
```

## Offline Verification
```bash
python3 -m py_compile work/*.py work/src/*.py tools/*.py
python3 tools/test_flash_folder.py
python3 tools/test_fb_translator.py
python3 tools/test_lpmeta_regression.py
python3 tools/test_gsi_flash.py
python3 tools/test_rmx3388_ofox.py
```
