"use strict";

import { initActor } from "./core/actor.js";
import { api } from "./core/api.js";
import { renderError, setActiveTab } from "./core/ui.js";
import { defineRoutes, reload, start } from "./router.js";
import { renderBoard } from "./views/board.js";
import { renderDefectDetail } from "./views/defect-detail.js";
import { renderDefects } from "./views/defects.js";
import { renderGit } from "./views/git.js";
import { renderNotFound } from "./views/not-found.js";
import { renderRequirementDetail } from "./views/requirement-detail.js";
import { renderRequirements } from "./views/requirements.js";
import { renderValidate } from "./views/validate.js";

const APP_TITLE = "DevOps 项目管理";

/* One hash path per page. Keep this table as the single source of truth. */
const detailKey = (params) => `requirement:${params.id}`;

const ROUTES = [
  { path: "/board", title: "看板", nav: "/board", render: renderBoard },
  { path: "/requirements", title: "需求", nav: "/requirements", render: renderRequirements },
  {
    path: "/requirements/:id",
    title: "需求详情",
    nav: "/requirements",
    key: detailKey,
    render: renderRequirementDetail,
  },
  {
    path: "/requirements/:id/:tab",
    title: "需求详情",
    nav: "/requirements",
    key: detailKey,
    render: renderRequirementDetail,
  },
  { path: "/defects", title: "缺陷", nav: "/defects", render: renderDefects },
  { path: "/defects/:id", title: "缺陷详情", nav: "/defects", render: renderDefectDetail },
  { path: "/validate", title: "校验", nav: "/validate", render: renderValidate },
  { path: "/git", title: "Git", nav: "/git", render: renderGit },
  { path: "*", title: "页面不存在", nav: null, render: renderNotFound },
];

let lastPath = null;

defineRoutes(ROUTES);

async function boot() {
  await initActor();
  start({
    onChange({ path, route, sameView }) {
      document.body.dataset.route = path;
      setActiveTab(route?.nav ?? null);
      document.title = route?.title ? `${route.title} · ${APP_TITLE}` : APP_TITLE;
      if (!sameView && lastPath !== null && lastPath !== path) window.scrollTo(0, 0);
      lastPath = path;
      if (!sameView) void loadHealth();
    },
    onError(error) {
      renderError(error);
    },
  });
}

void boot();

document.querySelector("#refresh")?.addEventListener("click", () => reload());

async function loadHealth() {
  const pill = document.querySelector("#health");
  if (!pill) return;
  try {
    const data = await api("/health");
    pill.className = "pill pill-ok";
    pill.textContent = `运行中 · ${data.requirements} 需求`;
  } catch {
    pill.className = "pill pill-bad";
    pill.textContent = "服务不可用";
  }
}
