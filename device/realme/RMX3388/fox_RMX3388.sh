#!/bin/sh
# OrangeFox fox_12.1 environment configuration for Realme 9 5G (RMX3388)
# Sourced by vendorsetup.sh and GitHub Actions CI before lunch.
# Pure single-slot non-A/B device: leave FOX_AB_DEVICE and FOX_VIRTUAL_AB_DEVICE
# unset so shell `-n` non-empty checks do not treat "0" as enabled.

unset FOX_AB_DEVICE
unset FOX_VIRTUAL_AB_DEVICE
# fox_12.1 bootable/recovery/orangefox.mk errors if OF_TARGET_DEVICES is set
unset OF_TARGET_DEVICES

export OF_MAINTAINER="Ayanokoji"
export FOX_MAINTAINER_PATCH_VERSION="1"
export FOX_TARGET_DEVICES="RMX3388,RE54F3L1,oppo6833"

# Dedicated single-slot recovery and dynamic super mapper partitions
export FOX_RECOVERY_INSTALL_PARTITION="/dev/block/by-name/recovery"
export FOX_RECOVERY_BOOT_PARTITION="/dev/block/by-name/boot"
export FOX_RECOVERY_SYSTEM_PARTITION="/dev/block/mapper/system"
export FOX_RECOVERY_VENDOR_PARTITION="/dev/block/mapper/vendor"

# Display geometry (1080x2400 IPS LCD, top-left punch-hole estimates; tune after first boot)
export OF_SCREEN_H=2400
export OF_STATUS_H=100
export OF_STATUS_INDENT_LEFT=110
export OF_STATUS_INDENT_RIGHT=48
export OF_HIDE_NOTCH=1
export OF_CLOCK_POS=1
export OF_ALLOW_DISABLE_NAVBAR=0
export OF_FLASHLIGHT_ENABLE=0

# Recovery behavior & patching safety
export OF_USE_MAGISKBOOT=1
export OF_USE_MAGISKBOOT_FOR_ALL_PATCHES=1
export OF_DONT_PATCH_ENCRYPTED_DEVICE=1
export OF_NO_TREBLE_COMPATIBILITY_CHECK=1
export OF_SKIP_MULTIUSER_FOLDERS_BACKUP=1

# Milestone 1 stock OrangeFox build & shell utilities
export FOX_VANILLA_BUILD=1
export FOX_ASH_IS_BASH=1
export FOX_USE_BASH_SHELL=1
export FOX_USE_NANO_EDITOR=1
export FOX_USE_TAR_BINARY=1
export FOX_USE_SED_BINARY=1
export FOX_USE_XZ_UTILS=1
