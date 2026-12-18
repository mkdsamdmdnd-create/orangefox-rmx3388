#!/system/bin/sh
# Start stock RMX3388 Trustonic TEE services early so the kernel RPMB
# session and keymaster HAL are ready before OrangeFox decrypts /data.

# Keep stock Android 11 TEE/HAL libraries in /vendor/lib64 ahead of the
# Android 12 libraries built by CI for OrangeFox in /system/lib64.
export LD_LIBRARY_PATH=/vendor/lib64:/vendor/lib64/hw:/system/lib64:/system/lib64/hw

# Wait for the Trustonic TEE device node from ueventd.
i=0
while [ ! -c /dev/mobicore-user ] && [ $i -lt 50 ]; do
    usleep 100000
    i=$((i + 1))
done

# Do not pass every -r secure driver: loading all stock drbins fills the
# Trustonic session table and makes keymaster fail with NO_FREE_INSTANCES.
/vendor/bin/mcDriverDaemon --P1 /mnt/vendor/persist/mcRegistry \
    >/tmp/ofox_mobicore.log 2>&1 &

# Wait until mcDriverDaemon has created its secure storage store.
i=0
while [ ! -e /mnt/vendor/persist/mcRegistry/Store_1.tf ] && [ $i -lt 50 ]; do
    usleep 100000
    i=$((i + 1))
done

/vendor/bin/hw/android.hardware.keymaster@4.0-service.trustonic \
    >/tmp/ofox_keymaster.log 2>&1 &
/vendor/bin/hw/android.hardware.gatekeeper@1.0-service \
    >/tmp/ofox_gatekeeper.log 2>&1 &

# Keep the init service (and its child daemons) alive.
wait
