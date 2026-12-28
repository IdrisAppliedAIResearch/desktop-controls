const {APP,SETTINGS}=require('./under-test.cjs');
const fs=require('fs'),vm=require('vm'),assert=require('assert/strict');
const {document}=require('linkedom').parseHTML(fs.readFileSync(APP+'/phone-control.html','utf8'));
// Match native details.open reflection, which LinkeDOM does not implement.
Object.defineProperty(document.createElement('details').constructor.prototype,'open',{configurable:true,get(){return this.hasAttribute('open')},set(value){this.toggleAttribute('open',!!value)}});
for(const dialog of document.querySelectorAll('dialog')){dialog.showModal=()=>dialog.open=true;dialog.close=()=>dialog.open=false;}
let writes=[];
const ctx=vm.createContext({SETTINGS,document,$:id=>document.getElementById(id),location:{hostname:'your-pc'},sessionStorage:{getItem(){return null},setItem(){},removeItem(){}},
 metricNode(tag,text,css){const node=document.createElement(tag);if(text!==undefined)node.textContent=text;if(css)node.className=css;return node},
 duration:n=>n+' seconds',renderArtifactMarkdown:text=>{const node=document.createElement('article');node.textContent=text;return node},
 showView(){},setTimeout(){},clearTimeout(){},AbortSignal,TextEncoder,btoa,uuid:()=> 'test-request',
 fetch:async(path,options)=>{if(path==='/api/status')return {json:async()=>({csrf:'token'})};if(options?.method==='POST'){writes.push(JSON.parse(options.body));return {ok:false,json:async()=>({error:'Already queued.'})};}throw Error('Unexpected fetch');}
});
vm.runInContext(fs.readFileSync(APP+'/phone-schedules.js','utf8'),ctx);
ctx.fixture={tasks:[{id:'test',title:'<script>bad()</script>',prompt:'Literal assignment',directory:'C:\\Test',model:'27b',enabled:true,next_due:2000000000,schedule:{type:'daily',time:'09:00',timezone:'UTC'}}],runs:[{title:'Run',id:'run',task_id:'test',state:'needs_approval',task:{directory:'C:\\Test 日本'},session_id:'ses_test',message:'Approve in OpenCode',due:1}]};
vm.runInContext('scheduleData=fixture;renderSchedules()',ctx);
assert.equal(document.querySelector('#schedule-list script'),null);
assert.equal(document.querySelector('#schedule-list .task-card-title').textContent,'<script>bad()</script>');
assert.match(document.querySelector('#schedule-list').textContent,/Needs your input/);
const compactButton=document.querySelector('#schedule-list .task-menu-options button:nth-child(2)');
assert.equal(compactButton.textContent,'Compact Chat');
assert.equal(compactButton.disabled,true,'compaction waits for active runs');

ctx.fixture.runs[0].state='succeeded';ctx.fixture.runs[0].report='Old finished report';
ctx.fixture.runs[0].latest_turn={state:'running',due:2};
vm.runInContext('renderSchedules()',ctx);
assert.match(document.querySelector('#schedule-list').textContent,/Responding/);
assert.doesNotMatch(document.querySelector('#schedule-list').textContent,/Completed|Old finished report/);
ctx.fixture.runs[0].latest_turn.state='interrupted';vm.runInContext('renderSchedules()',ctx);
assert.match(document.querySelector('#schedule-list').textContent,/Interrupted/);
ctx.chatFixture={task:{id:'test',title:'Chat'},turns:[],session_state:'idle',permissions:[],questions:[],messages:[{info:{id:'msg1',role:'user'},parts:[{type:'text',text:'Remember orchard-47'}]},{info:{id:'msg2',role:'assistant'},parts:[{id:'p1',type:'text',text:'Remembered.'},{id:'p2',type:'tool',tool:'read',state:{status:'completed',input:{path:'fixture'},output:'test output'}}]}]};
vm.runInContext("taskChatID='test';renderTaskChat(chatFixture)",ctx);
assert.match(document.querySelector('#task-chat-messages').textContent,/Remember orchard-47/);
assert.match(document.querySelector('#task-chat-messages').textContent,/Remembered/);
 assert.match(document.querySelector('#task-chat-messages').textContent,/read · completed/);
 // A tool call the model wrote as prose is a collapsed note, never raw markup in the answer.
 ctx.leakFixture=[{info:{id:'a1',role:'assistant',finish:'stop',time:{completed:1}},parts:[{type:'text',text:'Before.\n<tool_call>\n<function=read_file>\n<parameter=file_path>\na.txt\n</parameter>\n</function>\n</tool_call>\nAfter.'}]}];
 vm.runInContext("renderConversationMessages($('task-chat-messages'),leakFixture)",ctx);
 const leak=document.querySelector('#task-chat-messages .task-tool-call');
 assert.ok(leak,'an unparsed tool call becomes a collapsed note');
 assert.match(leak.querySelector('summary').textContent,/Unparsed tool call · read_file/);
 assert.ok([...document.querySelectorAll('#task-chat-messages .task-assistant article')].every(a=>!a.textContent.includes('<tool_call>')),'raw markup never renders as prose');
 assert.match(document.querySelector('#task-chat-messages .task-assistant').textContent,/Before\./);
 assert.match(document.querySelector('#task-chat-messages .task-assistant').textContent,/After\./);
assert.equal(document.querySelector('#task-chat-send').disabled,false);
 ctx.chatFixture.turns=[{id:'active',state:'running',message:'Responding'}];vm.runInContext('renderTaskChat(chatFixture)',ctx);
 assert.equal(document.querySelector('#task-chat-send').disabled,true);assert.equal(document.querySelector('#task-chat-stop').hidden,false);
 assert.equal(document.querySelector('#task-chat-status'),null,'no supporting status text belongs under the title');
 // A re-sent scheduled prompt becomes the first condensed item inside the following activity pill.
 ctx.chatFixture.task={id:'test',title:'Chat',prompt:'Remember orchard-47'};
 vm.runInContext("renderConversationMessages($('task-chat-messages'),chatFixture.messages,undefined,chatFixture.task.prompt)",ctx);
 const pill=document.querySelector('#task-chat-messages .task-tools'),pillBody=pill.querySelector('.task-tools-body');
 assert.equal(pillBody.firstElementChild.dataset.key,'trigger:msg1','the prompt trigger leads the pill body');
 assert.match(pillBody.firstElementChild.querySelector('summary').textContent,/^Prompt trigger/);
 assert.equal(pillBody.firstElementChild.querySelector('pre').textContent,'Remember orchard-47');
 assert.equal(pillBody.firstElementChild.open,false,'prompt triggers stay collapsed');
 assert.equal(document.querySelectorAll('#task-chat-messages .task-user').length,0,'no standalone bubble for the re-sent prompt');
 // A prompt dispatched before the task prompt changed (a task may rewrite its
 // own prompt mid-run) must still collapse: first line identifies it.
 ctx.chatFixture.messages[0].parts[0].text='Remember orchard-47\n\nCursor: 1';
 ctx.chatFixture.task.prompt='Remember orchard-47\n\nCursor: 2';
 vm.runInContext("renderConversationMessages($('task-chat-messages'),chatFixture.messages,undefined,chatFixture.task.prompt)",ctx);
 assert.equal(document.querySelector('#task-chat-messages .task-tools-body').firstElementChild.dataset.key,'trigger:msg1','stale prompt still leads the pill');
 assert.equal(document.querySelectorAll('#task-chat-messages .task-user').length,0,'stale prompt never dumps as a plain message');
 // Scheduler nudges are working history, even when the retry has only a final
 // report and no tool activity: they never become a user-facing bubble.
 ctx.nudgeFixture=[{info:{id:'n1',role:'user'},parts:[{type:'text',text:'Your previous reply was not the final report of this scheduled run: it stopped mid-work. Finish the remaining work.'}]},{info:{id:'n2',role:'assistant',finish:'stop',time:{completed:1}},parts:[{type:'text',text:'Clean retry report.'}]}];
 vm.runInContext("renderConversationMessages($('task-chat-messages'),nudgeFixture,undefined,null)",ctx);
 assert.equal(document.querySelectorAll('#task-chat-messages .task-user').length,0,'nudge never becomes a user bubble');
 const nudgePill=document.querySelector('#task-chat-messages .task-assistant .task-tools');
 assert.ok(nudgePill,'nudge gets a working-history pill');
 assert.equal(nudgePill.open,false,'nudge pill stays collapsed');
 const nudgeTrigger=nudgePill.querySelector('[data-key="trigger:n1"]');
 assert.ok(nudgeTrigger,'nudge is inside the pill');
 assert.equal(nudgeTrigger.open,false,'nudge trigger stays collapsed');
 assert.match(document.querySelector('#task-chat-messages').textContent,/Clean retry report/);
 // An aborted retry has no tool parts either; the prompt still stays in a pill.
 ctx.nudgeErrorFixture=[{info:{id:'n1',role:'user'},parts:[{type:'text',text:'Your previous reply was not the final report of this scheduled run: it stopped mid-work.'}]},{info:{id:'n2',role:'assistant',error:{name:'MessageAbortedError'}},parts:[{type:'step-start'}]}];
 vm.runInContext("renderConversationMessages($('task-chat-messages'),nudgeErrorFixture,undefined,null)",ctx);
 assert.equal(document.querySelectorAll('#task-chat-messages .task-user').length,0,'aborted retry never creates a user bubble for the nudge');
 const errorNudgePill=document.querySelector('#task-chat-messages .task-assistant .task-tools');
 assert.ok(errorNudgePill,'aborted retry still gets a working-history pill');
 assert.equal(errorNudgePill.open,false,'aborted retry pill stays collapsed');
 assert.ok(errorNudgePill.querySelector('[data-key="trigger:n1"]'),'aborted retry prompt is inside the pill');

// Intermediate prose stays in the same activity pill as reasoning and tools.
const messageView=document.querySelector('#task-chat-messages');
ctx.activityFixture=[
 {info:{id:'u',role:'user'},parts:[{type:'text',text:'Assignment'}]},
 {info:{id:'a',role:'assistant',finish:'tool-calls',time:{completed:1}},parts:[{id:'r',type:'reasoning',text:'Working through it'},{id:'t',type:'text',text:'Checking sources'},{id:'tool',type:'tool',tool:'websearch',state:{status:'completed'}}]},
 {info:{id:'b',role:'assistant',finish:'tool-calls',time:{completed:2}},parts:[{id:'t2',type:'text',text:'Retrying another source'},{id:'tool2',type:'tool',tool:'webfetch',state:{status:'error',error:'Unavailable'}}]},
 {info:{id:'c',role:'assistant'},parts:[{id:'t3',type:'text',text:'Answer still streaming'}]}
];
const renderActivity=()=>vm.runInContext("renderConversationMessages($('task-chat-messages'),activityFixture)",ctx);
renderActivity();
assert.equal(messageView.querySelectorAll('.task-tools').length,1);
assert.equal(messageView.querySelectorAll('.task-assistant > article').length,0);
assert.match(messageView.querySelector('.task-tools').textContent,/Checking sources/);
assert.match(messageView.querySelector('.task-tools').textContent,/Retrying another source/);
assert.match(messageView.querySelector('.task-tools > summary').textContent,/3 updates.*2 tool calls.*1 failed/);
messageView.querySelector('.task-tools').setAttribute('open','');
renderActivity();assert.equal(messageView.querySelector('.task-tools').open,true);
ctx.activityFixture[3].info.finish='stop';renderActivity();
assert.equal(messageView.querySelectorAll('.task-assistant > article').length,0,'finish alone must not expose streaming prose');
ctx.activityFixture[3].info.time={completed:3};renderActivity();
assert.equal(messageView.querySelectorAll('.task-assistant > article').length,1);
assert.equal(messageView.querySelector('.task-assistant > article').textContent,'Answer still streaming');
assert.equal(messageView.querySelectorAll('.task-tools').length,1);
assert.equal(messageView.querySelector('.task-tools').open,true);
ctx.activityFixture[3].info.summary=true;renderActivity();
assert.equal(messageView.querySelectorAll('.task-assistant > article').length,0,'compaction summaries stay tucked away');
ctx.activityFixture.push({info:{id:'u2',role:'user'},parts:[{type:'text',text:'Next assignment'}]},{info:{id:'d',role:'assistant'},parts:[{type:'text',text:'Next progress'}]});
renderActivity();assert.equal(messageView.querySelectorAll('.task-tools').length,2,'user turn starts a separate pill');
// Working pill discipline: while a run works, every assistant message (even a
// completed stop-finish update between delegations) stays condensed inside the
// pill; the finished run exposes exactly one final output.
ctx.runFixture=[
 {info:{id:'r1',role:'user'},parts:[{type:'text',text:'Compare five note apps'}]},
 {info:{id:'r2',role:'assistant',finish:'stop',time:{created:2,completed:2}},parts:[{id:'r2t',type:'text',text:'First batch started: 5 workers running'}]},
 {info:{id:'r3',role:'assistant',finish:'stop',time:{created:3,completed:3}},parts:[{id:'r3t',type:'text',text:'Worker 1 (prices) is back — 12 entries checked'}]},
 {info:{id:'r4',role:'assistant',finish:'stop',time:{created:4,completed:4}},parts:[{id:'r4t',type:'text',text:'Here is the final report.'}]}];
const renderRun=busy=>vm.runInContext(`renderConversationMessages($('task-chat-messages'),runFixture,undefined,null,${busy})`,ctx);
renderRun(true);
assert.equal(messageView.querySelectorAll('.task-assistant > article').length,0,'while working, updates must not break out as output');
assert.match(messageView.querySelector('.task-tools > summary').textContent,/3 updates/);
assert.match(messageView.querySelector('.task-tools').textContent,/First batch started/);
assert.match(messageView.querySelector('.task-tools').textContent,/Worker 1 \(prices\) is back/);
renderRun(false);
assert.equal(messageView.querySelectorAll('.task-assistant > article').length,1,'the finished run reveals exactly one final output');
assert.equal(messageView.querySelector('.task-assistant > article').textContent,'Here is the final report.');
assert.match(messageView.querySelector('.task-tools').textContent,/First batch started/,'earlier updates stay condensed in the pill');
ctx.runFixture.push({info:{id:'r5',role:'user'},parts:[{type:'text',text:'thanks'}]},{info:{id:'r6',role:'assistant',finish:'stop',time:{created:6,completed:6}},parts:[{id:'r6t',type:'text',text:'Acknowledged.'}]});
renderRun(true);
assert.equal(messageView.querySelectorAll('.task-assistant > article').length,1,'an answered older turn stays visible while a new turn works');
assert.equal(messageView.querySelector('.task-assistant > article').textContent,'Here is the final report.','the new turn update itself stays in the pill');
console.log('Working pill discipline passed: mid-run updates condense, only the final answer surfaces, answered turns stay visible.');
ctx.answerFixture={task:{id:'test',title:'Chat'},turns:[{id:'act',state:'running',due:2}],session_state:'idle',permissions:[],questions:[],messages:[{info:{id:'q1',role:'user'},parts:[{type:'text',text:'Do the thing'}]},{info:{id:'q2',role:'assistant',finish:'stop',time:{created:9,completed:9}},parts:[{id:'q2t',type:'text',text:'Interim update'}]}]};
vm.runInContext("taskChatID='test';renderTaskChat(answerFixture)",ctx);
assert.equal(document.querySelectorAll('#task-chat-messages .task-assistant > article').length,0,'a running task keeps completed updates inside the pill');
ctx.answerFixture.turns=[];vm.runInContext("renderTaskChat(answerFixture)",ctx);
assert.equal(document.querySelector('#task-chat-messages .task-assistant > article').textContent,'Interim update','the completed run exposes its final report');
console.log('Task chat integration passed: busy folds the last answer too; idle reveals it.');
console.log('Activity grouping passed: intermediate prose, streaming text, completed final replies, compaction summaries, expansion preservation and turn boundaries.');

// Final reports render directly; only step activity uses disclosures.
ctx.reasoningFixture=[{info:{id:'reasoning-final',role:'assistant',finish:'stop',time:{completed:1}},parts:[{type:'text',text:'Final report for part 3. Space is tight. Keep it concise. Must end with a complete final answer.# Part 3 — 2026-01-02\n\n**Finding:** keep this.'}]}];
vm.runInContext("renderConversationMessages($('task-chat-messages'),reasoningFixture)",ctx);
assert.equal(document.querySelector('#task-chat-messages .task-thinking'),null,'text-part reasoning does not create a final-answer disclosure');
assert.ok(document.querySelector('#task-chat-messages .task-assistant > article'),'the final report renders directly');
assert.match(document.querySelector('#task-chat-messages .task-assistant article').textContent,/Part 3/);

ctx.antmlFixture=[{info:{id:'antml-final',role:'assistant',finish:'stop',time:{completed:1}},parts:[{type:'text',text:'Verification results:\n\n1. **Release confirmed.**\n\n<atem:function_calls>\n<atem:invoke name="bash">\n<atem:parameter name="command">echo hi</atem:parameter>\n</atem:invoke>\n</atem:function_calls>'}]}];
vm.runInContext("renderConversationMessages($('task-chat-messages'),antmlFixture)",ctx);
assert.equal(document.querySelector('#task-chat-messages .task-tool-call'),null,'AntML does not create a new final-answer disclosure');
assert.ok(document.querySelector('#task-chat-messages .task-assistant > article'),'the AntML-containing response still renders directly');
assert.match(document.querySelector('#task-chat-messages .task-assistant article').textContent,/Release confirmed/);

ctx.longFixture=[{info:{id:'long-final',role:'assistant',finish:'stop',time:{completed:1}},parts:[{type:'text',text:'# Long report\n\n'+('Readable finding. '.repeat(200))}]}];
vm.runInContext("renderConversationMessages($('task-chat-messages'),longFixture)",ctx);
assert.equal(document.querySelector('#task-chat-messages .task-long-result'),null,'long reports are not collapsed');
assert.equal(document.querySelector('#task-chat-messages .task-tools'),null,'the final answer is not folded into the activity pill');
assert.match(document.querySelector('#task-chat-messages .task-assistant article').textContent,/Readable finding/);
console.log('Scheduled results remain expanded; step activity pills are preserved.');

(async()=>{await vm.runInContext("scheduleAction('run_now','test')",ctx);assert.equal(writes[0].action,'run_now');assert.equal(document.querySelector('#schedule-error').textContent,'Already queued.');assert.equal(document.querySelector('#schedule-error').hidden,false);
 await vm.runInContext("openTaskCompact(scheduleData.tasks[0])",ctx);
 assert.equal(document.getElementById('task-compact-dialog').open,true,'the menu opens a confirmation dialog instead of compacting');
 assert.equal(document.getElementById('task-compact-name').textContent,ctx.fixture.tasks[0].title);
 await document.getElementById('task-compact-form').onsubmit({preventDefault(){}});
 const compacted=writes.find(w=>w.action==='compact');assert.ok(compacted,'confirming posts a compact action for this task');assert.equal(compacted.id,'test');assert.equal(compacted.request_id,'test-request');
 assert.equal(document.getElementById('task-compact-dialog').open,true,'failed compaction keeps the dialog open with the error');
 assert.equal(document.getElementById('task-compact-error').textContent,'Already queued.');
 document.getElementById('task-compact-cancel').onclick();assert.equal(document.getElementById('task-compact-dialog').open,false);
 ctx.chatFixture.turns=[];vm.runInContext("renderTaskChat(chatFixture)",ctx);
 const beforeSlash=writes.length;document.getElementById('task-chat-input').value='/compact';
 await document.getElementById('task-chat-form').onsubmit({preventDefault(){}});
 assert.ok(writes.slice(beforeSlash).find(w=>w.action==='compact'),'typing /compact compacts instead of sending a prompt');
 assert.equal(writes.slice(beforeSlash).some(w=>w.action==='reply'),false);
 assert.equal(document.getElementById('task-chat-error').textContent,'Already queued.');
 // DSH runner: card line, compact gated, editor sync.
 ctx.fixture.tasks[0].runner='dsh';ctx.fixture.tasks[0].model='dsv411214';ctx.fixture.runs[0].state='succeeded';
 vm.runInContext('renderSchedules()',ctx);
 assert.match(document.querySelector('#schedule-list').textContent,/Runs in the DSH web harness/);
 assert.match(document.querySelector('#schedule-list').textContent,/DeepSeek 1214/);
 assert.equal(document.querySelector('#schedule-list .task-menu-options button:nth-child(2)').disabled,true,'compact is unavailable for DSH tasks');
 // linkedom select elements expose no settable .value; shadow it with a data shim for editor tests.
 const runnerSelect=document.getElementById('task-runner');let shimRunner='opencode';
 Object.defineProperty(runnerSelect,'value',{get:()=>shimRunner,set:v=>{shimRunner=v;},configurable:true});
 const modelSelect=document.getElementById('task-model');let shimModel='dsv411214';
 Object.defineProperty(modelSelect,'value',{get:()=>shimModel,set:v=>{shimModel=v;},configurable:true});
 vm.runInContext('openTaskEditor(fixture.tasks[0])',ctx);
 assert.equal(document.getElementById('task-runner').value,'dsh');
 assert.equal(document.querySelector('#task-model option[value="dsv411214"]').hidden,false,'dsv411214 is offered for DSH tasks');
 assert.equal(document.getElementById('task-model-label').textContent,'Model for this task');
 document.getElementById('task-runner').value='opencode';vm.runInContext('syncTaskModelFields()',ctx);
 assert.equal(document.querySelector('#task-model option[value="dsv411214"]').hidden,true,'dsv411214 is hidden for OpenCode tasks');
 assert.equal(document.getElementById('task-model').value,'muse','a dsv411214 selection falls back to Muse Glimmer for OpenCode');
 console.log('Scheduled Tasks UI passed: task cards, safe messages, tools, busy composer, stop control, compaction confirmation, slash compaction, failed-action feedback, DSH runner card and editor.');})().catch(e=>{console.error(e);process.exitCode=1});
