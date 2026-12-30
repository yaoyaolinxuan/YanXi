// A single local picker for adding papers and managing either list.
// The catalog owns identity and attachments. Only the mark or trash flag changes.
import {api, element} from "./library.js";
import {localFetch} from "./local-api.js";
import {joinReading} from "./paper-import.js";
import {readingStates, recordPaperActivity, researchTitle} from "/reading/research.js";

export async function setMark(id, status, expected) {
  const response = await localFetch("/api/library/papers/" + encodeURIComponent(id) + "/status", {
    method:"PATCH", headers:{"Content-Type":"application/json"},
    body:JSON.stringify({status, expected}), signal:AbortSignal.timeout(15000)
  });
  const data = await response.json();
  if (!response.ok) throw Error(data.error?.message || "未能保存阅读状态。");
  if (data.status !== status) throw Error("阅读状态已有变化，请刷新后重试。");
  recordPaperActivity(id, "修改阅读标记");
  return data;
}

// Apply the same guarded changes from the catalog picker and the inline desk.
export async function updatePapers(selected, action, report) {
  const updates=[], failures=[];
  for(const p of selected) {
    report("正在处理 "+(updates.length+failures.length+1)+" / "+selected.length);
    try {
      if(action==="trash") {
        const result=await api("/api/library/papers/"+encodeURIComponent(p.id)+"/trash",{},AbortSignal.timeout(15000));
        if(result?.id!==p.id || !result.is_trashed) throw Error("未能确认删除结果，请刷新后重试。");
        updates.push({paper:p.id,is_trashed:true});
        p.is_trashed=true;
      } else {
        const result=action==="join" ? await joinReading(p.id,{notify:false}) : await setMark(p.id,action,p.status);
        p.status=result.status;
        updates.push({paper:p.id,mark:p.status});
      }
    } catch(e) {failures.push((p.short_name||p.title)+" · "+e.message);}
  }
  return {updates, failures};
}

export function mountMembership(completed) {
  const dialog = element("dialog");
  dialog.id = "paper-membership";
  dialog.setAttribute("aria-labelledby","membership-title");
  dialog.innerHTML = `
    <header><h2 id="membership-title"></h2><button type="button" data-close>关闭</button></header>
    <p class="membership-hint"></p>
    <div class="membership-filters">
      <input type="search" autofocus aria-label="搜索本地论文库" placeholder="标题、作者、关键词或编号">
      <select name="status" aria-label="当前状态"></select>
      <select name="file" aria-label="全文状态"><option value="">全部全文状态</option><option value="yes">已有全文</option><option value="no">仅题录</option></select>
      <select name="year" aria-label="年份"></select>
      <select name="source" aria-label="来源"></select>
      <select name="order" aria-label="排序"><option value="">默认排序</option><option value="year">年份降序</option><option value="title">标题排序</option></select>
    </div>
    <div class="membership-summary"><label><input type="checkbox" name="all"> 全选当前结果</label>
      <span id="membership-count"></span><button type="button" data-clear>清空选择</button></div>
    <div id="membership-list" role="group" aria-label="选择论文"></div>
    <p role="alert"></p>
    <footer><span role="status"></span><select name="operation" aria-label="批量操作"></select>
    <button type="button" data-cancel>取消</button><button class="primary" type="button" data-save>确认导入</button></footer>`;
  document.body.append(dialog);
  const q = name => dialog.querySelector(name);
  const query=q("input[type=search]"), mark=q("[name=status]"), file=q("[name=file]");
  const year=q("[name=year]"), source=q("[name=source]"), order=q("[name=order]");
  const operation=q("[name=operation]"), all=q("[name=all]"), list=q("#membership-list");
  const save=q("[data-save]"), notice=q("[role=status]"), error=q("[role=alert]");
  const picked=new Set();
  let rows=[], visible=[], mode, busy=false, confirming=false, ticket=0;
  const names={arxiv:"arXiv",openreview:"OpenReview",local:"本地上传",pubmed:"PubMed",
    ieee:"IEEE Xplore",wos:"Web of Science",crossref:"Crossref",zotero:"Zotero",openalex:"OpenAlex",other:"其他"};
  const origin=p=>p.source || (p.arxiv_id ? "arxiv" : p.id.split(":")[0]);
  const canSelect=p=>mode!=="import" || p.status==="unread";
  function updateCount() {
    const selected=visible.filter(p=>picked.has(p.id)).length;
    const eligible=visible.filter(canSelect).length;
    all.indeterminate=selected>0 && selected<eligible;
    all.checked=eligible>0 && selected===eligible;
    all.disabled=!eligible;
    q("#membership-count").textContent=visible.length+" 篇 · 已选 "+picked.size+" 篇";
    q("[data-clear]").disabled=!picked.size;
    save.disabled=!picked.size || busy;
    save.textContent=mode==="import" ? "确认导入" : confirming ? "确认移入回收站" : "应用到所选论文";
  }
  function resetConfirmation() {
    confirming=false;
    notice.textContent=error.textContent="";
  }
  function render() {
    resetConfirmation();
    const terms=query.value.toLowerCase().trim().split(/\s+/);
    visible=rows.filter(p=>{
      if(mark.value && p.status!==mark.value) return false;
      if(file.value && p.has_fulltext!==(file.value==="yes")) return false;
      if(year.value && String(p.publication_year || p.year)!==year.value) return false;
      if(source.value && origin(p)!==source.value) return false;
      return terms.every(t=>p.search.includes(t));
    });
    if(order.value==="year")visible.sort((a,b)=>(b.publication_year||b.year||0)-(a.publication_year||a.year||0));
    if(order.value==="title")visible.sort((a,b)=>a.title.localeCompare(b.title,"zh"));
    const fragment=document.createDocumentFragment();
    for(const p of visible) {
      const row=element("label"), box=element("input"), info=element("span");
      box.type="checkbox";
      box.dataset.id=p.id;
      box.disabled=!canSelect(p);
      box.checked=picked.has(p.id);
      box.onchange=()=>{
        if(box.checked)picked.add(p.id);
        else picked.delete(p.id);
        resetConfirmation();
        updateCount();
      };
      info.append(element("strong",researchTitle(p) || p.title),
        element("small",[p.publication_year||p.year,names[origin(p)]||origin(p),p.short_name,
          p.has_fulltext?"已有全文":"待补全文"].filter(Boolean).join(" · ")));
      row.append(box, info, element("span",canSelect(p)?readingStates[p.status]:"已在工作台"));
      fragment.append(row);
    }
    list.replaceChildren(fragment);
    if(!visible.length)list.append(element("p",rows.length?"没有符合条件的论文，试试调整筛选。":"暂无论文。","empty"));
    updateCount();
  }
  function toggleLock(value) {
    busy=value;
    for (const el of dialog.querySelectorAll("header, footer, .membership-summary, .membership-filters, #membership-list")) el.inert=value;
    save.disabled=value || !picked.size;
  }
  async function open(next) {
    const current=++ticket;
    mode=next;
    const importing=mode==="import", desk=mode==="desk";
    q("h2").textContent=importing?"从论文库导入":desk?"批量管理工作台":"批量管理论文库";
    q(".membership-hint").textContent=importing?
      "加入后标为待读。仅有题录也可加入，之后可在工作台补充全文。":
      "标为未读会移回论文库，保留全文和阅读成果。选择会跨筛选保留。";
    mark.replaceChildren(new Option("全部状态",""),...Object.entries(readingStates)
      .filter(([key])=>!desk||key!=="unread").map(([key,label])=>new Option(label,key)));
    if(importing)mark.value="unread";
    file.value=order.value=query.value="";
    operation.hidden=importing;
    operation.replaceChildren(new Option("加入工作台（保留已有进度）","join"),
      ...Object.entries(readingStates).map(([k,v])=>new Option(k==="unread"?"移回论文库（未读）":"标为"+v,k)),
      new Option("直接删除（移入回收站）","trash"));
    if(desk){ operation.options[0].remove(); operation.value="unread"; }
    picked.clear();
    rows=visible=[];
    resetConfirmation();
    updateCount();
    list.textContent="正在读取本地论文库…";
    dialog.showModal();
    try {
      const data=await api("/api/library/papers?scope="+(desk?"reading":"mine"));
      if (!dialog.open || current!==ticket)return;
      rows=data.papers.filter(p=>!p.is_public && !p.is_trashed).map(p=>({...p,
        search:[p.id,p.title,researchTitle(p),p.short_name,p.arxiv_id,p.doi,p.venue,p.authors,p.topic,p.abstract].join(" ").toLowerCase()}));
      const years=[...new Set(rows.map(p=>p.publication_year || p.year).filter(Boolean))].sort((a,b)=>b-a);
      year.replaceChildren(new Option("全部年份",""),...years.map(v=>new Option(v,v)));
      source.replaceChildren(new Option("全部来源",""),...[...new Set(rows.map(origin))].map(v=>new Option(names[v]||v,v)));
      render();
    } catch(e) {
      if(current!==ticket)return;
      const retry=element("button","重试");
      retry.onclick=()=>{dialog.close();open(next);};
      list.replaceChildren(e.message, retry);
    }
  }
  for(const [id,next] of [["from-library","import"],["catalog-bulk","catalog"]])
    document.getElementById(id).onclick=()=>open(next);
  q("[data-close]").onclick=q("[data-cancel]").onclick=()=>dialog.close();
  dialog.oncancel=e=>{if(busy)e.preventDefault();};
  query.oninput=render;
  for(const filter of [mark,file,year,source,order])filter.onchange=render;
  operation.onchange=()=>{resetConfirmation();updateCount();};
  all.onchange=()=>{
    for(const p of visible.filter(canSelect))if(all.checked)picked.add(p.id);else picked.delete(p.id);
    render();
  };
  q("[data-clear]").onclick=()=>{picked.clear();render();};
  save.onclick=async()=>{
    if(busy||!picked.size)return;
    const action=mode==="import"?"join":operation.value;
    if(action==="trash" && !confirming) {
      confirming=true;
      notice.textContent="将从论文库和工作台移除所选 "+picked.size+" 篇，可在回收站恢复。";
      updateCount();
      return;
    }
    const selected=rows.filter(p=>picked.has(p.id));
    toggleLock(true);
    const {updates, failures}=await updatePapers(selected,action,text=>{notice.textContent=text;});
    for(const update of updates)picked.delete(update.paper);
    toggleLock(false);
    if(updates.length)completed(updates,mode);
    if(!failures.length){dialog.close();return;}
    rows=rows.filter(p=>!p.is_trashed && (mode!=="desk"||p.status!=="unread"));
    render();
    error.textContent=failures.length+" 篇未完成。"+failures.slice(0,2).join(" / ");
  };
  return open;
}
