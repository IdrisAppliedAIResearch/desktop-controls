let scheduleData=null,scheduleBusy=false,scheduleTimer=null,scheduleLoading=false;
const scheduleTime=value=>value?new Date(value*1000).toLocaleString(undefined,{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'}):'—';
const taskDayPresets={daily:[0,1,2,3,4,5,6],weekdays:[0,1,2,3,4],weekends:[5,6]};
function taskDayMode(schedule){
 if(schedule.type!=='weekly')return schedule.type;
 const selected=[...new Set(schedule.days)].sort((a,b)=>a-b).join(',');
 return Object.keys(taskDayPresets).find(key=>taskDayPresets[key].join(',')===selected)||'weekly';
}
function scheduleDescription(s){
 if(s.type==='once')return 'Once · '+new Date(s.at).toLocaleString();
 if(s.type==='interval')return 'Every '+s.minutes+' minutes';
 const days=['Mon','Tue','Wed','Thu','Fri','Sat','Sun'];
 const mode=taskDayMode(s);
 return ({daily:'Every day',weekdays:'Weekdays',weekends:'Weekends'}[mode]||[...s.days].sort((a,b)=>a-b).map(d=>days[d]).join(', '))+' at '+s.time+' · '+(s.timezone||SETTINGS.timeZone);
}
function syncTaskModelFields(){
 const dsh=$('task-runner').value==='dsh';
 const dsv411214=document.querySelector('#task-model option[value="dsv411214"]');
 if(dsv411214)dsv411214.hidden=!dsh;
 const q4=document.querySelector('#task-model option[value="qwen4"]');
 if(q4)q4.hidden=false;
 $('task-model-label').textContent=dsh?'Model for this task':'Model to start if none is running';
 $('task-model-note').textContent=dsh?'DSH loads the model on demand and leaves it running for other sessions.':'If a model is already loaded, the task uses it and leaves it running.';
  if(!dsh&&$('task-model').value==='dsv411214')$('task-model').value='muse';
}
function scheduleButton(text,action,id){const b=metricNode('button',text,'schedule-button');b.disabled=scheduleBusy;b.onclick=()=>scheduleAction(action,id);return b;}
const latestScheduleTurn=run=>run.latest_turn||run;
const taskStates={queued:'Queued',starting:'Starting model',dispatching:'Sending message',running:'Responding',needs_approval:'Needs your input',finishing:'Finishing',succeeded:'Completed',failed:'Failed',cancelled:'Stopped',interrupted:'Interrupted'};
function renderSchedules(){
 if(!scheduleData)return;
 const expanded=new Set([...document.querySelectorAll('#schedule-list details[open]')].map(n=>n.dataset.key));
 const tasks=$('schedule-list');tasks.replaceChildren();
 if(!scheduleData.tasks.length)tasks.append(metricNode('p','No tasks yet.','muted'));
 for(const task of scheduleData.tasks){
  const root=scheduleData.runs.filter(r=>r.task_id===task.id).sort((a,b)=>(latestScheduleTurn(b).due||0)-(latestScheduleTurn(a).due||0))[0];
  const latest=root?latestScheduleTurn(root):null;
  const card=metricNode('section',undefined,'card schedule-card'),head=metricNode('button',undefined,'task-open');head.type='button';head.disabled=!!task.deleting;head.onclick=()=>openTaskChat(task.id);
  card.addEventListener('click',event=>{if(!task.deleting&&!event.target.closest('button,details,a,input'))openTaskChat(task.id);});
  const title=metricNode('span',task.title,'task-card-title');head.append(title);
  const row=metricNode('div',undefined,'task-card-heading'),menu=metricNode('details',undefined,'task-menu');menu.dataset.key='menu-'+task.id;menu.open=expanded.has(menu.dataset.key);
  const menuTitle=metricNode('summary','☰');menuTitle.setAttribute('aria-label','Actions for '+task.title);
 const options=metricNode('div',undefined,'task-menu-options'),edit=metricNode('button','Edit task'),compact=metricNode('button',compactingTaskID===task.id?'Compacting…':'Compact Chat'),remove=metricNode('button',task.deleting?'Retry delete':'Delete task');edit.type=compact.type=remove.type='button';remove.className='danger';
 const active=scheduleData.runs.some(r=>r.task_id===task.id&&['queued','starting','dispatching','running','needs_approval','finishing'].includes(latestScheduleTurn(r).state));
 edit.disabled=active||!!task.deleting;remove.disabled=active;compact.disabled=active||!!task.deleting||compactingTaskID!==null||task.runner==='dsh';edit.onclick=()=>{menu.open=false;openTaskEditor(task);};compact.onclick=()=>{menu.open=false;openTaskCompact(task);};remove.onclick=()=>{menu.open=false;openTaskDelete(task);};
 options.append(edit,compact,remove);menu.append(menuTitle,options);row.append(head,menu);card.append(row);
  card.append(metricNode('p',scheduleDescription(task.schedule),'schedule-cadence'));
  card.append(metricNode('p',task.enabled?'Next · '+scheduleTime(task.next_due):task.next_due?'Schedule paused':'One-time schedule finished','small muted'));
  if(latest){card.append(metricNode('p',(taskStates[latest.state]||latest.state)+' · '+scheduleTime(latest.finished||latest.started||latest.due),'small muted'));if(latest.report){const preview=renderArtifactMarkdown(latest.report);preview.classList.add('task-preview');card.append(preview);}}
  if(task.delete_error)card.append(metricNode('p',task.delete_error,'notice error'));
  const details=metricNode('details'),summary=metricNode('summary','Schedule & assignment');details.dataset.key=task.id;details.open=expanded.has(task.id);const dsh=task.runner==='dsh',modelLabel={'27b':'Qwen 27B',dsv411214:'DeepSeek 1214',qwen4:'Qwen4 35B',muse:'Muse Glimmer',mistral:'Mistral 5 Nano'}[task.model]||task.model;
  details.append(summary,metricNode('p',task.prompt,'schedule-prompt'),metricNode('p','Folder: '+task.directory,'small muted'),metricNode('p',dsh?('Runs in the DSH web harness · '+modelLabel+' · The session stays open in the DSH UI.'):'Cold start: '+modelLabel+' · Uses the loaded model if one is already running.','small muted'));
  const actions=metricNode('div',undefined,'schedule-actions');if(task.next_due)actions.append(scheduleButton(task.enabled?'Pause':'Resume',task.enabled?'pause':'resume',task.id));actions.append(scheduleButton('Run now','run_now',task.id));if(task.deleting)for(const b of actions.children)b.disabled=true;details.append(actions);card.append(details);if(active)options.append(metricNode('p','Stop this run before editing, compacting or deleting.','small muted'));tasks.append(card);
 }
}
async function loadSchedules(){
 if(scheduleLoading)return;scheduleLoading=true;
 try{const response=await fetch('/api/schedules',{cache:'no-store',signal:AbortSignal.timeout(8000)});const data=await response.json();if(!response.ok)throw Error(data.error);scheduleData=data;renderSchedules();$('schedule-error').hidden=true;}
 catch(error){$('schedule-error').hidden=false;$('schedule-error').textContent=error.message;}
 finally{scheduleLoading=false;clearTimeout(scheduleTimer);if(!$('schedules-panel').hidden&&!taskChatID)scheduleTimer=setTimeout(loadSchedules,10000);}
}
async function scheduleAction(action,id){
 scheduleBusy=true;renderSchedules();
 try{const status=await (await fetch('/api/status',{cache:'no-store'})).json();const response=await fetch('/api/schedules',{method:'POST',headers:{'Content-Type':'application/json','X-Control-Token':status.csrf},body:JSON.stringify({action,id,request_id:uuid()})});const data=await response.json();if(!response.ok)throw Error(data.error);await loadSchedules();}
 catch(error){$('schedule-error').hidden=false;$('schedule-error').textContent=error.message;}
 finally{scheduleBusy=false;renderSchedules();}
}
// Manual compaction runs synchronously against the loaded model and can take a
// while on long conversations. The modal confirms it, like desktop restart does;
// one at a time, and the backend still refuses an active run or busy session.
let compactingTaskID=null,taskCompacting=null;
function openTaskCompact(task){
 taskCompacting=task;$('task-compact-name').textContent=task.title;$('task-compact-error').hidden=true;
 $('task-compact-confirm').textContent='Compact Chat';$('task-compact-confirm').disabled=false;$('task-compact-cancel').disabled=false;$('task-compact-dialog').showModal();
}
$('task-compact-cancel').onclick=()=>{if(!compactingTaskID)$('task-compact-dialog').close();};
$('task-compact-dialog').addEventListener('cancel',event=>{if(compactingTaskID)event.preventDefault();});
$('task-compact-form').onsubmit=async event=>{
 event.preventDefault();if(!taskCompacting||compactingTaskID)return;
 const id=taskCompacting.id;compactingTaskID=id;renderSchedules();
 $('task-compact-confirm').disabled=true;$('task-compact-cancel').disabled=true;$('task-compact-confirm').textContent='Compacting…';$('task-compact-error').hidden=true;
 try{await taskPost({action:'compact',id,request_id:uuid()});$('task-compact-dialog').close();await loadSchedules();}
 catch(error){$('task-compact-error').textContent=error.message;$('task-compact-error').hidden=false;}
 finally{compactingTaskID=null;$('task-compact-confirm').disabled=false;$('task-compact-cancel').disabled=false;$('task-compact-confirm').textContent='Compact Chat';renderSchedules();}
};
$('schedules-tab').onclick=()=>showView('schedules');
$('schedule-add').onclick=()=>openTaskEditor();


let taskChatID=null,taskChatData=null,taskChatTimer=null,taskChatSerial=0,taskChatFetch=0,taskChatLoading=false,taskChatSending=false,taskChatLimit=100,taskMessageSignature='',taskApprovalSignature='',taskChatMessages=new Map(),taskHasEarlier=null;
async function taskPost(body){
 const status=await (await fetch('/api/status',{cache:'no-store'})).json();
 const response=await fetch('/api/schedules',{method:'POST',headers:{'Content-Type':'application/json','X-Control-Token':status.csrf},body:JSON.stringify(body),signal:AbortSignal.timeout(body.action==='compact'?600000:body.action==='delete'?60000:15000)});
 const result=await response.json();if(!response.ok)throw Error(result.error);return result;
}
function taskChatError(error){$('task-chat-error').hidden=!error;$('task-chat-error').textContent=error?.message||String(error||'');}
function openTaskChat(id){
 taskChatID=id;taskChatData=null;taskChatSerial++;taskChatLimit=100;taskMessageSignature='';taskApprovalSignature='';taskChatMessages=new Map();taskHasEarlier=null;clearTimeout(scheduleTimer);clearTimeout(taskChatTimer);
  $('schedule-overview').hidden=true;$('task-conversation').hidden=false;$('task-chat-title').textContent='Opening conversation…';$('task-chat-messages').replaceChildren();$('task-chat-approvals').replaceChildren();
 $('task-chat-input').value=sessionStorage.getItem('task-draft-'+id)||'';taskChatError(null);$('task-chat-send').disabled=true;
 loadTaskChat();$('task-conversation').scrollIntoView({behavior:'smooth',block:'start'});
}
function closeTaskChat(){
 if(taskChatID)sessionStorage.setItem('task-draft-'+taskChatID,$('task-chat-input').value);
 taskChatID=null;taskChatSerial++;clearTimeout(taskChatTimer);$('task-conversation').hidden=true;$('schedule-overview').hidden=false;loadSchedules();
}
async function loadTaskChat(before){
 const id=taskChatID,serial=taskChatSerial,sequence=++taskChatFetch;if(!id)return;
 try{
  const response=await fetch('/api/schedules/conversation?id='+encodeURIComponent(id)+'&limit='+taskChatLimit+(before?'&before='+encodeURIComponent(before):''),{cache:'no-store',signal:AbortSignal.timeout(15000)});const data=await response.json();
  if(id!==taskChatID||serial!==taskChatSerial||sequence!==taskChatFetch)return;
  if(!response.ok)throw Error(data.error);if(before||taskHasEarlier===null)taskHasEarlier=data.messages.length>=taskChatLimit;for(const message of data.messages)taskChatMessages.set(message.info.id,message);data.messages=[...taskChatMessages.values()].sort((a,b)=>(a.info.time?.created||0)-(b.info.time?.created||0));taskChatData=data;renderTaskChat(data);taskChatError(null);
 }catch(error){if(id===taskChatID&&serial===taskChatSerial&&sequence===taskChatFetch)taskChatError(error);}
 finally{if(id===taskChatID&&serial===taskChatSerial&&sequence===taskChatFetch){clearTimeout(taskChatTimer);if(!$('schedules-panel').hidden)taskChatTimer=setTimeout(loadTaskChat,3000);}}
}
function renderTaskChat(data){
 const pending=JSON.parse(sessionStorage.getItem('task-pending-'+taskChatID)||'null');
 if(pending&&data.turns.some(t=>t.id===pending.request_id)){sessionStorage.removeItem('task-pending-'+taskChatID);if($('task-chat-input').value===pending.text){$('task-chat-input').value='';sessionStorage.removeItem('task-draft-'+taskChatID);}}

 const active=data.turns.find(r=>['queued','starting','dispatching','running','needs_approval','finishing'].includes(r.state));
  const busy=!!active||data.session_state!=='idle';
  $('task-chat-title').textContent=data.task.title;
 $('task-chat-send').disabled=busy||taskChatSending||!!data.task.deleting;$('task-chat-send').textContent=taskChatSending?'Sending…':'Send';$('task-chat-stop').hidden=!busy;
 $('task-chat-older').hidden=!taskHasEarlier;
 const view=$('task-chat-messages'),signature=JSON.stringify([data.messages,active?.id,active?.state,data.session_state]);
 if(signature!==taskMessageSignature){
  const atBottom=view.scrollHeight-view.scrollTop-view.clientHeight<80,oldTop=view.scrollTop;taskMessageSignature=signature;
  renderConversationMessages(view,data.messages,undefined,data.task?.prompt,busy);
   if(active?.state==='queued'){if(active.input)view.append(metricNode('p',active.input,'task-message task-user task-queued'));else{const bubble=metricNode('section',undefined,'task-message task-user task-queued'),trigger=metricNode('details',undefined,'task-tool-call');trigger.append(metricNode('summary','Prompt trigger'),metricNode('pre',active.task.prompt,'task-tool-output'));bubble.append(trigger);view.append(bubble);}}
  if(!data.messages.length&&!active)view.append(metricNode('p','Scheduled runs and your replies will appear here.','muted'));
  view.scrollTop=atBottom?view.scrollHeight:oldTop;
 }
 const approvalSignature=JSON.stringify([data.permissions,data.questions]);
 if(approvalSignature!==taskApprovalSignature){taskApprovalSignature=approvalSignature;renderTaskRequests(data);}
}
function renderAssistantText(text){
  // A model can write a native tool call as prose (an undeclared name such as
  // `read_file`); DSH keeps that text verbatim, so show the block as an
  // unparsed-call note instead of raw markup.
  const block=/<tool_call>[\s\S]*?(?:<\/tool_call>|$)/g,pieces=[];let last=0;
  for(const match of text.matchAll(block)){
    if(match.index>last)pieces.push(renderArtifactMarkdown(text.slice(last,match.index)));
    const name=(match[0].match(/<function=([^\s>]+)/)||[])[1]||'unknown';
    const box=metricNode('details',undefined,'task-tool-call');box.append(metricNode('summary','Unparsed tool call · '+name),metricNode('pre',match[0],'task-tool-output'));pieces.push(box);
    last=match.index+match[0].length;
  }
  if(!pieces.length)return renderArtifactMarkdown(text);
  if(last<text.length)pieces.push(renderArtifactMarkdown(text.slice(last)));
  const wrap=metricNode('div');wrap.append(...pieces);return wrap;
}
function renderConversationMessages(view,messages,userLabel='You / scheduled assignment',assignmentPrompt=null,busy=false){
  const opened=new Set([...view.querySelectorAll('details[open]')].map(n=>n.dataset.key));view.replaceChildren();
  // Only the last assistant message of a turn is that turn's answer; earlier
  // prose (and, while the latest turn is still working, that one too) stays
  // condensed in the activity pill. DSH ends a turn to await worker results,
  // so a completed stop-finish message alone never proves the final output;
  // answered older turns keep their output visible while a newer turn works.
  const turnAnswers=new Set();let lastAssistant=null;
  for(const message of messages){
   const role=message.info?.role;
   if(role==='user'){if(lastAssistant)turnAnswers.add(lastAssistant);lastAssistant=null;}
   else if(role==='assistant')lastAssistant=message;
  }
  if(lastAssistant)turnAnswers.add(lastAssistant);
  const currentTurnAnswer=busy?lastAssistant:null;
  let activityGroup=null,pendingTrigger=null;
  const triggerNode=trigger=>{const details=metricNode('details',undefined,'task-tool-call'),key='trigger:'+trigger.id;details.dataset.key=key;details.open=opened.has(key);details.append(metricNode('summary','Prompt trigger'),metricNode('pre',trigger.text,'task-tool-output'));return details;};
  const ensureActivityGroup=(bubble,key)=>{
   if(activityGroup)return activityGroup;
   const group=metricNode('details',undefined,'task-tools');group.dataset.key=key;group.open=opened.has(key);
   const summary=metricNode('summary'),body=metricNode('div',undefined,'task-tools-body');group.append(summary,body);bubble.append(group);
   activityGroup={group,summary,body,tools:0,thinking:0,updates:0,running:0,errors:0};return activityGroup;
  };
  // Scheduler prompts are working history, never a user-facing fallback bubble.
  const flushTrigger=(bubble=null)=>{
   if(!pendingTrigger)return;
   const trigger=pendingTrigger;pendingTrigger=null;
   if(!activityGroup){
    if(!bubble){bubble=metricNode('section',undefined,'task-message task-assistant');bubble.append(metricNode('div','Assistant','task-message-role'));view.append(bubble);}
    ensureActivityGroup(bubble,'activity:trigger:'+trigger.id);
    if(!activityGroup.summary.textContent)activityGroup.summary.textContent='Prompt trigger';
   }
   activityGroup.body.append(triggerNode(trigger));
  };
  for(const message of messages){
   const info=message.info||{};
   if(info.role==='user'){activityGroup=null;const parts=message.parts||[],userText=parts.filter(p=>p.type==='text').map(p=>p.text||'').join('\n');
    // Assignment prompts are dispatched once, then the task prompt itself may
    // change (a task may rewrite its own prompt mid-run), so an
    // exact match against the current prompt misses history and dumps the
    // whole brief as a plain message. Match on the first line instead, and
    // fold scheduler nudges in the same way: neither is user-authored text.
    const firstLine=s=>(s.trim().split('\n').find(l=>l.trim())||'').trim();
    const isAssignment=assignmentPrompt!=null&&(userText.trim()===assignmentPrompt.trim()||(firstLine(userText)&&firstLine(userText)===firstLine(assignmentPrompt)));
    const isNudge=userText.startsWith('Your previous reply was not the final report of this scheduled run:');
    if(parts.length&&parts.every(p=>p.type==='text')&&(isAssignment||isNudge)){flushTrigger();pendingTrigger={id:info.id,text:userText};continue;}
    flushTrigger();}
   const bubble=metricNode('section',undefined,'task-message '+(info.role==='user'?'task-user':'task-assistant'));
   bubble.append(metricNode('div',info.role==='user'?userLabel:'Assistant','task-message-role'));
   const finalResponse=info.role==='assistant'&&turnAnswers.has(message)&&message!==currentTurnAnswer&&info.finish==='stop'&&Boolean(info.time?.completed)&&!info.summary&&!info.error;
   if(info.role==='assistant'&&pendingTrigger){
    if(!activityGroup)ensureActivityGroup(bubble,'activity:'+info.id+':trigger');
    activityGroup.body.append(triggerNode(pendingTrigger));pendingTrigger=null;
    if(!activityGroup.summary.textContent)activityGroup.summary.textContent='Prompt trigger';
   }
   for(const [partIndex,part] of (message.parts||[]).entries()){
    if(part.type==='text'&&part.text&&(info.role==='user'||finalResponse)){activityGroup=null;bubble.append(renderAssistantText(part.text));}
    else if(part.type==='tool'||(['reasoning','text'].includes(part.type)&&part.text)){
     if(!activityGroup){ensureActivityGroup(bubble,'activity:'+info.id+':'+(part.id||partIndex));if(pendingTrigger){activityGroup.body.append(triggerNode(pendingTrigger));pendingTrigger=null;}}
     const d=metricNode('details',undefined,'task-tool-call');d.dataset.key=part.id||(part.type+':'+info.id+':'+partIndex);d.open=opened.has(d.dataset.key);
      if(part.type==='text'){activityGroup.updates++;d.append(metricNode('summary','Update'),renderAssistantText(part.text));}
     else if(part.type==='reasoning'){activityGroup.thinking++;d.append(metricNode('summary','Thinking'),metricNode('pre',part.text,'task-tool-output'));}
     else{activityGroup.tools++;if(['pending','running'].includes(part.state?.status))activityGroup.running++;if(part.state?.status==='error')activityGroup.errors++;d.append(metricNode('summary',(part.tool||'Tool')+' · '+(part.state?.status||'working')),metricNode('pre',JSON.stringify(part.state?.input||{},null,2),'task-tool-output'));if(part.state?.output||part.state?.error)d.append(metricNode('pre',String(part.state.output||part.state.error),'task-tool-output'));}
     activityGroup.body.append(d);
     activityGroup.summary.textContent=[activityGroup.thinking?'Thinking':'',activityGroup.updates?activityGroup.updates+' update'+(activityGroup.updates===1?'':'s'):'',activityGroup.tools?activityGroup.tools+' tool call'+(activityGroup.tools===1?'':'s'):'',activityGroup.running?activityGroup.running+' running':'',activityGroup.errors?activityGroup.errors+' failed':''].filter(Boolean).join(' · ');
     activityGroup.group.classList.toggle('has-running',activityGroup.running>0);activityGroup.group.classList.toggle('has-error',activityGroup.errors>0);
    }
    else if(part.type==='compaction'){activityGroup=null;bubble.append(metricNode('p','Conversation compacted by OpenCode.','small muted'));}
    else if(part.type==='file'){activityGroup=null;bubble.append(metricNode('p','Attachment: '+(part.filename||part.mime||'file'),'small muted'));}
   }
   if(info.error){activityGroup=null;bubble.append(metricNode('p',JSON.stringify(info.error),'notice error'));}
   if(pendingTrigger)flushTrigger(info.role==='assistant'?bubble:null);
   if(bubble.children.length>1)view.append(bubble);
  }
  flushTrigger();
 }
function taskRequestButton(text,body,context){const button=metricNode('button',text,'schedule-button');button.type='button';button.onclick=async()=>{const controls=[...button.closest('.task-request').querySelectorAll('button')];for(const control of controls)control.disabled=true;try{await context.post(body);await context.refresh();}catch(error){context.error(error);}finally{for(const control of controls)control.disabled=false;}};return button;}
function renderTaskRequests(data,context={box:$('task-chat-approvals'),post:body=>taskPost({id:taskChatID,...body}),refresh:loadTaskChat,error:taskChatError}){
 const box=context.box;box.replaceChildren();
 for(const p of data.permissions){const card=metricNode('section',undefined,'task-request');card.append(metricNode('h3',(p.metadata?.originalPermission||p.permission)==='external_directory'?'Folder access needed':p.permission==='worker_approval'?'Subagent approval':'Approval needed: '+p.permission));
 for(const pattern of p.patterns||[]){const prefix='Worker '+p.metadata?.worker+' | '+p.metadata?.originalPermission+' | ';card.append(metricNode('p',pattern.startsWith(prefix)?pattern.slice(prefix.length):pattern,'schedule-message'));}
 if(p.metadata&&Object.keys(p.metadata).length){const details=metricNode('details');details.append(metricNode('summary','Request details'),metricNode('pre',JSON.stringify(p.metadata,null,2),'task-tool-output'));card.append(details);} 
 const actions=metricNode('div',undefined,'schedule-actions');actions.append(taskRequestButton('Allow once',{action:'permission',permission_id:p.id,response:'once'},context),taskRequestButton('Deny',{action:'permission',permission_id:p.id,response:'reject'},context));card.append(actions);box.append(card);}
 for(const q of data.questions){
  const form=metricNode('form',undefined,'task-request'),fields=[];
  for(const question of q.questions){const group=metricNode('fieldset');group.append(metricNode('legend',question.question));const choices=[];
   for(const option of question.options||[]){const label=metricNode('label',undefined,'task-choice'),input=metricNode('input');input.type=question.multiple?'checkbox':'radio';input.name=q.id+'-'+fields.length;input.value=option.label;label.append(input,document.createTextNode(option.label+(option.description?' — '+option.description:'')));group.append(label);choices.push(input);}
   const custom=metricNode('input');custom.className='file-input';custom.placeholder='Type an answer';custom.setAttribute('aria-label',question.question+' — custom answer');group.append(custom);fields.push({choices,custom});form.append(group);
  }
  const button=metricNode('button','Send answer','schedule-button');button.type='submit';form.append(button);
  form.onsubmit=async event=>{event.preventDefault();button.disabled=true;try{const answers=fields.map(f=>f.custom.value.trim()?[f.custom.value.trim()]:f.choices.filter(c=>c.checked).map(c=>c.value));await context.post({action:'question',question_id:q.id,answers});await context.refresh();}catch(error){context.error(error);}finally{button.disabled=false;}};box.append(form);
 }
}
$('task-chat-back').onclick=closeTaskChat;
$('task-chat-older').onclick=()=>{const first=taskChatData?.messages[0]?.info?.id;if(first)loadTaskChat(first);};
$('task-chat-input').addEventListener('input',()=>{if(taskChatID)sessionStorage.setItem('task-draft-'+taskChatID,$('task-chat-input').value);});
$('task-chat-form').onsubmit=async event=>{
 event.preventDefault();const id=taskChatID,text=$('task-chat-input').value;if(!id||!text.trim()||taskChatSending||$('task-chat-send').disabled)return;
 if(text.trim().toLowerCase()==='/compact'){
  taskChatSending=true;$('task-chat-send').disabled=true;taskChatError(null);sessionStorage.removeItem('task-pending-'+id);
  try{await taskPost({action:'compact',id,request_id:uuid()});sessionStorage.removeItem('task-draft-'+id);if(id===taskChatID){$('task-chat-input').value='';await loadTaskChat();}}
  catch(error){if(id===taskChatID)taskChatError(error);}
  finally{taskChatSending=false;if(id===taskChatID&&taskChatData)renderTaskChat(taskChatData);}
  return;
 }
 const saved=JSON.parse(sessionStorage.getItem('task-pending-'+id)||'null'),request_id=saved?.text===text?saved.request_id:uuid();
 sessionStorage.setItem('task-pending-'+id,JSON.stringify({text,request_id}));taskChatSending=true;$('task-chat-send').disabled=true;taskChatError(null);
 try{await taskPost({action:'reply',id,text,request_id});sessionStorage.removeItem('task-pending-'+id);sessionStorage.removeItem('task-draft-'+id);if(id===taskChatID){$('task-chat-input').value='';await loadTaskChat();}}
 catch(error){if(id===taskChatID)taskChatError(error);}
 finally{taskChatSending=false;if(id===taskChatID&&taskChatData)renderTaskChat(taskChatData);}
};
$('task-chat-stop').onclick=async()=>{try{await taskPost({action:'stop_run',id:taskChatID});await loadTaskChat();}catch(error){taskChatError(error);}};
if(sessionStorage.getItem('desktop-view')==='schedules')loadSchedules();

// Task definitions live only in the scheduler database. Forms never write JSON files.
let taskEditing=null,taskEditorKey=null,taskEditorBusy=false,taskDeleting=null,taskDeleteBusy=false;
function localTaskDate(value){const date=new Date(value);return new Date(date-date.getTimezoneOffset()*60000).toISOString().slice(0,16);}
function taskScheduleFields(){
 const kind=$('task-frequency').value;
 $('task-once-fields').hidden=kind!=='once';$('task-clock-fields').hidden=!['daily','weekdays','weekends','weekly'].includes(kind);
 $('task-weekly-fields').hidden=kind!=='weekly';$('task-interval-fields').hidden=kind!=='interval';
 $('task-once').required=kind==='once';$('task-time').required=['daily','weekdays','weekends','weekly'].includes(kind);$('task-timezone').required=$('task-time').required;$('task-minutes').required=kind==='interval';
 // Inactive fields must not participate in native form validation.
 for(const [id,enabled] of [['task-once',kind==='once'],['task-time',['daily','weekdays','weekends','weekly'].includes(kind)],['task-timezone',['daily','weekdays','weekends','weekly'].includes(kind)],['task-minutes',kind==='interval']])$(id).disabled=!enabled;
}
function openTaskEditor(task=null){
 const pending=JSON.parse(sessionStorage.getItem('task-pending-save')||'null');
 if(!task&&pending?.action==='create')task=scheduleData?.tasks.find(t=>t.id===pending.request_id)||null;
 taskEditing=task;taskEditorKey=task?uuid():(pending?.action==='create'?pending.request_id:uuid());
 const data=task||((pending?.action==='create')?pending:{}),schedule=data.schedule||{type:'daily',time:'09:00',timezone:scheduleData?.timezone||SETTINGS.timeZone};
 $('task-editor-title').textContent=task?'Edit task':'Add task';$('task-editor-save').textContent=task?'Save changes':'Create task';
 $('task-title').value=data.title||'';$('task-prompt').value=data.prompt||'';$('task-directory').value=data.directory||scheduleData?.default_directory||'';
 $('task-directory').readOnly=!!task?.session_id;$('task-directory-note').textContent=task?.session_id?'This chat is tied to this folder. Create a new task to use another folder.':'Existing folders only.';
   $('task-runner').value=data.runner==='dsh'?'dsh':'opencode';
  $('task-model').value=data.model||'muse';
  if($('task-runner').value==='opencode'&&$('task-model').value==='dsv411214')$('task-model').value='muse';syncTaskModelFields();
  $('task-frequency').value=taskDayMode(schedule);
 $('task-once').value=localTaskDate(schedule.at||Date.now()+3600000);$('task-time').value=schedule.time||'09:00';$('task-timezone').value=schedule.timezone||scheduleData?.timezone||SETTINGS.timeZone;$('task-minutes').value=schedule.minutes||60;
 for(const day of document.querySelectorAll('[name="task-day"]'))day.checked=(schedule.days||taskDayPresets.daily).includes(Number(day.value));
 $('task-enabled').checked=data.enabled!==false;$('task-once-zone').textContent='Time zone on this device: '+Intl.DateTimeFormat().resolvedOptions().timeZone;
 $('task-editor-error').hidden=true;taskScheduleFields();$('task-editor').showModal();
}
function closeTaskEditor(){if(!taskEditorBusy){$('task-editor').close();taskEditing=null;}}
function taskFormPayload(){
 const type=$('task-frequency').value;let schedule;
 if(type==='once'){
  const value=$('task-once').value,date=new Date(value);
  if(!value||!Number.isFinite(date.getTime())||localTaskDate(date)!==value)throw Error('Choose a valid local date and time.');
  // Preserve the exact saved timestamp when only the task text was edited.
  schedule=taskEditing?.schedule.type==='once'&&localTaskDate(taskEditing.schedule.at)===value?{...taskEditing.schedule}:{type,at:date.toISOString()};
 }else if(type==='interval'){
  const minutes=Number($('task-minutes').value);if(!Number.isInteger(minutes)||minutes<5||minutes>525600)throw Error('Choose an interval from 5 to 525,600 minutes.');schedule={type,minutes};
 }else{
  const days=taskDayPresets[type]||[...document.querySelectorAll('[name="task-day"]')].filter(n=>n.checked).map(n=>Number(n.value));
  if(!days.length)throw Error('Choose at least one day of the week.');
  schedule={type:days.length===7?'daily':'weekly',time:$('task-time').value,timezone:$('task-timezone').value.trim()};
  if(schedule.type==='weekly')schedule.days=[...days];
 }
 const body={action:taskEditing?'update':'create',request_id:taskEditorKey,title:$('task-title').value.trim(),prompt:$('task-prompt').value,directory:$('task-directory').value.trim(),model:$('task-model').value,schedule,enabled:$('task-enabled').checked,runner:$('task-runner').value||'opencode'};
 if(taskEditing){body.id=taskEditing.id;body.expected_revision=taskEditing.revision||0;}
 return body;
}
function setTaskEditorBusy(busy){taskEditorBusy=busy;for(const id of ['task-editor-save','task-editor-close','task-editor-cancel'])$(id).disabled=busy;$('task-editor-save').textContent=busy?'Saving…':taskEditing?'Save changes':'Create task';}
$('task-editor-form').onsubmit=async event=>{
 event.preventDefault();if(taskEditorBusy)return;
 try{
  const body=taskFormPayload();sessionStorage.setItem('task-pending-save',JSON.stringify(body));setTaskEditorBusy(true);$('task-editor-error').hidden=true;
  await taskPost(body);sessionStorage.removeItem('task-pending-save');$('task-editor').close();await loadSchedules();
 }catch(error){$('task-editor-error').textContent=error.message||'Could not confirm the save. Your entries are preserved; retry to check it.';$('task-editor-error').hidden=false;$('task-editor-error').scrollIntoView({block:'nearest'});}
 finally{setTaskEditorBusy(false);}
};
$('task-frequency').onchange=()=>{const preset=taskDayPresets[$('task-frequency').value];if(preset)for(const day of document.querySelectorAll('[name="task-day"]'))day.checked=preset.includes(Number(day.value));taskScheduleFields();};$('task-editor-close').onclick=closeTaskEditor;$('task-editor-cancel').onclick=closeTaskEditor;
$('task-editor').addEventListener('cancel',event=>{if(taskEditorBusy)event.preventDefault();});
function openTaskDelete(task){taskDeleting=task;$('task-delete-name').textContent=task.title;$('task-delete-error').hidden=true;$('task-delete-dialog').showModal();}
$('task-delete-cancel').onclick=()=>{if(!taskDeleteBusy)$('task-delete-dialog').close();};
$('task-delete-dialog').addEventListener('cancel',event=>{if(taskDeleteBusy)event.preventDefault();});
$('task-delete-form').onsubmit=async event=>{
 event.preventDefault();if(!taskDeleting||taskDeleteBusy)return;taskDeleteBusy=true;$('task-delete-confirm').disabled=$('task-delete-cancel').disabled=true;$('task-delete-confirm').textContent='Deleting…';$('task-delete-error').hidden=true;
 try{
  await taskPost({action:'delete',id:taskDeleting.id,expected_revision:taskDeleting.revision||0,confirmation:'delete-task-and-chat'});
  for(const prefix of ['task-draft-','task-pending-'])sessionStorage.removeItem(prefix+taskDeleting.id);
  const pending=JSON.parse(sessionStorage.getItem('task-pending-save')||'null');if(pending&&(pending.id===taskDeleting.id||pending.request_id===taskDeleting.id))sessionStorage.removeItem('task-pending-save');
  $('task-delete-dialog').close();await loadSchedules();
 }catch(error){$('task-delete-error').textContent=error.message;$('task-delete-error').hidden=false;await loadSchedules();}
 finally{taskDeleteBusy=false;$('task-delete-confirm').disabled=$('task-delete-cancel').disabled=false;$('task-delete-confirm').textContent='Delete task';}
};
document.addEventListener('click',event=>{for(const menu of document.querySelectorAll('.task-menu[open]'))if(!menu.contains(event.target))menu.open=false;});
$('task-runner').addEventListener('change',()=>syncTaskModelFields());
