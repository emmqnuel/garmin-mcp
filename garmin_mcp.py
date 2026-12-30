"""The MCP server: one function per tool, plus the setup, check and config commands."""

from __future__ import annotations

import getpass
import json
import logging
import os
import re
import sys
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from garmin_personal_api import DEFAULT_API_KEY_FILE, HttpError, PersonalApiAuthenticator
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import Field

import garmin_data as g
from garmin_data import Garmin, GarminError

MAX_ANSWER = 80_000  # characters: a longer answer would flood the conversation

Group = Annotated[Literal["day", "week", "month"], Field(description="day, or averages per week or month")]
Start = Annotated[date | None, Field(description="First day, YYYY-MM-DD")]
End = Annotated[date | None, Field(description="Last day, included, YYYY-MM-DD. Default: today")]

garmin = Garmin()
server = MCPServer(
    "garmin",
    version="1.1.0",
    log_level="WARNING",
    instructions=(
        "The user's Garmin Connect data, read-only, fetched live on each call. "
        "For a long period, start with training_volume or group=month, then zoom in. "
        "A missing day means no data, not zero. "
        "No tool gives race predictions or personal records: if you calculate them, say so."
    ),
)


def tool(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Registers a read-only tool that answers in compact JSON."""
    from functools import wraps

    @wraps(fn)
    def run(*args: Any, **kwargs: Any) -> str:
        try:
            text = json.dumps(fn(*args, **kwargs), ensure_ascii=False, separators=(",", ":"))
        except GarminError as e:
            raise ToolError(str(e)) from None
        if len(text) > MAX_ANSWER:
            raise ToolError("Answer too long. Shorten the period, or use group=week or month.")
        return text

    run.__annotations__ = {**fn.__annotations__, "return": "str"}
    server.tool(
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True), structured_output=False
    )(run)
    return fn


def table(rows: list[dict[str, Any]], answers: list[Any], start: date, end: date, group: str) -> dict[str, Any]:
    """The table. If Garmin answers in an unknown shape: its structure, not a silent blank."""
    rows = list({(r["date"], r.get("sport")): r for r in rows}.values())  # one row per day
    out: dict[str, Any] = {"from": start.isoformat(), "to": end.isoformat(), "rows": g.averaged(rows, group)}
    if not rows:
        out["note"] = "No recognised data for this period."
        if any(answers):
            out["unrecognised"] = g.shape(next(a for a in answers if a))
    return out


# --------------------------------------------------------------------------- tools


@tool
def list_activities(
    start_date: Start = None,
    end_date: End = None,
    activity_type: Annotated[
        str | None, Field(description="running, cycling, strength_training, trail_running… Empty: all")
    ] = None,
    name_contains: Annotated[str | None, Field(description="Filter on the name, ignoring case")] = None,
    limit: Annotated[int, Field(ge=1, le=200)] = 20,
) -> dict[str, Any]:
    """Activities, newest first: distance, duration, pace, HR, zones, load.

    `duration` is timer time and `pace` follows from it; `gap` is grade-adjusted pace.
    `more` is true when other activities exist beyond limit.
    """
    if start_date and end_date and start_date > end_date:
        raise GarminError("The start date is after the end date.")
    found, more = g.activities(garmin, start_date, end_date, activity_type, 1000 if name_contains else limit)
    if name_contains:
        found = [a for a in found if name_contains.lower() in str(a.get("activityName", "")).lower()]
        more = more or len(found) > limit
    return {"rows": [g.activity_row(a) for a in found[:limit]], "more": more}


@tool
def get_activity(activity_id: Annotated[int, Field(gt=0)]) -> Any:
    """The full details of one activity (id from list_activities), without GPS coordinates."""
    return g.clean(garmin.call(lambda c: c.get_activity(activity_id)))


@tool
def get_laps(activity_id: Annotated[int, Field(gt=0)]) -> dict[str, Any]:
    """The laps of one activity (id from list_activities): distance, time, pace, HR, cadence, power, climb.

    The tool for intervals. `trigger` says what ended the lap: manual (lap button), distance or time (auto lap),
    session_end. `kind` is the watch's label (warmup, active, interval, rest, recovery, cooldown): outside a
    structured workout, every lap can have the same one. `duration` is timer time, without `paused_s`.
    """
    rows = g.lap_rows(g.activity_file(garmin, activity_id))
    return {"rows": rows} if rows else {"rows": [], "note": "The file has no laps, as is usual for strength training."}


@tool
def training_volume(
    start_date: Start = None,
    end_date: End = None,
    activity_type: Annotated[str, Field(description="Empty: all activities")] = "running",
    group: Annotated[Literal["week", "month"], Field(description="Week (its Monday) or month")] = "week",
) -> dict[str, Any]:
    """Volume per week or month: sessions, km, hours, average pace and HR, longest session, load.

    Covers up to 4 years per call (last 12 weeks by default): the tool for comparing blocks.
    Periods at zero are real breaks. The first and last periods can be partial.
    """
    start, end = g.period(start_date, end_date, 84, 1500)
    found, more = g.activities(garmin, start, end, activity_type or None, 5000)
    rows = g.volume([a for a in found if a.get("startTimeLocal")], start, end, group)
    return {"from": start.isoformat(), "to": end.isoformat(), "rows": rows, "truncated": more}


@tool
def get_sleep(start_date: Start = None, end_date: End = None, group: Group = "day") -> dict[str, Any]:
    """Sleep: bedtime, wake, duration, phases, score, need. Dated by the morning. 14 nights by default, 400 max."""
    start, end = g.period(start_date, end_date, 14)
    answers = garmin.ranged(lambda c, a, b: c.get_daily_sleep_summaries(a, b), start, end)
    return table([r for a in answers for r in g.sleep_rows(a)], answers, start, end, group)


@tool
def get_hrv(start_date: Start = None, end_date: End = None, group: Group = "day") -> dict[str, Any]:
    """Overnight HRV in ms: last night, 7-day average, balanced range, status. 28 days by default, 400 max."""
    start, end = g.period(start_date, end_date, 28)
    answers = garmin.ranged(lambda c, a, b: c.get_daily_hrv_summaries(a, b), start, end)
    return table([r for a in answers for r in g.hrv_rows(a)], answers, start, end, group)


@tool
def get_body_battery(start_date: Start = None, end_date: End = None, group: Group = "day") -> dict[str, Any]:
    """Body Battery: charged, drained, highest and lowest of the day. 14 days by default, 400 max."""
    start, end = g.period(start_date, end_date, 14)
    answers = garmin.ranged(lambda c, a, b: c.get_daily_body_battery(a, b), start, end, 14)
    return table([r for a in answers for r in g.battery_rows(a)], answers, start, end, group)


@tool
def get_daily_summary(start_date: Start = None, end_date: End = None, group: Group = "day") -> dict[str, Any]:
    """Resting HR, stress, Body Battery and steps for each day. 14 days by default, 400 max."""
    start, end = g.period(start_date, end_date, 14)
    answers = garmin.ranged(lambda c, a, b: c.get_daily_summaries(a, b), start, end)
    return table([r for a in answers for r in g.daily_rows(a)], answers, start, end, group)


@tool
def get_vo2max(
    start_date: Start = None,
    end_date: End = None,
    sport: Literal["running", "cycling", "all"] = "running",
    group: Group = "day",
) -> dict[str, Any]:
    """VO2 max as estimated by Garmin. 90 days by default, 400 max. With sport=all, group=day only."""
    if sport == "all" and group != "day":
        raise GarminError("With sport=all, use group=day: two sports are never averaged together.")
    start, end = g.period(start_date, end_date, 90)
    answers = garmin.ranged(lambda c, a, b: c.get_daily_vo2_max(a, b), start, end)
    return table([r for a in answers for r in g.vo2_rows(a, sport)], answers, start, end, group)


@tool
def get_weight(start_date: Start = None, end_date: End = None, group: Group = "day") -> dict[str, Any]:
    """Weight in kg, plus body fat and muscle mass if the scale gives them. 90 days by default, 400 max."""
    start, end = g.period(start_date, end_date, 90)
    answers = garmin.ranged(lambda c, a, b: c.get_weight_measurements(a, b), start, end)
    return table([r for a in answers for r in g.weight_rows(a)], answers, start, end, group)


@tool
def get_heart_rate_zones() -> Any:
    """The heart rate zones set in Garmin Connect, per sport."""
    return g.clean(garmin.call(lambda c: c.get_heart_rate_zones()))


@tool
def garmin_get(
    path: Annotated[str, Field(description="Path, for example /fitnessage-service/fitnessage/v2/2026-12-30")],
    params: dict[str, str] | None = None,
) -> Any:
    """Reads another endpoint of the Garmin Personal API, when no dedicated tool fits."""
    if not re.fullmatch(r"/[\w./-]+", path, re.ASCII) or ".." in path:
        raise GarminError("The path must start with / and have no `..` or query string: use params.")
    return g.clean(garmin.call(lambda c: c.get(path, params=params)))


# --------------------------------------------------------------------------- commands


def setup() -> int:
    """Asks for the key without showing it, tests it, then saves it for your user only."""
    target = Path(DEFAULT_API_KEY_FILE).expanduser()
    print(f"Create your key here: {g.KEY_PAGE}\nPaste it below (nothing shows, that is normal).")
    key = getpass.getpass("Garmin API key: ").strip()
    if not key or re.search(r"\s", key):
        print("The key is empty or has spaces in it: nothing was saved.")
        return 1
    g.check_base_url()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        PersonalApiAuthenticator().obtain_token(key, force_refresh=True)
    except HttpError as e:
        print(f"{g.GarminHttpError(e)}\nNothing was saved.")
        return 1
    draft = target.with_name(target.name + ".new")
    draft.unlink(missing_ok=True)
    with os.fdopen(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(key)
    draft.replace(target)
    print(f"The key works. Saved in {target}.\nNext: garmin-mcp check")
    if "GARMIN_PERSONAL_API_KEY" in os.environ:
        print("Warning: the variable GARMIN_PERSONAL_API_KEY is set and takes priority over this file.")
    return 0


def check() -> int:
    """Queries each endpoint. Shows no values, so the output can be shared."""
    g.api_key()
    end = date.today()
    start = end - timedelta(days=6)
    tests: list[tuple[str, Callable[[Any], Any], Callable[[Any], list[Any]]]] = [
        ("Activities", lambda c: c.search_activities(limit=5), lambda a: g.rows_in(a, "activityList", "activities", "items", "data")),
        ("Sleep", lambda c: c.get_daily_sleep_summaries(start, end), g.sleep_rows),
        ("HRV", lambda c: c.get_daily_hrv_summaries(start, end), g.hrv_rows),
        ("Body Battery", lambda c: c.get_daily_body_battery(start, end), g.battery_rows),
        ("Daily summary", lambda c: c.get_daily_summaries(start, end), g.daily_rows),
        ("VO2 max", lambda c: c.get_daily_vo2_max(end - timedelta(days=30), end), lambda a: g.vo2_rows(a, "all")),
        ("Weight", lambda c: c.get_weight_measurements(end - timedelta(days=30), end), g.weight_rows),
        ("HR zones", lambda c: c.get_heart_rate_zones(), lambda a: [a] if a else []),
    ]
    failed = 0
    for name, ask, read in tests:
        try:
            answer = garmin.call(ask)
        except GarminError as e:
            failed += 1
            print(f"FAILED  {name}: {e}")
            continue
        rows = read(answer)
        if rows:
            fields = sorted({k for r in rows if isinstance(r, dict) for k in r}) if name not in ("Activities", "HR zones") else []
            print(f"ok      {name}: {len(rows)} row(s)" + (f" [{', '.join(fields)}]" if fields else ""))
        else:
            print(f"empty   {name}: nothing recognised. Structure received: {json.dumps(g.shape(answer), ensure_ascii=False)}")
    print("\nNo personal values in this output. `empty` is normal if your watch does not measure that data.")
    return 1 if failed else 0


def config() -> int:
    """The block to paste in claude_desktop_config.json, with the absolute path of this install."""
    command = Path(sys.executable).parent / "garmin-mcp"
    print(json.dumps({"mcpServers": {"garmin": {"command": str(command)}}}, indent=2, ensure_ascii=False))
    return 0


def main() -> None:
    commands = {"setup": setup, "check": check, "config": config}
    args = sys.argv[1:]
    if not args:
        logging.getLogger("garmin_personal_api").setLevel(logging.WARNING)
        server.run()  # stdio: stdout carries MCP messages only
        return
    if len(args) > 1 or args[0] not in commands:
        print("Usage: garmin-mcp [setup | check | config]\nWithout arguments: starts the server (Claude does this for you).")
        sys.exit(2)
    try:
        sys.exit(commands[args[0]]())
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as e:  # noqa: BLE001 - a command shows a sentence, not a traceback
        print(e if isinstance(e, GarminError) else f"Unexpected error ({type(e).__name__}): {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
