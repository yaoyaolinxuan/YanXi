import {api,element,safeLink} from "./library.js";

export const paperUrl=id=>"#source?paper="+encodeURIComponent(id);
export function addButton(item,origin="catalog",read=false) {
  const wrap=element("span",undefined,"discover-action");
  const btn=element("button",read?"加入并阅读":"＋ 加入待读",read?"primary":"queue-paper");
  btn.type="button";
  btn.dataset.add=item.id;
  const note=element("small");
  note.setAttribute("role","status");
  wrap.append(btn,note);
  btn.onclick=async()=>{
    if(item.personal_id){location.hash=paperUrl(item.personal_id);return;}
    btn.disabled=true;
    note.textContent="";
    try {
      const paper=await api("/api/library/recommendations",{id:item.id,origin});
      item.personal_id=paper.id;
      window.dispatchEvent(new CustomEvent("paper-added",{detail:{item,paper}}));
      if(read)location.hash=paperUrl(paper.id);
      else btn.textContent="已加入 · 去阅读";
    }catch(error){note.textContent=error.message;}
    finally{btn.disabled=false;}
  };
  return wrap;
}

export function paperLink(paper,label) {
  if(paper.is_public) return safeLink(label,paper.source_url)||element("span",label);
  const link=element("a",label);
  link.href=paperUrl(paper.id);
  return link;
}
