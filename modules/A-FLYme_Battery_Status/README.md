# A-FLYme 电池健康度 — Meizu 21 Pro 自用修复版（个人可选 KSU 模块）

> 本模块基于原作者 `AieXile` 的 `A-FLYme电池健康度` (`V6.4.1`) 针对 **Meizu 21 Pro (`meizu21Pro` / `M2481`)** 进行自用修复，仅收录在仓库供个人自用，**不包含在官方 Release 附件中**。

## 修复内容

1. **修复售后健康度显示 `N/A`**
   - 魅族 21 Pro 系统属性 `ro.product.system.device` 实测为 `meizu21Pro`（`P` 大写），原脚本 `case` 分支写为全小写 `"meizu21pro"` 导致匹配失败。
   - 改为优先通过 `getprop ro.product.system.device` 读取（回退 `/system/build.prop`），同时兼容 `meizu21Pro|meizu21pro`。
2. **核对并修正魅族 21 Pro (`BA481`) 电池容量基准**
   - 原脚本硬编码 `5200000`（5200 mAh）与 21 Pro 实际参数不符。
   - 经对 Flyme `12.7.0.0A` 原厂内核驱动 `/vendor/lib/modules/mz_chg_interface.ko` 中 `soh_show()` 反汇编确认，官方系统节点 `/sys/class/meizu/charger/wired/soh` 按电池 `model_name` 精确区分两款 `BA481` 电芯的基准容量：
     - 冠宇电芯（`MEIZU-V1-4.53-SCUD-GY-20230807-BA481`）：**4930 mAh** (`4930000` µAh)
     - ATL 电芯（`MEIZU-V2-4.53-SCUD-ATL-20231122-BA481`）：**4877 mAh** (`4877000` µAh)
   - 修复后的 `battery/battery.sh` 自动读取 `/sys/class/power_supply/battery/model_name` 并对齐原厂内核基准容量计算售后健康度（保留两位小数），同时“实际健康度”继续基于底层燃油计 `charge_full_design`（5190 mAh）计算。
   - 附各容量口径对照：底层设计满充 `charge_full_design` = `5190 mAh`；官方宣传典型值 / `power_profile.xml` = `5050 mAh`；原厂内核 SOH 额定基准 = `4930 mAh`（GY）/ `4877 mAh`（ATL）。
3. **修复 KernelSU / SukiSU 下 `cron.sh` 定时任务未启动**
   - 原 `cron.sh` 通过非交互 `alias` 指向不存在的 `/data/adb/busybox/crond`，导致 `crond` 未运行、模块仅开机刷新一次。
   - 改为直接探测并拉起 `/data/adb/ksu/bin/busybox crond`（兼容 APatch / Magisk），启动前自动清理同目录旧 `crond` 实例防重复；`battery/battery.sh` 显式补齐 `PATH` 以兼容 `crond` 极简环境，并优先直读 `/sys/class/power_supply/battery` 避免全盘扫描 `/sys/devices/`。

## 打包与安装

将模块脚本文件（排除本 `README.md`，保持 LF 换行）打为 `.zip` 根目录后在 SukiSU / KernelSU Manager 中刷入并重启即可：

```bash
cd modules/A-FLYme_Battery_Status
zip -r ../../A-FLYme_Battery_Status.zip module.prop service.sh cron.sh changelog.txt battery/battery.sh
```

模块安装后会在每次开机解锁及每小时整点自动刷新 `module.prop` 中的 `description` 展示，随时可在管理器中停用或卸载。
