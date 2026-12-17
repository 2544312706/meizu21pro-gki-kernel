# KernelGKI 性能优化与原厂调优还原 TODO

针对 **Meizu 21 Pro (`meizu21Pro` / `m2481`, Flyme `12.7.0.0A`, 6.1.25)** 自编译 GKI 内核的后续功耗与流畅度优化清单（按理论影响优先级排序）。

---

## P0（影响最大：功耗 / 温控）：还原 `sysctl_sched_uclamp_get` / `sysctl_sched_uclamp_set`

- **问题根因**：
  - `vendor_boot/mz_thermal_boost.ko`（开机默认加载）与 `vendor_boot/mz_thermal_log.ko` 通过 `mzprobe_lookup_function()` 动态查找原厂内核私有符号 `sysctl_sched_uclamp_get` / `sysctl_sched_uclamp_set`。
  - 当前 AOSP `deprecated/android14-6.1-2023-10` 内核无此二函数（模块内有判空保护不崩溃，但功能静默失效）。
- **理论影响**：
  - **功耗 / 发热侧**：温控策略通过压低 `uclamp_max` 温和限制调度算力与大核倾向的通道落空，中高负载发热场景下功耗可能偏高、温升更快（直到触发 `freq_qos` 硬频点降频）。
  - **流畅度侧**：场景 boost 通过抬高 `uclamp_min` 提升瞬时响应的通道同样失效。
- **实现计划**：
  - [x] 从原厂 `output/boot.img` 反汇编 `sysctl_sched_uclamp_get` 与 `sysctl_sched_uclamp_set` 的精确实现与函数签名（含 kCFI 类型哈希核验：`0x8d4c5b69` / `0x06da45e1`）。
  - [x] 在 `kernel/sched/core.c` 中复刻并保持全局可见（`patches/06-meizu-uclamp-and-mm-hooks.patch`，非 `static`，`kallsyms` / `mzprobe_lookup_function` 可查找到且 kCFI 哈希与 `mz_thermal_boost.ko` / `mz_thermal_log.ko` 间接调用一致）。
  - [x] 验证零 KMI CRC 漂移（696 模块 3,281/3,281 符号 100% 匹配）、17/17 kCFI 匹配（含新增 2 项 uclamp 间调 kCFI）；真机刷入 `v1.2` 已确认 `g_sched_uclamp_set/get is NULL!` 报错彻底消失、`mz_thermal_log` 四簇正常记录、`mz_thermal_boost` 正常进入 uclamp 路径。

---

## P1（影响第二：重度多任务流畅度）：将 `patches/04` 魅族内存调优空桩 Hook 升级为真实插桩

- **问题根因**：
  - `patches/04-meizu21pro-kmi-and-kcfi.patch` 中补齐的 9 个内存相关魅族私有 vendor hook 当前为 `TP_PROTO(void *unused)` 空桩且内核热路径无调用点。
  - `vendor_dlkm/modules.load` 中默认开机加载的以下 5 个原厂调优模块虽零缺失加载，但对应优化回调永远不会被触发：
    1. **`mz_mm_vip.ko`**（优先级最高）：`android_vh_mm_vip_alloc_harder`、`android_vh_mm_vip_alloc_harder_stat`、`android_vh_mm_vip_kvmalloc` —— 内存吃紧时失去前台 VIP 进程优先分配与加速通道，更易陷入 `alloc_pages_slowpath` 直接回收导致微卡顿。
    2. **`mz_mm_protect.ko`**（优先级最高）：`android_vh_memcg_filepages_protect`、`android_vh_memcg_protect_lru_gen_add_folio`（对应原厂 `CONFIG_MZ_MM_PROTECT=y`） —— 失去对关键 cgroup 文件页的 MGLRU 回收保护，多任务切换更易触发 page cache refault / 切回重载。
    3. **`mz_compaction_opt.ko`**：`android_vh_extfrag_for_order` —— 高阶连续内存外部碎片整理优化完全失效。
    4. **`mz_watermark_opt.ko`**：`android_vh_tune_watermark_ratio`、`android_vh_watermark_scale_factor` —— 动态内存水位线调优失效，kswapd 异步回收提前量退回默认。
    5. **`mz_readahead_opt.ko`**：`android_vh_ra_tuning_max_page` —— 针对 VIP 任务的动态预读上限调节失效。
- **实现计划**：
  - [x] 反汇编原厂 `output/boot.img` 与 5 个 `.ko` 模块，还原全部 9 个 hook 的真实 `TP_PROTO` 参数列表、调用位置与回调 kCFI 签名（`patches/06-meizu-uclamp-and-mm-hooks.patch`，9/9 `__traceiter_*` 回调 kCFI 哈希 100% 精确匹配）。
  - [x] 核对零 `struct` 布局改动，已通过 696 模块 `Module.symvers` 3,281/3,281 全量符号零漂移校验。
  - [x] 真机刷入 `v1.2` 已验证全部魅族 MM 模块（`mz_mm_vip` / `mz_mm_protect` / `mz_compaction_opt` / `mz_watermark_opt` / `mz_readahead_opt` 等）加载正常、`/proc/mz_memory/*` 正常活跃，且 0 `Oops` / 0 `CFI failure` / 0 `Unknown symbol`。

---

## 开机启动时间优化（v1.5 已实机刷入验收通过）

- **全链路基线剖析（常规重启 `41.10s` 动画结束 / `42.53s` `boot_completed`）**：
  - 根因定位：高通 cmdline 固定传入 `cpufreq.default_governor=powersave`，导致从 `4.29s` `qcom_cpufreq_hw.ko` 加载直至 `42.45s` `sys.boot_completed=1` 触发 `init.kernel.post_boot-pineapple.sh` 切回 `walt` 前，全部 8 核持续锁定在最低频（365/499/499/480 MHz），整体放大驱动加载、`mount_all`、`post-fs-data`、Zygote/SystemServer 与 SystemUI 首帧渲染耗时；另发现 `SukiSU-Nova` `sucompat.c` 开机同步刷屏 235 条 `pr_info`。
- **已落地优化**：
  - [x] 新增 `patches/11-boot-cpufreq-boost.patch`（全变体合入）：仅修改 `drivers/cpufreq/cpufreq.c`，将 cmdline `powersave` 覆写为开机 `performance` 并配 `60s` oneshot `delayed_work` 自动回退 `schedutil` 保底（零 `include/` 改动、零 KMI 漂移）。
  - [x] `scripts/build_wsl2.sh` & `.github/workflows/build-meizu21pro-gki.yml`：接入 `patches/11-boot-cpufreq-boost.patch`，并在集成 `SukiSU-Nova` 时将 `sucompat.c` 高频开机 `pr_info` 静默为 `pr_debug`（同步修复本地残留 `KernelSU` 实体目录导致 `ln -sfn` 未覆盖的问题，保护增量时间戳且无上游冲突）。
  - [x] 编译与门禁验收：双变体（`Droidspaces-KPM-v1.5` / `KPM-v1.5`）均已通过 54/39 项 Kconfig、30/30 kCFI、`__kcrctab` 0 改写、全机 696 模块 3,281/3,281 零漂移与 96 MB `AVB0` 头部复核。
  - [x] **真机实测验收通过（`KPM-v1.5` 刷入 `boot_b`）**：`BOOTPROF` `INIT:boot_completed` 由基线 `42.53s` 降至 **`21.59s`**（提速 **`20.94s` / `-49.2%`**），开机完成后四簇自动切回 `walt`，`sucompat` 开机 `pr_info` 刷屏归 **`0`**。

---

## Swap / ZRAM / 内存扩展 `kcompactd0` 高负载与震动延迟根治（v1.5 已实机刷入验收通过）

- **全链路根因定位（真机 ftrace + `/proc/kpageflags` + 原厂 `stock_Image` / 魅族 `.ko` 反汇编 + A/B 实测）**：
  1. **`kcompactd0` CPU 飙升至 ~39% 的三重活锁**：
     - `sysctl_compact_unevictable_allowed=1`（默认）导致 `isolate_migratepages_block()` 持续隔离全机 ~1.2 GB 被 GPU/DMA-BUF/ashmem pin 住的 `UNEVICTABLE` shmem 页，在 `migrate_pages()` 中触发 90% 失败率与 10 轮死循环重试（53 小时实机累计 `pgmigrate_fail = 1.438 亿`；真机 A/B 测试置 0 后单轮失败页由 `25,907` 骤降至 `35`（`-99.86%`）、耗时由 `109.35 ms` 降至 `48.03 ms`、有效迁移提升 `3.08×`）。
     - `mz_compaction_opt.ko` 扣除全部 CMA/HIGHATOMIC 块后，Normal zone 在 `COMPACTION_HPAGE_ORDER (order=9)` 下碎片分恒为 `100`；而 `kcompactd()` 每次因高 ZRAM/内存扩展下的 `order=1..3` 分配触发 `wakeup_kcompactd()` 时，会把 32 秒退避强行重置回 `500 ms`，形成每 `500 ms` 全盘空扫 16 GB 的死循环。
     - `__compact_finished()` 每迁移 32 页即调用 `extfrag_for_order(order=9)`，触发 `mz_compaction_opt.ko` 对 11 个 order 连续执行最多 22 次 `zone->lock` 关中断锁（单轮 4,000~9,000 次全局锁争抢）。
  2. **马达震动延迟与队列堆积连震**：
     - `vendor.qti.hardware.vibrator.service`（私有匿名内存仅 ~1.3 MB）位于根 memcg（`4:memory:/`），在高 `swappiness`（100~140）或 Flyme 原厂内存扩展（`smartswapd` 将根 memcg 评为 `app_score=400` 并以 `swappiness=200` 换出至 ZRAM/UFS `swapfile`）下，匿名堆/栈几乎 100% 被换出（实测 `RssAnon=0~4 kB`, `VmSwap=1284 kB`），按键触发震动时同步缺页等待解压/读盘并叠加 `kcompactd0` 锁争抢，造成延迟及多条震动指令堆积连震。
- **已落地优化**：
  - [x] 新增 `patches/12-mm-compaction-and-haptic-swap-opt.patch`（全变体合入，零 `include/` 改动、零新增导出符号、零 KMI 漂移）：
    - `mm/compaction.c`：默认 `sysctl_compact_unevictable_allowed = 0`（保留 sysctl 与 CMA `ISOLATE_UNEVICTABLE`）；在 `kcompactd()` 中将主动整理退避计时器与按需 `wakeup_kcompactd()` 彻底解耦并加入指数退避（`32s → 64s → 128s → 256s`）；在 `__compact_finished()` 中仅当累计有效迁移满 1 个 2 MB pageblock（512 页）时才重算 `fragmentation_score_zone()`，削减 ~95% `zone->lock` 关中断抢锁。
    - `mm/rmap.c` / `fs/exec.c` / `mm/mmap.c`：通过单个 `__read_mostly` 指针追踪 `/vendor/bin/*vibrator*` HAL 的实时 `mm_struct`（`exit_mmap` 自动清零），在 `folio_referenced_one()` 与 `try_to_unmap_one()` 拦截其匿名页换出（仅常驻 ~1.3 MB，兼容 MGLRU / 传统 LRU / SmartSwap，尊重 `TTU_IGNORE_MLOCK` 与 `TTU_HWPOISON`）。
  - [x] `scripts/build_wsl2.sh` & `.github/workflows/build-meizu21pro-gki.yml`：全变体接入 `patches/12-mm-compaction-and-haptic-swap-opt.patch`。
  - [x] 编译与门禁验收：双变体（`Droidspaces-KPM-v1.5` / `KPM-v1.5`）均已通过 54/39 项 Kconfig、30/30 kCFI、`__kcrctab` 0 改写、全机 696 模块 3,281/3,281 零漂移与 96 MB AVB0 镜像核验。
  - [x] **真机实测验收通过（`KPM-v1.5` 刷入 `boot_b`）**：`/proc/sys/vm/compact_unevictable_allowed=0`，实测触发一轮主动整理迁移 `+54,221` 页仅失败 `64` 页（成功率 **`99.88%`**），日常启动态 `pgmigrate_success=23,972` / `pgmigrate_fail=1`、`[kcompactd0]` CPU **`0.0%`**，`vendor.qti.hardware.vibrator.service` 私有匿名页常驻（`RssAnon=1,368 kB`、**`VmSwap=0 kB`**）。

---

## 运行期刷屏与 SELinux BPF 审计风暴修复（v1.5 已实机刷入验收通过）

- **问题根因**：
  1. **Go 进程 `SIGURG (sig 23)` 刷屏**：`mz_debug_vendor_hooks.ko` 监听 `android_vh_do_send_sig_info` 并打印未屏蔽信号，未过滤 Go 运行时每 ~10 ms 异步抢占发送的同进程 `SIGURG (23)`，导致 `clash` / `scene-daemon` 等 Go 进程占据实时 `dmesg` 近 30% 行数并引入额外热路径 `printk` 开销。
  2. **`/system/bin/commtracer` 引发 3,960 万次虚假 `avc: denied { bpf }` 审计风暴**：Linux 6.1.25 `kernel/bpf/syscall.c` 的 `__sys_bpf()` 在校验 `cmd == BPF_MAP_CREATE || cmd == BPF_PROG_LOAD` 之前就无条件调用 `bpf_capable()`，导致 Flyme `/system/bin/commtracer`（`gpuservice` 域，无 `capability2 { bpf }`）在每次执行合法的 `BPF_MAP_LOOKUP_ELEM` / `GET_NEXT_KEY` / `DELETE_ELEM` 时均触发一次无意义的 `CAP_BPF` 拒绝审计（实测约 **312 次/秒**、2 天丢弃 `3,900 万+` 条审计、将 `logd` 拖至近 1 小时 CPU）。
- **已落地优化**：
  - [x] 新增 `patches/13-silence-sigurg-and-bpf-audit-spam.patch`（全变体合入，零 `include/` 改动、零权限放宽、零 KMI 漂移）：
    - `kernel/signal.c`：仅对同线程组内（`same_thread_group(current, p)`）发送的 `SIGURG` 跳过 `trace_android_vh_do_send_sig_info()`，跨进程与所有其他信号保持 100% 追踪。
    - `kernel/bpf/syscall.c`（Linux 上游修复）：将 `bpf_capable()` 移入 `(cmd == BPF_MAP_CREATE || cmd == BPF_PROG_LOAD)` 条件内部并前置 `sysctl_unprivileged_bpf_disabled` 短路，保持权限检查 100% 等价的同时彻底消除虚假 `CAP_BPF` SELinux 审计风暴。
  - [x] `scripts/build_wsl2.sh` & `.github/workflows/build-meizu21pro-gki.yml`：全变体接入 `patches/13-silence-sigurg-and-bpf-audit-spam.patch`。
  - [x] **真机实测验收通过（`KPM-v1.5` 刷入 `boot_b`）**：`clash` 与 `scene-daemon` 运行期间 `dmesg` `sig 23` 刷屏 **`0`** 条；`/system/bin/commtracer` 运行期间 `dmesg` 与 `logcat` `avc: denied { bpf }` 与 `commtracer` 审计均归 **`0`**，5 秒窗口 `delta_bpf=0`。

---

## 已实机刷入验证（v1.4：v1.3.1 原厂对齐修复 + Droidspaces + WSL2 本地流水线）

- [x] **本地 WSL2（32 核）编译与真机刷入验收通过（满血版 `Droidspaces+KPM` 已刷入 `boot_b`）**：
  - `patches/03-meizu-smartswap-zram.patch`：将 `android_vh_tune_scan_type` 原型由 `enum scan_balance *` 对齐为原厂 `char *`（消除 `smartswap_zram.ko` `tune_scan_type_hook` kCFI `0xa57a1738` 失配隐患并命中原厂 CRC `0x842cf72c`），并补齐原厂 `shrink_inactive_list` (`0xd2d1e4a6`) / `shrink_active_list` (`0xdeaecd49`) / `shrink_list` (`0x3fdf0ef7`) 导出。
  - `patches/06-meizu-uclamp-and-mm-hooks.patch`：在 `mm/vmscan.c` 的 MGLRU `shrink_one()` 补齐原厂 `trace_android_vh_shrink_node_memcgs(memcg, &skip)` 调用点，恢复 `mz_mm_protect.ko` 全页保护回调 `mm_protect_allpages`（kCFI `0x3c6c12f2`）。
  - `patches/02-meizu-qcom-hw-exports.patch` & `patches/08-meizu-binder-spam-hooks.patch`：对齐原厂导出许可（`scsi_execute_cmd_len` -> `EXPORT_SYMBOL`，`wait_spam_info` -> `EXPORT_SYMBOL_GPL`）。
  - `patches/10-droidspaces-sysvipc-kabi.patch` & `configs/droidspaces.fragment`：集成 **Droidspaces**（通过 `ANDROID_KABI_RESERVE(6..8)` 零漂移启用 `SYSVIPC`、`POSIX_MQUEUE`、`PID_NS`、`IPC_NS`、`USER_NS`、`DEVTMPFS`、IPv6 NAT、Macvlan、IPSet；锁定禁用破坏 KMI 的 `CFS_BANDWIDTH`/`CGROUP_PIDS`/`BRIDGE_NETFILTER`/`DEVTMPFS_MOUNT`）。
  - `scripts/build_wsl2.sh` & Release 矩阵：移除对外命名的 `SmartSwap` 标签，v1.4 发布 4 变体后后续 Release 统一收敛为 **2 个变体**（均强制内置 KPM，仅分有无 Droidspaces：`Droidspaces-KPM` / `KPM`）并自动生成 `SHA256SUMS.txt`；`verify_kconfig.py` 支持基础 39 项与 `--with-droidspaces` 54 项校验；`align_crc_and_verify_kcfi.py` 扩展至 **30/30** kCFI 门禁。
  - **真机实测结果**：472 模块零报错加载、0 `CFI failure`/0 `Oops`、`/proc/version` 与原厂一致、KPM `3584` 激活、`mz_mm_protect`/`vip_task`/`mz_lock` 正常、`unshare -p -f -i -u -m`（`pid=1`）与 `unshare -U -r`（`uid=0`）实测通过。

---

## 已完成

- [x] **v1.3（真机实测通过 & Release 发布）**：
  - `patches/08-meizu-binder-spam-hooks.patch`：彻底零空桩——将最后 2 个 Binder vendor hook（`android_vh_binder_alloc` / `android_vh_binder_ioctl`）升级为原厂真实签名与调用点，并在 `drivers/android/binder.c` 还原真实函数指针 `int (*wait_spam_info)(void __user *ubuf)`（`genksyms` 原生直接算出原厂 CRC `0x337267f8`，实现源码级零二进制 CRC 改写）。
  - `patches/09-susfs-vfs-inline-fastpath.patch`：针对 `CONFIG_LTO_NONE=y` 无法跨文件内联的限制，在 `fs/namei.c`（7 处）、`fs/stat.c`、`fs/proc/task_mmu.c`、`fs/proc/fd.c` 增加 O(1) 内联位检测快速路径（反汇编确认 `lookup_fast` 编译为单条 `tbz x8, #0x21` 短路），零 `include/` 修改。
  - `scripts/align_crc_and_verify_kcfi.py` 扩展至 **20/20** kCFI 门禁（8 内联 + 11 `__traceiter_*` 回调 + 1 `binder_ioctl -> wait_spam_info` 间调 `0x89fb613d`），全机 696 模块 3,281 符号零缺失零失配，KPM ABI v2 注入、AVB0 SPL `0x297A` 重打包与真机全套验收均已通过。
- [x] **v1.2（真机实测通过 & Release 发布）**：
  - `patches/06-meizu-uclamp-and-mm-hooks.patch`：还原 P0 (`sysctl_sched_uclamp_get/set`) 与 P1（全部 9 个魅族 MM 调优 vendor hook 真实插桩）。
  - `patches/07-selinux-hide-access-seqno.patch`：修复春秋检测 `SELinux access seqno` 异常（`selinux_hide` 委托至 SukiSU-Nova 纯净 `backup_sepolicy` 路径并强制对齐 `avd.seqno` 与 `status->policyload`），真机复测春秋检测通过。
  - 原厂 Kbuild 身份环境变量对齐（`build-user@build-host`、`#1 SMP PREEMPT Mon Oct 26 18:22:00 UTC 2026`），修复 `Tampered kernel` 构建特征泄露，真机复测春秋检测通过。
  - `scripts/align_crc_and_verify_kcfi.py` 扩展至 17/17 kCFI 门禁（8 内联 + 9 traceiter 回调），全部硬门禁与真机验收通过。
- [x] **v1.1（`patches/05-susfs-hotpath-perf.patch`）**：修复 SUSFS 自身 3 处热路径开销（`fs/readdir.c` 遍历目录前置 `susfs_is_current_app_uid()` 短路、`fs/proc/task_mmu.c` 补齐 `susfs_is_inode_sus_kstat()` 位检测、`fs/susfs.c` 默认静默内核日志并保留动态开关），已完成真机实测与 Release 发布。
