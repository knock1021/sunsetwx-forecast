"""Collect date-specific Guilin sky quality for the report footer."""

import datetime
import json
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

from playwright.sync_api import TimeoutError as PlaywrightTimeout

from sunrisesunset_forecast import parse_sunrisesunset

SKYCANDY_URL = "https://skycandy.app/?at=25.28,110.30&place=Guilin"
SUNRISESUNSET_URL = "https://sunrisesunset.io/cn/guangxi-zhuang/guilin/"
SKYCANDY_CACHE = Path(__file__).resolve().parent / "forecast-cache" / "skycandy.json"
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
        return parse_sunrisesunset(response.text(), today)
    finally:
        page.close()


def load_skycandy_snapshot(path, today):
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        print(f"  SkyCandy cache unavailable: {error}", flush=True)
        return {}
    if not isinstance(raw, dict):
        return {}

    snapshot = {}
    for day in (today, today + datetime.timedelta(days=1)):
        values = raw.get(day.isoformat())
        if isinstance(values, dict):
            snapshot[day.isoformat()] = {
                event: values[event] for event in EVENTS if valid_score(values.get(event))
            }
    return snapshot


def save_skycandy_snapshot(path, snapshot):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as pending:
            temporary_path = Path(pending.name)
            json.dump(snapshot, pending, sort_keys=True)
        temporary_path.replace(path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def collect_extra_forecasts(browser, today, cache_path=SKYCANDY_CACHE):
    day = today.isoformat()
    tomorrow = (today + datetime.timedelta(days=1)).isoformat()
    snapshot = load_skycandy_snapshot(cache_path, today)
    try:
        current = fetch_skycandy(browser)
    except Exception as error:
        print(f"  SkyCandy unavailable: {error}", flush=True)
        current = {}
    for event_day, readings in current.items():
        if event_day in (day, tomorrow):
            snapshot.setdefault(event_day, {}).update(readings)
    if current:
        try:
            save_skycandy_snapshot(cache_path, snapshot)
        except OSError as error:
            print(f"  SkyCandy cache could not be saved: {error}", flush=True)
    print(f"  SkyCandy upcoming events: {current}", flush=True)

    other_scores = {}
    try:
        other_scores = fetch_sunrisesunset(browser, today)
    except Exception as error:
        print(f"  SunriseSunset.io unavailable: {error}", flush=True)

    skycandy = snapshot.get(day, {})
    return {
        "skycandy": {event: skycandy.get(event) for event in EVENTS},
        "skycandy_saved": [event for event in skycandy if event not in current.get(day, {})],
        "sunrisesunset": {event: other_scores.get(event) for event in EVENTS},
    }
