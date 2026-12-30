import {api,element,safeLink} from "./library.js";

const folded = text => text.toLowerCase().replace(/[\s‐‑–—-]+/g, "");
export function matchesPaper(paper, query) {
  if (!query) return true;
  const compact = folded(query);
  if (compact.length >= 4 && [paper.title, paper.short_name].some(s => s && folded(s).includes(compact))) return true;
  const authors = paper.authors || paper.discovery?.authors || paper.openalex?.authors;
  return [paper.id, paper.short_name, paper.title, paper.venue, paper.doi,
    Array.isArray(authors) ? authors.join(" ") : authors,
    paper.arxiv_id && "arxiv:" + paper.arxiv_id].some(s => s?.toLowerCase().includes(query.toLowerCase()));
}

export function paperUrl(id,hasFulltext) {
  const paper=encodeURIComponent(id);
  return hasFulltext===false ? "#papers?paper="+paper : "#source?paper="+paper+"&mode=original";
}
export function addButton(item,origin="catalog") {
  const wrap=element("span",undefined,"discover-action");
  const btn=element("button",item.personal_id?"查看题录":"保存题录到论文库","queue-paper");
  btn.type="button";
  btn.dataset.add=item.id;
  const note=element("small");
  note.setAttribute("role","status");
  wrap.append(btn,note);
  btn.onclick=async()=>{
    if(item.personal_id){location.hash=paperUrl(item.personal_id,false);return;}
    btn.disabled=true;
    note.textContent="";
    try {
      const paper=await api("/api/library/recommendations",{id:item.id,origin});
      item.personal_id=paper.id;
      item.status=paper.status;
      btn.textContent="查看题录";
      if(paper.status==="unread")note.textContent="已保存到论文库，标为未读。";
      window.dispatchEvent(new CustomEvent("paper-added",{detail:{item,paper}}));
    }catch(error){note.textContent=error.message;}
    finally{btn.disabled=false;}
  };
  return wrap;
}

export function paperLink(paper,label) {
  if(paper.is_public) return safeLink(label,paper.source_url)||element("span",label);
  const link=element("a",label);
  link.href=paperUrl(paper.id,paper.has_fulltext);
  return link;
}
