// Keep import side effects out of the editor and the plain-text export path.
// This subset is also enforced by backend/library/bibliography.py.
const commands = new Set(`
alpha beta gamma delta epsilon varepsilon zeta eta theta vartheta iota kappa lambda mu nu xi
pi varpi rho varrho sigma varsigma tau upsilon phi varphi chi psi omega
Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega
frac dfrac tfrac sqrt binom sum prod coprod int iint iiint oint lim limsup liminf
log ln lg exp sin cos tan cot sec csc arcsin arccos arctan sinh cosh tanh
max min arg det gcd inf sup dim ker mod bmod pmod Pr operatorname
infty partial nabla forall exists neg emptyset varnothing ell hbar Re Im top bot
cdot times div pm mp ast star circ bullet oplus otimes odot cap cup bigcap bigcup
le ge leq geq ne neq approx sim simeq equiv cong propto in notin subset subseteq
supset supseteq setminus mid parallel perp ll gg land lor wedge vee to mapsto
rightarrow leftarrow leftrightarrow Rightarrow Leftarrow Leftrightarrow implies iff
left right big Big bigg Bigg langle rangle lceil rceil lfloor rfloor lvert rvert
lVert rVert vert Vert backslash cdots ldots dots vdots ddots
hat widehat bar overline underline tilde widetilde vec dot ddot acute grave breve check
overbrace underbrace overset underset substack limits nolimits
mathrm mathbf mathit mathcal mathsf mathtt mathbb
mathfrak boldsymbol text textrm textbf textit quad qquad space
`.trim().split(/\s+/));

function problem(message, offset) {
  const error = new Error(offset == null ? message : "第 " + (offset+1) + " 个字符 · " + message);
  error.offset = offset;
  throw error;
}

export function validateFormula(latex) {
  if (typeof latex !== "string" || !latex.trim()) problem("请输入公式源码。",0);
  if (latex.length > 2048) problem("公式最多 2048 个字符。",2048);
  const bad = latex.search(/\^\^|\n\s*\n|[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]/u);
  if (bad !== -1) problem("请删除不支持的字符或空行。",bad);
  const braces = [];
  let total = 0;
  for (const match of latex.matchAll(/\\(?:[A-Za-z]+|.)?|[{}$%&#~]/g)) {
    const token = match[0], at = match.index;
    if (token.startsWith("\\")) {
      const name = token.slice(1);
      if (!commands.has(name) && !(name.length === 1 && ",;:! {}|%#&_$".includes(name)))
        problem("不支持命令 " + token + "。请输入常用数学表达式。",at);
      if (++total > 256) problem("公式命令最多 256 个。",at);
    } else if (token === "{") {
      if (braces.push(at) > 32) problem("公式嵌套最多 32 层。",at);
    } else if (token === "}") {
      if (!braces.length) problem("多余的右花括号。",at);
      braces.pop();
    } else problem("请去掉公式定界符，或转义特殊字符 " + token + "。",at);
  }
  if (braces.length) problem("此处的左花括号缺少配对的右花括号。",braces.at(-1));
  // KaTeX treats plain delimiters as symbols. Check them separately, allowing
  // half-open intervals. KaTeX handles paired \left / \right (including dots).
  if (!/\\(?:left|right)\b/.test(latex)) {
    const delimiters = [];
    for (const {0:ch,index} of latex.matchAll(/[()[\]]/g)) {
      if (ch==="(" || ch==="[") delimiters.push(index);
      else if (delimiters.pop()===undefined) problem("多余的右括号。",index);
    }
    if (delimiters.length) problem("此处的左括号缺少右括号。",delimiters.at(-1));
  }
  return latex;
}

let stylesheet;
function loadStyles() {
  if (!stylesheet) {
    stylesheet = new Promise((resolve,reject) => {
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = new URL("./katex/katex.min.css",import.meta.url).href;
      link.onload = resolve;
      link.onerror = () => {
        link.remove();
        stylesheet = null;
        reject(Error("公式样式未加载。可继续编辑或复制源码。"));
      };
      document.head.append(link);
    });
  }
  return stylesheet;
}

async function parse(latex, display, target) {
  validateFormula(latex);
  let katex;
  try {
    katex = (await import("./katex/katex.mjs")).default;
  } catch {
    throw Error("本地公式资源未加载。可继续编辑或复制源码，恢复服务后请刷新页面。");
  }
  const options = {displayMode:display, strict:"error", trust:false, throwOnError:true,
    maxExpand:256, maxSize:10, macros:{}};
  try {
    if (target) katex.render(latex,target,options);
    else katex.renderToString(latex,options);
  } catch (error) {
    const detail = error.message.replace(/^KaTeX parse error:\s*/,"").split(/ at (?:position|end)/)[0];
    problem("公式语法有误，请检查括号、参数和上下标（" + detail + "）。",error.position ?? latex.length);
  }
}

export function checkFormula(latex, display=false) {
  return parse(latex,display);
}

const renders = new WeakMap();
export async function renderFormula(node,block) {
  const request = {}, target = document.createElement("span");
  renders.set(node,request);
  node.textContent = block.latex;
  node.classList.add("formula-typeset");
  node.classList.toggle("formula-display",block.display);
  try {
    await Promise.all([loadStyles(),parse(block.latex,block.display,target)]);
    if (renders.get(node) === request) node.replaceChildren(target);
  } catch (error) {
    if (renders.get(node) === request) node.title = error.message;
  }
}

export function openFormula({block,onSave,onDelete}) {
  const dialog = document.createElement("dialog");
  dialog.className = "bib-dialog formula-dialog";
  dialog.setAttribute("aria-labelledby","formula-title");
  // Static structure only. The document's math always enters as plain text.
  dialog.innerHTML = '<div class="bib-toolbar"><h2 id="formula-title">插入公式</h2><button type="button" data-close>取消</button></div>' +
    '<fieldset><legend>排版方式</legend><label><input type="radio" name="layout" value="inline">行内公式</label>' +
    '<label><input type="radio" name="layout" value="display">独立公式</label></fieldset>' +
    '<label class="bib-field">数学源码<textarea rows="4" spellcheck="false" placeholder="例如 x_i^2"></textarea></label>' +
    '<p class="hint">无需输入 $ 或其他定界符。仅支持数学命令，不执行宏定义或文件命令。</p>' +
    '<div class="formula-preview" aria-label="公式预览"></div><p class="bib-notice" role="status"></p>' +
    '<div class="bib-buttons"><button type="button" data-jump hidden>定位错误</button>' +
    '<button type="button" data-copy>复制源码</button><button type="button" class="draft-danger" data-delete>删除公式</button>' +
    '<button type="button" class="primary" data-save>插入公式</button></div>';
  document.body.append(dialog);
  const $ = s => dialog.querySelector(s);
  const box = $("textarea"), output = $(".formula-preview"), msg = $("[role=status]");
  const save = $("[data-save]"), jump = $("[data-jump]"), remove = $("[data-delete]");
  box.value = block?.latex || "";
  $(block?.display ? "[value=display]" : "[value=inline]").checked = true;
  if (block) { save.textContent = "保存公式"; $("h2").textContent = "编辑公式"; }
  remove.hidden = !block || !onDelete;
  remove.onclick = () => {dialog.close(); onDelete();};
  $("[data-close]").onclick = () => dialog.close();
  $("[data-copy]").onclick = async () => {
    try {
      const {copyText} = await import("./draft-export.js");
      if (await copyText(box.value,"公式.txt")) msg.textContent = "已复制公式源码。";
    } catch (error) { msg.textContent = error.message; }
  };
  const value = () => ({kind:"formula",display:$("[value=display]").checked,latex:box.value});
  let serial = 0;
  async function update() {
    const seq = ++serial, current = value();
    jump.hidden = true;
    save.disabled = true;
    msg.textContent = "";
    output.textContent = current.latex.trim() ? "正在预览…" : "在这里预览公式";
    if (!current.latex.trim()) return;
    const span = document.createElement("span");
    try {
      await parse(current.latex,current.display,span);
      if (seq !== serial) return;
      save.disabled = false;
      await loadStyles();
      if (seq === serial) output.replaceChildren(span);
    } catch (error) {
      if (seq !== serial) return;
      output.textContent = "暂时无法预览";
      msg.textContent = error.message;
      jump.hidden = error.offset == null;
      jump.onclick = () => {box.focus(); box.setSelectionRange(error.offset,error.offset+1);};
    }
  }
  dialog.oninput = update;
  save.onclick = () => {
    if (!save.disabled) {
      const result = value();
      dialog.close();
      onSave(result);
    }
  };
  const close = () => dialog.close();
  window.addEventListener("hashchange",close);
  dialog.onclose = () => {serial++; window.removeEventListener("hashchange",close); dialog.remove();};
  dialog.showModal();
  box.focus();
  update();
}
