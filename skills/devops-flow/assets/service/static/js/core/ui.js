"use strict";

export const $ = (selector, root = document) => root.querySelector(selector);
export const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

export function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[ch]));
}

export function fmt(value) {
  if (!value) return "-";
  return String(value).replace("T", " ").slice(0, 19);
}

export function chip(status, label) {
  const value = String(status || "-");
  const kind = ["done", "passed", "accepted", "released", "closed", "approved"].includes(value)
    ? "chip-ok"
    : ["failed", "blocked", "cancelled", "reopened", "changes_requested"].includes(value)
      ? "chip-bad"
      : ["in_progress", "acceptance", "uat", "implemented", "fixed", "review", "pending", "executed"].includes(value)
        ? "chip-warn"
        : "";
  return `<span class="chip ${kind}" title="${esc(value)}">${esc(label || value)}</span>`;
}

/** Render a page into the shared outlet. */
export function render(html) {
  $("#view").innerHTML = html;
}

export function loading(text = "加载中…") {
  render(`<div class="loading">${esc(text)}</div>`);
}

export function renderError(error) {
  const message = typeof error === "string" ? error : error?.message;
  render(`<div class="error-box">${esc(message || "未知错误")}</div>`);
}

export function setActiveTab(navPath) {
  $$("#tabs [data-route], #drawer [data-route]").forEach((tab) => {
    const active = Boolean(navPath) && tab.dataset.route === navPath;
    tab.classList.toggle("active", active);
    if (active) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  });
}

let toastTimer = null;

export function toast(message, kind = "ok") {
  const el = $("#toast");
  if (!el) return;
  el.textContent = message;
  el.className = `toast show ${kind}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    el.className = "toast";
  }, 4200);
}
