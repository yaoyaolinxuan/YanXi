import {localFetch} from "./local-api.js";

const endpoint = "/api/model-settings";
const modules = {reading: "阅读与问答", writing: "写作与前沿导读"};
// Keep previews separate from models actually available through Codex.
const presets = [
  ["讯飞星火", ["Spark-X2.6"]],
  ["xAI", ["grok-4.7"]],
  ["DeepSeek", ["deepseek-chat"]],
  ["Anthropic", ["claude-opus-5-5"]],
];

async function settingsRequest(path = endpoint, options = {}) {
  const response = await localFetch(path, {cache: "no-store", ...options});
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    const detail = typeof data?.detail === "string" ? data.detail : data?.error?.message;
    const error = new Error(detail || `请求失败（HTTP ${response.status}）。`);
    error.status = response.status;
    throw error;
  }
  return data;
}

function jsonRequest(method, body) {
  return {method, headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)};
}

function makeModuleRow(key, title) {
  const row = document.createElement("div");
  row.className = "model-module-row";
  const heading = document.createElement("div");
  const label = document.createElement("label");
  label.htmlFor = "models-" + key;
  label.textContent = title;
  const effective = document.createElement("small");
  const preview = document.createElement("small");
  preview.className = "model-pending";
  preview.hidden = true;
  heading.append(label, effective, preview);
  const input = document.createElement("input");
  input.id = label.htmlFor;
  input.setAttribute("list", "model-choices");
  input.autocomplete = "off";
  input.spellcheck = false;
  input.placeholder = "跟随共用模型";
  const actions = document.createElement("div");
  actions.className = "model-module-actions";
  const reset = document.createElement("button");
  reset.type = "button";
  reset.textContent = "恢复共用";
  reset.setAttribute("aria-label", title + "恢复共用模型");
  const test = document.createElement("button");
  test.type = "button";
  test.dataset.testModel = key;
  test.textContent = "测试连接";
  test.setAttribute("aria-label", "测试" + title + "模型连接");
  actions.append(reset, test);
  row.append(heading, input, actions);
  return {row, input, reset, effective, preview};
}

export function mountModelSettings() {
  const $ = selector => document.querySelector(selector);
  const form = $("#model-settings-form");
  const mainModel = $("#models-shared");
  const link = $("#settings-link");
  const loading = $("#models-loading");
  const refresh = $("#models-refresh");
  const save = $("#models-save");
  const message = $("#models-message");
  const testResult = $("#models-test-result");
  const rows = {};
  let saved;
  let syncing = false;
  let testing = false;

  for (const [key, title] of Object.entries(modules)) {
    const row = makeModuleRow(key, title);
    rows[key] = row;
    $("#model-module-rows").append(row.row);
    row.reset.onclick = () => { row.input.value = ""; edited(); row.input.focus(); };
  }

  function changes() {
    const model = mainModel.value.trim();
    const overrides = Object.fromEntries(Object.entries(rows).map(([key, row]) => [key, row.input.value.trim()]));
    return {model, overrides};
  }

  function hasChanges() {
    if (!saved) return false;
    const draft = changes();
    return draft.model !== saved.model || Object.keys(modules).some(key => draft.overrides[key] !== saved.overrides[key]);
  }

  function updateControls() {
    refresh.disabled = syncing;
    if (!saved) return;
    const model = mainModel.value.trim();
    mainModel.disabled = syncing;
    save.disabled = syncing || !model || !hasChanges();
    $("#models-use-default").disabled = syncing || model === saved.default_model;
    for (const [key, row] of Object.entries(rows)) {
      const override = row.input.value.trim();
      const next = override || model;
      row.input.disabled = syncing;
      row.reset.disabled = syncing || !override;
      row.effective.textContent = "当前生效 · " + saved.effective[key];
      row.preview.hidden = !next || next === saved.effective[key];
      row.preview.textContent = row.preview.hidden ? "" : "保存后 · " + next;
    }
    for (const button of form.querySelectorAll("[data-test-model]")) {
      const key = button.dataset.testModel;
      const selected = key === "shared" ? model : rows[key].input.value.trim() || model;
      button.disabled = syncing || testing || !selected;
    }
  }

  function notice(text, error = false) {
    message.textContent = text;
    message.classList.toggle("model-error", error);
  }

  function edited() {
    if (!testing) testResult.hidden = true;
    notice(hasChanges() ? "有尚未保存的更改。" : "");
    updateControls();
  }

  function notifyModels() {
    window.dispatchEvent(new Event("research:model-changed"));
  }

  function apply(data, retain) {
    const previous = saved;
    const draft = changes();
    saved = data;
    const keepShared = retain && previous && draft.model !== previous.model;
    const shared = keepShared ? draft.model : saved.model;
    const listed = [...new Set([saved.default_model, ...saved.models].filter(Boolean))];
    const groups = [["Codex", listed], ...presets];
    mainModel.replaceChildren(
      ...[shared].filter(model => model && !listed.includes(model)).map(model => new Option(model, model)),
      ...groups.filter(([, models]) => models.length).map(([vendor, models]) => {
        const group = document.createElement("optgroup");
        group.disabled = vendor !== "Codex";
        group.label = group.disabled ? vendor + "（未接入）" : vendor;
        group.append(...models.map(model => new Option(model, model)));
        return group;
      }));
    mainModel.value = shared;
    for (const [key, row] of Object.entries(rows)) {
      const keep = retain && previous && draft.overrides[key] !== previous.overrides[key];
      row.input.value = keep ? draft.overrides[key] : saved.overrides[key];
    }
    const choices = new Set([saved.model, ...listed, ...Object.values(saved.overrides)]);
    $("#model-choices").replaceChildren(...[...choices].filter(Boolean).map(model => new Option(model, model)));
    $("#models-default").textContent = saved.default_model;
    $("#models-installed").textContent = saved.installed ? "已安装" : "未检测到 Codex";
    $("#models-installed").classList.toggle("available", saved.installed);
    $("#models-logged-in").textContent = saved.logged_in ? "已登录" : "待登录";
    $("#models-logged-in").classList.toggle("available", saved.logged_in);
    $("#models-login-hint").hidden = saved.logged_in;
    form.hidden = false;
    loading.hidden = true;
    link.hidden = false;
  }

  async function reload(manual) {
    if (syncing) return;
    syncing = true;
    updateControls();
    try {
      const data = await settingsRequest();
      apply(data, Boolean(saved));
      if (manual) {
        notice(hasChanges() ? "已刷新，保留了你正在编辑的字段。请核对后保存。" : "已刷新设置及本机登录状态。");
        notifyModels();
      }
    } catch (error) {
      link.hidden = error.status === 404;
      if (saved) notice(error.message, true);
      else {
        loading.textContent = error.status === 404 ? "当前服务未提供模型设置。请通过研析统一工作台打开。" : error.message;
        loading.hidden = false;
      }
    } finally {
      syncing = false;
      updateControls();
    }
  }

  form.oninput = edited;
  $("#models-use-default").onclick = () => { mainModel.value = saved.default_model; edited(); mainModel.focus(); };
  refresh.onclick = () => reload(true);
  form.onsubmit = async event => {
    event.preventDefault();
    if (syncing || !saved || !hasChanges() || !mainModel.value.trim()) return;
    const body = {...changes(), revision: saved.revision};
    syncing = true;
    updateControls();
    notice("正在保存…");
    try {
      const data = await settingsRequest(endpoint, jsonRequest("PUT", body));
      apply(data, false);
      notice("设置已保存。");
      notifyModels();
    } catch (error) {
      notice(error.status === 409 ? "设置已在另一处更新。请刷新并核对后保存。" : error.message, true);
    } finally {
      syncing = false;
      updateControls();
    }
  };

  form.addEventListener("click", async event => {
    const button = event.target.closest("[data-test-model]");
    if (!button || button.disabled || testing) return;
    const key = button.dataset.testModel;
    const model = (key === "shared" ? "" : rows[key].input.value.trim()) || mainModel.value.trim();
    testing = true;
    updateControls();
    button.closest(".model-settings-shared, .model-module-row").append(testResult);
    testResult.hidden = false;
    testResult.className = "";
    testResult.textContent = `正在测试 ${model}…`;
    try {
      const result = await settingsRequest(endpoint + "/test", jsonRequest("POST", {model}));
      if (!result.ok) throw new Error(result.message || "连接失败。");
      testResult.textContent = `${model} · ${result.message || "连接成功。"}`;
    } catch (error) {
      testResult.className = "model-error";
      testResult.textContent = `${model} · ${error.message}`;
    } finally {
      testing = false;
      updateControls();
    }
  });

  void reload(false);
}
