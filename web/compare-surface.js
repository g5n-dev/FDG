// Deliberately limited A2UI Basic renderer for the privileged two-branch review.
const catalog='https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json';
const fields=['weekday','time','reason'];
const path='/api/compare-surfaces/MC-01';
const check=(condition)=>{if(!condition)throw Error('对照卡的目录、组件或绑定未经授权。')};
const keys=(o,expected)=>o&&typeof o==='object'&&Object.keys(o).sort().join('|')===[...expected].sort().join('|');

function renderCard(message,receipt,esc){
 const c=message?.createSurface;
 check(message?.version==='1.0'&&c?.catalogId===catalog&&c.sendDataModel===false&&/^compare_[a-f0-9]{24}$/.test(c.surfaceId));
 check(Array.isArray(c.components)&&c.components.length<=14);
 const index=new Map(c.components.map(n=>[n.id,n]));
 const seen=new Set();
 const closed=!!receipt;
 const names=['root','shared','branches','left','right','evidence',...(closed?['receipt']:[...fields,'submitReview','caption'])];
 check(names.length===c.components.length&&names.every(id=>index.has(id)));
 const labels={weekday:'期望日期',time:'期望时刻',reason:'修订依据'};
 const model=c.dataModel;
 const event=index.get('submitReview')?.action?.event;
 if(closed){
  check(keys(model,['review'])&&sameReceipt(receipt,model.review)&&index.get('receipt').text===receiptText(receipt));
 }else{
  check(keys(model,['draft'])&&keys(model.draft,fields));
  check(event?.name==='submitAnnotationForReview'&&keys(event.context,['operationId','revision',...fields])&&event.context.revision===0&&/^submit_[a-f0-9]{40}$/.test(event.context.operationId));
 }
 let evidence;
 function draw(id){
  const node=index.get(id);
  check(node&&!seen.has(id)&&!node['@catalogId']);
  seen.add(id);
  if(id==='root'||id==='branches'){
   const order=id==='branches'?['left','right']:['shared','branches','evidence',...(closed?['receipt']:[...fields,'submitReview'])];
   check(node.component===(id==='branches'?'Row':'Column')&&Array.isArray(node.children)&&JSON.stringify(node.children)===JSON.stringify(order));
   const parts=node.children.map(draw);
   if(id==='root')evidence=parts.slice(0,3).join('');
   return '<div class="'+(id==='branches'?'grid2':'stack')+'">'+parts.join('')+'</div>';
  }
  if(id==='submitReview'){
   check(node.component==='Button'&&node.child==='caption'&&keys(node.action,['event']));
   return '<div><button type="submit" class="primary">'+draw(node.child)+'</button></div>';
  }
  if(fields.includes(id)){
   const binding='/draft/'+id;
   check(node.component==='TextField'&&node.label===labels[id]&&keys(node.value,['@path'])&&node.value['@path']===binding);
   check(keys(event.context[id],['@path'])&&event.context[id]['@path']===binding&&typeof model.draft[id]==='string');
   const control=id==='reason'?`<textarea name="reason" minlength="2" maxlength="500" rows="2" required>${esc(model.draft[id])}</textarea>`:
    `<input name="${id}" autocomplete="off" value="${esc(model.draft[id])}" placeholder="${id==='weekday'?'周一至周日':'HH:MM'}" maxlength="5" required>`;
   return '<label class="field">'+esc(node.label)+control+'</label>';
  }
  check(node.component==='Text'&&typeof node.text==='string'&&(id!=='caption'||node.text==='确认并送审'));
  return id==='caption'?esc(node.text):'<div class="wb-callout" style="overflow-wrap:anywhere">'+esc(node.text)+'</div>';
 }
 const html=draw('root');
 check(seen.size===c.components.length);
 return {html,evidence,submit(form){
  const values=new FormData(form);
  const ctx={operationId:event.context.operationId,revision:event.context.revision};
  for(const name of fields)ctx[name]=values.get(name);
  return {version:'1.0',action:{name:event.name,sourceComponentId:'submitReview',surfaceId:c.surfaceId,timestamp:new Date().toISOString(),context:ctx}};
 }};
}

function applyReceipt(initial,result){
 const [m,patch]=result.messages||[];
 const surface=initial.createSurface;
 const update=m?.updateDataModel,change=patch?.updateComponents;
 check(m?.version==='1.0'&&patch?.version==='1.0'&&update?.surfaceId===surface.surfaceId&&change?.surfaceId===surface.surfaceId);
 check(update.path==='/review'&&JSON.stringify(update.value)===JSON.stringify(result.receipt));
 check(change.components?.length===2&&change.components[0].id==='root'&&change.components[1].id==='receipt');
 const common=surface.components.filter(n=>['shared','branches','left','right','evidence'].includes(n.id));
 return {version:'1.0',createSurface:{...surface,components:[...change.components,...common],dataModel:{review:update.value}}};
}

function receiptText(r){
 const days=['周一','周二','周三','周四','周五','周六','周日'];
 const day=days.indexOf(r?.weekday);
 check(r?.status==='pending_review'&&r.revision===1&&/^review_[\w-]{20}$/.test(r.id));
 check(day>=0&&r.normalized_weekday===['MON','TUE','WED','THU','FRI','SAT','SUN'][day]);
 check(/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(r.time)&&typeof r.reason==='string'&&r.reason.trim().length>=2);
 return '已送审 · 待复核　修订 v1　'+r.weekday+' '+r.time+'　依据 · '+r.reason+'　回执 '+r.id;
}

const sameReceipt=(a,b)=>receiptText(a)===receiptText(b);
const sameDraft=(a,b)=>['operationId','revision',...fields].every(k=>a[k]===b[k]);

export function mountCompareSurface(ctx,host,sampleId){
 const {api,user,esc}=ctx;
 if(user.role!=='fde'||user.tenant!=='jc'||user.mode!=='full'||sampleId!=='MC-01')return;
 const section=document.createElement('section');
 section.className='panel stack';
 section.dataset.compareSurface='';
 section.style.marginBottom='14px';
 section.innerHTML='<div class="spread"><h3>非盲对照 · MC-01</h3><div class="row"><button type="button" data-open>打开非盲对照卡</button><button type="button" data-history>核对我的送审记录</button></div></div>'+
  '<small>核对当前样本的两条输入和原文选区。送审只生成本地待复核记录，不修改金标或预约。</small>'+
  '<div data-error role="alert"></div><div data-compare-history aria-live="polite" class="stack" style="overflow-wrap:anywhere" hidden></div><div data-content></div><div data-latest></div>';
 host.append(section);
 const open=section.querySelector('[data-open]'),out=section.querySelector('[data-content]'),err=section.querySelector('[data-error]'),latest=section.querySelector('[data-latest]');
 const history=section.querySelector('[data-compare-history]'),lookup=section.querySelector('[data-history]');
 let state=null;
 function reset(){
  state=null;out.replaceChildren();latest.replaceChildren();open.textContent='打开非盲对照卡';
 }
 async function run(work,reading=false){
  if(open.disabled)return;
  history.hidden=true;history.replaceChildren();
  lookup.disabled=true;open.disabled=true;out.inert=true;latest.inert=true;err.textContent='';
  try{await work()}
  catch(error){
   if([401,403,404].includes(error.status))reset();
   if(reading)err.textContent='未能核对送审记录。请确认当前权限并重新核对。';
   else if(!state||error.status&&error.status<500)err.textContent=error.message;
   else err.textContent='送审结果待确认，请重新核对送审状态。';
  }finally{
   lookup.disabled=false;open.disabled=false;out.inert=false;latest.inert=false;
  }
 }
 function showDraft(values){
  return '<div class="wb-callout" style="white-space:pre-wrap;overflow-wrap:anywhere">本页未提交的内容（请在离开前复制）　'+
   esc(values.weekday)+' '+esc(values.time)+'　'+esc(values.reason)+'</div>';
 }
 async function reconcile(sent){
  const {surface,revision,form,card}=state;
  const local=form?.isConnected?card.submit(form).action.context:state.local;
  const data=await api(path+'/receipt?surface='+encodeURIComponent(surface));
  if(!section.isConnected)return;
  check(data.surface===surface&&typeof data.current==='boolean');
  const {receipt,submitted,current}=data;
  if(!receipt){
   check(receipt===null&&submitted===null&&!sent&&!state.receipt);
   if(current){
    if(!form.isConnected)out.replaceChildren(form);
    latest.replaceChildren();
    err.textContent='未查到送审记录，请确认本页内容后再送审。';
    return;
   }
   err.textContent='原文或规则已变化，原卡未查到送审记录。请打开当前版本重新核对。';
   out.innerHTML=showDraft(local);
  }else{
   const text=receiptText(receipt);
   check(keys(submitted,['operationId','revision',...fields])&&submitted.revision===0);
   check(fields.every(k=>typeof submitted[k]==='string'&&submitted[k].trim()===receipt[k]));
   if(local)check(local.operationId===submitted.operationId);
   if(state.receipt)check(sameReceipt(receipt,state.receipt));
   if(sent)check(sameReceipt(receipt,sent)&&sameDraft(local,submitted));
   const conflict=local&&!sameDraft(local,submitted);
   if(conflict)err.textContent='本页内容未送审。该卡已有不同的送审记录，以下回执仅对应已存内容。';
   const note=current?'':'原文或规则已变化。以下是原卡记录，请另行核对当前版本。';
   const evidence=card.evidence;
   out.innerHTML='<div class="stack" style="overflow-wrap:anywhere">'+(conflict?showDraft(local):'')+
    '<strong>'+note+'</strong><small>样本修订 v'+esc(revision)+' · B2-state · 只读回执</small>'+
    evidence+'<div class="wb-callout">'+esc(text)+'</div></div>';
   state.receipt=receipt;state.form=null;
  }
  state.local=local;
  latest.replaceChildren();
  if(!current){
   const button=document.createElement('button');
   button.type='button';button.textContent='打开当前版本';button.onclick=()=>run(loadCurrent);
   latest.append(button);
  }
 }
 async function loadCurrent(){
  const {message,receipt,source_revision:revision}=await api(path);
  if(!section.isConnected)return;
  const card=renderCard(message,receipt,esc);
  const surface=message.createSurface.surfaceId;
  out.innerHTML='<div class="stack"><small>样本修订 v'+esc(revision)+' · B2-state · '+(receipt?'只读回执':'非盲草稿')+'</small>'+
   (receipt?card.html:'<form>'+card.html+'</form>')+'</div>';
  const form=out.querySelector('form');
  state={surface,revision,form,card,receipt};
  latest.replaceChildren();open.textContent='重新核对送审状态';
  if(!form)return;
  form.onsubmit=e=>{
   e.preventDefault();
   run(async()=>{
    const request=card.submit(form);
    const result=await api(path+'/actions',{method:'POST',body:request});
    if(!section.isConnected)return;
    renderCard(applyReceipt(message,result),result.receipt,esc);
    check(fields.every(k=>request.action.context[k].trim()===result.receipt[k]));
    await reconcile(result.receipt);
   });
  };
 }
 // This list never supplies a receipt or field values to the open draft.
 // On a new device only the server knows which versions actually arrived.
 function readHistory(cursors){
  return run(async()=>{
   const before=cursors.at(-1);
   const page=await api(path+'/history?limit=10'+(before?'&before='+encodeURIComponent(before):''));
   if(!section.isConnected)return;
   check(Array.isArray(page.items)&&page.items.length<=10&&(page.before===null||/^compare_[a-f0-9]{24}$/.test(page.before)));
   const records=page.items.map(({sample_id,source_revision,source,receipt,stale,created_at})=>{
    check(sample_id===sampleId&&source_revision===source.revision&&typeof stale==='boolean');
    const text=receiptText(receipt);
    return '<article class="wb-callout stack"><strong>样本 v'+esc(source_revision)+' · 日期规则 v'+esc(source.rules.日期)+' · 时刻规则 v'+esc(source.rules.时刻)+'</strong>'+
     '<small>'+esc(new Date(created_at).toLocaleString('zh-CN'))+' · '+(stale?'原文或规则已变化，请核对原记录':'与当前版本一致')+'</small>'+
     '<div>'+esc(text)+'</div>'+sourceDetails(source,esc)+'</article>';
   }).join('');
   history.innerHTML='<div class="spread"><strong>我的送审记录 · 只读</strong><button type="button" data-close>收起记录</button></div>'+
    (records?'<small>仅列出已入库的记录。请按回执、版本和依据逐笔核对，未提交的内容不会保留。</small>'+records:'<p>未查到本人送审记录。请重新核对当前版本后再决定是否送审。</p>')+
    '<div class="row">'+(before?'<button type="button" data-prev>上一页</button>':'')+(page.before?'<button type="button" data-next>下一页</button>':'')+'</div>';
   history.querySelector('[data-close]').onclick=()=>{history.hidden=true;history.replaceChildren();lookup.focus()};
   history.querySelector('[data-prev]')?.addEventListener('click',()=>readHistory(cursors.slice(0,-1)));
   history.querySelector('[data-next]')?.addEventListener('click',()=>readHistory([...cursors,page.before]));
   history.hidden=false;
  },true);
 }
 lookup.onclick=()=>readHistory([]);
 open.onclick=()=>run(state?()=>reconcile():loadCurrent);
}

function sourceDetails(source,esc){
 return '<details><summary>查看送审时的原文和参照</summary>'+
  '<p>共同前文　'+esc(source.shared)+'</p><p>A 参照　'+esc(source.a)+'</p><p>B 原文　'+esc(source.b)+'</p><small>日期规则 v'+esc(source.rules.日期)+' · 时刻规则 v'+esc(source.rules.时刻)+'</small></details>';
}

// Read-only intake for the independent owner. No expert assignment or gold action.
export function mountPendingComparisons({api,esc},host){
 const section=document.createElement('section');
 section.className='panel stack';
 section.dataset.comparePending='';
 section.style.overflowWrap='anywhere';
 section.innerHTML='<div class="spread"><h2>非盲对照 · 待复核</h2><button type="button" data-refresh>刷新待复核记录</button></div><small>仅供金标负责人核对。送审不计入独立盲评，也不会修改金标。</small><div class="stack" aria-live="polite" data-list></div>';
 host.replaceChildren(section);
 const list=section.querySelector('[data-list]');
 let serial=0;
 async function read(cursors){
  const ticket=++serial;
  list.textContent='正在读取当前可见记录…';
  const before=cursors.at(-1);
  try{
   const page=await api('/api/compare-surfaces/pending?limit=10'+(before?'&before='+encodeURIComponent(before):''));
   if(ticket!==serial||!section.isConnected)return;
   list.innerHTML=(page.items.map(({sample_id,source_revision,source,receipt,stale,unverified})=>
    unverified?'<article class="wb-callout">'+esc(sample_id)+' · 样本 v'+esc(source_revision)+' · 送审记录无法核实，请核对原卡与回执。</article>':
    '<article class="wb-callout stack"><div class="spread"><strong>'+esc(sample_id)+' · 样本 v'+esc(source_revision)+'</strong><span class="badge '+(stale?'warn':'gray')+'">'+(stale?'原文或规则已变化，请重新核对':'待复核')+'</span></div>'+
    '<div>期望 '+esc(receipt.weekday)+' '+esc(receipt.time)+' · '+esc(receipt.reason)+'</div>'+
    '<small>回执 '+esc(receipt.id)+'</small>'+sourceDetails(source,esc)+'</article>'
   ).join('')||'<p>暂无可见的待复核记录。</p>')+
    '<div class="row">'+(before?'<button type="button" data-prev>上一页</button>':'')+(page.before?'<button type="button" data-next>下一页</button>':'')+'</div>';
   list.querySelector('[data-next]')?.addEventListener('click',()=>read([...cursors,page.before]));
   list.querySelector('[data-prev]')?.addEventListener('click',()=>read(cursors.slice(0,-1)));
  }catch(error){
   if(ticket===serial&&section.isConnected)list.textContent='待复核记录未能读取，请刷新重试。'+error.message;
  }
 }
 section.querySelector('[data-refresh]').onclick=()=>read([]);
 read([]);
}
