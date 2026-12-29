"""Collect date-specific Guilin sky quality for the report footer, live on each run."""

import datetime
import re
from zoneinfo import ZoneInfo

import requests
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from sunrisesunset_forecast import parse_sunrisesunset

SKYCANDY_URL = "https://skycandy.app/?at=25.28,110.30&place=Guilin"
SUNRISESUNSET_URL = "https://sunrisesunset.io/cn/guangxi-zhuang/guilin/"
SUNSET_SCORE_API = "https://api.sunset-score.com/v1/api/forecast"
SUNSET_SCORE_PARAMS = {"latitude": 25.3, "longitude": 110.3, "days": 3}
BEIJING = ZoneInfo("Asia/Shanghai")
EVENTS = ("sunrise", "sunset")


def valid_score(value):
    return type(value) is int and 0 <= value <= 100


def fetch_skycandy(browser):
    """Read the upcoming events together with their actual local dates."""
    context = browser.new_context(timezone_id="Asia/Shanghai", locale="en-US")
    try:
        page = context.new_page()
        local_day = datetime.datetime.now(BEIJING).date()
        response = page.goto(SKYCANDY_URL, wait_until="domcontentloaded", timeout=20000)
        if response is None or not response.ok:
            status = response.status if response else "no response"
            raise RuntimeError(f"HTTP {status}")

        cards = ".sky-pick .pick-event[data-event]"
        try:
            page.wait_for_function(
                """selector => {
                    const cards = [...document.querySelectorAll(selector)];
                    return cards.length === 2 && cards.every(card => {
                        const score = card.querySelector('.pick-score')?.textContent.trim();
                        const time = card.querySelector('.pick-time')?.textContent.trim();
                        return /^(100|[0-9]{1,2})$/.test(score) && time;
                    });
                }""",
                arg=cards,
                timeout=15000,
            )
        except PlaywrightTimeout:
            pass  # Keep a usable score if only one card finished loading.

        place = page.locator(".sky-pick .pick-place").text_content(timeout=3000) or ""
        if place.strip().casefold() != "guilin":
            raise ValueError(f"unexpected forecast location {place!r}")
        raw_cards = page.locator(cards).evaluate_all(
            """cards => cards.map(card => [
                card.dataset.event,
                card.querySelector('.pick-score')?.textContent.trim() ?? '',
                card.querySelector('.pick-time')?.textContent.trim() ?? '',
            ])"""
        )
        if datetime.datetime.now(BEIJING).date() != local_day:
            raise RuntimeError("local date changed while SkyCandy was loading")

        readings = {}
        for event, raw, when in raw_cards:
            relative_day = when.partition(",")[0].strip().lower()
            if event not in EVENTS or not re.fullmatch(r"100|[0-9]{1,2}", raw):
                continue
            if relative_day not in {"today", "tonight", "tomorrow"}:
                continue
            day = local_day + datetime.timedelta(days=relative_day == "tomorrow")
            readings.setdefault(day.isoformat(), {})[event] = int(raw)
        return readings
    finally:
        context.close()


def fetch_sunrisesunset(browser, today):
    page = browser.new_page(timezone_id="Asia/Shanghai", locale="en-US")
    try:
        response = page.goto(SUNRISESUNSET_URL, wait_until="domcontentloaded", timeout=20000)
        if response is None or not response.ok:
            status = response.status if response else "no response"
            raise RuntimeError(f"HTTP {status}")
        return parse_sunrisesunset(response.text(), today, days=3)
    finally:
        page.close()


def fetch_sunset_score():
    """现场读取 sunset-score.com 的桂林逐日朝霞/晚霞评分，不读写任何缓存。"""
    resp = requests.get(SUNSET_SCORE_API, params=SUNSET_SCORE_PARAMS, timeout=15)
    resp.raise_for_status()
    readings = {}
    for item in resp.json().get("results", []):
        event = str(item.get("type", "")).lower()
        value = item.get("score")
        when = item.get("timeUTC")
        if event not in EVENTS or not isinstance(when, str) or not valid_score(value):
            continue
        try:
            local = datetime.datetime.fromisoformat(
                when.replace("Z", "+00:00")
            ).astimezone(BEIJING)
        except ValueError:
            continue
        readings.setdefault(local.date().isoformat(), {})[event] = value
    return readings


def collect_extra_forecasts(browser, today):
    """每次运行只取现场实时读到的当天及未来两天评分，不读写任何缓存。"""
    target_days = [(today + datetime.timedelta(days=offset)).isoformat() for offset in range(3)]
    try:
        current = fetch_skycandy(browser)
    except Exception as error:
        print(f"  SkyCandy unavailable: {error}", flush=True)
        current = {}
    print(f"  SkyCandy upcoming events: {current}", flush=True)

    other_scores = {}
    try:
        other_scores = fetch_sunrisesunset(browser, today)
    except Exception as error:
        print(f"  SunriseSunset.io unavailable: {error}", flush=True)
    print(f"  SunriseSunset.io: {other_scores}", flush=True)

    sunset_score = {}
    try:
        sunset_score = fetch_sunset_score()
    except Exception as error:
        print(f"  Sunset-score unavailable: {error}", flush=True)
    print(f"  Sunset-score: {sunset_score}", flush=True)

    return {
        key: {
            day: {event: source.get(day, {}).get(event) for event in EVENTS}
            for day in target_days
        }
        for key, source in (
            ("skycandy", current),
            ("sunrisesunset", other_scores),
            ("sunsetscore", sunset_score),
        )
    }
