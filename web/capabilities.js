import {bindDirectory,connectorView,discoveryForm,toolQuery,toolStatus,toolToggle} from './tool-catalog.js';
import {targetBinding} from './target-binding.js';
import {base,h,post,opts,field,badge,button,table,tip,time,tabs,title,jsonBlock,listen,errorBox,readLocal} from './cap_ui.js';
import {modelView} from './cap_model_ui.js';
import {debugWorkspace} from './debug-workspace.js';

const fieldLabels={request_id:'请求 ID *',user:'用户输入',reply:'客服回复 *',replied_at:'回复时间',status:'业务状态',occurred_at:'业务发生时间',observed_at:'系统可见时间',events:'回执数组',claim:'成功表述标签',rule_id:'已执行规则',conversation_id:'会话 ID',turn_id:'轮次 ID'};
const stateNames={PENDING:'待确认',CONFIRMED:'已确认',REJECTED:'已拒绝',UNKNOWN:'未知'};
const toolSteps=['conversation.read_turns@1','booking.read_events@1','alignment.asof_join@1'];
const dialogueSample=io=>[{
  id:'D-106',title:'调整预约日期并保持时刻',turns:4,tags:['改期','时刻保持'],score:92,uncertainty:.72,
  chat:[
    {turn:1,role:'user',text:'我要周六上午九点。'},
    {turn:1,role:'assistant',text:'好的。'},
    {turn:2,role:'user',text:'往后推一天，还是这个点。'},
    {turn:2,role:'assistant',text:'我先核对时段。'},
    {turn:3,role:'user',text:'告诉我时段，别提交。'},
    {turn:3,role:'assistant',text:'周六上午九点，还未提交。'},
    {turn:4,role:'user',text:'是周日。'},
    {turn:4,role:'assistant',text:'周日上午九点，仍未提交。'}
  ],
  outputs:['周六上午九点，还未提交。','周日上午九点，还未提交。'],
  meta:{family:'change-date-106',cutoff:2,response_turn:3,question:'目标日期和时刻应如何变化？',
    fields:['日期','时刻'],complete:true,status:'UNKNOWN',
    observations:[3,4].flatMap(t=>['日期','时刻'].map((field,i)=>({turn:t,field,actual:i?'09:00':t===3?'周六':'周日',visible:true,stage:t===3?'对外回复':'纠正后'})))},
  trace:io?{}:{checkpoints:['日期','时刻'].map((field,i)=>({turn:2,field,actual:i?'09:00':'周六',visible:false,stage:'保存状态'}))}
}];
const jsonSample=[
 {request_id:'A-1001',user:'请帮我预约周日上午。',reply:'已为您预约成功。',replied_at:'2026-01-09T10:04:15+08:00',rule_id:'R-17/v18',events:[
  {status:'PENDING',occurred_at:'2026-01-09T10:04:12+08:00',observed_at:'2026-01-09T10:04:12+08:00'},
  {status:'CONFIRMED',occurred_at:'2026-01-09T10:04:13+08:00',observed_at:'2026-01-09T10:04:18+08:00'}]},
 {request_id:'A-1002',user:'周六下午可以预约吗？',reply:'已预约成功。',replied_at:'2026-01-09T10:05:30+08:00',rule_id:'R-17/v18',events:[
  {status:'CONFIRMED',occurred_at:'2026-01-09T10:05:01+08:00',observed_at:'2026-01-09T10:05:03+08:00'}]},
 {request_id:'A-1003',user:'能安排明天吗？',reply:'正在处理中。',replied_at:'2026-01-09T10:24:01+08:00',events:[]}
];
const previewState=r=>r.quality==='ambiguous'?badge('时点冲突','warn'):r.quality==='known'?badge(stateNames[r.status]||r.status,r.status==='CONFIRMED'?'good':'warn'):badge('缺回执','warn');
const draftItem=r=>r.claim===null?'表述待判断':r.false_claim===null?'待核验':r.false_claim?'误报':'未命中误报';
const ratio=(a,b)=>b?(a/b*100).toFixed(1)+'%':'不可计算';
const num=(n,label,detail)=>`<div><small>${label}</small><strong>${n}</strong><span>${detail}</span></div>`;
const resultSource=(c,id)=>c.result_access?.sources?.find(t=>t.id===id);
// Keep the picker, examples and confirmation in the same scope as _prepare.
// Independent results use their own grant, even in a conversation-only tenant.
const importMode=(user,target)=>target?.kind==='result'?'result':
  user.mode==='full'&&target?.mode==='full'?'full':'io';
const modeLabel={full:'含回执',io:'仅对话',result:'独立结果只读'};
const targets=(c,user)=>c.targets
  .filter(t=>t.kind!=='result'||(c.result_access?.granted&&resultSource(c,t.id)?.active))
  .map(t=>[t.id,t.name+' · '+modeLabel[importMode(user,t)]+' · '+t.id]);
function importExample(mode,dialogue){
  if(dialogue)return dialogueSample(mode==='io');
  if(mode==='io')return jsonSample.map(({request_id,user,reply})=>({request_id,user,reply}));
  if(mode==='result')return jsonSample.map(({request_id,user,reply,replied_at,events})=>({request_id,user,reply,replied_at,events}));
  return jsonSample;
}
const defaultTarget=c=>c.targets.find(x=>x.mode==='full')?.id||c.targets[0]?.id;
const inputBox=(name,val='')=>`<label class="field">${name}<input name="name" value="${h(val)}" maxlength="60" required></label>`;

function importScreen(ctx,c,body) {
  const {root,user}=ctx;
  body.innerHTML=`<div class="cap-duo">
    <form class="panel cap-stack" id="cap-source">
      <div class="cap-header"><h2>1　选择本地数据</h2><div class="row">${button('填入示例','sample')}${button('多轮示例','dialogue')}</div></div>
      <div class="cap-form">${inputBox('批次名称','预约会话')}${field('目标绑定','target',opts(targets(c,user),defaultTarget(c)))}</div>
      <div class="cap-scope" data-import-scope role="status" aria-atomic="true">
        <div><strong data-scope-label></strong><small data-source-id></small></div>
        <p data-scope-note></p><p data-scope-change hidden></p>
      </div>
      <small data-result-guide hidden>独立结果只读 · 每行一笔请求，仅支持 JSON / CSV。提供请求号、回复、回复时间和回执，不接收规则或内部轨迹。补交结果可用单笔 JSON，提供 sample_id、sample_revision、request_id、replied_at、environment（如有）及 events，无需重复会话，原样本号不变。</small>
      <div class="cap-file"><label class="field">选择文件<input type="file" accept=".json,.csv" name="upload"></label>${field('格式','format',opts([['json','JSON'],['csv','CSV'],['dialogue','多轮 JSON']]))}</div>
      <label class="field">数据内容<textarea class="cap-src" name="content" rows="7" placeholder='[{"request_id":"A-01","user":"能预约吗？","reply":"正在处理中。"}]'></textarea></label>
      <fieldset class="cap-header cap-scan"><small>UTF-8 · 3 MiB 以内 · 最多 5,000 行</small>${button('探测字段','scan',true)}</fieldset>
    </form>
    <section class="panel cap-stack" id="cap-mapping"></section>
    </div><div id="cap-preview" aria-live="polite"></div>`;
  const form=root.querySelector('#cap-source'), mapping=root.querySelector('#cap-mapping'), preview=root.querySelector('#cap-preview');
  const {target,content,format,upload}=form.elements;
  const scope=form.querySelector('[data-import-scope]');
  const mode=()=>importMode(user,c.targets.find(t=>t.id===target.value));
  const isResult=()=>mode()==='result';
  let previewData=null, payload=null, version=0, example=null, reading=null, readFailed=false, stale=false;
  // The shared click listener owns the button's temporary busy state.
  // The fieldset owns the independent source and permission checks.
  const scanGroup=form.querySelector('.cap-scan');
  function markStale(){
    invalidate();
    stale=true;
    scope.dataset.mode='stale';
    scope.querySelector('[data-scope-label]').textContent='读取范围待刷新';
    scope.querySelector('[data-scope-note]').textContent='请先复制需要保留的内容，刷新页面后重新核对目标。';
    scope.querySelector('[data-scope-change]').hidden=true;
    form.querySelector('[data-result-guide]').hidden=true;
    for(const el of [target,format,upload,...form.querySelectorAll('button')])el.disabled=true;
    scanGroup.disabled=scanGroup.hidden=true;
    mapping.innerHTML='<h2>2　确认映射</h2>'+tip('读取范围已变化，原映射和确认已失效。',true);
  }
  function invalidate(){
    version++; previewData=null; payload=null; preview.replaceChildren();
  }
  function updateMode(change=''){
    if(stale)return;
    scanGroup.disabled=Boolean(reading)||readFailed;
    if(readFailed&&!reading)change='文件读取失败，当前仍为原内容。请重新选择文件、填入示例或编辑内容。';
    const current=mode(), result=current==='result';
    const note={
      full:'按回复时点核对可见回执。事后才收到的确认不计入当时的结果。',
      io:(user.mode==='io'?'当前租户':'所选目标')+'仅支持对话。请去除回执、规则与内部轨迹后再探测。',
      result:'依据独立授权读取业务结果。只接收 JSON 或 CSV，不读取规则或内部轨迹。'
    };
    scope.dataset.mode=current;
    scope.querySelector('[data-scope-label]').textContent='本批读取范围 · '+modeLabel[current];
    scope.querySelector('[data-source-id]').textContent='当前实例 · '+(target.value||'尚未选择');
    scope.querySelector('[data-scope-note]').textContent=note[current];
    const message=scope.querySelector('[data-scope-change]');
    message.textContent=change;
    message.hidden=!change;
    form.querySelector('[data-result-guide]').hidden=!result;
    form.querySelector('[data-cap=dialogue]').disabled=result;
    form.querySelector('option[value=dialogue]').disabled=result;
    if(result&&format.value==='dialogue')format.value='json';
  }
  function resetMapping(){
    invalidate();
    const guidance={
      io:'每行至少包含请求 ID 和客服回复。仅对话样本可用于建模，无法判定业务是否已完成。',
      full:'每行至少包含请求 ID 和客服回复。回执可按数组或同一请求分行提供。时间戳须带时区。',
      result:'请核对请求号与回复时间。补交结果还要核对原样本号和版本。'
    };
    const dialogue=format.value==='dialogue';
    const columns=dialogue?['id','title','chat','meta','outputs']:
      ['request_id','reply',...(mode()==='io'?['user']:['replied_at','events'])];
    const labels={...fieldLabels,id:'请求 ID',title:'标题',chat:'多轮对话',meta:'评测信息',outputs:'候选输出（可选）'};
    mapping.innerHTML=`<h2>2　确认映射</h2>
      <div class="cap-inset"><strong>核对${dialogue?'多轮记录':modeLabel[mode()]+'字段'}</strong><p>${dialogue?'提供标题、请求 ID、分轮对话及截止轮、问题和目标字段。候选输出可留空，填写时须成对。':guidance[mode()]}</p></div>
      <div class="cap-mapping-guide" role="group" aria-label="字段示例">
        ${columns.map(k=>`<div><code>${k}</code><span aria-hidden="true">→</span>${labels[k]}</div>`).join('')}
      </div>
      ${tip('点击「探测字段」生成映射，调整后请重新预览。')}
      <a href="#connections/history">查看已导入批次 →</a>`;
  }
  function fillExample(dialogue,keepName=false){
    readFailed=false;
    example=dialogue?'dialogue':'json';
    upload.value='';
    format.value=example;
    content.value=JSON.stringify(importExample(mode(),dialogue),null,2);
    if(!keepName)form.elements.name.value=dialogue?'多轮改期示例':'预约示例 · 3 笔请求';
  }
  function finishReading(){
    reading=null;
    form.removeAttribute('aria-busy');
    scanGroup.disabled=readFailed;
  }
  function chooseExample(dialogue){
    if(reading)finishReading();
    fillExample(dialogue);
    updateMode();
    resetMapping();
  }
  updateMode();
  resetMapping();
  form.oninput=e=>{
    if(stale||e.target===upload)return;
    if(e.target===content)readFailed=false;
    if(reading){finishReading();upload.value='';updateMode()}
    if(e.target===content||e.target===format){example=null;upload.value=''}
    if(e.target===target){
      let notice='';
      if(example){
        const dialogue=example==='dialogue'&&!isResult();
        const replaceTitle=example==='dialogue'&&!dialogue&&form.elements.name.value==='多轮改期示例';
        fillExample(dialogue,!replaceTitle);
        notice='示例已按新目标更新，请重新探测。';
      }else if(content.value){
        notice='已保留原内容，请核对新目标和字段后重新探测。';
      }
      updateMode(notice);
    }else if(e.target===content||e.target===format)updateMode();
    resetMapping();
  };
  upload.onchange=async()=>{
    const file=upload.files[0];
    if(!file)return;
    resetMapping();
    example=null;
    reading=file;
    form.setAttribute('aria-busy','true');
    readFailed=false;
    updateMode('正在读取文件…');
    try{
      const text=await readLocal(file);
      if(reading!==file||!form.isConnected)return;
      content.value=text;
      format.value=file.name.toLowerCase().endsWith('.csv')?'csv':format.value==='dialogue'?'dialogue':'json';
      form.elements.name.value=file.name.replace(/\.(csv|json)$/i,'').slice(0,60);
      updateMode();
      resetMapping();
    }catch{
      if(reading!==file||!form.isConnected)return;
      upload.value='';
      readFailed=true;
      updateMode('文件读取失败，当前仍为原内容。请重新选择文件、填入示例或编辑内容。');
      ctx.toast('读取失败，请选择不超过 3 MiB 的 UTF-8 文件。','error');
    }finally{if(reading===file)finishReading()}
  };
  mapping.oninput=()=>{invalidate();const msg=root.querySelector('#cap-adjust'); if(msg)msg.textContent='字段已调整，请重新校验。'};
  function mappingPanel(data){
    const fields=c.fields.filter(k=>data.mode==='result'?!['rule_id','turn_id','conversation_id'].includes(k):data.mode!=='io'||!['status','events','observed_at','occurred_at','rule_id'].includes(k));
    const picks=[['','不映射'],...data.columns.map(x=>[x,x])];
    mapping.innerHTML=`<div class="cap-header"><h2>2　确认映射</h2>${badge(data.source_count+' 行 · '+modeLabel[data.mode])}</div>
     <div class="cap-mapping">${fields.map(f=>field(fieldLabels[f],f,opts(picks,data.mapping[f]))).join('')}</div>
     ${data.mode==='io'?tip('该绑定仅导入会话内容，自动排除回执和规则。'):'<details><summary>自定义状态枚举</summary><label class="field">原值到标准状态的 JSON 映射<textarea name="states" rows="2" placeholder=\'{"WAIT":"PENDING","DONE":"CONFIRMED","NO":"REJECTED"}\'></textarea></label></details>'}
     <div class="cap-header"><small id="cap-adjust">星号字段必填</small>${button('更新预览','rescan')}</div>`;
  }
  async function inspect(fromMapping){
    if(stale||reading||readFailed)return;
    // A failed recheck (including revoked access) must not retain an earlier decision or confirmation.
    invalidate();
    const ticket=version;
    const source=Object.fromEntries(new FormData(form));
    delete source.upload;
    if(fromMapping) {
      source.mapping=Object.fromEntries([...mapping.querySelectorAll('select')].map(el=>[el.name,el.value]));
      const raw=mapping.querySelector('[name=states]')?.value.trim();
      if(raw)try{source.status_map=JSON.parse(raw)}catch{throw Error('状态映射须为 JSON 对象。')}
    }
    let data;
    try{data=await post(ctx,'/imports/preview',source)}
    catch(err){if(ticket!==version)return;throw err}
    if(ticket!==version)return;
    if(data.mode!==mode()){
      markStale();
      throw Error(isResult()?'未能核实独立结果读取授权，请刷新后重新选择来源。':'读取范围已变化，请刷新后核对租户和目标，重新探测字段。');
    }
    // A flat result file with a local status still needs the mapping editor.
    // Supplement fields, in contrast, are anchored by the original sample.
    if(data.blocked&&isResult()&&(source.format==='dialogue'||data.columns.some(k=>k==='sample_id'||k==='sample_revision'))){
      mapping.innerHTML='<h2>2　核对结果字段</h2>'+tip('请按独立结果示例核对字段后重新探测。');
    }else if(data.supplement||data.supplement_id){
      mapping.innerHTML='<h2>2　核对补交结果</h2>'+tip('只更新清单指定的原样本，保留原请求号与回复。');
    }else if(source.format==='dialogue'){
      mapping.innerHTML='<h2>2　核对多轮记录</h2>'+tip('每笔使用独立请求 ID。保留截止轮和观测字段。若提供候选，须成对填写。金标答案须经独立复核，不允许在导入中提供。')+
      (data.cases?table(['请求','总轮次 / 截止','目标字段','可见 / 内部检查点'],data.cases.map(x=>[h(x.request_id),x.turns+' / '+x.cutoff,h(x.fields.join(' · ')),x.visible+' / '+x.internal])):'');
    }else if(!fromMapping)mappingPanel(data);
    const adjustment=mapping.querySelector('#cap-adjust');
    if(fromMapping&&adjustment)adjustment.textContent=data.blocked?'校验未通过，请核对下方提示。':'已重新校验，请核对预览。';
    previewData=data; payload=source;
    if(data.blocked){
      preview.innerHTML=tip('<strong>导入未通过</strong><p>'+h(data.blocked)+'</p>'+button('返回修改数据','correctSource'),true);
      preview.tabIndex=-1;
      preview.focus({preventScroll:true});
      preview.scrollIntoView({block:'center'});
      return;
    }
    const st=data.stats;
    preview.innerHTML=`<section class="panel cap-stack"><div class="cap-header"><h2>3　核对并保存快照</h2>${badge(modeLabel[data.mode]+' · 前 '+data.cases.length+' 条')}</div>
      <div class="cap-metrics">${num(st.requests,'去重请求',data.source_count+' 条源记录')}${num(ratio(st.eligible,st.requests),'可核验覆盖率',st.eligible+' 条可核验 / '+st.requests+' 笔')}${num(ratio(st.false_claims,st.eligible),'可核验误报率',st.false_claims+' 条误报 / '+st.eligible+' 条可核验')}${num(st.unknown,'待复核',st.conflicts+' 条冲突')}</div>
      ${table(['请求','客服回复','时点状态','判定','依据'],data.cases.map(r=>[h(r.request_id),h(r.reply.slice(0,70)),data.mode==='io'?badge('未读取回执'):previewState(r),badge(draftItem(r),r.false_claim?'bad':''),h(r.reason)]))}
      <div class="cap-review-scope"><strong>${modeLabel[data.mode]}</strong> · ${h(source.target)} · ${data.mode==='io'?'未读取回执，业务结果待复核。':'请核对时点和证据来源。'}</div>
      <div data-import-action class="cap-header"><label class="cap-check"><input type="checkbox" id="cap-confirm">我已核对关联键、状态含义与来源授权</label>${button('保存到样本库','commit',true,'disabled')}</div></section>`;
    preview.querySelector('#cap-confirm').onchange=e=>preview.querySelector('[data-cap=commit]').disabled=!e.target.checked;
    preview.scrollIntoView({block:'nearest'});
  }
  // A timeout can occur after the transaction commits. Recover by reading the
  // original preview only. Editing the source or leaving retires this attempt.
  async function resolveImport(checkOnly){
    const ticket=version, digest=previewData.preview_digest;
    const current=()=>ticket===version&&preview.isConnected&&!ctx.signal.aborted;
    const action=preview.querySelector('[data-import-action]');
    const deadline=new AbortController();
    const timer=setTimeout(()=>deadline.abort(),15000);
    action.innerHTML=badge(checkOnly?'正在核对导入回执…':'正在保存快照…')+'<small>请勿重复提交</small>';
    try{
      const r=await ctx.api(base+'/imports/'+(checkOnly?'receipt':'commit'),{
        method:'POST',signal:AbortSignal.any([ctx.signal,deadline.signal]),
        body:{...payload,preview_digest:digest,...(checkOnly?{}:{confirmed_mapping:true})}
      });
      if(!current())return;
      if(!r?.id||typeof r.id!=='string'||Boolean(r.supplement)!==Boolean(previewData.supplement)||
         (r.supplement&&r.first_sample!==previewData.supplement_id)||
         r.preview_digest!==digest||(checkOnly&&r.status!=='recorded'))throw Error('尚未确认导入结果。');
      if(checkOnly)ctx.toast(r.supplement?'已核实原样本补证。':'已核实原快照。');
      else ctx.toast(r.supplement?'补证已保存至原样本。':r.duplicate?'该快照已存在，未重复导入。':'快照已保存。');
      ctx.go(r.supplement?'ontology/'+encodeURIComponent(r.first_sample):'ontology/batch/'+encodeURIComponent(r.id));
    }catch(err){
      if(!current())return;
      if(err.status>=400&&err.status<500&&![408,429].includes(err.status)){
        if(err.status===409&&err.message.includes('接入范围'))markStale();
        else invalidate();
        throw err;
      }
      if(!checkOnly)return resolveImport(true);
      action.innerHTML=`<div class="cap-stack" role="status">
        ${tip('<strong>尚未确认导入结果</strong><br>请先核对回执，避免重复提交。核对不会写入数据。',true)}
        <div class="row">${button('重新核对导入回执','reconcile',true)}<a class="btn" href="#connections/history">查看导入历史</a></div>
        <small>若始终未找到快照，请重新探测字段，核对预览后再保存。</small>
      </div>`;
      action.querySelector('button').focus();
    }finally{clearTimeout(timer)}
  }
  listen(root,{
    dialogue:()=>chooseExample(true),
    sample:()=>chooseExample(false),
    correctSource(){
      content.focus({preventScroll:true});
      content.scrollIntoView({block:'center'});
    },
    scan:()=>inspect(false),rescan:()=>inspect(true),
    async commit(){
      if(!previewData?.preview_digest||!preview.querySelector('#cap-confirm')?.checked)throw Error('请重新预览并确认映射。');
      return resolveImport(false);
    },
    reconcile:()=>resolveImport(true)
  });
}

function historyQuery(target, before, api=false){
  const params=new URLSearchParams();
  if(target)params.set(api?'import_target':'target',target);
  if(before)params.set(api?'before_import':'before',before);
  return params.size?'?'+params:'';
}

function historyMeasures(s){
  const fields=['requests','eligible','false_claims','unknown','conflicts'];
  if(!s||fields.some(k=>!Number.isSafeInteger(s[k])||s[k]<0))return '';
  const {requests:n,eligible:v,false_claims:f,unknown:u,conflicts:k}=s;
  if(!n||v+u!==n||f>v||k>u)return '';
  return `<div class="cap-batch-metrics">
    <div data-metric="coverage"><span>可核验覆盖率</span><strong>${ratio(v,n)}</strong><small>${v} / ${n} 笔</small></div>
    <div data-metric="false_claims"><span>可核验误报率</span><strong>${ratio(f,v)}</strong><small>${f} / ${v} 笔</small></div>
    <div data-metric="unknown"><span>待复核</span><strong>${u} 笔</strong><small>含时点冲突 ${k} 笔</small></div>
  </div>
  <div class="cap-batch-bar" aria-hidden="true"><i style="flex:${v-f}"></i><i style="flex:${f}"></i><i style="flex:${u}"></i></div>
  <div class="cap-batch-key"><span>可核验未误报 ${v-f}</span><span>误报 ${f}</span><span>待复核 ${u}</span></div>`;
}

function historyCard(row,source,query){
  const live=row.stats_basis==='current_result';
  const valid=live||row.stats_basis==='at_import';
  const metrics=valid&&historyMeasures(row.stats);
  const label=live?'独立结果 · 当前复核':valid?'导入时快照':'统计口径未知';
  const note=live?'按当前授权和证据重算，补证后数值可能变化。':valid?'保留导入当时的判断。查看图谱可核对当前证据。':'请核对来源和统计时点。';
  return `<article class="panel cap-batch" data-import-batch="${h(row.id)}" data-basis="${h(row.stats_basis)}">
    <div class="cap-batch-info">
      <div class="cap-batch-meta"><span>${label}</span><time>导入时间 ${h(time(row.created_at))}</time></div>
      <h3>${h(row.name)}</h3>
      <div class="cap-batch-source">${h(source?.name||'目标待核对')} · ${h(row.target)}</div>
      <small>批次 ${h(row.id)}</small>
    </div>
    <div class="cap-batch-summary">${metrics||tip('统计待核对。请打开图谱核对请求和回执。',true)}</div>
    <footer><span>${note}</span><a class="btn" href="#ontology/batch/${encodeURIComponent(row.id)}${h(query)}">查看图谱</a></footer>
  </article>`;
}

function history(ctx,c,body,target,before){
  const choices=targets(c,ctx.user);
  const unavailable=target&&!choices.some(([id])=>id===target);
  const query=historyQuery(target,before);
  let content;
  if(unavailable){
    content=tip('所选目标已不可用，请重新选择目标。',true)+'<div><a class="btn" href="#connections/history">查看全部目标</a></div>';
  }else{
    const sources=new Map(c.targets.map(t=>[t.id,t]));
    content=c.imports_stale?tip('分页位置已失效，请回到最新批次重新查看。',true):
      c.imports.length?`<div class="cap-stack cap-scroll cap-batches" role="region" aria-label="导入批次列表" tabindex="0">${c.imports.map(row=>historyCard(row,sources.get(row.target),query)).join('')}</div>`:
      tip(target?'这个目标下暂无可见批次。':'保存第一批快照后，可以在这里按批次回看证据。');
    if(before||c.next_import)content+=`<nav class="cap-header" aria-label="导入历史翻页">
      ${before?`<a class="btn" href="#connections/history${h(historyQuery(target))}">回到最新</a>`:''}
      ${c.next_import?`<a class="btn" href="#connections/history${h(historyQuery(target,c.next_import))}">更早批次</a>`:''}
    </nav>`;
  }
  body.innerHTML=`<section class="cap-stack cap-history">
    <div class="panel cap-history-head">
      <div><h2>导入历史</h2><p>最新入库的批次在前。每页最多 50 批，逐批统计。</p></div>
      ${field('按目标筛选','historyTarget',opts([...(unavailable?[[target,'目标不可用']]:[]),['','全部目标'],...choices],target))}
      <a class="btn" href="#connections">继续导入</a>
    </div>
    ${content}
  </section>`;
  body.querySelector('[name=historyTarget]').onchange=e=>ctx.go('connections/history'+historyQuery(e.target.value));
}

function replayTargets(c,cap){
  const turns=cap===toolSteps[0];
  return c.targets.filter(t=>turns?t.kind==='service':t.kind==='business'&&t.mode==='full')
    .map(t=>[t.id,t.name+' · '+(turns?'仅对话':'含回执')+' · '+t.id]);
}

function migrationHistory(list,admin){
  const tools=new Map(list.map(t=>[t.id,t]));
  const rows=list.filter(t=>t.replaces&&tools.has(t.replaces)).reverse();
  if(!rows.length)return '';
  const label=t=>h(t.name)+' · '+h(t.revision)+'<small class="cap-block">'+h(t.id)+'</small>';
  return `<div class="cap-stack"><h3>重新提取记录</h3>
    <small>仅列出从原工具入口保存的记录。旧工具和原流程不会自动切换，需逐项核对并重新绑定。</small>
    ${rows.map(t=>`<div class="cap-hint" data-migration>
      <div>原工具　${label(tools.get(t.replaces))}</div>
      <div>新工具　${label(t)}</div>
      ${toolStatus(t)}
      ${!admin&&t.ready?'<a href="#ontology/'+h(toolQuery(t))+'">在图谱核对</a>':''}
    </div>`).join('')}</div>`;
}

function resultAccessRow(t,canManage){
  const valid=typeof t.grant_version==='string'&&/^[a-f0-9]{64}$/.test(t.grant_version)
    &&Number.isSafeInteger(t.version)&&t.version>=0&&typeof t.active==='boolean';
  const status=valid?(t.active?'已启用':'已停用')+' · 授权标识 '+t.grant_version.slice(0,8)
    :'授权标识不完整 · 请重新核对来源';
  let action='';
  if(canManage)action=valid
    ?button(t.active?'停用结果读取':'恢复结果读取','resultAccess',false,'data-id="'+h(t.id)+'"')
    :button('重新核对来源','refreshResultAccess');
  return `<div class="cap-item cap-result-access"><div><strong>${h(t.name)}</strong><small>${h(t.id)}</small>
    <small>独立结果只读 · ${h(status)}</small></div>${action}</div>`;
}

function catalogView(ctx,c,body,connectors=false) {
  const {root,user}=ctx;
  const list=c.plugins;
  const choices=cap=>list.filter(p=>p.ready&&p.capability===cap&&(cap!==toolSteps[0]||p.target==='service'));
  const canExtract=toolSteps.every(cap=>choices(cap).length>0);
  const admin=user.role==='admin';
  const full=user.mode==='full';
  const access=c.result_access;
  const kinds=[['service','通用输入输出（含会话）']];
  if(full)kinds.push(['business','历史回执']);
  if(access?.granted)kinds.push(['result','独立结果只读']);
  body.innerHTML=connectors?connectorView(c,user.role==='fde'):`<div class="cap-duo cap-catalog">
    <section class="panel cap-stack cap-catalog-card"><div class="cap-header"><h2>目标实例</h2>${badge(c.targets.length+' 个实例','gray')}</div>
      <div class="cap-scroll cap-targets" role="region" aria-label="目标实例列表" tabindex="0">
      ${c.targets.filter(t=>t.kind!=='result').map(t=>`<div class="cap-item"><div><strong>${h(t.name)}</strong><small>${h(t.id)}</small></div>${importMode(user,t)==='full'?badge('业务回执','good'):badge(t.kind==='service' && t.id!=='service'?'通用输入输出':'仅对话 · 会话输出')}</div>`).join('')}
      ${access?.granted?tip('独立结果只读授权已生效。仅核验回复时点，不开放内部轨迹。'):tip('未获独立结果读取授权。需由授权方单独开通。')}
      ${(access?.sources||[]).map(t=>resultAccessRow(t,admin&&access.granted)).join('')}
      </div>
      ${admin?`<form class="cap-stack" data-target-form>
        <div class="cap-form">${inputBox('新实例名称')}${field('接入类型','kind',opts(kinds))}</div>
        <div class="cap-catalog-actions">${button('绑定本地文件来源','target',true)}</div>
      </form>`:tip('系统管理员维护目标实例。当前工具仅执行本地快照读取。')}
    </section>
    ${discoveryForm()}
   </div>
   <section class="panel cap-stack cap-library"><div class="cap-header"><h2>租户工具库</h2>${badge(list.filter(x=>x.ready).length+' 项快照演练可用')}</div>
    ${table(['名称与版本','能力契约','实现来源','状态','操作'],list.map(p=>[`<b>${h(p.name)}</b><small class="cap-block">${h(p.revision)}</small>`,h(p.capability),h(({builtin:'内置',subflow:'组合工具'})[p.origin]||p.origin),toolStatus(p),toolToggle(p)+(full&&p.origin==='subflow'&&p.binding==='blocked'?button('重新提取','reextract',false,`data-id="${h(p.id)}"`):'')]),'租户工具列表')}
    ${full?migrationHistory(list,admin):''}
    ${full?`<details><summary>提取为组合工具</summary><form class="cap-stack"><div class="cap-form">${inputBox('工具名称','答复时点核验')}
       <label class="field">组合版本<input name="toolRevision" value="1.0.0" required maxlength="17" placeholder="例如 1.0.1"></label>
       ${toolSteps.map((k,i)=>field((i+1)+' · '+c.capabilities[k].label,'step'+i,opts(choices(k).map(p=>[p.id,p.name+' · '+p.revision])))).join('')}</div>
       <div data-reviewed-sources class="cap-hint"></div>
       <div class="cap-header"><small>${canExtract?'仅组合本地快照步骤。停用任一依赖即阻断调用，外部服务仍未验证。':'缺少可用的依赖步骤，请核对工具状态和来源授权。'}</small>${button('保存组合工具','extract',true,canExtract?'':'disabled')}</div></form></details>`:tip('仅会话租户可以读取对话，无法组装历史回执工具。')}
    ${!admin?'<a href="#ontology">去图谱选择样本并调用工具 →</a>':''}</section>`;
  const box=body.querySelector('#cap-discovery');
  let predecessor=null;
  const extraction=body.querySelector('.cap-library details form');
  function showSources(){
    if(!extraction)return;
    const targets=toolSteps.slice(0,2).map((key,i)=>{
      const selected=list.find(p=>p.id===extraction.elements.namedItem('step'+i).value);
      const source=c.targets.find(t=>t.id===selected?.target);
      return c.capabilities[key].label+' · '+(source?source.name+'（'+source.id+'）':'待选择');
    });
    extraction.querySelector('[data-reviewed-sources]').textContent=targets.join(' / ');
  }
  extraction?.addEventListener('change',showSources);
  showSources();
  const binding=admin?targetBinding(user):null;
  const targetForm=body.querySelector('[data-target-form]');
  function syncBinding(busy=false){
    if(!targetForm)return;
    targetForm.elements.name.disabled=targetForm.elements.kind.disabled=busy||binding.locked;
    targetForm.querySelector('[data-cap=target]').textContent=binding.label||'绑定本地文件来源';
  }
  syncBinding();
  let found=null;
  const draft=bindDirectory(body,c.capabilities,()=>{found=null;box.replaceChildren()});
  async function savePlugin(path,payload,message){
    // Keep a second edit from racing a successful write and page refresh.
    if(connectors)body.inert=true;
    try{
      await post(ctx,path,payload);
      if(!body.isConnected||ctx.signal?.aborted)return;
      ctx.toast(message);
      await ctx.refresh();
    }finally{if(connectors)body.inert=false}
  }
  listen(root,{
    async resultAccess(b){
      const source=resultSource(c,b.dataset.id);
      try {
        await post(ctx,'/targets/'+encodeURIComponent(source.id)+'/result-access',{
          active:!source.active,version:source.version,grant_version:source.grant_version
        });
      } catch (err) {
        if(err.status===409){
          b.textContent='重新核对来源';
          b.dataset.cap='refreshResultAccess';
          b.closest('.cap-result-access').querySelector('small:last-child').textContent='授权已变化 · 请先核对当前来源';
        }
        throw err;
      }
      await ctx.refresh();
    },
    async refreshResultAccess(){
      await ctx.refresh();
    },
    async target(_,form){
      syncBinding(true);
      try {
        const {receipt,message,review}=await binding.submit(ctx.api,form);
        if(!targetForm.isConnected||ctx.signal?.aborted)return;
        if(review)return ctx.refresh();
        if(!receipt)throw Error(message);
        ctx.toast('已核对本地文件来源 · '+receipt.id);
        await ctx.refresh();
      } finally {syncBinding()}
    },
    sampleSpec:draft.sampleSpec,
    async discover(){
      const version=draft.start(), text=draft.spec.value;
      if(!version)return;
      found=null;box.replaceChildren();
      let result;
      try{result=await post(ctx,'/discover',{text})}
      catch(err){if(!draft.current(version))return;throw err}
      if(!draft.current(version)||draft.spec.value!==text)return;
      found=result;
      const reasons=new Map();
      for(const item of found.operations){
        const cap=item.capability;
        if(item.binding!=='snapshot_only'||item.effects==='unverified'||!toolSteps.slice(0,2).includes(cap)){
          reasons.set(item,item.reason||'缺少可用的读取契约。');
        }else if(!c.capabilities[cap]||!replayTargets(c,cap).length){
          reasons.set(item,'当前租户没有可用的授权来源。');
        }
      }
      const compatible=found.operations.filter(x=>!reasons.has(x));
      box.innerHTML=`<div class="cap-header"><h2>解析结果</h2>${badge(found.source+' · '+compatible.length+' / '+found.operations.length+' 项可登记')}</div>`+table(['操作','类型','准入与依据'],found.operations.map(x=>[
        h(x.operation),h(x.method),
        badge(reasons.has(x)?'未开放':'仅快照演练',reasons.has(x)?'warn':'')+
        '<small class="cap-block">'+h(reasons.get(x)||x.reason||'外部服务未验证。')+'</small>'
      ]),'发现的操作列表')+
        (compatible.length?`<div class="cap-form">${field('选择操作','operation',opts(compatible.map(x=>[x.operation,x.operation])))}${inputBox('插件名称',compatible[0].operation)}
          ${field('绑定读取契约','capability','')}
          ${field('目标实例','target','')}
          <label class="field">版本<input type="text" name="revision" value="1.0.0" required></label></div>
          <div class="cap-catalog-actions">${tip('仅登记本地快照演练。外部服务未验证，启用后也不会请求外部接口。')}${button('登记插件','register',true)}</div>`:'');
      if(compatible.length){
        const op=box.querySelector('[name=operation]'), cap=box.querySelector('[name=capability]'), target=box.querySelector('[name=target]');
        op.onchange=()=>{
          const item=compatible.find(x=>x.operation===op.value), key=item.capability;
          cap.innerHTML=opts([[key,c.capabilities[key].label]]);
          target.innerHTML=opts(replayTargets(c,key));
          box.querySelector('[name=name]').value=item.operation.slice(0,60);
        };
        op.onchange();
      }
    },
    async register(_,form){
      const {spec,...values}=form;
      await savePlugin('/plugins',{text:spec,source_digest:found.digest,...values},
        connectors?'已登记，请在已登记连接器中核对后启用。':'快照演练已登记，请在工具库核对后启用。');
    },
    async toggle(b){
      if(!draft.mayRefresh())return;
      const p=list.find(x=>x.id===b.dataset.id);
      await savePlugin('/plugins/'+encodeURIComponent(p.id)+'/status',{active:!p.enabled},
        p.enabled?'已停用，依赖该插件的工具将停止调用。':'已启用本地快照演练。');
    },
    reextract(b){
      const previous=list.find(p=>p.id===b.dataset.id);
      const panel=body.querySelector('.cap-library details'), form=panel.querySelector('form');
      if(!previous?.migration_key)throw Error('原工具版本无法核对，请刷新工具库。');
      predecessor=previous;
      panel.open=true;
      form.elements.namedItem('name').value=previous.name;
      const version=form.elements.namedItem('toolRevision');
      version.value='';
      for(const select of form.querySelectorAll('select')){
        if(!select.querySelector('option[value=""]'))select.prepend(new Option('请重新选择并核对来源',''));
        select.value='';select.required=true;
      }
      const note=form.querySelector('small');
      note.textContent='原工具 '+previous.name+' · '+previous.revision+'（'+previous.id+'）保留历史。请填写新版本并逐项核对来源，旧流程需重新绑定。';
      // Cancelling an unfinished migration must not validate its empty fields.
      const cancel=document.createElement('button');
      cancel.type='button';cancel.textContent='取消重新提取';
      cancel.onclick=()=>ctx.refresh();
      note.append(' ',cancel);
      showSources();
      version.focus();
    },
    async extract(_,v){
      const dependencies=toolSteps.map((_,i)=>v['step'+i]);
      const expected_bindings=dependencies.map(id=>list.find(p=>p.id===id)?.binding_digest);
      if(expected_bindings.some(x=>!x))throw Error('未能核对所选来源，请刷新工具库。');
      const origin=predecessor?{replaces:predecessor.id,expected_previous:predecessor.migration_key}:{};
      await post(ctx,'/tools',{name:v.name,revision:v.toolRevision,dependencies,expected_bindings,...origin});
      if(!body.isConnected||ctx.signal?.aborted)return;
      ctx.toast('组合工具已保存。');ctx.refresh();
    }
  });
}

function evidenceDiagram(graph){
  const layout={conversation:[1,1],reply:[2,1],request:[3,1],rule:[1,2],claim:[2,2],receipt:[3,2],result:[3,2]};
  const edgeLines=graph.edges.map(link=>{
    const [[x1,y1],[x2,y2]]=[layout[link.from],layout[link.to]].map(([x,y])=>[(x-.5)*100/3,(y-.5)*50]);
    return `<line x1="${x1}%" y1="${y1}%" x2="${x2}%" y2="${y2}%" stroke="${link.kind==='missing'?'#be7b24':'#86ac9e'}" stroke-width="2" ${link.kind==='observed'?'':'stroke-dasharray="5 5"'}/>`
  }).join('');
  return `<div class="cap-graph ${graph.nodes.length<=3?'is-small':''}"><svg width="100%" height="100%" aria-hidden="true">${edgeLines}</svg>
    ${graph.nodes.map(n=>`<button type="button" class="cap-node" data-cap="node" data-node="${n.id}" aria-pressed="${n.id==='reply'}" style="grid-column:${layout[n.id][0]};grid-row:${layout[n.id][1]}"><small>${h(n.label)}</small><strong>${h(stateNames[n.value]||n.value)}</strong></button>`).join('')}</div>`;
}

function impactView(info){
  if(!info)return tip('缺少规则影响范围，暂不能核对。',true);
  const {global,batch,domain,target_id,environment,items,offset,limit}=info;
  return `<div class="cap-stack" data-impact>
    <div class="row">${batch==null?'':badge('本批次 '+batch+' 笔','good')}${badge('同实例同环境 '+domain+' 笔')}${badge('全局 '+global+' 笔','gray')}</div>
    <small>当前实例 ${h(target_id)} · 环境 ${h(environment||'未声明')}。同规则按实例、环境和请求号去重。全局仅含本租户可见记录，搜索只定位样本。</small>
    <div class="cap-header"><b>全局请求明细</b><span>${offset+1}–${offset+items.length} / ${global}</span></div>
    ${table(['请求号','实例 / 环境','所在范围'],items.map(x=>[
      `<a href="#ontology/${encodeURIComponent(x.sample_id)}">${h(x.request_id)}</a>`,
      h(x.target_id)+' / '+h(x.environment||'未声明'),
      [x.in_batch?'本批次':'',x.in_domain?'同域':''].filter(Boolean).join(' · ')||'其他来源'
    ]))}
    ${global>limit?`<div class="row">${offset?button('上一页','impact',false,'data-offset="'+Math.max(offset-limit,0)+'"'):''}
       ${offset+limit<global?button('下一页','impact',false,'data-offset="'+(offset+limit)+'"'):''}</div>`:''}
  </div>`;
}

function graphChoices(items){
  const names=new Map(), labels=new Map();
  for(const item of items)names.set(item.title,(names.get(item.title)||0)+1);
  const choices=items.map(({id,title,scope})=>{
    const label=names.get(title)>1&&scope
      ?title+' · '+scope.target+' / '+(scope.environment||'未声明'):title;
    labels.set(label,(labels.get(label)||0)+1);
    return [id,label];
  });
  return choices.map(([id,label])=>[id,labels.get(label)>1?label+' · '+id:label]);
}

async function graphView(ctx){
  let c={imports:[],plugins:[]};
  const {root,hash}=ctx,[route,query]=hash.split('?',2),[,kind,token,selection]=route.split('/');
  const pin=new URLSearchParams(query);
  const backQuery=historyQuery(pin.get('target'),pin.get('before'));
  // Recheck the named tool against the live catalog. A stale or incomplete
  // selection must not silently fall back to the first available composite.
  let chosenTool=pin.has('tool')?{
    id:pin.get('tool')||'',revision:pin.get('revision')||'',binding_digest:pin.get('binding')||''
  }:null;
  const batch=kind==='batch'?(token||''):'';
  const initial=kind==='batch'?selection||'':kind||'';
  function scopeOptions(imports,scope){
    const scopes=imports.map(d=>[d.id,d.name+' · '+(d.stats?d.stats.requests+' 笔':'统计待核对')]);
    // A deep link can outlive the recent-batch list or the user's tenant assignment.
    if(scope&&!scopes.some(([id])=>id===scope))scopes.unshift([scope,'链接指定的批次']);
    return opts([['','全部可见样本'],...scopes],scope);
  }
  root.innerHTML=`<div class="graph-workspace cap-stack">
     ${batch?`<a class="graph-back" href="#connections/history${h(backQuery)}">返回导入历史</a>`:''}
     <header class="graph-head"><div><h1>本体与图谱</h1><p>按回复时点核对业务状态，追溯判断依据。</p></div>
       <a class="btn" href="#connections">接入数据</a></header>
     ${errorBox}
     <form class="panel cap-search">${field('样本范围','batch',scopeOptions(c.imports,batch))}
     <label class="field">查询样本<input name="q" maxlength="120" placeholder="按标题或请求 ID 查找"></label>${button('查找','search',true)}</form>
     <div id="cap-result" class="cap-stack" aria-live="polite"></div></div>`;
  const container=root.querySelector('#cap-result'), search=root.querySelector('form');
  const scopeField=search.elements.batch;
  let graph, serial=0, invocation=0, active, hidden=false;
  async function boundedRead(read){
    const deadline=new AbortController();
    const timer=setTimeout(()=>deadline.abort(),15000);
    try{
      return await read(AbortSignal.any([ctx.signal,deadline.signal]));
    }catch(err){
      if(deadline.signal.aborted)throw Error('读取超时，请重试。');
      throw err;
    }finally{clearTimeout(timer)}
  }
  function invalidate(){
    graph=null;
    ++serial;
    ++invocation;
    container.replaceChildren();
    root.querySelector('[data-cap-errors]').replaceChildren();
  }
  function rememberSelection(params,empty=false){
    if(!container.isConnected)return;
    const scope=params.get('batch'), id=params.get('sample_id');
    const url='#ontology'+(scope?'/batch/'+encodeURIComponent(scope):'')+(id?'/'+encodeURIComponent(id):!scope&&chosenTool?'/':'')+toolQuery(chosenTool,backQuery);
    // Persist the empty state, never the operator's free-text search.
    window.history.replaceState({...window.history.state,fdgGraphEmpty:empty?url:null},'',url);
  }
  const label=id=>graph.nodes.find(n=>n.id===id).label;
  function node(key){
    const item=graph.nodes.find(x=>x.id===key);
    container.querySelectorAll('.cap-node').forEach(el=>el.setAttribute('aria-pressed',String(el.dataset.node===key)));
    const related=graph.edges.filter(x=>x.from===key||x.to===key);
    container.querySelector('#cap-selection').innerHTML=`<div class="cap-header"><h3>${h(item.label)}</h3>${badge(item.source)}</div>
      <p>${h(item.value)}</p><div class="row">${related.map(r=>badge(label(r.from)+' → '+r.relation+' → '+label(r.to),r.kind==='missing'?'warn':'gray')).join('')}</div>
      ${item.id==='rule'?impactView(graph.impact_scope):''}`;
  }
  function selectionParams(id){
    const params=new URLSearchParams(new FormData(search));
    if(id)params.set('sample_id',id);
    return params;
  }
  async function fetchGraph(params,{initialRead=false,focusNode='reply'}={}){
    invalidate();
    const index=serial;
    active=params;
    const scope=params.get('batch');
    if(!initialRead){
      scopeField.innerHTML=scopeOptions([],scope);
      rememberSelection(params,!params.has('sample_id'));
    }
    container.textContent='正在核对当前请求与来源权限…';
    try {
      const [result,catalog]=await boundedRead(signal=>Promise.all([
        ctx.api(base+'/ontology?'+params,{signal}),
        ctx.api(base+'/catalog',{signal})
      ]));
      if(serial!==index||ctx.signal.aborted)return;
      const requested=params.get('sample_id'), evidence=result?.evidence;
      const validEmpty=evidence===null&&!requested&&result?.items?.length===0;
      const matches=evidence?.sample_id&&(!requested||evidence.sample_id===requested)&&
        (!scope||evidence.snapshot===scope)&&Array.isArray(result.items)&&
        result.items.some(item=>item.id===evidence.sample_id);
      if(!validEmpty&&!matches){
        throw Error('返回的样本或批次与当前请求不一致。');
      }
      // A change in source visibility can invalidate the last page. Start
      // again with the same sample and filters, under a fresh request ticket.
      const impact=result.impact_scope;
      if(impact?.offset>0&&impact.offset>=impact.global){
        const first=new URLSearchParams(params);
        first.delete('impact_offset');
        return fetchGraph(first,{focusNode});
      }
      c=catalog;
      scopeField.innerHTML=scopeOptions(c.imports,scope);
      graph=result;
    } catch(err) {
      if(serial!==index||ctx.signal.aborted)return;
      container.innerHTML=tip('未能核对当前请求，已清除旧证据。'+h(err.message),true)+button('重新核对','recheck');
      return;
    }
    const x=graph.evidence;
    if(!x){
      rememberSelection(params,true);
      container.innerHTML=tip('没有匹配的可见请求。请调整查询条件或导入数据。');
      return;
    }
    active.set('sample_id',x.sample_id);
    if(!initialRead)rememberSelection(active);
    const source=graph.items.find(item=>item.id===x.sample_id)?.scope;
    const historic=x.mode==='io'&&x.historical_receipts===true;
    const tools=c.plugins.filter(t=>t.ready&&(x.mode!=='io'||t.capability===toolSteps[0]||
      (historic&&t.id==='receipts'&&t.capability===toolSteps[1])));
    const checked=x.mode==='result'&&x.result_check;
    // The result grant and sample anchor were verified for this row. A batch
    // may be older than the catalog page, so never infer its origin from it.
    const resultScope=checked&&x.result_target_id?`<dl data-result-scope>
      <dt>接入环境</dt><dd><bdi>${h(x.result_environment||'未声明')}</bdi></dd>
      <dt>来源实例</dt><dd><bdi>${h(x.result_target_id)}</bdi></dd>
    </dl>`:'';
    const verdict=x.result_source?(checked||{status_at_reply:'UNKNOWN',false_claim:null,reason:'当前仅能核对会话，无法据此判断履约状态。'}):x;
    const claimBadge=badge(verdict.false_claim===null?'无判定记录':verdict.false_claim?'误报':'未命中误报',verdict.false_claim?'bad':'');
    const times=(x.events||[]).map(r=>[h(r.source_ref),h(r.occurred_at||'缺失'),h(r.observed_at||'缺失'),h(stateNames[r.status]),badge(!r.occurred_at||!r.observed_at||!x.replied_at?'时间缺失':Date.parse(r.occurred_at)<=Date.parse(x.replied_at)&&Date.parse(r.observed_at)<=Date.parse(x.replied_at)?'时点内':'事后可见')]);
    container.innerHTML=`<div class="cap-graph-wrap"><section class="panel cap-stack">
      <div class="cap-header graph-tools"><h2>证据关系</h2>${button('重新核对','recheck')}<a href="#samples/${encodeURIComponent(x.sample_id)}">查看样本 →</a></div>
      ${field('选择请求 · 最多显示 100 条','selected',opts(graphChoices(graph.items),x.sample_id))}
      ${source?`<small data-graph-scope>实例 ${h(source.target)} · 环境 ${h(source.environment||'未声明')}</small>`:''}
      <div class="graph-quick">${resultScope}回复时点 · ${h(stateNames[verdict.status_at_reply]||verdict.status_at_reply)}
        ${claimBadge}</div>
      ${evidenceDiagram(graph)}
      <small>实线为采集记录，虚线为抽取的判断或缺失证据。选择节点查看关联。</small>
      <div class="cap-inset cap-stack" id="cap-selection"></div>
      </section><div class="cap-stack"><section class="panel cap-stack graph-verdict" ${checked?'data-result-check':''}><h2>时点核验</h2>
      ${x.result_source?tip(checked?'独立结果只读 · 仅显示回复时点的核验结果。':'当前无可用的结果授权或版本已变化，请人工交接补证。',!checked):''}
      ${resultScope}
      <div class="graph-metrics">
      <div class="cap-item"><span>业务状态</span>${badge(stateNames[verdict.status_at_reply]||verdict.status_at_reply,verdict.status_at_reply==='CONFIRMED'?'good':'warn')}</div>
      <div class="cap-item"><span>成功表述</span><b>${x.claim==null?'待判定':x.claim?'有':'无'}</b></div>
      <div class="cap-item"><span>误报核验</span>${claimBadge}</div>
      </div>
      ${tip(h(verdict.reason||'样本快照已提供状态，未附原始事件记录。'),verdict.status_at_reply==='UNKNOWN')}
      <small>记入误报分母需要明确的表述判定和回复时点状态。最终履约另行核实。</small>
      ${x.result_source&&(!checked||verdict.status_at_reply==='UNKNOWN')?button('下载补证清单','resultHandoff'):''}</section>
      ${x.result_source?'':`<form class="panel cap-stack graph-read"><h2>调用快照工具</h2>
        ${historic?tip('来源配置已变。可手动查看原批次的历史快照，不计入当前核验或大盘。',true):''}
        ${tools.length?field('绑定工具','tool',opts(tools.map(t=>[t.id,(historic&&t.id==='receipts'?'历史快照 · ':'')+t.name+' · '+t.revision]),tools.find(x=>x.origin==='subflow')?.id))+'<div>'+button('读取证据','invoke')+'</div>':'<a href="#connections/tools">前往工具库启用工具</a>'}<div id="cap-receipt" role="status"></div></form>`}
      </div></div>
      ${x.points?.length?`<section class="panel cap-stack"><div class="cap-header"><h2>逐轮观测</h2>${badge('目标回复 · 第 '+x.reply_turn_id+' 轮')}</div>
      ${table(['轮次','来源','阶段','字段','实际值'],x.points.map(p=>[h(p.turn),badge(p.visible?'外部可见':'内部轨迹',p.visible?'good':''),h(p.stage||'未标记'),h(p.field),h(p.actual)]))}
      <small>后续纠正保留为独立观测，不能覆盖早先的错误。这里仅展示观测，正确性需经标注和评测确认。</small></section>`:''}
      ${x.result_source?'':`<section class="panel cap-stack cap-timeline"><div class="cap-header"><h2>事件明细</h2><small>回复时间　${h(x.replied_at||'未采集')}</small></div>
        ${times.length?table(['来源','业务发生','系统可见','状态','时点核对'],times):tip('没有可展开的业务事件，不能从会话推断订单状态。')}
        <details><summary>展开全部关系与证据来源</summary>${table(['对象','关系','关联对象','来源'],graph.edges.map(e=>[h(label(e.from)),h(e.relation),h(label(e.to)),h({observed:'来源记录',extracted:'文本或标签抽取',missing:'缺失'}[e.kind])]))}</details></section>`}`;
    node(graph.nodes.some(n=>n.id===focusNode)?focusNode:'reply');
    const tool=container.querySelector('[name=tool]');
    if(tool){
      if(chosenTool){
        const match=tools.find(t=>t.id===chosenTool.id&&t.revision===chosenTool.revision&&t.binding_digest===chosenTool.binding_digest);
        if(match)tool.value=match.id;
        else{
          tool.prepend(new Option('原工具已变化，请重新选择','',true,true));
          tool.required=true;
        }
      }
      tool.onchange=()=>{
        chosenTool=tools.find(t=>t.id===tool.value);
        rememberSelection(active);
        ++invocation;
        container.querySelector('#cap-receipt').replaceChildren();
      };
    }
    container.querySelector('[name=selected]').onchange=e=>fetchGraph(selectionParams(e.target.value));
  }
  search.oninput=()=>{
    active=null;
    invalidate();
    rememberSelection(selectionParams(),true);
    container.innerHTML=tip('范围或查询条件已改变，请点击「查找」核对请求。');
  };
  function recheck(){
    if(!root.isConnected||document.hidden)return;
    if(active)return fetchGraph(active,{focusNode:container.querySelector('[aria-pressed=true]')?.dataset.node});
    const index=serial;
    return boundedRead(signal=>ctx.api(base+'/catalog',{signal})).then(catalog=>{
      if(index===serial)scopeField.innerHTML=scopeOptions(catalog.imports,scopeField.value);
    }).catch(err=>{if(index===serial&&!ctx.signal.aborted)ctx.toast(err.message,'error')});
  }
  document.addEventListener('visibilitychange',()=>{
    hidden=document.hidden;
    if(!hidden){recheck();return}
    invalidate();
    scopeField.innerHTML=scopeOptions([],scopeField.value);
  },{signal:ctx.signal});
  window.addEventListener('focus',()=>{if(!hidden)recheck()},{signal:ctx.signal});
  listen(root,{
    search:()=>fetchGraph(selectionParams()),recheck,node:b=>node(b.dataset.node),
    resultHandoff(){
      const x=graph.evidence;
      const row={sample_id:x.sample_id,sample_revision:x.sample_revision,request_id:x.request_ref,replied_at:x.replied_at,environment:x.result_environment||'',events:[]};
      const a=document.createElement('a');
      a.href=URL.createObjectURL(new Blob([JSON.stringify([row],null,2)],{type:'application/json'}));
      a.download='result-handoff.json';a.click();
      setTimeout(()=>URL.revokeObjectURL(a.href),5000);
    },
    impact(button){
      const params=new URLSearchParams(active);
      params.set('impact_offset',button.dataset.offset);
      return fetchGraph(params,{focusNode:'rule'});
    },
    async invoke(_,v){
      const target=container.querySelector('#cap-receipt'), ticket=++invocation;
      const selected=c.plugins.find(t=>t.id===v.tool&&t.ready);
      const sample=graph.evidence.sample_id;
      target.replaceChildren();
      if(!selected?.binding_digest)throw Error('请重新核对工具绑定。');
      const historic=graph.evidence.historical_receipts===true&&selected.id==='receipts';
      target.textContent=historic?'正在回看原批次快照…':'正在读取当前样本的快照…';
      let data;
      try{
        data=await boundedRead(signal=>ctx.api(base+'/tools/'+encodeURIComponent(v.tool)+'/invoke',{
          method:'POST',body:{sample_id:sample,expected_binding:selected.binding_digest,...(historic?{historical_receipts:true}:{})},signal
        }));
      }catch(err){
        if(ticket!==invocation||!target.isConnected)return;
        target.innerHTML=tip(h(err.message),true);
        if([403,404,409].includes(err.status)){
          const pending=recheck(), index=serial;
          await pending;
          if(index!==serial)return;
        }
        throw err;
      }
      if(ticket!==invocation||!target.isConnected)return;
      if(data?.sample_id!==sample||data.tool_id!==selected.id||
         data.binding_digest!==selected.binding_digest||data.revision!==selected.revision||
         data.capability!==selected.capability||!data.output||
         (data.output.sample_id!=null&&data.output.sample_id!==sample)){
        target.innerHTML=tip('回执与当前样本或工具绑定不一致，请重新核对。',true);return;
      }
      if((historic?data.historical_receipts!==true:data.historical_receipts!=null&&data.historical_receipts!==false)){
        target.innerHTML=tip('无法核对回执的读取范围，请重新选择工具。',true);return;
      }
      if(data.mode!=='snapshot_only'||data.external_calls!==0||data.external_verified!==false){
        target.innerHTML=tip('无法核对工具的调用范围，本次结果暂不展示。',true);return;
      }
      const missing=data.recording==='missing';
      target.innerHTML='<div class="row">'+badge((historic?'历史快照 · 仅供回看 · ':'快照演练 · ')+data.revision,historic?'warn':'')+badge('外部调用 0 次','gray')+'</div>'+
        (missing?tip('缺少录制回执，无法判断当时是否有业务事件。请核对来源并补充快照。',true):'')+jsonBlock(data.output);
    }
  });
  if(window.history.state?.fdgGraphEmpty===location.hash){
    container.innerHTML=tip('上次查找没有匹配的可见请求或尚未完成。请重新输入条件查找。');
    return recheck();
  }
  await fetchGraph(selectionParams(initial),{initialRead:true});
}

export async function render(ctx) {
  const {root,view,hash,user}=ctx;
  if(view==='models')return modelView(ctx);
  if(view==='ontology')return graphView(ctx);
  const [path,query]=hash.split('?',2);
  const params=new URLSearchParams(query);
  const target=params.get('target')||'', before=params.get('before')||'';
  const admin=user.role==='admin';
  const sections=[
    ...(admin?[]:[['connections','本地导入'],['connections/debug','通用调试'],['connections/history','导入历史']]),
    ['connections/connectors','工具连接器'],['connections/tools','插件与工具库']
  ];
  const key=sections.some(([route])=>route===path)?path:admin?'connections/tools':'connections';
  const c=key==='connections/debug'?null:await ctx.api(base+'/catalog'+(key==='connections/history'?historyQuery(target,before,true):''));
  const heading=key==='connections/debug'
    ?`<div class="page-head dbg-title"><div><h1>通用调试</h1><p>${h(user.tenant_name)} · 离线对照两版输出，记录可复用的判断。</p></div>
       <a href="#modeling">返回业务建模 ↗</a></div>`
    :title('数据接入与工具','在当前租户绑定读取能力，先核对一笔，再固定批次。',badge(c.result_access?.sources?.some(t=>t.active)?'独立结果按来源授权':user.mode==='io'?'仅输入输出':'本地快照环境'));
  root.innerHTML=heading+
   tabs(sections,key)+
   `<div class="cap-stack">${errorBox}<div class="cap-stack" id="cap-main"></div></div>`;
  const body=root.querySelector('#cap-main');
  if(key==='connections/debug')return debugWorkspace(ctx,body,params);
  if(key==='connections/history')history(ctx,c,body,target,before);
  else if(key==='connections/tools'||key==='connections/connectors')catalogView(ctx,c,body,key==='connections/connectors');
  else importScreen(ctx,c,body);
}

