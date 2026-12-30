import {api,element as el} from "./library.js";

// This is a fixed index, never a loader for skill files or filesystem paths.
const routes=new Map([
  ["results",["实验台","#experiments"]],
  ["writing",["写作台","#write"]],
  ["original",["阅读工作台","#source?mode=original"]],
  ["papers",["论文库","#papers"]],
  ["reading",["阅读工作台","#source"]],
  ["graph",["论文知识图谱","#papers?scope=all&expand=1"]],
]);
const button=document.querySelector("#project-skills-open");

function choices(label,id,items){
  const select=el("select");
  select.id=id;
  select.setAttribute("aria-label",label);
  select.add(new Option(label,""));
  for(const item of new Set(items))select.add(new Option(item,item));
  return select;
}

function render(container,entries){
  const use=choices("全部用途","skill-use",entries.map(s=>s.use));
  const kind=choices("全部类别","skill-kind",entries.map(s=>s.kind));
  const count=el("span");
  count.setAttribute("role","status");
  const filters=el("div",undefined,"skill-filters");
  filters.append(use,kind,count);
  const list=el("div");
  list.id="skill-list";
  list.setAttribute("role","group");
  list.setAttribute("aria-label","项目能力列表");
  const detail=el("article");
  detail.id="skill-detail";
  detail.setAttribute("aria-live","polite");
  const layout=el("div",undefined,"skill-layout");
  layout.append(list,detail);
  container.replaceChildren(filters,layout);
  let active;
  function select(entry){
    active=entry;
    for(const b of list.querySelectorAll("[data-skill]"))b.setAttribute("aria-pressed",String(b.dataset.skill===entry?.id));
    detail.replaceChildren();
    detail.dataset.entry=entry?.id||"";
    if(!entry)return;
    list.querySelector("[aria-pressed=true]")?.scrollIntoView({block:"nearest"});
    const label=el("p",entry.kind+" · "+entry.use,"skill-category");
    const info=el("dl");
    for(const [key,title] of [["input","需要准备"],["output","可以得到"],["entry","操作步骤"],["limits","使用限制"]]){
      info.append(el("dt",title),el("dd",entry[key]));
    }
    const sources=el("details",undefined,"skill-sources");
    sources.append(el("summary","查看项目内来源"));
    for(const location of entry.sources)sources.append(el("code",location));
    detail.append(label,el("h3",entry.name),info,sources);
    const route=routes.get(entry.target);
    if(route){
      const link=el("a","前往"+route[0]+" →");
      link.href=route[1];
      link.onclick=()=>container.closest("dialog").close();
      detail.append(link);
    }
    detail.scrollTop=0;
  }
  function filter(){
    const shown=entries.filter(item=>(!use.value || item.use===use.value)&&(!kind.value || item.kind===kind.value));
    list.replaceChildren();
    count.textContent=shown.length+" 项";
    for(const item of shown){
      const choice=el("button");
      choice.type="button";
      choice.dataset.skill=item.id;
      choice.setAttribute("aria-controls",detail.id);
      choice.append(el("span",item.name),el("small",item.kind+" · "+item.use));
      choice.onclick=()=>select(item);
      list.append(choice);
    }
    if(!shown.length){
      const reset=el("button","清除筛选");
      reset.onclick=()=>{use.value=kind.value="";filter();use.focus();};
      list.append(el("p","没有匹配的项目。"),reset);
    }
    select(shown.includes(active)?active:shown[0]);
  }
  use.onchange=kind.onchange=filter;
  filter();
}

button?.addEventListener("click",async ()=>{
  const dialog=el("dialog");
  dialog.id="project-skills";
  dialog.setAttribute("aria-labelledby","skill-heading");
  const head=el("div",undefined,"skill-head"),title=el("h2","项目 Skill 库");
  title.id="skill-heading";
  const close=el("button","关闭","skill-close");
  close.onclick=()=>dialog.close();
  head.append(title,close);
  const body=el("div","正在读取项目清单…");
  dialog.append(head,el("p","这里列出研析已接入的工作台功能。查看目录和跳转只会打开页面，具体操作由你在相应页面发起。","skill-note"),body);
  const leave=()=>dialog.close();
  window.addEventListener("hashchange",leave);
  dialog.onclose=()=>{window.removeEventListener("hashchange",leave);dialog.remove();};
  document.body.append(dialog);
  dialog.showModal();
  try{
    const entries=await api("/project-skills.json");
    if(!dialog.open)return;
    if(!Array.isArray(entries)||!entries.length)throw Error();
    render(body,entries);
  }catch{
    body.textContent="项目清单暂时无法读取，请关闭后重新打开。";
  }
});
