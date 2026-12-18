"use strict";

import { getActor } from "../core/actor.js";
import { api, isAbort } from "../core/api.js";
import { defectChip, loadDefectFlow } from "../core/defect-flow.js";
import { $, esc, fmt, loading, render, toast } from "../core/ui.js";

const CREATE_MODAL = "#defect-create-modal";

/**
 * 缺陷列表：只读总览。流转、删除都在缺陷详情页里做，那里才有「下一步 / 谁来做」
 * 的指引；新建收在弹窗里，不再占据页面顶部。
 */
export async function renderDefects(ctx) {
  let destroyed = false;
  const fetchAll = (signal) => Promise.all([
    api("/defects", { signal }),
    api("/requirements", { signal }),
    loadDefectFlow(signal),
  ]).then(([defects, requirements, flow]) => ({ defects, requirements, flow }));

  loading("加载缺陷…");
  let state = await fetchAll(ctx.signal);
  if (!ctx.isCurrent()) return;

  renderDefectPage(state);

  const view = $("#view");

  // Re-render the list in place; the create modal starts closed and empty.
  async function refresh() {
    if (destroyed || ctx.signal.aborted) return;
    const next = await fetchAll(ctx.signal);
    if (destroyed || ctx.signal.aborted) return;
    state = next;
    renderDefectPage(state);
  }

  function openCreate() {
    const modal = $(CREATE_MODAL);
    if (!modal) return;
    modal.classList.remove("hidden");
    modal.querySelector('input[name="title"]')?.focus();
  }

  function closeCreate() {
    const modal = $(CREATE_MODAL);
    if (!modal || modal.classList.contains("hidden")) return;
    modal.classList.add("hidden");
    $("#defect-open-create")?.focus();
  }

  const onSubmit = async (event) => {
    if (event.target.id !== "defect-form") return;
    event.preventDefault();
    const submit = event.target.querySelector('button[type="submit"]');
    if (submit) submit.disabled = true;
    try {
      await createDefect(event.target, ctx);
      toast("缺陷已创建");
      await refresh();
    } catch (error) {
      // Keep the modal open with the input intact so the user can retry.
      if (!isAbort(error)) toast(error.message, "bad");
    } finally {
      if (submit) submit.disabled = false;
    }
  };

  const onClick = (event) => {
    const target = event.target.closest("[data-action]");
    if (!target) return;
    if (target.dataset.action === "open-create") openCreate();
    else if (target.dataset.action === "close-create") closeCreate();
  };

  const onKey = (event) => {
    if (event.key === "Escape") closeCreate();
  };

  view.addEventListener("submit", onSubmit);
  view.addEventListener("click", onClick);
  document.addEventListener("keydown", onKey);

  return () => {
    destroyed = true;
    view.removeEventListener("submit", onSubmit);
    view.removeEventListener("click", onClick);
    document.removeEventListener("keydown", onKey);
  };
}

function defectHref(id) {
  return `#/defects/${encodeURIComponent(id)}`;
}

/** The requirement a new defect most likely belongs to: the one touched last. */
function latestRequirementId(requirements) {
  return [...requirements].sort((a, b) =>
    String(b.updated_at || "").localeCompare(String(a.updated_at || "")) || String(b.id).localeCompare(String(a.id)),
  )[0]?.id || "";
}

function renderDefectPage({ defects, requirements, flow }) {
  const defaultRequirement = latestRequirementId(requirements);
  const options = requirements
    .map((item) => `<option value="${esc(item.id)}" ${item.id === defaultRequirement ? "selected" : ""}>${esc(item.id)} · ${esc(item.title)}</option>`)
    .join("");

  const rows = defects.map((defect) => `
    <tr>
      <td class="mono col-id"><a class="link" href="${defectHref(defect.id)}">${esc(defect.id)}</a></td>
      <td>${esc(defect.title)}<div class="muted clamp-2">${esc(defect.actual || "")}</div></td>
      <td class="col-id"><a class="link mono" href="#/requirements/${encodeURIComponent(defect.requirement_id)}">${esc(defect.requirement_id)}</a></td>
      <td class="col-num">${esc(defect.severity)}</td>
      <td class="col-status">${defectChip(flow, defect.status)}</td>
      <td class="mono col-time">${esc(fmt(defect.updated_at))}</td>
      <td class="col-act-narrow"><a class="btn btn-sm" href="${defectHref(defect.id)}">详情</a></td>
    </tr>
  `).join("");

  render(`
    <div class="toolbar">
      <h2>缺陷</h2>
      <span class="muted">共 ${defects.length} 条</span>
      <span class="spacer"></span>
      <button class="btn btn-primary" type="button" id="defect-open-create" data-action="open-create">新建缺陷</button>
    </div>

    <div class="panel">
      <div class="table-wrap"><table class="fixed">
        <thead><tr><th class="col-id">ID</th><th>标题 / 实际</th><th class="col-id">需求</th><th class="col-num">级别</th><th class="col-status">状态</th><th class="col-time">更新时间</th><th class="col-act-narrow">操作</th></tr></thead>
        <tbody>${rows || '<tr><td colspan="7" class="empty">暂无缺陷；点右上角「新建缺陷」记录第一条。</td></tr>'}</tbody>
      </table></div>
    </div>

    <div id="defect-create-modal" class="modal hidden" role="dialog" aria-modal="true" aria-labelledby="defect-create-title">
      <div class="modal-backdrop" data-action="close-create"></div>
      <div class="modal-card modal-form">
        <div class="modal-head">
          <h3 id="defect-create-title">新建缺陷</h3>
          <span class="spacer"></span>
          <button class="btn btn-sm btn-ghost" type="button" data-action="close-create">关闭</button>
        </div>
        <div class="modal-body">
          <form id="defect-form" class="form-grid">
            <label class="field wide">标题<input type="text" name="title" required></label>
            <label class="field">关联需求<select name="requirement_id" required>${options || '<option value="">暂无需求</option>'}</select></label>
            <label class="field">UAT 用例<input type="text" name="uat_case_id" placeholder="UAT-0001（可空）"></label>
            <label class="field">严重度<select name="severity"><option>S1</option><option selected>S2</option><option>S3</option><option>S4</option></select></label>
            <label class="field">优先级<select name="priority"><option>P0</option><option selected>P1</option><option>P2</option><option>P3</option></select></label>
            <label class="field">环境<input type="text" name="environment" value="dev"></label>
            <label class="field wide">复现步骤（每行一条）<textarea name="steps" required></textarea></label>
            <label class="field">预期<textarea name="expected" required></textarea></label>
            <label class="field">实际<textarea name="actual" required></textarea></label>
            <div class="wide form-actions">
              <button class="btn" type="button" data-action="close-create">取消</button>
              <button class="btn btn-primary" type="submit">创建缺陷</button>
            </div>
          </form>
        </div>
      </div>
    </div>
  `);
}

async function createDefect(form, ctx) {
  if (!getActor()) throw new Error("无法识别当前登录用户，无法写入");
  const data = new FormData(form);
  const steps = String(data.get("steps") || "")
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);

  await api("/defects", {
    method: "POST",
    signal: ctx.signal,
    body: JSON.stringify({
      title: data.get("title"),
      requirement_id: data.get("requirement_id"),
      uat_case_id: data.get("uat_case_id") || null,
      severity: data.get("severity"),
      priority: data.get("priority"),
      environment: data.get("environment") || "dev",
      steps,
      expected: data.get("expected"),
      actual: data.get("actual"),
      actor: getActor(),
    }),
  });
}
