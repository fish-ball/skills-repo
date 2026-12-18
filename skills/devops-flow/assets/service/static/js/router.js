"use strict";

/**
 * Minimal hash router for the no-build management console.
 *
 * URL shape (one path per page):
 *   #/board                        看板
 *   #/requirements                 需求列表
 *   #/requirements/REQ-0003        需求详情（默认页签）
 *   #/requirements/REQ-0003/uat    需求详情（指定页签）
 *   #/defects                      缺陷
 *   #/validate                     数据校验
 *   #/git                          Git 状态
 *
 * Routes are declared in ``app.js``. This module only matches paths,
 * dispatches to a view, aborts stale requests, and releases view listeners.
 *
 * A route may declare ``key(params)`` to identify the view instance. When the
 * key is unchanged (for example switching detail tabs), the current view's
 * ``update(ctx)`` runs instead of a full cleanup + re-render; returning
 * ``false`` from ``update`` falls back to a full render.
 */

let compiled = [];
let notify = {};
let view = null;
let currentKey = null;
let controller = null;
let currentPath = "";

function compile(pattern) {
  if (pattern === "*") return { regex: null, keys: [] };
  const keys = [];
  const source = pattern
    .split("/")
    .map((segment) => {
      if (segment.startsWith(":")) {
        keys.push(segment.slice(1));
        return "([^/]+)";
      }
      return segment.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    })
    .join("/");
  return { regex: new RegExp(`^${source}/?$`), keys };
}

function readPath() {
  const raw = window.location.hash.replace(/^#/, "");
  if (!raw || raw === "/") return "/";
  const path = raw.startsWith("/") ? raw : `/${raw}`;
  return path.split("?")[0] || "/";
}

function matchRoute(path) {
  for (const entry of compiled) {
    if (!entry.regex) continue;
    const match = entry.regex.exec(path);
    if (!match) continue;
    const params = {};
    entry.keys.forEach((key, index) => {
      const raw = match[index + 1];
      try {
        params[key] = decodeURIComponent(raw);
      } catch {
        params[key] = raw;
      }
    });
    return { route: entry.route, params };
  }
  const fallback = compiled.find((entry) => entry.route.path === "*");
  return fallback ? { route: fallback.route, params: { path } } : null;
}

/** Navigate to a hash path, e.g. ``navigate("/requirements/REQ-0003")``. */
export function navigate(path, { replace = false } = {}) {
  const normalized = path.startsWith("/") ? path : `/${path}`;
  const target = `#${normalized}`;
  if (replace) {
    history.replaceState(null, "", target);
    void resolve();
    return;
  }
  if (window.location.hash === target) {
    void resolve();
    return;
  }
  window.location.hash = target;
}

/** Re-render the current route with fresh data, bypassing the same-view update. */
export function reload() {
  void resolve({ force: true });
}

/** Register the route table. Call once before ``start``. */
export function defineRoutes(routes) {
  compiled = routes.map((route) => ({ route, ...compile(route.path) }));
}

/** Start listening to hash changes and render the initial route. */
export function start(config = {}) {
  notify = config;
  window.addEventListener("hashchange", () => void resolve());
  void resolve();
}

function releaseView() {
  if (view?.cleanup) {
    try {
      view.cleanup();
    } catch (error) {
      console.error("路由清理失败", error);
    }
  }
  view = null;
  currentKey = null;
}

function adoptView(result) {
  if (typeof result === "function") view = { cleanup: result };
  else if (result && typeof result === "object") view = result;
  else view = {};
}

async function resolve({ force = false } = {}) {
  const path = readPath();
  if (path === "/") {
    navigate("/board", { replace: true });
    return;
  }

  const matched = matchRoute(path);
  const key = matched?.route?.key ? matched.route.key(matched.params) : null;
  const canUpdate = Boolean(
    !force && key !== null && key === currentKey && typeof view?.update === "function",
  );

  currentPath = path;
  notify.onChange?.({
    path,
    route: matched?.route ?? null,
    params: matched?.params ?? {},
    sameView: canUpdate,
  });

  if (!matched) {
    controller?.abort();
    controller = null;
    releaseView();
    return;
  }

  if (canUpdate) {
    const current = controller;
    const ctx = {
      path,
      params: matched.params,
      signal: current?.signal ?? new AbortController().signal,
      navigate,
      reload,
      isCurrent: () => currentPath === path && !(current?.signal.aborted ?? false),
    };
    try {
      const handled = await view.update(ctx);
      if (handled !== false) return;
    } catch (error) {
      console.error("同视图更新失败，改为完整渲染", error);
    }
  }

  controller?.abort();
  controller = new AbortController();
  const active = controller;

  releaseView();

  const ctx = {
    path,
    params: matched.params,
    signal: active.signal,
    navigate,
    reload,
    isCurrent: () => currentPath === path && !active.signal.aborted,
  };

  try {
    const result = await matched.route.render(ctx);
    if (!active.signal.aborted) {
      adoptView(result);
      currentKey = key;
    }
  } catch (error) {
    if (active.signal.aborted || error?.name === "AbortError") return;
    notify.onError?.(error, { path, route: matched.route });
  }
}
