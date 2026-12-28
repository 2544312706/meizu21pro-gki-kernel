#!/system/bin/sh
# MFGA Zero-Mount Mode via SUSFS open_redirect (uid_scheme=0: uid < 10000 only) + sus_map (all fonts)
# Adapted for MFGA 17.1.2+: preserves /data/fonts/system when gms_block purges GMS font caches,
# and caches synced font/XML fingerprint (.sync_stamp) to avoid redundant sync work on every boot.
# To revert to original OverlayFS mount: rm -f "$MODDIR/skip_mount" && reboot
MODDIR=${0%/*}

STATE_DIR="/data/adb/MFGA"
if [ -f "$STATE_DIR/gms_block" ] && [ -d /data/fonts ]; then
  rm -rf /data/fonts/files/* /data/fonts/config/* 2>/dev/null
  echo "$(date '+%m-%d %H:%M:%S') post-fs-data: purged GMS /data/fonts/{files,config}" >> "$STATE_DIR/boot.log" 2>/dev/null
fi

[ -f "$MODDIR/skip_mount" ] || exit 0

SUSFS="/data/adb/ksu/bin/ksu_susfs"
BB="/data/adb/ksu/bin/busybox"
[ -x "$SUSFS" ] || exit 0
[ -x "$BB" ] || BB="/data/adb/box_bll/bin/busybox"
[ -x "$BB" ] || exit 0

SRC_FONTS="$MODDIR/system/fonts"
SRC_XML="$MODDIR/system/etc/font_fallback.xml"
[ -f "$SRC_XML" ] || SRC_XML="$MODDIR/system/etc/fonts.xml"
[ -d "$SRC_FONTS" ] && [ -f "$SRC_XML" ] || exit 0

DST="/data/fonts/system"
LOG="$MODDIR/.zero_mount.log"
STOCK_LIST="$MODDIR/.stock_fonts.list"
EXTRA_LIST="$MODDIR/.extra_fonts.list"
ALL_LIST="$MODDIR/.all_fonts.list"
STAMP="$MODDIR/.sync_stamp"

CUR_STAMP="$(ls -ln "$SRC_FONTS" "$SRC_XML" 2>/dev/null)"
NEED_SYNC=1
if [ -s "$STAMP" ] && [ -s "$DST/font_fallback.xml" ] && [ -s "$DST/fonts.xml" ] \
   && [ -s "$STOCK_LIST" ] && [ -s "$ALL_LIST" ]; then
  OLD_STAMP="$(cat "$STAMP" 2>/dev/null)"
  if [ "$CUR_STAMP" = "$OLD_STAMP" ]; then
    NEED_SYNC=0
  fi
fi

if [ "$NEED_SYNC" -eq 1 ]; then
  mkdir -p "$DST"
  chmod 0755 "$DST"
  : > "$STOCK_LIST"
  : > "$EXTRA_LIST"
  : > "$ALL_LIST"

  for old in "$DST"/*; do
    [ -e "$old" ] || continue
    obn="${old##*/}"
    case "$obn" in
      font_fallback.xml|fonts.xml) continue ;;
    esac
    [ -f "$SRC_FONTS/$obn" ] || rm -f "$old"
  done

  for f in "$SRC_FONTS"/*; do
    [ -f "$f" ] || continue
    bn="${f##*/}"
    src_ino=$(stat -c '%i' "$f" 2>/dev/null)
    dst_ino=$(stat -c '%i' "$DST/$bn" 2>/dev/null || echo "")
    if [ -z "$dst_ino" ] || [ "$src_ino" != "$dst_ino" ]; then
      rm -f "$DST/$bn"
      ln "$f" "$DST/$bn" 2>/dev/null || cp -f "$f" "$DST/$bn"
    fi
    chmod 0644 "$DST/$bn"
    echo "$bn" >> "$ALL_LIST"
    if [ -f "/system/fonts/$bn" ]; then
      echo "$bn" >> "$STOCK_LIST"
    else
      echo "$bn" >> "$EXTRA_LIST"
    fi
  done

  "$BB" awk -v xml="$SRC_XML" -v extralist="$EXTRA_LIST" '
  BEGIN {
    while ((getline fn < extralist) > 0) {
      if (fn != "") extra[fn] = 1
    }
    close(extralist)
    while ((getline line < xml) > 0) {
      if (index(line, "<font") > 0) {
        pos = index(line, ">")
        if (pos > 0) {
          prefix = substr(line, 1, pos)
          rest = substr(line, pos + 1)
          match(rest, /^[[:space:]]*/)
          sp = substr(rest, 1, RLENGTH)
          after_sp = substr(rest, RLENGTH + 1)
          match(after_sp, /^[^[:space:]<]+/)
          tok = substr(after_sp, 1, RLENGTH)
          tail = substr(after_sp, RLENGTH + 1)
          if (tok in extra) {
            line = prefix sp "../../data/fonts/system/" tok tail
          }
        }
      }
      print line
    }
    close(xml)
  }
  ' > "$DST/font_fallback.xml.tmp"

  if [ -s "$DST/font_fallback.xml.tmp" ]; then
    mv -f "$DST/font_fallback.xml.tmp" "$DST/font_fallback.xml"
    cp -f "$DST/font_fallback.xml" "$DST/fonts.xml"
    chmod 0644 "$DST/font_fallback.xml" "$DST/fonts.xml"
  else
    rm -f "$DST/font_fallback.xml.tmp"
    echo "[mfga-zm] ERROR: empty generated XML, aborting redirects" > "$LOG"
    exit 1
  fi

  chcon -R u:object_r:system_file:s0 "$DST" 2>/dev/null || true
  printf '%s' "$CUR_STAMP" > "$STAMP"
fi

redir_ok=0
redir_err=0
for xml_target in /system/etc/font_fallback.xml /system/etc/fonts.xml; do
  bn="${xml_target##*/}"
  if [ -f "$xml_target" ]; then
    if "$SUSFS" add_open_redirect "$xml_target" "$DST/$bn" 0 >/dev/null 2>&1; then
      redir_ok=$((redir_ok + 1))
    else
      redir_err=$((redir_err + 1))
    fi
  fi
done

while IFS= read -r bn; do
  [ -n "$bn" ] || continue
  if "$SUSFS" add_open_redirect "/system/fonts/$bn" "$DST/$bn" 0 >/dev/null 2>&1; then
    redir_ok=$((redir_ok + 1))
  else
    redir_err=$((redir_err + 1))
  fi
done < "$STOCK_LIST"

map_ok=0
map_err=0
while IFS= read -r bn; do
  [ -n "$bn" ] || continue
  if "$SUSFS" add_sus_map "$DST/$bn" >/dev/null 2>&1; then
    map_ok=$((map_ok + 1))
  else
    map_err=$((map_err + 1))
  fi
done < "$ALL_LIST"

echo "[mfga-zm] done sync=$NEED_SYNC redir_ok=$redir_ok redir_err=$redir_err map_ok=$map_ok map_err=$map_err" > "$LOG"
