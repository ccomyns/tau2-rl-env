const $ = s => document.querySelector(s);
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const pretty = v => esc(JSON.stringify(v, null, 2));
const human = v => String(v).replaceAll('_', ' ');
const number = (v, digits=1) => v == null ? '—' : Number(v).toLocaleString(undefined,{maximumFractionDigits:digits});
const pct = v => v == null ? '—' : number(v*100) + '%';
const badge = (text, kind='') => `<span class="pill ${kind}">${esc(text)}</span>`;
const issueBadge = t => badge(t.issue_label, t.issue==='mms_issue'?'purple':t.issue==='service_issue'?'blue':'');
const stateBadge = s => badge(human(s), ['failed','interrupted','completed_with_errors'].includes(s)?'red':s==='completed'?'':'gray');
const isActive = s => ['queued','provisioning','warming','running','cancelling','cleaning'].includes(s);
let benchmark, config, jobs=[], selectedJob=null, selectedResult=null, selectedTask=null;
let split='test', issue='', fault='', persona='', search='';
let taskRows=[];
let page='jobs', routeVersion=0, polling=false;
function route(){
 const path=location.pathname;
 if(path==='/benchmarks')return {page:'benchmarks'};
 if(path==='/jobs/past')return {page:'past'};
 const match=path.match(/^\/jobs\/([0-9a-f]{12})$/);
 return match?{page:'monitor',id:match[1]}:{page:'jobs'};
}
async function navigate(path){history.pushState({},'',path);await renderRoute();}
async function api(path, body) {
 const r=await fetch(path,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 const data=await r.json(); if(!r.ok) throw Error(data.error || 'Request failed');return data;
}
function toast(text) {$('#toast').textContent=text;$('#toast').classList.add('visible');setTimeout(()=>$('#toast').classList.remove('visible'),6500);}
function stat(label,value,note){return `<div class="stat"><div class="label">${label}</div><strong>${value}</strong><small>${note}</small></div>`;}
function modal(content){$('#drawer-content').innerHTML=content;if(!$('#drawer').open)$('#drawer').showModal();$('#close').onclick=()=>$('#drawer').close();}
function modalTop(title,subtitle){return `<div class="drawer-top"><div><div class="eyebrow">${subtitle}</div><h2>${esc(title)}</h2></div><button class="close" id="close" aria-label="Close details">×</button></div>`;}
function jsonDetail(title,data){return `<details><summary>${esc(title)}</summary><pre>${pretty(data)}</pre></details>`;}
function taskLabel(t){return `${t.issue_label} · ${t.faults.length} fault${t.faults.length===1?'':'s'}`;}
// Counts must equal the split sizes in property_management/split_tasks.json; tests/test_dashboard.py checks this.
const propertySelections = {
 property_all: {split:'base', label:'all tasks', count:25},
 property_mgmt: {split:'roommates', label:'roommate pilot', count:2},
 property_history: {split:'repair_history', label:'repair history', count:2},
 damage_authority: {split:'damage_authority', label:'damage authorization', count:2},
 occupant_authority: {split:'occupant_authority', label:'occupant authority', count:2},
 unit_authority: {split:'unit_authority', label:'wrong unit', count:1},
 emergencies: {split:'emergencies', label:'emergency triage', count:2},
 alterations: {split:'alterations', label:'alteration requests', count:2},
 scheduling: {split:'scheduling', label:'scheduling', count:4},
 building_incidents: {split:'building_incidents', label:'building incidents', count:2},
 fees: {split:'fees', label:'late-fee waivers', count:2},
 pets: {split:'pets', label:'pet requests', count:2},
 lease_exit: {split:'lease_exit', label:'early termination and deposit', count:2},
 multi_request: {split:'multi_request', label:'multi-request call', count:1}
};
function propertyRunLabel(split){
 const selection=Object.values(propertySelections).find(s=>s.split===split);
 return 'Property management · '+(selection?.label||'roommate pilot');
}
function renderJobs(){
 $('#app').innerHTML=`
 <div class="page-head"><h1>LAUNCH A JOB</h1><a class="button" href="/jobs/past">PAST JOBS</a></div>
 <div class="two-col launch-layout">
  <section class="panel">
   <div class="panel-head"><h2>Launch an Evaluation</h2></div>
   <form id="launch-form" class="panel-body">
    <div class="form-grid">
     <label>Agent model<input disabled value="Gemma 4 E4B"></label>
     <label>Benchmark<select name="domain"><option value="telecom">Telecom / test</option>${Object.entries(propertySelections).map(([id,s])=>`<option value="${id}">Property management / ${s.label}</option>`).join('')}</select></label>
     <label>Customer simulator<select name="user_model">${Object.entries(config.user_models).map(([id,label])=>`<option value="${esc(id)}" ${id===config.user_model?'selected':''}>${esc(label)}</option>`).join('')}</select></label>
     <label>GPU<select name="gpu">${config.gpus.map(g=>`<option>${esc(g)}</option>`).join('')}</select></label>
     <label>Evaluation size<select name="task_count"><option value="40">Full test split · 40 tasks</option><option value="1">Smoke test · first task</option><option value="5">First 5 test tasks</option></select></label>
     <label>Trials per task<input type="number" name="trials" min="1" max="10" value="1" required></label>
    </div>
    <details class="advanced-settings"><summary>Advanced settings</summary><div class="form-grid">
     <label>Random seed<input type="number" name="seed" min="0" max="2147483647" value="300" required></label>
     <label>Temperature<input name="temperature" type="number" min="0" max="2" step="0.1" value="0" required></label>
     <label>Output token limit<input name="max_tokens" type="number" min="256" max="8192" value="4096" required></label>
     <label>Maximum turns<input name="max_steps" type="number" min="10" max="500" value="200" required></label>
     <label>Job time limit (hours)<input name="timeout_hours" type="number" min="1" max="11" value="6" required></label>
     <label class="checkbox"><input name="thinking" type="checkbox"> Enable thinking</label>
    </div></details>
    <div class="launch-footer"><p>Uses paid RunPod compute and OpenAI requests. The GPU is terminated after the job.</p><button class="button primary" id="launch">Launch Evaluation</button></div>
    <div id="launch-error" role="alert"></div>
   </form>
  </section>
  <section class="panel run-contract">
   <div class="panel-head"><h2>Run Contract</h2></div>
   <div class="panel-body">
    <div class="config-line"><span>Customer simulator</span><code id="simulator-label">${esc(config.user_model)}</code></div>
    <div class="config-line"><span>Agent access</span>Support tools + policy</div>
    <div class="config-line"><span>Caller tools</span><span id="caller-tools">Simulated device</span></div>
    <div class="config-line"><span>Scoring</span><span id="scoring-label">τ² environment assertions</span></div>
    <div class="config-line"><span>Serving image</span><code>${esc(config.image)}</code></div>
    <p class="help">Runs on RunPod and saves results to S3. Wait for the remote handoff before closing your laptop.</p>
   </div>
  </section>
 </div>`;
 const size=$('[name=task_count]'), trials=$('[name=trials]');
 const telecomOptions=size.innerHTML;
 $('[name=domain]').onchange=e=>{
  const property=propertySelections[e.target.value];
  size.innerHTML=property?`<option value="${property.count}">${property.count} tasks</option>`:telecomOptions;
  trials.readOnly=Boolean(property);
  trials.value='1';
  $('#caller-tools').textContent=property?'None':'Simulated device';
  $('#scoring-label').textContent=property?'Database outcomes, communication and judged policy assertions':'τ² environment assertions';
 };
 $('#launch-form').onsubmit=async e=>{
  e.preventDefault();
  const button=e.target.querySelector('#launch');
  if(button.disabled)return;
  const values=Object.fromEntries(new FormData(e.target));
  const selection=propertySelections[values.domain];
  if(selection){values.domain='property_mgmt';values.split=selection.split;}
  for(const key of ['task_count','trials','seed','temperature','max_tokens','max_steps','timeout_hours'])values[key]=Number(values[key]);
  values.thinking=e.target.elements.namedItem('thinking').checked;
  button.disabled=true;button.textContent='Launching…';$('#launch-error').textContent='';
  try{
   const j=await api('/api/jobs',values);
   await navigate('/jobs/'+j.id);
  }catch(err){
   if(button.isConnected){
    $('#launch-error').innerHTML=`<div class="callout error">${esc(err.message)}</div>`;
    button.disabled=false;button.textContent='Launch Evaluation';
   }else toast(err.message);
  }
 };
 $('[name=user_model]').onchange=e=>{$('#simulator-label').textContent=e.target.value;};
}
function renderPastJobs(){
 $('#app').innerHTML='<div class="page-head"><h1>PAST JOBS</h1><a class="button" href="/jobs">LAUNCH A JOB</a></div><section class="panel"><div id="job-list"></div></section>';
 renderJobList();
}
function renderJobList(){
 if(!jobs.length){$('#job-list').innerHTML='<div class="empty"><p>No jobs yet.</p><a class="button" href="/jobs">Launch a job</a></div>';return;}
 $('#job-list').innerHTML=`<div class="table-scroll"><table><thead><tr><th>Job</th><th>Status</th><th>Progress</th><th>Success</th><th>Agent tok/s</th><th>Simulator / started</th></tr></thead><tbody>${jobs.map(j=>`<tr class="clickable" data-job="${j.id}"><td><a class="task-open" href="/jobs/${j.id}">Gemma 4 E4B · ${j.config.domain==='property_mgmt'?'Property management':'Telecom'} <div class="subtext mono">${j.id}</div></a></td><td>${stateBadge(j.status)}${j.cleanup_error?badge('GPU cleanup needed','red'):''}</td><td>${j.summary.completed+j.summary.errors} / ${j.config.task_ids.length*j.config.trials}</td><td>${pct(j.summary.success_rate)}</td><td>${number(j.summary.tokens_per_second)}</td><td><code>${esc(j.config.user_model)}</code><div class="subtext">${esc(new Date(j.created_at).toLocaleString())}</div></td></tr>`).join('')}</tbody></table></div>`;
 document.querySelectorAll('[data-job]').forEach(el=>el.onclick=e=>{if(e.target.closest('a'))return;navigate('/jobs/'+el.dataset.job).catch(err=>toast(err.message));});
}
async function refreshJobs(){
 const version=routeVersion;
 if(page==='past'){const result=await api('/api/jobs');if(version!==routeVersion)return;jobs=result;renderJobList();}
 else if(page==='monitor'&&selectedJob)await openJob(selectedJob);
}
async function openJob(id){
 const version=routeVersion;
 const j=await api('/api/jobs/'+id);if(selectedJob!==id||page!=='monitor'||version!==routeVersion)return;
 const s=j.summary,total=j.config.task_ids.length*j.config.trials;
 $('#job-detail').innerHTML=`<div class="panel"><div class="panel-head"><div><h2>Run ${esc(id)}</h2><p>${j.config.domain==='property_mgmt'?propertyRunLabel(j.config.split):j.config.task_ids.length===40?'Full telecom test split':'Test subset · '+j.config.task_ids.length+' tasks'} · ${j.config.trials} trial(s) · seed ${j.config.seed}</p></div><div class="detail-actions"><button class="button" id="export">↓ Export JSON</button>${isActive(j.status)||(j.pod_id&&!j.pod_terminated)?`<button class="button" id="cancel-job">${isActive(j.status)?'Cancel job':'Terminate owned GPU'}</button>`:''}</div></div><div class="job-metrics"><div>${stateBadge(j.status)}<small>Run status</small></div><div><strong>${s.passed}/${s.completed}</strong><small>Tasks passed / scored</small></div><div><strong>${number(s.tokens_per_second)}</strong><small>Agent output tok/s · end to end</small></div><div><strong>${s.errors}</strong><small>Rollout errors</small></div><div><strong>${s.tool_calls}</strong><small>Executed tool calls · both roles</small></div></div><div class="state-note">${j.pod_id?'RunPod '+esc(j.pod_id)+' · '+(j.pod_terminated?'GPU terminated':'GPU allocated'):'No GPU ID recorded'} · ${s.completed+s.errors}/${total} rollouts finished. Throughput = agent output tokens ÷ measured agent request time (includes prefill and network; not pure decode speed).</div>${j.sync_error?`<div class="results-error">${esc(j.sync_error)}</div>`:''}${j.error?`<div class="results-error">${esc(j.error)}</div>`:''}${j.cleanup_error?`<div class="results-error">${esc(j.cleanup_error)}</div>`:''}${j.active?`<div class="state-note">In progress: ${esc(j.active.task_id)}<br>${j.active.events.length} recorded events <button class="button" id="live-trace">Inspect live trace</button></div>`:''}<div class="table-scroll"><table><thead><tr><th>Task / trial</th><th>Outcome</th><th>Elapsed</th><th>Agent tok/s</th><th>Trace</th></tr></thead><tbody>${j.results.map((r,i)=>{const t=benchmark.tasks.find(t=>t.id===r.task_id);const g=r.events.filter(e=>e.kind==='generation'&&e.role==='assistant'&&e.completion_tokens!=null&&!e.error);const sec=g.reduce((s,e)=>s+e.duration_seconds,0),tok=g.reduce((s,e)=>s+e.completion_tokens,0);return `<tr><td>${esc(t?taskLabel(t):r.task_id)}<div class="subtext">Trial ${r.trial+1} · ${esc(t?.persona||'')}</div></td><td>${r.error?badge('Error','red'):badge(r.simulation.reward_info.reward===1?'Pass':'Fail',r.simulation.reward_info.reward===1?'':'red')}</td><td>${number(r.duration_seconds)} s</td><td>${number(sec?tok/sec:null)}</td><td><button class="button" data-result="${i}">Explore trace →</button></td></tr>`;}).join('')}</tbody></table></div>${!j.results.length?'<div class="empty"><p>Results appear here as each rollout finishes.</p></div>':''}<div class="panel-body">${jsonDetail('Reproducibility manifest',j.config)}</div></div>`;
 $('#export').onclick=()=>{const url=URL.createObjectURL(new Blob([JSON.stringify(j,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download='tau2-'+id+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);};
 if($('#cancel-job'))$('#cancel-job').onclick=async()=>{try{await api('/api/jobs/'+id+'/cancel',{});await refreshJobs();}catch(e){toast(e.message);}};
 document.querySelectorAll('[data-result]').forEach(el=>el.onclick=()=>showResult(j.results[Number(el.dataset.result)]));
 if($('#live-trace'))$('#live-trace').onclick=()=>showResult({...j.active,live:true});

}
function showResult(r){
 selectedResult=r;const t=benchmark.tasks.find(t=>t.id===r.task_id);
 const reward=r.simulation?.reward_info;
 modal(modalTop(t?taskLabel(t):'Rollout trace',`Trial ${r.trial+1} / ${r.live?'Live trace':'Execution trace'}`)+`<div class="drawer-body"><p class="mono">${esc(r.task_id)}</p><div class="chips">${t?issueBadge(t):''}${reward?badge(reward.reward===1?'Task passed':'Task failed',reward.reward===1?'':'red'):badge(r.live?'In progress':'Rollout error','gray')}</div>${r.error?`<div class="callout error">${esc(r.error)}</div>`:''}<div class="callout">Tool labels separate execution errors, reference matches, argument mismatches, and unscored diagnostic calls. A call outside the reference can still be valid. The task’s reward criteria determine success.</div>${reward?rewardHTML(reward):''}<div class="section-line"><h3>Conversation & tool timeline</h3><button class="button" id="reference-from-result">View golden actions</button></div><div class="timeline">${r.events.map(eventHTML).join('')||'<p>No events recorded yet.</p>'}</div>${r.simulation?jsonDetail('Full benchmark trajectory',r.simulation):''}</div>`);
 $('#reference-from-result').onclick=()=>{
  if(!r.task_spec)return showTask(r.task_id);
  modal(modalTop(human(r.task_id),'Property management / Task detail')+`<div class="drawer-body"><p>${esc(r.task_spec.description.purpose)}</p>${jsonDetail('Caller instructions',r.task_spec.user_scenario)}${jsonDetail('Reference actions',r.task_spec.evaluation_criteria.actions)}${jsonDetail('Success criteria',r.task_spec.evaluation_criteria)}</div>`);
 };
}
function rewardHTML(reward){
 return `${reward.communicate_checks?.length?(reward.nl_assertions?.length?'<h3>Caller communication</h3>':'<h3>Appointment communication</h3>')+reward.communicate_checks.map(c=>`<p>${esc(c.info)} ${badge(c.met?'Passed':'Failed',c.met?'':'red')}</p>`).join(''):''}${(reward.nl_assertions||[]).map(c=>`<p>${esc(c.nl_assertion)} ${badge(c.met?'Passed':'Failed',c.met?'':'red')}<br>${esc(c.justification)}</p>`).join('')}<h3>Final-state checks</h3>${reward.reward_breakdown?.DB!=null?badge(reward.db_check?.db_match?'Database matched':'Database mismatch',reward.db_check?.db_match?'':'red'):''}${(reward.env_assertions||[]).map(check=>`<div class="step"><div class="step-body"><div class="step-title"><code>${esc(check.env_assertion.func_name)}</code>${badge(check.met?'Passed':'Failed',check.met?'':'red')}</div><pre>${pretty(check.env_assertion.arguments)}</pre></div></div>`).join('')}<h3>Reference action coverage</h3><p class="help">These are the benchmark evaluator’s action checks. They are diagnostic when the reward basis is ENV_ASSERTION.</p>${(reward.action_checks||[]).map(check=>`<div class="step"><div class="step-body"><div class="step-title"><code>${esc(check.action.name)}</code>${badge(check.action_match?'Matched':'Not matched',check.action_match?'':'red')}${badge(check.action.requestor,'gray')}</div><pre>${pretty(check.action.arguments)}</pre></div></div>`).join('')}${jsonDetail('Raw benchmark scoring',reward)}`;
}
function eventHTML(e){
 if(e.kind==='tool'){
  const ref={reference_match:['Reference match',''],argument_mismatch:['Reference arguments differ','red'],unscored:['Unscored call','gray']}[e.reference_status]||['Unscored call','gray'];
  return `<div class="step"><div class="step-body"><div class="step-title"><code>${esc(e.name)}</code>${badge(e.requestor==='assistant'?'Agent tool':'User device tool',e.requestor==='user'?'blue':'')}${badge(e.error?'Execution error':'Executed',e.error?'red':'gray')}<span class="duration">+${number(e.offset_seconds,3)} s · ${number(e.duration_seconds*1000,2)} ms</span></div><div class="chips">${badge(...ref)}</div><div class="subtext">${esc(e.timestamp)} · ${esc(e.id)}</div>${jsonDetail('Arguments',e.arguments)}<details><summary>Tool response</summary><pre>${esc(e.output)}</pre></details></div></div>`;
 }
 return `<div class="step"><div class="step-body"><div class="step-title">${badge(e.role==='assistant'?'Gemma 4 E4B':'User simulator',e.role==='user'?'blue':'')}<span class="duration">+${number(e.offset_seconds,2)} s · ${number(e.duration_seconds,2)} s</span></div><div class="subtext">${esc(e.timestamp)} · ${number(e.completion_tokens,0)} output tokens · ${number(e.tokens_per_second)} tok/s</div>${e.error?`<div class="callout error">${esc(e.error)}</div>`:''}${e.message?.content?`<div class="message">${esc(e.message.content)}</div>`:''}${e.message?.tool_calls?.length?jsonDetail('Requested tool calls',e.message.tool_calls):''}${e.message?jsonDetail('Full model response',e.message):''}</div></div>`;
}
function renderBenchmark(){
 $('#app').innerHTML=`<div class="page-head"><div><div class="eyebrow">Benchmark library / Telecom</div><h1>Inside the benchmark.</h1><p>Understand the issues, inspect the faults, and follow the reference resolution.</p></div><span class="tag">SOURCE · LOCAL CHECKOUT</span></div><section class="panel"><div class="panel-body"><div class="section-line"><div><h2>τ²-bench <span class="inline-note"> / Telecom</span></h2><p class="split-caption">A collaborative support environment. The agent operates the service; the user operates the phone.</p></div><span class="tag">Text · English</span></div><div class="stats">${stat('SERVICE ISSUE TYPES',benchmark.issues.length,'Three support scenarios')}${stat('FAULT TYPES',benchmark.faults.length,'Combinable underlying conditions')}${stat('TEST TASKS',benchmark.counts.test,'Held out for evaluation')}${stat('TRAIN TASKS',benchmark.counts.train,'Available for RL development')}</div><p class="help">Train and test partition the ${benchmark.counts.base}-task base set. The full generated collection contains ${number(benchmark.counts.full,0)} tasks. Classifications below are parsed from the benchmark’s canonical task IDs.</p></div></section><div id="issue-cards" class="issue-cards"></div><section class="panel"><div class="panel-head"><div><h2>Fault taxonomy</h2><p>Choose a fault to find tasks that contain it. Tasks can combine multiple faults.</p></div><button class="button" id="clear-filters">Clear filters</button></div><div class="panel-body"><div class="fault-grid">${benchmark.faults.map(f=>`<button class="fault" data-fault="${esc(f.id)}">${esc(f.name)}</button>`).join('')}</div></div></section><section class="panel"><div class="panel-head"><div><h2>Task explorer</h2><p>Open a task for its scenario, classifications, golden actions, and success criteria.</p></div></div><div class="filter-row"><div class="tabs"><button data-split="test" class="active">Test · 40</button><button data-split="train">Train · 74</button></div><select id="persona-filter" aria-label="Filter persona"><option value="">All personas</option><option>None</option><option>Easy</option><option>Hard</option></select><input class="search" id="task-search" placeholder="Search tasks, faults, or scenarios…" aria-label="Search tasks"></div><div id="task-table"></div></section><p class="help mono">Dataset fingerprint · ${esc(benchmark.sha256.slice(0,24))}…</p>`;
 document.querySelectorAll('[data-fault]').forEach(el=>el.onclick=()=>{fault=fault===el.dataset.fault?'':el.dataset.fault;filterTasks();});
 document.querySelectorAll('[data-split]').forEach(el=>el.onclick=()=>{split=el.dataset.split;filterTasks();});
 $('#persona-filter').onchange=e=>{persona=e.target.value;filterTasks();};
 $('#task-search').oninput=e=>{search=e.target.value.toLowerCase();filterTasks();};
 $('#clear-filters').onclick=()=>{issue=fault=persona=search='';$('#task-search').value='';$('#persona-filter').value='';filterTasks();};filterTasks();
}
function filterTasks(){
 const splitTasks=benchmark.tasks.filter(t=>t.splits.includes(split));
 $('#issue-cards').innerHTML=benchmark.issues.map((i,n)=>`<button class="issue-card ${issue===i.id?'selected':''}" data-issue="${i.id}"><span class="count">${splitTasks.filter(t=>t.issue===i.id).length} ${split} tasks</span><span class="issue-icon">${['▥','⌁','▧'][n]}</span><h3>${esc(i.name)}</h3><p>${['Restore mobile data and excellent internet speed.','Restore cellular service and device connectivity.','Restore picture and group message delivery.'][n]}</p></button>`).join('');
 document.querySelectorAll('[data-issue]').forEach(el=>el.onclick=()=>{issue=issue===el.dataset.issue?'':el.dataset.issue;filterTasks();});
 document.querySelectorAll('[data-fault]').forEach(el=>{el.classList.toggle('selected',el.dataset.fault===fault);el.setAttribute('aria-pressed',String(el.dataset.fault===fault));});
 document.querySelectorAll('[data-split]').forEach(el=>{el.classList.toggle('active',el.dataset.split===split);el.setAttribute('aria-pressed',String(el.dataset.split===split));});
 taskRows=splitTasks.filter(t=>(!issue||t.issue===issue)&&(!fault||t.faults.includes(fault))&&(!persona||t.persona===persona)&&(!search||`${t.id} ${t.ticket} ${t.issue_label} ${t.faults.join(' ').replaceAll('_',' ')}`.toLowerCase().includes(search)));
 $('#task-table').innerHTML=`<div class="table-scroll"><table><thead><tr><th>Task / underlying conditions</th><th>Service issue</th><th>Persona</th><th>Faults</th><th></th></tr></thead><tbody>${taskRows.map((t,i)=>`<tr class="clickable" data-task="${i}"><td><button class="task-open" data-task="${i}"><span class="task-title">${esc(t.faults.map(human).join(' · '))}</span><div class="subtext">${esc(t.ticket.slice(0,85))}…</div></button></td><td>${issueBadge(t)}</td><td>${badge(t.persona,'gray')}</td><td>${t.faults.length}</td><td class="nowrap">↗</td></tr>`).join('')}</tbody></table></div>${!taskRows.length?'<div class="empty"><h3>No matching tasks</h3><p>Try a different fault, search term, or split.</p></div>':''}<div class="table-foot">Showing ${taskRows.length} of ${splitTasks.length} ${split} tasks · Reference actions are available for every task</div>`;
 document.querySelectorAll('[data-task]').forEach(el=>el.onclick=e=>{e.stopPropagation();showTask(taskRows[Number(el.dataset.task)].id);});
}
async function showTask(id){
 try{const t=await api('/api/task?id='+encodeURIComponent(id));selectedTask=t;
 modal(modalTop(taskLabel(t),'τ²-bench / Task detail')+`<div class="drawer-body"><div class="chips">${issueBadge(t)}${badge(t.splits.join(' / ').toUpperCase())}${badge('Persona: '+t.persona,'gray')}${badge(t.faults.length+' faults','gray')}</div><p class="mono">${esc(t.id)}</p><h3>Customer scenario</h3><p>${esc(t.ticket)}</p><h3>Assigned fault classifications</h3><div class="chips">${t.faults.map(f=>badge(human(f),'gray')).join('')}</div>${jsonDetail('Full user instructions and persona',t.user_scenario)}<h3>Golden trajectory <span class="inline-note">/ Reference actions</span></h3><div class="callout">The dataset supplies reference tool actions, not a golden conversation transcript. This is the stored action order; valid solutions can include additional diagnostic calls or other successful paths. User actions are executed by the simulated customer under the agent’s guidance.</div><ol class="steps">${(t.evaluation_criteria.actions||[]).map((a,i)=>`<li class="step"><span class="step-num">${i+1}</span><div class="step-body"><div class="step-title"><code>${esc(a.name)}</code>${badge(a.requestor==='user'?'User device tool':'Agent tool',a.requestor==='user'?'blue':'')}</div><pre>${pretty(a.arguments)}</pre>${a.compare_args?`<p class="help">Compared arguments: ${esc(a.compare_args.join(', '))}</p>`:''}</div></li>`).join('')||'<p>No reference actions provided.</p>'}</ol><h3>Success criteria</h3><p>Reward basis: ${esc(t.evaluation_criteria.reward_basis.join(', '))}. The final environment must satisfy these assertions.</p>${(t.evaluation_criteria.env_assertions||[]).map(a=>`<div class="step"><div class="step-body"><div class="step-title"><code>${esc(a.func_name)}</code>${badge(a.env_type,'gray')}</div><pre>${pretty(a.arguments)}</pre><p class="help">Expected assertion result: ${esc(JSON.stringify(a.assert_value))}</p></div></div>`).join('')}${jsonDetail('Initial environment and injected faults',t.initial_state)}${jsonDetail('Complete task specification',t)}</div>`);
 }catch(e){toast(e.message);}
}
async function renderRoute(){
 const version=++routeVersion, current=route();page=current.page;selectedJob=current.id||null;
 if($('#drawer').open)$('#drawer').close();
 document.querySelectorAll('nav a').forEach(el=>el.classList.remove('active'));
 $('#nav-'+(page==='benchmarks'?'benchmarks':'jobs')).classList.add('active');
 document.title=(page==='jobs'?'Launch a job':page==='past'?'Past jobs':page==='monitor'?'Monitor job':'Benchmarks')+' · Tau Lab';
 $('#app').innerHTML='<p class="loading">Loading…</p>';
 try{
  if(page==='jobs'){
   const data=await api('/api/config');if(version!==routeVersion)return;config=data;renderJobs();
  }else if(page==='past'){
   const data=await api('/api/jobs');if(version!==routeVersion)return;jobs=data;renderPastJobs();
  }else{
   if(!benchmark){const data=await api('/api/benchmark');if(version!==routeVersion)return;benchmark=data;}
   if(page==='benchmarks')renderBenchmark();
   else{
    $('#app').innerHTML='<div class="page-head"><h1>MONITOR JOB</h1><a class="button" href="/jobs/past">PAST JOBS</a></div><section id="job-detail"><p class="loading">Loading job…</p></section>';
    await openJob(current.id);
   }
  }
 }catch(e){
  if(version===routeVersion)$('#app').innerHTML=`<div class="page-head"><h1>JOB UNAVAILABLE</h1><a class="button" href="/jobs/past">PAST JOBS</a></div><div class="callout error">${esc(e.message)}. Reload to try again.</div>`;
 }
}
document.addEventListener('click',e=>{
 const link=e.target.closest('a[href]');
 if(!link||e.button!==0||e.metaKey||e.ctrlKey||e.shiftKey||e.altKey||link.target)return;
 const url=new URL(link.href,location.href);
 if(url.origin===location.origin&&(/^\/jobs(?:\/past|\/[0-9a-f]{12})?$/.test(url.pathname)||url.pathname==='/benchmarks')){
  e.preventDefault();navigate(url.pathname).catch(err=>toast(err.message));
 }
});
window.addEventListener('popstate',()=>renderRoute());
$('#drawer').addEventListener('click',e=>{if(e.target===$('#drawer'))$('#drawer').close();});
renderRoute();
setInterval(async()=>{
 if(polling||document.visibilityState!=='visible'||!['past','monitor'].includes(page))return;
 polling=true;try{await refreshJobs();}catch(e){toast(e.message);}finally{polling=false;}
},5000);
