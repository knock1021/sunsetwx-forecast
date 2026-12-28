"""Read today's sunrise and sunset quality scores from SunriseSunset.io."""

import re
from datetime import date
from html.parser import HTMLParser


_FORECAST_HEADING = "sunrise and sunset forecast"
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_SCORE_CELL = re.compile(
    r"\d{1,2}:\d{2}\s*(?:am|pm)\s+[a-z]+(?:\s+[a-z]+)*\s+([0-9]{1,3})%?",
    re.IGNORECASE,
)


def _normalized_text(parts: list[str]) -> str:
    return " ".join(" ".join(parts).split())


class _ForecastHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.today: str | None = None
        self.rows: list[list[str]] = []
        self._section = ""
        self._heading: list[str] | None = None
        self._in_table = False
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag in _HEADINGS:
            self._section = ""
            self._heading = []
        elif tag == "time" and self._section == "today":
            self.today = dict(attrs).get("datetime")
            self._section = ""
        elif tag == "table" and self._section == _FORECAST_HEADING:
            self._in_table = True
        elif tag == "tr" and self._in_table:
            self._row = []
        elif tag in {"th", "td"} and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag in _HEADINGS and self._heading is not None:
            self._section = _normalized_text(self._heading).casefold()
            self._heading = None
        elif tag == "header" and self._section == "today":
            self._section = ""
        elif tag in {"th", "td"} and self._cell is not None:
            self._row.append(_normalized_text(self._cell))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None
        elif tag == "table" and self._in_table:
            self._in_table = False
            self._section = ""

    def handle_data(self, data):
        if self._heading is not None:
            self._heading.append(data)
        if self._cell is not None:
            self._cell.append(data)


def _forecast_score(cell: str) -> int | None:
    match = _SCORE_CELL.fullmatch(cell)
    if match is None:
        return None
    score = int(match[1])
    return score if score <= 100 else None


def parse_sunrisesunset(html: str, day: date) -> dict[str, int | None]:
    """Return the forecast for the requested local day, with None for missing scores."""
    page = _ForecastHTML()
    page.feed(html)
    page.close()

    scores = {"sunrise": None, "sunset": None}
    if page.today != day.isoformat() or not page.rows:
        return scores
    if [cell.casefold() for cell in page.rows[0]] != ["day", "sunrise", "sunset"]:
        return scores

    today_label = f"today {_MONTHS[day.month - 1]} {day.day}"
    for row in page.rows[1:]:
        if len(row) == 3 and row[0].casefold() == today_label:
            return {"sunrise": _forecast_score(row[1]), "sunset": _forecast_score(row[2])}
    return scores
