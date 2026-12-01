#!/system/bin/sh
MODDIR="${0%/*}"
LOG="$MODDIR/last_run.log"
: > "$LOG"
echo "[post-fs-data] uptime=$(cut -d' ' -f1 /proc/uptime 2>/dev/null)" >> "$LOG"
sh "$MODDIR/fix_f0.sh" post-fs-data </dev/null >>"$LOG" 2>&1 &
exit 0
