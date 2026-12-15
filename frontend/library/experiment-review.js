import {localFetch} from "./local-api.js";
import {chartCSV} from "./experiments.js";
import {previewExperimentFigure} from "./figure-editor.js";

const sourceOf = block => block.experiment || (block.experiment_id ? block : null);
const kindName = block => block.kind==="chart" ? "花瓣图" : block.kind==="experiment_table" ? "实验表格"
  : block.note_type==="setup" ? "实验设置" : "结果分析";
const versionName = item => item.source==="run"
  ? "运行 "+(item.run_id || item.experiment_id || item.id)+" · 快照 "+item.version
  : "第 "+item.version+" 版";
const manual = block => [
  block.customized && "文字手改",block.experiment?.modified && "图数据手改",
  Object.keys(block.edits || {}).length && "图层手改",
].filter(Boolean);
const available = item => ["completed","succeeded"].includes(item?.status) &&
  item.rows?.some(row=>Object.values(row.metrics).some(Number.isFinite));

function node(tag,title,cls) {
  const el=document.createElement(tag);
  if (title) el.textContent=title;
  if (cls) el.className=cls;
  return el;
}
const hint = text => node("p",text,"exp-hint");
function button(label,action,cls) {
  const el=node("button",label,cls);
  el.type="button";
  el.onclick=action;
  return el;
}

export function impactList(draft,catalog,locate) {
  const root=node("section",null,"exp-side-card exp-impact");
  const versions=new Map(),pending=[];
  let section="正文";
  draft.blocks.forEach((block,index)=>{
    if (block.kind==="heading") section=block.title || "未命名章节";
    const source=sourceOf(block);
    if (!source) return;
    const target=catalog.get(source.experiment_id);
    const location=[section,kindName(block),source.metric,"第 "+(index+1)+" 块"].filter(Boolean).join(" · ");
    const rows=versions.get(source.experiment_id) || [];
    const item={source,index,target,location,manual:manual(block)};
    rows.push(item);
    versions.set(source.experiment_id,rows);
    if (!target || target.version!==source.version) pending.push(item);
  });
  if (!versions.size) { root.hidden=true; return root; }
  root.append(node("h3",pending.length ? "有 "+pending.length+" 处结果待核对" : "已插入的实验版本一致"));
  for (const {source,index,target,location,manual} of pending) {
    const row=node("div");
    const to=target ? "目标 "+versionName(target)+(available(target) ? "" : "（暂无已完成的实测结果）")
      : "找不到来源，保留原快照";
    row.append(button("定位 · "+location,()=>locate(index),"exp-text"),
      hint([source.name,versionName(source),to,...manual].filter(Boolean).join(" · ")));
    root.append(row);
  }
  for (const rows of versions.values()) {
    if (new Set(rows.map(item=>item.source.version)).size===1) continue;
    const group=node("details");
    group.open=true;
    group.append(node("summary",rows[0].source.name+" · 混用版本"));
    for (const {source,index,location} of rows) {
      group.append(button(location+" · "+versionName(source),()=>locate(index),"exp-text"));
    }
    root.append(group);
  }
  return root;
}

// Compare data by names, never by row position or by rank in a chart.
const keyOf = row => JSON.stringify([row.dataset || "",row.model || ""]);
const canonical = obj => JSON.stringify(obj,(_,v)=>v && typeof v==="object" && !Array.isArray(v)
  ? Object.fromEntries(Object.keys(v).sort().map(k=>[k,v[k]])) : v);
const unique = rows => [...new Set(rows)];

function settings(item) {
  return new Map(item.rows.map(row=>[keyOf(row),{...item.config,...row.config}]));
}

export function measurementChanges(before,after,metric) {
  const indexed=rows=>{
    const map=new Map();
    for (const row of rows) {
      const key=keyOf(row);
      const metrics=map.get(key) || {};
      for (const [k,value] of Object.entries(row.metrics)) {
        if (metric && k!==metric || !Number.isFinite(value)) continue;
        if (Object.hasOwn(metrics,k)) throw Error("同一分组和比较对象存在重复测量，请先核对实验记录。");
        metrics[k]=value;
      }
      map.set(key,metrics);
    }
    return map;
  };
  const old=indexed(before),now=indexed(after),changes=[];
  for (const key of unique([...old.keys(),...now.keys()])) {
    const [dataset,model]=JSON.parse(key);
    const a=old.get(key) || {},b=now.get(key) || {};
    for (const name of unique([...Object.keys(a),...Object.keys(b)])) {
      const prev=a[name],value=b[name];
      if (prev===value) continue;
      changes.push([dataset || "未标注",model || "未标注",name,prev ?? "—",value ?? "—",
        prev===undefined ? "新增" : value===undefined ? "移除" : "变化"]);
    }
  }
  return changes;
}

function changedSettings(before,after) {
  const old=settings(before),now=settings(after),changes=[];
  for (const [key,config] of now) {
    if (!old.has(key)) continue;
    const prev=old.get(key);
    const keys=unique([...Object.keys(prev),...Object.keys(config)])
      .filter(k=>canonical(prev[k])!==canonical(config[k]));
    if (keys.length) changes.push([...JSON.parse(key),keys.join("、")].join(" · "));
  }
  return changes;
}

function homogeneous(item) {
  const groups=new Map();
  for (const row of item.rows) {
    if (!row.dataset || !row.model) return false;
    const config=canonical({...item.config,...row.config});
    if (groups.has(row.dataset) && groups.get(row.dataset)!==config) return false;
    groups.set(row.dataset,config);
  }
  return true;
}

function table(columns,cells) {
  const box=node("div",null,"exp-table");
  const scroll=node("div",null,"exp-scroll");
  const t=node("table");
  const header=t.createTHead().insertRow();
  for (const title of columns) header.append(node("th",title));
  const body=t.createTBody();
  for (const values of cells) {
    const row=body.insertRow();
    for (const value of values) row.insertCell().textContent=value;
  }
  scroll.append(t);
  box.append(scroll);
  return box;
}

function figureRows(block,metric) {
  // A manually edited chart can differ from its experiment snapshot. Read the actual plotted values.
  if (!block.svg || !metric) return [];
  const svg=new DOMParser().parseFromString(block.svg,"image/svg+xml");
  return [...svg.querySelectorAll("[data-group] [data-series][data-score]")].map(n=>({
    dataset:n.closest("[data-group]").dataset.group,model:n.dataset.series,metrics:{[metric]:Number(n.dataset.score)},
  }));
}

function renderBlock(block) {
  if (block.kind==="chart") {
    const img=node("img");
    img.alt="花瓣图对比预览";
    img.style.cssText="max-width:100%;max-height:290px;display:block;margin:auto";
    img.src="data:image/svg+xml;charset=utf-8,"+encodeURIComponent(block.svg);
    return img;
  }
  if (block.kind==="experiment_table") return table(block.columns,block.cells);
  return node("p",block.text,"exp-summary");
}

async function readExperiment(id,version) {
  const path="/api/library/experiments/"+encodeURIComponent(id)+(version ? "?version="+encodeURIComponent(version) : "");
  const response=await localFetch(path,{cache:"no-store"});
  if (!response.ok) throw Error("无法核对实验版本。请刷新实验列表后重试。");
  const item=await response.json();
  if (id!==item.id || version && item.version!==version) throw Error("实验版本不匹配，已保留稿内快照。");
  return item;
}

export async function compareExperiment({block,index,latest,getDraft,buildNext,commit}) {
  const draft=getDraft(),id=draft?.id,original=JSON.stringify(block);
  const saved=JSON.parse(original),source=sourceOf(saved),target=structuredClone(latest);
  const dialog=node("dialog",null,"exp-modal exp-compare");
  dialog.setAttribute("aria-label","核对实验更新");
  const head=node("div",null,"exp-actions"),status=hint("正在比较实验快照…");
  status.setAttribute("role","status");
  head.append(node("h2","核对实验更新"),button("关闭",()=>dialog.close()));
  dialog.append(head,status);
  document.body.append(dialog);
  const close=()=>dialog.close();
  window.addEventListener("hashchange",close);
  dialog.onclose=()=>{window.removeEventListener("hashchange",close);dialog.remove();};
  dialog.showModal();

  function active() {
    return dialog.open && getDraft()===draft && draft.id===id && draft.blocks[index]===block &&
      JSON.stringify(block)===original;
  }
  try {
    if (!source || source.experiment_id!==target?.id || !available(target)) {
      throw Error("目标实验暂无已完成的实测结果。已保留稿内快照。");
    }
    const chart=block.kind==="chart",analysis=block.note_type==="analysis";
    const metric=source.metric,direction=chart ? saved.spec.direction : saved.direction;
    const run=source.source==="run";
    dialog.append(node("h3",[source.name,kindName(saved),metric].filter(Boolean).join(" · ")),
      hint("稿内 "+versionName(source)+"　目标 "+versionName(target)));
    let history;
    if (!run) history=await readExperiment(source.experiment_id,source.version).catch(()=>null);
    if (!active()) return;
    const displayed=chart ? figureRows(saved,metric) : [];
    const before=displayed.length ? displayed : source.rows || history?.rows;
    if (before?.length) {
      const changes=measurementChanges(before,target.rows,(chart || analysis) ? metric : null);
      if (changes.length) dialog.append(table(["分组","比较对象","指标","稿内","目标","变更"],changes));
      else dialog.append(hint("对应指标数值未变化。"));
    } else dialog.append(hint("此旧快照没有逐项数据，请核对下方内容。"));

    if (!history && !run) dialog.append(hint("原版本不可用，无法核对历史设置。"));
    if (run) dialog.append(hint("复现记录只比较当前实测快照，不推断运行先后。"));
    const configChanges=history ? changedSettings(history,target) : [];
    const sameConditions=history && homogeneous(target) && homogeneous(history) && !configChanges.length;
    if (configChanges.length) dialog.append(node("h3","实验设置有变化"),
      node("p",configChanges.join("\n"),"exp-summary"));
    if (!sameConditions) dialog.append(hint("实验条件不同或无法核实，仅展示数值，请手动复核。"));
    if (metric && !target.rows.some(row=>Number.isFinite(row.metrics[metric]))) {
      throw Error("目标版本缺少 "+metric+" 指标。请在侧栏选择可用指标，原内容保持不变。");
    }
    if ((chart || analysis) && !metric) throw Error("原快照缺少指标，请从实验侧栏重新选择，原内容保持不变。");
    const knownDirection=["higher","lower"].includes(direction);
    if (chart && !knownDirection) throw Error("图中的指标方向未确定，请在实验侧栏选择方向后重新绘图。");
    if (analysis && !knownDirection) dialog.append(hint("指标方向未确定，仅列出各项测量值。"));
    let next,unmatched=[];
    if (chart) {
      const update=await previewExperimentFigure(saved,{
        experiment_id:target.id,version:target.version,name:target.name,metric,source:target.source,
        rows:target.rows,csv:chartCSV(target.rows,metric),direction,run_id:target.run_id,
      });
      if (!active()) return;
      next=update.block;
      unmatched=update.unmatched;
    } else {
      next=await buildNext(target,{...saved,direction:sameConditions && knownDirection ? direction : ""});
      if (!active()) return;
      if (next.kind==="experiment_note") next.customized=false;
    }
    if (sourceOf(next)?.experiment_id!==target.id || sourceOf(next).version!==target.version || next.kind!==saved.kind) {
      throw Error("更新预览与目标版本不一致，已保留稿内快照。");
    }
    const edited=manual(saved);
    if (edited.length) dialog.append(hint("当前含"+edited.join("、")+"。确认更新后将替换文字或数据，保留可匹配的图层修改。"));
    if (unmatched.length) dialog.append(node("p","无法沿用的图层或标签 · "+unmatched.join("、"),"exp-summary"));
    dialog.append(node("h3","稿内快照"),renderBlock(saved),node("h3","更新预览"),renderBlock(next));
    const actions=node("div",null,"exp-actions");
    const accept=button("更新这一项",async()=>{
      accept.disabled=true;
      status.textContent="正在重新核对稿件与目标版本…";
      try {
        const current=await readExperiment(target.id);
        if (!active() || current.version!==target.version || !available(current)) {
          throw Error("稿件或实验版本已变化，未替换原内容。请刷新后重新核对。");
        }
        await commit(next);
        dialog.close();
      } catch (error) {
        status.textContent=error.message;
        status.scrollIntoView({block:"nearest"});
        accept.disabled=false;
      }
    },"primary");
    actions.append(button("保留原版本",close),accept);
    status.textContent="";
    dialog.append(actions);
  } catch (error) { status.textContent=error.message; }
}
