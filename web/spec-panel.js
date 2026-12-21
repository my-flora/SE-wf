// 没有关联项目的临时输入只在当前页面保留版本，不混入其他项目。
const scratchVersions = [];
function recordScratch(before, after) {
  if (scratchVersions.length && scratchVersions.at(-1).text !== before) scratchVersions.length = 0;
  for (const text of [before, after]) {
    if (text && text !== scratchVersions.at(-1)?.text)
      scratchVersions.push({text, at:new Date().toLocaleString()});
  }
}

const specComparisonCSS = `
.spec-review .version-body {max-height:70vh;overflow:auto;margin-top:14px;overflow-wrap:anywhere;font-size:14px;line-height:1.6}
.spec-review .version-body pre {white-space:pre-wrap}
.spec-review select[aria-label="选择版本"] {max-width:100%}
.version-body .vc-stats,.version-body .vc-pair {display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin:10px 0}
.version-body .vc-stats div {padding:10px 14px;border-radius:10px;background:#eef5fa;border-top:3px solid #427ba3}
.version-body .vc-stats b {display:block;font-size:24px;line-height:1.3}
.version-body .vc-stats div:nth-child(1) {border-color:#22875b}
.version-body .vc-stats div:nth-child(2) {border-color:#c55045}
.version-body .vc-stats div:nth-child(3) {border-color:#b67b14}
.version-body .vc-tools {display:flex;align-items:center;flex-wrap:wrap;gap:6px;margin:12px 0}
.version-body .vc-tools button[aria-pressed=true] {background:#155b60;color:white}
.version-body .vc-tools label {display:flex;align-items:center;gap:4px;margin-right:auto}
.version-body input[type=checkbox] {width:auto;height:auto;accent-color:#155b60}
.version-body details {margin:10px 0;border:1px solid #d6e1e8;border-radius:10px;overflow:hidden}
.version-body summary {background:#f1f6f9;cursor:pointer;font-weight:700;padding:10px 14px}
.version-body .vc-row {padding:12px 14px;border-top:1px solid #dae5eb}
.version-body .vc-pair {grid-template-columns:repeat(2,minmax(0,1fr));margin-bottom:0}
.version-body .vc-old,.version-body .vc-new {padding:10px;border-radius:6px;white-space:pre-wrap;color:#193347}
.version-body .vc-old {background:#fff1ef}
.version-body .vc-new {background:#ebfaf2}
.version-body del {background:#ffcfc8;color:#812716}
.version-body ins {background:#a9ebc8;color:#064a32}
.version-body small {display:block;color:#496578;margin:4px 0;font-size:13px}
.version-body .vc-note {background:#edf6ff;color:#205c87;padding:10px;border-radius:6px}
.version-body .vc-ok {color:#116345;background:#e9f8ef;padding:12px;border-radius:8px;margin-top:10px}
@media(max-width:650px){
  .version-body .vc-stats {grid-template-columns:repeat(2,minmax(0,1fr))}
  .version-body .vc-pair {grid-template-columns:minmax(0,1fr)}
}`;

function renderSpecComparison(root, result, version, unsaved) {
  const {summary, chapters, format_changes:formats, identical, content_identical} = result;
  if (!summary) throw new Error("当前服务不支持可视化对比，请重启项目服务后重试。");
  const kinds = {added:"＋ 新增",removed:"− 删除",changed:"✎ 修改"};
  const stats = Object.entries(kinds).map(([key,label])=>{
    const req=summary.requirements[key], body=summary.text[key];
    return `<div>${label}<b>${req+body}</b>需求 ${req} 条 · 正文 ${body} 处</div>`;
  }).join("");
  root.innerHTML = `<b>${esc(version)}　→　当前正文${unsaved?"（含未保存修改）":""}</b>
    <div class="vc-stats">${stats}<div>涉及章节<b>${summary.chapters}</b>格式变化 ${summary.formats} 处</div></div>`;
  if (identical) {
    root.insertAdjacentHTML("beforeend",'<div class="vc-ok">✓ 两个版本内容完全一致</div>');
    return;
  }
  if (content_identical) {
    root.insertAdjacentHTML("beforeend",'<div class="vc-ok">✓ 正文实质内容一致，本次修改未影响需求内容。</div>');
  }
  const filters = {all:"全部变更", ...kinds, format:"格式变化"};
  root.insertAdjacentHTML("beforeend",`<div class="vc-tools">
    ${Object.entries(filters).map(([key,label])=>`<button data-filter="${key}">${label}</button>`).join("")}
    <label><input type="checkbox" data-ignore>忽略格式变化</label>
    <button data-expand>全部展开</button><button data-collapse>全部折叠</button>
    </div><div data-groups></div>`);
  const groups=root.querySelector("[data-groups]"), ignore=root.querySelector("[data-ignore]");
  const buttons=root.querySelectorAll("[data-filter]");
  let filter=content_identical?"format":"all";
  ignore.checked=!content_identical;

  function side(item, old) {
    const parts=old?item.left:item.right, tag=old?"del":"ins";
    const value=parts ? parts.map(([s,changed])=>changed?`<${tag}>${esc(s)}</${tag}>`:esc(s)).join("")
      : esc(old?item.before:item.after);
    return `<div class="vc-${old?"old":"new"}"><small>${old?esc(version.split(" · ")[0]):"当前正文"} · ${esc(old?item.source:item.target)}</small>${value || "（空行）"}</div>`;
  }
  function row(item) {
    if (item.note) return `<div class="vc-row"><div class="vc-note">◇ ${esc(item.note)}
      <small>${esc([item.source,item.target].filter(Boolean).join(" → "))}</small></div></div>`;
    const color={added:"#12663f",removed:"#a12e23",changed:"#87550a"}[item.kind];
    return `<div class="vc-row"><b style="color:${color}">${kinds[item.kind]} · ${esc(item.id || "正文")}${item.moved?" · 位置调整":""}</b>
      ${item.kind==="changed"?`<div class="vc-pair">${side(item,true)}${side(item,false)}</div>`:side(item,item.kind==="removed")}</div>`;
  }
  function refresh() {
    buttons.forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.filter===filter)));
    const visible=new Map();
    for (const chapter of chapters) {
      const items=chapter.items.filter(x=>filter==="all"||filter===x.kind);
      if (items.length) visible.set(chapter.title,[...(visible.get(chapter.title)||[]),...items]);
    }
    if (!ignore.checked && ["all","format"].includes(filter)) {
      for (const item of formats) {
        if (!visible.has(item.chapter)) visible.set(item.chapter,[]);
        visible.get(item.chapter).push(item);
      }
    }
    groups.innerHTML=Array.from(visible,([title,items])=>`<details open><summary>${esc(title)}　·　${items.length} 处</summary>
      ${items.map(row).join("")}</details>`).join("") || "没有符合当前筛选条件的变更。";
  }
  buttons.forEach(b=>b.onclick=()=>{
    filter=b.dataset.filter;
    if (filter==="format") ignore.checked=false;
    refresh();
  });
  ignore.onchange=()=>{filter="all";refresh();};
  root.querySelector("[data-expand]").onclick=()=>groups.querySelectorAll("details").forEach(d=>d.open=true);
  root.querySelector("[data-collapse]").onclick=()=>groups.querySelectorAll("details").forEach(d=>d.open=false);
  refresh();
}

function qualityChanges(before, after) {
  function keys(r) {
    return [
      ...r.coverage.rows.filter(x=>x.pending).map(x=>[x.status,x.source_id,x.missing,x.changed]),
      ...r.issues.map(i=>[i.rule_id,i.req_id,i.chapter,i.reason,i.original_text]),
      ...r.risks.map(i=>[i.rule_id,i.level,i.reason,i.items.map(x=>[x.id,x.priority,x.text])])
    ].map(k=>JSON.stringify(k));
  }
  // 保留同类问题的出现次数，忽略插入空行带来的行号偏移。
  const remaining=new Map();
  for (const key of keys(before)) remaining.set(key,(remaining.get(key)||0)+1);
  let added=0;
  for (const key of keys(after)) {
    if (remaining.get(key)) remaining.set(key,remaining.get(key)-1);
    else added++;
  }
  return {added, resolved:[...remaining.values()].reduce((a,b)=>a+b,0)};
}

function recheckFeedback(before, after) {
  const time=esc(after.metadata.checked_at);
  if (!before) return "首次检测完成 · "+time;
  const {added,resolved}=qualityChanges(before,after);
  const metrics=r=>[r.legacy?"免检":r.complete+"/9",r.total,r.change_summary.current.modules,
    r.errors,r.warnings,r.comparison_available?r.risk_count:"未执行"];
  const from=metrics(before), to=metrics(after);
  const same=before.version===after.version && !added && !resolved && from.every((x,i)=>x===to[i]);
  const message=same?"正文及检测结果均未发生变化":`新增 ${added} 项，解决 ${resolved} 项（含风险和待确认项）`;
  const cards=["章节完整度","需求总数","功能模块","阻断问题","优化建议","风险提醒"].map((title,i)=>
    `<div>${title}<br><b>${from[i]} → ${to[i]}</b></div>`).join("");
  return `<b>重新检测完成</b> · ${time}　${message}${same?"":'<div class="qc-delta">'+cards+'</div>'}`;
}

function riskFeedback(r) {
  const pending=r.coverage.pending?`<div><b>有 ${r.coverage.pending} 条原始需求还没落到任何需求上</b>　处理完才能审批，否则等于这些话没被采纳。
    <button data-now>立即核对</button> <button data-help>什么是原始需求核对？</button></div>`:
    r.coverage.available?"<div>✓ 原始需求已核对，无待处理事项。</div>":"";
  if (!r.comparison_available) return "变更风险检查未执行 · 暂无可比较的保存版本"+pending;
  const list=r.risks.map(risk=>{
    const counts=new Map();
    risk.items.forEach(i=>counts.set(i.priority,(counts.get(i.priority)||0)+1));
    const breakdown=Array.from(counts,([k,n])=>esc(k)+" "+n+" 条").join("，");
    return `<div class="qc-risk" data-severity="${esc(risk.level)}"><b>${esc(risk.level)} · ${esc(risk.reason)}</b>
      （${breakdown}） ${esc(risk.advice)}</div>`;
  }).join("");
  return `<span>比较基准 · ${esc(r.baseline.source)} · ${esc(r.baseline.version)}　变更风险 ${r.risk_count} 项（不阻断审批）</span>
    <button data-risk-diff>查看变化详情</button>${list}${pending}`;
}

const scratchCoverage=new Map();
// 本次打开面板里是否真的写过核对结果。关窗时用它决定要不要清掉页面上那句旧拦截提示——
// 提示是普通文本，不会因为"已经处理完"自己消失，留着会让人以为处理没生效。
let coverageSaved=false;
const coverageCSS=`
.spec-review .trace-panel {margin-top:12px;line-height:1.65;overflow-wrap:anywhere}
.spec-review .trace-bar {display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:10px 0}
.spec-review .trace-bar input,.spec-review .trace-bar select,.spec-review .trace-reason {min-width:0;max-width:100%;padding:8px;border:1px solid #b7ccd3;border-radius:6px;background:white;color:#183547}
.spec-review .trace-bar input {flex:1;min-width:min(190px,100%)}
.spec-review .trace-card {background:#edf7f5;padding:14px;border-radius:10px;margin:10px 0}
.spec-review .trace-card progress {width:100%;height:12px;accent-color:#126966}
.spec-review .trace-line {display:grid;grid-template-columns:minmax(0,1fr) auto;gap:12px;align-items:center;border-bottom:1px solid #dae4ea;padding:12px 4px}
.spec-review .trace-line small {display:block;color:#4d6577}
.spec-review .trace-line b {color:#126454}
.spec-review .trace-line b[data-pending=true] {color:#975600}
.spec-review .trace-line b[data-state=关联失效] {color:#ac3024}
.spec-review .trace-line b[data-state=待复核] {color:#7444a5}
.spec-review .trace-line b[data-state=人工关联] {color:#195699}
.spec-review .trace-choice {display:flex;align-items:baseline;gap:7px;cursor:pointer;padding:5px 2px}
.spec-review .trace-choice input {width:auto;height:auto;flex:none;accent-color:#155b60}
.spec-review .trace-options {max-height:26vh;overflow:auto;border:1px solid #d5e1e6;border-radius:8px;padding:8px}
.spec-review .trace-options small {display:block;color:#785008}
.spec-review .trace-reason {width:100%}
.spec-review.trace-modal {width:min(680px,94vw);overflow-wrap:anywhere;line-height:1.6}
.spec-review.trace-modal [role=alert] {color:#9e351b}
`;

function traceModal(parent,title,html) {
  const modal=document.createElement("dialog");
  modal.className="spec-review trace-modal";
  modal.innerHTML=`<header><strong>${title}</strong><button data-cancel>关闭</button></header>${html}`;
  parent.append(modal);
  modal.onclose=()=>modal.remove();
  modal.querySelector("[data-cancel]").onclick=()=>modal.close();
  modal.showModal();
  return modal;
}

function traceHelp(parent) {
  traceModal(parent,"什么是原始需求核对？",`<p>需求关联用来核对最初提出的要求能否在规格说明书中找到对应内容，也叫需求追溯。</p>
    <div class="trace-card">例如，用户希望学生可以扫码签到，对应的规格是 R-008 学生扫描二维码完成签到。</div>
    <ol><li>阅读原始需求，核对时间、数量和权限。</li><li>查看推荐，或按编号、关键词搜索全部需求。</li>
    <li>勾选所有对应条目。缺少的要求请标记待补充，背景和标题可以选择无需关联。</li>
    <li>点击确认并保存。以后可修改或撤销，正文变更后请重新检测。</li></ol>
    <p>「待处理」不是提醒而是关卡：只要还有原话没落到任何需求上，审批就不会通过。要么把它挂到某条需求，要么明确写「本期不涉及」并说明原因。</p>`);
}

function traceList(root,c,filter,query,temporary) {
  const picked=root._picked instanceof Set?root._picked:(root._picked=new Set());
  const stats=Object.entries(c.counts).map(([k,v])=>esc(k)+" "+v+" 条").join("　");
  const progress=!c.available?"未执行 · 暂无原始需求":!c.total?"暂无可统计需求":"关联进度 "+c.progress+"%";
  root.innerHTML=`<div class="trace-bar"><strong>原始需求核对</strong><button data-help>什么是原始需求核对？</button></div>
    <div>逐条检查原始要求，选择对应的规格编号或说明处理方式。${temporary?"未关联项目，确认记录仅保留在本页。":""}</div>
    <div class="trace-card"><b>${progress}</b>　有效需求 ${c.total}　已关联 ${c.linked}　待处理 ${c.pending}
      ${c.total?`<progress aria-label="关联进度" max="${c.total}" value="${c.linked}"></progress>`:""}
      <div>${stats}</div><small>进度只表示已建立的追溯关系，不代表功能完成率。待处理不为 0 时审批不放行。</small></div>
    <div class="trace-bar"><select aria-label="关联状态">${["全部","待处理","已关联","自动关联","人工关联","待确认","待补充","待复核","关联失效","本期不涉及","无需关联"].map(s=>`<option>${s}</option>`).join("")}</select>
    <input type="search" aria-label="搜索原始需求" placeholder="搜索原始需求或编号"></div>
    <div class="trace-bar"><label class="trace-choice"><input type="checkbox" data-all>全选当前结果</label>
      <button data-bulk>批量处理所选</button><span data-picked></span></div>
    <div data-trace-list></div>`;
  const select=root.querySelector("select"), search=root.querySelector("input[type=search]");
  const box=root.querySelector("[data-all]"), bulk=root.querySelector("[data-bulk]"), counter=root.querySelector("[data-picked]");
  select.value=filter;
  search.value=query;
  function visible() {
    return c.rows.map((r,i)=>({r,i})).filter(({r})=>
      (select.value==="全部" || select.value===r.status || (select.value==="待处理"&&r.pending) ||
        (select.value==="已关联"&&["自动关联","人工关联"].includes(r.status))) &&
      (r.source+" "+r.ids.join(" ")).toLowerCase().includes(search.value.trim().toLowerCase()));
  }
  function syncCount() {
    const rows=visible();
    counter.textContent=picked.size?"已选 "+picked.size+" 条":"";
    box.checked=rows.length>0 && rows.every(({r})=>picked.has(r.source_id));
  }
  function draw() {
    const rows=visible().map(({r,i})=>`<div class="trace-line"><div>
      <label class="trace-choice"><input type="checkbox" data-pick value="${esc(r.source_id)}" ${picked.has(r.source_id)?"checked":""}>
      <b data-pending="${r.pending}" data-state="${esc(r.status)}">${esc(r.status)}</b></label>　${esc(r.source)}
      <small>${r.origin&&r.origin!=="原话"?`来自 ${esc(r.origin)} · `:""}${esc(r.ids.join("、")||r.reason||"尚未关联")} ${esc(r.confirmed_at)}</small></div>
      <button data-review="${i}">${r.pending?"去核对":r.manual?"修改关联":"查看"}</button></div>`).join("");
    root.querySelector("[data-trace-list]").innerHTML=rows || (select.value==="待处理"&&!c.pending?"✓ 所有待处理事项已核对完成":"没有符合条件的条目");
    syncCount();
  }
  select.onchange=search.oninput=draw;
  root.onchange=e=>{
    if(e.target.matches("[data-pick]")){
      if(e.target.checked) picked.add(e.target.value); else picked.delete(e.target.value);
      syncCount();
    }else if(e.target.matches("[data-all]")){
      visible().forEach(({r})=>{ if(box.checked) picked.add(r.source_id); else picked.delete(r.source_id); });
      draw();
    }
  };
  bulk.onclick=()=>{ if(picked.size && root._onBulk) root._onBulk([...picked]); };
  draw();
}

async function openCurrentSpec(exportMarkdown) {
  const text = $("#specText").value.trim();
  if (approvedRequirements?.text === text) {
    try {
      const session = await api("/api/workflow-session?id="+encodeURIComponent(approvedRequirements.id));
      if (session.state.draft.trim() !== text) throw new Error("会话已更新，请重新载入规格");
      return openSpecPanel(session, null, exportMarkdown);
    } catch(e) { alert(e.message); return; }
  }
  return openSpecPanel(null, null, exportMarkdown);
}

// 需求会话和规格页共享。正文只以纯文本展示，报告中的位置按原文行号计算。
async function openSpecPanel(session = null, container = null, exportMarkdown = null, view = null) {
  const input = $("#specText");
  const original = input.value;
  const source = session ? session.state.draft :
    (/^\s*[\[{]/.test(original) || !original.trim()
      ? buildSpecMarkdown(state.spec, original, state.traceReport?.rows || []) : original);
  const dialog = document.createElement("dialog");
  dialog.className = "spec-review";
  dialog.innerHTML = `
    <style>
      ${qualitySheetCSS}
      ${coverageCSS}
      .spec-review [hidden] {display:none!important}
      .spec-review header {min-height:0;height:auto;box-shadow:none;padding-bottom:12px}
      .spec-review header button[aria-pressed] {transition:none;background:white;color:#244759}
      .spec-review header button[aria-pressed=true] {background:#155b60;color:white;border-color:#155b60}
      .spec-review header button[data-alert=true][aria-pressed=false] {background:#fff3d6;color:#8a5200;border-color:#d9a521;font-weight:600}
      .spec-review .qr-tools {display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:10px 0;position:sticky;top:0;background:white;z-index:2}
      .spec-review {width:min(1080px,96vw);padding:22px;border:1px solid #c6d4dd;border-radius:16px;color:#193347;background:white;margin:auto;max-height:92vh}
      .spec-review::backdrop {background:#0e223866}
      .spec-review header,.spec-review footer {display:flex;gap:8px;align-items:center;flex-wrap:wrap;background:none;padding:0;position:static}
      .spec-review strong {font-size:18px;margin-right:auto}
      .spec-review [data-summary] {margin:14px 0;padding:12px;background:#eef6fa;border-radius:8px}
      .spec-review .review-grid {display:grid;grid-template-columns:185px minmax(0,1fr);gap:16px;margin-bottom:12px}
      .spec-review nav {display:flex;flex-direction:column;gap:4px}
      .spec-review nav button,.spec-review [data-issues] button {text-align:left;white-space:normal;height:auto;justify-content:start;padding:8px;width:100%;background:#f4f8fa;color:#24586a;border:1px solid transparent;border-radius:6px}
      .spec-review button[data-level=error] {color:#9b3020;background:#fff1ec}
      .spec-review button[data-level=warning] {color:#805114;background:#fff7df}
      .spec-review button:hover {border-color:#348497}
      .spec-review nav button[aria-pressed=true] {border-color:#155b60;box-shadow:inset 4px 0 #155b60;font-weight:700}
      .spec-review nav button[data-level=ok][aria-pressed=true],.spec-review [data-full][aria-pressed=true] {background:#155b60;color:white}
      .spec-review [data-issues] {max-height:24vh;overflow:auto;display:grid;gap:4px;margin-bottom:10px}
      .spec-review textarea {width:100%;height:39vh;min-height:180px;font:14px/1.7 Consolas,monospace;color:#193347;background:white;padding:12px;resize:vertical}
      .spec-review [role=status] {color:#974328;white-space:pre-wrap}
      .spec-review [data-feedback],.spec-review [data-risks] {font-size:13px;line-height:1.7;padding:8px 12px;margin-top:8px;border-radius:8px;background:#f1f6fa;overflow-wrap:anywhere}
      .spec-review [data-risks] {max-height:19vh;overflow:auto}
      .spec-review .qc-delta {display:grid;grid-template-columns:repeat(auto-fit,minmax(108px,1fr));gap:6px;margin-top:6px}
      .spec-review .qc-delta div {background:white;padding:5px 10px;border-radius:6px}
      .spec-review .qc-risk {margin-top:4px;padding:6px 10px;color:#815000;background:#fff5d7;border-left:3px solid #bf861d}
      .spec-review .qc-risk[data-severity=高风险] {background:#fff0ec;color:#9a3321;border-color:#bb3926}
      .spec-review .qc-risk[data-severity=中风险] {background:#ffefdf;color:#934918;border-color:#c85c11}
      @media(max-width:650px){.spec-review .review-grid {grid-template-columns:1fr}.spec-review nav {display:grid;grid-template-columns:repeat(3,1fr)}}
    </style>
    <header><strong>需求规格质量检查</strong><button data-editor aria-pressed="true">章节编辑</button>
    <button data-report aria-pressed="false">质量报告</button><button data-trace aria-pressed="false">原始需求核对</button><button data-check>重新检测</button><button data-close>关闭</button></header>
    <div data-feedback hidden aria-live="polite"></div>
    <div data-risks hidden></div>
    <section class="trace-panel" data-trace-view hidden></section>
    <div data-report-view hidden>
      <div class="qr-tools">导出质量报告
        <button data-format="md">Markdown</button><button data-format="docx">Word</button>
        <button data-format="print">打印 / PDF</button><button data-return>返回编辑</button>
      </div>
      <article class="quality-sheet"></article>
    </div>
    <div data-summary>正在检查…</div>
    <div class="review-grid"><nav aria-label="章节目录"></nav><div>
      <div data-issues></div><textarea aria-label="规格正文" readonly></textarea>
    </div></div><footer></footer><div role="status"></div>`;
  document.body.append(dialog);
  dialog.showModal();
  const el = s => dialog.querySelector(s);
  const box = el("textarea"), status = el("[role=status]");
  let report, text = source.replace(/\r\n?/g, "\n");
  box.value = text;
  const projectId = state.project?.id;
  const footer = el("footer");
  footer.innerHTML = '<button data-full>全文</button><button class="primary" data-save>保存修改</button><span class="hint" data-mode></span>';
  let range = null, saved = text, saving = false;
  box.readOnly = false;
  if (!projectId && !session) footer.insertAdjacentHTML("beforeend",'<span class="hint">未关联项目，仅保留在本页</span>');
  function syncSelection() {
    el("[data-mode]").textContent = range ? "编辑 · "+range.name : "编辑 · 全文";
    el("[data-full]").setAttribute("aria-pressed", String(!range));
    el("nav").querySelectorAll("button").forEach((button,i) => {
      button.setAttribute("aria-pressed", String(range?.name === report.chapters[i].name));
    });
  }
  syncSelection();
  function collect() {
    if (range) text = range.prefix + box.value + range.suffix;
    else text = box.value;
    return text;
  }
  function dirty() { return collect() !== saved; }
  function leave(e) { if(dirty()) { e.preventDefault(); e.returnValue = ""; } }
  window.addEventListener("beforeunload", leave);
  dialog.oncancel = e => { if(saving || (dirty() && !confirm("放弃未保存的修改？"))) e.preventDefault(); };
  function showChapter(c, line) {
    collect();
    // 全文没有章节名。非标题行也没有名称，不能用 undefined 查找切片起点。
    if (!c) {
      range = null;
      box.value = text;
      syncSelection();
      if (line) locate(line);
      else {
        box.focus();
        box.setSelectionRange(0, 0);
        box.scrollTop = 0;
        box.scrollLeft = 0;
      }
      return;
    }
    const lines = text.split("\n");
    const headings = lines.map(s => s.match(/^##\s+(?:[\d.、．]+\s+)?(.+?)\s*$/)?.[1]);
    let start = headings.indexOf(c.name);
    if (start === -1 && !report.legacy) {
      const later = report.chapters.slice(report.chapters.indexOf(c)+1).map(x=>x.name);
      start = headings.findIndex(h => later.includes(h));
      if (start < 0) start = lines.length;
      lines.splice(start,0,"## "+(report.chapters.indexOf(c)+1)+" "+c.name,"");
      text = lines.join("\n");
      el("[data-summary]").textContent = "已插入缺失章节，请补充正文并保存";
    }
    range = null;
    if (start >= 0) {
      let end = lines.findIndex((s,i) => i>start && /^#{1,2}\s/.test(s));
      if (end < 0) end = lines.length;
      range = {name:c.name, prefix:start ? lines.slice(0,start).join("\n")+"\n" : "",
        suffix:end < lines.length ? "\n"+lines.slice(end).join("\n") : ""};
      box.value = lines.slice(start,end).join("\n");
    } else box.value = text;
    syncSelection();
    locate(Math.max(1, (line || start+1) - Math.max(0,start)));
  }
  box.oninput = () => {
    collect();
    el("[data-feedback]").hidden=el("[data-risks]").hidden=true;
    el("[data-summary]").textContent = "正文已修改，请重新检测";
  };
  el("[data-full]").onclick = () => showChapter(null);
  let restoreIndex = null;
  el("[data-save]").onclick = async () => {
    if (saving) return;
    if (!dirty()) {status.textContent="正文没有变化";return;}
    saving = true;
    box.readOnly = true;
    status.textContent = "保存中…";
    try {
      if (state.project?.id !== projectId || (!container && input.value !== original))
        throw new Error("当前项目或正文已变化，请保留修改并重新打开");
      if (!await check()) return;
      if (report.errors && session?.state.phase !== "approved") {
        if (restoreIndex !== null) throw new Error("该版本未通过检查，请先修正阻断问题");
        if (!confirm("检测到 "+report.errors+" 项阻断问题，仍保存为草稿？")) return;
      }
      if (!collect().trim()) throw new Error("正文不能为空");
      let updated, result;
      if (session) {
        updated = await api("/api/workflow-session",{id:session.id,revision:session.revision,action:restoreIndex === null ? "edit-spec" : "restore-spec",index:restoreIndex,draft:text});
        if (updated.stale) throw new Error("会话已更新，请保留修改并重新载入");
        result = {spec_text:updated.state.draft,changes:updated.edit.changes,impact:updated.edit.impact};
        if (!container) result.spec = (await api("/api/spec/parse",{spec_text:result.spec_text})).spec;
        if (container) showWorkflowSession(container,updated);
        else refreshRequirementSessionViews(updated);
      } else {
        result = await api("/api/spec/revise",{before:saved,draft:text});
      }
      if (!container) {
        const {removed,added,changed} = result.changes;
        const manual = [...new Set([...specManual,...added,...changed])].filter(id=>!removed.includes(id));
        if (projectId && !session) {
          clearTimeout(entrySaveTimer);
          await api("/api/project/entry",{project_id:projectId,entry:{...collectEntry(),spec_text:result.spec_text,spec_manual:manual}});
        }
        if (!session && !projectId) recordScratch(saved,result.spec_text);
        input.value = result.spec_text;
        approvedRequirements = updated?.state.phase === "approved" ? {id:updated.id,text:input.value.trim()} : null;
        state.spec = result.spec;
        specManual = manual;
        state.tasks.forEach(t=>{t.source_refs=(t.source_refs||[]).filter(r=>!removed.includes(r.req_id));});
        renderSpec(); updateCounts();
        if (session) scheduleEntrySave();
      }
      dialog.close();
      if (updated?.publish_error) alert(updated.publish_error);
      // 改完才让人看到代价太晚，但比不看到好：这次改动命中哪些任务，说清楚再往下走。
      if (result?.impact && (result.impact.tasks?.length || result.impact.removed?.length)) {
        alert("已保存。本次改动：" + result.impact.summary + "。施工图与相关任务需要重新生成。");
      }
      if (!container && state.tasks.length) await rePlan();
    } catch(e) {status.textContent=e.message;}
    finally {saving=false;box.readOnly=false;restoreIndex=null;}
  };
  function locate(line) {
    const lines = box.value.split("\n");
    const offset = line > 1 ? lines.slice(0, line-1).join("\n").length + 1 : 0;
    box.focus();
    box.setSelectionRange(offset, offset + (lines[line-1] || "").length);
    box.scrollTop = Math.max(0, (line-3)*parseFloat(getComputedStyle(box).lineHeight));
  }
  const detail = i => [i.level === "error" ? "✕ 阻断" : "△ 建议", i.chapter, i.req_id,
    i.line && "第"+i.line+"行", i.reason, i.advice].filter(Boolean).join(" · ");
  let checkedText = null, generation = 0;
  function setView(preview,tracking=false) {
    status.textContent = "";
    trace.hidden=!tracking;
    el("[data-risks]").hidden=tracking||checkedText!==collect();
    el("[data-feedback]").hidden=true;
    el("[data-trace]").setAttribute("aria-pressed",String(tracking));
    el("[data-report-view]").hidden = !preview;
    el("[data-summary]").hidden = el(".review-grid").hidden = footer.hidden = preview||tracking;
    el("[data-report]").setAttribute("aria-pressed",String(preview));
    el("[data-editor]").setAttribute("aria-pressed",String(!preview&&!tracking));
    dialog.scrollTop = 0;
  }
  function jump(index) {
    if (collect() !== checkedText) {
      status.textContent = "正文已修改，请重新检测后定位。";
      return;
    }
    const item = report.issues[index];
    setView(false);
    showChapter(report.chapters.find(c=>c.name===item.chapter),item.line);
  }
  el("[data-risks]").onclick=async e=>{
    if(e.target.closest("[data-help]")) return traceHelp(dialog);
    if(e.target.closest("[data-now]")) return openTrace("待处理");
    if (!e.target.closest("[data-risk-diff]") || !report?.baseline) return;
    if (checkedText!==collect()) {status.textContent="正文已修改，请重新检测";return;}
    const base=report.baseline, after=checkedText;
    const view=document.createElement("dialog");
    view.className="spec-review";
    view.innerHTML='<style>'+specComparisonCSS+'</style><header><strong>变化详情</strong><button>返回</button></header><div class="version-body">正在对比…</div>';
    dialog.append(view);
    view.querySelector("button").onclick=()=>view.close();
    view.onclose=()=>view.remove();
    view.showModal();
    const root=view.querySelector(".version-body");
    try {
      const result=await api("/api/spec/compare",{before:base.text,after});
      if (view.open) renderSpecComparison(root,result,base.source+" · "+base.version,after!==saved);
    } catch(err) {root.textContent=err.message;}
  };
  const trace=el("[data-trace-view]");
  const scratchIdea=session||projectId?"":($("#ideaText")?.value||"");
  const scratchKey=scratchIdea;
  const traceContext=()=>session?{id:session.id}:projectId?{project_id:projectId}:
    {saved_text:saved,idea_text:scratchIdea,scratch_store:scratchCoverage.get(scratchKey),
     previous_text:scratchVersions.at(-1)?.text===saved?scratchVersions.at(-2)?.text:null};
  function drawTrace(filter="全部",query="") {
    traceList(trace,report.coverage,filter,query,!projectId&&!session);
  }
  async function openTrace(filter) {
    if (await check()) {
      setView(false,true);
      drawTrace(filter);
    }
  }
  el("[data-trace]").onclick=()=>openTrace("全部");
  trace._onBulk=ids=>bulkReview(ids);
  async function bulkReview(ids) {
    const c=report.coverage;
    const rows=c.rows.filter(r=>ids.includes(r.source_id));
    if(!rows.length) return;
    const modal=traceModal(dialog,"批量处理原始需求",
      `<div class="trace-card">已选 ${rows.length} 条：<br>${rows.map(r=>esc(r.source)).join("<br>")}</div>
      <div><label class="trace-choice"><input type="radio" name="bulk" value="本期不涉及" checked>本期都不做（必须写原因）</label>
      <label class="trace-choice"><input type="radio" name="bulk" value="人工关联">都归到同一条需求</label>
      <label class="trace-choice"><input type="radio" name="bulk" value="无需关联">都是背景说明或标题</label></div>
      <label>归到哪条需求<select class="trace-reason" data-target>${c.targets.map(t=>`<option value="${esc(t.id)}">${esc(t.id)} · ${esc(t.text.slice(0,40))}</option>`).join("")}</select></label>
      <label>处理说明<input class="trace-reason" data-reason maxlength="1000" placeholder="本期不涉及时必填"></label>
      <div role="alert"></div>
      <div class="trace-bar"><button class="primary" data-commit>一次写入 ${rows.length} 条</button><button data-dismiss>取消</button></div>`);
    const q=s=>modal.querySelector(s), error=q("[role=alert]"), target=q("[data-target]"), reason=q("[data-reason]");
    target.disabled=true;
    modal.onchange=e=>{ if(e.target.name==="bulk") target.disabled=e.target.value!=="人工关联"; };
    q("[data-dismiss]").onclick=()=>modal.close();
    if(dirty()) error.textContent="正文尚未保存，请先保存正文再批量处理。";
    let busy=false;
    q("[data-commit]").onclick=async()=>{
      if(busy) return;
      if(dirty()||checkedText!==collect()){error.textContent="请先保存正文并重新检测，当前编辑内容已保留。";return;}
      const mode=q("input[name=bulk]:checked").value, note=reason.value.trim();
      if(mode==="本期不涉及"&&!note){error.textContent="请填写本期不做的原因。";return;}
      if(mode==="人工关联"&&!target.value){error.textContent="没有可选的需求编号。";return;}
      busy=true;
      try {
        const result=await api("/api/spec/coverage/batch",{...traceContext(),spec_text:checkedText,
          spec_version:report.version,revision:c.revision,
          items:rows.map(r=>({source_id:r.source_id,status:mode,
            requirement_ids:mode==="人工关联"?[target.value]:[],reason:note}))});
        if(!result.ok) throw new Error(result.error||"保存失败");
        if(result.scratch_store) scratchCoverage.set(scratchKey,result.scratch_store);
        coverageSaved=true;
        modal.close(); checkedText=null;
        if(trace._picked instanceof Set) trace._picked.clear();
        if(await check()) drawTrace("待处理");
      }catch(e){error.textContent=e.message;}
      finally{busy=false;}
    };
  }
  trace.onclick=e=>{
    if(e.target.closest("[data-help]")) return traceHelp(dialog);
    const action=e.target.closest("[data-review]");
    if(action) reviewSource(report.coverage.rows[Number(action.dataset.review)]);
  };
  async function reviewSource(row) {
    const current=report;
    const c=current.coverage;
    const options=new Map(c.targets.map(t=>[t.id,t]));
    const actions=["人工关联","待补充","本期不涉及","无需关联"];
    const labels=["已包含在现有需求中","需求尚未补充，前往编辑","本期暂不涉及该需求","背景说明或标题，无需关联"];
    const initial=row.manual&&actions.includes(row.status)?row.status:"人工关联";
    const previous=row.ids.map(id=>{
      const t=options.get(id);
      if(row.missing.includes(id)) return `<p>${esc(id)} · 已删除或编号冲突，请重新选择。原内容：${esc(row.originals[id])}</p>`;
      const old=row.changed.includes(id)?(row.originals[id]&&row.originals[id]!==t?.text?
        `原内容：${esc(row.originals[id])}<br>当前内容：`:"请核对原始需求与当前内容的约束差异："):"";
      return `<p>${esc(id)} · ${old}${esc(t?.text)}</p>`;
    }).join("");
    const modal=traceModal(dialog,"原始需求核对",`<div class="trace-card"><b>${esc(row.status)}</b>　${esc(row.source)}
      ${previous}${row.confirmed_at?`<small>上次确认 ${esc(row.confirmed_at)}</small>`:""}</div>
      <div>${actions.map((a,i)=>`<label class="trace-choice"><input type="radio" name="action" value="${a}" ${a===initial?"checked":""}>${labels[i]}</label>`).join("")}</div>
      <div data-pick><div class="trace-bar"><input type="search" aria-label="搜索规格需求" placeholder="按编号、内容或模块搜索"><span data-count></span></div>
        <div class="trace-options"></div><small>仅可选择有唯一显式编号的需求，推荐项需自行勾选。</small></div>
      <label>处理说明<input class="trace-reason" maxlength="1000" placeholder="本期不涉及时必填"></label>
      <div role="alert"></div>
      <div class="trace-bar"><button class="primary" data-commit>确认并保存</button>
      ${row.manual?'<button data-reset>撤销确认</button>':""}
      <button data-edit>前往编辑</button><button data-log>查看历史版本</button><button data-dismiss>取消</button></div>`);
    const q=s=>modal.querySelector(s), error=q("[role=alert]");
    if(row.status==="待复核") q("[data-commit]").textContent="确认仍然适用";
    q(".trace-reason").value=row.manual?row.reason:"";
    const selected=new Set(row.ids.filter(id=>options.has(id)));
    const search=q("input[type=search]");
    let hints=[];
    function draw() {
      const query=search.value.trim().toLowerCase();
      const ranked=new Map(hints.map(h=>[h.id,h]));
      const sorted=new Set([...ranked.keys(),...options.keys()]);
      q(".trace-options").innerHTML=[...sorted].map(id=>{
        const t=options.get(id), hint=ranked.get(id);
        if(!t||![id,t.text,t.module].join(" ").toLowerCase().includes(query)) return "";
        return `<label class="trace-choice"><input type="checkbox" value="${esc(id)}" ${selected.has(id)?"checked":""}>
          <span>${esc(id)} · ${esc(t.module)}　${esc(t.text)}
          ${hint?`<small>推荐依据：${esc(hint.reason)}　${esc(hint.warning)}</small>`:""}</span></label>`;
      }).join("")||"没有可选需求，请检查编号或调整搜索词。";
      q("[data-count]").textContent="已选 "+selected.size+" 条";
    }
    const action=()=>q("input[name=action]:checked").value;
    modal.onchange=e=>{
      if(e.target.type==="checkbox"){
        if(e.target.checked) selected.add(e.target.value); else selected.delete(e.target.value);
        q("[data-count]").textContent="已选 "+selected.size+" 条";
      }
      q("[data-pick]").hidden=action()!=="人工关联";
      q("[data-commit]").textContent="确认并保存";
    };
    q("[data-pick]").hidden=initial!=="人工关联";
    search.oninput=draw;
    draw();
    q("[data-dismiss]").onclick=()=>modal.close();
    function edit() {
      modal.close();setView(false);
      const target=options.get(row.ids.find(id=>options.has(id)));
      showChapter(null,target?.line);
    }
    q("[data-edit]").onclick=edit;
    q("[data-log]").hidden=el("[data-history]").hidden;
    q("[data-log]").onclick=()=>{modal.close();el("[data-history]").click();};
    if(dirty()) error.textContent="正文尚未保存。可预览和勾选，请先保存正文再确认。";
    let pending=false;
    async function submit(reset) {
      if(pending) return;
      if(dirty()||checkedText!==collect()) {error.textContent="请先保存正文并重新检测，当前编辑内容已保留。";return;}
      const reason=q(".trace-reason").value.trim(), choice=action();
      if(!reset&&choice==="人工关联"&&!selected.size) {error.textContent="请至少选择一条需求。";return;}
      if(!reset&&choice==="本期不涉及"&&!reason) {error.textContent="请填写本期不涉及的原因。";return;}
      if(reset&&!confirm("撤销本条人工处理并恢复自动判断？")) return;
      pending=true;
      try {
        const result=await api("/api/spec/coverage/"+(reset?"reset":"confirm"),{
          ...traceContext(),spec_text:checkedText,spec_version:current.version,revision:c.revision,
          source_id:row.source_id,status:choice,requirement_ids:[...selected],reason});
        if(!result.ok) throw new Error(result.error||"保存失败");
        if(result.scratch_store) scratchCoverage.set(scratchKey,result.scratch_store);
        coverageSaved=true;
        modal.close();
        checkedText=null;
        if(await check() && !reset && choice==="待补充") edit();
      }catch(e){error.textContent=e.message;}
      finally{pending=false;}
    }
    q("[data-commit]").onclick=()=>submit(false);
    if(q("[data-reset]")) q("[data-reset]").onclick=()=>submit(true);
    try {
      const data=await api("/api/spec/coverage",{...traceContext(),spec_text:checkedText,source_id:row.source_id});
      if(modal.open && data.spec_version===current.version) {hints=data.suggestions||[];draw();}
    }catch(e){error.textContent="暂时无法推荐，可手动搜索。"+e.message;}
  }
  async function check(includeReport=false, manual=false) {
    const request = ++generation;
    const hasScratch = scratchVersions.at(-1)?.text === saved;
    el("[data-history]").hidden = !(session || projectId || hasScratch);
    collect();
    status.textContent = "";
    try {
      const checked = text;
      const context = traceContext();
      const data = await api("/api/spec/quality", {spec_text:checked,
        ...context,include_baseline:true,
        project_name:session && session.project_id !== projectId ? "" : state.project?.name,
        include_report:includeReport, require_template:session ? !!session.state.template_required : true});
      if (request !== generation || !dialog.open) return false;
      if (checked !== collect()) {status.textContent="正文已变化，请重新检测";return false;}
      if (!data.report?.coverage?.targets || (includeReport && !data.report.formats))
        throw new Error("质量报告服务版本过旧，请重启项目服务并刷新页面。");
      const previous=report;
      checkedText = checked;
      report = data.report;
      const feedback=el("[data-feedback]");
      if (manual) {
        feedback.innerHTML=recheckFeedback(previous,report);
        feedback.hidden=false;
        dialog.scrollTop=0;
      } else if (previous?.version!==report.version) feedback.hidden=true;
      el("[data-risks]").innerHTML=riskFeedback(report);
      el("[data-risks]").hidden=trace.hidden===false;
      const traceButton = el("[data-trace]");
      // 有待处理原话时把按钮点亮：审批会被它拦住，入口就得自己会喊人。
      // 用 setAttribute 而不是 dataset/title，前端交互测试的 DOM 替身只实现了 setAttribute。
      const tracePending = Number(report.coverage.pending || 0);
      traceButton.textContent = "原始需求核对" + (tracePending ? " (" + tracePending + ")" : "");
      traceButton.setAttribute("data-alert", tracePending ? "true" : "false");
      traceButton.setAttribute("title", tracePending
        ? "还有 " + tracePending + " 句原话没落到任何需求上，处理完才能审批"
        : "查看原话与需求的对应关系");
      if(trace.hidden===false) drawTrace(trace.querySelector("select")?.value,trace.querySelector("input")?.value);
      if (includeReport) el(".quality-sheet").innerHTML = qualitySheet(report);
      el("[data-summary]").textContent = (report.legacy ? "旧格式兼容模式 · " : "") +
        "章节完整度 "+report.complete+"/9　需求 "+report.total+" 条　阻断 "+report.errors+" 项　建议 "+report.warnings+" 项" +
        // 全部核完时给一句明确的收尾指令，否则用户不知道"关掉之后该干什么"。
        (report.coverage.available && !report.coverage.pending
          ? "　✓ 原始需求已全部核对完，关掉本窗口回到会话继续审批即可" : "");
      const labels = {ok:"✓ 正常", warning:"△ 建议", error:"✕ 错误", legacy:"— 旧版"};
      el("nav").innerHTML = report.chapters.map((c,i) => '<button data-level="'+c.status+'">'+
        (i+1)+'. '+esc(c.name)+'　'+labels[c.status]+'</button>').join("");
      el("nav").querySelectorAll("button").forEach((b,i) => b.onclick = () => showChapter(report.chapters[i]));
      syncSelection();
      el("[data-issues]").innerHTML = report.issues.map(i => '<button data-level="'+i.level+'">'+esc(detail(i))+'</button>').join("");
      el("[data-issues]").querySelectorAll("button").forEach((b,i) => b.onclick = () => jump(i));
      return true;
    } catch(e) { status.textContent = e.message; return false; }
  }
  el("[data-check]").onclick = () => check(!el("[data-report-view]").hidden,true);
  el("[data-report]").onclick = async () => {
    if (await check(true)) setView(true);
  };
  el("[data-editor]").onclick = el("[data-return]").onclick = () => setView(false);
  el(".quality-sheet").onclick = e => {
    const button=e.target.closest("[data-jump]");
    if (button) jump(Number(button.dataset.jump));
  };
  dialog.querySelectorAll("[data-format]").forEach(b => b.onclick = () => {
    if (checkedText!==collect() || !report?.formats) {
      status.textContent="正文已变化，请重新检测后导出。";
      return;
    }
    try { exportQualityReport(report,b.dataset.format); }
    catch(e) { status.textContent=e.message; }
  });
  el("[data-close]").onclick = () => { if (!saving && (!dirty() || confirm("放弃未保存的修改？"))) dialog.close(); };
  dialog.onclose = () => {
    window.removeEventListener("beforeunload",leave);
    dialog.remove();
    if (coverageSaved) {
      coverageSaved = false;
      // 页面上那句「还有 N 句没落到需求上」不会自己消失，处理完还留着
      // 就等于告诉用户"没生效"。清掉，回会话里再点一次方案即可。
      try {
        document.querySelectorAll("[data-workflow-error]").forEach(node => { node.textContent = ""; });
      } catch (_) {}
    }
  };
  footer.insertAdjacentHTML("beforeend", `
    <button data-history hidden>版本记录</button>
    <span class="hint">导出规格正文</span><button data-file="md">Markdown</button><button data-file="docx">Word</button>
    <button data-file="print">打印 / PDF</button>`);
  el("[data-history]").onclick = async () => {
    try {
      const versions = session || projectId
        ? (await api("/api/spec/history",session ? {id:session.id} : {project_id:projectId})).versions
        : scratchVersions;
      if (!versions.length) { status.textContent="暂无已保存的版本"; return; }
      const history = document.createElement("dialog");
      history.className="spec-review";
      history.innerHTML = '<style>'+specComparisonCSS+'</style><header><strong>版本记录</strong><select aria-label="选择版本"></select><button data-view>查看</button><button data-compare>与当前正文对比</button><button data-restore>恢复为新版本</button><button data-back>返回</button></header><div class="version-body"></div>';
      dialog.append(history);
      const pick=history.querySelector("select"), preview=history.querySelector(".version-body");
      let request=0;
      versions.forEach((v,i)=>pick.add(new Option("V"+(i+1)+" · "+v.at,i)));
      pick.selectedIndex=Math.max(0,versions.length-2);
      const chosen=()=>versions[pick.selectedIndex].text;
      pick.onchange=history.querySelector("[data-view]").onclick=()=>{
        ++request;
        history.querySelector("strong").textContent="版本记录";
        const pre=document.createElement("pre");
        pre.textContent=chosen();
        preview.replaceChildren(pre);
        preview.scrollTop=0;
      };
      history.querySelector("[data-compare]").onclick=async()=>{
        const token=++request, after=collect();
        history.querySelector("strong").textContent="版本对比";
        preview.textContent="正在对比…";
        try {
          const result=await api("/api/spec/compare",{before:chosen(),after});
          if (token!==request || !history.open) return;
          renderSpecComparison(preview,result,pick.selectedOptions[0].text,after!==saved);
          preview.scrollTop=0;
        } catch(e) {if(token===request) preview.textContent=e.message;}
      };
      history.querySelector("[data-restore]").onclick=async()=>{
        ++request;
        if (dirty()) { preview.textContent="请先保存或放弃当前修改，再恢复历史版本。";return; }
        if (chosen().trim()===saved.trim()) {preview.textContent="已是当前版本";return;}
        if (!confirm("恢复所选内容并保存为新版本？原有历史将保留。")) return;
        restoreIndex=pick.selectedIndex;
        range=null;
        box.value=chosen();
        history.close();
        await el("[data-save]").onclick();
        if (dialog.open) {box.value=text=saved;range=null;syncSelection();}
      };
      history.querySelector("[data-back]").onclick=()=>history.close();
      history.onclose=()=>history.remove();
      history.showModal();pick.onchange();
    } catch(e) {status.textContent=e.message;}
  };
  dialog.querySelectorAll("[data-file]").forEach(button=>button.onclick=async()=>{
    if (!await check()) return;
    const approved = session?.state.phase==="approved" && !dirty() && !report.errors;
    const version = (approved ? "已批准" : "草稿") + " · " +
      (!dirty() && session?.state.spec_version?.slice(0,12) || report.version);
    const name = "需求规格说明书_"+mdSafeName(text.split("\n")[0].replace(/^#\s*(需求规格说明书\s*·\s*)?/,"").slice(0,60),"spec");
    const format = button.dataset.file;
    if (!confirm(el("[data-summary]").textContent+"\n将按「"+version+"」导出，继续吗？")) return;
    try {
      const output = report.export_text;
      if (format==="md") {
        if(exportMarkdown) exportMarkdown(output,version);
        else downloadTextFile(name+".md","> "+version+"\n\n"+output);
      } else if (format==="docx") {
        const res=await fetch(API_BASE+"/api/spec/docx",{method:"POST",headers:{"Content-Type":"application/json"},
          body:JSON.stringify({spec_text:output,version})});
        if(!res.ok) throw new Error((await res.json()).error);
        const link=document.createElement("a");
        link.href=URL.createObjectURL(await res.blob());link.download=name+".docx";link.click();
        setTimeout(()=>URL.revokeObjectURL(link.href),30000);
      } else printSpecDocument(output,version);
    } catch(e) { status.textContent=e.message; }
  });
  await check();
  // 从审批报错直接跳进来时，别让人再找一次按钮：直接切到核对视图。
  if (view === "trace") {
    try { setView(false, true); drawTrace("全部"); } catch (_) {}
  }
}

// 报告预览与打印共用结构，动态内容只按文本插入。
const qualitySheetCSS = `
.quality-sheet {color:#213d50;font:14px/1.6 "Microsoft YaHei",sans-serif;overflow-wrap:anywhere}
.quality-sheet h2 {font-size:20px;margin:18px 0 8px}
.quality-sheet h3 {font-size:16px;margin:24px 0 10px;border-left:4px solid #257479;padding-left:10px}
.quality-sheet h4 {font-size:14px;margin:14px 0 6px}
.quality-sheet .qr-meta {display:flex;gap:6px 24px;flex-wrap:wrap;color:#496273}
.quality-sheet .qr-result {border-radius:6px;background:#e8f6ef;color:#106749;font-weight:bold;padding:10px 14px;margin-top:10px}
.quality-sheet [data-tone=error] {color:#a13023;background:#fff0eb}
.quality-sheet [data-tone=warning] {color:#89530c;background:#fff6d8}
.quality-sheet [data-tone=ok] {color:#08694a;background:#e8f6ef}
.quality-sheet .qr-cards {display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}
.quality-sheet .qr-cards div {border:1px solid #d9e5eb;border-radius:10px;padding:12px}
.quality-sheet .qr-cards b {display:block;font-size:20px}
.quality-sheet table {width:100%;min-width:0;table-layout:fixed;border-collapse:collapse;margin:0 0 12px;font-size:13px}
.quality-sheet th,.quality-sheet td {border:1px solid #d8e3e9;padding:7px 10px;white-space:normal;text-align:left;position:static;overflow-wrap:anywhere;color:inherit}
.quality-sheet th {background:#edf4f7;font-weight:600}
.quality-sheet tr:nth-child(even) {background:#f8fbfc}
.quality-sheet .qr-chart td:not(:first-child) {text-align:right;font-variant-numeric:tabular-nums}
.quality-sheet .qr-chart i {display:block;height:5px;background:#258386;border-radius:4px;margin-top:4px}
.quality-sheet .qr-issue {border-radius:8px;padding:8px 12px;margin:12px 0}
.quality-sheet .qr-issue h4 {margin:0 0 8px}
.quality-sheet .qr-issue table {background:white;color:#213d50}
.quality-sheet .qr-issue th:first-child {width:24%}
.quality-sheet .qr-issue button {margin-left:12px}
@media(max-width:650px){.quality-sheet .qr-cards{grid-template-columns:1fr 1fr}.quality-sheet td,.quality-sheet th{padding:5px 3px;font-size:12px}}
@media print {
  @page {size:A4;margin:17mm;@bottom-center{content:counter(page)}}
  .quality-sheet {print-color-adjust:exact;-webkit-print-color-adjust:exact}
  .quality-sheet button {display:none}
  .quality-sheet h2,.quality-sheet h3,.quality-sheet h4 {break-after:avoid}
  .quality-sheet tr,.quality-sheet .qr-issue,.qr-cards {break-inside:avoid}
  .quality-sheet thead {display:table-header-group}
}`;

function qualitySheet(report) {
  const doc = report.formats.document;
  const tone = report.errors ? "error" : report.warnings || report.risk_count || report.coverage.pending ? "warning" : "ok";
  function block(b) {
    if (b.text) return '<p>'+esc(b.text)+'</p>';
    if (b.cards) return '<div class="qr-cards">'+b.headers.map((label,i)=>
      '<div>'+esc(label)+'<b>'+esc(b.rows[0][i])+'</b></div>').join("")+'</div>';
    const heading = b.chart ? '<h4>'+esc(b.headers[0])+'分布</h4>' :
      b.heading ? '<h4>'+esc(b.heading)+'</h4>' : '';
    const head = b.headers.map(label=>'<th scope="col">'+esc(label)+'</th>').join("");
    const rows = b.rows.map((row,n)=>'<tr>'+row.map((v,j)=>{
      const percent = b.chart && j===2 && n<b.rows.length-1 ? parseFloat(v) : 0;
      const bar = percent ? '<i style="width:'+Math.min(100,percent)+'%"></i>' : '';
      const color = j===4 && ({'通过':'ok','未通过':'error','建议优化':'warning','存在变更风险':'warning','待确认':'warning'})[v];
      return '<td'+(color ? ' data-tone="'+color+'"' : '')+'>'+esc(v)+bar+'</td>';
    }).join("")+'</tr>').join("");
    const table = '<table class="'+(b.chart?'qr-chart':'')+'"><thead><tr>'+head+
      '</tr></thead><tbody>'+rows+'</tbody></table>';
    if (b.issue===undefined) return heading+table;
    return '<div class="qr-issue" data-tone="'+esc(b.level)+'"><h4>'+esc(b.heading)+
      '<button data-jump="'+b.issue+'">定位原文</button></h4>'+table+'</div>';
  }
  return '<h2>'+esc(doc.title)+'</h2><div class="qr-meta">'+doc.info.slice(0,-1).map(([k,v])=>
    '<span>'+esc(k)+'　'+esc(v)+'</span>').join("")+'</div><div class="qr-result" data-tone="'+tone+'">'+
    esc(report.conclusion)+'</div>'+doc.sections.map(([title,blocks])=>'<h3>'+esc(title)+'</h3>'+
    blocks.map(block).join("")).join("");
}

function exportQualityReport(report, format) {
  const name = "需求规格质量报告_"+mdSafeName(report.metadata.project_name.slice(0,45),"spec")+"_"+report.version;
  if (format==="md") return downloadTextFile(name+".md",report.formats.markdown);
  if (format==="docx") {
    const bytes=Uint8Array.from(atob(report.formats.docx), c=>c.charCodeAt(0));
    const link=document.createElement("a");
    link.href=URL.createObjectURL(new Blob([bytes],{type:"application/vnd.openxmlformats-officedocument.wordprocessingml.document"}));
    link.download=name+".docx";link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),30000);
    return;
  }
  const win=window.open("","_blank");
  if(!win) throw new Error("请允许本页打开打印窗口");
  win.document.write('<!doctype html><meta charset="utf-8"><title>'+esc(name)+'</title><style>'+
    qualitySheetCSS+'</style><main class="quality-sheet">'+qualitySheet(report)+'</main>');
  win.document.close();
  win.focus();win.print();
}

function printSpecDocument(text, version) {
  const win=window.open("","_blank");
  if(!win) throw new Error("请允许本页打开打印窗口");
  const lines=text.split("\n").filter(l=>!l.startsWith("<!-- req-high-water:"));
  const title=lines[0]?.startsWith("# ") ? lines.shift().slice(2) : "需求规格说明书";
  const toc=lines.filter(l=>l.startsWith("## ")).map(l=>"<p>"+esc(l.slice(3))+"</p>").join("");
  win.document.write('<!doctype html><meta charset="utf-8"><title>'+esc(title)+'</title><style>'+
    '@page{size:A4;margin:22mm;@bottom-center{content:counter(page)}}body{font:12pt/1.6 serif;overflow-wrap:anywhere}'+
    'section{break-after:page}h2,h3{break-after:avoid}p{white-space:pre-wrap;margin:0 0 6pt}</style>'+
    '<section><h1>'+esc(title)+'</h1><p>'+esc(version)+'</p></section><section><h2>目录</h2>'+ (toc||"规格正文") +'</section>'+
    lines.map(l=>l.startsWith("## ")?'<h2>'+esc(l.slice(3))+'</h2>':l.startsWith("### ")?'<h3>'+esc(l.slice(4))+'</h3>':'<p>'+esc(l)+'</p>').join(""));
  win.document.close();
  win.focus();win.print();
}
