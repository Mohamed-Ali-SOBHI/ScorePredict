"""Understat-compatible league payload rebuilt from public match events.

Used only while Understat itself is unavailable. Matches captured from Understat
before the outage keep their original values; later matches are recomputed with
the same definitions (see docs/understat-mirror.md for the measured agreement):

* deep: completed open-play passes, crosses excluded, ending within 20 m of goal;
* ppda att/def: opponent completed open-play passes in their first 60 % of the
  pitch / own tackles, interceptions, challenges and fouls in the same area;
* xG: gradient-boosted copy of Understat's shot values, chained per possession;
* xpts and forecast: exact distribution of independent shots.

The module is self-contained so that the frozen English worker can load it by
path without replacing its sealed ``data_pipeline`` package.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import gzip
import io
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ARCHIVE = HERE / "understat_mirror" / "archive_2026.json.gz"
XG_MODEL = HERE / "understat_mirror" / "xg.ubj"
SEASON = 2026
BASE = "https://github.com/peteowen1/pannadata/releases/download/opta-latest/"
COMPETITIONS = {"EPL": "EPL", "Bundesliga": "Bundesliga", "La_liga": "La_Liga",
                "Serie_A": "Serie_A", "Ligue_1": "Ligue_1"}
TIMEZONES = {"EPL": "Europe/London", "Bundesliga": "Europe/Berlin", "La_liga": "Europe/Madrid",
             "Serie_A": "Europe/Rome", "Ligue_1": "Europe/Paris"}
MATCH_LENGTH = timedelta(minutes=125)
MAX_FEED_AGE = timedelta(days=4)
PENALTY_XG = 0.7612
SHOTS = (13, 14, 15, 16)
EVENT_TYPES = (1, 2, 3, 4, 7, 8, 12, 13, 14, 15, 16, 44, 45, 49, 50, 61, 74)
QUALIFIERS = (1, 2, 3, 5, 6, 9, 15, 22, 23, 24, 25, 26, 28, 29, 82, 107, 108, 124, 136, 154, 155, 160, 214)
SHOT_FLAGS = (15, 22, 23, 24, 25, 26, 29, 154, 108, 136, 214, 82, 160)


class MirrorUnavailable(RuntimeError):
    """The public event feed cannot safely replace Understat right now."""


class RangeFile(io.RawIOBase):
    """Seekable view of a public file: only the needed blocks are transferred."""

    def __init__(self, url):
        import requests
        self._session = requests.Session()
        self._session.headers["User-Agent"] = "ScorePredict"
        first = self._session.get(url, headers={"Range": "bytes=0-3"}, timeout=30)
        first.raise_for_status()
        if first.status_code != 206:
            raise MirrorUnavailable("Event feed does not support partial reads")
        self._url, self._position = first.url, 0
        self._size = int(first.headers["Content-Range"].split("/")[1])

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self._position

    def seek(self, offset, whence=0):
        self._position = {0: 0, 1: self._position, 2: self._size}[whence] + offset
        return self._position

    def read(self, size=-1):
        size = self._size - self._position if size < 0 else min(size, self._size - self._position)
        if size <= 0:
            return b""
        end = self._position + size - 1
        for attempt in range(3):
            response = self._session.get(self._url, headers={"Range": f"bytes={self._position}-{end}"}, timeout=60)
            if response.status_code == 206 and len(response.content) == size:
                self._position += size
                return response.content
        raise MirrorUnavailable("Truncated event feed block")

    def readinto(self, buffer):
        data = self.read(len(buffer))
        buffer[:len(data)] = data
        return len(data)


def _read_season(name, columns, season, match_ids=None):
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    label = f"{season}-{season + 1}"
    source = pq.ParquetFile(RangeFile(BASE + name + ".parquet"), pre_buffer=True)
    index = source.schema_arrow.names.index("season")
    tables = []
    for group in range(source.metadata.num_row_groups):
        stats = source.metadata.row_group(group).column(index).statistics
        if stats is not None and stats.has_min_max and not stats.min <= label <= stats.max:
            continue
        table = source.read_row_group(group, columns=columns)
        table = table.filter(pc.equal(table["season"], label))
        if match_ids is not None:
            table = table.filter(pc.is_in(table["match_id"], value_set=pa.array(sorted(match_ids))))
            table = table.filter(pc.is_in(table["type_id"], value_set=pa.array(EVENT_TYPES)))
            for q in QUALIFIERS:
                table = table.append_column(f"q{q}", pc.fill_null(
                    pc.match_substring(table["qualifier_json"], f'"{q}":'), False))
            table = table.drop(["qualifier_json"])
        if len(table):
            tables.append(table)
    if not tables:
        return pd.DataFrame(columns=columns)
    return pa.concat_tables(tables).to_pandas()


def load_fixtures(season=SEASON):
    columns = ["match_id", "match_status", "home_team_id", "away_team_id", "home_score", "away_score",
               "competition", "season", "local_date", "local_time"]
    return _read_season("opta_fixtures", columns, season)


def load_events(league, match_ids, season=SEASON):
    columns = ["match_id", "event_id", "type_id", "team_id", "minute", "second", "x", "y", "end_x", "end_y",
               "outcome", "period_id", "qualifier_json", "season"]
    return _read_season("events_" + COMPETITIONS[league], columns, season, match_ids)


def ordered_events(events):
    events = events[events["period_id"].isin([1, 2])].drop_duplicates(["match_id", "event_id", "type_id", "team_id"])
    events = events.sort_values(["match_id", "period_id", "minute", "second", "event_id"], kind="stable")
    return events.reset_index(drop=True)


def pressing(events):
    """Deep completions, passes allowed zone and defensive actions per match and team."""
    done = events["outcome"].eq(1)
    dead = events["q5"] | events["q6"] | events["q107"] | events["q124"]
    passes = events["type_id"].eq(1) & done & ~events["q2"] & ~dead
    distance = np.hypot((100 - events["end_x"]) * 1.05, (50 - events["end_y"]) * .68)
    fouls = events["type_id"].eq(4) & ~done
    frame = events[["match_id", "team_id"]].assign(
        deep=passes & distance.le(20),
        build=passes & events["x"].le(60),
        actions=(events["type_id"].isin([7, 8, 45]) | fouls) & events["x"].ge(40))
    return frame.groupby(["match_id", "team_id"])[["deep", "build", "actions"]].sum()


def shot_frame(events):
    """One row per shot, with the features used by the xG copy."""
    clock = events["minute"] * 60 + events["second"]
    previous = {}
    for lag in (1, 2):
        shifted = events.shift(lag)
        same = shifted["match_id"].eq(events["match_id"]) & shifted["period_id"].eq(events["period_id"])
        for column in ("type_id", "x", "y", "q2", "q155", "q1", "q3", "outcome"):
            previous[f"p{lag}_{column}"] = np.where(same, shifted[column].astype(float), np.nan)
        previous[f"p{lag}_us"] = np.where(same, shifted["team_id"].eq(events["team_id"]), np.nan)
        previous[f"p{lag}_dt"] = np.where(same, (clock - clock.shift(lag)).clip(0, 30), np.nan)
    context = pd.DataFrame(previous, index=events.index)
    mask = events["type_id"].isin(SHOTS) & ~events["q28"]
    shots, context = events[mask], context[mask]
    x = pd.DataFrame(index=shots.index)
    x["x"] = (100 - shots["x"]) * 1.05
    x["y"] = (shots["y"] - 50).abs() * .68
    x["dist"] = np.hypot(x["x"], x["y"])
    x["ang"] = np.arctan2(7.32 * x["x"], x["x"] ** 2 + x["y"] ** 2 - 3.66 ** 2)
    for q in SHOT_FLAGS:
        x[f"q{q}"] = shots[f"q{q}"].astype(int)
    x["lat"] = shots["y"] - 50
    x = pd.concat([x, context.astype(float)], axis=1)
    x["spd"] = np.hypot(shots["x"] - x["p1_x"], (shots["y"] - x["p1_y"]) * .68) / (x["p1_dt"] + 1)
    keys = shots[["match_id", "team_id", "event_id"]].assign(
        clock=clock[mask], penalty=shots["q9"].astype(bool), goal=shots["type_id"].eq(16))
    return keys, x


def shot_values(keys, features, model=None):
    if model is None:
        from xgboost import XGBRegressor
        model = XGBRegressor(n_jobs=2)
        model.load_model(XG_MODEL)
    values = np.clip(model.predict(features), .004, .97) if len(features) else np.array([])
    shots = keys.assign(xg=np.where(keys["penalty"], PENALTY_XG, values))
    same = shots["match_id"].eq(shots["match_id"].shift()) & shots["team_id"].eq(shots["team_id"].shift())
    new_chain = ~same | (shots["clock"] - shots["clock"].shift()).gt(3)
    shots["chain"] = new_chain.cumsum()
    return shots


def chained_xg(shots, include_penalties=True):
    """xG per (match, team). Two shots of one possession cannot both be worth a full goal."""
    kept = shots if include_penalties else shots[~shots["penalty"]]
    miss = np.log1p(-kept["xg"]).groupby([kept["match_id"], kept["team_id"], kept["chain"]]).sum()
    return (1 - np.exp(miss)).groupby(level=[0, 1]).sum().to_dict()


def outcome_probabilities(home, away):
    """Exact win/draw/loss distribution of independent shots."""
    def goals(values):
        result = np.array([1.0])
        for value in values:
            result = np.convolve(result, [1 - value, value])
        return result
    joint = np.outer(goals(home), goals(away))
    return float(np.tril(joint, -1).sum()), float(np.trace(joint)), float(np.triu(joint, 1).sum())


def match_statistics(events, home, away, model=None):
    """Understat-like values of both sides for one or more matches: {match_id: (home, away)}."""
    events = ordered_events(events)
    press = pressing(events)
    shots = shot_values(*shot_frame(events), model=model)
    by_team = dict(tuple(shots.groupby(["match_id", "team_id"])))
    total, open_play = chained_xg(shots), chained_xg(shots, False)
    press = {key: values for key, *values in press.itertuples()}
    empty = shots.iloc[:0]
    result = {}
    for match_id in events["match_id"].unique():
        teams = home[match_id], away[match_id]
        if any((match_id, team) not in press for team in teams):
            continue
        sides = [by_team.get((match_id, team), empty) for team in teams]
        chances = outcome_probabilities(*[s["xg"].to_numpy() for s in sides])
        values = []
        for own, other, win in ((0, 1, chances[0]), (1, 0, chances[2])):
            key = match_id, teams[own]
            deep, _, actions = press[key]
            values.append(dict(xG=round(float(total.get(key, 0)), 6), npxG=round(float(open_play.get(key, 0)), 6),
                               xpts=round(3 * win + chances[1], 4), deep=int(deep),
                               ppda=dict(att=int(press[(match_id, teams[other])][1]), **{"def": int(actions)}),
                               shots=len(sides[own]), goals=int(sides[own]["goal"].sum())))
        result[match_id] = values[0], values[1], chances
    return result


def own_goals(events):
    rows = events[events["type_id"].eq(16) & events["q28"] & events["period_id"].isin([1, 2])]
    return rows.drop_duplicates(["match_id", "event_id"]).groupby(["match_id", "team_id"]).size().to_dict()


def history_row(own, other, *, side, scored, missed, date):
    result = "w" if scored > missed else "l" if scored < missed else "d"
    return dict(h_a=side, xG=own["xG"], xGA=other["xG"], npxG=own["npxG"], npxGA=other["npxG"],
                ppda=own["ppda"], ppda_allowed=other["ppda"], deep=own["deep"], deep_allowed=other["deep"],
                scored=scored, missed=missed, xpts=own["xpts"], result=result, date=date,
                wins=int(result == "w"), draws=int(result == "d"), loses=int(result == "l"),
                pts={"w": 3, "d": 1, "l": 0}[result], npxGD=round(own["npxG"] - other["npxG"], 6))


def read_archive():
    return json.loads(gzip.decompress(ARCHIVE.read_bytes()))


def kickoff_utc(row, league):
    if not isinstance(row.local_date, str) or not isinstance(row.local_time, str):
        return None
    local = datetime.fromisoformat(f"{row.local_date[:10]} {row.local_time[:8]}")
    return local.replace(tzinfo=ZoneInfo(TIMEZONES[league])).astimezone(timezone.utc)


def pair_of(fixture):
    return str(fixture["h"]["id"]), str(fixture["a"]["id"])


def reversed_results(dates, schedule):
    """Archived results whose venue Understat had swapped (first and return legs exchanged)."""
    done = {pair_of(f) for f in dates if f["isResult"] is True}
    played = {pair for pair, row in schedule.items() if row.match_status == "Played"}
    return {pair for pair in done if pair not in played and pair[::-1] in played - done}


def club_schedule(fixtures, clubs):
    return {(clubs[r.home_team_id], clubs[r.away_team_id]): r for r in fixtures.itertuples()
            if r.home_team_id in clubs and r.away_team_id in clubs}


def build_payload(league, archive, fixtures, events, now, *, clubs, model=None):
    """Merge genuine archived matches with rebuilt ones. Never overwrite the former."""
    payload = json.loads(json.dumps(dict(teams=archive["teams"], dates=archive["dates"])))
    schedule = club_schedule(fixtures, clubs)
    swapped = reversed_results(payload["dates"], schedule)
    pending = [f for f in payload["dates"] if f["isResult"] is not True]
    home = {schedule[k].match_id: schedule[k].home_team_id for k in schedule}
    away = {schedule[k].match_id: schedule[k].away_team_id for k in schedule}
    computed = match_statistics(events, home, away, model=model) if len(events) else {}
    own = own_goals(events) if len(events) else {}
    late, rebuilt = [], 0
    for fixture in pending:
        if pair_of(fixture)[::-1] in swapped:  # the return leg is swapped as well
            fixture["h"], fixture["a"] = fixture["a"], fixture["h"]
        ids = pair_of(fixture)
        row = schedule.get(ids)
        if row is None:
            raise MirrorUnavailable(f"{league}: scheduled match missing from the event feed: {ids}")
        kickoff = kickoff_utc(row, league)
        if kickoff is not None:
            fixture["datetime"] = kickoff.strftime("%Y-%m-%d %H:%M:%S")
        else:
            kickoff = datetime.fromisoformat(fixture["datetime"]).replace(tzinfo=timezone.utc)
        played = row.match_status == "Played"
        if not played and not (kickoff + MATCH_LENGTH < now < kickoff + MAX_FEED_AGE):
            continue  # upcoming, in play, or postponed without a new date
        values = computed.get(row.match_id) if played else None
        if values is not None:
            goals = int(float(row.home_score)), int(float(row.away_score))
            # An own goal is recorded for the team that concedes it.
            seen = (values[0]["goals"] + own.get((row.match_id, row.away_team_id), 0),
                    values[1]["goals"] + own.get((row.match_id, row.home_team_id), 0))
            if seen != goals:
                values = None
        if values is None:
            late.extend(dict(team_id=team, kickoff=kickoff.isoformat()) for team in ids)
            continue
        first, second, chances = values
        fixture.update(isResult=True, goals=dict(h=str(goals[0]), a=str(goals[1])),
                       xG=dict(h=str(first["xG"]), a=str(second["xG"])),
                       forecast=dict(zip("wdl", (str(round(c, 4)) for c in chances))))
        for team, mine, other, side, scored, missed in ((ids[0], first, second, "h", *goals),
                                                       (ids[1], second, first, "a", *goals[::-1])):
            payload["teams"][team]["history"].append(
                history_row(mine, other, side=side, scored=scored, missed=missed, date=fixture["datetime"]))
        rebuilt += 1
    for team in payload["teams"].values():
        team["history"].sort(key=lambda h: h["date"])
    payload["mirror"] = dict(source=BASE, archive_captured_at=archive["captured_at"], built_at=now.isoformat(),
                             rebuilt_matches=rebuilt, late=late)
    return payload


def feed_age(now):
    import requests
    response = requests.get(BASE + "bus_manifest.json", headers={"User-Agent": "ScorePredict"}, timeout=30)
    response.raise_for_status()
    produced = datetime.fromisoformat(response.json()["produced_at_utc"].replace("Z", "+00:00"))
    if produced.tzinfo is None:
        produced = produced.replace(tzinfo=timezone.utc)
    return now - produced


def league_payload(league, season, now=None):
    """Return an Understat-shaped payload, or raise MirrorUnavailable."""
    now = now or datetime.now(timezone.utc)
    if int(season) != SEASON or league not in COMPETITIONS:
        raise MirrorUnavailable(f"No verified club archive for {league} {season}")
    try:
        if feed_age(now) > MAX_FEED_AGE:
            raise MirrorUnavailable("The public event feed is stale")
        document = read_archive()
        clubs = document["clubs"]
        fixtures = load_fixtures(SEASON)
        fixtures = fixtures[fixtures["competition"].eq(COMPETITIONS[league])]
        archive = document["leagues"][league]
        schedule = club_schedule(fixtures, clubs)
        known = {pair_of(f) for f in archive["dates"] if f["isResult"] is True}
        known |= {pair[::-1] for pair in reversed_results(archive["dates"], schedule)}
        todo = {row.match_id for pair, row in schedule.items() if row.match_status == "Played" and pair not in known}
        events = load_events(league, todo) if todo else pd.DataFrame()
        return build_payload(league, archive, fixtures, events, now, clubs=clubs)
    except MirrorUnavailable:
        raise
    except Exception as error:  # Any surprise in the feed keeps the price-only fallback.
        raise MirrorUnavailable(f"{league}: {type(error).__name__}: {error}") from error


def late_clubs(payload, before=None):
    """Clubs whose latest finished match is not rebuilt yet (optionally before a cutoff)."""
    rows = (payload.get("mirror") or {}).get("late", [])
    return {str(r["team_id"]) for r in rows
            if before is None or datetime.fromisoformat(r["kickoff"]) + timedelta(hours=2) <= before}
