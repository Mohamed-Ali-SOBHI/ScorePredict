// Pure dashboard contract checks: no browser, network, or production-data mutation.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('production/static/assets/app.js', 'utf8');
const section = (start, end) => source.slice(source.indexOf(start), source.indexOf(end));
const nodes = new Map();
const node = selector => {
  if (!nodes.has(selector)) nodes.set(selector, {textContent:'', innerHTML:'', hidden:false, addEventListener(){}, setAttribute(){}, classList:{add(){},remove(){}}});
  return nodes.get(selector);
};
const context = vm.createContext({Intl, Date, $:node, document:{querySelectorAll:()=>[]}});
vm.runInContext(`
  ${fs.readFileSync("production/static/assets/team-crests.js", "utf8").replace("window.ScorePredictCrests", "const TEAM_CRESTS")}
  ${section('const MATCH_TIMEZONE', 'function setText(')}
  const integer=new Intl.NumberFormat('fr-FR');
  const decimal=new Intl.NumberFormat('fr-FR',{maximumFractionDigits:2});
  const decimalOne=new Intl.NumberFormat('fr-FR',{minimumFractionDigits:1,maximumFractionDigits:1});
  const percent=new Intl.NumberFormat('fr-FR',{style:'percent',maximumFractionDigits:0});
  ${section('function setText(', 'function publicationIsFresh(')}
  ${section('function futurePublishedPredictions(', 'function formatDate(')}
  ${section('function formatDate(', 'function formatFullDate(')}
  ${section('function escapeHtml(', 'function predictionMarkup(')}
  ${section('function predictionMarkup(', 'function resetNoPickCopy(')}
  ${section('function resultLabel(', 'function renderCumulativeChart(')}
  ${section('function renderStrategies(', '// Public results are calculated')}
  ${section('function currentSeasonData(', 'function renderPerformance(')}
`, context);
const evaluate = code => vm.runInContext(code, context);
evaluate(`
  const weekend = Array.from({length:6}, (_, i) => ({
    id:String(i), homeTeam:'Home ' + i, awayTeam:'Away ' + i, odds:4, stakeEur:2.5,
    modelProbability:.28, date:new Date(Date.now()+36*3600000).toISOString(),
    outcomeLabel:'Match nul', recommended:true, earlyPublished:true, status:'pending'
  }));
  const published = {meta:{}, summary:{upcomingBets:6, scoredFixtures:5}, predictions:weekend, activity:weekend};
  renderTracking(published);
`);
assert.equal(evaluate('isValidPayload(published)'),true);
assert.equal(evaluate('isValidPayload({...published,predictions:weekend.slice(1)})'),false);
assert.equal(evaluate('futurePublishedPredictions(published).length'),6);
assert.equal(node('#tracking-pending').textContent,'6');
assert.equal((node('#result-list').innerHTML.match(/class="result-row"/g)||[]).length,6);
assert.equal(evaluate(`futurePublishedPredictions({predictions:[{date:'2026-11-21T15:00:00Z',earlyPublished:true}]}, Date.parse('2026-11-19T15:00:00Z')).length`), 1);
assert.equal(evaluate(`futurePublishedPredictions({predictions:[{date:'2026-11-21T15:00:00Z'}]}, Date.parse('2026-11-19T15:00:00Z')).length`), 0);
assert.equal(evaluate(`visibleUpcoming({date:'2026-10-25T22:29:59Z'}, Date.parse('2026-10-24T22:30:00Z'))`), true);
assert.equal(evaluate(`visibleUpcoming({date:'2026-10-25T22:30:00Z'}, Date.parse('2026-10-24T22:30:00Z'))`), false);
assert.equal(evaluate(`visibleUpcoming({date:'2026-03-29T23:29:59Z'}, Date.parse('2026-03-28T23:30:00Z'))`), true);
assert.equal(evaluate(`visibleUpcoming({date:'2026-03-29T23:30:00Z'}, Date.parse('2026-03-28T23:30:00Z'))`), false);
assert.equal(evaluate(`visibleUpcoming({date:'invalid'})`), false);
evaluate(`
  const base=Date.now()+3600000;
  const activity=[0,5,6,6,6].map((days,i)=>({id:String(i),date:new Date(base+days*86400000).toISOString(),recommended:true,status:'pending',homeTeam:'Home',awayTeam:'Away',outcomeLabel:'Match nul'}));
  const fixture={activity,summary:{},tracking:{pending:5,verified:0},performance:{live:{}}};
  renderTracking(fixture);
`);
assert.equal(node('#tracking-pending').textContent, '1');
assert.equal(node('#tracking-verified').textContent, '0');
assert.equal(nodes.has('#archived-decisions'), false);
assert.equal(nodes.has('#archived-list'), false);
assert.equal((node('#result-list').innerHTML.match(/class="result-row"/g)||[]).length,1);
evaluate(`
  fixture.activity[0].status='won'; fixture.activity[0].actualScore='2 - 2';
  fixture.tracking={verified:1,won:1,lost:0}; fixture.performance.live={roi:3.3,profitUnits:3.3};
  renderTracking(fixture);
`);
assert.equal(node('#tracking-pending').textContent,'0');
assert.equal(node('#live-return').textContent,'+330,0 %');
assert.match(node('#result-list').innerHTML, /final-score">2 - 2/);
evaluate(`historyFilter='pending'; renderHistory();`);
assert.match(node('#result-list').innerHTML, /Aucune décision/);
evaluate(`historyFilter='settled'; renderHistory();`);
assert.match(node('#result-list').innerHTML, /Gagné/);
evaluate(`
  fixture.activity.push({id:'past',date:new Date(base-7*86400000).toISOString(),recommended:true,status:'pending',homeTeam:'Past',awayTeam:'Match'});
  fixture.activity.push({id:'tomorrow',date:new Date(base+43200000).toISOString(),recommended:true,status:'pending',homeTeam:'Tomorrow',awayTeam:'Match'});
  historyFilter='all'; renderTracking(fixture);
`);
assert.match(node('#result-list').innerHTML, /Past/);
assert.match(node('#result-list').innerHTML, /Tomorrow/);
assert.equal((node('#result-list').innerHTML.match(/class="result-row"/g)||[]).length,3);
evaluate(`
  const clock=Date.parse('2026-09-07T15:00:00Z');
  const choice={id:'choice',league:'Bundesliga',homeTeam:'Home',awayTeam:'Away',recommended:true,date:'2026-09-07T15:00:00Z',outcomeLabel:'Match nul'};
  const lifecycle={predictions:[choice],activity:[]};
`);
assert.equal(evaluate('matchCards(lifecycle,clock-1).length'),1);
assert.equal(evaluate('matchCards(lifecycle,clock)[0].started'),true);
evaluate(`lifecycle.predictions=[]; lifecycle.activity=[{...choice,id:'ledger',status:'pending'}];`);
assert.equal(evaluate('matchCards(lifecycle,clock+3600000).length'),1);
evaluate(`lifecycle.activity[0].status='lost'; lifecycle.activity[0].actualScore='1 - 4';`);
assert.equal(evaluate('matchCards(lifecycle,clock+3*3600000)[0].actualScore'),'1 - 4');
assert.equal(evaluate('matchCards(lifecycle,clock+86400000).length'),0);
evaluate(`lifecycle.predictions=[choice];`);
assert.equal(evaluate('matchCards(lifecycle,clock+86400000).length'),0);
evaluate(`lifecycle.predictions=[{...choice,date:'2026-09-12T15:00:00Z'}]; lifecycle.activity=[];`);
assert.equal(evaluate('matchCards(lifecycle,clock).length'),0);
evaluate(`
  const historyFixture=Array.from({length:18},(_,i)=>({...choice,id:String(i),date:new Date(clock-i*86400000).toISOString(),status:'lost',profitUnits:-1}));
  historyRows=historyFixture; historyFilter='all'; historyLimit=8; renderHistory();
`);
assert.equal((node('#result-list').innerHTML.match(/class="result-row"/g)||[]).length,8);
assert.equal(node('#history-more').hidden,false);
evaluate('historyLimit=24; renderHistory();');
assert.equal((node('#result-list').innerHTML.match(/class="result-row"/g)||[]).length,18);
assert.equal(node('#history-more').hidden,true);
assert.match(node('#result-list').innerHTML,/août 2026/);
assert.equal(evaluate('liveRoiPoints(historyFixture,18,-1).length'),18);
assert.equal(evaluate('liveRoiPoints(historyFixture.slice(0,1),1,-1).length'),0);
assert.equal(evaluate('liveRoiPoints(historyFixture.slice(0,8),18,-1).length'),0);
assert.equal(evaluate('liveRoiPoints(historyFixture,18,.2).length'),0);
const upcomingCard = evaluate('predictionMarkup({...choice, odds:3.7, stakeEur:2.5, modelProbability:.31})');
assert.doesNotMatch(upcomingCard, /Choix publié|estimate-explanation|Comprendre cette estimation/);
assert.match(upcomingCard, /Match nul/);
assert.match(upcomingCard, /Indice du modèle/);
assert.doesNotMatch(evaluate('followedMatchMarkup({...choice,status:"pending"})'), /Choix publié/);
assert.doesNotMatch(evaluate('followedMatchMarkup({...choice,started:true,status:"pending",actualScore:"9 - 9"})'), /9 - 9/);
assert.match(evaluate('predictionMarkup({...choice,modelProbability:null})'), /Indice du modèle<\/dt><dd>—<\/dd>/);
console.log('Dashboard client: 36 assertions passed.');
evaluate(`
  const seasonFixture={meta:{currentSeason:2025},summary:{liveReturn:100},performance:{metrics:{betCount:530,roi:.9}},predictions:[],activity:[
    {...choice,id:'old',date:'2026-05-12T13:00:00Z',status:'won',profitUnits:90},
    {...choice,id:'one',date:'2026-09-01T13:00:00Z',status:'lost',profitUnits:-1},
    {...choice,id:'two',date:'2026-09-02T13:00:00Z',status:'won',profitUnits:3},
    {...choice,id:'two',date:'2026-09-02T13:00:00Z',status:'won',profitUnits:3},
    {...choice,id:'void',date:'2026-09-03T13:00:00Z',status:'void',profitUnits:0},
    {...choice,id:'future',date:'2026-09-13T13:00:00Z',status:'pending',profitUnits:0}]};
  const seasonResult=currentSeasonData(seasonFixture,Date.parse('2026-09-12T12:00:00Z'));
`);
assert.equal(evaluate('seasonResult.meta.currentSeason'),2026);
assert.equal(evaluate('seasonResult.performance.metrics.betCount'),2);
assert.equal(evaluate('seasonResult.performance.metrics.roi'),1);
assert.equal(evaluate('seasonResult.performance.metrics.maxDrawdown'),-1);
assert.equal(evaluate('seasonResult.performance.monthly.length'),1);
assert.equal(evaluate('seasonResult.activity.length'),4);
assert.equal(evaluate('currentSeasonData({...seasonFixture,activity:[]}).performance.metrics.roi'),null);
assert.equal(evaluate('currentSeasonData({...seasonFixture,activity:[{...seasonFixture.activity[1],profitUnits:null}]}).performance.metrics.roi'),null);
console.log('Current season: 8 assertions passed.');

evaluate(`lifecycle.activity=[{...choice,historicalOnly:true,status:'pending'}]; lifecycle.predictions=[];`);
assert.equal(evaluate('matchCards(lifecycle,clock+3600000).length'),0);
evaluate(`lifecycle.predictions=[{...choice,historicalOnly:true}];`);
assert.equal(evaluate('futurePublishedPredictions(lifecycle,clock-1).length'),0);
console.log('Publication policy: archived tickets are excluded from active lists.');

const studyPick = {date:'2026-11-28T18:00:00Z', homeTeam:'Home', awayTeam:'Away', odds:3.5,
  recordedAt:'2026-11-27T23:00:00Z', modelProbability:0.34};
context.studyData = {predictions:[], activity:[], greekDrawStudy:[studyPick, studyPick]};
const studyTime = Date.parse('2026-11-28T12:00:00Z');
assert.equal(evaluate(`matchCards(studyData,${studyTime}).length`), 1);
assert.match(evaluate(`compactMatchMarkup(matchCards(studyData,${studyTime})[0])`), /Super League grecque/);
assert.equal(evaluate(`currentSeasonData(studyData,${studyTime}).performance.metrics.betCount`), 0);
assert.equal(evaluate("matchCards(studyData, Date.parse('2026-11-27T22:59:00Z')).length"), 0);
assert.equal(evaluate("matchCards(studyData, Date.parse('2026-11-28T18:00:00Z'))[0].started"), true);
assert.equal(evaluate("matchCards(studyData, Date.parse('2026-11-28T23:00:00Z')).length"), 0);
context.settledGreek = {...studyPick, status:'won', actualScore:'2 - 2', profitUnits:2.5};
const greekCard = evaluate("compactMatchMarkup(matchCards({predictions:[],greekDrawStudy:[settledGreek]},Date.parse('2026-11-28T20:19:00Z'))[0])");
assert.match(greekCard,/Gagné/);
assert.match(greekCard,/2 - 2/);
const greekRule = {league:'G1', outcome:'draw', id:'study_greek_draw_price_2026_27', label:'Grèce · match nul'};
context.greekAccounting = {predictions:[], meta:{publicStrategies:[greekRule]}, activity:[
  {...context.settledGreek, league:'G1', outcome:'draw', outcomeLabel:'Match nul', recommended:true, strategy:greekRule.id},
  {...studyPick, league:'G1', homeTeam:'Other', outcome:'draw', recommended:true, strategy:greekRule.id, status:'pending'}
]};
const greekSeason = evaluate("currentSeasonData(greekAccounting, Date.parse('2026-11-28T21:00:00Z'))");
assert.equal(greekSeason.performance.metrics.betCount, 1);
assert.equal(greekSeason.performance.live.roi, 2.5);
assert.equal(greekSeason.performance.strategies[0].profit, 2.5);
assert.match(evaluate("resultMarkup(greekAccounting.activity[0])"), /2 - 2/);

evaluate(`
  const archivedTicket={...choice,id:'archived-italian',homeTeam:'AC Milan',awayTeam:'Atalanta',league:'Serie_A',
    date:new Date(Date.now()+3600000).toISOString(),status:'pending',historicalOnly:true,odds:6.3};
  const archivedFixture={activity:[archivedTicket],summary:{},tracking:{verified:0,won:0,lost:0},performance:{live:{}}};
  historyFilter='all'; renderTracking(archivedFixture);
`);
assert.equal(node('#tracking-pending').textContent,'0');
assert.doesNotMatch(node('#result-list').innerHTML,/AC Milan/);
evaluate(`historyFilter='pending'; renderHistory();`);
assert.doesNotMatch(node('#result-list').innerHTML,/AC Milan/);
evaluate(`
  archivedTicket.date=new Date(Date.now()-3600000).toISOString();
  historyFilter='all'; renderTracking(archivedFixture);
`);
assert.doesNotMatch(node('#result-list').innerHTML,/AC Milan/);
evaluate(`
  archivedTicket.status='lost'; archivedTicket.actualScore='1 - 0'; archivedTicket.profitUnits=-1;
  const archivedResult=currentSeasonData(archivedFixture);
  historyFilter='settled'; renderTracking(archivedResult);
`);
assert.doesNotMatch(node('#result-list').innerHTML,/AC Milan/);
assert.equal(node('#tracking-verified').textContent,'0');
assert.equal(node('#tracking-lost').textContent,'0');
assert.equal(node('#live-return').textContent,'—');
assert.equal(evaluate('archivedFixture.activity[0].profitUnits'),-1);
assert.equal(evaluate('archivedResult.activity.length'),0);
console.log('Archived Italian ticket: absent from public history and totals, source retained.');

// Strategy totals use the same deduplicated, settled public tickets as the main chart.
assert.equal(evaluate('seasonResult.performance.strategies[0].bets'),2);
assert.equal(evaluate('seasonResult.performance.strategies[0].profit'),2);
assert.equal(evaluate('seasonResult.performance.strategies[0].roi'),1);
assert.equal(evaluate('seasonResult.performance.strategies[1].bets'),0);
assert.equal(evaluate('seasonResult.performance.strategies[1].profit'),0);
assert.equal(evaluate('seasonResult.performance.strategies[1].roi'),null);
evaluate(`
  const englishTicket={...choice,league:'EPL',outcome:'away_win',outcomeLabel:'Victoire extérieure',
    strategy:'epl_away_logit_strict_2026_10_18',id:'english',date:'2026-09-05T13:00:00Z',status:'lost',profitUnits:-1};
  const mixedResult=currentSeasonData({...seasonFixture,activity:[...seasonFixture.activity,englishTicket,
    {...englishTicket}, {...englishTicket,id:'pending-epl',date:'2026-09-06T13:00:00Z',status:'pending',profitUnits:0},
    {...englishTicket,id:'archived-epl',date:'2026-09-07T13:00:00Z',historicalOnly:true,profitUnits:100}]},Date.parse('2026-09-12T12:00:00Z'));
  renderStrategies(mixedResult.performance.strategies);
`);
assert.equal(evaluate('mixedResult.performance.strategies[1].bets'),1);
assert.equal(evaluate('mixedResult.performance.strategies[1].profit'),-1);
assert.equal(evaluate('mixedResult.performance.strategies[1].roi'),-1);
assert.equal(evaluate('mixedResult.performance.strategies.reduce((sum,row)=>sum+row.profit,0)'),evaluate('mixedResult.performance.metrics.profit'));
assert.match(node('#strategy-list').innerHTML,/Rendement : −100,0 %/);
assert.match(node('#strategy-list').innerHTML,/1 pari terminé/);
evaluate('renderStrategies(seasonResult.performance.strategies);');
assert.match(node('#strategy-list').innerHTML,/0 paris terminés · Rendement : —/);
evaluate(`
  const unknownResult=currentSeasonData({...seasonFixture,activity:[{...englishTicket,profitUnits:null}]},Date.parse('2026-09-12T12:00:00Z'));
`);
assert.equal(evaluate('unknownResult.performance.strategies[1].bets'),1);
assert.equal(evaluate('unknownResult.performance.strategies[1].profit'),null);
assert.equal(evaluate('unknownResult.performance.strategies[1].roi'),null);
console.log('Strategy gains: settled counts, duplicates, pending, archived, losses and missing values verified.');

// Two Bundesliga models share a league/outcome but each published ticket belongs to one strategy.
evaluate(`
  const promotedData={...seasonFixture,meta:{publicStrategies:[
    {league:'Bundesliga',outcome:'draw',label:'Original',excludeStrategyIds:['public_bundesliga_xgb_2026_10_25']},
    {id:'public_bundesliga_xgb_2026_10_25',league:'Bundesliga',outcome:'draw',label:'XGBoost'},
    {id:'public_epl_home_price_2026_10_25',league:'EPL',outcome:'home_win',label:'Domicile'},
  ]},activity:[
    {...choice,id:'original',date:'2026-10-26T12:00:00Z',league:'Bundesliga',outcome:'draw',strategy:'original',status:'won',profitUnits:3},
    {...choice,id:'xgb',homeTeam:'Another club',date:'2026-10-27T12:00:00Z',league:'Bundesliga',outcome:'draw',strategy:'public_bundesliga_xgb_2026_10_25',status:'lost',profitUnits:-1},
    {...choice,id:'home',date:'2026-10-28T12:00:00Z',league:'EPL',outcome:'home_win',outcomeLabel:'Victoire domicile',strategy:'public_epl_home_price_2026_10_25',status:'won',profitUnits:2},
  ]};
  const promotedResult=currentSeasonData(promotedData,Date.parse('2026-10-30T12:00:00Z'));
`);
assert.equal(evaluate('promotedResult.performance.strategies[0].bets'),1);
assert.equal(evaluate('promotedResult.performance.strategies[0].profit'),3);
assert.equal(evaluate('promotedResult.performance.strategies[1].bets'),1);
assert.equal(evaluate('promotedResult.performance.strategies[2].profit'),2);
assert.equal(evaluate('promotedResult.performance.strategies.reduce((s,r)=>s+r.profit,0)'),4);
assert.equal(evaluate('promotedResult.performance.metrics.profit'),4);

// The feature is chronological, never a settled or already-started match.
evaluate(`
  const featureNow=Date.parse('2026-10-31T10:00:00Z');
  const featureFixture=[
    {id:'later',date:'2026-10-31T18:00:00Z',status:'pending'},
    {id:'started',date:'2026-10-31T09:00:00Z',status:'pending'},
    {id:'next',date:'2026-10-31T12:00:00Z',status:'pending'},
    {id:'settled',date:'2026-10-31T11:00:00Z',status:'won'},
  ];
  const highlighted=featuredMatches(featureFixture,featureNow);
`);
assert.equal(evaluate('highlighted[0].id'),'next');
assert.equal(evaluate('highlighted.filter(r=>r.featured).length'),1);
assert.equal(evaluate('new Set(highlighted.map(r=>r.id)).size'),4);
assert.equal(evaluate('featuredMatches(featureFixture,featureNow+86400000).some(r=>r.featured)'),false);
assert.equal(evaluate('crestMarkup("Unknown team")'),'');
assert.doesNotMatch(evaluate('predictionMarkup({...choice,homeTeam:"<script>bad</script>"})'),/<script>/);
console.log('Chronological feature: verified.');

const daily = evaluate("dailyBalances([{date:'2026-10-01T21:30:00Z',value:-1},{date:'2026-10-01T22:30:00Z',value:2},{date:'2026-10-02T12:00:00Z',value:1}])");
assert.deepEqual(Array.from(daily, d => [d.day,d.opening,d.value,d.count]), [
  ['2026-10-01',0,-1,1], ['2026-10-02',-1,1,2],
]);
for (const values of [[0],[-1],[3],[-7.05,5.02],[.12,-.02]]) {
  const ticks = evaluate('balanceTicks('+JSON.stringify(values)+')');
  assert.ok(ticks.includes(0) && ticks[0] <= Math.min(...values) && ticks.at(-1) >= Math.max(...values));
}

// A fresh offer is attached to the exact published outcome and kickoff, including the Greek study.
evaluate(`
  const quoteClock = Date.parse('2026-11-28T10:00:00Z');
  const quotePick = {league:'EPL',outcome:'home_win',homeTeam:'Leeds',awayTeam:'Coventry City',
    date:'2026-11-28T15:00:00Z',odds:1.48,outcomeLabel:'Victoire domicile'};
  const newPrice = {...quotePick,odds:1.44,bookmaker:'Betclic',checkedAt:'2026-11-28T09:50:00Z'};
  const offered = matchCards({predictions:[quotePick],currentOffers:[newPrice]},quoteClock)[0];
`);
assert.equal(evaluate('offered.odds'),1.48);
assert.equal(evaluate('offered.currentOffer.odds'),1.44);
assert.match(evaluate('compactMatchMarkup(offered)'),/Betclic/);
assert.equal(evaluate("matchCards({predictions:[quotePick],currentOffers:[{...newPrice,outcome:'draw'}]},quoteClock)[0].currentOffer"),undefined);
assert.equal(evaluate("matchCards({predictions:[quotePick],currentOffers:[{...newPrice,date:'2026-11-28T15:15:00Z'}]},quoteClock)[0].currentOffer"),undefined);
assert.equal(evaluate("matchCards({predictions:[],greekDrawStudy:[{...quotePick,league:'G1',recordedAt:'2026-11-28T09:00:00Z'}],currentOffers:[{...newPrice,league:'G1',outcome:'draw'}]},quoteClock)[0].currentOffer.bookmaker"),'Betclic');
