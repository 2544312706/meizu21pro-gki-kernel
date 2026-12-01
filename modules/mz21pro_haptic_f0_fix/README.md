# Meizu 21 Pro Haptic F0 Fix（个人可选 KSU 模块）

> 本模块仅收录在仓库供个人自用，**不包含在官方 Release 附件中**。

## 问题根因（Flyme 12.7.0.0A 原厂 `haptic_aac.ko` 初始化时序 Bug）

1. 开机约 `13s`：`ics_haptic_probe` 通过 `meizu_private.ko` 从本机 `private` 分区正确读取出厂单机校准的谐振频率 F0（例如 `1250` = `125.0 Hz`），写入驱动 `haptic_data->f0` 与 RT6010 芯片寄存器 `0x2D/0x2E`。
2. 开机约 `21s`（延迟 8 秒的 `chip_init_work_routine`）：`load_chip_config` → `rt6010_chip_init` 加载通用固件 `/vendor/firmware/haptic_config.bin`，将其中的标称默认值 `0x05C5`（`130.0 Hz` / `1299`）**直接覆写**到 `0x2D/0x2E` 与 `haptic_data->f0`，且未恢复出厂校准值。
3. `sys.boot_completed=1` 时：`vendor.qti.hardware.vibrator.service` 通过 `RICHTAP_GET_F0` 读到的始终是被覆写后的 `1299`（取整 `129 Hz`）。

## 修复原理与安全边界

- **零挂载 / 零策略修改**：不包含 `system/`、`vendor/` 或 `sepolicy.rule`，不做任何 overlay/bind-mount，跑完即退出无后台常驻。
- **不硬编码频率、不改写 `private` 分区**：
  - 仅在 `load_chip_config` 完成后**只读** `/sys/class/leds/vibrator_5f/f0_cali`（反汇编确认其仅调用 `read_freq_data_form_slot` 读取本机出厂校准值，不写分区）。
  - 校验数值处于 `[1000..1800]` 安全范围后，仅**写入** `/sys/class/leds/vibrator_5f/lra_f0`（反汇编确认 `lra_f0_store` 仅更新易失的内核 `haptic_data->f0` 与 RT6010 寄存器 `0x2E/0x2D`，不触碰 `private` 分区）。
  - **严禁读取 `/sys/class/leds/vibrator_5f/lra_f0`**（`lra_f0_show` 会触发自动重新校准并覆写 `private` 分区）。
- 在 `post-fs-data` 后台拉起（`service.sh` 兜底），在 `sys.boot_completed=1` 之前数十秒即可恢复出厂 F0，使马达 HAL 原生按本机出厂谐振频率初始化位移均衡器。

## 打包与安装

将本目录内 4 个文件（`module.prop`、`post-fs-data.sh`、`service.sh`、`fix_f0.sh`，保持 LF 换行）直接打为 `.zip` 根目录后在 SukiSU Manager 中刷入并重启即可：

```bash
cd modules/mz21pro_haptic_f0_fix
zip -r ../../mz21pro_haptic_f0_fix.zip module.prop post-fs-data.sh service.sh fix_f0.sh
```

运行日志位于手机 `/data/adb/modules/mz21pro_haptic_f0_fix/last_run.log`，随时可在 SukiSU Manager 中停用或卸载。
