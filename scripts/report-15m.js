(() => {
  'use strict';
  const by = id => document.getElementById(id);
  const USD = new Intl.NumberFormat('en-US', {style:'currency', currency:'USD'});
  const integer = new Intl.NumberFormat('en-US', {maximumFractionDigits:0});
  const dateLabel = new Intl.DateTimeFormat('en-US',{month:'short',day:'numeric',year:'numeric',timeZone:'UTC'});
  const monthLabel = new Intl.DateTimeFormat('en-US',{month:'short',timeZone:'UTC'});
  const weekLabel = new Intl.DateTimeFormat('en-US',{month:'short',day:'numeric',timeZone:'UTC'});
  const utcDate = day => new Date(day+'T00:00:00Z');
  const signed = value => value == null ? '—' : (value > 0 ? '+' : '') + USD.format(value);
  const cash = value => value == null ? '—' : USD.format(value);
  const count = value => value == null ? '—' : integer.format(value);
  const ratio = (a,b) => b ? a/b : null;
  const pct = value => value == null ? '—' : (100*value).toFixed(1)+'%';
  const net = value => '<span class="'+(value < 0 ? 'neg' : 'pos')+'">'+signed(value)+'</span>';
  const keys = x => Object.keys(x || {});
  const variants = {
    'yes1-50':'Top 1 YES · 50¢','yes1-60':'Top 1 YES · 60¢','yes1-70':'Top 1 YES · 70¢',
    'yes1-uncapped':'Top 1 YES · no cap','yes2-70':'Top 2 YES · 70¢','yes2-80':'Top 2 YES · 80¢',
    'yes2-90':'Top 2 YES · 90¢','no-edge-10':'Best-edge NO · below 10%',
    'no-edge-15':'Best-edge NO · below 15%','no-edge-20':'Best-edge NO · below 20%',
    'no-lowest-10':'Lowest-probability NO · below 10%','no-lowest-15':'Lowest-probability NO · below 15%',
    'no-lowest-20':'Lowest-probability NO · below 20%'
  };
  const modes = {scaled:'30× YES / 120× NO',base:'1× baseline',one:'5× one-shot',split:'5× adaptive slicing',
    'large/reference':'30× YES / 120× NO','large/yes2-70':'30× / 120× · Top 2 at 70¢',
    'large/yes2-90':'30× / 120× · Top 2 at 90¢','large/no-edge-15':'30× / 120× · NO below 15%',
    'large/no-edge-20':'30× / 120× · NO below 20%','large/yes1-50':'30× / 120× · Top 1 at 50¢'};
  const colors = ['#166a60','#a24854','#516d91','#9a7333'];
  const heatColors = [[0,'#a03648'],[.5,'#f8faf8'],[1,'#166a60']];
  const plotConfig = {displaylogo:false,responsive:true,modeBarButtonsToRemove:['lasso2d','select2d']};
  const eps = 1e-8;
  let data, scope = 'picked', filterKey = '', revision = 0;
  const scopeExecution={all:'scaled',picked:'large/reference'};
  const scopeGroup={all:'top2',picked:'chosen'};

  const table = (head, rows) => rows.length ? '<div class="scroll" tabindex="0"><table><thead><tr>'+
    head.map(item=>'<th scope="col">'+item+'</th>').join('')+'</tr></thead><tbody>'+
    rows.map(row=>'<tr>'+row.map((value,k)=>k?'<td>'+value+'</td>':'<th scope="row">'+value+'</th>').join('')+'</tr>').join('')+
    '</tbody></table></div>' : '<p class="empty">No completed data for this selection.</p>';
  const zero = () => Array(12).fill(0);
  function add(into, row, offset=0) {
    for (let index=0; index<12; index++) into[index] += row[index+offset];
    return into;
  }
  const city = code => data.cities[code] || code;
  const armKey = mode => scope==='all' ? by('strategy').value+'/'+mode : mode;
  const view = () => data.scopes[scope] || {};
  const getArm = key => view().arms?.[key];
  const dayKey = (code, day) => code+'/'+day;
  const accepted = row => !by('pre-entry').checked || !row[4];
  const selectedCoverage = () => (view().coverage || []).filter(accepted);
  function options(id, choices, preferred) {
    const el = by(id), last = el.value;
    el.replaceChildren(...choices.map(([key,label])=>new Option(label,key)));
    if(choices.some(([key])=>key===last)) el.value=last;
    else if(choices.some(([key])=>key===preferred)) el.value=preferred;
  }
  function filtered(arm, eligible) {
    return (arm?.rows || []).filter(row=>eligible.has(dayKey(row[0],row[1])));
  }
  function bucket(rows, getKey, offset=2) {
    const map = new Map();
    for(const row of rows) {
      const key=getKey(row);
      if(!map.has(key))map.set(key,zero());
      add(map.get(key),row,offset);
    }
    return map;
  }
  function path(values) {
    let cumulative=0, high=0, grossGain=0, grossLoss=0, down=0;
    const equity=[], drawdown=[];
    for(const value of values) {
      cumulative+=value; high=Math.max(high,cumulative); down=Math.max(down,high-cumulative);
      equity.push(cumulative);drawdown.push(cumulative-high);
      if(value > eps)grossGain+=value;
      if(value < -eps)grossLoss-=value;
    }
    return {equity,drawdown,down,grossGain,grossLoss};
  }
  function stats(rows) {
    const t=rows.reduce((a,r)=>add(a,r,2),zero());
    const dates=bucket(rows,r=>r[1]);
    const chronological=[...dates.keys()].sort();
    const v=path(chronological.map(d=>dates.get(d)[0]));
    const positive=rows.filter(r=>r[5]>0&&r[2]>eps).length;
    const active=rows.filter(r=>r[5]>0).length;
    return {t,chronological,...v,active,positive,n:rows.length};
  }
  const week = day => {
    const dt = utcDate(day); dt.setUTCDate(dt.getUTCDate()-(dt.getUTCDay()+6)%7);
    return dt.toISOString().slice(0,10);
  };
  const period = day => by('period').value==='week'?week(day):day.slice(0,7);
  const layout = extras => ({paper_bgcolor:'#fff',plot_bgcolor:'#fff',margin:{l:64,r:22,t:29,b:55},
    font:{family:'Segoe UI, system-ui, sans-serif',size:12,color:'#27414a'},...extras});
  function draw(id, traces, extras={}) {
    const el=by(id);el.hidden=false;
    return Plotly.react(el,traces,layout(extras),plotConfig);
  }
  function emptyPlot(id) {
    const el=by(id);
    if(el._fullLayout) Plotly.purge(el);
    el.hidden=true;
  }
  function timeCharts(s) {
    if(!s.n){for(const id of ['equity','period-pnl','activity-chart'])emptyPlot(id);return;}
    draw('equity',[
      {name:'Cumulative net P&L',x:s.chronological,y:s.equity,type:'scatter',mode:'lines',line:{color:colors[0],width:3},hovertemplate:'%{x}<br>$%{y:,.2f}<extra></extra>'},
      {name:'Drawdown',x:s.chronological,y:s.drawdown,type:'scatter',mode:'lines',line:{color:colors[1]},fill:'tozeroy',yaxis:'y2',
        hovertemplate:'%{x}<br>$%{y:,.2f}<extra>Drawdown</extra>'}
    ],{height:405,showlegend:true,legend:{orientation:'h',y:1.13},yaxis:{domain:[.36,1],tickprefix:'$'},
      yaxis2:{domain:[0,.27],tickprefix:'$'},xaxis:{type:'date',tickformat:'%b %d'},hovermode:'x'});
    const groups=bucket(currentRows,r=>period(r[1]));
    const names=[...groups.keys()].sort(), monthly=by('period').value==='month';
    const dateName=name=>monthly?monthLabel.format(utcDate(name+'-01')):weekLabel.format(utcDate(name));
    const tickDays=monthly?names:names.filter((_,i)=>i%Math.ceil(names.length/8)===0);
    const sleeves=bucket(strategyRows(),r=>(r[0].startsWith('no-')?'NO':'YES')+'/'+period(r[2]),3);
    const split=scope==='picked';
    const traces=(split?['YES','NO']:['Net P&L']).map((name,i)=>{
      const values=names.map(k=>split?sleeves.get(name+'/'+k)?.[0]??null:groups.get(k)[0]);
      return {type:'bar',name,x:names,y:values,marker:{color:split?colors[i?2:0]:values.map(v=>v<0?colors[1]:colors[0])},
        customdata:names.map(k=>{const r=split?sleeves.get(name+'/'+k):groups.get(k);return [cash(r?.[1]),pct(ratio(r?.[0],r?.[1]))];}),
        hovertemplate:'%{x}<br>Net $%{y:,.2f}<br>Spend %{customdata[0]} · Return %{customdata[1]}<extra>%{fullData.name}</extra>'};
    });
    const emptyNo=names.filter(k=>!sleeves.get('NO/'+k)?.[3]);
    if(split&&emptyNo.length){
      traces.push({type:'scatter',mode:'markers',name:'No NO trades',x:emptyNo,y:emptyNo.map(()=>0),
        marker:{symbol:'diamond-open',size:8,color:colors[2]},hovertemplate:'%{x}<br>No NO trades<extra></extra>'});
    }
    const xaxis={type:'category',categoryorder:'array',categoryarray:names,automargin:true,tickvals:tickDays,ticktext:tickDays.map(dateName)};
    draw('period-pnl',traces,{height:280,barmode:'group',showlegend:split,legend:{orientation:'h',y:1.2},
      margin:{l:59,r:12,t:28,b:33},yaxis:{tickprefix:'$'},xaxis});
    const volume=new Map();
    for(const row of currentRows){
      const key=period(row[1]);
      if(!volume.has(key))volume.set(key,[0,0]);
      const counts=volume.get(key);counts[0]++;counts[1]+=Number(row[5]>0);
    }
    draw('activity-chart',[
      {type:'bar',name:'Verified',x:names,y:names.map(k=>volume.get(k)[0]),marker:{color:'#dbe8e2'},hovertemplate:'%{y} verified<extra></extra>'},
      {type:'bar',name:'Traded',x:names,y:names.map(k=>volume.get(k)[1]),marker:{color:colors[0]},hovertemplate:'%{y} traded<extra></extra>'}
    ],{height:254,barmode:'overlay',hovermode:'x',legend:{orientation:'h',y:1.23},margin:{l:40,r:9,t:28,b:33},
      xaxis:{...xaxis,...(monthly?{tickvals:names.filter((_,i)=>i%2===0),ticktext:names.filter((_,i)=>i%2===0).map(dateName)}:{})},yaxis:{rangemode:'tozero'}});
  }
  let currentRows=[], eligible=new Set();
  const pickedCashLimit=()=>scope==='picked'?(Object.hasOwn(view(),'starting_cash')?view().starting_cash:1000):null;
  function strategyRows() {
    return (getArm(armKey(by('execution').value))?.groups || []).filter(r=>eligible.has(dayKey(r[1],r[2])));
  }
  function contributions() {
    const execution=by('execution').value, picked=scope==='picked', selected=by('station').value;
    const variant=by('strategy').value;
    const activeStrategy=variants[variant]+(variant.startsWith('yes2-')?' combined cap':'');
    const sizing=execution==='scaled'?(variant.startsWith('no-')?'120× NO':'30× YES'):modes[execution];
    const setup=picked?'Picked 11 · '+sizing:'All 29 · '+activeStrategy+' · '+sizing;
    const top2={'large/yes2-70':'Top 2 · 70¢','large/yes2-90':'Top 2 · 90¢'};
    const noThreshold={'large/no-edge-15':15,'large/no-edge-20':20};
    const stationRules=code=>{
      const [yes,no]=data.assignments[code];
      return [yes.startsWith('Top 2')?(top2[execution]||yes):execution==='large/yes1-50'?'Top 1 · 50¢':yes,
        no?'Best-edge NO below '+(noThreshold[execution]||10)+'%':null];
    };
    by('heatmap-setup').textContent=setup;
    by('heatmap-rule-note').hidden=!picked;
    const byStation=bucket(currentRows,r=>r[0]);
    const ordered=[...byStation.entries()].sort((a,b)=>b[1][0]-a[1][0]);
    const cells=bucket(currentRows,r=>r[0]+'/'+period(r[1]));
    const covered=new Map();
    for(const row of currentRows){
      const key=row[0]+'/'+period(row[1]);
      covered.set(key,(covered.get(key)||0)+1);
    }
    const time=[...new Set(selectedCoverage().map(row=>period(row[1])))].sort();
    const monthly=by('period').value==='month';
    const stations=(view().stations || []).slice().sort((a,b)=>city(a).localeCompare(city(b)));
    const select=by('heat-measure').value, values=stations.map(s=>time.map(t=>{
      const r=cells.get(s+'/'+t);
      if(!r)return null;
      if(select==='coverage') return covered.get(s+'/'+t);
      return select==='roi' ? ratio(r[0],r[1]) : select==='fills' ? r[3] : r[0];
    }));
    by('heatmap-legend').textContent=select==='roi'?'No verified data or no spend':'No verified data';
    const el=by('heatmap');
    const measure=by('heat-measure').selectedOptions[0].textContent;
    el.setAttribute('aria-label',(monthly?'Monthly ':'Weekly ')+measure+' by station · '+setup);
    if(!currentRows.length){emptyPlot('heatmap');}
    else {
      const amount=Math.max(.000001,...values.flat().filter(x=>x!==null).map(Math.abs));
      const diverging=select==='pnl'||select==='roi';
      const label=select==='roi'?'Return':select==='pnl'?'Net P&L':select==='fills'?'Order fills':'Covered dates';
      draw('heatmap',[{type:'heatmap',x:time,y:stations,z:values,zmin:diverging?-amount:0,zmax:amount,
        colorscale:diverging?heatColors:[[0,'#f7faf9'],[1,'#166a60']],colorbar:{title:label,tickformat:select==='roi'?'.0%':undefined},
        customdata:stations.map(code=>{
          const rule=picked?stationRules(code).filter(Boolean).join(' + '):activeStrategy;
          return time.map(()=>[code,rule,sizing]);
        }),hoverongaps:false,
        text:stations.map(code=>time.map(()=>city(code))),
        hovertemplate:'%{text} · %{y}<br>%{customdata[1]} · %{customdata[2]}<br>%{x}<br>'+label+': %{z:'+(select==='roi'?'.1%':select==='pnl'?'$,.2f':',.0f')+'}<extra></extra>'}],
      {height:Math.min(810,Math.max(325,125+stations.length*21)),plot_bgcolor:'#e3eae8',margin:{l:55,r:21,t:38,b:20},
        xaxis:{type:'category',side:'top',automargin:true,showgrid:false,...(monthly?{
          tickvals:time,ticktext:time.map(month=>monthLabel.format(utcDate(month+'-01')))
        }:{})},yaxis:{autorange:'reversed',automargin:true,showgrid:false,
          tickvals:stations,ticktext:stations.map(city),tickfont:{size:10}}});
      el.removeAllListeners?.('plotly_click');
      el.on?.('plotly_click',event=>{
        const code=event.points?.[0]?.customdata?.[0];
        if(code){by('station').value=code;contributions();}
      });
    }
    const rows=ordered.filter(([code])=>!selected||code===selected).map(([code])=>{
      const s=stats(currentRows.filter(r=>r[0]===code));
      const assignment=picked?stationRules(code).map(rule=>rule??'—'):[];
      return [city(code),...assignment,net(s.t[0]),cash(s.t[1]),pct(ratio(s.t[0],s.t[1])),count(s.active),count(s.n),pct(ratio(s.positive,s.active))];
    });
    by('station-table').innerHTML=table(['Station',...(picked?['YES strategy','NO strategy']:[]),'Net P&L','Spend','Return','Days traded','Verified days','Profitable traded days'],rows);
  }
  function liquidity() {
    const one=filtered(getArm(armKey('one')),eligible), split=filtered(getArm(armKey('split')),eligible);
    const index=new Map(split.map(r=>[dayKey(r[0],r[1]),r]));
    const bins=['Thin first quote','Enough depth','No reference quote'].map(label=>({label,days:0,totals:[zero(),zero()]}));
    for(const left of one) {
      const right=index.get(dayKey(left[0],left[1]));
      if(!right)continue;
      const group=bins[left[12]?(left[13]?0:1):2];
      group.days++;
      add(group.totals[0],left,2);
      add(group.totals[1],right,2);
    }
    const matched=bins.filter(group=>group.days);
    const methods=['One-shot','Slicing'];
    const fill=totals=>pct(ratio(totals[7],totals[6]));
    const slippage=totals=>totals[7]?(100*totals[8]/totals[7]).toFixed(2)+'¢':'—';
    by('liquidity-table').innerHTML=table(['First quote','Method','Station-days','Net P&L','Spend','Target shares filled','Cost vs 1×'],
      matched.flatMap(({label,days,totals})=>totals.map((t,i)=>[label,methods[i],count(days),net(t[0]),cash(t[1]),fill(t),slippage(t)])));
    const note=by('liquidity-note');
    note.hidden=Boolean(matched.length);
    note.textContent=matched.length?'':'No paired execution results for this selection.';
    if(!matched.length){emptyPlot('liquidity-chart');return;}
    const labels=matched.map(group=>group.label);
    const traces=methods.map((name,i)=>({type:'bar',orientation:'h',name,
      x:matched.map(group=>group.totals[i][0]),y:labels,
      marker:{color:i?colors[0]:colors[2]},
      customdata:matched.map(({days,totals})=>[count(days),signed(totals[i][0]),cash(totals[i][1]),fill(totals[i])]),
      hovertemplate:'<b>'+name+'</b> · %{y}<br>%{customdata[1]} after fees<br>%{customdata[2]} spent<br>'+
        '%{customdata[3]} of target shares filled<br>%{customdata[0]} paired station-days<extra></extra>'}));
    draw('liquidity-chart',traces,{height:270,barmode:'group',bargap:.42,
      legend:{orientation:'h',x:0,y:1.15},margin:{l:108,r:22,t:42,b:48},
      xaxis:{title:'Net P&L after fees',tickprefix:'$',zerolinecolor:'#a9b9b6',automargin:true},
      yaxis:{categoryorder:'array',categoryarray:labels,autorange:'reversed',automargin:true}});
  }
  function pearson(values) {
    const n=values.length;
    if(n<3)return null;
    const xbar=values.reduce((acc,[x])=>acc+x,0)/n,ybar=values.reduce((acc,[,y])=>acc+y,0)/n;
    let xx=0,yy=0,xy=0;
    for(const [x,y] of values){xx+=(x-xbar)**2;yy+=(y-ybar)**2;xy+=(x-xbar)*(y-ybar);}
    return xx>eps&&yy>eps?Math.max(-1,Math.min(1,xy/Math.sqrt(xx*yy))):null;
  }
  function accuracyPlots(){
    const all = data.scopes.all;
    const configs = [
      {id:'accuracy-one', arm:'yes1-60/scaled', label:'Top 1 · 60¢', column:2, color:colors[0]},
      {id:'accuracy-two', arm:'yes2-80/scaled', label:'Top 2 · 80¢', column:3, color:colors[2]}
    ];
    const keyFor = row => dayKey(row[0],row[1]);
    const eligibleDays = new Set((all?.coverage||[]).filter(row=>row[2]&&accepted(row)).map(keyFor));
    const indexes = configs.map(({arm})=>new Map((all?.arms?.[arm]?.rows||[]).map(row=>[keyFor(row),row])));
    const scores = (all?.hits||[]).filter(row=>eligibleDays.has(keyFor(row)));
    const matched = scores.filter(hit=>indexes.every(index=>index.has(keyFor(hit))));
    const partial = matched.length<scores.length || (data.allScaled && data.allScaled.status!=='complete');
    const note = by('accuracy-note');
    note.textContent = matched.length
      ? 'All 29 screen · 30× YES · '+count(matched.length)+' matched station-days'+(partial?' · Partial replay':'')
      : '30× YES accuracy comparison unavailable.';
    note.title = 'Each point uses a station with at least 10 scored dates and a trade. ' +
      'Forecast accuracy and net P&L use the same dates in both replays.';
    for(const [i,{id,label,column,color}] of configs.entries()){
      const stationScores=new Map();
      for(const hit of matched){
        const row=indexes[i].get(keyFor(hit)), code=hit[0];
        if(!stationScores.has(code))stationScores.set(code,[0,0,0,0]);
        const s=stationScores.get(code);s[0]+=hit[column];s[1]++;s[2]+=row[2];s[3]+=row[3];
      }
      const pairs=[...stationScores].filter(([,s])=>s[1]>=10&&s[3]>eps);
      const x=pairs.map(([,s])=>s[0]/s[1]), y=pairs.map(([,s])=>s[2]);
      const r=pearson(x.map((v,j)=>[v,y[j]]));
      const title=label+' · '+(r==null?'r unavailable':'r = '+r.toFixed(2))+' · '+pairs.length+' stations';
      if(!pairs.length){emptyPlot(id);continue;}
      const traces=[{type:'scatter',mode:'markers',x,y,text:pairs.map(([code])=>city(code)),
        customdata:pairs.map(([,s])=>[s[1],s[3],s[2]/s[3]]),marker:{color,size:10},
        hovertemplate:'%{text}<br>Accuracy %{x:.1%}<br>Net P&L $%{y:,.2f}<br>%{customdata[0]} scored days<br>Spend $%{customdata[1]:,.2f}<br>Return %{customdata[2]:.1%}<extra></extra>'}];
      if(r!=null){
        const xbar=x.reduce((a,b)=>a+b,0)/x.length, ybar=y.reduce((a,b)=>a+b,0)/y.length;
        const slope=x.reduce((sum,v,j)=>sum+(v-xbar)*(y[j]-ybar),0)/x.reduce((sum,v)=>sum+(v-xbar)**2,0);
        const bounds=[Math.min(...x),Math.max(...x)];
        traces.push({type:'scatter',mode:'lines',x:bounds,y:bounds.map(v=>ybar+slope*(v-xbar)),line:{color:'#8a9b98',dash:'dot'},hoverinfo:'skip'});
      }
      draw(id,traces,{height:305,showlegend:false,title:{text:title,font:{size:14}},margin:{l:60,r:14,t:50,b:50},
        xaxis:{tickformat:'.0%',title:'Forecast accuracy',automargin:true},yaxis:{tickprefix:'$',title:'Net P&L',automargin:true}});
    }
  }
  function simulations() {
    const token=++revision;
    const mode=by('execution').value;
    const selected=mode==='one'||mode==='split'?['one','split']:['split',mode];
    const series=selected.map(m=>bucket(filtered(getArm(armKey(m)),eligible),r=>r[1]));
    const common=[...series[0].keys()].filter(d=>series[1].has(d)).sort();
    const blocks=common.flatMap((day,index)=>{
      const next=common.slice(index,index+7);
      if(next.length!==7 || Date.parse(next[6])-Date.parse(day)!==6*86400000)return [];
      return [series.map(s=>next.map(d=>s.get(d).slice(0,2)))];
    });
    if(blocks.length<4){by('simulation-status').textContent='Too few complete shared seven-day blocks.';by('simulation-table').innerHTML='';emptyPlot('simulation-chart');return;}
    const horizon=Number(by('horizon').value);
    by('simulation-status').textContent='Drawing 20,000 paired samples…';
    setTimeout(()=>{
      if(token!==revision)return;
      let seed=6284147;
      const rand = () => (seed=(Math.imul(1664525,seed)+1013904223)>>>0)/4294967296;
      const r=selected.map(()=>({pnl:[],drawdown:[],returnOnSpend:[]}));
      for(let draw=0;draw<20000;draw++){
        const totals=[0,0],spends=[0,0],peaks=[0,0],downs=[0,0];
        for(let step=0;step<horizon/7;step++){
          const block=blocks[Math.floor(rand()*blocks.length)];
          for(let i=0;i<2;i++)for(const [pnl,spend] of block[i]){
            totals[i]+=pnl;spends[i]+=spend;peaks[i]=Math.max(peaks[i],totals[i]);downs[i]=Math.max(downs[i],peaks[i]-totals[i]);
          }
        }
        for(let i=0;i<2;i++){
          r[i].pnl.push(totals[i]);r[i].drawdown.push(downs[i]);
          if(spends[i])r[i].returnOnSpend.push(totals[i]/spends[i]);
        }
      }
      const q=(sorted,p)=>sorted.length?sorted[Math.floor((sorted.length-1)*p)]:null;
      const rows=r.map((o,i)=>{
        const p=o.pnl.slice().sort((a,b)=>a-b),d=o.drawdown.sort((a,b)=>a-b),roi=o.returnOnSpend.sort((a,b)=>a-b);
        return [modes[selected[i]],net(q(p,.05)),net(q(p,.5)),net(q(p,.95)),pct(p.filter(x=>x < -eps).length/p.length),
          pct(q(roi,.5)),cash(q(d,.5)),cash(q(d,.05))+' to '+cash(q(d,.95))];
      });
      by('simulation-status').textContent='20,000 simulations · '+count(blocks.length)+' historical seven-day blocks';
      by('simulation-table').innerHTML=table(['Execution','5th percentile P&L','Median P&L','95th percentile P&L','Loss frequency',
        'Median return on spend','Median drawdown','5th to 95th drawdown'],rows);
      draw('simulation-chart',r.map((o,i)=>({type:'histogram',x:o.pnl,name:modes[selected[i]],opacity:.62,nbinsx:44,histnorm:'probability percent',
        marker:{color:colors[i?0:2]},hovertemplate:'$%{x:,.2f}<br>%{y:.1f}% of samples<extra>%{fullData.name}</extra>'})),
      {height:335,barmode:'overlay',legend:{orientation:'h',y:1.15},xaxis:{tickprefix:'$'},yaxis:{ticksuffix:'%'}});
    },20);
  }
  function context() {
    const issued=data.issued;
    const {strict,protocol,kualaLumpurTopOne}=data.selectionEvidence;
    if(kualaLumpurTopOne){
      by('selection-revision').hidden=false;
      by('selection-checks-title').textContent='Original roster checks through Nov 24';
      by('selection-checks-note').textContent='Both checks use simulated fills, a $1,000 starting wallet and Top 2 YES in Kuala Lumpur. Some dates overlap.';
    }
    const checks=[
      ['Rules known at entry',strict,'Included only markets with settlement rules we could verify before trading.'],
      ['ML model in production',issued,'Trades were simulated. These results helped us choose the trading rules.']
    ];
    by('selection-checks').innerHTML=checks.filter(([,result])=>result).map(([label,result,description])=>
      '<article class="evidence-item"><h4>'+label+'</h4><p class="subtle">'+
      dateLabel.formatRange(...result.dates.map(utcDate))+' · '+count(result.days)+' station-days</p><p class="evidence-result"><strong>'+
      net(result.net)+'</strong><span class="subtle">'+pct(ratio(result.net,result.spend))+
      ' return on spend</span></p><p class="subtle">'+description+'</p></article>').join('');
    const link=by('protocol-download');
    link.href='data:application/json;base64,'+protocol.bytes;
    link.download=protocol.file;
    by('protocol-window').textContent='The '+dateLabel.formatRange(...protocol.dates.map(utcDate))+
      ' test compares the original picked 11 with the nine-station YES lineup. Both start with $1,000. Results pending.'+
      (kualaLumpurTopOne?' Both use Top 2 YES in Kuala Lumpur.':'');
    by('protocol-recorded').textContent='Plan recorded '+dateLabel.format(utcDate(protocol.recorded.slice(0,10)))+' WIB.';
    by('protocol-fingerprint').textContent='SHA-256 '+protocol.sha256;
  }
  function metrics(s,arm){
    const t=s.t, full=!by('pre-entry').checked;
    const realized=full&&arm?arm.realized_drawdown:s.down;
    const drawdownLabel=full?'Max settlement drawdown':'Max drawdown by market date';
    const kpis=[['Net P&L',net(t[0])],['Spend incl. fees',cash(t[1])],[drawdownLabel,cash(realized)]];
    const returns=ratio(t[0],t[1]);
    by('metrics').innerHTML=s.n?'<div class="hero-caption">Return on spend</div><strong class="hero-value '+
      (returns==null?'':returns<0?'neg':'pos')+'">'+pct(returns)+'</strong><div class="kpis">'+
      kpis.map(([label,value])=>'<div class="kpi">'+label+'<strong>'+value+'</strong></div>').join('')+'</div>':
      '<p class="empty">No completed trades are available for this view.</p>';
    const detail=[['Trading fees',cash(t[2])],['Traded station-days',count(s.active)],['Order fills',count(t[3])],
      ['Profitable traded days',pct(ratio(s.positive,s.active))],['Shares filled after quote lock',pct(ratio(t[7],t[6]))],
      ['Profit factor',s.grossLoss?(s.grossGain/s.grossLoss).toFixed(2):s.grossGain?'∞':'—']];
    if(full&&arm&&scope==='picked'&&pickedCashLimit()===null){
      detail.push(['Peak open cost',cash(arm.peak_open)],['Peak cash needed for fills after reinvestment',cash(arm.peak_funding)]);
    }
    by('metrics-full').innerHTML=s.n?detail.map(([k,v])=>k+' <strong>'+v+'</strong>').join(' · '):'';
  }
  function strategyMetrics(rows, startingCapital, verifiedDates){
    const totals=zero(), daily=new Map();
    let grossProfit=0, grossLoss=0, trades=0;
    for(const row of rows){
      const [,date,pnl,,,fills]=row;
      add(totals,row,2);
      daily.set(date,(daily.get(date)||0)+pnl);
      if(!fills)continue;
      trades++;
      if(pnl>eps)grossProfit+=pnl;
      else if(pnl< -eps)grossLoss-=pnl;
    }
    const dates=verifiedDates||[...daily.keys()].sort();
    let equity=startingCapital, peak=startingCapital, drawdown=0, pnlSum=0;
    for(const date of dates){
      const pnl=daily.get(date)||0;
      pnlSum+=pnl;
      equity+=pnl;
      peak=Math.max(peak,equity);
      if(peak>0)drawdown=Math.max(drawdown,(peak-equity)/peak);
    }
    const mean=pnlSum/dates.length;
    const dispersion=dates.reduce((sum,date)=>sum+((daily.get(date)||0)-mean)**2,0);
    const std=dates.length>1?Math.sqrt(dispersion/(dates.length-1)):0;
    return {totals, ev:ratio(totals[0],trades), profitFactor:grossLoss?grossProfit/grossLoss:grossProfit?Infinity:null,
      drawdown:trades&&startingCapital>0?drawdown:null, sharpe:std>eps?Math.sqrt(365)*mean/std:null};
  }
  function compareStrategies(){
    const picked=scope==='picked', group=scopeGroup[scope], mode=by('execution').value;
    const dateRange=by('strategy-period').value;
    const inDateRange=day=>dateRange==='all'||(dateRange==='early'?day<'2026-08-01':day>='2026-08-01');
    const buttons=[...by('strategy-groups').querySelectorAll('button')];
    for(const button of buttons){
      button.hidden=!picked&&button.dataset.group==='chosen';
      button.setAttribute('aria-pressed',String(group===button.dataset.group));
    }
    const variantsInFamily=key=>key.startsWith(group==='no'?'no-':group==='top1'?'yes1-':'yes2-');
    const cashLimit=pickedCashLimit();
    const referenceCapital=arm=>cashLimit??arm?.peak_open??0;
    const armTotals=(key,label)=>{
      const arm=getArm(key), rows=filtered(arm,eligible).filter(r=>inDateRange(r[1]));
      return rows.length?[[label,strategyMetrics(rows,referenceCapital(arm))]]:[];
    };
    let choices, note;
    if(group==='chosen'){
      const byStrategy=new Map(), dates=[...new Set(currentRows.map(r=>r[1]).filter(inDateRange))].sort();
      for(const row of strategyRows()){
        if(!inDateRange(row[2]))continue;
        if(!byStrategy.has(row[0]))byStrategy.set(row[0],[]);
        byStrategy.get(row[0]).push(row.slice(1));
      }
      const capital=referenceCapital(getArm(armKey(mode)));
      choices=[...byStrategy].map(([key,rows])=>[variants[key],strategyMetrics(rows,capital,dates)]);
      note='Contributions within the picked portfolio';
    } else if(group==='size'){
      const keys=picked?['base','one','split','large/reference']:['base','one','split','scaled'];
      choices=keys.flatMap(key=>armTotals(armKey(key),modes[key]));
      note=picked?'Same picked station assignments':variants[by('strategy').value];
    } else if(picked){
      const keys=Object.keys(variants).filter(k=>variantsInFamily(k)&&getArm('large/'+k));
      const reference={top1:'yes1-60',top2:'yes2-80',no:'no-edge-10'}[group];
      choices=[...armTotals('large/reference',variants[reference]),...keys.flatMap(k=>armTotals('large/'+k,variants[k]))];
      note='Portfolio return with one rule changed · 30× YES / 120× NO';
    } else {
      choices=Object.entries(variants).filter(([key])=>variantsInFamily(key)).flatMap(([key,label])=>armTotals(key+'/'+mode,label));
      note='Independent funding per setting';
    }
    by('matrix-note').textContent=note;
    const periodNote=by('strategy-period-note');
    periodNote.hidden=dateRange==='all';
    periodNote.textContent=choices.length?'Uses fills from the full replay. Drawdown starts at reference equity for the selected dates.':
      by('pre-entry').checked?'No verified days in this range with the current settlement filter.':'No verified days in this range.';
    const decimal=value=>value==null?'—':Number.isFinite(value)?value.toFixed(2):'∞';
    by('matrix').innerHTML=table(['Setting','Return','Net P&L','Spend','Profit factor','Max drawdown %','EV per trade','Sharpe'],
      choices.map(([label,{totals:t,profitFactor,drawdown,ev,sharpe}])=>[
        label,pct(ratio(t[0],t[1])),net(t[0]),cash(t[1]),decimal(profitFactor),pct(drawdown),signed(ev),decimal(sharpe)
      ]));
    by('drawdown-basis').textContent=cashLimit!==null?'$1,000 reference equity per row. Picked rules show contributions from the shared wallet.':
      'Reference equity starts at the full replay’s peak cost of open positions for each setting.';
    if(!choices.length){emptyPlot('strategy-chart');return;}
    const labels=choices.map(([label])=>label.replace('Lowest-probability','Lowest-prob.').replace('below ','<'));
    const returns=choices.map(([,m])=>ratio(m.totals[0],m.totals[1]));
    draw('strategy-chart',[{type:'bar',orientation:'h',y:labels,x:returns,marker:{color:returns.map(r=>r<0?colors[1]:colors[0])},
      customdata:choices.map(([,m])=>[signed(m.totals[0]),cash(m.totals[1])]),
      hovertemplate:'%{y}<br>Return %{x:.1%}<br>Net %{customdata[0]} · Spend %{customdata[1]}<extra></extra>'}],
    {height:Math.max(160,choices.length*36+58),margin:{l:34,r:12,t:10,b:35},xaxis:{tickformat:'.1%',title:{text:'Return on spend',standoff:5}},
      yaxis:{autorange:'reversed',automargin:true}});
  }
  function showCoverage(rows,processed,traded){
    const reasonNames=['Traded','Verified, no fill','No market record','Missing or partial books','Other','Excluded by filter'];
    const reasonColors=['#126653','#4c79ae','#e1e4e8','#ca841f','#755496','#bd6374'];
    const months=new Map();
    for(const row of rows){
      const month=row[1].slice(0,7), key=dayKey(row[0],row[1]);
      if(!months.has(month))months.set(month,[0,0,0,0,0,0]);
      const counts=months.get(month);
      if(!accepted(row))counts[5]++;
      else if(traded.has(key))counts[0]++;
      else if(processed.has(key))counts[1]++;
      else if(row[5]==='not_in_catalog'||row[5]==='missing')counts[2]++;
      else if(row[5]==='compatible'&&(row[6]==='missing'||row[6]==='partial'))counts[3]++;
      else counts[4]++;
    }
    const dates=[...months.keys()].sort(), x=dates.map(m=>monthLabel.format(utcDate(m+'-01')));
    const labels=reasonNames.map((_,i)=>i).filter(i=>dates.some(m=>months.get(m)[i]>0));
    if(!dates.length){emptyPlot('coverage-chart');by('coverage').innerHTML='';return;}
    draw('coverage-chart',labels.map(i=>({type:'bar',name:reasonNames[i],x,y:dates.map(m=>months.get(m)[i]),
      marker:{color:reasonColors[i],line:{color:'#fff',width:.6},...(i===2?{pattern:{shape:'/',size:6,solidity:.17,fgcolor:'#69737c'}}:{})},
      hovertemplate:'%{y} %{fullData.name}<extra></extra>'})),
      {height:310,barmode:'stack',hovermode:'x',margin:{l:45,r:12,t:16,b:66},legend:{orientation:'h',y:-.2},xaxis:{automargin:true}});
    by('coverage').innerHTML=table(['Month',...labels.map(i=>reasonNames[i])],dates.map((m,i)=>[x[i],...labels.map(j=>count(months.get(m)[j]))]));
  }
  function render(){
    const v=view(), mode=by('execution').value, key=armKey(mode), arm=getArm(key);
    const coverage=selectedCoverage();
    eligible=new Set(coverage.filter(row=>row[2]).map(row=>dayKey(row[0],row[1])));
    currentRows=filtered(arm,eligible);
    const processed=new Set(currentRows.map(r=>dayKey(r[0],r[1])));
    const s=stats(currentRows);
    const next=JSON.stringify([scope,key,by('pre-entry').checked]);
    const selectionChanged=next!==filterKey;
    if(selectionChanged){
      filterKey=next;
      by('simulation-table').innerHTML='';emptyPlot('simulation-chart');
    }
    const picked=scope==='picked', scaled=mode==='scaled'&&scope==='all';
    const scaledStatus=data.allScaled?.status;
    const running=scaled&&scaledStatus!=='complete';
    by('title').textContent=picked?'Picked 11 portfolio':'All 29 stations';
    by('execution-label').textContent=picked?'Portfolio setup':'Order size';
    by('heat-execution-label').textContent=by('execution-label').textContent;
    by('heat-execution').value=mode;
    by('heat-strategy').value=by('strategy').value;
    const update=picked&&data.pickedUpdate?.status;
    const status=running?(scaledStatus==='failed'?'The scaled replay stopped with an error.':
      '30× YES / 120× NO replay in progress · '+count(data.allScaled?.complete||0)+' of '+
      (data.allScaled?.jobs||24)+' batches finished. The figures reflect finished batches.') :
      update&&update!=='complete'?'The figures use the earlier portfolio replay while the expanded replay is '+
      (update==='failed'?'unavailable.':'in progress.') : data.status!=='complete'?'The figures reflect finished replay batches.':'';
    by('status').textContent=status;
    by('status').hidden=!status;
    const cashLimit=pickedCashLimit();
    by('selected-setting').textContent=picked?modes[mode]+(cashLimit===null?' · No cash limit':''):
      variants[by('strategy').value]+' · '+modes[mode];
    by('selection-link').hidden=!picked;
    by('selection-evidence').hidden=!picked;
    by('period-heading').textContent=by('period').value==='week'?'Weekly P&L':'Monthly P&L';
    const dates=s.chronological;
    const retrospective=coverage.filter(row=>row[4]&&processed.has(dayKey(row[0],row[1]))).length;
    by('scope-note').textContent=(dates.length?dateLabel.formatRange(utcDate(dates[0]),utcDate(dates.at(-1)))+' · ':'')+
      '15-minute delay · 08:15–09:12 station-local time';
    metrics(s,arm);
    const funding=picked?(cashLimit===null?'No cash limit':cash(cashLimit)+' shared wallet'):'Independent funding per setting';
    by('evidence-note').textContent=[count(s.n)+' verified station-days',funding,
      count(retrospective)+' matched after settlement'].join(' · ');
    by('filter-note').textContent=by('pre-entry').checked?'Shows contributions from qualifying days in the full replay.':
      'Earlier markets can qualify when NOAA matches the observed settlement temperature or official winning range.';
    showCoverage(v.coverage||[],processed,new Set(currentRows.filter(r=>r[5]>0).map(r=>dayKey(r[0],r[1]))));
    timeCharts(s); contributions(); compareStrategies(); liquidity(); accuracyPlots();
    if(selectionChanged)simulations();
  }
  function chooseScope(value){
    if(by('execution').value)scopeExecution[scope]=by('execution').value;
    scope=value;
    by('scope-all').setAttribute('aria-pressed',String(scope==='all'));
    by('scope-picked').setAttribute('aria-pressed',String(scope==='picked'));
    by('strategy-wrap').hidden=scope==='picked';
    by('heat-strategy-wrap').hidden=scope==='picked';
    options('station',[['','All stations'],...(view().stations||[]).map(id=>[id,city(id)+' · '+id]).sort((a,b)=>a[1].localeCompare(b[1]))]);
    const executions=Object.entries(modes).filter(([key])=>scope==='picked'?key!=='scaled':!key.startsWith('large/'));
    options('execution',executions,scopeExecution[scope]);
    options('heat-execution',executions,scopeExecution[scope]);
    by('execution').value=scopeExecution[scope];
    render();
  }
  function activateTab(name, focus=false){
    const tabs=[...document.querySelectorAll('[role="tab"]')];
    for(const tab of tabs){
      const active=tab.id==='tab-'+name;
      tab.setAttribute('aria-selected',String(active));tab.tabIndex=active?0:-1;
      by(tab.getAttribute('aria-controls')).hidden=!active;
      if(active&&focus)tab.focus();
    }
    requestAnimationFrame(()=>by('panel-'+name).querySelectorAll('.js-plotly-plot').forEach(el=>{
      if(el.offsetWidth&&!el.hidden)Plotly.Plots.resize(el);
    }));
  }
  function bindNavigation(){
    const tabs=[...document.querySelectorAll('[role="tab"]')];
    for(const [index,tab] of tabs.entries()){
      tab.onclick=()=>activateTab(tab.id.slice(4));
      tab.onkeydown=event=>{
        const next={ArrowRight:(index+1)%tabs.length,ArrowLeft:(index+tabs.length-1)%tabs.length,Home:0,End:tabs.length-1}[event.key];
        if(next==null)return;
        event.preventDefault();activateTab(tabs[next].id.slice(4),true);
      };
    }
    for(const link of document.querySelectorAll('[data-tab]'))link.onclick=event=>{
      event.preventDefault();
      activateTab(link.dataset.tab,true);
      requestAnimationFrame(()=>by(link.hash.slice(1)).scrollIntoView({block:'nearest'}));
    };
    for(const button of document.querySelectorAll('.expand'))button.onclick=()=>{
      const target=by(button.getAttribute('aria-controls'));
      target.hidden=!target.hidden;button.setAttribute('aria-expanded',String(!target.hidden));
    };
    for(const button of by('strategy-groups').querySelectorAll('button'))button.onclick=()=>{
      scopeGroup[scope]=button.dataset.group;compareStrategies();
    };
    const anchor=location.hash.slice(1);
    if(anchor==='coverage-details')activateTab('stations');
    else if(anchor==='selection-evidence'){
      activateTab('strategies');
      requestAnimationFrame(()=>by(anchor).scrollIntoView());
    }
    else if(tabs.some(t=>t.id===anchor))activateTab(anchor.slice(4));
  }
  async function initialize(){
    const bytes=Uint8Array.from(atob(by('report-data').textContent.trim()),c=>c.charCodeAt(0));
    data=JSON.parse(await new Response(new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'))).text());
    options('strategy',Object.entries(variants),'yes2-80');
    options('heat-strategy',Object.entries(variants),'yes2-80');
    for(const id of ['strategy','execution','pre-entry','period','heat-measure'])by(id).onchange=render;
    by('heat-execution').onchange=()=>{by('execution').value=by('heat-execution').value;render();};
    by('heat-strategy').onchange=()=>{by('strategy').value=by('heat-strategy').value;render();};
    by('strategy-period').onchange=compareStrategies;
    by('station').onchange=contributions;
    by('horizon').onchange=simulations;
    by('scope-all').onclick=()=>chooseScope('all');by('scope-picked').onclick=()=>chooseScope('picked');
    bindNavigation();context();chooseScope(keys(data.scopes.picked?.arms).length||!keys(data.scopes.all?.arms).length?'picked':'all');
  }
  initialize().catch(error=>{by('status').textContent='The report could not render. Open this file in a current browser with gzip support.'; console.error(error);});
})();
