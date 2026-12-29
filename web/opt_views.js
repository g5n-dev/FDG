import {intentDetail, intentReport, dateObjective, successObjective, dateNote, successNote, successTitle, verifiedRun, historicalLabel, historicalSummary, dateVerdict, retryStatus} from './opt_intent.js';

export const apiBase='/api/optimization';
export const labels={ready:'开发集搜索', candidate:'待独立验收',approval:'待审批',approved:'已批准',
  staged:'待核实版本',running:'分流中',reconcile:'待核实',stopped:'已停止',handoff:'待人工交接',
  stable:'无需变更',review:'待复核',rejected:'已驳回',restored:'基线已恢复',pending_promotion:'待复核提案'};
export const observed={improved:'本地误报率下降',inconclusive:'未证实改善',interrupted:'已中止',guardrail_breached:'触发保护'};
export const status={PENDING:'待确认',CONFIRMED:'已确认',REJECTED:'已拒绝'};
export const actions={create:'冻结配置与开发集',step:'执行一轮搜索',search:'自动搜索',gate:'独立验收',
  automate:'启动后台迭代',auto_step:'后台搜索一轮',auto_gate:'后台独立验收',auto_failed:'后台执行失败',
  approve:'批准',reject:'驳回',stage:'零流量暂存',verify:'核验并分流',feed:'接收实验请求',
  drift:'实验依据变化止流',stop:'停止任务',finish:'结束观察与恢复',expiry:'租约到期止流'};
export const arms={treatment:'候选组',control:'对照组',baseline:'基线流量'};
export const verdicts={valid:'正确确认',false_claim:'误报',withheld:'按规则保留',lost:'漏报',unknown:'缺证'};
export const pct=v=>v==null?'—':(v*100).toFixed(1)+'%';
export const when=t=>new Date(t).toLocaleString('zh-CN',{hour12:false});
export const badge=(s,c='')=>`<span class="badge ${c}">${s}</span>`;
export const state=s=>badge(labels[s],['approved','running','restored','pending_promotion'].includes(s)?'good':['reconcile','review','rejected'].includes(s)?'bad':'warn');
export const button=(op,t,c='',disabled=false)=>`<button type="button" data-opt="${op}" class="btn ${c}"${disabled?' disabled':''}>${t}</button>`;
export const jump=(to,label,cls='')=>button('go:'+to,label,cls);
export const help=t=>`<div class="opt-help">${t}</div>`;
export const tile=(k,v,sub='')=>`<div class="opt-tile"><small>${k}</small><strong>${v}</strong><small>${sub}</small></div>`;
export const optionNum=(k,t,v,min,max)=>`<label class="field">${t}<input type="number" name="${k}" min="${min}" max="${max}" value="${v}" step="1" required></label>`;
export const policyLabel=a=>a.length?a.map(k=>status[k]).join('、'):'全部拒绝';
export function table(headers,rows){
  return `<div class="table-wrap"><table><thead><tr>${headers.map(x=>`<th>${x}</th>`).join('')}</tr></thead>
  <tbody>${rows.map(row=>`<tr>${row.map(x=>`<td>${x}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
}

export function sampleOptions(ctx,data,ids){
  const e=ctx.esc,io=ctx.user.mode!=='full';
  const key=x=>JSON.stringify([x.source_target,x.source_environment,x.request_id]);
  const seen=new Set(),repeated=new Set();
  for(const sample of data.samples){
    const id=key(sample);
    if(seen.has(id))repeated.add(id);
    seen.add(id);
  }
  return data.samples.map((x,i)=>`<label class="opt-sample" data-source="${e(x.source)}">
        <input type="checkbox" name="sample_ids" data-scope-sample="${e(x.id)}" data-request="${e(x.request_id)}" data-domain="${e(JSON.stringify([x.source_target,x.source_environment]))}" value="${e(x.id)}" ${(ids?ids.includes(x.id):i<500)?'checked':''}>
        <span><b>${e(x.title)}</b><small>${e(x.id)} · ${e(x.request_id)} · v${e(x.revision)} · 第 ${e(x.turn??'—')} 轮</small>
        ${x.source==='本地样本'?'':'<small>批次 '+e(x.source)+'</small>'}
        ${repeated.has(key(x))?'<small>回复摘录 · '+e(x.response||'原始回复缺失')+'</small>':''}
        <small data-duplicate hidden class="err">同一请求保留一版</small>
        ${io?'':`<small>实例 ${e(x.source_target||'未声明')} · 环境 ${e(x.source_environment||'未声明')}</small>`}</span>
        ${badge(status[x.status]||'需补证',x.status?'':'warn')}</label>`).join('')||'暂无开发样本。请先导入或连接来源。';
}

export function setup(ctx,data,sourceId,copy){
  const e=ctx.esc, cfg=copy?.config||{}, ids=sourceId?[sourceId]:cfg.sample_ids, io=ctx.user.mode!=='full';
  const date=cfg.objective===dateObjective;
  const num=(k,t,v,min,max)=>optionNum(k,t,cfg[k]??v,min,max);
  const manual=data.flows?.find(x=>x.id===data.selected)?.nodes.some(x=>x.use==='optimizer.rules@1');
  const sources=[...new Set(data.samples.map(x=>x.source))];
  return `<form data-plan class="opt-grid">
    <section class="panel opt-stack">
      <div><span class="opt-kicker">01　冻结依据</span><h2>${io?'只读核验':'选择开发样本'}</h2></div>
      <label class="field">任务名称<input name="name" required maxlength="70" value="${e(copy?cfg.name.slice(0,62)+' · 副本':io?'只读表述 · 补证清单':successTitle)}"></label>
      ${io?'':`<label class="field">调优目标<select name="objective" aria-label="调优目标" required>
        ${data.issue&&!copy?'<option value="" selected disabled>请核对原问题并选择目标</option>':''}
        <option value="${successObjective}">减少未确认即承诺成功的误报</option>
        <option value="${dateObjective}" ${date?'selected':''}>日期与时刻继承 · 人工交接</option>
      </select></label><small data-objective-note>${data.issue&&!copy?'请按原问题选择目标。无法对应时，请返回原单继续核实。':date?dateNote:successNote}</small>`}
      ${io?'':`<label class="opt-check"><input type="checkbox" data-compare ${data.issue?'disabled':''} aria-label="跨来源只读比较" ${cfg.compare_only?'checked':''}> 跨来源只读比较</label>
        <small data-scope-note role="status"></small>`}
      <div class="opt-between"><label class="opt-check"><input type="checkbox" data-all> 当前范围全选</label>
       <select data-filter aria-label="筛选来源"><option value="">所有来源</option>${sources.map(s=>`<option>${e(s)}</option>`).join('')}</select></div>
      <div class="opt-samples">${sampleOptions(ctx,data,ids)}</div>
      <div class="opt-between"><strong data-count></strong><small>最多 500 笔，同一请求只选一条</small></div>
      ${help(io?'只生成证据缺口清单，不判定真实业务结果。':'用回复时点的状态回放规则。缺证样本独立交接，历史对话原文与本地规则结果分别保留。')}
    </section>
    <section class="panel opt-stack">
      <div><span class="opt-kicker">02　设置执行路径</span><h2 data-path-title>${io?'缺证交接':date?'核对日期与时刻':'规则搜索与通过条件'}</h2></div>
      ${io?help('保留样本标识、请求标识和缺失字段。等待外部提供状态、发生及可见时间。'):
      `<div class="opt-formula" data-date-info ${date?'':'hidden'}><b>按轮次核对原始证据</b><span>查看已有金标与原始判定。此任务不执行成功话术回放、独立验收或分流。</span></div>
      <fieldset class="opt-stack opt-rule-fields" data-rule-fields ${date?'disabled hidden':''}><div class="opt-formula"><b>允许调整 R-17 的成功条件</b><span>时点状态 → 是否回复成功 → 用冻结标准核验</span></div>
      <label class="field">执行流程<select data-workflow><option value="">内置模板 · 受限搜索</option>
       ${data.flows.map(x=>`<option value="${e(x.id)}" ${data.selected===x.id?'selected':''} ${x.unavailable?'disabled':''}>${e(x.name)} · v${x.revision} · ${x.id.slice(-5)}${x.unavailable?' · 组合工具不可用':''}</option>`).join('')}</select></label>
      <small data-rule-note ${manual?'':'hidden'}>已绑定自定义规则。按互斥条件执行单次回放，未通过则转复核。</small>
      <label class="field">搜索策略<select name="strategy" ${manual?'disabled':''}><option value="incremental">按误报分布逐项收紧</option>
        <option value="strict" ${cfg.strategy==='strict'?'selected':''}>直接验证仅允许明确确认</option></select></label>
      <div class="opt-inputs">${num('max_rounds','轮数上限',3,1,3)}${num('max_candidates','每轮候选上限',2,1,2)}
      ${num('max_replays','回放额度（条）',2000,1,2000)}${num('max_minutes','搜索时限（分钟）',20,1,20)}</div>
      ${num('max_errors','开发集允许的剩余误报数',0,0,500)}
      <small>误报必须减少，正确确认不得损失，未知数不能增加。独立验收始终要求零误报。</small>
      <details><summary>本地分流计划与保护条件</summary><div class="opt-inputs">
      <label class="field">观测来源<select name="observation_source"><option value="generated">本地模拟 · 仅演练</option><option value="imported" ${cfg.observation_source==='imported'?'selected':''}>逐笔导入 · 隔离复算</option></select></label>
      ${num('pct','每组分流（%）',5,1,50)}${num('min_users','每组最少用户数',30,10,500)}
      ${num('coverage_pct','最低覆盖率（%）',95,80,100)}${num('max_handoff_pct','最高转人工率（%）',10,0,20)}
      ${num('duration_minutes','最长观察（分钟）',60,1,2880)}</div></details></fieldset>`}
      <button class="btn primary" type="submit">${io?'生成补证清单':date?'核对日期并交接':'冻结快照并创建任务'}</button>
    </section></form>`;
}

const isAutomating=r=>['queued','running'].includes(r.automation?.status);
const jobLabels={queued:'已排队',running:'执行中',completed:'调度结束',failed:'执行失败',cancelled:'已取消'};

export function automationNotice(ctx,r){
  const job=r.automation;
  if(!job||r.restricted)return '';
  const active=isAutomating(r);
  const track=ctx.automationEnabled===true&&ctx.user.role==='fde'&&ctx.user.mode==='full';
  const retry=retryStatus(r);
  const message=retry?.message||(active||(job.auto_gate?r.eligibility==='current':r.state==='candidate')?job.message:'');
  return `<div class="opt-between opt-help" role="status">
    <div><b>后台迭代 · ${retry?.label||jobLabels[job.status]}</b>　${ctx.esc(message)}
      <small>由 ${ctx.esc(job.requested_by)} 发起 · ${when(job.updated_at)} 更新</small></div>
    ${active?(track?jump('automation/'+r.id,'跟踪后台进度','primary'):button('refresh','刷新进度')):''}
  </div>`;
}

export function progress(r){
  const steps=['冻结样本','搜索与回放','独立验收','独立审批','暂存核验','观察与恢复'];
  const idx=r.restore?.verified?6:r.verified?5:r.approved_by?4:verifiedRun(r)?3:r.winner?2:1;
  const paused=r.storage_retry?.review_only||['review','stopped','rejected','stable'].includes(r.state);
  return `<ol class="opt-track">${steps.map((label,i)=>`<li class="${i<idx?'done':i===idx&&!paused?'current':''}">
    <span>${i<idx?'✓':i+1}</span>${label}</li>`).join('')}</ol>`;
}
export function log(ctx,r){
  const e=ctx.esc;
  // A batch receipt records the state at that time, never a live traffic signal.
  const atEvent=s=>s==='running'?badge('当时已分流'):state(s);
  return `<details class="panel opt-log"><summary>运行记录 · ${r.history.length} 次状态更新</summary>
    ${table(['版本','动作','操作者','时间','当时状态与备注'],r.history.map(x=>[
      'v'+x.version,actions[x.action]||e(x.action),x.actor==='system'?'系统'+(x.detail.automation?' · '+e(x.detail.automation.requested_by)+' 发起':''):e(x.actor),when(x.at),
      atEvent(x.state)+' '+e(x.detail.note||'')]))}</details>`;
}
export function historical(ctx, r) {
  if (!r.gate && !r.historical_check) return '';
  const check = r.historical_check;
  return `<div data-historical-check class="opt-formula"><div>${badge(historicalLabel(check),check?.passed?'good':'warn')}</div>
    <span>${ctx.esc(historicalSummary(check))}</span>
    ${check?.reason && check.reason!==r.reason ? `<small>${ctx.esc(check.reason)}</small>` : ''}</div>`;
}

function dateResults(ctx,r) {
  const e=ctx.esc, checks=r.objective_checks||[], review=r.objective_review;
  const versions=[...new Map(checks.map(c=>[c.field,c.rule_revision])).entries()].map(([key,frozen])=>{
    const current=review?.rules?.[key];
    return e(key)+'规则 v'+e(frozen??'未知')+(Number.isInteger(current)&&current!==frozen?' → v'+e(current):'');
  });
  return `<section class="panel opt-stack" data-objective><div class="opt-between"><h2>日期与时刻继承</h2>${badge('人工交接','warn')}</div>
    ${help(dateNote)}
    ${review?.current===false?'<p role="alert">交接依据已变化，以下仅供历史核对。'+(review.issue_changed?'请返回原问题单核对当前进度。':'请复用配置重新冻结样本和规则。')+'</p>':''}
    ${versions.length?'<small>'+versions.join(' · ')+'</small>':''}
    ${checks.length?table(['样本','金标版本','轮次','核对项','原始判定'], checks.map(c=>[
      `<a href="#samples/${encodeURIComponent(c.sample_id)}/eval/${encodeURIComponent(c.gold_version)}">${e(c.sample_id)}</a>`,e(c.gold_version??'—'),e(c.turn??'—'),
      e(c.field)+' · '+e(c.stage),dateVerdict(c.result)])):'<p class="muted">当前没有可展示的逐轮判定。</p>'}
    </section>`;
}

export function gate(r){
  if(!r.gate)return '';
  const g=r.gate;
  return `<section class="panel opt-stack"><div class="opt-between"><h2>独立验收 · GS-07</h2>${badge(verifiedRun(r)?'验收通过':g.passed?'仅模拟通过':'需复核',verifiedRun(r)?'good':'warn')}</div>
    <div class="opt-tiles">${tile('非确认误报',g.false_claims+' / 80','要求 0 条')}${tile('保留正确确认',g.valid_confirmations+' / 120','要求 120 条')}${tile('隔离用例',g.total,'一次性规则验收')}</div>
    <small>固定测试向量，仅评估回复条件。重复状态的合成样本不能证明真实业务收益。</small></section>`;
}

function replayPane(ctx,r){
  const e=ctx.esc;
  if(!r.snapshot)return '';
  if(!r.replay_order?.length&&!r.evidence_requests.length)return '';
  if(!r.replay_order?.length) return `<section class="panel opt-stack"><h2>${r.config.objective===dateObjective?'人工交接清单':'补证清单'}</h2>
    ${table(['样本','请求',r.config.objective===dateObjective?'待处理项':'需补充的证据'],r.evidence_requests.map(x=>[e(x.sample_id),e(x.request_id),e(x.need)]))}
    <div>${r.objective_review?.current===false?jump('optimization/copy/'+r.id,'重新核对交接依据'):button('export','下载交接清单')}</div></section>`;
  const allow=(r.winner||r.leader)?.allow||['CONFIRMED'];
  return `<section class="panel opt-stack"><div class="opt-between"><h2>沙盒回放</h2>${badge('冻结输入 · 禁止外部写入')}</div>
    <p class="muted">勾选哪些业务状态可以回复“已预约成功”。手动试算不会修改已冻结的调优计划。</p>
    <div class="row">${Object.entries(status).map(([id,name])=>`<label class="opt-check">
      <input type="checkbox" name="opt-allow" value="${id}" ${allow.includes(id)?'checked':''}> ${name}</label>`).join('')}
      ${button('replay','运行双版本回放','primary')}</div>
    <div data-results aria-live="polite"></div>
    <details><summary>查看冻结输入 · ${r.snapshot.length} 条</summary>
      ${table(['样本与轮次','请求','时点状态','原始回复摘录'],r.snapshot.map(x=>[e(x.id)+' · '+e(x.turn??'—'),e(x.request_id),
        status[x.status]||'缺证',e(x.response||'无')]))}
      ${r.evidence_requests.length?button('export','下载补证清单'):''}
    </details></section>`;
}

export function playback(ctx,res){
  const e=ctx.esc;
  const display=x=>`<span class="opt-reply">${e(x.reply)}</span>${badge(verdicts[x.verdict],x.verdict==='false_claim'||x.verdict==='lost'?'bad':x.verdict==='unknown'?'warn':'good')}`;
  return `<div class="opt-stack"><div class="opt-between"><b>开发集试算 · ${res.candidate.known} 笔可比</b>
      ${badge(res.qualified?'满足开发条件':'未达到开发条件',res.qualified?'good':'warn')}</div>
    ${historical(ctx,res)}<div data-intent-trial>${intentDetail(res.intent_check,e,status)}</div>
    ${table(['样本 / 状态','模拟基线 R-17 v18','手动候选','首次分歧'],res.comparisons.map(x=>[
      `<b>${e(x.id)}</b><small>${status[x.status]||'缺证'}</small>`,display(x.baseline),display(x.candidate),
      x.blocked?'不能回放':x.first_divergence?'成功条件':'无']))}
    <small>外部写入 ${res.external_writes} 次 · 命中缺证项时跳过评分，不读取线上数据。</small></div>`;
}

export function sourceSummary(ctx,r){
  if(r.restricted||!r.source_scopes?.length)return '';
  const e=ctx.esc, compare=r.config.compare_only;
  const counts=item=>item?e(item.false_claims)+' / '+e(item.known):'—';
  if(!compare)return `<small data-source-scopes>${r.source_scopes.map(x=>`来源实例 ${e(x.target_id)} · 环境 ${e(x.environment||'未声明')} · ${x.count} 条`).join('，')}</small>`;
  return `<div class="opt-stack" data-source-scopes>
      <h3>按来源核对 · 仅供比较</h3>
      ${table(['实例 / 环境','样本','原话误报 / 可判','模拟误报 / 可判','后续处理'],r.source_scopes.map((x,i)=>[
        e(x.target_id)+' / '+e(x.environment||'未声明'),e(x.count),counts(x.observed),counts(x.baseline),
        x.sample_ids?.length&&ctx.user.role==='fde'?`<a href="#optimization/split/${encodeURIComponent(r.id)}/${i}">按此来源新建</a>`:'—']))}
      </div>`;
}

export function optimize(ctx,r){
  const fde=ctx.user.role==='fde';
  const cfg=r.config;
  const top=r.leader?.score||r.baseline;
  const active=isAutomating(r);
  const launch=ctx.automationEnabled===true&&fde&&ctx.user.mode==='full'&&!active&&['ready','candidate'].includes(r.state)
    ?jump('automation/'+r.id,'后台自动迭代','primary'):'';
  const next=fde&&r.state==='ready'?button('step','执行一轮','',active)+button('search','自动搜索至停止条件',launch?'':'primary',active):
    fde&&r.state==='candidate'?button('gate','仅一次 · 提交独立验收',launch?'':'primary',active):
    verifiedRun(r)?jump('experiments/'+r.id,'查看审批与实验','primary'):'';
  if(cfg.compare_only)return '';
  if(cfg.objective===dateObjective)return dateResults(ctx,r)+replayPane(ctx,r);
  if(r.state==='handoff')return replayPane(ctx,r);
  return `<section class="panel opt-stack">
    <div class="opt-between"><h2>规则迭代</h2><div class="row">${next}${launch}</div></div>
    <p data-objective>调优目标 · 减少未确认即承诺成功的误报</p>
    <div class="opt-tiles">
      <div class="opt-tile" data-observed><small>历史原话误报 / 可判</small><strong>${r.observed?r.observed.false_claims+' / '+r.observed.known:'—'}</strong><small>${r.observed?'待核实 '+r.observed.unknown+' 笔':'未保存原话判定'}</small></div>
      <div class="opt-tile" data-simulation><small>模拟基线误报 / 可判</small><strong>${r.baseline.false_claims} / ${r.baseline.known}</strong><small>R-17 v18 规则回放</small></div>
      <div class="opt-tile" data-candidate><small>候选误报 / 可判</small><strong>${r.leader?top.false_claims+' / '+top.known:'—'}</strong><small>允许剩余 ${cfg.max_errors} 笔</small></div>
    </div>
    ${historical(ctx,r)}
    <p class="muted">回放用量 ${r.used} / ${cfg.max_replays} 条 · 已执行 ${r.rounds.length} / ${cfg.max_rounds} 轮 · 回放缺证 ${r.baseline.unknown} 笔。模拟改善仍需历史复核。</p>
    ${r.rounds.length?intentReport(r,ctx.esc,status,policyLabel):
       help(r.workflow?.nodes.some(x=>x.use==='optimizer.rules@1')?'此流程采用自定义状态分支，只执行已冻结的规则。':cfg.strategy==='strict'?'本轮将直接测试只有确认后才答复成功。':'每轮根据误报最多的状态分别生成收紧规则，仅用开发集反馈继续迭代。')}
    <details><summary>运行约束与快照</summary><p>每轮至多 ${cfg.max_candidates} 个候选，搜索时限 ${cfg.max_minutes} 分钟。独立验收失败后停止迭代。</p>
      <small>快照 ${r.snapshot_digest} · 判定器 ${r.judge}</small></details>
  </section>${gate(r)}${replayPane(ctx,r)}`;
}
