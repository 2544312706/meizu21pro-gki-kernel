# KernelGKI — Meizu 21 Pro (Flyme 12.7.0.0A) SukiSU-Nova + SUSFS + KPM + Droidspaces GKI 工程

[![License: GPL v2](https://img.shields.io/badge/License-GPL%20v2-blue.svg)](https://www.gnu.org/licenses/old-licenses/gpl-2.0.en.html)

本仓库用于 **Meizu 21 Pro (`meizu21Pro` / `m2481`, SM8650)** Flyme `12.7.0.0A` 的固件二进制取证、KMI/ABI 与 kCFI 兼容性审计，以及 **SukiSU-Nova (`builtin`) + SUSFS v2.4.0 + KPM (`KernelPatch 0xe00 ABI v2`) + Droidspaces（GKI kABI-safe）** GKI 内核的本地 WSL2 加速编译、GitHub Actions 构建、门禁验收与原厂 AVB0 重打包（完整保留全部原厂特性，包括 SmartSwap、温控 uclamp、内存调优与 Binder 防骚扰）。

> [!CAUTION]
> **免责声明（Disclaimer）**
> 1. 解锁 Bootloader、刷入第三方内核或修改系统分区存在**设备变砖、个人数据丢失、丧失官方保修、以及金融/安全类应用异常**等风险。
> 2. 本项目源码、脚本、补丁及 Releases 中的预编译镜像**仅供学习与个人研究使用**，按“现状（AS IS）”提供，不附带任何明示或暗示的担保。
> 3. 刷入任何镜像前，**务必提前完整备份原厂 `boot_a`/`boot_b`、`init_boot_a`/`init_boot_b`、`vbmeta*` 分区及手机内重要数据**。
> 4. 因使用本项目或刷入相关镜像造成的任何设备损坏、数据丢失或其他直接/间接损失，均由使用者自行承担，项目作者不承担任何责任。
> 5. 当前实机验证与 Releases 预编译镜像**仅针对 Meizu 21 Pro (`m2481`) Flyme `12.7.0.0A`**；跨机型或跨系统版本存在 KMI/ABI、kCFI 哈希与 AVB SPL 差异，请勿盲目通刷。

---

## 实机验证状态（v1.5：开机提速 + 内存整理/马达防换出 + 日志与 BPF 审计根治）

已在真机 **Meizu 21 Pro (`m2481`) Flyme `12.7.0.0A`** 实机验证核心功能正常运行：

| 项目 | 实机验证结果 |
| :--- | :--- |
| 内核基线 | AOSP `deprecated/android14-6.1-2023-10`（`6.1.25-android14-11-maybe-dirty`）+ 官方 `clang-r487747c`，`/proc/version` 与原厂字节级一致 |
| Root 方案 | **SukiSU-Nova `v3.0.0` (`builtin`)**，`uid=0(root)` / `u:r:ksu:s0` 正常 |
| 隐藏框架 | **SUSFS `v2.4.0`**（含 `readdir`/`maps` 锁优化 + VFS `lookup_fast`/`stat`/`fd` 内联 O(1) 位检测短路）+ SukiSU `selinux_hide` 实机生效，春秋检测 `SELinux access seqno` 与 `Tampered kernel` 双项告警均已消除 |
| 内核模块扩展（KPM） | **KernelPatch `0xe00` ABI v2** 实机激活（`ksud kpm version` 返回 `3584 (20:07:48 Oct 27 2026)`） |
| 容器运行时（Droidspaces） | **GKI kABI-safe 完整集成**（`ANDROID_KABI_RESERVE(6..8)` 零漂移）：实机验证 `mnt`/`pid`/`uts`/`ipc`/`net`/`user`/`cgroup` 全命名空间、`devtmpfs`/`overlay`/`cgroup2`/`fuse`/`mqueue`、`SYSVIPC`/`POSIX_MQUEUE`/IPv6 NAT/Macvlan/IPSet，且 `unshare -p -f -i -u -m`（`pid=1`）与 `unshare -U -r`（`uid=0`）实测通过 |
| 全机驱动与符号审计 | 全机 696 个内核模块 **3,281 / 3,281** 符号源码级零缺失零失配（含 `wait_spam_info` 原生 CRC `0x337267f8`，0 次二进制改写）；开机 472 模块 0 `Unknown symbol` / 0 CRC 失配 / 0 `CFI failure` / 0 `Oops` |
| kCFI 哈希校验 | **30 / 30** 项 kCFI 类型哈希（15 项核心/uclamp/动态查找前导哈希 + 14 项魅族/vmscan `__traceiter_*` 回调哈希 + 1 项 `binder_ioctl -> wait_spam_info` 间调哈希）100% 匹配 |
| 原厂温控、内存、SmartSwap 与冻结防骚扰 | 全机魅族私有 vendor hook 彻底零空桩：还原 `sysctl_sched_uclamp_get/set`、全部内存调优 hook（含 MGLRU `shrink_one()` 的 `android_vh_shrink_node_memcgs` 与 `android_vh_tune_scan_type` `char *` 对齐）、Binder 冻结防骚扰 hook 与 `wait_spam_info`，原厂 SmartSwap 默认保留 |
| 开机提速（`patches/11`） | 拦截高通 cmdline `powersave` 改为开机 `performance`（60s 自动回退 `schedutil` 保底，开机完成后切回原厂 `walt`）并静默 `sucompat` 254 条开机刷屏；真机 `BOOTPROF` `boot_completed` 由 `42.53s` 降至 **`21.59s`**（**-49.2%**） |
| 内存整理与马达防换出（`patches/12`） | 根治开启高 ZRAM / 内存扩展（SmartSwap）下 `kcompactd0` 活锁（`compact_unevictable_allowed` 默认 `0`、按需唤醒与主动整理指数退避 `32s→256s` 解耦、单 pageblock 节流削减 ~95% `zone->lock` 争抢，实测主动整理迁移成功率 **`99.88%`**、`[kcompactd0]` CPU **`0.0%`**），并常驻保护 `/vendor/bin/*vibrator*` HAL ~1.3 MB 匿名页（实测 **`VmSwap=0 kB`**），消除打字震动延迟与连震 |
| 运行期日志降噪与 BPF 审计修复（`patches/13`） | 静默同线程组内 Go 运行时 `SIGURG (23)` 触发的 `mz_debug_vendor_hooks` 刷屏（`clash`/`scene-daemon` 运行中 **`0`** 条 `sig 23`）；引入 Linux 上游 `__sys_bpf()` 修复消除 `/system/bin/commtracer` 每秒 ~312 次虚假 `avc: denied { bpf }` 审计风暴（实测 `dmesg`/`logcat` **`0`** 条） |
| AVB0 & `/data` 解密 | 完整保留原厂 `rollback_index=1696464000` 及 `AvbPropertyDescriptor`（`SPL:0x297A`），Android 14 KeyMint 解密正常无退回 Recovery |
| 基础硬件 | Wi-Fi、蓝牙、蜂窝网络/通话、相机、触控均实测正常 |

---

## 目录结构

> 大体积固件、解包镜像、`backup/`、`dist/` 与 `.ko` 均通过 `.gitignore` 排除在 Git 版本控制之外。

- `.github/workflows/build-meizu21pro-gki.yml`：GitHub Actions 可复用单变体编译工作流（AOSP `deprecated/android14-6.1-2023-10` + `clang-r487747c` + SukiSU-Nova `builtin` + SUSFS + `kptools-linux` + `kpimg` KPM 注入 + Kconfig/30 项 kCFI/全机 696 模块 3,281 符号零漂移/AVB0 SPL `0x297A` 五道硬门禁 + 96 MB `boot.img` & `AnyKernel3` 打包）。
- `.github/workflows/auto-release-stable.yml`：GitHub Actions 稳定版自动跟进流水线（每日定时巡检上游 SukiSU-Nova 正式稳定版与 `builtin` 分支同步状态，自动跳过 `prerelease`/`manager-ci`；检测到新稳定版且内核源码已同步时并行编译双变体，五道硬门禁全绿后自动更新状态并发布公开 `Latest` Release，任一门禁失败则阻断发布并自动提 Issue 告警）。
- `patches/`：在纯净 AOSP `deprecated/android14-6.1-2023-10` 上 100% 零冲突验证的 15 份补丁（**彻底零空桩**）：
  - `00-susfs-gki-android14-6.1.25.patch`：SUSFS `v2.4.0` 面向 `6.1.25` 的完整移植补丁（仅修改 `.c`/`Makefile`，保持零 `include/` 改动以避免 KMI 污染）。
  - `01-meizu-filename-refcnt-abi.patch`：复现原厂 `struct filename.refcnt`（`int` → `atomic_t`，无 `__GENKSYMS__` 保护），还原 86 个漂移 CRC。
  - `02-meizu-qcom-hw-exports.patch`：补齐 `scsi_execute_cmd_len`（UFS，`EXPORT_SYMBOL` 对齐原厂）与 `pm_system_irq_wakeup`（Wi-Fi / Glink）。
  - `03-meizu-smartswap-zram.patch`：按原厂 ARM64 反汇编还原 `mem_cgroup_id_put2`、`android_vh_smartzram_tune_swappiness`、`reclaim_pages`、`mm_vmscan_kswapd_wake` 与 `shrink_{inactive,active}_list`/`shrink_list` 导出，并将 `android_vh_tune_scan_type` 对齐原厂 `TP_PROTO(char *scan_type)`（修复 `smartswap_zram.ko` `tune_scan_type_hook` kCFI `0xa57a1738` 与原厂 CRC `0x842cf72c` 失配隐患）。
  - `04-meizu21pro-kmi-and-kcfi.patch`：声明导出 11 个魅族私有 vendor hook，并解除 `shrink_slab` / `mem_cgroup_id_remove` 的 `static` 限制以生成原厂匹配的 kCFI 内联哈希。
  - `05-susfs-hotpath-perf.patch`：SUSFS 热路径性能与功耗优化（`fs/readdir.c` 前置 `susfs_is_current_app_uid()` 短路；`fs/susfs.c` 开机默认静默日志并保留 `ksu_susfs enable_log 1/0` 动态切换）。
  - `06-meizu-uclamp-and-mm-hooks.patch`：在 `kernel/sched/core.c` 还原 `sysctl_sched_uclamp_get` / `sysctl_sched_uclamp_set`，将 `04` 中 9 个魅族内存调优 vendor hook 由空桩升级为完整真实签名与热路径插桩（`mz_mm_vip`、`mz_mm_protect`、`mz_compaction_opt`、`mz_watermark_opt`、`mz_readahead_opt`），并在 `mm/vmscan.c` 的 MGLRU `shrink_one()` 补齐原厂 `trace_android_vh_shrink_node_memcgs` 调用点以激活 `mz_mm_protect.ko` 全页保护回调 `mm_protect_allpages`。
  - `07-selinux-hide-access-seqno.patch`：修复春秋检测 `SELinux access seqno` 异常，当 `selinux_hide` 启用时将非 root 应用对 `/sys/fs/selinux/access` 的查询委托至 SukiSU-Nova 纯净 `backup_sepolicy` 路径并强制对齐 `avd.seqno` 与 `status->policyload`。
  - `08-meizu-binder-spam-hooks.patch`：将 `04` 遗留的最后 2 个 Binder vendor hook（`android_vh_binder_alloc`、`android_vh_binder_ioctl`）升级为精确原厂签名与调用点，并在 `drivers/android/binder.c` 还原真实函数指针 `int (*wait_spam_info)(void __user *ubuf)`（`EXPORT_SYMBOL_GPL` 对齐原厂，源码级原生命中原厂 CRC `0x337267f8`，无需二进制 CRC 改写；全机 11/11 魅族私有 hook 彻底零空桩）。
  - `09-susfs-vfs-inline-fastpath.patch`：针对 `CONFIG_LTO_NONE=y` 无法跨文件内联的问题，在 `fs/namei.c`（7 处路径查找热路径）、`fs/stat.c`、`fs/proc/task_mmu.c` 与 `fs/proc/fd.c` 增加文件内 `static inline` O(1) 位检测前置短路（单条 `tbz` 指令跳过跨 TU 调用、PAC 开销、UID 取模与 `super_block` 解引用，保持零 `include/` 改动）。
  - `10-droidspaces-sysvipc-kabi.patch`：Droidspaces GKI kABI 补丁，将 `CONFIG_SYSVIPC=y` 所需的 `struct sysv_sem`（8B）与 `struct sysv_shm`（16B）移入 `struct task_struct` 末尾空闲槽位 `ANDROID_KABI_RESERVE(6..8)`，在不偏移任何 KMI CRC 的前提下完整启用 `SYSVIPC`、`POSIX_MQUEUE`、`PID_NS`、`IPC_NS`、`USER_NS`、`DEVTMPFS`、IPv6 NAT、Macvlan 与 IPSet。
  - `11-boot-cpufreq-boost.patch`：开机启动加速补丁（全变体默认合入），在 `drivers/cpufreq/cpufreq.c` 拦截高通 cmdline 的 `cpufreq.default_governor=powersave`（原厂从 `4.3s` 一直锁死最低频至 `boot_completed=1`）改用开机 `performance` 满频启动，并附带 `60s` 内核级自动回退 `schedutil` 保底（正常开机与关机充电仍由高通原厂脚本切回 `walt`）；零 `include/` 改动、零 KMI 漂移。构建脚本同步将 `SukiSU-Nova` `sucompat.c` 开机 254 条 `pr_info` 降级为 `pr_debug`。
  - `12-mm-compaction-and-haptic-swap-opt.patch`：内存整理活锁根治与马达 HAL 防换出补丁（全变体默认合入，零 `include/` 改动、零新增导出、零 KMI 漂移）：在 `mm/compaction.c` 中将 `sysctl_compact_unevictable_allowed` 默认置 `0`（保留 sysctl 可写与 CMA `ISOLATE_UNEVICTABLE`）、解耦 `kcompactd()` 主动整理退避计时器与按需唤醒并加入无进展指数退避（`32s→64s→128s→256s`）、在 `__compact_finished()` 按 512 页（2 MB pageblock）节流 `fragmentation_score_zone()` 削减 ~95% `zone->lock` 关中断锁争抢；在 `fs/exec.c` / `mm/mmap.c` / `mm/rmap.c` 中以单个 `__read_mostly` 指针常驻保护 `/vendor/bin/*vibrator*` HAL 私有匿名页（~1.3 MB，尊重 `TTU_IGNORE_MLOCK | TTU_HWPOISON`），解决高 ZRAM / 内存扩展下打字震动延迟与连震。
  - `13-silence-sigurg-and-bpf-audit-spam.patch`：运行期日志降噪与虚假 BPF 审计风暴修复补丁（全变体默认合入，零 `include/` 改动、零权限放宽、零 KMI 漂移）：在 `kernel/signal.c` 仅对同线程组内（`same_thread_group(current, p)`）发送的 `SIGURG (23)` 跳过 `trace_android_vh_do_send_sig_info()`（保留跨进程与其他全部信号追踪），消除 Go 进程（`clash`/`scene-daemon` 等）触发的 `mz_debug_vendor_hooks` 刷屏；在 `kernel/bpf/syscall.c` 引入 Linux 上游 `__sys_bpf()` 修复，将 `bpf_capable()` 移入 `(cmd == BPF_MAP_CREATE || cmd == BPF_PROG_LOAD)` 并前置 `sysctl_unprivileged_bpf_disabled` 短路，彻底终结 `/system/bin/commtracer` 引发的每秒 ~312 次虚假 `avc: denied { bpf }` 审计风暴。
  - `14-susfs-default-priority-uid-isolation.patch`：SUSFS 默认全 App 跨 UID 优先级查询隔离补丁（全变体默认合入，零 `include/` 改动、零新增导出、零 KMI 漂移）：在 `fs/susfs.c` 升级 `susfs_is_priority_uid_filtered()`，使 `getpriority`/`setpriority`/`ioprio_get`/`ioprio_set` 对 `init_user_ns` 内普通 App（`10000..19999`）与隔离进程（`90000..99999`，O(1) 回溯 `real_parent` 仅放行其所属 `app_zygote` 宿主 UID）默认屏蔽所有其他 App UID（保留自查、系统/root 目标 UID 及 Droidspaces 非初始 `user_ns`），免维护包名名单且直接替代外置 `fgetpriority.ko`。
- `modules/mz21pro_haptic_f0_fix/`：个人可选零挂载 KSU 模块，用于在原厂 `haptic_aac.ko` 延迟加载通用固件覆写 130 Hz 后自动恢复本机 `private` 分区的出厂 LRA F0 校准值（仅收录于仓库自用，不随 Release 分发）。
- `modules/A-FLYme_Battery_Status/`：个人自用修复版 KSU 模块（基于 `AieXile` 的 `A-FLYme电池健康度`），修复 `meizu21Pro` 大小写不匹配导致售后健康度显示 `N/A`、修正 `BA481` 容量基准对齐原厂 `mz_chg_interface.ko` 官方 SOH 口径，并修复 SukiSU/KSU 下 `busybox crond` 整点定时刷新（仅收录于仓库自用，不随 Release 分发）。
- `modules/mfga_win11_emoji_zm/`：个人自用 MFGA Win11 Fluent Emoji（`seguiemj.ttf` COLRv1 叠加回退 + 裁剪国旗与非 Emoji 单色符号）与 SUSFS 零挂载加固补丁（`skip_mount` + `open_redirect`/`sus_map` 二次加固），附带搜狗输入法魅族版免改 APK 的 Direct2D 64×64 表情渲染部署脚本（纯源码/脚本，不含闭源字体与 zip，不随 Release 分发）。
- `configs/`：
  - `meizu21pro-smartswap-sukisu.fragment`：基础 Kconfig 碎片（SukiSU-Nova + SUSFS + KPM + 原厂对齐，保留原厂 SmartSwap）。
  - `droidspaces.fragment`：Droidspaces（GKI kABI-safe）可选 Kconfig 碎片（与 `patches/10-droidspaces-sysvipc-kabi.patch` 配对）。
- `specs/`：
  - `meizu21pro-12.7.0.0A-abi-baseline.json`：Flyme `12.7.0.0A` 差异符号与核心 KMI 哨兵契约基线。
  - `meizu21pro-12.7.0.0A-full-symvers.json`：全机 696 个 `.ko` 模块导入的全部 3,281 个 `vmlinux` 符号 CRC 基线（用于云端 CI 执行与本地等价的 3,281 符号零漂移硬门禁）。
  - `meizu21pro-12.7.0.0A-boot-v4-template.json`：3.2 KB 极简原厂 Boot Header v4 + `AVB0`（`rollback_index=1696464000` / `SPL:0x297A`）元数据模板（不含任何内核二进制，使云端 CI 可重打包出与本地全量 `output/boot.img` 逐字节一致的 96 MB `boot-*.img`）。
  - `upstream-release-state.json`：记录当前已发布的上游 SukiSU-Nova 稳定版 Tag、`builtin` SHA 与 UAPI 版本，供自动构建流水线判重。
- `scripts/`：
  - `erofs_reader.py`：纯 Python EROFS 只读解包库。
  - `inspect_firmware.py`：解析全量包元数据、`boot.img` / `init_boot.img`（Header v4 + IKCONFIG）及 `vbmeta*.img`。
  - `audit_abi.py`：全量审计 `vendor_boot` / `vendor_dlkm` / `system_dlkm` 符号或校验 `Module.symvers`（支持 `--require-smartswap` 与 `--full-symvers` 全量 3,281 符号零漂移门禁）。
  - `diff_btf.py`：从 `boot.img` 内嵌 BTF 比对 AOSP STG 结构体。
  - `verify_kconfig.py`：编译前强制校验 `.config` 不变量（基础 **39 项**；传 `--with-droidspaces` 扩展至 **54 项**，含 Droidspaces kABI-safe 必选项与 `CFS_BANDWIDTH=n`/`CGROUP_PIDS=n`/`BRIDGE_NETFILTER=n`/`DEVTMPFS_MOUNT=n` 禁忌守卫）。
  - `align_crc_and_verify_kcfi.py`：校验 **30 项** kCFI 哈希（15 项核心/uclamp/动态查找函数前导哈希 + 14 项魅族/vmscan `__traceiter_*` 回调哈希 + 1 项 `binder_ioctl -> wait_spam_info` 间调校验），并自检 `__kcrctab` 全表 CRC 与 `wait_spam_info` (`0x337267f8`)。
  - `repack_boot_v4.py`：纯 Python 重打包原厂 `boot.img`（Header v4）；支持 `--stock-boot` 与云端 `--boot-template`（`--export-template` 导出、`--verify-boot` 执行 Gate 5 `AVB0` SPL 与 SHA-256 自检），`--with-unsigned-avb` 保留原厂 `AVB0` `rollback_index` 与全部 `AvbPropertyDescriptor`。
  - `check_upstream_stable.py`：上游 SukiSU-Nova 正式稳定版监测脚本（过滤 `prerelease`/`manager-ci`，要求稳定版 Tag 与 `builtin` 分支 SHA 同步推进后才触发自动构建）。
  - `build_wsl2.sh`：本地 WSL2 一键加速编译流水线（复用 `~/kgki_build` 缓存与增量 `out/`，32 核单轨实测约 **3 分 13 秒**；支持 `--all-variants` 一键编齐全部 2 个 Release 变体并生成 `SHA256SUMS.txt`，默认全变体均注入 KPM，全自动执行 Kconfig + 30 项 kCFI + 全机 696 模块 3,281 符号零漂移门禁 + KPM 注入 + 96MB AVB0 重打包）。
- `llmdoc/`：由 `@tokenroll/llmdoc` V3 管理的持久化架构、ABI/kCFI/AVB0 契约与编译刷机指南知识库。

---

## 快速刷入与回滚

### 1. 使用预编译 Release（推荐）

前往本仓库 **Releases** 页面下载对应变体镜像并核对 `SHA256SUMS.txt`（全部变体均默认内置 **SukiSU-Nova + SUSFS + KPM** 并完整保留原厂特性，仅区分是否包含 Droidspaces）：

| Release 变体 | 文件名格式 | 适用场景 |
| :--- | :--- | :--- |
| **Droidspaces 版（含 KPM）** | `boot-meizu21Pro-12.7.0.0A-6.1.25-SukiSU-Nova-SUSFS-Droidspaces-KPM-<ver>.img` | 需要 Linux 容器（Droidspaces）的满血全功能版 |
| **标准版（无 Droidspaces，含 KPM）** | `boot-meizu21Pro-12.7.0.0A-6.1.25-SukiSU-Nova-SUSFS-KPM-<ver>.img` | 日常主力版（SukiSU-Nova + SUSFS + KPM，不启用容器选项） |

```bash
# 0. 校验文件完整性
sha256sum -c SHA256SUMS.txt

# 1. 进入 Fastboot 并确认当前活跃槽位（a 或 b）
adb reboot bootloader
fastboot getvar current-slot

# 2. 【关键】若此前用过 Magisk / KernelSU / SukiSU LKM 修补过 init_boot，
#    请务必先恢复干净的原厂 init_boot.img，否则会与 builtin 内核冲突！
#    假设当前活跃槽位为 b（若为 a 请替换为 _a）：
fastboot flash init_boot_b /path/to/stock_init_boot.img

# 3. 刷入已保留原厂 AVB0 SPL 属性的 boot 镜像（以满血版为例）
fastboot flash boot_b boot-meizu21Pro-12.7.0.0A-6.1.25-SukiSU-Nova-SUSFS-Droidspaces-KPM-<ver>.img

# 4. 重启进入系统，安装配套管理器 SukiSU-Nova (v3.0.0+)
fastboot reboot
```

> [!IMPORTANT]
> - 魅族 21 Pro 的 ABL 要求 `boot` 分区带有合法 `AVBf` Footer，且必须保留原厂 `AVB0` 的 `rollback_index` 和 `AvbPropertyDescriptor`（`SPL:0x297A`）；自行重打包时**务必添加 `--with-unsigned-avb` 参数**，否则会落回 Fastboot 或因 KeyMint SPL 降级导致无法解密 `/data`。
> - 内核内置的是 **SukiSU-Nova**（`KernelPatch ABI v2`），请使用配套的 **SukiSU-Nova** 管理器（而非旧版 SukiSU-Ultra）以正常使用 KPM 等全部特性。

### 2. 本地 WSL2 一键加速编译（推荐，约 3 分钟）或 GitHub Actions 编译

```bash
# 方式 A：本地 WSL2 一键加速编译（复用 ~/kgki_build 缓存与增量 out/，全变体均内置 KPM）
bash scripts/build_wsl2.sh                                # 编含 Droidspaces 版（Droidspaces-KPM）
bash scripts/build_wsl2.sh --no-droidspaces               # 编无 Droidspaces 标准版（KPM）
bash scripts/build_wsl2.sh --all-variants --version v1.5  # 一键编齐全部 2 个 Release 变体 + SHA256SUMS.txt

# 方式 B：GitHub Actions 自动构建或手动触发
# - 自动巡检：Auto-Build & Publish Release on SukiSU-Nova Stable Update 每日定时检测上游新稳定版，
#   检测到新稳定版且 builtin 分支同步后自动并行构建双变体并发布含 96MB AVB0 boot.img 的 Latest Release
# - 手动单变体：触发 Build Meizu 21 Pro GKI，产物已直接包含经 Gate 5 校验的 96MB AVB0 boot.img、Image 与 AnyKernel3.zip
# 若需本地用裸 Image 重打包（支持 --stock-boot 或轻量 --boot-template）：
python scripts/repack_boot_v4.py \
  --boot-template specs/meizu21pro-12.7.0.0A-boot-v4-template.json \
  --kernel path/to/Image \
  --out boot-sukisu-nova-avb.img \
  --with-unsigned-avb
```

### 3. 一键回滚原厂

如遇任何异常，在 Fastboot 下刷回提前备份的原厂分区即可完整恢复：

```bash
fastboot flash boot_b /path/to/backup/boot_b.img
fastboot flash init_boot_b /path/to/backup/init_boot_b.img
fastboot reboot
```

---

## 致谢与许可

- 本项目借鉴并感谢以下开源社区项目与研究思路：
  - [FengFaQ/MEIZU21GKI](https://github.com/FengFaQ/MEIZU21GKI)（SM8650 魅族 `shrink_slab` / `mem_cgroup_id_remove` kCFI 内联哈希、私有 vendor hook、`wait_spam_info` CRC 对齐与 Kconfig 对齐参考）
  - [h1k4r/m2481-kernel](https://github.com/h1k4r/m2481-kernel)（Meizu 21 Pro `m2481` 6.1.25 社区基线交叉核验参考：`android_vh_tune_scan_type` `char *` 签名、`shrink_one()` MGLRU `android_vh_shrink_node_memcgs` 调用点、3 项 `vmscan` 导出及动态查找函数 kCFI 覆盖）
  - [ravindu644/Droidspaces-OSS](https://github.com/ravindu644/Droidspaces-OSS)（Android 原生容器运行时与 GKI 6.1 `SYSVIPC` `ANDROID_KABI_RESERVE(6..8)` 零漂移 kABI 方案参考）
  - [SukiSU-Nova](https://github.com/SukiSU-Nova/SukiSU-Ultra) & [SukiSU_patch](https://github.com/SukiSU-Nova/SukiSU_patch)（Builtin KernelSU 与 KPM `kptools-linux` / `kpimg` ABI v2）
  - [susfs4ksu](https://gitlab.com/simonpunk/susfs4ksu)（SUSFS v2.4.0）
  - [bmax121/KernelPatch](https://github.com/bmax121/KernelPatch)（KPM 内核模块框架）
  - [osm0sis/AnyKernel3](https://github.com/osm0sis/AnyKernel3)（通用刷机包模板）
- 开源协议：**GNU General Public License v2.0 only (`GPL-2.0-only`)**。
