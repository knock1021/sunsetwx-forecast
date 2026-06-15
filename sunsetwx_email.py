#!/usr/bin/env python3
"""
SunsetWx 霞光预报 — GFS 全球高分辨率
拉取日落/日出预报图（f2=3h, f3=6h），处理后通过 QQ 邮箱 SMTP 发送。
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

SMTP_HOST = os.environ["SMTP_HOST"]
SMTP_PORT = int(os.environ.get("SMTP_PORT", "465"))
SENDER = os.environ["SMTP_SENDER"]
PASS = os.environ["SMTP_PASS"]
TO = os.environ["SMTP_TO"]
WIDTH = 700

URLS = [
    ("Sunset_3h",  "https://www.sunsetwx.com/sunset/gfssunset_world_f2.png"),
    ("Sunset_6h",  "https://www.sunsetwx.com/sunset/gfssunset_world_f3.png"),
    ("Sunrise_3h", "https://www.sunsetwx.com/sunrise/gfssunrise_world_f2.png"),
    ("Sunrise_6h", "https://www.sunsetwx.com/sunrise/gfssunrise_world_f3.png"),
]

NL = chr(10)


def check_url(url, timeout=30):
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
            return "HTTP_" + code, elapsed, "HTTP " + code
        else:
            return "FAIL", elapsed, "No response"
    except Exception as e:
        return "ERROR", 0, str(e)


def download(label, url, ts):
    fp = "/tmp/" + label.lower() + "_" + ts + ".png"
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
    from PIL import Image
    img = Image.open(orig_fp)
    w, h = img.size
    nh = int(h * WIDTH / w)
    resized = img.resize((WIDTH, nh), Image.LANCZOS)
    fp = "/tmp/" + label.lower() + "_card_" + ts + ".png"
    resized.save(fp, "PNG")
    return fp, os.path.getsize(fp) // 1024


def card_html(label, cid, orig_kb, card_kb):
    is_sunset = "Sunset" in label
    hours = "3h" if "_3h" in label else "6h"
    emoji = "\U0001f305" if is_sunset else "\U0001f304"
    if is_sunset:
        title = "\u65e5\u843d Sunset\uff08\u672a\u6765" + hours + "\uff09"
    else:
        title = "\u65e5\u51fa Sunrise\uff08\u672a\u6765" + hours + "\uff09"
    lines = [
        '<div style="width:100%;box-sizing:border-box;background:#fff;',
        "border-radius:10px;padding:8px;margin:8px 0;",
        "box-shadow:0 1px 4px rgba(0,0,0,.06);border:1px solid #eee;",
        '">',
        '<div style="font-weight:700;font-size:14px;margin-bottom:6px;padding:0 4px;">',
        emoji, " ", title, "</div>",
        '<img src="cid:', cid,
        '" style="width:100%;height:auto;border-radius:6px;display:block;">',
        '<div style="font-size:10px;color:#999;margin-top:4px;padding:0 4px;',
        "display:flex;justify-content:space-between;",
        '">',
        "<span>GFS\u5168\u7403\u9ad8\u5206\u8fa8\u7387</span>",
        "<span>\u9884\u89c8", str(card_kb), "KB | \u9644\u4ef6", str(orig_kb), "KB</span>",
        "</div></div>",
    ]
    return "".join(lines)


def status_row(item):
    return (
        '<div style="width:100%;box-sizing:border-box;font-size:10px;color:#888;line-height:1.6;">'
        + item
        + "</div>"
    )


def main():
    now = datetime.datetime.now(BEIJING)
    ts = now.strftime("%Y%m%d_%H%M")
    print("[" + ts + "] SunsetWx start ...", flush=True)

    url_status = []
    for label, url in URLS:
        status, latency, error = check_url(url)
        emoji = "\u2705" if status == "OK" else "\u274c"
        item = emoji + " " + label + ": " + status + " (" + str(latency) + "ms)"
        url_status.append(item)
        print("  URL " + label + ": " + status + " (" + str(latency) + "ms)", flush=True)

    url_rows = "".join(status_row(s) for s in url_status)
    url_pre = NL.join(url_status)

    downloaded = []
    for label, url in URLS:
        fp, kb = download(label, url, ts)
        if fp:
            downloaded.append((label, fp, kb))

    if not downloaded:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = (
            "\u26a0\ufe0f \u971e\u5149\u56fe\u4e0b\u8f7d\u5931\u8d25 \u2014 "
            + now.strftime("%m/%d %H:%M")
        )
        msg["From"] = SENDER
        msg["To"] = TO
        body = (
            "<h2>\u26a0\ufe0f \u4e0b\u8f7d\u5931\u8d25</h2>"
            + "<p>" + str(now) + "</p>"
            + "<pre>" + url_pre + "</pre>"
        )
        msg.attach(MIMEText(body, "html", "utf-8"))
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=60) as s:
            s.login(SENDER, PASS)
            s.send_message(msg)
        raise SystemExit(1)

    cards = []
    for label, fp, orig_kb in downloaded:
        cfp, ckb = make_card(fp, label, ts)
        cards.append((label, cfp, ckb, orig_kb))

    msg = MIMEMultipart("mixed")
    msg["Subject"] = (
        "\U0001f305SunsetWx \u971e\u5149\u9884\u62a5Git \u2014 "
        + now.strftime("%m/%d %H:%M")
    )
    msg["From"] = SENDER
    msg["To"] = TO

    related = MIMEMultipart("related")
    ch = ""
    for label, cfp, ckb, orig_kb in cards:
        cid = label.lower() + "_card"
        ch += card_html(label, cid, orig_kb, ckb)

    time_str = now.strftime("%m/%d %H:%M")
    html = "".join([
        '<!DOCTYPE html><html><head>',
        '<meta name="viewport" content="width=device-width,initial-scale=1"></head>',
        '<body style="font-family:-apple-system,sans-serif;background:#f5f0eb;padding:10px;margin:0;">',
        '<div style="max-width:480px;margin:0 auto;background:#fff;border-radius:12px;overflow:hidden;',
        'box-shadow:0 2px 12px rgba(0,0,0,.1);">',
        '<div style="background:linear-gradient(135deg,#e74c3c,#f39c12,#f1c40f);color:#fff;padding:14px 16px;">',
        '<h2 style="margin:0;font-size:17px;">\U0001f305SunsetWx \u971e\u5149\u9884\u62a5</h2>',
        '<p style="margin:3px 0 0;opacity:.85;font-size:11px;">GFS\u5168\u7403\u9ad8\u5206\u8fa8\u7387 \u00b7 ',
        time_str, " UTC+8</p></div>",
        '<div style="padding:8px 14px 14px;">', ch,
        '<div style="width:100%;box-sizing:border-box;background:#f8f9fa;border-radius:8px;padding:10px 12px;margin-top:10px;border:1px solid #e9ecef;">',
        '<div style="font-size:11px;color:#666;font-weight:600;margin-bottom:4px;">\U0001f4e1 URL \u76d1\u6d4b\u72b6\u6001</div>',
        url_rows, "</div>",
        '<p style="color:#bbb;font-size:10px;margin:10px 0 0;text-align:center;">\u6bcf2\u5c0f\u65f6\u63a8\u9001 \u00b7 GFS \u00b7 by ZQY </p>',
        "</div></div></body></html>",
    ])
    related.attach(MIMEText(html, "html", "utf-8"))

    for label, cfp, ckb, orig_kb in cards:
        with open(cfp, "rb") as f:
            img_part = MIMEImage(f.read(), _subtype="png")
            img_part.add_header("Content-ID", "<" + label.lower() + "_card>")
            img_part.add_header(
                "Content-Disposition", "inline",
                filename=label.lower() + "_card.png",
            )
            related.attach(img_part)
    msg.attach(related)

    for label, fp, kb in downloaded:
        with open(fp, "rb") as f:
            att = MIMEBase("application", "octet-stream")
            att.set_payload(f.read())
            encoders.encode_base64(att)
            att.add_header(
                "Content-Disposition", "attachment",
                filename=os.path.basename(fp),
            )
            msg.attach(att)

    print("[" + ts + "] sending ...", flush=True)
    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=120) as s:
        s.login(SENDER, PASS)
        s.send_message(msg)
    print("[" + ts + "] done -> " + TO, flush=True)


if __name__ == "__main__":
    main()
