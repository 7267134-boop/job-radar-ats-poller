#!/usr/bin/env python3
"""
Job Radar v16.1 — Shabbat & Yom Tov Guard (Lod / Central Israel, Fail-Closed)
-----------------------------------------------------------------------------
CRITICAL FIX over recommended v16.1 workflow:
  The original Hebcal URL omitted `&maj=on&i=on`, which caused Hebcal to omit
  ALL midweek Yom Tov candle-lighting & havdalah events (Rosh Hashanah, Yom
  Kippur, Pesach Days 1 & 7, Shavuot, Sukkot / Shemini Atzeret)!

This guard uses:
  - GeonameID 294421 (Lod / Central Israel)
  - `&c=on&maj=on&i=on&M=on&b=18` (Israel 1-day Yom Tov schedule, 2-day RH)
  - Sorted `candles` -> `havdalah` state machine with 74h boundary fallback
    (covers 2-day Yom Tov and 3-day Yom Tov + Shabbat sequences)
  - ±60-minute safety buffer (full hour before candle lighting & after havdalah)
  - Strict Fail-Closed (returns True / FREEZE) on ANY error on ALL days Sun-Sat
"""

from __future__ import annotations

import datetime
import os
import sys
from typing import Any
from zoneinfo import ZoneInfo

import requests

IL_TZ = ZoneInfo("Asia/Jerusalem")
LOD_GEONAME_ID = 294421
DEFAULT_BUFFER_MINUTES = 60


def build_hebcal_url(now_il: datetime.datetime) -> str:
    start_d = (now_il - datetime.timedelta(days=3)).date().isoformat()
    end_d = (now_il + datetime.timedelta(days=3)).date().isoformat()
    return (
        "https://www.hebcal.com/hebcal"
        f"?v=1&cfg=json&c=on&maj=on&i=on&geo=geoname&geonameid={LOD_GEONAME_ID}"
        f"&M=on&b=18&start={start_d}&end={end_d}"
    )


def evaluate_sacred_windows(
    items: list[dict[str, Any]],
    now_il: datetime.datetime,
    buffer_minutes: int = DEFAULT_BUFFER_MINUTES,
) -> tuple[bool, list[tuple[datetime.datetime, datetime.datetime]]]:
    """
    Evaluate whether `now_il` falls inside any Shabbat / Yom Tov sacred window.
    Returns (in_sacred_time, windows).
    """
    if now_il.tzinfo is None:
        now_il = now_il.replace(tzinfo=IL_TZ)

    events: list[tuple[datetime.datetime, str, str]] = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        cat = it.get("category")
        dt_str = it.get("date")
        if cat in ("candles", "havdalah") and isinstance(dt_str, str) and dt_str:
            try:
                parsed = datetime.datetime.fromisoformat(dt_str)
            except ValueError:
                continue
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=IL_TZ)
            events.append((parsed, cat, str(it.get("title", ""))))

    events.sort(key=lambda x: x[0])

    windows: list[tuple[datetime.datetime, datetime.datetime]] = []
    active_start: datetime.datetime | None = None
    for event_dt, cat, _title in events:
        if cat == "candles":
            if active_start is None:
                active_start = event_dt
        elif cat == "havdalah":
            if active_start is None:
                # Havdalah without prior candles in lookback window:
                # conservatively assume 74h window (covers 3-day Chag + Shabbat).
                active_start = event_dt - datetime.timedelta(hours=74)
            windows.append((active_start, event_dt))
            active_start = None

    if active_start is not None:
        # Candles started before end of lookahead window without havdalah yet.
        windows.append((active_start, active_start + datetime.timedelta(hours=74)))

    buf = datetime.timedelta(minutes=buffer_minutes)
    for w_start, w_end in windows:
        if (w_start - buf) <= now_il <= (w_end + buf):
            return True, windows

    return False, windows


def is_sacred_time_now(now_il: datetime.datetime | None = None) -> tuple[bool, str]:
    """Query Hebcal live for Lod / Central Israel. Strictly Fail-Closed on any error."""
    if now_il is None:
        now_il = datetime.datetime.now(IL_TZ)
    elif now_il.tzinfo is None:
        now_il = now_il.replace(tzinfo=IL_TZ)

    url = build_hebcal_url(now_il)
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": "JobRadar-v16.1-ShabbatGuard/1.1"},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        items = data.get("items") or []
        if not isinstance(items, list) or not items:
            return True, "Fail-closed: empty Hebcal items list"
        in_sacred, windows = evaluate_sacred_windows(items, now_il)
        if in_sacred:
            return True, f"FREEZE ACTIVE ({len(windows)} windows checked)"
        return False, f"Clear ({len(windows)} windows checked)"
    except Exception as exc:
        return True, f"Fail-closed: Hebcal error ({exc})"


def _write_github_output(val: str) -> None:
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as fh:
            fh.write(f"is_shabbat={val}\n")


def main() -> int:
    now_il = datetime.datetime.now(IL_TZ)
    print(f"[SHABBAT_GUARD] Now IL: {now_il.isoformat()} (weekday={now_il.weekday()})")
    in_sacred, reason = is_sacred_time_now(now_il)
    print(f"[SHABBAT_GUARD] {reason}")
    _write_github_output("true" if in_sacred else "false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
