"use strict";

import { api } from "../core/api.js";
import { $, $$, esc, loading, render } from "../core/ui.js";

const ENDED_KEYS = new Set(["abandoned"]);
const STORAGE_KEY = "devops.board.showEnded";

function readShowEnded() {
  try {
    return localStorage.getItem(STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

function saveShowEnded(value) {
  try {
    localStorage.setItem(STORAGE_KEY, value ? "1" : "0");
  } catch {
    /* ignore persistence failures */
  }
}

function card(item) {
  const href = `#/requirements/${encodeURIComponent(item.id)}`;
  return `
    <a class="card" href="${href}">
      <div class="card-top">
        <span class="id">${esc(item.id)}</span>
        <span class="prio prio-${esc(item.priority)}">${esc(item.priority)}</span>
      </div>
      <h3>${esc(item.title)}</h3>
      <p>${esc(item.goal || "")}</p>
      <div class="meta">
        <span>任务 ${item.task_done}/${item.task_total}</span>
        <span>UAT ${item.uat_passed}/${item.uat_total}</span>
        ${item.plan_review_status ? `<span>计划 ${esc(item.plan_review_status)}</span>` : ""}
        ${item.docs_legacy ? `<span class="bad">资料待补</span>` : ""}
        ${item.defects_open ? `<span class="bad">缺陷 ${item.defects_open}</span>` : ""}
      </div>
    </a>
  `;
}

function applyEndedVisibility(showEnded) {
  $$(".column[data-column-key]").forEach((column) => {
    const key = column.dataset.columnKey || "";
    column.classList.toggle("hidden", !showEnded && ENDED_KEYS.has(key));
  });
}

export async function renderBoard(ctx) {
  loading("加载看板…");
  const data = await api("/board", { signal: ctx.signal });
  if (!ctx.isCurrent()) return;

  let showEnded = readShowEnded();
  const columns = (data.columns || []).map((column) => {
    const items = column.items || [];
    const key = String(column.key || "");
    const cards = items.map(card).join("");
    const hidden = !showEnded && ENDED_KEYS.has(key);
    return `
      <section class="column${hidden ? " hidden" : ""}" data-column-key="${esc(key)}">
        <header><span>${esc(column.title)}</span><span class="count">${items.length}</span></header>
        <div class="cards">${cards || '<p class="empty">暂无</p>'}</div>
      </section>
    `;
  }).join("");

  const total = Number(data.total || 0);
  render(`
    <div class="board-wrap">
      <div class="board-toolbar">
        <label class="toggle">
          <input type="checkbox" id="board-show-ended" ${showEnded ? "checked" : ""}>
          <span>显示废弃</span>
        </label>
        <input type="search" id="board-search" placeholder="搜索 ID / 标题 / 目标" aria-label="搜索看板">
        <span class="board-hint">左右滑动看全部泳道</span>
        <span class="spacer"></span>
        <span id="board-total">共 ${total} 个需求</span>
      </div>
      <div class="board" id="board-columns">${columns || '<p class="empty">暂无看板列</p>'}</div>
    </div>
  `);

  const toggle = $("#board-show-ended");
  const search = $("#board-search");
  const onChange = () => {
    showEnded = Boolean(toggle?.checked);
    saveShowEnded(showEnded);
    applyEndedVisibility(showEnded);
  };
  const renderColumns = () => {
    const query = (search?.value || "").trim().toLowerCase();
    const matches = (item) => {
      if (!query) return true;
      return [item.id, item.title, item.goal, item.priority, item.status]
        .some((value) => String(value || "").toLowerCase().includes(query));
    };
    let matched = 0;
    const html = data.columns.map((column) => {
      const items = (column.items || []).filter(matches);
      matched += items.length;
      const key = String(column.key || "");
      const cards = items.map(card).join("");
      const hidden = !showEnded && ENDED_KEYS.has(key);
      return `
        <section class="column${hidden ? " hidden" : ""}" data-column-key="${esc(key)}">
          <header><span>${esc(column.title)}</span><span class="count">${items.length}</span></header>
          <div class="cards">${cards || '<p class="empty">暂无</p>'}</div>
        </section>
      `;
    }).join("");
    const board = $("#board-columns");
    if (board) board.innerHTML = html || '<p class="empty">暂无看板列</p>';
    const totalText = $("#board-total");
    if (totalText) totalText.textContent = query ? `匹配 ${matched} / 共 ${total} 个需求` : `共 ${total} 个需求`;
    applyEndedVisibility(showEnded);
  };
  const onSearch = () => renderColumns();
  toggle?.addEventListener("change", onChange);
  search?.addEventListener("input", onSearch);
  return () => {
    toggle?.removeEventListener("change", onChange);
    search?.removeEventListener("input", onSearch);
  };
}
