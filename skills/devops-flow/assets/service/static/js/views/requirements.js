"use strict";

import { api } from "../core/api.js";
import { chip, esc, fmt, loading, render } from "../core/ui.js";

function row(item) {
  const href = `#/requirements/${encodeURIComponent(item.id)}`;
  return `
    <tr>
      <td class="col-id"><a class="link mono" href="${href}">${esc(item.id)}</a></td>
      <td>
        <a class="link" href="${href}">${esc(item.title)}</a>
        <div class="muted">${esc(item.goal || "")}</div>
      </td>
      <td class="col-status">${chip(item.status)}</td>
      <td class="col-prio">${esc(item.priority)}</td>
      <td class="col-num">${item.task_done}/${item.task_total}</td>
      <td class="col-num">${item.uat_passed}/${item.uat_total}</td>
      <td class="col-num">${item.defects_open || 0}</td>
      <td class="col-time">${fmt(item.updated_at)}</td>
    </tr>
  `;
}

export async function renderRequirements(ctx) {
  loading("加载需求…");
  const rows = await api("/requirements", { signal: ctx.signal });
  if (!ctx.isCurrent()) return;

  const body = rows.map(row).join("");
  render(`
    <div class="toolbar"><h2>需求 (${rows.length})</h2></div>
    <div class="table-wrap"><table class="fixed">
      <thead><tr><th class="col-id">ID</th><th>标题 / 目标</th><th class="col-status">状态</th><th class="col-prio">优先级</th><th class="col-num">任务</th><th class="col-num">UAT</th><th class="col-num">缺陷</th><th class="col-time">更新时间</th></tr></thead>
      <tbody>${body || '<tr><td colspan="8" class="empty">暂无需求</td></tr>'}</tbody>
    </table></div>
  `);
}
