#!/system/bin/sh
export PATH="/data/adb/ksu/bin:/data/adb/ap/bin:/system/bin:/vendor/bin:$PATH"

MODDIR=${0%/*}
PARENTDIR=$(dirname "$MODDIR")

# 获取设备型号（优先 getprop，回退 /system/build.prop）
device=$(getprop ro.product.system.device 2>/dev/null | tr -d '\r\n')
[ -z "$device" ] && device=$(grep -m 1 '^ro\.product\.system\.device=' /system/build.prop 2>/dev/null | cut -d'=' -f2 | tr -d '\r\n')

# 查找电池信息路径（优先直接读取 sysfs 软链）
if [ -d "/sys/class/power_supply/battery" ]; then
    battery="/sys/class/power_supply/battery"
else
    battery=$(find /sys/devices/ -iname "battery" -type d 2>/dev/null | head -n 1)
fi

[ -z "$battery" ] && exit 1

# 读取电池信息
health=$(cat "${battery}/health" 2>/dev/null | tr -d '\r\n')
cfd=$(cat "${battery}/charge_full_design" 2>/dev/null | tr -d '\r\n')
cf=$(cat "${battery}/charge_full" 2>/dev/null | tr -d '\r\n')
cc=$(cat "${battery}/cycle_count" 2>/dev/null | tr -d '\r\n')
batt_model=$(cat "${battery}/model_name" 2>/dev/null | tr -d '\r\n')

[ -z "$cfd" ] || [ -z "$cf" ] && exit 1

charge_full_design=$((cfd / 1000))
charge_full=$((cf / 1000))
bfb=$(awk -v cf="$cf" -v cfd="$cfd" 'BEGIN {printf "%.2f", cf*100/cfd}')

# 计算售后健康度（对齐魅族 21 Pro 原厂内核 mz_chg_interface.ko soh_show 基准容量）
# BA481 V1-SCUD-GY (冠宇电芯): 4930 mAh; V2-SCUD-ATL (ATL电芯): 4877 mAh
case "$device" in
    meizu21Pro|meizu21pro)
        case "$batt_model" in
            *V2*ATL*BA481*)
                after_sale_base=4877000
                ;;
            *)
                after_sale_base=4930000
                ;;
        esac
        after_sale=$(awk -v cf="$cf" -v base="$after_sale_base" 'BEGIN {printf "%.2f", cf*100/base}')"%"
        ;;
    *)
        after_sale="N/A"
        ;;
esac

# 构建设备信息字符串
devices="•电池状态:${health} •实际容量:${charge_full_design}mAh •当前容量:${charge_full}mAh •实际健康度:${bfb}% •售后健康度:${after_sale} •循环次数:${cc}次"

# 更新 module.prop 文件
sed -i '/^description=/d' "$PARENTDIR/module.prop"
printf 'description=%s\n' "$devices" >> "$PARENTDIR/module.prop"
