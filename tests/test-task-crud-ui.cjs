const {APP,SETTINGS}=require('./under-test.cjs');
const fs=require('fs'),vm=require('vm'),assert=require('assert/strict');
const {document}=require('linkedom').parseHTML(fs.readFileSync(APP+'/phone-control.html','utf8'));
for(const select of document.querySelectorAll('select'))Object.defineProperty(select,'value',{value:select.querySelector('option')?.value||'',writable:true});
for(const dialog of document.querySelectorAll('dialog')){dialog.showModal=()=>dialog.open=true;dialog.close=()=>dialog.open=false;}
for(const node of document.querySelectorAll('*'))node.scrollIntoView=()=>{};
const saved=new Map(),tasks=new Map(),writes=[];let serial=0,loseReply=false,fail=false;
const ctx=vm.createContext({SETTINGS,document,$:id=>document.getElementById(id),location:{hostname:'localhost'},sessionStorage:{getItem:k=>saved.get(k)||null,setItem:(k,v)=>saved.set(k,v),removeItem:k=>saved.delete(k)},
 metricNode(tag,text,css){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(css)n.className=css;return n},
 showView(){},renderArtifactMarkdown(){return document.createElement('article')},setTimeout(){},clearTimeout(){},AbortSignal,uuid:()=>`request-${++serial}`,
 fetch:async(path,options)=>{
  if(path==='/api/status')return {ok:true,json:async()=>({csrf:'token'})};
  if(!options?.method)return {ok:true,json:async()=>({tasks:[...tasks.values()],runs:[],timezone:'UTC',default_directory:'C:\\Projects'})};
  const body=JSON.parse(options.body);writes.push(body);
  if(fail)return {ok:false,json:async()=>({error:'Choose an existing folder.'})};
  if(body.action==='delete'){tasks.delete(body.id);return {ok:true,json:async()=>({deleted:true})};}
  const id=body.id||body.request_id;const task={...body,id,revision:(tasks.get(id)?.revision||0)+1,next_due:2000000000};tasks.set(id,task);
  if(loseReply){loseReply=false;throw Error('Lost response after save');}
  return {ok:true,json:async()=>task};
 }
});
vm.runInContext(fs.readFileSync(APP+'/phone-schedules.js','utf8'),ctx);
const value=(id,v)=>document.getElementById(id).value=v;
async function run(){
 vm.runInContext('openTaskEditor()',ctx);
 for(const [mode,days,label] of [['daily',null,'Every day'],['weekdays',[0,1,2,3,4],'Weekdays'],['weekends',[5,6],'Weekends']]){
  value('task-frequency',mode);vm.runInContext('taskScheduleFields()',ctx);
  const payload=JSON.parse(vm.runInContext('JSON.stringify(taskFormPayload())',ctx));
  assert.equal(payload.schedule.type,days?'weekly':'daily');if(days)assert.deepEqual(payload.schedule.days,days);
  ctx.savedSchedule=payload.schedule;assert.match(vm.runInContext('scheduleDescription(savedSchedule)',ctx),new RegExp('^'+label));
  ctx.editFixture={...payload,id:'fixture',schedule:payload.schedule};vm.runInContext('openTaskEditor(editFixture)',ctx);assert.equal(document.getElementById('task-frequency').value,mode);
 }
 ctx.savedSchedule={type:'weekly',days:[6,1,3],time:'09:00'};assert.match(vm.runInContext('scheduleDescription(savedSchedule)',ctx),/^Tue, Thu, Sun/);
 vm.runInContext('closeTaskEditor()',ctx);

 await vm.runInContext('loadSchedules()',ctx);
 vm.runInContext('openTaskEditor()',ctx);assert.equal(document.getElementById('task-directory').value,'C:\\Projects');
 value('task-title','Daily summary');value('task-prompt','Review today’s work');
 vm.runInContext('closeTaskEditor()',ctx);assert.equal(writes.length,0,'Cancel must perform no mutation');assert.equal(tasks.size,0);
 vm.runInContext('openTaskEditor()',ctx);value('task-title','Daily summary');value('task-prompt','Review today’s work');value('task-frequency','weekly');
 vm.runInContext('taskScheduleFields()',ctx);for(const d of document.querySelectorAll('[name="task-day"]'))d.checked=false;
 assert.throws(()=>vm.runInContext('taskFormPayload()',ctx),/at least one/);
 document.querySelector('[name="task-day"][value="2"]').checked=true;
 document.getElementById('task-enabled').checked=false;
 loseReply=true;await document.getElementById('task-editor-form').onsubmit({preventDefault(){}});
 assert.equal(tasks.size,1);assert.equal(document.getElementById('task-editor').open,true);assert.match(document.getElementById('task-editor-error').textContent,/Lost response/);
 await document.getElementById('task-editor-form').onsubmit({preventDefault(){}});
 assert.equal(tasks.size,1,'Retry must retain the create request ID');assert.equal(writes[0].request_id,writes[1].request_id);assert.deepEqual(writes[1].schedule.days,[2]);assert.equal(writes[1].enabled,false);
 assert.equal(document.getElementById('task-editor').open,false);
 ctx.task=[...tasks.values()][0];vm.runInContext('openTaskEditor(task)',ctx);value('task-title','Updated summary');value('task-frequency','interval');value('task-minutes','15');vm.runInContext('taskScheduleFields()',ctx);
 fail=true;await document.getElementById('task-editor-form').onsubmit({preventDefault(){}});assert.equal(document.getElementById('task-title').value,'Updated summary');assert.equal(document.getElementById('task-editor').open,true);
 fail=false;await document.getElementById('task-editor-form').onsubmit({preventDefault(){}});assert.equal(tasks.size,1);assert.equal(writes.at(-1).action,'update');assert.equal(writes.at(-1).expected_revision,ctx.task.revision);assert.equal(writes.at(-1).schedule.minutes,15);
 ctx.task=[...tasks.values()][0];vm.runInContext('openTaskDelete(task)',ctx);document.getElementById('task-delete-cancel').onclick();assert.equal(tasks.size,1);
 vm.runInContext('openTaskDelete(task)',ctx);await document.getElementById('task-delete-form').onsubmit({preventDefault(){}});assert.equal(tasks.size,0);assert.equal(writes.at(-1).confirmation,'delete-task-and-chat');assert.equal(document.getElementById('task-delete-dialog').open,false);
 assert.equal(document.querySelector('#schedule-chat'),null,'Creation must not redirect to OpenCode');
 console.log('Task CRUD UI passed: cancel, weekly validation, paused creation, ambiguous retry deduplication, edit/revision, visible validation errors, delete confirmation/cancel, and confirmed deletion.');
}
run().catch(e=>{console.error(e);process.exitCode=1});
