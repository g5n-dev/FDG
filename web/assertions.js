// Evaluating a subset always creates a new diagnostic report. It cannot close a case.
export function renderAssertions(ctx, host, sample, data, result, issue) {
 const {esc, api, toast, user} = ctx;
 const r = value => result(value,esc);
 const latest = host.querySelector("#result");
 const form = host.querySelector("form");
 const submit = form.querySelector("button");
 const preview = document.createElement("button");
 preview.type = "button";
 preview.textContent="预览判定";
 submit.before(preview);
 const comparison=document.createElement("div");
 comparison.className="stack";
 host.querySelector("#history").before(comparison);
 const statuses={pass:"通过",fail:"失败",unknown:"未知",error:"执行异常"};
 const changes={same:"保持",fixed:"修复",regressed:"新增错误",left:"仅 A 可判",right:"仅 B 可判",neither:"均不可判"};
 const timestamp=x=>new Date(x).toLocaleString("zh-CN",{hour12:false});
 const scope=run=>(run.report.mode==="full"?"全轨迹":"仅对话")+" · "+(run.report.fields||Object.keys(run.report.rules||{})).join("、");
 const summary=run=>timestamp(run.created_at)+" · 金标 v"+ run.gold_version +" · "+scope(run);
 let draft, previewDigest, seq=0;
 function expected(){
  const g=data.gold.find(g=>g.revision===+form.elements.gold.value);
  host.querySelector("#assertion").innerHTML=`<div class="stack"><b>选择判定字段</b>
  <div class="row">${Object.entries(g.expectation).map(([key,v])=>`<label><input type="checkbox" name="field" value="${esc(key)}" checked> ${esc(key)} · ${esc(v)}</label>`).join("")}</div>
  <small>每个检查点只计一次。预览不存档，只测部分字段的报告不能用于关闭问题。</small>
  <details><summary>来源与证据引用</summary><pre>${esc(JSON.stringify({source:g.source,evidence:g.evidence},null,2))}</pre></details></div>`;
 }
 function history() {
  host.querySelector("#history").innerHTML=data.history.map(x=>`<details style="padding:9px 0"><summary>${esc(summary(x))}　·　通过 ${x.report.passed} / ${x.report.known}<br><small>报告编号 · <code>${esc(x.id)}</code></small></summary>${r(x.report)}</details>`).join("")||"<small>暂无评测记录</small>";
  if(data.history.length<2) return;
  const options=data.history.map((x,i)=>`<option value="${i}">${data.history.length-i} · ${esc(summary(x))}</option>`).join("");
  comparison.innerHTML=`<div class="grid2"><label class="field">报告 A<select>${options}</select></label><label class="field">报告 B<select>${options}</select></label></div>
  <div><button type="button">对比共同可判项</button></div><div data-comparison class="stack" aria-live="polite"></div>`;
  const [a,b]=comparison.querySelectorAll("select"), out=comparison.querySelector("[data-comparison]");
  a.value="1";b.value="0";
  a.onchange=b.onchange=()=>{seq++;out.replaceChildren()};
  comparison.querySelector("button").onclick=async()=>{
   const turn=++seq;
   const params=new URLSearchParams({left:data.history[a.value].id,right:data.history[b.value].id});
   try{
    const v=await api("/api/evaluations/compare?"+params);
    if(seq!==turn)return;
    out.innerHTML=`<div class="wb-callout">共同可判 ${v.common} 项　${v.common?"A 通过 "+v.left_pass+" / "+v.common+"　B 通过 "+v.right_pass+" / "+v.common:"通过率不可计算"}
     <p>仅 A 可判 ${v.only_left}　仅 B 可判 ${v.only_right}　均不可判 ${v.neither}</p></div>
     <div class="table-wrap"><table><thead><tr><th>检查点</th><th>A</th><th>B</th><th>变化</th></tr></thead><tbody>${v.items.map(x=>`<tr><td>第 ${esc(x.turn)} 轮 · ${esc(x.stage)}</td><td>${statuses[x.left]}</td><td>${statuses[x.right]}</td><td>${changes[x.outcome]}</td></tr>`).join("")}</tbody></table></div>`;
   }catch(e){if(seq===turn)out.textContent=e.message}
  };
 }
 async function run(previewOnly){
  if(!previewOnly&&previewDigest===null)return;
  const fields=new FormData(form).getAll("field");
  if(!fields.length){toast("请至少勾选一个判定字段。","error");return}
  const body={fields,mode:form.elements.mode.value,gold_version:+form.elements.gold.value,sample_revision:sample.revision};
  if(issue)body.issue=issue;
  // Keep the save blocked after a failed preview until it can be checked.
  if(previewOnly)previewDigest=null;
  else if(previewDigest)body.preview_digest=previewDigest;
  const key=JSON.stringify(body);
  if(!previewOnly&&(!draft || draft.key!==key))draft={key,op:crypto.randomUUID()};
  if(!previewOnly)body.operation_id=draft.op;
  const inputs=Array.from(form.querySelectorAll("button,select,input"));
  inputs.forEach(item=>item.disabled=true);
  try{
   const reply=await api("/api/samples/"+encodeURIComponent(sample.id)+"/evaluate"+(previewOnly?"/preview":""),{method:"POST",body});
   if(previewOnly){
    if(reply?.draft!==true||!reply.report||!/^[a-f0-9]{64}$/.test(reply.preview_digest))throw Error("预览回执不完整，请重新预览。");
    previewDigest=reply.preview_digest;
   }else if(reply?.operation_id!==body.operation_id||!/^eval_[\w-]{20}$/.test(reply.id)||
            reply.report?.gold!==body.gold_version||reply.report?.mode!==body.mode||!Array.isArray(reply.report?.checks)){
    throw Error("未能核对本次评测回执，请保持选项不变，再次运行评测核对原记录。");
   }
   latest.innerHTML="<h3>"+(previewOnly?"预览 · 未保存":"本次评测 · 已保存")+"</h3>"+(previewOnly?"":"<small>报告编号 · <code>"+esc(reply.id)+"</code></small>")+r(reply.report);
   if(!previewOnly){
    draft=null;
    previewDigest=undefined;
    if(!data.history.some(x=>x.id===reply.id))data.history.unshift({...reply,gold_version:reply.report.gold});
    history();
   }
  }catch(error){
   if(previewDigest&&error.status===409)previewDigest=null;
   latest.innerHTML='<p role="alert" class="err">'+esc(error.message)+'</p>';
  }finally{
   inputs.forEach(item=>item.disabled=false);
   submit.disabled=previewDigest===null;
  }
 }
 form.addEventListener("change",()=>{latest.replaceChildren();draft=null;previewDigest=undefined;submit.disabled=false});
 form.elements.gold.onchange=expected;
 form.onsubmit=e=>{e.preventDefault();return run(false)};
 preview.onclick=()=>run(true);
 expected();history();
 if(!issue&&data.history.length)latest.innerHTML="<h3>最近一次评测</h3>"+r(data.history[0].report);
}

