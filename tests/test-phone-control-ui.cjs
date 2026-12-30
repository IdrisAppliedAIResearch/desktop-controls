// UI state-machine tests; no desktop restart or browser side effects.
const fs=require('fs'),vm=require('vm'),assert=require('assert/strict'),crypto=require('crypto');
const {APP:root,SETTINGS}=require('./under-test.cjs');
const html=fs.readFileSync(root+'/phone-control.html','utf8');
const source=fs.readFileSync(root+'/phone-control.js','utf8');
function element(){return {textContent:'',hidden:false,disabled:false,value:0,style:{},events:{},returnValue:'',classList:{toggle(){}},setAttribute(){},addEventListener(n,f){const before=this.events[n];this.events[n]=before?()=>{before();f();}:f},showModal(){this.open=true}};}
const elements=Object.fromEntries([...html.matchAll(/id="([^"]+)"/g)].map(m=>[m[1],element()]));
elements['power-shutdown']=element();
// The parts of the page that are more than one element.
for(const i of [0,1,2])elements['laptop-power-'+i].children=[{children:[element(),element()]},element()];
elements['device-menu'].children=['desktop','laptop'].map(name=>Object.assign(element(),{dataset:{device:name},setAttribute(key,value){this[key]=value;},focus(){context.document.activeElement=this;},closest(){return this;}}));
elements['device-menu'].querySelector=()=>elements['device-menu'].children.find(item=>item['aria-checked']==='true');elements['device-menu'].hidden=true;
elements['device-switch'].setAttribute=function(key,value){this[key]=value;};elements['device-switch'].focus=()=>{context.document.activeElement=elements['device-switch'];};elements.device.contains=node=>node==='inside';
elements['metrics-panel'].hidden=true;
const stored={},listeners={};
const MutationObserver=class{observe(){}disconnect(){}};
let model='muse',online=true,status={boot_id:'original',csrf:'test',router:false,chat:false,chat_route:false,running:[],gate:null,ram:{used_gb:5,total_gb:61},vram:{used_gb:1,total_gb:32},job:null};
let writes=[],jobLookup=null,laptopModel='muse',laptopWrites=[],laptopRefusal=null,statusUrl='';
const context=vm.createContext({SETTINGS,document:{getElementById(id){assert(elements[id],id);return elements[id]},querySelector(selector){return {value:selector.includes('laptop')?laptopModel:model}},querySelectorAll(){return []},addEventListener(name,run){listeners[name]=run;},body:{}},localStorage:{getItem:key=>stored[key]??null,setItem(key,value){stored[key]=value;}},MutationObserver,sessionStorage:{getItem(){return null},setItem(){},removeItem(){}},crypto:crypto.webcrypto,Uint8Array,console,AbortSignal,setTimeout(){},clearTimeout(){},location:{hostname:'your-pc',href:''},fetch:async(url,options={})=>{
  if(!online)throw Error('offline');
  if(url==='/api/action'){const body=JSON.parse(options.body);writes.push(body);status.job={id:body.request_id,action:body.action,state:'running'};return {ok:true,json:async()=>status.job};}
  if(url==='/api/laptop-action'){const body=JSON.parse(options.body);laptopWrites.push(body);if(laptopRefusal)return {ok:false,json:async()=>({error:laptopRefusal})};
    const job={id:body.request_id,action:body.action,state:'running',message:''},power=['turn_on','wake','restart','sleep','shutdown'].includes(body.action);
    if(power)job.was_on=status.laptop.state==='online';status.laptop[power?'power':'job']=job;return {ok:true,json:async()=>structuredClone(job)};}
  if(url.startsWith('/api/status'))statusUrl=url;
  if(url.startsWith('/api/jobs/'))return {ok:!!jobLookup,status:jobLookup?200:404,json:async()=>jobLookup};
  return {ok:true,json:async()=>structuredClone(status)};
}});
const text=id=>elements[id].textContent,poll=()=>vm.runInContext('poll()',context),settle=()=>new Promise(setImmediate);
const answer=async value=>{elements.confirm.returnValue=value;elements.confirm.events.close();await settle();};
const rows=()=>[0,1,2].map(i=>{const [label,icon]=elements['laptop-power-'+i].children;return label.children[0].textContent+(label.children[1].textContent&&' / '+label.children[1].textContent)+' '+icon.textContent;});
const ON=['Shut down laptop ⏻','Restart laptop ↻','Sleep laptop ☾'],OFF=['Turn on laptop ⏻','Restart laptop ↻','Wake laptop ☼'];
const plain={state:'online',problem:null,sampled_at:1,running:null,busy:false,agent_busy:false,dsh:false,chat:false,cpu_percent:4,gpu:{utilization:0},vram:{used_gb:0,total_gb:12},ram:{used_gb:6,total_gb:31.7},job:null,power:null};
async function header(){
  // The desktop's controls, unless the laptop was chosen here before.
  await poll();assert.equal(text('device-name'),'Desktop');assert.equal(elements['controls-laptop'].hidden,true);assert.equal(elements['controls-desktop'].hidden,false);assert.equal(statusUrl,'/api/status','the laptop is not read for the desktop view');
  const menu=elements['device-menu'],button=elements['device-switch'],[desktop,laptopItem]=menu.children,key=name=>elements.device.onkeydown({key:name,preventDefault(){}});
  button.onclick();assert.equal(menu.hidden,false);assert.equal(button['aria-expanded'],'true');assert.equal(context.document.activeElement,desktop,'opens on the current device');
  key('ArrowDown');assert.equal(context.document.activeElement,laptopItem);key('ArrowDown');assert.equal(context.document.activeElement,desktop);key('Escape');assert.equal(menu.hidden,true);assert.equal(context.document.activeElement,button);
  button.onclick();listeners.pointerdown({target:'inside'});assert.equal(menu.hidden,false);listeners.pointerdown({target:'elsewhere'});assert.equal(menu.hidden,true,'a tap outside closes it');
  button.onclick();menu.onclick({target:laptopItem});await settle();assert.equal(menu.hidden,true);assert.equal(stored['controls-device'],'laptop','remembered');
  assert.equal(text('device-name'),'Laptop');assert.equal(elements['controls-desktop'].hidden,true);assert.equal(elements['controls-laptop'].hidden,false);assert.equal(elements['device-icon-laptop'].hidden,false);assert.equal(statusUrl,'/api/status?laptop=1','read at once');
  assert.equal(laptopItem['aria-checked'],'true');assert.equal(desktop['aria-checked'],'false');
  // The other tabs keep the page's plain title.
  button.onclick();elements['controls-panel'].hidden=true;vm.runInContext('renderDevice()',context);assert.equal(text('device-name'),'Desktop');assert.equal(button.disabled,true);assert.equal(menu.hidden,true);
  elements['controls-panel'].hidden=false;vm.runInContext('renderDevice()',context);assert.equal(text('device-name'),'Laptop');assert.equal(button.disabled,false);
}
async function laptop(){
  // Without a laptop in the answer (an older server), and while it is looked for.
  await poll();assert.equal(text('laptop-loaded-name'),'Laptop unavailable');assert.equal(elements['laptop-start'].disabled,true);assert.equal(text('connection'),'Offline');
  context.document.hidden=true;await poll();assert.equal(statusUrl,'/api/status','a hidden page leaves it alone');context.document.hidden=false;
  status.laptop={state:'connecting',problem:null,sampled_at:null,job:null,power:null};await poll();
  assert.equal(text('laptop-loaded-name'),'Connecting to laptop');assert.equal(text('laptop-work'),'Checking…');assert.equal(text('connection'),'Connecting');
  for(const id of ['laptop-start','laptop-stop','laptop-dsh-start','laptop-dsh-stop','laptop-opencode-start','laptop-opencode-stop','laptop-power-0','laptop-power-1','laptop-power-2'])assert.equal(elements[id].disabled,true,id);
  // A plain laptop: everything is off, and that is no error.
  status.laptop=structuredClone(plain);await poll();
  assert.equal(text('laptop-loaded-name'),'No model loaded');assert.equal(text('laptop-model-state'),'Stopped');assert.equal(elements['laptop-model-detail'].hidden,true);assert.equal(text('connection'),'Connected');
  for(const name of ['dsh','opencode'])assert.equal(text(`laptop-${name}-state`),'Stopped');
  // Something that is not one of its models holds the memory. A little of it is always in use.
  const vram=status.laptop.vram;status.laptop.vram={used_gb:10.9,total_gb:12};await poll();
  assert.equal(text('laptop-loaded-name'),'No model loaded');assert.equal(text('laptop-model-detail'),'Another program is using 10.9 GB of the GPU memory.');assert.equal(elements['laptop-model-detail'].hidden,false);assert.equal(elements['laptop-start'].disabled,false);
  status.laptop.running={model:'muse',state:'ready',busy:false};await poll();assert.equal(elements['laptop-model-detail'].hidden,true,'its own model is no other program');status.laptop.running=null;
  status.laptop.vram={used_gb:1.4,total_gb:12};await poll();assert.equal(elements['laptop-model-detail'].hidden,true);status.laptop.vram=vram;await poll();
  assert.equal(text('laptop-work'),'Idle');assert.equal(text('laptop-ram'),'6.0 / 31.7 GB');assert.equal(elements['laptop-start'].disabled,false);
  // Start a model, follow it, and see it ready.
  await elements['laptop-start'].onclick();assert.deepEqual([laptopWrites.at(-1).action,laptopWrites.at(-1).model],['start','muse']);
  assert.match(text('laptop-notice-text'),/Loading the laptop model/);assert.equal(elements['laptop-start'].disabled,true);assert.equal(elements['laptop-dsh-start'].disabled,true);assert.equal(elements['laptop-stop'].disabled,false,'Stop stays available');
  assert.equal(elements.start.disabled,false,'the desktop is not held up');
  status.laptop.running={model:'muse',state:'loading',busy:false};await poll();assert.equal(text('laptop-model-state'),'loading');
  status.laptop.running.state='ready';status.laptop.job={...status.laptop.job,state:'done',message:'Laptop model ready.'};await poll();
  assert.equal(text('laptop-loaded-name'),'Muse Glimmer');assert.equal(text('laptop-start'),'Model ready');assert.equal(elements['laptop-start'].disabled,true);assert.equal(text('laptop-notice-text'),'Laptop model ready.');assert.equal(elements['laptop-progress'].hidden,true);
  laptopModel='qwen4';await poll();assert.equal(text('laptop-start'),'Switch model');assert.equal(elements['laptop-start'].disabled,false);
  status.laptop.busy=true;await poll();assert.equal(elements['laptop-start'].disabled,true);assert.match(text('laptop-model-detail'),/unlock when it finishes/);assert.equal(text('laptop-work'),'Working');status.laptop.busy=false;laptopModel='muse';
  // DSH and OpenCode: start, open, stop.
  status.dsh=true;
  for(const [name,flag,open,url,start,stop,token,title] of [['dsh','dsh','Open DSH ↗','https://your-laptop.your-tailnet.ts.net:8445/','dsh_start','dsh_stop','STOP LAPTOP DSH','Stop DSH on the laptop?'],['opencode','chat','Open OpenCode ↗','https://your-laptop.your-tailnet.ts.net:8443','chat_start','chat_stop','STOP LAPTOP OPENCODE','Stop OpenCode on the laptop?']]){
    const closed=text(`laptop-${name}-start`);context.location.href='';await elements[`laptop-${name}-start`].onclick();assert.equal(laptopWrites.at(-1).action,start);assert.equal(context.location.href,'');
    status.laptop[flag]=true;status.laptop.job={...status.laptop.job,state:'done',message:'Ready.'};await poll();
    assert.equal(text(`laptop-${name}-start`),open);assert.equal(text(`laptop-${name}-state`),'Running');assert.equal(text('laptop-notice-text'),'Ready.');
    const before=laptopWrites.length;elements[`laptop-${name}-start`].onclick();assert.equal(context.location.href,url);assert.equal(laptopWrites.length,before);
    elements[`laptop-${name}-stop`].onclick();assert.equal(text('confirm-title'),title);await answer('cancel');assert.equal(laptopWrites.length,before);
    elements[`laptop-${name}-stop`].onclick();await answer('yes');assert.deepEqual([laptopWrites.at(-1).action,laptopWrites.at(-1).confirmation],[stop,token]);
    assert.equal(text(`laptop-${name}-start`),closed,'a link that is being closed is not offered');
    status.laptop[flag]=false;status.laptop.job={...status.laptop.job,state:'done',message:'x'};await poll();
  }
  // The shared chat works in the same DSH, and stopping it ends that task.
  status.laptop.dsh=true;await poll();elements['laptop-dsh-stop'].onclick();assert.match(text('confirm-detail'),/^This force-stops/);await answer('cancel');
  status.laptop.agent_busy=true;await poll();assert.equal(text('laptop-dsh-state'),'Working on a chat');assert.equal(text('laptop-dsh-start'),'Open DSH ↗');
  elements['laptop-dsh-stop'].onclick();assert.match(text('confirm-detail'),/^It is working on a chat\. That task ends and is not run again\./);await answer('cancel');status.laptop.dsh=status.laptop.agent_busy=false;await poll();
  // DSH without a model is worth a word.
  status.laptop.running=null;await elements['laptop-dsh-start'].onclick();status.laptop.dsh=true;status.laptop.job={...status.laptop.job,state:'done',message:'Laptop DSH ready.'};await poll();
  assert.equal(text('laptop-notice-text'),'Laptop DSH ready. Your first message loads the model you choose there.');
  elements['laptop-stop'].onclick();await answer('yes');assert.equal(laptopWrites.at(-1).confirmation,'STOP LAPTOP MODEL');status.laptop.job={...status.laptop.job,state:'error',message:'Deliberate failure'};await poll();assert.equal(text('laptop-notice-text'),'Deliberate failure');
  // Refused, lost, and started from somewhere else.
  laptopRefusal='Another laptop action is still running (start, 3 s in). Wait for it, or stop it.';await elements['laptop-start'].onclick();assert.equal(text('laptop-notice-text'),laptopRefusal);assert.equal(elements['laptop-start'].disabled,false);laptopRefusal=null;
  await elements['laptop-start'].onclick();status.laptop.job=null;jobLookup=null;await poll();assert.match(text('laptop-notice-text'),/not received/);
  status.laptop.job={id:'elsewhere',action:'dsh_start',state:'running'};await poll();assert.equal(text('laptop-notice-text'),'Starting DSH on the laptop…');
  status.laptop.job={id:'elsewhere',action:'dsh_start',state:'done',message:'Laptop DSH ready.'};await poll();assert.match(text('laptop-notice-text'),/^Laptop DSH ready\./);assert.equal(elements['laptop-start'].disabled,false);
}
async function power(){
  const tap=i=>elements['laptop-power-'+i].onclick(),away=async(state,problem=null)=>{status.laptop={...structuredClone(plain),state,problem,vram:null,ram:null};await poll();};
  status.laptop=structuredClone(plain);await poll();assert.deepEqual(rows(),ON);assert.equal(text('laptop-power-state'),'On');
  // On: each is confirmed first, and says how it is going in its own place.
  for(const [i,action,token,doing] of [[0,'shutdown','SHUT DOWN LAPTOP','Shutting down laptop…'],[1,'restart','RESTART LAPTOP','Restarting laptop…'],[2,'sleep','SLEEP LAPTOP','Putting laptop to sleep…']]){
    const before=laptopWrites.length;tap(i);await answer('cancel');assert.equal(laptopWrites.length,before);tap(i);await answer('yes');assert.deepEqual([laptopWrites.at(-1).action,laptopWrites.at(-1).confirmation],[action,token]);
    status.laptop.power.message='Waiting…';await poll();const want=[...ON];want[i]=doing+' / Waiting… ';assert.deepEqual(rows(),want);
    for(const other of [0,1,2])assert.equal(elements['laptop-power-'+other].disabled,true);assert.equal(elements['laptop-start'].disabled,true);
    // The rows do not change under the finger while the laptop goes away and comes back.
    status.laptop.state='offline';await poll();assert.deepEqual(rows(),want);status.laptop.state='online';status.laptop.power=null;await poll();assert.deepEqual(rows(),ON);
  }
  // Away: the same places, other offers. Waking needs no confirmation.
  for(const [state,word] of [['asleep','Asleep'],['off','Off'],['offline','Offline']]){await away(state);assert.deepEqual(rows(),OFF);assert.equal(text('laptop-power-state'),word);assert.equal(text('connection'),word);assert.equal(text('laptop-vram'),'—');for(const i of [0,1,2])assert.equal(elements['laptop-power-'+i].disabled,false);assert.equal(elements['laptop-dsh-start'].disabled,true);}
  await away('asleep');assert.equal(text('laptop-loaded-name'),'Laptop is asleep');await away('off','It only starts by hand now: its Wi-Fi is off.');assert.equal(text('laptop-loaded-name'),'Laptop is off');assert.match(text('laptop-model-detail'),/by hand/);
  for(const [i,action,doing] of [[0,'turn_on','Turning on laptop…'],[2,'wake','Waking laptop…']]){
    elements.confirm.open=false;tap(i);await settle();assert.equal(elements.confirm.open,false);assert.equal(laptopWrites.at(-1).action,action);await poll();assert.equal(rows()[i],doing+' ');
    status.laptop.power={...status.laptop.power,state:'error',message:'No answer. If it was shut down, it only starts by hand.'};await poll();assert.equal(rows()[i],OFF[i].replace(' '+OFF[i].at(-1),' / No answer. If it was shut down, it only starts by hand. '+OFF[i].at(-1)));assert.equal(elements['laptop-power-'+i].disabled,false,'it can be tried again');status.laptop.power=null;
  }
  tap(1);assert.match(text('confirm-detail'),/^This wakes the laptop first/);await answer('yes');assert.equal(laptopWrites.at(-1).action,'restart');status.laptop.power=null;
  // A reading that is still on its way changes nothing yet; one that is back shows it is on.
  await away('connecting');assert.deepEqual(rows(),OFF);assert.equal(elements['laptop-power-0'].disabled,true);status.laptop=structuredClone(plain);await poll();assert.deepEqual(rows(),ON);
  laptopRefusal='The laptop is being turned on or off. Wait for it to finish.';tap(2);await answer('yes');assert.equal(rows()[2],'Sleep laptop / '+laptopRefusal+' ☾');laptopRefusal=null;
  // Old values are marked as old.
  status.laptop={...structuredClone(plain),state:'offline',problem:'The laptop is off, asleep or away.'};await poll();assert.equal(text('laptop-model-detail'),'The laptop is off, asleep or away.');assert.match(text('laptop-work'),/^Last seen /);
  status.laptop=structuredClone(plain);await poll();
}
async function dialogs(){
  // One dialog serves both devices: what was cancelled for one must not run with the other's yes.
  const desktop=writes.length,there=laptopWrites.length;
  elements.reboot.onclick();await answer('cancel');elements['laptop-power-1'].onclick();await answer('yes');assert.equal(writes.length,desktop,'the desktop does not restart');assert.equal(laptopWrites.length,there+1);status.laptop=structuredClone(plain);await poll();
  elements['laptop-power-0'].onclick();await answer('cancel');elements['opencode-stop'].onclick();await answer('yes');assert.equal(laptopWrites.length,there+1,'the laptop does not shut down');assert.equal(writes.length,desktop+1);
  // Escape closes a dialog without an answer. An earlier yes must not count again.
  elements['laptop-power-0'].onclick();elements.confirm.events.close();await settle();elements.shutdown.onclick();elements.confirm.events.close();await settle();
  assert.equal(laptopWrites.length,there+1);assert.equal(writes.length,desktop+1);
}
async function run(){
  vm.runInContext(source,context);await new Promise(setImmediate);
  assert.equal(elements['power-shutdown'].style.display,'none','Pi power-bridge duplicate shutdown row is hidden');
  assert.equal(elements.start.disabled,false);assert.equal(elements.stop.disabled,false);
  await elements.start.onclick();assert.equal(writes[0].action,'start');assert.equal(elements.start.disabled,true);
  status.job={...status.job,state:'done',message:'Model ready.'};status.router=true;status.running=[{model:'muse-glimmer',state:'ready'}];await vm.runInContext('poll()',context);
  assert.equal(elements['loaded-name'].textContent,'Muse Glimmer');assert.equal(elements.start.disabled,true);assert.equal(elements.stop.disabled,false);
  status.gate={phase:'workers',worker_sessions:4,active_requests:1,queued_requests:3};await vm.runInContext('poll()',context);
  assert.equal(elements.stop.disabled,false);assert.match(elements['model-detail'].textContent,/4 worker/);
  assert.equal(elements.reboot.disabled,false,'power buttons stay enabled while workers are busy');assert.equal(elements.shutdown.disabled,false);
  status.gate={phase:'idle',active_requests:0,queued_requests:0};model='deepseek';await vm.runInContext('poll()',context);assert.equal(elements.start.textContent,'Switch model');assert.equal(elements.start.disabled,false);
  // 2026-12-17: DeepSeek 1214 is a normal llama-swap model again -- its ready state
  // comes from the swap's running row like every other tile (no Magnitude branch).
  status.running=[{model:'deepseek-v4.1-flash-1214',state:'ready'}];await vm.runInContext('poll()',context);assert.equal(elements['loaded-name'].textContent,'DeepSeek 1214');assert.equal(elements['model-state'].textContent,'Ready');assert.equal(elements.start.textContent,'Model ready');assert.equal(elements.start.disabled,true);
  status.running=[{model:'deepseek-v4.1-flash-1214',state:'loading'}];await vm.runInContext('poll()',context);assert.equal(elements['model-state'].textContent,'loading');assert.equal(elements.start.textContent,'Switch model');assert.equal(elements.start.disabled,false);
  status.running=[];await vm.runInContext('poll()',context);assert.equal(elements.start.textContent,'Start model');
  elements.reboot.onclick();assert.equal(elements.confirm.open,true);elements.confirm.returnValue='cancel';elements.confirm.events.close();assert.equal(writes.length,1);
  elements.reboot.onclick();elements.confirm.returnValue='yes';elements.confirm.events.close();await new Promise(setImmediate);assert.equal(writes.at(-1).confirmation,'RESTART DESKTOP');
  elements.shutdown.onclick();assert.equal(elements.confirm.open,true);assert.equal(elements['confirm-title'].textContent,'Shut down desktop?');elements.confirm.returnValue='cancel';elements.confirm.events.close();assert.equal(writes.length,2);
  elements.shutdown.onclick();elements.confirm.returnValue='yes';elements.confirm.events.close();await new Promise(setImmediate);assert.equal(writes.at(-1).action,'shutdown');assert.equal(writes.at(-1).confirmation,'SHUT DOWN DESKTOP');
  online=false;await vm.runInContext('poll()',context);assert.equal(elements.start.disabled,true);assert.equal(elements.connection.textContent,'Offline');
  online=true;status.boot_id='new';await vm.runInContext('poll()',context);assert.equal(elements['notice-text'].textContent,'Desktop controls are back online.');
  status.job=null;await vm.runInContext('poll()',context);
  assert.equal(elements.chat,undefined,'Open chat shortcut removed');
  status.chat_controls=true;status.router=false;status.running=[];await vm.runInContext('poll()',context);
  assert.equal(elements['opencode-start'].disabled,false);assert.equal(elements['opencode-stop'].disabled,false);
  await elements['opencode-start'].onclick();assert.equal(writes.at(-1).action,'chat_start');
  status.chat=true;status.chat_route=true;status.job={...status.job,state:'done',message:'OpenCode ready.'};await vm.runInContext('poll()',context);
  assert.equal(context.location.href,'');assert.equal(elements['opencode-start'].textContent,'Open OpenCode ↗');
  assert.equal(elements['opencode-stop'].disabled,false);elements['opencode-start'].onclick();assert.equal(context.location.href,'https://your-pc.your-tailnet.ts.net:8443');
  context.location.href='';status.chat_route=false;await vm.runInContext('poll()',context);
  assert.equal(elements['opencode-start'].textContent,'Open OpenCode ↗');await elements['opencode-start'].onclick();
  assert.equal(writes.at(-1).action,'chat','a running OpenCode with its phone link off is repaired before opening');
  assert.equal(context.location.href,'');
  status.job={...status.job,state:'done',message:'Chat ready.'};await vm.runInContext('poll()',context);
  assert.equal(context.location.href,'https://your-pc.your-tailnet.ts.net:8443','the repaired link opens');context.location.href='';
  status.opencode_activity={session:'busy'};await vm.runInContext('poll()',context);assert.equal(elements['opencode-stop'].disabled,false);
  status.opencode_activity={};await vm.runInContext('poll()',context);
  await elements.start.onclick();status.job=null;jobLookup=null;await vm.runInContext('poll()',context);assert.match(elements['notice-text'].textContent,/not received/);assert.equal(elements.start.disabled,false);
  await elements.start.onclick();status.job={...status.job,state:'error',message:'Busy model'};await vm.runInContext('poll()',context);assert.equal(elements['notice-text'].textContent,'Busy model');assert.equal(elements.start.disabled,false);
  elements.stop.onclick();assert.equal(elements.confirm.open,true);assert.equal(elements['confirm-title'].textContent,'Stop the model service?');
  elements.confirm.returnValue='cancel';elements.confirm.events.close();assert.equal(writes.at(-1).action,'start');
  elements.stop.onclick();elements.confirm.returnValue='yes';elements.confirm.events.close();await new Promise(setImmediate);
  assert.equal(writes.at(-1).action,'stop');assert.equal(writes.at(-1).confirmation,'STOP MODELS');
  status.job={...status.job,state:'done',message:'Models stopped.'};await vm.runInContext('poll()',context);
  elements['opencode-stop'].onclick();assert.equal(elements.confirm.open,true);assert.equal(elements['confirm-title'].textContent,'Stop OpenCode?');
  elements.confirm.returnValue='yes';elements.confirm.events.close();await new Promise(setImmediate);
  assert.equal(writes.at(-1).action,'chat_stop');assert.equal(writes.at(-1).confirmation,'STOP OPENCODE');
  assert.equal(elements['opencode-start'].textContent,'Start OpenCode','Stop OpenCode updates the button immediately');
  status.job={...status.job,state:'done',message:'OpenCode stopped.'};await poll();
  await header();await laptop();await power();await dialogs();
  console.log('Device menu passed: open, keys, tap outside, choose, remember, plain title on other tabs.');
  console.log('Laptop UI passed: on-demand reading, model, DSH with the shared chat, OpenCode, refusal, lost request, action from elsewhere, power rows on and away, failures, no answer reused.');
  console.log('UI tests passed: absolute stop/opencode-stop confirmation/cancel, stopped/ready/loading, model selection, active worker lockout, restart confirmation/cancel, offline/reconnect, lost request recovery, action failure, shutdown-duplicate dedupe.');
}
run().catch(e=>{console.error(e);process.exitCode=1});
