"""Original pre-match Greek draw tickets and their confirmed results."""
from datetime import datetime, timedelta
import json
from pathlib import Path
import re

from inference.public_additions import qualifies
from inference.best_prices import qualifies_ticket

SEED = Path(__file__).with_name("greek_draw_picks.json")
PORTFOLIO = "study_greek_draw_price_2026_27"
FIELDS = ("fixtureId", "date", "homeTeam", "awayTeam", "odds", "modelProbability", "recordedAt")


def activity_row(pick):
    return {**pick, "id": PORTFOLIO + "|" + pick["fixtureId"], "league": "G1",
            "leagueLabel": "Super League grecque", "strategy": PORTFOLIO, "outcome": "draw",
            "outcomeLabel": "Match nul", "recommended": True, "stakeUnits": 1,
            "status": pick.get("status", "pending"), "profitUnits": pick.get("profitUnits")}


def draw_result(home_score, away_score, odds):
    if any(type(s) is not int or s < 0 for s in (home_score, away_score)):
        raise ValueError("Invalid Greek final score")
    won = home_score == away_score
    return dict(status="won" if won else "lost", actualScore=f"{home_score} - {away_score}",
                profitUnits=round(odds - 1, 8) if won else -1)


def stored_result(record):
    if record.get("result_status") not in {"won", "lost"}:
        return {}
    result = draw_result(record["actual_home_score"], record["actual_away_score"], record["selected_odds"])
    if result["status"] != record["result_status"]:
        raise ValueError("Greek final score and stored decision disagree")
    return result


def merge_public_picks(*groups):
    journal = {}
    seed = json.loads(SEED.read_text(encoding="utf-8"))
    for rows in (seed, *groups):
        for pick in rows:
            if "fixtureId" not in pick:
                # Earlier public snapshots used the kickoff and the club names as the identity.
                if any(pick["homeTeam"] == p["homeTeam"] and pick["awayTeam"] == p["awayTeam"]
                       and datetime.fromisoformat(pick["date"]) == datetime.fromisoformat(p["date"])
                       for p in seed):
                    continue
                raise ValueError("Unidentified Greek study fixture")
            row = {k: pick[k] for k in FIELDS}
            if "publishedQuote" in pick:
                q = pick["publishedQuote"]
                if datetime.fromisoformat(q["checkedAt"]) > datetime.fromisoformat(row["recordedAt"]) + timedelta(milliseconds=1):
                    raise ValueError("Invalid Greek study offer")
                row["publishedQuote"] = {k:q[k] for k in ("odds","bookmaker","books","checkedAt","source","referenceOdds")}
            if not re.fullmatch(r"espn:[0-9]+", row["fixtureId"]):
                raise ValueError("Invalid Greek study fixture ID")
            recorded, kickoff = (datetime.fromisoformat(row[k]) for k in ("recordedAt", "date"))
            if (recorded.utcoffset() is None or kickoff.utcoffset() is None or recorded >= kickoff
                    or not qualifies_ticket(qualifies, row)):
                raise ValueError("Invalid pre-match Greek draw selection")
            original = journal.setdefault(row["fixtureId"], row)
            if pick.get("status") in {"won", "lost"}:
                score = re.fullmatch(r"(\d+) - (\d+)", pick.get("actualScore", ""))
                if not score:
                    raise ValueError("Missing Greek final score")
                result = draw_result(int(score[1]), int(score[2]), original["odds"])
                if result["status"] != pick["status"] or original.get("actualScore", result["actualScore"]) != result["actualScore"]:
                    raise ValueError("Conflicting Greek result")
                original.update(result)
    return sorted(journal.values(), key=lambda p: (datetime.fromisoformat(p["date"]), p["fixtureId"]))
