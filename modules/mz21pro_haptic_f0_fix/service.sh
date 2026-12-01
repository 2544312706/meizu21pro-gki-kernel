#!/system/bin/sh
MODDIR="${0%/*}"
LOG="$MODDIR/last_run.log"
echo "[service] uptime=$(cut -d' ' -f1 /proc/uptime 2>/dev/null) cali_done=$(getprop vendor.haptic.calibrate.done)" >> "$LOG"
sh "$MODDIR/fix_f0.sh" service </dev/null >>"$LOG" 2>&1 &
exit 0
