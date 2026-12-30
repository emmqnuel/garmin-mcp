"""Le serveur MCP : une fonction par outil, plus les commandes setup, check et config."""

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

MAX_ANSWER = 80_000  # caractères : au-delà, la réponse noierait la conversation

Group = Annotated[Literal["day", "week", "month"], Field(description="day, ou moyennes par week ou month")]
Start = Annotated[date | None, Field(description="Premier jour, AAAA-MM-JJ")]
End = Annotated[date | None, Field(description="Dernier jour inclus, AAAA-MM-JJ. Défaut : aujourd'hui")]

garmin = Garmin()
server = MCPServer(
    "garmin",
    version="1.0.0",
    log_level="WARNING",
    instructions=(
        "Données Garmin Connect de l'utilisateur, en lecture seule, lues en direct à chaque appel. "
        "Pour une longue période, commence par training_volume ou group=month, puis zoome. "
        "Un jour absent est un jour sans donnée, pas un zéro. "
        "Garmin ne fournit ici ni prédictions de course ni records : si tu en calcules, dis-le."
    ),
)


def tool(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Enregistre un outil en lecture seule qui répond en JSON compact."""
    from functools import wraps

    @wraps(fn)
    def run(*args: Any, **kwargs: Any) -> str:
        try:
            text = json.dumps(fn(*args, **kwargs), ensure_ascii=False, separators=(",", ":"))
        except GarminError as e:
            raise ToolError(str(e)) from None
        if len(text) > MAX_ANSWER:
            raise ToolError("Réponse trop longue. Réduis la période, ou utilise group=week ou month.")
        return text

    run.__annotations__ = {**fn.__annotations__, "return": "str"}
    server.tool(
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True), structured_output=False
    )(run)
    return fn


def table(rows: list[dict[str, Any]], answers: list[Any], start: date, end: date, group: str) -> dict[str, Any]:
    """Le tableau. Si Garmin répond sous une forme inconnue : sa structure, plutôt qu'un silence."""
    rows = list({(r["date"], r.get("sport")): r for r in rows}.values())  # une ligne par jour
    out: dict[str, Any] = {"from": start.isoformat(), "to": end.isoformat(), "rows": g.averaged(rows, group)}
    if not rows:
        out["note"] = "Aucune donnée reconnue sur cette période."
        if any(answers):
            out["unrecognised"] = g.shape(next(a for a in answers if a))
    return out


# --------------------------------------------------------------------------- outils


@tool
def list_activities(
    start_date: Start = None,
    end_date: End = None,
    activity_type: Annotated[
        str | None, Field(description="running, cycling, strength_training, trail_running… Vide : tout")
    ] = None,
    name_contains: Annotated[str | None, Field(description="Filtre sur le nom, sans casse")] = None,
    limit: Annotated[int, Field(ge=1, le=200)] = 20,
) -> dict[str, Any]:
    """Les activités, de la plus récente à la plus ancienne : distance, durée, allure, FC, zones, charge.

    « duration » est le temps chronomètre et « pace » en découle ; « gap » est l'allure ajustée à la pente.
    « more » vaut true quand d'autres activités existent au-delà de limit.
    """
    if start_date and end_date and start_date > end_date:
        raise GarminError("La date de début est après la date de fin.")
    found, more = g.activities(garmin, start_date, end_date, activity_type, 1000 if name_contains else limit)
    if name_contains:
        found = [a for a in found if name_contains.lower() in str(a.get("activityName", "")).lower()]
        more = more or len(found) > limit
    return {"rows": [g.activity_row(a) for a in found[:limit]], "more": more}


@tool
def get_activity(activity_id: Annotated[int, Field(gt=0)]) -> Any:
    """Le détail complet d'une activité (id donné par list_activities), sans les coordonnées GPS."""
    return g.clean(garmin.call(lambda c: c.get_activity(activity_id)))


@tool
def training_volume(
    start_date: Start = None,
    end_date: End = None,
    activity_type: Annotated[str, Field(description="Vide : toutes les activités")] = "running",
    group: Annotated[Literal["week", "month"], Field(description="Semaine (lundi) ou mois")] = "week",
) -> dict[str, Any]:
    """Volume par semaine ou par mois : séances, km, heures, allure et FC moyennes, plus longue sortie, charge.

    Couvre jusqu'à 4 ans par appel (12 dernières semaines par défaut) : l'outil pour comparer des blocs.
    Les périodes à zéro sont de vraies coupures. La première et la dernière peuvent être incomplètes.
    """
    start, end = g.period(start_date, end_date, 84, 1500)
    found, more = g.activities(garmin, start, end, activity_type or None, 5000)
    rows = g.volume([a for a in found if a.get("startTimeLocal")], start, end, group)
    return {"from": start.isoformat(), "to": end.isoformat(), "rows": rows, "truncated": more}


@tool
def get_sleep(start_date: Start = None, end_date: End = None, group: Group = "day") -> dict[str, Any]:
    """Sommeil : coucher, réveil, durée, phases, score, besoin. La date est celle du matin. 14 nuits par défaut, 400 max."""
    start, end = g.period(start_date, end_date, 14)
    answers = garmin.ranged(lambda c, a, b: c.get_daily_sleep_summaries(a, b), start, end)
    return table([r for a in answers for r in g.sleep_rows(a)], answers, start, end, group)


@tool
def get_hrv(start_date: Start = None, end_date: End = None, group: Group = "day") -> dict[str, Any]:
    """VFC (HRV) nocturne en ms : nuit, moyenne 7 jours, plage équilibrée, statut. 28 jours par défaut, 400 max."""
    start, end = g.period(start_date, end_date, 28)
    answers = garmin.ranged(lambda c, a, b: c.get_daily_hrv_summaries(a, b), start, end)
    return table([r for a in answers for r in g.hrv_rows(a)], answers, start, end, group)


@tool
def get_body_battery(start_date: Start = None, end_date: End = None, group: Group = "day") -> dict[str, Any]:
    """Body Battery : charge, décharge, plus haut et plus bas du jour. 14 jours par défaut, 400 max."""
    start, end = g.period(start_date, end_date, 14)
    answers = garmin.ranged(lambda c, a, b: c.get_daily_body_battery(a, b), start, end, 14)
    return table([r for a in answers for r in g.battery_rows(a)], answers, start, end, group)


@tool
def get_daily_summary(start_date: Start = None, end_date: End = None, group: Group = "day") -> dict[str, Any]:
    """FC de repos, stress, Body Battery et pas de chaque jour. 14 jours par défaut, 400 max."""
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
    """VO2 max estimée par Garmin. 90 jours par défaut, 400 max. Avec sport=all, group=day seulement."""
    if sport == "all" and group != "day":
        raise GarminError("Avec sport=all, utilise group=day : on ne moyenne pas deux sports ensemble.")
    start, end = g.period(start_date, end_date, 90)
    answers = garmin.ranged(lambda c, a, b: c.get_daily_vo2_max(a, b), start, end)
    return table([r for a in answers for r in g.vo2_rows(a, sport)], answers, start, end, group)


@tool
def get_weight(start_date: Start = None, end_date: End = None, group: Group = "day") -> dict[str, Any]:
    """Poids en kg, et masse grasse ou musculaire si la balance les donne. 90 jours par défaut, 400 max."""
    start, end = g.period(start_date, end_date, 90)
    answers = garmin.ranged(lambda c, a, b: c.get_weight_measurements(a, b), start, end)
    return table([r for a in answers for r in g.weight_rows(a)], answers, start, end, group)


@tool
def get_heart_rate_zones() -> Any:
    """Les zones de fréquence cardiaque réglées dans Garmin Connect, par sport."""
    return g.clean(garmin.call(lambda c: c.get_heart_rate_zones()))


@tool
def garmin_get(
    path: Annotated[str, Field(description="Chemin, par exemple /fitnessage-service/fitnessage/v2/2026-12-30")],
    params: dict[str, str] | None = None,
) -> Any:
    """Lecture d'un autre endpoint de l'API personnelle Garmin, quand aucun outil dédié ne convient."""
    if not re.fullmatch(r"/[\w./-]+", path, re.ASCII) or ".." in path:
        raise GarminError("Le chemin doit commencer par / et n'avoir ni « .. » ni paramètres : utilise params.")
    return g.clean(garmin.call(lambda c: c.get(path, params=params)))


# --------------------------------------------------------------------------- commandes


def setup() -> int:
    """Demande la clé sans l'afficher, la teste, puis l'enregistre pour toi seul."""
    target = Path(DEFAULT_API_KEY_FILE).expanduser()
    print(f"Crée ta clé ici : {g.KEY_PAGE}\nColle-la ci-dessous (rien ne s'affiche, c'est normal).")
    key = getpass.getpass("Clé API Garmin : ").strip()
    if not key or re.search(r"\s", key):
        print("Clé vide ou avec des espaces : rien n'a été enregistré.")
        return 1
    g.check_base_url()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        PersonalApiAuthenticator().obtain_token(key, force_refresh=True)
    except HttpError as e:
        print(f"{g.GarminHttpError(e)}\nRien n'a été enregistré.")
        return 1
    draft = target.with_name(target.name + ".new")
    draft.unlink(missing_ok=True)
    with os.fdopen(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(key)
    draft.replace(target)
    print(f"Clé valide, enregistrée dans {target}.\nEnsuite : garmin-mcp check")
    if "GARMIN_PERSONAL_API_KEY" in os.environ:
        print("Attention : la variable GARMIN_PERSONAL_API_KEY existe et passe avant ce fichier.")
    return 0


def check() -> int:
    """Interroge chaque endpoint. N'affiche aucune valeur : la sortie peut être partagée."""
    g.api_key()
    end = date.today()
    start = end - timedelta(days=6)
    tests: list[tuple[str, Callable[[Any], Any], Callable[[Any], list[Any]]]] = [
        ("Activités", lambda c: c.search_activities(limit=5), lambda a: g.rows_in(a, "activityList", "activities", "items", "data")),
        ("Sommeil", lambda c: c.get_daily_sleep_summaries(start, end), g.sleep_rows),
        ("VFC", lambda c: c.get_daily_hrv_summaries(start, end), g.hrv_rows),
        ("Body Battery", lambda c: c.get_daily_body_battery(start, end), g.battery_rows),
        ("Résumé quotidien", lambda c: c.get_daily_summaries(start, end), g.daily_rows),
        ("VO2 max", lambda c: c.get_daily_vo2_max(end - timedelta(days=30), end), lambda a: g.vo2_rows(a, "all")),
        ("Poids", lambda c: c.get_weight_measurements(end - timedelta(days=30), end), g.weight_rows),
        ("Zones FC", lambda c: c.get_heart_rate_zones(), lambda a: [a] if a else []),
    ]
    failed = 0
    for name, ask, read in tests:
        try:
            answer = garmin.call(ask)
        except GarminError as e:
            failed += 1
            print(f"ÉCHEC   {name} : {e}")
            continue
        rows = read(answer)
        if rows:
            fields = sorted({k for r in rows if isinstance(r, dict) for k in r}) if name not in ("Activités", "Zones FC") else []
            print(f"ok      {name} : {len(rows)} ligne(s)" + (f" [{', '.join(fields)}]" if fields else ""))
        else:
            print(f"vide    {name} : rien de reconnu. Structure reçue : {json.dumps(g.shape(answer), ensure_ascii=False)}")
    print("\nSortie sans valeurs personnelles. « vide » est normal si ta montre ne mesure pas cette donnée.")
    return 1 if failed else 0


def config() -> int:
    """Le bloc à coller dans claude_desktop_config.json, avec le chemin absolu de cette installation."""
    command = Path(sys.executable).parent / "garmin-mcp"
    print(json.dumps({"mcpServers": {"garmin": {"command": str(command)}}}, indent=2, ensure_ascii=False))
    return 0


def main() -> None:
    commands = {"setup": setup, "check": check, "config": config}
    args = sys.argv[1:]
    if not args:
        logging.getLogger("garmin_personal_api").setLevel(logging.WARNING)
        server.run()  # stdio : stdout est réservé aux messages MCP
        return
    if len(args) > 1 or args[0] not in commands:
        print("Usage : garmin-mcp [setup | check | config]\nSans argument : démarre le serveur (Claude le fait pour toi).")
        sys.exit(2)
    try:
        sys.exit(commands[args[0]]())
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as e:  # noqa: BLE001 - une commande affiche une phrase, pas une trace
        print(e if isinstance(e, GarminError) else f"Erreur inattendue ({type(e).__name__}) : {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
