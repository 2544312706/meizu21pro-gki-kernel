# MFGA Win11 Fluent Emoji + SUSFS 零挂载补丁 & 搜狗输入法表情替换（个人自用）

> 本目录仅收录纯源码、零挂载补丁脚本与自动化工具，**不包含任何闭源字体（`seguiemj.ttf`）、渲染 PNG 或第三方 MFGA 压缩包，也不随仓库 Release 分发**。在 Windows 11 宿主上运行脚本即可直接从本机 `C:\Windows\Fonts\seguiemj.ttf` 复现全部产物。

---

## 目录组成

- `patches/post-fs-data.sh`：MFGA 零挂载核心脚本（基于 SUSFS `open_redirect` `uid_scheme=0` + `sus_map` + `.sync_stamp` 指纹缓存，兼容 MFGA `17.1.2+` GMS 字体清理而不误删 `/data/fonts/system`）。
- `patches/service_reinforce.sh`：开机稳定后（`service.sh` 尾部）对 `/system/etc/font_fallback.xml`、`/system/etc/fonts.xml`、`.stock_fonts.list`（`add_open_redirect`）与 `.all_fonts.list`（`add_sus_map`）的二次加固片段，防止早期启动内存回收驱逐 XML inode 后重定向失效。
- `build_mfga_win11_zm.py`：纯 Python 标准库（零第三方依赖）MFGA 自动化改包脚本，一键完成：
  1. 读取 Windows 11 `seguiemj.ttf`（COLRv1 渐变矢量 + COLRv0 回退），仅重构 `cmap` 表——**剔除 26 个无彩旗国旗区域指示符（`U+1F1E6–U+1F1FF`）与非 Emoji 单色拉丁/符号码位**，完整保留全部 Emoji、组合控制符（ZWJ/键帽/`FE0E`/`FE0F`）、354 条 UVS 变体映射及字节级未改动的 `COLR`/`CPAL`/`GSUB` 表，并校验 SFNT 全文件校验和与 Windows GDI 加载。
  2. 修改 `fonts.xml`（叠加回退方式一）：在 `<!-- Emoji文件自定义 -->` 中将 `seguiemj.ttf` 排在 `NotoColorEmoji.ttf` 之前，实现 **Win11 Fluent（Emoji 1.0–17.0）→ NotoColorEmoji（Emoji 18.0 与细分地区旗兜底）→ NotoColorEmojiFlags（彩色国旗兜底）**。
  3. 合入零挂载补丁：注入根目录 `skip_mount`、替换 `post-fs-data.sh`、在 `service.sh` 追加 `service_reinforce.sh`、修补 `action.sh`（将 `rm -rf /data/fonts/*` 收窄为 `rm -rf /data/fonts/files/* /data/fonts/config/*`）、在 `module.prop` 版本号追加 `-Win11Emoji-ZM`。
- `render_win11_emoji.cpp` & `deploy_sogou_win11_emoji.py`：搜狗输入法魅族定制版（`com.sohu.inputmethod.sogou.meizu`）Win11 表情替换工具（**免改 APK、免重签名、免 Xposed**）。直接调用 Win11 Direct2D/DirectWrite 渲染引擎超采样渲染 `256×256` RGBA 再 Lanczos 缩放为 `64×64` 居中透明 PNG，自动替换 8 个表情面板分类（含肤色变体）与打字候选栏（保留 259 个彩色国旗与微信专用目录不动），支持一键备份与一键还原。

---

## 零挂载工作原理（配合 SukiSU-Nova + SUSFS）

1. 模块根目录放置 `skip_mount`，避免 KernelSU / Hybrid Mount 对 `/system/fonts` 产生 OverlayFS / MagicMount 挂载痕迹。
2. `post-fs-data.sh` 将模块内字体硬链接至 `/data/fonts/system`（`u:object_r:system_file:s0`）：
   - 与原厂同名的字体（`.stock_fonts.list`）与 `/system/etc/{font_fallback,fonts}.xml` 通过 `ksu_susfs add_open_redirect ... 0` 重定向。
   - 新增扩展字体（`.extra_fonts.list`，含 `seguiemj.ttf`）由 `busybox awk` 自动在生成的 `/data/fonts/system/font_fallback.xml` 中重写为相对路径 `../../data/fonts/system/<font>`。
   - 全部 30 个字体（`.all_fonts.list`）均加入 `ksu_susfs add_sus_map` 隐藏 `/proc/<pid>/maps` 路径映射。
3. `service.sh` 开机 32 秒后再次加固全部 7 条 `open_redirect` 与 30 条 `sus_map`（跑完即退出，零后台常驻）。
4. 实机验收（Meizu 21 Pro / Flyme 12.7.0.0A / Android 16）：`.zero_mount.log` 输出 `redir_ok=7 redir_err=0 map_ok=30 map_err=0`。

---

## 使用方法

### 1. 重打 MFGA（Win11 Emoji + 零挂载）

在 Windows 11 上直接对任意上游原版 MFGA `.zip` 执行（无需安装第三方 Python 包）：

```powershell
# 生成同目录 *-Win11Emoji-ZeroMount.zip
python modules/mfga_win11_emoji_zm/build_mfga_win11_zm.py path\to\MFGA-17.1.2.12-18-alpha2.zip

# 生成并直接推送至手机 /sdcard/Download/ 且自动校验双端 SHA-256
python modules/mfga_win11_emoji_zm/build_mfga_win11_zm.py path\to\MFGA-17.1.2.12-18-alpha2.zip --push
```

常用可选参数：
- `--seguiemj <path>`：指定自定义 `seguiemj.ttf` 路径（默认 `C:\Windows\Fonts\seguiemj.ttf`）。
- `--no-zero-mount`：仅注入 Win11 Emoji，不合入零挂载脚本（适合普通 OverlayFS/MagicMount 用户）。

在 SukiSU / KernelSU 管理器中刷入生成的 `.zip` 并重启即可。

### 2. 替换 / 还原搜狗输入法魅族版内置 Emoji PNG

需要 Windows 11 宿主环境（`g++` MinGW-w64 + Python `Pillow` + 已连接 Root ADB）：

```powershell
# 自动备份原图到 /data/adb/MFGA/sogou_emoji_backup.tar.gz，渲染并部署 Win11 64x64 PNG
python modules/mfga_win11_emoji_zm/deploy_sogou_win11_emoji.py deploy

# 一键还原搜狗原版表情
python modules/mfga_win11_emoji_zm/deploy_sogou_win11_emoji.py restore
```

> [!NOTE]
> 微信和 QQ 聊天区自带独立的内置表情图片替换逻辑，系统 Emoji 字体及搜狗输入法替换仅对系统原生界面、浏览器、便签、输入法面板及未被 App 拦截的 Unicode 表情生效。
