#!/usr/bin/env python3
"""
SunsetWx 霞光预报 — GFS 全球高分辨率 (3h + 6h)
从 SunsetWx.com 拉取日落/日出预报图，处理后通过 QQ 邮箱 SMTP 发送。
用于 GitHub Actions 定时触发。敏感信息通过环境变量注入。
"""

import smtplib
import subprocess
import os
import datetime
from zoneinfo import ZoneInfo
BEIJING = ZoneInfo("Asia/Shanghai")
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.image import MIMEImage
from email.mime.base import MIMEBase
from email import encoders

# ── 配置（敏感信息从环境变量读取）─────────────────────────────
SMTP_HOST = os.environ["SMTP_HOST"]
SMTP_PORT = int(os.environ.get("SMTP_PORT", "465"))
SENDER = os.environ["SMTP_SENDER"]
PASS = os.environ["SMTP_PASS"]
TO = os.environ["SMTP_TO"]
WIDTH = 700

URLS = [
    ("Sunset_3h", "https://www.sunsetwx.com/sunset/gfssunset_world_f2.png"),
    ("Sunrise_3h", "https://www.sunsetwx.com/sunrise/gfssunrise_world_f2.png"),
    ("Sunset_6h", "https://www.sunsetwx.com/sunset/gfssunset_world_f4.png"),
    ("Sunrise_6h", "https://www.sunsetwx.com/sunrise/gfssunrise_world_f4.png"),
]


def check_url(url, timeout=30):
    """检查 URL 可达性，返回 (status, latency_ms, error_msg)"""
    import time
    start = time.time()
    try:
        r = subprocess.run(
            ["curl", "-sI", "-o", "/dev/null", "-w", "%{http_code}",
             "--connect-timeout", str(timeout), "--max-time", str(timeout), url],
            capture_output=True, text=True, timeout=timeout + 5,
        )
        elapsed = int((time.time() - start) * 1000)
        code = r.stdout.strip()
        if code == "200":
            return "OK", elapsed, None
        elif code:
            return f"HTTP_{code}", elapsed, f"HTTP {code}"
        else:
            return "FAIL", elapsed, "No response"
    except Exception as e:
        return "ERROR", 0, str(e)


def download(label, url, ts):
    """下载原始图片，返回 (filepath, size_kb) 或 (None, 0)"""
    fp = f"/tmp/{label.lower()}_{ts}.png"
    for _ in range(3):
        r = subprocess.run(
            ["curl", "-sL", "-o", fp,
             "--connect-timeout", "30", "--max-time", "300", "--retry", "2", url],
            timeout=310,
        )
        if r.returncode == 0 and os.path.exists(fp) and os.path.getsize(fp) > 100000:
            return fp, os.path.getsize(fp) // 1024
    return None, 0


def make_card(orig_fp, label, ts):
    """生成宽度 WIDTH 的预览图，返回 (filepath, size_kb)"""
    from PIL import Image
    img = Image.open(orig_fp)
    w, h = img.size
    nh = int(h * WIDTH / w)
    resized = img.resize((WIDTH, nh), Image.LANCZOS)
    fp = f"/tmp/{label.lower()}_card_{ts}.png"
    resized.save(fp, "PNG")
    return fp, os.path.getsize(fp) // 1024


def html_card(label, cid, orig_kb, card_kb):
    """单张卡片 HTML，自动识别 Sunset/Sunrise 及 3h/6h"""
    if "Sunset" in label:
        emoji, title = "🌅", "日落 Sunset"
    else:
        emoji, title = "🌄", "日出 Sunrise"
    if "_3h" in label:
        horizon = "未来3小时"
    else:
        horizon = "未来6小时"
    return f"""<div style="background:#fff;border-radius:10px;padding:8px;margin:8px 0;box-shadow:0 1px 4px rgba(0,0,0,.06);border:1px solid #eee;">
<div style="font-weight:700;font-size:14px;margin-bottom:6px;padding:0 4px;">{emoji} {title} · {horizon}</div>
<img src="cid:{cid}" style="width:100%;height:auto;border-radius:6px;display:block;">
<div style="font-size:10px;color:#999;margin-top:4px;padding:0 4px;display:flex;justify-content:space-between;">
<span>GFS全球高分辨率</span><span>预览{card_kb}KB | 附件{orig_kb}KB</span></div></div>"""


def section_header(text):
    """分组标题"""
    return f"""<div style="background:#f0ebe3;border-radius:8px;padding:6px 12px;margin:12px 0 4px;font-weight:700;font-size:12px;color:#8b7355;text-align:center;">⏱ {text}</div>"""


def main():
    now = datetime.datetime.now(BEIJING)
    ts = now.strftime("%Y%m%d_%H%M")
    print(f"[{ts}] SunsetWx 霞光预报启动 …", flush=True)

    # ── URL 监测 ──
    url_status = []
    for label, url in URLS:
        status, latency, error = check_url(url)
        emoji = "✅" if status == "OK" else "❌"
        url_status.append(f"{emoji} {label}: {status} ({latency}ms)")
        print(f"  URL {label}: {status} ({latency}ms)", flush=True)
    url_html = "
".join(url_status)

    # ── 下载 ──
    downloaded = []
    for label, url in URLS:
        fp, kb = download(label, url, ts)
        if fp:
            downloaded.append((label, fp, kb))

    if not downloaded:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = f"⚠️ 霞光图下载失败 — {now.strftime('%m/%d %H:%M')}"
        msg["From"] = SENDER
        msg["To"] = TO
        msg.attach(MIMEText(
            f"<h2>⚠️ 下载失败</h2><p>{now}</p><pre>{url_html}</pre>",
            "html", "utf-8",
        ))
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=60) as s:
            s.login(SENDER, PASS)
            s.send_message(msg)
        raise SystemExit(1)

    # ── 生成预览卡 ──
    cards = []
    for label, fp, orig_kb in downloaded:
        cfp, ckb = make_card(fp, label, ts)
        cards.append((label, cfp, ckb, orig_kb))

    # ── 构建邮件 ──
    msg = MIMEMultipart("mixed")
    msg["Subject"] = f"🌅SunsetWx 霞光预报Git — {now.strftime('%m/%d %H:%M')}"
    msg["From"] = SENDER
    msg["To"] = TO

    related = MIMEMultipart("related")
    ch = ""
    in_section_3h = False
    in_section_6h = False
    for label, cfp, ckb, orig_kb in cards:
        if "_3h" in label and not in_section_3h:
            ch += section_header("未来 3 小时")
            in_section_3h = True
        elif "_6h" in label and not in_section_6h:
            ch += section_header("未来 6 小时")
            in_section_6h = True
        cid = f"{label.lower()}_card"
        ch += html_card(label, cid, orig_kb, ckb)

    html = f"""<!DOCTYPE html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="font-family:-apple-system,sans-serif;background:#f5f0eb;padding:10px;margin:0;">
<div style="max-width:480px;margin:0 auto;background:#fff;border-radius:12px;overflow:hidden;box-shadow:0 2px 12px rgba(0,0,0,.1);">
<div style="background:linear-gradient(135deg,#e74c3c,#f39c12,#f1c40f);color:#fff;padding:14px 16px;">
<h2 style="margin:0;font-size:17px;">🌅SunsetWx 霞光预报</h2>
<p style="margin:3px 0 0;opacity:.85;font-size:11px;">GFS全球高分辨率 · {now.strftime('%m/%d %H:%M')} UTC+8</p></div>
<div style="padding:8px 14px 14px;">{ch}
<div style="background:#f8f9fa;border-radius:8px;padding:10px 12px;margin-top:10px;border:1px solid #e9ecef;">
<div style="font-size:11px;color:#666;font-weight:600;margin-bottom:4px;">📡 URL 监测状态</div>
<div style="font-size:10px;color:#888;">{url_html}</div></div>
<p style="color:#bbb;font-size:10px;margin:10px 0 0;text-align:center;">每2小时推送 · GFS · by ZQY </p>
</div></div></body></html>"""
    related.attach(MIMEText(html, "html", "utf-8"))

    for label, cfp, ckb, orig_kb in cards:
        with open(cfp, "rb") as f:
            img_part = MIMEImage(f.read(), _subtype="png")
            img_part.add_header("Content-ID", f"<{label.lower()}_card>")
            img_part.add_header("Content-Disposition", "inline", filename=f"{label.lower()}_card.png")
            related.attach(img_part)
    msg.attach(related)

    for label, fp, kb in downloaded:
        with open(fp, "rb") as f:
            att = MIMEBase("application", "octet-stream")
            att.set_payload(f.read())
            encoders.encode_base64(att)
            att.add_header("Content-Disposition", "attachment", filename=os.path.basename(fp))
            msg.attach(att)

    print(f"[{ts}] 发送中 …", flush=True)
    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=120) as s:
        s.login(SENDER, PASS)
        s.send_message(msg)
    print(f"[{ts}] 完成 → {TO}", flush=True)


if __name__ == "__main__":
    main()
