// One game: its key moments, every move, and what would have been better.

import { get, ofPlayer, page, post } from "./api.js";
import { Board, Line } from "./board.js";
import { $, busy, capital, count, day, el, failed, icon, loading, show, spoken } from "./ui.js";

const id = Number(document.body.dataset.gameId);
const params = new URLSearchParams(location.search);
const RESULTS = { win: "You won", loss: "You lost", draw: "Draw", unknown: "Game" };

const board = new Board($("#board"));
const line = new Line(board);

let data = null;
let moments = []; // plies of the big mistakes
let ply = 0;
let full = {}; // explained mistakes by id

const big = (finding) => finding.study_worthy;
const findingAt = (at) => data.findings.find((finding) => finding.ply === at);

// ---------- moving through the game ----------

function goTo(target, { animate = true, address = true } = {}) {
  line.pause();
  ply = Math.max(0, Math.min(data.moves.length, target));
  const move = data.moves[ply - 1];
  const finding = findingAt(ply);
  board.show(move ? move.fen : data.start_fen, { side: data.game.side, last: move && move.uci, animate });
  if (finding && big(finding)) {
    board.mark({ last: [move.uci.slice(0, 2)], bad: [move.uci.slice(2, 4)] });
  }
  if (address) history.replaceState(null, "", ply ? `?move=${ply}` : location.pathname);
  marks();
  walk();
  moment(finding);
}

function walk() {
  const before = moments.filter((at) => at < ply).at(-1);
  const after = moments.find((at) => at > ply);
  const here = moments.indexOf(ply);
  const step = (name, label, target) =>
    el("button", { type: "button", class: "step", "aria-label": label, disabled: target === undefined || target < 0 || target > data.moves.length, onclick: () => goTo(target) }, icon(name));
  const jump = (text, target) =>
    el("button", { type: "button", class: "button small", disabled: target === undefined, onclick: () => goTo(target), text });
  const focused = document.activeElement?.getAttribute("data-walk");
  const buttons = [
    step("back", "Previous move", ply - 1),
    step("forward", "Next move", ply + 1),
    moments.length > 0 && jump("Previous mistake", before),
    moments.length > 0 && jump("Next mistake", after),
  ].filter(Boolean);
  buttons.forEach((button, i) => button.setAttribute("data-walk", i));
  $("#walk").replaceChildren(
    ...buttons,
    el("span", { class: "quiet", text: here >= 0 ? `${here + 1} of ${moments.length}` : "" }),
  );
  if (focused) {
    const same = buttons[focused];
    (same && !same.disabled ? same : buttons.find((button) => !button.disabled))?.focus();
  }
}

// ---------- the moment on the board ----------

function moment(finding) {
  const box = $("#moment");
  const move = data.moves[ply - 1];
  if (!finding) {
    const lines = [];
    if (!move) lines.push(overview());
    else lines.push(el("p", { class: "quiet", text: `${move.yours ? "You" : capital(data.game.opponent)} played ${move.san}: ${spoken(move.san)}.` }));
    if (data.game.let_slip_ply && ply === data.game.let_slip_ply) lines.push(...slipped());
    box.replaceChildren(...lines);
    return;
  }
  const title = el("h2", { text: `Move ${finding.move_number}: ${finding.played.san}` });
  const parts = [title, el("p", { class: "verdict", text: finding.verdict })];
  if (!big(finding)) {
    parts.push(el("p", { class: "quiet", text: "A small slip, not one of the moves that decided the game." }));
  } else {
    parts.push(el("p", { class: "tag", text: finding.category_label }));
  }
  const better = el("button", { type: "button", class: "button", text: "Show a better move" });
  better.addEventListener("click", () =>
    busy(better, () => explain(finding)).catch((error) => better.after(el("p", { class: "notice bad", text: error.message }))));
  const tryIt = big(finding) && el("button", { type: "button", class: "button primary", text: "Try it yourself" });
  if (tryIt) {
    tryIt.addEventListener("click", () =>
      busy(tryIt, async () => {
        const { card_id: card } = await post(ofPlayer(`findings/${finding.id}/card`));
        const from = `${location.pathname}?move=${finding.ply}`;
        location.assign(page(`practice?card=${card}&from=${encodeURIComponent(from)}`));
      }).catch((error) => tryIt.after(el("p", { class: "notice bad", text: error.message }))));
  }
  parts.push(el("div", { class: "actions" }, tryIt, better));
  box.replaceChildren(...parts);
  if (full[finding.id]) explain(finding);
}

/** The reason, and the two lines to compare: what happened and what was better. */
async function explain(finding) {
  full[finding.id] ||= (await get(ofPlayer(`findings/${finding.id}`))).finding;
  if (findingAt(ply) !== finding) return;
  const found = full[finding.id];
  const box = $("#moment");
  const choose = (which, play) => {
    for (const tab of tabs) tab.setAttribute("aria-pressed", String(tab.dataset.line === which));
    line.set({
      start: found.fen,
      side: finding.side,
      steps: which === "best" ? found.best_line : found.played_line,
      kind: which === "best" ? "good" : "bad",
    });
    line.go(play ? 0 : 1, false);
    if (play) line.play();
  };
  const tabs = [["best", `Better: ${found.best.san}`], ["played", `You played ${found.played.san}`]].map(([which, text]) =>
    el("button", { type: "button", class: "tab", "data-line": which, text, onclick: () => choose(which, true) }));
  $(".explained", box)?.remove();
  for (const button of box.querySelectorAll(".actions .button:not(.primary)")) button.remove();
  box.append(
    el("div", { class: "explained" },
      el("p", { class: "why", text: found.note }),
      el("div", { class: "pair", role: "group", "aria-label": "Which moves to show" }, tabs),
      line.node,
      found.habit && el("p", { class: "habit" }, el("strong", { text: "Ask yourself: " }), found.habit),
      el("details", { class: "engine" },
        el("summary", { text: "Engine details" }),
        el("p", { class: "quiet", text: `Stockfish gives your side ${found.engine_details.eval_before} before this move and ${found.engine_details.eval_after} after it. 1.00 is worth about a pawn.` }))),
  );
  choose("best", false);
}

function overview() {
  const n = moments.length;
  const text = data.game.could_not_analyse
    ? "This game could not be checked."
    : n
      ? `${count(n, "big mistake")} to look at.`
      : "No big mistakes in this game. Well played.";
  return el("div", { class: "panel-text" },
    el("p", { class: "verdict", text }),
    n > 0 && el("button", { type: "button", class: "button primary", text: "Go to the first one", onclick: () => goTo(moments[0]) }),
    slippedLink());
}

function slipped() {
  return [el("p", { text: "You were clearly winning here." }), slippedLink()].filter(Boolean);
}

function slippedLink() {
  return data.game.playout_id
    ? el("p", null, el("a", { href: page(`playouts/${data.game.playout_id}`), text: "Play the winning position again" }))
    : null;
}

// ---------- the score sheet ----------

function sheet() {
  const rows = new Map();
  for (const move of data.moves) {
    if (!rows.has(move.move_number)) rows.set(move.move_number, {});
    rows.get(move.move_number)[move.side] = move;
  }
  const cell = (move) => {
    if (!move) return el("td");
    const finding = findingAt(move.ply);
    const kind = finding ? (big(finding) ? "big" : "slip") : null;
    const label = { big: `${move.san}, big mistake`, slip: `${move.san}, small slip` }[kind];
    return el("td", null, el("button", { type: "button", "data-ply": move.ply, class: kind, "aria-label": label, onclick: () => goTo(move.ply), text: move.san }));
  };
  $("#moves").replaceChildren(
    ...[...rows].map(([number, { white, black }]) =>
      el("tr", null, el("th", { scope: "row", text: number }), cell(white), cell(black))));
}

function marks() {
  $("#moves [aria-current]")?.removeAttribute("aria-current");
  const button = $(`#moves [data-ply="${ply}"]`);
  const box = $(".sheet-box");
  if (!button) {
    box.scrollTop = 0;
    return;
  }
  button.setAttribute("aria-current", "step");
  box.scrollTop = button.closest("tr").offsetTop - box.clientHeight / 2 + 16;
}

document.addEventListener("keydown", (event) => {
  if (!data || event.target.closest("input, select, textarea") || event.ctrlKey || event.metaKey || event.altKey) return;
  const target = { ArrowLeft: ply - 1, ArrowRight: ply + 1, Home: 0, End: data.moves.length }[event.key];
  if (target === undefined) return;
  event.preventDefault();
  goTo(target);
});

// ---------- start ----------

async function start() {
  loading($("#moment"));
  try {
    data = await get(ofPlayer(`games/${id}`));
  } catch (error) {
    failed($("#moment"), error, start);
    return;
  }
  const { game } = data;
  moments = data.findings.filter(big).map((finding) => finding.ply);
  $("#title").textContent = `${RESULTS[game.result]} against ${game.opponent}`;
  document.title = `Against ${game.opponent} | Blunder Lab`;
  const about = [day(game.date), game.time_class && capital(game.time_class), `You had ${game.side}`, game.opening];
  $("#about").replaceChildren(
    about.filter(Boolean).join(" · "),
    ...(game.url ? [" · ", el("a", { href: game.url, target: "_blank", rel: "noopener", text: "Open online" })] : []),
  );
  show($(".sheet-box"), data.moves.length > 0);
  sheet();
  goTo(Number(params.get("move")) || 0, { animate: false, address: false });
}

start();
