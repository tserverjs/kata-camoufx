#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Katabump 自动登录与服务器续期监控脚本（动态 Alert 捕获与北京时间版）

浏览器引擎：Camoufox（开源、完全免费、无需 license key）
- 基于定制 Firefox 内核，C++ 源码级指纹补丁，Turnstile/Cloudflare 通过率高
- Playwright 兼容 API；本脚本用 camoufox.sync_api.Camoufox（上下文管理器）
- 相比原 CloakBrowser 版：无需领 key、无并发限制、Linux runner 用 headless="virtual"

- 修复：模态框提交后显式等待 .alert 动态生成，精准抓取未到续期时间提示
- 完整提取 Service Information 参数（Expiry, Renew period, Auto renew, Price）
- 消息统一格式化，包含续期状态、提示信息与服务器属性，发送至企微
- 执行时间统一转换为北京时间 (UTC+8)
"""
import os
import sys
import glob
import signal
import subprocess
import threading
import time
from datetime import datetime, timezone, timedelta

import requests
from camoufox.sync_api import Camoufox

# ==================== 配置项 ====================
TARGET_URL = "https://dashboard.katabump.com/auth/login"
ACCOUNT_USER = os.getenv("KATABUMP_USER", "your_email@example.com")
ACCOUNT_PASS = os.getenv("KATABUMP_PASS", "your_password")

PROXY_SERVER = os.getenv("PROXY_SERVER", "socks5://127.0.0.1:40000")  # 无代理可留空 ""
WECHAT_WEBHOOK_KEY = os.getenv("WECHAT_WEBHOOK_KEY", "")

# Camoufox 完全免费，无需 license key。
# HEADLESS 在 GitHub Actions (Linux) 上建议设为 "virtual"：
#   - "virtual" : Camoufox 自带虚拟显示（最稳，headless 最不易被识别）
#   - "true"    : 纯 headless
#   - "false"   : headed（本地有显示器时）
CAMOUFOX_HEADLESS = os.getenv("HEADLESS", "virtual")
# 伪装 OS 指纹。Camoufox 基准中 Windows 身份 Turnstile 通过率最高（100%）。
# 可选: "windows" / "macos" / "linux"。Linux runner 上也可伪装 windows。
CAMOUFOX_OS = os.getenv("CAMOUFOX_OS", "windows")
# 浏览器语言：同时决定 navigator.language（Intl API）与浏览器 UI 语言。
# 注意：这里只把「浏览器/页面看到」的语言锁成中文，站点本身是否中文化由服务端决定，
# 因此登录成功后还会实时探测一次真实语言，再决定找 See 还是 查看（见 find_ui_button）。
CAMOUFOX_LOCALE = os.getenv("CAMOUFOX_LOCALE", "zh-CN")

VIDEO_DIR = "./videos"
SCREENSHOT_DIR = "./screenshots"

os.makedirs(VIDEO_DIR, exist_ok=True)
os.makedirs(SCREENSHOT_DIR, exist_ok=True)

# 录屏总开关：ffmpeg 不可用时会自动置 False（避免 Playwright 建 page 时直接崩溃）
ENABLE_VIDEO = os.getenv("ENABLE_VIDEO", "true").lower() not in ("0", "false", "no")


# ==================== Playwright 录屏 ffmpeg 预检 ====================
def _playwright_ffmpeg_revision() -> str:
    """从 pip 版 playwright 自带的 browsers.json 读出它绑定的 ffmpeg 版本号"""
    try:
        import json
        import playwright as _pw
        browsers_json = os.path.join(
            os.path.dirname(os.path.abspath(_pw.__file__)), "driver", "package", "browsers.json"
        )
        with open(browsers_json, "r", encoding="utf-8") as f:
            data = json.load(f)
        for item in data.get("browsers", []):
            if item.get("name") == "ffmpeg":
                return str(item.get("revision", ""))
    except Exception as e:
        print(f"  ℹ️ 无法读取 playwright ffmpeg 版本号: {e}")
    return ""


def _ffmpeg_exe_name() -> str:
    if sys.platform.startswith("win"):
        return "ffmpeg-win64.exe"
    if sys.platform == "darwin":
        return "ffmpeg-mac"
    return "ffmpeg-linux"


def _browsers_base() -> str:
    """Playwright 浏览器缓存根目录"""
    if os.getenv("PLAYWRIGHT_BROWSERS_PATH"):
        return os.environ["PLAYWRIGHT_BROWSERS_PATH"]
    return os.path.join(
        os.path.expanduser("~"),
        "Library/Caches/ms-playwright" if sys.platform == "darwin" else ".cache/ms-playwright",
    )


def _ffmpeg_expected_path() -> str:
    """pip 版 playwright 实际会去找的那个 ffmpeg 绝对路径"""
    rev = _playwright_ffmpeg_revision()
    if not rev:
        return ""
    return os.path.join(_browsers_base(), f"ffmpeg-{rev}", _ffmpeg_exe_name())


def _ffmpeg_any_installed() -> str:
    """兜底：扫描所有 ffmpeg-* 目录，返回第一个可执行文件（版本号读不到时用）"""
    exe = _ffmpeg_exe_name()
    for d in sorted(glob.glob(os.path.join(_browsers_base(), "ffmpeg-*"))):
        cand = os.path.join(d, exe)
        if os.path.isfile(cand):
            return cand
    return ""


def ensure_playwright_ffmpeg() -> bool:
    """
    确保 pip 版 playwright 能拿到它自己那份 ffmpeg，返回是否可用。

    ⚠️ 踩坑点：`npx playwright install ffmpeg` 装的是 **npm 版** playwright 的
    ffmpeg 版本目录（例如 ffmpeg-1010/），而本脚本用的是 **pip 版** playwright，
    只认自己绑定的目录（例如 ffmpeg-1011/）。两者版本号经常对不上，于是报
    `Executable doesn't exist at .../ffmpeg-1011/ffmpeg-linux`。

    正确做法：用 `python -m playwright install ffmpeg`（与脚本同一套 playwright）。
    若仍不可用则直接关闭录屏，绝不因此让主流程崩溃。
    """
    if not ENABLE_VIDEO:
        print("ℹ️ ENABLE_VIDEO=false，已跳过录屏")
        return False

    expected = _ffmpeg_expected_path()
    if expected and os.path.isfile(expected):
        print(f"🎬 录屏 ffmpeg 已就绪: {expected}")
        return True

    print("🎬 未检测到 Playwright ffmpeg，尝试用 pip 版 playwright 安装...")
    if expected:
        print(f"   期望路径: {expected}")
    try:
        r = subprocess.run(
            [sys.executable, "-m", "playwright", "install", "ffmpeg"],
            capture_output=True, text=True, timeout=300,
        )
        if r.returncode != 0:
            tail = ((r.stderr or "") + (r.stdout or "")).strip().splitlines()[-3:]
            print(f"   ⚠️ 安装返回码 {r.returncode}: {' | '.join(tail)}")
    except Exception as e:
        print(f"   ⚠️ 安装 ffmpeg 失败: {e}")

    expected = _ffmpeg_expected_path()
    if expected and os.path.isfile(expected):
        print(f"🎬 ffmpeg 安装成功: {expected}")
        return True

    # 最后兜底：版本号读取失败时，按目录扫描
    found = _ffmpeg_any_installed()
    if found:
        print(f"🎬 检测到可用 ffmpeg: {found}")
        return True

    print("⚠️ 仍不可用，自动关闭录屏（续期主流程照常运行）")
    return False


def _kill_stuck_browser() -> None:
    """
    兜底清理残留浏览器进程。

    注意：不能用 `pkill -f camoufox` —— 本脚本命令行里也含 "camoufox"（例如
    `python renew-auto.py` 在 camoufox 目录下运行时），会把自己/父进程一起杀掉。
    这里改为按 Firefox 可执行文件名精确匹配（-x 全名匹配，不看命令行）。
    """
    if sys.platform.startswith("win"):
        return
    for name in ("camoufox", "firefox", "firefox-bin"):
        try:
            subprocess.run(
                ["pkill", "-x", name], capture_output=True, timeout=10, check=False
            )
        except Exception:
            pass


def create_context(browser, base_kwargs: dict, video_ok: bool):
    """
    创建浏览上下文；录屏失败时自动重试一次（关闭录屏）。

    这是最后一道保险：即便 ffmpeg 预检通过，也可能因为版本不匹配 / 权限问题
    在 new_context 阶段抛 `Executable doesn't exist`。该错误由 Playwright 的
    Node 侧抛出，必须捕获后立刻降级，否则会像之前那样卡住直到 job 超时。
    """
    if not video_ok:
        print("ℹ️ 录屏已关闭（无可用 ffmpeg），截图照常生成")
        return browser.new_context(**base_kwargs), False

    kwargs = dict(base_kwargs)
    kwargs["record_video_dir"] = VIDEO_DIR
    kwargs["record_video_size"] = {"width": 1280, "height": 720}
    print("🎬 已启用操作录屏")
    try:
        return browser.new_context(**kwargs), True
    except Exception as e:
        msg = str(e)
        print(f"⚠️ 启用录屏失败，自动降级为只截图模式：{msg.splitlines()[0] if msg else e}")
        if "ffmpeg" in msg.lower() or "executable" in msg.lower():
            print("   ↳ 原因：Playwright 找不到它自己的 ffmpeg（npx 装的版本对不上）")
        _kill_stuck_browser()
        return browser.new_context(**base_kwargs), False


# ==================== 获取北京时间 ====================
def get_beijing_time_str() -> str:
    """获取当前北京时间 (UTC+8) 格式化字符串"""
    beijing_tz = timezone(timedelta(hours=8))
    return datetime.now(beijing_tz).strftime("%Y-%m-%d %H:%M:%S")


# ==================== Canvas 全局最顶层点击高亮特效 ====================
INIT_CANVAS_RIPPLE_JS = """
window.drawClickRipple = function(x, y) {
    try {
        let canvas = document.getElementById('global-click-ripple-canvas');
        if (!canvas) {
            canvas = document.createElement('canvas');
            canvas.id = 'global-click-ripple-canvas';
            canvas.style.cssText = 'position:fixed;top:0;left:0;width:100vw;height:100vh;pointer-events:none;z-index:2147483647;';
            canvas.width = window.innerWidth;
            canvas.height = window.innerHeight;
            document.documentElement.appendChild(canvas);
        }
        const ctx = canvas.getContext('2d');
        let radius = 10;
        let opacity = 1.0;

        function animate() {
            ctx.clearRect(0, 0, canvas.width, canvas.height);
            if (opacity <= 0) return;

            ctx.beginPath();
            ctx.arc(x, y, radius, 0, Math.PI * 2);
            ctx.fillStyle = `rgba(255, 0, 0, ${opacity * 0.5})`;
            ctx.fill();

            ctx.beginPath();
            ctx.arc(x, y, radius + 2, 0, Math.PI * 2);
            ctx.strokeStyle = `rgba(255, 0, 0, ${opacity})`;
            ctx.lineWidth = 3;
            ctx.stroke();

            radius += 1.5;
            opacity -= 0.04;
            requestAnimationFrame(animate);
        }
        animate();
    } catch(e) {
        console.error('Ripple Canvas Error:', e);
    }
};
"""


def trigger_ripple(page, x: float, y: float):
    """通过 Canvas 绘制全局红色透明圆圈与扩散动画"""
    try:
        page.evaluate(f"window.drawClickRipple && window.drawClickRipple({x}, {y})")
    except Exception:
        pass


def visual_click_locator(page, locator) -> bool:
    """带 Canvas 红色圆圈特效的模拟点击"""
    try:
        locator.scroll_into_view_if_needed(timeout=5000)
        time.sleep(0.3)
        box = locator.bounding_box()
        if box and box["width"] > 0 and box["height"] > 0:
            x = box["x"] + box["width"] / 2
            y = box["y"] + box["height"] / 2
            print(f"  🎯 触发红色圆圈高亮点击: ({x:.1f}, {y:.1f})")
            page.mouse.move(x, y, steps=10)
            time.sleep(0.1)
            trigger_ripple(page, x, y)
            time.sleep(0.15)
            page.mouse.down()
            time.sleep(0.08)
            page.mouse.up()
            time.sleep(0.2)
            return True
        else:
            locator.click(force=True)
            return True
    except Exception as e:
        print(f"  ⚠️ 坐标点击异常，降级原生点击: {e}")
        try:
            locator.click(force=True)
            return True
        except Exception:
            return False


# ==================== 工具函数 ====================
def shot(page, name: str):
    path = os.path.join(SCREENSHOT_DIR, f"{name}.png")
    try:
        page.screenshot(path=path, full_page=False)
        print(f"📷 截图已保存: {path}")
    except Exception as e:
        print(f"⚠️ 截图失败 {name}: {e}")


def body_text(page) -> str:
    try:
        return page.locator("body").inner_text(timeout=5000)
    except Exception:
        return page.content()


# ==================== 浏览器语言探测 & 按钮本地化 ====================
# 语言 -> 按钮文案优先级。中文环境优先「查看」，英文环境优先「See」。
# 但站点文案由服务端语言包决定，可能和浏览器语言不一致（Camoufox 已锁 zh-CN，
# Katabump 后台仍可能返回英文），所以两种文案都保留为兜底，只是顺序不同。
UI_BUTTON_TEXT = {
    "zh": ["查看", "See"],
    "en": ["See", "查看"],
}
UI_BUTTON_TEXT_DEFAULT = ["See", "查看"]


def detect_browser_language(page) -> dict:
    """
    登录成功后探测浏览器的真实语言环境，返回：
      navigator.language / navigator.languages / Intl 区域 / 页面 <html lang>

    以 navigator.language 为判定依据（这是"浏览器语言"的权威值），
    Intl 与 <html lang> 一并打印，方便 CI 日志里核对到底哪一层没中文化。
    """
    js = r"""
    () => {
        const out = { language: '', languages: [], intlLocale: '', htmlLang: '' };
        try { out.language = navigator.language || ''; } catch (e) {}
        try { out.languages = Array.from(navigator.languages || []); } catch (e) {}
        try { out.intlLocale = Intl.DateTimeFormat().resolvedOptions().locale || ''; } catch (e) {}
        try { out.htmlLang = document.documentElement.getAttribute('lang') || ''; } catch (e) {}
        return out;
    }
    """
    info = {"language": "", "languages": [], "intlLocale": "", "htmlLang": ""}
    try:
        data = page.evaluate(js) or {}
        if isinstance(data, dict):
            info.update({k: data.get(k, info[k]) for k in info})
    except Exception as e:
        print(f"  ⚠️ 读取浏览器语言失败: {e}")

    print(f"🌏 浏览器语言探测: navigator.language={info['language']!r} "
          f"navigator.languages={info['languages']!r} "
          f"Intl={info['intlLocale']!r} <html lang>={info['htmlLang']!r}")
    return info


def _is_chinese_lang(lang_info: dict) -> bool:
    """只要 navigator.language 或 Intl 区域以 zh 开头就判定为中文环境"""
    for key in ("language", "intlLocale"):
        val = str(lang_info.get(key) or "").strip().lower()
        if val.startswith("zh"):
            return True
    return False


def ui_button_candidates(lang_info: dict) -> list:
    """按语言给出候选取值顺序：中文优先「查看」，英文优先「See」"""
    if _is_chinese_lang(lang_info):
        print("  🀄 判定为中文环境，优先查找『查看』按钮")
        return list(UI_BUTTON_TEXT["zh"])
    lang = str(lang_info.get("language") or "").strip().lower()
    if lang.startswith("en"):
        print("  🔤 判定为英文环境，优先查找『See』按钮")
        return list(UI_BUTTON_TEXT["en"])
    print(f"  🌐 未识别的语言 {lang!r}，按默认顺序尝试：{UI_BUTTON_TEXT_DEFAULT}")
    return list(UI_BUTTON_TEXT_DEFAULT)


def find_see_button(page, timeout: int = 15, lang_info: dict = None):
    """
    按浏览器语言定位详情页入口按钮（英文 See / 中文 查看），返回 (locator, 命中文案, 选择器)。

    lang_info 传入已验证过的语言探测结果可避免重复探测；不传则自行探测。

    实现要点：
      1. 先按语言优先级试主文案，再试另一语言做兜底，避免因站点语言与浏览器语言
         不一致（服务端语言包不中文化）导致整轮失败；
      2. `a:has-text()` 之外还试 button / .btn / [role="button"] 等结构；
      3. 逐个元素校验可见+可用，跳过隐藏的导航项。
    """
    if lang_info is None:
        lang_info = detect_browser_language(page)
    candidates = ui_button_candidates(lang_info)
    deadline = time.time() + timeout
    last_error = ""

    while time.time() < deadline:
        for text in candidates:
            selectors = [
                f'a:has-text("{text}")',
                f'button:has-text("{text}")',
                f'a.btn:has-text("{text}")',
                f'button.btn:has-text("{text}")',
                f'[role="button"]:has-text("{text}")',
            ]
            for sel in selectors:
                try:
                    loc = page.locator(sel)
                    total = loc.count()
                except Exception as e:
                    last_error = str(e)
                    continue
                # 限制探测数量，避免匹配到大量祖先节点时空转
                for idx in range(min(total, 8)):
                    try:
                        item = loc.nth(idx)
                        if item.is_visible() and item.is_enabled():
                            print(f"  ✅ 命中按钮『{text}』，选择器: {sel} (第 {idx} 个)")
                            return item, text, sel
                    except Exception as e:
                        last_error = str(e)
                        continue
        time.sleep(1)

    if last_error:
        print(f"  ℹ️ 查找按钮过程中的最后一次异常: {last_error}")
    return None, "", ""


# 企业微信机器人 text 消息 content 上限为 2048 字节（UTF-8），超了会直接报错整条发不出去。
WECHAT_MAX_BYTES = 2000  # 留一点余量


def _split_by_bytes(text: str, limit: int = WECHAT_MAX_BYTES) -> list:
    """按 UTF-8 字节数切分文本，优先在换行处断开，避免把一行/一个字段劈成两半"""
    pieces, buf, buf_bytes = [], [], 0
    for line in text.splitlines(keepends=True):
        line_bytes = len(line.encode("utf-8"))
        # 单行就超限：硬切
        if line_bytes > limit:
            if buf:
                pieces.append("".join(buf))
                buf, buf_bytes = [], 0
            chunk = ""
            for ch in line:
                if len((chunk + ch).encode("utf-8")) > limit:
                    pieces.append(chunk)
                    chunk = ch
                else:
                    chunk += ch
            if chunk:
                buf, buf_bytes = [chunk], len(chunk.encode("utf-8"))
            continue
        if buf_bytes + line_bytes > limit:
            pieces.append("".join(buf))
            buf, buf_bytes = [line], line_bytes
        else:
            buf.append(line)
            buf_bytes += line_bytes
    if buf:
        pieces.append("".join(buf))
    return [x for x in pieces if x.strip()]


def send_wechat(content: str) -> bool:
    """
    发送企微文本消息。内容超过单条上限时自动分片发送（第 n/m 段），
    全部片段成功才算成功。这样卡片字段再多也不会整条丢失。
    """
    if not WECHAT_WEBHOOK_KEY:
        print("⚠️ 未配置 WECHAT_WEBHOOK_KEY，跳过企微通知")
        return False

    url = f"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={WECHAT_WEBHOOK_KEY}"
    total_bytes = len(content.encode("utf-8"))
    chunks = _split_by_bytes(content)

    if len(chunks) > 1:
        print(f"📨 内容 {total_bytes} 字节超过单条上限 {WECHAT_MAX_BYTES}，分 {len(chunks)} 条发送")

    all_ok = True
    for idx, chunk in enumerate(chunks, 1):
        body = chunk if len(chunks) == 1 else f"（{idx}/{len(chunks)}）\n{chunk}"
        try:
            resp = requests.post(
                url, json={"msgtype": "text", "text": {"content": body}}, timeout=15
            )
            result = resp.json()
            print(f"📤 企微响应结果[{idx}/{len(chunks)}]: {result}")
            if result.get("errcode") != 0:
                all_ok = False
        except Exception as e:
            print(f"❌ 企微发送失败[{idx}/{len(chunks)}]: {e}")
            all_ok = False
        if idx < len(chunks):
            time.sleep(1)  # 避免触发企微频控（20 条/分钟）

    return all_ok


# ==================== Turnstile 验证处理 ====================
def ensure_turnstile_passed(page, timeout=35) -> bool:
    print("🛡️ 开始进行 Turnstile 验证检查...")
    deadline = time.time() + timeout
    clicked = False

    while time.time() < deadline:
        try:
            token_input = page.locator('input[name="cf-turnstile-response"]')
            if token_input.count() > 0:
                token_val = token_input.first.get_attribute("value")
                if token_val and len(token_val) > 20:
                    print("  🎉 Turnstile 验证通过（Token 成功注入）")
                    return True
        except Exception:
            pass

        if not clicked:
            try:
                iframe = page.frame_locator('iframe[src*="challenges.cloudflare.com"]')
                cb = iframe.locator("input[type='checkbox']")

                if cb.count() > 0 and cb.first.is_visible(timeout=1000):
                    print("  🎯 发现 Turnstile 复选框，尝试触发点击...")
                    visual_click_locator(page, cb.first)
                    clicked = True
            except Exception:
                pass

        time.sleep(1)

    print("  ⚠️ Turnstile 验证超时或未生成 Token")
    return False


# ==================== 动态警示框抓取函数 ====================
def fetch_alert_notice(page) -> str:
    """全面扫描页面及模态框内动态生成的 .alert 节点"""
    alert_selectors = [
        '.alert.alert-danger',
        '.alert.alert-warning',
        '#renew-modal .alert',
        '.alert',
        'div[role="alert"]'
    ]
    for sel in alert_selectors:
        try:
            loc = page.locator(sel)
            if loc.count() > 0:
                for i in range(loc.count()):
                    item = loc.nth(i)
                    if item.is_visible():
                        txt = item.inner_text().strip()
                        if txt:
                            # 过滤换行与多余空格
                            clean_txt = " ".join([line.strip() for line in txt.splitlines() if line.strip()])
                            return clean_txt
        except Exception:
            pass
    return ""


# ==================== 定位与处理 Renew 逻辑 ====================
def locate_and_click_renew(page) -> tuple[bool, str, str]:
    """
    点击 Renew 按钮与模态框确认，并显式等待捕获提交后生成的提示框
    返回值: (是否触发点击, 续期状态简述, 警示/提示详细文本)
    """
    print("🔍 正在精准检索 Renew 按钮...")

    # 站点若跟随语言中文化，按钮会变成「续期」。中英文都覆盖，英文优先（Katabump 默认英文）。
    exact_selectors = [
        'button[data-bs-target="#renew-modal"]',
        'button.btn-outline-primary:has-text("Renew")',
        'button[data-bs-toggle="modal"]:has-text("Renew")',
        'button:has-text("Renew")',
        # 中文兜底
        'button[data-bs-target="#renew-modal"]:has-text("续期")',
        'button:has-text("续期")',
        'button:has-text("续订")',
        'a:has-text("续期")',
    ]

    deadline = time.time() + 10
    renew_target = None

    while time.time() < deadline:
        for sel in exact_selectors:
            try:
                loc = page.locator(sel).first
                if loc.count() > 0 and loc.is_visible() and loc.is_enabled():
                    renew_target = loc
                    print(f"  ✅ 成功定位到 Renew 按钮，选择器: {sel}")
                    break
            except Exception:
                pass
        if renew_target:
            break
        time.sleep(1)

    if not renew_target:
        print("  ⚠️ 未寻找到有效的 Renew 按钮")
        return False, "未找到 Renew 按钮", ""

    try:
        # 1. 点击外层 Renew 按钮打开模态框
        visual_click_locator(page, renew_target)
        time.sleep(2.0)
        shot(page, "05_renew_modal_opened")

        # 2. 点击 Modal 弹窗内的提交确认按钮
        print("🔍 寻找 #renew-modal 内部确认提交按钮...")
        modal_confirm_selectors = [
            '#renew-modal button[type="submit"]',
            '#renew-modal button:has-text("Renew")',
            '#renew-modal button:has-text("Confirm")',
            '#renew-modal button:has-text("续期")',
            '#renew-modal button:has-text("确认")',
            '#renew-modal button.btn-primary'
        ]

        for m_sel in modal_confirm_selectors:
            try:
                m_btn = page.locator(m_sel).first
                if m_btn.is_visible(timeout=1500):
                    print(f"  👆 点击 Modal 确认按钮: {m_sel}")
                    visual_click_locator(page, m_btn)
                    break
            except Exception:
                pass

        # 3. 【关键修复】显式等待后端检测生成的 alert 提示元素出现
        print("⏳ 正在等待点击后的 Alert 提示节点动态生成...")
        try:
            page.locator('.alert.alert-danger, .alert.alert-warning, div[role="alert"]').first.wait_for(state="visible", timeout=5000)
            print("  ✅ 检测到 Alert 提示节点已生成！")
        except Exception:
            print("  ℹ️ 超时未监听到新的 Alert 节点（可能提交成功或提示样式不同）")

        time.sleep(1.5)

        # 4. 提取生成的 alert 提示文案
        notice_msg = fetch_alert_notice(page)
        if notice_msg:
            print(f"  ⚠️ 成功捕抓到续期提示信息: {notice_msg}")
            low = notice_msg.lower()
            # 站点可能已中文化，英文 "can't renew" 与中文「无法续期 / 还不能续期」都要识别
            limited = any(k in low for k in ("can't renew", "cannot renew", "not able to renew")) or any(
                k in notice_msg for k in ("无法续期", "不能续期", "暂不可续期", "还不能续期", "续期时间")
            )
            status_desc = "⚠️ 续期受限/未到时间" if limited else "ℹ️ 续期提示"
            return True, status_desc, notice_msg

        return True, "✅ 续期请求已提交", ""

    except Exception as e:
        print(f"  ❌ 点击 Renew 流程发生错误: {e}")
        return False, "续期执行异常", str(e)


# ==================== 页面卡片抓取（Server details / Service information） ====================
# 详情页是 Bootstrap 卡片布局：每张 .card 里有 .card-title + 若干 "标签 / 值" 行。
# 之前只抓了 "Service information" 一张卡，导致 "Server details" 被整个丢掉。
# 这里改为通用抓取：遍历所有卡片，按标题归档，逐张解析键值对。
# 纯操作按钮文案（用于识别「只有按钮、没有键值对」的卡片）。
# ⚠️ 绝不能把它当成配对阶段的过滤条件：像 "Status" 这种既是字段名、
#    又在单词表里的标签一旦被跳过，整张卡片的键值对就会全部错位。
ACTION_WORDS = {
    "actions", "action", "start", "stop", "restart", "kill", "reboot",
    "console", "control", "controls", "power", "delete", "remove",
    "edit", "settings", "manage", "renew", "upgrade", "backup",
}


def _parse_kv_from_lines(lines: list, title: str = "") -> dict:
    """
    从一段文本行里解析键值对，兼容两种常见排版：
      1) "Label: Value"  —— 同一行，冒号分隔
      2) "Label" / "Value" —— 标签一行、值在下一行（Katabump 卡片就是这种）

    title 传入卡片标题时，会把首行重复的标题剥掉，避免整段错位。
    纯操作按钮文案（Start/Stop/Restart 等）会被过滤。
    """
    # 清洗：去空白、去空行
    clean = [x.strip() for x in lines if x and x.strip()]

    # 剥掉与标题重复的首行（有时 innerText 里标题会出现两次）
    title_norm = (title or "").strip().lower()
    while clean and title_norm and clean[0].lower() == title_norm:
        clean = clean[1:]

    result = {}
    i = 0
    while i < len(clean):
        line = clean[i]

        # 形式 1：单行 "Label: Value"
        if ":" in line:
            label, _, value = line.partition(":")
            label, value = label.strip(), value.strip()
            if (
                label and value
                and not label.lower().startswith("http")
                and len(label) <= 60
            ):
                result[label] = value
                i += 1
                continue

        # 形式 2：标签一行，值在下一行
        if i + 1 < len(clean):
            nxt = clean[i + 1]
            if (
                ":" not in line
                and ":" not in nxt
                and len(line) <= 40
                and len(nxt) <= 200
            ):
                result[line] = nxt
                i += 2
                continue

        i += 1
    return result


def _visible_card_texts(page) -> list:
    """
    抓取页面上所有可见卡片，返回 [(标题, 键值dict), ...]

    优先用 JS 在页面内提取（直接读 DOM，避免多列布局把 label/value 混到一行）；
    JS 失败时退回 Playwright 定位器方式。
    """
    js = r"""
() => {
    const out = [];
    const all = Array.from(document.querySelectorAll('.card'));

    // 跳过嵌套在其它 .card 里的卡片，避免同一块内容被重复收集
    const cards = all.filter(c => !c.parentElement || !c.parentElement.closest('.card'));

    const isHidden = (el) => {
        if (!el) return true;
        const cs = getComputedStyle(el);
        if (!cs) return false;
        if (cs.display === 'none' || cs.visibility === 'hidden') return true;
        if (cs.opacity !== '' && parseFloat(cs.opacity) === 0) return true;
        // 注意：不要用 offsetParent === null 判断隐藏 —— 在 <html> 直接子节点、
        // position:fixed、以及某些合成场景下它本来就是 null，会误杀正常卡片。
        return false;
    };

    // innerText 在部分场景（隐藏元素/SVG/Firefox 某些版本）可能拿不到，
    // 统一兜底到 textContent，保证不会因为取不到文本而漏掉整张卡片。
    const txt = (el) => {
        if (!el) return '';
        let t = '';
        try { t = el.innerText; } catch (e) { t = ''; }
        if (!t) t = el.textContent || '';
        return t.trim();
    };

    cards.forEach(card => {
        if (isHidden(card)) return;

        // ---------- 标题 ----------
        let title = '';
        const tEl = card.querySelector('.card-title, .card-header, h1, h2, h3, h4, h5, h6');
        if (tEl) title = txt(tEl);

        const bodyEl = card.querySelector('.card-body') || card;

        // ---------- 方式 A：dl/dt/dd 结构（语义最明确） ----------
        let pairs = [];
        const dts = Array.from(bodyEl.querySelectorAll('dt'));
        if (dts.length) {
            dts.forEach(dt => {
                let dd = dt.nextElementSibling;
                while (dd && dd.tagName.toLowerCase() !== 'dd') dd = dd.nextElementSibling;
                const k = txt(dt);
                const v = dd ? txt(dd) : '';
                if (k) pairs.push([k, v]);
            });
        }

        // ---------- 方式 B：Bootstrap 两列结构 .row > .col* 成对 ----------
        if (!pairs.length) {
            const rows = Array.from(bodyEl.querySelectorAll('.row'));
            for (const row of rows) {
                const cols = Array.from(row.children).filter(
                    c => c.className && String(c.className).indexOf('col') !== -1
                );
                if (cols.length === 2) {
                    const k = txt(cols[0]);
                    const v = txt(cols[1]);
                    if (k && v && k.length <= 60 && !k.includes('\n')) pairs.push([k, v]);
                }
            }
        }

        // ---------- 方式 C：按行切分（兜底，Katabump 卡片主要靠这个） ----------
        const raw = txt(bodyEl);
        if (!raw && !pairs.length) return;

        let lines = raw.split(/\r?\n/).map(x => x.trim()).filter(Boolean);
        if (title && lines.length && lines[0] === title) lines = lines.slice(1);

        out.push({ title: title, pairs: pairs, lines: lines });
    });

    return out;
}
"""
    try:
        data = page.evaluate(js)
        cards = []
        for item in data or []:
            title = (item.get("title") or "").strip()
            pairs = item.get("pairs") or []
            lines = item.get("lines") or []

            kv = {}
            for p in pairs:
                if isinstance(p, (list, tuple)) and len(p) == 2:
                    k, v = str(p[0]).strip(), str(p[1]).strip()
                    if k:
                        kv[k] = v

            if not kv:
                kv = _parse_kv_from_lines(lines, title)

            if not title and not kv:
                continue
            if not title and lines:
                title = lines[0]

            cards.append((title, kv, lines))

        if cards:
            return cards
        print("  ℹ️ JS 未提取到卡片（页面可能不是 .card 结构）")
    except Exception as e:
        print(f"  ℹ️ JS 卡片提取失败，改用定位器方式: {e}")

    # ---------- 退回：Playwright 定位器（逐张卡片独立容错） ----------
    cards = []
    try:
        n = page.locator(".card").count()
    except Exception as e:
        print(f"  ⚠️ 无法枚举 .card 元素: {e}")
        n = 0

    for idx in range(n):
        try:
            card = page.locator(".card").nth(idx)
            if not card.is_visible():
                continue

            # 标题：逐个选择器尝试，任一取到即可
            title = ""
            for tsel in (".card-title", ".card-header", "h5", "h4", "h3"):
                try:
                    tl = card.locator(tsel)
                    if tl.count() > 0:
                        cand = tl.first.inner_text(timeout=1500).strip()
                        if cand:
                            title = cand
                            break
                except Exception:
                    continue

            # 正文：优先 .card-body，没有就直接读整张卡
            raw = ""
            try:
                body = card.locator(".card-body")
                if body.count() > 0:
                    raw = body.first.inner_text(timeout=3000).strip()
            except Exception:
                raw = ""
            if not raw:
                try:
                    raw = card.inner_text(timeout=3000).strip()
                except Exception:
                    raw = ""
            if not raw:
                continue

            lines = [x.strip() for x in raw.splitlines() if x.strip()]
            kv = _parse_kv_from_lines(lines, title)
            cards.append((title, kv, lines))
        except Exception as e:
            print(f"  ℹ️ 第 {idx} 张卡片解析跳过: {e}")
            continue

    return cards


def extract_server_details(page) -> dict:
    """
    抓取详情页全部卡片（Server details / Service information / 其它），
    返回 {卡片标题: {标签: 值}} 的有序字典。
    """
    print("📋 开始抓取详情页所有卡片信息（Server details / Service information）...")

    # 等待核心关键字出现，确保 Ajax 内容渲染完毕。
    # 浏览器已锁定中文环境，若站点跟随语言中文化，卡片字段也会是中文，因此中英文关键字都探测。
    for key_term in [
        "Expiry", "Renew period", "Auto renew", "Price", "Server", "IP",
        "到期", "续期", "自动续费", "价格", "服务器",
    ]:
        try:
            page.locator(f'*:has-text("{key_term}")').first.wait_for(state="visible", timeout=6000)
            print(f"  ✅ 页面内容已渲染，捕获到关键节点: [{key_term}]")
            break
        except Exception:
            pass

    cards = _visible_card_texts(page)

    sections = {}
    for title, kv, lines in cards:
        title = (title or "").strip()
        if not title:
            # 无标题卡片：只有当它确实有键值对时才保留
            if kv:
                title = "其他信息"
            else:
                continue
        # 过滤掉纯操作类卡片：
        #   1) 完全没解析出键值对
        #   2) 卡片标题本身就是操作区，且所有「键」都是按钮词
        if not kv:
            print(f"  ⏭️ 跳过无键值对卡片: [{title}]")
            continue
        if title.lower().strip() in ACTION_WORDS and all(
            k.lower().strip() in ACTION_WORDS for k in kv
        ):
            print(f"  ⏭️ 跳过纯操作卡片: [{title}] -> {list(kv.keys())}")
            continue
        sections[title] = kv
        print(f"  📄 卡片 [{title}] -> {len(kv)} 项")
        for k, v in kv.items():
            print(f"      • {k}: {v}")

    if not sections:
        print("  ⚠️ 未从卡片中解析到任何信息，回退为整页文本解析")
        raw = body_text(page)
        lines = [x.strip() for x in raw.splitlines() if x.strip()]
        kv = _parse_kv_from_lines(lines)
        if kv:
            sections["页面信息"] = kv

    print(f"📊 共解析到 {len(sections)} 张卡片: {list(sections.keys())}")
    return sections


def extract_service_info(page, sections: dict = None) -> dict:
    """
    兼容旧接口：从已抓取的 sections 中取出 Service information 的四个标准字段。
    若未传入 sections，则自行抓取（保持向后兼容）。
    """
    if sections is None:
        sections = extract_server_details(page)

    info = {
        "Renew period": "未知",
        "Expiry": "未知",
        "Auto renew": "未知",
        "Price": "未知",
    }

    # 中英双语字段名（浏览器已锁中文，站点若跟随语言本地化则字段名也是中文）
    FIELD_ALIASES = {
        "Renew period": ["renew period", "续期周期", "续费周期", "续期"],
        "Expiry": ["expiry", "到期", "过期", "到期时间", "过期时间"],
        "Auto renew": ["auto renew", "自动续费", "自动续期"],
        "Price": ["price", "价格", "费用", "金额"],
    }

    # 在 Service information 卡片里找；找不到就全局找
    target = {}
    for title, kv in sections.items():
        low_title = title.lower()
        if "service" in low_title or "服务" in title:
            target.update(kv)
    if not target:
        for kv in sections.values():
            target.update(kv)

    # 大小写/近似匹配
    lower_map = {k.lower(): (k, v) for k, v in target.items()}
    for field in info:
        keys = FIELD_ALIASES.get(field, [field.lower()])
        matched = False
        for want in keys:
            if want in lower_map:
                info[field] = lower_map[want][1]
                matched = True
                break
            for lk, (orig_k, v) in lower_map.items():
                if want in lk:
                    info[field] = v
                    matched = True
                    break
            if matched:
                break

    # 展开在其它卡片里的情况（例如 Expiry 出现在 Server details）
    for field in list(info):
        if info[field] != "未知":
            continue
        for want in FIELD_ALIASES.get(field, [field.lower()]):
            for kv in sections.values():
                for k, v in kv.items():
                    if want in k.lower():
                        info[field] = v
                        break
                if info[field] != "未知":
                    break
            if info[field] != "未知":
                break

    print(f"📊 Service Information 提取结果: {info}")
    return info


# 卡片标题的展示顺序与中文别名（不认识的卡片原样输出在最后）
SECTION_ORDER = [
    ("server details", "🖥️ Server details"),
    ("service information", "📦 Service information"),
]
SECTION_ALIAS = {
    "server details": "Server details",
    "service information": "Service information",
}
# 卡片标题的中文变体：浏览器已锁中文，站点若跟随语言本地化，标题也会是中文
SECTION_CN_ALIAS = {
    "服务器详情": "Server details",
    "服务器信息": "Server details",
    "服务信息": "Service information",
    "服务器详细信息": "Service information",
}
# 这些字段优先展示，其余按原顺序追加
PRIORITY_KEYS = [
    "expiry", "renew period", "auto renew", "price",
    "到期", "到期时间", "续期周期", "自动续费", "价格",
    "server name", "name", "identifier", "id",
    "ip", "ip address", "address", "port", "node", "location",
    "status", "state", "plan", "type", "memory", "ram", "cpu", "disk", "storage",
    "created", "created at", "os", "operating system",
]


def _ordered_items(kv: dict) -> list:
    """按重要程度排序键值对，未列出的保持原顺序追加在后面"""
    items = list(kv.items())
    used = set()

    ordered = []
    for want in PRIORITY_KEYS:
        for k, v in items:
            if k in used:
                continue
            if k.strip().lower() == want:
                ordered.append((k, v))
                used.add(k)
    for k, v in items:
        if k not in used:
            ordered.append((k, v))
    return ordered


def format_wechat_msg(notice_msg: str, renew_status: str, sections: dict, beijing_time_str: str) -> str:
    """
    组合警示文本与服务器全部卡片信息，生成完整格式的企业微信推送。

    sections: {卡片标题: {标签: 值}}，由 extract_server_details() 返回。
    兼容旧调用：若传入的是扁平 dict（字母段直接映射到值），自动包装成单卡片。
    """
    # 兼容旧的扁平 dict 入参
    if sections and all(not isinstance(v, dict) for v in sections.values()):
        sections = {"Service information": sections}
    sections = sections or {}

    msg_lines = [
        "━━━━━━━━━━━━━━━━━━━━",
        "🤖 Katabump 服务器自动续期通知",
        f"📊 续期操作结果：{renew_status}",
    ]

    # 如果存在警告/提示信息（如：未到续期时间），显示在醒目位置
    if notice_msg:
        msg_lines.extend([
            "━━━━━━━━━━━━━━━━━━━━",
            f"⚠️ 提示信息：\n{notice_msg}",
        ])

    # 按预设顺序输出已识别卡片，再接其它卡片
    emitted = set()

    def _emit(title_key: str, display: str, kv: dict):
        msg_lines.append("━━━━━━━━━━━━━━━━━━━━")
        msg_lines.append(f"【{display}】")
        for k, v in _ordered_items(kv):
            v_clean = " ".join(str(v).split())
            msg_lines.append(f"• {k}: {v_clean}")
        emitted.add(title_key)

    for key, display in SECTION_ORDER:
        for real_title, kv in sections.items():
            if real_title in emitted:
                continue
            # 中文卡片标题（站点跟随语言本地化）归一到同一张卡片上输出
            cn_norm = SECTION_CN_ALIAS.get(real_title)
            if key in real_title.lower() or (cn_norm and key in cn_norm.lower()):
                _emit(real_title, SECTION_ALIAS.get(key, display.split(" ", 1)[-1]), kv)
                break

    # 其余未识别卡片
    for real_title, kv in sections.items():
        if real_title in emitted or not kv:
            continue
        _emit(real_title, real_title, kv)

    msg_lines.extend([
        "━━━━━━━━━━━━━━━━━━━━",
        f"⏰ 执行时间（北京时间）：{beijing_time_str}",
    ])

    return "\n".join(msg_lines)


# ==================== 看门狗（防止静默卡死） ====================
WATCHDOG_SECONDS = int(os.getenv("WATCHDOG_SECONDS", "900"))  # 默认 15 分钟硬超时


def _start_watchdog() -> threading.Timer:
    """超时后强杀浏览器并退出，避免像之前那样卡住 6 分钟以上没有输出"""

    def _boom():
        # os._exit 不会刷新缓冲区，必须先 flush，否则 CI 日志里啥也看不到
        print(f"\n⏰ 看门狗触发：脚本运行超过 {WATCHDOG_SECONDS}s，强制中止！", flush=True)
        _kill_stuck_browser()
        try:
            send_wechat(
                f"❌ Katabump 脚本超时中止\n\n运行超过 {WATCHDOG_SECONDS}s 仍无结果。\n"
                f"⏰ 北京时间：{get_beijing_time_str()}"
            )
        except Exception:
            pass
        finally:
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(3)

    t = threading.Timer(WATCHDOG_SECONDS, _boom)
    t.daemon = True
    t.start()
    return t


# ==================== 主流程 ====================
def main():
    beijing_now = get_beijing_time_str()

    # 解析 Camoufox 的 headless 取值
    #   "false" -> False（真 headed）；其余（"true"/"virtual" 等）传给 Camoufox
    if CAMOUFOX_HEADLESS.lower() == "false":
        headless_opt: object = False
    elif CAMOUFOX_HEADLESS.lower() == "true":
        headless_opt = True
    else:
        headless_opt = CAMOUFOX_HEADLESS  # 例如 "virtual" / "virtual-gpu"

    launch_kwargs = {
        "headless": headless_opt,
        "humanize": True,
        "os": CAMOUFOX_OS,          # 伪装 OS 指纹（Turnstile 通过率最高 = windows）
        "locale": CAMOUFOX_LOCALE,  # 中文环境：navigator.language + Intl API
        "geoip": bool(PROXY_SERVER), # 有代理时按时区/locale 与出口 IP 对齐，避免指纹-IP 不一致
        # 伪装另一 OS/GPU 时，canvas 读回随机数据（防指纹泄漏，与 LibreWolf/Tor 同机制）；
        # 显式传 True 消除 LeakWarning，并加 i_know_what_im_doing 让 Camoufox 不再告警
        "canvas_noise": True,
        "i_know_what_im_doing": True,
    }
    # 把浏览器 **UI 语言**（菜单/右键/内置提示，即 input.validationMessage、
    # 下载面板等 Gecko 自带文案）也锁成中文。
    #
    # Camoufox 的 `locale=` 只负责 navigator.language / Intl / Accept-Language；
    # UI 语言由 startup pref `intl.locale.requested` 决定，库内部对它是
    # `setdefault(...)`，所以这里显式传入即可覆盖（Camoufox 0.5.10+ 已把 Firefox
    # 语言包作为 packaged locale 打包进浏览器，zh-CN 会被 Gecko 正常协商命中）。
    # ⚠️ 不要设成空字符串 —— 空值会让浏览器回落到宿主 OS 的语言。
    launch_kwargs["firefox_user_prefs"] = {
        "intl.locale.requested": CAMOUFOX_LOCALE,
        # 让 HTTP 请求头 Accept-Language 与上面的语言一致（缺省时 Firefox 会按 OS 语言生成）
        "intl.accept_languages": f"{CAMOUFOX_LOCALE},{CAMOUFOX_LOCALE.split('-')[0]}",
    }
    if PROXY_SERVER:
        launch_kwargs["proxy"] = {"server": PROXY_SERVER}

    # 🔑 关键前置检查：录屏需要 pip 版 playwright 自己的 ffmpeg，缺了会让
    #    browser.new_context(record_video_dir=...) 直接抛错并卡死。先探测再决定是否录屏。
    video_ok = ensure_playwright_ffmpeg()

    page = None
    try:
        print(f"🚀 启动 Camoufox (headless={headless_opt}, os={CAMOUFOX_OS})...")
        print(f"🀄 浏览器语言已锁定: {CAMOUFOX_LOCALE}"
              f"（navigator.language / Intl / Accept-Language / UI 语言）")
        # Camoufox 是上下文管理器：进入时启动浏览器，退出时自动关闭
        with Camoufox(**launch_kwargs) as browser:
            context, video_ok = create_context(
                browser,
                {
                    "viewport": {"width": 1920, "height": 1080},
                    "locale": CAMOUFOX_LOCALE,
                    "extra_http_headers": {
                        "Accept-Language": f"{CAMOUFOX_LOCALE},"
                                            f"{CAMOUFOX_LOCALE.split('-')[0]};q=0.9"
                    },
                },
                video_ok,
            )

            # 全局注册 Canvas 点击高亮特效
            context.add_init_script(INIT_CANVAS_RIPPLE_JS)

            page = context.new_page()

            # ---------------- 1. 打开并登录 ----------------
            print(f"🌐 打开登录页: {TARGET_URL}")
            page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)
            shot(page, "01_login_page")

            # 填写账号密码
            email_input = page.locator("#email")
            email_input.wait_for(state="visible", timeout=10000)
            visual_click_locator(page, email_input)
            email_input.fill(ACCOUNT_USER)
            time.sleep(0.3)

            password_input = page.locator("#password")
            visual_click_locator(page, password_input)
            password_input.fill(ACCOUNT_PASS)
            time.sleep(0.5)

            # Tab + Space 快捷勾选 Turnstile
            print("⌨️ 尝试 Tab + Space 聚焦并勾选 Turnstile...")
            password_input.press("Tab")
            time.sleep(0.3)
            page.keyboard.press("Tab")
            time.sleep(0.3)
            page.keyboard.press("Space")
            time.sleep(3.0)

            turnstile_ok = ensure_turnstile_passed(page, timeout=35)
            shot(page, "02_turnstile_check")

            if not turnstile_ok:
                send_wechat(f"❌ Katabump 登录失败\n\nCloudflare 验证未通过。\n⏰ 北京时间：{beijing_now}")
                return

            submit_btn = page.locator('button[type="submit"], input[type="submit"], button:has-text("Login"), button:has-text("Log in")').first
            if submit_btn.is_visible(timeout=3000):
                visual_click_locator(page, submit_btn)
            else:
                password_input.press("Enter")

            page.wait_for_timeout(4000)
            shot(page, "03_after_login")

            if "login" in page.url:
                send_wechat(f"❌ Katabump 登录失败\n\n未能跳转 Dashboard。\n⏰ 北京时间：{beijing_now}")
                return

            # ---------------- 2. 按浏览器语言查找并点击 See / 查看 进入详情页 ----------------
            # 登录成功后先探测浏览器实际语言：
            #   - 英文环境 -> 找 "See"
            #   - 中文环境 -> 找 "查看"
            # 两种文案互为兜底，避免站点语言包与浏览器语言不一致时整轮失败。
            print("🔍 登录成功，开始探测浏览器语言并查找详情页入口按钮...")
            lang_info = detect_browser_language(page)
            ui_lang_desc = lang_info.get("language") or "未知"

            see_btn, see_text, see_sel = find_see_button(page, timeout=15, lang_info=lang_info)
            if see_btn is None:
                print(f"  ⚠️ 未找到 See/查看 按钮（浏览器语言: {ui_lang_desc}）")
                shot(page, "04_see_button_missing")
                send_wechat(
                    f"❌ Katabump 进入详情页失败\n\n"
                    f"未找到『See』或『查看』按钮。\n"
                    f"浏览器语言: {ui_lang_desc}\n"
                    f"当前页面: {page.url}\n"
                    f"⏰ 北京时间：{beijing_now}"
                )
                return

            print(f"  👆 点击按钮『{see_text}』进入详情页（浏览器语言 {ui_lang_desc}）")
            visual_click_locator(page, see_btn)

            page.wait_for_load_state("domcontentloaded")
            page.wait_for_timeout(4000)
            shot(page, "04_server_detail_page")

            # ---------------- 3. 点击 Renew 按钮并捕获提示 ----------------
            renew_clicked, renew_status, notice_msg = locate_and_click_renew(page)

            if renew_clicked:
                time.sleep(2.0)
                ensure_turnstile_passed(page, timeout=20)
                page.wait_for_timeout(3000)
                shot(page, "06_after_renew_result")

            # ---------------- 4. 抓取全部卡片（Server details + Service information） ----------------
            sections = extract_server_details(page)
            service_data = extract_service_info(page, sections)  # 兼容旧变量，供日志/后续使用

            wechat_msg = format_wechat_msg(notice_msg, renew_status, sections, beijing_now)
            print("📤 即将发送合并后的完整推送文本:\n" + wechat_msg)

            # 同时把推送原文落盘，随截图 artifact 一起上传，便于事后核对抓取结果
            try:
                dump_path = os.path.join(SCREENSHOT_DIR, "wechat_message.txt")
                with open(dump_path, "w", encoding="utf-8") as f:
                    f.write(wechat_msg)
                print(f"📝 推送原文已保存: {dump_path}")
                # 页面原始卡片文本（调试用，可能含较多噪声）
                with open(os.path.join(SCREENSHOT_DIR, "cards_raw.txt"), "w", encoding="utf-8") as f:
                    for t, kv in sections.items():
                        f.write(f"=== {t} ===\n")
                        for k, v in kv.items():
                            f.write(f"{k}: {v}\n")
                        f.write("\n")
            except Exception as e:
                print(f"⚠️ 保存抓取结果失败: {e}")

            send_wechat(wechat_msg)
            print("✅ 监控全流程顺利完成！")

            # 视频在 context 关闭时生成，等待录制收尾
            try:
                page.wait_for_timeout(3000)
            except Exception:
                pass

        # 退出 with：context 关闭 -> 视频生成；browser 自动关闭

        videos = sorted(glob.glob(os.path.join(VIDEO_DIR, "*.webm")))
        if videos:
            for v in videos:
                print(f"🎬 运行视频已生成: {v}")
        elif video_ok:
            print("ℹ️ 本次未生成视频文件（录屏被禁用或时长过短）")

    except Exception as e:
        print(f"❌ 运行发生异常: {e}")
        send_wechat(f"❌ Katabump 脚本运行异常\n\n错误信息: {e}\n⏰ 北京时间：{beijing_now}")
        raise
    finally:
        # 无论成功失败，清掉可能残留的浏览器进程
        _kill_stuck_browser()


if __name__ == "__main__":
    # 自检模式：只检查录屏 ffmpeg 是否可用（CI 里装完依赖后跑一遍，出问题立刻暴露）
    if "--check-ffmpeg" in sys.argv:
        print("=" * 60)
        print(f"Python: {sys.version.split()[0]}  Platform: {sys.platform}")
        print(f"缓存存放目录: {_browsers_base()}")
        print(f"期望 ffmpeg 版本号: {_playwright_ffmpeg_revision() or '(读取失败)'}")
        print(f"期望 ffmpeg 路径: {_ffmpeg_expected_path() or '(未知)'}")
        print(f"已存在的 ffmpeg 目录: {glob.glob(os.path.join(_browsers_base(), 'ffmpeg-*'))}")
        print(f"扫描到的可执行文件: {_ffmpeg_any_installed() or '(无)'}")
        ok = ensure_playwright_ffmpeg()
        print("=" * 60)
        print("✅ 录屏可用" if ok else "⚠️ 录屏不可用（脚本会自动降级为只截图）")
        sys.exit(0 if ok else 1)

    _start_watchdog()
    main()
