import {editor,workflowLog} from './opt_editor.js';
import {dispositionLabel, intentSummary, retryStatus, verifiedRun, dateObjective, dateNote, successNote, dateTitle, successTitle} from './opt_intent.js';
import {apiBase,labels,observed,status,actions,arms,verdicts,pct,when,badge,state,button,jump,help,tile,optionNum,policyLabel,table,setup,sampleOptions,progress,automationNotice,log,gate,playback,optimize,historical,sourceSummary} from './opt_views.js';

// Keep the stored run state intact so a missing receipt never hides stop/recovery.
const unverified=r=>r.state==='running'&&r.traffic_verified!==true;
const eligible=r=>r.state==='approval'&&r.eligibility==='current';
const reviewLabels={expired:'审批已过期',stale:'审批依据变化',unverified:'审批待核实',superseded:'已生成后继快照'};
const observationLabels={generated:'本地模拟 · 仅演练',imported:'逐笔导入 · 隔离复算',mixed:'历史来源混合，暂停结论',unverified:'来源待核实，暂停结论',unbound:'首批锁定来源，禁止混用'};
const experimentScopes={
  waiting:{name:'待审批任务',empty:'当前没有待审批任务',matches:eligible},
  active:{name:'已核实分流',empty:'当前没有已核实的分流实验',matches:r=>r.state==='running'&&r.traffic_verified===true},
  traffic_pending:{name:'回执待核对',empty:'当前没有待核对的分流回执',matches:unverified}
};

function trafficReceipt(ctx,r){
  if(r.state!=='running'||r.restricted)return '';
  const pending=unverified(r);
  const heading=pending?'无法确认当前分流':'目标实际候选比例 '+r.target.pct+'%';
  const description=pending?'任务仍记录为运行中，目标回执、依据或租约未通过核对。已暂停发送和结束观察，可立即止流并恢复。':
    '操作回执与计划一致 · 租约至 '+when(r.target.expires);
  return `<div class="opt-receipt" role="status" data-traffic="${pending?'pending':'verified'}">
    <div><b>${heading}</b><p>${description}</p>
      <small>操作编号 · ${ctx.esc(r.stage?.operation_id||'未记录')}</small></div>
    ${button('read-receipt','重新核对目标')}</div>`;
}

function experiment(ctx,r){
  const e=ctx.esc, fde=ctx.user.role==='fde', approver=ctx.user.role==='approver';
  if(!verifiedRun(r) && !r.stage)return `<section class="panel opt-stack">
    <h2>尚未满足实验条件</h2><p>须同时通过历史复核和独立验收才能提交审批。当前任务无法分流。</p>
    ${historical(ctx,r)}<div>${jump('optimization/'+r.id,'查看优化记录')}</div></section>`;
  const c=r.config;
  const selected=r.target.owner_run===r.id;
  const final=r.restore?.verified;
  const armKeys=Object.keys(arms);
  const obs=armKeys.filter(x=>r.metrics[x]);
  const action={
    approval:r.eligibility==='superseded'?help('已从该计划生成后继快照，旧计划不再接受审批。')+(fde?jump('delivery/work/'+r.id,'查看交接记录'):''):!eligible(r)?help((reviewLabels[r.eligibility]||'审批待核实')+'，原计划保留，请发起人核对后重建。')+(fde?jump('delivery/work/'+r.id,'核对与重建'):''):approver?`<label class="field">审批意见<input name="opt-note" maxlength="300" placeholder="记录核验依据或需补充的材料"></label>
      <div class="row">${button('approve','批准本地实验','primary')}${button('reject','驳回','danger')}</div>`:
      help('等待另一名业务审批人确认本次候选和分流计划。发起者不能自行批准。'),
    approved:fde?button('stage','零流量暂存','primary'):help('等待 FDE 暂存已批准的版本。'),
    staged:fde?button('verify','核实候选版本并启动分流','primary'):help('已暂存，尚未分配流量。'),
    running:fde&&!unverified(r)?button('finish','结束观察并恢复基线'):'',
    reconcile:help('目标存在未决状态。请先恢复并核实基线。'),
    rejected:help('申请已被驳回。需要调整计划时，请新建任务。'),
    stopped:help('任务已停止，未启动实验。')
  }[r.state]||'';
  const result=r.restore&&!final?'恢复待核实':observed[r.outcome];
  return `<section class="panel opt-stack"><div class="opt-between"><h2>本地实验计划</h2>${badge('用户级稳定分组')}</div>
    <div class="opt-bars" aria-label="对照与候选各 ${c.pct}%"><i style="width:${c.pct}%"></i><i style="width:${c.pct}%"></i></div>
    <div class="opt-between"><span>对照 ${c.pct}%　候选 ${c.pct}%　其余 ${100-2*c.pct}% 保持基线</span>
      <span>最长观察 ${c.duration_minutes} 分钟</span></div>
    <div class="opt-tiles">${tile('每组最少用户',c.min_users,'低于门槛不下结论')}${tile('覆盖率下限',c.coverage_pct+'%','不足即触发保护')}
      ${tile('转人工率上限',c.max_handoff_pct+'%','本地策略缺证则转人工')}</div>
    <div class="opt-formula"><b>仅允许 ${policyLabel(r.winner.allow)} 时回答成功</b>
      <span>候选摘要 ${r.winner.digest.slice(0,16)}　·　计划 ${r.plan_digest.slice(0,16)}　·　发起 ${e(r.created_by)}</span>
      <small>${r.approval?`由 ${e(r.approval.actor)} 于 ${when(r.approval.at)} ${actions[r.approval.decision]} · ${e(r.approval.note||'未附意见')}`:
       `审批有效期至 ${when(r.approval_deadline)}`}</small>
    </div>
    <p data-observation-source>观测来源 · ${observationLabels[r.observation_source||c.observation_source]||observationLabels.unbound}。本地实验不代表线上生效或合同履约。</p>
    ${r.stage&&r.state!=='running'?`<div class="opt-stack"><small>操作回执　${r.stage.operation_id.slice(0,24)} · ${when(r.stage.accepted)}</small>
      <b>${final?'已核实基线 R-17 v18 · 候选流量归零':selected?'目标实际候选比例 '+r.target.pct+'% · 租约至 '+when(r.target.expires):'等待核实目标回执'}</b></div>`:''}
    ${historical(ctx,r)}
    ${action?`<div class="opt-actions">${action}</div>`:''}
  </section>
  ${r.state==='running'&&!unverified(r)&&fde?`<section class="panel opt-stack">
    ${r.observation_source==='imported'?`<h2>向隔离目标导入逐笔观测</h2>
    <form class="opt-stack" data-feed><label class="field">脱敏 JSON 数组（最多 500 条）<textarea required name="items" rows="4" maxlength="500000" placeholder='[{"request_id":"订单01","user_id":"顾客A","status":"CONFIRMED"}]'></textarea></label>
    <small>使用匿名标识，状态支持 CONFIRMED、PENDING、REJECTED 或 null。仅在本地隔离目标复算。</small><button class="btn primary" type="submit">导入并统计</button></form>`:`<div class="opt-between"><h2>向隔离目标发送测试请求</h2>${badge('本地合成 · 无真实用户','warn')}</div>
    <p class="muted">每条请求实际经过分组和规则判断。按用户稳定分组，最小人数满足后逐批检查保护条件。缺证率用于验证止流路径。</p>
    <form class="opt-inputs opt-feed" data-feed>${optionNum('count','本批请求数',2000,1,5000)}
       ${optionNum('missing_pct','测试缺证比例（%）',0,0,100)}
       <button class="btn primary" type="submit">发送并统计</button></form>`}</section>`:''}
  ${result||obs.length?`<section class="panel opt-stack"><div class="opt-between"><h2>实验观测</h2>
    ${result?badge(result,r.outcome==='improved'?'good':'warn'):unverified(r)?badge('历史观测 · 回执待核对','warn'):badge('观察中')}</div>
    ${r.last_batch?.source?`<p class="muted" data-batch>最近一批 · v${e(r.last_batch.version)} · ${r.last_batch.source==='imported'?'逐笔导入':'本地生成'} · 新增 ${e(r.last_batch.new)} 条 · 重复 ${e(r.last_batch.duplicates)} 条 · ${when(r.last_batch.at)}</p>`:''}
    ${obs.length?table(['分组','用户','请求','覆盖率','误报 / 可判','转人工率',''],obs.map(k=>{
      const m=r.metrics[k];return [arms[k],m.users,m.total,pct(m.coverage),m.false_claims+' / '+m.known+' · '+pct(m.false_claim_rate),
        pct(m.handoff_rate),button('obs:'+k+':0','查看明细','ghost')]})):r.excluded_observations?e(r.excluded_observations)+' 条观测未计入改善结论，原始记录已保留。':'当前未采集请求。'}
    <div data-observations></div>
    ${help(dispositionLabel(r)?dispositionLabel(r)+'。这里只记录业务决定与外部回执，系统不会执行发布。':r.proposal?'已生成独立复核提案，未全量发布。这里只比较隔离目标的误报比例，不能推断实际履约改善。':
      '仅对照与候选两组参与比较。此处未接入真实履约事件，不能判断客户实际完成率。')}
  </section>`:''}
  ${gate(r)}`;
}

function selectCount(root){
  const inputs=[...root.querySelectorAll('[name=sample_ids]')];
  const visible=inputs.filter(x=>!x.closest('[data-source]').hidden);
  const selected=visible.filter(x=>x.checked);
  const total=inputs.filter(x=>x.checked).length;
  const all=root.querySelector('[data-all]');
  if(!all)return;
  all.checked=visible.length>0&&selected.length===visible.length;
  all.indeterminate=selected.length>0&&selected.length<visible.length;
  const counts=new Map();
  const identity=x=>JSON.stringify([x.dataset.domain,x.dataset.request]);
  for(const x of selected)counts.set(identity(x),(counts.get(identity(x))||0)+1);
  const conflicts=[...counts.values()].filter(n=>n>1).length;
  for(const x of inputs)x.closest('label').querySelector('[data-duplicate]').hidden=!x.checked||!(counts.get(identity(x))>1);
  root.querySelector('[data-count]').textContent=`已选择 ${total} 条 · 当前范围 ${visible.length} 条`+
    (conflicts?` · ${conflicts} 个请求选中了多个版本`:'');
  const submit=root.querySelector('[data-plan] button[type=submit]');
  submit.disabled=!total||total>500||!!conflicts||!!submit.form.dataset.blocked;
  const required=root.querySelector('[data-issue]')?.dataset.sample;
  const missingOrigin=required&&!selected.some(x=>x.value===required);
  if(missingOrigin)submit.disabled=true;
  const control=root.querySelector('[data-compare]');
  if(!control)return;
  const domains=new Set(selected.map(x=>x.dataset.domain));
  const compare=control.checked;
  const objective=root.querySelector('[name=objective]');
  const date=objective.value===dateObjective;
  const mixed=domains.size>1&&!compare;
  const unavailable=!date&&!compare&&root.querySelector('[data-workflow] option:checked')?.disabled;
  submit.disabled||=mixed||!!unavailable||!objective.value;
  objective.disabled=compare;
  objective.closest('label').hidden=compare;
  submit.textContent=compare?'生成只读比较':date?'核对日期并交接':'冻结快照并创建任务';
  root.querySelector('[data-scope-note]').textContent=missingOrigin?'请保留原问题单对应的样本。':unavailable?'原流程的组合工具不可用。请核对来源授权和依赖版本，再重新选择流程。':compare?'仅核对各来源的原话与模拟基线，不生成可执行计划。':mixed?'已选多个实例或环境。请按来源分别建单，或勾选跨来源只读比较。':'按实例和环境分别创建调优任务。';
  root.querySelector('[data-path-title]').textContent=compare?'核对各来源原始证据':date?'核对日期与时刻':'规则搜索与通过条件';
  root.querySelector('[data-date-info]').hidden=compare||!date;
  root.querySelector('[data-objective-note]').hidden=compare;
  const fields=root.querySelector('[data-rule-fields]');
  fields.hidden=fields.disabled=compare||date;
}

// A closed tab loses the draft. Persist only an opaque operation, scoped to the
// signed-in user and entry point without retaining issue or sample identifiers.
async function creationKey(user,origin){
  const bytes=new TextEncoder().encode(JSON.stringify([user.tenant,user.id,origin]));
  const digest=await crypto.subtle.digest('SHA-256',bytes);
  return 'fdg.manual.'+Array.from(new Uint8Array(digest),b=>b.toString(16).padStart(2,'0')).join('');
}

function storedCreation(key){
  try{return key&&localStorage.getItem(key)}
  catch{return null}
}

function forgetCreation(key,operation){
  try{if(storedCreation(key)===operation)localStorage.removeItem(key)}
  catch{/* Keep the receipt for another read if storage is unavailable. */}
}

export async function render(ctx){
  const {root,view,api,esc:e,user,go,toast}=ctx;
  const exp=view==='experiments', fde=user.role==='fde';

  let [,requested,source,index]=ctx.hash.split('/');
  if(!exp&&fde&&user.mode==='full'&&requested==='flows')return editor(ctx,source);
  // A scoped dashboard link uses an empty ID segment. Do not reinterpret a
  // foreign tenant, malformed scope or missing run as the first available task.
  let scope=null, scopeBase='';
  if(exp&&ctx.hash.startsWith('experiments//')){
    const parts=ctx.hash.split('/');
    const tenant=parts[2], metric=parts[3];
    const foreign=tenant!==encodeURIComponent(user.tenant);
    if(!fde||foreign||!Object.hasOwn(experimentScopes,metric)||
       !(parts.length===4||parts.length===5&&/^opt_[a-zA-Z0-9_-]+$/.test(parts[4]))){
      root.innerHTML=`<section class="panel opt-stack" role="alert">
        <b>${foreign?'实验范围与当前租户不符':'实验筛选链接无效'}</b>
        <a href="#experiments">查看全部实验</a></section>`;
      return;
    }
    scope=experimentScopes[metric];
    scopeBase=parts.slice(0,4).join('/');
    requested=parts[4];
  }
  const data=await api(apiBase);
  const draft=['new','copy','use','split','case'].includes(requested);
  const key=!exp&&fde&&(draft||!requested)&&crypto.subtle
    ?await creationKey(user,requested?ctx.hash:'optimization/new'):null;
  const savedOperation=storedCreation(key);
  const hasDraft=draft||!!savedOperation;
  const list=data.runs.filter(x=>scope?scope.matches(x):!exp||['approval','approved','staged','running','restored','pending_promotion','reconcile','rejected'].includes(x.state));
  const selected=(scope?list:data.runs).find(x=>x.id===requested)||(!hasDraft&&!requested?
    list.find(x=>user.role==='approver'?eligible(x):x.state==='running')||list[0]:null);
  const selectedId=selected?.id;
  let run=selectedId?await api(apiBase+'/'+selectedId):null;
  if(run&&run.id!==selectedId)throw Error('运行回执不匹配，请重新读取。');
  if(scope&&selectedId&&!requested&&!ctx.signal?.aborted&&location.hash==='#'+scopeBase)
    history.replaceState(history.state,'','#'+scopeBase+'/'+encodeURIComponent(selectedId));
  // Keep only the random, tab-local submission ID. A newer batch may belong
  // to another tab and the original can fall outside the visible history.
  const feedKey=exp&&fde&&selectedId&&crypto.subtle
    ?await creationKey(user,'feed/'+selectedId):null;
  let feedOperation=null, feedNotice='', feedUnavailable=false, feedDraft=null;
  try{if(feedKey)feedOperation=sessionStorage.getItem(feedKey)}catch{/* memory only */}
  function rememberFeed(operation){
    feedOperation=operation;
    try{if(feedKey)sessionStorage.setItem(feedKey,operation)}catch{/* memory only */}
  }
  const latestSource=()=>run?.observation_source==='imported'?'imported':'generated';
  function matchesFeed(batch,version){
    return batch?.operation===feedOperation&&batch.source===(feedDraft?.items?'imported':feedDraft?'generated':latestSource())&&
      Number.isSafeInteger(batch.version)&&batch.version>0&&batch.version<=version&&
      Number.isSafeInteger(batch.new)&&batch.new>=0&&Number.isSafeInteger(batch.duplicates)&&batch.duplicates>=0;
  }
  async function locateFeed(latest){
    feedNotice='';
    feedUnavailable=false;
    if(latest?.observation_mismatch){
      feedUnavailable=true;
      if(latest.state!=='running')return latest;
      feedNotice='观测依据与原批次不一致，统计已暂停。请核对原始记录，或立即止流并恢复。';
      return latest;
    }
    if(!feedOperation||latest?.restricted||user.mode!=='full')return latest;
    try{
      const checked=await api(apiBase+'/'+selectedId+'?feed_operation='+encodeURIComponent(feedOperation));
      if(checked?.id!==selectedId||!(checked.version>=latest.version))throw Error();
      const batch=checked.feed_receipt;
      if(batch===null)feedNotice='未查到本次观测回执。最近一批可能来自另一页，请核对后再操作。';
      else if(matchesFeed(batch,checked.version)&&(!feedDraft||
        (batch.version===feedDraft.version+1&&batch.new+batch.duplicates===(feedDraft.items?.length??feedDraft.count)))){
        feedDraft=null;
        feedNotice='本次观测 · v'+batch.version+' · 新增 '+batch.new+' 条 · 重复 '+batch.duplicates+' 条';
      }
      else throw Error();
      return checked;
    }catch{
      feedUnavailable=true;
      feedNotice='暂时无法核实本次观测，请重新读取回执，勿重复发送。';
      return latest;
    }
  }
  run=await locateFeed(run);
  let copy=['copy','split'].includes(requested)&&source&&fde?await api(apiBase+'/'+encodeURIComponent(source)):null;
  const issueRef=requested==='case'?{id:decodeURIComponent(source||''),version:Number(index)}:copy?.config.issue;
  if(issueRef&&fde&&!exp){
    const [current]=await api('/api/cases?id='+encodeURIComponent(issueRef.id));
    if(!current||current.id!==issueRef.id||current.version!==issueRef.version||
       !data.samples.some(x=>x.id===current.sample_id)){
      root.innerHTML='<section class="panel stack" role="alert">问题单已更新或样本不可用，请回到原单核对。<a href="#cases/'+encodeURIComponent(issueRef.id)+'">返回原问题单</a></section>';
      return;
    }
    data.issue=current;
  }
  if(requested==='split'){
    const scope=copy?.source_scopes?.[Number(index)];
    const ids=scope?.sample_ids;
    if(!copy?.config.compare_only||copy.restricted||!ids?.length||!ids.every(id=>data.samples.some(x=>
      x.id===id&&x.source_target===scope.target_id&&x.source_environment===scope.environment)))
      throw Error('本来源已不可用或归属发生变化，请重新选择可见样本。');
    copy={config:{name:successTitle,sample_ids:ids}};
  }
  if(selected&&!list.some(x=>x.id===selectedId))list.unshift(selected);
  const isNew=!exp&&fde&&!run&&(hasDraft||!requested);
  const name=exp?'审批与分流实验':'优化编排';
  let workflowId=requested==='use'?source:copy?.config.workflow_id;
  if(isNew&&user.mode==='full'){
    const catalog=await api(apiBase+'/plans/catalog');
    const disabled=new Set(catalog.disabled_workflow_ids||[]);
    data.flows=catalog.saved.map(flow=>({...flow,unavailable:disabled.has(flow.id)}));
    data.selected=workflowId||'';
    if(workflowId&&!data.flows.some(x=>x.id===workflowId))throw Error('当前租户不可访问此流程。');
  }
  let busy=false, pendingCreation=savedOperation?{operation:savedOperation,recover:true}:null;
  function runLabel(item){
    const current=item.id===run?.id;
    const summary=current?run.intent_check:item.intent_summary;
    const warning=!exp&&summary?.flagged?' · '+intentSummary(summary):'';
    const record=current?run:item;
    const status=unverified(record)?'回执待核对':retryStatus(record)?.label||reviewLabels[record.eligibility]||dispositionLabel(record)||labels[record.state];
    // The native picker clips the end of long names on narrow screens.
    if(record.storage_retry)return e(status+' · '+item.id.slice(-6)+' · '+item.name+warning);
    return e(item.name+' · '+item.id.slice(-6)+' · '+status+warning);
  }
  function paint(){
    const canStop=run&&['fde','approver'].includes(user.role)&&['ready','candidate','approval','approved','staged','running','reconcile'].includes(run.state);
    const header=`<div class="page-head"><div><h1>${name}</h1>
      <p>${exp?'对照策略与候选策略 · 仅操作本地隔离目标':'从一条回复条件开始，回放、修正并独立验证。'}</p></div>
      <div class="row">${badge(data.summary.runs+' 个任务 · '+data.summary.waiting+' 待审批')}
      ${fde&&isNew&&!issueRef&&user.mode==='full'&&ctx.automationEnabled===true?jump('automation','新建后台迭代') : ''}
      ${fde&&!exp&&user.mode==='full'?jump('optimization/flows','流程编辑器'):''}
      ${fde&&!isNew?jump('optimization/new','新建调优任务','primary'):''}</div></div>`;
    const wrapper='opt-root opt-stack'+(exp?' opt-experiments':'');
    const back=`<div class="row"><a class="btn" href="#dashboard">返回大盘</a><a class="btn" href="#experiments">查看全部实验</a></div>`;
    if(scope&&(!run||!scope.matches(run))){
      const nowOutside=!!run||!!(requested&&list.length);
      const current=run||data.runs.find(x=>x.id===requested);
      root.innerHTML=`<div class="${wrapper}">${header}
        <section class="panel opt-stack" role="status">
          <h2>${nowOutside?'所选任务已不在当前筛选范围':scope.empty}</h2>
          ${current?`<a class="btn" href="#experiments/${encodeURIComponent(current.id)}">查看原任务最新状态</a>`:''}
          ${list.length?`<a href="#${e(scopeBase)}">重新查看${scope.name}</a>`:''}
          ${back}
        </section><div data-opt-error role="alert"></div></div>`;
      return;
    }
    const filter=scope?`<div class="opt-between opt-scope"><strong>${e(user.tenant_name)} · ${scope.name} · ${list.length} 项</strong>${back}</div>`:'';
    const selector=list.length?`<div class="opt-between opt-picker">
      <select aria-label="选择运行" data-open>${!run?'<option value="">选择已有运行</option>':''}
      ${list.map(x=>`<option value="${e(x.id)}" ${run?.id===x.id?'selected':''}>${runLabel(x)}</option>`).join('')}</select>
      <div class="row">${run&&!run.restricted&&fde?jump('optimization/copy/'+run.id,'复用配置'):''}
      ${run&&fde&&exp?jump((exp?'optimization/':'experiments/')+run.id,exp?'回到优化记录':'审批与实验'):''}</div></div>`:'';
    const ref=run?.config.issue||issueRef;
    const origin=fde&&ref?`<section class="panel opt-stack" data-issue data-sample="${e(data.issue?.sample_id||'')}">
      <b>${data.issue?e(data.issue.title)+' · ':''}问题单 v${ref.version}</b>
      <small>${e(ref.id)} · 调优记录不改变问题单状态</small>
      <a href="#cases/${encodeURIComponent(ref.id)}">返回原问题单</a></section>`:'';
    root.innerHTML=`<div class="${wrapper}">${header}${filter}${selector}${origin}
     ${isNew?setup(ctx,data,requested==='case'?data.issue.sample_id:requested==='new'&&source?decodeURIComponent(source):null,copy):
       run?`<section class="panel opt-stack">
         <div class="opt-between"><div><div class="opt-kicker">${e(run.id)} · v${run.version}</div>
           <h2>${e(run.config.name)}</h2></div><div class="row">${unverified(run)?badge('回执待核对','warn'):run.storage_retry?badge(retryStatus(run).label,'warn'):reviewLabels[run.eligibility]?badge(reviewLabels[run.eligibility],'warn'):dispositionLabel(run)?badge(dispositionLabel(run),'warn'):state(run.state)}
           ${canStop?button('stop',run.restore&&!run.restore.verified?'重新核实恢复回执':run.stage?'立即止流并恢复':'停止任务','danger'):''}</div></div>
         ${exp?trafficReceipt(ctx,run):''}
         ${!run.restricted&&run.state!=='handoff'?progress(run):''}
         ${sourceSummary(ctx,run)}
         ${automationNotice(ctx,run)}
         ${!run.restricted&&run.predecessor&&fde?jump('optimization/'+encodeURIComponent(run.predecessor.run_id),'核对前序快照'):''}
         ${!run.restricted&&run.proposal?jump('delivery/proposal/'+encodeURIComponent(run.id),'提案处置与外部回执'):''}
         ${!run.restricted&&run.field===dateObjective&&user.mode==='full'?jump('delivery/date/'+encodeURIComponent(run.id),'日期继承复验'):''}
         ${!run.restricted&&fde&&!run.config.compare_only&&(run.evidence_requests?.length||['review','handoff','reconcile'].includes(run.state)||reviewLabels[run.eligibility])?jump('delivery/work/'+encodeURIComponent(run.id),'查看交付待办'):''}
         ${run.reason?help(e(run.reason)):''}
       </section>${run.restricted?help(user.mode==='full'?'当前无法查看运行数据。请核对来源授权和样本留出范围，再使用可见样本新建任务。':'当前只允许查看会话，已隐藏历史回放和检测结果。'):exp?experiment(ctx,run):optimize(ctx,run)}${run.config.compare_only?'':workflowLog(ctx,run)}${log(ctx,run)}`:
       `<section class="panel opt-stack"><h2>暂无可显示的任务</h2><p class="muted">${exp?'通过历史复核和独立验收后，任务会进入这里。':'当前租户下没有匹配的运行。'}</p>
         <div>${fde?jump('optimization','查看优化编排'):'待 FDE 提交合格候选后再处理。'}</div></section>`}
       <div data-opt-error role="alert"></div></div>`;
    if(feedNotice&&!run.restricted){
      const host=root.querySelector('[data-batch]')||root.querySelector('[data-feed]')||root.querySelector('[data-opt-error]');
      host.insertAdjacentHTML('beforebegin','<div class="opt-stack" data-feed-receipt role="status"><b>'+e(feedNotice)+'</b><div>'+button('read-receipt','重新读取本次观测回执','ghost')+'</div></div>');
      const inputs=root.querySelector('[data-feed]');
      if(feedDraft?.items&&inputs?.elements.namedItem('items'))inputs.elements.namedItem('items').value=JSON.stringify(feedDraft.items);
      else if(feedDraft&&inputs?.elements.namedItem('count')){
        inputs.elements.namedItem('count').value=feedDraft.count;
        inputs.elements.namedItem('missing_pct').value=feedDraft.missing_pct;
      }
      if(feedUnavailable){
        root.querySelector('[data-feed]')?.remove();
        root.querySelector('[data-opt=finish]')?.remove();
      }
    }
    selectCount(root);
  }
  paint();
  const field=s=>root.querySelector(s);
  const checked=k=>[...root.querySelectorAll(`input[name="${k}"]:checked`)].map(el=>el.value);
  async function send(path,payload){return api(path,{method:'POST',body:payload})}
  function blockCreation(message,action,label){
    const form=field('[data-plan]');
    form.dataset.blocked=action;
    form.inert=true;
    selectCount(root);
    const notice=field('[data-opt-error]');
    notice.innerHTML=e(message)+'<div>'+button(action,label)+'</div>';
    notice.scrollIntoView({block:'nearest'});
  }
  function unblockCreation(message){
    const form=field('[data-plan]');
    delete form.dataset.blocked;
    form.inert=false;
    selectCount(root);
    field('[data-opt-error]').textContent=message;
  }
  async function readCreation(){
    if(!pendingCreation)return;
    try{
      const receipt=await send(apiBase+'/creation-receipt',pendingCreation);
      if(ctx.signal?.aborted)return;
      if(receipt?.operation!==pendingCreation.operation||
        (receipt.run_id!==null&&(typeof receipt.run_id!=='string'||!receipt.run_id.startsWith('opt_'))))
        throw Error('建任务回执不匹配。');
      if(receipt.run_id){
        forgetCreation(key,pendingCreation.operation);
        return go('optimization/'+encodeURIComponent(receipt.run_id));
      }
      unblockCreation(pendingCreation.recover?
        '未查到本次建任务回执。页面未保存原配置，请重新填写并核对后再提交。':
        '未查到本次建任务回执，请核对原配置后重新提交。');
    }catch{
      if(!ctx.signal?.aborted)blockCreation('暂时无法核实建任务回执。请先回查，勿重复提交。','read-creation','重新读取建任务回执');
    }
  }
  async function refreshSelection(){
    const previous=new Map(data.samples.map(row=>[row.id,row.selection_key]));
    const selected=new Set(checked('sample_ids'));
    try{
      const fresh=await api(apiBase);
      if(ctx.signal?.aborted)return;
      const keep=fresh.samples.filter(row=>selected.has(row.id)&&row.selection_key&&previous.get(row.id)===row.selection_key);
      data.samples=fresh.samples;
      field('.opt-samples').innerHTML=sampleOptions(ctx,data,keep.map(row=>row.id));
      const filter=field('[data-filter]');
      filter.replaceChildren(new Option('所有来源',''),...[...new Set(data.samples.map(x=>x.source))].map(x=>new Option(x,x)));
      pendingCreation=null;
      unblockCreation('已取消勾选发生变化的样本。请核对最新版本和来源，再选择要冻结的样本。');
      field('.opt-samples').scrollIntoView({block:'nearest'});
    }catch(error){
      if(!ctx.signal?.aborted)blockCreation(error.message,'refresh-selection','重新核对样本');
    }
  }
  async function createRun(plan){
    const selected=new Set(plan.sample_ids);
    const samples=data.samples.filter(row=>selected.has(row.id));
    if(samples.length!==selected.size||samples.some(row=>!row.selection_key)){
      blockCreation('无法核对样本版本。','refresh-selection','重新核对样本');
      return;
    }
    plan.sample_bindings=Object.fromEntries(samples.map(row=>[row.id,row.selection_key]));
    const operation=pendingCreation?.operation;
    const other=storedCreation(key);
    if(other&&other!==operation){
      pendingCreation={operation:other,recover:true};
      return readCreation();
    }
    // A missing receipt can race a delayed commit, even after the user edits the form.
    plan.operation=operation||crypto.randomUUID();
    pendingCreation=plan;
    try{if(key)localStorage.setItem(key,plan.operation)}
    catch{/* The current page can still verify the receipt in memory. */}
    try{
      const created=await send(apiBase,plan);
      if(ctx.signal?.aborted)return;
      if(created?.operation!==plan.operation||typeof created.id!=='string'||!created.id.startsWith('opt_'))
        throw Error('建任务回执不匹配。');
      forgetCreation(key,plan.operation);
      go('optimization/'+encodeURIComponent(created.id));
    }catch(error){
      if(ctx.signal?.aborted)return;
      if(!error.status||error.status<400||error.status===408||error.status>=500)return readCreation();
      if(error.status===409&&error.message.includes('已绑定其他配置')){
        toast('原任务已创建，本次修改未保存。请核对原任务。','error');
        pendingCreation={operation:plan.operation,recover:true};
        return readCreation();
      }
      forgetCreation(key,plan.operation);
      if(error.status===409&&error.message.includes('冻结依据已变化')){
        blockCreation(error.message,'refresh-selection','重新核对样本');
      }else throw error;
    }
  }
  async function readReceipt(forExport=false){
    // A stale or lost response is never permission to repeat a write.
    try{
      const latest=await api(apiBase+'/'+run.id);
      if(ctx.signal?.aborted)return;
      if(latest?.id!==run.id||!(latest.version>=run.version))throw Error('回执不匹配');
      if(forExport&&!latest.restricted&&(
        latest.snapshot_digest!==run.snapshot_digest||!Array.isArray(latest.evidence_requests)||
        (run.config.objective===dateObjective&&(
          latest.config?.objective!==dateObjective||latest.objective_digest!==run.objective_digest||
          typeof latest.objective_review?.current!=='boolean'||!Array.isArray(latest.objective_checks)
        ))
      ))throw Error('交接清单回执不匹配');
      run=await locateFeed(latest);
      if(ctx.signal?.aborted)return;
    }catch{
      if(ctx.signal?.aborted)return;
      root.innerHTML=`<div class="opt-root opt-stack"><section class="panel opt-stack">
        <p data-opt-error role="alert">暂时无法核实最新回执，请重新读取。请勿重复提交。</p>
        <div>${button('read-receipt','重新读取回执')}</div></section></div>`;
      return;
    }
    paint();
    if(forExport)return !run.restricted&&run.objective_review?.current!==false;
    if(!feedUnavailable)field('[data-opt-error]').textContent='已读取最新回执，请核对任务状态。本次操作未自动重试。';
  }
  async function safe(fn){
    if(busy)return;
    busy=true;
    root.setAttribute('aria-busy','true');
    try{field('[data-opt-error]').textContent='';await fn()}
    catch(error){
      const box=field('[data-opt-error]');
      if(box)box.textContent=error.message;
      toast(error.message,'error');
    }finally{busy=false;root.removeAttribute('aria-busy')}
  }
  root.onchange=ev=>{
    const t=ev.target;
    if(t.matches('[data-compare]')){
      const name=field('[name=name]');
      if([dateTitle,successTitle,'跨来源只读比较'].includes(name.value))name.value=t.checked?'跨来源只读比较':field('[name=objective]').value===dateObjective?dateTitle:successTitle;
    }
    if(t.matches('[name=objective]')){
      const date=t.value===dateObjective;
      const name=field('[name=name]');
      if([successTitle,dateTitle].includes(name.value))name.value=date?dateTitle:successTitle;
      field('[data-objective-note]').textContent=date?dateNote:successNote;

    }
    if(t.matches('[data-open]')&&t.value)go((scopeBase||view)+'/'+encodeURIComponent(t.value));
    if(t.matches('[data-workflow]')){
      workflowId=t.value;
      const manual=data.flows.find(x=>x.id===workflowId)?.nodes.some(x=>x.use==='optimizer.rules@1');
      field('[name=strategy]').disabled=!!manual;
      field('[data-rule-note]').hidden=!manual;
    }
    if(t.matches('[data-filter]')){
      let count=0;
      for(const x of root.querySelectorAll('[data-source]')){
        x.hidden=!!t.value&&x.dataset.source!==t.value;
        x.querySelector('input').checked=!x.hidden && ++count<=500;
      }
    }
    if(t.matches('[data-all]')){
      for(const x of root.querySelectorAll('[name=sample_ids]'))if(!x.closest('[data-source]').hidden)x.checked=t.checked;
    }
    if(t.matches('[name=opt-allow]'))field('[data-results]').replaceChildren();
    selectCount(root);
  };
  root.onsubmit=ev=>{
    ev.preventDefault();
    const form=ev.target;
    const body=Object.fromEntries(new FormData(form));
    for(const k in body)if(!['name','strategy','sample_ids','objective','observation_source','items'].includes(k))body[k]=Number(body[k]);
    safe(async()=>{
      if(form.matches('[data-plan]')){
        if(field('[data-plan] button[type=submit]').disabled)return;
        const compare=field('[data-compare]')?.checked;
        if(issueRef)body.issue=issueRef;
        await createRun(compare?{name:body.name,sample_ids:checked('sample_ids'),compare_only:true,objective:'reply.success.condition'}:{...body,sample_ids:checked('sample_ids'),workflow_id:body.objective===dateObjective?null:workflowId||null});
      }else if(form.matches('[data-feed]')){
        if('items' in body){
          try{body.items=JSON.parse(body.items)}catch{throw Error('请提供有效的 JSON 数组。')}
          if(!Array.isArray(body.items)||!body.items.length||body.items.length>500)throw Error('请提供 1 至 500 条脱敏观测。');
        }
        rememberFeed(crypto.randomUUID());
        feedDraft={version:run.version,...body};
        try{
          await send(apiBase+'/'+run.id+'/feed',{...feedDraft,feed_operation:feedOperation});
        }catch(error){
          if(error.status&&error.status!==408&&error.status!==409&&error.status<500)throw error;
        }
        // A successful HTTP response alone cannot prove this batch was stored.
        if(!ctx.signal?.aborted)await readReceipt();
      }
    });
  };
  root.onclick=ev=>{
    const el=ev.target.closest('[data-opt]');
    if(!el)return;
    const [op,value,offset]=el.dataset.opt.split(':');
    safe(async()=>{
      if(op==='read-creation')return readCreation();
      if(op==='refresh-selection')return refreshSelection();
      if(op==='go')return go(value);
      if(op==='refresh')return ctx.refresh();
      if(op==='read-receipt')return readReceipt();
      const path=apiBase+'/'+run.id;
      if(op==='replay'){
        const res=await send(path+'/replay',{allow:checked('opt-allow')});
        field('[data-results]').innerHTML=playback(ctx,res);
        return;
      }
      if(op==='export'){
        if(!await readReceipt(true))return;
        const out={task:run.id,snapshot:run.snapshot_digest,requests:run.evidence_requests};
        if(run.config.issue)out.issue=run.config.issue;
        if(run.config.objective===dateObjective)Object.assign(out,{objective:dateObjective,checks:run.objective_checks,objective_digest:run.objective_digest,objective_review:run.objective_review});
        const url=URL.createObjectURL(new Blob([JSON.stringify(out,null,2)],{type:'application/json'}));
        const link=document.createElement('a');link.href=url;link.download=run.id+'-evidence.json';link.click();
        setTimeout(()=>URL.revokeObjectURL(url),1000);return;
      }
      if(op==='obs'){
        const at=Number(offset);
        let res;
        try{
          res=await api(path+`/observations?arm=${value}&offset=${at}&version=${run.version}`);
        }catch(error){
          if(error.status===409)return readReceipt();
          throw error;
        }
        if(ctx.signal?.aborted)return;
        if(res.version!==run.version)return readReceipt();
        field('[data-observations]').innerHTML=`<div class="opt-between"><b>${arms[value]} · 第 ${at/30+1} 页</b>
          <div class="row">${at?button('obs:'+value+':'+(at-30),'上一页'):''}
          ${at+30<run.metrics[value].total?button('obs:'+value+':'+(at+30),'下一页'):''}</div></div>`+
          table(['请求标识','时点状态','判断','策略摘要'],res.items.map(x=>[e(x.request_id),status[x.status]||'缺证',verdicts[x.verdict],x.policy_digest.slice(0,12)]));
        return;
      }
      const note=field('[name=opt-note]')?.value||'';
      const was=eligible(run);
      try{
        run=await send(path+'/'+op,{version:run.version,note});
      }catch(error){
        if(run.stage&&['stop','finish'].includes(op)&&
          (!error.status||error.status===409||error.status>=500))return readReceipt();
        throw error;
      }
      data.summary.waiting+=Number(eligible(run))-Number(was);
      paint();
      if(['stop','finish','approve','reject'].includes(op))toast(actions[op]+' · '+labels[run.state]);
    });
  };
  if(isNew&&pendingCreation){
    blockCreation('正在核实上次建任务回执。','read-creation','重新读取建任务回执');
    await safe(readCreation);
  }
}
