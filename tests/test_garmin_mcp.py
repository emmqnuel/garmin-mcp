"""Bout en bout : un faux Garmin sur 127.0.0.1, et le serveur lancé en stdio comme par Claude Desktop."""

import asyncio
import base64
import json
import os
import subprocess
import sys
import threading
import time
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import garmin_data as g

KEY = "cle-secrete-de-test"
EXE = str(Path(sys.executable).parent / "garmin-mcp")


def jwt(n):
    body = base64.urlsafe_b64encode(json.dumps({"exp": time.time() + 86400, "n": n}).encode()).decode().rstrip("=")
    return f"h.{body}.s"


def activity(i, day, km=10.0, kind="running"):
    return {
        "activityId": i, "activityName": f"Sortie {i}", "startTimeLocal": f"{day} 07:00:00",
        "activityType": {"typeKey": kind}, "distance": km * 1000, "duration": km * 360, "averageHR": 150.0,
        "ownerId": 42, "startLatitude": 12.34, "startLongitude": 56.78, "vO2MaxValue": 50.0,
        "hrTimeInZone_1": 60, "hrTimeInZone_2": 1200,
    }  # fmt: skip


class FakeGarmin(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.seen, self.tokens, self.revoked, self.fail = [], 0, set(), {}
        d0 = date(2026, 12, 30)
        self.acts = [activity(1000 - i, d0 - timedelta(days=i), 12.0 if i == 2 else 10.0) for i in range(250)]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): ...

    def answer(self, status, body):
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        s = self.server
        if self.headers["Authorization"] != f"ApiKey {KEY}":
            return self.answer(401, "no")
        s.tokens += 1
        self.answer(200, jwt(s.tokens))

    def do_GET(self):
        s, url = self.server, urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        token = self.headers["Authorization"].removeprefix("Bearer ")
        s.seen.append((url.path, q))
        if token in s.revoked:
            return self.answer(401, "expired")
        for prefix, status in s.fail.items():
            if url.path.startswith(prefix):
                return self.answer(status, "non")
        p = url.path
        if p.endswith("search/activities"):
            if q.get("activityType") == "trail_running":
                return self.answer(400, "parent only")
            rows = [a for a in s.acts if q.get("startDate", "") <= a["startTimeLocal"][:10] <= q.get("endDate", "9")]
            a = int(q["start"])
            return self.answer(200, rows[a : a + int(q["limit"])])
        if p.startswith("/hrv-service/hrv/daily/"):
            a, b = (date.fromisoformat(x) for x in p.split("/")[-2:])
            if (b - a).days >= 10:
                return self.answer(400, "too long")  # force le découpage
            days = [a + timedelta(days=i) for i in range((b - a).days + 1)]
            return self.answer(200, {"hrvSummaries": [
                {"calendarDate": str(d), "lastNightAvg": 40 + d.day % 2, "status": "BALANCED",
                 "baseline": {"balancedLow": 35, "balancedUpper": 50}} for d in days], "userProfilePk": 42})  # fmt: skip
        if "maxmet" in p:
            return self.answer(200, [
                {"userId": 42, "generic": {"calendarDate": "2026-12-20", "vo2MaxPreciseValue": 49.6, "vo2MaxValue": 50.0},
                 "cycling": {"calendarDate": "2026-12-20", "vo2MaxValue": 44.0}}])  # fmt: skip
        if "dailySleepSummariesByDate" in p:
            ms = lambda h, m: (h * 60 + m) * 60000  # noqa: E731
            return self.answer(200, [
                {"calendarDate": "2026-12-28", "sleepTimeSeconds": 25200, "sleepStartTimestampLocal": ms(23, 30), "sleepEndTimestampLocal": ms(7, 0), "sleepScores": {"overall": {"value": 80}}},
                {"calendarDate": "2026-12-29", "sleepTimeSeconds": 21600, "sleepStartTimestampLocal": ms(0, 30), "sleepEndTimestampLocal": ms(7, 30), "sleepScores": {"overall": {"value": 70}}},
                {"calendarDate": "2026-12-30", "sleepTimeSeconds": None}])  # fmt: skip
        if p.startswith("/weight-service"):
            return self.answer(200, {"dailyWeightSummaries": [{"summaryDate": "2026-12-01", "latestWeight": {"weight": 55300, "bodyFat": 11.2}}]})
        if "bodyBattery" in p:
            return self.answer(200, [{"date": q["startDate"], "charged": 60, "drained": 55, "bodyBatteryValuesArray": [[1, 20], [2, 81], [3, None]]}])
        if "dailysummaries" in p:
            return self.answer(200, {"nouveau": [{"champ": "valeur-privee"}]})  # forme inconnue
        if p.startswith("/activity-service/activity/"):
            return self.answer(200, {"activityId": 7, "summaryDTO": {"startLatitude": 12.3, "distance": 1}, "userProfileId": 42})
        if "heartRateZones" in p:
            return self.answer(200, [{"sport": "DEFAULT", "zone1Floor": 100}])
        return self.answer(404, "")


@pytest.fixture
def garmin(tmp_path):
    server = FakeGarmin()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    folder = tmp_path / ".config/garmin"
    folder.mkdir(parents=True)
    (folder / "connect-personal-api-key").write_text(KEY)
    (folder / "connect-personal-api-key").chmod(0o600)
    server.home = tmp_path
    server.env = {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "TZ": "Europe/Paris",
                  "GARMIN_PERSONAL_API_BASE_URL": f"http://127.0.0.1:{server.server_port}"}  # fmt: skip
    yield server
    server.shutdown()


def ask(garmin, *calls):
    """Lance le vrai serveur en stdio et renvoie (erreur ?, réponse) pour chaque appel."""

    async def go():
        async with stdio_client(StdioServerParameters(command=EXE, env=garmin.env)) as (r, w):
            async with ClientSession(r, w) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools
                assert len(tools) == 11 and all(t.annotations.read_only_hint for t in tools)
                out = []
                for name, args in calls:
                    result = await session.call_tool(name, args)
                    text = result.content[0].text
                    assert KEY not in text
                    out.append((True, text) if result.is_error else (False, json.loads(text)))
                return out

    return asyncio.run(asyncio.wait_for(go(), 60))


def test_activities(garmin):
    (e1, few), (e2, many), (e3, named), (e4, trail) = ask(
        garmin,
        ("list_activities", {"limit": 2}),
        ("list_activities", {"limit": 200}),
        ("list_activities", {"name_contains": "sortie 751"}),
        ("list_activities", {"activity_type": "trail_running", "limit": 1}),
    )
    assert not (e1 or e2 or e3 or e4)
    assert few["more"] and few["rows"][0]["pace"] == "6:00/km" and few["rows"][0]["duration"] == "1:00:00"
    assert "12.34" not in json.dumps(few) and "ownerId" not in json.dumps(few)
    assert len({r["id"] for r in many["rows"]}) == 200 and many["more"]
    assert [r["id"] for r in named["rows"]] == [751]
    assert garmin.seen[-1][1]["activitySubType"] == "trail_running"
    assert max(int(q["limit"]) for p, q in garmin.seen) <= 100


def test_volume_keeps_empty_weeks_and_totals(garmin):
    garmin.acts = [activity(3, "2026-12-29"), activity(2, "2026-12-14", 5), activity(1, "2026-12-15", 15)]
    [(err, out)] = ask(garmin, ("training_volume", {"start_date": "2026-12-14", "end_date": "2026-12-30"}))
    assert not err
    assert [(r["week"], r["sessions"], r["km"]) for r in out["rows"]] == [
        ("2026-12-14", 2, 20.0), ("2026-12-21", 0, 0.0), ("2026-12-28", 1, 10.0)]  # fmt: skip
    assert out["rows"][0]["longest_km"] == 15.0 and out["rows"][0]["avg_pace"] == "6:00/km"


def test_health(garmin):
    span = {"start_date": "2026-11-01", "end_date": "2026-12-30"}
    hrv, vo2, vo2all, sleep, weight, battery, unknown = ask(
        garmin,
        ("get_hrv", span | {"group": "month"}),
        ("get_vo2max", {"end_date": "2026-12-30"}),
        ("get_vo2max", {"end_date": "2026-12-30", "sport": "all"}),
        ("get_sleep", {"start_date": "2026-12-20", "end_date": "2026-12-30", "group": "month"}),
        ("get_weight", {"start_date": "2026-12-01", "end_date": "2026-12-30"}),
        ("get_body_battery", {"start_date": "2026-12-30", "end_date": "2026-12-30"}),
        ("get_daily_summary", {}),
    )
    assert [r["days"] for r in hrv[1]["rows"]] == [30, 30]  # aucun jour perdu par le découpage
    assert hrv[1]["rows"][0]["last_night_ms"] == 40.5 and hrv[1]["rows"][0]["status"] == {"BALANCED": 30}
    assert vo2[1]["rows"] == [{"date": "2026-12-20", "sport": "running", "vo2max": 49.6}]
    assert {r["sport"]: r["vo2max"] for r in vo2all[1]["rows"]} == {"running": 49.6, "cycling": 44.0}
    assert sleep[1]["rows"][0] | {"bedtime": "00:00", "sleep_h": 6.5, "score": 75.0, "days": 2} == sleep[1]["rows"][0]
    assert weight[1]["rows"] == [{"date": "2026-12-01", "kg": 55.3, "body_fat_pct": 11.2}]
    assert battery[1]["rows"][0]["highest"] == 81 and battery[1]["rows"][0]["lowest"] == 20
    assert unknown[1]["rows"] == [] and "nouveau" in json.dumps(unknown[1]) and "valeur-privee" not in json.dumps(unknown[1])


def test_detail_has_no_identity_nor_gps(garmin):
    [(_, out)] = ask(garmin, ("get_activity", {"activity_id": 7}))
    assert out == {"activityId": 7, "summaryDTO": {"distance": 1}}


def test_revoked_token_is_renewed(garmin):
    assert not ask(garmin, ("get_weight", {}))[0][0]
    garmin.revoked.add(json.loads((garmin.home / ".config/garmin/connect-personal-api-bearer-token.json").read_text())["access_token"])
    assert not ask(garmin, ("get_weight", {}))[0][0]
    assert garmin.tokens == 2


def test_errors_are_sentences(garmin):
    garmin.fail = {"/weight-service": 429, "/biometric-service": 500}
    got = ask(
        garmin,
        ("get_weight", {}),
        ("get_heart_rate_zones", {}),
        ("garmin_get", {"path": "/rien"}),
        ("garmin_get", {"path": "/a/../b"}),
        ("get_sleep", {"start_date": "2023-01-01", "end_date": "2026-01-01"}),
        ("get_sleep", {"start_date": "2026-02-01", "end_date": "2026-01-01"}),
    )
    assert all(err for err, _ in got)
    for (_, text), word in zip(got, ["429", "500", "404", "chemin", "trop longue", "après"], strict=True):
        assert word in text


def test_bad_key_and_missing_key(garmin):
    file = garmin.home / ".config/garmin/connect-personal-api-key"
    file.write_text("fausse")
    assert "refuse la clé" in ask(garmin, ("get_weight", {}))[0][1]
    file.unlink()
    assert "garmin-mcp setup" in ask(garmin, ("get_weight", {}))[0][1]


def test_key_never_leaves_in_clear_text(garmin):
    garmin.env["GARMIN_PERSONAL_API_BASE_URL"] = "http://exemple.fr"
    err, text = ask(garmin, ("get_weight", {}))[0]
    assert err and "https" in text


def test_rate_limit(monkeypatch):
    client = g.Garmin()
    monkeypatch.setattr(g, "resolve_api_key", lambda: KEY)
    monkeypatch.setattr(g.PersonalApiAuthenticator, "obtain_token", lambda *a, **k: g.PersonalApiAuthenticator and type("T", (), {"access_token": "t"}))
    for _ in range(g.CALLS_PER_MINUTE):
        client.call(lambda c: 1)
    with pytest.raises(g.GarminError, match="minute"):
        client.call(lambda c: 1)


def test_commands(garmin):
    run = lambda *a: subprocess.run([EXE, *a], env=garmin.env, capture_output=True, text=True, timeout=30)  # noqa: E731
    out = run("check")
    assert out.returncode == 0, out.stdout  + out.stderr
    assert "VO2 max : 2 ligne" in out.stdout and "vide    Résumé quotidien" in out.stdout
    for private in ("valeur-privee", "49.6", "55.3", KEY, "Sortie 1"):
        assert private not in out.stdout + out.stderr
    assert json.loads(run("config").stdout)["mcpServers"]["garmin"]["command"] == EXE
    assert run("nimporte").returncode == 2
    (garmin.home / ".config/garmin/connect-personal-api-key").unlink()
    assert run("check").stdout.count("garmin-mcp setup") == 1


@pytest.mark.parametrize(("key", "saved"), [(KEY + "\n", True), ("autre-cle-9f\n", False)])
def test_setup(garmin, key, saved):
    import pty

    file = garmin.home / ".config/garmin/connect-personal-api-key"
    file.unlink()
    pid, fd = pty.fork()
    if pid == 0:
        os.execve(EXE, [EXE, "setup"], garmin.env)
    shown = b""
    while "Clé API Garmin".encode() not in shown:
        shown += os.read(fd, 1024)
    os.write(fd, key.encode())
    try:
        while part := os.read(fd, 1024):
            shown += part
    except OSError:
        pass
    code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    assert key.strip().encode() not in shown
    assert file.exists() == saved and (code == 0) == saved
    if saved:
        assert file.read_text() == KEY and file.stat().st_mode & 0o777 == 0o600
