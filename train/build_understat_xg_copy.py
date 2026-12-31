"""Rebuild the xG copy used by data_pipeline/understat_mirror.py. Manual tool, never run in CI.

Every public shot event is paired with the same shot in the archived Understat data
(same match, same minute, almost identical coordinates); a small gradient-boosted
model then learns Understat's value. Seasons 2023/24 to 2025/26 are used, so
2026/27 stays available as an untouched comparison.

    python train/build_understat_xg_copy.py --output xg.ubj
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from data_pipeline import understat_mirror as mirror

UNDERSTAT_SHOTS = mirror.BASE.replace("opta-latest", "understat-latest") + "understat_shots.parquet"
CODES = {"ENG": "EPL", "ESP": "La_liga", "GER": "Bundesliga", "ITA": "Serie_A", "FRA": "Ligue_1"}
PARTS = [("Bundesliga", 2023), ("Bundesliga", 2024), ("EPL", 2024)] + [(league, 2025) for league in CODES.values()]
PARAMS = dict(n_estimators=350, max_depth=6, learning_rate=.05, subsample=.8, colsample_bytree=.6,
              min_child_weight=20, random_state=42)


def understat_shots():
    import pyarrow.parquet as pq
    shots = pq.ParquetFile(mirror.RangeFile(UNDERSTAT_SHOTS), pre_buffer=True).read().to_pandas()
    shots = shots[shots["league_code"].isin(CODES) & shots["result"].ne("OwnGoal")].drop_duplicates("id")
    return pd.DataFrame(dict(
        league=shots["league_code"].map(CODES), season=shots["season"].astype(int), us_match=shots["match_id"],
        us_shot=shots["id"], minute=shots["minute"].astype(int), x=shots["x"].astype(float) * 100,
        y=shots["y"].astype(float) * 100, goal=shots["result"].eq("Goal"), target=shots["x_g"].astype(float)))


def load_part(part):
    league, season = part
    fixtures = mirror.load_fixtures(season)
    fixtures = fixtures[fixtures["competition"].eq(mirror.COMPETITIONS[league]) & fixtures["match_status"].eq("Played")]
    events = mirror.ordered_events(mirror.load_events(league, set(fixtures["match_id"]), season))
    keys, features = mirror.shot_frame(events)
    located = events.loc[keys.index, ["minute", "x", "y"]].add_prefix("shot_")
    return pd.concat([keys, located], axis=1).assign(league=league, season=season), features


def pair_matches(shots, reference):
    """Name-free identification: a match is recognised by its exact shot coordinates."""
    left = shots.assign(kx=shots["shot_x"].round(1), ky=shots["shot_y"].round(1), minute=shots["shot_minute"])
    right = reference.assign(kx=reference["x"].round(1), ky=reference["y"].round(1))
    common = left.merge(right, on=["league", "season", "minute", "kx", "ky"])
    votes = common.value_counts(["match_id", "us_match"]).reset_index(name="n")
    votes = votes[votes["n"] >= 5].drop_duplicates("match_id").drop_duplicates("us_match")
    return dict(zip(votes["match_id"], votes["us_match"]))


def pair_shots(shots, reference):
    shots = shots.assign(row=np.arange(len(shots)), us_match=shots["match_id"].map(pair_matches(shots, reference)))
    both = shots[["row", "us_match", "shot_minute", "shot_x", "shot_y", "goal"]].merge(
        reference[["us_match", "us_shot", "minute", "x", "y", "goal", "target"]], on="us_match", suffixes=("", "_us"))
    both["cost"] = ((both["shot_x"] - both["x"]).abs() + (both["shot_y"] - both["y"]).abs()
                    + 4 * both["goal"].ne(both["goal_us"]) + 2 * both["shot_minute"].ne(both["minute"]))
    both = both[(both["shot_minute"] - both["minute"]).abs().le(1) & both["cost"].le(14)].sort_values("cost")
    pairs = both.drop_duplicates("row").drop_duplicates("us_shot")
    return shots["row"].map(dict(zip(pairs["row"], pairs["target"]))).to_numpy(float)


def main():
    from xgboost import XGBRegressor
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with ThreadPoolExecutor(4) as pool:
        reference = pool.submit(understat_shots)
        parts = list(pool.map(load_part, PARTS))
        reference = reference.result()
    shots = pd.concat([p[0] for p in parts], ignore_index=True)
    features = pd.concat([p[1] for p in parts], ignore_index=True)
    target = pair_shots(shots, reference)
    kept = np.isfinite(target) & ~shots["penalty"].to_numpy()
    model = XGBRegressor(**PARAMS).fit(features[kept], target[kept])
    model.save_model(args.output)
    print({"shots": len(shots), "paired": int(np.isfinite(target).sum()), "trained_on": int(kept.sum()),
           "in_sample_correlation": round(float(np.corrcoef(model.predict(features[kept]), target[kept])[0, 1]), 4)})


if __name__ == "__main__":
    main()
