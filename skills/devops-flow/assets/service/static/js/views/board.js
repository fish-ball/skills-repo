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

const MOBILE_QUERY = window.matchMedia("(max-width: 760px)");
const isMobileBoard = () => MOBILE_QUERY.matches;

export async function renderBoard(ctx) {
  loading("加载看板…");
  const data = await api("/board", { signal: ctx.signal });
  if (!ctx.isCurrent()) return;

  let showEnded = readShowEnded();
  // Mobile accordion state: undefined = not initialized, null = all collapsed.
  let openKey;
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
  const board = $("#board-columns");

  function applyMobileAccordion() {
    if (!board) return;
    const cols = $$(".column[data-column-key]", board);
    if (!isMobileBoard()) {
      cols.forEach((column) => {
        column.classList.remove("mobile-open");
        const header = column.querySelector("header");
        if (header) {
          header.removeAttribute("role");
          header.removeAttribute("tabindex");
          header.removeAttribute("aria-expanded");
        }
      });
      return;
    }
    const visible = cols.filter((column) => !column.classList.contains("hidden"));
    if (openKey === undefined) openKey = visible[0]?.dataset.columnKey ?? null;
    if (openKey !== null && !visible.some((column) => column.dataset.columnKey === openKey)) {
      openKey = visible[0]?.dataset.columnKey ?? null;
    }
    const query = (search?.value || "").trim();
    if (query && openKey) {
      const open = visible.find((column) => column.dataset.columnKey === openKey);
      if (open && !open.querySelector(".card")) {
        const withCards = visible.find((column) => column.querySelector(".card"));
        if (withCards) openKey = withCards.dataset.columnKey;
      }
    }
    cols.forEach((column) => {
      const open = (column.dataset.columnKey || "") === openKey;
      column.classList.toggle("mobile-open", open);
      const header = column.querySelector("header");
      if (header) {
        header.setAttribute("role", "button");
        header.setAttribute("tabindex", "0");
        header.setAttribute("aria-expanded", String(open));
      }
    });
  }

  const onChange = () => {
    showEnded = Boolean(toggle?.checked);
    saveShowEnded(showEnded);
    applyEndedVisibility(showEnded);
    applyMobileAccordion();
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
    if (board) board.innerHTML = html || '<p class="empty">暂无看板列</p>';
    const totalText = $("#board-total");
    if (totalText) totalText.textContent = query ? `匹配 ${matched} / 共 ${total} 个需求` : `共 ${total} 个需求`;
    applyEndedVisibility(showEnded);
    applyMobileAccordion();
  };
  const onBoardClick = (event) => {
    if (!isMobileBoard() || !board) return;
    const header = event.target.closest(".column > header");
    if (!header) return;
    const column = header.closest(".column");
    if (!column || column.classList.contains("hidden")) return;
    const key = column.dataset.columnKey || "";
    openKey = openKey === key ? null : key;
    applyMobileAccordion();
    if (openKey) header.scrollIntoView({ block: "start", behavior: "smooth" });
  };
  const onBoardKey = (event) => {
    if (!isMobileBoard()) return;
    if (event.key !== "Enter" && event.key !== " ") return;
    const header = event.target.closest(".column > header");
    if (!header) return;
    event.preventDefault();
    header.click();
  };
  const onMediaChange = () => applyMobileAccordion();
  const onSearch = () => renderColumns();
  toggle?.addEventListener("change", onChange);
  search?.addEventListener("input", onSearch);
  board?.addEventListener("click", onBoardClick);
  board?.addEventListener("keydown", onBoardKey);
  MOBILE_QUERY.addEventListener("change", onMediaChange);
  applyMobileAccordion();
  return () => {
    toggle?.removeEventListener("change", onChange);
    search?.removeEventListener("input", onSearch);
    board?.removeEventListener("click", onBoardClick);
    board?.removeEventListener("keydown", onBoardKey);
    MOBILE_QUERY.removeEventListener("change", onMediaChange);
  };
}
