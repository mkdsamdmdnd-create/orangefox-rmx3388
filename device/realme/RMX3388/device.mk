# Device configuration for Realme 9 5G (RMX3388 / MT6833)
# Single-slot dynamic partitions with dedicated recovery partition.

LOCAL_PATH := device/realme/RMX3388

# Dynamic partitions (non-A/B single-slot super)
PRODUCT_USE_DYNAMIC_PARTITIONS := true

# Stock Android 11 / Realme UI 2.0 shipping level
PRODUCT_SHIPPING_API_LEVEL := 30

# Userspace fastbootd for dynamic super management
PRODUCT_PACKAGES += \
    fastbootd
