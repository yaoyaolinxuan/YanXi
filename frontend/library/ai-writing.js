import {api,element} from "./library.js";
import {copyText} from "./draft-export.js";

// Highlight a replacement interval without treating the model's text as markup.
function compare(left,right,from,to) {
  let a=0,b=0;
  while (a<from.length && from[a]===to[a]) a++;
  while (b<Math.min(from.length,to.length)-a && from.at(-1-b)===to.at(-1-b)) b++;
  for (const [target,value] of [[left,from],[right,to]]) {
    target.replaceChildren(value.slice(0,a),element("mark",value.slice(a,value.length-b)),value.slice(value.length-b));
  }
}
export async function openWritingAssistant({text,kind="polish",isCurrent,onAccept}) {
  const path="/api/library/experiments/writing";
  const d=element("dialog",undefined,"writing-assistant");
  const original=element("p",text), output=element("p","确认后在此显示建议。");
  const status=element("p","正在检查写作模型…","hint");
  status.setAttribute("role","status");
  const actions=element("div",undefined,"draft-tools");
  function add(label,callback,primary=false) {
    const b=element("button",label,primary?"primary":"");
    b.type="button";b.onclick=callback;actions.append(b);return b;
  }
  const grid=element("div",undefined,"rewrite-grid");
  for (const [name,p] of [["选中的原文",original],["改写建议",output]]) {
    const col=element("section");col.append(element("h3",name),p);grid.append(col);
  }
  d.append(element("h2",kind==="setup"?"润色研究条件":kind==="analysis"?"润色结果分析":"AI 润色"),grid,status,actions);
  if (["polish","shorten"].includes(kind)) {
    const select=element("select");select.ariaLabel="改写方式";
    select.add(new Option("学术润色","polish"));select.add(new Option("精简表达","shorten"));
    select.value=kind;select.onchange=()=>{kind=select.value;};actions.append(select);
  }
  add("保留原文",()=>d.close());
  add("复制原文",()=>copyText(text));
  document.body.append(d);
  d.onclose=()=>d.remove();d.showModal();
  const stale="原文、选区或草稿已更改，请重新选择。原稿不会被覆盖。";
  if (!text.trim() || text.length>12000) {status.textContent="请选择 1 至 12000 字符的连续纯文本。";return;}
  try {
    const config=await api(path);
    if (!d.open) return;
    if (config.settings_url) {
      const settings = element("a","打开模型设置");
      settings.href=config.settings_url;
      settings.onclick=()=>d.close();
      actions.append(settings);
    }
    if (!config.available) {
      status.textContent=config.settings_url
        ? "Codex 暂不可用，请在模型设置查看登录状态和写作模型。"
        : "本机尚未配置写作模型，可以直接编辑或复制原文。";
      return;
    }
    const {host,model}=config;
    const notice="本次仅发送左侧选段至 "+host+"，模型 "+model+"。请确认不含敏感信息。";
    status.textContent=notice;
    const send=add("确认发送选段",async()=>{
      if (!isCurrent()) {status.textContent=stale;return;}
      const select=actions.querySelector("select");
      if (select) select.disabled=true;
      send.disabled=true;status.textContent="正在生成建议…";
      try {
        const result=await api(path,{text,kind,host,model});
        if (!d.open) return;
        send.remove();
        compare(original,output,text,result.text);
        add("复制建议",()=>copyText(result.text));
        const adopt=add("采用建议",()=>{
          if (!isCurrent()) {status.textContent=stale;adopt.disabled=true;return;}
          onAccept(result.text);d.close();
        },true);
        adopt.disabled=!isCurrent();status.textContent=adopt.disabled?stale:result.warning;
      } catch(error) {
        send.disabled=false;
        if (select) select.disabled=false;
        status.textContent=error.message+" "+notice;
      }
    },true);
  } catch(error) {status.textContent=error.message;}
}
