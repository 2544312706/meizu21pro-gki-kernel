#!/system/bin/sh
MODDIR="${0%/*}"
STAGE="${1:-manual}"
SYSFS="/sys/class/leds/vibrator_5f"
BOOT_ID="$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)"
[ -z "$BOOT_ID" ] && BOOT_ID="unknown"
DONEFILE="$MODDIR/.applied_boot_id"
LOCKDIR="$MODDIR/.lock"

log() {
    echo "[fix_f0:$STAGE uptime=$(cut -d' ' -f1 /proc/uptime 2>/dev/null)] $*"
}

if [ -f "$DONEFILE" ] && [ "$(cat "$DONEFILE" 2>/dev/null)" = "$BOOT_ID" ]; then
    log "already applied for this boot, skipping"
    exit 0
fi

# Clean stale lock from previous boot if any
if [ -d "$LOCKDIR" ]; then
    LOCK_BOOT="$(cat "$LOCKDIR/boot_id" 2>/dev/null)"
    if [ "$LOCK_BOOT" != "$BOOT_ID" ]; then
        rm -rf "$LOCKDIR" 2>/dev/null
    fi
fi

if ! mkdir "$LOCKDIR" 2>/dev/null; then
    log "another instance is running, exiting"
    exit 0
fi
printf '%s\n' "$BOOT_ID" > "$LOCKDIR/boot_id"
trap 'rm -rf "$LOCKDIR" 2>/dev/null' EXIT

# Re-check after acquiring lock
if [ -f "$DONEFILE" ] && [ "$(cat "$DONEFILE" 2>/dev/null)" = "$BOOT_ID" ]; then
    log "already applied for this boot (after lock), skipping"
    exit 0
fi

# 1. Wait for vibrator_5f sysfs nodes
i=0
while [ "$i" -lt 40 ]; do
    if [ -r "$SYSFS/f0_cali" ] && [ -w "$SYSFS/lra_f0" ]; then
        break
    fi
    sleep 1
    i=$((i + 1))
done

if [ ! -r "$SYSFS/f0_cali" ] || [ ! -w "$SYSFS/lra_f0" ]; then
    log "ERROR: $SYSFS/f0_cali or lra_f0 not ready after ${i}s"
    exit 1
fi

# 2. Wait for haptic_aac delayed chip_init_work_routine (load_chip_config) to complete.
#    It runs ~8s after ics_haptic_probe (~21s uptime) and overwrites F0 with 130 Hz (0x05C5).
j=0
loaded=0
while [ "$j" -lt 45 ]; do
    if dmesg 2>/dev/null | grep -q "chip config firmware size"; then
        loaded=1
        break
    fi
    up="$(cut -d. -f1 /proc/uptime 2>/dev/null)"
    if [ -n "$up" ] && [ "$up" -ge 35 ]; then
        loaded=2
        break
    fi
    sleep 1
    j=$((j + 1))
done
log "load_chip_config wait done: mode=$loaded waited=${j}s cali_done=$(getprop vendor.haptic.calibrate.done)"

# Let rt6010_chip_init + rt6010_set_waveform_data finish completely
sleep 1

# 3. Read factory calibrated F0 from private partition via read-only f0_cali sysfs.
#    NEVER read lra_f0 (lra_f0_show triggers calibration & writes private partition!).
RAW="$(cat "$SYSFS/f0_cali" 2>/dev/null)"
F0="$(printf '%s\n' "$RAW" | sed -n 's/.*f0 *= *\([0-9][0-9]*\).*/\1/p')"
log "f0_cali raw='$RAW' parsed F0='$F0'"

case "$F0" in
    ''|*[!0-9]*)
        log "ERROR: invalid F0 value '$F0', aborting"
        exit 1
        ;;
esac

if [ "$F0" -lt 1000 ] || [ "$F0" -gt 1800 ]; then
    log "ERROR: F0=$F0 out of safe range [1000..1800], aborting"
    exit 1
fi

# 4. Snapshot RT6010 regs 0x2D/0x2E before write
BEFORE="$(cat "$SYSFS/reg" 2>/dev/null | grep -E '^0x2[DE]=' | tr '\n' ' ')"
log "before write: $BEFORE"

# 5. Write calibrated F0 to volatile lra_f0 (updates haptic_data->f0 and RT6010 0x2E/0x2D only)
printf '%s\n' "$F0" > "$SYSFS/lra_f0"
RC=$?

AFTER="$(cat "$SYSFS/reg" 2>/dev/null | grep -E '^0x2[DE]=' | tr '\n' ' ')"
log "after write (rc=$RC): $AFTER cali_done=$(getprop vendor.haptic.calibrate.done) boot_completed=$(getprop sys.boot_completed)"

if [ "$RC" -eq 0 ]; then
    printf '%s\n' "$BOOT_ID" > "$DONEFILE"
fi
exit "$RC"
