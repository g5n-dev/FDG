const basic = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json";

// Only a column of source text, draft fields and one sealing button is supported.
export function inspection(message,esc) {
 const c=message?.createSurface;
 if(message?.version!=="1.0" || c?.catalogId!==basic || c.sendDataModel!==false || !/^review_[a-f0-9]{24}$/.test(c.surfaceId))throw Error("catalog");
 const list=c.components;
 if(!Array.isArray(list)||list.length>503||list.length<3)throw Error("tree");
 const [root,...children]=list, caption=children.pop(), button=children.pop();
 if(root.id!=="root"||root.component!=="Column"||!Array.isArray(root.children)||root.children.length!==children.length+1||root.children.at(-1)!=="seal")throw Error("tree");
 const ev=button.action?.event;
 if(button.component!=="Button"||button.id!=="seal"||button.child!=="caption"||caption.id!=="caption"||caption.component!=="Text"||caption.text!=="确认送审并封存"||ev?.name!=="sealReview")throw Error("event");
 const context=ev.context;
 if(!Number.isSafeInteger(context?.revision)|| !/^seal_[0-9a-f]{40}$/.test(context.operationId))throw Error("event");
 const fields=[];
 const html=children.map((item,i)=>{
   if(root.children[i]!==item.id)throw Error("tree");
   if(item.component==="Text" && item.id==="text"+i && typeof item.text==="string")return "<div>"+esc(item.text)+"</div>";
   if(item.component!=="TextField"||item.id!=="field"+fields.length||typeof item.label!=="string")throw Error("component");
   if(item.value?.["@path"]!=="/values/"+item.id || context[item.id]?.["@path"]!==item.value["@path"] || typeof c.dataModel?.values?.[item.id]!=="string")throw Error("path");
   fields.push(item.id);
   return `<label class="field">${esc(item.label)}<input data-bound="${item.id}" name="${item.id}" required maxlength="500" autocomplete="off" value="${esc(c.dataModel.values[item.id])}"></label>`;
 }).join("");
 if(Object.keys(context).length!==fields.length+2||Object.keys(c.dataModel.values).length!==fields.length)throw Error("path");
 return {html, action(form){
   const data=new FormData(form);
   const payload={revision:context.revision,operationId:context.operationId};
   for(const key of fields)payload[key]=data.get(key);
   return {version:"1.0",action:{surfaceId:c.surfaceId,sourceComponentId:"seal",name:ev.name,timestamp:new Date().toISOString(),context:payload}};
 }};
}

