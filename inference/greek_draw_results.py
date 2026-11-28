"""Settle the separate Greek draw journal by its ESPN event IDs."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

from inference.espn_results import fetch_scoreboard
from inference.greek_draw_journal import PORTFOLIO, draw_result, merge_public_picks, stored_result
from inference.supabase_prediction_store import configuration, request_headers


def settle_greek_results(published, now, minimum_elapsed_minutes=105, timeout=30):
    journal = merge_public_picks(published)
    due = {p["fixtureId"]: p for p in journal if p.get("status") not in {"won", "lost"}
           and datetime.fromisoformat(p["date"]) + timedelta(minutes=minimum_elapsed_minutes) <= now}
    if not due:
        return journal, []
    url, key = configuration()
    if not url or not key:
        raise ValueError("Greek result tracking requires the permanent ledger")
    endpoint = url + "/rest/v1/prediction_history"
    headers = request_headers(key)
    fields = "fixture_id,result_status,selected_odds,actual_home_score,actual_away_score"
    response = requests.get(endpoint, headers=headers, timeout=timeout, params={
        "portfolio_name": "eq." + PORTFOLIO, "fixture_id": "in.(" + ",".join(due) + ")", "select": fields})
    response.raise_for_status()
    warnings = []
    by_day = {}
    records = response.json()
    for missing in due.keys() - {record["fixture_id"] for record in records}:
        warnings.append(f"Missing permanent Greek ticket {missing}")
    for record in records:
        pick = due[record["fixture_id"]]
        if record["selected_odds"] != pick["odds"]:
            raise ValueError("Greek opening ticket differs from the permanent ledger")
        final = stored_result(record)
        if final:
            pick.update(final)
        elif record["result_status"] in {"pending", "pending_data_refresh", "unmatched"}:
            day = datetime.fromisoformat(pick["date"]).astimezone(ZoneInfo("Europe/Paris")).date().isoformat()
            by_day.setdefault(day, []).append(pick)
    for day, picks in by_day.items():
        try:
            board = fetch_scoreboard("G1", day, timeout_seconds=timeout)
        except (OSError, ValueError) as error:
            warnings.append(f"Greek scoreboard {day}: {type(error).__name__}")
            continue
        for pick in picks:
            # ESPN verified this very competition and its home/away order before publication.
            fixture = board[board["result_event_id"].eq(pick["fixtureId"].split(":")[1])]
            if fixture.empty or not fixture["status"].eq("FT").all():
                continue
            scores = fixture[["home_score", "away_score"]].drop_duplicates()
            if len(scores) != 1:
                warnings.append(f"Conflicting Greek scores for {pick['fixtureId']}")
                continue
            home, away = map(int, scores.iloc[0])
            result = draw_result(home, away, pick["odds"])
            outcome = "draw" if home == away else "home_win" if home > away else "away_win"
            updated = requests.patch(endpoint, headers={**headers, "Prefer": "return=representation"},
                params={"snapshot_key": "eq." + PORTFOLIO + "|" + pick["fixtureId"],
                        "result_status": "in.(pending,pending_data_refresh,unmatched)", "select": fields},
                json=dict(result_status=result["status"], actual_home_score=home, actual_away_score=away,
                          actual_outcome=outcome, actual_result={"draw":"d","home_win":"w","away_win":"l"}[outcome],
                          realized_profit_units=result["profitUnits"], match_found=True), timeout=timeout)
            updated.raise_for_status()
            saved = updated.json()
            if saved:
                pick.update(stored_result(saved[0]))
    return journal, warnings
