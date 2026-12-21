import { formatUncertainty } from './review-score.js';
import { answerPage, sceneMarkup, invitePage, trialQuestion } from './review-answer.js';

const base = '/api/reviews';
const sampleLimit = 50; // Same limit as reviews.Plan.samples.
const statuses = {
  invited: '待领取', started: '作答中', submitted: '已封存', declined: '已回避',
  superseded: '已转新版', stale: '题面已变化', expired: '已过期', revoked: '已撤回', replaced: '已改派', collecting: '收集中',
  disputed: '待仲裁', arbitrating: '仲裁中', adjudicated: '已裁决', ready: '待复核',
  frozen: '金标已冻结', accepted: '评分已验收', needs_evidence: '待补证'
};
const kindLabel = k => k === 'label' ? '事实盲标' : '匿名盲评';
const time = iso => new Date(iso).toLocaleString('zh-CN', {month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'});
function badge(key) {
  const level = ['frozen','accepted','submitted','ready'].includes(key) ? 'good' :
    ['disputed','declined','expired','stale','needs_evidence','arbitrating'].includes(key) ? 'warn' : '';
  return `<span class="badge ${level}">${statuses[key] || '状态待核实'}</span>`;
}
function provenance(x,e){
  if(!x) return '历史批次 · 未留存筛选条件';
  return x.origins.map(o=>o.kind==='search'?'关键词「'+e(o.query)+'」':o.kind==='manual'?'手工选样':'规则 · '+[o.tag&&'标签「'+e(o.tag)+'」',o.min_turns&&'至少 '+o.min_turns+' 轮'].filter(Boolean).join('、')).join(' ＋ ')+(x.source==='business'?' · 业务评分 '+(x.raw??'待补')+'（'+(x.direction==='lower'?'低分优先':x.direction==='higher'?'高分优先':'方向待选')+'）':'')+(x.correction?' · 已补录，依据「'+e(x.correction.reason)+'」':'');
}
function stat(num, label) {
  return `<div class="rev-stat"><span>${label}</span><strong>${num}</strong></div>`;
}
function header(title, description) {
  return `<div class="page-head"><div><h1>${title}</h1><p>${description}</p></div></div>`;
}
function empty(title, note) {
  return `<div class="rev-empty"><strong>${title}</strong><p>${note}</p></div>`;
}
function bind(root, selector, handler) {
  root.querySelectorAll(selector).forEach(b => b.addEventListener('click', async event => {
    event.preventDefault();
    if (b.disabled) return;
    b.disabled = true;
    try {await handler(b.dataset, b)}
    catch (e) {
      const ref = root.querySelector('.rev-error');
      if (ref) {ref.textContent=e.message; ref.hidden=false;ref.scrollIntoView({block:'nearest'});}
    } finally { if (b.isConnected) b.disabled=false; }
  }));
}
function createDialog(ctx, title, contents, onDone) {
  const el = document.createElement('dialog');
  el.className='rev-modal';
  el.setAttribute('aria-label',title);
  el.innerHTML=`<div class="rev-modal-head"><h2>${ctx.esc(title)}</h2><button class="btn ghost" data-close aria-label="关闭">关闭</button></div>
    <div class="rev-modal-body stack"><div hidden class="rev-error" role="alert"></div>${contents}</div>`;
  ctx.root.append(el);
  el.querySelector('[data-close]').onclick=()=>el.close();
  el.addEventListener('close',()=>{el.remove();onDone?.();},{once:true});
  el.showModal();
  return el;
}

async function distribute(ctx) {
  const {root,esc:e,api,toast} = ctx;
  const initial = ctx.hash.split('/').slice(1).join('/');
  // A dashboard link names a campaign, never a sample search or the latest survey.
  let focus = /^progress\/([^/]+)$/.exec(initial)?.[1];
  const create = initial==='select/new';
  const resume = /^evidence\/([^/]+)$/.exec(initial)?.[1];
  let queue = await api(base+'/campaigns');
  const origin = resume && queue.items.find(c=>c.items.some(x=>x.id===resume));
  const prior = origin?.items?.find(x=>x.id===resume);
  if(resume && (!prior || prior.evidence || !(prior.question_changed || prior.state==='needs_evidence'))){
    root.innerHTML=header('核对补证','原题状态已变化或当前不可见，请返回回收页核对。')+
      '<button class="btn" data-back-progress>返回回收与质检</button>';
    bind(root,'[data-back-progress]',()=>ctx.go(origin?'reviews/progress/'+encodeURIComponent(origin.id):'reviews'));
    return;
  }
  const startId = prior?.sample || (initial && !focus && !create ? decodeURIComponent(initial) : '');
  let tab = focus || (!startId && !create && queue.items.length) ? 'progress' : 'select';
  let selected = new Set(), named = false, experts = [], candidates = [], tags = [], reviewId = focus || queue.items[0]?.id;
  function pinProgress(id){
    // A refresh must return to this verified campaign even if another one
    // for a different sample has since become the latest in the queue.
    focus=id;
    history.replaceState(history.state,'','#reviews/progress/'+encodeURIComponent(id));
  }
  const defaults={q:'',min_turns:0,threshold:80,tag:'',source:'priority',direction:''};
  let filters = {...defaults,q:startId}, corrections=new Map();
  let followTarget=Boolean(startId);
  function scope(ids){
    const {threshold,...selection}=filters;
    selection.corrections=Object.fromEntries([...corrections].filter(([id])=>ids.includes(id)));
    return {selection,threshold};
  }
  let form = {title:'',kind:origin?.kind || 'label',hours:48,experts:[]};
  async function fetchCases(nextFilters, first=false) {
    const data = await api(base+'/candidates?'+new URLSearchParams(nextFilters));
    filters=nextFilters;
    if (filters.q!==startId) followTarget=false;
    corrections.clear();experts=data.experts; candidates=prior?data.items.filter(x=>x.id===prior.sample):data.items; tags=data.tags;
    if (first) form.experts=experts.map(x=>x.id);
    // Keyword search can also return other IDs and conversations mentioning this ID.
    selected = new Set(candidates.filter(x=>x.count && (followTarget ? x.id===startId : first || selected.has(x.id))).map(x=>x.id));
  }
  await fetchCases(filters,true);
  // The tab and the refresh button can issue overlapping reads of the same queue.
  let progressRead=0;
  async function readProgress(_,button) {
    const turn=++progressRead, id=reviewId;
    const current=()=>turn===progressRead && button.isConnected && reviewId===id;
    let latest;
    try {latest=await api(base+'/campaigns');}
    catch(error) {if(current()) throw error; return;}
    if(!current())return;
    queue=latest;tab='progress';page();
    const trigger=button.matches('[data-refresh]')?'[data-refresh]':'[data-tab=progress]';
    root.querySelector(trigger)?.focus({preventScroll:true});
  }
  function page() {
    root.innerHTML=`${header('问卷评测','从已接入的业务样本选题，在本租户内分发给独立专家。')}
      <div class="rev-tabs"><button data-tab="select" class="${tab==='select'?'is-current':''}">选样与分发</button>
        <button data-tab="progress" class="${tab==='progress'?'is-current':''}">回收与质检 <span>${queue.items.length}</span></button></div>
      <div class="rev-error" hidden role="alert"></div><div class="rev-area"></div>`;
    bind(root,'[data-tab=progress]',readProgress);
    bind(root,'[data-tab=select]',()=>{tab='select';page();});
    if(tab==='select') selection(); else progress();
  }
  function unavailable() {
    // Discard the stale preview and any invitations previously displayed for it.
    reviewId=undefined;
    selected.clear(); corrections.clear(); candidates=[];
    tab='select';page();
    const warning=root.querySelector('.rev-error');
    warning.textContent='无法核对原活动的邀请结果。请先查看回收与质检，再重新筛选，勿重复分发。';
    warning.hidden=false;
    warning.scrollIntoView({block:'nearest'});
  }
  function selection(){
    const area=root.querySelector('.rev-area');
    const target=candidates.find(c=>c.id===startId);
    const blocked=prior&&(!target?.complete || target.revision<=prior.revision);
    const targetNote=target
      ? (target.count?'':`${e(target.reason)}。请核对评分和筛选条件。`)
      : '当前没有符合筛选条件的原样本。';
    area.innerHTML=`<div class="rev-workspace">
      <section class="panel rev-pool">
        <div class="rev-between"><h2><span class="rev-step">01</span> 选择评测样本</h2><span class="muted">${candidates.length} 条匹配</span></div>
        ${prior?`<div class="rev-info">${e(prior.sample)} · 原题 v${prior.revision} · ${kindLabel(origin.kind)}<br>${blocked?'请先补齐可见材料并更新版本，再刷新核对。':'当前 v'+target.revision+'，仅可为该原题补证。'}</div>`:''}
        <form class="rev-filters">
        <label class="field"><span>关键词或编号</span><input name="q" maxlength="160" value="${e(filters.q)}" placeholder="搜 ID、对话、标签"></label>
        <label class="field"><span>场景标签</span><select name="tag"><option value="">全部标签</option>${tags.map(t=>`<option value="${e(t)}" ${t===filters.tag?'selected':''}>${e(t)}</option>`).join('')}</select></label>
        <label class="field"><span>最少轮次</span><input type="number" name="min_turns" min="0" value="${filters.min_turns}"></label>
        <label class="field"><span>优先分 ≥</span><input name="threshold" type="number" min="0" max="100" step=".01" value="${filters.threshold}"></label>
        <button class="btn" type="submit">筛选</button>
        <label class="field"><span>评分来源</span><select name="source"><option value="priority">租户优先分</option><option value="business" ${filters.source==='business'?'selected':''}>业务评分</option></select></label>
        <label class="field" data-direction ${filters.source==='business'?'':'hidden'}><span>业务评分方向</span><select name="direction"><option value="">请选择方向</option><option value="higher" ${filters.direction==='higher'?'selected':''}>高分优先</option><option value="lower" ${filters.direction==='lower'?'selected':''}>低分优先</option></select></label>
        </form>
        ${startId && filters.q===startId && targetNote ? `<div class="rev-info" data-target-note role="status"><b>${e(startId)}</b> 未选中，${targetNote}</div>` : ''}
        <div class="rev-between rev-note"><span>不确定性 ≥ 0.60 时由两人独立判断</span><div class="row"><button class="rev-text" data-all>选择全部达标项</button><button class="rev-text" data-clear>清空选择</button></div></div>
        <div class="rev-pool-items">
        ${candidates.map((c,i)=>`<div class="rev-case ${!c.count?'is-muted':''}">
          <label><input type="checkbox" name="sample" value="${i}" ${selected.has(c.id)?'checked':''} ${!c.count?'disabled':''}>
          <span class="rev-case-main"><b>${e(c.title)}${c.complete?"":" · 待补证"}</b><span>${e(c.id)} · ${c.turns} 轮 · ${e(c.tags.join(' / '))}</span><span>${provenance(c.selection,e)}</span></span></label>
          <div class="rev-ranking"><b>${c.score ?? '—'}</b><small>优先分</small></div>
          <div class="rev-ranking"><b>${formatUncertainty(c.uncertainty)}</b><small>不确定性</small></div>
          <span class="badge ${c.count?'':'warn'}">${e(c.reason)}</span>
          <div class="rev-actions"><button class="rev-text" data-inspect="${i}">看原文</button>${c.blocked.length?`<button class="rev-text" data-repair="${i}">修正</button>`:''}</div></div>`).join('')||empty('没有匹配的样本','请调整关键词、标签或轮次。')}
        </div>
        <div class="rev-between rev-note"><span>仅展示有权使用的样本，排除独立验收集。</span><button class="rev-text" data-reset>清除筛选</button></div>
      </section>
      <section class="panel rev-panel stack">
        <h2><span class="rev-step">02</span> 设置问卷</h2>
        <label class="field"><span>活动名称 · 仅内部可见</span><input id="rev-title" maxlength="80" placeholder="例如：预约改期 · 日期理解" value="${e(form.title)}"></label>
        <div class="rev-kind">${[['label','标注期望值','独立填写事实字段'],['rating','评估回复','盲评两份匿名输出']].map(([k,t,d])=>`<button class="rev-choice" data-kind="${k}" ${prior?'disabled':''} aria-pressed="${form.kind===k}"><b>${t}</b><small>${d}</small></button>`).join('')}</div>
        <div><div class="rev-between"><b>独立专家池</b><span class="muted">${experts.length} 人</span></div>
        <div class="rev-experts">${experts.map((x,i)=>`<label><input type="checkbox" name="expert" value="${i}" ${form.experts.includes(x.id)?'checked':''}>${e(x.name)}</label>`).join('')||'<span>请先配置专家。</span>'}</div></div>
        <label class="field"><span>从发起到截止</span><select id="rev-hours">${[[24,'24 小时'],[48,'48 小时'],[72,'3 天'],[168,'7 天']].map(([n,l])=>`<option value="${n}" ${form.hours===n?'selected':''}>${l}</option>`).join('')}</select></label>
        <div class="rev-tally" role="status"></div>
        <button data-preview class="btn primary">预览问卷与指派</button>
        <small class="muted">仅生成站内任务，可复制专属链接。不会向外部发送消息。</small>
      </section>
    </div>`;
    const name=area.querySelector('#rev-title');
    let filtersChanged=false;
    function tally() {
      const chosen=candidates.filter(c=>selected.has(c.id));
      const assignments=chosen.reduce((sum,c)=>sum+c.count,0);
      const excess=chosen.length-sampleLimit;
      area.querySelector('.rev-tally').innerHTML=`已选 <b>${chosen.length}</b> 条样本，共 <b>${assignments}</b> 份初标任务<br>已选 ${form.experts.length} 位专家 · 每批最多 ${sampleLimit} 条样本`+
        (excess>0?`<br><strong>请至少取消 ${excess} 条后再预览。</strong>`:'')+
        (filtersChanged?'<br>筛选条件已修改，请先点击「筛选」。':'');
      area.querySelector('[data-preview]').disabled=blocked||filtersChanged||excess>0||!chosen.length||!form.experts.length;
      if(!named) name.value=form.title=(chosen.length>1?'多场景质检':(chosen[0]?.title||'场景').slice(0,64))+' · '+kindLabel(form.kind);
    }
    name.oninput=()=>{named=true;form.title=name.value;};
    area.querySelector('#rev-hours').onchange=ev=>form.hours=Number(ev.target.value);
    area.querySelectorAll('input[name="sample"]').forEach(box=>box.onchange=()=>{
      followTarget=false;
      const id=candidates[box.value].id;
      if(box.checked) selected.add(id); else selected.delete(id);
      tally();
    });
    area.querySelectorAll('input[name="expert"]').forEach(box=>box.onchange=()=>{
      form.experts=[...area.querySelectorAll('input[name="expert"]:checked')].map(b=>experts[b.value].id);
      tally();
    });
    area.querySelector('[name=source]').onchange=ev=>{area.querySelector('[data-direction]').hidden=ev.target.value!=='business'};
    area.querySelector('form').oninput=()=>{filtersChanged=true;tally();};
    async function applyFilters(nextFilters){
      area.inert=true;
      try {await fetchCases(nextFilters);page();} catch(err){toast(err.message,'error');}
      finally {area.inert=false;}
    }
    area.querySelector('form').onsubmit=async ev=>{
      ev.preventDefault();
      const data=new FormData(ev.target);
      await applyFilters({source:data.get('source'),direction:data.get('direction'),q:data.get('q'),tag:data.get('tag'),threshold:Number(data.get('threshold')),min_turns:Number(data.get('min_turns'))});
    };
    bind(area,'[data-kind]',({kind})=>{form.kind=kind;selection();});
    bind(area,'[data-all],[data-clear]',(data)=>{
      followTarget=false;
      selected=new Set('all' in data?candidates.filter(c=>c.count).map(c=>c.id):[]);
      area.querySelectorAll('input[name=sample]').forEach(box=>box.checked=selected.has(candidates[box.value].id));
      tally();
    });
    bind(area,'[data-reset]',()=>applyFilters({...defaults}));
    bind(area,'[data-repair]',({repair})=>{
      const x=candidates[repair];
      if(x.blocked.includes('direction')){
        const direction=area.querySelector('[name=direction]');
        direction.focus();toast('请指定业务评分方向，再点击筛选。');return;
      }
      const dlg=createDialog(ctx,'核实评分依据',`<p>${e(x.id)} · v${x.revision} · 仅本次选样使用，不改写原样本。重新筛选会清除补录。</p>
        <form class="stack">${x.blocked.map(k=>`<label class="field">${k==='score'?(filters.source==='business'?'业务评分':'优先分')+'（0–100）':'不确定性（0–1）'}<input required type="number" min="0" max="${k==='score'?100:1}" step="any" name="${k}"></label>`).join('')}
        <label class="field">核对依据<input name="reason" required maxlength="240"></label>
        <button data-fix type="button" class="primary">校验并更新选样</button></form>`);
      bind(dlg,'[data-fix]',async()=>{
        const f=dlg.querySelector('form');if(!f.reportValidity()) return;
        const values=new FormData(f);
        const fix={revision:x.revision,reason:values.get('reason')};
        x.blocked.forEach(k=>fix[k]=Number(values.get(k)));
        const body=scope([]);body.selection.corrections=Object.fromEntries([[x.id,fix]]);
        const checked=await api(base+'/samples/'+encodeURIComponent(x.id)+'/check-score',{method:'POST',body});
        corrections.set(x.id,fix);candidates[repair]=checked;
        if(checked.count) {followTarget=false;selected.add(x.id);}
        dlg.close();selection();
      });
    });
    bind(root,'[data-inspect]',async({inspect})=>{
      const c=await api(base+'/samples/'+encodeURIComponent(candidates[inspect].id));
      const localMessages=c.messages.map((m,i)=>({speaker:m.role,text:m.text,key:'m'+i,turn:m.turn}));
      const excerpt=localMessages.filter(m=>[1,3].includes(m.turn)|| Math.abs(m.turn-c.cutoff)<=3);
      const renderChat=msgs=>sceneMarkup({...c,messages:msgs},e,false);
      const modal=createDialog(ctx,c.title,`<p class="muted">${e(c.id)} · 第 ${c.cutoff} 轮为检查点。原场景共 ${c.turns} 轮，当前收录 ${c.messages.length} 条消息。</p>
      <div class="rev-scene">${renderChat(excerpt)}</div>
      ${excerpt.length<localMessages.length?'<button data-full class="btn">展开所有可用记录</button>':''}
      <p class="rev-info">选样预览可见后续记录。实际答卷仅展示获准的输入前缀与当前题面。</p>`);
      bind(modal,'[data-full]',(_,b)=>{modal.querySelector('.rev-scene').innerHTML=renderChat(localMessages);b.remove();});
    });
    bind(root,'[data-preview]',async()=>{
      const payload={...form,samples:Array.from(selected),...scope(Array.from(selected))};
      if(prior)payload.evidence_for=prior.id;
      await showPreview(area,payload,experts);
    });
    tally();
  }

  async function showPreview(area,payload,roster,reissue) {
    let result;
    area.inert=true;
    try {result=await api(base+'/preview',{method:'POST',body:payload});}
    finally {area.inert=false;}
    if(!area.isConnected) return;
    if(reissue && (result.items.length!==1 || result.items[0].sample!==reissue.id ||
      result.items[0].revision!==reissue.revision)) {
      throw new Error('待预览的样本版本已变化，请刷新活动后重新核对。');
    }
    const assignments=result.items.flatMap(r=>r.assigned);
    const preview=createDialog(ctx,'确认分发范围',`
      <div class="rev-stats">${stat(result.items.length,'独立样本')+stat(assignments.length,'初标任务')+stat(new Set(assignments).size,'受邀专家')}</div>
      <div class="rev-info">${e(payload.title)} · ${payload.hours} 小时内完成<br>已排除曾接触同源题目的专家。试填仅在当前窗口中，不产生任务。</div>
      ${reissue?`<div class="rev-info">仅重发 ${e(reissue.id)} v${reissue.revision}。${payload.reissue_item?'新版独立收件，旧答卷保留在原活动。其他题继续按原计划处理。':'确认发起后，原活动停止收件，保留原记录，指派缺口不再重复计入。'}</div>`:''}
      ${result.awaiting_arbiter?'<div class="rev-info">当前暂无独立仲裁员。争议将排队，需先补齐角色再分配。</div>':''}
      <div class="rev-between"><b>受邀者题面预览</b><div class="row"><button data-size="phone" aria-pressed="false">手机</button><button data-size="wide" aria-pressed="true">桌面</button></div></div>
      ${result.items.map((r,i)=>`<details class="rev-details" ${i?'':'open'}><summary>${e(r.sample)} · ${r.assigned.map(x=>e(roster.find(y=>y.id===x).name)).join('、')}</summary>
        <small>${provenance(r.selection,e)}</small><div class="rev-trial" data-trial="${i}"></div>
      </details>`).join('')}
      <div class="rev-sticky"><span class="muted">仅生成站内邀请</span><button data-send class="btn primary">确认发起 · 生成站内邀请</button></div>`);
    preview.classList.add('rev-preview');
    preview.querySelectorAll('[data-trial]').forEach(box=>trialQuestion(box,result.items[Number(box.dataset.trial)].form,e));
    bind(preview,'[data-size]',({size})=>{
      preview.classList.toggle('rev-phone',size==='phone');
      preview.querySelectorAll('[data-size]').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.size===size)));
    });
    const operation=crypto.randomUUID();
    let record;
    bind(preview,'[data-send]',async(_,button)=>{
      if(!record) {
        try {
          record=await api(base+'/campaigns',{method:'POST',body:{...payload,digest:result.digest,operation}});
        } catch(error) {
          if(error.status===409 && preview.isConnected) return unavailable();
          throw error;
        }
        button.textContent='核对邀请结果';
      }
      const latest=await api(base+'/campaigns');
      if(!preview.isConnected) return;
      queue=latest;
      const saved=queue.items.find(x=>x.id===record?.id && x.operation===operation);
      if(!saved) return unavailable();
      reviewId=saved.id;
      pinProgress(reviewId);
      tab='progress';preview.close();page();
      // A global toast can survive navigation and falsely acknowledge the next dispatch.
      const note=document.createElement('div');
      note.className='rev-info';
      note.setAttribute('role','status');
      note.textContent=saved.revoked_at || saved.shortfall
        ? '指派状态已变化，请核对有效答卷。' : '站内邀请已生成。';
      root.querySelector('.rev-area').prepend(note);
    });
  }

  // A withdrawn, unanswered survey has no sealed judgment to reconcile.
  // Re-read the exact sample and roster without inheriting another tab's filters.
  async function offerReissue(area,c) {
    const host=area.querySelector('[data-reissue]');
    if(!host) return;
    const old=c.items[0];
    const {threshold,...selection}={...defaults,q:old.sample};
    let data;
    try {data=await api(base+'/candidates?'+new URLSearchParams({...selection,threshold}));}
    catch {
      if(host.isConnected) host.textContent='暂时无法核对新版样本，请刷新活动重试。';
      return;
    }
    if(!host.isConnected) return;
    const target=data.items.find(x=>x.id===old.sample);
    if(!target || target.revision<=old.revision) {host.remove();return;}
    const title=target.title.slice(0,64)+' · '+kindLabel(c.kind);
    const eligible=target.count && data.experts.length;
    host.innerHTML=`<b>${e(old.sample)} · v${old.revision} → v${target.revision}</b>
      <p>原邀请已全部撤回。新版按${kindLabel(c.kind)}重新选派，截止时间为发起后 48 小时。</p>
      ${eligible?'<button class="btn" data-preview>预览新版问卷与指派</button>':'请先在选样与分发核对样本和专家池。'}`;
    bind(root,'[data-reissue] [data-preview]',()=>showPreview(area,{
      samples:[target.id],kind:c.kind,title,hours:48,threshold,selection,reissue_for:c.id,
      experts:data.experts.map(x=>x.id)
    },data.experts,target));
  }

  function progress() {
    const area=root.querySelector('.rev-area');
    if(focus && reviewId===focus && !queue.items.some(item=>item.id===focus))return unavailable();
    if(!queue.items.length) {
      area.innerHTML=`<section class="panel">${empty('暂时没有评测活动','从选样开始，确认专家与题面后再发起。')}<button class="btn primary" data-start>选择样本</button></section>`;
      bind(area,'[data-start]',()=>{tab='select';page();});
      return;
    }
    const c=reviewId ? queue.items.find(x=>x.id===reviewId) : queue.items[0];
    if(!c) return unavailable();
    reviewId=c.id;
    // Creation time and title can coincide even for independent dispatches of
    // the same revision. The short reference is for display, never navigation.
    const suffixCount=new Map();
    for(const {id} of queue.items) {
      const suffix=id.slice(-8);
      suffixCount.set(suffix,(suffixCount.get(suffix)||0)+1);
    }
    const blockedCount=campaign=>campaign.items.filter(item=>item.awaiting_owner).length;
    function campaignSummary(x) {
      const suffix=x.id.slice(-8);
      const blocked=blockedCount(x);
      const ref=suffixCount.get(suffix)===1?'…'+suffix:x.id;
      const versions=x.items.slice(0,2).map(item=>e(item.sample)+' v'+item.revision);
      if(x.items.length>2) versions.push('另 '+(x.items.length-2)+' 题');
      const progress=x.revoked_at?'已撤回':x.received+' / '+x.required+' 份';
      return `<b>${e(x.title)}</b><span>${versions.join('、')} · 活动 ${e(ref)}</span>
        <span>${time(x.created_at)} · ${progress}${x.reissued_to?' · 已转新版':''}</span>
        ${blocked?`<span class="rev-owner-label">${blocked} 题复核受阻</span>`:''}`;
    }
    const blocked=blockedCount(c);
    const unavailableOwners=c.items.filter(item=>item.awaiting_owner&&!item.independence_conflict);
    const ownerConflicts=c.items.filter(item=>item.awaiting_owner&&item.independence_conflict);
    const arbiterConflicts=c.items.filter(item=>item.awaiting_arbiter&&item.independence_conflict);
    function blockerList(items,role,hint,heading=role+'独立性冲突 · '+items.length+' 题') {
      if(!items.length)return '';
      const labels=items.map(x=>`<li>${e(x.sample)} · v${x.revision}</li>`).join('');
      return `<div class="rev-conflict">
        <b>${heading}</b>
        <ul aria-label="${role}受阻样本">${labels}</ul>
        <span>${hint}</span>
      </div>`;
    }
    const stale=c.packets.some(p=>p.status==='stale');
    const withdrawn=c.packets.length && c.packets.every(p=>['revoked','replaced'].includes(p.status));
    const callable=c.packets.filter(p=>p.status==='invited'||p.status==='started');
    const gap=i=>i.state==='needs_evidence'||i.question_changed;
    const missing=c.items.filter(i=>gap(i)&&!i.evidence?.confirmed).length;
    const unresolved=c.items.filter(i=>!i.question_changed&&['disputed','arbitrating'].includes(i.state)).length;
    const resultBadge=i=>i.displaced?'<span class="badge">同版已另发</span>':i.revision_changed?badge('stale'):i.evidence?.confirmed?'<span class="badge good">补证已核对</span>':badge(i.question_changed?'stale':c.revoked_at && i.state==='collecting'?'revoked':i.state);
    function followUp(x,i) {
      if(x.reissued_to)return `<div class="rev-info rev-between"><b>${e(x.sample)} · v${x.revision} 已转新版</b><button class="rev-text" data-new-item="${i}">查看这题的新版</button></div>`;
      if(x.revision_changed)return `<div class="rev-info rev-between"><b>${e(x.sample)} · v${x.revision} 已变化</b>
        ${x.can_reissue?`<button class="btn" data-reissue-item="${i}">预览这题的新版</button>`:
          c.revoked_at||new Date(c.expires_at)<=new Date()?'收件已结束。':'请先逐份撤回包含这题的未交答卷。'}</div>`;
      if(!gap(x))return '';
      const proof=x.evidence;
      const heading=e(x.sample)+' · v'+x.revision;
      if(!proof)return `<div class="rev-info rev-between">
        <span><b>${heading}</b> · ${x.question_changed?'原题已变化，不能继续复核。':'待补证。'}请补齐材料后重新核对快照。</span>
        <button class="rev-text" data-resume-review="${i}">核对原样本</button></div>`;
      return `<div class="rev-result">
        <b>${heading} → v${proof.revision} · ${proof.confirmed?'补证已核对':'新版已复核，待核对补证'}</b>
        <small>原题${x.question_changed?'已失效':'曾退回补证'}，保留原始答卷。核对只更新待办，不改变原题结论。</small>
        <div class="rev-between"><button class="rev-text" data-evidence="${i}">查看 v${proof.revision} 复核结果</button>
        ${proof.confirmed?'':'<button class="btn" data-reconcile="'+i+'">确认补证对应原题</button>'}</div></div>`;
    }
    const accepted=c.items.filter(i=>['frozen','accepted'].includes(i.state)).length;
    const percentage=c.required?Math.round(c.received/c.required*100):0;
    const effective=c.effective ? c.received+' / '+c.effective : '无有效指派';
    const submitted=c.effective_packets?c.submitted_packets+' / '+c.effective_packets:'无有效答卷';
    area.innerHTML=`<div class="rev-progress-layout">
      <section class="panel rev-campaigns">
        <div class="rev-between"><h2>评测活动</h2><button class="rev-text" data-refresh>刷新</button></div>
        ${queue.items.map((x,i)=>`<button class="rev-campaign" data-campaign="${i}" aria-pressed="${x.id===c.id}">
          ${campaignSummary(x)}</button>`).join('')}
      </section>
      <div class="stack">
        <section class="panel stack"><div class="rev-between"><div><h2>${e(c.title)}</h2><div class="muted">${kindLabel(c.kind)} · 截止 ${time(c.expires_at)}</div></div>
          <div class="row">${callable.length?'<button class="btn" data-remind>站内提醒</button>':''}${callable.length||stale?'<button class="btn danger" data-revoke-all>撤回未交答卷</button>':''}</div></div>
          ${blocked||arbiterConflicts.length?`<aside class="rev-owner-note" role="status">
            <div class="rev-handoff">活动编号 <code>${e(c.id)}</code></div>
            ${blockerList(unavailableOwners,'复核授权','初标已收齐。请将活动编号、样本号和版本交给租户管理员，核实能否恢复原金标负责人的授权。恢复后刷新活动。若无法恢复，答卷继续封存，新增负责人不会自动接手。',unavailableOwners.length+' 题复核受阻')}
            ${blockerList(ownerConflicts,'复核','请将样本号和版本交给租户管理员核对历史分工。仅恢复授权无法解除冲突，原答卷继续封存。')}
            ${blockerList(arbiterConflicts,'仲裁','请在「按样本质检」分配其他独立仲裁员。没有合适人选时，争议继续排队。')}
          </aside>`:''}
          ${stale?'<div class="rev-info" role="status">题面已变化的答卷不能继续作答或提醒。请逐份撤回受影响的答卷，再核对新版。混合答卷可单独改派仍有效的题。</div>':''}
          ${c.reissued_from?'<div class="rev-info rev-between">本题独立收件，不沿用旧答卷。<button class="rev-text" data-original>返回原活动</button></div>':''}
          ${c.reissued_to?'<div class="rev-info rev-between">原活动已停止收件。<button class="rev-text" data-reissued>查看新版活动</button></div>':''}
          ${!c.reissued_to && !c.items[0]?.displaced && withdrawn && c.received===0 && c.items.length===1 ? '<div class="rev-info" data-reissue role="status">正在核对原样本版本…</div>' : ''}
          <div class="rev-stats">${stat(c.received+' / '+c.required,'已交初标')+stat(unresolved+' / '+missing,'争议 / 缺证')+stat(accepted+' / '+c.items.length,c.kind==='label'?'已冻结金标':'已验收评分')}</div>
          <div><div class="rev-between rev-note"><span>原始应收份数 · 改派不重复计入</span><b>${percentage}%</b></div><progress value="${c.received}" max="${c.required}"></progress></div>
          <div class="rev-between"><small>按有效指派 · ${effective}　按有效答卷 · ${submitted}</small>
            ${!c.revoked_at && c.shortfall?`<span class="badge warn">仍缺 ${c.shortfall} 份独立指派</span>`:''}
          </div>
        </section>
        <section class="panel rev-packets">
          <div class="rev-between"><h2>答卷与邀请</h2><small class="muted">受邀人核验身份后方可进入</small></div>
          ${c.packets.map((p,i)=>`<div class="rev-delivery">
            <div><b>${e(p.name)}</b><div class="muted">${p.count} 题${p.reminder_at?' · 已提醒 '+time(p.reminder_at):''}</div></div>
            ${badge(p.status)}
            <div class="row">
              ${p.token?`<button class="rev-text" data-link="${i}">复制邀请</button>`:''}
              ${!c.revoked_at && !p.question_changed && !p.displaced && ['invited','started','declined','revoked'].includes(p.status) && new Date(c.expires_at)>new Date()?`<button class="rev-text" data-move="${i}">改派</button>`:''}
              ${p.recoverable_items?.length?`<button class="rev-text" data-move="${i}">仅改派有效题</button>`:''}
              ${p.token||p.status==='stale'?`<button class="rev-text is-red" data-withdraw="${i}">撤回</button>`:''}
            </div>
          </div>`).join('')}
        </section>
        ${c.review_report?`<section class="panel stack"><h2>已验收评分 · ${c.review_report.sample_count} 条</h2><p class="muted">按源数据两份输出顺序还原，先在题内汇总，再对样本等权平均。每项满分 5 分。</p>
          <div class="table-wrap"><table><thead><tr><th>匿名输出</th><th>事实一致</th><th>任务完成</th><th>交互省力</th></tr></thead>
          <tbody>${[0,1].map(i=>`<tr><td>输出 ${i+1}</td>${c.review_report.scores.slice(i*3,i*3+3).map(v=>`<td>${v.toFixed(2)}</td>`).join('')}</tr>`).join('')}</tbody></table></div></section>`:''}
        <section class="panel stack"><h2>按样本质检</h2>
          <div class="table-wrap rev-checks"><table><thead><tr><th>样本</th><th>快照</th><th>已交 / 应收</th><th>复核结果</th></tr></thead>
            <tbody>${c.items.map((x,i)=>`<tr><td>${e(x.sample)}<br><small>${provenance(x.selection,e)}</small></td><td>v${x.revision}</td><td>${x.received} / ${x.required}</td><td>${x.awaiting_owner?'<span class="badge warn">复核受阻</span>':resultBadge(x)}${x.awaiting_arbiter?`<div>${x.independence_conflict?'需更换独立仲裁员':'仲裁员暂缺，已排队'}</div><button class="rev-text" data-assign="${i}">分配独立仲裁员</button>`:''}</td></tr>`).join('')}</tbody>
          </table></div>
          ${c.items.map(followUp).join('')}
          <div class="rev-info">${unresolved?'争议项已进入独立仲裁队列。':''}发起人不能查阅、修改专家答卷。${c.kind==="rating"&&!c.review_report?"批次全部复核后，至少两题经三名不同专家评分才展示匿名均分。":""}</div></section>
      </div></div>`;
    // The narrow layout scrolls this list separately. Restore only its
    // viewport when reopening history, without moving the rest of the page.
    const list=area.querySelector('.rev-campaigns');
    if(list.scrollHeight>list.clientHeight) {
      const selected=list.querySelector('[aria-pressed="true"]');
      const overflow=selected.getBoundingClientRect().bottom-list.getBoundingClientRect().bottom;
      if(overflow>0) list.scrollTop+=Math.ceil(overflow)+8;
    }
    bind(area,'[data-reissued]',()=>ctx.go('reviews/progress/'+encodeURIComponent(c.reissued_to)));
    bind(area,'[data-original]',()=>ctx.go('reviews/progress/'+encodeURIComponent(c.reissued_from)));
    bind(area,'[data-new-item]',({newItem})=>ctx.go('reviews/progress/'+encodeURIComponent(c.items[newItem].reissued_to)));
    bind(area,'[data-reissue-item]',async({reissueItem},button)=>{
      const old=c.items[reissueItem];
      const {threshold,...selection}={...defaults,q:old.sample};
      const data=await api(base+'/candidates?'+new URLSearchParams({...selection,threshold}));
      if(!button.isConnected || reviewId!==c.id)return;
      const target=data.items.find(x=>x.id===old.sample);
      if(!target || target.revision<=old.revision)throw new Error('未找到原题的新版，请刷新后核对。');
      await showPreview(area,{
        samples:[target.id],kind:c.kind,title:target.title.slice(0,64)+' · '+kindLabel(c.kind),
        hours:48,threshold,selection,reissue_item:old.id,experts:data.experts.map(x=>x.id)
      },data.experts,target);
    });
    offerReissue(area,c);
    async function refreshAssignments(pinCampaign=false) {
      const latest=await api(base+'/campaigns');
      if(!area.isConnected || reviewId!==c.id) return;
      if(pinCampaign && !focus) pinProgress(c.id);
      queue=latest;page();
    }
    function confirmAction(dialog, request) {
      bind(dialog,'[data-confirm]',async(_,button)=>{
        try {await update(request());}
        catch(error) {
          if(dialog.isConnected && (error.status===409 || !error.status || error.status>=500)) {
            button.remove();
            const check=document.createElement('button');
            check.className='btn primary';
            check.dataset.rereadAssignments='';
            check.textContent='核对最新指派';
            dialog.querySelector('.rev-modal-body').append(check);
            bind(dialog,'[data-reread-assignments]',()=>refreshAssignments(true));
            if(error.status!==409) throw new Error('指派结果还未核实，请先查看最新名单。');
          }
          throw error;
        }
      });
    }
    async function update(body) {
      const targets=c.packets.filter(p=>body.packet ? p.id===body.packet : p.token || p.status==='stale');
      const expected=Object.fromEntries(targets.map(p=>[p.id,p.status]));
      const r=await api(base+'/campaigns/'+c.id+'/actions',{method:'POST',body:{...body,expected}});
      await refreshAssignments(body.action==='reassign');
      toast(body.action==='remind'?`已更新 ${r.count} 份站内提醒，24 小时内不重复提醒。`:'指派状态已更新。');
    }
    bind(root,'[data-resume-review]',({resumeReview})=>ctx.go('reviews/evidence/'+encodeURIComponent(c.items[resumeReview].id)));
    bind(root,'[data-evidence]',({evidence})=>ctx.go('reviews/progress/'+encodeURIComponent(c.items[evidence].evidence.campaign)));
    bind(root,'[data-reconcile]',async({reconcile})=>{
      const x=c.items[reconcile];
      await api(base+'/campaigns/'+c.id+'/items/'+x.id+'/reconcile',{method:'POST',body:{successor:x.evidence.item}});
      queue=await api(base+'/campaigns');page();
    });
    bind(root,'[data-assign]',async({assign})=>{
      await api(base+'/campaigns/'+c.id+'/items/'+c.items[assign].id+'/assign-arbiter',{method:'POST'});
      queue=await api(base+'/campaigns');page();toast('已分配给独立仲裁员。');
    });
    bind(root,'[data-refresh]',readProgress);
    bind(root,'[data-campaign]',({campaign})=>{
      const id=queue.items[campaign].id;
      if(focus || create) return ctx.go('reviews/progress/'+encodeURIComponent(id));
      pinProgress(id);
      reviewId=id;progress();
    });
    bind(root,'[data-link]',async({link},button)=>{
      const original=c.packets[link];
      const latest=await api(base+'/campaigns');
      if(!button.isConnected || reviewId!==c.id) return;
      const packet=latest.items.find(row=>row.id===c.id)?.packets.find(p=>p.id===original.id);
      if(!packet?.token || packet.token!==original.token || packet.expert!==original.expert) {
        queue=latest;page();toast('邀请已失效，请核对最新指派。');return;
      }
      const url=new URL(location.href); url.search='';url.hash='invite/'+packet.token;
      try {await navigator.clipboard.writeText(url.href);toast('已复制专属链接。仅本人可领取。');}
      catch {
        const dialog=createDialog(ctx,'复制专属链接',`<label class="field">只可交给指定的受邀人<input readonly value="${e(url.href)}"></label>`);
        dialog.querySelector('input').select();
      }
    });
    bind(root,'[data-remind]',()=>update({action:'remind'}));
    bind(root,'[data-withdraw],[data-revoke-all]',({withdraw})=>{
      const row=c.packets[withdraw];
      const dialog=createDialog(ctx,'确认撤回',`<p>${row?'撤回 '+e(row.name)+' 的答卷。':'撤回本次活动所有尚未提交的答卷。'}旧链接将失效，已封存记录仍保留。</p><button class="btn danger" data-confirm>确认撤回</button>`);
      confirmAction(dialog,()=>({action:'revoke',packet:row?.id||''}));
    });
    bind(root,'[data-move]',({move})=>{
      const row=c.packets[move];
      const retained=row.recoverable_items;
      const scope=retained?retained.map(id=>c.items.find(item=>item.id===id)):[];
      if(scope.some(x=>!x))throw new Error('题目已变化，请刷新活动。');
      const detail=retained?'仅改派 '+scope.map(x=>e(x.sample)+' v'+x.revision).join('、')+(row.displaced?'。已另发的同版题不再改派。':'。已变化的题请另行核对新版。'):'将 '+e(row.name)+' 的 '+row.count+' 题改派给其他专家。原邀请失效。';
      const dialog=createDialog(ctx,'改派给独立专家',`<p>${detail}新专家从空白答卷开始，不能看到前人的草稿。</p><label class="field">新受邀人<select>${experts.filter(x=>x.id!==row.expert).map(x=>`<option value="${e(x.id)}">${e(x.name)}</option>`).join('')}</select></label><button class="btn primary" data-confirm>确认改派</button>`);
      confirmAction(dialog,()=>({action:'reassign',packet:row.id,expert:dialog.querySelector('select').value,...(retained?{retained_items:retained}:{})}));
    });
  }
  page();
}

async function tasks(ctx) {
  const {root,user,api,go,signal}=ctx;
  const expert=user.role==='expert', arb=user.role==='arbiter';
  const sub=ctx.hash.split('/')[1];
  if(sub && !expert) return answerPage(ctx,sub);
  const headline = expert ? '我的问卷' : arb ? '独立仲裁' : '复核与冻结';
  const hint = expert ? '每份问卷由本人独立完成。离开前可以保存，提交后将封存。' : arb ?
    '先独立回答争议题，再核对匿名意见。材料不充分时可退回补证。':'核对授权范围内的证据与结论。评分验收不写入事实金标。';
  root.innerHTML=`${header(headline,hint)}
    <section class="panel rev-task-list">
      <div class="rev-between rev-task-head">
        <strong role="status"></strong>
        <button type="button" class="rev-text" data-read-tasks>刷新任务</button>
      </div>
      <div class="rev-error" role="alert" hidden></div>
      <div data-task-rows></div>
    </section>`;
  const count=root.querySelector('[role=status]');
  const refresh=root.querySelector('[data-read-tasks]');
  const error=root.querySelector('.rev-error');
  const rows=root.querySelector('[data-task-rows]');
  function show(items){
    const pending=items.filter(i=>['invited','started'].includes(i.status)).length;
    count.textContent=expert?`共 ${items.length} 份 · 待作答 ${pending} 份`:`当前任务 ${items.length} 项`;
    rows.innerHTML=items.map((i,n)=>`<div class="rev-task">
      <div class="rev-icon">${i.kind==='label'?'标':'评'}</div>
      <div class="rev-grow"><b>${kindLabel(i.kind)} · ${expert?i.count+' 题':i.required+' 份初标'}</b>
        <div class="muted">${expert?'截止 '+time(i.expires_at):'发起于 '+time(i.created_at)}
          ${i.reminder_at&&['invited','started'].includes(i.status)?' · 请及时完成':''}</div></div>
      ${badge(i.status||i.state)}
      <button class="btn ${i.status!=='submitted'?'primary':''}" data-open="${n}" ${i.status==='expired'?'disabled':''}>
        ${expert?({invited:'领取问卷',started:'继续作答',submitted:'查看回执',expired:'已截止'}[i.status]):arb?'进入仲裁':'开始复核'}</button>
    </div>`).join('')||empty('目前没有待处理任务',expert?'问卷分发后会出现在这里。':'需要你处理的独立任务将在这里列出。');
    bind(root,'[data-open]',({open})=>go(expert?'invite/'+items[open].token:'tasks/'+items[open].id));
  }
  // An assignment can move while this tab is hidden, even during the first read.
  let generation=0;
  async function read(){
    const current=++generation;
    rows.replaceChildren();
    error.hidden=true;
    count.textContent='正在核对任务…';
    refresh.disabled=true;
    if(document.hidden||signal.aborted)return;
    const request=new AbortController();
    const timeout=setTimeout(()=>request.abort(),15000);
    try{
      const {items}=await api(base+'/tasks',{signal:AbortSignal.any([signal,request.signal])});
      if(current!==generation||signal.aborted)return;
      request.signal.throwIfAborted();
      show(items);
      refresh.textContent='刷新任务';
    }catch{
      if(current!==generation||signal.aborted)return;
      count.textContent='任务待核实';
      error.textContent=request.signal.aborted?'核对任务超时，请重新读取后再继续。':'暂时无法核对任务，请重新读取后再继续。';
      error.hidden=false;
      refresh.textContent='重新读取任务';
    }finally{
      clearTimeout(timeout);
      if(current===generation&&!signal.aborted)refresh.disabled=false;
    }
  }
  refresh.onclick=read;
  document.addEventListener('visibilitychange',read,{signal});
  window.addEventListener('focus',read,{signal});
  return read();
}

function summaryPage(ctx) {
  const {root,signal}=ctx;
  root.innerHTML=`<section class="rev-overview" data-summary>
    <header class="page-head">
      <div><h1>问卷汇总</h1><p>${ctx.esc(ctx.user.tenant_name)} · FDE · 仅汇总</p></div>
      <button type="button" class="btn" data-read-summary>刷新汇总</button>
    </header>
    <div class="panel rev-workload">
      <div class="rev-between"><h2>问卷工作量</h2><small data-read-time></small></div>
      <div data-totals aria-live="polite" aria-atomic="true"></div>
    </div>
    <aside class="rev-count-note">
      <h2>如何读这些数字</h2>
      <p>每位专家每答一题计一份初标。待收只计仍有效的指派，待裁决按样本计。</p>
      <p>初标收齐后仍可能需要补证或复核。请向活动发起人确认后续进度。</p>
      <p>这里只显示当前租户的汇总。如需查看样本或分发问卷，请联系租户管理员。</p>
    </aside>
  </section>`;
  const totals=root.querySelector('[data-totals]');
  const readTime=root.querySelector('[data-read-time]');
  const refresh=root.querySelector('[data-read-summary]');
  let generation=0;
  function show({campaigns,pending,submitted,conflicts}){
    const note=!campaigns?'当前没有可见活动。':
      conflicts?'仍有样本需要裁决。':pending?'仍有初标待提交。':'待收与待裁决均为零，补证和复核进度需另行核实。';
    totals.innerHTML=`<div class="rev-stats">
        ${stat(pending,'待收初标')}${stat(submitted,'已交初标')}${stat(conflicts,'待裁决样本')}
      </div>
      <div class="rev-count-state${conflicts?' has-conflict':''}">
        <b>共 ${campaigns} 个活动</b><span>${note}</span>
      </div>`;
    const stamp=new Date();
    readTime.textContent='读取于 '+stamp.toLocaleTimeString('zh-CN',{hour12:false});
  }
  async function read(){
    // Hide old counts during a tenant, visibility or permission check. A late
    // response from an earlier read must never replace a newer projection.
    const current=++generation;
    readTime.textContent='';
    totals.textContent='正在重新核对汇总…';
    refresh.setAttribute('aria-disabled','true');
    if(document.hidden||signal.aborted)return;
    const request=new AbortController();
    const timeout=setTimeout(()=>request.abort(),15000);
    try{
      const data=await ctx.api(base+'/summary',{signal:AbortSignal.any([signal,request.signal])});
      if(current!==generation||signal.aborted)return;
      request.signal.throwIfAborted();
      const fields=['campaigns','pending','submitted','conflicts'];
      if(!data||Object.keys(data).length!==fields.length||
         !fields.every(key=>Number.isSafeInteger(data[key])&&data[key]>=0)||
         (!data.campaigns&&(data.pending||data.submitted||data.conflicts)))
        throw Error('汇总数据不完整。');
      show(data);
      refresh.textContent='刷新汇总';
    }catch{
      if(current!==generation||signal.aborted)return;
      const message=request.signal.aborted?'读取汇总超时':'暂时无法核对当前工作量';
      totals.innerHTML=`<p role="alert" class="rev-error">${message}，请重新读取。</p>`;
      refresh.textContent='重新读取汇总';
    }finally{
      clearTimeout(timeout);
      if(current===generation&&!signal.aborted)refresh.removeAttribute('aria-disabled');
    }
  }
  refresh.onclick=()=>{if(!refresh.hasAttribute('aria-disabled'))return read()};
  document.addEventListener('visibilitychange',read,{signal});
  window.addEventListener('focus',read,{signal});
  return read();
}

export async function render(ctx) {
  ctx.root.classList.add('rev-shell');
  if(ctx.user.role==='fde_summary')return summaryPage(ctx);
  if(ctx.view==='invite') return invitePage(ctx);
  if(ctx.view==='tasks') return tasks(ctx);
  return distribute(ctx);
}
