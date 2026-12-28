const {APP,SETTINGS}=require('./under-test.cjs');
const fs=require('fs'),vm=require('vm'),assert=require('assert/strict');
const {document}=require('linkedom').parseHTML(fs.readFileSync(APP+'/phone-control.html','utf8'));
for(const select of document.querySelectorAll('select'))Object.defineProperty(select,'value',{value:'',writable:true});
for(const dialog of document.querySelectorAll('dialog')){dialog.showModal=()=>dialog.open=true;dialog.close=()=>{dialog.open=false;dialog.dispatchEvent(new document.defaultView.Event('close'))}};
for(const n of document.querySelectorAll('*'))n.scrollIntoView=()=>{};
const $=id=>document.getElementById(id);let writes=[],failure=false,late=null;
const now=Math.floor(Date.now()/1000);
// Default view: only live work. The dropdown holds exactly the chats that ran subagents.
let listing={groups:[{id:'parent',title:'Main chat',source:'opencode',updated:now,working:0,attention:1,total:3},{id:'gsh-greeting',title:'Greeting',source:'dsh',updated:now-3600,working:1,attention:0,total:2}],parent:'',workers:[
 {id:'worker',title:'Ask about the folder',state:'needs_approval',source:'opencode',parent_title:'Main chat'},
 {id:'general-events',label:'Check C: disk and .dsh size',state:'busy',source:'dsh',parent_title:'Greeting'}],available:true,error:null,window_seconds:604800};
let fixture={worker:{title:'Research <script>bad()</script>',parent_title:'Main chat'},session_state:'busy',messages:[{info:{id:'one',role:'assistant',time:{created:1}},parts:[{type:'text',text:'Live result'},{id:'tool',type:'tool',tool:'read',state:{status:'running',input:{path:'test'}}}]}],permissions:[{id:'mirror',permission:'worker_approval',patterns:['Fixture folder']}],questions:[]};
const ctx=vm.createContext({SETTINGS,document,$,AbortSignal,URLSearchParams,console,setTimeout(){},clearTimeout(){},uuid:()=>'',sessionStorage:{getItem(){return null}},showView(){},
 metricNode(tag,text,css){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(css)n.className=css;return n},renderArtifactMarkdown(text){const n=document.createElement('article');n.textContent=text;return n},
 fetch:async(url,options={})=>{if(url==='/api/status')return {ok:true,json:async()=>({csrf:'fixture'})};
  if(options.method){writes.push(JSON.parse(options.body));if(failure)return {ok:false,json:async()=>({error:'Already answered elsewhere'})};fixture.permissions=[];if(writes.at(-1).action==='question')fixture.questions=[];return {ok:true,json:async()=>({replied:true})};}
  if(url.startsWith('/api/workers/conversation')){if(late)return new Promise(resolve=>{late.resolve=resolve;});return {ok:true,json:async()=>structuredClone(fixture)}}
  return {ok:true,json:async()=>structuredClone(listing)};}});
vm.runInContext(fs.readFileSync(APP+'/phone-schedules.js','utf8'),ctx);vm.runInContext(fs.readFileSync(APP+'/phone-workers.js','utf8'),ctx);
async function run(){
 $('metrics-panel').hidden=false;await vm.runInContext('loadWorkers()',ctx);
 // Running view: flat clickable pills, no per-chat cards anywhere, chat named on each pill.
 assert.equal(document.querySelectorAll('#worker-pills details').length,0,'no section cards in the running view');
 assert.equal(document.querySelectorAll('#worker-pills button.worker-pill').length,2);
 assert.equal(document.querySelectorAll('#worker-pills span.worker-pill').length,0,'DSH pills are clickable buttons too');
 const pills=[...document.querySelectorAll('#worker-pills button.worker-pill')];
 assert.match(pills[0].textContent,/Ask about the folder/);assert.match(pills[0].querySelector('small').textContent,/Needs approval · Main chat/);
 assert.match(pills[1].textContent,/Check C: disk/);assert.match(pills[1].querySelector('small').textContent,/Working · Greeting/);
 assert.equal(pills[0].className.includes('attention'),true);assert.equal(pills[1].className.includes('attention'),true);
 assert.equal(document.querySelector('#worker-pills script'),null,'titles are rendered as text');
 assert.match($('workers-summary').textContent,/5/,'summary counts the whole 7-day horizon');
 assert.equal($('workers-empty').hidden,true);assert.equal($('workers-error').hidden,true);
 // Dropdown: the 7-day chat chooser, counts and live markers included; never hidden while chats exist.
 const options=[...document.querySelectorAll('#workers-group option')].map(o=>o.value+'|'+o.textContent);
 assert.deepEqual(options,['|Running now','parent|Main chat · 3 · 1 needs you','gsh-greeting|Greeting · 2 · 1 working']);
 assert.equal($('workers-group').hidden,false);
 // Choosing a chat shows that chat's subagents one at a time; the pill note loses the chat suffix.
 listing={...structuredClone(listing),parent:'parent',workers:[
  {id:'worker',title:'Ask about the folder',state:'needs_approval',source:'opencode',parent_title:'Main chat'},
  {id:'old',title:'Earlier worker',state:'idle',source:'opencode',parent_title:'Main chat'}]};
 vm.runInContext("workerParent='parent'",ctx);await vm.runInContext('loadWorkers()',ctx);
 assert.equal($('workers-group').value,'parent');
 const chatPills=[...document.querySelectorAll('#worker-pills button.worker-pill')];
 assert.equal(chatPills.length,2);assert.match(chatPills[1].textContent,/Earlier worker/);
 assert.equal(chatPills[1].querySelector('small').textContent,'Idle','a single chat does not restate its own name');
 assert.equal(document.querySelectorAll('#worker-pills details').length,0,'no nested run history');
 // A running view with nothing live explains itself and points at the dropdown.
 listing={...structuredClone(listing),parent:'',workers:[]};
 vm.runInContext("workerParent=''",ctx);await vm.runInContext('loadWorkers()',ctx);
 assert.equal($('workers-empty').hidden,false);
 assert.match($('workers-empty').textContent,/Nothing is running right now/);
 assert.match($('workers-empty').textContent,/last 7 days/);
 // Clicking a live DSH subagent pill opens its conversation and approvals route replies to that id.
 listing=structuredClone({groups:[{id:'gsh-greeting',title:'Greeting',source:'dsh',updated:now,working:1,attention:0,total:1}],parent:'',workers:[{id:'general-events',label:'Check C: disk and .dsh size',state:'busy',source:'dsh',parent_title:'Greeting'}],available:true,error:null});
 vm.runInContext("workerParent=''",ctx);await vm.runInContext('loadWorkers()',ctx);
 const dshPill=[...document.querySelectorAll('#worker-pills button.worker-pill')].find(n=>n.textContent.includes('Check C: disk'));
 assert.match(dshPill.textContent,/Working/);assert.match(dshPill.className,/attention/);
 dshPill.onclick();await new Promise(setImmediate);
 assert.equal($('worker-viewer').open,true);assert.match($('worker-title').textContent,/Research/);
 assert.match($('worker-messages').textContent,/Live result/);assert.match($('worker-messages').textContent,/read/);
 assert.match($('worker-approvals').textContent,/Allow once/);
 vm.runInContext("$('worker-close').onclick()",ctx);await new Promise(setImmediate);

 vm.runInContext("openWorker('worker')",ctx);await new Promise(setImmediate);assert.match($('worker-messages').textContent,/Live result/);assert.match($('worker-messages').textContent,/read/);assert.match($('worker-approvals').textContent,/Allow once/);
 document.querySelector('#worker-messages details').setAttribute('open','');fixture.messages[0].parts[0].text='Streamed update';await vm.runInContext('loadWorker()',ctx);assert.match($('worker-messages').textContent,/Streamed update/);assert.equal(document.querySelector('#worker-messages details').open,true);
 failure=true;await document.querySelector('#worker-approvals button').onclick();assert.match($('worker-error').textContent,/answered elsewhere/);assert.equal(writes[0].id,'worker');assert.equal(writes[0].permission_id,'mirror');
 failure=false;await document.querySelector('#worker-approvals button').onclick();assert.equal($('worker-approvals').textContent,'');
 fixture.questions=[{id:'question',questions:[{question:'Which section?',options:[{label:'Summary'}]}]}];await vm.runInContext('loadWorker()',ctx);document.querySelector('#worker-approvals .file-input').value='Detailed results';await vm.runInContext('loadWorker()',ctx);assert.equal(document.querySelector('#worker-approvals .file-input').value,'Detailed results');await document.querySelector('#worker-approvals form').onsubmit({preventDefault(){}});assert.deepEqual(writes.at(-1).answers,[['Detailed results']]);assert.equal(writes.at(-1).id,'worker');
 late={};const pending=vm.runInContext('loadWorker()',ctx);await new Promise(setImmediate);$('worker-close').onclick();late.resolve({ok:true,json:async()=>({...fixture,worker:{title:'Stale response'}})});await pending;assert.notEqual($('worker-title').textContent,'Stale response');assert.equal($('worker-viewer').open,false);
 // Server-side unavailability shows inline; the dropdown empties with no chats to browse.
 listing={groups:[],parent:'',workers:[],available:false,error:'OpenCode is unavailable. Saved conversations remain available when it reconnects.'};
 vm.runInContext("workerParent=''",ctx);await vm.runInContext('loadWorkers()',ctx);
 assert.equal($('workers-error').hidden,false);assert.match($('workers-error').textContent,/OpenCode is unavailable/);assert.equal($('workers-empty').hidden,false);
 assert.equal($('workers-group').hidden,true);
 assert.equal($('chat'),null);assert.equal($('activity-stage'),null);console.log('Worker UI passed: running-only default view, per-chat one-at-a-time lists from the 7-day dropdown, chat names on live pills, no section cards or run nesting, DSH pills clickable into live conversations, safe titles, shared approval actions, visible failures, close/stale-response isolation.');
}
run().catch(error=>{console.error(error);process.exitCode=1});
