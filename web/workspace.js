import {adjustDraft,draftDifferences,draftHistory,revertedDraftChanges,hasDraftChanges,liveDraftChanges,restoreDraft,reviewDraft,sameDraft,saveDraft,savedDraft} from './model-draft.js';
import {groupPortfolio,total,fraction,usagePath} from './portfolio.js';
import {changeMember,memberNotice,readMembers} from './member-change.js';
import {announceChange,confirmModelReader,readAuditPage,needsRecheck} from './session-sync.js';
import { formatUncertainty } from './review-score.js';
import { mountSiteScan } from './site-scan-ui.js';
const paths=[
 ['connections','绑定目标系统','选系统、导入数据，并核对取证权限。','connections'],
 ['ontology','校验本体与证据','对齐请求、对话和回复时点的状态。','tools'],
 ['models','检查模型与额度','为判定、候选选择可用的模型或规则。','models'],
 ['samples','检查可评样本','从原文与业务回执定位变化。','samples'],
 ['reviews','发起专家评测','筛选高优先级样本，分发独立问卷。','campaigns'],
 ['insights','复核金标与评测','检查已冻结期望值、未知项与结果。','evaluations'],
 ['optimization','编排规则、沙盒回放','检验候选和基线，提交独立验收。','runs'],
 ['experiments','审批、分流与恢复','查看隔离目标的版本、护栏与实验记录。','active']
];
const fmt=x=>new Date(x).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
const when={reviews:'问卷',session:'会话',member:'成员',tenant:'租户',target:'目标系统',evaluation:'评测',case:'问题',service:'服务',review:'问卷',campaign:'问卷',questionnaire:'问卷',optimization:'调优',opt:'调优',agent:'AI 委托',delegate:'委托',model:'模型',tool:'工具',data:'数据',plugin:'插件',gold:'金标',experiment:'实验',import:'导入',annotation:'标注',packet:'答卷',cap:'能力',rev:'评审'};
const act={dispatch:'发起',reassign:'改派',remind:'站内提醒',reserve:'预留额度',settle:'结算额度',reconcile:'待对账',fde_scope:'调整 FDE 权限范围',login:'登录',logout:'退出',switch:'切换',create:'新建',run:'执行',assign:'授权',publish:'发布',revoke:'撤回',submit:'提交',feedback:'反馈',link:'生成链接',claim:'领取',preview:'预览',freeze:'冻结',save:'保存',register:'注册',import:'导入',check:'校验',new:'新建',commit:'确认',approve:'批准',restore:'恢复',decline:'回避',extract:'抽取',password:'修改密码',diagnosis:'开始诊断',verification:'待验证',closed:'已关闭',evidence:'补证',start:'开始',review:'复核',send:'分发',issue:'签发',evaluate:'评测'};
function message(x){
 const debugNames={'debug.run':'运行离线对照','debug.lesson':'保存租户经验','debug.retire':'停用租户经验'};
 if(Object.hasOwn(debugNames,x))return debugNames[x];
 if(x==='reviews.submit')return '封存专家答卷';const [kind,...rest]=x.split('.');return (when[kind]||kind)+' · '+rest.map(y=>act[y]||y).join(' / ')}
const percent=(a,b)=>b?Math.round(100*a/b)+'%':'—';
const input=(name,label,extra='')=>`<label class="field">${label}<input name="${name}" ${extra}></label>`;
const options=(name,label,items)=>`<label class="field">${label}<select name="${name}">${Object.entries(items).map(([k,v])=>`<option value="${k}">${v}</option>`).join('')}</select></label>`;
function head(name,txt,button=''){return `<div class="page-head"><div><h1>${name}</h1><p>${txt}</p></div>${button}</div>`}
const btn=(hash,label)=>`<a class="btn primary" href="#${hash}">${label}</a>`;
const table=(cols,body)=>`<div class="table-wrap wb-table"><table><thead><tr>${cols.map(c=>'<th>'+c+'</th>').join('')}</tr></thead><tbody>${body}</tbody></table></div>`;
function enabledForModel(user){
 return user.role==='fde'&&user.mode==='full'&&!user.is_agent
}
function discoveryToolbar(){
 return `<div class="wb-simulation">
   <div><h3>平台目录发现</h3><p>无需导入。只读模拟目录，不连接外部平台，也不绑定系统。</p>
    <p role="status" data-draft-writing hidden>正在核对个人草稿。核对结束后可重新扫描或切换授权范围。</p></div>
   <div class="wb-model-actions">
    <select aria-label="模拟授权范围"><option value="suite">完整目录</option><option value="partial">部分目录</option><option value="branches">多实例目录</option><option value="shared">同域多实例</option></select>
    <button class="primary" data-simulate>模拟授权并发现系统</button>
   </div>
   <div data-preview aria-live="polite"></div>
  </div>`
}
// Only display a draft whose page manifest, application identities and field links agree.
function directoryGroups(data,tenant,platform){
 const invalid=()=>{throw Error('目录与当前模拟授权不一致，请重试。')};
 const text=s=>typeof s==='string'&&s.trim().length>0;
 const texts=a=>Array.isArray(a)&&a.every(text);
 const pages=data?.pages;
 if(!pages||data.tenant!==tenant||data.platform!==platform||data.simulated!==true||data.external_calls!==0||
   !Array.isArray(data.systems)||!Array.isArray(data.candidates)||!texts(data.gaps)||data.complete!==(data.gaps.length===0)||
   !text(data.model_version)||!/^[0-9a-f]{12}$/.test(data.model_version)||
   !Number.isSafeInteger(pages.expected)||pages.expected<1||!Array.isArray(pages.received)||!pages.received.length||
   !pages.received.every(n=>Number.isSafeInteger(n)&&n>=1&&n<=pages.expected)||
   (data.complete&&(platform==='partial'||pages.received.length!==pages.expected))||
   !Array.isArray(data.manifest)||data.manifest.length!==pages.received.length)invalid();
 const key=(domain,id,instance)=>{
  if(!text(domain)||!text(id)||!text(instance))invalid();
  return JSON.stringify([domain,id,instance]);
 };
 const pending=new Set(pages.received), declared=new Set();
 for(const source of data.manifest){
  if(!source||!pending.delete(source.page)||source.version!==data.model_version||!Array.isArray(source.entries))invalid();
  const entries=new Set();
  for(const row of source.entries){
   const k=key(row?.domain,row?.id,row?.instance_id);
   if(entries.has(k))invalid();
   entries.add(k);
   declared.add(k);
  }
 }
 if(pending.size)invalid();

 const index=new Map(), groups=new Map(), expected=new Set();
 const pair=(a,b,field)=>JSON.stringify([[a,b].sort(),field]);
 for(const item of data.systems){
  const k=key(item?.domain,item?.id,item?.instance_id);
  if(!declared.delete(k)||!text(item.name)||!text(item.instance_name)||!Array.isArray(item.fields)||
    !texts(item.paths)||!item.paths.length||!texts(item.basis)||!item.basis.length||
    !text(item.suggestion?.label)||!texts(item.suggestion.signals)||
    (!item.suggestion.signals.length&&item.suggestion.label!=='待确认'))invalid();
  const group=groups.get(item.instance_id)||{id:item.instance_id,name:item.instance_name,apps:[],fields:new Map()};
  if(group.name!==item.instance_name)invalid();
  const keys=new Set();
  for(const f of item.fields){
   if(!text(f?.key)||!text(f.label)||keys.has(f.key))invalid();
   keys.add(f.key);
   const others=group.fields.get(f.key)||[];
   for(const other of others)expected.add(pair(k,other,f.key));
   others.push(k);
   group.fields.set(f.key,others);
  }
  group.apps.push(item);
  groups.set(item.instance_id,group);
  index.set(k,item);
 }
 if(declared.size||expected.size!==data.candidates.length)invalid();
 const links=data.candidates.map(link=>{
  if(!link||link.verified!==false||!text(link.basis))invalid();
  const a=key(link.from_domain,link.from,link.from_instance),b=key(link.to_domain,link.to,link.to_instance);
  if(!expected.delete(pair(a,b,link.field)))invalid();
  const left=index.get(a),right=index.get(b);
  if(![left,right].every(item=>item.fields.some(f=>f.key===link.field&&f.label===link.label)))invalid();
  return {left,right,link};
 });
 return {groups:[...groups.values()],links};
}
function debugEntry(user,target){
 if(target.kind==='result'||(target.mode!=='io'&&user.mode!=='full'))return '';
 return `<a class="debug-entry" href="#connections/debug?tenant=${encodeURIComponent(user.tenant)}&amp;target=${encodeURIComponent(target.id)}">调试此系统</a>`;
}
function discoveryControls(ctx,catalog){
 const {root,user,api,esc,signal}=ctx;
 const panel=root.querySelector('.wb-enterprise');
 const list=panel.querySelector('[data-bound]');
 const scope=panel.querySelector('.wb-simulation select');
 const gap=items=>items.map(text=>`<p class="wb-model-gap">${esc(text)}</p>`).join('');
 const count=n=>Number.isSafeInteger(n)&&n>=0;
 const source=panel.querySelector('[data-local]');
 const simulation=panel.querySelector('[data-preview]');
 let selected,cancelDraft;
 // A directory or draft response may arrive after access to the full model ended.
 // Verify the reader again before showing any fresh cards, proposal or receipt.
 async function checkReader(parent){
  const timeout=AbortSignal.timeout(15000);
  const active=AbortSignal.any([parent,timeout]);
  try{
   await confirmModelReader(api,user,active);
   active.throwIfAborted();
  }catch(error){
   if(parent.aborted)throw error;
   if(timeout.aborted)throw Error('核对工作区超时，请重试。');
   if(error.status===403&&root.isConnected){
    cancelDraft?.();
    root.replaceChildren(panel);
    root.closest('.wb-content')?.querySelector('.wb-top .badge')?.remove();
    panel.className='wb-model-access';
    panel.innerHTML=`
     <span>${ctx.icon('cases')}</span>
     <div role="alert">
      <h1>建模授权已变化</h1>
      <p>已隐藏系统目录和个人草稿。请重新核对工作区，再按当前权限扫描或载入草稿。</p>
     </div>
     <button type="button" class="primary">${ctx.icon('refresh')}重新核对工作区</button>`;
    const refresh=panel.querySelector('button');
    refresh.onclick=()=>location.reload();
    refresh.focus();
   }
   throw error;
  }
 }
 function renderCatalog(data,platform){
  const {groups}=directoryGroups(data,user.tenant,platform);
  const cardKey=app=>JSON.stringify([app.instance_id,app.domain,app.id]);
  const card=item=>`<div class="wb-model-app" data-app-key="${esc(cardKey(item))}" tabindex="-1" role="region" aria-label="${esc(item.name)}">
   <h4>${esc(item.name)} <small>${esc(item.id)}</small></h4><b>${esc(item.domain)}</b>
   <div class="wb-tags">${item.paths.map(path=>`<code>${esc(path)}</code>`).join('')}</div>
   ${item.manual_type?`<strong class="wb-manual-type">当前业务类型 · ${esc(item.manual_type)}</strong>`:''}
   <div class="wb-ai-type"><strong>AI 类型建议 · ${esc(item.suggestion.label)}</strong>
    <small>${item.suggestion.signals.length?item.suggestion.signals.map(esc).join(' · '):'依据不足，需人工核对'}</small></div>
   <strong>候选字段</strong><div class="wb-tags">${item.fields.map(f=>`<span>${esc(f.label)} <code>${esc(f.key)}</code></span>`).join('')||'暂无已知字段'}</div>
   ${item.basis.map(text=>`<small>${esc(text)}</small>`).join('')}</div>`;
  const section=({name,id,apps})=>`<div role="group" aria-label="${esc(name)}" class="wb-instance">
   <div class="wb-instance-title"><strong>${esc(name)}</strong><code>${esc(id)}</code><span>${apps.length} 套系统</span></div>
   <div class="wb-model-grid">${apps.map(card).join('')}</div></div>`;
  const relation=({left,right,link})=>`<li data-relation>
   <div><span class="wb-instance-key">${esc(left.instance_name)} · ${esc(left.instance_id)}</span>
    <b>${esc(left.name)} 与 ${esc(right.name)}</b> · ${esc(link.label)} <code>${esc(link.field)}</code></div>
   <small>${esc(left.domain)} · ${esc(right.domain)}</small><small>${esc(link.basis)}</small></li>`;
  const filters=groups.length>1?`<div class="wb-instance-filters" role="group" aria-label="筛选实例">
   <button type="button" aria-pressed="true">全部实例</button>
   ${groups.map(g=>`<button type="button" aria-pressed="false">${esc(g.name)}</button>`).join('')}
   <span role="status"></span></div>`:'';
  const chat=`<form class="wb-draft-chat" aria-label="草稿调整">
   <div class="wb-chat-heading">
    <h4>对话调整</h4><span data-adjustments></span>
    <div class="wb-chat-actions">
     <button type="button" data-undo disabled>撤销上一步</button>
     <button type="button" data-reset disabled>恢复扫描结果</button>
    </div>
   </div>
   <div class="wb-chat-compose">
    <input type="text" aria-label="对话调整草稿" autocomplete="off" placeholder="例如，把客服改名为售后中心">
    <button class="primary" type="submit" disabled>应用调整</button>
   </div>
   <section class="wb-draft-live" aria-label="即时预览" hidden>
    <div class="wb-review-title"><strong>即时预览</strong><span data-live-state></span></div>
    <div data-live-cards></div>
   </section>
   <div class="wb-chat-answer" aria-live="polite"></div>
   <small data-chat-hint></small>
   <section class="wb-draft-review" aria-label="调整对照" tabindex="-1" hidden>
    <div class="wb-review-title"><strong>调整对照</strong><span data-total></span></div>
    <div class="wb-review-scope" hidden>
     <span role="status"></span>
     <button type="button">查看全部调整</button>
    </div>
    <dl></dl>
    <p data-reverted hidden></p>
   </section>
   <div class="wb-personal" role="group" aria-label="个人草稿">
    <div><strong data-state role="status"></strong><small data-help></small></div>
    <div class="wb-chat-actions">
     <button type="button" data-inspect hidden>查看旧版调整</button>
     <button type="button" data-load disabled>载入已存草稿</button>
     <button type="button" data-store disabled>保存个人草稿</button>
    </div>
    <div class="wb-rebuild" hidden>
     <span data-guidance></span>
     <button type="button" data-rebuild hidden>用当前调整重建</button>
    </div>
    <div data-overwrite hidden>
     <p>覆盖后仅保留本次调整，未带回的旧版内容不能恢复。</p>
     <button type="button" data-cancel>取消覆盖</button>
     <button type="button" data-confirm>确认覆盖旧版</button>
    </div>
    <div role="alert" hidden></div>
   </div>
   <section class="wb-draft-review wb-proposal" aria-label="旧版调整核对" tabindex="-1" hidden>
    <div class="wb-review-title"><strong>旧版调整核对</strong><span data-counts></span></div>
    <small data-explanation></small>
    <dl></dl>
    <button type="button" data-adopt>采用可复核调整</button>
   </section>
  </form>`;
  simulation.innerHTML=`<div role="region" aria-label="模拟平台模型草稿" class="wb-model-result">
   <div class="wb-draft-head">
    <h3>模拟平台模型草稿 <span class="badge ${data.complete?'good':'warn'}">${data.complete?'完整目录':'部分目录'}</span></h3>
    <span>扫描版本 <code>${esc(data.model_version)}</code></span>
   </div>
   <p>${data.systems.length} 套系统 · ${new Set(data.systems.map(x=>x.domain)).size} 个域名 · 已读 ${data.pages.received.length} / ${data.pages.expected} 页</p>
   ${gap(data.gaps)}
   ${filters}${data.systems.length?chat:''}
   <div class="wb-instance-groups"></div>
   <h4>候选关系 · 待核对</h4>
   <div data-model-pairs></div></div>`;

  // The validated scan remains intact. Only the local projection follows edits.
  let draft=data, scopeId='';
  let history=[],timeline=draftHistory(data,history,scopeId);
  const picks=simulation.querySelectorAll('.wb-instance-filters button');
  const editor=simulation.querySelector('.wb-draft-chat');
  const input=editor?.querySelector('input');
  const send=editor?.querySelector('[type=submit]');
  const undo=editor?.querySelector('[data-undo]');
  const reset=editor?.querySelector('[data-reset]');
  const feedback=editor?.querySelector('.wb-chat-answer');
  const personal=editor?.querySelector('.wb-personal');
  const save=personal?.querySelector('[data-store]');
  const load=personal?.querySelector('[data-load]');
  const rebuild=personal?.querySelector('[data-rebuild]');
  const confirm=personal?.querySelector('[data-overwrite]');
  const live=editor?.querySelector('.wb-draft-live');
  const liveCards=live?.querySelector('[data-live-cards]');
  const inspect=personal?.querySelector('[data-inspect]');
  const proposalBox=editor?.querySelector('.wb-proposal');
  const adopt=proposalBox?.querySelector('[data-adopt]');
  let proposal=null;
  const hint=editor?.querySelector('[data-chat-hint]');
  const review=editor?.querySelector('.wb-draft-review');
  const warning=review?.querySelector('.wb-review-scope');
  const showAll=warning?.querySelector('button');
  const rescan=simulation.closest('.wb-enterprise')?.querySelector('[data-simulate]');
  let stored=savedDraft(data),loaded=false,pending='',error='';
  let outside=0,unsent=false,unverifiedSave=false,writing=false;
  function updateDirectory(){
   if(rescan)rescan.disabled=unsent||writing;
   scope.disabled=unsent||writing;
   panel.querySelector('[data-draft-writing]').hidden=!writing;
  }
  function renderReview(){
   const differences=draftDifferences(data,draft);
   const reverted=loaded&&differences.length?revertedDraftChanges(data,stored.report,draft):[];
   const reminder=review.querySelector('[data-reverted]');
   reminder.hidden=!reverted.length;
   reminder.textContent=reverted.length?'保存后将移除 '+reverted.length+' 项已存调整 · '+
    reverted.map(row=>row.instanceName+' · '+row.title).join('、'):'';
   const hidden=scopeId?differences.filter(item=>item.instanceId!==scopeId).length:0;
   outside=hidden+(scopeId?reverted.filter(item=>item.instanceId!==scopeId).length:0);
   review.hidden=!differences.length;
   warning.hidden=!outside;
   review.querySelector('[data-total]').textContent=`共 ${differences.length} 项`;
   const note=data.complete?'保存将包含全部实例的调整。':'部分目录只能在本页调整，无法保存。';
   warning.querySelector('[role=status]').textContent=outside?`范围外 ${outside} 项。${note}`:'';
   review.querySelector('dl').innerHTML=differenceRows(differences,'data-difference');
   return differences.length-hidden;
  }
  function differenceRows(differences,attribute){
   const labels={name:'改名',type:'类型',removed:'移除关联'};
   return differences.map(item=>`
    <div ${attribute} data-kind="${esc(item.kind)}">
     <dt><b>${esc(item.instanceName)}</b><span>${labels[item.kind]}</span><small>${esc(item.title)}</small></dt>
     <dd><span>${esc(item.before)}</span><span role="img" aria-label="调整为">→</span><strong>${attribute==='data-proposal'&&item.kind==='removed'?'拟移除候选关联':esc(item.after)}</strong></dd>
    </div>`).join('');
  }
  function showProposal(){
   proposalBox.hidden=!proposal;
   const changes=proposal?.report?draftDifferences(data,proposal.report):[];
   proposalBox.querySelector('dl').innerHTML=differenceRows(changes,'data-proposal');
   if(!proposal)return;
   proposalBox.querySelector('[data-counts]').textContent=`可复核 ${changes.length} 项 · 隔离 ${proposal.blocked} 条`;
   proposalBox.querySelector('[data-explanation]').textContent=(changes.length?
    '对照当前目录与旧版提议。采用后可撤销，仍需确认保存。':'没有可带回的调整，当前目录保持不变。')+
    (proposal.blocked?'隔离的旧系统或关联各计一条，不会带入当前草稿。':'');
   adopt.hidden=!changes.length;
  }
  function revealLive(){
   if(!live.hidden)live.scrollIntoView({block:'nearest',behavior:'instant'});
  }
  function showLive(){
   timeline=draftHistory(data,history,scopeId);
   const changes=timeline.visible.length?liveDraftChanges(data,timeline.previous,draft,scopeId):[];
   liveCards.replaceChildren();
   for(const {app,peers,removed} of changes){
    const item=document.createElement('div');
    const names=apps=>apps.map(a=>esc(a.name)).join('、');
    item.innerHTML=`<div><b>${esc(app.instance_name)} · ${esc(app.name)}</b>
     <div>当前类型 · ${esc(app.manual_type||app.suggestion.label)} <span>原建议 · ${esc(app.suggestion.label)}</span></div>
     ${peers.length?`<div>候选关联 · ${names(peers)}</div>`:''}
     ${removed.length?`<div class="wb-live-removed">关联已移除 · ${names(removed)}</div>`:''}
     ${!peers.length&&!removed.length?'<div>暂无候选关联</div>':''}</div>
     <button type="button">查看系统卡片</button>`;
    item.querySelector('button').onclick=()=>{
     const target=Array.from(simulation.querySelectorAll('[data-app-key]')).find(el=>el.dataset.appKey===cardKey(app));
     if(target){
      target.focus({preventScroll:true});
      target.scrollIntoView({block:'center',behavior:'instant'});
     }
    };
    liveCards.append(item);
   }
  }
  const lifetime=new AbortController();
  cancelDraft=()=>lifetime.abort();
  function canRebuild(){
   return stored.repairable&&data.complete&&!scopeId&&!pending&&!input.value.trim()&&hasDraftChanges(data,draft);
  }
  function showPersonal(){
   const changed=hasDraftChanges(data,draft);
   const matches=loaded&&stored.report&&sameDraft(data,stored.report,draft);
   const blocked=!!pending||!!input.value.trim()||!data.complete||stored.invalid;
   const version='v'+stored.revision;
   const status=personal.querySelector('[data-state]');
   const alert=personal.querySelector('[role=alert]');
   status.textContent=pending||(unverifiedSave?'保存结果待核对':matches?'已保存 · '+version:
    changed?'调整未保存':stored.repairable?'草稿待核对 · '+version:stored.outdated?'旧版个人草稿 · '+version:stored.report?'已有个人草稿 · '+version:'未保存');
   live.hidden=!!input.value.trim()||!liveCards.childElementCount;
   live.querySelector('[data-live-state]').textContent=status.textContent;
   inspect.hidden=!stored.outdated||!data.complete;
   inspect.disabled=blocked||changed||!!scopeId||!!proposal;
   showProposal();
   personal.dataset.saved=String(!!matches);
   personal.querySelector('[data-help]').textContent=!data.complete?'部分目录只能在本页调整。':
    input.value.trim()?'请先应用或清空输入。':
    stored.outdated&&!changed?(scopeId?'请切换到全部实例，再核对旧版调整。':'查看旧版调整，核对后再决定是否采用。'):
    changed&&!loaded&&stored.report?'请先撤销调整或恢复扫描结果，再载入已有版本。':
    stored.report&&!changed?'载入后可继续调整。扫描结果不会自动套用个人草稿。':
    matches?'仅本人可见。重新扫描后可手动载入。':
    '仅保存本租户的个人调整，不绑定系统。未保存的调整会在刷新或重扫后清空。';
   rebuild.hidden=rebuild.parentElement.hidden=!stored.repairable;
   if(stored.repairable){
    rebuild.disabled=!confirm.hidden||!canRebuild();
    personal.querySelector('[data-help]').textContent=stored.message;
    personal.querySelector('[data-guidance]').textContent=input.value.trim()?'请先应用或清空输入。':
     scopeId?'切回全部实例，核对调整后再重建。':
     changed?'请核对全部实例的调整。重建只会替换本人的草稿。':'请重新调整，再在全部实例下重建个人草稿。';
   }
   alert.textContent=error||(!stored.repairable&&stored.invalid||(stored.outdated&&!changed&&!proposal)?stored.message:'');
   alert.hidden=!alert.textContent;
   save.disabled=blocked||!!outside||!changed||matches||!!stored.report&&!loaded||!confirm.hidden;
   showAll.disabled=!!pending||!!input.value.trim();
   const area=groups.find(group=>group.id===scopeId);
   hint.textContent=unsent?'切换、撤销或重扫前，请先应用或清空输入。':
    area?'撤销和恢复只影响'+area.name+'。要操作整个草稿，请切换到全部实例。':
    '可改名、改业务类型或取消候选关联。撤销和恢复作用于全部实例。';
   // A submitted clarification may be dismissed by switching the filter.
   // New text must be applied or cleared before a control can discard it.
   undo.disabled=reset.disabled=!!pending||unsent||!timeline.visible.length;
   picks.forEach(b=>b.disabled=!!pending||unsent);
   updateDirectory();
   load.disabled=blocked||!stored.report||changed;
  }
  function render(){
   const visible=draft.systems.filter(item=>!scopeId||item.instance_id===scopeId);
   const selected=groups.filter(group=>!scopeId||group.id===scopeId);
   const pairs=draft.candidates.filter(link=>!scopeId||link.from_instance===scopeId);
   const endpoint=(link,side)=>visible.find(item=>item.instance_id===link[side+'_instance']&&
    item.domain===link[side+'_domain']&&item.id===link[side]);
   simulation.querySelector('.wb-instance-groups').innerHTML=selected.map(group=>
    section({...group,apps:visible.filter(item=>item.instance_id===group.id)})).join('')||'<p>授权目录中暂无可展示的业务系统。</p>';
   simulation.querySelector('[data-model-pairs]').innerHTML=pairs.length
    ?`<ul class="wb-model-relations">${pairs.map(link=>relation({link,left:endpoint(link,'from'),right:endpoint(link,'to')})).join('')}</ul>`
    :'<p>当前草稿范围内暂无候选关系。</p>';
   if(picks.length){
    picks.forEach((pick,i)=>pick.setAttribute('aria-pressed',String((groups[i-1]?.id||'')===scopeId)));
    simulation.querySelector('.wb-instance-filters [role=status]').textContent=
     `显示 ${visible.length} / ${data.systems.length} 套系统 · ${pairs.length} 条候选`;
   }
   if(!editor)return;
   showLive();
   const visibleChanges=renderReview();
   editor.querySelector('[data-adjustments]').textContent=
    `${scopeId?selected[0].name:'全部实例'} · ${pairs.length} 条候选 · ${visibleChanges} 项调整`;
   // Undoing a load or resetting returns to the scan, before this revision was loaded.
   if(!history.length)loaded=false;
   input.disabled=!!pending;
   send.disabled=!!pending||!input.value.trim();
   showPersonal();
  }
  render();
  if(!editor)return;
  async function persist(action){
   const rebuilding=action==='rebuild';
   if(rebuilding&&(confirm.hidden||!canRebuild()))return;
   if(!rebuilding&&stored.invalid)return;
   const saving=action==='save'||rebuilding;
   const inspecting=action==='inspect'||action==='adopt';
   const expected=action==='adopt'?proposal:null;
   if(inspecting&&(!stored.outdated||!data.complete||scopeId||hasDraftChanges(data,draft)))return;
   if(action==='adopt'&&!expected?.report)return;
   if(pending||lifetime.signal.aborted||input.value.trim()||(saving&&outside))return;
   const active=AbortSignal.any([signal,lifetime.signal]);
   const current=()=>!active.aborted&&editor.isConnected&&scope.value===platform;
   writing=saving;
   pending=inspecting?'正在核对旧版调整…':rebuilding?'正在重建并核对…':saving?'正在保存并核对…':'正在核对个人草稿…';
   clear();
   render();
   try{
    if(inspecting){
     const checked=await reviewDraft(api,data,stored.revision,active,expected||undefined);
     await checkReader(active);
     if(!current())return;
     if(expected){
      if(!checked.report)throw Error('旧版调整已变化，请重新核对。');
      draft=checked.report;
      history.push({report:draft});
     }else proposal=checked;
     return;
    }
    const result=saving?await saveDraft(api,data,draft,stored.revision,active):
     await restoreDraft(api,data,stored.revision,active);
    await checkReader(active);
    if(!current())return;
    if(!saving){
     scopeId='';
     draft=result.report;
     history.push({report:draft});
    }
    stored=result;
    loaded=true;
   }catch(e){
    if(!current())return;
    if(e.status===401||e.status===403){
     simulation.innerHTML='<p role="alert">授权已变化，请重新扫描目录。</p>';
     return;
    }
    const reason=e instanceof TypeError?'网络连接失败，请重试。':e.message||'请重新扫描。';
    unverifiedSave=saving;
    error=(inspecting?'旧版调整未采用。':saving?'保存结果未核对。':'草稿未载入。')+reason;
   }finally{
    if(saving&&!active.aborted){writing=false;updateDirectory()}
    if(current()){
     pending='';
     render();
     if(rebuilding){
      const outcome=personal.querySelector(error?'[role=alert]':'[data-state]');
      outcome.tabIndex=-1;
      outcome.focus({preventScroll:true});
      outcome.scrollIntoView({block:'center',behavior:'instant'});
     }else if(proposal)proposalBox.focus();
     else if(expected&&!error)review.focus({preventScroll:true});
     else input.focus({preventScroll:true});
     if(!error&&(action==='adopt'||action==='load'))revealLive();
    }
   }
  }
  inspect.onclick=()=>persist('inspect');
  adopt.onclick=()=>persist('adopt');
  function askOverwrite(){
   if(stored.repairable){
    if(!canRebuild())return;
    confirm.querySelector('p').textContent='将用全部实例的当前调整替换个人草稿 v'+stored.revision+'。旧版无法恢复，不绑定系统。';
    confirm.querySelector('[data-cancel]').textContent='取消';
    confirm.querySelector('[data-confirm]').textContent='确认重建草稿';
   }
   confirm.hidden=false;
   showPersonal();
   confirm.querySelector('[data-cancel]').focus();
  }
  rebuild.onclick=askOverwrite;
  save.onclick=()=>stored.outdated?askOverwrite():persist('save');
  confirm.querySelector('[data-cancel]').onclick=()=>{
   confirm.hidden=true;
   showPersonal();
   (stored.repairable?rebuild:save).focus();
  };
  confirm.querySelector('[data-confirm]').onclick=()=>persist(stored.repairable?'rebuild':'save');
  load.onclick=()=>persist('load');
  showAll.onclick=()=>{
   if(pending||input.value.trim())return;
   picks[0].click();
   review.focus();
  };
  function clear({filterOnly=false}={}){
   proposal=null;
   if(!filterOnly||!unverifiedSave){
    error='';
    unverifiedSave=false;
   }
   unsent=false;
   confirm.hidden=true;
   input.value='';
   send.disabled=true;
   feedback.replaceChildren();
  }
  picks.forEach((pick,i)=>pick.onclick=()=>{
   scopeId=groups[i-1]?.id||'';
   clear({filterOnly:true});
   render();
  });
  function apply(choice){
   const message=input.value.trim();
   if(!message)return;
   const result=adjustDraft(draft,scopeId,message,choice,data);
   unsent=false;
   if(!result.ok)showPersonal();
   if(result.ok){
    draft=result.report;
    history.push({report:draft});
    clear();
    render();
   }
   feedback.innerHTML=`<span>${esc(message)}</span><strong>${esc(result.message)}</strong>`;
   if(result.choices.length){
    const group=document.createElement('div');
    group.setAttribute('role','group');
    group.setAttribute('aria-label','选择要调整的对象');
    for(const option of result.choices){
     const pick=document.createElement('button');
     pick.type='button';
     pick.textContent=option.label;
     pick.onclick=()=>apply(option.key);
     group.append(pick);
    }
    feedback.append(group);
    group.firstElementChild.focus();
   }else input.focus();
   if(result.ok)revealLive();
  }
  editor.onsubmit=e=>{e.preventDefault();apply()};
  input.oninput=()=>{
   proposal=null;
   unsent=!!input.value.trim();
   confirm.hidden=true;
   send.disabled=!input.value.trim();
   showPersonal();
   feedback.replaceChildren();
  };
  function rewind(resetAll){
   if(pending||unsent||!timeline.visible.length)return;
   history=timeline.restore(resetAll);
   draft=history.at(-1)?.report??data;
   clear();
   render();
   feedback.textContent=resetAll?'已恢复当前范围的扫描结果。':'已撤销上一步，系统与候选关联已同步。';
   input.focus();
   revealLive();
  }
  undo.onclick=()=>rewind(false);
  reset.onclick=()=>rewind(true);
 }
 function renderLocal(data){
  const validRows=(rows,n)=>Array.isArray(rows)&&rows.every(r=>count(r.count)&&r.count<=n&&r.key&&r.label);
  if(!data||data.tenant!==user.tenant||!count(data.unassigned)||!Array.isArray(data.systems)||
    new Set(data.systems.map(s=>s.id)).size!==data.systems.length||
    catalog.targets.some(t=>t.kind!=='result'&&!data.systems.some(s=>s.id===t.id))||
    !data.systems.every(s=>catalog.targets.some(t=>t.id===s.id&&t.mode===s.mode&&t.kind===s.kind)&&
     count(s.samples)&&count(s.evidence)&&s.evidence<=s.samples&&validRows(s.fields,s.samples)&&validRows(s.steps,s.samples)&&Array.isArray(s.gaps)))
    throw Error('模型草稿与当前业务系统不一致，请刷新后核对。');
  const systems=data.systems;
  const lead=data.unassigned?`<p class="wb-model-gap">${data.unassigned} 条样本未归属，未计入各系统的草稿。</p>`:'';
  if(!systems.length){
   source.innerHTML=lead+'<p>当前没有可核对的授权系统。</p>';
   return;
  }
  source.innerHTML=`${lead}<div class="wb-model-grid bound-systems" tabindex="0" role="group" aria-label="选择业务系统">${systems.map(s=>
   `<button type="button" class="wb-model-tab"><span>${esc(s.name)}<small>${esc(s.id)}</small></span><b>${s.samples} 条</b></button>`).join('')}</div>
   <div class="wb-model-result" role="region" aria-label="只读模型草稿"></div>`;
  const buttons=source.querySelectorAll('.wb-model-tab');
  function pick(item){
   selected=item.id;
   buttons.forEach((b,i)=>b.setAttribute('aria-pressed',String(systems[i].id===selected)));
   const rows=(name,values)=>`<div><h4>${name}</h4><ul>${values.map(v=>
    `<li class="wb-source"><span>${esc(v.label)}</span><b>${v.count} / ${item.samples}</b></li>`).join('')}</ul>
    ${values.length?'':'<p>暂无可核对的记录</p>'}</div>`;
   source.querySelector('[role=region]').innerHTML=`<div class="wb-model-actions"><h3>${esc(item.name)} <span class="badge">只读模型草稿</span></h3>${debugEntry(user,item)}</div>
    ${item.samples?`<p>回复时点可核对的回执 <strong>${item.evidence} / ${item.samples}</strong></p>
      <div class="wb-model-grid">${rows('候选字段',item.fields)}${rows('候选步骤',item.steps)}</div>
      <p>各项按本系统样本数统计。候选步骤不代表实际顺序或办理结果。</p>`:''}${gap(item.gaps)}`;
  }
  buttons.forEach((b,i)=>b.onclick=()=>pick(systems[i]));
  pick(systems.find(s=>s.id===selected)||systems.find(s=>s.samples)||systems[0]);
 }
 function bind(button,box,simulate){
  if(!button)return;
  let active;
  function reset(){
   if(simulate)cancelDraft?.();
   active?.abort();
   active=null;
   box.replaceChildren();
   box.removeAttribute('aria-busy');
   button.disabled=false;
  }
  async function run(event){
   if(active||signal.aborted||button.disabled)return;
   const restoreFocus=simulate&&event?.detail===0&&document.activeElement===button;
   if(simulate)cancelDraft?.();
   const request=new AbortController();
   active=request;
   const timer=setTimeout(()=>request.abort(),15000);
   const platform=scope.value;
   button.disabled=true;
   box.setAttribute('aria-busy','true');
   box.textContent=simulate?'正在读取模拟目录…':'正在核对本租户的授权样本…';
   if(!simulate){list.hidden=true;button.textContent='重新生成'}
   try{
    const options={signal:AbortSignal.any([signal,request.signal])};
    if(simulate)Object.assign(options,{method:'POST',body:{tenant:user.tenant,platform}});
    const data=await api('/api/capabilities/discovery'+(simulate?'/preview':''),options);
    if(signal.aborted||active!==request)return;
    if(request.signal.aborted)throw Error();
    await checkReader(options.signal);
    if(signal.aborted||active!==request||!box.isConnected)return;
    if(simulate)renderCatalog(data,platform);else renderLocal(data);
   }catch(error){
    if(signal.aborted||active!==request||!box.isConnected)return;
    const message=request.signal.aborted?'读取超时，请重试。':
      error instanceof TypeError?'暂时无法核对返回的数据。':error.message;
    box.innerHTML=`<div class="wb-model-actions" role="alert"><span>${esc(message)}</span><button>重试</button></div>`;
    box.querySelector('button').onclick=run;
   }finally{
    clearTimeout(timer);
    if(active===request){
     active=null;
     box.removeAttribute('aria-busy');
     button.disabled=false;
     if(restoreFocus&&button.isConnected&&document.activeElement===document.body)button.focus({preventScroll:true});
    }
   }
  }
  button.onclick=run;
  if(simulate)scope.onchange=reset;
 }
 bind(panel.querySelector('[data-simulate]'),simulation,true);
 bind(panel.querySelector('[data-generate]'),source,false);
 mountSiteScan(ctx,panel.querySelector('[data-site-scan]'),checkReader);
}
async function modeling(ctx){
 const {root,user,api,esc,icon,signal}=ctx;
 const deadline=new AbortController();
 const timer=setTimeout(()=>deadline.abort(),15000);
 let dashboard,catalog;
 try{
  const read=path=>api(path,{signal:AbortSignal.any([signal,deadline.signal])});
  [dashboard,catalog]=await Promise.all([read('/api/dashboard'),read('/api/capabilities/catalog')]);
 }catch(error){
  if(deadline.signal.aborted)throw Error('核对业务建模数据超时，请重试。');
  throw error;
 }finally{
  clearTimeout(timer);
  deadline.abort();
 }
 if(signal.aborted)return;
 const tenant=dashboard.portfolio.find(t=>t.id===user.tenant);
 if(!tenant||tenant.mode!==user.mode)throw Error('工作区已变化，请重新核对。');
 const sources=catalog.result_access.sources;
 const scope=t=>t.kind==='result'
   ?(sources.some(x=>x.id===t.id&&x.active)?'结果只读':'结果未授权')
   :full&&t.mode==='full'?'全轨迹':'仅输入输出';
 const full=user.mode==='full';
 const sampleLinks=dashboard.samples.map(item=>
   `<li><a href="#ontology/${encodeURIComponent(item.id)}"><span><b>${esc(item.title)}</b>
     <small>${esc(item.id)} · ${esc(item.turns)} 轮</small></span>${icon('arrow')}</a></li>`).join('');
 root.innerHTML=`<div class="wb-business">
  ${head('业务建模',esc(tenant.name)+' · '+esc(tenant.industry)+' · '+(full?'全轨迹接入':'仅输入输出'),'<a class="btn" href="#dashboard">返回大盘</a>')}
  <section class="panel wb-enterprise" aria-label="企业与业务系统">
   <div class="wb-model-actions">
    <h2>${icon('workspace')}企业租户 · ${esc(tenant.name)}</h2>
    <a class="btn" href="#workspace">查看系统配置</a>
   </div>
   ${enabledForModel(user)?'<div role="region" aria-label="原站只读扫描" data-site-scan></div>'+discoveryToolbar():''}
   <div class="wb-model-actions">
    <h2>${icon('connections')}目标系统</h2><b>${catalog.targets.length} 套业务系统</b>
    ${enabledForModel(user)&&catalog.targets.length?'<button data-generate>生成模型草稿</button>':''}
   </div>
   <p>${enabledForModel(user)?'按已绑定系统核对本租户授权样本，草稿不保存或发布。':'当前仅可核对系统与接入范围。'} 由管理员在「租户与成员」绑定系统。</p>
   <div data-local aria-live="polite"></div>
   ${catalog.targets.length?`<div data-bound class="bound-systems" tabindex="0" role="region" aria-label="已绑定业务系统"><ul class="wb-model-grid">${catalog.targets.map(t=>
     `<li class="wb-source"><span><b>${esc(t.name)}</b><small>${esc(t.id)}</small>
      ${debugEntry(user,t)}</span><span class="badge">${scope(t)}</span></li>`).join('')}</ul></div>`
     :'<p>当前工作区还没有目标系统，请先核对接入范围。</p>'}
   <footer><a class="btn" href="#connections">接入数据</a><a class="btn" href="#connections/tools">核对工具</a></footer>
  </section>
  <section class="panel wb-proof">
   <h2>${icon('ontology')}业务证据</h2>
   <p>可见样本 ${tenant.samples} 条，${tenant.known} 条有时点证据。${full?'核对回复时已知的状态，避免把后续结果当作当时的依据。':'会话只能证明说了什么，办理结果需另行核对回执。'}</p>
   ${sampleLinks?`<h3>优先复核的样本</h3><ul>${sampleLinks}</ul>`:'<p>暂无可见样本。接入数据后可在这里逐笔核对。</p>'}
   <footer><a class="btn" href="#ontology">本体与图谱</a><a class="btn" href="#samples">全部样本</a></footer>
  </section>
  <section class="panel wb-criteria">
   <h2>${icon('rubrics')}验收标准</h2>
   <p>已有 <strong>${tenant.gold}</strong> 条样本带冻结金标，记录了 <strong>${tenant.evaluations}</strong> 次评测。按字段核对规则和版本，缺证项单列。</p>
   <footer><a class="btn" href="#rubrics">金标规则</a>${full?'<a class="btn" href="#optimization/flows">流程编辑器</a>':''}<a class="btn" href="#insights">评测与分析</a></footer>
  </section>
 </div>`;
 if(enabledForModel(user))discoveryControls(ctx,catalog);
}
function analytics(ctx,portfolio){
 const {user,esc,root}=ctx;
 const box=root.querySelector('.wb-analytics');
 const metrics={
  samples:['样本量','条'],known:['时点证据覆盖率','%'],gold:['金标覆盖率','%'],
  pending:['专家待收','份'],evaluations:['评测次数','次'],open:['待跟进问题','个'],runs:['调优任务','项'],
  model_disputes:['模型用量争议','笔'],model_estimated:['模型估算记录','笔']
 };
 box.innerHTML=`<header><h2 id="wb-analysis">指标分析</h2><output></output></header>
  <div class="filters">
   ${options('scope','统计范围',{portfolio:'全部授权租户',current:'当前租户'})}
   ${options('metric','分析指标',Object.fromEntries(Object.entries(metrics).map(([key,[title]])=>[key,title])))}
   ${options('axis','分组维度',{tenant:'按租户',industry:'按行业',mode:'按接入范围'})}
  </div>
  <ul></ul><small></small>`;
 const selection=name=>box.querySelector('[name="'+name+'"]').value;
 function render(){
  const rows=selection('scope')==='current'?portfolio.filter(t=>t.id===user.tenant):portfolio;
  const field=selection('metric');
  const [title,unit]=metrics[field];
  const ratio=unit==='%';
  function measure(items){
   const n=total(items,field);
   if(n===null)return {value:null,text:'未提供'};
   if(!ratio)return {value:n,text:n+' '+unit};
   const count=total(items,'samples');
   if(count===null||items.some(row=>row[field]>row.samples))return {value:null,text:'未提供'};
   const value=fraction(n,count);
   return {value,text:value===null?'无样本':value.toLocaleString('zh-CN',{style:'percent',maximumFractionDigits:1})+' · '+n+' / '+count};
  }
  const groups=groupPortfolio(rows,selection('axis')).map(group=>({label:group.label,...measure(group.rows)}));
  const scale=ratio?1:groups.reduce((max,g)=>Math.max(max,g.value??0),1);
  box.querySelector('output').textContent=title+' · '+measure(rows).text;
  box.querySelector('ul').innerHTML=groups.map(({label,value,text})=>
   `<li><span>${esc(label)}</span><i aria-hidden="true" style="--share:${100*(value??0)/scale}%"${value===null?' data-missing':''}></i><b>${text}</b></li>`).join('');
  const route=usagePath(user.tenant,field);
  box.querySelector('.usage-back')?.remove();
  if(route){
   const link=document.createElement('a');
   link.className='usage-back';
   link.href='#'+route;
   link.textContent='查看当前租户'+(field==='model_disputes'?'用量争议':'估算记录');
   box.append(link);
  }
  const note=field==='model_estimated'?'上限或字节估算的已结算笔数，非实际费用。':
    field==='model_disputes'?'有回执且尚未核对的用量争议。':ratio?'合并分子与样本数后计算覆盖率，零样本无比率。':
    (field==='pending'?'按租户全部待收判断统计。':'')+'条形长度相对本次最大值。';
  box.querySelector('small').textContent=rows.length?'共 '+rows.length+' 个租户 · '+note+
   (groups.some(g=>g.text==='未提供')?' 部分数据未提供，合计暂不可用。':''):'暂无授权租户。';
 }
 box.onchange=render;
 render();
}
async function overview(ctx){
 const {root,user,api,esc,icon,switchTenant,view,roles}=ctx, d=await api('/api/dashboard'),t=d.portfolio.find(x=>x.id===user.tenant);
 const work=d.review_work||{pending:0,submitted:0,shortfall:0,conflicts:0};
 const queue=work.focus?'reviews/progress/'+encodeURIComponent(work.focus):'reviews';
 const nextReview=work.pending?'回收专家判断':work.shortfall?'核对指派缺口':work.conflicts?'查看争议':work.missing_evidence?'核对缺证样本':work.awaiting_owner?'查看复核进度':'选择独立评测样本';
 const nextHint=work.pending?work.pending+' 份独立判断待回收':work.shortfall?'仍缺 '+work.shortfall+' 份独立指派':work.conflicts?work.conflicts+' 条争议待处理':work.missing_evidence?work.missing_evidence+' 条样本需补充材料':work.awaiting_owner?work.awaiting_owner+' 题复核受阻':'根据场景和优先分发起问卷';
 const link=(i,desc,path,label)=>{const [route,title,description,k]=paths[i],hash=path||route,name=label||title;return `<a class="wb-link ${t[k]?'done':''}" href="#${hash}"><span class="num">${String(i+1).padStart(2,'0')}</span><div><b>${name}</b><small>${desc||description}</small></div><span>${icon('arrow')}</span></a>`};
 if(view==='guide'){
 root.innerHTML=head('流程指引','从当前业务目标出发，选择需要处理的环节。每一步都保留在当前租户。')+
 `<div class="stack"><div class="wb-band">${icon('guide')}<div><b>${user.mode==='io'?'只读路径 · 先核对可观察结果':'完整路径 · 从接入到效果回收'}</b><p>${user.mode==='io'?'当前只能评测对话表现。内部状态保持未知，先登记缺证，等待外部系统补齐。':'可并行处理异常和补证。独立评测、批准与版本核验通过后才可以分流。'}</p></div></div><div class="grid2">${[[0,1,2,3],[4,5,6,7]].map((g,n)=>`<section class="panel"><h2>${n?'验证与交付':'接入与准备'}</h2>${g.filter(i=>user.mode==='full'||i!==7).map(i=>link(i)).join('')}</section>`).join('')}</div>
 <section class="panel"><h2>当前工作区已产生的记录</h2><p class="muted">这里只显示实际数量。是否通过仍取决于每个环节的证据和独立验收。</p><div class="wb-flow" style="margin-top:14px">${['样本 '+t.samples,'专家问卷 '+t.campaigns,'已交指派 '+t.submitted,'金标样本 '+t.gold,'评测 '+t.evaluations,'调优运行 '+t.runs,'实验中 '+t.active].map(esc).map(x=>'<span>'+x+'</span>').join('<i>→</i>')}</div></section></div>`;return}
 const kpi=(n,v,small,k,h)=>`<a class="panel wb-kpi" href="#${h}"><div class="spread">${n}${icon(k)}</div><strong>${v}</strong><small>${small}</small></a>`;
 const points=Array.from({length:7},(_,i)=>{const day=new Date(Date.now()-(6-i)*86400000).toISOString().slice(0,10);return [day.slice(5),d.trend.find(x=>x.day===day)?.total||0]});
 const high=Math.max(1,...points.map(x=>x[1]));
 root.innerHTML=head('FDE 大盘','当前工作区 · '+esc(user.tenant_name)+'　/　已授权 '+d.portfolio.length+' 个租户',`<div class="row"><a class="btn" href="#modeling">${icon('modeling')} 业务建模</a><a class="btn" href="#guide">${icon('guide')} 流程指引</a>${btn('reviews/select/new','发起问卷评测　＋')}</div>`)+
 `<div class="stack"><div class="wb-kpis">${kpi('业务样本',t.samples,'按默认 80 分门槛，'+t.ready+' 条入选','samples','samples')}${kpi('时点证据覆盖',percent(t.known,t.samples),t.known+' / '+t.samples+' 条有可用回执','ontology','ontology')}${kpi('待收专家判断',work.pending,'我发起的问卷 · 已交 '+work.submitted+' 份'+(work.shortfall?' · 缺 '+work.shortfall+' 份':'')+' · 争议 '+work.conflicts+' 条','reviews',queue)}${kpi('跟进中的问题',t.open,'实验中 '+t.active+' 项 · 待批 '+t.waiting+' 项','cases','cases')}</div>
 ${work.awaiting_owner>0&&work.owner_focus?`<aside class="rev-owner-note" aria-label="复核受阻">
   <div><b>${esc(work.awaiting_owner)} 题复核受阻</b><span>我发起的问卷中，部分题目已收齐初标，原金标负责人当前无法复核。</span></div>
   <a class="rev-owner-link" href="#reviews/progress/${encodeURIComponent(work.owner_focus)}">查看受阻问卷</a>
 </aside>`:''}
 ${t.model_disputes>0?`<section class="usage-notice" aria-label="模型用量待核对">
   <div><strong>当前租户有 ${esc(t.model_disputes)} 笔用量争议</strong>
   <p>相关方案已暂停新增申请。请管理员核对模型回执，确认用量不会重新调用模型。</p></div>
   <a href="#${usagePath(t.id,'model_disputes')}">查看争议台账</a></section>`:''}
 <section class="panel wb-analytics" aria-labelledby="wb-analysis"></section>
 <div class="wb-main"><div class="stack"><section class="panel"><div class="spread"><h2>租户概览</h2><a href="#workspace">查看目标系统　→</a></div>
 ${table(['租户 / 接入范围','样本','租户待收','待跟进','当前工作区'],d.portfolio.map(x=>`<tr><td>${esc(x.name)}<small>${esc(x.industry)} · ${x.mode==='full'?'全轨迹':'仅输入输出'}</small></td><td>${x.samples}</td><td>${x.pending}</td><td>${x.open}</td><td>${x.id===t.id?'<span class="badge good">当前租户</span>':'<button class="ghost" data-tenant="'+esc(x.id)+'">进入工作区 →</button>'}</td></tr>`).join(''))}</section>
 <section class="panel"><div class="spread"><h2>优先复核的样本</h2><a href="#samples">全部数据　→</a></div>
 ${d.samples.length?table(['命中场景','轮次','优先分','不确定性',''],d.samples.map(x=>`<tr><td><a href="#samples/${encodeURIComponent(x.id)}">${esc(x.title)}</a><small>${esc(x.id)} · ${esc(x.tags.slice(0,2).join('、'))}</small></td><td>${x.turns}</td><td><b>${esc(x.score??'—')}</b></td><td>${formatUncertainty(x.uncertainty)}</td><td><a class="badge ${!x.meta.complete?'warn':x.score>=80?'':'gray'}" href="#${!x.meta.complete?'samples':'reviews'}/${encodeURIComponent(x.id)}">${!x.meta.complete?'待补证':x.score>=80?'查看选样':'候选池'}</a></td></tr>`).join('')):'<p class="empty">还没有样本。<a href="#connections">接入业务数据</a></p>'}</section>
 <section class="panel"><div class="spread"><h2>最近七天的工作量</h2><small>已记录的操作次数 · UTC</small></div><div class="wb-chart">${points.map(([day,n])=>`<div><b>${n}</b><i style="height:${n/high*78}px"></i><small>${day}</small></div>`).join('')}</div></section></div>
 <div class="stack"><section class="panel"><div class="spread"><h2>接下来做什么</h2><a href="#guide">完整流程</a></div>
 ${!t.samples?link(0):link(4,nextHint,work.focus?queue:'reviews/select/new',nextReview)}
 ${t.known<t.samples?link(3,'检查 '+(t.samples-t.known)+' 条缺少业务证据的样本。'):link(5)}
 ${user.mode==='full'?link(t.active||t.waiting?7:6):link(5,'只评可见回复，单列无法核验的结果。')}</section>
 <section class="panel stack"><div class="spread"><h2>最近操作</h2><a href="#audit">审计记录</a></div><div>${d.events.slice(0,6).map(r=>`<div class="wb-event"><b>${esc(message(r.action))}</b><small>${esc(roles[r.role]||r.role)}　·　${fmt(r.created_at)}</small></div>`).join('')||'<small>暂无操作记录</small>'}</div></section></div></div></div>`;
 analytics(ctx,d.portfolio);
 root.querySelectorAll('[data-tenant]').forEach(b=>b.onclick=()=>switchTenant(b.dataset.tenant));
}
async function workspace(ctx,latest){
 const {root,api,user,esc,dialog,refresh,toast,switchTenant}=ctx;
 const d=latest??await api('/api/workspace'),admin=user.role==='admin';
 const kinds={service:'客服系统',business:'业务系统',result:'结果系统'};
 const roles=d.roles;
 const scopeButton=x=>['fde','fde_summary'].includes(x.role)?'<button class="ghost" data-fde-scope="'+esc(x.id)+'">'+(x.role==='fde'?'设为仅汇总':'授予完整 FDE')+'</button>':'';
 root.innerHTML=head(admin?'租户与成员':'租户与目标系统',esc(user.tenant_name)+' · '+esc(user.industry)+'行业模板　/　'+(user.mode==='io'?'仅端到端数据':'完整接入能力'),admin?'<button id="newWorkspace" class="primary">新建租户 ＋</button>':'')+
 `<div class="stack" id="workspaceRows"><section class="panel"><div class="spread"><h2>目标系统</h2><a href="#connections">进入数据接入　→</a></div>${table(['名称','类型','可接入范围','标识'],d.targets.map(x=>`<tr><td data-label="名称">${esc(x.name)}</td><td data-label="类型">${esc(x.kind==='service'&&x.id!=='service'?'通用应用':kinds[x.kind]||x.kind)}</td><td data-label="可接入范围">${x.mode==='full'?'全轨迹':'仅输入输出'}</td><td data-label="标识">${esc(x.id)}</td></tr>`).join(''))}</section>
 ${admin?`<section class="panel"><div class="spread"><h2>成员与角色</h2><button id="newMember">添加成员</button></div>${table(['成员','账号','当前角色','操作'],d.members.map(x=>`<tr><td data-label="成员">${esc(x.name)}</td><td data-label="账号">${esc(x.username)}</td><td data-label="当前角色">${esc(roles[x.role])}</td><td data-label="操作"><div class="member-actions">${x.id===user.id?'<span class="badge">本人</span>':scopeButton(x)+'<button class="ghost" data-remove="'+esc(x.id)+'">移除</button>'}</div></td></tr>`).join(''))}</section>`:'<div class="wb-callout">FDE 可在场景内使用获得授权的目标系统。租户创建、成员和职责分配由租户管理员维护。</div>'}</div>`;
 if(!admin)return;
 root.querySelector('#newWorkspace').onclick=()=>dialog('新建租户',input('name','租户名称','required minlength="2" maxlength="60"')+options('industry','行业模板',{'预约':'预约办理','零售':'零售订单','售后':'售后工单','通用':'通用服务'})+options('mode','接入范围',{io:'仅输入输出',full:'全轨迹'})+'<small>仅创建隔离工作区和本地目标配置，不复制原租户的成员、凭据或数据。</small>',async body=>{
 const res=await api('/api/tenants',{method:'POST',body});await switchTenant(res.id)},'创建并进入');
 root.querySelector('#newMember').onclick=()=>{
 const f=dialog('添加成员',options('mode','账号来源',{new:'创建新账号',existing:'授权给已有账号'})+input('username','登录名','required placeholder="英文开头，可含数字和下划线"')+input('name','姓名','maxlength="40"')+options('role','当前租户角色',{expert:roles.expert,...roles}),async data=>{
 const r=await api('/api/members',{method:'POST',body:{...data,mode:undefined,existing:data.mode==='existing'}});
 if(r.initial_password){dialog('账号已创建','<p>请通过安全渠道交付初始密码。此处只显示一次。</p><pre>'+esc(r.initial_password)+'</pre>');document.getElementById('promptBox').addEventListener('close',refresh,{once:true});return false}
 toast('成员已加入');await refresh()},'添加');
 f.elements.mode.onchange=()=>f.elements.name.closest('label').hidden=f.elements.mode.value==='existing';
 };
 function editMember(m,kind,title,description,label){
   let checking=false;
   dialog(title,'<div class="member-confirm">'+description+'</div>',async(_,form)=>{
     if(checking){
       let latest;
       try {latest=await readMembers(api)}
       catch {throw Error('暂时无法核对成员，请重试。')}
       if(!form.closest('dialog[open]')||ctx.signal.aborted)return false;
       await workspace(ctx,latest);
       toast('已重新读取当前租户成员。');
       return;
     }
     try {await changeMember(api,m,kind)}
     catch(error){
       checking=true;
       form.querySelector('[type=submit]').textContent='核对最新成员';
       throw Error(memberNotice(error));
     }
     if(!ctx.signal.aborted)await refresh();
   },label);
 }
 root.querySelectorAll('[data-fde-scope]').forEach(b=>b.onclick=()=>{
 const m=d.members.find(x=>x.id===b.dataset.fdeScope);
 editMember(m,'scope','调整 FDE 权限范围','<p>将 '+esc(m.username)+' 在'+esc(user.tenant_name)+'的访问范围改为'+(m.role==='fde'?'仅汇总。此人只可查看问卷工作量，不能查看样本、发起问卷或使用 AI 委托。':'完整 FDE。此人将可读取业务样本、发起问卷及使用 AI 委托。')+'本租户原会话和委托将立即失效，其他租户不受影响。</p>','确认调整');
 });
 root.querySelectorAll('[data-remove]').forEach(b=>b.onclick=()=>{
 const m=d.members.find(x=>x.id===b.dataset.remove);
 editMember(m,'remove','移除当前租户成员','<p>将撤销 '+esc(m.name)+'（'+esc(m.username)+'）在'+esc(user.tenant_name)+'的'+esc(roles[m.role])+'授权、会话和委托。已提交的历史判断会保留。</p>','确认移除');
 });
}
async function audit(ctx){
 const {root,api,esc,roles,signal}=ctx;
 root.innerHTML=`<header class="page-head audit-head"><div><h1>操作审计</h1><p>${esc(ctx.user.tenant_name)} · 最新写入在前。翻页保留本次结果，再次搜索可查看新增记录。</p></div><span>仅展示操作元数据</span></header>
   <section class="panel stack audit-panel"><form class="row" role="search"><input name="q" type="search" aria-label="检索审计记录" placeholder="动作、角色、操作人或资源编号" style="flex:1;min-width:0" maxlength="100"><button class="primary">搜索</button><button type="reset" hidden>清除</button></form><div id="auditRows" class="stack" aria-live="polite"></div></section>`;
 const form=root.querySelector('form'), box=root.querySelector('#auditRows');
 let request, resume;
 async function list(q='',cursors=[],through){
  resume=()=>list(q,cursors,through);
  request?.abort();
  request=new AbortController();
  const current=AbortSignal.any([signal,request.signal]);
  box.replaceChildren();
  if(document.hidden)return;
  const params=new URLSearchParams({q,with_cursor:'true'});
  if(through!==undefined)params.set('through',through);
  if(cursors.length)params.set('before',cursors.at(-1));
  form.querySelector('[type=reset]').hidden=!q;
  box.textContent='正在读取审计记录…';
  try{
   const page=await readAuditPage(api,ctx.user,'/api/audit?'+params,current);
   if(current.aborted)return;
   const data=page.items;
   const content=data.length?table(['时间','操作','角色','操作人','对象'],data.map(x=>
    `<tr><td data-label="时间">${fmt(x.created_at)}</td><td data-label="操作">${esc(message(x.action))}<small>${esc(x.action)}</small></td><td data-label="角色">${esc(roles[x.role]||x.role)}</td><td data-label="操作人">${esc(x.actor)}</td><td data-label="对象">${x.case_id?`<a href="#cases/${encodeURIComponent(x.case_id)}" title="查看当前问题单">${esc(x.resource)}</a>`:esc(x.resource)}</td></tr>`).join('')):
    `<p>${q?'没有匹配的审计记录':'暂无操作记录'}</p>`;
   box.innerHTML=content+`<div class="spread"><small>第 ${cursors.length+1} 页 · 本页 ${data.length} 条记录</small><div class="row"><button id="prev" ${cursors.length?'':'disabled'}>上一页</button><button id="next" ${page.next_before?'':'disabled'}>下一页</button></div></div>`;
   box.querySelector('#next').onclick=()=>list(q,[...cursors,page.next_before],page.through);
   box.querySelector('#prev').onclick=()=>list(q,cursors.slice(0,-1),page.through);
   window.scrollTo(0,0);
  }catch(err){
   if(current.aborted)return;
   box.innerHTML=`<div class="row" role="alert"><span>${esc(err.message||'读取失败')}</span><button>重试</button></div>`;
   box.querySelector('button').onclick=()=>list(q,cursors,through);
  }
 }
 form.onsubmit=e=>{e.preventDefault();list(form.elements.q.value.trim())};
 form.onreset=()=>list();
 document.addEventListener('visibilitychange',()=>resume(),{signal});
 window.addEventListener('focus',()=>{if(!document.hidden)resume()},{signal});
 await list();
}
export async function render(ctx){
 if(ctx.view==='modeling')return modeling(ctx);
 if(['dashboard','guide'].includes(ctx.view))return overview(ctx);
 if(ctx.view==='workspace')return workspace(ctx);
 if(ctx.view==='audit')return audit(ctx);
 const {root,user,api,signout,toast,esc}=ctx;
 root.innerHTML=head('账户设置',esc(user.name)+' · '+esc(user.username))+'<form class="panel stack" style="max-width:550px"><h2>修改登录密码</h2>'+input('current','当前密码','required type="password" autocomplete="current-password"')+input('new','新密码 · 至少 12 位','required type="password" minlength="12" autocomplete="new-password"')+'<p class="muted">更新后，其他会话和现有 AI 委托都将失效。</p><div class="row"><button class="primary">保存密码</button><button type="button" id="out">退出登录</button></div></form>';
 root.querySelector('form').onsubmit=async e=>{
  e.preventDefault();
  const form=e.currentTarget,button=form.querySelector('.primary');
  if(button.disabled)return;
  button.disabled=true;
  try{
   await api('/api/password',{method:'POST',body:Object.fromEntries(new FormData(form))});
   form.reset();announceChange();toast('密码已更新');location.reload()
  }catch(error){
   if(needsRecheck(error)){form.reset();announceChange();await ctx.recheck('password')}
   else if(error.name!=='AbortError')toast(error.message,'error')
  }finally{button.disabled=false}
 };
 root.querySelector('#out').onclick=signout;
}
