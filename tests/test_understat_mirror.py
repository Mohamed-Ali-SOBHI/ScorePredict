from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd
import requests

from data_pipeline import scrapper
from data_pipeline import understat_mirror as mirror
from inference.best_prices import is_prudent
from inference.predict_upcoming_portfolio import clubs_waiting_for_data, without_waiting_clubs
from production.understat_fallback import availability

NOW = datetime(2026, 11, 10, 12, tzinfo=timezone.utc)
CLUBS = {"ho": "1", "ao": "2"}


def event(number, team, kind, x=50., y=50., end_x=np.nan, end_y=np.nan, outcome=1, period=1, minute=None, **flags):
    row = dict(match_id="m", event_id=number, type_id=kind, team_id=team, minute=number if minute is None else minute,
               second=0, x=x, y=y, end_x=end_x, end_y=end_y, outcome=outcome, period_id=period)
    return row | {f"q{q}": bool(flags.get(f"q{q}")) for q in mirror.QUALIFIERS}


def match_events():
    return pd.DataFrame([
        event(1, "ho", 1, 40, 50, 90, 50),                    # deep completion, also a build-up pass
        event(2, "ho", 1, 80, 50, 90, 50, q2=True),           # cross: excluded
        event(3, "ho", 1, 80, 50, 90, 50, outcome=0),         # missed: excluded
        event(4, "ho", 1, 70, 50, 80.9, 50),                  # 20.06 m from goal: too far
        event(5, "ho", 1, 60, 50, 65, 50),                    # on the 60 % line: counted
        event(6, "ho", 1, 61, 50, 65, 50),
        event(7, "ho", 1, 30, 50, 35, 50, q107=True),         # throw-in
        event(8, "ao", 7, 40, 50, outcome=0), event(9, "ao", 8, 41), event(10, "ao", 45, 90),
        event(11, "ao", 4, 50, outcome=0), event(12, "ao", 4, 50, outcome=1),  # only the offender counts
        event(13, "ao", 7, 39.9),
        event(20, "ho", 16, 88.5, 50, q9=True, period=2),     # penalty scored
        event(21, "ao", 1, 20, 20, 25, 25, period=2),
    ])


def fixture(done, date, home="1", away="2", number="9"):
    return dict(id=number, isResult=done, h=dict(id=home, title="Home"), a=dict(id=away, title="Away"),
                goals=dict(h=None, a=None), xG=dict(h=None, a=None), datetime=date)


def feed(status="Played", score=(1, 0), date="2026-11-08", clock="15:30:00", home="ho", away="ao", match="m"):
    return dict(match_id=match, match_status=status, home_team_id=home, away_team_id=away,
                home_score=str(score[0]), away_score=str(score[1]), local_date=date, local_time=clock)


def archive(dates, history=()):
    return dict(captured_at="2026-11-01T21:00:00+00:00", dates=dates,
                teams={"1": dict(id="1", title="Home", history=list(history)), "2": dict(id="2", title="Away", history=[])})


class Model:
    def predict(self, features):
        return np.full(len(features), .1)


class MirrorTests(unittest.TestCase):
    def build(self, dates, rows, events=None, now=NOW, league="Bundesliga", **kw):
        events = match_events() if events is None else events
        return mirror.build_payload(league, archive(dates, **kw), pd.DataFrame(rows), events, now, clubs=CLUBS, model=Model())

    def test_understat_definitions_and_payload_shape(self):
        payload = self.build([fixture(False, "2026-11-07 14:30:00")], [feed()])
        home, away = (payload["teams"][k]["history"][0] for k in "12")
        self.assertEqual((home["deep"], away["deep"]), (1, 0))
        self.assertEqual(away["ppda"], {"att": 2, "def": 4})
        self.assertEqual(home["ppda_allowed"], away["ppda"])
        self.assertEqual((home["xG"], home["npxG"], home["result"], home["pts"]), (mirror.PENALTY_XG, 0, "w", 3))
        self.assertAlmostEqual(home["xpts"], round(3 * mirror.PENALTY_XG + 1 - mirror.PENALTY_XG, 4))
        played = payload["dates"][0]
        self.assertEqual((played["isResult"], played["goals"], played["datetime"]),
                         (True, {"h": "1", "a": "0"}, "2026-11-08 14:30:00"))  # rescheduled, Berlin -> UTC
        self.assertEqual(set(home), {"h_a", "xG", "xGA", "npxG", "npxGA", "ppda", "ppda_allowed", "deep", "deep_allowed",
                                     "scored", "missed", "xpts", "result", "date", "wins", "draws", "loses", "pts", "npxGD"})

    def test_genuine_understat_values_are_never_recomputed(self):
        original = {"date": "2026-10-20 18:00:00", "xG": 9.99}
        done = fixture(True, "2026-10-20 18:00:00")
        payload = self.build([done], [feed(date="2026-10-20")], history=[original])
        self.assertEqual(payload["teams"]["1"]["history"], [original])
        self.assertEqual(payload["mirror"]["rebuilt_matches"], 0)

    def test_wrong_score_or_missing_events_mark_both_clubs_late(self):
        for rows, events in ([feed(score=(2, 0))], None), ([feed()], pd.DataFrame()), ([feed(status="Fixture")], None):
            payload = self.build([fixture(False, "2026-11-08 14:30:00")], rows, events)
            self.assertEqual(mirror.late_clubs(payload), {"1", "2"})
            self.assertIs(payload["dates"][0]["isResult"], False)
            self.assertEqual(payload["teams"]["1"]["history"], [])
            # The English model only uses matches finished 72 hours before kickoff.
            self.assertEqual(mirror.late_clubs(payload, NOW - timedelta(hours=72)), set())

    def test_own_goal_counts_for_the_opponent(self):
        events = pd.concat([match_events(), pd.DataFrame([event(30, "ho", 16, 5, 50, period=2, q28=True)])])
        payload = self.build([fixture(False, "2026-11-08 14:30:00")], [feed(score=(1, 1))], events)
        self.assertEqual(payload["mirror"]["rebuilt_matches"], 1)
        self.assertEqual(payload["teams"]["1"]["history"][0]["result"], "d")

    def test_old_postponed_match_does_not_block_a_club_forever(self):
        payload = self.build([fixture(False, "2026-11-01 14:30:00")], [feed(status="Fixture", date="2026-11-01")])
        self.assertEqual(mirror.late_clubs(payload), set())

    def test_swapped_venue_is_not_counted_twice(self):
        dates = [fixture(True, "2026-10-20 18:00:00"), fixture(False, "2027-03-06 14:00:00", "2", "1", "10")]
        rows = [feed(date="2026-10-20", home="ao", away="ho"), feed("Fixture", date="2027-03-07", match="n")]
        payload = self.build(dates, rows)
        self.assertEqual(payload["mirror"]["rebuilt_matches"], 0)
        self.assertEqual((payload["dates"][1]["h"]["id"], payload["dates"][1]["isResult"]), ("1", False))

    def test_unknown_match_refuses_the_whole_league(self):
        with self.assertRaises(mirror.MirrorUnavailable):
            self.build([fixture(False, "2026-11-08 14:30:00", "1", "3")], [feed()])

    def test_shots_of_one_possession_and_result_distribution(self):
        keys = pd.DataFrame(dict(match_id="m", team_id="ho", event_id=[1, 2, 3], clock=[10, 12, 60],
                                 penalty=False, goal=False))
        shots = mirror.shot_values(keys, pd.DataFrame(dict(a=[1, 2, 3])), SimpleNamespace(predict=lambda f: np.full(len(f), .5)))
        self.assertAlmostEqual(mirror.chained_xg(shots)[("m", "ho")], .75 + .5)
        self.assertEqual(tuple(round(v, 6) for v in mirror.outcome_probabilities([.5], [.5])), (.25, .5, .25))
        self.assertEqual(mirror.outcome_probabilities([], []), (0, 1, 0))

    def test_stale_feed_and_other_seasons_are_refused(self):
        with patch.object(mirror, "feed_age", return_value=timedelta(days=5)):
            with self.assertRaisesRegex(mirror.MirrorUnavailable, "stale"):
                mirror.league_payload("EPL", 2026)
        with self.assertRaises(mirror.MirrorUnavailable):
            mirror.league_payload("EPL", 2027)

    def test_real_archive_is_complete(self):
        document = mirror.read_archive()
        self.assertEqual(len(document["clubs"]), 96)
        games = {name: len(data["dates"]) for name, data in document["leagues"].items()}
        self.assertEqual(games, {"EPL": 380, "La_liga": 380, "Serie_A": 380, "Bundesliga": 306, "Ligue_1": 306})
        self.assertEqual(sum(f["isResult"] is True for d in document["leagues"].values() for f in d["dates"]), 444)


class IntegrationTests(unittest.TestCase):
    payload = {"teams": {"1": {"id": "1", "title": "Home", "history": []}}, "dates": [], "mirror": {"rebuilt_matches": 3, "late": []}}

    def test_scraper_prefers_understat_and_uses_the_mirror_on_maintenance(self):
        page = Mock(raise_for_status=Mock(), json=Mock(side_effect=requests.exceptions.JSONDecodeError("html", "", 0)))
        with tempfile.TemporaryDirectory() as folder, patch("data_pipeline.http_retry.get", return_value=page), \
                patch.object(mirror, "league_payload", return_value=self.payload) as replacement, \
                patch.object(scrapper, "_current_registry_titles", return_value={}):
            self.assertIn("1", scrapper.get_league_data("EPL", "2026", source_snapshot_dir=folder))
            saved = json.loads((Path(folder) / "EPL-2026.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["mirror"]["rebuilt_matches"], 3)
            page.json = Mock(return_value={"teams": self.payload["teams"], "dates": []})
            scrapper.get_league_data("EPL", "2026", source_snapshot_dir=folder)
            self.assertNotIn("mirror", json.loads((Path(folder) / "EPL-2026.json").read_text(encoding="utf-8")))
        replacement.assert_called_once()

    def test_probe_is_normal_only_when_every_league_is_covered(self):
        down = Mock(side_effect=requests.exceptions.ConnectionError("down"))
        health = availability(2026, down, mirror=lambda league, season: self.payload)
        self.assertEqual(health["mode"], "normal")
        self.assertEqual({s["source"] for s in health["sources"]}, {"event_mirror"})

        def partial(league, season):
            if league == "La_liga":
                raise mirror.MirrorUnavailable("missing")
            return self.payload
        self.assertEqual(availability(2026, down, mirror=partial)["mode"], "price_only")

    def test_only_sporting_rows_of_late_clubs_are_held_back(self):
        registry = pd.DataFrame([dict(league="Bundesliga", season=2026, team_id="117", team_name="Bayern Munich")])
        rows = pd.DataFrame([dict(league="Bundesliga", team_name="Augsburg", opponent_name="Bayern Munich"),
                             dict(league="Bundesliga", team_name="Mainz 05", opponent_name="Freiburg")])
        with tempfile.TemporaryDirectory() as folder:
            document = {"mirror": {"late": [dict(team_id="117", kickoff="2026-11-08T14:30:00+00:00")]}}
            (Path(folder) / "Bundesliga-2026.json").write_text(json.dumps(document), encoding="utf-8")
            waiting = clubs_waiting_for_data(registry, Path(folder))
        self.assertEqual(without_waiting_clubs(rows, waiting)["team_name"].tolist(), ["Mainz 05"])
        self.assertEqual(len(without_waiting_clubs(rows, set())), 2)

    def test_prudence_filter(self):
        self.assertTrue(is_prudent(.30, .24, 4.2))
        self.assertFalse(is_prudent(.2812, .2504, 3.8))   # half the gap is worth +1 % only
        self.assertFalse(is_prudent(.754, .636, 1.40))
        self.assertFalse(is_prudent(float("nan"), .3, 3))
        self.assertFalse(is_prudent(.4, None, 3))


if __name__ == "__main__":
    unittest.main()
