import {localFetch} from "./local-api.js";
import {api,element,rememberMaterialFocus,requestMaterialInsert} from "./library.js";
import {chartCSV,defaultDirection} from "./experiments.js";
import {editedSVG,matchChartLayers,mountVectorEditor} from "./vector-editor.js";
import {copyText,exportFigure,figureSnippet,assertPublicFigure} from "./draft-export.js";

export async function loadFigureSVG(card) {
  const url = new URL(card.template.svg_url, location.origin);
  if (url.origin !== location.origin || !url.pathname.startsWith("/api/library/figure-assets/")) {
    throw Error("找不到此图的本地源文件。");
  }
  const res = await localFetch(url);
  if (!res.ok) throw Error("无法读取图形，请确认论文资源已同步。");
  return res.text();
}

export async function getFigureSVG(block) {
  return block.kind === "figure_layout"
    ? editedSVG(await loadFigureSVG(block.card), block.edits || {})
    : block.svg;
}

function snapshot(source, modified=false) {
  const {experiment_id,version,name,metric,source:origin,run_id,rows} = source;
  const item = {experiment_id,version,name,metric,source:origin,modified:Boolean(modified || source.modified)};
  if (run_id) item.run_id = run_id;
  if (rows) item.rows = rows.map(({dataset,model,metrics}) => ({dataset,model,metrics:{...metrics}}));
  return item;
}

export async function previewExperimentFigure(block, experiment) {
  const spec = {...block.spec, csv:experiment.csv, direction:experiment.direction || block.spec.direction, use_source_layout:false};
  const {svg} = await api("/api/library/render-chart",{material_id:block.card.id,...spec});
  const {edits,unmatched} = matchChartLayers(svg,block.edits);
  return {unmatched,block:{...structuredClone(block),spec,edits,svg:editedSVG(svg,edits),experiment:snapshot(experiment)}};
}

function button(text,action,cls) {
  const node = element("button",text,cls);
  node.type = "button";
  node.onclick = action;
  return node;
}

function experimentPicker(controls,apply) {
  const details = element("details",undefined,"chart-picker");
  const status = element("p","","hint");
  status.setAttribute("role","status");
  const fields = element("div");
  details.append(element("summary","选用实验指标"),fields,status);
  controls.querySelector("legend").after(details);
  const select = (id,label,parent=fields) => {
    const field = element("label",label,"field");
    const control = element("select");
    control.id = "chart-" + id;
    field.append(control);
    parent.append(field);
    return control;
  };
  let version = 0;
  const endpoint = "/api/library/experiments";
  const usable = item => ["completed","succeeded"].includes(item.status) && item.rows?.some(row=>
    Object.values(row.metrics || {}).some(Number.isFinite));

  function showMetrics(item,options) {
    options.replaceChildren();
    if (!usable(item)) {status.textContent="当前版本没有已完成的实测数据。";return;}
    const metric = select("metric","实验指标",options);
    const keys = new Set(item.rows.flatMap(r=>Object.keys(r.metrics).filter(key=>Number.isFinite(r.metrics[key]))));
    for (const key of keys) metric.add(new Option(key,key));
    const order = select("order","比较方向",options);
    order.add(new Option("请选择方向",""));
    order.add(new Option("数值越小越好","lower"));
    order.add(new Option("数值越大越好","higher"));
    metric.onchange = () => { order.value=defaultDirection(metric.value); };
    metric.onchange();
    options.append(button("用此指标绘图",()=>{
      try {
        if (!order.value) throw Error("请先选择该指标的比较方向。");
        const csv = chartCSV(item.rows,metric.value);
        apply({experiment_id:item.id,version:item.version,source:item.source,run_id:item.run_id,
          name:item.name,metric:metric.value,direction:order.value,csv,rows:item.rows});
        details.open=false;
      } catch (error) { status.textContent=error.message; }
    }));
  }

  async function load() {
    const token = ++version;
    fields.replaceChildren();
    status.textContent = "正在读取已完成的实验…";
    try {
      const catalog = (await api(endpoint)).filter(usable);
      if (token !== version) return;
      if (!catalog.length) {
        status.textContent="暂无已完成的实测记录。可在写作台的“研究数据”中导入数据，或在下方直接粘贴 CSV。";
        return;
      }
      status.textContent="";
      const record = select("experiment","已完成实验");
      for (const item of catalog) record.add(new Option(item.name,item.id));
      const extra = element("div");
      fields.append(extra);
      record.onchange = () => {
        ++version;
        extra.replaceChildren();
        status.textContent="";
        const latest = catalog.find(item=>item.id===record.value);
        const options = element("div");
        if (latest.source !== "run" && latest.version>1) {
          const history = select("version","实验版本",extra);
          for (let i=latest.version;i>0;i--) history.add(new Option("第 "+i+" 版",String(i)));
          history.onchange = async () => {
            const ticket = ++version;
            status.textContent="正在读取版本…";
            options.replaceChildren();
            try {
              const item = await api(endpoint+"/"+encodeURIComponent(latest.id)+"?version="+history.value);
              if (ticket!==version) return;
              status.textContent="";
              showMetrics(item,options);
            } catch(error) { if(ticket===version) status.textContent=error.message; }
          };
        }
        extra.append(options);
        showMetrics(latest,options);
      };
      record.onchange();
    } catch (error) { if(token===version) status.textContent=error.message; }
  }
  details.ontoggle = () => { if (details.open) load(); else ++version; };
  return () => { ++version; details.open=false; fields.replaceChildren(); };
}

function mountDialog() {
  const dialog = document.querySelector("#chart-dialog");
  const $ = selector=>dialog.querySelector(selector);
  const controls = $(".chart-fields");
  const retry = $("#chart-retry");
  const submit = $("#insert-chart");
  const message = $("#preview-state");
  const feedback = element("span","","material-feedback");
  feedback.setAttribute("role","status");
  const format = element("select");
  format.setAttribute("aria-label","插图格式");
  format.id = "chart-format";
  for (const [key,name] of [["svg","SVG 矢量文件"],["png","PNG 图片"],["zip","插图包 ZIP"],["tex","LaTeX 插图代码"],["md","Markdown 插图代码"]]) {
    format.add(new Option(name,key));
  }
  const download = $("#download-chart");
  download.before(feedback,format);
  format.onchange = () => {
    download.textContent = ({svg:"下载 SVG",png:"下载 PNG",zip:"下载插图包",tex:"复制 LaTeX",md:"复制 Markdown"})[format.value];
    feedback.textContent=["zip","tex"].includes(format.value) ? "LaTeX 需 graphicx 宏包。" : "";
  };
  let card, initial, source, edits, baseTitle, originalCSV, useSourceLayout, accept;
  let session=0, renderVersion=0, timer, restoreFocus;
  const editor = mountVectorEditor($("#chart-preview"), {onChange(updated) {
    const titleChanged = edits.title?.text !== updated.title?.text;
    edits = updated;
    if (titleChanged) $("#chart-title").value=edits.title?.text ?? baseTitle;
  }});
  const resetPicker = experimentPicker(controls, experiment => {
    source=experiment;
    originalCSV=experiment.csv;
    useSourceLayout=false;
    $("#chart-data").value=experiment.csv;
    $("#chart-direction").value=experiment.direction;
    showSource();
    redraw();
  });
  function showSource() {
    const origin=source ? [source.name,source.metric,source.source==="run" ? "运行 "+(source.run_id || source.experiment_id) :
      "第 "+source.version+" 版"].join(" · ") : "分组比较";
    const modified = source && (source.modified || $("#chart-data").value!==originalCSV);
    controls.querySelector(":scope > .hint").textContent=origin+(modified?"（已手改数据）":"")+
      "。柱长按组内名次计算，画布改字只影响显示。请在 CSV 中修改数值，并核对来源与署名。";
  }
  function spec() {
    return {title:baseTitle,csv:$("#chart-data").value,
      direction:$("#chart-direction").value,color:$("#chart-color").value,use_source_layout:useSourceLayout};
  }
  function pending(label) {
    clearTimeout(timer);
    editor.clear();
    retry.hidden=true;
    feedback.textContent="";
    message.textContent=label;
    submit.disabled=download.disabled=true;
  }
  function showError(error, retryAction) {
    message.textContent=error.message;
    retry.hidden=false;
    retry.onclick=retryAction;
  }
  function redraw() {
    const token=++renderVersion;
    pending("正在重绘…");
    showSource();
    timer=setTimeout(async()=>{
      try {
        const {svg}=await api("/api/library/render-chart",{material_id:card.id,...spec()});
        if (token!==renderVersion || !dialog.open) return;
        const match=matchChartLayers(svg,edits);
        editor.setScene(svg,match.edits);
        edits=editor.getEdits();
        message.textContent="按当前 CSV 绘制 · 柱长由组内名次决定";
        if (match.unmatched.length) message.textContent+="。未沿用的图层修改："+match.unmatched.join("、");
        submit.disabled=download.disabled=false;
      } catch (error) {
        if (token===renderVersion && dialog.open) showError(error,redraw);
      }
    },150);
  }

  $("#chart-title").oninput = () => {
    baseTitle=$("#chart-title").value.trim() || "实验对比";
    if (edits.title) delete edits.title.text;
    redraw();
  };
  for (const id of ["#chart-data","#chart-direction","#chart-color"]) $(id).addEventListener("input",redraw);
  $("#csv-file").onchange = async event => {
    const file=event.target.files[0];
    if (!file) return;
    event.target.value="";
    const token=++renderVersion;
    pending("正在读取文件…");
    try {
      if (file.size>240000) throw Error("请使用小于 240 KB 的 CSV。");
      const csv=await file.text();
      if (token!==renderVersion || !dialog.open) return;
      $("#chart-data").value=csv;
      redraw();
    } catch (error) {
      if (token===renderVersion && dialog.open) showError(error,()=>$("#csv-file").click());
    }
  };
  dialog.addEventListener("close",()=>{
    if (dialog.open) return;
    ++session;
    ++renderVersion;
    clearTimeout(timer);
    resetPicker();
    editor.clear();
    retry.onclick=null;
    card=source=initial=accept=null;
    restoreFocus?.();
    restoreFocus=null;
  });
  $("#cancel-chart").onclick=()=>dialog.close();
  download.onclick=async()=>{
    const svg=editor.toSVG();
    if (!svg) return;
    const token=renderVersion;
    const title=edits.title?.text ?? baseTitle;
    const kind=format.value;
    download.disabled=true;
    try {
      assertPublicFigure(svg,title);
      const copy=["md","tex"].includes(kind);
      const result=copy ? await copyText(figureSnippet(title,kind),"figure."+kind) : await exportFigure(svg,title,kind);
      if (token===renderVersion && dialog.open) feedback.textContent=copy ? (result?"已复制插图代码":"请在弹窗内选择代码") : "已生成下载文件";
    } catch(error) {
      if (token===renderVersion && dialog.open) feedback.textContent=error.message;
    } finally {
      if (token===renderVersion && dialog.open) download.disabled=false;
    }
  };
  submit.onclick=async()=>{
    const svg=editor.toSVG();
    if (!svg) return;
    const current=session;
    const block = card.type==="figure_layout"
      ? {...initial,kind:"figure_layout",spec:{title:baseTitle},card,edits:editor.getEdits()}
      : {...initial,kind:"chart",spec:spec(),card,svg,edits:editor.getEdits()};
    if (source && block.kind==="chart") block.experiment=snapshot(source,block.spec.csv!==originalCSV);
    submit.disabled=true;
    try {
      const ok=accept ? await accept(structuredClone(block)) : await requestMaterialInsert({...card,preparedBlock:block});
      if (ok!==false && current===session) dialog.close();
    } catch(error) {
      if (current===session) feedback.textContent=error.message;
    } finally {
      if (current===session && dialog.open && editor.toSVG()) submit.disabled=false;
    }
  };

  return async function open(options) {
    const {initialBlock,experiment,onSave,onInsert}=options;
    const current=++session;
    ++renderVersion;
    card=structuredClone(options.card || initialBlock?.card);
    initial=initialBlock ? structuredClone(initialBlock) : null;
    source=structuredClone(experiment || initial?.experiment || null);
    edits=initial?.edits || {};
    accept=onSave || onInsert;
    const generic=card.type==="figure_layout";
    dialog.classList.toggle("generic-figure",generic);
    controls.hidden=generic;
    controls.disabled=true;
    $(".label").textContent=generic ? card.paper_name+" · 第 "+card.page+" 页" : "数据图表";
    $("#chart-heading").textContent=generic?"编辑图版式":"编辑花瓣图";
    $("#csv-file").value="";
    submit.textContent=onSave?"保存图表修改":onInsert?"插入当前位置":"插入草稿";
    format.value="svg";
    format.onchange();
    resetPicker();
    pending("正在载入图表…");
    if (!dialog.open) {
      restoreFocus=rememberMaterialFocus();
      dialog.showModal();
    }
    dialog.scrollTop=0;
    try {
      if (generic) {
        const xml=await loadFigureSVG(card);
        if (current!==session || !dialog.open) return;
        baseTitle=initial?.spec?.title || card.title;
        editor.setScene(xml,edits);
        const descriptions={raster:"位图可移动、框选删除和裁剪，无法单独改字或改数据。",hybrid:"可移动位图，编辑提取的文本与矢量对象。",vector:"可选择提取的图形和文字。"};
        message.textContent=(descriptions[card.template.content_kind] || "从对象列表选择要调整的图层。")+"请核对原图来源与署名。";
        submit.disabled=download.disabled=false;
        return;
      }
      const data=initial ? {...initial.spec} : experiment ?
        {title:(experiment.name+" · "+experiment.metric).slice(0,100),color:"#6956bf"} : await api("/api/library/figure-source");
      if (current!==session || !dialog.open) return;
      if (experiment) Object.assign(data,{csv:experiment.csv,direction:experiment.direction || data.direction,use_source_layout:false});
      baseTitle=data.title;
      useSourceLayout=data.use_source_layout===true;
      $("#chart-title").value=edits.title?.text ?? baseTitle;
      $("#chart-data").value=data.csv;
      originalCSV=$("#chart-data").value;
      $("#chart-direction").value=data.direction;
      $("#chart-color").value=data.color;
      controls.disabled=false;
      redraw();
    } catch(error) {
      if (current===session && dialog.open) showError(error,()=>open(options));
    }
  };
}

let showEditor;
export function openFigureEditor(options) {
  showEditor ??= mountDialog();
  return showEditor(options);
}
