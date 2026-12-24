import {element} from "./library.js";
import {localFetch} from "./local-api.js";

const $ = s => document.querySelector(s);
const base = "/api/library/drafts";
const route = id => "#write?" + new URLSearchParams({draft:id});
const oldKey = "yanxi/draft-v1";
const titleOf = doc => doc.title.trim() || "未命名论文";
const labelDate = value => new Date(value).toLocaleString("zh-CN", {
  month:"short", day:"numeric", hour:"2-digit", minute:"2-digit", hour12:false,
});
const fields = d => ({title:d.title,venue:d.venue,blocks:d.blocks,experiment_ids:d.experiment_ids,paper_ids:d.paper_ids});
const message = error => error?.message || "暂时无法读取草稿。";

async function request(path="", method="GET", data) {
  const res = await localFetch(base+path, {method, ...(data ? {headers:{"Content-Type":"application/json"},body:JSON.stringify(data)} : {})});
  const result = await res.json();
  if (!res.ok) throw Object.assign(Error(result?.error?.message || "草稿操作失败。"), {status:res.status});
  return result;
}

function action(name, handler, primary=false) {
  const button = element("button", name, primary ? "primary" : "");
  button.type = "button";
  button.onclick = async () => {
    button.disabled = true;
    try { await handler(); }
    catch (error) {
      if ($("#draft-dialog").open) $("#draft-dialog-error").textContent = message(error);
      else tell(message(error));
    } finally { button.disabled = false; }
  };
  return button;
}

function tell(text) {
  const status = $("#draft-migration");
  status.textContent = text;
  status.hidden = !text;
}

export function showDialog(title) {
  const dialog = $("#draft-dialog");
  $("#draft-dialog-title").textContent = title;
  $("#draft-dialog-error").textContent = "";
  const body = $("#draft-dialog-body");
  body.replaceChildren();
  if (!dialog.open) dialog.showModal();
  return {body, close:() => dialog.close(), action};
}

async function migrate() {
  let raw;
  try { raw = localStorage.getItem(oldKey); }
  catch { tell("浏览器存储不可用，仍可使用本机草稿库。"); return; }
  if (!raw) return;
  try {
    const {title,blocks} = JSON.parse(raw);
    if (!title.trim() && blocks.length === 1 && !blocks[0].text.trim()) return;
    const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(raw));
    const hash = [...new Uint8Array(digest)].map(i => i.toString(16).padStart(2,"0")).join("");
    if (localStorage.getItem(oldKey+"/imported") === hash) return;
    try {
      await request("", "POST", {title,blocks,legacy_key:hash});
      tell("已把原来的浏览器草稿存入草稿库，原始备份保留在此浏览器。");
    } catch (error) { if (error.status !== 410) throw error; }
    localStorage.setItem(oldKey+"/imported",hash);
  } catch (error) { tell("旧草稿保留在浏览器中，迁移未完成。" + message(error)); }
}

function editCard(card, command, reload) {
  const del = command === "删除";
  const {body,close} = showDialog(command + "论文");
  const form = element("form");
  if (del) {
    form.append(element("p", "确定删除《" + titleOf(card) + "》？草稿无法恢复，已关联的实验和素材会保留。"));
  } else {
    const label = element("label","论文标题","field");
    const input = element("input");
    input.value = card.title; input.name = "title"; input.maxLength = 180;
    input.placeholder = "未命名论文"; label.append(input); form.append(label);
  }
  const submit = element("button",del ? "确认删除" : "保存",del ? "draft-danger" : "primary");
  submit.type = "submit";
  form.append(submit);
  form.onsubmit = async e => {
    e.preventDefault(); submit.disabled = true;
    try {
      if (del) await request("/"+card.id+"?revision="+card.revision,"DELETE");
      else await request("/"+card.id,"PATCH",{title:form.elements.namedItem("title").value,revision:card.revision});
      close(); await reload();
    } catch (error) {
      $("#draft-dialog-error").textContent = message(error);
    } finally { submit.disabled = false; }
  };
  body.append(form);
  form.querySelector("input")?.select();
}

function renderHome(cards, reload) {
  const search = $("#draft-search").value.toLowerCase().trim();
  const order = $("#draft-order").value;
  const visible = cards.filter(d => [titleOf(d),d.venue,d.preview].some(v => v?.toLowerCase().includes(search)));
  visible.sort((a,b) => order === "name" ? titleOf(a).localeCompare(titleOf(b),"zh-CN")
    : Date.parse(b[order+"_at"])-Date.parse(a[order+"_at"]));
  $("#draft-count").textContent = visible.length + " 篇";
  const list = $("#draft-list");
  list.replaceChildren();
  for (const doc of visible) {
    const item = element("article",undefined,"draft-card");
    const open = element("a",undefined,"draft-link");
    open.href = route(doc.id);
    open.append(element("span",doc.venue || "未定投稿目标","draft-badge"),element("h3",titleOf(doc)),
      element("p",doc.preview || "从正文、写作提纲或实验结果开始。","draft-snippet"));
    const stats = element("div",undefined,"draft-stats");
    stats.append(element("span",doc.word_count+" 字"),element("span",doc.experiment_ids.length+" 组数据"),
      element("time",labelDate(doc.updated_at)));
    stats.lastChild.dateTime = doc.updated_at;
    open.append(stats);
    const actions = element("div",undefined,"draft-operations");
    const copy = action("复制",async () => {
      const result = await request("/"+doc.id+"/duplicate","POST",{});
      $("#draft-search").value = "";
      await reload();
      tell("已复制为《" + titleOf(result) + "》。");
    });
    actions.append(action("重命名",()=>editCard(doc,"重命名",reload)),copy,action("删除",()=>editCard(doc,"删除",reload)));
    item.append(open,actions);
    list.append(item);
  }
  if (!visible.length) {
    const empty = element("div",undefined,"draft-empty");
    empty.append(element("h3",cards.length ? "没有符合条件的草稿" : "写下你的第一篇论文"),
      element("p",cards.length ? "试试其他标题或投稿目标。" : "新建论文，从素材库插入提纲，或关联一组研究数据。"));
    if (cards.length) empty.append(action("清除搜索",()=>{$("#draft-search").value="";renderHome(cards,reload);}));
    else {
      const link = element("a","浏览写作素材 →");
      link.href = "#library";
      empty.append(link);
    }
    list.append(empty);
  }
}

export function mountDraftLibrary({onOpen,onLeave,onMaterial,onExperiments,onEdit}) {
  const home = $("#draft-home"), editor = $("#draft-editor"), loading = $("#draft-loading");
  let active, navigation=0, migration, cards=[], pending, handoff=0;
  const status = $("#save-state");
  function mode(node) {
    for (const view of [home,editor,loading]) view.hidden = node !== view;
  }
  function renderCards() { renderHome(cards,reload); }
  async function reload() {
    const visit = navigation;
    const rows = await request();
    if (visit === navigation) { cards=rows;renderCards(); }
  }
  async function create() {
    const created = await request("","POST",{});
    $("#draft-search").value="";
    return created.id;
  }
  $("#draft-new").onclick = async ev => {
    const btn = ev.currentTarget;
    btn.disabled = true;
    try {
      const visit=navigation;
      const id=await create();
      if (visit===navigation) location.hash=route(id);
    } catch (error) { tell(message(error)); }
    finally {btn.disabled=false;}
  };
  $("#draft-search").oninput=renderCards;
  $("#draft-order").onchange=renderCards;

  function dirty(s) { return s && s.serial !== s.saved; }
  function backupKey(doc) { return "yanxi/pending-draft/"+doc.id; }
  // A recovery copy lasts only in the editing tab. Never auto-overwrite a newer server revision.
  function backup(s) {
    try {
      if (dirty(s)) sessionStorage.setItem(backupKey(s.doc),JSON.stringify({...fields(s.doc),revision:s.doc.revision}));
      else sessionStorage.removeItem(backupKey(s.doc));
    } catch { /* beforeunload still warns while writes are pending */ }
  }
  function failed(s,error) {
    if (s !== active) return;
    s.error=error;
    status.replaceChildren(element("span",message(error)));
    if (![409,404].includes(error.status)) status.append(action("重试保存",async()=>{s.error=null;await flush(s);}));
    status.append(action("另存副本", async () => {
      const saved = await request("","POST",fields(s.doc));
      if (active !== s) return;
      // Edits made during the copy stay in the editor and are saved to the new ID.
      try { sessionStorage.removeItem(backupKey(s.doc)); } catch {}
      s.doc.id=saved.id; s.doc.revision=saved.revision;
      history.replaceState(null,"",route(saved.id));
      s.error=null; save();
    }));
    status.append(action("重新载入",()=>{
      if (!confirm("放弃本标签页未保存的改动，并取回数据库中的版本？")) return;
      s.saved=s.serial;backup(s);s.error=null;
      if (error.status===404) location.hash="#write";
      else navigate();
    }));
  }
  function flush(s) {
    if (!s || !dirty(s)) return Promise.resolve(true);
    if (s.writing) return s.writing;
    clearTimeout(s.timer);
    s.writing = (async () => {
      try {
        while (dirty(s)) {
          const serial=s.serial;
          if (active===s) status.textContent="保存中…";
          const result=await request("/"+s.doc.id,"PATCH",{revision:s.doc.revision,...fields(s.doc)});
          s.doc.revision=result.revision;
          s.saved=serial; s.error=null;
          backup(s);
        }
        if (active===s) status.textContent="已保存";
        window.dispatchEvent(new Event("draft-saved"));
        return true;
      } catch(error) { failed(s,error);return false; }
      finally { s.writing=null; }
    })();
    return s.writing;
  }
  function save() {
    const s=active;
    if (!s) return;
    s.serial++;
    clearTimeout(s.timer);
    onEdit(); backup(s);
    if (s.error) return;
    status.textContent="正在编辑…";
    s.timer=setTimeout(()=>flush(s),380);
  }
  function recover(s) {
    let raw;
    try {raw=sessionStorage.getItem(backupKey(s.doc));} catch {}
    if (!raw) return;
    try {
      const copy=JSON.parse(raw);
      if (JSON.stringify(fields(copy))===JSON.stringify(fields(s.doc))) {backup(s);return;}
      const conflict=copy.revision!==s.doc.revision;
      Object.assign(s.doc,fields(copy),{revision:copy.revision});s.serial++;
      if (conflict) failed(s,Object.assign(Error("发现未同步的本地修改，数据库版本已变化。请另存或重新载入。"),{status:409}));
      else {status.textContent="已恢复未保存的修改";s.timer=setTimeout(()=>flush(s),450);}
    } catch {status.textContent="本地恢复副本不可读，已载入数据库版本。";}
  }

  function showError(error) {
    mode(loading);
    const back=element("a","返回草稿库");
    back.href="#write";
    loading.replaceChildren(element("p",message(error)),action("重试",navigate),back);
  }
  async function navigate() {
    const visit=++navigation;
    const current=()=>visit===navigation;
    const [page,query]=location.hash.slice(1).split("?");
    const params=new URLSearchParams(query);
    const id=params.get("draft");
    if ($("#draft-dialog").open) $("#draft-dialog").close();
    if (active) {
      const s=active;
      if (s.error || !await flush(s)) {
        if (current()) {
          const back=route(s.doc.id);
          if (location.hash!==back) location.replace(back);
        }
        return;
      }
      if (!current()) return;
      onLeave(); active=null;
    }
    onExperiments(page==="experiments" ? params : null);
    if (pending && (page!=="write" || pending.id!==id)) { pending.done(false);pending=null; }
    if (page!=="write") return;
    try {
      loading.textContent="正在读取草稿…";
      mode(loading);
      await (migration ||= migrate());
      if (!current()) return;
      if (!id) {
        await reload();
        if (!current()) return;
        mode(home);window.scrollTo(0,0);
        return;
      }
      const doc=await request("/"+encodeURIComponent(id));
      if (!current()) return;
      const s=active={doc,serial:0,saved:0};
      mode(editor);status.textContent="已保存";
      recover(s);
      document.title=titleOf(doc)+" · 研析";
      onOpen(doc,params.get("panel"));
      window.scrollTo(0,0);
      if (pending?.id===doc.id) {
        const {card,done}=pending;pending=null;
        try {done(await onMaterial(card)!==false);}
        catch (error) { done(false);throw error; }
      }
      if (!doc.title && !doc.blocks[0].text && doc.blocks.length===1) $("#draft-title").focus({preventScroll:true});
    } catch(error) {
      if (current()) { pending?.done(false);pending=null;showError(error); }
    }
  }

  // The reader and the library dispatch the same event. Choose a destination before editing it.
  window.addEventListener("apply-writing-material",async event=>{
    event.preventDefault();
    const {onApplied,...raw}=event.detail, card=structuredClone(raw);
    const turn=++handoff, origin=location.hash;
    let finished=false;
    function done(value) { if (!finished) {finished=true;onApplied?.(value);} }
    const canApply=()=>!finished && location.hash===origin && turn===handoff;
    try {
      if (active && !editor.hidden && origin.startsWith("#write?")) {
        done(await onMaterial(card)!==false);return;
      }
      await (migration ||= migrate());
      const available=await request();
      if (!canApply()) return done(false);
      const {body,action,close}=showDialog("选择要使用素材的论文");
      const dialog=$("#draft-dialog");
      function cancel() {done(false);}
      dialog.addEventListener("close",cancel,{once:true});
      function use(id) {
        if (!canApply() || !dialog.open) return done(false);
        dialog.removeEventListener("close",cancel);
        pending={id,card,done};
        close();
        location.hash=route(id);
      }
      body.append(element("p",card.title,"hint"),action("＋ 新建论文并使用",async()=>use(await create()),true));
      for (const doc of available) {
        const row=action(titleOf(doc),()=>use(doc.id));
        row.append(element("small",[doc.venue,labelDate(doc.updated_at)].filter(Boolean).join(" · ")));
        row.className="draft-target-row";body.append(row);
      }
    } catch(error) {
      if (canApply()) showDialog("无法使用素材").body.append(element("p",message(error)));
      done(false);
    }
  });
  window.addEventListener("hashchange",navigate);
  document.addEventListener("visibilitychange",()=>{if (document.hidden && !active?.error) void flush(active);});
  window.addEventListener("beforeunload",e=>{
    if (dirty(active)) {
      if (!active.error) void flush(active);
      e.preventDefault();e.returnValue="";
    }
  });
  async function backupBeforeConversion(doc) {
    if (active?.doc!==doc || !await flush(active) || active?.doc!==doc) throw Error("请先解决保存冲突。");
    const title=(titleOf(doc).slice(0,166)+" · 转换前备份");
    return request("", "POST", {...fields(doc),title});
  }
  return {save, start:navigate, flush:()=>flush(active), backupBeforeConversion};
}
