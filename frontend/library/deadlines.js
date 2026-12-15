import {api, element, safeLink} from "./library.js";

const preferencesKey = "yanxi/deadlines-v2";
const names = {
  abstract_deadline: "摘要截止",
  deadline: "全文截止",
  rebuttal_deadline: "答辩截止",
  decision_deadline: "录用通知",
};

function wallTime(value) {
  return value.slice(0, 19).replace("T", " ");
}

function milliseconds(milestone) {
  return milestone.beijing ? Date.parse(milestone.beijing) : null;
}

function remaining(until, now) {
  const seconds = Math.max(0, Math.ceil((until - now) / 1000));
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor(seconds / 3600) % 24;
  const minutes = Math.floor(seconds / 60) % 60;
  const clock = [hours, minutes, seconds % 60].map(value => String(value).padStart(2, "0")).join(":");
  return days ? `${days} 天 ${clock}` : clock;
}

function headline(edition, now) {
  const milestones = edition.rounds.flatMap(round => round.milestones);
  const submissions = milestones.filter(item => ["abstract_deadline", "deadline"].includes(item.kind));
  const upcoming = milestones.filter(item => milliseconds(item) > now)
    .sort((left, right) => milliseconds(left) - milliseconds(right));
  const futureSubmission = upcoming.find(item => submissions.includes(item));
  const fullPapers = submissions.filter(item => item.kind === "deadline");
  const lastSubmission = milestones.filter(item => item.beijing)
    .sort((left, right) => milliseconds(right) - milliseconds(left))[0];
  return futureSubmission || upcoming[0] || fullPapers.find(item => !item.beijing) || milestones.find(item => !item.beijing) || lastSubmission;
}

function makeCard(conference, edition, now, clocks, open) {
  const card = element("article", undefined, "deadline-card");
  const editionTitle = [conference.name, edition.year].filter(Boolean).join(" ");
  const title = element("h3");
  title.append(safeLink(editionTitle, edition.url) || editionTitle);
  const chosen = headline(edition, now);
  const value = element("p", "待公布", "deadline-count");
  const timestamp = milliseconds(chosen || {});
  let state = "tbd";
  if (timestamp !== null) {
    if (timestamp > now) {
      state = "upcoming";
      value.textContent = remaining(timestamp, now);
      clocks.push({node: value, timestamp});
    } else {
      state = "past";
      value.textContent = "已截止";
    }
  }
  card.dataset.state = state;
  const label = chosen ? names[chosen.kind] : "投稿截止";
  const moment = element("p", undefined, "deadline-moment");
  if (chosen?.beijing) {
    const time = element("time", wallTime(chosen.beijing));
    time.dateTime = chosen.beijing;
    moment.append(`${label} · `, time);
  } else {
    moment.textContent = label;
  }

  const details = element("details", undefined, "deadline-details");
  details.dataset.edition = `${conference.id}/${edition.id}`;
  details.open = open.has(details.dataset.edition);
  details.append(element("summary", "全部时间"));
  for (const [index, round] of edition.rounds.entries()) {
    const group = element("div", undefined, "deadline-round");
    if (edition.rounds.length > 1 || round.comment) {
      group.append(element("p", round.comment || `第 ${index + 1} 轮`, "deadline-round-title"));
    }
    for (const item of round.milestones) {
      const row = element("p", undefined, "deadline-milestone");
      row.append(element("b", names[item.kind]));
      if (item.beijing) {
        const time = element("time", wallTime(item.beijing));
        time.dateTime = item.beijing;
        const status = milliseconds(item) > now ? "未截止" : "已截止";
        row.append(time, element("span", status, "deadline-status"));
        const zone = /(?:Z|[+-]\d{2}:\d{2})$/.test(item.local) ? "" : " " + edition.timezone;
        row.append(element("small", item.local + zone, "deadline-original"));
      } else {
        row.append(element("span", "待公布", "deadline-status"));
      }
      group.append(row);
    }
    details.append(group);
  }
  const source = safeLink("查看征稿信息 ↗", conference.source_url);
  if (source) {
    source.className = "deadline-record-link";
    details.append(source);
  }
  card.append(title, value, moment, details);
  return card;
}

function readPreferences(defaults, conferenceById) {
  try {
    const saved = JSON.parse(localStorage.getItem(preferencesKey));
    if (Array.isArray(saved?.selected) && Array.isArray(saved.known)) {
      const seen = new Set(saved.known);
      return new Set([...saved.selected.filter(id => conferenceById.has(id)), ...defaults.filter(id => !seen.has(id))]);
    }
  } catch {
    // The picker remains usable if local storage is unavailable.
  }
  return new Set(defaults);
}

async function mountDeadlines(root) {
  root.classList.add("deadline-board");
  const title = element("h2", "投稿倒计时");
  root.append(title, element("p", "正在读取本地日程。", "deadline-note"));
  let data;
  try {
    data = await api("/api/library/deadlines");
  } catch {
    const retry = element("button", "重试", "deadline-reset");
    retry.type = "button";
    retry.onclick = () => {
      root.replaceChildren();
      mountDeadlines(root);
    };
    root.replaceChildren(title, element("p", "暂时无法读取本地日程。", "deadline-note"), retry);
    return;
  }

  const {source, conferences, default_conferences: defaults} = data;
  const conferenceById = new Map(conferences.map(item => [item.id, item]));
  let selection = readPreferences(defaults, conferenceById);
  const heading = element("div", undefined, "deadline-heading");
  const metadata = element("p", undefined, "deadline-note");
  const edit = element("a", "编辑日程");
  edit.href = "#profile";
  metadata.append("北京时间 · " + source.name + " · ", edit);
  heading.append(title, metadata);
  for (const warning of data.warnings || []) heading.append(element("p", warning, "deadline-note"));
  if (!conferences.length) {
    root.replaceChildren(heading, element("p", "添加期刊、会议或其他项目的截止时间，即可在这里查看倒计时。", "deadline-note"));
    return;
  }

  const picker = element("details", undefined, "deadline-picker");
  const pickerSummary = element("summary");
  const controls = element("div", undefined, "deadline-controls");
  const query = element("input");
  query.type = "search";
  query.placeholder = "搜索日程名称或说明";
  query.setAttribute("aria-label", query.placeholder);
  const reset = element("button", "恢复默认", "deadline-reset");
  reset.type = "button";
  controls.append(query, reset);
  const options = element("div", undefined, "deadline-options");
  const preferenceStatus = element("p", undefined, "deadline-note");
  preferenceStatus.setAttribute("role", "status");
  picker.append(pickerSummary, controls, options, preferenceStatus);
  const grid = element("div", undefined, "deadline-grid");
  root.replaceChildren(heading, picker, grid);

  let clocks = [];
  let nextTransition = Infinity;
  function renderCards(now = Date.now()) {
    const open = new Set(Array.from(grid.querySelectorAll("details[open]"), node => node.dataset.edition));
    clocks = [];
    nextTransition = Infinity;
    grid.replaceChildren();
    pickerSummary.textContent = `自选日程 · 已关注 ${selection.size} 个`;
    if (!selection.size) {
      grid.append(element("p", "从自选日程中添加关注的事项。", "deadline-note"));
      return;
    }
    for (const key of selection) {
      const conference = conferenceById.get(key);
      for (const [index, edition] of conference.editions.entries()) {
        const future = edition.rounds.flatMap(round => round.milestones)
          .map(milliseconds).filter(timestamp => timestamp > now);
        if (index && !future.length) continue;
        if (future.length) nextTransition = Math.min(nextTransition, ...future);
        grid.append(makeCard(conference, edition, now, clocks, open));
      }
    }
  }

  function persist() {
    try {
      localStorage.setItem(preferencesKey, JSON.stringify({selected:[...selection],known:defaults}));
      preferenceStatus.textContent = "";
    } catch {
      preferenceStatus.textContent = "当前浏览器无法保存关注列表。";
    }
    renderCards();
  }

  function renderOptions() {
    const term = query.value.trim().toLowerCase();
    const choices = conferences.filter(item => `${item.name} ${item.description} ${item.category}`.toLowerCase().includes(term));
    options.replaceChildren();
    for (const conference of choices) {
      const label = element("label", undefined, "deadline-option");
      const checkbox = element("input");
      checkbox.type = "checkbox";
      checkbox.checked = selection.has(conference.id);
      checkbox.addEventListener("change", () => {
        if (checkbox.checked) selection.add(conference.id);
        else selection.delete(conference.id);
        persist();
      });
      label.append(checkbox, element("span", conference.name), element("small", conference.description));
      options.append(label);
    }
    if (!choices.length) options.append(element("p", "没有匹配的日程。", "deadline-note"));
  }

  picker.addEventListener("toggle", () => {
    if (picker.open && !options.childElementCount) renderOptions();
  });
  query.addEventListener("input", renderOptions);
  reset.addEventListener("click", () => {
    selection = new Set(defaults);
    query.value = "";
    renderOptions();
    persist();
  });
  renderCards();
  setInterval(() => {
    if (root.closest("[hidden]")) return;
    const now = Date.now();
    if (now >= nextTransition) renderCards(now);
    for (const {node, timestamp} of clocks) node.textContent = remaining(timestamp, now);
  }, 1000);
}

const board = document.querySelector("#deadlines");
if (board) mountDeadlines(board);
