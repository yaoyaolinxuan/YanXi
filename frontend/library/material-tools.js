import {element,rememberMaterialFocus,requestMaterialInsert,safeLink} from "./library.js";
import {copyText,serializeBlocks,sourceClipText} from "./draft-export.js";
import {openFigureEditor} from "./figure-editor.js";

function button(label, action, cls) {
  const b = element("button",label,cls);
  b.type="button";
  b.onclick=action;
  return b;
}

function statusLine() {
  const node=element("span","","material-feedback");
  node.setAttribute("role","status");
  return node;
}

async function copy(output,status,name) {
  try {
    const ok=await copyText(output(),name);
    status.textContent=ok ? "已复制" : "可在弹窗内手动复制";
  } catch(error) { status.textContent=error.message; }
}

function insertion(label, makeCard, status, dialog) {
  const b=button(label,async()=>{
    b.disabled=true;
    try {
      if (await requestMaterialInsert(makeCard())) dialog?.close();
    } catch(error) { status.textContent=error.message; }
    finally { b.disabled=false; }
  });
  return b;
}

function formats(label) {
  const select=element("select");
  select.setAttribute("aria-label",label);
  select.add(new Option("Markdown","md"));
  select.add(new Option("LaTeX","tex"));
  return select;
}

const placeholder="［我的研究主题］";
function openOutline(original) {
  const restore=rememberMaterialFocus();
  const card=structuredClone(original);
  const dialog=element("dialog",undefined,"material-outline-dialog");
  const heading=element("h2",card.type==="outline"?"引言结构":"全文提纲");
  heading.id="material-outline-title";
  dialog.setAttribute("aria-labelledby",heading.id);
  const top=element("div",undefined,"actions");
  top.append(heading,button("关闭",()=>dialog.close()));
  const topic=element("input");
  topic.maxLength=300;
  topic.placeholder="填写后将替换提示或标题中的"+placeholder;
  topic.value=card.template.topic || "";
  const topicLabel=element("label","我的研究主题","field");
  topicLabel.append(topic);
  const format=formats("提纲格式");
  const status=statusLine();
  const rows=element("ol",undefined,"material-sections");
  const adapt=value=>topic.value.trim() ? value.replaceAll(placeholder,()=>topic.value.trim()) : value;
  const steps=card.template.steps.map((step,index)=>{
    const ref=card.sources?.[index] || card;
    return {...step,level:Math.min(3,Math.max(1,step.level||1)),
      original_title:step.source_heading || step.original_title || ref.title || step.heading,
      source_url:step.source_url || ref.source_url,reader_url:step.reader_url || ref.reader_url,
      page:step.page || ref.page};
  });
  function current(step) {
    return {...step,heading:adapt(step.heading),prompt:adapt(step.prompt)};
  }
  function copySteps(step) {
    const source=step ? [step] : steps;
    copy(()=>{
      const blocks=source.map(s=>({kind:"heading",level:s.level,title:current(s).heading}));
      return serializeBlocks(blocks,format.value,{title:step ? "" : topic.value.trim()});
    },status,"提纲."+format.value);
  }
  const refresh=[];
  for (const [i,step] of steps.entries()) {
    const row=element("li");
    row.dataset.level=step.level;
    const editor=element("div",undefined,"material-section-editor");
    const title=element("input");
    title.maxLength=500;
    title.dataset.field="heading";
    title.setAttribute("aria-label","第 "+(i+1)+" 个标题");
    title.value=adapt(step.heading);
    title.oninput=()=>{step.heading=title.value;};
    const buttonOne=button("复制本节",()=>copySteps(step));
    editor.append(element("small",step.level+" 级"),title,buttonOne);
    const prompt=element("details");
    const content=element("p",adapt(step.prompt),"hint");
    const source=step.original_title+" · 原文第 "+step.page+" 页";
    const link=safeLink(source+" ↗",step.source_url);
    prompt.append(element("summary","写作提示与出处"),content,link || element("span",source));
    refresh.push(()=>{ content.textContent=adapt(step.prompt); title.value=adapt(step.heading); });
    row.append(editor,prompt);
    rows.append(row);
  }
  topic.oninput=()=>refresh.forEach(fn=>fn());
  const footer=element("div",undefined,"dialog-footer");
  footer.append(status,format,button("复制完整提纲",()=>copySteps(),"primary"),insertion("插入草稿",()=>{
    return {...card,template:{...card.template,topic:topic.value.trim(),steps:steps.map(current)}};
  },status,dialog));
  dialog.append(element("span",card.paper_name+" · "+card.title,"label"),top,topicLabel,
    element("p","仅修改当前副本。复制时保留章节层级，写作提示和出处不进入正文。","hint"),rows,footer);
  document.body.append(dialog);
  dialog.addEventListener("close",()=>{
    dialog.remove();
    restore();
  },{once:true});
  dialog.showModal();
  topic.focus({preventScroll:true});
}

export function addMaterialActions(info,card,usable) {
  const actions=element("div",undefined,"material-actions");
  const status=statusLine();
  if (usable) {
    if (["chart_style","figure_layout"].includes(card.type)) {
      actions.append(button("编辑并导出",()=>openFigureEditor({card}),"primary"));
    } else if (card.type==="source_clip") {
      const format=formats("摘录格式");
      format.add(new Option("纯文本","txt"),0);
      format.value="txt";
      actions.append(button("复制摘录",()=>copy(()=>sourceClipText(card,format.value),status,"摘录."+format.value),"primary"),format);
      info.append(element("p","复制附带论文和页码，个人备注不随摘录复制。请核对原文并标明引用。","hint"));
    } else {
      actions.append(button("复制提纲",()=>openOutline(card),"primary"));
    }
    actions.append(insertion("插入草稿",()=>card,status));
  }
  if (card.paper_id) {
    import("./bibliography.js").then(({bibliographyButton})=>{
      actions.insertBefore(bibliographyButton(card.paper_id),status);
    }).catch(()=>{status.textContent="题录工具加载失败，请刷新后重试。";});
  }
  actions.append(status);
  info.append(actions);
}
