# KernelGKI — Meizu 21 Pro (Flyme 12.7.0.0A)

[![License: GPL v2](https://img.shields.io/badge/License-GPL%20v2-blue.svg)](https://www.gnu.org/licenses/old-licenses/gpl-2.0.en.html)

面向 **Meizu 21 Pro（`meizu21Pro` / `m2481`，SM8650）Flyme `12.7.0.0A`** 的 GKI 内核适配、门禁审计与原厂 AVB0 重打包工程。基于 AOSP Android 14 / Linux `6.1.25`，内置 **BakaSU（`v1.0.0+`，UAPI `7`，Multi-Manager）+ SUSFS `v2.4.0`** 与可选 **Droidspaces** 容器支持（兼容 **Zygisk Next `v1.5.4+`**），完整保留原厂 SmartSwap、温控 uclamp、内存调优与 Binder 防骚扰特性，无 KPM 门禁后二进制改写。

> [!CAUTION]
> **免责声明**
> 1. 解锁 Bootloader、刷入第三方内核或修改系统分区存在设备无法启动、数据丢失、丧失保修或安全类应用异常等风险。
> 2. 本项目源码、脚本、补丁及预编译镜像仅供学习与个人研究，按“现状（AS IS）”提供，不附带任何担保。
> 3. 刷入前请务必完整备份原厂 `boot_a`/`boot_b`、`init_boot_a`/`init_boot_b`、`vbmeta*` 分区及重要数据；相关风险与损失由使用者自行承担。
> 4. 当前构建与验证**仅针对 Meizu 21 Pro（`m2481`）Flyme `12.7.0.0A`**，请勿跨机型或跨系统版本盲目通刷。

---

## 当前版本（v2.0）

前往 [Releases](https://github.com/2544312706/meizu21pro-gki-kernel/releases/latest) 下载对应变体并核对 `SHA256SUMS.txt`（两变体均内置 BakaSU `v1.0.0` + SUSFS `v2.4.0` 与全套原厂特性）：

| 变体 | `boot.img` 文件名（96 MB，含原厂 AVB0 SPL） | 适用场景 |
| :--- | :--- | :--- |
| **Droidspaces** | `boot-meizu21Pro-12.7.0.0A-6.1.25-BakaSU-SUSFS-Droidspaces-v2.0.img` | 需要 Linux 容器（Droidspaces）的全功能版 |
| **Standard** | `boot-meizu21Pro-12.7.0.0A-6.1.25-BakaSU-SUSFS-Standard-v2.0.img` | 日常主力版（不含容器配置，推荐） |

> [!IMPORTANT]
> 请配套使用 **BakaSU `v1.0.0+`（UAPI `7`）** 或支持 UAPI `7` 的官方 KernelSU / KOWSU 管理器（已启用 `CONFIG_KSU_MULTI_MANAGER_SUPPORT=y`），可直接搭配 **Zygisk Next `v1.5.4+`** 使用。

---

## 实机验证状态

已在 **Meizu 21 Pro（`m2481`）Flyme `12.7.0.0A`** 完成两层实机验收（开机冒烟 + 运行期健康度）：

| 项目 | 验证结果 |
| :--- | :--- |
| 内核基线 | AOSP `6.1.25`（`deprecated/android14-6.1-2023-10` 锁版提交 `0d892153`）+ 官方 `clang-r487747c`，`/proc/version` 与原厂字节级一致 |
| Root 与 UAPI | BakaSU `v1.0.0`（`builtin`, `35341`, **UAPI `7`**, `CONFIG_KSU_SUSFS` 内联钩子 + Multi-Manager），`uid=0(root)` / `u:r:ksu:s0` 与 `preinit/runner.elf` 正常激活；内置目标全链路锁定 `ksu.o` / `ksu-objs`，不暴露 `/sys/module/kernelsu`；无 KPM 二进制注入，门禁校验 `Image` 与最终打包 `Image` 字节级一致 |
| 隐藏与隔离 | SUSFS `v2.4.0`（10 项特性全启，含 VFS/readdir/maps 热路径优化）+ `selinux_hide`（BakaSU 原生 `selinux_hide_susfs.c` 与 `patches/07` 双重对齐 `avd.seqno`）+ 默认跨应用 `priority`/`ioprio` UID 隔离（零配置替代 `fgetpriority.ko`） |
| Droidspaces | 基于 `ANDROID_KABI_RESERVE(6..8)` 零漂移启用全命名空间、`SYSVIPC`、`POSIX_MQUEUE`、IPv6 NAT / Macvlan / IPSet |
| 全机 ABI 与 kCFI | **56/56**（含容器）与 **41/41** Kconfig、**30/30** kCFI 哈希、全机 696 模块 **3,281/3,281** 符号源码级零漂移（0 改写）；开机 471 模块零 `Unknown symbol` / CRC 失配 / `CFI failure` / `Oops` / `BUG:` |
| 原厂特性与运行期优化 | 11 项魅族私有 vendor hook 零空桩（SmartSwap、温控 uclamp、内存保护、Binder 防骚扰）；开机 `powersave→performance` 加速并自动切回 `walt`、`kcompactd0` 防活锁（`pgmigrate` 成功率 `99.97%`）与马达 HAL `VmSwap=0 kB`、同进程 `SIGURG` 与 `commtracer` BPF 虚假 AVC 均归 `0` |
| AVB0 与基础硬件 | 保留原厂 `rollback_index=1696464000` 与 `SPL:0x297A`（Gate 5 强校验），KeyMint `/data` 解密正常；Zygisk Next 6 模块全绿，Wi-Fi、蓝牙、蜂窝、相机、触控均正常 |

---

## 快速刷入与回滚

```bash
# 0. 核对下载文件完整性
sha256sum -c SHA256SUMS.txt

# 1. 进入 Fastboot 并确认当前活跃槽位（以下以 b 槽为例，若为 a 请替换为 _a）
adb reboot bootloader
fastboot getvar current-slot

# 2. 【关键】若此前用过 Magisk / KernelSU / SukiSU LKM 修补过 init_boot，务必先复原原厂 init_boot.img
fastboot flash init_boot_b /path/to/stock_init_boot.img

# 3. 刷入保留原厂 AVB0 SPL 属性的 boot 镜像（以标准版为例）
fastboot flash boot_b boot-meizu21Pro-12.7.0.0A-6.1.25-BakaSU-SUSFS-Standard-v2.0.img
fastboot reboot
```

> [!NOTE]
> 魅族 21 Pro 启动链要求 `boot` 分区带有合法 `AVBf` Footer 并保留原厂 `AVB0` `rollback_index` 与 `SPL:0x297A`；自行使用 `scripts/repack_boot_v4.py` 重打包时务必传 `--with-unsigned-avb`，切勿盲刷空 `vbmeta`。

**回滚原厂**：
```bash
fastboot flash boot_b /path/to/backup/boot_b.img
fastboot flash init_boot_b /path/to/backup/init_boot_b.img
fastboot reboot
```

---

## 本地编译与 GitHub Actions

**WSL2 本地构建**（复用 `~/kgki_build` 缓存与增量 `out/`，自动跑完五道硬门禁：Kconfig / kCFI / ABI + 3,281 符号全量校验 / AVB0 重打包与 Gate 5 校验，并生成 `BUILD_INFO.txt` / `SHA256SUMS.txt`）：
```bash
bash scripts/build_wsl2.sh                                # Droidspaces
bash scripts/build_wsl2.sh --no-droidspaces               # Standard
bash scripts/build_wsl2.sh --all-variants --version v2.0  # 双变体一键构建
```

**GitHub Actions**：
- **手动单变体**：运行 `Build Meizu 21 Pro GKI (BakaSU + SUSFS + Droidspaces)`，全依赖锁版 + 五道硬门禁，产出 `boot.img`、`Image`、`AnyKernel3.zip` 与 `BUILD_INFO`。
- **自动发版**：`Auto-Build & Publish Release on BakaSU Stable Update` 每日定时巡检上游 `Baka-SU/BakaSU` 正式稳定版与 UAPI 版本，全门禁通过后自动发布 `Latest` Release。

---

## 目录概览

| 路径 | 说明 |
| :--- | :--- |
| `.github/workflows/` | 单变体编译与 BakaSU 稳定版自动发布工作流（锁版基线 + 五道硬门禁） |
| `patches/` | 15 份零冲突内核补丁：`00` SUSFS 6.1.25 移植、`01`–`04`/`06`/`08` 原厂 ABI/SmartSwap/uclamp/MM/Binder 与 kCFI 对齐、`05`/`07`/`09`/`14` SUSFS 性能/SELinux `seqno`/默认跨应用 priority 隔离、`10` Droidspaces kABI、`11`–`13` 开机调频/内存整理与马达防换出/日志与 BPF 审计修复 |
| `configs/` | BakaSU 基础与 Droidspaces Kconfig fragment |
| `specs/` | Flyme `12.7.0.0A` ABI 基线、696 模块 3,281 符号全量 CRC 基线、AVB0 Boot Header v4 模板与上游发版状态 |
| `scripts/` | 固件取证、Kconfig/kCFI/ABI 门禁、AVB0 重打包、上游版本检查与 WSL2 构建脚本 |
| `tests/` | 构建辅助脚本单元测试 |
| `modules/` | 个人自用可选模块与工具（LRA F0 校准恢复、电池健康度修复、搜狗输入法 Win11 Emoji 替换），不随 Release 分发 |
| `llmdoc/` | 项目持久化架构、ABI/kCFI/AVB0 契约与编译刷机知识库 |

---

## 致谢与许可

感谢以下开源项目与社区参考：
- [FengFaQ/MEIZU21GKI](https://github.com/FengFaQ/MEIZU21GKI) · [h1k4r/m2481-kernel](https://github.com/h1k4r/m2481-kernel) · [ravindu644/Droidspaces-OSS](https://github.com/ravindu644/Droidspaces-OSS)
- [Baka-SU/BakaSU](https://github.com/Baka-SU/BakaSU) · [susfs4ksu](https://gitlab.com/simonpunk/susfs4ksu) · [osm0sis/AnyKernel3](https://github.com/osm0sis/AnyKernel3)

开源协议：**GNU General Public License v2.0 only (`GPL-2.0-only`)**。
