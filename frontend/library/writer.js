import {api, clipImage, element, isOutline, listCards, kindNames, makeTypeFilter, safeLink, sourceRefs} from "./library.js";

import {openFigureEditor,getFigureSVG} from "./figure-editor.js";
import {mountReferences,openCitation} from "./bibliography.js";
import {openFormula,renderFormula} from "./formula.js";
import {openWritingAssistant} from "./ai-writing.js";
import {newText,inline,sectionEnd,sibling,moveSection,outlinePairs,focusText,paragraph} from "./writing-body.js";

import {mountDraftLibrary, showDialog} from "./draft-library.js";
import {mountExperiments} from "./experiments.js";
import {openExportDialog,copyText,serializeBlocks,exportFigure} from "./draft-export.js";

const $ = s => document.querySelector(s);
let draft = null;
function save() { library.save(); }
let caret = {index:0,offset:0};
function autoHeight(box) {
  if (!box.offsetWidth) return;
  box.style.height = "auto";
  box.style.height = box.scrollHeight + 3 + "px";
}
function svgImage(svg, alt) {
  const image = element("img");
  image.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg);
  image.alt = alt;
  return image;
}


function textField(labelText, initial, update, options={}) {
  const label = element("label", undefined, "draft-field");
  const caption = element("span", labelText, options.hideLabel ? "visually-hidden" : "draft-label");
  const control = element(options.singleLine ? "input" : "textarea");
  control.value = initial ?? "";
  if (!options.singleLine) control.rows = options.rows || 2;
  if (options.placeholder) control.placeholder = options.placeholder;
  if (options.name) control.dataset.field = options.name;
  control.addEventListener("input", () => {
    update(control.value);
    if (!options.singleLine) autoHeight(control);
    save();
  });
  label.append(caption,control);
  return label;
}

function button(label, action) {
  const el = element("button", label);
  el.type = "button";
  el.addEventListener("click", action);
  return el;
}

function renderFigure(block,index) {
  const figure = element("figure",undefined,"figure-block");
  const generic = block.kind === "figure_layout";
  const title = generic ? block.spec.title : (block.edits?.title?.text ?? block.spec.title);
  const caption = element("figcaption",title);
  const actions = element("div",undefined,"figure-actions");
  const feedback = element("span");
  feedback.setAttribute("role","status");
  const outputSVG=()=>getFigureSVG(block);
  actions.append(
    button("编辑图表", () => openChart(block.card,index)),
    button("下载 SVG", () => outputSVG().then(svg => exportFigure(svg,title,"svg")).catch(error=>{ feedback.textContent=error.message; })),
    button("移除图表", () => removeBlock(index)),
  );
  const image = generic ? clipImage(block.card) : svgImage(block.svg,title);
  if (image) {
    figure.append(image);
    if (generic) {
      outputSVG().then(svg => {image.src = svgImage(svg,title).src;}).catch(error=>{ feedback.textContent=error.message; });
    }
  }
  figure.append(caption,sourceRefs(block.card),actions,feedback);
  if (block.experiment) {
    const source=block.experiment;
    const version = source.source==="run" ? "运行 "+(source.run_id || source.experiment_id) : "第 "+source.version+" 版";
    const link=element("a",[source.name,source.metric,version].join(" · ")+(source.modified ? "（数据已手动修改）" : ""));
    const query=new URLSearchParams({id:source.experiment_id,draft:draft.id});
    if (source.source!=="run") query.set("version",source.version);
    link.href="#experiments?"+query;
    const evidence=element("div",undefined,"draft-evidence");
    evidence.append(link,experiments.sourceNotice(source,latest=>experiments.compareBlock(block,index,latest)));
    figure.append(evidence);
  }
  return figure;
}

function renderOutline(block, section) {
  const list = element("ol", undefined, "outline-steps");
  const steps = block.content.steps;
  function drawRows() {
    list.replaceChildren();
    for (const [i,step] of steps.entries()) {
      const row = element("li");
      row.append(
        textField("第 " + (i+1) + " 段标题",step.heading,v => step.heading=v,
                  {singleLine:true, name:"heading", hideLabel:true, placeholder:"段落标题"}),
        textField("第 " + (i+1) + " 段写作提示与内容",step.prompt,v => step.prompt=v,
                  {name:"prompt", hideLabel:true, placeholder:"写下本段要展开的内容"}),
      );
      const remove = button("移除本段", () => { steps.splice(i,1); drawRows(); save(); });
      remove.setAttribute("aria-label","移除第 " + (i+1) + " 段");
      row.append(remove); list.append(row);
    }
    list.querySelectorAll("textarea").forEach(autoHeight);
  }
  section.append(list,button("添加一段", () => {
    steps.push({heading:"",prompt:""}); drawRows(); save();
    list.lastElementChild.querySelector("input").focus();
  }));
  drawRows();
}

function renderPaperOutline(block, section) {
  const list = element("ol", undefined, "outline-steps paper-steps");
  const steps = block.content.steps;
  const expanded = new Set();
  function draw() {
    list.replaceChildren();
    const parents = [list];
    let previous;
    for (const [index, step] of steps.entries()) {
      const level = previous ? Math.max(1, Math.min(step.level || 1, parents.length + 1)) : 1;
      if (level > parents.length) {
        const details = element("details");
        const owner = previous;
        details.open = expanded.has(owner);
        details.ontoggle = () => {
          if (details.open) expanded.add(owner); else expanded.delete(owner);
          if (details.open) details.querySelectorAll("textarea").forEach(autoHeight);
        };
        const children = element("ol", undefined, "paper-children");
        details.append(element("summary", "下属小节"), children);
        parents.at(-1).lastElementChild.append(details);
        parents.push(children);
      }
      parents.length = level;
      const row = element("li");
      const unit = level === 1 ? "章" : "节";
      const name = "第 " + (index+1) + " 个章节";
      row.append(
        textField(name + "标题", step.heading, v => step.heading=v,
                  {singleLine:true, name:"heading", hideLabel:true, placeholder:"章节标题"}),
        textField(name + "内容", step.prompt, v => step.prompt=v,
                  {name:"prompt", hideLabel:true, placeholder:"写下这一节要回答的问题或正文"}),
      );
      if (step.source_url) {
        const original = [step.number, step.source_heading].filter(Boolean).join(" ");
        const label = [original, "原文第 " + step.page + " 页 ↗"].filter(Boolean).join(" · ");
        const link = safeLink(label, step.source_url);
        if (link) row.append(link);
      }
      let end = index+1;
      while (end < steps.length && steps[end].level > level) end++;
      const controls = element("div", undefined, "paper-step-actions");
      if (level < 3) controls.append(button("添加小节", () => {
        const child = {level:level+1, heading:"", prompt:""};
        steps.splice(end,0,child); expanded.add(step); draw(); save();
        list.querySelectorAll('[data-field="heading"]')[end].focus();
      }));
      controls.append(button("移除本" + unit + (end > index+1 ? "及下属小节" : ""), () => {
        steps.splice(index, end-index); draw(); save();
      }));
      row.append(controls);
      parents.at(-1).append(row);
      previous = step;
    }
    list.querySelectorAll("textarea").forEach(autoHeight);
  }
  section.append(list,button("添加一章", () => {
    steps.push({level:1, heading:"", prompt:""}); draw(); save();
    list.lastElementChild.querySelector("input").focus();
  }));
  draw();
}

function renderExperiment(block, section) {
  const content = block.content;
  section.append(textField("研究问题",content.question,v => content.question=v, {name:"question"}));
  const wrap = element("div",undefined,"comparison-scroll");
  const table = element("table",undefined,"comparison-table");
  const headings = ["对照版本","改动或处理","观察指标"];
  const keys = ["variant","change","measure"];
  const header = table.createTHead().insertRow();
  for (const label of [...headings,"操作"]) {
    const th = element("th",label); th.scope="col"; header.append(th);
  }
  const body = table.createTBody();
  function drawRows() {
    body.replaceChildren();
    for (const [i,comparison] of content.comparisons.entries()) {
      const row = body.insertRow();
      keys.forEach((key,j) => {
        const cell = row.insertCell();
        cell.dataset.column = headings[j];
        cell.append(textField("第 " + (i+1) + " 行" + headings[j],comparison[key],v => comparison[key]=v,
                              {hideLabel:true, name:key, placeholder:headings[j]}));
      });
      const remove = button("移除", () => { content.comparisons.splice(i,1); drawRows(); save(); });
      remove.setAttribute("aria-label","移除第 " + (i+1) + " 组对照");
      row.insertCell().append(remove);
    }
    body.querySelectorAll("textarea").forEach(autoHeight);
  }
  wrap.append(table);
  section.append(wrap,button("添加对照组", () => {
    content.comparisons.push({variant:"",change:"",measure:""}); drawRows(); save();
    body.lastElementChild.querySelector("textarea").focus();
  }));
  drawRows();
  for (const [key,label] of [["controls","固定条件"],["metrics","记录指标"]]) {
    section.append(textField(label,content[key].join("\n"),v => content[key]=v.split("\n"),
                             {name:key,placeholder:"每行填写一项"}));
  }
  section.append(textField("实测结果",content.results || "",v => content.results=v,
                           {name:"results",placeholder:"实验完成后填写实际观测与结果"}));
}

function renderMaterial(block,index) {
  const section = element("section",undefined,"draft-material");
  section.dataset.kind = block.kind;
  const title = element("h2",block.card.title);
  section.append(element("p", kindNames[block.card.type] || kindNames[block.kind] || "旧草稿素材",
                         "material-kind"), title);
  if (block.kind === "outline") renderOutline(block,section);
  else if (block.kind === "paper_outline") renderPaperOutline(block,section);
  else if (block.kind === "experiment_idea") renderExperiment(block,section);
  else {
    const image = clipImage(block.card);
    if (image) section.append(image);
    section.append(textField("摘录内容",block.content.text,v => block.content.text=v,
                             {name:"excerpt"}));
  }
  const footer=element("div",undefined,"material-footer");
  if (isOutline(block.kind)) footer.append(button("转为可编辑章节",()=>convertOutline(block,index)));
  footer.append(sourceRefs(block.card),button("移除素材块", () => removeBlock(index)));
  section.append(footer);
  return section;
}

function openChart(card,index=null,experiment) {
  const doc=draft, initialBlock=index===null?null:doc.blocks[index];
  function commit(block) {
    if (doc!==draft || initialBlock && draft.blocks[index]!==initialBlock) return false;
    if (!initialBlock) insertBlock(block);
    else {snapshot("图形编辑");draft.blocks[index]=block;changed();}
    return true;
  }
  return openFigureEditor({card,initialBlock,experiment,...(initialBlock?{onSave:commit}:{onInsert:commit})});
}

let selection=null,undo=null,editNumber=0;
const blockRoot=$("#blocks");
function remember(point,range=null) {
  caret=point;selection=range;
  $("#draft-ai").hidden=!range;
  $("#draft-copy").hidden=!range || range.cross;
}
function snapshot(label) {
  undo={doc:draft,number:editNumber+1,blocks:structuredClone(draft.blocks),caret:{...caret},
    ids:[...draft.experiment_ids]};
  $("#draft-undo").hidden=false;
  $("#draft-undo").textContent="撤回"+label;
}
function clearUndo() {undo=null;$("#draft-undo").hidden=true;}
function revert() {
  if (!undo || draft!==undo.doc || editNumber!==undo.number) return;
  draft.blocks=undo.blocks;draft.experiment_ids=undo.ids;
  const point=undo.caret;
  clearUndo();changed(point);
}
$("#draft-undo").onclick=revert;
blockRoot.addEventListener("keydown",e=>{
  if (undo && (e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase()==="z") {
    e.preventDefault();revert();
  }
});
function changed(point=caret,focus=true) {
  const index=Math.max(0,Math.min(draft.blocks.length-1,point.index));
  remember({index,offset:Math.min(point.offset,draft.blocks[index].text.length)});
  renderDraft();save();
  if (focus) {const target=caret;focusText(blockRoot,target);remember(target);}
  if (panel==="experiments") experiments.refreshSidebar();
}
function reshape(start,end,parts) {
  snapshot("编辑");
  draft.blocks.splice(start,end+1-start,...parts);
  changed();
}
function removeBlock(index,end=index+2) {
  const before=draft.blocks[index-1], after=draft.blocks[end-1];
  snapshot("删除");
  const point={index:index-1,offset:before.text.length};
  before.text+=after.text;draft.blocks.splice(index,end-index);
  changed(point);
}

function locate(target) {
  const i=typeof target==="number"?target:draft.blocks.indexOf(target);
  const node=blockRoot.querySelector('[data-index="'+i+'"]') || nodeFor(i);
  if (!node) return;
  if (i%2) remember({index:i+1,offset:0});
  node.scrollIntoView({block:"center"});
  node.animate([{backgroundColor:"var(--figure)"},{backgroundColor:"transparent"}],{duration:1200});
}
function nodeFor(i) {
  return Array.from(blockRoot.children).find(n=>+n.dataset.index<=i && +(n.dataset.end??n.dataset.index)>=i);
}

function convertOutline(block,index) {
  const doc=draft, steps=block.content.steps;
  const {body,action,close}=showDialog("转为可编辑章节");
  body.append(element("p","旧内容默认保留为正文。确认后将先保存一份转换前的完整草稿。","hint"));
  const choices=steps.map((step,i)=>{
    const row=element("section",undefined,"conversion-preview");
    const select=element("select");
    select.add(new Option("保留为正文","body"));select.add(new Option("仅作写作提示","hint"));
    select.ariaLabel="第 "+(i+1)+" 项原文归属";
    row.append(element("strong",step.heading || "未命名章节"),select,element("p",step.prompt));body.append(row);
    return select;
  });
  body.append(action("取消",close),action("保存副本并转换",async()=>{
    if (doc!==draft || draft.blocks[index]!==block) return;
    const pairs=outlinePairs(block.card,steps,"",choices.map(s=>s.value==="body"));
    if (!pairs.length) throw Error("没有可转换的章节。");
    const backup=await library.backupBeforeConversion(doc);
    if (doc!==draft || draft.blocks[index]!==block || !body.closest("dialog")?.open) return;
    snapshot("转换");
    pairs.at(-1).text+=draft.blocks[index+1].text;
    draft.blocks.splice(index,2,...pairs);
    close();changed({index:index+1,offset:0});
    const link=element("a","查看转换前备份");
    link.href="#write?draft="+backup.id;link.target="_blank";
    nodeFor(index).append(link);
  },true));
}

function renderHeading(block,index) {
  const section=element("section",undefined,"writing-heading");
  section.dataset.level=block.level;
  const input=element("input");input.value=block.title;input.maxLength=500;
  input.placeholder="未命名章节";input.ariaLabel="章节标题";input.dataset.field="heading";
  input.oninput=()=>{block.title=input.value;save();};
  section.onfocusin=()=>remember({index:index+1,offset:0});
  const controls=element("div",undefined,"heading-tools");
  const level=element("select");level.ariaLabel="标题级别";
  for (const n of [1,2,3]) level.add(new Option("H"+n,n));
  level.value=block.level;level.onchange=()=>{block.level=Number(level.value);section.dataset.level=block.level;save();renderDraft();};
  controls.append(level);
  for (const [delta,label] of [[-1,"上移"],[1,"下移"]]) {
    const move=button(label,()=>{
      snapshot("移动");
      const to=moveSection(draft.blocks,index,delta);
      changed({index:to+1,offset:0});locate(to);
    });
    move.disabled=sibling(draft.blocks,index,delta)<0;
    controls.append(move);
  }
  const note=element("textarea");note.placeholder="写作提示只在这里显示，导出时省略";note.value=block.hint || "";
  note.rows=2;note.hidden=true;note.ariaLabel="章节写作提示";
  note.oninput=()=>{block.hint=note.value;autoHeight(note);save();};
  const toggle=button(block.hint?"查看提示":"＋ 提示",()=>{
    note.hidden=!note.hidden;
    toggle.textContent=note.hidden?(block.hint?"查看提示":"＋ 提示"):"收起提示";
    if (!note.hidden) {note.focus();autoHeight(note);}
  });
  controls.append(toggle,button("复制与导出",()=>openExportDialog(draft,getFigureSVG,index)),
    button("删除",()=>{
      const end=sectionEnd(draft.blocks,index), parts=draft.blocks.slice(index+1,end);
      const count=kind=>parts.filter(b=>b.kind===kind).length;
      const {body,action,close}=showDialog("删除章节");
      body.append(element("p","《"+(block.title || "未命名章节")+"》含 "+count("heading")+" 个子节、"+
        parts.reduce((n,b)=>n+(b.text?.length||0),0)+" 个正文字符和 "+(parts.length-count("heading")-count("text"))+" 个其他内容块。"),
        action("取消",close),action("仅删除标题",()=>{close();removeBlock(index);}),
        action("删除整节及内容",()=>{close();removeBlock(index,end);}));
    }));
  section.append(input,controls,note);
  if (block.source) {
    const source=block.source;
    const origin=element("details",undefined,"section-origin");
    origin.append(element("summary",[source.original_title,source.page?"第 "+source.page+" 页":""].filter(Boolean).join(" · ") || "素材出处"));
    origin.append(sourceRefs(source));section.append(origin);
  }
  return section;
}

function formula(block,index) {
  const doc=draft;
  openFormula({block,onSave:value=>{
    if (doc!==draft || block && draft.blocks[index]!==block) return false;
    if (!block) insertBlock(value);
    else {snapshot("公式");draft.blocks[index]=value;changed({index:index+1,offset:0});}
    return true;
  },onDelete:block?()=>{if (doc===draft && draft.blocks[index]===block) removeBlock(index);}:undefined});
}

function token(block,index) {
  const node=element("span",undefined,block.kind==="citation"?"cite-token":block.display?"math-line":"math-token");
  node.tabIndex=0;node.setAttribute("role","button");
  if (block.kind==="formula") {
    node.ariaLabel="编辑公式 "+block.latex;
    renderFormula(node,block);
    node.onclick=()=>formula(block,index);
  } else {
    const key=[...new Set(draft.blocks.filter(b=>b.kind==="citation").map(b=>b.citekey))].indexOf(block.citekey)+1;
    node.textContent="["+key+"]";node.title=block.entry.title;
    node.onclick=()=>openCitation(block,()=>{if (draft?.blocks[index]===block) removeBlock(index);});
  }
  node.onkeydown=e=>{if (e.key==="Enter" || e.key===" ") {e.preventDefault();node.click();}};
  return node;
}

function renderDraft() {
  $("#draft-title").value=draft.title;
  autoHeight($("#draft-title"));
  const point=caret;
  blockRoot.replaceChildren();
  // Replacing a focused paragraph fires blur synchronously with the old offsets.
  remember(point);
  const {blocks}=draft;
  for (let index=0;index<blocks.length;index++) {
    const block=blocks[index];
    if (block.kind==="text") {
      let end=index;
      while (inline(blocks[end+1])) end+=2;
      blockRoot.append(paragraph({blocks,start:index,end,token,onCaret:remember,onInput:save,onReshape:reshape}));
      index=end;continue;
    }
    let node;
    if (block.kind==="heading") node=renderHeading(block,index);
    else if (block.kind==="formula") node=token(block,index);
    else if (["experiment_table","experiment_note"].includes(block.kind)) {
      node=experiments.renderBlock(block,index,()=>removeBlock(index));
    } else if (["chart","figure_layout"].includes(block.kind)) node=renderFigure(block,index);
    else node=renderMaterial(block,index);
    node.dataset.index=index;
    node.addEventListener("focusin",()=>remember({index:index+1,offset:0}));
    blockRoot.append(node);
  }
  blockRoot.querySelectorAll(".draft-field textarea").forEach(autoHeight);
  renderOutlineNav();
  if (panel==="references") refreshReferences();
}

function insertPairs(pairs) {
  if (!draft || !pairs.length) return false;
  snapshot("插入");
  const {index,offset}=caret;
  const tail=draft.blocks[index].text.slice(offset);
  draft.blocks[index].text=draft.blocks[index].text.slice(0,offset);
  const last=pairs.at(-1);
  const point={index:index+pairs.length,offset:last.text.length};
  last.text+=tail;
  draft.blocks.splice(index+1,0,...pairs);
  for (const b of pairs) {
    const id=b.experiment_id || b.experiment?.experiment_id;
    if (id && !draft.experiment_ids.includes(id)) draft.experiment_ids.push(id);
  }
  changed(point);
  const anchor=nodeFor(index+1);
  anchor.scrollIntoView({block:"nearest"});
  return true;
}
function insertBlock(block) {return insertPairs([block,newText("")]);}

function applyMaterial(raw) {
  const {preparedBlock,...card}=structuredClone(raw);
  if (preparedBlock) return insertBlock(preparedBlock);
  if (card.type==="chart_style" || card.type==="figure_layout") return openChart(card);
  if (card.type==="source_clip") {
    const {original,excerpt}=card.template || {};
    const text=original || (excerpt ? "译文摘录（请核对原文）\n"+excerpt : "未提取出原文，请核对原页截图。");
    return insertBlock({kind:"reference",card,content:{text}});
  }
  if (!isOutline(card.type)) return false;
  const first=draft.blocks.find(b=>b.kind==="text" && b.text.trim())?.text.trim();
  const topic=card.template.topic || draft.title.trim() || (first || "").split(/[。！？!?\n]/)[0].slice(0,55).trim();
  return insertPairs(outlinePairs(card,card.template.steps,topic));
}

$("#draft-formula").onclick=()=>formula();
$("#draft-heading").onclick=()=>{
  const {body,action,close}=showDialog("插入章节");
  const name=element("input");name.maxLength=500;name.placeholder="如 研究发现";name.ariaLabel="新章节标题";
  const level=element("select");level.ariaLabel="新章节级别";
  for (const n of [1,2,3]) level.add(new Option(n+" 级标题",n));
  const add=action("插入章节",()=>{
    close();insertBlock({kind:"heading",title:name.value.trim(),level:Number(level.value),hint:""});
    if (!name.value.trim()) nodeFor(caret.index-1).querySelector("input").focus();
  },true);
  name.onkeydown=e=>{if (e.key==="Enter") {e.preventDefault();add.click();}};
  body.append(name,level,add);name.focus();
};
$("#draft-copy").onpointerdown=e=>e.preventDefault();
$("#draft-copy").onclick=()=>{
  if (!selection || selection.cross) return;
  const {from,to}=selection;
  const blocks=structuredClone(draft.blocks.slice(from.index,to.index+1));
  blocks.at(-1).text=blocks.at(-1).text.slice(0,to.offset);
  blocks[0].text=blocks[0].text.slice(from.offset);
  const {body,action,close}=showDialog("复制选段");
  if (blocks.some(b=>b.kind==="formula")) body.append(element("p","公式建议搭配 amsmath 和 amssymb。","hint"));
  if (blocks.some(b=>b.kind==="citation")) body.append(element("p","含正式引用，请从所在章节导出配套题录。","hint"));
  for (const [fmt,label] of [["tex","LaTeX"],["md","Markdown"]]) {
    body.append(action("复制 "+label,async()=>{
      const written=await copyText(serializeBlocks(blocks,fmt),"选段."+fmt);
      if (written) close();
    }));
  }
};
$("#draft-ai").onpointerdown=e=>e.preventDefault();
$("#draft-ai").onclick=()=>{
  const s=selection;
  if (!s || s.cross || s.from.index!==s.to.index) {
    showDialog("请改选连续纯文本").body.append(element("p","选区跨越引用、公式或段落。请在同一段正文内选取连续文字。"));return;
  }
  const doc=draft,id=doc.id, index=s.from.index, block=doc.blocks[index], original=block.text;
  const a=s.from.offset,b=s.to.offset,number=editNumber;
  const isCurrent=()=>doc===draft && doc.id===id && number===editNumber && doc.blocks[index]===block && block.text===original;
  openWritingAssistant({text:original.slice(a,b),isCurrent,onAccept:text=>{
    if (!isCurrent()) return;
    snapshot("AI 改写");block.text=original.slice(0,a)+text+original.slice(b);
    changed({index,offset:a+text.length});
  }});
};
$("#draft-title").oninput = e => {
  draft.title=e.target.value;
  autoHeight(e.target);
  document.title=(draft.title.trim() || "未命名论文")+" · 研析";
  save();
};
$("#draft-venue").oninput = e => {draft.venue=e.target.value;save();};

function renderOutlineNav() {
  if (!draft) return;
  const list=$("#draft-sections");
  const elements=[];
  for (const child of blockRoot.children) {
    for (let i=+child.dataset.index;i<=+(child.dataset.end??child.dataset.index);i++) elements[i]=child;
  }
  list.replaceChildren();
  function entry(title, target, depth=1) {
    const focus=button(title,()=>{
      for (let p=target.parentElement; p && p!==$("#blocks");p=p.parentElement) {
        if (p.tagName==="DETAILS") p.open=true;
      }
      target.scrollIntoView({block:"center"});
      if (target.matches("textarea,input,.paragraph")) target.focus({preventScroll:true});
    });
    focus.style.paddingLeft=(Math.min(depth,3)-1)*10+"px";
    focus.title=title;
    list.append(focus);
  }
  entry("标题与正文",$("#draft-title"));
  let count=0;
  function add(text) { count+=(text?.match(/[\u3400-\u9fff]|(?:(?![\u3400-\u9fff])[\p{L}\p{N}])+/gu)||[]).length; }
  draft.blocks.forEach((block,i)=>{
    const node=elements[i];
    if (block.kind==="text") {
      add(block.text);
      const heading=block.text.match(/^#{1,3}\s+(.+)/m);
      if (heading && node) entry(heading[1],node);
    } else if (block.kind==="heading") {
      add(block.title);
      if (node) entry(block.title || "未命名章节",node.querySelector("input"),block.level);
    } else if (isOutline(block.kind)) {
      const targets=node.querySelectorAll('[data-field="heading"]');
      block.content.steps.forEach((step,j)=>{
        if (targets[j]) entry(step.heading || "未命名章节",targets[j],step.level);
        add(step.heading); add(step.prompt);
      });
    } else {
      const name=block.kind==="experiment_table" ? "表 · "+block.name :
        block.kind==="experiment_note" ? (block.note_type==="setup" ? "设置" : "分析")+" · "+block.name : block.spec?.title || block.card?.title;
      if (name && node) entry(name,node);
      add(block.text || block.content?.text);
      if (block.kind==="experiment_idea") {add(block.content.question);add(block.content.results);}
    }
  });
  $("#draft-length").textContent=count.toLocaleString()+" 字";
}

const refreshDrawer = () => listCards($("#drawer-query").value,$("#drawer-results"),applyMaterial,drawerFilter.value);
const drawerFilter = makeTypeFilter($("#drawer-query"),"drawer-type",refreshDrawer);
const panels = {materials:["素材库","#toggle-drawer"],experiments:["研究数据","#toggle-experiments"],references:["参考文献","#toggle-references"]};
let panel=null;
function setPanel(name) {
  panel=Object.hasOwn(panels,name) ? name : null;
  $("#drawer").hidden=!panel;
  $("#desk").classList.toggle("with-drawer",Boolean(panel));
  for (const [id,[label,selector]] of Object.entries(panels)) {
    $("#"+id+"-panel").hidden=panel!==id;
    $(selector).setAttribute("aria-expanded",String(panel===id));
    if (panel===id) $("#drawer-heading").textContent=label;
  }
  if (panel==="materials") refreshDrawer();
  if (panel==="references") refreshReferences();
  if (panel==="experiments") experiments.refreshSidebar();
  $("#desk").querySelectorAll(".sheet textarea").forEach(autoHeight);
}
for (const [id,[,selector]] of Object.entries(panels)) {
  $(selector).onclick=()=>{
    setPanel(id===panel ? null : id);
    if (panel && matchMedia("(max-width:850px)").matches) $("#drawer").scrollIntoView({block:"start"});
  };
}
$("#close-drawer").onclick=()=>setPanel(null);
$("#drawer-query").oninput=refreshDrawer;
window.addEventListener("resize",()=>$("#desk").querySelectorAll(".sheet textarea").forEach(autoHeight));
window.addEventListener("material-collected",()=>{
  $("#drawer-query").value=""; drawerFilter.value="";
  if (draft && panel==="materials") refreshDrawer();
});

const refreshReferences=mountReferences({root:$("#references-panel"),getDraft:()=>draft,save,insertBlock,renderDraft,locate});

async function openFlower(source) {
  return openChart({type:"chart_style",title:"分组比较",sources:[]},null,source);
}

const experiments=mountExperiments({
  root:$("#experiment-results"), sidebar:$("#experiments-panel"), getDraft:()=>draft, save, insertBlock, openFlower, locate, renderDraft, snapshot,
});
const library=mountDraftLibrary({
  onOpen(doc,initialPanel) {
    draft=doc;
    const index=draft.blocks.length-1;
    caret={index,offset:draft.blocks[index].text.length};
    $("#draft-venue").value=doc.venue;
    renderDraft();
    setPanel(initialPanel);
    if (panel!=="experiments") experiments.refreshSidebar();
  },
  onLeave() {
    if ($("#chart-dialog").open) $("#chart-dialog").close();
    clearUndo();remember({index:0,offset:0});
    setPanel(null);draft=null;
    $("#blocks").replaceChildren();
  },
  onEdit() {
    editNumber++;
    if (undo && undo.number!==editNumber) clearUndo();
    renderOutlineNav();
  },
  onExperiments: params => params ? experiments.show(params) : experiments.hide(),
  onMaterial:applyMaterial,
});

$("#draft-export").onclick=()=>openExportDialog(draft,getFigureSVG);
library.start();
