// Run with node --test tests/reading/review_controls.mjs. No browser or API required.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import vm from "node:vm";

const script = readFileSync(new URL("../../frontend/reading/review.js", import.meta.url), "utf8");
function panel() {
  const retry = {addEventListener() {}};
  const task = {setAttribute() {}};
  const elements = {"#review-task": task, "#review-retry": retry, "#review-message": {}};
  const ctx = {document: {getElementById: id => elements["#" + id]}, $: key => elements[key]};
  vm.runInNewContext(script, ctx);
  return {retry, task, update: ctx.updateReviewTask};
}

test("keep an independent review action across reloads, missing cache and job transitions", () => {
  const {retry, task, update} = panel();
  const paper = {id:"test"};
  const review = {reviews:[{reviewer:"A", points:[{id:"Q1", text:"问题", response:null}]}]};
  for (const [state, saved, label] of [
    ["idle", null, "整理审稿"], ["original", null, "整理审稿"],
    ["unavailable", null, "重试整理"], ["error", null, "重试整理"],
    ["partial", review, "重试整理"], ["ready", review, "重新整理"],
    [undefined, review, "重新整理"],
  ]) {
    const data = {paper, review:saved, review_status:state && {state}};
    for (const mode of ["full", "summary", "translate", "section", "review"]) {
      update(data, {mode, finished:false});
      assert.ok(!task.hidden && !retry.hidden && retry.disabled);
    }
    update(data, {finished:true});
    assert.ok(!task.hidden && !retry.hidden && !retry.disabled);
    assert.equal(retry.textContent, label);
  }
  update({paper:{...paper, is_trashed:true}, review}, {finished:true});
  assert.ok(task.hidden && retry.hidden);
});
