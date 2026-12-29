import {localFetch} from "./local-api.js";
import {bibTeX,copyText} from "./draft-export.js";
import {paperUrl} from "./discovery.js";

const labels = {title:"题名",authors:"作者",type:"出版类型",year:"年份",venue:"出处",doi:"DOI",arxiv_id:"arXiv 编号"};
const origins = {crossref:"Crossref",ieee:"IEEE Xplore",wos:"Web of Science",zotero:"Zotero",user:"手动核对",catalog:"论文库",recommendation:"推荐库",openalex:"OpenAlex 匹配版本",arxiv:"arXiv",pubmed:"PubMed",datacite:"DataCite"};
const types = {misc:"其他 / 待核对",article:"期刊论文",inproceedings:"会议论文",book:"书籍"};
const citation = record => ({kind:"citation",paper_id:record.paper_id,citekey:record.citekey,
  entry:structuredClone(record.entry)});
const equal = (a,b) => JSON.stringify(a) === JSON.stringify(b);
const sameRecord = (a,b) => a.citekey === b.citekey && Object.keys(labels).every(k => equal(a.entry[k],b.entry[k]));

async function request(path,values) {
  const response = await localFetch("/api/library/"+path,values ? {
    method:"PATCH",headers:{"Content-Type":"application/json"},body:JSON.stringify(values)
  } : {});
  const json = await response.json();
  if (!response.ok) throw Error(json.error?.message || "题录读取失败。");
  return json;
}
const lookup = (id,data) => request("bibliography/"+encodeURIComponent(id),data);

function make(tag,text="",cls="") {
  const el = document.createElement(tag);
  el.className = cls;
  el.textContent = text;
  return el;
}
function button(text,run,notice,cls) {
  const btn = make("button",text,cls);
  btn.type = "button";
  btn.onclick = async event => {
    event.stopPropagation();
    btn.disabled = true;
    if (notice) notice.textContent = "";
    try { await run(); }
    catch (error) {
      if (notice) notice.textContent = error.message;
      else throw error;
    } finally { btn.disabled = false; }
  };
  return btn;
}
function readerLink(id,title,ref={}) {
  const link = make("a",title);
  const params = new URLSearchParams({paper:id});
  if (ref.page) params.set("page",ref.page);
  if (ref.block_id) params.set("block",ref.block_id);
  link.href = ref.page || ref.block_id ? "#source?" + params : paperUrl(id,ref.has_fulltext);
  if (typeof ref.reader_url === "string") {
    try {
      const url = new URL(ref.reader_url,location.href);
      if (url.origin === location.origin && url.hash.startsWith("#source?")) link.href = url.hash;
    } catch { /* Rebuild the local route from the saved paper ID. */ }
  }
  return link;
}

async function copy(record,notice,command=false) {
  const bib = bibTeX(record);
  const text = command ? "\\cite{"+record.citekey+"}" : bib;
  if (await copyText(text,record.citekey + (command ? ".tex" : ".bib")))
    notice.textContent = command ? "已复制引用命令。" : "已复制 BibTeX。";
}

export function bibliographyButton(paper_id) {
  return button("题录与引用",() => openBibliography(paper_id),null,"bib-open");
}

function createField(name,record) {
  const label = make("label", "", "bib-field bib-"+name);
  const caption = make("span",labels[name]);
  const control = make(name==="authors" ? "textarea" : name==="type" ? "select" : "input");
  const source = origins[record.sources[name]] || "待核对";
  caption.append(make("small",source));
  control.name = name;
  control.setAttribute("aria-label",labels[name]);
  if (name==="type") {
    for (const [value,title] of Object.entries(types)) control.add(new Option(title,value));
  }
  if (name==="authors") {
    control.rows = 3;
    control.placeholder = "每行一位作者，保留原始顺序";
    caption.append(make("small","每行一位"));
  }
  if (name==="year") {control.inputMode="numeric"; control.maxLength=4;}
  control.value = name==="authors" ? record.entry.authors.join("\n") : record.entry[name] ?? "";
  label.append(caption,control);
  return label;
}

function changes(form,record) {
  const patch = {};
  for (const [key,value] of new FormData(form)) {
    let field = value.trim();
    if (key==="authors") field = field.split(/\r?\n/).map(s=>s.trim()).filter(Boolean);
    if (key==="year") {
      if (field && !/^[1-9]\d{3}$/.test(field)) throw Error("年份请填写四位数字或留空。");
      field = field ? Number(field) : null;
    }
    if (!equal(record.entry[key],field)) patch[key] = field;
  }
  return patch;
}

// The writer binds its callbacks once. Library-only dialogs never read a
// draft or modify one, even if a draft remains open behind the current page.
let writer;
export function openCitation(block,onDelete) {
  return openBibliography(block.paper_id,{block,onDelete,doc:writer?.getDraft()});
}

export async function openBibliography(id,{block,onDelete,doc}={}) {
  const dialog = make("dialog","","bib-dialog");
  dialog.setAttribute("aria-label","题录与引用");
  const head = make("div","","bib-toolbar"), area = make("div","","bib-area");
  const notice = make("p","","bib-notice");
  notice.setAttribute("role","status");
  const close = () => dialog.close();
  head.append(make("h2",block ? "正文引用" : "题录与引用"),button("关闭",close));
  const link = readerLink(id,"打开论文");
  link.addEventListener("click",close);
  dialog.append(head,link);
  if (block) {
    const snapshot = make("div","","bib-snapshot");
    const {venue,year} = block.entry;
    snapshot.append(make("strong","稿内快照 · "+block.citekey),
      make("p",block.entry.title || "题名待补"),make("p",[block.entry.authors?.join(" · ") || "作者待补",
        venue, year && !venue?.includes(String(year)) && year].filter(Boolean).join(" · "),"hint"));
    const actions = make("div","","bib-buttons");
    actions.append(button("复制稿内 BibTeX",()=>copy(block,notice),notice),
      button("复制稿内引用命令",()=>copy(block,notice,true),notice));
    if (onDelete) actions.append(button("删除此处引用",() => {
      if (doc && (doc!==writer.getDraft() || !doc.blocks.includes(block))) throw Error("稿件已切换。");
      close(); onDelete();
    },notice,"draft-danger"));
    snapshot.append(actions);
    dialog.append(snapshot);
  }
  area.textContent = "正在读取论文库题录…";
  dialog.append(area,notice);
  document.body.append(dialog);
  window.addEventListener("hashchange",close);
  dialog.onclose = () => {window.removeEventListener("hashchange",close); dialog.remove();};
  dialog.showModal();

  function draw(record) {
    if (!dialog.open) return;
    if (/^https?:\/\//i.test(record.source_url || "")) {
      link.href = record.source_url;
      link.textContent = "查看论文来源 ↗";
      link.target = "_blank";
      link.rel = "noopener";
    }
    const form = make("form","","bib-fields");
    form.onsubmit = event => event.preventDefault();
    for (const name of Object.keys(labels)) form.append(createField(name,record));
    area.replaceChildren(make("code","引用键 · "+record.citekey),form);
    if (record.matches_catalog===false)
      area.append(make("p","OpenAlex 记录对应其他出版版本，已排除该版本的作者等信息。","bib-warning"));
    if (record.missing.length)
      area.append(make("p","待核对 · "+record.missing.map(k=>labels[k]).join("、")+"。不完整条目以 @misc 导出。","bib-warning"));
    const actions = make("div","","bib-buttons");
    const requireSaved = () => {
      if (Object.keys(changes(form,record)).length) throw Error("请先保存刚才修改的题录。");
    };
    actions.append(button("保存题录",async () => {
      const patch = changes(form,record);
      if (!Object.keys(patch).length) {notice.textContent = "题录没有变化。"; return;}
      const fresh = await lookup(id,{...patch,revision:record.revision});
      draw(fresh);
      window.dispatchEvent(new CustomEvent("bibliography-saved", {detail:{id}}));
      notice.textContent = "题录已保存。已有稿件仍保留原快照。";
    },notice,"primary"),
    button("复制 BibTeX",() => {requireSaved(); return copy(record,notice);},notice),
    button("复制引用命令",() => {requireSaved(); return copy(record,notice,true);},notice));
    area.append(actions);
    if (!doc || doc!==writer?.getDraft()) return;
    const current = doc.blocks.filter(b=>b.kind==="citation" && b.paper_id===id);
    if (current.some(b=>!sameRecord(b,record))) {
      area.append(make("p","稿内快照和论文库题录不同。确认更新后，本稿同一论文的所有引用将采用上方题录。","bib-warning"),
        button("确认更新稿内 "+current.length+" 处引用",() => {
          requireSaved();
          if (doc!==writer.getDraft() || current.some(b=>!doc.blocks.includes(b))) throw Error("稿件已变化，请重新核对。");
          if (doc.blocks.some(b=>b.kind==="citation" && b.paper_id!==id && b.citekey===record.citekey))
            throw Error("引用键与其他论文冲突，请先检查稿内引用。");
          for (const item of current) Object.assign(item,citation(record));
          close();
          writer.renderDraft();
          writer.save();
        },notice));
      area.lastElementChild.scrollIntoView({block:"nearest"});
    }
  }
  try { draw(await lookup(id)); }
  catch (error) {
    area.textContent = error.message;
    const {arxiv_id,doi} = block?.entry || {};
    const pmid = /^pubmed:([1-9][0-9]{0,8})$/.exec(id);
    const external = arxiv_id ? "https://arxiv.org/abs/"+encodeURIComponent(arxiv_id)
      : doi ? "https://doi.org/"+doi.replace(/^https?:\/\/(?:dx\.)?doi\.org\//i,"")
      : pmid ? "https://pubmed.ncbi.nlm.nih.gov/"+pmid[1]+"/" : "";
    if (external) {
      link.href = external;
      link.target = "_blank";
      link.rel = "noopener";
      link.textContent = "从稿内标识符查看论文 ↗";
    }
  }
}

// One paper may belong to all three groups. Store each page/block at most once.
function groups(doc) {
  const sources = new Map(), cited = new Map();
  doc.blocks.forEach((block,index) => {
    if (block.kind==="citation") {
      if (!cited.has(block.paper_id)) cited.set(block.paper_id,[]);
      cited.get(block.paper_id).push({block,index});
      return;
    }
    const source = block.source || block.card;
    if (!source) return;
    const refs = source.sources?.length ? source.sources : [source];
    for (const ref of refs) {
      const id = ref.paper_id || source.paper_id;
      if (!id) continue;
      if (!sources.has(id)) sources.set(id,{name:source.paper_name,refs:new Map(),check:false});
      const row = sources.get(id);
      if (block.kind==="reference" || block.kind==="figure_layout") row.check = true;
      row.refs.set([ref.page,ref.block_id].join(":"),ref);
    }
  });
  return {sources,cited,linked:new Set(doc.paper_ids)};
}

export function mountReferences({root,getDraft,save,insertBlock,renderDraft,locate}) {
  writer = {getDraft,save,renderDraft};
  let lastDoc,query="",serial=0;
  return async function refresh() {
    const doc = getDraft(), seq = ++serial;
    if (!doc) return;
    if (doc!==lastDoc) query = "";
    lastDoc = doc;
    const live = () => getDraft()===doc && serial===seq;
    const search = make("input"), result = make("div");
    search.type = "search";
    search.placeholder = "搜索论文标题、简称或编号";
    search.setAttribute("aria-label","搜索参考文献");
    search.value = query;
    const note = make("p","只有插入正文的引用会进入参考文献。","hint");
    root.replaceChildren(note,search,result);
    const papers = new Map();
    function draw() {
      if (!live()) return;
      const {sources,cited,linked} = groups(doc);
      const title = id=>papers.get(id)?.title || cited.get(id)?.[0].block.entry.title || sources.get(id)?.name || id;
      const selected = new Set([...sources.keys(), ...linked, ...cited.keys()]);
      result.replaceChildren();
      const sections = [["素材出处",sources.keys()],["关联文献",linked],["正文已引用",cited.keys()],
        ["论文库",[...papers.keys()].filter(id=>!selected.has(id))]];
      for (const [name,keys] of sections) {
        const ids = [...keys].filter(id=>[id,title(id),papers.get(id)?.short_name,cited.get(id)?.[0].block.entry.title]
          .join(" ").toLowerCase().includes(query.toLowerCase()));
        const section = make("section","","bib-group");
        section.append(make("h3",name+" · "+ids.length));
        result.append(section);
        for (const id of ids) {
          const row = make("div","","draft-ref");
          const entry = papers.get(id), source = sources.get(id), used = cited.get(id) || [];
          const block = used[0]?.block;
          const link = readerLink(id,entry?.short_name || title(id),entry);
          row.append(link);
          if (link.textContent!==title(id)) row.append(make("p",title(id),"hint"));
          const info = make("p","","bib-buttons");
          if (name==="素材出处") {
            for (const ref of source.refs.values()) {
              const label = [ref.page && "第 "+ref.page+" 页",ref.block_id].filter(Boolean).join(" · ");
              if (label) info.append(readerLink(id,label,ref));
            }
            if (source.check && !block) row.append(make("small","包含摘录或原图，请核对引用与署名。"));
          } else if (name==="正文已引用") {
            info.append(make("code",block.citekey));
            used.forEach(({index},i)=>info.append(button("定位 "+(i+1),()=>locate(index))));
            if (used.some(item=>!sameRecord(block,item.block))) row.append(make("small","稿内快照冲突，请核对题录。"));
          }
          const status = make("p","","bib-notice"), actions = make("div","","bib-buttons");
          status.setAttribute("role","status");
          const linkedNow = linked.has(id);
          actions.append(button(linkedNow ? "取消关联" : "关联文献",() => {
            if (!live()) return;
            doc.paper_ids = linkedNow ? doc.paper_ids.filter(other=>other!==id) : [...doc.paper_ids,id];
            save(); draw();
          },status),
          button("插入引用",async () => {
            const current = block || await lookup(id);
            if (!live()) return;
            if (used.some(item=>!sameRecord(current,item.block)))
              throw Error("同一论文有不同快照，请先补全题录并确认更新。");
            if (doc.blocks.some(b=>b.kind==="citation" && b.paper_id!==id && b.citekey===current.citekey))
              throw Error("引用键与其他论文冲突，请先核对题录。");
            insertBlock(citation(current));
          },status,"primary"),
          button("复制 BibTeX",async()=>copy(block || await lookup(id),status),status),
          button("补全题录",()=>openBibliography(id,{doc,block}),status));
          row.append(info,actions,status);
          section.append(row);
        }
      }
    }
    search.oninput = () => {query=search.value.trim();draw();};
    draw();
    try {
      const data = await request("papers");
      for (const paper of data.papers) papers.set(paper.id,paper);
      draw();
    } catch (error) {note.textContent = error.message+" 可继续使用稿内快照。";}
  };
}
