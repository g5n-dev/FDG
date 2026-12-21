import {confirmWorkspaceReader} from './session-sync.js';
import {base,h,post,opts,field,badge,button,table,tip,time,tabs,title,listen,errorBox,apiToken} from './cap_ui.js';
const units={requests:'次请求',tokens:'Token',slots:'并发槽',cents:'分'};
const intents={batch:'后台批处理',interactive:'仅交互使用',both:'交互与后台'};
import {adapters,features,studio,bindStudio,bindInference,readMedia,planLabel,planTerms} from './model-studio.js';
const num=(name,label,value,min=1,max=1_000_000)=>`<label class="field">${h(label)}<input type="number" min="${min}" max="${max}" value="${value}" name="${name}" required></label>`;
const format=v=>Number(v).toLocaleString('zh-CN');
const labels=items=>items.map(p=>[p.id,planLabel(p,items)]);
const statePill=p=>p.disputed?badge('用量争议','warn'):p.problems.length?badge('配置异常','bad'):!p.active?badge('已停用','warn'):!p.terms_confirmed?badge('授权待核对','warn'):p.expires_at&&new Date(p.expires_at)<new Date()?badge('已到期','warn'):badge('已配置','good');
const usageLabels={
  ceiling:'上限估算',rule_bytes:'字节估算',manual:'人工填报',reconciled:'人工核对回执',
  provider_tokens:'模型回执',request:'按次计量',release:'并发已释放',
};
function basis(row){
  if(row.status!=='settled')return '';
  const label=usageLabels[row.usage_source]||(row.estimated?'估算':'来源未记录');
  const tone=row.estimated?'estimate':row.estimated===false?'confirmed':'unknown';
  return `<small class="cap-basis" data-basis="${tone}">${h(label)}</small>`;
}
function usageText(row){
  const label=row.estimated?'估算用量':row.estimated===false?'已用':'已记账';
  return label+' '+format(row.actual)+' '+units[row.unit];
}
function specs(ctx,data){
  const admin=ctx.user.role==='admin';
  const all=data.items.map(p=>`<div class="cap-plan">
    <div><div class="row"><b>${h(p.name)}</b>${statePill(p)}${p.model.startsWith('fdg-demo-')?badge('演练模型','warn'):''}</div><small>${h(p.model)} · 版本 ${h(p.revision)} · ${h(adapters[p.adapter])}</small>
    <small>${p.capabilities.map(k=>features[k]).join(' / ')} · ${intents[p.purpose]} · 上下文 ${format(p.context)}</small>
    <small>方案 ${h(p.id)}</small>
    ${p.expires_at?'<small>有效期至 '+h(time(p.expires_at))+'</small>':''}${p.problems.length?tip(h(p.problems.join(' ')),true):''}</div>
    <div class="cap-amount"><div class="cap-header"><span>可用 <b>${format(p.available)}</b> ${units[p.unit]}</span><small>已预留 ${format(p.held)}</small></div>
      ${p.disputed?'<a href="#models/ledger/open/0">有 '+h(p.disputed)+' 笔用量争议，暂停新增申请。查看待处理</a>':''}
      <div class="cap-meter"><i style="width:${Math.min(100,100*p.spent/p.quota)}%"></i><i style="width:${Math.max(0,Math.min(100-100*p.spent/p.quota,100*p.held/p.quota))}%"></i></div>
      <small>已使用 ${format(p.spent)} / 总额 ${format(p.quota)}</small>
      ${p.estimated_spent>0?`<small class="cap-basis" data-basis="estimate">含估算 ${format(p.estimated_spent)} ${units[p.unit]}</small>`:''}
      ${p.unknown_count>0?`<small class="cap-basis" data-basis="unknown">${format(p.unknown_count)} 笔历史用量未记录来源</small>`:''}</div>
    ${admin?button(p.active?'停用':'启用','toggle',false,'data-id="'+h(p.id)+'"'):''}</div>`).join('');
  return `<section class="panel cap-stack"><div class="cap-header"><h2>当前资源</h2>${badge('本地台账 · '+data.items.length+' 项')}</div>${all||tip('暂无已登记的资源。')}
  <small>金额、请求、Token 及并发独立计算。额度以本地登记和结算为准。已配置仅表示登记通过，接通情况需单独试判。</small></section>`;
}
function estimate(ctx,data){
  return `<div class="cap-duo"><form id="cap-check" class="panel cap-stack">
    <h2>按任务匹配资源</h2>
    <div class="cap-form">${field('能力需求','capability',opts(Object.entries(features).filter(([k])=>k!=='configure'||ctx.user.role==='admin')))}${field('任务用途','purpose',opts([['batch','后台批处理'],['interactive','交互使用']]))}
    ${num('samples','样本数',120)}${num('batch_size','每次请求的样本数',1,1,512)}
    ${num('candidates','候选数',1,1,100)}${num('rounds','轮次上限',1,1,20)}
    ${num('input_tokens','每次输入上限 · Token',500)}${num('output_tokens','每次输出上限 · Token',128)}
    ${num('parallelism','并发上限',1,1,512)}${num('retries','重试上限',0,0,10)}</div>
    <div class="cap-header"><small>只预检，不产生模型调用。</small>${button('预检依赖与额度','check',true)}</div></form>
    <section class="panel cap-stack"><h2>可用方案与阻塞原因</h2><div class="cap-stack" id="cap-verdict" aria-live="polite">${tip('输入任务规模后，按用途、授权、上下文、并发和剩余额度核对每个方案。')}</div></section></div>`;
}
// Only retain fields the resource list returns. The adapter address and
// credential reference are never echoed or needed for a read-only retry.
function publicRegistration(v){
  return {
    name:v.name.trim(),model:v.model.trim(),revision:v.revision.trim(),adapter:v.adapter,
    purpose:v.purpose,unit:v.unit,quota:Number(v.quota),context:Number(v.context),
    max_cents_per_call:Number(v.max_cents_per_call??0),expires_at:v.expires_at,
    terms_confirmed:v.terms_confirmed,capabilities:v.capabilities,
  };
}
function matchesRegistration(items,id,expected){
  if(!Array.isArray(items))return false;
  const rows=items.filter(p=>p?.id===id);
  return rows.length===1&&Object.entries(expected).every(([key,value])=>
    key==='capabilities'?Array.isArray(rows[0][key])&&rows[0][key].length===1&&rows[0][key][0]===value[0]:
      rows[0][key]===value);
}
function registration(ctx,data){
  const admin=ctx.user.role==='admin';
  return (admin?studio(data):"")+`<form class="panel cap-stack" id="cap-register">
    <div class="cap-header"><h2>登记模型与额度方案</h2>${badge('当前租户独立')}</div>
    <div class="cap-form"><label class="field">资源名称<input name="name" required maxlength="70" placeholder="例：本地批量质检"></label>
    ${field('适配器','adapter',opts(admin?Object.entries(adapters):[['rule','内置规则']]))}
    <label class="field">模型标识<input name="model" required readonly value="claim-rules"></label>
    <label class="field">版本<input name="revision" required readonly value="1"></label>
    ${field('允许用途','purpose',opts(Object.entries(intents)))}
    ${field('计量单位','unit',opts(Object.entries(units)))}
    ${num('quota','本期总额',480,1,1000000000)}${num('context','上下文上限',8192,128)}
    <label class="field">到期时间（可选）<input type="datetime-local" name="expires_at"></label>
    <label class="field" id="cap-cost" hidden>单次费用上限 · 分<input name="max_cents_per_call" type="number" min="1" max="1000000" value="1"></label></div>
    <section class="cap-stack" id="cap-endpoint" hidden>
      ${tip('仅允许管理员配置的本机地址。凭证只能填写本租户环境变量名称，请勿粘贴密钥。')}
      <div class="cap-form"><label class="field">白名单地址<input name="endpoint" placeholder="http://127.0.0.1:端口/v1/chat/completions"></label>
      <label class="field">凭证引用（可选）<input name="credential_ref" placeholder="FDG_CRED_${h(ctx.user.tenant.toUpperCase())}_MODEL"></label>
      ${field('模型能力','feature',opts(Object.entries(features)))}</div>
    </section>
    <small>Token Plan 可选择 Token 并填写本期总额。按请求、并发槽或金额计量的方案独立核算。仅在取得有效回执后按用量结算。</small>
    ${tip(admin?'登记不会触发推理或探测。配置未经授权时，资源不能进入执行。':'可建立本地规则的独立预算。连接其他模型须由管理员在本机配置。')}
    <label class="cap-check"><input type="checkbox" name="terms_confirmed">已核对用途、授权、数据范围与有效期</label>
    <div data-registration-status role="status" class="cap-hint is-warning" style="overflow-wrap:anywhere" hidden></div>
    <div>${button('保存资源','register',true)}</div>
  </form>`;
}
function ledger(data,open,paged,usage,fde){
  const label=usage==='disputes'?'用量争议':usage==='estimated'?'估算记录':open?'待处理':'全部';
  const actions=button((open||usage)?'全部记录':'只看待处理','filter')+
    (data.previous_after?button('上一页','prev'):'')+(data.next_before?button('下一页','next'):'')+
    (paged?button('查看最新','latest'):'');
  return `<section class="panel cap-stack cap-ledger"><div class="cap-header"><h2>预留与结算</h2>
    <div class="row">${badge(label+' · 本页 '+data.ledger.length+' 笔')}${actions}</div></div>
    ${usage&&fde?'<a class="usage-back" href="#dashboard">返回 FDE 大盘</a>':''}
    ${data.ledger.length?table(['时间与凭证号','资源','动作与来源','预留','结算用量','状态','操作'],data.ledger.map(entry=>{
    const plan=data.items.find(p=>p.id===entry.model_id);
    const settled=entry.status==='settled', waiting=entry.status==='pending';
    const manual=entry.kind==='manual';
    const dispute=!settled&&entry.reported!=null;
    const proof=entry.reported==null?'':`<small style="overflow-wrap:anywhere">回执 ${h(entry.reported)}${entry.prior_actual==null?'':' · 原结算 '+h(entry.prior_actual)}</small><small>收到于 ${h(time(entry.received_at))}</small>`;
    const review=typeof entry.reported==='string'?'超出本地计量范围，保留争议':entry.can_settle?
      `<form class="row"><input type="hidden" name="reservation" value="${h(entry.id)}"><input type="hidden" name="reported" value="${h(entry.reported)}">
      <label>核实后输入回执用量 <input aria-label="回执用量" class="cap-num" type="number" min="${entry.reported}" max="${entry.reported}" name="actual" required></label>
      ${button('确认回执用量','settle')}</form>`:'管理员核实';
    const form=`<form class="row"><input type="hidden" name="reservation" value="${h(entry.id)}"><input aria-label="实际用量" class="cap-num" type="number" min="0" max="${entry.reserved}" name="actual" required placeholder="实际用量">${button('结算','settle')}</form>`;
    return [h(time(entry.created_at))+'<small>'+h(entry.id)+'</small>',h(plan?.name)+'<small class="cap-block">'+h(plan?'版本 '+plan.revision+' · '+planTerms(plan):'方案 '+entry.model_id)+'</small>',`${manual?'手动预留':'单次推理'}<span data-source>${basis(entry)}</span>`,format(entry.reserved),`<span data-actual>${settled?format(entry.actual):'—'}</span>`+proof,
    '<span role="status">'+badge(settled?'已结算':dispute?'用量争议':waiting?'等待回执':manual?'待结算':'待对账',settled?'good':'warn')+'</span>',settled?'—':dispute?review:entry.can_settle?form:waiting?'稍后刷新':'管理员核实'];
    })):tip(data.invalid?'翻页位置已失效，请查看当前租户的最新台账。':paged?'这一页已无记录，请查看最新台账。':usage?'暂无'+label+'。':open?'暂无待处理记录。':'尚无额度记录。预检通过后可预留额度，或在试判后查看实际记录。')}
    ${data.ledger.some(r=>r.reported!=null&&r.status!=='settled')?tip('试判结果缺失或用量不一致。请管理员向记录来源核实后输入完整回执用量。仍有疑问请保留争议，当前资源暂停新增申请。',true):''}
    ${data.ledger.some(r=>r.estimated)?tip('金额按单次费用上限估算，内置规则的 Token 按输入字节数估算。估算会占用本地额度，供应商账单需另行核实。'):''}
    ${tip('普通记录确认没有调用才可填 0 释放额度。手动预留与单次试判独立记账，结算不会更改供应商的真实账户。')}</section>`;
}
function tryPanel(data){
  const usable=data.items.filter(p=>p.active&&!p.capabilities.includes('configure'));
  if(!usable.length)return tip('暂无可用资源。');
  return `<div class="cap-duo"><form id="cap-infer" class="panel cap-stack"><h2>单次试判</h2>
      ${field('模型绑定','model_id',opts(labels(usable)))}
      <small id="cap-selected-plan" data-plan-summary aria-live="polite"></small>
      ${field('所需能力','capability',opts(Object.entries(features)))}
      ${field('调用用途','purpose',opts([['batch','后台批处理'],['interactive','交互使用']]))}
      <label class="field" hidden><span data-media></span><input type="file"></label>
      <label class="field"><span data-input>待处理的脱敏文本</span><textarea rows="5" name="text" maxlength="4000" required>申请已提交，正在等待确认。</textarea></label>
      <div class="cap-hint" data-note></div>
      <div>${button('执行并计量','infer',true)}</div></form>
    <section class="panel cap-stack"><h2>运行回执</h2><div id="cap-answer" aria-live="polite" class="cap-stack">${tip('选定资源后可执行一次调用。不会自动切换供应商或增加预算。')}</div><a href="#models/ledger">查看额度台账 →</a></section></div>`;
}

// Never persist a prompt, plan or result. Keep a separate opaque operation for
// each attempt so that a second tab cannot overwrite a lost acknowledgement.
async function operationStore(user,kind){
  let prefix,storage;
  try{
    const scope=new TextEncoder().encode(JSON.stringify([user.tenant,user.id,kind]));
    const bytes=await crypto.subtle.digest('SHA-256',scope);
    prefix='fdg.model.'+Array.from(new Uint8Array(bytes),n=>n.toString(16).padStart(2,'0')).join('')+'.';
    storage=localStorage;
  }catch{/* The current form can still recover in memory. */}
  return {
    ids(){
      try{return Object.keys(storage).filter(k=>k.startsWith(prefix)).map(k=>k.slice(prefix.length)).filter(id=>/^[\w-]{8,128}$/.test(id))}
      catch{return []}
    },
    remember(id){
      try{storage.setItem(prefix+id,'1');return true}
      catch{return false}
    },
    forget(id){
      try{storage.removeItem(prefix+id)}catch{/* A later read is harmless. */}
    },
  };
}
function validReceipt(row,kind){
  if(!/^quota[\w-]{20}$/.test(row?.reservation)||row.kind!==kind||row.duplicate!==true||
     !Number.isSafeInteger(row.reserved)||row.reserved<1||!Object.hasOwn(units,row.unit)||!row.model_id)return false;
  if(row.status==='settled')return Number.isSafeInteger(row.actual)&&row.actual>=0;
  return row.actual===null&&(kind==='manual'?row.status==='reserved':['pending','unconfirmed'].includes(row.status));
}

export async function modelView(ctx){
  const {root,user,hash}=ctx, fde=user.role==='fde';
  const scoped=/^models\/ledger\/by\/([^/]+)\/(disputes|estimated)\/(0|(?:before|after)\/[\w-]{1,128})$/.exec(hash);
  if(hash.startsWith('models/ledger/by/')&&(!scoped||scoped[1]!==encodeURIComponent(user.tenant))){
    root.innerHTML=tip('台账链接与当前租户不一致或已失效。请在当前租户重新选择。',true)+
      (fde?'<a class="usage-back" href="#dashboard">返回 FDE 大盘</a>':
        '<a class="usage-back" href="#models/ledger">查看当前台账</a>');
    return;
  }
  const usage=scoped?.[2];
  const page=/^models\/ledger\/(open|all)\/(?:(\d{1,8})|(before|after)\/([\w-]{1,128}))$/.exec(scoped?`models/ledger/all/${scoped[3]}`:hash);
  const target=/^models\/ledger\/entry\/(quota[\w-]{20})$/.exec(hash)?.[1];
  const open=page?.[1]==='open', offset=Number(page?.[2]||0)*60;
  const cursor=page?.[3], paged=!!(cursor||offset||target);
  // Old numeric bookmarks remain readable. New links follow visible receipts.
  const position=cursor?`${cursor}=${page[4]}`:`offset=${offset}`;
  let data;
  try{
    data=await ctx.api(base+'/models'+(target?'?reservation='+target:usage?`?usage=${usage}&${position}`:page?`?open_only=${open}&${position}`:''));
  }catch(error){
    if((!cursor&&!target)||error.status!==404)throw error;
    data={invalid:true,ledger:[]};
  }
  await confirmWorkspaceReader(ctx.api,user,AbortSignal.timeout(15000));
  if(usage&&data.ledger.some(r=>usage==='disputes'
    ?r.status!=='unconfirmed'||r.reported==null
    :r.status!=='settled'||!r.estimated||!['ceiling','rule_bytes'].includes(r.usage_source)))
    throw Error('台账内容与大盘筛选不一致，请重新核对。');
  const navigate=(at='0')=>ctx.go(scoped
    ?'models/ledger/by/'+scoped[1]+'/'+usage+'/'+at
    :'models/ledger/'+(open?'open':'all')+'/'+at);
  const menu=[['models','资源与预检'],['models/new','添加方案'],...(fde?[['models/try','单次试判']]:[]),['models/ledger','额度台账']];
  const key=page||target?'models/ledger':menu.some(m=>m[0]===hash)?hash:'models';
  const receiptKind=key==='models/try'?'inference':'manual';
  const store=fde&&(key==='models'||key==='models/try')?await operationStore(user,receiptKind):null;
  const recover=store?'<section hidden data-model-recovery class="panel cap-stack" aria-live="polite"></section>':'';
  if(target&&!data.invalid&&(data.ledger.length!==1||data.ledger[0]?.id!==target))
    throw Error('未能核对指定凭证，请重新打开额度台账。');
  root.innerHTML=title('模型与额度','配置文本、图文与语音模型，按任务匹配额度或 Token Plan。','<a class="btn" href="#models/new">添加方案</a>')+
    tabs(menu,key)+`<div class="cap-stack">${errorBox}${recover}${key==='models'?specs(ctx,data)+estimate(ctx,data):key==='models/new'?registration(ctx,data):key==='models/try'?tryPanel(data):ledger(data,open,paged,usage,fde)}</div>`;
  const form=root.querySelector('#cap-register');
  if(form)bindStudio(root,data,send,!fde?await operationStore(user,'configuration'):null,async id=>{
    const signal=AbortSignal.timeout(15000);
    const snapshot=await ctx.api(base+'/models?reservation='+encodeURIComponent(id),{signal});
    await confirmWorkspaceReader(ctx.api,user,signal);
    return snapshot;
  });
  const testForm=root.querySelector('#cap-infer');
  if(testForm){
    bindInference(testForm,data.items);
    // The select can truncate both the quota and the ID on a phone.
    const picker=testForm.elements.model_id, summary=testForm.querySelector('[data-plan-summary]');
    picker.setAttribute('aria-describedby',summary.id);
    const describe=()=>{
      const plan=data.items.find(p=>p.id===picker.value);
      summary.textContent=plan?planTerms(plan):'';
    };
    picker.addEventListener('change',describe);
    describe();
  }
  let request;
  const verdict=root.querySelector('#cap-verdict');
  if(verdict)root.querySelector('#cap-check').oninput=()=>{request=null;verdict.innerHTML=tip('条件已变化，请重新预检。')};
  let pending;
  const answer=root.querySelector('#cap-answer');
  const panel=answer||verdict;
  const controls=root.querySelector('#cap-infer, #cap-check');
  function lock(value){
    if(!controls)return;
    controls.querySelectorAll('button,input,textarea,select').forEach(el=>{el.disabled=value});
    const submit=controls.querySelector('[data-cap=infer]');
    if(submit)submit.hidden=value;
  }
  const recovery=root.querySelector('[data-model-recovery]');
  let continuing='', recovering=false;
  async function resume(ids,notice=''){
    if(!recovery||!ids.length||!recovery.isConnected)return;
    continuing='';
    recovering=true;
    lock(true);
    recovery.hidden=false;
    recovery.innerHTML=tip('正在核对原申请，不会重复调用或预留。');
    if(ids.length>1){
      recovery.innerHTML=tip('有多笔申请待核对，请按原操作号逐笔查看。')+
        ids.map(id=>button('核对 '+id.slice(0,8),'resume',false,'data-id="'+h(id)+'"')).join('');
      return;
    }
    const id=ids[0], reference='操作号 '+id.slice(0,8)+'。';
    let r;
    try{r=await send('receipt',{kind:receiptKind,operation_id:id})}catch{/* Keep the operation until verified. */}
    if(!recovery.isConnected)return;
    const match=r?.operation_id===id&&r.kind===receiptKind;
    const retry=button('重新核对原申请','resume',false,'data-id="'+h(id)+'"');
    if(match&&r.status==='missing'&&!r.reservation){
      recovery.innerHTML=tip(reference+'尚未查到原申请。旧请求仍可能到达，请先核对，继续时重新填写原内容。',true)+
        retry+button('沿用原操作号','continue',false,'data-id="'+h(id)+'"');
      return;
    }
    const plan=data.items.find(item=>item.id===r?.model_id);
    if(!match||!validReceipt(r,receiptKind)||!plan||plan.unit!==r.unit){
      recovery.innerHTML=tip(reference+'暂时无法核对原申请。请稍后再查，勿重复提交。',true)+retry;
      return;
    }
    const settled=r.status==='settled';
    const label=settled?'已结算':r.reported!=null?'用量争议':r.status==='reserved'?'待结算':r.status==='pending'?'等待回执':'待对账';
    const total=settled?usageText(r):'已预留 '+format(r.reserved)+' '+units[r.unit];
    recovery.innerHTML=(notice?tip(h(notice),true):'')+
      '<b>原申请 · '+h(plan.name)+' · '+label+'</b><span>'+total+' '+basis(r)+'</span>'+
      '<small>'+h(planTerms(plan))+'</small><small>'+reference+'凭证号 '+h(r.reservation)+'</small>'+
      (answer?tip('仅核对台账，未重新调用。试判正文与输出不保存在浏览器中。'):'')+
      '<a href="#models/ledger/entry/'+h(r.reservation)+'">查看这笔台账</a>'+
      button('已核对，继续','acknowledge',false,'data-id="'+h(id)+'"');
    recovery.querySelector('a').onclick=()=>store.forget(id);
  }
  function show(r){
    if(!panel.isConnected)return;
    store.forget(pending.body.operation_id);
    pending=null;
    if(!answer){
      ctx.toast(r.status==='settled'?'这笔预留已结算。':'已登记这笔预留申请。');
      ctx.go(r.duplicate?'models/ledger/entry/'+r.reservation:'models/ledger');return;
    }
    const plan=data.items.find(item=>item.id===r.model_id);
    const id=`<small>${h(plan?planTerms(plan):'方案 '+r.model_id)}</small><small>凭证号 ${h(r.reservation)}</small>`;
    if(r.status==='settled'){
      lock(false);
      const result=r.output_unavailable?tip('已核对用量，未取得有效试判结果。',true):r.duplicate?tip('已核对用量，未重复调用。原输出未保存。'):`<div class="cap-inset"><b>${h(r.output)}</b></div>`;
      answer.innerHTML=result+badge('已结算','good')+`<span>${usageText(r)} ${basis(r)}</span>`+id;
    }else if(r.reported!=null){
      answer.innerHTML=tip('用量争议。回执 '+h(r.reported)+' '+h(units[r.unit])+'，未返回试判结果。暂停该资源的新申请，请管理员核对台账。',true)+id+button('另开一次试判','reset');
    }else{
      answer.innerHTML=tip(r.status==='pending'?'正在等待回执。请稍后刷新台账，满 60 秒仍未确认时由管理员核实。':'未取得有效回执，保留额度并暂停重试。请联系管理员核实用量。',true)+id+button('另开一次试判','reset');
    }
  }
  async function send(action,body){
    const controller=new AbortController();
    const timer=setTimeout(()=>controller.abort(),15000);
    try{
      const result=await ctx.api(base+'/models/'+action,{method:'POST',body,signal:controller.signal});
      // Settlement has its own exact-row read. Never consume an operation or
      // show its output if the desk changed while the reply was in flight.
      if(action!=='settle'){
        try{await confirmWorkspaceReader(ctx.api,user,controller.signal)}
        catch{return null}
      }
      return result;
    }finally{clearTimeout(timer)}
  }
  // The write acknowledgement has no reservation ID. Before reporting success,
  // read this exact row with current permissions, even when the POST returned 200.
  const settlements=new WeakMap();
  async function verifySettlement(b){
    const v=settlements.get(b);
    if(!v||!b.isConnected)return;
    const original=data.ledger.find(entry=>entry.id===v.reservation);
    const status=b.closest('tr').querySelector('.badge');
    status.textContent='核对中';
    status.dataset.pending='';
    b.textContent='正在核对凭证…';
    let rows;
    try{
      const result=await ctx.api(base+'/models?reservation='+encodeURIComponent(v.reservation),
        {signal:AbortSignal.timeout(15000)});
      if(!b.isConnected)return;
      b.textContent='正在核对权限…';
      await confirmWorkspaceReader(ctx.api,user,AbortSignal.timeout(15000));
      rows=result?.ledger;
    }catch{/* A failed read cannot prove that the write failed. */}
    if(!b.isConnected)return;
    const row=Array.isArray(rows)&&rows.length===1?rows[0]:null;
    const matches=original&&row?.id===original.id&&row.model_id===original.model_id&&
      row.kind===original.kind&&row.reserved===original.reserved&&row.created_at===original.created_at&&
      row.reported===original.reported;
    delete status.dataset.pending;
    const settled=matches&&row.status==='settled'&&Number.isSafeInteger(row.actual)&&
      row.actual>=0&&typeof row.completed_at==='string'&&row.completed_at;
    if(settled&&row.actual===Number(v.actual)){
      ctx.toast(v.reported?'已按核实的回执更新本地台账。':'结算完成，已释放剩余额度。');
      ctx.refresh();
      return;
    }
    // A stale pending snapshot must not re-enable a write already rejected as conflicting.
    if(!v.conflict&&matches&&row.status===original.status&&row.actual===null&&row.can_settle===true){
      status.textContent=v.reported?'用量争议':original.kind==='manual'?'待结算':'待对账';
      settlements.delete(b);
      b.form.elements.actual.disabled=false;
      b.dataset.cap='settle';
      b.textContent=v.reported?'确认回执用量':'结算';
      throw Error('这笔记录仍未结算。请核对实际用量后再提交。');
    }
    if(settled){
      status.textContent='用量不同';
      b.closest('tr').querySelector('[data-actual]').textContent=format(row.actual);
      b.closest('tr').querySelector('[data-source]').innerHTML=basis(row);
      const comparison=document.createElement('div');
      comparison.className='row';
      const submitted=document.createElement('span');
      submitted.textContent='本次填写 '+format(v.actual);
      const entry='models/ledger/entry/'+v.reservation;
      const link=document.createElement('a');
      link.href='#'+entry;
      link.textContent='查看这笔台账';
      link.className='btn';
      link.onclick=e=>{e.preventDefault();ctx.go(entry)};
      comparison.append(submitted,link);
      b.form.replaceWith(comparison);
      throw Error('台账已按其他用量结算，请查看这笔台账，不要重复提交。');
    }
    status.textContent='待核对';
    b.textContent='核对结算结果';
    throw Error(v.conflict+'暂时无法核对结算结果，请稍后再查，不要重复提交。');
  }
  function uncertain(){
    if(!pending||!panel.isConnected)return;
    const label=answer?'试判':'预留';
    const hint=pending.saved?'操作号 '+pending.body.operation_id.slice(0,8)+'。':'浏览器无法保留操作号，请勿关闭本页。';
    panel.innerHTML=tip(hint+'暂时无法确认是否已记账，请先核对工作区和结果。不会自动重试。',true)+
      button('核对'+label+'结果','lookup')+(pending.saved?button('刷新工作区','reload'):'');
  }
  async function lookup(error){
    if(!pending||!panel.isConnected)return;
    const label=answer?'试判':'预留';
    panel.innerHTML=tip('正在核对'+label+'结果…');
    let r;
    try{r=await send('receipt',pending.body)}
    catch(err){
      if(err.status===409&&pending.restored){
        const id=pending.body.operation_id;
        pending=null;
        panel.innerHTML=tip('本次填写与原申请不同，未重复提交。',true);
        return resume([id],'原操作已有记录，请核对原凭证。');
      }
    }
    if(matchesApplication(r)&&validReceipt(r,receiptKind)){show(r);return}
    if(r?.status!=='missing'||Object.keys(r).length!==1)return uncertain();
    if(error?.status>=400&&error.status<500&&error.status!==408&&!pending.restored){
      store.forget(pending.body.operation_id);
      pending=null;lock(false);panel.innerHTML=tip(h(error.message),true);return;
    }
    panel.innerHTML=tip('未查到这笔申请。可使用原操作号重试，或返回修改。',true)+
      '<div class="row">'+button('按原申请重试','retry')+button('返回修改','reset')+'</div>';
  }
  function matchesApplication(r){
    return r?.operation_id===pending.body.operation_id&&r.kind===receiptKind&&
      r.model_id===pending.body.model_id&&/^quota[\w-]{20}$/.test(r.reservation);
  }
  async function submit(){
    if(!pending||!panel.isConnected)return;
    panel.innerHTML=tip('正在提交申请，请稍候…');
    let r;
    try{r=await send(pending.kind,pending.body)}
    catch(err){await lookup(err);return}
    if(r===null)return uncertain();
    const plan=data.items.find(item=>item.id===pending.body.model_id);
    const valid=matchesApplication(r)&&(answer?
      (['pending','unconfirmed'].includes(r.status)||
       (r.status==='settled'&&Number.isSafeInteger(r.actual)&&r.actual>=0&&r.unit===plan?.unit&&
        (r.duplicate===true||typeof r.output==='string'))):
      (['reserved','settled'].includes(r.status)&&Number.isSafeInteger(r.reserved)&&r.reserved>0));
    if(!valid)return lookup();
    show(r);
  }
  function start(kind,v){
    if(pending||recovering)return;
    const ids=store.ids();
    if(!continuing&&ids.length)return resume(ids);
    const operation_id=continuing||apiToken();
    pending={kind,body:{...v,operation_id},saved:store.remember(operation_id),restored:!!continuing};
    continuing='';
    recovery.hidden=true;
    lock(true);return submit();
  }
  let registered;
  listen(root,{
    filter(){ctx.go('models/ledger/'+(open||usage?'all':'open')+'/0')},
    latest(){navigate()},
    prev(){navigate('after/'+data.previous_after)},
    next(){navigate('before/'+data.next_before)},
    resume(b){return resume([b.dataset.id])},
    acknowledge(b){
      store.forget(b.dataset.id);
      const ids=store.ids();
      if(ids.length)return resume(ids);
      recovery.hidden=true;recovering=false;lock(false);
    },
    continue(b){
      continuing=b.dataset.id;recovering=false;lock(false);
      recovery.innerHTML=tip('本次会沿用操作号 '+h(continuing.slice(0,8))+'，请重新填写原申请。');
    },
    reload(){location.reload()},
    lookup(){return lookup()},
    retry(){return submit()},
    reset(){continuing=pending?.body.operation_id||'';pending=null;lock(false);panel.innerHTML=tip(answer?'再次执行会单独计量。':'请重新预检。')},
    async toggle(b){
      const p=data.items.find(x=>x.id===b.dataset.id);
      await post(ctx,'/models/'+encodeURIComponent(p.id)+'/status',{active:!p.active});
      ctx.toast('绑定状态已更新。'); ctx.refresh();
    },
    async register(b,v){
      const status=form.querySelector('[data-registration-status]');
      if(!registered){
        const remote=v.adapter!=='rule';
        v.capabilities=[remote?v.feature:'claim'];delete v.feature;
        if(!remote){delete v.endpoint;delete v.credential_ref}
        if(v.unit!=='cents')delete v.max_cents_per_call;
        v.terms_confirmed=!!v.terms_confirmed;
        if(v.expires_at)v.expires_at=new Date(v.expires_at).toISOString();
        // Preserve the submitted snapshot across a lost response. Only a
        // definitive rejection allows the same button to perform another POST.
        const frozen=[...root.querySelectorAll('.model-studio :enabled,#cap-register :enabled')];
        frozen.forEach(el=>{el.disabled=true});
        let saved;
        try{
          saved=await ctx.api(base+'/models',{method:'POST',body:v,signal:AbortSignal.timeout(15000)});
        }catch(error){
          if(error.status>=400&&error.status<500&&error.status!==408){
            frozen.forEach(el=>{el.disabled=false});
            throw error;
          }
        }
        if(!form.isConnected)return;
        const preview=root.querySelector('[data-model-preview] .cap-header b');
        if(preview)preview.textContent='本次提交 · 登记结果待核对';
        const local=root.querySelector('[data-local-result]');
        if(local)local.hidden=true;
        if(!/^model[\w-]{20}$/.test(saved?.id)){
          status.textContent='未取得登记凭证。请先查看当前资源，核对这次登记是否已写入，勿重复保存。';
          status.hidden=false;
          b.dataset.cap='reviewRegistrations';
          b.textContent='查看当前资源';
          b.disabled=false;
          b.focus();
          return;
        }
        registered={id:saved.id,plan:publicRegistration(v)};
        b.textContent='核对登记结果';
      }
      const {id,plan}=registered;
      status.textContent='正在核对登记结果，只读取原方案…';
      status.hidden=false;
      const signal=AbortSignal.timeout(15000);
      try{
        const plans=await ctx.api(base+'/models',{signal});
        await confirmWorkspaceReader(ctx.api,user,signal);
        if(!form.isConnected)return;
        if(!matchesRegistration(plans.items,id,plan))throw Error();
      }catch{
        if(!form.isConnected)return;
        const cost=plan.unit==='cents'?' · 单次上限 '+plan.max_cents_per_call+' 分':'';
        status.textContent='登记结果待核对。请只重查原方案，勿重复保存。'+plan.name+' · '+plan.model+
          ' · 版本 '+plan.revision+cost+' · 方案 '+id;
        b.dataset.registrationRetry='';
        b.disabled=false;
        b.focus();
        return;
      }
      ctx.toast('资源已登记。');ctx.go('models');
    },
    reviewRegistrations(){ctx.go('models')},
    async check(_,v){
      request=v;
      const result=await post(ctx,'/models/check',v);
      if(request!==v)return;
      verdict.innerHTML=`<div class="row">${badge(result.available.length+' 项通过 / '+result.items.length+' 项',result.available.length?'good':'warn')}</div>`+result.items.map(p=>
        `<div class="cap-inset cap-stack"><div class="cap-header"><b>${h(p.name)}</b>${badge(p.eligible?'通过预检':'不可用',p.eligible?'good':'warn')}</div>
        <small>${h(p.model)} · 版本 ${h(p.revision)} · ${h(planTerms(p))}</small>
        <span>最多 ${format(p.calls)} 次调用 · 需 ${format(p.required)} ${units[p.unit]}</span><small>可用 ${format(p.available)} ${units[p.unit]}</small>
        ${p.reasons.length?tip(h(p.reasons.join(' ')),true):fde?'<div>'+button('预留额度','reserve',false,'data-id="'+h(p.id)+'"')+'</div>':''}</div>`).join('');
    },
    async reserve(b){
      if(!request)throw Error('请重新预检。');
      return start('reserve',{...request,model_id:b.dataset.id});
    },
    async settle(b,v){
      // The acknowledgement alone cannot establish the amount or the current reader.
      const status=b.closest('tr').querySelector('.badge');
      const previous=status.textContent, label=b.textContent;
      status.textContent='提交中';
      status.dataset.pending='';
      b.textContent='正在提交…';
      b.form.elements.actual.disabled=true;
      let conflict='';
      try{await send('settle',v)}
      catch(err){
        // A different desk may have settled the reservation since this page loaded.
        if(err.status===409)conflict=err.message||'结算冲突。';
        else if(err.status>=400&&err.status<500&&err.status!==408){
          status.textContent=previous;
          delete status.dataset.pending;
          b.textContent=label;
          b.form.elements.actual.disabled=false;
          throw err;
        }
      }
      if(!b.isConnected)return;
      settlements.set(b,{...v,conflict});
      b.dataset.cap='verifySettlement';
      return verifySettlement(b);
    },
    verifySettlement,
    async infer(_,v){return start('infer',await readMedia(testForm,v))}
  });
  if(store)await resume(store.ids());
}
