"use strict";

import { esc, render } from "../core/ui.js";

export function renderNotFound(ctx) {
  render(`
    <div class="panel not-found">
      <h2>页面不存在</h2>
      <p class="muted">未找到路由 <code>${esc(ctx.path)}</code>。</p>
      <p><a class="btn btn-primary" href="#/board">返回看板</a></p>
    </div>
  `);
}
