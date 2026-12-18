"use strict";

import { getActor } from "../core/actor.js";
import { api, isAbort } from "../core/api.js";
import { defectChip, defectLabel } from "../core/defect-flow.js";
import { $, chip, esc, fmt, loading, render, toast } from "../core/ui.js";

const BUG_ID_RE = /^BUG-\d{4}$/;
const ACTION_MODAL = "#defect-action-modal";
const ACTION_FORM = "#defect-action-form";

const EVENT_LABELS = {
  created: "创建",
  status_changed: "流转",
  status_migrated: "状态迁移",
  deleted: "删除",
  restored: "恢复",
};

const BACK_LINK = '<div class="mt"><a class="btn btn-ghost" href="#/defects">← 返回缺陷列表</a></div>';

/**
 * 缺陷详情：完整信息 + 「当前状态 / 下一步 / 谁来做」指引 + 只列出合法的下一步动作。
 * 状态机口径（含义、动作、必填项）全部来自后端的 `devopsctl`，这里不写死。
 */
export async function renderDefectDetail(ctx) {
  const id = ctx.params.id;
  if (!BUG_ID_RE.test(id)) {
    render(`<div class="error-box">缺陷 ID 格式非法：${esc(id)}${BACK_LINK}</div>`);
    return;
  }

  let destroyed = false;
  let data = null;
  // The action waiting for input in the dialog, or null; and the button that opened it.
  let pending = null;
  let pendingTrigger = null;

  loading("加载缺陷…");
  try {
    data = await api(`/defects/${encodeURIComponent(id)}`, { signal: ctx.signal });
  } catch (error) {
    if (isAbort(error) || !ctx.isCurrent()) return;
    render(`<div class="error-box">${esc(error.message)}${BACK_LINK}</div>`);
    return;
  }
  if (!ctx.isCurrent()) return;
  renderDetail(data);

  const view = $("#view");

  async function refresh() {
    if (destroyed || ctx.signal.aborted) return;
    const next = await api(`/defects/${encodeURIComponent(id)}`, { signal: ctx.signal });
    if (destroyed || ctx.signal.aborted) return;
    data = next;
    pending = null;
    renderDetail(data);
  }

  function openAction(action, trigger) {
    const fields = actionFields(action);
    if (!fields.length) return void runActionSafely(action);
    pending = action;
    pendingTrigger = trigger;
    const modal = $(ACTION_MODAL);
    const form = $(ACTION_FORM);
    if (!modal || !form) return;
    $("#defect-action-title").textContent = action.label;
    $("#defect-action-hint").textContent =
      `状态将从「${defectLabel(data.flow, action.from)}」变为「${defectLabel(data.flow, action.to)}」。`
      + (action.role === "human" ? "该动作只能由 human 执行。" : "");
    form.innerHTML = `
      ${fields.map(renderField).join("")}
      <div class="form-actions">
        <button class="btn" type="button" data-action="close-action">取消</button>
        <button class="btn btn-primary" type="submit">${esc(action.label)}</button>
      </div>
    `;
    modal.classList.remove("hidden");
    form.querySelector("input, textarea")?.focus();
  }

  function closeAction() {
    const modal = $(ACTION_MODAL);
    if (!modal || modal.classList.contains("hidden")) return;
    modal.classList.add("hidden");
    pending = null;
    // Hand focus back to the button that opened the dialog.
    if (pendingTrigger?.isConnected) pendingTrigger.focus();
    pendingTrigger = null;
  }

  async function runAction(action, values) {
    if (!getActor()) throw new Error("无法识别当前登录用户，无法写入");
    await api(`/defects/${encodeURIComponent(id)}/status`, {
      method: "POST",
      signal: ctx.signal,
      body: JSON.stringify(buildPayload(action, values)),
    });
    toast(`${id} → ${defectLabel(data.flow, action.to)}`);
    await refresh();
  }

  // One-click actions have no dialog, so their failures are toasted here.
  async function runActionSafely(action) {
    try {
      await runAction(action, {});
    } catch (error) {
      if (!isAbort(error)) toast(error.message, "bad");
    }
  }

  const onSubmit = async (event) => {
    if (event.target.id !== "defect-action-form" || !pending) return;
    event.preventDefault();
    const action = pending;
    const submit = event.target.querySelector('button[type="submit"]');
    if (submit) submit.disabled = true;
    try {
      const values = Object.fromEntries(new FormData(event.target));
      await runAction(action, values);
    } catch (error) {
      // Keep the dialog open so the input is not lost.
      if (!isAbort(error)) toast(error.message, "bad");
    } finally {
      if (submit) submit.disabled = false;
    }
  };

  const onClick = async (event) => {
    const target = event.target.closest("[data-action]");
    if (!target) return;
    const name = target.dataset.action;
    if (name === "defect-act") {
      const action = (data.actions || []).find((item) => item.to === target.dataset.to);
      if (action) openAction(action, target);
      return;
    }
    if (name === "close-action") {
      closeAction();
      return;
    }
    if (name === "defect-delete") {
      if (!getActor()) {
        toast("无法识别当前登录用户，无法写入", "bad");
        return;
      }
      if (!window.confirm(`确认删除缺陷 ${id}？删除后默认列表不再显示，审计记录保留。`)) return;
      try {
        await api(`/defects/${encodeURIComponent(id)}/delete`, {
          method: "POST",
          signal: ctx.signal,
          body: JSON.stringify({ actor: getActor(), reason: "通过 Web 管理台删除" }),
        });
        toast(`${id} 已删除`);
        ctx.navigate("/defects");
      } catch (error) {
        if (!isAbort(error)) toast(error.message, "bad");
      }
    }
  };

  const onKey = (event) => {
    if (event.key === "Escape") closeAction();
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

/** What an action needs before it can be sent, by `requires` from the flow. */
function actionFields(action) {
  const requires = action.requires || [];
  if (requires.includes("fix_commit")) {
    return [
      { name: "fix_commit", label: "修复 commit", type: "text", required: true, placeholder: "修复提交的 git sha" },
      { name: "root_cause", label: "根因（可选）", type: "textarea", placeholder: "问题原因" },
      { name: "note", label: "备注（可选）", type: "text" },
    ];
  }
  if (requires.includes("retest")) {
    return [
      {
        name: "retest_comment",
        label: "验证结论",
        type: "textarea",
        required: true,
        placeholder: "按复现步骤重测的结果，例如：三个请求都发往服务前缀，页面正常加载。",
      },
    ];
  }
  if (requires.includes("reason")) {
    if (action.from === "fixed" && action.to === "reopened") {
      return [
        { name: "retest_comment", label: "未通过的原因", type: "textarea", required: true, placeholder: "重测时看到的现象" },
      ];
    }
    const label = action.to === "wontfix" ? "不修复的原因" : "重新打开的原因";
    return [{ name: "note", label, type: "textarea", required: true }];
  }
  return [];
}

function renderField(field) {
  const required = field.required ? " required" : "";
  const placeholder = field.placeholder ? ` placeholder="${esc(field.placeholder)}"` : "";
  const control = field.type === "textarea"
    ? `<textarea name="${esc(field.name)}"${required}${placeholder}></textarea>`
    : `<input type="text" name="${esc(field.name)}"${required}${placeholder}>`;
  return `<label class="field">${esc(field.label)}${control}</label>`;
}

function buildPayload(action, values) {
  const trim = (value) => String(value || "").trim();
  const payload = { status: action.to, actor: getActor(), note: trim(values.note) };
  if (trim(values.fix_commit)) payload.fix_commit = trim(values.fix_commit);
  if (trim(values.root_cause)) payload.root_cause = trim(values.root_cause);
  if (trim(values.retest_comment)) {
    payload.retest_comment = trim(values.retest_comment);
    // 关闭 = 验证通过；从「已修复」重开 = 验证未通过。
    payload.retest_status = action.to === "closed" ? "passed" : "failed";
  }
  return payload;
}

function eventText(event, flow) {
  const type = EVENT_LABELS[event.type] || event.type;
  if (event.type === "created") return `${type}（${defectLabel(flow, event.to)}）`;
  if (event.type === "deleted") return type;
  if (event.from || event.to) {
    return `${type}：${defectLabel(flow, event.from)} → ${defectLabel(flow, event.to)}`;
  }
  return type;
}

function renderFlow(flow, status) {
  const states = flow?.states || [];
  const mainPath = flow?.main_path || [];
  const label = (value) => states.find((item) => item.status === value)?.label || value;
  const current = mainPath.indexOf(status);
  const steps = mainPath.map((value, index) => {
    const cls = value === status ? "is-current" : current > index ? "is-done" : "";
    const arrow = index ? '<li class="flow-arrow" aria-hidden="true">→</li>' : "";
    return `${arrow}<li class="flow-step ${cls}">${esc(label(value))}</li>`;
  }).join("");
  const branches = states
    .filter((item) => !mainPath.includes(item.status))
    .map((item) => `<span class="chip ${item.status === status ? "is-current" : ""}">${esc(item.label)}</span>`)
    .join("");
  return `
    <ol class="flow">${steps}</ol>
    <div class="flow-branches"><span class="muted">分支</span>${branches}</div>
    <p class="muted">验证未通过或复发 → 已重开；决定不修 → 不修复。关闭与「不修复」只能由 human 执行。</p>
  `;
}

function renderDetail(data) {
  const { defect, requirement, uat_case: uatCase, events, state, actions, flow } = data;
  const deleted = Boolean(defect.deleted_at);
  const writable = Boolean(getActor());
  const retest = defect.retest || {};

  const actionButtons = (actions || []).map((action, index) => {
    const kind = action.to === "wontfix" || action.to === "reopened"
      ? "btn-danger"
      : index === 0 ? "btn-primary" : "";
    const hint = action.role === "human" ? "只能由 human 执行" : "";
    return `<button class="btn btn-sm ${kind}" type="button" data-action="defect-act" data-to="${esc(action.to)}" title="${hint}" ${writable ? "" : "disabled"}>${esc(action.label)}</button>`;
  }).join("");

  const steps = (defect.steps || []).map((step) => `<li>${esc(step)}</li>`).join("");
  const retestText = retest.status
    ? `${retest.status === "passed" ? "通过" : "未通过"} · ${esc(retest.by || "-")} · ${esc(fmt(retest.at))}${retest.comment ? `<div class="prewrap">${esc(retest.comment)}</div>` : ""}`
    : "尚未验证";

  const timeline = (events || []).map((event) => `
    <li>
      <div class="when">${fmt(event.at)} · <span class="nowrap">${esc(event.id)} · ${esc(event.actor ? `${event.actor.type}:${event.actor.name}` : "-")}</span></div>
      <div class="what">${esc(eventText(event, flow))}</div>
      ${event.note ? `<div class="muted prewrap">${esc(event.note)}</div>` : ""}
    </li>
  `).join("");

  render(`
    <div class="crumbs"><a href="#/defects">缺陷</a> / <span class="mono">${esc(defect.id)}</span></div>

    <div class="detail-head">
      <h2><span class="req-id">${esc(defect.id)}</span><span class="title-text" title="${esc(defect.title)}">${esc(defect.title)}</span></h2>
      ${defectChip(flow, defect.status)}
      <span class="chip" title="严重度">${esc(defect.severity)}</span>
      <span class="chip" title="优先级">${esc(defect.priority)}</span>
    </div>

    ${deleted ? `
      <div class="error-box">
        该缺陷已删除（${esc(fmt(defect.deleted_at))} · ${esc(defect.deleted_by || "-")}），仅供审计查看。
        ${defect.delete_reason ? `<div>原因：${esc(defect.delete_reason)}</div>` : ""}
      </div>` : ""}

    <div class="detail-grid">
      <div>
        <div class="panel guidance">
          <div class="guidance-head">
            <span class="muted">当前状态</span>
            ${defectChip(flow, defect.status)}
            <span class="mono muted">${esc(defect.status)}</span>
            <span class="spacer"></span>
            <span class="muted">负责人：${esc(state.owner || "-")}</span>
          </div>
          <p class="guidance-meaning">${esc(state.meaning)}</p>
          ${state.next ? `<p class="guidance-next"><strong>下一步</strong>${esc(state.next)}</p>` : ""}
          ${actionButtons ? `<div class="transition-actions">${actionButtons}</div>` : ""}
          ${!writable && !deleted ? '<p class="muted">无法识别当前登录用户，当前为只读。</p>' : ""}
        </div>

        <div class="panel">
          <h3>现象与复现</h3>
          <dl class="kv">
            <dt>环境</dt><dd>${esc(defect.environment || "-")}</dd>
            <dt>复现步骤</dt><dd>${steps ? `<ol class="steps">${steps}</ol>` : "-"}</dd>
            <dt>预期</dt><dd class="prewrap">${esc(defect.expected || "-")}</dd>
            <dt>实际</dt><dd class="prewrap">${esc(defect.actual || "-")}</dd>
          </dl>
        </div>

        <div class="panel">
          <h3>修复与验证</h3>
          <dl class="kv">
            <dt>根因</dt><dd class="prewrap">${esc(defect.root_cause || "未填写")}</dd>
            <dt>修复 commit</dt><dd class="mono">${esc(defect.fix_commit || "-")}</dd>
            <dt>验证记录</dt><dd>${retestText}</dd>
          </dl>
        </div>
      </div>

      <div>
        <div class="panel">
          <h3>流转</h3>
          ${renderFlow(flow, defect.status)}
        </div>

        <div class="panel">
          <h3>关联</h3>
          <dl class="kv">
            <dt>需求</dt>
            <dd>${requirement
              ? `<a class="link mono" href="#/requirements/${encodeURIComponent(requirement.id)}">${esc(requirement.id)}</a> ${esc(requirement.title || "")} ${chip(requirement.status)}`
              : esc(defect.requirement_id || "-")}</dd>
            <dt>UAT 用例</dt>
            <dd>${uatCase
              ? `<span class="mono">${esc(uatCase.id)}</span> ${esc(uatCase.title || "")} ${chip(uatCase.status)}`
              : esc(defect.uat_case_id || "未关联")}</dd>
            <dt>创建</dt><dd class="mono">${esc(fmt(defect.created_at))}</dd>
            <dt>更新</dt><dd class="mono">${esc(fmt(defect.updated_at))}</dd>
            <dt>修订</dt><dd class="mono">${esc(defect.revision)}</dd>
          </dl>
        </div>

        <div class="panel">
          <h3>事件 (${(events || []).length})</h3>
          <ul class="timeline">${timeline || '<li class="empty">暂无事件</li>'}</ul>
        </div>

        ${deleted ? "" : `
        <div class="panel">
          <h3>删除</h3>
          <p class="muted">软删除后默认列表不再显示，审计记录保留。仅 human 可执行。</p>
          <button class="btn btn-danger btn-sm" type="button" data-action="defect-delete" ${writable ? "" : "disabled"}>删除缺陷</button>
        </div>`}
      </div>
    </div>

    <div id="defect-action-modal" class="modal hidden" role="dialog" aria-modal="true" aria-labelledby="defect-action-title">
      <div class="modal-backdrop" data-action="close-action"></div>
      <div class="modal-card modal-form modal-narrow">
        <div class="modal-head">
          <h3 id="defect-action-title"></h3>
          <span class="spacer"></span>
          <button class="btn btn-sm btn-ghost" type="button" data-action="close-action">关闭</button>
        </div>
        <div class="modal-body">
          <p class="muted" id="defect-action-hint"></p>
          <form id="defect-action-form" class="form-stack"></form>
        </div>
      </div>
    </div>
  `);
}
