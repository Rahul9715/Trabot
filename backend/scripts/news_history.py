"""Turn GDELT's daily news files into one row of news measures a day, for scripts/session_replay.py.

    cd backend
    python -m scripts.news_history news.json 2013-04-01 2026-12-28

GDELT lists the world's news events with the date it first saw each article, the article's address and its tone.
A day's file is published the next morning (about 07:00 UTC) and starts in April 2013, so a replay that reads only
the files published before each decision sees no later news. Only the day's numbers are kept.
"""
from __future__ import annotations

import io
import json
import re
import sys
import time
import urllib.error
import urllib.request
import zipfile
from datetime import date, timedelta
from multiprocessing import Pool

URL = "https://storage.googleapis.com/data.gdeltproject.org/events/{:%Y%m%d}.export.CSV.zip"  # GDELT's own bucket
QUAD, TONE, PLACE, ADDRESS = 29, 34, 51, 57  # columns
TOPICS = {
    "business": r"market|stock|share|econom|business|financ|bank|invest|trade|earnings|profit",
    "oil": r"\boil\b|crude|opec|petrol",
    "rates": r"interest rate|rate (?:cut|hike)|inflation|central bank|\bfed\b|\brbi\b",
    "tariffs": r"tariff|sanction|trade war",
    "fear": r"crash|crisis|plunge|slump|recession|sell ?off|tumble",
}
PATTERNS = {k: re.compile(v) for k, v in TOPICS.items()}
PLACES = {"IN": "IN", "US": "US"}


def measure(lines) -> dict | None:
    """Tone, conflict and topics of a day's articles. Each article counts once, with its first event."""
    seen: set[str] = set()
    n = {k: [0, 0.0, 0] for k in ("WORLD", *PLACES)}    # articles, tone, about conflict
    topics = {k: 0 for k in TOPICS}
    tone = {k: [0, 0.0] for k in ("WORLD", *PLACES)}    # business articles
    for line in lines:
        x = line.rstrip("\n").split("\t")
        if len(x) < 58 or x[ADDRESS] in seen:
            continue
        seen.add(x[ADDRESS])
        try:
            t = float(x[TONE])
        except ValueError:
            continue
        words = re.sub(r"[^a-z]+", " ", x[ADDRESS].split("//")[-1].partition("/")[2].lower())
        about = [k for k, p in PATTERNS.items() if p.search(words)]
        for k in about:
            topics[k] += 1
        for where in ("WORLD", *(k for k, v in PLACES.items() if x[PLACE] == v)):
            row = n[where]
            row[0] += 1
            row[1] += t
            row[2] += x[QUAD] == "4"
            if "business" in about:
                tone[where][0] += 1
                tone[where][1] += t
    if n["WORLD"][0] < 1000:
        return None  # a broken or missing day
    out = {"articles": n["WORLD"][0], **{k: v / n["WORLD"][0] for k, v in topics.items()}}
    for where, (count, total, conflict) in n.items():
        out[f"tone_{where}"] = total / max(count, 1)
        out[f"conflict_{where}"] = conflict / max(count, 1)
        out[f"business_tone_{where}"] = tone[where][1] / max(tone[where][0], 1)
    return {k: round(v, 5) for k, v in out.items()}


def fetch(day: date) -> tuple[str, dict | None]:
    for attempt in range(4):
        try:
            with urllib.request.urlopen(URL.format(day), timeout=120) as r:
                packed = zipfile.ZipFile(io.BytesIO(r.read()))
            with packed.open(packed.namelist()[0]) as f:
                return day.isoformat(), measure(io.TextIOWrapper(f, "utf-8", "replace"))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return day.isoformat(), None
        except (OSError, zipfile.BadZipFile):
            pass
        time.sleep(2 ** attempt)
    raise SystemExit(f"Could not read the news for {day}")


def main() -> None:
    path, first, last = sys.argv[1], *(date.fromisoformat(x) for x in sys.argv[2:4])
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    with Pool() as pool:
        rows = dict(pool.imap_unordered(fetch, days))
    json.dump({k: v for k, v in sorted(rows.items()) if v}, open(path, "w"))
    print(f"{sum(v is not None for v in rows.values())} of {len(days)} days")


if __name__ == "__main__":
    main()
