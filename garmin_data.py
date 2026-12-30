"""Access to Garmin and data shaping. Nothing about MCP here.

Garmin's official client handles authentication and URLs. This module adds a rate limit,
splitting of long periods, removal of private fields, and compact tables.
"""

from __future__ import annotations

import io
import os
import re
import threading
import zipfile
from collections import Counter, deque
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from statistics import fmean
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

import fitdecode
import requests
from garmin_personal_api import (
    GarminPersonalApiClient,
    GarminPersonalApiError,
    HttpError,
    PersonalApiAuthenticator,
    resolve_api_key,
)

KEY_PAGE = "https://connect.garmin.com/app/settings/personalApiToken"
CALLS_PER_MINUTE = 90  # Garmin answers 429 at about 100 requests in a short time (seen by the community)
PAGE = 100  # above about 190 activities per page, Garmin answers 500 (same source)
CHUNK_DAYS = 31
MAX_DAYS = 400
MAX_FIT_BYTES = 50_000_000  # unzipped; a run of one hour is about 0.2 MB


class GarminError(Exception):
    """An expected error, with a message that both Claude and a person can read."""


# --------------------------------------------------------------------------- network access


class Garmin:
    """One call = a valid token, a slot in the rate limit, a clear error."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sent: deque[float] = deque()
        self._session = requests.Session()

    def call(self, request: Callable[[GarminPersonalApiClient], Any]) -> Any:
        with self._lock:
            check_base_url()
            try:
                try:
                    return self._once(request, force=False)
                except HttpError as e:
                    if e.status_code != 401 or e.method != "GET":
                        raise
                    return self._once(request, force=True)  # token revoked before it expired
            except HttpError as e:
                raise GarminHttpError(e) from None
            except requests.RequestException as e:
                raise GarminError(
                    f"Garmin can't be reached ({type(e).__name__}). Check the connection and try again."
                ) from None
            except (GarminPersonalApiError, OSError) as e:
                raise GarminError(f"Problem with the key or token: {e}") from None

    def _once(self, request: Callable[[GarminPersonalApiClient], Any], *, force: bool) -> Any:
        key = api_key()
        now = monotonic()
        while self._sent and now - self._sent[0] >= 60:
            self._sent.popleft()
        if len(self._sent) >= CALLS_PER_MINUTE:
            raise GarminError("Too many calls to Garmin in one minute. Wait a minute, then try again.")
        self._sent.append(now)
        token = PersonalApiAuthenticator(session=self._session).obtain_token(
            key, force_refresh=force
        )
        return request(GarminPersonalApiClient(token.access_token, session=self._session))

    def ranged(
        self,
        request: Callable[[GarminPersonalApiClient, date, date], Any],
        start: date,
        end: date,
        chunk: int = CHUNK_DAYS,
    ) -> list[Any]:
        """One answer per chunk. If Garmin refuses a chunk (400), it is split in two."""
        answers: list[Any] = []
        for a, b in chunks(start, end, chunk):
            try:
                answers.append(self.call(lambda c, a=a, b=b: request(c, a, b)))
            except GarminHttpError as e:
                days = (b - a).days + 1
                if e.status != 400 or days == 1:
                    raise
                answers += self.ranged(request, a, b, days // 2)
        return answers


class GarminHttpError(GarminError):
    def __init__(self, e: HttpError) -> None:
        self.status = e.status_code
        path = urlsplit(e.url).path
        if e.method == "POST" and e.status_code in (400, 401, 403):
            text = (
                f"Garmin refused the API key (HTTP {e.status_code}): wrong, expired or deleted. "
                f"Create a key at {KEY_PAGE}, then run `garmin-mcp setup`."
            )
        elif e.status_code == 429:
            text = "Garmin is rate limiting (HTTP 429). Wait a few minutes, then try again."
        elif e.status_code == 404:
            text = f"Garmin has nothing at this path (HTTP 404): {path}"
        else:
            text = f"Garmin answered HTTP {e.status_code} for {path}"
        super().__init__(text)


def api_key() -> str:
    """Read again on each call: a renewed key works at once, without restarting Claude."""
    try:
        return resolve_api_key()
    except (GarminPersonalApiError, OSError):
        raise GarminError("No readable Garmin API key. Run `garmin-mcp setup` in a terminal.") from None


def check_base_url() -> None:
    """The key must never travel unencrypted: https, except to this machine (tests)."""
    url = os.environ.get("GARMIN_PERSONAL_API_BASE_URL")
    if url is None:
        return
    parts = urlsplit(url)
    if parts.scheme != "https" and parts.hostname not in ("127.0.0.1", "localhost"):
        raise GarminError("GARMIN_PERSONAL_API_BASE_URL must start with https://")


# --------------------------------------------------------------------------- dates


def period(start: date | None, end: date | None, default_days: int, max_days: int = MAX_DAYS) -> tuple[date, date]:
    end = end or date.today()
    start = start or end - timedelta(days=default_days - 1)
    if start > end:
        raise GarminError("The start date is after the end date.")
    if (end - start).days + 1 > max_days:
        raise GarminError(f"Period too long: {max_days} days at most per call. Split it.")
    return start, end


def chunks(start: date, end: date, size: int) -> Iterator[tuple[date, date]]:
    while start <= end:
        stop = min(end, start + timedelta(days=size - 1))
        yield start, stop
        start = stop + timedelta(days=1)


def bucket(day: str, group: str) -> str:
    """The Monday of the week, or the month, of an ISO date."""
    d = date.fromisoformat(day[:10])
    return day[:7] if group == "month" else (d - timedelta(days=d.weekday())).isoformat()


# --------------------------------------------------------------------------- helpers

_PRIVATE = re.compile(
    r"^(userProfile(Pk|Id)|userId|profileId|owner\w*|userInfoDto|displayName|deviceId|unitId"
    r"|serialNumber|userDailySummaryId|uuid|activityUUID|samplePk|garminGUID|userName|fullName"
    r"|firstName|lastName|email(Address)?|phoneNumber|birthDate|profileIma?ge?\w*"
    r"|\w*(latitude|longitude)|\w*polyline\w*)$",
    re.IGNORECASE,
)


def clean(value: Any) -> Any:
    """Removes identity, device ids, GPS and empty values, at any depth."""
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items() if v is not None and not _PRIVATE.match(k)}
    if isinstance(value, list):
        return [clean(v) for v in value]
    return value


def dig(value: Any, *keys: str) -> Any:
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def number(value: Any) -> float | None:
    return value if isinstance(value, int | float) and not isinstance(value, bool) else None


def scaled(value: Any, by: float = 1, digits: int = 1) -> float | None:
    n = number(value)
    if n is None:
        return None
    n = round(n / by, digits)
    return int(n) if digits == 0 else n


def compact(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if v is not None}


def hms(seconds: float) -> str:
    s = round(seconds)
    return f"{s // 3600}:{s % 3600 // 60:02}:{s % 60:02}"


def pace(meters: Any, seconds: Any) -> str | None:
    if not number(meters) or not number(seconds):
        return None
    s = round(seconds / (meters / 1000))
    return f"{s // 60}:{s % 60:02}/km"


def rows_in(answer: Any, *names: str) -> list[dict[str, Any]]:
    """The list of objects in an answer, whether bare or under one of the given names."""
    if isinstance(answer, dict):
        answer = next((answer[n] for n in names if isinstance(answer.get(n), list)), [])
    return [r for r in answer if isinstance(r, dict)] if isinstance(answer, list) else []


# --------------------------------------------------------------------------- activities


def activity_row(a: dict[str, Any]) -> dict[str, Any]:
    kind = dig(a, "activityType", "typeKey")
    zones = [number(a.get(f"hrTimeInZone_{n}")) for n in range(1, 6)]
    seconds = number(a.get("duration"))
    on_foot = isinstance(kind, str) and any(w in kind for w in ("running", "walking", "hiking"))
    return compact(
        {
            "id": a.get("activityId"),
            "date": a.get("startTimeLocal"),
            "name": a.get("activityName"),
            "type": kind,
            "race": True if dig(a, "eventType", "typeKey") == "race" else None,
            "km": scaled(a.get("distance"), 1000, 2) or None,
            "duration": hms(seconds) if seconds else None,
            "pace": pace(a.get("distance"), seconds) if on_foot else None,
            "gap": pace(a.get("avgGradeAdjustedSpeed"), 1) if on_foot else None,
            "avg_hr": scaled(a.get("averageHR"), digits=0),
            "max_hr": scaled(a.get("maxHR"), digits=0),
            "cadence": scaled(a.get("averageRunningCadenceInStepsPerMinute"), digits=0),
            "ascent_m": scaled(a.get("elevationGain"), digits=0),
            "power_w": scaled(a.get("avgPower"), digits=0),
            "training_load": scaled(a.get("activityTrainingLoad"), digits=0),
            "aerobic_te": scaled(a.get("aerobicTrainingEffect")),
            "anaerobic_te": scaled(a.get("anaerobicTrainingEffect")),
            "vo2max": scaled(a.get("vO2MaxValue")),
            "hr_zones_min": [round((z or 0) / 60, 1) for z in zones] if any(zones) else None,
            "calories": scaled(a.get("calories"), digits=0),
        }
    )


def activities(
    garmin: Garmin, start: date | None, end: date | None, kind: str | None, most: int
) -> tuple[list[dict[str, Any]], bool]:
    """Raw activities, newest first, and whether more remain."""
    found: dict[Any, dict[str, Any]] = {}  # by id: a sync while paging shifts the pages
    field, offset = "activity_type", 0
    while True:
        size = min(PAGE, most + 1 - offset)
        filters = {field: kind} if kind else {}

        def ask(c: GarminPersonalApiClient) -> Any:
            return c.search_activities(
                start=offset, limit=size, start_date=start, end_date=end, **filters
            )

        try:
            answer = garmin.call(ask)
        except GarminHttpError as e:
            # Garmin separates the parent type (running) from the subtype (trail_running)
            if e.status != 400 or not kind or field == "activity_sub_type":
                raise
            field = "activity_sub_type"
            continue
        page = rows_in(answer, "activityList", "activities", "items", "data")
        for a in page:
            found.setdefault(a.get("activityId"), a)
        offset += len(page)
        if len(page) < size or offset > most:
            everything = list(found.values())
            return everything[:most], len(everything) > most


def volume(rows: list[dict[str, Any]], start: date, end: date, group: str) -> list[dict[str, Any]]:
    """Totals per week or month. Periods without a session stay, at zero, so a break is visible."""
    by: dict[str, list[dict[str, Any]]] = {}
    day = start
    while day <= end:
        by.setdefault(bucket(day.isoformat(), group), [])
        day += timedelta(days=1)
    for a in rows:
        by.setdefault(bucket(str(a["startTimeLocal"]), group), []).append(a)

    def total(acts: list[dict[str, Any]], key: str) -> float:
        return sum(number(a.get(key)) or 0 for a in acts)

    out = []
    for name, acts in sorted(by.items()):
        meters, seconds = total(acts, "distance"), total(acts, "duration")
        beats = [(a["averageHR"], a["duration"]) for a in acts if number(a.get("averageHR")) and number(a.get("duration"))]
        with_distance = [a for a in acts if number(a.get("distance"))]
        out.append(
            compact(
                {
                    group: name,
                    "sessions": len(acts),
                    "km": round(meters / 1000, 1),
                    "hours": round(seconds / 3600, 1),
                    "avg_pace": pace(meters, total(with_distance, "duration")),
                    "avg_hr": round(sum(h * s for h, s in beats) / sum(s for _, s in beats)) if beats else None,
                    "longest_km": round(max((a["distance"] for a in with_distance), default=0) / 1000, 1),
                    "ascent_m": round(total(acts, "elevationGain")),
                    "training_load": round(total(acts, "activityTrainingLoad")) or None,
                }
            )
        )
    return out


# --------------------------------------------------------------------------- laps


def activity_file(garmin: Garmin, activity_id: int) -> bytes:
    """The original FIT file of an activity. It stays in memory: nothing is written to disk."""

    def ask(c: GarminPersonalApiClient) -> bytes:
        try:
            return c.download_activity(activity_id)
        except HttpError:
            raise
        except GarminPersonalApiError:
            return b""  # the client's way to say the answer was empty

    content = garmin.call(ask)
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            files = [f for f in z.infolist() if f.filename.lower().endswith(".fit")]
            if files and files[0].file_size <= MAX_FIT_BYTES:
                return z.read(files[0])
    except zipfile.BadZipFile:
        pass
    raise GarminError("This activity has no readable FIT file: it was probably typed in by hand or imported.")


def lap_rows(fit: bytes) -> list[dict[str, Any]]:
    """One row per lap, in the order of the file. GPS positions are never read."""
    try:
        with fitdecode.FitReader(io.BytesIO(fit)) as messages:
            laps = [m for m in messages if isinstance(m, fitdecode.FitDataMessage) and m.name == "lap"]
    except fitdecode.FitError as e:
        raise GarminError(f"Garmin's file for this activity can't be decoded ({type(e).__name__}).") from None
    return [_lap_row(i, m) for i, m in enumerate(laps, 1)]


def _lap_row(n: int, lap: Any) -> dict[str, Any]:
    def get(name: str | int) -> Any:
        return lap.get_value(name, fallback=None)

    def word(name: str) -> str | None:
        value = get(name)
        return value if isinstance(value, str) else None

    on_foot = word("sport") in ("running", "walking", "hiking")
    meters, seconds, elapsed = number(get("total_distance")), number(get("total_timer_time")), number(get("total_elapsed_time"))
    cadence = number(get("avg_cadence"))
    if cadence is not None:
        cadence += number(get("avg_fractional_cadence")) or 0
    gap = number(get(161))  # avg_grade_adjusted_speed in mm/s, a field that fitdecode does not name yet
    return compact(
        {
            "lap": n,
            "kind": word("intensity"),
            "trigger": word("lap_trigger"),
            "km": scaled(meters, 1000, 3) or None,
            "duration": hms(seconds) if seconds is not None else None,
            "paused_s": round(elapsed - seconds) or None if elapsed is not None and seconds is not None else None,
            "pace": pace(meters, seconds) if on_foot else None,
            "gap": pace(gap / 1000, 1) if on_foot and gap else None,
            "kmh": round(meters / seconds * 3.6, 1) if not on_foot and meters and seconds else None,
            "avg_hr": scaled(get("avg_heart_rate"), digits=0),
            "max_hr": scaled(get("max_heart_rate"), digits=0),
            # on foot the file counts strides, Garmin Connect shows steps
            "cadence": scaled(cadence, 0.5 if on_foot else 1, 0),
            "power_w": scaled(get("avg_power"), digits=0),
            "ascent_m": scaled(get("total_ascent"), digits=0),
            "descent_m": scaled(get("total_descent"), digits=0),
        }
    )


# --------------------------------------------------------------------------- health


def _clock(ms: Any) -> str | None:
    # *Local fields are local time encoded as if it were UTC
    n = number(ms)
    return None if n is None else datetime.fromtimestamp(n / 1000, UTC).strftime("%H:%M")


def sleep_rows(answer: Any) -> list[dict[str, Any]]:
    return [
        compact(
            {
                "date": n.get("calendarDate"),
                "bedtime": _clock(n.get("sleepStartTimestampLocal")),
                "wake": _clock(n.get("sleepEndTimestampLocal")),
                "sleep_h": scaled(n.get("sleepTimeSeconds"), 3600, 2),
                "deep_h": scaled(n.get("deepSleepSeconds"), 3600, 2),
                "light_h": scaled(n.get("lightSleepSeconds"), 3600, 2),
                "rem_h": scaled(n.get("remSleepSeconds"), 3600, 2),
                "awake_h": scaled(n.get("awakeSleepSeconds"), 3600, 2),
                "awakenings": scaled(n.get("awakeCount"), digits=0),
                "score": dig(n, "sleepScores", "overall", "value"),
                "need_h": scaled(dig(n, "sleepNeed", "actual"), 60, 2),
                "avg_hr": scaled(n.get("avgHeartRate"), digits=0),
                "stress": scaled(n.get("avgSleepStress")),
            }
        )
        for n in rows_in(answer, "data")
        if n.get("calendarDate") and number(n.get("sleepTimeSeconds"))
    ]


def hrv_rows(answer: Any) -> list[dict[str, Any]]:
    return [
        compact(
            {
                "date": h.get("calendarDate"),
                "last_night_ms": h.get("lastNightAvg"),
                "weekly_avg_ms": h.get("weeklyAvg"),
                "best_5min_ms": h.get("lastNight5MinHigh"),
                "balanced_low": dig(h, "baseline", "balancedLow"),
                "balanced_high": dig(h, "baseline", "balancedUpper"),
                "status": h.get("status"),
            }
        )
        for h in rows_in(answer, "hrvSummaries")
        if h.get("calendarDate")
    ]


def battery_rows(answer: Any) -> list[dict[str, Any]]:
    out = []
    for d in rows_in(answer, "data"):
        points = d.get("bodyBatteryValuesArray")
        levels = [p[1] for p in points if isinstance(p, list) and len(p) > 1 and number(p[1]) is not None] if isinstance(points, list) else []
        day = d.get("date") or d.get("calendarDate")
        if day:
            out.append(
                compact(
                    {
                        "date": day,
                        "charged": d.get("charged"),
                        "drained": d.get("drained"),
                        "highest": max(levels, default=None),
                        "lowest": min(levels, default=None),
                    }
                )
            )
    return out


def daily_rows(answer: Any) -> list[dict[str, Any]]:
    out = []
    for d in rows_in(answer, "data"):
        steps = dig(d, "movement", "steps")
        row = compact(
            {
                "date": d.get("calendarDate"),
                "resting_hr": dig(d, "heartRate", "restingValue"),
                "stress": dig(d, "stress", "avgLevel"),
                "battery_high": dig(d, "bodyBattery", "maxValue"),
                "battery_low": dig(d, "bodyBattery", "minValue"),
                "steps": dig(steps, "value"),
                "step_goal": dig(steps, "goal"),
            }
        )
        if len(row) > 1 and "date" in row:
            out.append(row)
    return out


def weight_rows(answer: Any) -> list[dict[str, Any]]:
    out = []
    for d in rows_in(answer, "dailyWeightSummaries", "dateWeightList"):
        w = d.get("latestWeight") if isinstance(d.get("latestWeight"), dict) else d
        kg = number(w.get("weight"))
        day = d.get("summaryDate") or w.get("calendarDate")
        if kg and day:
            # Garmin documents kilograms but answers in grams
            grams = 1000 if kg > 500 else 1
            muscle = number(w.get("muscleMass"))
            out.append(
                compact(
                    {
                        "date": day,
                        "kg": round(kg / grams, 2),
                        "body_fat_pct": w.get("bodyFat"),
                        "muscle_kg": round(muscle / grams, 2) if muscle else None,
                    }
                )
            )
    return out


def vo2_rows(answer: Any, sport: str = "running") -> list[dict[str, Any]]:
    """The shape of this recent endpoint is undocumented, so look for vo2Max fields at any depth."""
    out: list[dict[str, Any]] = []

    def walk(value: Any, under: str, day: str | None) -> None:
        if isinstance(value, list):
            for v in value:
                walk(v, under, day)
        elif isinstance(value, dict):
            day = value.get("calendarDate") or value.get("date") or day
            named = value.get("sport")
            under = str(named).lower() if named else under
            low = {k.lower(): v for k, v in value.items()}
            n = number(low.get("vo2maxprecisevalue")) or number(low.get("vo2maxvalue")) or number(low.get("vo2max"))
            if n and day:
                out.append({"date": day[:10], "sport": under, "vo2max": round(n, 1)})
            for k, v in value.items():
                if isinstance(v, dict | list):
                    walk(v, {"generic": "running"}.get(k, k if k in ("running", "cycling") else under), day)

    walk(answer, "running", None)
    seen = {(r["date"], r["sport"]): r for r in out if sport in ("all", r["sport"])}
    return [seen[k] for k in sorted(seen)]


def averaged(rows: list[dict[str, Any]], group: str) -> list[dict[str, Any]]:
    """Averages of the numeric fields per week or month; `days` says over how many days."""
    if group == "day":
        return sorted(rows, key=lambda r: r["date"])
    by: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by.setdefault(bucket(r["date"], group), []).append(r)
    out = []
    for name, days in sorted(by.items()):
        row: dict[str, Any] = {group: name, "days": len(days)}
        for key in dict.fromkeys(k for d in days for k in d):
            values = [d[key] for d in days if key in d]
            if all(number(v) is not None for v in values):
                row[key] = round(fmean(values), 1)
            elif key in ("bedtime", "wake"):
                # bedtimes fall on both sides of midnight, so count them from noon
                shift = 720 if key == "bedtime" else 0
                minutes = [(int(v[:2]) * 60 + int(v[3:]) - shift) % 1440 for v in values]
                m = (round(fmean(minutes)) + shift) % 1440
                row[key] = f"{m // 60:02}:{m % 60:02}"
            elif key == "status":
                row[key] = dict(Counter(values))
        out.append(row)
    return out


def shape(value: Any, depth: int = 3) -> Any:
    """Field names and types, never values: safe to share when diagnosing."""
    if isinstance(value, dict):
        return {"#" if k.isdigit() else k: shape(v, depth - 1) for k, v in clean(value).items()} if depth else "{…}"
    if isinstance(value, list):
        return [shape(value[0], depth - 1), f"× {len(value)}"] if value and depth else f"list of {len(value)}"
    return type(value).__name__
