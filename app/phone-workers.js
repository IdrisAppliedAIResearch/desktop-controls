let workerParent='',workerID=null,workerListTimer,workerTimer,workerListBusy=false,workerEpoch=0,workerFetch=0,workerMessages=new Map(),workerMessageSignature='',workerApprovalSignature='',workerEarlier=false;
const workerLabel=state=>({needs_approval:'Needs approval',busy:'Working',retry:'Retrying',idle:'Idle',unavailable:'Offline',done:'Done',unknown:'Recorded'}[state]||state);
const workerBusy=state=>['busy','retry','needs_approval'].includes(state);
async function workerJSON(url,options={}){const response=await fetch(url,{cache:'no-store',signal:AbortSignal.timeout(12000),...options});const value=await response.json();if(!response.ok)throw Error(value.error||'Worker view unavailable.');return value;}
function workerPill(w,withChat){
 const pill=metricNode('button',undefined,'worker-pill '+((w.state==='needs_approval'||w.state==='busy')?'attention':''));pill.type='button';
 const note=workerLabel(w.state)+(withChat&&w.parent_title?' · '+w.parent_title:'');
 pill.append(metricNode('span',w.title||w.label,'worker-name'),metricNode('small',note));pill.title=note;pill.onclick=()=>openWorker(w.id);return pill;
}
function renderWorkerList(data){
 const box=$('worker-pills'),live=data.parent==='';
 const sig=JSON.stringify([data.parent,data.workers]);
 if(box.dataset.signature!==sig){box.dataset.signature=sig;box.replaceChildren(...(data.workers||[]).map(w=>workerPill(w,live)));}
 const total=(data.groups||[]).reduce((sum,group)=>sum+(group.total||0),0);
 $('workers-summary').textContent=total?String(total):'';
 const empty=$('workers-empty');empty.hidden=!!(data.workers||[]).length;
 if(!empty.hidden)empty.textContent=live?'Nothing is running right now. Choose a chat to see the subagents it ran in the last 7 days.':'No subagents in this chat during the last 7 days.';
 $('workers-error').hidden=!data.error;$('workers-error').textContent=data.error||'';
}
async function loadWorkers(){
 if($('metrics-panel').hidden||document.hidden)return;
 // A selection made while a fetch is in flight must not wait for the 5s poll.
 if(workerListBusy){clearTimeout(workerListTimer);workerListTimer=setTimeout(loadWorkers,300);return;}
 workerListBusy=true;
 const parent=workerParent;
 try{
  const data=await workerJSON('/api/workers'+(parent?'?parent='+encodeURIComponent(parent):''));if(parent!==workerParent)return;
  const select=$('workers-group'),signature=JSON.stringify(data.groups);
  if(select.dataset.signature!==signature){select.dataset.signature=signature;const running=metricNode('option','Running now');running.value='';select.replaceChildren(running,...(data.groups||[]).map(g=>{const option=metricNode('option',g.title+' · '+(g.total||0)+(g.working?' · '+g.working+' working':'')+(g.attention?' · '+g.attention+' needs you':''));option.value=g.id;return option;}));}
  select.value=parent;
  select.hidden=!(data.groups||[]).length;
  renderWorkerList(data);
 }catch(error){$('workers-error').hidden=false;$('workers-error').textContent=error.message;}
 finally{workerListBusy=false;clearTimeout(workerListTimer);if(!$('metrics-panel').hidden&&!document.hidden)workerListTimer=setTimeout(loadWorkers,parent===workerParent?5000:300);}
}
function workerError(error){$('worker-error').hidden=!error;$('worker-error').textContent=error?.message||'';}
function openWorker(id){
 workerID=id;workerEpoch++;workerMessages=new Map();workerMessageSignature='';workerApprovalSignature='';workerEarlier=null;
 $('worker-title').textContent='Subagent';$('worker-state').textContent='Loading…';$('worker-messages').replaceChildren();$('worker-approvals').replaceChildren();$('worker-older').hidden=true;workerError(null);
 $('worker-viewer').showModal();loadWorker();
}
async function workerPost(id,body){const status=await workerJSON('/api/status');return workerJSON('/api/workers',{method:'POST',headers:{'Content-Type':'application/json','X-Control-Token':status.csrf},body:JSON.stringify({id,...body})});}
async function loadWorker(before){
 const id=workerID,epoch=workerEpoch,sequence=++workerFetch;if(!id)return;clearTimeout(workerTimer);
 try{
  const data=await workerJSON('/api/workers/conversation?id='+encodeURIComponent(id)+(before?'&before='+encodeURIComponent(before):''));
  if(id!==workerID||epoch!==workerEpoch||sequence!==workerFetch)return;
  const view=$('worker-messages'),bottom=view.scrollHeight-view.scrollTop-view.clientHeight<80,top=view.scrollTop,height=view.scrollHeight;
  if(before||workerEarlier===null)workerEarlier=data.messages.length>=100;
  for(const message of data.messages)workerMessages.set(message.info.id,message);
  const messages=[...workerMessages.values()].sort((a,b)=>(a.info.time?.created||0)-(b.info.time?.created||0));
  $('worker-title').textContent=data.worker.title;
  $('worker-state').textContent=(data.permissions.length||data.questions.length?'Needs your input':workerLabel(data.session_state))+' · '+data.worker.parent_title;
  const busy=workerBusy(data.session_state);
  const signature=JSON.stringify([messages,busy]);
  if(signature!==workerMessageSignature){workerMessageSignature=signature;renderConversationMessages(view,messages,'Assignment',null,busy);if(!messages.length)view.append(metricNode('p','No messages yet.','muted'));view.scrollTop=before?top+view.scrollHeight-height:bottom?view.scrollHeight:top;}
  $('worker-older').hidden=!workerEarlier;
  const approvals=JSON.stringify([data.permissions,data.questions]);
  if(approvals!==workerApprovalSignature){workerApprovalSignature=approvals;renderTaskRequests(data,{box:$('worker-approvals'),post:body=>workerPost(id,body),refresh:async()=>{if(id===workerID&&epoch===workerEpoch)await loadWorker();await loadWorkers();},error:error=>{if(id===workerID&&epoch===workerEpoch)workerError(error);}});}
  workerError(null);
 }catch(error){if(id===workerID&&epoch===workerEpoch&&sequence===workerFetch)workerError(error);}
 finally{if(id===workerID&&epoch===workerEpoch&&sequence===workerFetch&&!document.hidden)workerTimer=setTimeout(loadWorker,3000);}
}
$('workers-group').onchange=()=>{workerParent=$('workers-group').value;loadWorkers();};
$('worker-close').onclick=()=>$('worker-viewer').close();
$('worker-viewer').addEventListener('close',()=>{workerID=null;workerEpoch++;clearTimeout(workerTimer);});
$('worker-older').onclick=()=>{const first=[...workerMessages.values()].sort((a,b)=>(a.info.time?.created||0)-(b.info.time?.created||0))[0];if(first)loadWorker(first.info.id);};
$('worker-latest').onclick=()=>{$('worker-messages').scrollTop=$('worker-messages').scrollHeight;};
document.addEventListener('visibilitychange',()=>{if(!document.hidden){loadWorkers();if(workerID)loadWorker();}else{clearTimeout(workerListTimer);clearTimeout(workerTimer);}});
if(!$('metrics-panel').hidden)loadWorkers();

// Notification deep links (source: phone-notification-links.js).
// ntfy links open the existing task/worker history and its approval controls.
(() => {
 if(typeof location==='undefined')return;
 const params=new URLSearchParams(location.search),task=params.get('task'),worker=params.get('worker'),view=params.get('view');
 if(task){showView('schedules');openTaskChat(task);}
 else if(worker){showView('metrics');openWorker(worker);}
 else if(view)showView(view);
})();
