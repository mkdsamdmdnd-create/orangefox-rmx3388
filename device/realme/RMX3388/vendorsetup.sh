#!/bin/sh
# OrangeFox / TWRP envsetup hook for Realme 9 5G (RMX3388)

if [ -f "device/realme/RMX3388/fox_RMX3388.sh" ]; then
    . "device/realme/RMX3388/fox_RMX3388.sh"
elif [ -n "${BASH_SOURCE:-}" ]; then
    . "$(dirname "${BASH_SOURCE[0]}")/fox_RMX3388.sh"
fi
