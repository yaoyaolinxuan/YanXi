import {openWritingAssistant} from "./ai-writing.js";
import {openFigureEditor} from "./figure-editor.js";
import {copyText,serializeBlocks,hasPrivateSetting} from "./draft-export.js";
import {localFetch} from "./local-api.js";
import {openComparison} from "./experiment-comparison.js";

const endpoint = "/api/library/experiments";
const draftsURL = "/api/library/drafts";
const types = {main: "主要结果", ablation: "分组比较", sensitivity: "敏感性分析", reproduction: "重复研究", other: "其他"};
const statuses = {queued: "排队中", running: "运行中", pending: "等待中", completed: "已完成", succeeded: "已完成",
  failed: "失败", cancelled: "已取消", canceled: "已取消", timed_out: "已超时", paused: "已暂停"};
const finished = item => ["completed", "succeeded"].includes(item.status);
const running = item => ["running", "queued", "pending"].includes(item.status);
const sourceType = item => item.source === "run" ? "复现记录" : "本地导入";
const versionLabel = item => item.source === "run" ? "运行 " + (item.run_id || item.id) : "第 " + item.version + " 版";
const writeRoute = id => "#write?" + new URLSearchParams({draft:id, panel:"experiments"});
const route = params => "#experiments?" + new URLSearchParams(params);
const recordURL = id => endpoint + "/" + encodeURIComponent(id);
const unique = values => [...new Set(values.filter(Boolean))];
const metricsOf = rows => unique(rows.flatMap(r => Object.keys(r.metrics)));
const labelOf = value => value || "未标注";
const dated = date => date && !Number.isNaN(Date.parse(date)) ?
  new Date(date).toLocaleString("zh-CN", {month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit"}) : "";

async function request(path, body, method = "POST") {
  const res = await localFetch(path, body === undefined ? {} :
    {method, headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)});
  const data = await res.json().catch(() => null);
  if (!res.ok || !data) throw Error(data?.error?.message || "未能读取数据，请重试。");
  return data;
}

function el(tag, text, className) {
  const n = document.createElement(tag);
  if (text !== undefined) n.textContent = text;
  if (className) n.className = className;
  return n;
}
const hint = text => el("p", text, "exp-hint");
function feedback() {
  const p = hint("");
  p.setAttribute("role","status");
  return p;
}
function button(text, fn, cls) {
  const b = el("button", text, cls);
  b.type = "button";
  b.onclick = fn;
  return b;
}
function link(text, href, cls) {
  const a = el("a", text, cls);
  a.href = href;
  return a;
}
function group(...items) {
  const n = el("div", undefined, "exp-actions");
  n.append(...items);
  return n;
}
function select(options) {
  const s = el("select");
  for (const [value, title] of options) s.add(new Option(title, value));
  return s;
}
function field(title, input) {
  const label = el("label", title, "field");
  label.append(input);
  return label;
}
function dialog(title) {
  const d = el("dialog", undefined, "exp-modal");
  d.setAttribute("aria-label",title);
  const head = group(el("h2",title), button("关闭", () => d.close()));
  d.append(head);
  document.body.append(d);
  d.onclose = () => d.remove();
  d.showModal();
  return d;
}

export function defaultDirection(metric) {
  // Whether a measurement is preferable high or low depends on the study.
  return "";
}

function consistent(rows) {
  const configs=new Map(), seen=new Set();
  for (const row of rows) {
    if (!row.model || !row.dataset || row.model==="未标注" || row.dataset==="未标注") return false;
    const key=JSON.stringify([row.model,row.dataset]);
    if (seen.has(key)) return false;
    seen.add(key);
    const value=JSON.stringify(Object.entries(row.config || {}).sort(([a],[b])=>a.localeCompare(b)));
    if (configs.has(row.dataset) && configs.get(row.dataset)!==value) return false;
    configs.set(row.dataset,value);
  }
  return true;
}
function missingMetric(rows,metric) {
  return rows.some(row => !Number.isFinite(row.metrics[metric]));
}

function comparisonHint(rows,metric,direction) {
  if (!consistent(rows)) return "标签不全、对象重复或组内研究条件不同，只列实测数值。";
  const missing = missingMetric(rows,metric) ? "未报告 "+metric+" 的对象不参与排名，绘图前请补齐。" : "";
  return missing + (direction ? "" : "请选择比较方向，否则仅列数值。");
}

function publicSettings(config) {
  // Only allow simple quantitative study descriptors into generated text.
  const keys=/^(sample_size|sample_count|duration|duration_days|interval|year|replicates|n|样本量|重复次数|年份|观测时长)$/i;
  return Object.fromEntries(Object.entries(config).filter(([k,v])=>keys.test(k) &&
    (Number.isFinite(v) || typeof v==="string" && /^[\w.+-]{1,32}$/.test(v))));
}
function chartSource(item,metric,direction) {
  if (!direction) throw Error("请先选择指标方向。");
  if (hasPrivateSetting(item.name)) throw Error("数据名含路径或私密字段，请先修改数据名。");
  return {experiment_id:item.id,version:item.version,name:item.name,source:item.source,
    run_id:item.run_id,rows:item.rows,csv:chartCSV(item.rows,metric),direction,metric};
}

function singleActions(item) {
  const panel=el("section",undefined,"exp-single");
  const metric=select(metricsOf(item.rows).map(k=>[k,k]));
  const order=select([["","排名方向未知"],["lower","越小越好"],["higher","越大越好"]]);
  const status=feedback();
  metric.ariaLabel="单项指标";order.ariaLabel="单项比较方向";
  metric.onchange=()=>{order.value=defaultDirection(metric.value);warn();};
  function warn() {
    status.textContent=comparisonHint(item.rows,metric.value,order.value);
  }
  order.onchange=warn;metric.onchange();
  function option(label,action) {
    return button(label,async()=>{
      try {await action();} catch(error) {status.textContent=error.message;}
    });
  }
  function copy(label,format,note_type) {
    return option(label,async()=>{
      const block=experimentBlock(item,{kind:note_type?"experiment_note":"experiment_table",
        metric:metric.value,direction:order.value,note_type});
      if (note_type && hasPrivateSetting(block.text)) throw Error("设置或分析含路径或私密字段，请先检查数据记录。");
      const text=note_type ? block.text : serializeBlocks([block],format);
      if (await copyText(text,note_type?"实验段落.txt":"实验表格."+format)) status.textContent="已复制 "+versionLabel(item)+" 的内容。";
    });
  }
  panel.append(el("h3","单独使用 · "+versionLabel(item)),group(metric,order),
    hint("复制 LaTeX 表格后，请在导言区加入 \\usepackage{graphicx}。"),
    group(copy("复制表格 LaTeX","tex"),copy("复制表格 Markdown","md"),copy("复制设置","md","setup"),
      copy("复制分析","md","analysis"),option("选指标绘图",async()=>{
        const experiment=chartSource(item,metric.value,order.value);
        openFigureEditor({card:{type:"chart_style",title:"分组比较",sources:[]},experiment});
      })),status);
  return panel;
}

function tableData(rows) {
  const metrics = metricsOf(rows);
  return {
    columns: ["分组", "比较对象", ...metrics],
    comparable:consistent(rows),
    cells: rows.map(r => [labelOf(r.dataset),labelOf(r.model),
      ...metrics.map(metric => Number.isFinite(r.metrics[metric]) ? String(r.metrics[metric]) : "—")]),
  };
}

// Compare only distinct models inside the same named dataset and metric.
function rankMetric({columns,cells,comparable}, metric, direction) {
  const col = columns.indexOf(metric,2);
  const groups = new Map();
  if (col < 0) return groups;
  // Older snapshots can lack the comparison flag. Never override a stored veto.
  const canRank = comparable !== false && ["lower","higher"].includes(direction) &&
    consistent(cells.map(([dataset,model]) => ({dataset,model})));
  for (const row of cells) {
    const [dataset,model] = row;
    if (!groups.has(dataset)) groups.set(dataset,{entries:[],missing:[]});
    const group = groups.get(dataset);
    const value = String(row[col] ?? "").trim();
    if (value && Number.isFinite(Number(value))) group.entries.push({model,value:Number(value)});
    else group.missing.push(model);
  }
  for (const group of groups.values()) {
    const {entries} = group;
    if (!canRank || entries.length < 2) continue;
    entries.sort((a,b) => direction === "lower" ? a.value-b.value : b.value-a.value);
    group.best = entries[0].value;
    group.tied = entries.filter(r => r.value === group.best);
    group.next = entries[group.tied.length];
  }
  return groups;
}

function resultsTable(data) {
  const {columns,cells,metric,direction} = data;
  const selected = columns.indexOf(metric,2);
  const groups = rankMetric(data,metric,direction);
  const box = el("div",undefined,"exp-table");
  const scroll = el("div",undefined,"exp-scroll");
  const table = el("table");
  const head = table.createTHead().insertRow();
  columns.forEach((name, col) => {
    const order = name === metric ? direction : defaultDirection(name);
    const arrow = col < 2 || !order ? "" : order === "lower" ? " ↓" : " ↑";
    const h = el("th",name + arrow);
    h.scope = "col";
    head.append(h);
  });
  let ranked = false;
  const body = table.createTBody();
  for (const fields of cells) {
    const row = body.insertRow();
    fields.forEach((value,col) => {
      const cell = row.insertCell();
      cell.textContent = value;
      const group = groups.get(fields[0]);
      if (col !== selected || !group?.tied || !String(value ?? "").trim()) return;
      const first = Number(value) === group.best;
      if (!first && Number(value) !== group.next?.value) return;
      cell.className = first ? "exp-first" : "exp-second";
      cell.title = first ? "组内最优" : "组内次优";
      ranked = true;
    });
  }
  scroll.append(table);
  box.append(scroll);
  if (ranked) box.append(hint("同一分组内，加粗为最优，下划线为次优。↓ 越小越好，↑ 越大越好。"));
  return box;
}

function configText(obj) {
  return Object.entries(obj || {}).map(([key, value]) =>
    key + " = " + (typeof value === "object" ? JSON.stringify(value) : value)).join("，");
}

function setupText(item) {
  const datasets = unique(item.rows.map(r => r.dataset));
  const models = unique(item.rows.map(r => r.model));
  const configs = new Map();
  for (const row of item.rows) {
    const text = configText(publicSettings({...item.config,...row.config}));
    if (!configs.has(text)) configs.set(text, []);
    configs.get(text).push([row.model,row.dataset].filter(Boolean).join(" / "));
  }
  const parts = [];
  if (datasets.length) parts.push("研究覆盖 " + datasets.join("、") + " 分组。");
  if (models.length) parts.push("数据记录中的比较对象包括 " + models.join("、") + "。");
  if (metricsOf(item.rows).length) parts.push("记录的指标为 " + metricsOf(item.rows).join("、") + "。");
  for (const [text,names] of configs) {
    if (text) parts.push((configs.size > 1 ? names.join("、") + " 的配置为 " : "研究条件为 ") + text + "。");
  }
  return parts.join("");
}

function analysisText({rows}, metric, direction) {
  const groups = rankMetric(tableData(rows),metric,direction);
  const sentences = [];
  for (const [dataset, {entries,missing,best,tied,next}] of groups) {
    const intro = dataset && dataset !== "未标注" ? "在 " + dataset + " 上，" : "在未注明分组的记录中，";
    if (missing.length) sentences.push(intro + missing.join("、") + " 未报告 " + metric + "。");
    if (!entries.length) continue;
    if (!tied) {
      sentences.push(intro + entries.map(r => (r.model === "未标注" ? "未标注比较对象" : r.model) + " 的 " + metric + " 为 " + r.value).join("，") + "。");
      continue;
    }
    const models = tied.map(r => r.model).join("、");
    const lead = intro + models + " 的 " + metric + (tied.length > 1 ? " 均为 " : " 为 ") + best;
    if (!next) sentences.push(lead + "，已报告该指标的比较对象数值相同。");
    else {
      const difference = Math.abs(best - next.value);
      const percent = difference / next.value * 100;
      const relative = next.value > 0 && best >= 0 && Number.isFinite(percent) && percent >= .005
        ? "（约 " + percent.toFixed(2) + "%）" : "";
      const delta = Number.isFinite(difference) ? " " + Number(difference.toPrecision(6)) + relative : "";
      sentences.push(lead + "，比 " + next.model + " 的 " + next.value +
        (direction === "lower" ? " 低" : " 高") + delta + "。");
    }
  }
  return sentences.join("\n");
}

export function chartCSV(rows, metric) {
  if ([metric,...rows.flatMap(row=>[row.dataset,row.model])].some(hasPrivateSetting))
    throw Error("绘图标签含路径或私密字段，请核对数据记录。");
  if (missingMetric(rows,metric)) throw Error("请先补齐所有比较对象的 "+metric+" 再绘图。");
  if (!consistent(rows)) throw Error("请补全比较对象与分组，并核对每组研究条件一致且比较对象不重复。");
  const groups = unique(rows.map(row => row.dataset)).length;
  const models = unique(rows.map(row => row.model)).length;
  if (!rows.length || groups > 12 || models > 8 || groups * models > 64) {
    throw Error("花瓣图支持 1 至 12 个分组、最多 8 个比较对象与 64 个柱位。请精简数据后导入。");
  }
  const quoted = str => '"' + str.replaceAll('"','""') + '"';
  return ["dataset,variant,score",...rows.map(row =>
    [quoted(row.dataset), quoted(row.model), row.metrics[metric]].join(","))].join("\n");
}

function experimentBlock(item, {kind, metric, direction, note_type}) {
  if ([item.name,metric,...item.rows.flatMap(r=>[r.dataset,r.model,...Object.keys(r.metrics)])].some(hasPrivateSetting))
    throw Error("名称或指标含本机路径或私密字段，请在数据记录中移除后再使用。");
  if (!finished(item) || !metricsOf(item.rows).length) throw Error("实验未完成或没有可用实测指标。");
  // Keep the displayed results and origin. Input configs can be large and stay in the versioned record.
  const rows = item.rows.map(({model,dataset,metrics,file}) => ({model,dataset,metrics,file}));
  const block = {kind, experiment_id:item.id, version:item.version, source:item.source,
    name:item.name, run_id:item.run_id, rows, metric, direction};
  if (kind === "experiment_table") return {...block, ...tableData(item.rows)};
  const text = note_type === "setup" ? setupText(item) : analysisText(item, metric, direction);
  if (!text) throw Error("当前版本缺少对应数据，请选择可用指标。");
  return {...block, note_type, text};
}

function warnings(item) {
  const box = el("div", undefined, "exp-warnings");
  for (const msg of item.warnings || []) box.append(hint(msg));
  return box;
}

function openImport(current, afterImport) {
  const d = dialog(current ? "导入新版本" : "导入研究数据");
  const name = el("input");
  name.placeholder = "例如，两地样本对照";
  name.maxLength = 180;
  name.value = current?.name || "";
  const type = select(Object.entries(types));
  type.value = current?.type || "main";
  const model = el("input");
  const dataset = el("input");
  model.placeholder = "如 甲组";
  dataset.placeholder = "如 地区一";
  const fallback = el("details");
  const fallbackFields = group(field("比较对象",model), field("分组",dataset));
  fallback.append(el("summary","文件里缺少比较对象或分组？"), fallbackFields);
  const files = el("div",undefined,"exp-files");
  const preview = el("div",undefined,"exp-preview");
  const status = feedback();
  const approve = button("确认导入", () => submit(true), "primary");
  const check = button("预览结果", () => submit(false), "primary");
  const fields = el("fieldset",undefined,"exp-import");
  let batch = [];
  let automaticName;
  let ready = null;
  function invalidate() {
    ready = null;
    preview.replaceChildren();
    status.textContent = "";
    approve.hidden = true;
    check.hidden = false;
    check.disabled = !batch.some(file => file.selected);
  }
  fields.oninput = invalidate;
  function choose(directory) {
    const input = el("input");
    input.type = "file";
    input.multiple = true;
    input.hidden = true;
    input.accept = ".csv,.json,.log,.txt";
    if (directory) input.setAttribute("webkitdirectory","");
    input.onchange = () => {
      const all = [...input.files];
      input.value = "";
      if (!all.length) return;
      const items = all.filter(f => /\.(csv|json|txt|log)$/i.test(f.name) && !/(^|\/)\./.test(f.webkitRelativePath || f.name));
      const ignored = all.length - items.length;
      batch = items.map(file => ({file, name:file.webkitRelativePath || file.name, selected:true}));
      files.replaceChildren();
      invalidate();
      if (!items.length) {
        status.textContent = "未找到可导入的 CSV、JSON、TXT 或 LOG 文件。";
        return;
      }
      if (!name.value.trim() || name.value === automaticName) {
        automaticName = (items[0].webkitRelativePath?.split("/")[0] ||
          items[0].name.replace(/\.[^./]+$/, "")).slice(0,180);
        name.value = automaticName;
      }
      const count = hint("");
      function updateCount() {
        const selected = batch.filter(entry => entry.selected);
        const total = selected.reduce((n,x) => n + x.file.size,0);
        count.textContent = "已选 " + selected.length + " 份 · " + Math.ceil(total / 1024) + " KB" +
          (ignored ? " · 已忽略 " + ignored + " 份其他文件" : "");
        invalidate();
      }
      const choices = el("div",undefined,"exp-file-options");
      for (const entry of batch) {
        const box = el("input");
        box.type = "checkbox";
        box.checked = true;
        box.onchange = () => {entry.selected = box.checked; updateCount();};
        const label = el("label");
        label.append(box, entry.name);
        choices.append(label);
      }
      updateCount();
      files.append(count,choices);
    };
    fields.append(input);
    return button(directory ? "选择目录" : "选择文件", () => input.click());
  }

  async function submit(commit) {
    const entries = batch.filter(f => f.selected);
    if (!entries.length || (commit && !ready)) return;
    if (!name.value.trim()) {
      status.textContent = "请填写数据名称。";
      name.focus();
      return;
    }
    if (entries.length > 64 || entries.reduce((sum, f) => sum + f.file.size,0) > 8*1024*1024) {
      status.textContent = "请选取最多 64 份文件，总大小不超过 8 MiB。";
      return;
    }
    fields.disabled = check.disabled = approve.disabled = true;
    status.textContent = commit ? "正在保存…" : "正在读取所选文件…";
    try {
      if (!commit) {
        const payload = {type:type.value,name:name.value.trim(),files:[]};
        for (const entry of entries) {
          const bytes = await entry.file.arrayBuffer();
          let content;
          try { content = new TextDecoder("utf-8",{fatal:true}).decode(bytes); }
          catch { throw Error(entry.name + " 不是 UTF-8 文本，请转换编码后重试。"); }
          payload.files.push({name:entry.name,content});
        }
        if (!d.open) return;
        if (model.value.trim()) payload.model = model.value.trim();
        if (dataset.value.trim()) payload.dataset = dataset.value.trim();
        const item = await request(endpoint + "/preview",payload);
        if (!d.open) return;
        preview.replaceChildren(warnings(item),resultsTable(tableData(item.rows)),configDetails(item));
        status.textContent = "共 " + item.rows.length + " 条记录。请核对数值与来源，确认后保存。";
        ready = payload;
        approve.hidden = false;
        check.hidden = true;
        preview.scrollIntoView({block:"nearest"});
      } else {
        const item = await request(current ? recordURL(current.id) + "/versions" : endpoint,
          current ? {...ready,version:current.version} : ready);
        if (d.open) {
          d.close();
          afterImport(item);
        }
      }
    } catch (error) {
      status.textContent = error.message;
    } finally {
      fields.disabled = check.disabled = approve.disabled = false;
    }
  }

  const sample = el("details",undefined,"exp-format");
  sample.append(el("summary","查看文件格式示例"),
    el("pre","dataset,variant,score\n地区一,甲组,42\n地区一,乙组,37\n\n" +
      '{"dataset":"地区一","variant":"甲组","metrics":{"score":42}}'),
    hint("dataset 代表分组，variant 代表比较对象。score 可替换为任意数值指标名称。"));
  const uploads = group(choose(false),choose(true));
  fields.append(group(field("数据名称",name),field("数据类型",type)),
    hint("选择 CSV、JSON、TXT 或 LOG。请只勾选研究数据文件，预览时由本机工作台解析。"),
    uploads,files,fallback,sample);
  if (current) d.append(hint("新版本将使用本次选择的全部数据。此前插入草稿的结果会保留，可在正文中对比和更新。"));
  d.append(fields,preview,status,group(check,approve));
  invalidate();
}

function configDetails(item) {
  const box = el("details",undefined,"exp-info");
  const body = el("div");
  if (configText(item.config)) body.append(hint("共同配置 · " + configText(item.config)));
  for (const row of item.rows) {
    const settings = configText(row.config);
    if (!row.file && !settings) continue;
    const origin = [row.dataset,row.model,row.file].filter(Boolean).join(" / ");
    body.append(hint([origin,settings].filter(Boolean).join(" · ")));
  }
  if (!body.childElementCount && !item.files?.length) return document.createDocumentFragment();
  box.append(el("summary","核对来源与配置"));
  for (const source of item.files || []) box.append(hint(source));
  box.append(body);
  return box;
}

function statusBadge(item) {
  const badge = el("span",statuses[item.status] || item.status,"exp-badge");
  if (running(item)) badge.classList.add("is-live");
  else if (!finished(item)) badge.classList.add("is-inactive");
  return badge;
}

function experimentMeta(item) {
  const datasets = unique(item.rows.map(r => r.dataset));
  const models = unique(item.rows.map(r => r.model));
  return [types[item.type], ...[datasets,models].map((entries,i) =>
    entries.length > 1 ? entries.length + (i ? " 个比较对象" : " 个分组") : entries[0])].filter(Boolean).join(" · ");
}

export function mountExperiments({root,sidebar,getDraft,save,insertBlock,openFlower,locate,renderDraft,snapshot}) {
  let catalog = new Map();
  let pageVersion = 0;
  let sideVersion = 0;
  let poll;
  let stream;
  let filter = "";
  let term = "";
  const notices = new WeakMap();
  const metricChoices = new WeakMap();

  function setCatalog(data) {
    catalog = new Map(data.map(item => [item.id,item]));
    refreshNotices();
  }

  function hide() {
    pageVersion++;
    sideVersion++;
    clearTimeout(poll);
    stream?.close();
    stream = null;
    document.querySelectorAll("dialog.exp-modal[open]").forEach(d => d.close());
  }

  function attachDraft(item, drafts, preselected) {
    const box = el("section",undefined,"exp-link-draft");
    const label = el("h3","关联草稿");
    box.append(label);
    if (!drafts) {
      box.append(hint("暂时无法读取草稿库，请刷新后重试。"));
      return box;
    }
    if (!drafts.length) {
      box.append(hint("在写作台新建草稿后，即可关联这项实验。"),link("打开草稿库","#write","button"));
      return box;
    }
    const list = select(drafts.map(d => [d.id,d.title || "未命名草稿"]));
    list.setAttribute("aria-label","选择草稿");
    if (drafts.some(d => d.id === preselected)) list.value = preselected;
    const status = feedback();
    const open = link("去写作台","","button");
    const attach = button("关联到草稿",async () => {
      const draft = drafts.find(d => d.id === list.value);
      list.disabled = attach.disabled = true;
      try {
        const changed = await request(draftsURL + "/" + encodeURIComponent(draft.id), {
          revision:draft.revision,experiment_ids:[...new Set([...draft.experiment_ids,item.id])],
        },"PATCH");
        Object.assign(draft,changed);
        sync();
        status.textContent = "数据已关联，可在写作台插入结果。";
      } catch (error) {
        status.textContent = error.message + " 请刷新后重试。";
      } finally { list.disabled = attach.disabled = false; }
    },"primary");
    function sync() {
      const linked = drafts.find(d => d.id === list.value)?.experiment_ids.includes(item.id);
      attach.hidden = Boolean(linked);
      open.hidden = !linked;
      open.href = writeRoute(list.value);
      status.textContent = linked ? "已关联此草稿。" : "";
    }
    list.onchange = sync;
    sync();
    box.append(group(list,attach,open),status);
    return box;
  }

  function show(params = new URLSearchParams()) {
    hide();
    const version = pageVersion;
    const draftId = params.get("draft");
    const paperId = params.get("paper");
    const context = {};
    if (draftId) context.draft = draftId;
    if (paperId) context.paper = paperId;
    let selected = params.get("id");
    const note = el("div",undefined,"exp-hint");
    note.setAttribute("role","status");
    const section = el("div",undefined,"exp-page");
    const list = el("div",undefined,"exp-index");
    const detail = el("article",undefined,"exp-detail");
    const main = el("div",undefined,"exp-layout");
    const tabs = el("div",undefined,"exp-tabs");
    tabs.setAttribute("role","group");
    tabs.setAttribute("aria-label","筛选实验来源");
    const toolbar = el("div",undefined,"exp-toolbar");
    const search = el("input");
    search.type = "search";
    search.placeholder = "检索数据、比较对象或分组";
    search.setAttribute("aria-label","检索实验");
    if (selected) { filter = ""; term = ""; }
    search.value = term;
    let drafts;
    let opened;
    let detailVersion = 0;
    const current = () => version === pageVersion;
    const refresh = button("刷新", () => show(params));
    function imported(item) {
      if (!current()) return;
      const hash = route({...context,id:item.id});
      if (hash === location.hash) show(new URLSearchParams({...context,id:item.id}));
      else location.hash = hash;
    }

    const compare = button("对比分析", () => openComparison([...catalog.values()], opened, {
      modal:dialog("对比分析"), button,field,select,hint,group,versionLabel,sourceType,defaultDirection,
      load:payload => request(endpoint+"/compare",payload),
      url:row => route({...context,id:row.id,version:row.version})
    }));
    compare.disabled = true;
    const title = group(el("h1","实验台"),group(link("返回写作台","#write","button"),compare,
      button("导入研究数据", () => openImport(null,imported),"primary")));
    title.classList.add("exp-title");
    const contextBar = el("div",undefined,"exp-context");
    for (const [value,text] of [["","全部数据"]]) {
      const tab = button(text, () => { filter=value; drawList(); });
      tab.dataset.source = value;
      tabs.append(tab);
    }
    const count = hint("");
    toolbar.append(tabs,group(count,search,refresh));
    main.append(list,detail);
    note.textContent = "正在读取数据记录…";
    section.append(title,contextBar,toolbar,note,main);
    root.replaceChildren(section);

    function renderContext() {
      contextBar.replaceChildren();
      if (draftId) contextBar.append(link("← 返回草稿",writeRoute(draftId)));
      if (paperId) contextBar.append(link("← 返回论文","#source?" + new URLSearchParams({paper:paperId})));
    }

    function viewRecord(item, latest) {
      stream?.close();
      stream = null;
      opened = item;
      const head = el("div",undefined,"exp-record-head");
      head.append(group(el("span",sourceType(item) + " · " + versionLabel(item),"exp-overline"),statusBadge(item)),
        el("h2",item.name),hint([experimentMeta(item),dated(item.updated_at)].filter(Boolean).join(" · ")));
      detail.replaceChildren(head);
      if (item.summary) detail.append(el("p",item.summary,"exp-summary"));
      detail.append(warnings(item));
      if (item.rows.length) {
        if (!finished(item)) detail.append(hint("以下数据尚未确认为最终结果。完成后可在写作台引用。"));
        detail.append(resultsTable(tableData(item.rows)),configDetails(item));
      } else detail.append(hint("暂无可用的结果指标。"));
      if (finished(item) && metricsOf(item.rows).length) detail.append(singleActions(item));
      if (item.source === "import") {
        const next = button("导入新版本", () => openImport(latest,imported));
        const lines = group(next);
        if (latest.version > 1) {
          const versions = select(Array.from({length:latest.version},(_,i) => {
            const n=latest.version-i;
            return [n,"第 " + n + " 版" + (i === 0 ? "（最新）" : "")];
          }));
          versions.setAttribute("aria-label","查看历史版本");
          versions.value = item.version;
          versions.onchange = async () => {
            const token = ++detailVersion;
            versions.disabled = true;
            try {
              const data = await request(recordURL(item.id) + "?version=" + versions.value);
              if (current() && token === detailVersion) {
                params.set("id",item.id);
                if (data.version === latest.version) params.delete("version");
                else params.set("version",data.version);
                history.replaceState(history.state,"",route(params));
                viewRecord(data,latest);
              }
            } catch (error) {
              if (current() && token === detailVersion) {
                versions.value = item.version;
                versions.disabled = false;
                note.textContent = error.message;
              }
            }
          };
          lines.prepend(versions);
        }
        detail.append(lines);
      }
      if (item.version === latest.version) detail.append(attachDraft(item,drafts,draftId));
      else detail.append(hint("当前正在查看历史版本。切回最新版即可关联草稿。"));
    }

    function drawList(background = false) {
      detailVersion++;
      list.replaceChildren();
      for (const tab of tabs.children) tab.setAttribute("aria-pressed",String(tab.dataset.source === filter));
      const query = term.trim().toLowerCase();
      const matches = [...catalog.values()].filter(item =>
        (!filter || item.source === filter) && (!query || [item.name,item.run_id,types[item.type],
          ...item.rows.flatMap(r => [r.model,r.dataset])].some(s => s?.toLowerCase().includes(query))));
      count.textContent = matches.length + " 项";
      note.textContent = "";
      if (!matches.length) {
        stream?.close();
        stream = null;
        opened = null;
        main.hidden = true;
        if (query || filter) {
          note.textContent = filter === "run" && !query ? "尚无复现记录。" : "没有符合条件的实验。";
          note.append(" ",button("清除筛选",() => {filter="";term=search.value="";drawList();}));
        } else {
          const empty = el("div",undefined,"exp-empty");
          empty.append(el("h2","导入第一份实验结果"),
            hint("选择 CSV、JSON、TXT 或 LOG 文件，也可从实验目录中挑选。预览数据后，关联到你的论文。"),
            button("选择结果文件",() => openImport(null,imported),"primary"));
          note.append(empty);
        }
        return;
      }
      main.hidden = false;
      const chosen = matches.find(item => item.id === selected) || matches[0];
      selected = chosen.id;
      for (const item of matches) {
        const entry = button("", () => {
          selected = item.id;
          params.set("id",selected);
          params.delete("version");
          history.replaceState(history.state,"",route({...context,id:selected}));
          drawList();
          if (matchMedia("(max-width: 720px)").matches) detail.scrollIntoView({block:"start"});
        },"exp-row");
        entry.setAttribute("aria-pressed",String(item.id === selected));
        entry.append(group(el("strong",item.name),statusBadge(item)),hint(experimentMeta(item)),
          hint([sourceType(item),item.source !== "run" ? versionLabel(item) : "",dated(item.updated_at)].filter(Boolean).join(" · ")));
        list.append(entry);
      }
      const requested = params.get("id") === chosen.id && params.get("version");
      if (background && opened?.id === chosen.id && (requested ||
        JSON.stringify(opened) === JSON.stringify(chosen))) return;
      if (chosen.source === "import" && requested && Number(requested) !== chosen.version) {
        const token = detailVersion;
        stream?.close();
        detail.replaceChildren(hint("正在读取历史版本…"));
        request(recordURL(chosen.id) + "?version=" + encodeURIComponent(requested)).then(data => {
          if (current() && token === detailVersion) viewRecord(data,chosen);
        }).catch(error => {
          if (current() && token === detailVersion) {
            note.textContent = error.message + " 下方显示最新结果。";
            viewRecord(chosen,chosen);
          }
        });
      } else viewRecord(chosen,chosen);
    }

    search.oninput = () => {term=search.value;drawList();};
    async function reload(initial) {
      try {
        const [items,draftList] = await Promise.all([
          request(endpoint), initial ? request(draftsURL).catch(() => null) : drafts,
        ]);
        if (!current()) return;
        drafts=draftList;
        if (initial) renderContext();
        const old = [...catalog.values()];
        setCatalog(items);
        compare.disabled = false;
        if (initial || JSON.stringify(old) !== JSON.stringify(items)) drawList(!initial);
        if (initial && params.has("id") && !catalog.has(params.get("id"))) {
          note.prepend("未找到该实验，请核对来源。");
        }
      } catch (error) {
        if (current()) note.textContent = error.message;
      } finally {
        if (current() && ([...catalog.values()].some(running))) {
          poll=setTimeout(() => reload(false),6000);
        }
      }
    }
    return reload(true);
  }

  function renderSidebar(draft, initial) {
    const ids = draft.experiment_ids || [];
    const manage = route({draft:draft.id});
    const tools = group(button("导入研究数据",() => {
      openImport(null,item => {
        if (draft.id !== getDraft()?.id) return;
        catalog.set(item.id,item);
        attach(item.id);
      });
    },"primary"),link("管理数据",manage,"button"),button("刷新",refreshSidebar));
    const panel = el("div",undefined,"exp-sidebar");

    function attach(id) {
      const current = getDraft();
      if (!id || current?.id !== draft.id) return;
      current.experiment_ids = unique([...(current.experiment_ids || []),id]);
      save();
      renderSidebar(current,id);
      refreshNotices();
    }
    function detach(id) {
      const current = getDraft();
      if (current?.id !== draft.id) return;
      current.experiment_ids = current.experiment_ids.filter(key => key !== id);
      save();
      renderSidebar(current);
    }
    const review=el("div",undefined,"exp-impact");
    panel.append(tools,review);
    if (draft.blocks.some(b=>b.experiment || b.experiment_id)) {
      import("./experiment-review.js").then(({impactList})=>{
        if (review.isConnected && draft===getDraft()) review.replaceChildren(impactList(draft,catalog,locate));
      }).catch(error=>{review.textContent="暂时无法核对实验。"+error.message;});
    }
    const available = [...catalog.values()].filter(item => !ids.includes(item.id));
    if (available.length) {
      const add = select([["","选择已有实验"],...available.map(item => [item.id,
        item.name + " · " + versionLabel(item)])]);
      add.setAttribute("aria-label","选择已有实验");
      const go = button("关联",() => attach(add.value));
      go.disabled = true;
      add.onchange = () => {go.disabled = !add.value;};
      panel.append(group(add,go));
    }
    if (!ids.length) panel.append(hint("关联实验后，可插入指标表、研究条件和结果分析，也可以用所选指标绘制花瓣图。"));

    for (const id of [...ids].sort((a,b)=>Number(b===initial)-Number(a===initial))) {
      const item = catalog.get(id);
      const card = el("section",undefined,"exp-side-card");
      const remove = button("取消关联",() => detach(id),"exp-text");
      remove.title = "保留已插入的内容";
      panel.append(card);
      if (!item) {
        card.append(hint("此实验暂时不可用"),remove);
        continue;
      }
      const jump = link("查看实验",route({draft:draft.id,id}));
      card.append(group(el("h3",item.name),statusBadge(item)),hint([experimentMeta(item),versionLabel(item)].join(" · ")),
        group(jump,remove));
      if (!finished(item) || !metricsOf(item.rows).length) {
        const progress = Number.isFinite(item.progress) ? item.progress + "%" : "";
        card.append(hint([item.stage || item.summary,progress].filter(Boolean).join(" · ") ||
          "暂无可以引用的完整结果。"));
        continue;
      }
      const metrics = metricsOf(item.rows);
      const score = select(metrics.map(key => [key,key]));
      score.setAttribute("aria-label","选择指标");
      const order = select([["","排名方向"],["lower","越小越好"],["higher","越大越好"]]);
      order.setAttribute("aria-label","指标方向");
      if (!metricChoices.has(draft)) metricChoices.set(draft,new Map());
      const choices=metricChoices.get(draft), prior=choices.get(id);
      const msg=feedback();
      function remember() {
        choices.set(id,{metric:score.value,direction:order.value});
        msg.textContent=comparisonHint(item.rows,score.value,order.value);
      }
      score.onchange=()=>{order.value=defaultDirection(score.value);remember();};
      order.onchange=remember;
      if (prior && metrics.includes(prior.metric)) {
        score.value=prior.metric;order.value=prior.direction;remember();
      } else {
        score.onchange();
        if (prior) msg.textContent="上一版的 "+prior.metric+" 不可用，请确认新指标。";
      }
      function addBlock(kind, note_type) {
        if (draft.id !== getDraft()?.id) return;
        try {
          const block = experimentBlock(item,{kind,metric:score.value,direction:order.value,note_type});
          insertBlock(block);
          msg.textContent = "已插入草稿。";
        } catch (error) {msg.textContent = error.message;}
      }
      async function flower() {
        if (draft.id !== getDraft()?.id) return;
        if (!order.value) {
          msg.textContent = "请先选择指标方向。";
          order.focus();
          return;
        }
        try {
          msg.textContent="";
          await openFlower(chartSource(item,score.value,order.value));
        } catch (error) { msg.textContent = error.message; }
      }
      const grid = el("div",undefined,"exp-add-actions");
      grid.append(button("插入表格",() => addBlock("experiment_table")),
        button("绘制花瓣图",flower),button("插入研究条件",() => addBlock("experiment_note","setup")),
        button("插入结果分析",() => addBlock("experiment_note","analysis")));
      card.append(group(score,order),hint("表格保留全部指标。花瓣图和数值对比使用所选指标。"),grid,msg);
    }
    sidebar.replaceChildren(panel);
  }

  async function refreshSidebar() {
    const token = ++sideVersion;
    const id = getDraft()?.id;
    if (!id) {
      sidebar.replaceChildren();
      return;
    }
    sidebar.replaceChildren(hint("正在读取实验…"));
    try {
      const items = await request(endpoint);
      if (token !== sideVersion || id !== getDraft()?.id) return;
      setCatalog(items);
      renderSidebar(getDraft());
    } catch (error) {
      if (token === sideVersion && id === getDraft()?.id) {
        sidebar.replaceChildren(hint(error.message),button("重试",refreshSidebar));
      }
    }
  }

  function refreshNotices() {
    for (const n of document.querySelectorAll(".exp-notice")) notices.get(n)?.();
  }

  function sourceNotice(source, update) {
    const n = el("div",undefined,"exp-notice");
    function display() {
      const latest = catalog.get(source.experiment_id);
      const isRun = source.source === "run" || latest?.source === "run";
      const params = {id:source.experiment_id,...(getDraft()?.id ? {draft:getDraft().id} : {})};
      const href = route(params);
      const label = isRun ? "运行 "+(source.run_id || source.experiment_id) : "第 " + source.version + " 版";
      const reference = isRun ? href : route({...params,version:source.version});
      n.replaceChildren();
      if (update && source.kind) n.append(link("实验来源 · " + source.name + " · " + label,reference));
      if (!latest) {n.append(hint("实验暂不可用，保留原快照，可在实验侧栏刷新。"));return;}
      if (latest.version === source.version) return;
      const alert = hint(isRun ? "复现记录已变化，当前保留引用时的数据。":"关联实验已有新结果，当前保留引用时的数据。");
      if (update && finished(latest) && latest.rows.length) {
        alert.append(" ",button("对比更新",()=>update(latest)));
      } else alert.append(" ",link("查看最新结果",href));
      n.append(alert);
    }
    notices.set(n,display);
    display();
    return n;
  }

  function renderBlock(block,index,remove) {
    const section = el("section",undefined,"draft-material exp-block");
    section.dataset.kind = block.kind;
    const table = block.kind === "experiment_table";
    const title = table ? "实验表格" : block.note_type === "setup" ? "研究条件" : "结果分析";
    function paint() {
      section.replaceChildren(el("p",title,"material-kind"),el("h2",block.name));
      if (table) section.append(resultsTable(block));
      else {
        const text = el("textarea");
        text.rows = 3;
        text.setAttribute("aria-label",title);
        text.value = block.text;
        function fit() {
          if (!text.offsetWidth) return;
          text.style.height="auto";
          text.style.height=(text.scrollHeight+4) + "px";
        }
        text.oninput = () => {
          block.text = text.value;
          block.customized = true;
          fit();
          save();
        };
        section.append(text);
        requestAnimationFrame(fit);
      }
      const footer = group(sourceNotice(block,compare),button("移除" + title,()=>remove()));
      if (!table) footer.prepend(button("AI 润色",polish));
      const feedbackText=feedback();
      for (const [format,label] of [["md","Markdown"],["tex","LaTeX"]]) {
        footer.append(button("复制 "+label,async()=>{
          try {
            const value=serializeBlocks([block],format);
            if (await copyText(value,"实验片段."+format)) feedbackText.textContent="已复制稿内快照。";
          } catch(error) {feedbackText.textContent=error.message;}
        }));
      }
      if (table) section.append(hint("LaTeX 表格需要 graphicx 宏包。"));
      section.append(footer,feedbackText);
    }
    function polish() {
      const doc=getDraft(), id=doc.id, text=block.text;
      const isCurrent=()=>doc===getDraft() && id===doc.id && doc.blocks[index]===block && block.text===text;
      openWritingAssistant({text,kind:block.note_type,isCurrent,onAccept:value=>{
        if (!isCurrent()) return;
        snapshot("AI 改写");block.text=value;block.customized=true;paint();save();
      }});
    }
    function compare(latest) {compareBlock(block,index,latest);}
    paint();
    return section;
  }

  async function compareBlock(block,index,latest) {
    const doc=getDraft();
    const {compareExperiment}=await import("./experiment-review.js");
    if (getDraft()!==doc || doc.blocks[index]!==block) return;
    await compareExperiment({block,index,latest,getDraft,buildNext:experimentBlock,commit(next) {
      if (getDraft()!==doc || doc.blocks[index]!==block) return false;
      snapshot("更新");doc.blocks[index]=next;
      renderDraft();save();refreshSidebar();locate(index);
      return true;
    }});
  }
  return {show,hide,refreshSidebar,renderBlock,sourceNotice,compareBlock};
}
