const catalog='https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json';
function showDelegates(ctx,d){
 const {esc,root,dialog,api,refresh}=ctx;
 const list=root.querySelector('#ai-delegates');
 list.innerHTML=`${d.items.length?'<div class="table-wrap wb-table"><table><thead><tr><th>名称</th><th>操作范围</th><th>到期时间</th><th>状态</th></tr></thead><tbody>'+d.items.map(i=>`<tr><td>${esc(i.name)}</td><td>${esc(i.scopes.map(s=>d.catalog[s]).join('、'))}</td><td>${new Date(i.expires).toLocaleString('zh-CN')}</td><td>${i.revoked?'已撤销':Date.parse(i.expires)<Date.now()?'已到期':'<button class="danger" data-revoke="'+esc(i.id)+'">撤销授权</button>'}</td></tr>`).join('')+'</tbody></table></div>':'<p class="empty">没有已签发的委托。创建后密钥只显示一次。</p>'}`;
 list.querySelectorAll('[data-revoke]').forEach(b=>b.onclick=()=>dialog('撤销委托','<p>该密钥将立即失效，已完成的操作和审计记录保留。</p>',async()=>{await api('/api/delegates/'+b.dataset.revoke,{method:'DELETE'});await refresh()},'确认撤销'));
}
async function reloadDelegates(ctx){
 const list=ctx.root.querySelector('#ai-delegates');
 const progress=document.createElement('p');
 progress.textContent='正在核对当前委托…';
 list.replaceChildren(progress);
 try{
  const current=await ctx.api('/api/delegates');
  if(progress.isConnected&&!ctx.signal.aborted)showDelegates(ctx,current);
 }catch{
  if(!progress.isConnected||ctx.signal.aborted)return;
  list.innerHTML='<p class="wb-callout warn">暂时无法核实当前委托。</p><button type="button">重新读取委托</button>';
  list.querySelector('button').onclick=()=>reloadDelegates(ctx);
 }
}
// An obsolete surface cannot be submitted. Only its independently checked
// handoff may be shown after a revision change.
async function readCard(api,id){
 try{return await api('/api/surfaces/'+encodeURIComponent(id))}
 catch(error){
  const d=error.detail;
  if(error.status!==409||d?.kind!=='surface_revision_changed'||d.surface_id!==id||
     typeof d.sample_id!=='string'||!d.sample_id||
     !Number.isSafeInteger(d.source_revision)||d.source_revision<1||
     !Number.isSafeInteger(d.current_revision)||d.current_revision<1||
     d.source_revision===d.current_revision||
     (d.case_id!==null&&(typeof d.case_id!=='string'||!/^BC_[A-Za-z0-9_-]+$/.test(d.case_id))))throw error;
  return {sample_id:d.sample_id,revisionNotice:d};
 }
}
function showRevision(ctx,host,notice,review){
 const {esc}=ctx;
 const link=notice.case_id
  ?'<a href="#cases/'+encodeURIComponent(notice.case_id)+'">追踪原问题单 '+esc(notice.case_id)+' →</a>'
  :'<span>未查到原卡建单回执。请核对新版样本后重新生成受控界面。</span>';
 host.innerHTML=`<div class="stack">
  <small>卡号 ${esc(notice.surface_id)}</small>
  <div class="wb-callout warn" role="alert">样本已从修订 ${notice.source_revision} 更新至 ${notice.current_revision}。原卡不能继续提交。</div>
  <div>${link}</div>
  <a href="#samples/${encodeURIComponent(notice.sample_id)}">查看 ${esc(notice.sample_id)} 最新原文 →</a>
  ${review?'<label class="field">未写入的问题依据<textarea readonly rows="4"></textarea></label><small>请先复制需要保留的文字。换版后需重新核对，离页不保存。</small>':''}
 </div>`;
 if(review)host.querySelector('textarea').value=review.draft;
}
function surface(ctx,host,payload,id,review=null){
 const {esc,api,toast,signal}=ctx;
 const m=payload?.message,c=m?.createSurface;
 if(!id||c?.surfaceId!==id||!payload.sample_id||!Number.isSafeInteger(payload.source_revision)||payload.source_revision<1||
    review&&(review.sample!==payload.sample_id||review.revision!==payload.source_revision))throw Error('界面与当前任务不符，请重新打开。');
 if(m.version!=='1.0'||c?.catalogId!==catalog||c.sendDataModel!==false||!Array.isArray(c.components)||c.components.length>40)throw Error('不可用的组件目录');
 const index=new Map(c.components.map(d=>[d.id,d]));const seen=new Set();
 const val=x=>{if(typeof x==='string')return x;
 const p=x?.['@path'];if(!['/sample/title','/sample/score','/sample/turns','/sample/evidence','/draft/reason'].includes(p))throw Error('不可绑定的字段');
 return p.slice(1).split('/').reduce((a,b)=>a[b],c.dataModel)};
 function draw(key){
 const d=index.get(key);if(!d||seen.has(key))throw Error('非法的组件引用');seen.add(key);
 switch(d.component){
 case 'Column':case 'Row':return '<div class="'+(d.component==='Row'?'row':'stack')+'">'+d.children.map(draw).join('')+'</div>';
 case 'Text':return '<span>'+esc(val(d.text))+'</span>';
 case 'TextField':if(d.value?.['@path']!=='/draft/reason')throw Error('不允许写入此字段');return '<label class="field">'+esc(d.label)+'<textarea name="reason" minlength="2" maxlength="2000" required>'+esc(val(d.value))+'</textarea></label>';
 case 'Button':if(d.id!=='create'||d.action?.event?.name!=='createCase')throw Error('未注册动作');return '<button class="primary" type="submit">'+draw(d.child)+'</button>';
 default:throw Error('组件未通过校验')
 }}
 const caseLink=cid=>'<a href="#cases/'+encodeURIComponent(cid)+'">追踪处理进度 '+esc(cid)+' →</a>';
 const receipt=r=>{
  const update=r?.message?.updateDataModel;
  if(!r?.case_id||typeof r.case_id!=='string'||r.message?.version!=='1.0'||update?.surfaceId!==id||
   update.path!=='/receipt'||update.value?.status!=='created'||update.value.id!==r.case_id){
   throw Error('回执与当前任务不符。');
  }
  const label=payload.receipt_origin==='other'?'另一位成员已为此草稿建单。':'问题单已创建。';
  return '<div class="wb-callout" role="status">'+label+caseLink(r.case_id)+'</div>';
 };
 const html=draw('root');if(seen.size!==c.components.length)throw Error('组件树含隐藏节点');
 const ev=index.get('create')?.action?.event;
 if(!ev?.context?.operationId)throw Error('未找到确认操作，请重新打开。');
 if(!payload.receipt&&review?.rejected===ev.context.operationId)throw Error('尚未取得最新的授权版本。');
 const notice=[payload.review_notice,review?.message].filter(Boolean).map(msg=>'<div class="wb-callout warn" role="alert">'+esc(msg)+'</div>').join('');
 const formMarkup=`<div class="wb-callout">提交后会在当前租户建立一条问题单。模型生成的说明仅供参考。</div>${notice}<form>${html}</form>`;
 const heading=`<div class="spread"><h2>核对 AI 提交的界面</h2><a href="#samples/${encodeURIComponent(payload.sample_id)}">查看 ${esc(payload.sample_id)} 原文 →</a></div><small>卡号 ${esc(id)} · 样本修订 ${payload.source_revision}</small>`;
 host.innerHTML=`<div class="stack">${heading}
 ${payload.receipt?receipt(payload.receipt):formMarkup}
 <details><summary>检查 A2UI 1.0 消息</summary><pre>${esc(JSON.stringify(m,null,2))}</pre></details></div>`;
 if(payload.receipt)return;
 const form=host.querySelector('form'),field=form.elements.reason;
 const path='/api/surfaces/'+encodeURIComponent(id);
 const current=()=>host.isConnected&&!signal.aborted;
 if(review)field.value=review.draft;
 // A stalled response does not tell us whether the write committed. Bound
 // each step independently so even a stalled recovery can return to read-only retry.
 async function confirmationApi(url,options={}){
  const deadline=new AbortController();
  const timer=setTimeout(()=>deadline.abort(),15000);
  try{
   return await api(url,{...options,signal:AbortSignal.any([signal,deadline.signal])});
  }catch(error){
   if(deadline.signal.aborted)throw Error('本次请求超时。');
   throw error;
  }finally{clearTimeout(timer)}
 }
 // Never retry a write automatically. Only fresh evidence or a matching receipt may replace the card.
 async function reconcile(state){
  if(!current())return;
  if(state.rejected)void reloadDelegates(ctx);
  host.innerHTML='<div class="wb-callout" role="status">正在核对最新证据和建单回执…</div>';
  try{
   const check=await confirmationApi(path+'/receipt',{method:'POST',body:{
    sample_id:state.sample,operation_id:ev.context.operationId,reason:state.draft
   }});
   if(!current())return;
   if(check?.surface_id!==id||check.sample_id!==state.sample||check.source_revision!==state.revision||
      !['missing','by_other','different','recorded'].includes(check.status)||
      (check.status==='missing'?check.case_id!==null:!check.case_id||typeof check.case_id!=='string')){
    throw Error('回执与当前任务不符。');
   }
   if(check.status!=='missing'){
    const link=caseLink(check.case_id);
    if(check.status==='recorded'){
     host.innerHTML=`<div class="stack">${heading}<div class="wb-callout" role="status">问题单已创建。${link}</div></div>`;
     toast('已核实本次建单');
    }else{
     const who=check.status==='by_other'?'另一位成员已为此草稿建单。':'你已用另一份依据或其他版本建单。';
     host.innerHTML=`<div class="stack">${heading}<div class="wb-callout warn" role="alert">${who}本次依据未写入。请先复制下方文字，再核对原单。</div>
      <label class="field">未写入的问题依据<textarea readonly rows="4"></textarea></label><div>${link}</div></div>`;
     host.querySelector('textarea').value=state.draft;
    }
    return;
   }
   const fresh=await readCard(confirmationApi,id);
   if(!current())return;
   if(fresh.revisionNotice){
    if(fresh.sample_id!==state.sample||fresh.revisionNotice.source_revision!==check.source_revision)throw Error('样本与当前任务不符，请重新打开。');
    // A confirmation may have arrived between the read and the revision
    // check. Reconcile its author and reason before describing this draft.
    if(fresh.revisionNotice.case_id)throw Error('草稿刚刚有了新回执，请核对本次提交。');
    return showRevision(ctx,host,fresh.revisionNotice,state);
   }
   // Another session may have committed after the first read. Never adopt
   // its receipt as the outcome of this submission.
   if(fresh.receipt)throw Error('草稿刚刚有了新回执，请核对本次提交。');
   if(current())surface(ctx,host,fresh,id,state);
  }catch(error){
   if(!current())return;
   host.innerHTML=`<div class="stack"><div class="wb-callout warn" role="alert">暂时无法确认建单状态。已隐藏旧证据，请重新核对状态后再操作。${esc(error.message)}</div>
    <div><button type="button">重新核对状态</button></div></div>`;
   host.querySelector('button').onclick=()=>reconcile(state);
  }
 }
 form.onsubmit=async e=>{
  e.preventDefault();
  const button=form.querySelector('button');
  if(button.disabled||!current())return;
  const draft=field.value;
  button.disabled=true;field.readOnly=true;
  const progress=document.createElement('small');
  progress.setAttribute('role','status');
  progress.textContent='正在提交。若响应超时，将自动核对回执，请勿重复提交。';
  form.append(progress);
  const state={sample:payload.sample_id,revision:payload.source_revision,draft,message:'未查到建单回执。请重新核对后再确认。'};
  try{
   const request={version:'1.0',action:{name:ev.name,surfaceId:id,sourceComponentId:'create',timestamp:new Date().toISOString(),context:{operationId:ev.context.operationId,reason:draft}}};
   const result=await confirmationApi(path+'/actions',{method:'POST',body:request});
   if(!current())return;
   receipt(result);
  }catch(error){
   const changed=error.status===409;
   state.message=changed?'授权或证据已变化。已保留问题依据，请重新核对后再确认。':
    (error.status===422?error.message+' ':'未查到建单回执。')+'请重新核对后再确认。';
   state.rejected=changed?ev.context.operationId:null;
  }
  await reconcile(state);
 };
}
// Only replace the history pane while paging. A reviewer may still be
// editing the reason or reconciling a submission on the adjacent card.
function cardHistory(ctx,initial,id,direction,anchor){
 const {root,esc,api,signal}=ctx;
 const pane=root.querySelector('#ai-history');
 const lookup=root.querySelector('#ai-lookup'),input=lookup.elements.card;
 input.oninput=()=>input.setCustomValidity('');
 lookup.onsubmit=e=>{
  e.preventDefault();
  const key=input.value.trim();
  if(input.disabled)return;
  if(!/^surface_[a-f0-9]{20}$/.test(key)){
   input.setCustomValidity('请填写以 surface_ 开头的完整卡号。');
   input.reportValidity();
   return;
  }
  void load('id',key);
 };
 const current=()=>pane.isConnected&&!signal.aborted;
 const controls=(prev,next)=>`<div class="row">
  ${prev?'<button type="button" data-prev>上一页</button>':''}
  ${next?'<button type="button" data-next>下一页</button>':''}
  <button type="button" data-latest>查看最新</button>
 </div>`;
 function show(data,side,key){
  const cards=data.surfaces,position=data.surface_page;
  if(!Array.isArray(cards)||!position||
     (side==='id'&&(cards.length>1||cards.some(card=>card.id!==key)||position.before||position.after))||
     (position.before!==null&&(!cards.length||position.before!==cards.at(-1).id))||
     (position.after!==null&&(!cards.length||position.after!==cards[0].id)))throw Error('缺少可信的翻页位置。');
  const suffix=side?'/'+side+'/'+encodeURIComponent(key):'';
  const entries=cards.map(s=>`<a class="wb-link" href="#ai/${encodeURIComponent(s.id)}${suffix}"><div>${esc(s.sample_id)} · 修订 ${s.source_revision}<small>${esc(s.id)}</small><small>${new Date(s.created_at).toLocaleString('zh-CN')}</small></div><span>查看 →</span></a>`).join('');
  const empty=side==='id'?'未找到可查看的草稿，请核对卡号和当前工作区。':side?'这一页已无记录，请查看最新草稿。':'上次读取时暂无草稿';
  pane.innerHTML=(entries||'<p class="empty">'+empty+'</p>')+controls(position.after,position.before);
  const prev=pane.querySelector('[data-prev]'),next=pane.querySelector('[data-next]');
  if(prev)prev.onclick=()=>load('after',position.after);
  if(next)next.onclick=()=>load('before',position.before);
  pane.querySelector('[data-latest]').onclick=()=>load();
  return suffix;
 }
 async function load(side,key,restore=false){
  input.setCustomValidity('');
  input.value=side==='id'?key:'';
  input.disabled=lookup.querySelector('button').disabled=true;
  pane.innerHTML='<p role="status">正在读取草稿与回执…</p>';
  // Bound this read independently of any pending proposal or confirmation.
  // A timeout must leave the editor and its original operation id intact.
  const deadline=new AbortController();
  const timer=setTimeout(()=>deadline.abort(),15000);
  try{
   const data=await api('/api/delegates'+(side?'?surface_'+side+'='+encodeURIComponent(key):''),{
    signal:AbortSignal.any([signal,deadline.signal])
   });
   if(!current())return;
   deadline.signal.throwIfAborted();
   const suffix=show(data,side,key);
   const path=id?'ai/'+id:(suffix?'ai/history':'ai');
   if(!restore)history.replaceState(history.state,'','#'+path+suffix);
  }catch(error){
   if(!current())return;
   const stale=!deadline.signal.aborted&&[404,422].includes(error.status);
   const message=deadline.signal.aborted?'读取草稿与回执超时。重试只会重新读取，不会生成草稿或建单。':
    stale?'草稿翻页位置已失效。':'暂时无法读取草稿与回执。';
   pane.innerHTML='<p class="wb-callout warn" role="alert">'+message+'</p><div class="row">'+
    (stale?'':'<button type="button" class="primary" data-retry>重试读取</button>')+
    (stale||side?'<button type="button" data-latest>查看最新</button>':'')+'</div>';
   const retry=pane.querySelector('[data-retry]'),latest=pane.querySelector('[data-latest]');
   if(retry)retry.onclick=()=>load(side,key);
   if(latest)latest.onclick=()=>load();
   if(!restore&&document.activeElement===document.body)(retry||latest).focus({preventScroll:true});
  }finally{clearTimeout(timer)}
  if(!current())return;
  input.disabled=lookup.querySelector('button').disabled=false;
  if(!restore)pane.closest('section').scrollIntoView({block:'start'});
 }
 if(direction==='before'||direction==='after'||direction==='id')void load(direction,anchor||'',true);
 else show(initial);
}
// One human request keeps its original key and inputs across uncertain replies.
// The receiver may already have reviewed the card, even on a newer sample.
function proposalForm(ctx){
 const {root,api,go,signal}=ctx;
 const form=root.querySelector('#propose'),send=form.querySelector('button');
 const fields=form.querySelectorAll('select,input');
 const current=()=>form.isConnected&&!signal.aborted;
 const lock=active=>fields.forEach(field=>field.disabled=active);
 const notice=document.createElement('div');
 notice.setAttribute('role','status');
 notice.hidden=true;
 form.append(notice);
 let pending=null;
 form.onsubmit=async event=>{
  event.preventDefault();
  if(send.disabled||!current())return;
  const retry=!!pending;
  pending??={operation_id:crypto.randomUUID(),tool:'surface.propose',arguments:Object.fromEntries(new FormData(form))};
  send.disabled=true;
  lock(true);
  notice.hidden=false;
  notice.className='wb-callout';
  notice.textContent=retry?'正在核对原草稿…':'正在生成草稿…';
  try{
   const res=await api('/api/agent/invoke',{method:'POST',body:pending,signal:AbortSignal.any([signal,AbortSignal.timeout(30000)])});
   if(!current())return;
   if(res?.state!=='pending_confirmation'||typeof res.id!=='string'||!/^surface_[a-f0-9]{20}$/.test(res.id))throw Error('草稿回执不完整。');
   go('ai/'+res.id);
  }catch(error){
   if(!current())return;
   send.disabled=false;
   notice.className='wb-callout warn';
   const rejected=[403,404,409,422].includes(error.status);
   if(!retry&&rejected){
    pending=null;
    lock(false);
    notice.textContent=error.message;
    return;
   }
   notice.textContent=rejected
    ?error.message+' 原草稿状态仍未核实。请先核对访问权限与样本，恢复后可用原操作号重试。'
    :'暂时无法确认草稿是否已生成。再次点击「生成受控界面」将用原操作号重试。已生成则打开原卡，否则按最新样本生成。可先到下方「界面草稿与回执」核对记录。离页后无法按原操作号重试。';
   const reset=document.createElement('button');
   reset.type='button';
   reset.textContent='放弃重试并修改';
   reset.onclick=()=>{
    pending=null;
    lock(false);
    notice.textContent='下次生成将另建草稿。请先核对历史记录，避免重复。';
   };
   notice.append(' ',reset);
  }
 };
}
export async function render(ctx){
 const {root,esc,api,hash,dialog,refresh}=ctx;
 const [,selection,direction,anchor]=hash.split('/');
 const id=selection==='history'?null:selection;
 const [d,samples,payload]=await Promise.all([
  api('/api/delegates'),api('/api/samples'),id?readCard(api,id):null
 ]);
 if(ctx.signal.aborted)return;
 const saved=id&&d.surfaces.find(item=>item.id===id);
 if(saved&&saved.sample_id!==payload?.sample_id)throw Error('样本与当前任务不符，请重新打开。');
 root.innerHTML=`<div class="page-head"><div><h1>AI 委托</h1><p>将指定工具限时授权给外部 AI。委托只在当前租户生效。</p></div><button id="grant" class="primary">创建委托 ＋</button></div>
 <div class="stack"><div class="wb-main"><div class="panel stack"><div class="spread"><h2>按数据生成交互界面</h2><span class="badge">A2UI 1.0</span></div><p class="muted">外部 AI 可以提交字段顺序和所需布局，由服务端填入获准数据。以下表单可在本地演练同一协议，无须连接模型。</p>
 <form class="stack" id="propose"><div class="grid2"><label class="field">样本<select name="sample_id">${samples.map(x=>`<option value="${esc(x.id)}">${esc(x.id)} · ${esc(x.title)}</option>`).join('')}</select></label>
 <label class="field">排列方式<select name="layout"><option value="compact">并排对照</option><option value="evidence">逐项核对</option></select></label></div><label class="field">任务意图<input name="instruction" maxlength="240" value="核对当前对话和结果证据，指出需要进一步跟进的原因。" required></label><div><button ${samples.length?'':'disabled'}>生成受控界面</button></div></form>
 <div id="surface"></div></div><section class="panel"><h2>界面草稿与回执</h2>
 <form class="stack" id="ai-lookup"><label class="field">完整卡号<input name="card" required maxlength="128" autocomplete="off" placeholder="surface_…"></label>
 <div><button>按卡号查找</button></div></form><div id="ai-history"></div></section></div>
 <section class="panel"><h2>当前委托</h2><div id="ai-delegates"></div></section>
 <section class="panel stack"><h2>外部调用</h2><p>使用 Bearer 密钥访问 <code>GET /api/agent/tools</code> 读取获准工具。以唯一操作号调用 <code>POST /api/agent/invoke</code>。同一操作号不会重复写入。查询重试时，系统按当前授权重新读取样本列表和汇总指标。</p><pre>${esc(JSON.stringify({operation_id:'sample_run_0001',tool:'summary.read',arguments:{}},null,2))}</pre>
 <small>当前不允许外部 AI 代答、冻结金标、批准实验或操作真实流量。授权变更和每次调用都写入审计。</small></section></div>`;
 root.querySelector('#grant').onclick=()=>dialog('创建 AI 委托',`<label class="field">用途<input name="name" required maxlength="60" minlength="2"></label><label class="field">有效小时数<input name="hours" type="number" min="1" max="168" value="8" required></label><div class="stack">${Object.entries(d.catalog).map(([k,n])=>`<label><input type="checkbox" name="scope" value="${esc(k)}" ${k==='summary.read'?'checked':''}> ${esc(n)}　<small>${esc(k)}</small></label>`).join('')}</div>`,async (body,form)=>{
 const key=await api('/api/delegates',{method:'POST',body:{name:body.name,hours:Number(body.hours),scopes:new FormData(form).getAll('scope')}});
 dialog('密钥仅显示一次','<div class="wb-callout warn">密钥可以执行勾选的操作。请通过安全方式保存，不要放入请求地址。</div><pre>'+esc(key.key)+'</pre>');document.getElementById('promptBox').addEventListener('close',refresh,{once:true});return false},'签发限时密钥');
 showDelegates(ctx,d);
 cardHistory(ctx,d,id,direction,anchor);
 proposalForm(ctx);
 if(id){
  if(payload.revisionNotice)showRevision(ctx,root.querySelector('#surface'),payload.revisionNotice);
  else surface(ctx,root.querySelector('#surface'),payload,id);
  const picker=root.querySelector('#propose select[name=sample_id]');
  if(!samples.some(sample=>sample.id===payload.sample_id)){
   picker.add(new Option(payload.sample_id+' · 当前草稿样本',payload.sample_id));
  }
  picker.value=payload.sample_id;
 }
}
