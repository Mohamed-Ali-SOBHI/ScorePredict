from datetime import datetime
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from inference import greek_draw_results as results
from inference.greek_draw_journal import merge_public_picks
from inference.publication_policy import apply_publication_policy


class GreekResultsTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.fromisoformat("2026-11-28T20:45:00+01:00")
        self.pick = merge_public_picks()[0]
        self.record = dict(fixture_id=self.pick["fixtureId"], result_status="pending", selected_odds=3.5)
        self.board = pd.DataFrame([dict(result_event_id=self.record["fixture_id"][5:], status="FT",
                                        home_score=2, away_score=2)])
        for name, value in [("configuration", ("https://store.invalid", "test")),
                            ("requests.get", Mock(json=lambda: [self.record])),
                            ("fetch_scoreboard", self.board)]:
            stub = patch(f"inference.greek_draw_results.{name}", return_value=value)
            self.addCleanup(stub.stop)
            stub.start()

    def test_winner_recorded_once_and_kept_across_rebuilds(self):
        saved = dict(self.record, result_status="won", actual_home_score=2, actual_away_score=2)
        with patch.object(results.requests, "patch", return_value=Mock(json=lambda: [saved])) as update:
            published, warnings = results.settle_greek_results([self.pick], self.now)
            self.assertEqual(warnings, [])
            body = update.call_args.kwargs["json"]
            self.assertEqual((body["result_status"], body["realized_profit_units"]), ("won", 2.5))
            self.assertIn("result_status", update.call_args.kwargs["params"])
            again, _ = results.settle_greek_results(published, self.now)
            self.assertEqual(again, published)
            update.assert_called_once()
        ticket = published[0]
        self.assertEqual((ticket["actualScore"], ticket["odds"], ticket["recordedAt"]),
                         ("2 - 2", self.pick["odds"], self.pick["recordedAt"]))
        rebuilt = apply_publication_policy({"greekDrawStudy": merge_public_picks(published, [self.pick])})
        self.assertEqual(rebuilt["greekDrawStudy"], published)
        self.assertEqual(rebuilt["summary"]["settledLiveBets"], 0)

    def test_live_other_fixture_and_conflicting_scores_stay_pending(self):
        for board in [self.board.assign(status="UNCONFIRMED"), self.board.assign(result_event_id="9"),
                      pd.concat([self.board, self.board.assign(away_score=0)])]:
            with patch.object(results, "fetch_scoreboard", return_value=board), patch.object(results.requests, "patch") as update:
                published, _ = results.settle_greek_results([self.pick], self.now)
                self.assertEqual(published, [self.pick])
                update.assert_not_called()

    def test_restores_settled_loss_even_when_source_is_offline(self):
        self.record.update(result_status="lost", actual_home_score=1, actual_away_score=2)
        with patch.object(results, "fetch_scoreboard") as fetch, patch.object(results.requests, "patch") as update:
            published, _ = results.settle_greek_results([self.pick], self.now)
            self.assertEqual((published[0]["status"], published[0]["profitUnits"]), ("lost", -1))
            fetch.assert_not_called()
            update.assert_not_called()
