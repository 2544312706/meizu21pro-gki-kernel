# KernelGKI — Meizu 21 Pro (Flyme 12.7.0.0A) SukiSU-Nova + SUSFS + KPM + SmartSwap GKI 工程

本仓库用于 **Meizu 21 Pro (`meizu21Pro` / `m2481`, SM8650)** Flyme 12.7.0.0A 的固件二进制取证、KMI/ABI 兼容性审计、以及 **SukiSU-Nova (`builtin`) + SUSFS + KPM + 保留原厂 SmartSwap** GKI 内核的自动化编译、验收与重打包。

> 大体积固件文件（如 `12.7.0.0.zip`、`output/*.img`、解包 `.ko`、AOSP `.stg`）均已通过 `.gitignore` 排除在 Git 版本控制之外。

## 目录结构

- `.github/workflows/build-meizu21pro-gki.yml`：GitHub Actions 一键编译工作流（AOSP `android14-6.1` + 官方 `clang-r487747c` + SukiSU-Nova `builtin` + SUSFS `gki-android14-6.1` + KPM `patch_linux` + Kconfig/ABI 双硬门禁 + AnyKernel3 打包）。
- `patches/`：基于真实 AOSP `android14-6.1` 源码验证零冲突的 3 份定向补丁：
  - `01-meizu-filename-refcnt-abi.patch`：复现 `struct filename.refcnt`（`int` → `atomic_t`，无 `__GENKSYMS__` 保护），还原 86 个漂移 CRC。
  - `02-meizu-qcom-hw-exports.patch`：补齐 `scsi_execute_cmd_len`（UFS）与 `pm_system_irq_wakeup`（Wi-Fi / Glink）。
  - `03-meizu-smartswap-zram.patch`：按原厂 ARM64 反汇编精确还原 `mem_cgroup_id_put2` 与 `android_vh_smartzram_tune_swappiness`（保留原厂 SmartSwap）。
- `configs/meizu21pro-smartswap-sukisu.fragment`：SmartSwap + SukiSU-Nova + SUSFS + KPM 精确 Kconfig 碎片。
- `specs/meizu21pro-12.7.0.0A-abi-baseline.json`：Flyme 12.7.0.0A 机器可校验 ABI 黄金基线。
- `scripts/`：
  - `erofs_reader.py`：纯 Python EROFS 只读解包库。
  - `inspect_firmware.py`：解析全量包元数据、`boot.img` / `init_boot.img`（Header v4 + IKCONFIG）及 `vbmeta*.img`。
  - `audit_abi.py`：解析 `vendor_boot.img` / `vendor_dlkm.img` / `system_dlkm.img` 执行全量 ABI 审计，或校验编译产物 `Module.symvers`（支持 `--require-smartswap`）。
  - `diff_btf.py`：从 `boot.img` 内嵌 BTF 比对 AOSP STG 结构体。
  - `verify_kconfig.py`：编译前强制校验 `.config` 的 29 项不变量。
  - `repack_boot_v4.py`：纯 Python 重打包原厂 `boot.img`（仅替换 `kernel`，自动剥离旧 AVB Footer；可选 `--with-unsigned-avb` 附加标准无签名 AVB0 SHA-256 Footer）。
- `llmdoc/`：由 `@tokenroll/llmdoc` V3 管理的持久化架构、约束与刷机/编译指南知识图谱。

## 快速用法

```bash
# 1. 在 GitHub Actions 手动触发 Build Meizu 21 Pro GKI，下载产物 Image（已注入 KPM）或 AnyKernel3.zip

# 2. 本地基于原厂 output/boot.img 重打包（自动清除损坏的旧 AVB Footer）
python scripts/repack_boot_v4.py --kernel path/to/Image --out boot-sukisu.img

# （仅当 ABL 严格要求存在 AVB Footer 结构时使用无签名标准 Footer 模式）
python scripts/repack_boot_v4.py --kernel path/to/Image --out boot-sukisu-avb.img --with-unsigned-avb

# 3. 刷机（若此前用过 LKM 模式，先恢复原厂 init_boot.img！）
fastboot flash init_boot output/init_boot.img
fastboot flash boot boot-sukisu.img
```
