import {mountCompareSurface} from './compare-surface.js';
// A separate, explicitly synthetic fixture. Never overlaid on the current sample.
export function mountExamples(ctx,host,sampleId){
 mountCompareSurface(ctx,host,sampleId);
 const {esc,api,user}=ctx;
 const io=user.mode==='io';
 const panel=document.createElement('details');
 panel.className='panel';
 panel.dataset.trajectoryExamples='';
 panel.innerHTML=`<summary>完整双轨对照 · 独立合成验收</summary><div class="stack" style="margin-top:14px">
 <div class="wb-callout">以下 A、B 两侧均为合成轨迹，用于验证对齐与复算。它们不代表当前样本或线上结果，修订也不会改写样本与金标。</div>
 <div class="row"><label class="field">合成场景<select name="scenario"><option value="MC-01">MC-01 · 日期改写</option>${io?'':'<option value="MC-02">MC-02 · 承诺规则</option><option value="MC-03">MC-03 · 改店选择</option>'}</select></label>
 <label class="field" data-hide="mode">证据范围<select name="mode">${io?'':'<option value="full">完整轨迹</option>'}<option value="io">仅输入输出</option></select></label>
 <label class="field" data-hide="branch" hidden>第三轮选择<select name="branch"><option value="keep">保留滨江店</option><option value="change">改选城西店</option></select></label></div>
 <div data-pair-error role="alert"></div><div data-pair-output class="stack" aria-live="polite"></div></div>`;
 host.append(panel);
 const q=x=>panel.querySelector(x);
 const field=x=>q('[name="'+x+'"]');
 const area=q('[data-pair-output]');
 if(!io&&['MC-01','MC-02','MC-03'].includes(sampleId))field('scenario').value=sampleId;
 let ticket=0,current;
 const status={paired:'可比',missing:'缺证，未知',stopped:'目标已变，不可比',detached:'手工拆分，不计入',insert:'B 新增'};
 const fact=(event,pass,expected)=>event?`<b>${esc(event.ref)}</b><br>${esc(event.text)}${pass==null?'':'<br><span class="badge '+(pass?'good':'bad')+'">'+(pass?'通过':'偏差')+'</span><br><small>期望 '+esc(expected)+'</small>'}`:'—';
 const metric=(name,x)=>`<span class="badge">${name} ${x.known?x.passed+' / '+x.known:'不可计算'}</span>`;
 function show(data){
  current=data;
  const t=data.totals;
  const history=data.replay!==null;
  const lines=data.rows.map(r=>`<tr data-phase="${esc(r.key)}"><td>${esc(r.stage)}${r.kind?'<br><small>'+esc(r.kind)+'</small>':''}</td><td>${fact(r.a,r.tests?.[0],r.expected?.[0])}</td><td>${fact(r.b,r.tests?.[1],r.expected?.[1])}</td>
  <td>${esc(status[r.status])}${!history&&r.kind&&['paired','detached'].includes(r.status)?`<br><button class="ghost" type="button" data-split="${esc(r.key)}">${r.status==='paired'?'拆分':'重连'} · ${esc(r.stage)}</button>`:''}</td></tr>`).join('');
  area.innerHTML=`<div class="spread"><h3>${esc(data.title)}</h3><span class="badge warn">合成数据 · 仅观察</span></div>
   <p>${esc(data.control)}</p><div class="wb-callout">${data.summary.map(esc).join('<br>')}</div>
   <div class="row"><span class="badge">可比覆盖 ${t.known} / ${t.planned}</span><span class="badge warn">A 偏差 ${t.a_failed} · B 偏差 ${t.b_failed}</span>${metric('应变达标',data.by_kind['应变'])}${metric('保持达标',data.by_kind['保持'])}</div>
   <small>缺证 ${t.missing} 项 · 目标变化排除 ${t.stopped} 项 · 手工拆分 ${t.detached} 项。可比项须两侧均符合对应期望，才计入达标。</small>
   <div class="table-wrap"><table><thead><tr><th>业务动作</th><th>A · 参照</th><th>B · 对照</th><th>配对状态</th></tr></thead><tbody>${lines}</tbody></table></div>
   <div class="wb-callout warn">${esc(data.causality)}</div>
   <div class="row"><label class="field">合成对齐修订<select name="revision"><option value="">当前草稿</option>${data.history.map(v=>`<option value="${v.revision}" ${v.revision===data.replay?'selected':''}>从来源重算 v${v.revision}</option>`).join('')}</select></label>
   <span class="badge ${history?'good':''}">${history?'重算一致 · v'+data.replay:'最新修订 v'+data.version}</span></div>
   ${history?`<p>修订依据　${esc(data.reason)}</p><button type="button" data-use>以此版本继续修订</button>`:`<label class="field">手工对齐依据<input name="reason" maxlength="400" placeholder="说明需要拆分或重新配对的证据" value="${esc(data.reason)}"></label><div><button type="button" data-store>保存合成对齐修订</button></div>`}
   <details><summary>查看来源与复算摘要</summary><small style="overflow-wrap:anywhere">算法 ${esc(data.engine)}<br>来源 ${esc(data.source_hash)}<br>结果 ${esc(data.result_hash)}</small></details>`;
  field('revision').onchange=e=>load({replay:+e.target.value||null});
  area.querySelectorAll('[data-split]').forEach(b=>b.onclick=()=>{
   const k=b.dataset.split;
   const split=data.split.includes(k)?data.split.filter(v=>v!==k):[...data.split,k];
   load({split,reason:field('reason').value});
  });
  if(history)q('[data-use]').onclick=()=>load({split:data.split,reason:data.reason});
  else q('[data-store]').onclick=()=>load({save:true,previous:current.version,split:data.split,reason:field('reason').value});
 }
 async function load(extra={}){
  const n=++ticket,scenario=field('scenario').value;
  const body={scenario,branch:scenario==='MC-03'?field('branch').value:'keep',mode:scenario==='MC-01'?field('mode').value:'full',...extra};
  q('[data-hide=mode]').hidden=scenario!=='MC-01';
  q('[data-hide=branch]').hidden=scenario!=='MC-03';
  q('[data-pair-error]').textContent='';
  area.inert=true;
  try{
   const result=await api('/api/trajectory-examples',{method:'POST',body});
   if(n===ticket){show(result);if(extra.save)ctx.toast('已保存独立合成修订 v'+result.version)}
  }catch(error){
   if(n===ticket){if(!extra.save)area.replaceChildren();q('[data-pair-error]').textContent=error.message}
  }finally{if(n===ticket)area.inert=false}
 }
 for(const name of ['scenario','mode','branch'])field(name).onchange=()=>load();
 panel.ontoggle=()=>{if(panel.open&&!current)load()};
}
