export const h = x => String(x??'').replace(/[&<>"']/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
export const base = '/api/capabilities';
export const post = (ctx,path,body)=>ctx.api(base+path,{method:'POST',body});
export const opts = (entries,choice)=>entries.map(([v,k])=>`<option value="${h(v)}" ${v===choice?'selected':''}>${h(k)}</option>`).join('');
export const field = (label,name,contents)=>`<label class="field">${h(label)}<select name="${h(name)}">${contents}</select></label>`;
export const badge = (s,kind='')=>`<span class="badge ${kind}">${h(s)}</span>`;
export const button = (s,action,primary=false,att='')=>`<button class="btn${primary?' primary':''}" type="button" data-cap="${h(action)}" ${att}>${h(s)}</button>`;
export const table = (labels,values,name='')=>`<div class="table-wrap${name?' cap-scroll':''}"${name?` role="region" aria-label="${h(name)}" tabindex="0"`:''}><table><thead><tr>${labels.map(x=>'<th>'+h(x)+'</th>').join('')}</tr></thead><tbody>${values.map(row=>'<tr>'+row.map(x=>'<td>'+x+'</td>').join('')+'</tr>').join('')}</tbody></table></div>`;
export const tip = (html,warning=false)=>`<div class="cap-hint${warning?' is-warning':''}">${html}</div>`;
export const time = x => new Date(x).toLocaleString('zh-CN',{hour12:false});
export const tabs = (items,key)=>`<nav class="cap-tabs" aria-label="切换工作区">${items.map(([page,title])=>`<a href="#${page}" ${page===key?'aria-current="page"':''}>${title}</a>`).join('')}</nav>`;
export const title = (label,text,extra='')=>`<div class="page-head"><div><h1>${h(label)}</h1><p>${h(text)}</p></div>${extra}</div>`;
export const jsonBlock = obj=>`<pre class="cap-json">${h(JSON.stringify(obj,null,2))}</pre>`;
export const listen = (root, actions) => {
  root.onclick=async e=>{
    const b=e.target.closest('button[data-cap]');
    if(!b||b.disabled) return;
    const fn=actions[b.dataset.cap];
    if(!fn) return;
    const form=b.closest('form');
    if(form && !form.reportValidity()) return;
    const message=root.querySelector('[data-cap-errors]');
    message?.replaceChildren();
    b.disabled=true;
    try {
      await fn(b,form?Object.fromEntries(new FormData(form)):null);
    } catch(err) {
      if(message) {
        message.textContent=err.message || '操作失败，请核对输入。';
        message.scrollIntoView({block:'nearest'});
      }
    } finally {b.disabled=false}
  };
  root.onsubmit=e=>{e.preventDefault();e.target.querySelector('button.primary[data-cap]')?.click()};
};
export const errorBox = '<div data-cap-errors role="alert" class="cap-error"></div>';
export const apiToken = ()=>crypto.randomUUID?.() ?? String(Date.now()) + Math.random().toString(16).slice(2);
export function readLocal(file) {
  if (!file) return Promise.resolve('');
  if (file.size>3*1024*1024) throw Error('文件不能超过 3 MiB。');
  return file.arrayBuffer().then(bytes=>new TextDecoder('utf-8',{fatal:true}).decode(bytes));
}

