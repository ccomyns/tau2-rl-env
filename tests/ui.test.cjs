const {test}=require('node:test');
const assert=require('node:assert/strict');
const {JSDOM}=require('jsdom');
const fs=require('node:fs');
const {execFileSync}=require('node:child_process');
const benchmark=JSON.parse(execFileSync('python3',['-c','import json; from dashboard.benchmark import Benchmark; print(json.dumps(Benchmark().catalog()))'],{encoding:'utf8'}));
const tasks=JSON.parse(fs.readFileSync('tau2-bench/data/tau2/domains/telecom/tasks.json'));
const source=fs.readFileSync('dashboard/static/app.js','utf8');
const html=fs.readFileSync('dashboard/static/index.html','utf8');
async function app(page,ready=false,options={}){
 const dom=new JSDOM(html,{url:'http://127.0.0.1:8765/'+page,runScripts:'outside-only'});
 const w=dom.window;w.setInterval=()=>0;w.HTMLElement.prototype.scrollIntoView=()=>{};
 w.HTMLDialogElement.prototype.showModal=function(){this.open=true;};w.HTMLDialogElement.prototype.close=function(){this.open=false;};
 const requests=[];
 const job={id:'abcdef123456',status:'running',created_at:'2026-11-16T12:00:00Z',pod_id:'test-pod',pod_terminated:false,config:{task_ids:[benchmark.tasks[0].id],trials:1,seed:300,user_model:'gpt-6-luna'},summary:{completed:0,errors:0,passed:0,success_rate:null,tokens_per_second:null,tool_calls:0},results:[]};
 w.fetch=async(url,requestOptions)=>{
  requests.push({url,options:requestOptions});let value;
  if(url==='/api/benchmark')value=benchmark;
  else if(url==='/api/config')value={user_model:'gpt-6-luna',user_models:{'gpt-6-luna':'GPT-6 Luna','gpt-4.1-2025-04-14':'GPT-4.1'},ready,runpod_key:ready,openai_key:ready,python_available:true,hf_token:false,gpus:['NVIDIA RTX A6000'],image:'vllm/vllm-openai:latest'};
  else if(url==='/api/jobs'&&requestOptions?.method==='POST')value=job;
  else if(url==='/api/jobs')value=options.history?[job]:[];
  else if(url==='/api/jobs/'+job.id)value=job;
  else if(url.startsWith('/api/task?')){const id=new URL(url,w.location).searchParams.get('id');value={...tasks.find(t=>t.id===id),...benchmark.tasks.find(t=>t.id===id)};}
  else throw Error('Unexpected URL '+url);
  if(url==='/api/jobs'&&requestOptions?.method==='POST'&&options.launchError)return {ok:false,json:async()=>({error:options.launchError})};
  return {ok:true,json:async()=>value};
 };
 w.eval(source);await new Promise(r=>setImmediate(r));return {dom,w,d:w.document,requests};
}
test('explorer renders true counts, toggles train, and opens golden actions',async()=>{
 const {dom,d}=await app('benchmarks');
 assert.equal(d.querySelectorAll('[data-fault]').length,19);
 assert.equal(d.querySelectorAll('tbody tr').length,40);
 d.querySelector('[data-task]').click();await new Promise(r=>setImmediate(r));
 assert.equal(d.querySelector('dialog').open,true);
 assert.equal(d.querySelectorAll('.steps .step').length,9);
 assert.match(d.querySelector('dialog').textContent,/Golden trajectory/);
 d.querySelector('#close').click();
 d.querySelector('[data-split="train"]').click();assert.equal(d.querySelectorAll('tbody tr').length,74);
 dom.window.close();
});
test('fault, issue, persona, and search filters work together and reset',async()=>{
 const {dom,w,d}=await app('benchmarks');
 d.querySelector('[data-fault="airplane_mode_on"]').click();
 const expected=benchmark.tasks.filter(t=>t.splits.includes('test')&&t.faults.includes('airplane_mode_on')).length;
 assert.equal(d.querySelectorAll('tbody tr').length,expected);
 d.querySelector('[data-issue="mms_issue"]').click();
 d.querySelector('#persona-filter').value='Hard';d.querySelector('#persona-filter').dispatchEvent(new w.Event('change'));
 assert.equal(d.querySelectorAll('tbody tr').length,benchmark.tasks.filter(t=>t.splits.includes('test')&&t.faults.includes('airplane_mode_on')&&t.issue==='mms_issue'&&t.persona==='Hard').length);
 d.querySelector('#task-search').value='unfindable';d.querySelector('#task-search').dispatchEvent(new w.Event('input'));
 assert.match(d.querySelector('#task-table').textContent,/No matching tasks/);
 d.querySelector('#clear-filters').click();assert.equal(d.querySelectorAll('tbody tr').length,40);
 dom.window.close();
});
test('launch page has only the requested panels and defers setup checks to launch',async()=>{
 const {dom,d}=await app('jobs');
 assert.equal(d.querySelector('#launch').disabled,false);
 assert.equal(d.querySelector('h1').textContent,'LAUNCH A JOB');
 assert.equal(d.querySelectorAll('#app .panel').length,2);
 assert.equal(d.querySelector('#app .stats'),null);
 assert.equal(d.querySelector('header'),null);
 assert.doesNotMatch(d.body.textContent,/Environment readiness|From a run to an answer/);
 assert.equal(d.querySelector('a[href="/jobs/past"]').textContent,'PAST JOBS');
 assert.equal(d.querySelector('[name=task_count]').value,'40');
 assert.equal(d.querySelector('[name=user_model]').value,'gpt-6-luna');
 assert.equal(d.querySelector('#job-list'),null);dom.window.close();
});
test('trace includes errors, timing, reference labels, and escaped tool output',async()=>{
 const {dom,w,d}=await app('jobs/abcdef123456',true);
 w.showResult({task_id:benchmark.tasks[0].id,trial:0,events:[{kind:'tool',name:'inspect',requestor:'assistant',id:'t1',arguments:{id:'x'},output:'<script>alert(1)</script>',error:true,reference_status:'unscored',timestamp:'2026-11-16T12:00:00Z',offset_seconds:2,duration_seconds:0.005}]});
 assert.match(d.querySelector('dialog').textContent,/Execution error/);
 assert.match(d.querySelector('dialog').textContent,/5 ms/);
 assert.match(d.querySelector('dialog').textContent,/Unscored call/);
 assert.equal(d.querySelector('dialog script'),null);dom.window.close();
});

test('successful launch posts settings once and navigates to its monitoring URL',async()=>{
 const {dom,w,d,requests}=await app('jobs',true);
 d.querySelector('[name=task_count]').value='1';
 const form=d.querySelector('#launch-form');
 form.dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));
 form.dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));
 await new Promise(r=>setImmediate(r));
 assert.equal(w.location.pathname,'/jobs/abcdef123456');
 assert.equal(d.querySelector('h1').textContent,'MONITOR JOB');
 assert.ok(d.querySelector('#cancel-job'));
 assert.equal(d.querySelector('#launch-form'),null);
 const posts=requests.filter(r=>r.options?.method==='POST');
 assert.equal(posts.length,1);
 const body=JSON.parse(posts[0].options.body);
 assert.equal(body.task_count,1);assert.equal(body.user_model,'gpt-6-luna');assert.equal(body.seed,300);
 dom.window.close();
});
test('launch failures stay in the form and allow correction and retry',async()=>{
 const {dom,w,d}=await app('jobs',false,{launchError:'Set RUNPOD_API_KEY in .env'});
 d.querySelector('#launch-form').dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));
 await new Promise(r=>setImmediate(r));
 assert.equal(w.location.pathname,'/jobs');
 assert.match(d.querySelector('#launch-error').textContent,/RUNPOD_API_KEY/);
 assert.equal(d.querySelector('#launch').disabled,false);dom.window.close();
});
test('past jobs links open monitoring and a direct monitoring URL loads independently',async()=>{
 const {dom,w,d}=await app('jobs/past',true,{history:true});
 assert.equal(d.querySelector('h1').textContent,'PAST JOBS');
 assert.equal(d.querySelector('#launch-form'),null);
 d.querySelector('a[href="/jobs/abcdef123456"]').click();
 await new Promise(r=>setImmediate(r));
 assert.equal(w.location.pathname,'/jobs/abcdef123456');
 assert.ok(d.querySelector('#job-detail'));dom.window.close();
 const direct=await app('jobs/abcdef123456',true);
 assert.ok(direct.d.querySelector('#export'));assert.ok(direct.d.querySelector('#cancel-job'));
 direct.dom.window.close();
});

for(const selection of ['property_mgmt','property_history','damage_authority','property_all']) test(selection+' submits the selected tasks and one trial',async()=>{
 const {dom,w,d,requests}=await app('jobs',true);
 const domain=d.querySelector('[name=domain]');
 domain.value=selection;
 domain.dispatchEvent(new w.Event('change'));
 const count=selection==='property_all'?JSON.parse(fs.readFileSync('property_management/split_tasks.json')).base.length:2;
 assert.equal(d.querySelector('[name=task_count]').value,String(count));
 assert.equal(d.querySelector('[name=trials]').readOnly,true);
 d.querySelector('#launch-form').dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));
 const post=requests.find(r=>r.options?.method==='POST');
 const body=JSON.parse(post.options.body);
 assert.equal(body.domain,'property_mgmt');
 if(selection==='damage_authority')assert.equal(body.split,'damage_authority');
 if(selection==='property_history')assert.equal(body.split,'repair_history');
 if(selection==='property_all')assert.equal(body.split,'base');
 assert.equal(body.task_count,count);
 assert.equal(body.trials,1);
 await new Promise(r=>setImmediate(r));
 dom.window.close();
});

test('property result shows communication checks and its saved task specification',async()=>{
 const {dom,w,d}=await app('jobs/abcdef123456',true);
 const task=JSON.parse(fs.readFileSync('property_management/tasks.json'))[0];
 w.showResult({task_id:task.id,task_spec:task,trial:0,events:[],simulation:{reward_info:{
  reward:0,reward_breakdown:{DB:1,COMMUNICATE:0},db_check:{db_match:true},
  communicate_checks:[{info:'9:00 AM',met:false}]
 }}});
 const drawer=d.querySelector('dialog');
 assert.match(drawer.textContent,/Database matched/);
 assert.match(drawer.textContent,/9:00 AM Failed/);
 d.querySelector('#reference-from-result').click();
 assert.match(drawer.textContent,/add_reporter_to_ticket/);
 dom.window.close();
});
