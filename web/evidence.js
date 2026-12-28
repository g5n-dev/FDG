import {manualCaseFlow,matchesReportQuery,reportReturn,ruleGuidance,reportView,reportLocation,recordProgress,progressLabels,unavailableFeedback,feedbackReader,rememberFeedback,watchFeedbackProgress} from './case-progress.js';
import {renderAssertions} from './assertions.js';
const ts=x=>new Date(x).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
const enc=encodeURIComponent;
const labels={new:'待处理',diagnosis:'诊断中',evidence:'待补证',verification:'待验证',closed:'已关闭'};
const who={user:'用户',assistant:'客服',event:'业务事件'};
const methods={exact:'严格文本匹配',normalize:'全半角与大小写归一',contains:'实际值包含期望'};
const verdict={pass:'通过',fail:'失败',unknown:'未知',error:'执行异常'};
const head=(title,sub,aside='')=>`<div class="page-head"><div><h1>${title}</h1><p>${sub}</p></div><div class="row">${aside}</div></div>`;
const table=(cols,rows,empty='暂无记录')=>rows.length?`<div class="table-wrap"><table><thead><tr>${cols.map(c=>'<th>'+c+'</th>').join('')}</tr></thead><tbody>${rows.map(r=>'<tr>'+r.map(c=>'<td>'+c+'</td>').join('')+'</tr>').join('')}</tbody></table></div>`:'<div class="empty">'+empty+'</div>';
const badge=(text,status='')=>'<span class="badge '+status+'">'+text+'</span>';
const fieldText=(v,esc)=>Object.entries(v||{}).map(([k,a])=>esc(k)+' · '+esc(a??'不可见')).join('<br>');
const value=(a,b)=>b?(100*a/b).toFixed(1)+'%':'—';
const ref=(s,name)=>'<a href="#samples/'+enc(s)+'">'+name+'</a>';
function result(r,esc){
 const first=r.checks.find(x=>x.result==='fail'),recovered=first&&r.checks.find(x=>x.turn>first.turn&&x.result==='pass');
 return `<div class="stack"><div class="row">${badge('可判项通过 '+r.passed+' / '+r.known,r.passed===r.known&&r.known?'good':'warn')}${badge('证据覆盖 '+r.known+' / '+r.total)}${badge('未知 '+(r.unknown??r.total-r.known),'gray')}${badge('执行异常 '+(r.errors||0),'gray')}${r.partial?badge('仅部分字段','warn'):''}</div><div><small>可判通过率 ${r.known?value(r.passed,r.known):'不可计算'}　可判覆盖率 ${r.total?value(r.known,r.total):'不可计算'}　全部检查点已证通过 ${r.total?value(r.passed,r.total):'不可计算'}</small></div>
 ${table(['检查点','冻结期望','实际观测','结果'],r.checks.map(c=>['第 '+esc(c.turn)+' 轮 · '+esc(c.stage),fieldText(c.expected,esc),fieldText(c.actual,esc),badge(verdict[c.result],{pass:'good',fail:'bad',unknown:'warn'}[c.result])]))}
 <div class="wb-callout">${first?'首个可证偏差在第 '+first.turn+' 轮的「'+esc(first.stage)+'」。':r.known?'可判项均通过。':'没有可判检查点。'}${recovered?'第 '+recovered.turn+' 轮恢复，先前的失败仍保留。':''}${r.mode==='io'?'仅评价对外可见的数据，内部状态不可推断。':''}${r.unknown?'缺证项目不计通过。':''}${r.errors?'判定器执行异常的检查点请单独复核。':''}</div>
 <small>金标 v${r.gold}　·　${Object.entries(r.rules||{}).map(([k,v])=>esc(k)+' / '+esc(methods[v.method])+' v'+v.revision).join('　')}</small></div>`
}
async function compare(ctx,s,list,host){
 const {api,esc,toast}=ctx;
 const self=!!s.meta.reference||s.outputs.length===2;
 const options=list.filter(x=>x.id!==s.id);
 if(!self&&!options.length){host.innerHTML='<p class="wb-callout">没有可用的对照分支。请先从数据接入导入带匿名候选的多轮会话，或导入同一任务的第二条轨迹。</p>';return}
 const plan={source:s.id,other:self?null:options[0].id,anchors:[],stop:null,previous:0};
 let only=false,serial=0,latest,history=null;
 host.innerHTML=`<div class="stack"><div class="spread"><label class="field">A 参照路径<select id="pair">${self?'<option value="">'+(s.meta.reference?'同一请求的改写前缀':'两条匿名候选')+'</option>':''}${options.map(x=>'<option value="'+esc(x.id)+'">'+esc(x.id+' · '+x.title)+'</option>').join('')}</select></label>
 <label><input type="checkbox" id="only"> 仅看差异</label></div><div id="diff"></div></div>`;
 const out=host.querySelector('#diff');
 function recheck(error){
   latest=null;history=null;
   out.innerHTML='<div role="alert" class="wb-callout warn">'+esc(error.message)+' 旧锚点不会自动套用到新原文。</div><button id="retry-pair">重新核对原文</button>';
   out.querySelector('#retry-pair').onclick=()=>reload({source:s.id,other:plan.other,stop:null,anchors:[],previous:0});
 }
 const select=(ar)=>ar.map((m,i)=>`<option value="${i}">${esc(m.turn)} · ${who[m.role]||'事件'}　${esc(m.text.slice(0,20))}</option>`).join('');
 function draw(data){
 const types={same:'一致',insert:'新增',omit:'缺少',changed:'变异'};
 const text=m=>m?'<small>第 '+m.turn+' 轮 · '+(who[m.role]||'事件')+'</small>'+esc(m.text):'—';
 const pairs=data.rows.map((r,i)=>({...r,i})).filter(r=>!only||r.type!=='same');
 out.innerHTML=`<div class="stack"><div class="wb-callout">${plan.other?'按角色、原文和顺序建议对齐，请核实目标是否一致。可将某行设为目标变化点，该行及以后不参与横评。':s.meta.reference?'只比较主动改写之前和改写当轮的输入。后续实际偏差由冻结金标评测判定。':'两条候选使用同一段对话上文，不根据字面差异推断孰优孰劣。'}</div>
 <div class="spread"><small>${data.rows.length} 个对齐位置 · ${data.rows.filter(r=>r.type!=='same').length} 处变动　${history?'历史快照 v'+history:'当前草稿'}</small><div class="row">${latest.history.length?'<select aria-label="历史对齐版本" id="history"><option value="">当前草稿</option>'+latest.history.map(x=>'<option value="'+x.revision+'" '+(history===x.revision?'selected':'')+'>对齐 v'+x.revision+'</option>').join('')+'</select>':''}${history?'':'<button id="save">保存对齐版本</button>'}</div></div>
 ${table(['判断','A · 参照','B · 当前','可比范围'],pairs.map(r=>[badge(types[r.type],r.type==='same'?'gray':'warn'),text(r.a),text(r.b),history?(r.comparable?'可比':'不可比'):'<button class="ghost" data-stop="'+r.i+'">'+(r.i===plan.stop?'恢复横评':r.comparable?'设为目标变化点':'不可比')+'</button>']),'当前筛选下没有差异')}
 ${history?'':`<details><summary>手工调整消息对齐 · ${plan.anchors.length} 个锚点</summary><div class="stack" style="margin-top:12px"><div class="grid2"><label class="field">参照消息<select id="ca">${select(data.a)}</select></label><label class="field">当前消息<select id="cb">${select(data.b)}</select></label></div><div class="row"><button id="anchor">固定此对齐</button><button id="undo" ${plan.anchors.length?'':'disabled'}>撤销最近锚点</button></div></div></details>`}</div>`;
 if(data.stale)out.insertAdjacentHTML('afterbegin','<p role="status" class="wb-callout warn">原文或来源已变化，或旧版未绑定来源。仅展示历史对齐。</p>');
 out.querySelectorAll('[data-stop]').forEach(b=>b.onclick=()=>reload({...plan,stop:plan.stop===+b.dataset.stop?null:+b.dataset.stop}));
 out.querySelector('#anchor')?.addEventListener('click',()=>reload({...plan,anchors:[...plan.anchors,[+out.querySelector('#ca').value,+out.querySelector('#cb').value]],stop:null}));
 out.querySelector('#undo')?.addEventListener('click',()=>reload({...plan,anchors:plan.anchors.slice(0,-1),stop:null}));
 out.querySelector('#save')?.addEventListener('click',()=>reload(plan,true));
 const prior=out.querySelector('#history');
 if(prior)prior.onchange=async()=>{const id=+prior.value;const seq=++serial;
 try{const obj=id?await api('/api/comparison/'+id+'?source='+enc(s.id)+(plan.other?'&other='+enc(plan.other):'')):latest;if(seq===serial){history=id;draw(obj)}}
 catch(error){if(seq===serial)recheck(error)}};
 }
 async function reload(next,save=false){
 const seq=++serial;
 try{const res=await api('/api/comparison',{method:'POST',body:{...next,save}});if(seq!==serial)return;
 if(!save&&next.basis&&next.previous!==res.version)return recheck(Error('另一位用户刚保存了新版本，请重新核对后再调整。'));
 if(out.isConnected)ctx.root.querySelector("[data-source-version]").textContent=res.source_revision;
 Object.assign(plan,next,{previous:res.version,basis:res.basis});history=null;latest=res;draw(res);if(save)toast('已保存对齐 v'+res.version)
 }catch(e){if(seq!==serial)return;if(!latest||[403,404,409].includes(e.status))recheck(e);else toast(e.message,'error');host.querySelector('#pair').value=plan.other||''}
 }
 host.querySelector('#pair').onchange=e=>{out.replaceChildren();latest=null;history=null;plan.other=e.target.value||null;reload({source:s.id,other:plan.other,stop:null,anchors:[],previous:0})};
 host.querySelector('#only').onchange=e=>{only=e.target.checked;if(history)out.querySelector('#history').onchange();else if(latest)draw(latest)};
 await reload(plan)
 const {mountExamples}=await import('./trajectory-examples.js');
 if(host.contains(out))mountExamples(ctx,host,s.id);
}
function openIssue(ctx,s){
 const {dialog,api,go,esc}=ctx,flow=manualCaseFlow(api,ctx.user,s.id);
 let stage='loading';
 function show(result){
  if(ctx.signal.aborted||!form.isConnected||!form.closest('dialog')?.open)return false;
  if(result.id){
   flow.clear();
   ctx.toast(result.message);
   form.closest('dialog').close();
   go('cases/'+enc(result.id));
   return false;
  }
  stage=result.stage;
  form.querySelector('.err').textContent=result.message;
  form.querySelectorAll('[data-case-receipt]').forEach(node=>node.remove());
  if(stage==='resolve')for(const id of flow.choices()){
   const choice=document.createElement('button');
   choice.type='button';
   choice.dataset.caseReceipt=id;
   choice.textContent='查看问题单 '+id;
   choice.onclick=()=>{
    if(stage!=='resolve'||!flow.choose(id))return;
    form.closest('dialog').close();
    go('cases/'+enc(id));
   };
   form.querySelector('label').before(choice);
  }
  if(stage==='resolve'){
   for(const {id,code} of [...flow.options(),{id:'',code:''}]){
    const choice=document.createElement('button');
    choice.type='button';
    choice.dataset.caseReceipt=id;
    choice.textContent=id?'继续登记 '+code:'另建新诉求';
    choice.onclick=()=>show(flow.begin(id));
    form.querySelector('label').before(choice);
   }
  }
  for(const field of form.querySelectorAll('input,textarea'))field.readOnly=stage!=='write';
  submit.hidden=stage==='resolve';
  submit.disabled=stage==='resolve';
  submit.textContent=stage==='lookup'?'核对建单回执':stage==='retry'?'按原内容重试':'创建问题单';
  return false;
 }
 const form= dialog('创建问题单',`<small>${esc(s.id)} · ${esc(s.title)}</small><label class="field">问题标题<input name="title" maxlength="90" value="${esc(s.title.slice(0,90))}" minlength="2" required></label><label class="field">证据与影响<textarea name="reason" maxlength="2000" minlength="2" required placeholder="记录具体轮次、实际表现和预期结果"></textarea></label>`,async d=>{
  if(stage==='loading'||stage==='resolve')return false;
  return show(await flow.submit(stage,{title:d.title.trim(),reason:d.reason.trim(),sample_revision:s.revision}));
 },'创建问题单');
 const submit=form.querySelector('[type=submit]');
 submit.disabled=true;
 flow.resume().then(show);
}
function feedbackLink(ctx,s){
 const {dialog,api,esc}=ctx;
 dialog('生成服务反馈入口','<p>链接 24 小时内有效，仅显示本次办理结果和反馈选项。重新生成会使上一条链接失效。</p><div class="wb-callout warn">仅供授权的服务对象使用。平台不会自动发送链接。</div>',async()=>{
 const r=await api('/api/samples/'+enc(s.id)+'/service-link',{method:'POST'});const url=location.origin+'/#service/'+r.token;
 dialog('服务反馈入口','<small>有效期至 '+esc(ts(r.expires))+'。请妥善保管该链接。</small><input readonly value="'+esc(url)+'"><a class="btn" target="_blank" rel="noopener" href="'+esc(url)+'">打开服务对象页面 ↗</a>');return false
 },'生成链接')
}
// Retain the working set only for the current in-memory session.
const sampleSearch=new WeakMap();
async function samples(ctx){
 const {root,api,esc,hash,user,go,toast}=ctx;
 root.classList.add('sample-browser');
 const list=await api('/api/samples');
 const sid=decodeURIComponent(hash.split('/')[1]||'')||list.find(x=>x.id==='MC-01')?.id||list[0]?.id;
 if(!sid){root.innerHTML=head('数据与变异点','暂无可评估样本','<a class="btn primary" href="#connections">导入数据</a>');return}
 const d=await api('/api/samples/'+enc(sid)),s=d.sample;
 root.innerHTML=head('数据与变异点','用原始对话、时点证据和冻结金标定位第一次偏离。','<a class="btn" href="#connections">导入数据</a><a class="btn primary" href="#reviews/'+enc(sid)+'">发起问卷评测　＋</a>')+
 `<div class="wb-split"><aside class="panel wb-choices"><input id="search" type="search" maxlength="100" placeholder="搜编号、标题或标签" aria-label="搜索样本"><div id="matches"></div></aside>
 <div class="panel stack" id="sample-not-selected" hidden><p role="status">请先选择匹配的样本，再核对证据或登记问题单。</p><button type="button">清除筛选</button></div>
 <div class="stack" id="sample-detail"><section class="panel stack"><div class="spread"><div><h2>${esc(s.title)}</h2><small>${esc(s.id)} · 修订 <span data-source-version>${s.revision}</span>　/　${s.turns} 轮　/　优先分 ${esc(s.score??'未知')}</small></div><div class="row"><button id="issue">新建问题单</button><a class="btn" href="#optimization/new/${enc(sid)}">沙盒回放 →</a></div></div>
 <div class="row">${['对话与证据','多轮变异点','金标与评测'].map((label,i)=>`<button data-tab="${i}">${label}</button>`).join('')}</div>
 <div class="stack" id="scene"></div></section></div></div>`;
 const search=root.querySelector('#search'),scene=root.querySelector('#scene');
 const missing=root.querySelector('#sample-not-selected'),detail=root.querySelector('#sample-detail');
 const heading=root.querySelector('.page-head'),review=heading.querySelector('a.primary');
 heading.classList.add('sample-heading');
 function matches(x,q){return [x.id,x.title,...x.tags].join(' ').toLowerCase().includes(q.trim().toLowerCase())}
 // A complete transcript can still lack point-in-time evidence (e.g. voice calls).
 function hasEvidence(meta){
  return (meta.complete??true)&&['PENDING','CONFIRMED','REJECTED'].includes(meta.status)
 }
 function options(){
  const q=search.value;
  const rows=list.filter(x=>matches(x,q));
  const excluded=!!q.trim()&&!rows.some(x=>x.id===s.id);
  detail.hidden=review.hidden=excluded;
  missing.hidden=!excluded;
  root.querySelector('#matches').innerHTML=rows.map(x=>`<a class="${x.id===s.id?'on':''}" href="#samples/${enc(x.id)}">${esc(x.title)}<small>${esc(x.id)} · ${x.turns} 轮　${hasEvidence(x.meta)?'':'待补证'}</small></a>`).join('')||'<div class="empty">没有匹配样本</div>';
 }
 const saved=sampleSearch.get(user);
 if(saved&&list.some(x=>x.id===sid&&matches(x,saved)))search.value=saved;
 else sampleSearch.delete(user);
 search.oninput=()=>{sampleSearch.set(user,search.value);options()};
 missing.querySelector('button').onclick=()=>{search.value='';sampleSearch.delete(user);options();search.focus()};
 options();
 root.querySelector('#issue').onclick=()=>openIssue(ctx,s);
 async function page(index){
 root.querySelectorAll('[data-tab]').forEach(b=>b.setAttribute('aria-pressed',String(+b.dataset.tab===index)));
 scene.replaceChildren();const host=document.createElement('div');host.className='stack';scene.append(host);
 if(index===1)return compare(ctx,s,list,host);
 if(index===2){
 const [,,,origin,cid,revision]=hash.split('/');
 const issue=origin==='case'?{id:cid,version:Number(revision)}:null;
 const back=issue?'<div class="spread"><small>问题单 '+esc(cid)+' · v'+issue.version+'</small><a href="#cases/'+enc(cid)+'">返回原问题单</a></div>':'';
 if(origin&&!issue&&!d.gold.some(g=>String(g.revision)===origin)){
  host.innerHTML='<div class="wb-callout warn">指定的金标版本不可用</div><a href="#insights">返回评测与分析</a>';return
 }
 if(!d.gold.length){host.innerHTML=back+'<div class="wb-callout">本样本尚无已冻结的期望。请先发起事实盲标，由独立负责人复核后再运行评测。</div><a href="#reviews/'+enc(sid)+'">去选样与分发 →</a>';return}
 host.innerHTML=back+`<form class="stack"><div class="grid2"><label class="field">冻结金标<select name="gold">${d.gold.map(g=>`<option value="${g.revision}">v${g.revision} · ${esc(ts(g.created_at))}</option>`).join('')}</select></label><label class="field">证据范围<select name="mode">${user.mode==='full'?'<option value="full">对话与状态</option>':''}<option value="io">仅输入输出</option></select></label></div><div id="assertion" class="wb-callout"></div><div class="spread"><a href="#rubrics">核对判定规则</a><button class="primary">运行评测</button></div></form><div id="result" class="stack"></div><h3>历史评测</h3><div id="history"></div>`;
 const version=hash.split('/')[3];
 if(version&&d.gold.some(g=>String(g.revision)===version))host.querySelector('[name=gold]').value=version;
 return renderAssertions(ctx,host,s,d,result,issue);
 }
 const cutoff=s.meta.cutoff;
 host.innerHTML=`<div class="spread"><div class="row">${badge('第 '+cutoff+' 轮 · 标注锚点')}${badge(user.mode==='io'?'内部状态未知':({PENDING:'等待确认',REJECTED:'已拒绝',CONFIRMED:'已确认'}[s.meta.status]||'缺少时点回执'),s.meta.status==='CONFIRMED'?'good':'gray')}</div>
 <button id="link" class="ghost">服务反馈入口 ↗</button></div>
 ${s.meta.complete?'':'<div class="wb-callout warn">材料不完整，缺少部分上下文。允许定位与登记补证，不能据此确认全部事实。</div>'}
 <div class="row"><label class="field">跳到轮次<input type="number" id="turn" min="1" max="${s.turns}" value="${cutoff}" style="max-width:108px"></label><button id="jump" style="align-self:flex-end">定位</button><button id="key" style="align-self:flex-end" aria-pressed="false">仅关键轮次</button></div>
 <div id="chat" class="stack" style="max-height:510px;overflow:auto;padding:4px"></div>
 <details><summary>查看可用业务证据</summary><pre>${esc(JSON.stringify({请求:s.meta.request_id,时点状态:s.meta.status,依据:s.meta.reason||s.meta.question,观测:s.meta.observations||[],轨迹:user.mode==='io'?'未接入':s.trace},null,2))}</pre></details>`;
 const chat=host.querySelector('#chat');
 function messages(keyOnly){chat.innerHTML=s.chat.filter(m=>!keyOnly||[1,3,cutoff-1,cutoff,cutoff+1,s.turns].includes(m.turn)).map(m=>`<div class="wb-bubble ${m.role==='user'?'user':''} ${m.turn===cutoff?'focus':''}" data-turn="${m.turn}"><small>${esc(who[m.role]||'事件')} · 第 ${m.turn} 轮</small>${esc(m.text)}</div>`).join('')}
 messages(false);
 const key=host.querySelector('#key');
 key.onclick=()=>{const state=key.getAttribute('aria-pressed')!=='true';key.setAttribute('aria-pressed',state);messages(state)};
 host.querySelector('#jump').onclick=()=>{const n=Number(host.querySelector('#turn').value);if(key.getAttribute('aria-pressed')==='true')key.click();const target=chat.querySelector('[data-turn="'+n+'"]');if(!target)return toast('当前材料未提供该轮。','error');chat.querySelectorAll('.focus').forEach(x=>x.classList.remove('focus'));target.classList.add('focus');target.scrollIntoView({block:'center',behavior:'smooth'})};
 host.querySelector('#link').onclick=()=>feedbackLink(ctx,s);
 }
 root.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>page(+b.dataset.tab));
 await page(hash.split('/')[2]==='eval'?2:hash.split('/')[2]==='compare'?1:0)
}
async function issues(ctx){
 const {root,api,hash,esc,refresh,dialog,toast}=ctx;
 const [path,query]=hash.split('?',2), id=path.split('/')[1], params=new URLSearchParams(query);
 const q=(params.get('q')||'').trim().slice(0,90);
 const state=Object.hasOwn(labels,params.get('state'))?params.get('state'):'';
 const filters=new URLSearchParams();
 if(q)filters.set('q',q);
 if(state)filters.set('state',state);
 const handoff=params.get('handoff')==='true';
 if(handoff)filters.set('handoff','true');
 const suffix=filters.size?'?'+filters:'';
 const list=await api('/api/cases'+suffix);
 const c=id?list.find(x=>x.id===id):list[0];
 root.classList.add('case-browser');
 root.innerHTML=head('问题跟进','核对原始证据，记录处理进展，复验通过后再关闭。','<a href="#samples" class="btn primary">从样本建单 ＋</a>');
 root.querySelector('.page-head').classList.add('sample-heading');
 root.insertAdjacentHTML('beforeend',`<form class="panel row" role="search" data-case-filter>
 <input name="q" aria-label="检索问题" type="search" maxlength="90" placeholder="标题、编号或完整反馈回执" style="flex:1 1 220px;min-width:0" value="${esc(q)}">
 <button type="submit" class="ghost">搜索</button>
 <select id="filter" aria-label="问题状态"><option value="">全部状态</option>${Object.entries(labels).map(([k,v])=>'<option value="'+k+'"'+(state===k?' selected':'')+'>'+v+'</option>').join('')}</select>
 <label><input type="checkbox" name="handoff" ${handoff?'checked':''}> 只看待接手</label>
 ${suffix?'<a href="#cases">清除筛选</a>':''}</form>`);
 const search=root.querySelector('[data-case-filter]');
 search.onsubmit=e=>{
   e.preventDefault();
   const next=new URLSearchParams(),text=search.elements.q.value.trim(),selected=search.querySelector('#filter').value;
   if(text)next.set('q',text);
   if(selected)next.set('state',selected);
   if(search.elements.handoff.checked)next.set('handoff','true');
   ctx.go(next.size?'cases/?'+next:'cases');
 };
 search.querySelector('#filter').onchange=search.elements.handoff.onchange=()=>search.requestSubmit();
 if(!c&&id){root.insertAdjacentHTML('beforeend','<section class="panel empty">当前租户中找不到该问题单。<a href="#cases">返回问题列表</a></section>');return}
 if(!c){root.insertAdjacentHTML('beforeend','<section class="panel empty">'+(suffix?'没有匹配的问题单':'暂无问题单。可从数据页的具体样本登记异常，或从服务对象的跟进请求建立。')+'</section>');return}
 const receiptLine=row=>row?'<small>'+(row.separate?'单独跟进':'原事项跟进')+' · 反馈回执 <code>'+esc(row.receipt)+'</code></small>':'';
 const choice=x=>{
   const receipt=x.service_receipts?.find(row=>row.receipt===q)??x.service_receipts?.[0];
   return `<a data-state="${x.state}" class="${x.id===c.id?'on':''}" href="#cases/${enc(x.id)}${esc(suffix)}">${esc(x.title)}
     <small>${esc(x.sample_id)}　·　${labels[x.state]}</small><small>${esc(x.id)}</small>
     ${receiptLine(receipt)}<small>${ts(x.updated_at)} · ${x.needs_handoff?'待接手 · ':''}${esc(x.owner)}</small></a>`;
 };
 const moves={new:['diagnosis','evidence'],diagnosis:['evidence','verification'],evidence:['diagnosis'],verification:['diagnosis','closed'],closed:['diagnosis']};
 root.insertAdjacentHTML('beforeend',`<div class="wb-split"><aside class="panel wb-choices" aria-label="问题单列表">${list.map(choice).join('')}</aside>
 <section class="panel stack"><div class="spread"><h2>${esc(c.title)}</h2>${badge(labels[c.state],c.state==='closed'?'good':'warn')}</div><div class="wb-callout">${esc(c.reason)}</div><small>${esc(c.id)}　·　版本 ${c.version}　·　最近经办 ${esc(c.owner)}</small>
 ${c.needs_handoff?'<p class="wb-callout warn">待接手 · 当前没有可继续经办的负责人。请核对原单，记录下一步进展后由你经办。</p>':''}
 ${(c.service_receipts||[]).map(receiptLine).join('')}
 <div class="row case-links">${ref(c.sample_id,'查看原始证据')}${c.state==='closed'?'':'<a href="#samples/'+enc(c.sample_id)+'/eval/case/'+enc(c.id)+'/'+c.version+'">运行复验</a>'}<a href="#optimization/case/${enc(c.id)}/${c.version}">创建调优任务</a>
 ${(c.delivery_requests||[]).map(x=>'<a href="#delivery/work/item/'+enc(x.id)+'">'+(x.current?'待独立复验':'历史复验')+' · 问题单 v'+x.version+'</a>').join('')}
 ${(c.optimization_runs||[]).map(r=>'<a href="#optimization/'+enc(r.id)+'">调优记录 '+esc(r.id.slice(-6))+' · 问题单 v'+r.issue_version+'</a>').join('')}</div>
 ${c.state==='verification'?'<div class="wb-callout" data-verification>本单最近评测 · '+(c.verification?'样本 v'+c.verification.revision+' · 金标 v'+c.verification.gold_version+' · '+(c.verification.mode==='io'?'仅输入输出':'全轨迹')+(c.verification.partial?' · 部分字段，需完整复验':'')+' · 通过 '+c.verification.passed+' / '+c.verification.total+'<br><code>'+esc(c.verification.id)+'</code> <a href="#'+esc(reportLocation('',c.verification.id))+'">核对历史报告</a>':'当前没有可核对的正式报告，请运行复验。')+'</div>':''}
 <div class="row case-moves">${moves[c.state].map(x=>'<button class="btn" data-move="'+x+'">'+(x==='closed'?'验证并关闭':x==='diagnosis'&&c.state==='closed'?'重新打开':'转为'+labels[x])+'</button>').join('')}</div>
 <h3>处理历史</h3><div>${c.history.map(h=>`<div class="wb-event"><b>${labels[h.state]} · ${esc(h.note)}</b><small>${ts(h.at)}　·　${esc(h.actor)}</small>${h.evaluation_id?'<small data-closure>关闭依据 · <code>'+esc(h.evaluation_id)+'</code></small><button class="ghost" data-closure-report="'+h.version+'">查看关闭报告</button> <a href="#'+esc(reportLocation('',h.evaluation_id))+'">核对历史报告</a>':''}</div>`).join('')}</div></section></div>`);
 const choices=root.querySelector('.wb-choices'), active=choices.querySelector('a.on');
 if(active){
  active.setAttribute('aria-current','page');
  const item=active.getBoundingClientRect(),box=choices.getBoundingClientRect();
  if(item.bottom>box.bottom)choices.scrollTop+=Math.min(item.top-box.top,item.bottom-box.bottom);
 }
 root.querySelectorAll('[data-closure-report]').forEach(button=>button.onclick=async()=>{
  const version=Number(button.dataset.closureReport);
  const entry=c.history.find(h=>h.version===version);
  button.disabled=true;
  try{
   const row=await api('/api/cases/'+enc(c.id)+'/history/'+version+'/evaluation');
   if(!button.isConnected)return;
   if(row.id!==entry?.evaluation_id||row.sample_id!==c.sample_id)throw Error('关闭依据已变化。');
   dialog('关闭报告 · '+c.sample_id,'<small>样本 v'+row.revision+' · '+ts(row.created_at)+' · <code>'+esc(row.id)+'</code></small>'+result(row.report,esc));
  }catch(error){
   if(button.isConnected){toast(error.message,'error');await refresh()}
  }finally{button.disabled=false}
 });
 root.querySelectorAll('[data-move]').forEach(b=>b.onclick=()=>{
  let stage='write';
  const operation=crypto.randomUUID();
  const target=b.dataset.move;
  const content='<label class="field">本次处理依据<textarea minlength="2" maxlength="1000" name="note" required></textarea></label>'+
   (target==='closed'?'<small>'+(c.verification?'核对报告 '+esc(c.verification.id)+'，样本 v'+c.verification.revision+'，金标 v'+c.verification.gold_version+'。':'暂无可核对的正式报告。')+'所有检查点都可判且通过后才能关闭。</small>':'');
  dialog(b.textContent,content,async(d,form)=>{
   if(stage==='changed'){await refresh();return}
   const field=form.querySelector('textarea');
   field.readOnly=true;
   const body={state:target,note:d.note.trim(),version:c.version,operation_id:operation,...(target==='closed'?{evaluation_id:c.verification?.id??null}:{})};
   try{
    const reply=await recordProgress(api,c.id,body,stage);
    if(!form.closest('dialog')?.open||!b.isConnected)return false;
    if(reply.stage!=='done'){
     stage=reply.stage;
     form.querySelector('.err').textContent=reply.message;
     form.querySelector('[type=submit]').textContent=progressLabels[stage];
     return false;
    }
    toast(reply.message);
    const next='cases/'+enc(c.id);
    if(hash===next)await refresh();else ctx.go(next);
   }finally{field.readOnly=stage!=='write'}
  },progressLabels.write);
 });
}
async function insights(ctx){
 const {root,api,esc}=ctx,{mode,report,path,rules}=reportView(ctx.hash);
 let d;
 try{d=await api(path)}catch(error){
  if(![404,422].includes(error.status))throw error;
  root.innerHTML='<div class="panel stack"><p role="alert">'+esc(error.message)+'</p><a href="#insights">查看最新报告</a></div>';
  return;
 }
 if(!matchesReportQuery(d,mode,report)){
  root.innerHTML='<section class="panel stack"><p role="alert">报告与查询条件不符，请重试核对。</p><button>重试</button><a href="#insights">查看最新报告</a></section>';
  root.querySelector('button').onclick=ctx.refresh;
  return;
 }
 root.classList.add('analysis-workspace');
 root.innerHTML=`<header class="analysis-head"><div><h1>评测与分析</h1><p>仅汇总本批检查点，同一样本的多次复验分别计入。</p></div><a href="#samples" class="btn primary">选择样本运行评测 →</a></header>
 <div class="stack"><section class="panel stack"><div class="spread"><h2>评测报告</h2><a href="#insights" data-latest ${path==='/api/insights'?'hidden':''}>查看最新报告</a></div>
 <form class="report-query" data-search-report>
  <label>评测范围<select id="scope" aria-label="选择评测范围"><option value="">全部范围</option>${ctx.user.mode==='full'?'<option value="full">全轨迹</option>':''}<option value="io">仅输入输出</option></select></label>
  <label>报告编号<input name="report" maxlength="100" placeholder="输入完整编号" value="${esc(report)}"></label>
  <button class="primary" type="submit">查找报告</button>
 </form>
 <p class="report-note" role="status" hidden>报告编号已更改，请查找报告或切换评测范围。</p>
 <div class="report-results">
 <div class="report-range"><small data-report-range>匹配 ${d.total} 条 · 本批 ${d.runs.length} 条</small>
 ${d.after?'<a href="#'+esc(reportLocation(mode,'','',d.after))+'">更新一批</a>':''}
 ${d.before?'<a href="#'+esc(reportLocation(mode,'',d.before))+'">更早一批</a>':''}
 ${d.case_id?'<a href="#cases/'+enc(d.case_id)+'">返回原问题单</a>':''}</div>
 <div class="wb-callout" id="sum"></div><div id="runs"></div></div></section>
 <section class="panel stack gold-versions"><div class="spread"><h2>冻结金标</h2><a href="#${esc(rules.slice(1))}">查看金标规则</a></div>
 ${table(['样本','版本','来源','冻结时间',''],d.gold.map(g=>[ref(g.sample_id,esc(g.sample_id)),'v'+g.revision,esc(g.source),ts(g.created_at),'<a href="#samples/'+enc(g.sample_id)+'/eval/'+enc(g.revision)+'">打开评测 →</a>']))}</section>
 <p class="report-note">下方为当前工作区的概况，不随报告筛选变化。</p><div class="grid2"><section class="panel stack"><h2>问题处理状态</h2>${table(['阶段','问题数'],d.states.map(x=>[labels[x.state],x.n]))}</section><section class="panel stack"><h2>服务对象反馈</h2><div class="row">${['轻松','一般','费劲','跳过'].map(e=>badge(e+' '+d.feedback.filter(r=>r.effort===e).length,'gray')).join('')}</div><small>最近 ${d.feedback.length} 条 · 请求继续跟进 ${d.feedback.filter(x=>x.followup).length} 条</small>${d.feedback.filter(x=>x.comment).map(x=>'<div class="wb-callout">'+esc(x.comment)+'　'+ref(x.sample_id,'查看来源')+'</div>').join('')}</section></div></div>`;
 const sel=root.querySelector('#scope');
 sel.value=mode;
 const input=root.querySelector('[data-search-report] input'),latest=root.querySelector('[data-latest]');
 input.oninput=()=>{
  const dirty=input.value.trim()!==report;
  root.querySelector('.report-results').hidden=dirty;
  root.querySelector('.report-note').hidden=!dirty;
  latest.hidden=!dirty&&path==='/api/insights';
 };
 latest.onclick=e=>{e.preventDefault();ctx.go('insights')};
 sel.onchange=()=>ctx.go(reportLocation(sel.value,input.value.trim()));
 root.querySelector('[data-search-report]').onsubmit=e=>{
  e.preventDefault();
  const next=reportLocation(mode,e.currentTarget.elements.report.value.trim());
  if(ctx.hash===next)ctx.refresh();else ctx.go(next);
 };
 const ar=d.runs;
 const ids=new Set(ar.map(x=>x.sample_id));
 root.querySelector('#sum').textContent=ar.length+' 次运行，涉及 '+ids.size+' 条不同样本。相同样本可能多次复验，请按金标版本和共同可判项比较。'+d.inference.reason;
 root.querySelector('#runs').innerHTML=table(['核对','样本 / 时间','金标','证据','可判项通过','覆盖率'],ar.map((r,i)=>[
  '<button data-report="'+i+'" class="ghost">明细</button>',
  ref(r.sample_id,esc(r.sample_id))+'<small>'+ts(r.created_at)+'</small>','v'+r.gold_version,
  r.report.mode==='full'?'全轨迹':'仅对话',r.report.passed+' / '+r.report.known,value(r.report.known,r.report.total)
 ]),report?'未找到可访问的匹配报告，请核对完整编号和评测范围。':'尚未运行相应范围的评测。');
 labelReportCells(root,'#runs',2);
 labelReportCells(root,'.gold-versions',2);
 root.querySelectorAll('[data-report]').forEach(b=>b.onclick=()=>{
  const run=ar[+b.dataset.report];
  const form=ctx.dialog('历史评测 · '+run.sample_id,
   '<small>报告编号 · '+esc(run.id)+'　样本 v'+run.revision+'</small>'+result(run.report,esc)+
   '<div class="row"><button type="button" data-check-report>按原条件复算</button><small>只作核对，不新增运行记录。</small></div><div data-recompute aria-live="polite"></div>');
  const action=form.querySelector('[data-check-report]'),output=form.querySelector('[data-recompute]');
  action.onclick=async()=>{
   if(action.disabled)return;
   action.disabled=true;
   output.textContent='正在核对原报告…';
   try{
    const reply=await api('/api/samples/'+enc(run.sample_id)+'/evaluations/'+enc(run.id)+'/recompute',{method:'POST'});
    if(reply?.source_id!==run.id||reply.draft!==true||typeof reply.same!=='boolean'||!reply.report)throw Error('复算结果与原报告不符，请重新核对。');
    output.innerHTML='<div class="wb-callout">复算结果'+(reply.same?'与原报告一致':'与原报告不同')+' · 未保存</div>'+(reply.same?'':result(reply.report,esc));
   }catch(error){
    if((error.status===403||error.status===404)&&!ctx.signal.aborted){
     if(form.isConnected){form.closest('dialog')?.close();form.replaceChildren()}
     ctx.refresh();
    }else output.innerHTML='<p role="alert" class="err">'+esc(error.message)+'</p>';
   }
   finally{action.disabled=false}
  };
 })
}
function labelReportCells(root,selector,skip){
 const grid=root.querySelector(selector+' table');
 if(!grid)return;
 const labels=Array.from(grid.querySelectorAll('th'),th=>th.textContent);
 for(const row of grid.tBodies[0].rows){
  for(const cell of row.cells){
   if(cell.cellIndex>=skip&&labels[cell.cellIndex])cell.dataset.label=labels[cell.cellIndex];
  }
 }
}
async function rubrics(ctx){
 const {root,api,esc,dialog,refresh,user}=ctx,ar=await api('/api/rubrics'),owner=user.role==='owner';
 const back=user.role==='fde'&&reportReturn(ctx.hash);
 root.classList.add('analysis-workspace');
 root.innerHTML=`<header class="analysis-head"><div><h1>金标规则</h1><p>每个字段独立修订。历史报告保留运行时的判定方法和版本。</p></div>
 ${owner?'<button class="primary" id="publish">发布新版本 ＋</button>':back?'<a class="btn primary" href="'+esc(back)+'">返回评测报告</a>':'<span>仅金标负责人可发布</span>'}</header>
 <div class="stack"><section class="panel stack"><h2>判定方法与适用范围</h2>
 <p class="report-note">${esc(ruleGuidance)}${owner?'':' 仅金标负责人可发布规则。'}</p>
 <dl class="rule-methods">
 <div><dt>严格文本匹配</dt><dd>去掉首尾空格后逐字比较，适用于日期、时刻和业务状态。</dd></div>
 <div><dt>全半角与大小写归一</dt><dd>按 Unicode NFKC 规范化全半角等形式，并折叠大小写后比较。</dd></div>
 <div><dt>实际值包含期望</dt><dd>只判断片段是否出现。否定语句也可能命中，不适合核实业务成功。</dd></div>
 </dl></section>
 <section class="panel stack rule-history"><h2>规则修订记录</h2>${table(['字段','版本','比较方法','变更理由','发布时间'],ar.map(x=>[esc(x.field),'v'+x.revision,esc(methods[x.method]),esc(x.rationale),ts(x.created_at)]),'还没有覆盖默认判定的字段。')}</section></div>`;
 labelReportCells(root,'.rule-history',2);
 if(owner&&user.tenant==='jc'&&user.mode==='full'){
   const host=document.createElement('div');
   root.querySelector('.stack').append(host);
   const {mountPendingComparisons}=await import('./compare-surface.js');
   if(host.isConnected)mountPendingComparisons(ctx,host);
 }
 if(owner)root.querySelector('#publish').onclick=()=>dialog('发布字段判定规则',`<label class="field">字段名<input name="field" required maxlength="60" placeholder="例如 时刻"></label><label class="field">比较方法<select name="method">${Object.entries(methods).map(([k,v])=>'<option value="'+k+'">'+v+'</option>').join('')}</select></label><label class="field">适用范围和变更理由<textarea name="rationale" required minlength="4" maxlength="500"></textarea></label><div class="wb-callout warn">此变更影响当前租户中所有同名字段的后续评测。</div>`,async d=>{d.previous=ar.find(r=>r.field===d.field.trim())?.revision||0;await api('/api/rubrics',{method:'POST',body:d});await refresh()},'确认发布')
}
async function service(ctx){
 const {root,api,hash,esc}=ctx,uri='/api/service/'+enc(hash.split('/')[1]||''),d=await feedbackReader(api)(uri);
 if(ctx.signal.aborted)return;
 root.classList.add('customer-view');
 const brand='<div class="customer-brand">服务反馈</div>';
 const expired=notice=>{
   root.innerHTML=brand+`<section class="panel stack"><h1>反馈链接已失效</h1>
     <p class="err" role="alert">${esc(notice)}</p><p class="muted">重试只查询结果，不会提交反馈。</p><button type="button">重试</button></section>`;
   root.querySelector('button').onclick=ctx.refresh;
 };
 if(d.unavailable)return expired(d.notice);
 const done=(r,latest=d)=>{
   const previous=!!latest.notice;
   const label=previous?'此前反馈进度':'跟进进度';
   const progress=latest.progress||'暂时无法核实，请向原服务渠道查询，勿重复提交。';
   root.innerHTML=brand+`<section class="panel customer-receipt" role="status">
     <header><span>${previous?'反馈记录':'已登记'}</span>
     <h1>${previous?'此链接已有反馈':r.followup?'已登记继续跟进的请求':'感谢你的反馈'}</h1></header>
     ${previous?'<p class="err" role="alert">'+esc(latest.notice)+'</p>':''}
     ${r.followup?'<div class="customer-progress"><strong>'+label+' · '+esc(progress)+'</strong><button type="button">刷新进度</button></div>':''}
     ${previous?'':'<p>'+(r.followup?'链接有效期内可随时查询进度，无须重复提交。':'本次反馈不会改变已记录的业务结果。')+'</p>'}
     <small>${previous?'此前反馈回执':'回执'}　${esc(r.receipt)}</small></section>`;
   if(!r.followup)return;
   const region=root.querySelector('.customer-progress');
   const text=region.querySelector('strong'), refresh=region.querySelector('button');
   const watcher=watchFeedbackProgress(api,uri,r.receipt,state=>{
     if(state.expired)return expired('无法核对最新进度，请向原服务渠道核实，勿重复提交。');
     refresh.disabled=!!state.loading;
     region.setAttribute('aria-busy',String(!!state.loading));
     text.classList.toggle('err',!!state.error);
     text.textContent=state.loading?'正在核对最新进度…':state.error||label+' · '+state.progress;
   });
   refresh.onclick=watcher.refresh;
   ctx.signal.addEventListener('abort',watcher.dispose,{once:true});
 };
 if(d.receipt)return done(d.receipt);
 root.innerHTML=brand+`<form class="panel stack customer-form"><header><span class="badge">办理结果</span><h1>${esc(d.outcome)}</h1></header>
 <p class="err" role="alert" hidden></p><small data-earlier hidden></small>
 <fieldset><legend>这次办理费劲吗？</legend><div class="customer-efforts">${['轻松','一般','费劲','跳过'].map(x=>`<label><input name="effort" type="radio" value="${x}" ${x==='跳过'?'checked':''}>${x}</label>`).join('')}</div></fieldset>
 <label class="field">想补充的情况（选填）<textarea name="comment" rows="4" maxlength="500" placeholder="无需重复叙述办理过程，请勿填写证件或联系方式。"></textarea></label>
 <div><label class="customer-choice"><input type="checkbox" name="followup"> 还需要帮助，请继续跟进这件事</label><label class="customer-choice" hidden><input type="checkbox" name="separate"> 这是另一件事，请单独跟进</label><p class="muted">可以跳过评价直接请求帮助。反馈不会改变办理结果。</p></div><button class="primary">提交</button></form>`;
 const form=root.querySelector('form');
 form.elements.followup.onchange=()=>{
   form.elements.separate.parentElement.hidden=!form.elements.followup.checked;
   if(!form.elements.followup.checked)form.elements.separate.checked=false;
 };
 const alert=form.querySelector('[role=alert]'), prior=form.querySelector('[data-earlier]'), submit=form.querySelector('button');
 const retry=document.createElement('button'), check=document.createElement('button');
 retry.textContent='按原内容重试';check.textContent='核对提交结果';
 for(const item of [retry,check]){item.type='button';item.hidden=true;form.append(item)}
 let pending=null,busy=false;
 const message=text=>{alert.textContent=text;alert.hidden=!text};
 message(d.notice);
 const lock=value=>{
   for(const el of form.querySelectorAll('input'))el.disabled=value;
   form.elements.comment.readOnly=value;submit.hidden=value;
 };
 const stop=()=>{
   form.querySelector('.badge').textContent='反馈记录';
   form.querySelector('h1').textContent='反馈链接已失效';
   form.querySelector('.muted').textContent='本页仅保留本次填写的内容，关闭后不会保存草稿。';
   message(unavailableFeedback(pending));pending=null;
 };
 const reconcile=async()=>{
   if(busy||!pending)return;
   busy=true;retry.hidden=check.hidden=true;message('');
   try{
     const latest=await api(uri,{headers:{'X-FDG-Feedback-Operation':pending.body.operation}});
     if(ctx.signal.aborted)return;
     const saved=latest.receipt;
     if(latest.submission==='missing'&&saved===null&&!pending.expected&&!pending.rejected){
       if(pending.validationError){
         message(pending.validationError);pending=null;lock(false);
       }else{
         message('尚未查到本次反馈。可再次核对，或按原内容重试。');retry.hidden=false;
       }
     }else if(saved?.receipt&&(latest.submission==='other'||pending.rejected)){
       prior.textContent='此前登记的反馈 · 回执　'+saved.receipt;prior.hidden=false;
       message('此链接已有一份反馈，本次内容未登记。请保留下方填写的内容，从原服务渠道获取新链接。');pending=null;
     }else if(latest.submission==='matched'&&saved?.receipt&&saved.followup===pending.body.followup&&(!pending.expected||saved.receipt===pending.expected)){
       pending=null;done(saved,latest);
     }else message('无法核对本次反馈，请先核对提交结果，勿重复提交。');
   }catch(e){
     if(e.status===404)stop();
     else message('暂时无法核对本次反馈，勿重复提交。'+e.message)
   }
   finally{check.hidden=!pending;busy=false}
 };
 const send=async body=>{
   if(busy)return;
   busy=true;lock(true);message('');retry.hidden=check.hidden=true;
   try{
     rememberFeedback(d.scope,body.operation);
     const response=await api(uri,{method:'POST',body});
     pending={body,expected:response.followup===body.followup?response.receipt:undefined};
   }catch(e){
     if(e.status===404){stop();return}
     if(e.status===422&&pending)pending.validationError=e.message;
     else if([400,401,403,422].includes(e.status)){message(e.message);lock(false);pending=null;return}
     else pending={body,rejected:e.status===409};
   }finally{busy=false}
   await reconcile();
 };
 check.onclick=reconcile;
 retry.onclick=()=>{if(pending&&!retry.hidden)send(pending.body)};
 form.onsubmit=e=>{
   e.preventDefault();
   if(busy||submit.hidden)return;
   const f=e.target;
   send({effort:f.elements.effort.value,comment:f.elements.comment.value,followup:f.elements.followup.checked,separate:f.elements.separate.checked,operation:crypto.randomUUID()});
 };
}
export async function render(ctx){return ({samples,cases:issues,insights,rubrics,service})[ctx.view](ctx)}
