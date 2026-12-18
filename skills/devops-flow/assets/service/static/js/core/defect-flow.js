"use strict";

import { api } from "./api.js";
import { chip } from "./ui.js";

const EMPTY_FLOW = { states: [], main_path: [], actions: [] };

let cache = null;

/**
 * Load the defect state machine (state labels, guidance, legal actions) once
 * per page load. It comes from `devopsctl`, so the console never hard-codes
 * status names or wording.
 */
export function loadDefectFlow(signal) {
  if (!cache) {
    const pending = api("/config", { signal }).then((config) => config.defect_flow || EMPTY_FLOW);
    cache = pending;
    // A failed or aborted load must not poison later views.
    pending.catch(() => {
      if (cache === pending) cache = null;
    });
  }
  return cache;
}

export function defectState(flow, status) {
  return (flow?.states || []).find((item) => item.status === status) || null;
}

export function defectLabel(flow, status) {
  if (!status) return "-";
  return defectState(flow, status)?.label || String(status);
}

/** Status chip with the Chinese label from the flow metadata. */
export function defectChip(flow, status) {
  return chip(status, defectLabel(flow, status));
}
