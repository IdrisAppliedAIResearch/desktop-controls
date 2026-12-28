let usageRange='today',selectedTokenDay=null,tokenChartSignature=null;
const compact=new Intl.NumberFormat(undefined,{notation:'compact',maximumFractionDigits:1});
const exact=new Intl.NumberFormat();
const metricNumber=n=>Number.isFinite(n)?compact.format(n):'—';
const metricExact=n=>Number.isFinite(n)?exact.format(n):'—';
const duration=n=>!Number.isFinite(n)?'—':n<1?`${Math.round(n*1000)} ms`:n<60?`${n.toFixed(1)} s`:n<3600?`${(n/60).toFixed(1)} min`:`${(n/3600).toFixed(1)} h`;
const age=t=>Number.isFinite(t)?`${duration(Math.max(0,Date.now()/1000-t))} ago`:'not recorded';
function metricText(id,text){$(id).textContent=text;}
function metricNode(tag,text,css){const node=document.createElement(tag);if(text!==undefined)node.textContent=text;if(css)node.className=css;return node;}
function metricRow(title,detail){const row=metricNode('div',undefined,'metric-row');row.append(metricNode('strong',title),metricNode('span',detail));return row;}
function showView(view){if(!['controls','metrics','artifacts','schedules'].includes(view))view='controls';for(const name of ['controls','metrics','artifacts','schedules']){if($(name+'-panel'))$(name+'-panel').hidden=name!==view;if($(name+'-tab'))$(name+'-tab').setAttribute('aria-pressed',String(name===view));}sessionStorage.setItem('desktop-view',view);renderDevice();if(typeof window!=='undefined')window.scrollTo(0,0);if(typeof loadWorkers==='function'&&view==='metrics')loadWorkers();if(view==='artifacts'&&typeof openArtifacts==='function')openArtifacts();if(view==='schedules'&&typeof loadSchedules==='function'){if(typeof taskChatID!=='undefined'&&taskChatID)loadTaskChat();else loadSchedules();}}
$('controls-tab').onclick=()=>showView('controls');$('metrics-tab').onclick=()=>showView('metrics');
for(const range of ['today','week','all'])$('range-'+range).onclick=()=>{usageRange=range;for(const other of ['today','week','all'])$('range-'+other).setAttribute('aria-pressed',String(other===range));renderMetrics();};
showView(sessionStorage.getItem('desktop-view')||'controls');
function drawTokens(days){
  const svg=$('token-chart'),signature=JSON.stringify(days||[]);if(signature===tokenChartSignature)return;tokenChartSignature=signature;svg.replaceChildren();$('token-tooltip').hidden=true;
  if(!days?.length)return;
  const max=Math.max(1,...days.map(day=>day.accounted));
  const ns='http://www.w3.org/2000/svg';
  days.forEach((day,index)=>{
    const height=Math.max(day.accounted?2:0,day.accounted/max*70);
    const bar=document.createElementNS(ns,'rect');
    for(const [key,value]of Object.entries({x:index*50+10,y:78-height,width:30,height,rx:4,fill:index===days.length-1?'#abedcf':'#537f73'}))bar.setAttribute(key,String(value));
    const group=document.createElementNS(ns,'g');group.setAttribute('role','button');group.setAttribute('tabindex','0');group.setAttribute('aria-label',`${day.date}: ${metricExact(day.accounted)} tokens`);group.setAttribute('aria-pressed',String(selectedTokenDay===day.date));
    const hit=document.createElementNS(ns,'rect');for(const [key,value]of Object.entries({x:index*50,y:0,width:50,height:108,fill:'transparent'}))hit.setAttribute(key,String(value));group.append(hit);
    const reveal=()=>{selectedTokenDay=selectedTokenDay===day.date?null:day.date;showTokenValue(days);};group.onclick=reveal;group.onkeydown=event=>{if(['Enter',' '].includes(event.key)){event.preventDefault();reveal();}else if(event.key==='Escape'){selectedTokenDay=null;showTokenValue(days);}};
    const title=document.createElementNS(ns,'title');title.textContent=`${day.date}: ${metricExact(day.accounted)} tokens`;bar.append(title);group.append(bar);
    const label=document.createElementNS(ns,'text');label.setAttribute('x',String(index*50+25));label.setAttribute('y','101');label.setAttribute('text-anchor','middle');label.setAttribute('fill','#a0b3ba');label.setAttribute('font-size','10');label.textContent=new Date(day.date+'T12:00:00').toLocaleDateString(undefined,{weekday:'short'});group.append(label);svg.append(group);
  });
  showTokenValue(days);
}
function showTokenValue(days){
 const index=days.findIndex(day=>day.date===selectedTokenDay),tip=$('token-tooltip');tip.hidden=index<0;
 for(const [i,group]of [...$('token-chart').children].entries())group.setAttribute('aria-pressed',String(i===index));
 if(index<0)return;const day=days[index],max=Math.max(1,...days.map(d=>d.accounted));tip.textContent=metricExact(day.accounted);tip.setAttribute('aria-label',`${day.date}: ${metricExact(day.accounted)} tokens`);tip.style.left=Math.max(17,Math.min(83,(index*50+25)/350*100))+'%';tip.style.bottom=(108-(78-Math.max(day.accounted?2:0,day.accounted/max*70)))/108*100+'%';
}
for(const [name,labels] of Object.entries({context:['Desktop','Laptop'],performance:['Muse Glimmer','Mistral 5 Nano','Qwen4 35B','DeepSeek 1214','Laptop Muse Glimmer','Laptop Qwen4 35B']})){
  const pages=$(name+'-pages');
  pages.addEventListener('scroll',()=>{const index=pages.clientWidth?Math.round(pages.scrollLeft/pages.clientWidth):0;labels.forEach((label,i)=>{const dot=$(`${name}-dot-${i}`);dot.classList.toggle('active',i===index);dot.setAttribute('aria-current',String(i===index));dot.setAttribute('aria-label',label+(i===index?', current page':''));});},{passive:true});
  pages.addEventListener('keydown',event=>{if(event.target!==pages||!['ArrowLeft','ArrowRight'].includes(event.key))return;event.preventDefault();pages.scrollBy({left:pages.clientWidth*(event.key==='ArrowRight'?1:-1),behavior:'auto'});});
}
const modelName=id=>id.startsWith('laptop/')?'Laptop '+modelName(id.slice(7)):names[id]||id;
function performanceDetail(s,label){
  if(!s)return `Waiting for a recorded ${label} request.`;
  const logged=s.source==='log'?(Number.isFinite(s.time)?'Engine log timings, logged '+age(s.time)+'.':'Engine log timings include no total request time.'):Number.isFinite(s.time)?age(s.time)+'.':'Request timing time was not recorded.';
  const first=s.ttft_source==='gateway'?'First token measured at the gateway. ':s.ttft_source==='engine'?'First token measured by the engine. ':s.ttft_source==='dsh'?'First token measured by DSH. ':s.source==='log'&&!s.total_source?'Saved engine timings; first-token and total request times were not recorded. ':'First-token time was not recorded. ';
  const total=s.total_source==='gateway'?'Total request measured at the gateway. ':s.total_source==='dsh'?'Total request measured by DSH, waiting included. ':s.total_source==='opencode'?'Total request measured by OpenCode. ':'';
  return `${metricExact(s.prompt_tokens)} prompt / ${metricExact(s.completion_tokens)} output tokens · ${metricExact(s.prefix_cache_hit_tokens)} cached. ${first}${total}${logged}`;
}
function renderMetrics(){
  const m=state?.metrics,gate=online?state?.gate:null;
  const sources=m?.sources||{};
  const missing=Object.entries(sources).filter(([,source])=>!source.available).map(([name])=>({chats:'OpenCode',legacy:'historical counter',native:'NInfer',gateway:'gateway',strata:'engine',dsv411214:'DeepSeek 1214',harness:'stress test'}[name]));
  metricText('metrics-freshness',!online?'Offline · Showing last snapshot':!m?.sampled_at?'Collecting metrics…':`Updated ${age(m.sampled_at)}${missing.length?' · Unavailable/stale: '+missing.join(', '):''}`);
  const sessions=m?.chats?.sessions||[];
  const range=m?.chats?.ranges?.[usageRange],u=range?.totals;
  for(const [id,key]of [['tokens-input','input'],['tokens-output','output'],['tokens-cache','cache_read'],['tokens-requests','requests']]){metricText(id,metricNumber(u?.[key]));$(id).setAttribute('title',metricExact(u?.[key]));}
  const prompt=u?u.input+u.cache_read+u.cache_write:0;
  const laptop=range?.laptop;
  metricText('token-detail',u?`${prompt?(u.cache_read/prompt*100).toFixed(1):'0'}% of input read from cache · ${metricExact(u.cache_write)} cache write · ${metricExact(u.reasoning)} reported reasoning tokens${laptop?` · ${metricNumber(laptop.accounted)} of ${metricNumber(u.accounted)} tokens on the laptop`:''}`:'OpenCode usage unavailable.');
  drawTokens(m?.chats?.days);
  $('model-breakdown').replaceChildren(...Object.entries(range?.models||{}).map(([model,values])=>metricRow(modelName(model),`${metricNumber(values.input)} input · ${metricNumber(values.output)} output · ${metricNumber(values.cache_read)} cached`)));
  const last=m?.chats?.latest;
  metricText('context-model',last?(names[last.model]||last.model):'—');metricText('context-used',metricNumber(last?.context_tokens));$('context-used').setAttribute('title',metricExact(last?.context_tokens));
  const limit=last?.context_limit||1048576;$('context-meter').max=limit; // 1048576 fallback: all live routes are >=1M (262144 was flash-next's window).
  metricText('context-percent',last?`${(last.context_tokens/limit*100).toFixed(1)}% of ${metricNumber(limit)}`:'of 1M');$('context-meter').value=last?.context_tokens||0;
  metricText('context-detail',last?`${metricNumber(last.cache_read)} cached · ${age(last.time)}`:'No completed OpenCode request recorded.');
  const there=m?.laptop?.latest,running=online&&state?.laptop?.running,used=there?there.prompt_tokens+there.completion_tokens:undefined;
  const room=there&&(laptopModels[running?.model]===there.model&&running.context||there.context_limit);
  metricText('laptop-context-model',there?names[there.model]:'—');metricText('laptop-context-used',metricNumber(used));$('laptop-context-used').setAttribute('title',metricExact(used));
  $('laptop-context-meter').max=room||218112;$('laptop-context-meter').value=used||0;
  metricText('laptop-context-percent',there?`${(used/room*100).toFixed(1)}% of ${metricNumber(room)}`:'of 218K');
  metricText('laptop-context-detail',there?`${metricNumber(there.prefix_cache_hit_tokens)} cached · ${age(there.time)}`:'No completed laptop request recorded.');
  const perf=m?.strata?.by_model||{},laptopPerf=m?.laptop?.by_model||{};
  // Basalt-backed slides (muse, mistral, q4); DeepSeek is handled separately below.
  for(const [prefix,s,label] of [['muse',perf['muse-glimmer'],'Muse Glimmer'],['mistral',perf['mistral-5-nano'],'Mistral 5 Nano'],['q4',perf['qwen4-35b-a3b'],'Qwen4 35B'],
    ['laptop-muse',laptopPerf['muse-glimmer'],'laptop Muse Glimmer'],['laptop-q4',laptopPerf['qwen4-35b-a3b'],'laptop Qwen4 35B']]){
    metricText(prefix+'-prefill-speed',s?.prefill_tps!=null?`${metricNumber(s.prefill_tps)} t/s`:'—');metricText(prefix+'-decode-speed',s?.decode_tps!=null?`${metricNumber(s.decode_tps)} t/s`:'—');metricText(prefix+'-ttft',duration(s?.ttft_seconds));metricText(prefix+'-request-time',duration(s?.total_seconds));
    $(prefix+'-timing-breakdown').replaceChildren(...(s?[metricRow('Prompt processing',duration(s.prefill_seconds)),metricRow('Decode',duration(s.decode_seconds))]:[]));
    metricText(prefix+'-native-detail',performanceDetail(s,label));
  }
  const dsv411214=m?.dsv411214?.latest;
  metricText('dsv411214-prefill-speed',dsv411214?.prefill_tps!=null?`${metricNumber(dsv411214.prefill_tps)} t/s`:'—');metricText('dsv411214-decode-speed',dsv411214?.decode_tps!=null?`${metricNumber(dsv411214.decode_tps)} t/s`:'—');metricText('dsv411214-ttft',duration(dsv411214?.ttft_seconds));metricText('dsv411214-request-time',duration(dsv411214?.total_seconds));
  $('dsv411214-timing-breakdown').replaceChildren(...(dsv411214?[metricRow('Prompt processing',duration(dsv411214.prefill_seconds)),metricRow('Decode',duration(dsv411214.decode_seconds))]:[]));
  metricText('dsv411214-native-detail',performanceDetail(dsv411214,'DeepSeek 1214'));
  const legacy=m?.legacy;
  metricText('legacy-total',legacy&&legacy.input!=null&&legacy.output!=null?`${metricNumber(legacy.input+legacy.output)} tokens`:'Unavailable');
  metricText('legacy-detail',legacy?`${metricExact(legacy.input)} prompt · ${metricExact(legacy.output)} generated. Last recorded ${legacy.last_update?new Date(legacy.last_update).toLocaleString():'unknown'}.`:'The existing metrics database is not available.');
  const native=m?.native;
  metricText('native-total',native&&native.input!=null&&native.output!=null?`${metricNumber(native.input+native.output)} tokens`:'Unavailable');
  metricText('native-total-detail',native?`${metricExact(native.input)} prompt · ${metricExact(native.output)} output · ${metricExact(native.requests)} requests. ${metricExact(native.cache_read)} input tokens reused. Includes non-OpenCode requests and tests.`:'The NInfer ledger is not available.');
  const history=m?.gateway?.recent_requests||[],restores=m?.gateway?.restorations||[];
  $('request-history').replaceChildren(...history.slice(0,5).map(r=>metricRow(`${names[r.model]||r.model} request`,`${duration(r.seconds)} · ${age(r.time)}`)),...restores.slice(0,2).map(r=>metricRow(r.restored?'Next reload':'Next reload failed',`${duration(r.seconds)} · ${age(r.time)}`)));
  $('session-history').replaceChildren(...sessions.slice(0,5).map(s=>metricRow(s.title,`${s.stage} · ${age(s.updated)}`)));
}
