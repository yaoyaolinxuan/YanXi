import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import vm from "node:vm";

const script = readFileSync(new URL("../../frontend/reading/translation-view.js", import.meta.url), "utf8");

function element(tag, textContent, className) {
  return {
    tag, textContent, className, children:[],
    append(...items) { this.children.push(...items); },
    replaceChildren() { this.children = []; this.textContent = ""; },
  };
}

function panel() {
  const line = element("div");
  const context = {element, document:{getElementById:id => id === "translation-scope" && line}};
  vm.runInNewContext(script, context);
  return {line, view:context.createTranslationView()};
}

test("body page ranges and deferred links are refreshed when the paper changes", () => {
  const {line, view} = panel();
  const data = {
    paper:{has_fulltext:true},
    translation_scope:{total_pages:8, body_pages:[1,2,3,5], body_pending_pages:[3], section_count:1},
    blocks:[{id:"p7-b1", en:"References", page:7}, {id:"p8-b2", page:8}],
    deferred_sections:[{kind:"references", start_id:"p7-b1", end_id:"p8-b2"}],
  };
  view.update(data, {finished:false, progress:{stage:"segment"}});
  assert.match(line.textContent, /默认翻译正文，参考文献/);
  assert.equal(line.children.length, 0);

  view.update(data, {finished:true});
  assert.ok(!line.hidden);
  assert.equal(line.children[0], "PDF 共 8 页 · 默认翻译正文第 1–3、5 页，还有 1 页含未译内容");
  const link = line.children[1].children[1];
  assert.equal(link.href, "#p7-b1");
  assert.equal(link.textContent, "参考文献（第 7–8 页）");

  data.deferred_sections = [];
  data.translation_scope.body_pending_pages = [];
  view.update(data, {finished:true});
  assert.equal(line.children.join(""), "PDF 共 8 页 · 正文第 1–3、5 页已译 · 其他章节已补译");
  view.update({paper:{has_fulltext:false}, blocks:[]}, {finished:true});
  assert.equal(line.hidden, true);
  assert.equal(line.children.length, 0);
  assert.equal(view.progressSuffix(), "");
});

test("across a figure, only the continuing sentence is shown, with links in both directions", () => {
  const {view} = panel();
  const first = {id:"p1-b2", page:1, zh:"共访谈二十人。其中五人"};
  const next = {id:"p2-b2", page:2, zh:"很少去公园。三人未作答。"};
  const figure = {id:"p2-b1", page:2, kind:"figure", zh:"样本分布。"};
  const data = {
    paper:{has_fulltext:true},
    blocks:[first, figure, next],
    translation_scope:{total_pages:2, body_pages:[1,2], body_pending_pages:[],
      continuations:[{from_id:first.id, to_id:next.id}]},
  };
  view.update(data, {finished:true});
  const rows = {};
  const paragraph = {before:row => rows.before = row, after:row => rows.after = row};
  const container = {querySelectorAll:() => [], querySelector:() => paragraph};
  assert.equal(view.neighbors.has(figure.id), false);
  view.attach(container, first);
  view.attach(container, next);
  const [tail, forward] = rows.after.children, [back, head] = rows.before.children;
  assert.equal(tail, "很少去公园。");
  assert.equal(forward.href, "#p2-b2");
  assert.equal(forward.textContent, "续见第 2 页");
  assert.equal(head, "其中五人");
  assert.equal(back.href, "#p1-b2");
  assert.equal(back.textContent, "接第 1 页");
  view.attach(container, {...next, zh:""});
  assert.equal(rows.before.children[1], "");
  view.update({paper:{has_fulltext:false}, blocks:[]}, {finished:true});
  assert.equal(view.neighbors.size, 0);
});
