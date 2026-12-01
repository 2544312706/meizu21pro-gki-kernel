#!/system/bin/sh
MODDIR=${0%/*}
CRONDIR="$MODDIR/battery/cron.d"

mkdir -p "$CRONDIR"
printf '0 * * * * /system/bin/sh %s/battery/battery.sh\n' "$MODDIR" > "$CRONDIR/root"

# 避免重复启动同一个 crond 实例
pkill -f "crond -c $CRONDIR" 2>/dev/null

if [ -x "/data/adb/ksu/bin/busybox" ]; then
    /data/adb/ksu/bin/busybox crond -c "$CRONDIR"
elif [ -x "/data/adb/ap/bin/busybox" ]; then
    /data/adb/ap/bin/busybox crond -c "$CRONDIR"
elif [ -x "/data/adb/magisk/busybox" ]; then
    /data/adb/magisk/busybox crond -c "$CRONDIR"
elif [ -x "/data/adb/busybox/crond" ]; then
    /data/adb/busybox/crond -c "$CRONDIR"
elif command -v crond >/dev/null 2>&1; then
    crond -c "$CRONDIR"
fi
