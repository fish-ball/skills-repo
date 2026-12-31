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
      const mobileTitle = document.querySelector("#mobile-title");
      if (mobileTitle) mobileTitle.textContent = route?.title || APP_TITLE;
      setDrawer(false);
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

function setDrawer(open) {
  document.body.classList.toggle("drawer-open", open);
  document.querySelector("#drawer")?.setAttribute("aria-hidden", String(!open));
  document.querySelector("#menu-toggle")?.setAttribute("aria-expanded", String(open));
}

document.querySelector("#menu-toggle")?.addEventListener("click", () => setDrawer(true));
document.querySelector("#drawer-close")?.addEventListener("click", () => setDrawer(false));
document.querySelector("#drawer-backdrop")?.addEventListener("click", () => setDrawer(false));
document.querySelectorAll("#drawer [data-route]").forEach((link) => {
  link.addEventListener("click", () => setDrawer(false));
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && document.body.classList.contains("drawer-open")) setDrawer(false);
});

const refresh = () => reload();
document.querySelector("#refresh")?.addEventListener("click", refresh);
document.querySelector("#mobile-refresh")?.addEventListener("click", refresh);
document.querySelectorAll('[data-action="refresh"]').forEach((button) => {
  button.addEventListener("click", () => {
    setDrawer(false);
    refresh();
  });
});

async function loadHealth() {
  const pills = document.querySelectorAll("[data-health]");
  if (!pills.length) return;
  try {
    const data = await api("/health");
    pills.forEach((pill) => {
      pill.className = "pill pill-ok";
      pill.textContent = `运行中 · ${data.requirements} 需求`;
    });
  } catch {
    pills.forEach((pill) => {
      pill.className = "pill pill-bad";
      pill.textContent = "服务不可用";
    });
  }
}
