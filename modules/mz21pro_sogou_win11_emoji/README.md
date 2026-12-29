# Meizu 21 Pro 搜狗输入法魅族版 Win11 Fluent Emoji 替换工具（个人自用）

> 本目录仅收录纯源码与自动化脚本，**不包含任何闭源字体或渲染后的 PNG 归档，也不随仓库 Release 分发**。在 Windows 11 宿主上运行脚本即可直接调用系统 `Segoe UI Emoji` 复现全部替换产物。

## 原理与特性

- **免改系统 APK、免重签名、免 Xposed、零挂载**：仅操作 `/data/data/com.sohu.inputmethod.sogou.meizu/files/` 下的可写数据目录（`sogou/emojipackage/*/emoji/` 与 `expression/candidate_emoji/default/`），不触碰 `/system/app/SogouInputMz/SogouInputMz.apk`，也不修改系统 Emoji 字体或 MFGA。
- **Win11 原生 COLRv1 像素级渲染**：`render_win11_emoji.cpp` 调用 Windows 11 Direct2D / DirectWrite 渲染引擎超采样绘制 `256×256` RGBA（完整保留 COLRv1 渐变质感），再由 Pillow Lanczos 缩放为与搜狗原图一致的 `64×64` 居中透明 PNG（内框 `60×60`）。
- **完整映射与安全保护**：
  - 自动从手机端解包 `r/a3/emoji.xml`、`r/a3/preemoji.xml`（AXML 二进制解析）与各分类 `info.xml`，覆盖全部 8 个表情面板分类（含手势/人物肤色变体）及打字候选栏 Emoji。
  - 自动跳过 259 个国家/地区旗帜码位（保留搜狗原有彩色国旗 PNG，避免 Windows 无彩旗回退成 `CN`/`US` 字母），且不触碰微信专用候选目录 `candidate_emoji/weixin/`。
  - 自动将各分类 `version.json` 置为 `99` 防止云端低版本覆盖，动态对齐目标目录属主与 SELinux 上下文，部署前自动备份原图并支持一键还原。

## 文件说明

- `render_win11_emoji.cpp`：Win11 Direct2D / DirectWrite / WIC 超采样渲染器源码。
- `deploy_sogou_win11_emoji.py`：端到端提取映射、编译渲染、打包部署与一键还原脚本。

## 使用方法

宿主环境要求：Windows 11 + `g++`（MinGW-w64）+ Python `Pillow` + 已连接 Root ADB。

```powershell
# 自动备份原图、渲染 Win11 64x64 PNG 并部署至搜狗输入法（部署后自动重启搜狗进程）
python modules/mz21pro_sogou_win11_emoji/deploy_sogou_win11_emoji.py deploy

# 一键还原搜狗原版表情
python modules/mz21pro_sogou_win11_emoji/deploy_sogou_win11_emoji.py restore
```
