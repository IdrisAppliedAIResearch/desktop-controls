const $ = id => document.getElementById(id);
let state=null, online=false, submitting=false, polling=false, pollAgain=false, pollTimer, pending=JSON.parse(sessionStorage.getItem('desktop-pending')||'null');
const selected=()=>document.querySelector('input[name=model]:checked').value;
const names={'qwen4-35b-a3b':'Qwen4 35B','qwen3.8-27b':'Qwen 27B','deepseek-v4.1-flash-1214':'DeepSeek 1214','muse-glimmer':'Muse Glimmer','mistral-5-nano':'Mistral 5 Nano'};
const ids={qwen4:'qwen4-35b-a3b',deepseek:'deepseek-v4.1-flash-1214',muse:'muse-glimmer',mistral:'mistral-5-nano'};
const gpuBusy=10,cpuBusy=60;
const hardwareBusy=(device=state)=>(device?.gpu?.utilization??0)>=gpuBusy||(device?.cpu_percent??0)>=cpuBusy;
const harnessBusy=()=>{const h=state?.metrics?.harness;return Boolean(h&&(h.state==='working'||h.state==='stalled'));};
function note(text,error=false,progress=false){$('notice').hidden=!text;$('notice-text').textContent=text;$('notice').classList.toggle('error',error);$('progress').hidden=!progress;}
function savePending(value){pending=value;if(value)sessionStorage.setItem('desktop-pending',JSON.stringify(value));else sessionStorage.removeItem('desktop-pending');}
function uuid(){const b=crypto.getRandomValues(new Uint8Array(16));b[6]=(b[6]&15)|64;b[8]=(b[8]&63)|128;return [...b].map((n,i)=>([4,6,8,10].includes(i)?'-':'')+n.toString(16).padStart(2,'0')).join('');}
function render(){
  const running=state?.running?.[0], gate=state?.gate;
  const busy=Boolean(gate&&(gate.phase!=='idle'||gate.active_requests||gate.queued_requests));
  const working=Boolean(state?.schedule_active)||submitting||state?.job?.state==='running'||Boolean(pending);
  // 2026-12-17: the DeepSeek tile is a normal llama-swap model again (IQ2_XS on
  // strata-dsv41 0.1.59) -- the Magnitude ready-state special cases are gone.
  const selReady=Boolean(running&&running.model===ids[selected()]&&running.state==='ready');
  $('loaded-name').textContent=!online?'Desktop unavailable':running?(names[running.model]||running.model):state?.router?'Model service is on':'No model loaded';
  $('model-state').textContent=!online?'Offline':running?.state==='ready'?'Ready':running?.state||'Stopped';
  $('model-detail').textContent=!online?'Keep Tailscale connected. This page will reconnect automatically.':gate?.phase==='workers'?`${gate.worker_sessions} worker sessions running. Your main model returns when they finish.`:gate?.phase==='restoring'?`Bringing ${names[ids[selected()]]||ids[selected()]||'the selected model'} back for your main chat.`:busy?'A chat is running. Model controls unlock when it finishes.':state?.service_warning||'';
  $('model-detail').hidden=!$('model-detail').textContent;
  $('start').textContent=selReady?'Model ready':running?'Switch model':'Start model';
  $('start').disabled=!online||working||busy||selReady;
  $('stop').disabled=!online;
  // Priority actions are absolute: they stay clickable and force through whatever is running.
  $('reboot').disabled=!online;
  $('shutdown').disabled=!online;
  $('opencode-state').textContent=!online?'Offline':state?.chat?'Running':'Stopped';
  $('opencode-start').textContent=state?.chat?'Open OpenCode ↗':'Start OpenCode';
  $('opencode-start').disabled=!online||(!state?.chat&&(working||!state?.chat_controls));
  $('opencode-stop').disabled=!online;
  $('dsh-state').textContent=!online?'Offline':state?.dsh?'Running':'Stopped';
  $('dsh-start').textContent=state?.dsh?'Open DSH ↗':'Start DSH';
  $('dsh-start').disabled=!online||(!state?.dsh&&working);
  $('dsh-stop').disabled=!online;
  $('work').textContent=hardwareBusy()||harnessBusy()?'Working':'Idle';
  for(const kind of ['vram','ram']){const m=state?.[kind];$(kind).textContent=m?`${m.used_gb.toFixed(1)} / ${m.total_gb.toFixed(1)} GB`:'—';$(kind+'-meter').value=m?m.used_gb/m.total_gb*100:0;}
  renderLaptop();renderDevice();
  $('updated').textContent=online?'Updates automatically every 5 seconds':'Waiting for desktop';
  if(typeof renderMetrics==='function')renderMetrics();
}
async function poll(){
  // The laptop is read only while a page that shows it is in view.
  const looking=!document.hidden&&(!$('controls-panel').hidden&&device==='laptop'||!$('metrics-panel').hidden);
  polling=true;
  try{
    const response=await fetch('/api/status'+(looking?'?laptop=1':''),{cache:'no-store',signal:AbortSignal.timeout(4500)});if(!response.ok)throw Error('Disconnected');
    state=await response.json();online=true;
    let job=state.job;
    if(pending&&!submitting&&job?.id!==pending.id){
      const lookup=await fetch('/api/jobs/'+pending.id,{cache:'no-store',signal:AbortSignal.timeout(4500)});
      if(lookup.ok)job=await lookup.json();
      else if(lookup.status===404){savePending(null);note('The action was not received. You can try again.',true);}
    }
    if((pending?.action==='reboot'||pending?.action==='shutdown')&&state.boot_id!==pending.boot){savePending(null);note('Desktop controls are back online.');}
    else if(pending&&job?.id===pending.id){
      if(job.state==='error'||job.state==='interrupted'){savePending(null);note(job.message,true);}
      else if(job.state==='done'&&pending.action!=='reboot'){
        const openChat=pending.action==='chat';savePending(null);note(job.message);
        if(openChat)location.href=SETTINGS.desktop+':8443';
      }else note(pending.action==='reboot'?'Restart requested. Waiting for desktop to return…':workingText(job.action),false,true);
    }else if(!pending&&state.schedule_active)note('A scheduled task is using the model. See Tasks for its progress.',false,true);
    else if(!pending&&job?.state==='running')note(workingText(job.action),false,true);
    else if(!pending&&$('notice-text').textContent.startsWith('A scheduled task'))note('Scheduled task finished. See Tasks for the result.');
    await followLaptopJob();
  }catch{online=false;}
  render();polling=false;pollTimer=setTimeout(poll,pollAgain?0:looking&&online&&state.laptop?.state==='connecting'?1500:5000);pollAgain=false;
}
function pollNow(){if(polling){pollAgain=true;return;}clearTimeout(pollTimer);poll();}
function workingText(action){return {start:'Loading model. Cold starts can take a few minutes.',stop:'Stopping models and freeing memory…',chat:'Opening OpenCode…',chat_start:'Starting OpenCode…',chat_stop:'Stopping OpenCode…',dsh_start:'Starting DSH…',dsh_stop:'Stopping DSH…',reboot:'Restarting desktop…',shutdown:'Shutting down desktop…'}[action]||'Working…';}
async function act(action,confirmation){
  const id=uuid();submitting=true;render();note(workingText(action),false,true);
  savePending({id,action,boot:state.boot_id});
  try{
    const response=await fetch('/api/action',{method:'POST',headers:{'Content-Type':'application/json','X-Control-Token':state.csrf},body:JSON.stringify({action,model:selected(),request_id:id,confirmation})});
    const reply=await response.json();if(!response.ok){savePending(null);throw Error(reply.error);}
    state.job=reply;
    if(action==='chat_stop'&&state){state.chat=false;state.chat_route=false;}
    if(action==='dsh_stop'&&state){state.dsh=false;}
  }catch(error){note(pending?'Connection interrupted. Checking whether the action was accepted.':error.message,true);}
  finally{submitting=false;render();}
}
$('start').onclick=()=>act('start');
$('opencode-start').onclick=()=>{
  if(state?.chat&&state?.chat_route===true){location.href=SETTINGS.desktop+':8443';return;}
  act(state?.chat?'chat':'chat_start');
};
let confirmedAction=null;
const CONFIRMATIONS={stop:{title:'Stop the model service?',detail:'This force-stops the model and frees its GPU memory, even if a chat, worker, or scheduled task is running. Any other process holding ports 8000 or 8001 is stopped too.',confirm:'Stop model',token:'STOP MODELS'},chat_stop:{title:'Stop OpenCode?',detail:'This force-stops OpenCode and disables its phone link, even if a chat or approval is active. Saved sessions stay on disk.',confirm:'Stop OpenCode',token:'STOP OPENCODE'},dsh_stop:{title:'Stop DSH?',detail:'This force-stops the DSH web server, even if a DSH session is mid-turn. Saved sessions stay on disk and can be reopened later. Model engines and the model service are not touched.',confirm:'Stop DSH',token:'STOP DSH'},reboot:{title:'Restart desktop?',detail:'This restarts Windows and force-stops any running chats, workers, or scheduled tasks. This page reconnects after Windows sign-in.',confirm:'Restart desktop',token:'RESTART DESKTOP'},shutdown:{title:'Shut down desktop?',detail:'This shuts down Windows and force-stops any running chats, workers, or scheduled tasks. Unsaved work may be lost.',confirm:'Shut down desktop',token:'SHUT DOWN DESKTOP'}};
function confirmAction(action){confirmedAction=action;const spec=CONFIRMATIONS[action];$('confirm-title').textContent=spec.title;$('confirm-detail').textContent=spec.detail;$('confirm-yes').textContent=spec.confirm;$('confirm').returnValue='';$('confirm').showModal();}
$('stop').onclick=()=>confirmAction('stop');
$('opencode-stop').onclick=()=>confirmAction('chat_stop');
$('dsh-start').onclick=()=>{
  // dsh web binds loopback-only, so the tailnet IP is dead from a phone; the
  // token-free proxy URL (same pattern as the OpenCode 8443 link) is the live route.
  if(state?.dsh){location.href=SETTINGS.desktop+':8445/';return;}
  act('dsh_start');
};
$('dsh-stop').onclick=()=>confirmAction('dsh_stop');
$('reboot').onclick=()=>confirmAction('reboot');
$('shutdown').onclick=()=>confirmAction('shutdown');
// Forget the action on every close, and the last answer on every opening: both devices share this dialog.
$('confirm').addEventListener('close',()=>{const a=confirmedAction;confirmedAction=null;if($('confirm').returnValue==='yes'&&a)act(a,CONFIRMATIONS[a]?.token);});
// The header chooses whose controls this page shows. It is a menu only here: on the other tabs the
// header is the page's plain title.
let device=localStorage.getItem('controls-device')==='laptop'?'laptop':'desktop';
const deviceMenu=$('device-menu'),deviceSwitch=$('device-switch');
const PILL={online:'Connected',connecting:'Connecting',asleep:'Asleep',off:'Off'};
function renderDevice(){
  const controls=!$('controls-panel').hidden,laptop=controls&&device==='laptop';
  deviceSwitch.disabled=!controls;if(!controls)showDeviceMenu(false);
  $('device-name').textContent=laptop?'Laptop':'Desktop';$('device-icon-laptop').hidden=!laptop;$('device-icon-desktop').hidden=laptop;
  $('controls-desktop').hidden=device==='laptop';$('controls-laptop').hidden=device!=='laptop';
  for(const item of deviceMenu.children)item.setAttribute('aria-checked',String(item.dataset.device===device));
  const reached=online&&(!laptop||state?.laptop?.state==='online');
  $('connection').textContent=!online?'Offline':laptop?PILL[state?.laptop?.state]||'Offline':'Connected';$('connection').classList.toggle('online',reached);
}
function showDeviceMenu(open){deviceMenu.hidden=!open;deviceSwitch.setAttribute('aria-expanded',String(open));}
function chooseDevice(name){device=name;localStorage.setItem('controls-device',name);showDeviceMenu(false);render();pollNow();}
deviceSwitch.onclick=()=>{showDeviceMenu(deviceMenu.hidden);if(!deviceMenu.hidden)deviceMenu.querySelector('[aria-checked=true]').focus();};
deviceMenu.onclick=event=>{const item=event.target.closest('button');if(item){chooseDevice(item.dataset.device);deviceSwitch.focus();}};
$('device').onkeydown=event=>{
  if(event.key==='Escape'&&!deviceMenu.hidden){showDeviceMenu(false);deviceSwitch.focus();return;}
  const items=[...deviceMenu.children],step={ArrowDown:1,ArrowUp:-1}[event.key];if(!step)return;
  event.preventDefault();if(deviceMenu.hidden){showDeviceMenu(true);deviceMenu.querySelector('[aria-checked=true]').focus();return;}
  items[(items.indexOf(document.activeElement)+step+items.length)%items.length].focus();
};
// A tap or a Tab key anywhere else closes it.
document.addEventListener('pointerdown',event=>{if(!$('device').contains(event.target))showDeviceMenu(false);});
$('device').addEventListener('focusout',event=>{if(event.relatedTarget&&!$('device').contains(event.relatedTarget))showDeviceMenu(false);});

// Laptop: the desktop's buttons once more, with their own jobs and their own notice, so
// that one device never waits for the other.
let laptopPending=JSON.parse(sessionStorage.getItem('laptop-pending')||'null'),laptopSubmitting=false;
const laptopModels={qwen4:'qwen4-35b-a3b',muse:'muse-glimmer'};
const LAPTOP=SETTINGS.laptop,CHAT=SETTINGS.desktop+':8446/group/';
const LAPTOP_SERVICES=[['opencode','chat','chat_stop','Start OpenCode','Open OpenCode ↗'],['dsh','dsh','dsh_stop','Start DSH','Open DSH ↗'],['agent','agent','agent_stop','Start chat agent','Open chat ↗']];
function laptopNote(text,error=false,progress=false){$('laptop-notice').hidden=!text;$('laptop-notice-text').textContent=text;$('laptop-notice').classList.toggle('error',error);$('laptop-progress').hidden=!progress;}
function saveLaptopPending(value){laptopPending=value;if(value)sessionStorage.setItem('laptop-pending',JSON.stringify(value));else sessionStorage.removeItem('laptop-pending');}
function renderLaptop(){
  const laptop=online?state?.laptop:null,on=laptop?.state==='online',checking=laptop?.state==='connecting';
  const running=on?laptop.running:null,busy=on&&laptop.busy;
  const working=laptopSubmitting||Boolean(laptopPending)||laptop?.job?.state==='running'||laptop?.power?.state==='running';
  const away=checking?'Checking…':{asleep:'Asleep',off:'Off'}[laptop?.state]||'Offline';
  const ready=running?.state==='ready'&&running.model===document.querySelector('input[name=laptop-model]:checked').value;
  $('laptop-loaded-name').textContent=running?names[laptopModels[running.model]]:on?'No model loaded':checking?'Connecting to laptop':{asleep:'Laptop is asleep',off:'Laptop is off'}[laptop?.state]||'Laptop unavailable';
  $('laptop-model-state').textContent=!on?away:running?.state==='ready'?'Ready':running?.state||'Stopped';
  $('laptop-model-detail').textContent=busy?'The laptop is working. Model controls unlock when it finishes.':laptop?.problem||'';
  $('laptop-model-detail').hidden=!$('laptop-model-detail').textContent;
  $('laptop-start').textContent=ready?'Model ready':running?'Switch model':'Start model';
  $('laptop-start').disabled=!on||working||busy||ready;
  $('laptop-stop').disabled=!on;
  for(const [name,flag,stop,start,open] of LAPTOP_SERVICES){
    const up=on&&laptop[flag]&&laptopPending?.action!==stop;
    $(`laptop-${name}-state`).textContent=!on?away:up?'Running':'Stopped';
    $(`laptop-${name}-start`).textContent=up?open:start;
    $(`laptop-${name}-start`).disabled=!on||(!up&&working);
    $(`laptop-${name}-stop`).disabled=!on;
  }
  $('laptop-work').textContent=on?(busy||hardwareBusy(laptop)?'Working':'Idle'):!checking&&laptop?.vram?'Last seen '+new Date(laptop.sampled_at*1000).toLocaleTimeString([],{hour:'numeric',minute:'2-digit'}):away;
  for(const kind of ['vram','ram']){const m=laptop?.[kind];$('laptop-'+kind).textContent=m?`${m.used_gb.toFixed(1)} / ${m.total_gb.toFixed(1)} GB`:'—';$(`laptop-${kind}-meter`).value=m?m.used_gb/m.total_gb*100:0;}
  renderPower(laptop,on,checking,away);
}
// Three rows that never move: what they offer depends on whether the laptop answers. The one that
// was tapped shows how it is going, and why it went wrong.
// label, symbol, label while it happens
const POWER={shutdown:['Shut down laptop','⏻','Shutting down laptop…'],restart:['Restart laptop','↻','Restarting laptop…'],sleep:['Sleep laptop','☾','Putting laptop to sleep…'],turn_on:['Turn on laptop','⏻','Turning on laptop…'],wake:['Wake laptop','☼','Waking laptop…']};
let laptopWasOn=localStorage.getItem('laptop-was-on')!=='false',powerPending=null;
function powerRows(){return laptopWasOn?['shutdown','restart','sleep']:['turn_on','restart','wake'];}
function renderPower(laptop,on,checking,away){
  // What the page could not send is said for a minute, unless the laptop has something newer to say.
  if(powerPending?.state==='error'&&(laptop?.power||Date.now()-powerPending.at>6e4))powerPending=null;
  const job=powerPending||laptop?.power,busy=job?.state==='running';
  if(busy)laptopWasOn=job.was_on;else if(laptop&&!checking){laptopWasOn=on;localStorage.setItem('laptop-was-on',String(on));}
  $('laptop-power-state').textContent=on?'On':away;
  powerRows().forEach((action,i)=>{
    const button=$('laptop-power-'+i),[label,icon]=button.children,mine=job?.action===action;
    label.children[0].textContent=POWER[action][mine&&busy?2:0];label.children[1].textContent=mine?job.message:'';
    icon.textContent=mine&&busy?'':POWER[action][1];
    button.classList.toggle('danger',!['turn_on','wake'].includes(action));button.classList.toggle('working',Boolean(mine&&busy));button.disabled=!laptop||checking||busy;
  });
}
function laptopWorkingText(action){return {start:'Loading the laptop model. Cold starts can take a few minutes.',stop:'Stopping the laptop model and freeing memory…',chat_start:'Starting OpenCode on the laptop…',chat_stop:'Stopping OpenCode on the laptop…',dsh_start:'Starting DSH on the laptop…',dsh_stop:'Stopping DSH on the laptop…',agent_start:'Starting the chat agent…',agent_stop:'Stopping the chat agent…'}[action]||'Working…';}
async function followLaptopJob(){
  let job=state.laptop?.job;
  // Also follows an action that was started from another phone or tab.
  if(!laptopPending&&job?.state==='running')saveLaptopPending({id:job.id,action:job.action});
  if(!laptopPending||laptopSubmitting)return;
  if(job?.id!==laptopPending.id){
    const lookup=await fetch('/api/jobs/'+laptopPending.id,{cache:'no-store',signal:AbortSignal.timeout(4500)});
    if(lookup.status===404){saveLaptopPending(null);laptopNote('The laptop action was not received. You can try again.',true);return;}
    if(!lookup.ok)return;
    job=await lookup.json();
  }
  if(job.state==='running'){laptopNote(laptopWorkingText(job.action),false,true);return;}
  saveLaptopPending(null);
  const chat=job.state==='done'&&['dsh_start','chat_start'].includes(job.action)&&state.laptop.state==='online'&&!state.laptop.running;
  laptopNote(job.message+(chat?' Start a model on the laptop before you chat.':''),job.state!=='done');
}
async function askLaptop(action,id,confirmation){
  const model=document.querySelector('input[name=laptop-model]:checked').value;
  const response=await fetch('/api/laptop-action',{method:'POST',headers:{'Content-Type':'application/json','X-Control-Token':state.csrf},body:JSON.stringify({action,model,request_id:id,confirmation})});
  const reply=await response.json();if(!response.ok)throw Object.assign(Error(reply.error),{refused:true});
  return reply;
}
async function laptopService(action,confirmation){
  const id=uuid();laptopSubmitting=true;saveLaptopPending({id,action});render();laptopNote(laptopWorkingText(action),false,true);
  try{await askLaptop(action,id,confirmation);}
  catch(error){if(error.refused)saveLaptopPending(null);laptopNote(error.refused?error.message:'Connection interrupted. Checking whether the action was accepted.',true);}
  finally{laptopSubmitting=false;render();}
}
async function laptopPower(action,confirmation){
  powerPending={action,state:'running',was_on:laptopWasOn,message:''};render();
  try{state.laptop.power=await askLaptop(action,uuid(),confirmation);powerPending=null;}
  catch(error){powerPending={action,at:Date.now(),state:'error',message:error.refused?error.message:'Connection interrupted. Check whether it happened.'};}
  render();pollNow();
}
$('laptop-start').onclick=()=>laptopService('start');
$('laptop-opencode-start').onclick=()=>{if(state?.laptop?.chat){location.href=LAPTOP+':8443';return;}laptopService('chat_start');};
$('laptop-dsh-start').onclick=()=>{if(state?.laptop?.dsh){location.href=LAPTOP+':8445/';return;}laptopService('dsh_start');};
$('laptop-agent-start').onclick=()=>{
  if(!state?.laptop?.agent){laptopService('agent_start');return;}
  // The chat page itself is part of the desktop's DSH.
  if(state.dsh)location.href=CHAT;else laptopNote('The chat opens with the DSH of the desktop, which is stopped. Start that first.',true);
};
let laptopConfirmedAction=null;
const LAPTOP_CONFIRMATIONS={
  laptop_stop:()=>({title:'Stop the laptop model?',detail:'This force-stops the model on the laptop and frees its GPU memory, even if a chat or the chat agent is using it.',confirm:'Stop model',run:()=>laptopService('stop','STOP LAPTOP MODEL')}),
  laptop_chat_stop:()=>({title:'Stop OpenCode on the laptop?',detail:'This force-stops OpenCode on the laptop and disables its phone link, even if a chat or approval is active. Saved sessions stay on disk.',confirm:'Stop OpenCode',run:()=>laptopService('chat_stop','STOP LAPTOP OPENCODE')}),
  laptop_dsh_stop:()=>({title:'Stop DSH on the laptop?',detail:'This force-stops the DSH web server on the laptop, even if a DSH session is mid-turn. Saved sessions stay on disk and can be reopened later. The laptop model and the chat agent are not touched.',confirm:'Stop DSH',run:()=>laptopService('dsh_stop','STOP LAPTOP DSH')}),
  laptop_agent_stop:()=>({title:'Stop the chat agent?',detail:(state.laptop.agent_busy?'It is working. Its current task ends and is not run again.':'It is not working on anything.')+' The next chat message for the laptop starts it by itself. The laptop model is not touched.',confirm:'Stop chat agent',run:()=>laptopService('agent_stop','STOP CHAT AGENT')}),
  laptop_sleep:()=>({title:'Put the laptop to sleep?',detail:'This suspends the laptop. Everything open there stays open and pauses, running chats included. Wake it again from this card.',confirm:'Sleep laptop',run:()=>laptopPower('sleep','SLEEP LAPTOP')}),
  laptop_restart:()=>({title:'Restart laptop?',detail:(laptopWasOn?'This restarts the laptop and force-stops apps there.':'This wakes the laptop first, then restarts it and force-stops apps there.')+' The laptop boots to the login screen; sign in with your PIN.',confirm:'Restart laptop',run:()=>laptopPower('restart','RESTART LAPTOP')}),
  laptop_shutdown:()=>({title:'Shut down laptop?',detail:'This shuts down the laptop. Unsaved work on the laptop may be lost. It can then only be switched on by hand; a sleeping laptop can be woken from here.',confirm:'Shut down laptop',run:()=>laptopPower('shutdown','SHUT DOWN LAPTOP')})};
function laptopConfirmAction(action){laptopConfirmedAction=LAPTOP_CONFIRMATIONS[action]();const spec=laptopConfirmedAction;$('confirm-title').textContent=spec.title;$('confirm-detail').textContent=spec.detail;$('confirm-yes').textContent=spec.confirm;$('confirm').returnValue='';$('confirm').showModal();}
$('laptop-stop').onclick=()=>laptopConfirmAction('laptop_stop');
$('laptop-opencode-stop').onclick=()=>laptopConfirmAction('laptop_chat_stop');
$('laptop-dsh-stop').onclick=()=>laptopConfirmAction('laptop_dsh_stop');
$('laptop-agent-stop').onclick=()=>laptopConfirmAction('laptop_agent_stop');
for(const i of [0,1,2])$('laptop-power-'+i).onclick=()=>{const action=powerRows()[i];if(['turn_on','wake'].includes(action))laptopPower(action);else laptopConfirmAction('laptop_'+action);};
$('confirm').addEventListener('close',()=>{const spec=laptopConfirmedAction;laptopConfirmedAction=null;if($('confirm').returnValue==='yes'&&spec)spec.run();});
// The Pi power bridge injects its own shutdown row into this card; hide the duplicate so the card shows a single row.
const hidePowerDuplicate=()=>{const duplicate=document.getElementById('power-shutdown');if(duplicate)duplicate.style.display='none';};
if(typeof MutationObserver!=='undefined'&&document.body){hidePowerDuplicate();new MutationObserver(hidePowerDuplicate).observe(document.body,{childList:true,subtree:true});}
document.querySelectorAll('input[name=model],input[name=laptop-model]').forEach(input=>input.addEventListener('change',render));
poll();

// Follow the visible viewport when the phone keyboard or browser bars resize it.
// Leave browser pinch zoom alone; only reflow at the normal page scale.
if(typeof window!=='undefined' && window.visualViewport){
 const viewport=window.visualViewport;
 const fitMobileViewport=()=>{
  if(viewport.scale!==1)return;
  document.documentElement.style.setProperty('--visible-height',viewport.height+'px');
  document.documentElement.style.setProperty('--visible-top',viewport.offsetTop+'px');
 };
 viewport.addEventListener('resize',fitMobileViewport);
 viewport.addEventListener('scroll',fitMobileViewport);
 fitMobileViewport();
}
