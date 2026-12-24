// Small helpers for building pages. Text always goes in as text, never as HTML.

const SVG = "http://www.w3.org/2000/svg";

export const $ = (selector, root = document) => root.querySelector(selector);

function fill(node, props, children) {
  for (const [name, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (name === "text") node.textContent = value;
    else node.setAttribute(name, value === true ? "" : value);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

export const el = (tag, props, ...children) =>
  fill(document.createElement(tag), props, children);

export const svg = (tag, props, ...children) =>
  fill(document.createElementNS(SVG, tag), props, children);

export function show(node, visible) {
  node.hidden = !visible;
}

const ICONS = {
  back: "M15 5l-7 7 7 7",
  forward: "M9 5l7 7-7 7",
  first: "M18 5l-7 7 7 7M7 5v14",
  last: "M6 5l7 7-7 7M17 5v14",
  play: "M8 5l11 7-11 7z",
  pause: "M8 5v14M16 5v14",
  check: "M5 12.5l4.5 4.5L19 7.5",
  cross: "M6 6l12 12M18 6L6 18",
};

export const icon = (name) =>
  svg(
    "svg",
    { class: "icon", viewBox: "0 0 24 24", "aria-hidden": "true" },
    svg("path", { d: ICONS[name] }),
  );

// ---------- states every page has ----------

/** What a part of a page shows while it loads. Appears late, so that fast loads do not flash. */
export function loading(node, text = "Loading") {
  node.replaceChildren(el("p", { class: "loading", role: "status", text }));
}

/** An error with a way out. */
export function failed(node, error, retry) {
  node.replaceChildren(
    el(
      "div",
      { class: "notice bad", role: "alert" },
      el("p", { text: error.message }),
      retry && el("button", { type: "button", class: "button", onclick: retry, text: "Try again" }),
    ),
  );
}

/** Loads part of a page: shows the loading state, then the result or the error. */
export async function load(node, work) {
  loading(node);
  try {
    await work();
  } catch (error) {
    if (!(error.status >= 0)) console.error(error);
    failed(node, error.status >= 0 ? error : new Error("This page could not be shown."), () =>
      load(node, work),
    );
  }
}

/** Runs what a button does once at a time, with the button disabled meanwhile. */
export async function busy(button, work) {
  if (button.disabled) return;
  button.disabled = true;
  try {
    await work();
  } finally {
    button.disabled = false;
  }
}

// ---------- words ----------

export const count = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

export const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);

const MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ");

/** 2026-01-04 as "4 Jan", with the year when it is not this one. */
export function day(date) {
  const [year, month, number] = String(date || "").split(/[-.]/).map(Number);
  if (!year || !month || !number) return "";
  const suffix = year === new Date().getFullYear() ? "" : ` ${year}`;
  return `${number} ${MONTHS[month - 1]}${suffix}`;
}

export function ago(seconds) {
  if (!seconds) return "never";
  const minutes = (Date.now() / 1000 - seconds) / 60;
  if (minutes < 2) return "just now";
  if (minutes < 60) return `${Math.round(minutes)} minutes ago`;
  if (minutes < 60 * 24) return `${count(Math.round(minutes / 60), "hour")} ago`;
  const days = Math.round(minutes / 60 / 24);
  return days === 1 ? "yesterday" : `${days} days ago`;
}

const PIECES = { K: "king", Q: "queen", R: "rook", B: "bishop", N: "knight" };

/** A move in words, for people who are still learning the notation: "bishop takes d4". */
export function spoken(san) {
  const clean = san.replace(/[+#!?]/g, "");
  const ending = san.includes("#") ? ", checkmate" : san.includes("+") ? ", check" : "";
  if (clean === "O-O") return `castle short${ending}`;
  if (clean === "O-O-O") return `castle long${ending}`;
  const [body, promotion] = clean.split("=");
  const piece = PIECES[body[0]] || "pawn";
  const words = [piece, body.includes("x") ? "takes" : "to", body.slice(-2)];
  if (promotion) words.push("and becomes a", PIECES[promotion]);
  return words.join(" ") + ending;
}

export const other = (side) => (side === "white" ? "black" : "white");

/** One small square per position, like a rank of the board. States colour them in. */
export function squares(states, label) {
  return el(
    "div",
    { class: "squares", role: "img", "aria-label": label },
    states.map((state) => el("i", { class: state || null })),
  );
}
