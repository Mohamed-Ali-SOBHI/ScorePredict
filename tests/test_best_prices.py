from datetime import datetime, timedelta, timezone
import unittest

import pandas as pd

from inference import best_prices as prices
from inference.greek_draw_pipeline import selections
from inference.greek_draw_journal import merge_public_picks
from inference.public_additions import ENGLAND_HOME, FRANCE_HOME
from inference.english_away_public import STRATEGY as ENGLAND_AWAY
from inference.publication_policy import public_row
from production.dashboard import DashboardService


class BestPricesTests(unittest.TestCase):
    now = datetime(2026, 11, 28, 10, tzinfo=timezone.utc)
    kickoff = "2026-11-28T14:30:00Z"

    def market(self, **changes):
        return dict(dict(league="Bundesliga", home="FSV Mainz 05", away="Union Berlin",
                         kickoff=self.kickoff, at=self.now.isoformat(), href="/cote/mainz-union-88",
                         offers=[dict(book="A", prices={"draw":4.6,"home_win":1.44}),
                                 dict(book="B", prices={"draw":4.8,"home_win":1.39})]), **changes)

    def offers(self, records, **changes):
        args = dict(league="Bundesliga",home="Mainz 05",away="Union Berlin",
                    kickoff=self.kickoff,outcome="draw",now=self.now)
        return prices.match_offers(records, **(args | changes))

    def test_best_named_offer_for_exact_fixture_and_selection(self):
        r=self.market()
        self.assertEqual([q['bookmaker'] for q in self.offers([r])],['B','A'])
        self.assertEqual(self.offers([r], outcome='home_win')[0]['bookmaker'],'A')
        self.assertFalse(self.offers([r],league='EPL'))
        self.assertFalse(self.offers([r],away='Schalke 04'))
        self.assertFalse(self.offers([r],kickoff="2026-11-28T14:31:00Z"))
        self.assertFalse(self.offers([r,r]))
        self.assertFalse(self.offers([r],now=self.now+timedelta(minutes=31)))
        self.assertFalse(self.offers([r],now=self.now-timedelta(minutes=1)))
        self.assertFalse(self.offers([r],now=datetime.fromisoformat(self.kickoff)))
        r['offers'].append(dict(book='B',prices={'draw':5}))
        self.assertEqual([q['bookmaker'] for q in self.offers([r])],['A'])

    def test_french_home_requires_three_complete_books_and_a_pre_match_publication(self):
        at = datetime(2026, 11, 28, 16, tzinfo=timezone.utc)
        kickoff = "2026-11-28T19:45:00Z"
        offers = [dict(book=b, prices=dict(home_win=h, draw=3.5, away_win=3.0))
                  for b, h in [('A', 2.05), ('B', 2.10), ('C', 2.20)]]
        record = self.market(league='Ligue_1', home='Nice', away='ESTAC Troyes', kickoff=kickoff,
                             at=at.isoformat(), offers=offers)
        row = dict(league='Ligue_1', strategy_name=FRANCE_HOME, team_name='Nice', opponent_name='Troyes',
                   kickoff_utc=kickoff, selected_outcome='home_win', selected_odds=2, predicted_probability=.5,
                   recommended_bet='')
        def score(books):
            return prices.apply_prices(pd.DataFrame([row]), [dict(record, offers=books)], at).iloc[0]
        self.assertFalse(score(offers[:2] + [dict(book='A', prices=offers[0]['prices']),
                         dict(book='D', prices={'home_win': 9}),
                         dict(book='E', prices=dict(home_win=9, draw=9, away_win=9))]).recommended_bet)
        selected = score(offers)
        self.assertEqual((selected.recommended_bet, selected.selected_odds), ('home_win', 2.20))
        ticket = dict(league='Ligue_1', strategy=FRANCE_HOME, odds=2.20, modelProbability=.5,
                      outcome='home_win', date=kickoff, recordedAt=at.isoformat(), **prices.public_quote(selected.probability_note))
        self.assertTrue(public_row(ticket))
        for override in [dict(recordedAt=kickoff), dict(recordedAt='2026-11-27T12:00:00Z'), dict(publishedQuote={}),
                         dict(outcome='draw'), dict(league='Serie_A')]:
            self.assertFalse(public_row(dict(ticket, **override)))

    def test_qualification_at_execution_and_immutable_model_inputs(self):
        row=dict(league="Bundesliga", selected_outcome="draw", team_name="Mainz 05", opponent_name="Union Berlin",
                 strategy_name="bundesliga_draw_4_00_10_00_nonfavorite_4__filter_original", recommended_bet="draw",
                 kickoff_utc=self.kickoff, selected_odds=4.50, predicted_probability=.30,market_probability=.20,
                 market_draw_odds_open=4.50, probability_note="sealed")
        original=pd.DataFrame([row])
        ticket=prices.apply_prices(original,[self.market()],self.now).iloc[0]
        self.assertEqual(ticket.selected_odds,4.8)
        self.assertEqual(ticket.market_draw_odds_open,4.50)
        self.assertEqual(ticket.predicted_probability,.30)
        self.assertAlmostEqual(ticket.expected_value,.44)
        self.assertEqual(prices.public_quote(ticket.probability_note)['publishedQuote']['referenceOdds'],4.50)
        self.assertEqual(original.iloc[0].selected_odds,4.50)
        over_cap = self.market(offers=[dict(book="A", prices={"draw":10.25}),dict(book="B", prices={"draw":9.80})])
        self.assertEqual(prices.apply_prices(original,[over_cap],self.now).iloc[0].selected_odds,10.25)
        self.assertFalse(prices.apply_prices(original,[],self.now).iloc[0].recommended_bet)
        low=self.market(offers=[dict(book="A",prices={"draw":3.4})])
        self.assertFalse(prices.apply_prices(original,[low],self.now).iloc[0].recommended_bet)
        original['recommended_bet']=""
        self.assertFalse(prices.apply_prices(original,[self.market()],self.now).iloc[0].recommended_bet)
        english=original.assign(league="EPL", strategy_name=ENGLAND_HOME, recommended_bet="home_win",
                                selected_outcome="home_win", predicted_probability=.8, selected_odds=1.4)
        self.assertAlmostEqual(prices.apply_prices(english,[self.market(league="EPL")],self.now).iloc[0].expected_value,.8*1.44*.98-1)

    def test_offer_can_create_a_selection_only_if_all_other_rules_pass(self):
        row = dict(league="Bundesliga", selected_outcome="draw", team_name="Mainz 05", opponent_name="Union Berlin",
                   strategy_name="bundesliga_draw_4_00_10_00_nonfavorite_4__filter_original",
                   kickoff_utc=self.kickoff, selected_odds=4.5, predicted_probability=.24,
                   market_probability=.19, recommended_bet="", eligible_before_ev=True)
        def evaluate(candidate, market):
            return prices.apply_prices(pd.DataFrame([candidate]), [market], self.now).iloc[0]
        best = evaluate(row, self.market())
        self.assertEqual(best.recommended_bet, "draw")  # .24 * 4.5 - 1 = 8%, but .24 * 4.8 - 1 = 15.2%.
        self.assertAlmostEqual(best.expected_value, .152)
        self.assertFalse(evaluate(dict(row, eligible_before_ev=False), self.market()).recommended_bet)
        self.assertFalse(evaluate(dict(row, market_probability=.22), self.market()).recommended_bet)
        for strategy, outcome, p, reference, offered in [
            (ENGLAND_HOME, "home_win", .60, 1.70, 1.78),
            (ENGLAND_AWAY, "away_win", .30, 3.50, 3.85),
        ]:
            english = dict(row, league="EPL", strategy_name=strategy, selected_outcome=outcome,
                           selected_odds=reference, predicted_probability=p, eligible_before_ev=False)
            market = self.market(league="EPL", offers=[dict(book="A", prices={outcome:offered})])
            ticket = evaluate(english, market)
            self.assertEqual(ticket.recommended_bet, outcome)
            self.assertTrue(public_row(dict(ticket, prediction_generated_at_utc=self.now.isoformat())))
            self.assertFalse(evaluate(dict(english, selected_odds=.99), market).recommended_bet)

    def test_greek_ledger_and_historical_price(self):
        row=dict(homeTeam="Volos NFC",awayTeam="Asteras Tripolis",fixtureId="espn:8",date=self.kickoff,prices=(2.5,3.3,2.65))
        market=self.market(league="G1",home="Volos Nps",away="Asteras Tripolis")
        pick=selections([row],[.4],self.now,[market])[0]
        self.assertEqual(pick['odds'],4.8)
        rescued = selections([row], [.30], self.now, [market])[0]
        self.assertIn(rescued, merge_public_picks([rescued]))
        self.assertFalse(selections([row],[.4],self.now,[]))
        again=selections([row],[.4],self.now,[self.market(league="G1",home="Volos Nps",away="Asteras Tripolis",
                                            offers=[dict(book="C",prices={"draw":5})])])[0]
        self.assertEqual(next(x for x in merge_public_picks([pick],[again]) if x['fixtureId']=="espn:8"),pick)
        old=dict(date=self.kickoff,league="EPL",homeTeam="Leeds",awayTeam="Coventry",outcome="home_win",odds=1.48)
        merged=DashboardService._merge_upcoming_predictions([dict(old,odds=1.52,publishedQuote={"bookmaker":"A"})],[old])
        self.assertEqual(merged[0]['odds'],1.48)
        self.assertNotIn('publishedQuote',merged[0])
