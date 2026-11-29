# KernelGKI — Meizu 21 Pro (Flyme 12.7.0.0A) SukiSU GKI 内核分析与适配工作区

本仓库用于对 **Meizu 21 Pro (`meizu21Pro` / `m2481`, SM8650)** 官方固件进行二进制取证、KMI/ABI 兼容性审计、BTF 结构体比对以及 **SukiSU-Ultra GKI 内核** 自编译验收。

> 大体积固件文件（如 `12.7.0.0.zip`、`output/*.img`、解包出的 `.ko`、AOSP `.stg` 参考基线）均已通过 `.gitignore` 排除在 Git 版本控制之外。

## 目录结构

- `scripts/erofs_reader.py`：纯 Python EROFS 只读解包库（支持 Android 4KB LZ4 + `ZERO_PADDING` 镜像，无外部二进制依赖）。
- `scripts/inspect_firmware.py`：解析官方全量包元数据、Android Boot Header v4 (`boot.img` / `init_boot.img` / `vendor_boot.img`)、AVB (`vbmeta*.img`) 及内核内嵌 `IKCONFIG`。
- `scripts/audit_abi.py`：提取全机内核模块（`vendor_boot` + `vendor_dlkm` + `system_dlkm`），对照 AOSP `android14-6.1` `.stg` 基线执行逐符号/CRC 与级联依赖审计；支持 `--verify-symvers` 校验自编译内核产物 `Module.symvers`。
- `scripts/diff_btf.py`：从 `boot.img` 内嵌 BTF 提取全部结构体与枚举定义，对照 AOSP `.stg` 定位破坏 `genksyms` CRC 的精确字段改动。
- `specs/meizu21pro-12.7.0.0A-abi-baseline.json`：Flyme 12.7.0.0A 固件的机器可校验 ABI 黄金基线（86 个漂移 CRC、15 个缺失符号、关键 BTF 原型及自编译配置约束）。
- `llmdoc/`：由 `@tokenroll/llmdoc` V3 管理的持久化架构、约束与刷机/编译指南知识图谱。

## 快速用法

将官方全量包（如 `12.7.0.0.zip`）与解包出的分区镜像放在 `output/` 目录后：

```bash
# 1. 检查固件头部、AVB 与原厂 IKCONFIG
python scripts/inspect_firmware.py

# 2. 全量 696 模块 ABI / CRC 审计（需提供 AOSP android14-6.1 abi_gki_aarch64.stg）
python scripts/audit_abi.py --stg ref/abi_gki_aarch64.stg

# 3. 校验自编译 SukiSU GKI 内核的 Module.symvers 是否满足全部 86 个漂移 CRC 与硬件必需符号
python scripts/audit_abi.py --verify-symvers path/to/Module.symvers

# 4. 对比新版本 boot.img BTF 与 AOSP STG，排查新的 KMI 破坏性改动
python scripts/diff_btf.py --stg ref/abi_gki_aarch64.stg
```
