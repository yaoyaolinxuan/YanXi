// Run with node --test tests/library/multi_search.mjs. The two provider responses are fully controlled.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import vm from "node:vm";

function element(tag, textContent, className) {
  return {
    tag, textContent, className, children:[], dataset:{},
    append(...nodes) { this.children.push(...nodes); },
    prepend(...nodes) { this.children.unshift(...nodes); },
    setAttribute() {},
    replaceChildren(...nodes) { this.children = nodes; },
    get childElementCount() { return this.children.length; },
    querySelector(selector) { return this.children.find(n => n.className === selector.slice(1)); },
    querySelectorAll(tag) { return this.children.filter(n => n.tag === tag); },
  };
}

function start() {
  const nodes = {}, pending = {};
  const get = id => nodes[id] ??= element("div");
  get("multi-search").querySelectorAll = () => ["arxiv", "crossref"].map(value => ({value,checked:true}));
  get("multi-query").value = "Sample";
  const ctx = {
    element, document:{getElementById:get, querySelectorAll:()=>[]},
    request:(route, params) => {
      if (route.endsWith("/save")) return Promise.resolve({id:"local:paper"});
      return new Promise(resolve => { pending[params.provider] = resolve; });
    },
    button:text => element("button",text), el:(tag,cls,text) => element(tag,text,cls),
    taskProgress:()=>({root:element("div")}), paperUrl:()=>"#papers", safeLink:name=>element("a",name),
  };
  const script = name => readFileSync(new URL("../../frontend/library/js/" + name + ".js", import.meta.url), "utf8")
    .replace(/^import .+;/gm, "").replace(/^export /gm, "");
  // Keep module-local helpers isolated while exercising the actual action buttons.
  vm.runInNewContext(script("multi-search") + "\n{\n" + script("paper-intake") +
    "\nmountMultiSearch(resultCard,()=>{});\n}", ctx);
  get("multi-search").onsubmit({preventDefault(){}});
  return {
    async respond(provider) {
      const row = provider === "arxiv" ? {id:"arxiv:2501.12345",arxiv_id:"2501.12345v2"}
        : {id:"crossref:other",doi:"https://doi.org/10.48550/arXiv.2501.12345", token:"response"};
      pending[provider]({items:[{title:"Sample",authors:[],...row}], total:1});
      await new Promise(resolve => setImmediate(resolve));
    },
    actions() {
      const list = get("multi-results").children;
      assert.equal(list.length, 1);
      return list[0].querySelector(".intake-options").children;
    },
    select(index) { get("multi-facets").children[index].onclick(); },
  };
}

for (const order of [["crossref","arxiv"], ["arxiv","crossref"]]) {
  test("arXiv actions survive duplicate results arriving in order " + order.join(", "), async () => {
    const ui = start();
    for (const name of order) await ui.respond(name);
    const hasAction = label => ui.actions().some(element => element.textContent === label);
    assert.ok(hasAction("下载全文到工作台"));
    ui.select(2);
    assert.equal(hasAction("下载全文到工作台"), false);
    ui.select(0);
    assert.ok(hasAction("下载全文到工作台"));
  });
}

test("a metadata save survives a later arXiv response", async () => {
  const ui = start();
  await ui.respond("crossref");
  await ui.actions().find(node => node.textContent === "保存题录到论文库").onclick();
  await ui.respond("arxiv");
  const labels = ui.actions().map(node => node.textContent);
  assert.ok(labels.includes("已加入论文库 · 仅题录"));
  assert.ok(labels.includes("下载全文到工作台"));
  assert.ok(!labels.includes("保存题录到论文库"));
});
