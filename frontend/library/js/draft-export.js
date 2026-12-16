import {editedSVG} from "./vector-editor.js";
import {checkFormula} from "./formula.js";
import {assertPublicFigure,hasPrivateSetting,serialize,figureSnippet} from "./draft-serialize.js";
export * from "./draft-serialize.js";

const encode = text => new TextEncoder().encode(text);
function download(name,file) {
  const url=URL.createObjectURL(file);
  const a=document.createElement("a");
  a.href=url;a.download=name;a.click();
  setTimeout(()=>URL.revokeObjectURL(url),15000);
}

// Stored ZIP entries. This keeps figure files local, including the edited vector source.
function bundle(files) {
  function record(length, fields) {
    const data=new DataView(new ArrayBuffer(length));
    for (const [offset,value,size] of fields) {
      if (size===4) data.setUint32(offset,value,true);
      else data.setUint16(offset,value,true);
    }
    return data.buffer;
  }
  const entries=[],central=[];
  let offset=0,size=0;
  for (const [name,bytes] of files) {
    const key=encode(name);
    let crc=-1;
    for (const byte of bytes) {
      crc ^= byte;
      for (let bit=0;bit<8;bit++) crc=(crc>>>1)^((crc&1) ? 0xedb88320 : 0);
    }
    const n=bytes.length;
    const header=[[4,20],[6,2048],[12,33],[14,~crc,4],[18,n,4],[22,n,4],[26,key.length]];
    entries.push(record(30,[[0,0x04034b50,4],...header]),key,bytes);
    central.push(record(46,[[0,0x02014b50,4],[4,20],...header.map(([pos,v,s])=>[pos+2,v,s]),[42,offset,4]]),key);
    offset+=30+key.length+n;size+=46+key.length;
  }
  const end=record(22,[[0,0x06054b50,4],[8,files.length],[10,files.length],[12,size,4],[16,offset,4]]);
  return new Blob([...entries,...central,end],{type:"application/zip"});
}

async function png(svg) {
  const image=new Image();
  image.src="data:image/svg+xml;charset=utf-8,"+encodeURIComponent(svg);
  await image.decode();
  const canvas=document.createElement("canvas");
  const ratio=image.naturalHeight/image.naturalWidth || 1;
  canvas.width=Math.max(1,Math.round(1800/Math.max(1,ratio)));
  canvas.height=Math.max(1,Math.round(canvas.width*ratio));
  canvas.getContext("2d").drawImage(image,0,0,canvas.width,canvas.height);
  const file=await new Promise(resolve=>canvas.toBlob(resolve,"image/png"));
  if (!file) throw Error("插图转换失败，请检查图形后重试。");
  return new Uint8Array(await file.arrayBuffer());
}


const textFile = text => new Blob([text],{type:"text/plain;charset=utf-8"});
const safeName = title => String(title || "").replace(/[\\/:*?"<>|\u0000-\u001f]/g,"_").slice(0,80).trim() || "未命名论文";

function element(tag,text,cls) {
  const node=document.createElement(tag);
  if (text) node.textContent=text;
  if (cls) node.className=cls;
  return node;
}

function button(label,fn,cls) {
  const node=element("button",label,cls);
  node.type="button";
  node.addEventListener("click",fn);
  return node;
}

function modal(title,id) {
  const node=element("dialog");
  node.id=id;
  node.style.cssText="width:min(94vw,620px);max-height:90dvh;overflow:auto;padding:22px;border:1px solid var(--line);border-radius:2px;color:var(--ink)";
  node.setAttribute("aria-labelledby",id+"-title");
  const head=element("div",null,"actions"), h=element("h2",title);
  h.id=id+"-title";
  head.append(h,button("关闭",()=>node.close()));
  node.append(head);
  node.addEventListener("close",()=>node.remove(),{once:true});
  document.body.append(node);
  return node;
}

export async function copyText(text,filename="片段.txt") {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const dialog=modal("手动复制","copy-text-dialog");
    const area=element("textarea");
    area.setAttribute("aria-label","可选取的内容");
    area.style.cssText="width:100%;margin-bottom:14px;white-space:pre-wrap";
    area.readOnly=true;
    area.rows=10;
    area.value=text;
    const actions=element("div",null,"actions");
    actions.append(button("全选",()=>area.select()),button("下载文件",()=>download(safeName(filename),textFile(text)),"primary"));
    dialog.append(element("p","浏览器未允许写入剪贴板。可选中文字自行复制，或下载文件。"),area,actions);
    dialog.showModal();
    area.select();
    return false;
  }
}

async function imageFiles(svg,path) {
  const clean=editedSVG(svg,{});
  assertPublicFigure(clean);
  return [[path+".svg",encode(clean)],[path+".png",await png(clean)]];
}

export async function exportFigure(svg,title,format="zip") {
  const path="figures/figure-001";
  assertPublicFigure(svg,title);
  if (format==="svg") return download("figure-001.svg",new Blob([editedSVG(svg,{})],{type:"image/svg+xml;charset=utf-8"}));
  const images=await imageFiles(svg,path);
  if (format==="png") return download("figure-001.png",new Blob([images[1][1]],{type:"image/png"}));
  if (format!=="zip") throw Error("请选择可用的插图格式。");
  const tex="% 在导言区添加 \\usepackage{graphicx}\n"+figureSnippet(title,"tex")+"\n";
  download(safeName(title)+".zip",bundle([...images,["figure.tex",encode(tex)],["figure.md",encode(figureSnippet(title,"md")+"\n")]]));
}

// Validate each dependency against the same immutable-in-practice, local snapshot. Failed
// figures are re-numbered only in an explicitly requested, visibly marked draft.
async function collect(snapshot,scope,format,getSVG,asDocument) {
  const failures=new Map(),images=new Map();
  let result=serialize(scope,format,snapshot,{asDocument});
  for (const {index,latex,display} of result.formulas) {
    try { await checkFormula(latex,display); }
    catch (error) { failures.set(index,error.message); }
  }
  for (const {index,caption} of result.figures) {
    const block=snapshot.blocks[index];
    try {
      const raw=await getSVG(block);
      images.set(index,await imageFiles(raw,"image"));
    } catch (error) {
      const card=block.card;
      const label=[caption || card?.title,card?.id && "素材 "+card.id,card?.page && "第 "+card.page+" 页"].filter(Boolean).join(" · ");
      failures.set(index,error.code==="private_figure" ? error.message : label+" 的图源无法读取，请回素材库检查原图或重试。");
    }
  }
  if (failures.size) result=serialize(scope,format,snapshot,{failures,asDocument});
  const files=[];
  for (const {index,path} of result.figures) {
    const [[,svg],[,pngBytes]]=images.get(index);
    files.push([path+".svg",svg],[path+".png",pngBytes]);
  }
  return {...result,files};
}

function assemble(result,format,name,includeSources) {
  const {text,files,bib,sources,errors}=result;
  const attachments=[...files];
  if (bib) attachments.push(["references.bib",encode(bib+"\n")]);
  if (includeSources) attachments.push(["sources.md",encode("# 来源核对清单\n\n"+(sources || "没有记录来源。")+"\n")]);
  if (errors.length) name+="（待补）";
  if (!attachments.length) return {name:name+"."+format,file:textFile(text)};
  return {name:name+(format==="md" ? "-md.zip" : ".zip"),file:bundle([["paper."+format,encode(text)],...attachments])};
}

const copySnapshot=doc=>typeof structuredClone==="function" ? structuredClone(doc) : JSON.parse(JSON.stringify(doc));
const snapshotSVG=block=>block.svg;

// Direct downloads used by callers outside the dialog follow the same guardrails.
export async function exportDraft(doc,format,getSVG=snapshotSVG,options={}) {
  const snapshot=copySnapshot(doc),scope=options.scope ?? "full";
  const result=await collect(snapshot,scope,format,getSVG,true);
  if (result.mixed.length && !options.confirmMixed) throw Error(result.mixed.join("\n"));
  if (result.errors.length && !options.allowIncomplete) throw Error(result.errors.join("\n"));
  const {name,file}=assemble(result,format,safeName(result.title),options.includeSources);
  download(name,file);
  return result;
}

function selectField(label,id,options) {
  const field=element("label",label,"field");
  const select=element("select");
  select.id=id;
  select.style.cssText="min-width:0;width:100%";
  for (const [value,text] of options) select.add(new Option(text,value));
  field.append(select);
  return {field,select};
}

function checkbox(label,id) {
  const field=element("label");
  field.style.cssText="display:flex;align-items:center;gap:8px;margin:12px 0;font-size:14px";
  const input=element("input");
  input.type="checkbox";
  input.id=id;
  field.append(input,label);
  return {field,input};
}

export function openExportDialog(doc,getSVG=snapshotSVG,headingIndex=null) {
  const snapshot=copySnapshot(doc);
  const dialog=modal("导出论文","draft-export-dialog");
  const headings=[["full","整篇论文"]];
  snapshot.blocks.forEach((b,i)=>{
    if (b.kind==="heading") headings.push([String(i),"　".repeat(b.level-1)+(b.title || "未命名章节")+" · 第 "+(i+1)+" 块"]);
  });
  const range=selectField("导出范围","export-scope",headings);
  if (headingIndex!==null) range.select.value=String(headingIndex);
  const kind=selectField("格式","export-format",[["tex","LaTeX"],["md","Markdown"]]);
  const fields=element("div");
  fields.style.cssText="display:grid;grid-template-columns:minmax(0,2fr) minmax(0,1fr);gap:12px;margin-top:18px";
  fields.append(range.field,kind.field);
  const info=element("p",null,"hint");
  const sources=checkbox("另附来源清单（sources.md）","export-sources");
  const mixed=checkbox("已核对混用版本，按稿内快照导出","export-confirm");
  const marked=checkbox("保留待补标记，导出未完成草稿","export-incomplete");
  const warnings=element("div"),status=element("p",null,"hint");
  warnings.style.cssText="white-space:pre-wrap;overflow-wrap:anywhere;font-size:14px;max-height:25dvh;overflow:auto;color:var(--accent)";
  status.setAttribute("role","status");
  const actions=element("div",null,"actions");
  actions.style.flexWrap="wrap";
  const copy=button("复制正文",()=>run(true));
  const save=button("下载文件",()=>run(false),"primary");
  actions.append(copy,save);
  dialog.append(fields,info,sources.field,warnings,mixed.field,marked.field,status,actions);

  let current,busy=false;
  const scope=()=>range.select.value==="full" ? "full" : {type:"section",index:Number(range.select.value)};
  function controls() {
    const needsAck=current.mixed.length && !mixed.input.checked;
    copy.disabled=!!(busy || needsAck || current.errors.length || !current.body.trim());
    save.disabled=!!(busy || needsAck);
    for (const el of [kind.select,range.select,sources.input,marked.input,mixed.input]) el.disabled=busy;
    const zipped=current.figures.length || current.bib || sources.input.checked;
    save.textContent=current.errors.length ? (marked.input.checked ? "下载待补草稿" : "重新检查") : zipped ? "下载工程" : "下载文件";
  }
  function showIssues(result) {
    warnings.textContent=[...result.errors,...result.warnings].join("\n\n");
    mixed.field.style.display=result.mixed.length ? "flex" : "none";
    marked.field.style.display=result.errors.length ? "flex" : "none";
  }
  function refresh() {
    current=serialize(scope(),kind.select.value,snapshot);
    const details=[current.figures.length+" 张图",current.keys.length+" 条正式文献",current.formulas.length+" 处公式"];
    if (kind.select.value==="tex" && current.packages.length) details.push("所需宏包 "+current.packages.join("、"));
    info.textContent=details.join(" · ")+"。复制仅含正文片段。"+
      (current.figures.length || current.bib ? "图片及题录请从工程包取用。" : "");
    mixed.input.checked=marked.input.checked=false;
    status.textContent="";
    showIssues(current);
    controls();
  }
  async function run(clipboard) {
    if (busy) return;
    busy=true;
    controls();
    const format=kind.select.value,selection=scope();
    const selected=selection==="full" ? "" : snapshot.blocks[selection.index].title;
    const label=selection==="full" ? "" : "-"+(!selected || hasPrivateSetting(selected) ? "章节" : selected);
    status.textContent="正在检查稿内公式、文献和图片资源…";
    try {
      const result=await collect(snapshot,selection,format,getSVG,!clipboard);
      if (!dialog.open) return;
      current=result;
      showIssues(result);
      if (result.errors.length && (clipboard || !marked.input.checked)) {
        status.textContent="请修正以上问题后重试，或勾选保留待补标记。";
        return;
      }
      if (clipboard) {
        const ok=await copyText(result.body,"正文片段."+format);
        status.textContent=ok ? "已复制正文片段。" : "请从弹窗中手动复制或下载。";
      } else {
        const {name,file}=assemble(result,format,safeName(result.title+label),sources.input.checked);
        download(name,file);
        status.textContent=result.errors.length ? "已下载带待补标记的草稿。" : "已检查源码和资源，已请求下载 "+name+"。";
      }
    } catch (error) { status.textContent=error.message; }
    finally { busy=false;controls(); }
  }
  kind.select.onchange=range.select.onchange=refresh;
  sources.input.onchange=mixed.input.onchange=marked.input.onchange=controls;
  window.addEventListener("hashchange",closeOnNavigate);
  function closeOnNavigate() { dialog.close(); }
  dialog.addEventListener("close",()=>window.removeEventListener("hashchange",closeOnNavigate),{once:true});
  refresh();
  dialog.showModal();
  return dialog;
}
