"use strict";

// The manuscript job ends before the serial method queue. Poll only the
// latter, without rerendering the reader or moving the current paragraph.
function componentBusy(state) {
  return state?.status === "queued" || state?.status === "running";
}

function renderComponentProgress(node, state) {
  node.hidden = !state;
  node.dataset.state = state?.status || "";
  if (!state) {
    node.textContent = "";
    return;
  }
  const status = {
    pending:"方法组件待提取", queued:"方法组件排队中", running:"方法组件提取中",
    failed:"方法组件提取失败", done:state.added ? "方法组件已提取 · 新增 " + state.added + " 个" : "方法组件提取完成 · 无新增",
  };
  node.textContent = status[state.status] || "暂无法确认组件进度";
}

let componentTimer;
let componentRevision = 0;

function watchComponentProgress(data, job) {
  const revision = ++componentRevision;
  clearTimeout(componentTimer);
  const task = $("#component-task");
  const node = $("#component-progress");
  const retry = $("#component-retry");
  const reason = $("#component-error");
  const state = data?.component_extraction;
  const scope = data?.reading_scope;

  function draw(next) {
    task.hidden = !next;
    renderComponentProgress(node, next);
    reason.textContent = next?.error ? "方法组件提取失败 · " + next.error : "";
    reason.hidden = !reason.textContent;
    retry.hidden = !["pending", "failed"].includes(next?.status);
    retry.textContent = next?.status === "failed" ? "重试提取" : "补提取";
    retry.disabled = !job?.finished || retry.hidden;
    if (componentBusy(next)) componentTimer = setTimeout(refresh, 2500);
  }

  async function refresh() {
    if (revision !== componentRevision || !$("#paper-trashed").hidden) return;
    try {
      const current = await api(paperPath + "/component-job", undefined, AbortSignal.timeout(15000));
      if (revision !== componentRevision) return;
      if (current.reading_scope !== scope) {
        draw(null);
        void watchJob();
        return;
      }
      draw(current.component_extraction);
    } catch (error) {
      if (revision !== componentRevision) return;
      if ([404, 409].includes(error.status)) {
        draw(null);
        void watchJob();
        return;
      }
      draw({status:"unknown"});
      componentTimer = setTimeout(refresh, 5000);
    }
  }

  retry.onclick = async () => {
    if (!state || retry.disabled || retry.hidden || !$("#paper-trashed").hidden) return;
    retry.disabled = true;
    try {
      await api("/component-jobs", {paper_ids:[paperId]}, AbortSignal.timeout(30000));
      detailTools?.readingChanges?.postMessage({paper:paperId, ai:true});
    } catch (error) {
      if (revision === componentRevision) toast(error.message);
    }
    // A timed-out POST may already have started the work. Check before retrying.
    await refresh();
  };
  draw(state);
}
