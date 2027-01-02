#!/usr/bin/env python3
"""
SunsetWx - 桂林原版网页截图推送
每 6 小时在 GitHub Actions 中渲染原版网页（桂林坐标、24 小时制、中国大陆放大居中），
截图后通过 SMTP 发送邮件。
"""

import datetime
import json
import os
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
# 网站已把自定义坐标的 localStorage 键从 location 迁移到 place，并会删除旧键
SETUP_SCRIPT = (
    "localStorage.setItem('clock', '24');"
    f"localStorage.setItem('place', {json.dumps(json.dumps(LOCATION))});"
)

SMTP_HOST = os.environ.get("SMTP_HOST")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "465"))
SENDER = os.environ.get("SMTP_SENDER")
PASS = os.environ.get("SMTP_PASS")
TO = os.environ.get("SMTP_TO")
MAIL_READY = bool(SMTP_HOST and SENDER and PASS and TO)
# sunset-predictor API Key（GitHub Secrets: SUNSET_API_KEY），用于实时读取晚霞/朝霞评分
PREDICTOR_KEY = os.environ.get("SUNSET_API_KEY")


MAP_ATTEMPTS = 3  # 遇到 Cloudflare / Turnstile 挑战时最多换全新会话重试几次


def wait_map_loaded(page, section, timeout=45000):
    """兼容 SunsetWx 现在的 canvas 地图和旧版 img 地图。"""
    page.wait_for_function(
        """(sec) => {
            const el = document.getElementById(sec + '-image');
            if (!el || el.hidden) return false;
            if (el.tagName === 'IMG') return el.complete && el.naturalWidth > 0;
            if (el.tagName === 'CANVAS') {
                try {
                    const d = el.getContext('2d').getImageData(0, 0, el.width, el.height).data;
                    for (let i = 3; i < d.length; i += 64) if (d[i] > 0) return true;
                    return false;
                } catch (e) {
                    return el.width > 0 && el.height > 0;
                }
            }
            return false;
        }""",
        arg=section,
        timeout=timeout,
    )


def cf_blocked(page):
    """识别 Cloudflare 拦截页或 Turnstile 要求人工交互的状态。"""
    try:
        return page.evaluate(
            """() => {
                const title = document.title || '';
                const text = (document.body?.innerText || '').slice(0, 500);
                const asking = !!document.querySelector('#check[data-asking]');
                return /just a moment|attention required|checking your browser|verify you are human/i
                    .test(title + text) || asking;
            }"""
        )
    except Exception:
        return False


def open_sunsetwx(browser):
    """打开原版页；遇 Turnstile/Cloudflare 挑战换全新会话重试。

    返回 (ctx, page, error)：error 非空表示地图未就绪，但 page 仍可能带有可用的文字信息。
    """
    last_ctx = last_page = None
    last_error = None
    for attempt in range(1, MAP_ATTEMPTS + 1):
        ctx = browser.new_context(
            timezone_id="Asia/Shanghai",
            locale="en-US",
            viewport=VIEWPORT,
            device_scale_factor=1,
        )
        ctx.add_init_script(SETUP_SCRIPT)
        page = ctx.new_page()
        try:
            resp = page.goto(SITE, wait_until="domcontentloaded", timeout=45000)
            if resp is not None and resp.status >= 400:
                raise RuntimeError("SunsetWx HTTP " + str(resp.status))
            try:
                wait_map_loaded(page, "sunset")
                wait_map_loaded(page, "sunrise")
            except Exception as map_err:
                if cf_blocked(page):
                    raise RuntimeError(
                        "SunsetWx 触发 Cloudflare/Turnstile 校验: " + repr(map_err)
                    )
                raise
            if last_ctx is not None:
                last_ctx.close()
            return ctx, page, None
        except Exception as e:
            last_error = e
            print(
                f"  SunsetWx 第 {attempt}/{MAP_ATTEMPTS} 次打开失败: {e!r}",
                flush=True,
            )
            if last_ctx is not None:
                last_ctx.close()
            last_ctx, last_page = ctx, page
    return last_ctx, last_page, last_error


def safe_text(page, selector):
    """单个字段读取失败时只留空，不影响其余字段与邮件其他部分。"""
    try:
        return " ".join(page.locator(selector).inner_text(timeout=4000).split())
    except Exception as e:
        print(f"  {selector} unavailable: {e!r}", flush=True)
        return ""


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


def capture(now):
    """渲染原版网页并返回截图路径与页面信息；任何单项失败只降级该项，不影响其余信息。"""
    ts = now.strftime("%Y%m%d_%H%M")
    fp = f"/tmp/sunsetwx_guilin_{ts}.png"
    warnings = []
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"]
        )
        extra_forecasts = collect_extra_forecasts(browser, now.date())
        ctx, page, map_error = open_sunsetwx(browser)

        info = {
            "extra_forecasts": extra_forecasts,
            "basis": "",
            "sunset_time": "",
            "sunset_date": "",
            "sunrise_time": "",
            "sunrise_date": "",
            "sunset_caption": "",
            "sunrise_caption": "",
            "sunset_run": "",
            "sunrise_run": "",
            "warnings": warnings,
        }
        if page is not None:
            if map_error:
                warnings.append("SunsetWx 地图暂不可用")
            for key in (
                "basis",
                "sunset_time",
                "sunset_date",
                "sunrise_time",
                "sunrise_date",
                "sunset_caption",
                "sunrise_caption",
                "sunset_run",
                "sunrise_run",
            ):
                info[key] = safe_text(page, "#" + key.replace("_", "-"))

            if info["basis"] and info["basis"] != "Your location":
                # 避免把其他城市的地图当作桂林发出，只省略截图，其余信息照常展示
                warnings.append("SunsetWx 定位为 " + info["basis"] + "，已省略地图")
                print("  SunsetWx 定位异常: " + repr(info["basis"]), flush=True)
            elif not map_error:
                zoom_ok = True
                for section in ("sunset", "sunrise"):
                    try:
                        focus_and_zoom(page, section)
                    except Exception as e:
                        zoom_ok = False
                        warnings.append(section + " 地图放大失败")
                        print(f"  {section} focus_and_zoom ERROR: {e!r}", flush=True)
                if zoom_ok:
                    # 只截到「What the maps show」之前，不含说明区与页脚
                    try:
                        works = page.locator("section.works").bounding_box(timeout=5000)
                        if not works:
                            raise RuntimeError("找不到 section.works，网页结构可能已变化")
                        cut = int(works["y"] - 16)
                        page.screenshot(
                            path=fp,
                            full_page=True,
                            clip={
                                "x": 0,
                                "y": 0,
                                "width": VIEWPORT["width"],
                                "height": cut,
                            },
                        )
                    except Exception as e:
                        fp = None
                        warnings.append("SunsetWx 截图失败")
                        print(f"  screenshot ERROR: {e!r}", flush=True)
        else:
            warnings.append("SunsetWx 网页暂不可用")

        if ctx is not None:
            ctx.close()
        browser.close()
    if fp is None or not os.path.exists(fp):
        fp = None
    info["sunset_score"], info["sunrise_score"] = fetch_predictor_scores()
    return fp, info


def clean_text(s):
    """清洗邮件正文中的时区标注，截图与原版网页保持不动。"""
    return " ".join(s.replace("Shanghai time", "").split()).replace(" ,", ",")


def forecast_footer(forecasts, today):
    """每个来源一行标题，再按当天及未来两天各占一行；分数与 /100 分列，斜杠全部对齐。"""
    rows = []
    target_days = [today + datetime.timedelta(days=offset) for offset in range(3)]
    for key, name, url in (
        ("skycandy", "SkyCandy", SKYCANDY_URL.replace("&", "&amp;")),
        ("sunrisesunset", "SunriseSunset.io", SUNRISESUNSET_URL),
        ("sunsetscore", "Sunset-score", "https://sunset-score.com"),
    ):
        values = forecasts.get(key, {})
        rows.append(f'<div style="margin-top:6px;"><a href="{url}">{name}</a></div>')
        day_rows = []
        for day in target_days:
            day_values = values.get(day.isoformat(), {})
            cells = []
            for event, label, width in (
                ("sunset", "Sunset", 56),
                ("sunrise", "Sunrise", 64),
            ):
                score = day_values.get(event)
                number = str(score) if valid_score(score) else "&nbsp;&nbsp;"
                cells.append(
                    f'<td style="width:{width}px;padding:0;">{label}</td>'
                    '<td style="width:22px;padding:0;text-align:right;">' + number + '</td>'
                    '<td style="width:40px;padding:0;">/100</td>'
                )
            day_rows.append(
                '<tr><td style="width:44px;padding:0;">' + str(day.day) + "号</td>"
                + "".join(cells)
                + "</tr>"
            )
        rows.append(
            '<table style="border-collapse:collapse;table-layout:fixed;">'
            + "".join(day_rows)
            + "</table>"
        )
    return (
        '<div style="border-top:1px solid #eee;padding:12px 14px;color:#333;'
        'font-size:13px;line-height:1.5;">'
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
            '<div style="margin:0;font-size:15px;font-weight:700;line-height:1.4;white-space:nowrap;">桂林 Forecast data from Sunset-pre</div>',
            '<div style="margin:0;font-size:15px;font-weight:700;line-height:1.4;white-space:nowrap;">' + score_line + '</div>',
            '<div style="margin:3px 0 0;font-size:15px;font-weight:700;line-height:1.4;">' + time_str + '</div>',
            '<div style="margin-top:8px;font-size:12px;line-height:1.6;font-weight:600;color:#fff;">桂林 Forecast data from SunsetWx</div>',
            '<div style="font-size:12px;line-height:1.6;color:#fff;"><strong>' + run_line + '</strong></div>',
            "</div>",
            '<div style="padding:0;">',
            (
                '<img src="cid:page_card" style="width:100%;height:auto;display:block;">'
                if fp
                else '<div style="padding:18px 16px;color:#888;font-size:12px;line-height:1.6;">'
                + "SunsetWx 原版地图暂不可用（"
                + "、".join(info.get("warnings") or ["部分数据读取失败"])
                + "），其余实时数据正常展示。</div>"
            ),
            "</div>",
            forecast_footer(info.get("extra_forecasts", {}), now.date()),
            '<p style="color:#bbb;font-size:10px;margin:0;padding:10px 14px;text-align:center;">每6小时推送·by ZQY</p>',
            "</div></body></html>",
        ])
        related.attach(MIMEText(html, "html", "utf-8"))
        if fp:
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
    now = datetime.datetime.now(BEIJING)
    ts = now.strftime("%Y%m%d_%H%M")
    print("[" + ts + "] SunsetWx start ...", flush=True)
    try:
        fp, info = capture(now)
        for k, v in info.items():
            print(f"  {k}: {v}", flush=True)
        print("[" + ts + "] screenshot -> " + (fp or "无（其余信息照常发送）"), flush=True)
        if MAIL_READY:
            print("[" + ts + "] sending ...", flush=True)
            send_mail(now, fp=fp, info=info)
            print("[" + ts + "] done -> " + TO, flush=True)
        else:
            print("[" + ts + "] SMTP secrets 未配置，跳过发送（仅本地截图）", flush=True)
    except Exception as e:
        print("[" + ts + "] ERROR: " + repr(e), flush=True)
        if MAIL_READY:
            try:
                send_mail(now, error=repr(e))
            except Exception as mail_err:
                print("[" + ts + "] 告警邮件发送失败: " + repr(mail_err), flush=True)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
