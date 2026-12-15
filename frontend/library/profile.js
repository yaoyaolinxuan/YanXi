const root = document.getElementById("profile");
const current = window.YanXiProfile;
const $ = selector => root.querySelector(selector);
const lines = input => input.value.split(/\r?\n/).map(s => s.trim()).filter(Boolean);

function buildSettings() {
  const name = document.createElement("span");
  name.className = "profile-label";
  name.textContent = current.name;
  document.querySelector(".brand").after(name);
  document.getElementById("draft-venues").replaceChildren(...[...new Set([
    ...current.venues, ...current.deadlines.map(d => d.name)
  ])].map(value => new Option(value, value)));

  root.innerHTML = [
    '<h1>研究设置</h1>',
    '<p class="profile-intro">按研究方向整理文献。下列各项均可留空，设置仅保存在本机。</p>',
    '<form id="profile-form">',
    '<section><h2>研究方向</h2><div>',
    '<label>工作区名称<input name="name" maxlength="60" placeholder="通用研究"></label>',
    '<label>关注关键词<textarea name="keywords" rows="4" placeholder="每行一个词或短语，中英文均可"></textarea></label>',
    '<p>最多 12 个。用于研究卡和前沿选文。更新前沿时会向文献来源发送检索词。</p>',
    '</div></section>',
    '<section><h2>阅读与摘选</h2><div>',
    '<label>组件标签<textarea name="component_tags" rows="3" placeholder="每行一个标签，例如案例分析"></textarea></label>',
    '<label>术语表<textarea name="glossary" rows="4" placeholder="每行一条，例如 field notes = 田野笔记"></textarea></label>',
    '<p>用等号分隔原词和译法。修改后用于后续精读，不会改写已保存的译文。</p>',
    '</div></section>',
    '<section><h2>投稿与日程</h2><div>',
    '<label>期刊、会议或其他投稿目标<textarea name="venues" rows="3" placeholder="每行一个，写作时可以直接选用"></textarea></label>',
    '<div id="profile-dates"></div><button type="button" id="profile-add">＋ 添加截止日</button>',
    '<p>只填写日期时，截止时间为北京时间当天 23:59:59。可在配置文件里指定时区和更多阶段。</p>',
    '</div></section>',
    '<footer><button class="primary" type="submit">保存设置</button>',
    '<button type="button" id="profile-reset">还原未保存的修改</button>',
    '<span role="status" id="profile-status"></span></footer>',
    '</form>'
  ].join("");
  const form = $("#profile-form");
  const fields = form.elements;
  const status = $("#profile-status");
  const dates = $("#profile-dates");
  const originals = new WeakMap();

  function addDate(entry = {}) {
    const box = document.createElement("fieldset");
    box.innerHTML = '<legend>截止日</legend><label>日程名称<input required maxlength="100"></label>' +
      '<label>投稿截止时间<input placeholder="YYYY-MM-DD"></label>' +
      '<label>来源网址（可选）<input type="url" placeholder="https://"></label>' +
      '<button type="button">移除日程</button>';
    const [title, date, url] = box.querySelectorAll("input");
    title.value = entry.name || "";
    date.value = entry.deadline || "";
    date.disabled = !!entry.timeline;
    date.required = !date.disabled && !(entry.abstract_deadline || entry.rebuttal_deadline || entry.decision_deadline);
    url.value = entry.url || "";
    box.querySelector("button").onclick = () => box.remove();
    originals.set(box,entry);
    dates.append(box);
    return title;
  }
  function populate() {
    fields.namedItem("name").value = current.name;
    for (const key of ["keywords", "component_tags", "venues"]) fields[key].value = current[key].join("\n");
    fields.glossary.value = Object.entries(current.glossary).map(([a,b]) => a+" = "+b).join("\n");
    dates.replaceChildren();
    current.deadlines.forEach(addDate);
    status.textContent = "";
  }
  $("#profile-add").onclick = () => addDate().focus();
  $("#profile-reset").onclick = populate;
  populate();

  form.onsubmit = async event => {
    event.preventDefault();
    const save = form.querySelector("[type=submit]");
    status.textContent = "正在保存…";
    save.disabled = true;
    try {
      const glossary = Object.create(null);
      for (const row of lines(fields.glossary)) {
        const pos = row.indexOf("=");
        const term = row.slice(0,pos).trim();
        const translation = row.slice(pos+1).trim();
        if (pos<1 || !term || !translation) throw Error("请按「原词 = 译法」填写术语。");
        if (Object.hasOwn(glossary,term)) throw Error("术语重复，请检查「"+term+"」。");
        glossary[term] = translation;
      }
      const deadlines = [...dates.children].map(box => {
        const [name,deadline,url] = [...box.querySelectorAll("input")].map(input => input.value.trim());
        const entry = {...originals.get(box), name, deadline, url};
        if (!deadline || entry.timeline) delete entry.deadline;
        if (!url) delete entry.url;
        return entry;
      });
      const profile = {name:fields.namedItem("name").value.trim() || "通用研究",
        keywords:lines(fields.keywords),venues:lines(fields.venues),component_tags:lines(fields.component_tags),glossary,deadlines};
      if (profile.keywords.length>12) throw Error("最多可填 12 个关键词。");
      const response = await fetch("/api/profile",{method:"PUT",headers:{"Content-Type":"application/json"},
        body: JSON.stringify({profile,previous:current})});
      if (!response.ok) {
        const detail = (await response.json()).detail;
        throw Error(typeof detail==="string" ? detail : detail?.[0]?.msg || "请检查输入后重试。");
      }
      sessionStorage.setItem("yanxi-profile-saved","yes");
      location.reload();
    } catch (error) {
      status.textContent = error.message;
      save.disabled = false;
    }
  };
  if (sessionStorage.getItem("yanxi-profile-saved")) {
    sessionStorage.removeItem("yanxi-profile-saved");
    status.textContent = "已保存到本机";
    $(".profile-intro").textContent = "设置已保存。前往科研前沿更新选文，或回到阅读工作台导入论文。";
  }
}
if (current) buildSettings();
else root.textContent = "请通过 python -m backend.workbench 打开研究设置。";
