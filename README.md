# 🖥️ Katabump Turnstile 自动化登录与续期监控（Camoucat / 原 Camoufox 免费版）

本项目基于 Python 与 [Camoucat](https://github.com/daijro/camoucat)（原 Camoufox；开源、完全免费的反检测 Firefox 浏览器，MPL-2.0 许可）开发，实现了自动化登录 **Katabump Dashboard** (`dashboard.katabump.com`)、自动绕过 Cloudflare Turnstile 人机验证、进入服务器详情页并触发续期（Renew）。

> **为什么从 CloakBrowser 换成 Camoucat（原 Camoufox）？**
> CloakBrowser 自 0.7.4 起必须配置 license key 才能启动（免费版限 1 并发，需手动领 key 放进 GitHub Secrets）。
> Camoucat 是**纯开源、完全免费、无需任何 key、不限并发**的替代方案：`pip install` 即用，
> 基于 Firefox 内核（检测库中 Chrome 特征最多、Firefox 最少，天然更不易被标记）。

执行结果、警示信息以及服务器详细信息会集中整合，自动推送至企业微信机器人，并支持通过 GitHub Actions 进行每日定时调度与自动执行。

---

## ✨ 核心特性

- 🛡️ **Cloudflare Turnstile 自动绕过**：结合 Camoucat 的 C++ 源码级反指纹能力、驱动层 `humanize=True` 拟人化输入与 Token 稳定检测，高成功率完成 Turnstile 人机验证。
- 🀄 **浏览器中文化**：`locale=zh-CN` + `intl.locale.requested` 双管齐下，同时锁定 `navigator.language` / `Intl` / `Accept-Language` 与**浏览器 UI 语言**。
- 🌏 **登录后实时语言探测 + 按钮自适应**：登录成功后读取 `navigator.language`，英文环境找 `See`，中文环境找 `查看`，两种文案互为兜底，站点语言与浏览器语言不一致时也不会整轮失败。
- 🆓 **零成本、零授权**：Camoucat 完全开源免费，无需 license key、无并发限制，比 CloakBrowser 省掉领 key 的步骤。
- 🎯 **精准 UI 定位与弹窗处理**：自动适配 Filament / Laravel 框架的后台页面，精确定位 `#renew-modal` 模态框并自动点击提交。
- ⚠️ **动态警示信息捕抓**：自动捕获并提取未到续期时间时的提示信息（例如：`You can't renew your server yet...`）。
- 📊 **全卡片结构化提取**：自动遍历详情页**所有卡片**并逐张解析（`Server details` + `Service information` + 其它），不再遗漏 Server details；按键值智能排序，纯按钮操作区自动跳过。
- 🎨 **视觉化调试与录屏**：
  - 支持 Canvas 最顶层红色波纹点击高亮特效，便于精准跟踪模拟点击轨迹。
  - 自动生成 WebM 操作录像与关键节点截图（以 GitHub Actions Artifacts 形式保存）。
- 🌐 **代理弹性降级**：支持 GOST SOCKS5 代理隧道；若代理连接失败，自动无缝降级为网络直连模式运行。
- ⏰ **北京时间自动对齐**：通知中的执行时间统一对齐为 **北京时间（UTC+8）**。

---

## 📁 目录结构

```text
.
├── renew-auto.py               # 主 Python 自动续期脚本（Camoucat / 原 Camoufox 版）
├── renew-auto.py.back          # 原始 CloakBrowser 版备份
├── requirements.txt            # Python 依赖（camoucat[geoip]、requests）
├── push-to-github.sh           # 一键创建仓库并推送（需 GITHUB_TOKEN）
├── .github/
│   └── workflows/
│       └── katabump-renew.yml   # GitHub Actions 工作流配置文件
├── screenshots/               # 调试截图输出目录
├── videos/                    # 操作录屏 (.webm) 输出目录
└── README.md                  # 项目说明文档
```

---

## 🛠️ 本地运行指南

### 1. 基础环境准备
需要 Python 3.11+ 环境（建议使用 Python 3.12，Camoucat 要求 3.11+）。

```bash
# 1. 克隆仓库
git clone <your-repository-url>
cd <repository-folder>

# 2. 安装 Python 依赖
pip install --upgrade pip
pip install --upgrade -r requirements.txt

# 3. 下载配套的隐身 Firefox 内核 + GeoIP 数据库 + fpgen 指纹模型
python -m camoucat fetch
```

### 2. 设置环境变量

在使用脚本前，请配置以下环境变量：

| 环境变量名 | 必填 | 默认值 | 描述 |
| :--- | :---: | :---: | :--- |
| `KATABUMP_USER` | **是** | - | Katabump 账号邮箱 |
| `KATABUMP_PASS` | **是** | - | Katabump 账号密码 |
| `WECHAT_WEBHOOK_KEY` | 否 | `""` | 企业微信机器人的 Webhook Key |
| `PROXY_SERVER` | 否 | `socks5://127.0.0.1:40000` | SOCKS5/HTTP 代理服务地址（置空则直连） |
| `HEADLESS` | 否 | `true` | 运行模式：`true`（纯无头，推荐）/ `false`（headed）；`virtual` 已弃用，仅兼容旧配置 |
| `CAMOUCAT_OS` | 否 | 宿主 OS | 身份 OS：默认与宿主一致（Actions 上即 `linux`）；也可兼容旧变量 `CAMOUFOX_OS`。**不建议跨 OS 伪装**（会开启 canvas 随机化，Turnstile 反而更易被标记） |
| `CAMOUFOX_LOCALE` | 否 | `zh-CN` | 浏览器语言：同时决定 `navigator.language`、`Intl`、`Accept-Language` 与浏览器 UI 语言 |
| `TURNSTILE_TIMEOUT` | 否 | `90` | 登录页/续期弹窗 Turnstile 最长等待秒数（慢节点可再加大） |
| `LOGIN_MAX_ATTEMPTS` | 否 | `4` | Turnstile 失败时清 Cookie、刷新登录页重试的最大次数 |
| `ENABLE_VIDEO` | 否 | `true` | 是否录屏；设为 `false` 可彻底关闭（无 ffmpeg 时脚本也会自动关闭） |
| `WATCHDOG_SECONDS` | 否 | `900` | 硬超时（秒）；超过后强制中止浏览器并推送企微告警，避免无限卡死 |

### 3. 运行脚本

```bash
python renew-auto.py
```

> Camoucat 直接使用 `HEADLESS=true` 即可，Linux 服务器无需再装 xvfb；本地有显示器时设 `HEADLESS=false` 可看到浏览器窗口。

---

## 🀄 浏览器中文化与按钮自适应

### 1. 中文环境的两层锁定

Camoucat 的 `locale=` 参数和浏览器 **UI 语言** 是两个独立的开关，只设前者会留下"半中文化"痕迹
（`navigator.language` 是 `zh-CN`，但 `input.validationMessage`、下载面板、右键菜单等 Gecko 内置文案仍是英文），
这种混合状态真实浏览器不会出现。因此脚本同时设置：

```python
launch_kwargs = {
    "locale": "zh-CN",                 # navigator.language / Intl / Accept-Language
    "firefox_user_prefs": {
        # 浏览器 UI 语言（Gecko 启动期 pref，库内部是 setdefault，显式传入即覆盖）
        "intl.locale.requested": "zh-CN",
        "intl.accept_languages": "zh-CN,zh",
    },
}
```

> ⚠️ `intl.locale.requested` **绝不能设为空字符串** —— 空值会让浏览器回落到宿主 OS 的语言。
>
> Camoucat 已把 Firefox 各语言包作为 packaged locale 打包进浏览器，
> Gecko 会按 `fr-FR → fr`、`zh-CN → zh` 的规则正常协商命中。

工作流里还会额外 `locale-gen` 生成 `zh_CN.UTF-8` 并装中文字体，避免中文界面出现方块字。

### 2. 登录后语言探测 + See / 查看 自适应

登录跳转成功后，脚本会先读一次浏览器真实语言环境：

```text
🌏 浏览器语言探测: navigator.language='zh-CN' navigator.languages=['zh-CN'] Intl='zh-CN' <html lang>='en'
🀄 判定为中文环境，优先查找『查看』按钮
✅ 命中按钮『查看』，选择器: a:has-text("查看") (第 0 个)
```

判定规则与查找策略：

| 浏览器语言 | 优先查找 | 兜底 |
| :--- | :--- | :--- |
| `zh-*`（`navigator.language` 或 `Intl` 以 `zh` 开头） | **查看** | `See` |
| `en-*` | **See** | `查看` |
| 其它 / 探测失败 | `See` | `查看` |

**为什么还要兜底？** 浏览器语言只决定 `navigator.language`，站点本身是否中文化由**服务端语言包**决定。
Katabump 后台可能始终返回英文界面（此时中文环境里也只有 `See`），也可能某天跟随语言本地化
（此时英文环境里只有 `查看`）。两者顺序不同但都保留，任何组合都能命中。

查找时会遍历 `a` / `button` / `.btn` / `[role="button"]` 多种选择器，并逐个校验**可见 + 可用**，
跳过隐藏的导航项；15 秒内循环重试，超时则推送企微告警并落盘 `04_see_button_missing.png` 截图。

### 3. 连带的中文化兼容

浏览器锁中文后，若站点跟随语言本地化，页面字段名也会变中文，因此一并做了兼容：

- `Renew` 按钮：`Renew` → 兜底 `续期` / `续订`
- Modal 确认按钮：`Confirm` → 兜底 `确认` / `续期`
- 提示文案判定：`can't renew` → 兜底 `无法续期` / `不能续期` / `暂不可续期` / `还不能续期` / `续期时间`
- 卡片字段提取：`Expiry` / `Renew period` / `Auto renew` / `Price` → 兼容 `到期时间` / `续期周期` / `自动续费` / `价格`
- 卡片标题：`Service information` → 兼容 `服务信息`；`Server details` → 兼容 `服务器详情`

---

## 🛡️ Turnstile 处理要点（参考 bothosting-camoufox）

登录页和续期弹窗各有一个独立的 Cloudflare Turnstile，处理方式如下：

- **浏览器配置**：使用宿主 OS 身份（`CAMOUCAT_OS=linux`）+ `HEADLESS=true`，开启 `humanize=True`（驱动层 myuri 拟人化鼠标/键盘/滚动）、`disable_coop=True`（允许点击 Turnstile 跨域 iframe 里的复选框）、`main_world_eval=True`（允许 `page.evaluate("mw:...")` 读取页面世界的 `window.turnstile`）；默认不再强制 `canvas_noise=True`。
- **定位组件**：Turnstile 的 iframe 可能在 Shadow DOM 里，`frame_locator` / 普通 CSS 选择器找不到；脚本改为遍历 `page.frames`，用隐藏 input 的 id 与 frame name（`cf-chl-widget-xxxx`）精确对齐，并跳过 `-fr` 失败反馈 frame。
- **点击与判定**：先等 3 秒让组件自动完成，再依次尝试点击 iframe 内的 checkbox / label / 常见坐标；只认隐藏 input 或 `window.turnstile.getResponse()` 返回的 Token，且 Token 需连续 1.5 秒保持不变；检测到失败反馈或错误文案时立即返回，交给上层刷新重试。
- **失败重试**：登录阶段 Turnstile 失败/超时，会清 Cookie、刷新登录页重新拿挑战，最多 `LOGIN_MAX_ATTEMPTS` 次（默认 4）；失败会让工作流非零退出，不再用绿勾掩盖。
- **续期弹窗**：打开续期弹窗后先检测并完成弹窗内的 Turnstile，然后再点击确认提交；顺序反了会被服务端拒绝并提示 `Please complete the captcha to continue`。

---

## 🚀 GitHub Actions 自动化部署

仓库已包含 `.github/workflows/katabump-renew.yml`，支持每日自动运行与手动触发。

### 1. 配置 GitHub Secrets

进入 GitHub 仓库：**Settings** -> **Secrets and variables** -> **Actions** -> **New repository secret**，添加以下配置：

- `KATABUMP_USER`: 你的 Katabump 账号邮箱
- `KATABUMP_PASS`: 你的 Katabump 账号密码
- `WECHAT_WEBHOOK_KEY`: 企业微信机器人的 Webhook Key
- `GOST_PROXY` *(可选)*: GOST 代理节点地址（例：`relay+tls://user:pass@example.com:8443`）

> **无需任何浏览器授权密钥** —— Camoucat 完全免费，这也是相比 CloakBrowser 版最大的简化。

### 2. 工作流要点

相比 CloakBrowser 版，本工作流做了以下调整：

```text
- 安装系统依赖：去掉 xvfb 与 Chromium 运行库，改为
    python -m playwright install-deps firefox   # 装 Firefox 运行库
  + ffmpeg + 中文字体 + locale-gen zh_CN.UTF-8
- 安装 Python 依赖：
    pip install -r requirements.txt
    python -m camoucat fetch
- 运行步骤：去掉 xvfb-run，直接
    python renew-auto.py
  并设置 HEADLESS=true、CAMOUCAT_OS=linux、CAMOUFOX_LOCALE=zh-CN
```

---

## 🩺 故障排查

### 录屏报 `Executable doesn't exist at .../ffmpeg-1011/ffmpeg-linux` 并卡住

**原因**：Python 脚本用的是 **pip 版** playwright，而 `npx playwright install ffmpeg`
装的是 **npm 版** playwright 的 ffmpeg。两者绑定的 ffmpeg 版本号经常不一致
（例如 npm 版是 `ffmpeg-1010`，pip 版要 `ffmpeg-1011`），所以 pip 版永远找不到自己的那份。

更麻烦的是，这个错误发生在 `new_context(record_video_dir=...)` 阶段，由 Playwright
的 **Node 侧**抛出，Python 收不到明确异常，表现为**整个 job 静默卡住到超时**。

**修复**（已内置，无需手动操作）：

1. 用**同一套** playwright 安装 ffmpeg —— 即 `python -m playwright install ffmpeg`，
   而不是 `npx playwright install ffmpeg`。
2. 脚本启动前会做 ffmpeg 预检（`ensure_playwright_ffmpeg`），缺失时尝试自动安装。
3. 即使预检通过但 `new_context` 仍然失败，`create_context` 会自动**重试一次并关闭录屏**，
   续期主流程与截图完全不受影响。
4. 新增看门狗（`WATCHDOG_SECONDS`，默认 900s）硬超时，超时即中止并推送企微告警，
   彻底杜绝"卡住几分钟没输出"。

**自检命令**（CI 里装完依赖会自动执行）：

```bash
python renew-auto.py --check-ffmpeg
```

输出会打印 pip 版 playwright 期望的 ffmpeg 版本号、绝对路径、以及实际扫描到的文件，
一眼就能定位版本是否对得上。若确实装不上（网络/权限问题），脚本会自动降级为**只截图模式**，
并给出 `::warning`，不会让整个工作流失败。

---

## 🧩 卡片抓取说明

详情页是 Bootstrap 卡片布局，更新后的抓取逻辑会：

1. **遍历所有 `.card`**（自动跳过嵌套卡片，避免内容重复）；
2. 依次尝试三种取值方式，任一命中即可：
   - `dl / dt / dd` 语义结构
   - `.row > .col-6` 这类两列布局（label 左、value 右，精确配对，不会错位）
   - 按行切分的兜底解析（兼容 `Label` 换行 `Value` 和 `Label: Value` 两种排版）
3. **自动剥离标题行**，避免标题混入键值对导致整张卡片错位；
4. 跳过只有按钮的操作区（`Actions` / `Start` / `Restart` 等）；
5. 按 `Expiry` → `Renew period` → `Auto renew` → `Price` → `Name` → `IP` … 的重要度排序输出。

> 若页面结构变化导致 JS 提取失败，会自动退回 Playwright 定位器方式，
> 并对每张卡片独立容错，单张卡片异常不会影响其它卡片。

---

## 📬 推送示例（企业微信）

工作流运行完成后，企业微信机器人将收到如下格式的消息通知：

```text
━━━━━━━━━━━━━━━━━━━━
🤖 Katabump 服务器自动续期通知
📊 续期操作结果：⚠️ 续期受限/未到时间
━━━━━━━━━━━━━━━━━━━━
⚠️ 提示信息：
You can't renew your server yet. You will be able to as of 11 October (in 2 day(s)).
━━━━━━━━━━━━━━━━━━━━
【Server details】
• Name: my-discord-bot
• Identifier: 9f8e7d6c
• IP Address: 203.0.113.42
• Port: 25565
• Node: de-1
• Status: Running
━━━━━━━━━━━━━━━━━━━━
【Service information】
• Expiry: 2026-10-12
• Renew period: Every 4 days
• Auto renew: Non
• Price: 0 crédits
━━━━━━━━━━━━━━━━━━━━
⏰ 执行时间（北京时间）：2026-10-09 21:27:38
```
