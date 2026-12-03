"""Score the published Ligue 1 home strategy with the frozen English odds model."""
from pathlib import Path
from datetime import datetime, timezone
import argparse,csv,gzip,hashlib,io,json,sys,importlib.util
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'paper_positive15'), str(ROOT)]
from run_paper import check_registration
from paper_models import Models
from inference.public_additions import STRATEGIES, qualifies
from inference.price_only_inputs import identify_price_candidates,price_frame


def main():
    import numpy as np
    import pandas as pd
    import requests,sklearn,xgboost
    from threadpoolctl import threadpool_limits
    parser=argparse.ArgumentParser();parser.add_argument('--catalog',required=True);parser.add_argument('--output',required=True)
    parser.add_argument('--price-only',action='store_true',help='Record that the odds worker ran during the Understat fallback')
    args=parser.parse_args();registration=check_registration()
    for module in [np,pd,sklearn,xgboost]:
        if module.__version__ != registration['runtime'][module.__name__]:
            raise ValueError('Frozen addition runtime changed: '+module.__name__)
    output=Path(args.output);capture=output.parent/datetime.now(timezone.utc).strftime('capture-%Y%m%dT%H%M%S%fZ');capture.mkdir(parents=True)
    # The frozen adapter owns a different data_pipeline package. Load only the
    # live transport helper by path, without replacing frozen feature modules.
    retry_spec=importlib.util.spec_from_file_location('live_http_retry',ROOT/'data_pipeline/http_retry.py')
    retry=importlib.util.module_from_spec(retry_spec);retry_spec.loader.exec_module(retry)
    url = 'https://www.football-data.co.uk/fixtures.csv'
    response = retry.get(url, headers={'User-Agent':'Mozilla/5.0 (ScorePredict)','X-Requested-With':'XMLHttpRequest'}, timeout=40)
    response.raise_for_status()
    (capture/'fixtures.gz').write_bytes(gzip.compress(response.content, mtime=0))
    metadata = {'fixtures': dict(url=url, retrieved_at_utc=datetime.now(timezone.utc).isoformat(),
                                 sha256=hashlib.sha256(response.content).hexdigest())}
    fixtures = csv.DictReader(io.StringIO(response.content.decode('utf-8-sig')))
    price_rows = [row for row in fixtures if row.get('Div') == 'F1']
    candidates,rejected=identify_price_candidates(price_rows,Path(args.catalog),pd.Timestamp.now(tz='UTC'))
    rows=[];audits=[]
    if candidates:
        models=Models()
        for fixture in candidates:
            now=pd.Timestamp.now(tz='UTC')
            identity,spec=next((k,v) for k,v in STRATEGIES.items() if v['league']==fixture['league'])
            if now<pd.Timestamp(spec['activated_at']):
                continue
            if now-pd.Timestamp(metadata['fixtures']['retrieved_at_utc'])>pd.Timedelta(minutes=30):raise ValueError('Addition quote capture expired')
            frame=price_frame(fixture['quotes']['B365'])
            audit=dict(mode='price_only_understat_outage' if args.price_only else 'price_only',sports_required=False)
            if frame['league'].iloc[0] != spec['train_league']:
                raise ValueError('Wrong frozen model league for public forecast')
            with threadpool_limits(limits=2):probs,vectors=models.score(frame,[spec['model']])
            if spec['model']!='local_price_only' or not all(c.startswith('market_') for c in vectors[spec['model']]):
                raise ValueError('Odds worker cannot score a sporting model')
            away,draw,home=map(float,probs[spec['model']][0]);o='draw' if spec['outcome']=='draw' else 'home'
            probability={'away':away,'draw':draw,'home':home}[o];quotes=fixture['quotes']['B365'];odds=quotes[o]
            market=(1/odds)/sum(1/v for v in quotes.values());selected=qualifies(probability,odds)
            rows.append(dict(fixture_id=fixture['production_fixture_id'],kickoff_utc=fixture['kickoff_utc'],league=fixture['league'],
                team_name=fixture['home_team'],opponent_name=fixture['away_team'],strategy_name=identity,train_league=spec['train_league'],bet_league=fixture['league'],
                selected_outcome=spec['outcome'],selected_odds=odds,predicted_probability=probability,raw_model_probability=probability,
                pred_home_win=home,pred_draw=draw,pred_away_win=away,
                market_home_win_odds_open=quotes['home'],market_draw_odds_open=quotes['draw'],market_away_win_odds_open=quotes['away'],
                market_probability=market,edge=probability-market,value_score=probability/market,
                expected_value=probability*odds*.98-1,raw_expected_value=probability*odds-1,
                probability_note='frozen_EPL_local_price_only_through2024__B365__ev2_haircut2',train_max_season=2024,
                bet_is_market_favorite=odds==min(quotes.values()),recommended_bet=spec['outcome'] if selected else ''))
            audits.append(dict(fixture=fixture,history=audit,strategy=identity,recorded_at_utc=now.isoformat(),selected=selected,
                               probabilities=dict(away=away,draw=draw,home=home),features=json.loads(vectors[spec['model']].to_json(orient='records'))[0]))
    pd.DataFrame(rows,columns=list(rows[0]) if rows else ['fixture_id']).to_csv(output,index=False)
    (capture/'audit.json').write_text(json.dumps(dict(sources=metadata,forecasts=audits,rejected=rejected,
        registration_sha256=hashlib.sha256((ROOT/'paper_positive15/registration.json').read_bytes()).hexdigest()),ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
    print({'addition_fixtures_scored':len(rows),'addition_recommendations':sum(bool(r['recommended_bet']) for r in rows)})


if __name__=='__main__':main()
