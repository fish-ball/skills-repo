"use strict";

import { api } from "../core/api.js";
import { esc, loading, render } from "../core/ui.js";

export async function renderValidate(ctx) {
  loading("运行校验…");
  const data = await api("/validate", { signal: ctx.signal });
  if (!ctx.isCurrent()) return;

  const errors = (data.errors || []).map((item) => `<li>${esc(item)}</li>`).join("");
  const warnings = (data.warnings || []).map((item) => `<li>${esc(item)}</li>`).join("");

  render(`
    <div class="toolbar">
      <h2>校验</h2>
      <span class="chip ${data.ok ? "chip-ok" : "chip-bad"}">${data.ok ? "通过" : "有错误"}</span>
    </div>
    <div class="panel">
      <div class="kv">
        <dt>需求</dt><dd>${data.requirements}</dd>
        <dt>缺陷</dt><dd>${data.defects}</dd>
        <dt>事件</dt><dd>${data.events}</dd>
        <dt>错误</dt><dd>${(data.errors || []).length}</dd>
        <dt>警告</dt><dd>${(data.warnings || []).length}</dd>
      </div>
    </div>
    <div class="panel"><h3>错误</h3><ul>${errors || '<li class="muted">无</li>'}</ul></div>
    <div class="panel"><h3>警告</h3><ul>${warnings || '<li class="muted">无</li>'}</ul></div>
  `);
}
