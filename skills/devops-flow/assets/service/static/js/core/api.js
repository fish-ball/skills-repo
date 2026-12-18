"use strict";

const API_BASE = "api";

/**
 * Call the DevOps JSON API and unwrap the ``{ok, message, data}`` envelope.
 * Throws an Error with the business message when the call fails.
 */
export async function api(path, options = {}) {
  const { signal, headers, ...rest } = options;
  const response = await fetch(`${API_BASE}${path}`, {
    headers: { "Content-Type": "application/json", ...(headers || {}) },
    signal,
    ...rest,
  });

  const text = await response.text();
  let payload = {};
  try {
    payload = text ? JSON.parse(text) : {};
  } catch {
    payload = { message: text };
  }

  if (!response.ok || payload.ok === false) {
    let message = payload.message;
    if (!message && Array.isArray(payload.detail)) {
      message = payload.detail
        .map((item) => item.msg || JSON.stringify(item))
        .join("; ");
    }
    if (!message && payload.detail) message = String(payload.detail);
    throw new Error(message || `HTTP ${response.status}`);
  }
  return payload.data;
}

/** True when the failure was caused by router navigation aborting a request. */
export function isAbort(error) {
  return error?.name === "AbortError";
}
