# Product configuration for OrangeFox fox_12.1 (Realme 9 5G / RMX3388)
# Pure single-slot non-A/B device (dedicated recovery partition).
# Never place FOX_* or OF_* variables in .mk files; export them in fox_RMX3388.sh.

$(call inherit-product, $(SRC_TARGET_DIR)/product/core_64_bit.mk)
$(call inherit-product, $(SRC_TARGET_DIR)/product/aosp_base.mk)

# Inherit common TWRP / OrangeFox recovery configuration
$(call inherit-product, vendor/twrp/config/common.mk)

# Inherit RMX3388 device configuration
$(call inherit-product, device/realme/RMX3388/device.mk)

PRODUCT_DEVICE := RMX3388
PRODUCT_NAME := twrp_RMX3388
PRODUCT_BRAND := realme
PRODUCT_MODEL := RMX3388
PRODUCT_MANUFACTURER := realme
PRODUCT_GMS_CLIENTID_BASE := android-oppo
