"use strict";

import { api } from "../core/api.js";
import { esc, loading, render } from "../core/ui.js";

function repoPanel(title, repo) {
  if (!repo) return "";
  if (!repo.available) {
    return `<div class="panel"><h3>${esc(title)}</h3><p class="muted">${esc(repo.root)} · 不是 Git 仓库</p></div>`;
  }
  const status = (repo.status || []).map((line) => `<li class="mono">${esc(line)}</li>`).join("");
  const log = (repo.log || []).map((line) => `<li class="mono">${esc(line)}</li>`).join("");
  return `
    <div class="panel">
      <h3>${esc(title)} <span class="chip">${esc(repo.branch)}</span>
        <span class="chip ${repo.dirty ? "chip-warn" : "chip-ok"}">${repo.dirty ? "有未提交变更" : "干净"}</span></h3>
      <p class="muted mono">${esc(repo.root)}</p>
      <ul>${status || '<li class="muted">干净</li>'}</ul>
      <h4>最近提交</h4>
      <ul>${log || '<li class="muted">暂无</li>'}</ul>
    </div>`;
}

export async function renderGit(ctx) {
  loading("读取 Git 状态…");
  const data = await api("/git/status", { signal: ctx.signal });
  if (!ctx.isCurrent()) return;

  render(`
    <div class="toolbar"><h2>Git</h2></div>
    ${repoPanel("代码仓库", data)}
    ${repoPanel("数据仓库", data.data)}
  `);
}
