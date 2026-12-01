#!/system/bin/sh
MODDIR=${0%/*}

# 等待用户解锁
Wait_until_login() {
  while [ "$(getprop sys.boot_completed)" != "1" ]; do
    sleep 1
  done

  while [ ! -d "/sdcard/Android" ]; do
    sleep 1
  done
}
Wait_until_login

chmod 0755 "$MODDIR/cron.sh" "$MODDIR/battery/battery.sh"

# 拉起每小时整点刷新任务并立即更新一次
/system/bin/sh "$MODDIR/cron.sh"
/system/bin/sh "$MODDIR/battery/battery.sh"
