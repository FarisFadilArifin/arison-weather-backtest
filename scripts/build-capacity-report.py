"""Build the local adaptive sizing report from completed replay checkpoints."""

import json
from argparse import ArgumentParser
from pathlib import Path
from time import monotonic, sleep

OUTPUT = Path(__file__).resolve().parents[1] / "out"

PAGE = r"""<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Adaptive entry capacity | Arison Weather</title>
<style>
:root{font:16px/1.55 system-ui,sans-serif;color:#152b33;background:#eff3f1}
*{box-sizing:border-box}body{margin:0}main{max-width:1320px;margin:auto;padding:32px 20px 80px}
a{color:#09665d}h1{margin:0;font-size:clamp(2rem,4vw,3.2rem);line-height:1.14}
h2{margin:0 0 10px;font-size:1.35rem}h3{margin:18px 0 5px;font-size:1rem}
p{margin:9px 0 16px;max-width:88ch}.muted{color:#4b626b}.notice{background:#f5f6ea;border-left:4px solid #9e8334;padding:10px 14px}
section{background:#fff;border:1px solid #d8e1dc;border-radius:12px;padding:22px;margin-top:20px}
nav{display:flex;gap:16px;flex-wrap:wrap;margin:16px 0}label{font-weight:650;margin-right:12px}
select{font:inherit;margin:5px 0 12px;padding:6px 8px;color:inherit;background:white;border:1px solid #a5b8b2;border-radius:5px;max-width:100%}
.scroll{overflow-x:auto;margin-top:10px}table{border-collapse:collapse;min-width:100%;font-variant-numeric:tabular-nums;font-size:.91rem}
th,td{text-align:right;padding:8px 10px;border-bottom:1px solid #e1e8e4;white-space:nowrap}
th{color:#35545b;background:#eaf0ee;font-weight:620}th:first-child,td:first-child{text-align:left}tbody tr:hover{background:#f6faf8}
.pos{color:#087265}.neg{color:#a12b45}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(157px,1fr));gap:12px;margin:10px 0}
.card{background:#eef4f2;padding:10px 12px;border-radius:6px}.card b{display:block;font-size:1.35rem}
.plot{display:grid;gap:4px;margin:12px 0}.barrow{display:grid;grid-template-columns:65px 1fr 100px;align-items:center;gap:8px}
.bartrack{position:relative;height:17px;background:linear-gradient(90deg,#f2f5f4 49.8%,#748b8a 49.8%,#748b8a 50.2%,#f2f5f4 50.2%)}
.bar{height:100%;position:absolute;background:#087e6c}.bar.neg{background:#ac3850}
summary{cursor:pointer;font-weight:600}ul{padding-left:20px}.selected td{background:#e7f3ee}
</style>
<main>
<a href="arison-expanded-history-detailed.html">← Expanded history report</a>
<h1>Adaptive entry capacity</h1>
<p class="muted">11-station research portfolio · Official settlement · Shared cash across YES and NO</p>
<p id="status" class="notice" aria-live="polite"></p>
<nav><a href="#corrected">Corrected parameter replay</a><a href="#parameters">Original parameter replay</a><a href="#sizing">Sizing comparison</a><a href="#detail">Monthly P&amp;L and stations</a><a href="#ml08">ML08 comparison</a><a href="#method">Method</a></nav>
<section id="corrected">
<h2>Corrected parameter replay</h2>
<p>Decisions use quotes received by the collector. FOK orders use the exchange-clock book at modeled arrival and must satisfy signed order precision and minimum size. The six settings and their share targets are held fixed.</p>
<p>The dated fee scenario uses the earlier 5% weather coefficient for conflicting pre-change 1% snapshots. Sampled on-chain trades support this assumption. Captured fees are shown separately, and the wallet case limits available cash across YES and NO positions.</p>
<label>Sample <select id="corrected-cohort"><option value="corrected">Full matched sample</option><option value="correctedIssued">Originally issued forecasts · November</option></select></label>
<label>Entry delay <select id="corrected-delay"></select></label>
<label>Fees and wallet <select id="corrected-case"></select></label>
<p id="corrected-status" class="notice" aria-live="polite"></p>
<div id="corrected-overview"></div>
<label>Monthly results <select id="corrected-arm"></select></label>
<div id="corrected-detail"></div>
</section>
<section id="fresh-check">
<h2>Fresh forecast check</h2>
<p>The reference settings were fixed before replaying November 25–28. This short sample uses originally issued forecasts and reports both the unrestricted and $1,000 wallet results.</p>
<div id="fresh-data"></div>
</section>
<section id="parameters">
<h2>Original parameter replay</h2>
<p>The original 1× one-shot replay screened 13 settings. The 80¢ Top 2 cap and the Best-edge NO threshold below 10% earned the most net P&amp;L in their families at both entry windows shown here. For Top 1, 50¢ earned more and 60¢ made more trades. Those four settings went into the sliced-entry study.</p>
<p>This replay keeps the 11-station assignments, 30× YES and 120× NO share targets, and execution rules fixed. Each alternative changes one parameter from the reference portfolio. The comparison requires verified books for every eligible token across the six configurations and settlement rules verifiable before entry. The scenarios have no binding wallet limit.</p>
<p id="parameter-audit" class="notice" __AUDIT_VISIBILITY__>These runs used the earlier execution assumptions. See the <a href="#corrected">corrected replay</a> and the <a href="capacity-implementation-audit.md">implementation audit</a>.</p>
<p id="parameter-status" class="notice" aria-live="polite"></p>
<label>Entry delay <select id="parameter-delay"></select></label>
<div id="parameter-overview"></div>
<label>Compare with the reference <select id="parameter-arm"></select></label>
<div id="parameter-detail"></div>
<details><summary>Original 1× screen, including lowest-probability NO</summary><div id="parameter-screen"></div></details>
</section>
<section id="sizing">
<h2>Sizing comparison</h2>
<label>Data <select id="dataset"></select></label>
<label>Entry delay <select id="delay"></select></label>
<div id="comparison"></div>
</section>
<section id="detail">
<h2>Monthly P&amp;L and stations</h2>
<label>Scenario <select id="scenario"></select></label>
<div id="detail-data"></div>
</section>
<section id="ml08">
<h2>Frozen ML08 vs incumbent</h2>
<p class="muted">Matched station-dates, common entry clock and receipts for the union of required tokens. Candidate forecasts use pre-2026 point models and calibration. The evaluation ends October 7.</p>
<label>Cohort <select id="model-cohort"><option value="pre_entry_rules_ex_aug_sep">Pre-entry rules, excluding Aug–Sep</option><option value="ex_aug_sep">Excluding Aug–Sep</option><option value="matched_all">All matched dates</option></select></label>
<label>Entry delay <select id="model-delay"></select></label>
<div id="model-data"></div>
</section>
<section id="method">
<h2>Replay method</h2>
<ul>
<li>Top 2 YES at a combined 80¢ in Beijing, Dallas, Houston, Kuala Lumpur, Shenzhen and Tokyo. Top 1 YES at 60¢ in Seoul, London City, Los Angeles, Austin and Amsterdam. Best-edge NO below 10% overlays Shenzhen, Tokyo, Los Angeles and Austin.</li>
<li>Each adaptive strategy locks the first qualifying virtual 1× quote. Entries may pay up to 1¢ more per share including fees. YES price caps still apply and the NO trade must retain positive expected value under the forecast.</li>
<li>The order can take the full qualifying visible depth immediately. When depth is limited, it takes a smaller qualifying clip and retries. Independent Top 2 orders target equal fractions of their 1×-based share targets. The replay prioritizes recovery if one leg fills ahead of the other. A persistent imbalance settles where it stands.</li>
<li>Arrival is simulated two seconds after the check, with the five-second retry cooldown. A collateral-budget FOK needs executable depth at arrival. Better arrival prices can buy more shares with the same budget. Book levels consumed by an order are tracked across snapshots. The 50% depth test uses the same 1× reference and reduces execution depth.</li>
<li>Peak funding is the minimum initial wallet the observed unconstrained path needed, including reservations and settlement timing. Finite wallets are replayed with cash constraints. The report divides net settled P&amp;L by resolved fee-inclusive spend. Unmatched P&amp;L uses the overfilled leg’s average paid price.</li>
<li>The sizing study excludes August and September. The separate strategy-parameter replay includes both months and uses rules verifiable before entry. The expanded sizing study labels days admitted using realized NOAA/WU or official bracket agreement.</li>
</ul>
</section>
</main>
<script type="application/json" id="payload">__PAYLOAD__</script>
<script>
const data = JSON.parse(document.querySelector('#payload').textContent);
const el = id => document.getElementById(id);
const num = value => value === null || value === undefined ? NaN : Number(value);
const dollars = new Intl.NumberFormat('en-US',{style:'currency',currency:'USD'});
const integer = new Intl.NumberFormat('en-US',{maximumFractionDigits:0});
const money = n => Number.isFinite(num(n)) ? dollars.format(num(n)) : '—';
const quantity = n => Number.isFinite(num(n)) ? integer.format(num(n)) : '—';
const percent = n => Number.isFinite(num(n)) ? (100*num(n)).toFixed(1)+'%' : '—';
const signed = n => '<span class="'+(num(n)<0?'neg':'pos')+'">'+money(n)+'</span>';
const roi = v => percent(v.pnl_per_resolved_buy_cost);
const fillRate = v => num(v.target_shares)>0 ? percent(num(v.filled_shares)/num(v.target_shares)) : '—';
const keys = value => Object.keys(value || {});
const table = (head,rows) => '<div class="scroll"><table><thead><tr>'+head.map(x=>'<th scope="col">'+x+'</th>').join('')+'</tr></thead><tbody>'+rows.map(row=>'<tr>'+row.map((x,i)=>i===0?'<th scope="row">'+x+'</th>':'<td>'+x+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>';
const setOptions = (id,entries,preferred) => {
  const node=el(id), preserve=node.value;
  node.replaceChildren(...entries.map(([key,label])=>new Option(label,key)));
  if(entries.some(([key])=>key===preserve)) node.value=preserve;
  else if(entries.some(([key])=>key===preferred)) node.value=preferred;
};
const label = k => k.startsWith('legacy') ? (k.endsWith('sliced')?'Legacy sliced 5×':'Legacy one-shot 5×') :
  k.startsWith('adaptive') ? k.replace(/^adaptive-(\d+)-(\d+)/,'$1× YES / $2× NO')
    .replace('-half-depth',' · 50% depth').replace(/-cash-(\d+)/,(_,v)=>' · '+money(v)+' wallet') : k;
const source = () => data[el('dataset').value] || {};
const windowData = () => source().capacity?.[el('delay').value] || {};
const monthsIn = (start,end,excluded) => {
  const months=[];
  const date=new Date(start+'T00:00:00Z');date.setUTCDate(1);
  while(date.toISOString().slice(0,10)<=end){
    if(!excluded.includes(date.getUTCMonth()+1)) months.push(date.toISOString().slice(0,7));
    date.setUTCMonth(date.getUTCMonth()+1);
  }
  return months;
};
function overview(){
  const s=source(), w=windowData();
  const coverage=Object.entries(s.capacity_evidence_days||{}).map(([k,n])=>quantity(n)+' '+({
    source_compatible:'source-compatible',wu_equals_noaa:'WU = NOAA',noaa_in_official_bracket:'NOAA in the official winning bracket'
  }[k]||k)).join(' · ');
  el('status').textContent = (data.full?.status==='complete' ? 'Full-period replay complete.' :
     'Full-period results appear here as entry windows finish.') +
     (s.start?' Viewing '+s.start+' through '+s.end+' across '+s.capacity_days+' station-days.' : '') +
     (coverage ? ' Coverage: '+coverage+'.' : '');
  const months=s.start?monthsIn(s.start,s.end,s.excluded_months):[];
  el('comparison').innerHTML=keys(w).length?table(
    ['Scenario','Net P&L','Spend incl. fees','ROI','Shares filled','Peak funding','Peak reserved','Unmatched P&L','Avg. net per month','Months ≥ $10k'],
    Object.entries(w).map(([k,v])=>[
      label(k),signed(v.closed_pnl),money(v.buy_cost),roi(v),fillRate(v),money(v.peak_funding),
      money(v.peak_reservations),k.startsWith('legacy')?'—':signed(v.unmatched_net),
      el('dataset').value==='pilot'?'—':money(num(v.closed_pnl)/months.length),
      el('dataset').value==='pilot'?'—':quantity(months.filter(m=>num(v.months?.[m]?.closed_pnl)>=10000).length)
    ])):'<p class="muted">No completed sizing window for this selection yet.</p>';
}
function detail(){
  const k=el('scenario').value,v=windowData()[k];
  if(!v){el('detail-data').textContent='Waiting for a completed sizing window.';return;}
  const dataPrompts=[
    ['Net P&L',signed(v.closed_pnl)],['Fees',money(v.fees)],['Spend incl. fees',money(v.buy_cost)],
    ['Weighted price vs 1×',v.slippage_per_share==null?'—':(100*num(v.slippage_per_share)).toFixed(3)+'¢'],
    ['Filled / target shares',v.references?quantity(v.filled_shares)+' / '+quantity(v.target_shares):'—'],
    ['Open cost at peak',money(v.peak_open_cost)],['Settled drawdown',money(v.drawdown)],
    ['Unmatched cost',k.startsWith('legacy')?'—':money(v.unmatched_cost)]
  ];
  const s=source(), months=monthsIn(s.start,s.end,s.excluded_months);
  const scale=Math.max(1,...months.map(m=>Math.abs(num(v.months?.[m]?.closed_pnl)||0)));
  const plot='<div class="plot">'+months.map(m=>{
    const item=v.months?.[m], pnl=num(item?.closed_pnl)||0, width=50*Math.abs(pnl)/scale;
    return '<div class="barrow"><span>'+m+'</span><div aria-hidden="true" class="bartrack"><div class="bar '+
      (pnl<0?'neg':'')+'" style="width:'+width+'%;left:'+(pnl<0?50-width:50)+'%"></div></div>'+
      (item?signed(pnl):'No data')+'</div>';
  }).join('')+'</div>';
  const groups = section => table(['Group','Net P&L','Spend incl. fees','ROI','Traded days','Fills','Unresolved'],
     Object.entries(section||{}).map(([name,r])=>[name,signed(r.closed_pnl),money(r.buy_cost),roi(r),quantity(r.traded_days),quantity(r.buys),quantity(r.unresolved)]));
  const strategyResults=table(['Strategy','Net P&L','Spend incl. fees','ROI','Traded days','Fills','Shares filled','Shares over target'],
     Object.entries(v.strategies||{}).map(([name,r])=>[name,signed(r.closed_pnl),money(r.buy_cost),roi(r),
       quantity(r.traded_days),quantity(r.buys),fillRate(r),quantity(r.shares_over_target)]));
  const reason = section => table(['Strategy','Reason','Count'],Object.entries(section||{}).flatMap(([strategy,counts])=>
    Object.entries(counts).sort((a,b)=>b[1]-a[1]).map(([key,count])=>[strategy,key.replaceAll('_',' '),quantity(count)])));
  el('detail-data').innerHTML='<div class="cards">'+dataPrompts.map(([k,v])=>'<div class="card">'+k+'<b>'+v+'</b></div>').join('')+'</div>'+
    '<h3>Net P&L by market month</h3>'+plot+
    table(['Month','Net P&L','Spend incl. fees','ROI','Strategy opportunities','Filled / target shares'],
      months.map(m=>{const r=v.months?.[m];return [m,r?signed(r.closed_pnl):'—',money(r?.buy_cost),r?roi(r):'—',quantity(r?.opportunities),r?fillRate(r):'—'];}))+
    '<h3>Strategy totals</h3>'+strategyResults+'<h3>Station totals</h3>'+groups(v.stations)+
    '<details><summary>Opportunities with no fills, by final reason</summary>'+reason(v.no_fill_by_last_reason)+'</details>'+
    '<details><summary>All entry checks and failed FOK attempts</summary>'+reason(v.checks_by_strategy)+'</details>';
}
function models(){
  const payload=data.models?.model_comparison?.[el('model-delay').value], cohort=el('model-cohort').value;
  if(!payload){
    const pairs=data.models?.model_pairs;
    el('model-data').innerHTML=pairs?
      '<p>Matched market days available. Execution results are still running.</p>'+
      table(['Station','Matched days'],Object.entries(pairs).map(([station,n])=>[station,quantity(n)])):
      '<p>The matched model replay is still pending.</p>';
    return;
  }
  const rows=Object.entries(payload).filter(([k])=>k.endsWith('/'+cohort));
  const hits=(r,key)=>r.days?percent(r[key]/r.days)+' ('+r[key]+' / '+r.days+')':'—';
  const executions=rows.flatMap(([k,r])=>Object.entries(r.incumbent_execution||{}).map(([arm,old])=>{
    const next=r.candidate_execution[arm];
    return [k.split('/')[0],label(arm),signed(old.closed_pnl),signed(next.closed_pnl),
      signed(num(next.closed_pnl)-num(old.closed_pnl)),roi(old),roi(next),quantity(old.traded_days),quantity(next.traded_days)];
  }));
  el('model-data').innerHTML=table(['Station','Matched days','Incumbent Top 1','ML08 Top 1','Incumbent Top 2','ML08 Top 2'],
       rows.map(([k,r])=>[k.split('/')[0],quantity(r.incumbent.days||0),hits(r.incumbent,'top1_hits'),hits(r.candidate,'top1_hits'),hits(r.incumbent,'top2_hits'),hits(r.candidate,'top2_hits')]))+
     table(['Station','Scenario','Incumbent P&L','ML08 P&L','Delta','Incumbent ROI','ML08 ROI','Incumbent traded days','ML08 traded days'],executions);
}
const parameterNames={
  reference:'Reference · Top 2 80¢ / Top 1 60¢ / NO below 10%',
  'yes1-50':'Top 1 YES · 50¢','yes1-60':'Top 1 YES · 60¢','yes1-70':'Top 1 YES · 70¢',
  'yes1-uncapped':'Top 1 YES · uncapped','yes2-70':'Top 2 YES · 70¢ combined',
  'yes2-80':'Top 2 YES · 80¢ combined','yes2-90':'Top 2 YES · 90¢ combined',
  'no-edge-10':'Best-edge NO · below 10%','no-edge-15':'Best-edge NO · below 15%',
  'no-edge-20':'Best-edge NO · below 20%','no-lowest-10':'Lowest-probability NO · below 10%',
  'no-lowest-15':'Lowest-probability NO · below 15%','no-lowest-20':'Lowest-probability NO · below 20%'
};
const changeNames={
  added_fill:'Only the alternative filled',dropped_fill:'Only the reference filled',
  switched_no_bracket:'Different NO bracket filled',different_yes_legs_filled:'Different YES legs filled',
  same_tokens_changed_position:'Same tokens, size or cost changed',unchanged_position:'Same size and cost'
};
const parameterCohort=()=>data.parameters?.cohorts?.all_months;
const parameterWindow=()=>parameterCohort()?.windows?.[el('parameter-delay').value];
const correctedCohort=()=>data[el('corrected-cohort').value]?.cohorts?.all_months;
const correctedWindow=()=>correctedCohort()?.windows?.[el('corrected-delay').value]?.cases?.[el('corrected-case').value];
function oldCorrectedBaseline(){
  const d=el('corrected-delay').value;
  const arms=data.parameters?.cohorts?.all_months?.windows?.[d]?.arms || {};
  if(el('corrected-cohort').value==='corrected') return arms;
  return Object.fromEntries(Object.entries(arms).map(([name,arm])=>[name,arm.months?.['2026-11']]));
}
function correctedDetail(){
  const w=correctedWindow(), name=el('corrected-arm').value, a=w?.arms?.[name];
  if(!a){el('corrected-detail').textContent='';return;}
  el('corrected-detail').innerHTML=table(
    ['Market month','Station-days','Original net P&L','Corrected net P&L','Difference','Corrected ROI'],
    Object.entries(correctedCohort().by_month).map(([month,n])=>{
      const original=data.parameters?.cohorts?.all_months?.windows?.[el('corrected-delay').value]?.arms?.[name]?.months?.[month];
      const current=a.months?.[month];
      return [month,quantity(n),signed(original?.closed_pnl),signed(current?.closed_pnl),
        signed(num(current?.closed_pnl)-num(original?.closed_pnl)),current?roi(current):'—'];
    }));
}
function corrected(){
  const panel=data[el('corrected-cohort').value], cohort=correctedCohort();
  const available=keys(cohort?.windows);
  setOptions('corrected-delay',(available.length?available:['0','15']).map(d=>[d,d+' minutes']),'0');
  const cases={
    captured:'Captured fees · unrestricted cash',
    dated:'Dated fees · unrestricted cash',
    dated_wallet:'Dated fees · '+money(panel?.cases?.dated_wallet?.cash??1000)+' starting wallet'
  };
  setOptions('corrected-case',keys(cases).map(k=>[k,cases[k]]),'dated');
  const w=correctedWindow(), old=oldCorrectedBaseline();
  el('corrected-status').textContent=(cohort?quantity(cohort.station_days)+' matched station-days. ':'')+
    (panel?.status==='complete'?'Both windows complete.':
      panel?.status==='failed'?'One or more windows failed.':'Replay in progress. Reopen this report for updated results.')+
    (panel&&panel.dated_fee_cutover!=='per_arrival'&&el('corrected-case').value!=='captured'?
      ' This run used captured fees in the two windows that crossed the fee change. See the audit for the exact-time check.':'');
  el('corrected-overview').innerHTML=w?table(
    ['Portfolio setting','Original net P&L','Corrected net P&L','Difference','Corrected spend','Corrected ROI','Shares filled after quote lock','Modeled peak funding'],
    Object.keys(parameterNames).filter(k=>w.arms[k]).map(k=>{const a=w.arms[k];return [
      parameterNames[k],signed(old[k]?.closed_pnl),signed(a.closed_pnl),signed(num(a.closed_pnl)-num(old[k]?.closed_pnl)),
      money(a.buy_cost),roi(a),fillRate(a),money(a.peak_funding)];
    })):'<p class="muted">No completed window for this view yet.</p>';
  setOptions('corrected-arm',keys(w?.arms).map(k=>[k,parameterNames[k]]),'reference');
  correctedDetail();
}
function freshCheck(){
  const study=data.fresh;
  if(!study){el('fresh-data').textContent='Preparing the fresh archive and forecast receipts.';return;}
  const rows=Object.entries(study.windows||{}).flatMap(([delay,window])=>Object.entries(window).map(([arm,a])=>[
    delay+' minutes',arm==='reference_wallet'?'$1,000 starting wallet':'Unrestricted cash',
    signed(a.closed_pnl),money(a.buy_cost),roi(a),quantity(a.traded_days),money(a.peak_funding),
    arm==='reference_wallet'?money(1000+num(a.closed_pnl)):'—'
  ]));
  const byStrategy=Object.entries(study.windows||{}).flatMap(([delay,window])=>
    Object.entries(window).flatMap(([arm,a])=>Object.entries(a.strategies||{}).map(([name,r])=>[
      delay+' minutes',arm==='reference_wallet'?'$1,000 starting wallet':'Unrestricted cash',
      parameterNames[name]||name,signed(r.closed_pnl),money(r.buy_cost),roi(r)
    ])));
  const stations=new Set(study.station_day_ids?.map(([station])=>station));
  el('fresh-data').innerHTML='<p>'+quantity(study.station_days)+' matched station-days across '+quantity(stations.size)+
    ' stations, using '+quantity(study.forecasts)+' original forecast receipts.</p>'+
    (rows.length?table(['Entry delay','Wallet','Net P&L','Spend incl. fees','ROI','Traded station-days','Modeled peak funding','Ending wallet'],rows)+
      '<details><summary>Fresh P&L by strategy</summary>'+
      table(['Entry delay','Wallet','Strategy','Net P&L','Spend incl. fees','ROI'],byStrategy)+'</details>':'');
}
function parameterDetail(){
  const w=parameterWindow(), arm=el('parameter-arm').value, change=w?.changes?.[arm];
  if(!change){el('parameter-detail').textContent='';return;}
  const r=w.arms.reference, a=w.arms[arm];
  const periods=(base,alt,counts)=>keys(counts).map(k=>{
    const before=base[k]?.closed_pnl??0, after=alt[k]?.closed_pnl??0;
    return [k,quantity(counts[k]),signed(before),signed(after),signed(num(after)-num(before))];
  });
  el('parameter-detail').innerHTML=
    '<h3>Changes to '+parameterNames[change.baseline]+'</h3>'+
    (change.different_no_reference===undefined?'':'<p>Among station-days where both settings locked a reference quote, '+quantity(change.different_no_reference)+' selected different NO brackets. The table groups station-days with actual fills.</p>')+
    table(['What changed on the affected strategy','Station-days','Reference spend','Alternative spend','Reference net P&L','Alternative net P&L','P&L difference'],
      Object.keys(changeNames).filter(k=>change.groups[k]).map(k=>{const g=change.groups[k];
        return [changeNames[k],quantity(g.station_days),money(g.baseline_spend),money(g.alternative_spend),
          signed(g.baseline_pnl),signed(g.alternative_pnl),signed(num(g.alternative_pnl)-num(g.baseline_pnl))];
      }))+
    '<h3>Portfolio P&L by market month</h3>'+
    table(['Month','Matched station-days','Reference','Alternative','Difference'],
      periods(r.months,a.months,parameterCohort().by_month))+
    '<details><summary>Portfolio P&L by station</summary>'+
    table(['Station','Matched station-days','Reference','Alternative','Difference'],
      periods(r.stations,a.stations,parameterCohort().by_station))+'</details>';
}
function parameters(){
  const panel=data.parameters, cohort=parameterCohort();
  const available=keys(cohort?.windows);
  setOptions('parameter-delay',(available.length?available:['0','15']).map(d=>[d,d+' minutes']),'0');
  const w=parameterWindow(), d=el('parameter-delay').value, old=panel?.original_screen?.metrics?.[d];
  el('parameter-status').textContent=
    (cohort?quantity(cohort.station_days)+' matched station-days, '+keys(cohort.by_month).at(0)+' to '+keys(cohort.by_month).at(-1)+'. ':'')+
    (panel?.status==='complete'?'Both entry windows complete.':
      panel?.status==='failed'?'One or more replays failed. Finished windows are available below.':
      panel?.status==='running'?'Replay in progress. Reopen this report for completed windows.':
      'Validating coverage for the parameter replay.');
  el('parameter-screen').innerHTML=old?'<p>'+quantity(panel.original_screen.common_station_days)+
    ' common station-days in the original 1× sample. P&L is after fees.</p>'+
    table(['Setting','Net P&L','Spend incl. fees','ROI','Traded days'],
      Object.keys(parameterNames).filter(k=>old[k]).map(k=>[parameterNames[k],signed(old[k].closed_pnl),
        money(old[k].buy_cost),roi(old[k]),quantity(old[k].traded_days)])):'';
  el('parameter-overview').innerHTML=w?
    table(['Portfolio setting','Net P&L','Difference vs reference','Spend incl. fees','Portfolio ROI','Shares filled after quote lock','Quote locks / opportunities','Modeled peak funding'],
      Object.keys(parameterNames).filter(k=>w.arms[k]).map(k=>{const a=w.arms[k];
        return [parameterNames[k],signed(a.closed_pnl),k==='reference'?'—':signed(num(a.closed_pnl)-num(w.arms.reference.closed_pnl)),
          money(a.buy_cost),roi(a),fillRate(a),quantity(a.references)+' / '+quantity(a.opportunities),money(a.peak_funding)];
      })):'<p class="muted">No completed parameter replay for this view yet.</p>';
  setOptions('parameter-arm',keys(w?.changes).map(k=>[k,parameterNames[k]]),'yes2-90');
  parameterDetail();
}
function refresh(){
  setOptions('delay',keys(source().capacity).map(d=>[d,d+' minutes']),'0');
  setOptions('scenario',keys(windowData()).map(k=>[k,label(k)]),'adaptive-30-120');
  overview();detail();
}
setOptions('dataset',[['full','Full study'],['clean','Pre-entry rules only'],['pilot','November 18–24 pilot']].filter(([k])=>data[k]),keys(data.full?.capacity).length?'full':'pilot');
setOptions('model-delay',keys(data.models?.model_comparison).map(d=>[d,d+' minutes']),'0');
el('dataset').onchange=refresh;el('delay').onchange=refresh;el('scenario').onchange=detail;
el('model-cohort').onchange=models;el('model-delay').onchange=models;
el('parameter-delay').onchange=parameters;
el('parameter-arm').onchange=parameterDetail;
el('corrected-cohort').onchange=corrected;el('corrected-delay').onchange=corrected;
el('corrected-case').onchange=corrected;el('corrected-arm').onchange=correctedDetail;
refresh();models();parameters();corrected();freshCheck();
</script>
</html>
"""


def build(directory):
    sources = {
        "full": "capacity-study.json",
        "clean": "capacity-pre-entry.json",
        "pilot": "capacity-pilot.json",
        "models": "capacity-model-comparison.json",
        "parameters": "capacity-parameters.json",
        "corrected": "capacity-parameters-corrected.json",
        "correctedIssued": "capacity-parameters-corrected-november.json",
        "fresh": "capacity-holdout-results.json",
    }
    data = {}
    for key, name in sources.items():
        path = directory / name
        if path.is_file():
            data[key] = json.loads(path.read_bytes())
    verified = directory / "capacity-pilot-verified.json"
    if verified.is_file():
        updated = json.loads(verified.read_bytes())
        if updated.get("status") == "complete":
            data["pilot"] = updated
    exact = directory / "capacity-parameters-corrected-november-exact.json"
    exact_finished = True
    if exact.is_file():
        updated = json.loads(exact.read_bytes())
        exact_finished = updated.get("status") in ("complete", "failed")
        if updated.get("status") == "complete":
            data["correctedIssued"] = updated
    report = directory / "arison-adaptive-capacity.html"
    pending = report.with_suffix(".tmp")
    for study in data.values():
        study.pop("sources", None)
    data.get("parameters", {}).get("cohorts", {}).pop("ex_aug_sep", None)
    for rows in data.get("parameters", {}).get("original_screen", {}).get("metrics", {}).values():
        for name, metrics in rows.items():
            rows[name] = {
                key: metrics[key]
                for key in ("closed_pnl", "buy_cost", "pnl_per_resolved_buy_cost", "traded_days")
            }
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    audit_visibility = (
        "" if (directory / "capacity-implementation-audit.md").is_file() else "hidden"
    )
    page = PAGE.replace("__AUDIT_VISIBILITY__", audit_visibility).replace("__PAYLOAD__", payload)
    pending.write_text(page, encoding="utf-8")
    pending.replace(report)
    return exact_finished and all(
        data.get(key, {}).get("status") in ("complete", "failed")
        for key in sources
        if key in ("full", "clean", "pilot", "models") or key in data
    )


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=OUTPUT)
    parser.add_argument("--follow-minutes", type=int, default=0)
    options = parser.parse_args()
    deadline = monotonic() + 60 * options.follow_minutes
    while not build(options.directory) and monotonic() < deadline:
        sleep(30)


if __name__ == "__main__":
    main()
