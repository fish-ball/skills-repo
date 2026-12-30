"use strict";

import { getActor } from "../core/actor.js";
import { api, isAbort } from "../core/api.js";
import { defectChip } from "../core/defect-flow.js";
import { renderMarkdown } from "../core/markdown.js";
import { $, $$, chip, esc, fmt, loading, render, toast } from "../core/ui.js";

const REQ_ID_RE = /^REQ-\d{4}$/;
const DETAIL_TABS = ["requirement", "plan", "tasks", "uat", "defects", "events"];
const DEFAULT_TAB = "requirement";

function normalizeTab(value) {
  return DETAIL_TABS.includes(value) ? value : DEFAULT_TAB;
}

function snapshotForm() {
  const values = {};
  $$("#view input[id], #view select[id], #view textarea[id]").forEach((element) => {
    values[element.id] = element.value;
  });
  return values;
}

function restoreForm(values) {
  if (!values) return;
  Object.entries(values).forEach(([id, value]) => {
    const element = document.getElementById(id);
    if (element && element.value !== value) element.value = value;
  });
}

function activePanel() {
  return $(".tab-panel:not(.hidden)");
}

function panelScrollTop() {
  return activePanel()?.scrollTop || 0;
}

function restorePanelScroll(top) {
  const panel = activePanel();
  if (panel && top) panel.scrollTop = top;
}

export async function renderRequirementDetail(ctx) {
  const id = ctx.params.id;
  if (!REQ_ID_RE.test(id)) {
    render(`
      <div class="error-box">
        需求 ID 格式非法：${esc(id)}
        <div class="mt"><a class="btn btn-ghost" href="#/requirements">← 返回需求列表</a></div>
      </div>
    `);
    return;
  }

  let state = {
    data: null,
    requirementDoc: null,
    planDoc: null,
    reports: [],
    docsLoaded: { requirement: false, plan: false },
  };
  let activeTab = normalizeTab(ctx.params.tab);
  let destroyed = false;
  // Report viewer state, kept across in-place refreshes: { run, caseId, log }.
  let viewer = null;

  // 文档按页签懒加载：首屏只取详情与报告索引，避免一次拉两份大 Markdown。
  const fetchCore = (signal) => Promise.all([
    api(`/requirements/${encodeURIComponent(id)}`, { signal }),
    api(`/requirements/${encodeURIComponent(id)}/uat-reports`, { signal }),
  ]).then(([data, reports]) => ({
    data,
    reports,
    requirementDoc: null,
    planDoc: null,
    docsLoaded: { requirement: false, plan: false },
  }));

  async function ensureDoc(name, signal = ctx.signal) {
    if (name !== "requirement" && name !== "plan") return false;
    if (state.docsLoaded?.[name]) return false;
    try {
      const doc = await api(`/requirements/${encodeURIComponent(id)}/docs/${name}`, { signal });
      if (destroyed || signal.aborted) return false;
      if (name === "requirement") state.requirementDoc = doc;
      else state.planDoc = doc;
      state.docsLoaded = { ...(state.docsLoaded || {}), [name]: true };
      return true;
    } catch (error) {
      if (isAbort(error)) return false;
      state.docsLoaded = { ...(state.docsLoaded || {}), [name]: true };
      toast(`文档加载失败：${error.message}`, "bad");
      return true;
    }
  }

  function paint({ formState = null, scrollTop = 0 } = {}) {
    renderDetail(state.data, id, state.requirementDoc, state.planDoc, state.reports, activeTab);
    restoreForm(formState);
    restorePanelScroll(scrollTop);
    if (viewer && activeTab === "uat") return showReport(viewer, { scroll: false });
    return null;
  }

  // Open a uat-run report in the modal. With `caseId` the case's own report
  // (UAT-xxxx.md) is shown; without it the run index (report.md) is shown.
  async function showReport(target, { scroll = true } = {}) {
    const modal = $("#uat-report-modal");
    if (!modal) return;
    const caseId = target.caseId || null;
    const file = target.file || (caseId ? `${caseId}.md` : "report.md");
    viewer = { run: target.run, caseId, log: target.log || null, file };
    const entry = (state.reports || []).find((item) => item.run === viewer.run);
    const body = $("#uat-report-body");
    const logsBox = $("#uat-report-logs");
    modal.classList.remove("hidden");
    $("#uat-report-run").textContent = caseId ? `${viewer.run} / ${caseId}` : viewer.run;
    $("#uat-report-meta").textContent = `${entry?.actor || ""} · ${entry?.result || ""}`;
    $("#uat-log-view").innerHTML = "";
    logsBox.innerHTML = "";
    body.innerHTML = '<p class="loading">加载报告…</p>';
    try {
      const report = await api(
        `/requirements/${encodeURIComponent(id)}/uat-reports/${encodeURIComponent(viewer.run)}/${encodeURIComponent(file)}`,
        { signal: ctx.signal },
      );
      if (!viewer || viewer.run !== target.run || viewer.file !== file) return;
      const logs = (entry?.files || []).filter(
        (name) => name.endsWith(".log") && (!caseId || name.startsWith(`${caseId}-`)),
      );
      logsBox.innerHTML = logs.length
        ? `<span class="muted">完整日志</span>${logs.map((name) => `<button class="chip chip-btn${viewer.log === name ? " active" : ""}" type="button" data-action="open-log" data-run="${esc(viewer.run)}" data-log="${esc(name)}">${esc(name)}</button>`).join("")}`
        : "";
      body.innerHTML = renderMarkdown(report.content);
      // 索引里的逐条报告链接（渲染后 href 为 #，以链接文字为准）。
      body.onclick = (event) => {
        const link = event.target.closest("a");
        const label = (link?.textContent || "").trim();
        if (link?.getAttribute("href") !== "#" || !/^UAT-\d{4}\.md$/.test(label)) return;
        event.preventDefault();
        showReport({ run: viewer?.run || target.run, caseId: label.slice(0, 8), file: label });
      };
      if (viewer.log) await showLog(viewer.run, viewer.log);
      if (scroll && caseId && file === "report.md") {
        const heading = $$("#uat-report-body h2").find((node) => node.textContent.startsWith(caseId));
        const scroller = $("#uat-report-modal .modal-body");
        if (heading && scroller) scroller.scrollTop = Math.max(heading.offsetTop - 8, 0);
      }
    } catch (error) {
      if (isAbort(error)) return;
      // 旧运行没有逐条报告：退回索引并定位到该用例章节。
      if (file !== "report.md" && /404|不存在/.test(error.message)) {
        await showReport({ ...target, file: "report.md" }, { scroll });
        return;
      }
      body.innerHTML = `<div class="error-box">${esc(error.message)}</div>`;
    }
  }

  function closeReport() {
    viewer = null;
    $("#uat-report-modal")?.classList.add("hidden");
  }

  async function showLog(run, name) {
    const box = $("#uat-log-view");
    if (!box) return;
    if (viewer) viewer.log = name;
    $$("#uat-report-logs [data-action='open-log']").forEach((node) => {
      node.classList.toggle("active", node.dataset.log === name);
    });
    box.innerHTML = '<p class="loading">加载日志…</p>';
    try {
      const file = await api(
        `/requirements/${encodeURIComponent(id)}/uat-reports/${encodeURIComponent(run)}/${encodeURIComponent(name)}`,
        { signal: ctx.signal },
      );
      box.innerHTML = `<div class="muted mono">${esc(file.path)}${file.truncated ? "（已截断）" : ""}</div><pre class="log-view">${esc(file.content)}</pre>`;
      const scroller = $("#uat-report-modal .modal-body");
      if (scroller) scroller.scrollTop = 0;
    } catch (error) {
      if (isAbort(error)) return;
      box.innerHTML = `<div class="error-box">${esc(error.message)}</div>`;
    }
  }

  loading("加载需求详情…");
  state = await fetchCore(ctx.signal);
  if (!ctx.isCurrent()) return;
  paint();
  if ((activeTab === "requirement" || activeTab === "plan")
    && (await ensureDoc(activeTab, ctx.signal))
    && !destroyed && ctx.isCurrent()) {
    paint();
  }

  // Refresh data in place: no loading placeholder, keep the active tab, the
  // panel scroll offset, and any not-yet-submitted form values.
  async function refresh() {
    if (destroyed || ctx.signal.aborted) return;
    const formState = snapshotForm();
    const scrollTop = panelScrollTop();
    const next = await fetchCore(ctx.signal);
    if (destroyed || ctx.signal.aborted) return;
    state = next;
    if (activeTab === "requirement" || activeTab === "plan") {
      await ensureDoc(activeTab, ctx.signal);
    }
    if (destroyed || ctx.signal.aborted) return;
    paint({ formState, scrollTop });
  }

  const view = $("#view");
  const onClick = async (event) => {
    const target = event.target.closest("[data-action]");
    if (!target) return;
    const action = actionOf(target);
    if (action === "open-report") {
      await showReport({ run: target.dataset.run, caseId: target.dataset.case || null });
      return;
    }
    if (action === "open-log") {
      await showLog(target.dataset.run, target.dataset.log);
      return;
    }
    if (action === "close-report") {
      closeReport();
      return;
    }
    const button = target.closest("button");
    if (button) button.disabled = true;
    try {
      await handleAction(action, target, id, ctx, refresh);
    } catch (error) {
      if (!isAbort(error)) toast(error.message, "bad");
    } finally {
      if (button?.isConnected) button.disabled = false;
    }
  };
  const onKey = (event) => {
    if (event.key === "Escape" && viewer) closeReport();
  };
  view.addEventListener("click", onClick);
  document.addEventListener("keydown", onKey);

  return {
    cleanup() {
      destroyed = true;
      view.removeEventListener("click", onClick);
      document.removeEventListener("keydown", onKey);
    },
    async update(nextCtx) {
      activeTab = normalizeTab(nextCtx.params.tab);
      if (activeTab !== "uat") closeReport();
      switchTab(activeTab);
      if (activeTab === "requirement" || activeTab === "plan") {
        const formState = snapshotForm();
        const scrollTop = panelScrollTop();
        const loaded = await ensureDoc(activeTab, nextCtx.signal);
        if (!destroyed && loaded) {
          paint({ formState, scrollTop });
          switchTab(activeTab);
        }
      }
      return true;
    },
  };
}

function actionOf(target) {
  return target.dataset.action;
}

function shortHash(value) {
  return value ? String(value).slice(0, 12) : "-";
}

function tabHref(id, name) {
  return `#/requirements/${encodeURIComponent(id)}/${name}`;
}

function tabLink(id, name, label, activeTab) {
  const active = name === activeTab;
  return `<a class="tab-btn${active ? " active" : ""}" role="tab"
    aria-selected="${active}" data-tab="${name}"
    href="${tabHref(id, name)}">${esc(label)}</a>`;
}

function panelClass(name, activeTab) {
  return name === activeTab ? "tab-panel" : "tab-panel hidden";
}

function switchTab(name) {
  $$("#detail-tabs [data-tab]").forEach((link) => {
    const active = link.dataset.tab === name;
    link.classList.toggle("active", active);
    link.setAttribute("aria-selected", String(active));
  });
  $$(".tab-panel").forEach((panel) => {
    panel.classList.toggle("hidden", panel.dataset.panel !== name);
  });
}

async function post(path, body, ctx) {
  return api(path, {
    method: "POST",
    body: JSON.stringify(body),
    signal: ctx.signal,
  });
}

async function handleAction(action, target, id, ctx, refresh) {
  const actor = getActor();
  if (!actor) {
    toast("无法识别当前登录用户，无法写入", "bad");
    return;
  }

  if (action === "plan-submit") {
    await post(`/requirements/${id}/plan/submit`, {
      actor,
      note: "通过 Web 管理台提交计划评审",
    }, ctx);
    toast("计划已提交评审");
    await refresh();
    return;
  }

  if (action === "plan-review") {
    if (!actor.startsWith("human:")) {
      toast("计划评审只能由 human 执行", "bad");
      return;
    }
    const comment = $("#plan-review-comment")?.value || "";
    await post(`/requirements/${id}/plan/review`, {
      decision: target.dataset.decision,
      actor,
      comment,
    }, ctx);
    toast(`计划评审：${target.dataset.decision === "approved" ? "通过" : "要求修改"}`);
    await refresh();
    return;
  }

  if (action === "transition") {
    const to = target.dataset.to;
    if (!to) {
      toast("缺少目标状态", "bad");
      return;
    }
    const from = target.dataset.from || "";
    let reason = "";
    if (to === "abandoned") {
      reason = (window.prompt("请输入废弃原因") || "").trim();
      if (!reason) {
        toast("废弃必须填写原因", "bad");
        return;
      }
    }
    if (to === "draft" && !window.confirm("确认打回需求池（DRAFT）？")) {
      return;
    }
    if (to === "review" && from !== "draft"
      && !window.confirm("确认打回评审中？批准记录会被清掉，需要重新提交评审。")) {
      return;
    }
    await post(`/requirements/${id}/transition`, {
      to,
      actor,
      reason,
      note: "通过 Web 管理台操作",
    }, ctx);
    toast(`已转换到 ${to}`);
    await refresh();
    return;
  }

  if (action === "task-status") {
    const taskId = target.dataset.task;
    const status = $(`#task-${taskId}`).value;
    await post(`/requirements/${id}/tasks/${taskId}/status`, {
      status,
      actor,
      note: "通过 Web 管理台操作",
    }, ctx);
    toast(`${taskId} → ${status}`);
    await refresh();
    return;
  }

  if (action === "uat-result") {
    const caseId = target.dataset.case;
    const status = $(`#uat-${caseId}`).value;
    const actual = $(`#uat-actual-${caseId}`).value;
    await post(`/requirements/${id}/uat/${caseId}/result`, {
      status,
      actor,
      actual,
      note: "通过 Web 管理台记录",
    }, ctx);
    toast(`${caseId} → ${status}`);
    await refresh();
    return;
  }

  if (action === "uat-confirm") {
    if (!actor.startsWith("human:")) {
      toast("确认 UAT 只能由 human 执行", "bad");
      return;
    }
    const caseId = target.dataset.case;
    await post(`/requirements/${id}/uat/${caseId}/result`, {
      status: target.dataset.status,
      actor,
      note: "通过 Web 管理台确认自动执行结果",
    }, ctx);
    toast(`${caseId} → ${target.dataset.status}`);
    await refresh();
    return;
  }

  if (action === "signoff") {
    await post(`/requirements/${id}/signoff`, {
      decision: target.dataset.decision,
      actor,
      comment: "通过 Web 管理台签收",
    }, ctx);
    toast(`签收：${target.dataset.decision}`);
    await refresh();
  }
}

const TRANSITION_LABELS = {
  "draft:review": "进入评审 → REVIEW",
  "review:in_progress": "开始执行 → IN PROGRESS",
  "in_progress:acceptance": "提交验收 → ACCEPTANCE",
  "acceptance:done": "验收通过 → DONE",
  "acceptance:in_progress": "返工 → IN PROGRESS",
  "done:in_progress": "重开 → IN PROGRESS",
  "review:draft": "打回需求池 → DRAFT",
  "in_progress:review": "打回重做计划 → REVIEW",
  "abandoned:draft": "恢复 → DRAFT",
  "abandoned:review": "恢复 → REVIEW",
  "abandoned:in_progress": "恢复 → IN PROGRESS",
  "draft:abandoned": "废弃",
  "review:abandoned": "废弃",
  "in_progress:abandoned": "废弃",
  "acceptance:abandoned": "废弃",
};
const TRANSITION_ORDER = [
  "review",
  "in_progress",
  "acceptance",
  "done",
  "draft",
  "abandoned",
];

function transitionLabel(current, target) {
  return TRANSITION_LABELS[`${current}:${target}`] || `→ ${String(target).toUpperCase()}`;
}

function transitionClass(current, target) {
  if (target === "abandoned") return "btn-danger";
  if (target === "draft") return "btn-ghost";
  if (target === "review" && current !== "draft") return "btn-ghost";
  if (target === "in_progress" && current !== "review") return "btn-ghost";
  return "btn-primary";
}

function transitionButtons(current, transitions) {
  const list = [...(transitions || [])].sort(
    (a, b) => TRANSITION_ORDER.indexOf(a) - TRANSITION_ORDER.indexOf(b),
  );
  if (!list.length) return '<span class="muted">无可用转换</span>';
  return list.map((target) => `
    <button class="btn btn-sm ${transitionClass(current, target)}" type="button"
      data-action="transition" data-from="${esc(current)}" data-to="${esc(target)}">${esc(transitionLabel(current, target))}</button>
  `).join("");
}

function renderDetail(data, id, requirementDoc, planDoc, reports = [], activeTab = DEFAULT_TAB) {
  const req = data.requirement || {};
  const plan = data.plan || {};
  const uat = data.uat || {};
  const docs = data.documents || {};
  const tasks = plan.tasks || [];
  const cases = uat.cases || [];
  const defects = data.defects || [];
  const events = data.events || [];
  const transitions = data.allowed_transitions || [];
  const signoff = uat.signoff || {};
  const review = plan.review || {};
  const approval = req.approval || {};
  const actor = getActor();
  const isHuman = actor.startsWith("human:");

  const acRows = (req.acceptance_criteria || []).map((ac) => `
    <tr>
      <td class="mono col-ac-id" data-label="ID"><span class="cell">${esc(ac.id)}</span></td>
      <td data-label="Given"><span class="cell">${esc(ac.given)}</span></td>
      <td data-label="When"><span class="cell">${esc(ac.when)}</span></td>
      <td data-label="Then"><span class="cell">${esc(ac.then)}</span></td>
    </tr>
  `).join("");

  const taskRows = tasks.map((task) => {
    const allowed = (data.task_transitions || {})[task.status] || [];
    const options = [task.status, ...allowed.filter((status) => status !== task.status)];
    return `
      <tr>
        <td class="mono col-id" data-label="任务"><span class="cell">${esc(task.id)}</span></td>
        <td data-label="标题"><span class="cell">${esc(task.title)}<div class="muted mono">${(task.files || []).map(esc).join("<br>")}</div></span></td>
        <td class="mono col-ac" data-label="AC"><span class="cell">${(task.ac_ids || []).map(esc).join("<br>") || "-"}</span></td>
        <td class="col-status" data-label="状态"><span class="cell">${chip(task.status)}</span></td>
        <td class="mono col-sha" data-label="Commit" title="${esc(task.commit || "")}"><span class="cell">${task.commit ? esc(String(task.commit).slice(0, 10)) : "-"}</span></td>
        <td data-label="证据"><span class="cell">${(task.evidence || []).map(esc).join("<br>") || "-"}</span></td>
        <td class="col-act" data-label="操作">
          <span class="cell"><div class="inline">
            <select id="task-${esc(task.id)}" ${options.length ? "" : "disabled"}>
              ${options.map((status) => `<option value="${esc(status)}" ${status === task.status ? "selected" : ""}>${esc(status)}</option>`).join("")}
            </select>
            <button class="btn btn-sm" type="button" data-action="task-status" data-task="${esc(task.id)}" ${options.length ? "" : "disabled"}>更新</button>
          </div></span>
        </td>
      </tr>
    `;
  }).join("");

  const uatRows = cases.map((item) => {
    const run = String(item.report || "").split("/")[1] || "";
    const reportLink = run
      ? `<div><button class="link-btn" type="button" data-action="open-report" data-run="${esc(run)}" data-case="${esc(item.id)}">查看报告与日志</button></div>`
      : "";
    const controls = item.status === "executed"
      ? `
        <div class="inline">
          <button class="btn btn-sm btn-primary" type="button" data-action="uat-confirm" data-case="${esc(item.id)}" data-status="passed" ${isHuman ? "" : "disabled"}>通过</button>
          <button class="btn btn-sm btn-danger" type="button" data-action="uat-confirm" data-case="${esc(item.id)}" data-status="failed" ${isHuman ? "" : "disabled"}>失败</button>
        </div>
        ${isHuman ? "" : '<div class="muted">确认需 human</div>'}`
      : `
        <div class="inline">
          <select id="uat-${esc(item.id)}">
            ${["not_run", "passed", "failed", "blocked"].map((status) => `<option value="${status}" ${status === item.status ? "selected" : ""}>${status}</option>`).join("")}
          </select>
          <input type="text" id="uat-actual-${esc(item.id)}" placeholder="实际结果" value="${esc(item.actual || "")}">
          <button class="btn btn-sm" type="button" data-action="uat-result" data-case="${esc(item.id)}">记录</button>
        </div>`;
    return `
      <tr class="${item.status === "executed" ? "row-awaiting" : ""}">
        <td class="mono col-id" data-label="用例"><span class="cell">${esc(item.id)}</span></td>
        <td data-label="标题"><span class="cell">${esc(item.title)}<div class="muted">${(item.steps || []).map(esc).join("<br>")}</div></span></td>
        <td class="col-prio" data-label="优先级"><span class="cell"><div class="chip-stack">${chip(item.priority)}<span class="chip ${item.mode === "auto" ? "chip-warn" : ""}">${item.mode === "auto" ? "自动" : "人工"}</span></div></span></td>
        <td class="mono col-ac" data-label="AC"><span class="cell">${(item.ac_ids || []).map(esc).join("<br>") || "-"}</span></td>
        <td class="col-status" data-label="状态"><span class="cell">${chip(item.status)}</span></td>
        <td data-label="实际"><span class="cell">${esc(item.actual || "-")}${reportLink}</span></td>
        <td class="col-act-wide" data-label="记录"><span class="cell">${controls}</span></td>
      </tr>
    `;
  }).join("");

  const reportRows = (reports || []).map((item) => `
    <tr>
      <td class="mono col-time" data-label="执行时间"><span class="cell">${esc(fmt(item.at))}</span></td>
      <td class="col-id" data-label="执行人"><span class="cell">${esc(item.actor || "-")}</span></td>
      <td data-label="结果"><span class="cell">${esc(item.result || "-")}</span></td>
      <td class="col-act" data-label="操作"><span class="cell"><button class="btn btn-sm" type="button" data-action="open-report" data-run="${esc(item.run)}">查看报告</button></span></td>
    </tr>
  `).join("");

  const defectRows = defects.map((defect) => `
    <tr>
      <td class="mono col-id" data-label="ID"><span class="cell"><a class="link" href="#/defects/${encodeURIComponent(defect.id)}">${esc(defect.id)}</a></span></td>
      <td data-label="标题"><span class="cell">${esc(defect.title)}</span></td>
      <td class="col-num" data-label="级别"><span class="cell">${esc(defect.severity)}</span></td>
      <td class="col-status" data-label="状态"><span class="cell">${defectChip(data.defect_flow, defect.status)}</span></td>
      <td class="mono col-sha" data-label="Fix" title="${esc(defect.fix_commit || "")}"><span class="cell">${defect.fix_commit ? esc(String(defect.fix_commit).slice(0, 10)) : "-"}</span></td>
    </tr>
  `).join("");

  const timeline = events.map((event) => `
    <li>
      <div class="when">${fmt(event.at)} · <span class="nowrap">${esc(event.id)} · ${esc(event.actor ? `${event.actor.type}:${event.actor.name}` : "-")}</span></div>
      <div class="what">${esc(event.type)} ${event.from || event.to ? `${esc(event.from || "-")} → ${esc(event.to || "-")}` : ""}</div>
      ${event.note ? `<div class="muted">${esc(event.note)}</div>` : ""}
    </li>
  `).join("");

  const requirementHtml = requirementDoc
    ? (requirementDoc.markdown
      ? renderMarkdown(requirementDoc.markdown)
      : '<p class="empty">暂无 requirement.md；需求池与评审中可以暂缺，进入执行前必须补齐。</p>')
    : (docs.requirement_present
      ? '<p class="loading">加载需求文档…</p>'
      : '<p class="empty">暂无 requirement.md；需求池与评审中可以暂缺，进入执行前必须补齐。</p>');
  const planHtml = planDoc
    ? (planDoc.markdown
      ? renderMarkdown(planDoc.markdown)
      : '<p class="empty">暂无 plan.md；请在评审中完成实施计划。</p>')
    : (docs.plan_present
      ? '<p class="loading">加载实施计划…</p>'
      : '<p class="empty">暂无 plan.md；请在评审中完成实施计划。</p>');

  const hasDocs = Boolean(docs.requirement_present && docs.plan_present);
  const canSubmitPlan = hasDocs && plan.status !== "review" && review.status !== "approved";
  const canReviewPlan = isHuman && plan.status === "review";
  const reviewHint = review.status === "approved"
    ? "计划已批准。"
    : review.status === "changes_requested"
      ? "计划被要求修改；修改后重新提交评审。"
      : plan.status === "review"
        ? "等待 human 评审；通过后需求自动进入执行中。"
        : "尚未提交评审。";

  render(`
    <div class="detail-head">
      <h2 class="detail-title" title="${esc(req.goal || "")}">
        <span class="req-id">${esc(req.id)}</span>
        <span class="title-text">${esc(req.title)}</span>
      </h2>
      ${chip(req.status)}
      <span class="chip">${esc(req.priority)}</span>
      <span class="spacer"></span>
      <div class="transition-actions">
        ${transitionButtons(req.status, transitions)}
      </div>
    </div>

    <div class="tabs-inline" id="detail-tabs" role="tablist" aria-label="需求详情页签">
      ${tabLink(id, "requirement", "需求文档", activeTab)}
      ${tabLink(id, "plan", "实施计划", activeTab)}
      ${tabLink(id, "tasks", "任务", activeTab)}
      ${tabLink(id, "uat", "UAT / 验收", activeTab)}
      ${tabLink(id, "defects", "缺陷", activeTab)}
      ${tabLink(id, "events", "事件", activeTab)}
    </div>

    <div class="${panelClass("requirement", activeTab)}" data-panel="requirement">
      <div class="panel">
        <h3>需求文档 <span class="mono muted">${shortHash(requirementDoc?.sha256 || docs.requirement_sha256)}</span></h3>
        <div class="md">${requirementHtml}</div>
      </div>
      <div class="panel">
        <h3>验收标准</h3>
        <div class="table-wrap"><table class="fixed fixed-narrow mobile-cards">
          <thead><tr><th class="col-ac-id">ID</th><th>Given</th><th>When</th><th>Then</th></tr></thead>
          <tbody>${acRows || '<tr><td colspan="4" class="empty">暂无</td></tr>'}</tbody>
        </table></div>
      </div>
    </div>

    <div class="${panelClass("plan", activeTab)}" data-panel="plan">
      <div class="detail-grid doc-grid">
        <div class="panel">
          <h3>实施计划 <span class="mono muted">${shortHash(planDoc?.sha256 || docs.plan_sha256)}</span></h3>
          <div class="md">${planHtml}</div>
        </div>
        <div>
          <div class="panel">
            <h3>计划评审</h3>
            <p class="muted">评审由 human 执行；服务端使用平台登录身份，不信任请求体 actor。</p>
            <div class="chips">
              <span class="chip">plan ${esc(plan.status || "-")}</span>
              <span class="chip">review ${esc(review.status || "pending")}</span>
            </div>
            <p class="muted">${esc(reviewHint)}</p>
            <p class="muted">评审人：${esc(review.by || "-")} · ${fmt(review.at)}</p>
            <p class="mono muted">plan.md ${shortHash(review.plan_sha256 || planDoc?.sha256 || docs.plan_sha256)}<br>
              requirement.md ${shortHash(review.requirement_sha256 || requirementDoc?.sha256 || docs.requirement_sha256)}<br>
              UAT ${shortHash(review.uat_plan_sha256 || docs.uat_plan_sha256)}</p>
            ${review.comment ? `<p class="muted">意见：${esc(review.comment)}</p>` : ""}
            <div class="inline">
              <button class="btn btn-sm" type="button" data-action="plan-submit" ${canSubmitPlan ? "" : "disabled"}>提交计划评审</button>
              <button class="btn btn-primary" type="button" data-action="plan-review" data-decision="approved" ${canReviewPlan ? "" : "disabled"}>通过计划评审</button>
              <button class="btn btn-danger" type="button" data-action="plan-review" data-decision="changes_requested" ${canReviewPlan ? "" : "disabled"}>要求修改</button>
            </div>
            <input type="text" id="plan-review-comment" class="mt" placeholder="评审意见（可选）">
            ${!hasDocs ? '<p class="muted mt">缺少 requirement.md 或 plan.md；补档后再提交评审。</p>' : ""}
            ${!isHuman ? '<p class="muted mt">当前 actor 不是 human，评审按钮不可用。</p>' : ""}
          </div>
          <div class="panel">
            <h3>需求批准</h3>
            <p class="muted">${approval.by ? `${esc(approval.by)} · ${esc(approval.decision)} · ${fmt(approval.at)}` : "未批准"}</p>
            ${approval.comment ? `<p class="muted">意见：${esc(approval.comment)}</p>` : ""}
          </div>
        </div>
      </div>
    </div>

    <div class="${panelClass("tasks", activeTab)}" data-panel="tasks">
      <div class="panel">
        <h3>任务</h3>
        <div class="table-wrap"><table class="fixed mobile-cards">
          <thead><tr><th class="col-id">任务</th><th>标题 / 文件</th><th class="col-ac">AC</th><th class="col-status">状态</th><th class="col-sha">Commit</th><th>证据</th><th class="col-act">操作</th></tr></thead>
          <tbody>${taskRows || '<tr><td colspan="7" class="empty">暂无任务</td></tr>'}</tbody>
        </table></div>
      </div>
    </div>

    <div class="${panelClass("uat", activeTab)}" data-panel="uat">
      <div class="panel">
        <h3>UAT · ${esc(uat.status || "-")}</h3>
        <div class="table-wrap"><table class="fixed mobile-cards">
          <thead><tr><th class="col-id">用例</th><th>标题 / 步骤</th><th class="col-prio">优先级</th><th class="col-ac">AC</th><th class="col-status">状态</th><th>实际</th><th class="col-act-wide">记录</th></tr></thead>
          <tbody>${uatRows || '<tr><td colspan="7" class="empty">暂无 UAT</td></tr>'}</tbody>
        </table></div>
      </div>
      <div class="panel">
        <h3>自动验收报告</h3>
        ${reportRows ? `<div class="table-wrap"><table class="fixed fixed-narrow mobile-cards">
          <thead><tr><th class="col-time">执行时间</th><th class="col-id">执行人</th><th>结果</th><th class="col-act">操作</th></tr></thead>
          <tbody>${reportRows}</tbody>
        </table></div>` : '<p class="empty">暂无自动执行记录；auto 用例由 devopsctl uat-run 执行后在这里生成报告。</p>'}
      </div>
      <div class="panel">
        <h3>验收签收</h3>
        <p class="muted">必须由 human actor 执行；签收人固定为当前登录用户。当前：${esc(signoff.by || "未签收")} · ${esc(signoff.decision || "-")}</p>
        <div class="inline">
          <button class="btn btn-primary" type="button" data-action="signoff" data-decision="accepted">通过签收</button>
          <button class="btn btn-danger" type="button" data-action="signoff" data-decision="rejected">拒绝</button>
        </div>
        <p class="muted mt">签收后请用顶部状态转换进入 DONE。</p>
      </div>
    </div>

    <div class="${panelClass("defects", activeTab)}" data-panel="defects">
      <div class="panel">
        <h3>缺陷 (${defects.length})</h3>
        <div class="table-wrap"><table class="fixed fixed-narrow mobile-cards">
          <thead><tr><th class="col-id">ID</th><th>标题</th><th class="col-num">级别</th><th class="col-status">状态</th><th class="col-sha">Fix</th></tr></thead>
          <tbody>${defectRows || '<tr><td colspan="5" class="empty">暂无缺陷</td></tr>'}</tbody>
        </table></div>
      </div>
    </div>

    <div class="${panelClass("events", activeTab)}" data-panel="events">
      <div class="panel">
        <h3>执行历史</h3>
        <ul class="timeline">${timeline || '<li class="empty">暂无事件</li>'}</ul>
      </div>
    </div>

    <div id="uat-report-modal" class="modal hidden" role="dialog" aria-modal="true" aria-label="自动验收报告">
      <div class="modal-backdrop" data-action="close-report"></div>
      <div class="modal-card">
        <div class="modal-head">
          <span class="mono" id="uat-report-run"></span>
          <span class="muted" id="uat-report-meta"></span>
          <span class="spacer"></span>
          <button class="btn btn-sm btn-ghost" type="button" data-action="close-report">关闭</button>
        </div>
        <div class="modal-body">
          <div class="chips" id="uat-report-logs"></div>
          <div id="uat-log-view"></div>
          <div class="md" id="uat-report-body"></div>
        </div>
      </div>
    </div>
  `);
}
