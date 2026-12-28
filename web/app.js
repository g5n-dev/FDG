import {announceChange,needsRecheck,readWorkspace,recoveryNotice,watchWorkspace} from './session-sync.js';
// Honor the same saved preferences when the Next export is unavailable.
try {
  const root = document.documentElement;
  const theme = localStorage.getItem('fdg:theme');
  const useDark = theme === 'dark' ||
    (theme === 'system' && window.matchMedia?.('(prefers-color-scheme: dark)').matches);
  root.dataset.theme = useDark ? 'dark' : 'light';
  root.style.colorScheme = root.dataset.theme;
  root.lang = localStorage.getItem('fdg:lang') === 'en' ? 'en' : 'zh-CN';
} catch {
  // When site storage is disabled, keep the document defaults.
}
const app=document.getElementById('app'), box=document.getElementById('promptBox');
box.addEventListener('close',()=>{if(!box.open)box.replaceChildren()});
let session=null, revision=0, controller=new AbortController(), checking=false;
async function recheck(reason){
 if(location.hash.split('/')[0]==='#service'){
  if(reason==='initial')await route();
  return
 }
 const rev=++revision;
 checking=true;controller.abort();controller=new AbortController();
 if(box.open)box.close();
 if(reason!=='initial')history.replaceState(null,'',location.pathname+location.search);
 session=null;
 app.innerHTML='<p role="status" class="loading">正在核对登录状态…</p>';
 try{
  const value=await readWorkspace(controller.signal);
  if(rev!==revision)return;
  session=value;checking=false;
  if(reason!=='initial')toast(recoveryNotice(reason,value));
  await route()
 }catch(error){
  if(rev!==revision)return;
  app.innerHTML='<main class="panel wb-center stack" role="alert"><h1>暂时无法核对登录状态</h1><p>请确认网络已恢复，再核对当前工作区。不会重复提交。</p><button>重新核对登录状态</button></main>';
  if(reason==='initial')app.querySelector('button').textContent='重新连接';
  app.querySelector('button').onclick=()=>recheck(reason)
 }
}
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const icons={
 summary:'M3 3v18h18 M7 16v-4 M12 16V5 M17 16V8',
 modeling:'M12 3l10 5-10 5L2 8z M2 12l10 5 10-5 M2 16l10 5 10-5',
 dashboard:'M3 3h7v8H3z M14 3h7v5h-7z M3 15h7v6H3z M14 12h7v9h-7z',
 guide:'M4 4h16v16H4z M8 8h8M8 12h5M8 16h3',
 samples:'M3 5c0-4 18-4 18 0s-18 4-18 0v14c0 4 18 4 18 0V5 M3 12c0 4 18 4 18 0',
 delivery:'M5 4h14v17H5z M9 2h6v4H9z M8 11l3 3 5-6 M8 17h8',
 cases:'M4 4h16v16H4z M12 8v5m0 3v.2',reviews:'M8 4H5v17h14V4h-3M8 3h8v4H8zM8 14l3 3 5-6',
 tasks:'M4 12l5 5L20 6', insights:'M4 3v17h17M9 15v-3m5 3V6m5 9V9',
 optimization:'M4 19v-4M4 11V5M12 19v-8m0-4V5M20 19v-1m0-4V5M1 11h6v4H1zM9 7h6v4H9zM17 14h6v4h-6z',
 experiments:'M9 3h6M10 3v7L4 19q-1 2 1 2h14q2 0 1-2l-6-9V3M8 14h8',
 connections:'M7 9l4-4a5 5 0 0 1 7 7l-2 2M17 15l-4 4a5 5 0 0 1-7-7l2-2M8 16l8-8',
 ontology:'M9 5a3 3 0 1 0 6 0a3 3 0 1 0-6 0M2 18a3 3 0 1 0 6 0a3 3 0 1 0-6 0M16 18a3 3 0 1 0 6 0a3 3 0 1 0-6 0M10 8l-4 7M14 8l4 7M8 18h8',
 models:'M12 2l9 5-9 5-9-5zM3 12l9 5 9-5M3 17l9 5 9-5',
 ai:'M10 4l2.5 6L19 12l-6.5 2L10 21l-2.5-7L1 12l6.5-2zM19 2v5M16.5 4.5h5',
 workspace:'M3 21h18M5 21V4h10v17m0-13h4v13M8 8h4m-4 4h4m-4 4h4',
 audit:'M12 2l9 4v6q-1 7-9 10Q4 19 3 12V6zM8 12l3 3 5-6',
 exit:'M10 4H4v16h6M8 12h12M16 8l4 4-4 4',menu:'M3 6h18M3 12h18M3 18h18',arrow:'M4 12h16m-6-6 6 6-6 6',refresh:'M20 11a8 8 0 1 0-2 6M20 5v6h-6',
 account:'M12 3a4 4 0 1 0 0 8 4 4 0 1 0 0-8M4 21v-2a8 6 0 0 1 16 0v2'
};
const icon=k=>`<svg class="wb-icon" viewBox="0 0 24 24" fill="none" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${icons[k]||icons.guide}"/></svg>`;
const brand='<div class="wb-brand"><img alt="" src="/assets/mark.svg">FDG<small>企业级 FDE 治理工具</small></div>';
const names={delivery:'项目交付',summary:'问卷汇总',dashboard:'FDE 大盘',modeling:'业务建模',guide:'流程指引',samples:'数据与变异点',reviews:'标注与问卷',tasks:'我的任务',cases:'问题跟进',insights:'评测与分析',rubrics:'金标规则',optimization:'规则与沙盒',experiments:'实验与审批',workspace:'租户与成员',connections:'数据接入与工具',ontology:'本体与图谱',models:'模型与额度',ai:'AI 委托',audit:'操作审计',account:'账户设置',invite:'受邀作答',service:'服务反馈'};
const menus={
 fde_summary:[['汇总工作台','summary']],
 fde:[['工作台','dashboard','delivery','modeling','guide'],['质量治理','samples','reviews','cases','insights','rubrics'],['持续调优','optimization','experiments'],['平台能力','connections','ontology','models','ai','workspace','audit']],
 admin:[['租户管理','workspace','connections','models','audit']], expert:[['独立评审','tasks']],arbiter:[['独立仲裁','tasks']],owner:[['金标复核','tasks','rubrics']],approver:[['变更控制','experiments','delivery']],auditor:[['审计','audit','delivery']]};
const moduleByView={delivery:'delivery',summary:'reviews',reviews:'reviews',tasks:'reviews',invite:'reviews',optimization:'optimization',experiments:'optimization',connections:'capabilities',ontology:'capabilities',models:'capabilities',ai:'assistant',samples:'evidence',insights:'evidence',cases:'evidence',service:'evidence',rubrics:'evidence'};
function toast(message,type='info'){
 const p=document.createElement('div');p.className='toast '+(type==='error'?'error':'');p.textContent=message;
 document.getElementById('notice').replaceChildren(p);setTimeout(()=>p.remove(),4300);
}
async function api(path,opts={}){
 if(!path.startsWith('/api/'))throw Error('只允许调用工作台接口。');
 const headers=new Headers(opts.headers||{}),o={...opts,headers,credentials:'same-origin',redirect:'error'};
 if(o.body&&!(o.body instanceof FormData)&&typeof o.body!=='string'){o.body=JSON.stringify(o.body);headers.set('Content-Type','application/json')}
 if(session){headers.set('X-CSRF-Token',session.csrf);headers.set('X-Tenant',session.user.tenant)}
 const view=session?.view;o.cache='no-store';
 let r=await fetch(path,o);
 if(view&&(o.method||'GET').toUpperCase()==='GET'&&!path.startsWith('/api/service/')&&r.ok&&r.headers.get('X-FDG-View')!==view){
  await r.body?.cancel();headers.set('Cache-Control','no-cache');r=await fetch(path,o);
  if(r.ok&&r.headers.get('X-FDG-View')!==view){await r.body?.cancel();throw Object.assign(Error('工作区已变化，请刷新后重试。'),{status:409})}
 }
 if(view&&view!==session?.view)throw new DOMException('工作区已切换','AbortError');
 const data=r.status===204?{}:await r.json().catch(()=>({detail:'服务暂时不可用，请稍后再试。'}));
 if(!r.ok){
 if(r.status===401&&session&&!path.startsWith('/api/login')){session=null;route()}
 const d=data.detail??data.error;let e=new Error(typeof d==='string'?d:d?.message||'操作未完成，请检查输入。');e.status=r.status;e.detail=d;e.data=data;throw e
 }return data;
}
function go(hash){hash=hash.replace(/^#/,'');if(location.hash.slice(1)===hash)route();else location.hash=hash}
function dialog(title,body,submit,label='确认'){
 box.innerHTML=`<form class="stack"><div class="spread"><h2>${esc(title)}</h2><button type="button" aria-label="关闭" class="ghost" data-x>✕</button></div>${body}<p class="err" role="alert"></p><div class="row" style="justify-content:flex-end"><button type="button" data-x>取消</button>${submit?'<button class="primary" type="submit">'+esc(label)+'</button>':''}</div></form>`;
 box.querySelectorAll('[data-x]').forEach(x=>x.onclick=()=>box.close());
 const f=box.querySelector('form');
 f.onsubmit=async e=>{e.preventDefault();if(!submit)return;let b=f.querySelector('[type=submit]');b.disabled=true;try{
 const res=await submit(Object.fromEntries(new FormData(f)),f);if(res!==false&&f.isConnected)box.close();
 }catch(err){f.querySelector('.err').textContent=err.message}finally{b.disabled=false}};
 if(!box.open)box.showModal();
 f.querySelector('input:not([type=hidden]),textarea,select,[data-x]')?.focus();
 return f;
}
function login(invite){
 app.innerHTML=`<div class="wb-login"><aside class="wb-intro">${brand}
 <div><h1>${invite?'回到原场景，<br>独立完成判断。':'跨项目复用方法，<br>逐次验证变更。'}</h1><p>${invite?'核验受邀身份后进入你的专属答卷。':'管理不同租户的 AI 与智能体项目，从授权接入到评测、回放与验收。'}</p>
 <svg viewBox="0 0 464 150" class="wb-diagram" aria-hidden="true"><g fill="none" stroke-width="1.7"><path d="M18 76H122C178 76 167 28 222 28H300C350 28 330 76 390 76H446" stroke="#699ff5"/><path d="M18 76H122C178 76 167 122 222 122H300C350 122 330 76 390 76H446" stroke="#78d5cd"/></g><g stroke="#82b1ff" stroke-width="2" fill="#132f5f"><circle cx="18" cy="76" r="6"/><circle cx="122" cy="76" r="6"/><circle cx="222" cy="28" r="6"/><circle cx="300" cy="28" r="6"/><circle cx="390" cy="76" r="6"/><circle cx="446" cy="76" r="6"/><circle cx="222" cy="122" r="6" stroke="#78d5cd"/><circle cx="300" cy="122" r="6" stroke="#78d5cd"/></g><g font-size="12" fill="#c3d9fa"><text x="5" y="55">原始请求</text><text x="98" y="103">变异点</text><text x="243" y="15">基线</text><text x="243" y="145">候选</text><text x="383" y="55">效果复核</text></g></svg></div>
 <small>FDG　/　租户隔离　·　操作留痕</small></aside>
 <div class="wb-login-side"><form class="wb-form">${brand}<div><h1>${invite?'核验受邀身份':'登录 FDG'}</h1><p>${invite?'请使用收到指派的专家账号。':'使用组织分配的账号进入授权工作区。'}</p></div>
 <label class="field">账号<input autocomplete="username" name="username" placeholder="请输入账号" required maxlength="64"></label>
 <label class="field">密码<input autocomplete="current-password" type="password" name="password" placeholder="请输入密码" required maxlength="200"></label>
 <p class="err" role="alert"></p><button class="primary">${invite?'进入我的答卷':'登录'}　${icon('arrow')}</button><div class="wb-launch">本地隔离环境</div></form></div></div>`;
 const form=app.querySelector('form');
 form.onsubmit=async e=>{e.preventDefault();const b=form.querySelector('button');b.disabled=true;try{
 session=await api('/api/login',{method:'POST',body:Object.fromEntries(new FormData(form))});announceChange();await route();
 }catch(e){form.querySelector('.err').textContent=e.message}finally{b.disabled=false}};
}
async function switchTenant(tenant,destination){
 if(checking)return;
 // Detach the previous view before a late read can populate it. A peer
 // recheck may supersede this request while the switch is in flight.
 const rev=++revision;
 checking=true;controller.abort();
 if(box.open)box.close();
 app.innerHTML='<p role="status" class="loading">正在切换工作区…</p>';
 try{
  const updated=await api('/api/switch',{method:'POST',body:{tenant}});
  if(rev!==revision)return;
  session=updated;checking=false;announceChange();
  go(destination||menus[session.user.role][0][1])
 }catch(e){
  if(rev!==revision)return;
  checking=false;
  if(needsRecheck(e)){announceChange();await recheck('switch')}
  else if(e.name!=='AbortError'){toast(e.message,'error');await route()}
  else await recheck('switch')
 }
}
async function signout(){
 try{await api('/api/logout',{method:'POST'})}catch(e){
  if(needsRecheck(e)){announceChange();await recheck('logout');return}
  if(e.status!==401){toast(e.message,'error');return}
 }
 announceChange();session=null;history.replaceState(null,'',location.pathname);await route();
}
function shell(view){
 const u=session.user,menu=menus[u.role];
 app.innerHTML=`<div class="wb-shell"><aside class="wb-side">${brand}<nav>${menu.map(([name,...items])=>'<label>'+name+'</label>'+items.map(k=>`<a href="#${k}" ${k===view?'aria-current="page"':''}>${icon(k)}${names[k]}</a>`).join('')).join('')}</nav>
 <div class="wb-user row"><a class="wb-avatar" href="#account" aria-label="账户设置">${esc(Array.from(u.name).slice(0,1).join(''))}</a><a href="#account" style="color:inherit"><b>${esc(u.name)}</b><small>${esc(session.roles[u.role])}</small></a><button id="logout" aria-label="退出登录" class="ghost">${icon('exit')}</button></div></aside>
 <div class="wb-content"><header class="wb-top"><div class="row"><button class="ghost wb-menu" aria-label="菜单">${icon('menu')}</button><select aria-label="切换租户" id="tenant">${session.tenants.map(t=>`<option value="${esc(t.id)}" ${t.id===u.tenant?'selected':''}>${esc(t.name)}</option>`).join('')}</select><span class="sep">/</span><span class="context muted">${esc(u.industry)}</span><span class="sep">/</span><b class="wb-context-name">${names[view]}</b></div>
 <div class="row"><span class="wb-launch">本地隔离环境</span><span class="badge ${u.mode==='full'?'good':'warn'}">${u.mode==='full'?'全轨迹接入':'仅输入输出'}</span><button class="ghost" aria-label="刷新页面" id="refresh">${icon('refresh')}</button></div></header>
 <main class="wb-view"></main></div></div>`;
 app.querySelector('#logout').onclick=signout;app.querySelector('#refresh').onclick=()=>route();
 app.querySelector('#tenant').onchange=e=>switchTenant(e.target.value);
 const page=app.firstElementChild;
 page.onclick=e=>{if(e.target.closest('.wb-menu'))page.classList.toggle('shown');else if(!e.target.closest('.wb-side'))page.classList.remove('shown')};
 return app.querySelector('main')
}
async function route(){
 if(checking)return;
 const rev=++revision;controller.abort();controller=new AbortController();const signal=controller.signal;
 if(box.open)box.close();
 const prefix=location.hash.slice(1);let view=prefix.split('/')[0],standalone=['invite','service'].includes(view);
 if(!session&&view!=='service'){document.title='登录 · FDG 企业级 FDE 治理工具';login(view==='invite');return}
 if(session?.user.role==='fde_summary' && view==='invite'){
 view='summary';standalone=false;history.replaceState(null,'','#summary')
 }
 if(!standalone&&!['account',...menus[session.user.role].flatMap(r=>r.slice(1))].includes(view)){
 view=menus[session.user.role][0][1];history.replaceState(null,'','#'+view)
 }
 if(standalone)app.innerHTML='<main class="wb-alone"></main>';
 const root=standalone?app.firstElementChild:shell(view);
 document.title=names[view]+' · FDG';root.innerHTML='<p class="loading">正在读取授权数据…</p>';window.scrollTo(0,0);
 const scoped=async(path,options={})=>{if(signal.aborted)throw new DOMException('当前页面已离开','AbortError');return api(path,{...options,signal:options.signal||signal})};
 const ctx={root,user:session?.user,tenants:session?.tenants,roles:session?.roles,view,hash:location.hash.slice(1),api:scoped,toast,go,esc,icon,refresh:route,dialog,switchTenant,signal,signout,recheck};
 try{
 const mod=await import('./'+(moduleByView[view]||'workspace')+'.js');
 if(rev===revision)await mod.render(ctx)
 }catch(e){if(rev===revision){root.innerHTML=`<section class="panel wb-center stack"><h2>暂时无法打开此页</h2><p>${esc(e.message)}</p><div class="row"><button id="retry">重试</button>${session?'<button id="leave">退出登录</button>':''}</div></section>`;
 root.querySelector('#retry').onclick=route;root.querySelector('#leave')?.addEventListener('click',signout)}}
}
window.addEventListener('hashchange',route);
window.addEventListener('unhandledrejection',e=>{if(e.reason?.name!=='AbortError')toast(e.reason?.message||'操作未完成','error')});
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload()});
watchWorkspace(()=>recheck('peer'),()=>checking?undefined:session);
await recheck('initial');
