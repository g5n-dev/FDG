import {inspection} from './review-surface.js';
const base = '/api/reviews';
const metrics=['事实一致性','任务完成度','交互省力程度'];
const preferences={left:'左侧更好',right:'右侧更好',tie:'表现相当',incomparable:'不可比较'};
const dateText=iso=>new Date(iso).toLocaleString('zh-CN',{hour12:false});
const modeText=kind=>kind==='label'?'事实盲标':'匿名盲评';
const note='<div class="rev-error" hidden role="alert"></div>';

function issue(root,msg) {
  const box=root.querySelector('.rev-error');
  if(!box) return;
  box.textContent=msg;
  box.hidden=false;
  box.scrollIntoView({block:'nearest'});
}

function bind(ctx,selector,cb) {
  const root=ctx.root;
  root.querySelectorAll(selector).forEach(button=>button.onclick=async ev=>{
    ev.preventDefault();
    if(root.hasAttribute('aria-busy')) return;
    root.setAttribute('aria-busy','true');
    button.disabled=true;
    try {await cb(button.dataset,button);}
    catch(e) {issue(root,e.message);}
    finally {root.removeAttribute('aria-busy'); if(button.isConnected&&!button.hasAttribute('data-draft-locked')) button.disabled=false;}
  });
}

export function sceneMarkup(q,e,editable=true) {
  const renderMessage = (m,title) => `<div class="rev-message ${m.speaker==='user'?'is-user':''}">
    <div class="rev-between"><small>${e(title)}</small>${editable?`<button type="button" class="rev-text" data-cite="${e(m.key)}">引用</button>`:''}</div>
    <p class="rev-quote" data-source="${e(m.key)}">${e(m.text)}</p></div>`;
  const seen=new Set(q.focus||[]);
  const cut=seen.size && q.messages.length>12;
  const strip=msgs=>msgs.map(m=>renderMessage(m,`第 ${m.turn} 轮  ·  ${m.speaker==='user'?'用户':'客服'}`)).join('');
  const context=cut?`<div class="rev-focused">${strip(q.messages.filter(m=>seen.has(m.key)))}</div>
    <details class="rev-history"><summary>展开完整授权前缀 · ${q.messages.length} 条消息</summary>${strip(q.messages)}</details>`:strip(q.messages);
  return `${q.complete===false?'<p class="rev-info">材料尚未齐全。可提交现有证据或选择「材料不足」，补齐材料前不会冻结为金标。</p>':''}<div class="rev-dialogue">${context}</div>${q.outputs?`<div class="rev-output">
    ${q.outputs.map((text,n)=>renderMessage({key:'output-'+n,text},n?'匿名回复 B':'匿名回复 A')).join('')}</div>`:''}`;
}

const relations = {keep:'保持',relative:'相对变化',replace:'替换',negate:'否定'};
function refText(ref,q,e){
  if(!ref) return '';
  const msg=q.messages.find(m=>m.key===ref.key);
  return msg?`<small>${relations[ref.relation]} · 第 ${msg.turn} 轮 · ${e(ref.field)} 「${e(msg.text.slice(0,100))}」</small>`:'';
}

function answerSummary(a,e,q) {
  if(!a) return '';
  let text;
  if(a.outcome==='missing') text='材料不足';
  else if(a.outcome==='inapplicable') text='不适用';
  else if(a.expected) text=Object.entries(a.expected).map(([k,v])=>k+' · '+v).join('　');
  else text=(preferences[a.preference]||'未选择')+(a.scores?'　A '+a.scores.slice(0,3).join(' / ')+'，B '+a.scores.slice(3).join(' / '):'');
  return `<p><b>${e(text)}</b></p>
    ${(a.anchors||[]).map(x=>`<div class="rev-citation">“${e(x.quote)}”${refText(x.reference,q,e)}</div>`).join('')}
    <p class="muted">${e(a.reason||'未填写理由')}</p>`;
}

function editor(q,a,e) {
  const outcome=a.outcome||'answer';
  const scores=a.scores||Array(6).fill(null);
  return `<div class="rev-scene">
    <div class="rev-between"><h3>原始对话</h3><small>只读快照 · 至第 ${q.cutoff} 轮输入</small></div>
    ${sceneMarkup(q,e)}
    <small class="muted">选中文字后点「引用」可保留片段，直接点则引用整句。</small></div>
    <section class="rev-editor stack">
    <h2>${e(q.prompt)}</h2>
    <label class="field">作答方式<select data-outcome>${[['answer','正常作答'],['missing','材料不足，需要补证'],['inapplicable','这道题不适用']].map(([v,label])=>`<option value="${v}" ${v===outcome?'selected':''}>${label}</option>`).join('')}</select></label>
    <div class="rev-answer-fields" ${outcome!=='answer'?'hidden':''}>
    ${q.outputs?`<p class="muted">每项 1–5 分，5 分为最佳。先评分，再判断偏好。</p>
      <div class="rev-grades">${['回复 A','回复 B'].map((name,i)=>`<div><b>${name}</b>${metrics.map((m,k)=>`<label class="field"><span>${m}</span><select data-score="${i*3+k}"><option value="">未评</option>${[1,2,3,4,5].map(v=>`<option value="${v}" ${v===scores[i*3+k]?'selected':''}>${v} 分</option>`).join('')}</select></label>`).join('')}</div>`).join('')}</div>
      <label class="field"><span>您的判断</span><select data-pref><option value="">请选择</option>${Object.entries(preferences).map(([v,t])=>`<option value="${v}" ${v===a.preference?'selected':''}>${t}</option>`).join('')}</select></label>`:
      `<div class="rev-fields">${q.fields.map((k,i)=>`<label class="field"><span>${e(k)}</span><input data-answer="${i}" maxlength="500" autocomplete="off" value="${e(a.expected?.[k]||'')}" placeholder="请输入预期值"></label>`).join('')}</div>`}
    </div>
    <div><h3>引用依据</h3><div data-anchors></div></div>
    <label class="field"><span>判断理由</span><textarea data-reason maxlength="2000" placeholder="说明依据，或指出还缺少哪些材料。">${e(a.reason||'')}</textarea></label>
    </section>`;
}

function hookEditor(ctx,q,a,changed) {
  const {root,esc:e}=ctx;
  const anchors=[...(a.anchors||[])];
  const get=sel=>root.querySelector(sel);
  const sources=[...root.querySelectorAll('[data-cite]')];
  function updateHint(){
    const hint=get('[data-cite-hint]');
    if(hint) hint.textContent=needsEvidence(get('[data-outcome]').value,get('[data-pref]')?.value)
      ?'请从原文引用至少一处证据。':'引用可选，请在判断理由中说明情况。';
  }
  function refresh(){
    const box=get('[data-anchors]');
    const cited=new Set(anchors.map(x=>x.key));
    for(const button of sources){
      const active=cited.has(button.dataset.cite);
      if(button.classList.contains('is-cited')===active) continue;
      button.classList.toggle('is-cited',active);
      button.textContent=active?'已引用':'引用';
    }
    function linkControls(x,i) {
      const at=q.messages.find(m=>m.key===x.key)?.turn;
      if(!at || q.outputs || !q.messages.some(m=>m.turn<at)) return '';
      return `<div class="rev-ref"><label>关联前文<select data-ref="${i}"><option value="">不关联</option>${q.messages.filter(m=>m.turn<at).map(m=>`<option value="${m.key}" ${m.key===x.reference?.key?'selected':''}>第 ${m.turn} 轮 · ${m.speaker==='user'?'用户':'客服'} · ${e(m.text.slice(0,45))}</option>`).join('')}</select></label>
      ${x.reference?`<label>引用字段<select data-ref-field="${i}">${q.fields.map(f=>`<option ${f===x.reference.field?'selected':''}>${e(f)}</option>`).join('')}</select></label><label>语义关系<select data-ref-rel="${i}">${Object.entries(relations).map(([id,n])=>`<option value="${id}" ${id===x.reference.relation?'selected':''}>${n}</option>`).join('')}</select></label>`:''}</div>`;
    }
    box.innerHTML=anchors.map((x,i)=>`<div class="rev-citation"><span>“${e(x.quote)}”</span><button class="rev-text" data-remove="${i}">移除</button>${linkControls(x,i)}</div>`).join('')||'<small class="muted" data-cite-hint></small>';
    updateHint();
    box.querySelectorAll('[data-ref]').forEach(b=>b.onchange=()=>{
      const x=anchors[b.dataset.ref];
      if(b.value) x.reference={key:b.value,field:x.reference?.field||q.fields[0],relation:x.reference?.relation||'keep'};
      else delete x.reference;
      refresh();changed();
    });
    box.querySelectorAll('[data-ref-field]').forEach(b=>b.onchange=()=>{anchors[b.dataset.refField].reference.field=b.value;changed()});
    box.querySelectorAll('[data-ref-rel]').forEach(b=>b.onchange=()=>{anchors[b.dataset.refRel].reference.relation=b.value;changed()});
    box.querySelectorAll('[data-remove]').forEach(b=>b.onclick=()=>{anchors.splice(Number(b.dataset.remove),1);refresh();changed();});
  }
  refresh();
  sources.forEach(button=>{
    button.onmousedown=ev=>ev.preventDefault();
    button.onclick=()=>{
      const text=button.closest('.rev-message').querySelector('.rev-quote');
      const selection=window.getSelection();
      let start=0,end=Array.from(text.textContent).length;
      if(selection?.rangeCount && !selection.isCollapsed && text.contains(selection.anchorNode) && text.contains(selection.focusNode)){
        const range=selection.getRangeAt(0);
        const before=range.cloneRange();
        before.selectNodeContents(text);before.setEnd(range.startContainer,range.startOffset);
        start=Array.from(before.toString()).length;
        end=start+Array.from(range.toString()).length;
      }
      if(anchors.length>=16 || end-start>1024 || end===start) return issue(root,'请选取 1–1024 字，每题最多 16 段。');
      const key=button.dataset.cite, quote=Array.from(text.textContent).slice(start,end).join('');
      if(!anchors.some(x=>x.key===key&&x.start===start&&x.end===end)) {
        anchors.push({key,quote,start,end});refresh();
        get('[data-anchors]').lastElementChild.classList.add('is-new');
        changed();
      }
    };
  });
  get('[data-outcome]').onchange=ev=>{get('.rev-answer-fields').hidden=ev.target.value!=='answer';updateHint();};
  get('[data-pref]')?.addEventListener('change',updateHint);
  root.querySelectorAll('.rev-editor input,.rev-editor select,.rev-editor textarea').forEach(b=>b.addEventListener('input',changed));
  return ()=>{
    const result={outcome:get('[data-outcome]').value,anchors,reason:get('[data-reason]').value.trim()};
    if(result.outcome!=='answer') return result;
    if(q.outputs){
      result.preference=get('[data-pref]').value;
      if(result.preference!=='incomparable') result.scores=[...root.querySelectorAll('[data-score]')].map(b=>b.value?Number(b.value):null);
    }else result.expected=Object.fromEntries(q.fields.map((k,i)=>[k,get(`[data-answer="${i}"]`).value.trim()]));
    return result;
  };
}

function needsEvidence(outcome='answer',preference) {
  return outcome==='answer' && preference!=='incomparable';
}

// One set of requirements drives both the live checklist and the next-question guard.
function answerSteps(a,q) {
  const reason=Boolean(a?.reason?.trim());
  if(!needsEvidence(a?.outcome,a?.preference)) return {reason};
  const cite=Boolean(a?.anchors?.length);
  const answer=q.outputs
    ? Boolean(a?.preference) && a.scores?.length===6 && a.scores.every(Boolean)
    : q.fields.every(field=>Boolean(a?.expected?.[field]?.trim()));
  return {cite,answer,reason};
}

function problem(a,q) {
  const {cite,answer,reason}=answerSteps(a,q);
  if(!reason) return '请补充判断理由。';
  if(cite===false) return '请在原文中引用至少一处证据。';
  if(answer===false) return q.outputs?'请完成两份回复的各项评分和偏好。':'请填写所有预期值。';
  return '';
}

function stepGuide(q){
  const labels={cite:'引用',answer:q.outputs?'评分':'期望值',reason:'理由'};
  return `<div class="rev-guide">
    <div class="rev-steps" role="group" aria-label="定位本题必填项">
      ${Object.entries(labels).map(([key,label])=>`<button type="button" data-step="${key}">
        <svg aria-hidden="true" viewBox="0 0 20 20"><circle cx="10" cy="10" r="9"/><path d="m6 10 3 3 5-6" pathLength="10"/></svg>${label}</button>`).join('')}
    </div>
    <div class="rev-step-status" role="status">
      <small data-tally></small>
      <span data-ready hidden><svg aria-hidden="true" viewBox="0 0 24 24"><path d="m12 2 3 6.4 7 1-5 5 1.2 7-6.2-3.3-6.2 3.3 1.2-7-5-5 7-1Z"/></svg><b></b></span>
    </div>
  </div>`;
}

function bindProgress(root,q,otherDone,total){
  const bar=root.querySelector('.rev-gauge');
  const tally=root.querySelector('[data-tally]');
  const ready=root.querySelector('[data-ready]');
  const buttons=[...root.querySelectorAll('[data-step]')];
  for(const button of buttons){
    button.onclick=()=>{
      const controls=[...root.querySelectorAll('[data-answer],[data-score],[data-pref]')];
      const step=button.dataset.step;
      const target=step==='cite'?(root.querySelector('[data-cite].is-cited')||root.querySelector('[data-cite]'))
        :step==='reason'?root.querySelector('[data-reason]'):controls.find(input=>!input.value.trim())||controls[0];
      if(!target) return;
      target.focus({preventScroll:true});
      target.scrollIntoView({block:'center',behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'instant':'smooth'});
    };
  }
  let previous;
  return a=>{
    const steps=answerSteps(a,q);
    if(previous && buttons.every(b=>previous[b.dataset.step]===steps[b.dataset.step])) return;
    previous=steps;
    for(const button of buttons){
      const done=steps[button.dataset.step];
      button.hidden=done===undefined;
      button.classList.toggle('is-done',Boolean(done));
      button.setAttribute('aria-label',`${button.textContent.trim()}，${done?'已填写':'待填写'}`);
    }
    const required=Object.values(steps);
    const filled=required.filter(Boolean).length;
    const complete=filled===required.length;
    const count=otherDone+Number(complete);
    bar.setAttribute('aria-valuenow',String(count));
    bar.setAttribute('aria-valuetext',`已填齐 ${count} / ${total} 题`);
    bar.querySelector('[data-ring]').setAttribute('stroke-dashoffset',100-100*count/total);
    bar.classList.toggle('is-complete',count===total);
    root.querySelector('[data-filled]').textContent=count;
    tally.hidden=complete;
    tally.textContent=`${filled} / ${required.length} 项`;
    ready.hidden=!complete;
    ready.querySelector('b').textContent=count===total?'全卷已填齐':'本题已填齐';
  };
}

export async function invitePage(ctx) {
  const {root,api:request,hash,esc:e,go}=ctx;
  const token=hash.split('/')[1];
  if(!token || !/^[a-zA-Z0-9_-]{24,80}$/.test(token)) throw Error('邀请无效。');
  async function openInvite(url,options){
    try{return await request(url,options);}
    catch(err){
      if(ctx.signal?.aborted || ctx.user.role!=='expert' || err.status!==404) throw err;
      // An expired or replaced link need not strand the expert outside the workbench.
      root.innerHTML=`<main class="rev-public"><div class="panel rev-paper stack">${note}
        <h2>暂时无法打开此页</h2><p>无法核对这份邀请，请返回我的问卷查看当前任务。</p>
        <div class="row"><button class="btn primary" data-back>返回我的问卷</button>
        <button class="btn" data-retry>重试</button><button class="btn" data-logout>退出登录</button></div></div></main>`;
      bind(ctx,'[data-back]',()=>go('tasks'));
      bind(ctx,'[data-retry]',()=>ctx.refresh());
      bind(ctx,'[data-logout]',()=>ctx.signout());
      return null;
    }
  }
  const locationHint=await openInvite(base+'/locate',{method:'POST',body:{token}});
  if(!locationHint)return;
  if (locationHint.tenant!==ctx.user.tenant) {
    root.innerHTML=`<main class="rev-public"><div class="panel rev-paper stack">${note}<h1>切换至受邀工作区</h1>
      <p>这份邀请属于您已加入的「${e(locationHint.name)}」。确认后会重新核验指派。</p>
      <button class="primary" data-switch>切换工作区并打开问卷</button><button class="ghost" data-back>取消</button></div></main>`;
    bind(ctx,'[data-switch]',async()=>{await ctx.switchTenant(locationHint.tenant,ctx.hash);});
    bind(ctx,'[data-back]',()=>go(''));
    return;
  }
  const path=base+'/invite/'+token;
  let doc=await openInvite(path);
  if(!doc)return;
  let position=doc.position, op, answers={}, read, dirty=false, changedAt=0;
  let saveTimer, watch, deadline, pendingSeal, serverConflict=false, retired=false, closed=false;
  // A reload can beat both the debounce and an in-flight acknowledgement.
  // Keep the answer in memory until its own revision has been confirmed.
  function guardReload(event){
    if(!dirty||!root.isConnected||ctx.signal?.aborted)return;
    event.preventDefault();
    event.returnValue=true;
  }
  function setDirty(value){
    if(value===dirty)return;
    dirty=value;
    if(value)window.addEventListener('beforeunload',guardReload);
    else window.removeEventListener('beforeunload',guardReload);
  }
  function keepFieldVisible(){
    const target=document.activeElement;
    if(!root.contains(target) || !target.matches('.rev-editor :is(input,textarea,select)')) return;
    const footer=root.querySelector('.rev-sticky');
    if(!footer) return;
    const field=target.getBoundingClientRect();
    if(field.top<0 || field.bottom>footer.getBoundingClientRect().top)
      target.scrollIntoView({block:'center'});
  }
  function stopWatching(){
    setDirty(false);
    clearTimeout(saveTimer); clearTimeout(deadline); clearInterval(watch);
    document.removeEventListener('visibilitychange',refreshAccess);
    window.removeEventListener('resize',keepFieldVisible);
  }
  function retire(){
    if(retired) return;
    retired=true;pendingSeal=null;
    stopWatching();
    answers={}; read=null; doc={status:'retired'}; op=null;
    draw('<h1>此答卷已停止访问</h1><p>请向分发人确认授权、材料版本和有效期。</p><button class="btn" data-back>返回我的问卷</button>');
    bind(ctx,'[data-back]',back);
  }
  async function api(url,options){
    if(retired) throw Error('授权已失效。');
    try {
      const data=await request(url,options);
      if(retired) throw Error('授权已失效。');
      return data;
    } catch(err){
      if([401,403,404].includes(err.status) ||
         (err.status===409 && /工作区已变化|题面或证据发生变化/.test(err.message))) retire();
      throw err;
    }
  }
  const draw = content=>{
    root.innerHTML=`<main class="rev-public"><div class="rev-public-brand"><span>FDG</span><span>独立评测</span></div>
      <div class="panel rev-paper stack">${note}${content}</div><p class="rev-footer">此页仅限获邀者本人使用。请勿转发题目或填写个人敏感信息。</p></main>`;
  };
  const back=()=>go('tasks');
  function receipt(other=false){
    stopWatching(); answers={}; read=null; pendingSeal=null;
    if(other){
      draw(`<div class="rev-receipt"><h1>另一窗口已封存答卷</h1>
        <p role="alert">本页答案未被采用。以下回执属于此前封存的答卷，请勿再次提交。</p>
        <code>${e(doc.receipt)}</code><p class="muted">${dateText(doc.updated_at)}</p>
        <button class="btn" data-back>返回我的问卷</button></div>`);
      bind(ctx,'[data-back]',back);
      return;
    }
    draw(`<div class="rev-receipt"><div class="rev-check" aria-hidden="true">
      <svg viewBox="0 0 88 80" fill="none" stroke-linejoin="round" stroke-linecap="round">
        <path fill="#2061ce" d="m30 45-9 29 13-6 7 9 7-26m10-6 9 29-13-6-7 9-7-26"/>
        <circle cx="44" cy="32" r="27" fill="#d9f5ec" stroke="#16967c" stroke-width="2"/>
        <circle cx="44" cy="32" r="21" fill="#0b886d"/>
        <path class="rev-tick" d="m34 32 7 7 14-15" pathLength="30" stroke="#fff" stroke-width="4"/>
        <path class="rev-glints" fill="#eca723" d="m10 4 2 6 6 2-6 2-2 6-2-6-6-2 6-2zM79 31l2 5 5 2-5 2-2 5-2-5-5-2 5-2zM9 45l1 4 4 1-4 1-1 4-1-4-4-1 4-1z"/>
      </svg></div><h1>答卷已封存</h1><p>感谢您的独立判断。您可以关闭本页，或留存以下回执。</p><code>${e(doc.receipt)}</code>
      <p class="muted">${dateText(doc.updated_at)}</p><button class="btn" data-back>返回我的问卷</button></div>`);
    bind(ctx,'[data-back]',back);
  }
  async function seal(endpoint,body,button){
    const panel=root.querySelector('.rev-paper');
    if(!pendingSeal){
      pendingSeal={body,caption:button.textContent};
      panel.querySelectorAll('[data-edit],[data-inspect-surface],[data-cancel-surface],[data-bound]').forEach(el=>el.disabled=true);
      try{
        const reply=await api(path+endpoint,{method:'POST',body});
        const recorded=body.action?reply.receipt:reply;
        if((body.action&&reply.message?.updateDataModel?.surfaceId!==body.action.surfaceId)||
           recorded?.status!=='submitted'||!recorded.receipt)throw Error('送审回执未核实。');
      }catch(err){
        if(retired||ctx.signal?.aborted)throw err;
        pendingSeal.error=err.message;
      }
    }
    await checkSeal(button);
  }
  async function checkSeal(button){
    // Both devices can see the same packet receipt. Verify the submitted
    // content as well, including edits made on the A2UI confirmation page.
    button.textContent='核对封存结果';
    let saved;
    try{
      saved=await api(path+'/receipt-check',{method:'POST',body:pendingSeal.body});
    }catch(err){
      if(retired||ctx.signal?.aborted)throw err;
      throw Error('暂时无法核对本次封存，请点「核对封存结果」，无需重交。'+err.message);
    }
    if(saved.submission==='missing'){
      if(closed){retire();return;}
      button.textContent=pendingSeal.caption;
      root.querySelectorAll('[data-edit],[data-inspect-surface],[data-cancel-surface],[data-bound]').forEach(el=>el.disabled=false);
      const message=pendingSeal.error;
      pendingSeal=null;
      throw Error(message||'尚未查到本次封存，请核对草稿后再提交。');
    }
    if(!['matched','other'].includes(saved.submission)||saved.receipt?.status!=='submitted'||!saved.receipt.receipt)
      throw Error('暂时无法核对本次封存，请重试核对。');
    doc=saved.receipt;
    receipt(saved.submission==='other');
    window.scrollTo(0,0);
  }
  async function decline(){
    const box=document.createElement('dialog');box.className='rev-modal rev-narrow';
    box.innerHTML=`<div class="rev-modal-body stack"><h2>确认回避本次任务？</h2>
      <p>如果您参与过题目设计、看过答案或存在其他利益冲突，请回避。原邀请会失效，新专家不会获得您的草稿。</p>
      <div class="row"><button class="btn" data-close>取消</button><button class="btn danger" data-decline-now>确认回避</button></div></div>`;
    root.append(box);
    box.querySelector('[data-close]').onclick=()=>box.close();
    box.onclose=()=>box.remove(); box.showModal();
    bind(ctx,'[data-decline-now]',async()=>{box.close();clearTimeout(saveTimer);await api(path+'/decline',{method:'POST'});back();});
  }
  function start() {
    draw(`<span class="badge">${modeText(doc.kind)} · 受邀身份已核验</span>
      <h1>请根据原始对话独立判断</h1>
      <p class="rev-lead">${doc.kind==='label'?'请阅读每题的上下文，填写期望值并引用原文。':'请独立评价两份匿名回复，按三个维度评分并选择偏好。'}没有足够依据时，可选择材料不足。</p>
      <div class="rev-start-meta"><div><small>本次题量</small><b>${doc.count} 题</b></div><div><small>当地截止时间</small><b>${dateText(doc.expires_at)}</b></div></div>
      <p class="rev-info">仅用于服务质量复核。作答时会保存个人草稿，可稍后继续。提交后无法自行修改。若您已知答案或有利益冲突，请申请回避。</p>
      <div class="rev-between"><button class="btn ghost" data-decline>申请回避</button><button class="btn primary" data-claim>开始作答</button></div>`);
    bind(ctx,'[data-decline]',decline);
    bind(ctx,'[data-claim]',()=>openSheet(true));
  }
  // A claim, restored draft or confirmation can arrive after a reassignment,
  // a source revision, or an edit on another device. Check the small status
  // projection after the material arrives, before attaching any of it to the DOM.
  async function verifySheet(sheet,readStatus=api){
    const current=await readStatus(path+'/status');
    checkActive(current);
    if(current.revision!==sheet.revision)throw Error('另一窗口已更新草稿，请重新核对。');
  }
  async function openSheet(claim=false){
    let sheet;
    try{
      sheet=claim?await api(path+'/claim',{method:'POST'}):doc;
      if(sheet.status==='started')await verifySheet(sheet);
      else if(!['invited','submitted'].includes(sheet.status))throw Error('问卷状态未确认。');
    }catch(err){
      if(retired||ctx.signal?.aborted||doc.status==='submitted')return;
      stopWatching();
      draw(`<h1>问卷状态待核对</h1><p>暂时无法确认最新题面与作答进度。请重新核对，无需重复领取。</p>
        <div class="row"><button class="btn primary" data-recheck>重新核对问卷</button>
        <button class="btn" data-back>返回我的问卷</button></div>`);
      bind(ctx,'[data-recheck]',()=>ctx.refresh());
      bind(ctx,'[data-back]',back);
      return;
    }
    doc=sheet;
    init();
    return true;
  }
  function init(){
    if(doc.status==='submitted') return receipt();
    if(doc.status==='invited') return start();
    position=doc.position;
    answers=Object.fromEntries(doc.questions.map(q=>[q.id,q.draft]));
    setDirty(false);serverConflict=false;question();
  }
  function status(msg){
    const text=root.querySelector('[data-status]');
    if(text) text.textContent=msg;
  }
  function sync() {
    if(read) answers[doc.questions[position].id]=read();
  }
  let saving, recovered=false;
  function blockNavigation(blocked){
    serverConflict=blocked;
    clearTimeout(saveTimer);
    root.querySelectorAll('[data-exit],[data-prev],[data-next]').forEach(b=>{
      b.toggleAttribute('data-draft-locked',blocked);
      b.disabled=blocked;
    });
    root.querySelector('[data-recovery]')?.remove();
    const alert=root.querySelector('.rev-error');
    if(alert)alert.hidden=true;
  }
  function checkActive(current){
    if(retired||ctx.signal?.aborted)throw new DOMException('已离开答卷','AbortError');
    if(current.status==='submitted'||doc.status==='submitted'){
      if(doc.status!=='submitted'){doc=current;receipt(true);}
      throw Error('该答卷已在另一窗口提交。');
    }
    if(current.status!=='started'||!Number.isInteger(current.revision)) throw Error('未能核对答卷版本。');
  }
  function showChoice(other){
    const additional=other.questions.filter(q=>!Object.keys(answers[q.id]||{}).length&&Object.keys(q.draft).length);
    const keep=additional.length?'保留本页已填答案，合并另 '+additional.length+' 题':'以当前答卷覆盖';
    const conflict=document.createElement('section');
    conflict.dataset.recovery='';
    conflict.className='rev-info stack';
    conflict.innerHTML=`<b>另一窗口更新了草稿，请核对后选择。</b>
      <details><summary>查看服务器上的本人草稿</summary>${other.questions.map((x,i)=>`<p>第 ${i+1} 题</p>${answerSummary(x.draft,e,x)}`).join('')}</details>
      <div class="row"><button class="btn" data-take>采用服务器草稿</button><button class="btn" data-keep>${keep}</button></div>`;
    root.querySelector('.rev-paper').prepend(conflict);
    bind(ctx,'[data-take]',()=>{blockNavigation(false);doc=other;init();});
    bind(ctx,'[data-keep]',async()=>{
      blockNavigation(false);
      // Partial PUTs leave omitted rows intact. Show the same answers here
      // that this expert will see after a reload, before allowing inspection.
      for(const q of additional)answers[q.id]=q.draft;
      doc.revision=other.revision;
      setDirty(true);
      await save();
      question();
    });
  }
  function confirmDraft(body,counter,revision){
    doc.revision=revision;
    doc.position=body.position;
    setDirty(counter!==changedAt);
    status(dirty?'有未保存的更改':'草稿已保存');
  }
  // After a lost response, the same revision number alone could belong to
  // another device. Compare the entire submitted projection, including citations.
  function sameValue(a,b){
    if(a===b)return true;
    if(!a||!b||typeof a!=='object'||typeof b!=='object'||Array.isArray(a)!==Array.isArray(b))return false;
    const keys=Object.keys(a);
    return keys.length===Object.keys(b).length&&keys.every(k=>Object.hasOwn(b,k)&&sameValue(a[k],b[k]));
  }
  // A stalled write or version check must not keep newer edits waiting forever.
  // Treat a timeout as an unknown result and reconcile before writing again.
  async function draftRequest(url,options){
    const deadline=new AbortController();
    const signal=ctx.signal?AbortSignal.any([ctx.signal,deadline.signal]):deadline.signal;
    const timer=setTimeout(()=>deadline.abort(),15000);
    try{
      const result=await api(url,{...options,signal});
      signal.throwIfAborted();
      return result;
    }catch(err){
      if(deadline.signal.aborted)throw Error('核对草稿超时。');
      throw err;
    }finally{clearTimeout(timer);}
  }
  async function reconcile(body,counter,conflict){
    blockNavigation(true);
    status('正在核对草稿…');
    let other;
    try{
      other=await draftRequest(path);
      checkActive(other);
      await verifySheet(other,draftRequest);
      if(!Array.isArray(other.questions)||other.questions.length!==doc.count||other.revision<body.revision)
        throw Error('未能确认草稿版本。');
    }catch(err){
      if(retired||ctx.signal?.aborted||doc.status==='submitted')throw err;
      status('草稿保存结果待核对');
      const retry=document.createElement('button');
      retry.className='btn';
      retry.dataset.recovery='';
      retry.textContent='重新核对草稿';
      root.querySelector('.rev-sticky .row').prepend(retry);
      bind(ctx,'[data-recovery]',async()=>{await reconcile(body,counter,conflict);});
      throw Error('暂时无法核对草稿，当前输入已保留。请重新核对。'+err.message);
    }
    if(!conflict&&other.revision===body.revision+1&&other.position===body.position&&
        other.questions.every(q=>sameValue(q.draft,body.answers[q.id]||{}))){
      blockNavigation(false);
      confirmDraft(body,counter,other.revision);
      recovered=!dirty;
      return;
    }
    setDirty(true);
    status('草稿尚未保存');
    if(other.revision===body.revision){
      blockNavigation(false);
      throw Error('尚未查到本次保存。请核对当前输入后重新保存。');
    }
    showChoice(other);
    throw Error('另一窗口已更新此卷。请先核对服务器上的草稿。');
  }
  async function persistDraft(next){
    sync();
    const counter=changedAt;
    const body=structuredClone({revision:doc.revision,answers:nonEmpty(),position:next});
    status('保存中…');
    const recheckOnly=recovered&&!dirty&&next===doc.position;
    recovered=false;
    let result;
    try{
      if(!recheckOnly)result=await draftRequest(path+'/draft',{method:'PUT',body});
    }catch(err){
      if(retired||ctx.signal?.aborted)throw err;
      if(err.status&&err.status<500&&![408,409].includes(err.status)){
        status('草稿尚未保存');
        throw err;
      }
      return reconcile(body,counter,err.status===409);
    }
    // The write may have completed just before reassignment, expiry or a
    // competing edit. Never promote a late acknowledgement to a live editor.
    let current;
    try{
      current=await draftRequest(path+'/status');
      checkActive(current);
    }catch(err){
      if(retired||ctx.signal?.aborted||doc.status==='submitted')throw err;
      return reconcile(body,counter,false);
    }
    if(recheckOnly&&current.revision===body.revision){
      status('草稿已保存');
      return;
    }
    if(result?.revision!==body.revision+1||result.position!==next||current.revision!==result.revision)
      return reconcile(body,counter,false);
    confirmDraft(body,counter,current.revision);
  }
  async function save(next=position){
    clearTimeout(saveTimer);
    while(saving){
      await saving;
      if(!dirty&&next===doc.position)return;
    }
    do {
      if(serverConflict)throw Error('请先核对服务器上的新草稿。');
      checkActive(doc);
      clearTimeout(saveTimer);
      saving=persistDraft(next).finally(()=>{saving=null;});
      await saving;
      // Editing remains possible while a write is in flight. Drain newer
      // changes before an exit, page turn or inspection can discard the form.
    }while(dirty);
  }
  function nonEmpty(){
    return Object.fromEntries(Object.entries(answers).filter(([,a])=>a&&Object.keys(a).length));
  }
  function changed(){
    op=null;setDirty(true);changedAt++;status('有未保存的更改');
    clearTimeout(saveTimer);
    if(saving||serverConflict)return;
    saveTimer=setTimeout(()=>{if(root.isConnected&&!serverConflict)save().catch(err=>issue(root,err.message));},1000);
  }
  function question() {
    const q=doc.questions[position];
    const otherDone=doc.questions.filter(item=>item!==q && !problem(answers[item.id],item)).length;
    draw(`<div class="rev-question-head">
      <div class="rev-gauge" role="progressbar" aria-label="答卷填写进度" aria-valuemin="0" aria-valuemax="${doc.count}">
        <svg aria-hidden="true" viewBox="0 0 48 48" fill="none" stroke-linecap="round" stroke-linejoin="round">
          <circle cx="24" cy="24" r="21" stroke="#e5ecf6" stroke-width="4"/>
          <circle data-ring cx="24" cy="24" r="21" transform="rotate(-90 24 24)" pathLength="100" stroke-dasharray="100" stroke-width="4" stroke="currentColor"/>
          <path d="M17 34V15c5-4 10 4 16 0v12c-6 4-11-4-16 0" stroke="currentColor" stroke-width="2" fill="currentColor" fill-opacity=".13"/>
        </svg>
      </div>
      <div><h1>${modeText(doc.kind)} · 第 ${position+1} / ${doc.count} 题</h1>
        <small>已填齐 <b data-filled></b> / ${doc.count} 题</small></div>
      <button class="rev-text" data-decline>申请回避</button></div>
      ${editor(q,answers[q.id]||{},e)}
      <div class="rev-sticky">
        ${stepGuide(q)}
        <div><small data-status role="status">${doc.revision?'草稿已保存':'尚未作答'}</small></div>
        <div class="row">${position?'<button class="btn" data-prev>上一题</button>':''}
          <button class="btn" data-exit>保存并退出</button>
          <button class="btn primary" data-next>${position+1===doc.count?'检查答卷':'下一题'}</button></div>
      </div>`);
    const update=bindProgress(root,q,otherDone,doc.count);
    const alert=root.querySelector('.rev-error');
    let validation='';
    read=hookEditor(ctx,q,answers[q.id]||{},()=>{
      const a=read();
      update(a);
      if(validation && validation===alert.textContent && validation!==problem(a,q)) alert.hidden=true;
      changed();
    });
    update(read());
    bind(ctx,'[data-decline]',decline);
    bind(ctx,'[data-exit]',async()=>{await save();back();});
    bind(ctx,'[data-prev]',async()=>{await save(position-1);position--;question();window.scrollTo(0,0);});
    bind(ctx,'[data-next]',async()=>{
      sync();
      validation=problem(answers[q.id],q);
      if(validation) throw Error(validation);
      const last=position+1===doc.count;
      await save(last?position:position+1);
      validation=problem(answers[q.id],q);
      if(validation)throw Error(validation);
      if(last)inspect();
      else {position++;question();}
      window.scrollTo(0,0);
    });
  }
  function inspect(){
    if(retired || doc.status==='submitted') return;
    read=null;
    const issues=doc.questions.map(q=>problem(answers[q.id],q));
    const missing=issues.filter(Boolean).length;
    draw(`<h1>提交前检查</h1><p>${missing?'还有 '+missing+' 题需要补充。':'共 '+doc.count+' 题。确认提交后答卷将封存。'}</p>
      ${doc.questions.map((q,i)=>`<div class="rev-result"><div class="rev-between">
        <b>第 ${i+1} 题 · ${e(q.prompt)}</b><button class="rev-text" data-edit="${i}">修改</button></div>
        ${issues[i]?`<p class="rev-error">${e(issues[i])}</p>`:answerSummary(answers[q.id],e,q)}</div>`).join('')}
      <button class="btn" data-inspect-surface ${missing?'disabled':''}>用 A2UI 核对答卷</button>
      <button class="btn primary" data-final ${missing?'disabled':''}>确认提交并封存</button>`);
    bind(ctx,'[data-inspect-surface]',async()=>{
      const view=await api(path+'/surface');
      if(view.receipt){doc=view.receipt;receipt(true);return}
      await verifySheet(doc);
      let ui;
      try{
        ui=inspection(view.message,e);
      }catch(err){
        const code=['catalog','component','tree','path','event'].includes(err.message)?err.message:'tree';
        await api(path+'/surface/reject',{method:'POST',body:{code}});
        throw Error('已拒绝未授权的界面内容。草稿已保留，可回到原题核对。');
      }
      if(view.message.createSurface.components.at(-2).action.event.context.revision!==doc.revision)throw Error('答卷已更新，请重新打开核对。');
      draw(`<h1>核对并送审</h1><p>仅显示你的草稿。编辑后的期望值会随本次送审封存。</p>
        <form class="stack" data-review-surface>${ui.html}
        <div class="row"><button type="button" data-cancel-surface>返回原草稿</button>
        <button type="button" class="primary" data-seal-surface>确认送审并封存</button></div></form>`);
      const form=root.querySelector('[data-review-surface]');
      form.onsubmit=ev=>ev.preventDefault();
      bind(ctx,'[data-cancel-surface]',inspect);
      bind(ctx,'[data-seal-surface]',async(_,button)=>{
        if(!pendingSeal&&!form.reportValidity())return;
        await seal('/surface/actions',pendingSeal?.body||ui.action(form),button);
      });
    });
    bind(ctx,'[data-edit]',({edit})=>{position=Number(edit);op=null;question();});
    bind(ctx,'[data-final]',async(_,button)=>{
      op ||= crypto.randomUUID();
      await seal('/submit',{revision:doc.revision,position,answers:nonEmpty(),operation:op},button);
    });
  }
  if(!await openSheet())return;
  async function refreshAccess(){
    if(!root.isConnected || retired || doc.status==='submitted'){stopWatching();return;}
    if(document.hidden) return;
    try{
      const fresh=await api(path+'/status');
      if(fresh.status==='submitted'&&!pendingSeal&&doc.status!=='submitted'){doc=fresh;receipt(true);}
    }catch(err){
      if(root.isConnected&&!retired&&err.name!=='AbortError') status('暂时无法核验状态，联网后重试');
    }
  }
  function checkDeadline(){
    const remaining=Date.parse(doc.expires_at)-Date.now();
    if(remaining>0){deadline=setTimeout(checkDeadline,Math.min(remaining,86400000));return;}
    if(!pendingSeal){retire();return;}
    // Stop editing immediately. An earlier seal may already have committed.
    // Keep only its in-memory request for the read-only, content-bound check.
    closed=true;stopWatching();
    answers={};read=null;doc={status:'closed'};op=null;
    draw(`<h1>作答已截止</h1><p>本次封存结果尚未核实。可以继续核对回执，不能再修改或提交答卷。</p>
      <button class="btn primary" data-check-seal>核对封存结果</button>
      <button class="btn" data-back>返回我的问卷</button>`);
    bind(ctx,'[data-check-seal]',(_,button)=>checkSeal(button));
    bind(ctx,'[data-back]',back);
  }
  if(doc.status!=='submitted'){
    watch=setInterval(refreshAccess,15000);
    document.addEventListener('visibilitychange',refreshAccess);
    window.addEventListener('resize',keepFieldVisible);
    ctx.signal?.addEventListener('abort',stopWatching,{once:true});
    checkDeadline();
  }
}
export async function answerPage(ctx,id){
  const {root,api,esc:e,user,go} = ctx;
  const path=base+'/items/'+encodeURIComponent(id);
  const item=await api(path);
  const arb=user.role==='arbiter', independent=item.state==='disputed';
  const q=item.question;
  const title=arb ? (independent?'第一步 · 独立作答':'第二步 · 核对分歧并裁决') :
      item.kind==='label'?'复核金标依据':'验收匿名评分';
  const action=arb ? (independent?'independent':'resolve') : (item.kind==='label'?'freeze':'accept');
  const label={independent:'封存初判并查看分歧',resolve:'提交独立裁决',freeze:'核准并冻结金标',accept:'确认收录评分'}[action];
  root.innerHTML=`<div class="page-head"><div><h1>${title}</h1>
    <p>${arb?'仅对当前样本独立判断，无法查看专家身份。':'请核对原始依据。冻结后保留修订记录，不能覆盖旧金标。'}</p>
    </div><button class="btn" data-back>返回任务</button></div>
    <article class="panel stack rev-assess">${note}
      ${arb ? editor(q,item.independent||{},e):`<div class="rev-scene">${sceneMarkup(q,e,false)}</div><h2>${e(q.prompt)}</h2>`}
      ${independent?'<div class="rev-info">提交自己的结论后，才能看到其他人已封存的匿名判断。</div>':''}
      ${item.answers?`<div class="rev-breakdown">${item.answers.map((a,i)=>`<section class="rev-result"><small>独立判断 ${i+1}</small>${answerSummary(a,e,q)}</section>`).join('')}</div>`:''}
      ${item.decision?`<div class="rev-result"><small>仲裁结论</small>${answerSummary(item.decision,e,q)}<p>${e(item.decision_reason)}</p></div>`:''}
      <label class="field"><span>${arb&&!independent?'裁决说明或补证原因':'退回补证时必填原因'}</span><textarea maxlength="1500" data-comment placeholder="请指出缺失的材料或裁决依据。"></textarea></label>
      <div class="rev-between"><button class="btn" data-return>退回补证</button><button class="primary" data-confirm>${label}</button></div>
    </article>`;
  const collect=arb?hookEditor(ctx,q,item.independent||{},()=>{}):null;
  bind(ctx,'[data-back]',()=>go('tasks'));
  bind(ctx,'[data-confirm],[data-return]',async data=>{
    const returning=Object.hasOwn(data,'return');
    const body={action:returning?'return':action,review_version:item.review_version,reason:root.querySelector('[data-comment]').value.trim()};
    if((returning || action==='resolve')&&!body.reason) throw Error('请填写裁决说明或补证原因。');
    if(!returning&&arb) {
      body.answer=collect();
      const error=problem(body.answer,q);
      if(error) throw Error(error);
    }
    try {
      await api(path+'/decision',{method:'POST',body});
      if(!returning&&independent){
        await answerPage(ctx,id);
        window.scrollTo(0,0);
      } else {
        ctx.toast(returning?'已退回补证。':'复核结果已记录。');
        go('tasks');
      }
    } catch(error) {
      if(ctx.signal?.aborted || error.name==='AbortError') return;
      if(error.status && error.status<500 && ![404,409].includes(error.status)) throw error;
      // A return is valid both before and after the independent judgment.
      // Do not replay that intent on a different step or after a lost receipt.
      const panel=root.querySelector('.rev-assess');
      if(!panel) return;
      panel.innerHTML=note+'<button class="btn" data-reread-review>核对当前任务</button>';
      bind(ctx,'[data-reread-review]',()=>answerPage(ctx,id));
      issue(root,error.status===409 || error.status===404
        ? '任务已变化或不再可用，请核对当前任务或返回任务列表。'
        : '暂时无法确认处理结果，请先核对当前任务，勿重复提交。');
    }
  });
}

// Preview uses the same form controls without a token, persistence, or submission endpoint.
export function trialQuestion(container,question,escape) {
  container.innerHTML=editor(question,{},escape)+`<small class="rev-test-feedback" role="status">试填内容只在此预览窗口保留。</small>`;
  const feedback=container.querySelector('.rev-test-feedback');
  const read=hookEditor({root:container,esc:escape},question,{},()=>{
    feedback.textContent=problem(read(),question)||'试填已满足提交条件。关闭预览后清除，不计入回收。';
  });
}
