import argparse
import json
import sys
from pathlib import Path

import pandas as pd


SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.append(str(REPO_ROOT))

from inference.portfolio_presets import DEFAULT_PORTFOLIO_NAME, PORTFOLIO_PRESETS, PRODUCTION_PORTFOLIO_NAME, PRODUCTION_REFIT_TRAIN_MAX_SEASON
from inference.pooled_release import load_release_models
from data_pipeline.audit_club_coverage import audit_upcoming
from data_pipeline.market_data import normalize_team_name
from data_pipeline.understat_mirror import late_clubs
from inference.live_tracking import (
    TRACKING_COLUMNS,
    append_tracking_rows,
    build_tracking_rows,
    refresh_pending_fixture_dates_from_catalog,
)
from inference.kickoff_time import paris_timestamp
from inference.upcoming_portfolio_strategy import (
    DEFAULT_LIVE_TRAIN_MAX_SEASON,
    add_probability_columns,
    assign_flat_stakes,
    build_dataset_with_fixtures,
    dedupe_recommended_bets,
    load_current_team_registry,
    load_historical_team_rows,
    load_or_train_frozen_models,
    prepare_fixture_frame,
    score_strategy_rows,
)


DEFAULT_DATA_DIR = REPO_ROOT / "Data"
DEFAULT_FIXTURES_PATH = SCRIPT_DIR / "output" / "sportytrader_upcoming_portfolio_odds.csv"
DEFAULT_OUTPUT_ALL = SCRIPT_DIR / "output" / "upcoming_portfolio_predictions.csv"
DEFAULT_OUTPUT_BETS = SCRIPT_DIR / "output" / "upcoming_portfolio_bets.csv"
DEFAULT_OUTPUT_EXPLORER = SCRIPT_DIR / "output" / "upcoming_explorer_predictions.csv"
DEFAULT_TRACKING_LEDGER = SCRIPT_DIR / "output" / "live_portfolio_bet_log.csv"
DEFAULT_MODEL_CACHE_DIR = SCRIPT_DIR / "model_cache"
SPORTS_SOURCES = REPO_ROOT / "train" / "output" / "club_coverage_sources"

ALL_EXPORT_COLUMNS = [
    "portfolio_name",
    "fixture_id",
    "kickoff_utc",
    "date",
    "league",
    "team_name",
    "opponent_name",
    "strategy_name",
    "train_league",
    "bet_league",
    "selected_outcome",
    "selected_odds",
    "market_home_win_odds_open",
    "market_draw_odds_open",
    "market_away_win_odds_open",
    "pred_home_win",
    "pred_draw",
    "pred_away_win",
    "predicted_probability",
    "raw_model_probability",
    "market_probability",
    "edge",
    "value_score",
    "expected_value",
    "raw_expected_value",
    "probability_note",
    "train_max_season",
    "bet_is_market_favorite",
    "recommended_bet",
]

BET_EXPORT_COLUMNS = [
    "portfolio_name",
    "fixture_id",
    "kickoff_utc",
    "date",
    "league",
    "team_name",
    "opponent_name",
    "selected_outcome",
    "selected_odds",
    "predicted_probability",
    "raw_model_probability",
    "market_probability",
    "edge",
    "value_score",
    "expected_value",
    "raw_expected_value",
    "probability_note",
    "train_max_season",
    "strategy_names",
    "stake_eur",
    "max_total_exposure_eur",
    "potential_profit_eur_if_win",
]


def resolve_path(path: str) -> Path:
    candidate = Path(path)
    if candidate.is_absolute():
        return candidate
    return (Path.cwd() / candidate).resolve()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR))
    parser.add_argument("--fixtures-csv", default=str(DEFAULT_FIXTURES_PATH))
    parser.add_argument("--portfolio", default=DEFAULT_PORTFOLIO_NAME)
    parser.add_argument("--train-max-season", type=int, default=PRODUCTION_REFIT_TRAIN_MAX_SEASON)
    parser.add_argument("--bankroll-eur", type=float, default=50.0)
    parser.add_argument("--stake-fraction", type=float, default=0.02)
    parser.add_argument("--max-total-exposure-fraction", type=float, default=0.25)
    parser.add_argument("--output-all", default=str(DEFAULT_OUTPUT_ALL))
    parser.add_argument("--output-bets", default=str(DEFAULT_OUTPUT_BETS))
    parser.add_argument("--output-explorer", default=str(DEFAULT_OUTPUT_EXPLORER))
    parser.add_argument("--tracking-ledger", default=str(DEFAULT_TRACKING_LEDGER))
    parser.add_argument("--model-cache-dir", default=str(DEFAULT_MODEL_CACHE_DIR))
    parser.add_argument("--retrain-models", action="store_true")
    parser.add_argument(
        "--as-of",
        default="",
        help="Reference time used to reject fixtures whose kickoff already passed.",
    )
    return parser.parse_args()


def keep_fixtures_before_kickoff(fixtures: pd.DataFrame, as_of: str = "") -> pd.DataFrame:
    if fixtures.empty:
        return fixtures.copy()
    reference = paris_timestamp(as_of) if as_of else pd.Timestamp.now(tz="Europe/Paris")
    kickoffs = fixtures["date"].map(paris_timestamp)
    return fixtures.loc[kickoffs > reference].reset_index(drop=True)


def clubs_waiting_for_data(registry: pd.DataFrame, source_dir: Path = SPORTS_SOURCES) -> set[tuple[str, str]]:
    """Clubs whose latest finished match has not reached the replacement feed yet."""
    waiting: set[tuple[str, str]] = set()
    for path in source_dir.glob("*-*.json"):
        league = path.stem.rsplit("-", 1)[0]
        ids = late_clubs(json.loads(path.read_text(encoding="utf-8")))
        clubs = registry[registry["league"].eq(league) & registry["team_id"].astype(str).isin(ids)]
        waiting |= {(league, normalize_team_name(name)) for name in clubs["team_name"]}
    return waiting


def without_waiting_clubs(rows: pd.DataFrame, waiting: set[tuple[str, str]]) -> pd.DataFrame:
    """No sporting decision on an incomplete history. Odds-only rules are not affected."""
    if rows.empty or not waiting:
        return rows
    incomplete = [
        (league, normalize_team_name(home)) in waiting or (league, normalize_team_name(away)) in waiting
        for league, home, away in zip(rows["league"], rows["team_name"], rows["opponent_name"])
    ]
    if any(incomplete):
        print({"sporting_rows_waiting_for_latest_match_data": sum(incomplete)})
    return rows.loc[[not value for value in incomplete]].copy()


def ensure_tracking_ledger(path: Path) -> None:
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(columns=TRACKING_COLUMNS).to_csv(path, index=False)


def write_exports(
    scored: pd.DataFrame,
    bets: pd.DataFrame,
    *,
    output_all: Path,
    output_bets: Path,
) -> None:
    output_all.parent.mkdir(parents=True, exist_ok=True)
    output_bets.parent.mkdir(parents=True, exist_ok=True)

    for col in ALL_EXPORT_COLUMNS:
        if col not in scored.columns:
            scored[col] = pd.Series(dtype="object")
    scored[ALL_EXPORT_COLUMNS].to_csv(output_all, index=False)

    for col in BET_EXPORT_COLUMNS:
        if col not in bets.columns:
            bets[col] = pd.Series(dtype="object")
    bets[BET_EXPORT_COLUMNS].to_csv(output_bets, index=False)


def score_explorer_rows(
    future_df: pd.DataFrame,
    bundles: dict,
    strategies: list,
) -> pd.DataFrame:
    """Score every fixture with a sealed multiclass model, without applying bet filters."""
    league_bundles: dict[str, tuple[str, object]] = {}
    pooled_bundle: tuple[str, object] | None = None

    for strategy in strategies:
        bundle = bundles[strategy.name]
        if bundle.model_variant == "draw_binary":
            continue
        candidate = (strategy.name, bundle)
        league_bundles.setdefault(strategy.bet_league, candidate)
        if not bundle.train_league and pooled_bundle is None:
            pooled_bundle = candidate

    frames: list[pd.DataFrame] = []
    for league in future_df["league"].dropna().astype(str).drop_duplicates():
        source = league_bundles.get(league) or pooled_bundle
        if source is None:
            continue
        source_name, bundle = source
        league_df = future_df[future_df["league"] == league].copy()
        probabilities = bundle.model.predict_proba(league_df[bundle.feature_cols])
        league_df = add_probability_columns(league_df, probabilities)
        league_df["strategy_name"] = f"{source_name}:all_matches"
        league_df["train_league"] = bundle.train_league or "ALL"
        league_df["bet_league"] = league
        league_df["selected_outcome"] = ""
        league_df["selected_odds"] = pd.NA
        league_df["predicted_probability"] = probabilities.max(axis=1)
        league_df["raw_model_probability"] = league_df["predicted_probability"]
        league_df["market_probability"] = pd.NA
        league_df["edge"] = pd.NA
        league_df["value_score"] = pd.NA
        league_df["expected_value"] = pd.NA
        league_df["raw_expected_value"] = pd.NA
        league_df["probability_note"] = "sealed_multiclass_probabilities_before_filtering"
        league_df["train_max_season"] = bundle.train_max_season
        league_df["bet_is_market_favorite"] = False
        league_df["recommended_bet"] = False
        frames.append(league_df)

    if not frames:
        return pd.DataFrame(columns=ALL_EXPORT_COLUMNS)
    return pd.concat(frames, ignore_index=True).sort_values(
        ["date", "league", "team_name"]
    ).reset_index(drop=True)


def write_explorer_export(rows: pd.DataFrame, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    exported = rows.copy()
    for col in ALL_EXPORT_COLUMNS:
        if col not in exported.columns:
            exported[col] = pd.Series(dtype="object")
    exported[ALL_EXPORT_COLUMNS].to_csv(output, index=False)


def main() -> None:
    args = parse_args()
    try:
        strategies = PORTFOLIO_PRESETS[args.portfolio]
    except KeyError as exc:
        raise KeyError(f"Unknown portfolio preset: {args.portfolio}") from exc

    data_dir = str(resolve_path(args.data_dir))
    team_rows = load_historical_team_rows(data_dir)
    registry_rows = load_current_team_registry(data_dir)
    fixtures = prepare_fixture_frame(pd.read_csv(resolve_path(args.fixtures_csv)))
    fixture_count_before_kickoff_guard = len(fixtures)
    fixtures = keep_fixtures_before_kickoff(fixtures, args.as_of)
    rejected_started_fixtures = fixture_count_before_kickoff_guard - len(fixtures)
    if rejected_started_fixtures:
        print({"fixtures_rejected_after_kickoff": rejected_started_fixtures})
    tracking_ledger = resolve_path(args.tracking_ledger)
    ensure_tracking_ledger(tracking_ledger)
    existing_tracking = pd.DataFrame()
    if tracking_ledger.exists():
        existing_tracking = pd.read_csv(tracking_ledger)
        existing_tracking, refreshed_kickoffs = refresh_pending_fixture_dates_from_catalog(
            existing_tracking,
            fixtures,
        )
        if refreshed_kickoffs:
            existing_tracking.to_csv(tracking_ledger, index=False)
            print({"published_kickoff_times_refreshed": refreshed_kickoffs})
    dataset, future_match_ids = build_dataset_with_fixtures(team_rows, fixtures, registry_rows)

    if not future_match_ids:
        output_all = resolve_path(args.output_all)
        output_bets = resolve_path(args.output_bets)
        output_explorer = resolve_path(args.output_explorer)
        write_exports(
            pd.DataFrame(columns=ALL_EXPORT_COLUMNS),
            pd.DataFrame(columns=BET_EXPORT_COLUMNS),
            output_all=output_all,
            output_bets=output_bets,
        )
        if args.portfolio == PRODUCTION_PORTFOLIO_NAME:
            write_explorer_export(pd.DataFrame(), output_explorer)
        print(
            {
                "portfolio": args.portfolio,
                "train_max_season": args.train_max_season,
                "fixtures_scored": 0,
                "strategy_rows": 0,
                "recommended_bets": 0,
                "output_all": str(output_all),
                "output_bets": str(output_bets),
                "output_explorer": str(output_explorer),
            }
        )
        return

    cache_path = (
        resolve_path(args.model_cache_dir)
        / f"{args.portfolio}-through-{args.train_max_season}.pickle"
    )
    if args.portfolio == PRODUCTION_PORTFOLIO_NAME:
        bundles, model_source = load_release_models(strategies, train_max_season=args.train_max_season,
                                                   force_retrain=args.retrain_models)
    else:
        bundles, model_source = load_or_train_frozen_models(
            dataset, strategies, train_max_season=args.train_max_season,
            cache_path=cache_path, force_retrain=args.retrain_models,
        )
    future_df = dataset[dataset["match_id"].isin(future_match_ids)].copy()
    fixture_ids = fixtures.get("fixture_id", pd.Series("", index=fixtures.index)).astype(str)
    kickoff_times = fixtures.get("kickoff_utc", pd.Series("", index=fixtures.index)).astype(str)
    future_df["fixture_id"] = future_df["match_id"].map(dict(zip(future_match_ids, fixture_ids)))
    future_df["kickoff_utc"] = future_df["match_id"].map(dict(zip(future_match_ids, kickoff_times)))
    future_df = future_df.sort_values(["date", "league", "team_name"]).reset_index(drop=True)
    if args.portfolio == PRODUCTION_PORTFOLIO_NAME:
        audit_upcoming(team_rows, future_df, bundles,
                       resolve_path(args.output_all).with_name("upcoming_input_audit.json"))
    waiting = clubs_waiting_for_data(registry_rows)
    scored = without_waiting_clubs(score_strategy_rows(future_df, bundles, strategies), waiting)
    explorer_rows = without_waiting_clubs(score_explorer_rows(future_df, bundles, strategies), waiting)
    if args.portfolio == PRODUCTION_PORTFOLIO_NAME:
        from inference.private_observation import record_forecasts
        from inference.english_away_public import score_public_english
        from inference.bundesliga_draw_public import apply_filter
        from inference.bundesliga_observation import record_forecasts as record_private_bundesliga, persist as persist_private_bundesliga
        record_forecasts(scored)
        record_private_bundesliga(scored)
        persist_private_bundesliga()
        if 'league' in scored:
            # The retired English DRAW rule remains private.
            scored = scored.loc[scored['league'].eq('Bundesliga') & scored['selected_outcome'].eq('draw')].copy()
        scored = apply_filter(scored)
        english = score_public_english(resolve_path(args.fixtures_csv), fixtures, future_df,
                                       resolve_path(args.output_all).parent / 'english_public')
        from inference.public_additions import score_public_additions
        additions = score_public_additions(resolve_path(args.fixtures_csv), future_df,
                                           resolve_path(args.output_all).parent / 'public_additions')
        scored = pd.concat([scored, english, additions], ignore_index=True)
    if args.portfolio == PRODUCTION_PORTFOLIO_NAME:
        from inference.public_additions import select_public_bets
        from inference.best_prices import apply_prices, capture, utcnow
        from inference.english_away_public import fixed_unit_stakes
        scored = apply_prices(scored, capture(), utcnow())
        bets = select_public_bets(scored, existing_tracking, args.portfolio)
        bets = fixed_unit_stakes(bets, args.bankroll_eur * args.stake_fraction)
    else:
        bets = dedupe_recommended_bets(scored)
        bets = assign_flat_stakes(
            bets, bankroll_eur=args.bankroll_eur, stake_fraction=args.stake_fraction,
            max_total_exposure_fraction=args.max_total_exposure_fraction)

    output_all = resolve_path(args.output_all)
    output_bets = resolve_path(args.output_bets)
    output_explorer = resolve_path(args.output_explorer)
    scored["portfolio_name"] = args.portfolio
    bets["portfolio_name"] = args.portfolio
    write_exports(scored, bets, output_all=output_all, output_bets=output_bets)
    if args.portfolio == PRODUCTION_PORTFOLIO_NAME:
        explorer_rows["portfolio_name"] = args.portfolio
        write_explorer_export(explorer_rows, output_explorer)

    tracking_rows = build_tracking_rows(bets, portfolio_name=args.portfolio)
    append_tracking_rows(tracking_rows, tracking_ledger)

    print(
        {
            "portfolio": args.portfolio,
            "train_max_season": args.train_max_season,
            "fixtures_scored": int(future_df["match_id"].nunique()),
            "strategy_rows": int(len(scored)),
            "recommended_bets": int(len(bets)),
            "bankroll_eur": round(args.bankroll_eur, 2),
            "model_source": model_source,
            "model_cache": str(cache_path),
            "output_all": str(output_all),
            "output_bets": str(output_bets),
            "output_explorer": str(output_explorer),
            "tracking_ledger": str(tracking_ledger),
        }
    )
    if not bets.empty:
        print(
            bets[
                [
                    "date",
                    "league",
                    "team_name",
                    "opponent_name",
                    "selected_outcome",
                    "selected_odds",
                    "expected_value",
                    "edge",
                    "strategy_names",
                    "stake_eur",
                ]
            ].to_string(index=False)
        )


if __name__ == "__main__":
    main()
