"use strict";

import { api } from "../core/api.js";
import { $, chip, esc, fmt, loading, render } from "../core/ui.js";

const PAGE_SIZE = 50;
const STATUSES = ["draft", "review", "in_progress", "acceptance", "done", "abandoned"];
const PRIORITIES = ["P0", "P1", "P2", "P3"];

function row(item) {
  const href = `#/requirements/${encodeURIComponent(item.id)}`;
  return `
    <tr>
      <td class="col-id" data-label="ID"><span class="cell"><a class="link mono" href="${href}">${esc(item.id)}</a></span></td>
      <td data-label="标题"><span class="cell">
        <a class="link" href="${href}">${esc(item.title)}</a>
        <div class="muted">${esc(item.goal || "")}</div>
      </span></td>
      <td class="col-status" data-label="状态"><span class="cell">${chip(item.status)}</span></td>
      <td class="col-prio" data-label="优先级"><span class="cell">${esc(item.priority)}</span></td>
      <td class="col-num" data-label="任务"><span class="cell">${item.task_done}/${item.task_total}</span></td>
      <td class="col-num" data-label="UAT"><span class="cell">${item.uat_passed}/${item.uat_total}</span></td>
      <td class="col-num" data-label="缺陷"><span class="cell">${item.defects_open || 0}</span></td>
      <td class="col-time" data-label="更新时间"><span class="cell">${fmt(item.updated_at)}</span></td>
    </tr>
  `;
}

function options(values, selected) {
  return values
    .map((value) => `<option value="${esc(value)}" ${value === selected ? "selected" : ""}>${esc(value)}</option>`)
    .join("");
}

export async function renderRequirements(ctx) {
  loading("加载需求…");
  const rows = await api("/requirements", { signal: ctx.signal });
  if (!ctx.isCurrent()) return;

  const filters = { query: "", status: "", priority: "", page: 1 };

  render(`
    <div class="toolbar">
      <h2>需求 <span class="muted" id="req-count">共 ${rows.length} 条</span></h2>
      <span class="spacer"></span>
      <input type="search" id="req-search" placeholder="搜索 ID / 标题 / 目标" aria-label="搜索需求">
      <select id="req-status" aria-label="按状态筛选">
        <option value="">全部状态</option>${options(STATUSES, "")}
      </select>
      <select id="req-priority" aria-label="按优先级筛选">
        <option value="">全部优先级</option>${options(PRIORITIES, "")}
      </select>
    </div>
    <div id="req-results"></div>
  `);

  function filtered() {
    const query = filters.query.trim().toLowerCase();
    return rows.filter((item) => {
      if (filters.status && item.status !== filters.status) return false;
      if (filters.priority && item.priority !== filters.priority) return false;
      if (!query) return true;
      return [item.id, item.title, item.goal]
        .some((value) => String(value || "").toLowerCase().includes(query));
    });
  }

  function renderResults() {
    const matches = filtered();
    const pages = Math.max(1, Math.ceil(matches.length / PAGE_SIZE));
    if (filters.page > pages) filters.page = pages;
    const start = (filters.page - 1) * PAGE_SIZE;
    const visible = matches.slice(start, start + PAGE_SIZE);
    const body = visible.map(row).join("");
    const pager = pages > 1
      ? `<div class="toolbar pager">
          <span class="muted">第 ${filters.page} / ${pages} 页</span>
          <span class="spacer"></span>
          <button class="btn btn-sm" type="button" data-page="${filters.page - 1}" ${filters.page <= 1 ? "disabled" : ""}>上一页</button>
          <button class="btn btn-sm" type="button" data-page="${filters.page + 1}" ${filters.page >= pages ? "disabled" : ""}>下一页</button>
        </div>`
      : "";
    const count = $("#req-count");
    if (count) count.textContent = `显示 ${matches.length} / 共 ${rows.length} 条`;
    const container = $("#req-results");
    if (!container) return;
    container.innerHTML = `
      <div class="table-wrap"><table class="fixed mobile-cards">
        <thead><tr><th class="col-id">ID</th><th>标题 / 目标</th><th class="col-status">状态</th><th class="col-prio">优先级</th><th class="col-num">任务</th><th class="col-num">UAT</th><th class="col-num">缺陷</th><th class="col-time">更新时间</th></tr></thead>
        <tbody>${body || '<tr><td colspan="8" class="empty">没有符合筛选条件的需求</td></tr>'}</tbody>
      </table></div>
      ${pager}
    `;
  }

  const view = $("#view");
  const onInput = () => {
    filters.query = $("#req-search")?.value || "";
    filters.page = 1;
    renderResults();
  };
  const onChange = (event) => {
    if (event.target.id === "req-status") filters.status = event.target.value;
    else if (event.target.id === "req-priority") filters.priority = event.target.value;
    else return;
    filters.page = 1;
    renderResults();
  };
  const onClick = (event) => {
    const button = event.target.closest("[data-page]");
    if (!button || button.disabled) return;
    filters.page = Number(button.dataset.page) || 1;
    renderResults();
  };
  view.addEventListener("input", onInput);
  view.addEventListener("change", onChange);
  view.addEventListener("click", onClick);
  renderResults();

  return () => {
    view.removeEventListener("input", onInput);
    view.removeEventListener("change", onChange);
    view.removeEventListener("click", onClick);
  };
}
