# mfga-zm-reinforce: re-ensure open_redirect & sus_map flags after boot settles
if [ -f "$MODDIR/skip_mount" ] && [ -x /data/adb/ksu/bin/ksu_susfs ]; then
  SUSFS="/data/adb/ksu/bin/ksu_susfs"
  DST="/data/fonts/system"
  for xml_target in /system/etc/font_fallback.xml /system/etc/fonts.xml; do
    bn="${xml_target##*/}"
    [ -f "$xml_target" ] && [ -f "$DST/$bn" ] && "$SUSFS" add_open_redirect "$xml_target" "$DST/$bn" 0 >/dev/null 2>&1
  done
  if [ -f "$MODDIR/.stock_fonts.list" ]; then
    while IFS= read -r bn; do
      [ -n "$bn" ] && [ -f "/system/fonts/$bn" ] && [ -f "$DST/$bn" ] && "$SUSFS" add_open_redirect "/system/fonts/$bn" "$DST/$bn" 0 >/dev/null 2>&1
    done < "$MODDIR/.stock_fonts.list"
  fi
  if [ -f "$MODDIR/.all_fonts.list" ]; then
    while IFS= read -r bn; do
      [ -n "$bn" ] && [ -f "$DST/$bn" ] && "$SUSFS" add_sus_map "$DST/$bn" >/dev/null 2>&1
    done < "$MODDIR/.all_fonts.list"
  fi
fi
