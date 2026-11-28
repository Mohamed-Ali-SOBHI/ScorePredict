"""Verified pre-match inputs for the English price model used in England and France."""
import csv
from datetime import datetime

import numpy as np
import pandas as pd

from data_pipeline.market_data import normalize_team_name
from train.make_dataset import add_market_implied_features

PRICE_LEAGUES = {'E0': 'EPL', 'F1': 'Ligue_1'}
FRENCH_SCHEDULE_ALIASES = {'le mans fc': 'le mans', 'paris sg': 'paris saint germain',
                           'psg': 'paris saint germain', 'estac troyes': 'troyes'}


def schedule_name(value, league):
    name = normalize_team_name(value)
    return FRENCH_SCHEDULE_ALIASES.get(name, name) if league == 'Ligue_1' else name


def price_frame(quotes):
    odds = [quotes[key] for key in ('home', 'draw', 'away')]
    if not np.isfinite(odds).all() or not (np.asarray(odds) > 1).all():
        raise ValueError('A complete same-bookmaker odds triplet is required')
    frame = pd.DataFrame([dict(zip(
        ['market_home_win_odds_open', 'market_draw_odds_open', 'market_away_win_odds_open'], odds))])
    frame['league'] = 'EPL'  # Select the frozen English ensemble, including when applied to France.
    return add_market_implied_features(frame)


def identify_price_candidates(fixtures, catalog_path, now):
    """Cross-check two existing sources, without pretending to have Understat IDs."""
    with catalog_path.open(encoding='utf-8-sig') as stream:
        catalog = list(csv.DictReader(stream))
    candidates, rejected = [], []
    for row in fixtures:
        league = PRICE_LEAGUES.get(row.get('Div'))
        if league is None:
            continue
        tag = dict(home=row.get('HomeTeam'), away=row.get('AwayTeam'))
        try:
            day = datetime.strptime(row['Date'], '%d/%m/%Y').date()
            home, away = [schedule_name(row[k], league) for k in ('HomeTeam', 'AwayTeam')]
            matches = [c for c in catalog if c.get('league') == league
                       and c.get('schedule_source') == 'sportytrader_jsonld_utc'
                       and c.get('fixture_id') and c.get('kickoff_utc')
                       and schedule_name(c['home_team'], league) == home
                       and schedule_name(c['away_team'], league) == away
                       and abs((pd.Timestamp(c['kickoff_utc']).date() - day).days) <= 1]
            if len(matches) != 1:
                raise ValueError('canonical_schedule_missing_or_ambiguous')
            cat = matches[0]
            kickoff = pd.Timestamp(cat['kickoff_utc'])
            if kickoff.tzinfo is None:
                raise ValueError('kickoff_timezone_missing')
            if not pd.Timedelta(minutes=5) <= kickoff - now <= pd.Timedelta(hours=24):
                raise ValueError('outside_5min_24h_window')
            # Football-Data's fixture clock is UK local time. Require agreement,
            # instead of replacing the previous independent schedule check silently.
            provider_time = pd.Timestamp(f"{day} {row['Time']}").tz_localize('Europe/London')
            if abs(provider_time - kickoff) > pd.Timedelta(minutes=1):
                raise ValueError('independent_schedule_disagreement')
            quotes = {key: float(row['B365' + suffix]) for key, suffix in
                      [('home', 'H'), ('draw', 'D'), ('away', 'A')]}
            price_frame(quotes)  # Validate before the model sees any input.
            candidates.append(dict(fixture_id=cat['fixture_id'], production_fixture_id=cat['fixture_id'],
                                   league=league, home_team=cat['home_team'], away_team=cat['away_team'],
                                   kickoff_utc=kickoff.isoformat(), schedule_source=cat['schedule_source'],
                                   quotes={'B365': quotes}))
        except (KeyError, ValueError, TypeError) as error:
            rejected.append(dict(**tag, reason=str(error)))
    if len({c['fixture_id'] for c in candidates}) != len(candidates):
        raise ValueError('Duplicate eligible price-only fixture')
    return candidates, rejected
