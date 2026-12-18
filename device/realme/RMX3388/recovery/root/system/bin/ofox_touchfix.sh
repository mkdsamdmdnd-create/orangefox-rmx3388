#!/system/bin/sh
# OrangeFox RMX3388 touch IRQ watchdog.
# The stock MT6833 4.14 kernel panel blank/unblank path leaves the ILITEK
# touch IRQ disable depth > 0. While the display backlight is on, enable the
# touch IRQ once for each pending disable so touch events reach /dev/input/event2.

IRQ_DEPTH=/proc/touchpanel/irq_depth
BRIGHTNESS=/sys/class/leds/lcd-backlight/brightness

# Wait for the touch driver and OrangeFox display init to finish.
i=0
while [ ! -r "$IRQ_DEPTH" ] && [ "$i" -lt 60 ]; do
    sleep 1
    i=$((i + 1))
done
sleep 5

while true; do
    br=$(cat "$BRIGHTNESS" 2>/dev/null)
    line=$(cat "$IRQ_DEPTH" 2>/dev/null)
    case "$line" in
        depth:*)
            d=${line#depth:}
            d=${d%%,*}
            case "$d" in
                ''|*[!0-9]*) d=0 ;;
            esac
            if [ -n "$br" ] && [ "$br" -gt 0 ] 2>/dev/null && [ "$d" -gt 0 ]; then
                n=0
                while [ "$n" -lt "$d" ]; do
                    echo 1 > "$IRQ_DEPTH" 2>/dev/null
                    n=$((n + 1))
                done
            fi
            ;;
    esac
    sleep 1
done
