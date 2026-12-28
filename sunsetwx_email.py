#!/usr/bin/env python3
"""
SunsetWx - 桂林原版网页截图推送
每 6 小时在 GitHub Actions 中渲染原版网页（桂林坐标、24 小时制、中国大陆放大居中），
截图后通过 SMTP 发送邮件。
"""

import argparse
import datetime
import json
import os
import re
import smtplib
import requests
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from playwright.sync_api import sync_playwright

from extra_forecasts import (
    BEIJING,
    SKYCANDY_URL,
    SUNRISESUNSET_URL,
    collect_extra_forecasts,
    valid_score,
)

# 桂林坐标（网站内置城市表没有桂林，自定义坐标时左栏显示 Times for your location）
LOCATION = {"lat": 25.3, "lon": 110.3, "zone": "Asia/Shanghai"}
VIEWPORT = {"width": 1440, "height": 1800}

# 以下百分比坐标基于 VIEWPORT 与当前网页布局标定；网站改版后可能需要重新标定
WORLD_CHINA = (0.520, 0.345)   # 世界视图下单击中国中部，触发放大并定位
MID_CHINA = (0.446, 0.525)     # 放大后单击中国中部，平移微调
FINAL_CHINA = (0.495, 0.104)   # 再放大一级后单击中国中部，最终居中

SITE = "https://sunsetwx.com/"
PREDICTOR_API = "https://sunset-predictor.com/api/v1/predict"
PREDICTOR_PARAMS = {"city": "Guilin,CN", "lat": 25.2819, "lon": 110.2864, "lang": "zh-CN"}
ALPENGLOW_URL = "https://alpenglowapp.com/forecasts/sunset/guilin-16-cn"
ALPENGLOW_SUNRISE_URL = "https://alpenglowapp.com/forecasts/sunrise/guilin-16-cn"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SCORE_FILE = os.path.join(BASE_DIR, "alpenglow_score.txt")
SUNRISE_SCORE_FILE = os.path.join(BASE_DIR, "alpenglow_sunrise_score.txt")
SETUP_SCRIPT = (
    "localStorage.setItem('clock', '24');"
    f"localStorage.setItem('location', {json.dumps(json.dumps(LOCATION))});"
)

SMTP_HOST = os.environ.get("SMTP_HOST")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "465"))
SENDER = os.environ.get("SMTP_SENDER")
PASS = os.environ.get("SMTP_PASS")
TO = os.environ.get("SMTP_TO")
MAIL_READY = bool(SMTP_HOST and SENDER and PASS and TO)
# 可选：Alpenglow 受 Cloudflare Managed Challenge 保护，Actions 出口 IP 需配置能访问该页的代理
ALPENGLOW_PROXY = os.environ.get("ALPENGLOW_PROXY")
# sunset-predictor API Key（GitHub Secrets: SUNSET_API_KEY），用于实时读取晚霞/朝霞评分
PREDICTOR_KEY = os.environ.get("SUNSET_API_KEY")


def proxy_config(raw):
    if not raw:
        return None
    if "://" in raw:
        raw = raw.split("://", 1)[1]
    cfg = {"server": raw}
    if "@" in raw:
        auth, host = raw.rsplit("@", 1)
        cfg["server"] = host
        user, _, password = auth.partition(":")
        cfg["username"] = user
        cfg["password"] = password
    return cfg


def wait_map_loaded(page, section):
    page.wait_for_function(
        """(sec) => {
            const img = document.getElementById(sec + '-image');
            return img && !img.hidden && img.complete && img.naturalWidth > 0;
        }""",
        arg=section,
        timeout=60000,
    )


def focus_and_zoom(pg, section):
    """进入网站自带交互视图，放大并把中国大陆居中，保持原版网页界面。"""
    pg.locator(f"#{section} .more").click()
    pg.wait_for_selector(f"#{section} .explore:not([hidden])", timeout=30000)
    pg.wait_for_timeout(3500)
    exp = pg.locator(f"#{section} .explore")
    exp.focus()
    # 先缩回世界视图，避免自定义地点带来的初始中心偏移
    for _ in range(8):
        pg.keyboard.press("-")
        pg.wait_for_timeout(300)
    pg.wait_for_timeout(1000)

    box = exp.bounding_box()
    if not box:
        raise RuntimeError(f"{section}: 无法获取地图区域")

    def click_at(rx, ry, wait=1000):
        x = box["x"] + box["width"] * rx
        y = box["y"] + box["height"] * ry
        pg.mouse.move(x, y)
        pg.mouse.click(x, y)
        pg.wait_for_timeout(wait)

    click_at(*WORLD_CHINA)
    cx = box["x"] + box["width"] / 2
    cy = box["y"] + box["height"] / 2
    pg.mouse.move(cx, cy)
    for _ in range(7):
        pg.mouse.wheel(0, -300)
        pg.wait_for_timeout(300)
    pg.wait_for_timeout(1400)
    click_at(*MID_CHINA, wait=1400)
    exp.focus()
    pg.keyboard.press("+")
    pg.wait_for_timeout(1400)
    click_at(*FINAL_CHINA, wait=1400)


def parse_alpenglow_score(text):
    """从 Alpenglow 页面正文提取当日日落评分，例如 58%。"""
    patterns = [
        r"forecast\s+(?:Great|Good|Fair|Poor),\s*(\d{1,3})%\s*quality",
        r"\b(\d{1,3})%\s*\n\s*(?:Great|Good|Fair|Poor)\s+Quality\b",
        r"\b(\d{1,3})%\s*(?:Great|Good|Fair|Poor)\s+Quality\b",
    ]
    for pat in patterns:
        m = re.search(pat, text, re.I)
        if m:
            value = int(m.group(1))
            if 0 <= value <= 100:
                return str(value) + "%"
    return ""


def load_fallback_score(path, log=print):
    """Actions 出口被 Cloudflare 拦截时，读取仓库中由现场采集写入的评分文件。"""
    try:
        with open(path, encoding="utf-8") as f:
            val = f.read().strip()
        if re.fullmatch(r"\d{1,3}%", val):
            log("  alpenglow fallback: " + val + " (" + os.path.basename(path) + ")")
            return val
        log("  alpenglow fallback invalid: " + val[:40])
    except Exception as e:
        log("  alpenglow fallback unavailable: " + repr(e))
    return ""


def fetch_alpenglow_score(browser, url, fallback_path, log=print):
    """每次运行现场访问 Alpenglow 桂林日落/日出页读取评分；失败回退到评分文件。"""
    ctx = None
    try:
        ctx = browser.new_context(
            timezone_id="Asia/Shanghai",
            locale="en-US",
            viewport={"width": 1280, "height": 900},
            user_agent=(
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
        )
        pg = ctx.new_page()
        resp = pg.goto(url, wait_until="domcontentloaded", timeout=45000)
        log("  alpenglow status: " + str(resp.status if resp else "none") + " (" + url + ")")
        for _ in range(6):
            body = pg.locator("body").inner_text()
            score = parse_alpenglow_score(body)
            if score:
                log("  alpenglow score: " + score + " (" + url + ")")
                return score
            pg.wait_for_timeout(4000)
        log("  alpenglow unavailable (title=" + pg.title() + ")")
    except Exception as e:
        log("  alpenglow ERROR: " + repr(e))
    finally:
        if ctx:
            try:
                ctx.close()
            except Exception:
                pass
    return load_fallback_score(fallback_path, log)


def fetch_predictor_scores(key=None, log=print):
    """实时读取 sunset-predictor 的桂林晚霞(sunset)、朝霞(sunrise)质量评分。"""
    key = key or PREDICTOR_KEY
    if not key:
        log("  predictor: SUNSET_API_KEY 未配置")
        return "", ""
    result = {}
    for ptype in ("sunset", "sunrise"):
        params = dict(PREDICTOR_PARAMS, type=ptype)
        try:
            resp = requests.get(
                PREDICTOR_API,
                params=params,
                headers={"x-api-key": key},
                timeout=15,
            )
            resp.raise_for_status()
            data = resp.json()
            val = data.get("score")
            if isinstance(val, (int, float)) and 0 <= val <= 100:
                result[ptype] = str(int(val)) + "%"
                log(
                    "  predictor " + ptype + ": " + result[ptype]
                    + " (" + str(data.get("targetDate")) + ", "
                    + str(data.get("label")) + ")"
                )
            else:
                log("  predictor " + ptype + " invalid score: " + repr(val))
        except Exception as e:
            log("  predictor " + ptype + " ERROR: " + repr(e))
    return result.get("sunset", ""), result.get("sunrise", "")


def fetch_alpenglow_pair(log=print):
    """API 不可用时的兜底：尝试 Alpenglow 页面，失败则读仓库评分文件。"""
    proxy = proxy_config(ALPENGLOW_PROXY)
    launch_args = {"headless": True, "args": ["--no-sandbox", "--disable-dev-shm-usage"]}
    if proxy:
        launch_args["proxy"] = proxy
    with sync_playwright() as ap:
        ab = ap.chromium.launch(**launch_args)
        s = fetch_alpenglow_score(ab, ALPENGLOW_URL, SCORE_FILE, log)
        r = fetch_alpenglow_score(ab, ALPENGLOW_SUNRISE_URL, SUNRISE_SCORE_FILE, log)
        ab.close()
    return s, r


def capture(now, forecast_only=False):
    """渲染原版网页并返回截图路径与页面上的时间信息。"""
    ts = now.strftime("%Y%m%d_%H%M")
    fp = f"/tmp/sunsetwx_guilin_{ts}.png"
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"]
        )
        extra_forecasts = collect_extra_forecasts(browser, now.date())
        if forecast_only:
            browser.close()
            return None, {"extra_forecasts": extra_forecasts}
        ctx = browser.new_context(
            timezone_id="Asia/Shanghai",
            locale="en-US",
            viewport=VIEWPORT,
            device_scale_factor=1,
        )
        ctx.add_init_script(SETUP_SCRIPT)
        page = ctx.new_page()
        page.goto(SITE, wait_until="domcontentloaded", timeout=60000)
        wait_map_loaded(page, "sunset")
        wait_map_loaded(page, "sunrise")
        try:
            page.wait_for_function(
                "() => document.getElementById('sunset-run')?.textContent.includes('Forecast data from')",
                timeout=15000,
            )
        except Exception:
            pass

        info = {
            "extra_forecasts": extra_forecasts,
            "basis": page.locator("#basis").inner_text().strip(),
            "sunset_time": page.locator("#sunset-time").inner_text().strip(),
            "sunset_date": page.locator("#sunset-date").inner_text().strip(),
            "sunrise_time": page.locator("#sunrise-time").inner_text().strip(),
            "sunrise_date": page.locator("#sunrise-date").inner_text().strip(),
            "sunset_caption": " ".join(
                page.locator("#sunset-caption").inner_text().split()
            ),
            "sunrise_caption": " ".join(
                page.locator("#sunrise-caption").inner_text().split()
            ),
            "sunset_run": " ".join(
                page.locator("#sunset-run").inner_text().split()
            ),
            "sunrise_run": " ".join(
                page.locator("#sunrise-run").inner_text().split()
            ),
        }

        focus_and_zoom(page, "sunset")
        focus_and_zoom(page, "sunrise")

        # 只截到「What the maps show」之前，不含说明区与页脚
        works = page.locator("section.works").bounding_box()
        if not works:
            raise RuntimeError("找不到 section.works，网页结构可能已变化")
        cut = int(works["y"] - 16)
        page.screenshot(
            path=fp,
            full_page=True,
            clip={"x": 0, "y": 0, "width": VIEWPORT["width"], "height": cut},
        )
        browser.close()
    s_score, r_score = fetch_predictor_scores()
    if not (s_score and r_score):
        a_s, a_r = fetch_alpenglow_pair()
        s_score = s_score or a_s
        r_score = r_score or a_r
    info["sunset_score"] = s_score
    info["sunrise_score"] = r_score
    return fp, info


def clean_text(s):
    """清洗邮件正文中的时区标注，截图与原版网页保持不动。"""
    return " ".join(s.replace("Shanghai time", "").split()).replace(" ,", ",")


def forecast_footer(day, forecasts):
    saved = forecasts.get("skycandy_saved", [])
    rows = []
    for key, name, url in (
        ("skycandy", "SkyCandy", SKYCANDY_URL.replace("&", "&amp;")),
        ("sunrisesunset", "SunriseSunset.io", SUNRISESUNSET_URL),
    ):
        values = forecasts.get(key, {})
        parts = []
        for event, label in (("sunset", "Sunset"), ("sunrise", "Sunrise")):
            score = values.get(event)
            value = f"{score}/100" if valid_score(score) else "暂不可用"
            if key == "skycandy" and event in saved and valid_score(score):
                value += "（同日留存）"
            parts.append(f"{label} {value}")
        rows.append(
            f'<div style="margin-top:4px;"><a href="{url}">{name}</a>'
            f'　{"　".join(parts)}</div>'
        )
    return (
        '<div style="border-top:1px solid #eee;padding:12px 14px;color:#333;'
        'font-size:13px;line-height:1.5;">'
        f"<strong>桂林朝霞与晚霞评分 · {day:%Y/%m/%d}（北京时间）</strong>"
        + "".join(rows)
        + "</div>"
    )


def send_mail(now, fp=None, info=None, error=None):
    msg = MIMEMultipart("mixed")
    time_str = now.strftime("%Y/%m/%d %H:%M")
    if error:
        msg["Subject"] = "⚠️ 霞光图截图失败 — " + time_str
    else:
        s_score = clean_text(info.get("sunset_score") or "")
        r_score = clean_text(info.get("sunrise_score") or "")
        parts = []
        if s_score:
            parts.append(s_score + " Sunset")
        if r_score:
            parts.append(r_score + " Sunrise")
        prefix = (" ".join(parts) + " ") if parts else ""
        msg["Subject"] = "🌅" + prefix + "霞光预测Git — " + time_str
    msg["From"] = SENDER
    msg["To"] = TO

    if error:
        body = (
            "<h2>⚠️ 截图失败</h2>"
            "<p>" + str(now) + "</p>"
            "<pre>" + str(error) + "</pre>"
        )
        msg.attach(MIMEText(body, "html", "utf-8"))
    else:
        related = MIMEMultipart("related")
        header_bg = (
            "background:#e74c3c;"
            "background:linear-gradient(135deg,#e74c3c,#f39c12,#f1c40f);"
        )
        s_score = clean_text(info.get("sunset_score") or "")
        r_score = clean_text(info.get("sunrise_score") or "")
        s_txt = (s_score + " " if s_score else "") + "Sunset"
        r_txt = (r_score + " " if r_score else "") + "Sunrise"
        score_line = s_txt + "&nbsp;&nbsp;" + r_txt
        run_line = clean_text(info.get("sunset_run") or info.get("sunrise_run") or "")
        html = "".join([
            '<!DOCTYPE html><html><head>',
            '<meta name="viewport" content="width=device-width,initial-scale=1"></head>',
            '<body style="font-family:-apple-system,sans-serif;background:#f5f0eb;padding:0;margin:0;">',
            '<div style="max-width:480px;margin:0 auto;background:#fff;border-radius:12px;overflow:hidden;',
            'box-shadow:0 2px 12px rgba(0,0,0,.1);">',
            '<div style="', header_bg, 'color:#fff;padding:14px 16px;">',
            '<div style="margin:0;font-size:15px;font-weight:700;line-height:1.4;white-space:nowrap;">桂林 Forecast data from Alpenglow</div>',
            '<div style="margin:0;font-size:15px;font-weight:700;line-height:1.4;white-space:nowrap;">' + score_line + '</div>',
            '<div style="margin:3px 0 0;font-size:15px;font-weight:700;line-height:1.4;">' + time_str + '</div>',
            '<div style="margin-top:8px;font-size:12px;line-height:1.6;font-weight:600;color:#fff;">桂林 Forecast data from SunsetWx</div>',
            '<div style="font-size:12px;line-height:1.6;color:#fff;"><strong>' + run_line + '</strong></div>',
            "</div>",
            '<div style="padding:0;">',
            '<img src="cid:page_card" style="width:100%;height:auto;display:block;">',
            '<p style="color:#bbb;font-size:10px;margin:0;padding:10px 14px;text-align:center;">每6小时推送·GFS·by ZQY</p>',
            "</div>",
            forecast_footer(now.date(), info.get("extra_forecasts", {})),
            "</div></body></html>",
        ])
        related.attach(MIMEText(html, "html", "utf-8"))
        with open(fp, "rb") as f:
            img_part = MIMEImage(f.read(), _subtype="png")
            img_part.add_header("Content-ID", "<page_card>")
            img_part.add_header(
                "Content-Disposition", "inline", filename="sunsetwx_guilin.png"
            )
            related.attach(img_part)
        msg.attach(related)

    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=120) as s:
        s.login(SENDER, PASS)
        s.send_message(msg)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--forecast-only", action="store_true", help="只采集两家评分，不截图或发邮件")
    args = parser.parse_args()
    now = datetime.datetime.now(BEIJING)
    ts = now.strftime("%Y%m%d_%H%M")
    print("[" + ts + "] SunsetWx start ...", flush=True)
    try:
        fp, info = capture(now, forecast_only=args.forecast_only)
        for k, v in info.items():
            print(f"  {k}: {v}", flush=True)
        if args.forecast_only:
            return
        print("[" + ts + "] screenshot -> " + fp, flush=True)
        if MAIL_READY:
            print("[" + ts + "] sending ...", flush=True)
            send_mail(now, fp=fp, info=info)
            print("[" + ts + "] done -> " + TO, flush=True)
        else:
            print("[" + ts + "] SMTP secrets 未配置，跳过发送（仅本地截图）", flush=True)
    except Exception as e:
        print("[" + ts + "] ERROR: " + repr(e), flush=True)
        if MAIL_READY and not args.forecast_only:
            try:
                send_mail(now, error=repr(e))
            except Exception as mail_err:
                print("[" + ts + "] 告警邮件发送失败: " + repr(mail_err), flush=True)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
