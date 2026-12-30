// Search only selected providers. A slow or unavailable provider must not hide other results.
import {button, el, request} from "./reader.js";
import {safeLink} from "./library.js";

export const sourceNames = {arxiv:"arXiv", pubmed:"PubMed", crossref:"Crossref", ieee:"IEEE Xplore", wos:"Web of Science"};
const post = (route, data = {}) => request("/api/library/references/" + route, data);
const $ = id => document.getElementById("multi-" + id);

function identity(row) {
  const doi = row.doi?.trim().toLowerCase().replace(/^https?:\/\/(dx\.)?doi\.org\//, "");
  const preprint = row.arxiv_id || doi?.match(/^10\.48550\/arxiv\.(.+)$/)?.[1];
  if (preprint) return "arxiv:" + preprint.toLowerCase().replace(/v\d+$/, "");
  return doi ? "doi:" + doi : row.id;
}

function queryFor(provider, query) {
  if (provider !== "arxiv" && provider !== "pubmed") return query;
  const doi = query.replace(/^(?:https?:\/\/(?:dx\.)?doi\.org\/|doi:\s*)/i, "");
  if (!/^10\.\d{4,9}\/\S+$/.test(doi)) return query;
  if (provider === "arxiv" && /^10\.48550\/arxiv\./i.test(doi)) return doi.replace(/^10\.48550\/arxiv\./i, "");
  return doi;
}

export function mountMultiSearch(card, changed) {
  const dialog = $("dialog"), form = $("search"), query = $("query"), notice = $("notice");
  const list = $("results"), reports = $("reports"), facets = $("facets"), more = $("more");
  const sources = [...form.querySelectorAll("input[name=provider]")];
  let current;
  $("close").onclick = () => dialog.close();
  for (const button of document.querySelectorAll("[data-multi-search]")) {
    button.onclick = () => {
      if (!current) {
        const value = button.closest("#overview")?.querySelector("input[type=search]")?.value ||
          button.closest("#papers")?.querySelector("#paper-query")?.value;
        if (value) query.value = value;
      }
      dialog.showModal();
      query.focus();
      query.select();
      post("sources").then(({available}) => {
        for (const control of sources) {
          control.disabled = !available[control.value];
          if (control.disabled) control.checked = false;
          control.nextElementSibling.textContent = control.disabled ? "需密钥" : "";
        }
      }).catch(error => { notice.textContent = error.message; });
    };
  }

  function render(run) {
    if (current !== run) return;
    const {groups, states, filter} = run;
    const pending = states.filter(s => s.busy).length;
    const failed = states.filter(s => s.error).length;
    const hints = [];
    const all = [...groups.values()];
    const visible = all.filter(g => !filter || g.rows.has(filter));
    const count = states.reduce((n,s) => n + s.loaded, 0);
    if (pending) hints.push(pending + " 个来源检索中…");
    if (failed) hints.push(failed + " 个来源未成功");
    if (count > all.length) hints.push("合并 " + (count-all.length) + " 条重复记录");
    if (!pending && !all.length && failed < states.length) hints.push("未找到匹配论文，试试英文关键词或 DOI");
    notice.textContent = ["「"+run.query+"」", "已加载 "+all.length+" 篇", ...hints].join(" · ");
    notice.dataset.error = String(failed === states.length);
    more.replaceChildren();
    reports.replaceChildren();
    facets.replaceChildren();
    function facet(name, value) {
      const control = button(name);
      control.setAttribute("aria-pressed", String(filter === value));
      control.onclick = () => { run.filter = value; render(run); };
      facets.append(control);
    }
    facet("全部 " + all.length, "");
    const messages = new Map();
    for (const s of states) {
      const name = sourceNames[s.provider];
      const detail = s.busy ? "…" : s.error && !s.loaded ? "未完成" : s.loaded + " / " + s.total;
      facet(name + " " + detail, s.provider);
      if (filter && filter !== s.provider) continue;
      if (s.error || s.notice) {
        if (!s.error && messages.has(s.notice)) {
          const prior = messages.get(s.notice);
          prior.textContent = name + "、" + prior.textContent;
        } else {
          const message = s.error || s.notice;
          const row = el("p", "multi-report", message.startsWith(name) ? message : name + " · " + message);
          if (s.error) {
            row.dataset.error = "true";
            const retry = button("重试");
            retry.onclick = () => load(run, s);
            row.append(retry);
          } else messages.set(s.notice, row);
          reports.append(row);
        }
      }
      if (!s.error && s.next && !s.busy) {
        const next = button("加载更多 " + name);
        next.dataset.provider = s.provider;
        next.onclick = () => load(run, s);
        more.append(next);
      }
    }
    // Interleave provider ranks. Scores from different services have no shared scale.
    // Preserve arXiv's full-text actions when another provider answers first.
    // A specific facet still shows exactly the requested provider's version.
    const providerFor = group => filter || (group.rows.has("arxiv") ? "arxiv"
      : states.find(s => group.rows.has(s.provider)).provider);
    const year = group => group.rows.get(providerFor(group)).year || 0;
    visible.sort((a,b) => (run.sort === "newest" ? year(b) - year(a) : 0) || a.rank - b.rank);
    const nodes = visible.map(group => {
      const provider = providerFor(group);
      const row = group.rows.get(provider);
      if (!group.cards.has(provider)) {
        const onChange = (...args) => {
          group.membership = {personal_id:row.personal_id, in_trash:row.in_trash, has_fulltext:row.has_fulltext, status:row.status};
          for (const [key, sibling] of group.rows) {
            if (key === provider) continue;
            if (sibling.ambiguous || sibling.personal_id && sibling.personal_id !== row.personal_id) continue;
            Object.assign(sibling, group.membership);
            group.cards.delete(key);
          }
          changed(...args);
          if (!group.cards.get(provider)?.isConnected) render(run);
        };
        const node = card(row, onChange, provider);
        node.dataset.provider = provider;
        node.prepend(el("div", "multi-also"));
        group.cards.set(provider, node);
      }
      const node = group.cards.get(provider);
      const also = node.querySelector(".multi-also");
      also.replaceChildren();
      for (const [key, sibling] of group.rows) {
        if (key === provider) continue;
        const link = safeLink(sourceNames[key]+" ↗", sibling.source_url);
        if (link) also.append(link);
      }
      if (also.childElementCount) also.prepend("其他来源　");
      return node;
    });
    list.replaceChildren(...nodes);
  }

  async function load(run, s) {
    if (s.busy || run !== current) return;
    s.busy = true;
    s.error = "";
    render(run);
    try {
      const {provider} = s;
      const data = await post("search", {provider, q:queryFor(provider, run.query), page:s.page+1, sort:run.sort});
      if (current !== run) return;
      for (const row of data.items) {
        const key = identity(row);
        const rank = s.loaded++ * run.states.length + run.states.indexOf(s);
        let group = run.groups.get(key);
        if (!group) {
          group = {rows:new Map(), cards:new Map(), rank};
          run.groups.set(key, group);
        }
        if (!group.rows.has(provider)) {
          // An earlier card may already have been saved while this query ran.
          const existing = group.membership || [...group.rows.values()].find(item => item.personal_id && !item.ambiguous);
          if (existing && !row.ambiguous && ((!row.personal_id && !row.in_trash) ||
              (group.membership && existing.personal_id === row.personal_id))) {
            Object.assign(row, {personal_id:existing.personal_id, in_trash:existing.in_trash,
              has_fulltext:existing.has_fulltext, status:existing.status});
          }
          group.rows.set(provider, row);
        }
        group.rank = Math.min(rank, group.rank);
      }
      Object.assign(s, {page:s.page+1, total:data.total, next:data.has_more, notice:data.notice});
    } catch (error) {
      s.error = error.message;
    } finally {
      s.busy = false;
      render(run);
    }
  }

  form.onsubmit = event => {
    event.preventDefault();
    const q = query.value.trim();
    const selected = sources.filter(s => !s.disabled && s.checked);
    if (!q || !selected.length) {
      notice.dataset.error = "true";
      notice.textContent = q ? "请至少选择一个可用的数据库。" : "请填写检索词。";
      return;
    }
    current = {query:q, sort:$("sort").value, groups:new Map(), filter:"",
      states:selected.map(s => ({provider:s.value, page:0, loaded:0, total:0}))};
    dialog.scrollTop = 0;
    for (const state of current.states) load(current, state);
  };
}
