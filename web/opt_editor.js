import {apiBase,button,help,badge,jump,status,table,when} from './opt_views.js';

const evidence='booking.evidence_at_reply@1';
const labels={
 snapshot:'输入快照', rows:'时点样本', known:'可评样本', diagnosis:'误报分布',
 candidates:'候选规则', scores:'回放报告',winner:'优胜规则',report:'独立验收报告'
};
const options={
 'evidence.coverage@1':['最小证据覆盖率（%）','不足时暂停并保留待补证清单，禁止进入规则搜索。'],
 'evidence.minimum@1':['最低可评请求数','以去重请求计数。低于门槛时转人工复核。'],
 'replay.require_gain@1':['每个候选至少修复多少笔误报','额外条件仅能收紧现有规则，不会放宽误报与正确确认要求。']
};
const details={
 'snapshot.read@1':'使用任务创建时选定的开发集。每个请求只保留一条快照，独立验收样本不会进入发现集。',
 'diagnosis.cluster@1':'按等待、拒绝状态统计 R-17 v18 在冻结快照上的误报，保留可回查的首个分歧样本。',
 'replay.compare_batch@1':'只在本地计算回复条件。没有可见时点证据的样本保持未知，不能联网补造状态。',
 'optimizer.rank@1':'基线误报必须下降、正确确认不能减少、未知数不能增加。达标后停止，否则按预算迭代或交人工。',
 'evaluation.gate@1':'每次运行最多一次。GS-07 上误报须为 0，正确确认须保留 120 条。验收明细不能回流到搜索。'
};
const enumLabel={queue:'缺证另立清单，继续已知样本',pause:'存在缺证即暂停全批',
  status:'按状态排序',request_id:'按请求标识排序',id:'按样本标识排序'};
const defaults=()=>Object.keys(status).map(s=>({when:[s],then:s==='CONFIRMED'?'success':'withhold'}));
const isGenerator=k=>k==='optimizer.rules@1'||k==='optimizer.generate@1';
const newNode=(key,reg)=>{
  if(key===evidence)return {use:key,params:{tool_id:'',binding_digest:''}};
  const props=reg[key].parameters.properties;
  return {use:key,params:Object.fromEntries(Object.entries(props).map(([k,v])=>[k,k==='rules'?defaults():v.default]))};
};

export function workflowLog(ctx,r){
  if(!r.workflow)return '';
  const w=r.workflow, e=ctx.esc;
  return `<details class="panel opt-log"><summary>${e(w.name)} · v${w.revision} · 节点执行记录</summary>
    <small>已锁定流程摘要 ${e(w.digest)}。旧任务不随模板升级。</small>
    ${table(['环节','事件','结果','时间'],r.node_log.map(n=>[e(n.use),
      badge(({blocked:'已阻断',stable:'稳定',branch:'分支',ok:'完成',iterate:'继续迭代'})[n.result],
      n.result==='blocked'?'bad':n.result==='iterate'?'warn':'good'),e(n.summary),when(n.at)]))}
    ${r.recovery?help('后续处理 · '+e(r.recovery)):''}
    ${ctx.user.role==='fde'&&ctx.user.mode==='full'?jump('optimization/flows/'+w.id,'查看流程定义'):''}</details>`;
}

export async function editor(ctx,id){
 const {root,esc:e,api,go,toast}=ctx;
 const catalog=await api(apiBase+'/plans/catalog');
 const entries=catalog.saved, tools=catalog.evidence_tools||[];
 // A saved definition stays readable if its last eligible dependency disappears.
 const reg={
   [evidence]:{title:'组合工具核对回执',input:'rows',output:'rows',optional:true,
     recovery:'检查工具和依赖的授权与版本，重新选择可用的工具。'},
   ...catalog.capabilities
 };
 const binding=node=>tools.find(x=>x.id===node.params.tool_id&&x.binding_digest===node.params.binding_digest);
 const missing=()=>draft.nodes.find(node=>node.use===evidence&&!binding(node));
 let current=entries.find(x=>x.id===id);
 if(id&&id!=='builtin'&&!current)throw Error('未找到可见流程版本。');
 let draft=structuredClone(current||catalog.default), busy=false;
 const firstTool=draft.nodes.findIndex(n=>n.use===evidence);
 let selection=firstTool<0?1:firstTool;
 let dirty=false, edits=0;
 // Keep only opaque identifiers for this tab. No workflow content is persisted.
 const storageKey='fdg.flow.'+JSON.stringify([ctx.user.tenant,ctx.user.id,id||'builtin']);
 let pending=null, retry=false, progress='保存结果待核对。刷新后只保留操作编号，请先核对再继续。';
 try{
   const saved=JSON.parse(sessionStorage.getItem(storageKey));
   if(/^[a-zA-Z0-9_-]{8,96}$/.test(saved?.operation||'')&&
      (saved.parent===null||entries.some(x=>x.id===saved.parent))){
     pending={...saved,submitted:0};
   }
 }catch{/* Private storage may be unavailable. In-page checks still work. */}
 function clearOperation(){
   try{
     if(JSON.parse(sessionStorage.getItem(storageKey))?.operation===pending.operation)
       sessionStorage.removeItem(storageKey);
   }catch{/* In-memory state is independent of storage. */}
   pending=null;
   retry=false;
   showOperation();
 }
 async function request(path,options={}){
   const deadline=new AbortController();
   const timer=setTimeout(()=>deadline.abort(),15000);
   try{
     const result=await api(apiBase+'/plans/'+path,{
       ...options,signal:AbortSignal.any([ctx.signal,deadline.signal])
     });
     deadline.signal.throwIfAborted();
     return result;
   }catch(error){
     if(deadline.signal.aborted)throw Error('请求超时');
     throw error;
   }finally{clearTimeout(timer)}
 }
 async function validate(body){
   notice('正在校验当前草稿…');
   try{return await request('validate',{method:'POST',body})}
   catch(error){
     if(error.message==='请求超时')throw Error('校验超时，已保留输入。请重新校验。');
     throw error;
   }
 }
 const snapshot=()=>({name:draft.name,protocol:draft.protocol,nodes:draft.nodes});
 const insertIndex=k=>draft.nodes.findIndex(n=>reg[n.use].output===reg[k].input)+1;
 function controls(node){
   const key=node.use;
   if(key===evidence){
     const item=binding(node);
     return `<div class="opt-stack opt-binding">
       <label class="field">组合工具版本<select data-tool-version aria-label="组合工具版本" ${tools.length?'':'disabled'}>
         <option value="">请选择组合工具及版本</option>
         ${tools.map(t=>`<option value="${e(t.id)}" ${item?.id===t.id?'selected':''}>${e(t.name)} · v${e(t.revision)} · ${e(t.target_id)} · ${e(t.id.slice(-6))}</option>`).join('')}
       </select></label>
       ${item?`<div class="opt-formula"><b>${e(item.name)} · v${e(item.revision)}</b>
       <span>来源实例 ${e(item.target_id)} · 仅回放本地快照</span>
       <small>绑定摘要 ${e(item.binding_digest)}</small></div>`:
       node.params.tool_id?help('原绑定不可用，请核对依赖、授权和版本。保留的工具编号为 '+e(node.params.tool_id)+'，摘要为 '+e(node.params.binding_digest)) :
       help('请先选择组合工具，流程会固定这次绑定。')}
       <small>按客服回复时可见的回执重新核对。没有相应证据时转交补证，不请求外部系统。</small>
     </div>`;
   }
   if(isGenerator(key)){
     const manual=key==='optimizer.rules@1';
     return `<label class="field">生成方式<select data-source-mode><option value="auto">从错误分布生成候选</option>
         <option value="manual" ${manual?'selected':''}>自定义状态规则</option></select></label>`+
        (manual?`<div class="opt-editor-rules">${Object.entries(status).map(([code,label])=>{
          const allow=node.params.rules.find(r=>r.when.includes(code)).then==='success';
          return `<label class="opt-between"><b>${label}</b><select aria-label="${label}时如何回复" data-rule="${code}">
            <option value="withhold">不承诺成功</option><option value="success" ${allow?'selected':''}>回复成功</option></select></label>`;
        }).join('')}<div class="opt-between">缺少证据 ${badge('补证 · 不承诺','warn')}</div></div>
        ${help('三种已知状态必须逐一覆盖。同一状态只能落入一条分支。自定义规则只试一次，失败后转复核。')}`:
        help('根据错误频次生成收紧规则，按任务的候选数和轮次上限执行。无进展、重复或超预算时停止。'));
   }
   if(details[key])return help(details[key]);
   const fields=reg[key].parameters.properties;
   return Object.entries(fields).map(([k,p])=>{
     const value=node.params[k];
     if(p.enum)return `<label class="field">${key==='evidence.order@1'?'执行顺序':'证据不足时'}<select data-param="${k}">
       ${p.enum.map(x=>`<option value="${e(x)}" ${x===value?'selected':''}>${e(enumLabel[x]||x)}</option>`).join('')}</select></label>`;
     return `<label class="field">${e(options[key]?.[0]||k)}<input data-param="${k}" type="number" required value="${value}" min="${p.minimum}" max="${p.maximum}"></label>
       ${help(e(options[key]?.[1]||'按节点契约校验数值。'))}`;
   }).join('');
 }
 function paint(){
   const nodes=draft.nodes, node=nodes[selection], cap=reg[node.use];
   const absent=missing();
   const available=Object.keys(catalog.capabilities).filter(k=>reg[k].optional&&(k!==evidence||tools.length)&&!nodes.some(x=>x.use===k));
   const mismatch=nodes.findIndex((x,i)=>reg[x.use].input!==(i?reg[nodes[i-1].use].output:'snapshot'));
   root.innerHTML=`<div class="opt-root opt-stack opt-editor">
    <div class="page-head"><div><h1>流程与规则编辑器</h1><p>先校验数据类型与分支，再保存不可变版本。编辑不影响已运行的任务。</p></div>
      <div class="row">${button('back','返回调优')}${button('validate','校验流程')}${button('save',current?'保存新版本':'保存流程','primary')}</div></div>
    <div class="panel opt-between opt-version">
      <label class="field">流程名称<input data-flow-name maxlength="80" value="${e(draft.name)}"></label>
      <label class="field">选择已有版本<select data-open-flow><option value="builtin">内置模板 · v1</option>
      ${entries.map(x=>`<option value="${e(x.id)}" ${x.id===current?.id?'selected':''}>${e(x.name)} · v${x.revision} · ${x.id.slice(-5)}</option>`).join('')}</select></label>
      <div class="row">${current?button('duplicate','另存为新流程'):''}${button('use','用此版本创建任务','',!!absent)}</div>
    </div>
    <div class="opt-validation opt-between" data-save-status data-tone="warn" hidden>
      <div role="status"></div>
      <div class="row">${button('check-save','核对保存结果')}${button('retry-save','重新提交当前草稿','primary')}</div>
    </div>
    <p role="status" class="opt-validation" data-message>${absent?absent.params.tool_id?'原组合工具绑定不可用，请核对版本和授权，或另存为新流程。':'请先选择组合工具及版本。':mismatch>=0?'存在类型冲突，请调整第 '+(mismatch+1)+' 个节点。':dirty?'草稿尚未保存':current?'已保存 v'+current.revision+' · '+current.digest.slice(0,16):'内置模板可直接运行，也可加入额外条件。'}</p>
    <div class="opt-grid">
      <section class="panel opt-stack">
        <div class="opt-between"><h2>执行顺序</h2>${badge(nodes.length+' 个节点')}</div>
        <div class="opt-flow-list">${nodes.map((v,i)=>{
          const role=reg[v.use];
          return `<button data-opt="pick:${i}" type="button" aria-pressed="${i===selection}" class="opt-node ${mismatch===i?'opt-invalid':''}">
          <span>${String(i+1).padStart(2,'0')}</span><div><b>${e(role.title)}</b>
          <small>${e(labels[role.input])} → ${e(labels[role.output])}</small></div>
          ${badge(role.optional?'可移动':isGenerator(v.use)?'可替换':'必需',role.optional?'good':'')}</button>`;
        }).join('')}</div>
        ${available.length?`<div class="row"><select data-add aria-label="添加节点类型">${available.map(k=>`<option value="${k}">${e(reg[k].title)}</option>`).join('')}</select>
          ${button('add','插入节点')}</div>`:help('已使用全部可选节点。')}
        ${!tools.length?'<small>尚无可用的组合工具。可在「数据接入与工具」中组合对话读取、回执读取和时点关联，再回到这里插入节点。</small>':''}
      </section>
      <section class="panel opt-stack opt-config">
        <div><span class="opt-kicker">节点 ${selection+1} / ${nodes.length}</span><h2>${e(cap.title)}</h2><small>${e(node.use)}</small></div>
        <div class="opt-formula"><b>${e(cap.input)} → ${e(cap.output)}</b><span>${e(labels[cap.input])} → ${e(labels[cap.output])}</span></div>
        ${controls(node)}
        ${cap.optional?`<div class="row">${button('up','上移')}${button('down','下移')}${button('remove','删除节点','danger')}</div>`:''}
        <div><b>失败与恢复</b><p class="muted">${e(cap.recovery)}</p></div>
        <div><b>不可覆盖的保护条件</b><p class="muted">缺证独立记录，不回填未来状态。验收数据禁止回流。通过后仍需独立审批、版本核实和到期恢复。</p></div>
        <details><summary>协议 JSON · 可粘贴导入</summary>
          <p class="muted">当前协议 ${e(draft.protocol)}。仅执行线性节点和受控分支。含触发器、外部绑定或并行步骤的设计模板需单独转换。</p>
          <textarea rows="10" aria-label="流程 JSON" data-json>${e(JSON.stringify(snapshot(),null,2))}</textarea>
          ${button('import','校验并应用 JSON')}</details>
      </section>
    </div></div>`;
   showOperation();
 }
 const q=s=>root.querySelector(s);
 function notice(text,tone=''){
   const message=q('[data-message]');
   message.hidden=false;
   message.dataset.tone=tone;
   message.textContent=text;
 }
 function showOperation(message=progress,waiting=false){
   progress=message;
   const panel=q('[data-save-status]');
   panel.hidden=!pending;
   q('[data-message]').hidden=!!pending;
   q('[data-opt=save]').disabled=!!pending;
   const duplicate=q('[data-opt=duplicate]');
   if(duplicate)duplicate.disabled=!!pending;
   q('[data-opt=use]').disabled=!!pending||!!missing();
   if(!pending)return;
   panel.querySelector('[role=status]').textContent=message;
   q('[data-opt=check-save]').disabled=waiting;
   q('[data-opt=retry-save]').hidden=!retry;
 }
 async function saveOrCheck(op){
   const checking=op==='check-save', resubmitting=op==='retry-save';
   if(!pending&&(checking||resubmitting))return;
   if(pending&&!checking&&!(resubmitting&&retry))return;
   const submitted=edits;
   if(!pending){
     const operation=Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('');
     const parent=op==='duplicate'?null:current?.id||null;
     pending={operation,parent,submitted};
     try{sessionStorage.setItem(storageKey,JSON.stringify({operation,parent}))}catch{}
   }
   const {operation,parent}=pending;
   retry=false;
   showOperation(checking?'正在核对保存结果…':'正在保存流程版本…',true);
   let result;
   try{
     if(checking){
       const receipt=await request('receipt/'+operation);
       if(ctx.signal.aborted)return;
       if(receipt?.operation_id!==operation||receipt.tenant!==ctx.user.tenant||
          receipt.actor!==ctx.user.id)throw Error();
       if(receipt.status==='missing'){
         retry=true;
         return showOperation('未查到本次保存记录。请求可能仍在处理中，可再次核对，或用同一操作编号重新提交当前草稿。');
       }
       if(receipt.status!=='recorded')throw Error();
       result=receipt.workflow;
     }else{
       // If two different drafts race on a retry, only one can commit. A later
       // receipt must never mark the other draft as saved.
       if(pending.submitted!==submitted)pending.submitted=-1;
       result=await request('save',{method:'POST',headers:{'Idempotency-Key':operation},
         body:{...snapshot(),parent}});
     }
     if(ctx.signal.aborted)return;
     const base=entries.find(x=>x.id===parent);
     if(!result?.id?.startsWith('recipe_')||!result.family||!result.digest||
        !Array.isArray(result.nodes)||typeof result.name!=='string'||
        (parent?result.family!==base?.family||result.revision!==base.revision+1:result.revision!==1))throw Error();
   }catch(error){
     if(ctx.signal.aborted)return;
     const superseded=error.status===409&&error.detail?.code==='workflow_superseded';
     if(!checking&&(superseded||(!resubmitting&&[400,401,403,404,409,422].includes(error.status)))){
       clearOperation();
       throw error;
     }
     const reason=error.status||error.message==='请求超时'?error.message+'。':'';
     return showOperation((checking?'核对失败。':'保存结果待核对。')+reason+'请先核对本次保存记录，系统不会自动重发。');
   }
   const newer=(checking?pending.submitted:submitted)!==edits;
   clearOperation();
   if(newer)return savedEarlier(result);
   toast('已锁定流程版本 v'+result.revision);
   return go('optimization/flows/'+result.id);
 }
 function savedEarlier(result){
   // The write completed for the previous input. Keep subsequent changes in
   // place and base the next explicit save on its receipt, not another v1.
   current=result;
   const versions=q('[data-open-flow]');
   if(!entries.some(x=>x.id===result.id)){
     entries.unshift(result);
     versions.add(new Option(result.name+' · v'+result.revision+' · '+result.id.slice(-5),result.id),1);
   }
   versions.value=result.id;
   q('[data-opt=save]').textContent='保存新版本';
   dirty=true;
   notice('已保存 v'+result.revision+'。草稿已修改，最新输入尚未保存。','warn');
   const link=document.createElement('a');
   link.href='#optimization/flows/'+encodeURIComponent(result.id);
   link.textContent='查看已保存版本';
   link.target='_blank';
   link.rel='noopener';
   q('[data-message]').append(link);
 }
 function mark(){
   dirty=true;
   notice(pending?'当前草稿已修改，待核对的是此前提交的版本。':'草稿尚未保存，选择“校验流程”可检查完整路径。');
   q('[data-json]').value=JSON.stringify(snapshot(),null,2);
 }
 root.oninput=ev=>{
   const t=ev.target;
   if(t.matches('[data-flow-name],[data-param],[data-rule],[data-json]'))edits++;
   if(t.matches('[data-json]'))notice('协议已修改，校验并应用 JSON 后才会更新流程。','warn');
   if(t.matches('[data-flow-name]')){draft.name=t.value;mark()}
   if(t.matches('[data-param]')){
     draft.nodes[selection].params[t.dataset.param]=t.type==='number'?t.valueAsNumber:t.value;mark();
   }
   if(t.matches('[data-rule]')){
     const rules=draft.nodes[selection].params.rules;
     draft.nodes[selection].params.rules=Object.keys(status).map(k=>({when:[k],then:k===t.dataset.rule?t.value:rules.find(r=>r.when.includes(k)).then}));
     mark();
   }
 };
 root.onchange=ev=>{
   const t=ev.target;
   if(t.matches('[data-tool-version],[data-source-mode]'))edits++;
   if(t.matches('[data-tool-version]')){
     const tool=tools.find(x=>x.id===t.value);
     draft.nodes[selection].params={tool_id:tool?.id||'',binding_digest:tool?.binding_digest||''};
     dirty=true;paint();return;
   }
   if(t.matches('[data-open-flow]'))return go('optimization/flows/'+t.value);
   if(t.matches('[data-source-mode]')){
     draft.nodes[selection]=newNode(t.value==='manual'?'optimizer.rules@1':'optimizer.generate@1',reg);
     dirty=true;paint();
   }
 };
 root.onclick=async ev=>{
   const el=ev.target.closest('[data-opt]');
   if(!el||busy)return;
   const [op,val]=el.dataset.opt.split(':');
   const nodes=draft.nodes;
   const submitted=edits;
   function stale(){
     if(ctx.signal.aborted)return true;
     if(submitted===edits)return false;
     notice('草稿已修改，旧校验结果已忽略。请重新校验。','warn');
     return true;
   }
   busy=true;
   try{
     if(op==='back')return go('optimization');
     if(op==='pick'){selection=Number(val);paint();return}
     if(op==='use'){
       if(dirty)throw Error('请先保存草稿。');
       if(nodes.some(n=>n.use===evidence)){await validate(snapshot());if(stale())return}
       return go(current?'optimization/use/'+current.id:'optimization/new');
     }
     if(['save','duplicate','check-save','retry-save'].includes(op))return await saveOrCheck(op);
     if(op==='validate'){
       await validate(snapshot());
       if(stale())return;
       notice('校验通过 · 输入输出匹配，缺证出口与独立验收已保留。','ok');
       return;
     }
     if(op==='import'){
       const compiled=await validate(JSON.parse(q('[data-json]').value));
       if(stale())return;
       draft=compiled;
       selection=Math.max(0,draft.nodes.findIndex(n=>n.use===evidence));
     }else if(op==='add'){
       const key=q('[data-add]').value;
       selection=insertIndex(key);
       nodes.splice(selection,0,newNode(key,reg));
     }else if(op==='remove'){
       nodes.splice(selection,1);selection=Math.min(selection,nodes.length-1);
     }else if(op==='up'||op==='down'){
       const to=selection+(op==='up'?-1:1);
       if(to<0||to>=nodes.length)return;
       [nodes[to],nodes[selection]]=[nodes[selection],nodes[to]];selection=to;
     }
     edits++;
     dirty=true;paint();
   }catch(err){
     if(ctx.signal.aborted)return;
     if((op==='validate'||op==='import')&&stale())return;
     notice(err.message,'warn');
     toast(err.message,'error');
   }finally{busy=false}
 };
 paint();
}

