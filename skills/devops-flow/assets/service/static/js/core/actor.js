"use strict";

import { api } from "./api.js";

let identity = {
  actor: "",
  source: "unknown",
  user_id: null,
  username: null,
  nickname: null,
  locked: true,
  writable: false,
};

function actorInput() {
  return document.querySelector("#actor");
}

/** Actor recorded on writes. The server never trusts this client-side value. */
export function getActor() {
  return identity.actor || "";
}

/** Full identity resolved by the server from the platform login session. */
export function getIdentity() {
  return { ...identity };
}

function sourceLabel(source) {
  return {
    platform: "平台登录身份",
    local: "本地直连",
    unauthenticated: "未识别登录身份",
    error: "身份不可用",
  }[source] || "";
}

function applyIdentity(input) {
  const actorText = identity.actor || "未识别";
  const actorTitle = [sourceLabel(identity.source), identity.actor].filter(Boolean).join(" · ");
  input.readOnly = true;
  input.value = actorText;
  input.title = actorTitle;
  input.dataset.source = identity.source;

  document.querySelectorAll("[data-actor-display]").forEach((node) => {
    node.textContent = actorText;
    node.title = actorTitle;
  });

  const nickname = identity.nickname && identity.nickname !== identity.actor
    ? identity.nickname
    : "";
  const sourceText = nickname || sourceLabel(identity.source);
  document.querySelectorAll("#actor-source, [data-actor-source]").forEach((node) => {
    node.textContent = sourceText;
    node.title = sourceLabel(identity.source);
  });
}

/** Bind the Actor control to the server-resolved login identity (read-only). */
export async function initActor() {
  const input = actorInput();
  if (!input) return;

  input.readOnly = true;
  input.value = "识别中…";

  try {
    const data = await api("/me");
    identity = {
      actor: data.actor || "",
      source: data.source || "unknown",
      user_id: data.user_id || null,
      username: data.username || null,
      nickname: data.nickname || null,
      locked: Boolean(data.locked),
      writable: Boolean(data.writable),
    };
  } catch {
    identity = {
      ...identity,
      actor: "",
      source: "error",
      locked: true,
      writable: false,
    };
  }

  applyIdentity(input);
}
