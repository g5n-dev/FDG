import {badge,button,h,readLocal,table} from './cap_ui.js';

// These are example documents, never trusted protocol or permission declarations.
// Only /discover determines the source and operations of the submitted text.
const protocols=[
  {id:'OpenAPI',label:'接口描述',icon:'M8 6 2 12 8 18 M16 6 22 12 16 18 M14 3 10 21',
    sample:()=>({openapi:'3.1.0',paths:{'/orders':{get:{operationId:'getOrderEvents',parameters:[{name:'request_id'}]},post:{operationId:'submitOrder'}},'/turns':{get:{operationId:'getTurns'}}}})},
  {id:'MCP',label:'工具目录',icon:'M4 3h6v6H4z M14 15h6v6h-6z M7 9v5a4 4 0 0 0 4 4h3 M10 6h3a4 4 0 0 1 4 4v5',
    sample:()=>({tools:[{name:'getTurns',annotations:{readOnlyHint:true}}]})},
  {id:'FDG',label:'插件清单',icon:'M6 2h8l5 5v15H5V2h1 M14 2v6h5 M9 12h6 M9 16h4',
    sample:capabilities=>{
      const capability='conversation.read_turns@1';
      const {input,output}=capabilities[capability];
      return {kind:'PluginManifest',protocol:'fdg/0.1',provides:[{operation:'getTurns',capability,input,output,effects:'read'}]};
    }}
];

export function toolStatus(p){
  const state=p.ready?'快照演练可用':p.binding==='blocked'?(p.origin==='subflow'?'待重新提取':'待重新登记'):!p.enabled&&p.can_enable?'未启用':p.origin==='subflow'?'依赖停用':'不可用';
  const reason=p.ready?'外部服务未验证':p.reason||'请核对依赖和来源授权。';
  return badge(state,p.ready?'':'warn')+'<small class="cap-block">'+h(reason)+'</small>';
}

export const toolToggle=p=>button(p.enabled?'停用':'启用','toggle',false,
  `data-id="${h(p.id)}" ${!p.enabled&&!p.can_enable?'disabled':''}`);

export function toolQuery(tool,backQuery=''){
  if(!tool)return backQuery;
  const params=new URLSearchParams({tool:tool.id,revision:tool.revision,binding:tool.binding_digest});
  for(const [key,value] of new URLSearchParams(backQuery))params.set(key,value);
  return '?'+params;
}

export function discoveryForm(connectors=false){
  const upload='<label class="btn cap-json-file">选择 JSON<input type="file" accept=".json,application/json" aria-label="选择 JSON 目录文件"></label>';
  return `<form class="cap-catalog-discover">
    <section class="panel cap-stack cap-catalog-card">
      <div class="cap-header"><h2>发现工具</h2>${connectors?upload:button('填入示例','sampleSpec')}</div>
      <label class="field">${connectors?'目录内容（JSON）':'OpenAPI / MCP 目录 / FDG 清单（JSON）'}<textarea name="spec" class="cap-src" rows="5" spellcheck="false" placeholder="${connectors?'粘贴目录或选择本地文件，解析时自动识别格式。请移除密钥等敏感信息。':'粘贴接口或工具描述'}"></textarea></label>
      <div class="cap-catalog-actions"><small role="status" data-discovery-note>静态解析，不连接外部服务。</small>${button('解析目录','discover',true)}</div>
    </section>
    <section id="cap-discovery" class="panel cap-stack"></section>
  </form>`;
}

function protocolOption({id,label,icon},count){
  return `<button type="button" data-protocol="${id}" aria-pressed="${id===protocols[0].id}">
    <svg viewBox="0 0 24 24" aria-hidden="true"><path d="${icon}"/></svg>
    <span><b>${id}</b><small>${label}</small></span>
    <small>${count} 项已登记</small><i aria-hidden="true"></i>
  </button>`;
}

export function connectorView(c,canReplay){
  const plugins=c.plugins.filter(p=>protocols.some(({id})=>p.origin===id));
  const rows=plugins.map(p=>{
    const target=c.targets.find(t=>t.id===p.target);
    const replay=canReplay&&p.ready&&p.binding_digest
      ?`<a href="#ontology/${h(toolQuery(p))}">选择样本演练</a>`:'';
    return [
      `<b>${h(p.name)}</b><small class="cap-block">${h(p.origin)} · ${h(p.revision)}</small>`,
      h(p.manifest.operation)+'<small class="cap-block">'+h(c.capabilities[p.capability]?.label||p.capability)+'</small>',
      h(target?.name||'来源不可用')+'<small class="cap-block">'+h(p.target)+'</small>',
      toolStatus(p),`<div class="row">${toolToggle(p)}${replay}</div>`
    ];
  });
  const count=plugins.filter(p=>p.ready).length;
  return `<div class="cap-duo cap-catalog">
    <section class="panel cap-stack cap-catalog-card">
      <div class="cap-header"><h2>工具连接器</h2><a href="#connections/tools">${canReplay?'查看':'管理'}目标实例 →</a></div>
      <div class="cap-protocols" role="group" aria-label="选择示例格式">
        ${protocols.map(option=>protocolOption(option,plugins.filter(p=>p.origin===option.id).length)).join('')}
      </div>
      <div class="cap-catalog-actions"><small>选择示例格式，查看目录结构。</small>${button('填入示例','sampleSpec')}</div>
    </section>
    ${discoveryForm(true)}
  </div>
  <section id="cap-connectors" class="panel cap-stack cap-library">
    <div class="cap-header"><h2>已登记连接器</h2>${badge(plugins.length+' 项登记 · '+count+' 项快照演练可用',count?'':'gray')}</div>
    ${rows.length?table(['名称与版本','操作与契约','目标实例','状态','操作'],rows,'已登记连接器列表'):
      '<div class="cap-no-connectors">暂无已登记连接器。解析目录后，选择只读操作并绑定目标实例。登记后需手动启用。</div>'}
  </section>`;
}

// Local reads and network discovery share a revision. A late result must never
// replace an edit, a newer file, or the controls for a different document.
export function bindDirectory(body,capabilities,invalidate){
  const spec=body.querySelector('[name=spec]'), upload=body.querySelector('.cap-json-file input');
  const note=body.querySelector('[data-discovery-note]');
  const panel=note.closest('section'), result=body.querySelector('#cap-discovery');
  const options=body.querySelectorAll('[data-protocol]');
  const initialNote=note.textContent;
  let selected=protocols[0], example='', revision=0, edited=false;
  result.oninput=result.onchange=()=>{edited=true};
  function finishRead(){
    result.inert=false;
    panel.removeAttribute('aria-busy');
  }
  function reset(){
    ++revision;
    edited=false;
    finishRead();
    note.textContent=initialNote;
    invalidate();
  }
  spec.oninput=reset;
  for(const b of options)b.onclick=()=>{
    selected=protocols.find(p=>p.id===b.dataset.protocol);
    for(const el of options)el.setAttribute('aria-pressed',String(el===b));
  };
  function mayReplace(action){
    const dirty=edited||(spec.value.trim()&&spec.value!==example);
    return !upload||!dirty||window.confirm(action+'？尚未登记的修改将丢失。');
  }
  if(upload)upload.onchange=async()=>{
    const file=upload.files[0];
    upload.value='';
    if(!file||!mayReplace('替换当前目录内容'))return;
    const version=++revision;
    // Keep the existing registration intact if the replacement cannot be read.
    result.inert=true;
    note.textContent='正在读取本地文件…';
    panel.setAttribute('aria-busy','true');
    try{
      const text=await readLocal(file);
      if(revision!==version||!spec.isConnected)return;
      if(!text.trim())throw Error('empty');
      reset();
      spec.value=text;
      note.textContent='已读取 '+file.name+' · 待解析';
    }catch{
      if(revision===version)note.textContent='读取失败，原内容已保留。请使用 3 MiB 以内的 UTF-8 文件。';
    }finally{
      if(revision===version)finishRead();
    }
  };
  return {
    spec,
    mayRefresh:()=>mayReplace('更改启用状态并刷新连接器列表'),
    sampleSpec(){
      if(!mayReplace('替换当前目录内容'))return;
      example=JSON.stringify(selected.sample(capabilities),null,2);
      spec.value=example;
      reset();
    },
    start(){
      if(panel.hasAttribute('aria-busy'))throw Error('请等待目录文件读取完成。');
      if(!spec.value.trim())throw Error('请先提供目录内容或填入示例。');
      if(edited&&!mayReplace('重新解析目录'))return;
      edited=false;
      return ++revision;
    },
    current:version=>version===revision&&spec.isConnected
  };
}
