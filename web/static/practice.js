// Practice: one position at a time. The server decides what comes next and what is right;
// this page shows it.

import { get, ofPlayer, page, playerId, post } from "./api.js";
import { Board, calm, Line, thumbnail } from "./board.js";
import { typedMoves } from "./typed.js";
import { $, busy, capital, count, day, el, failed, icon, loading, other, show, spoken, squares } from "./ui.js";

const category = document.body.dataset.category || "";
const query = new URLSearchParams(location.search);
const single = Number(query.get("card")) || 0; // just this one position
const comeFrom = /^\/p\/\d+\/[\w/?=&-]*$/.test(query.get("from") || "") ? query.get("from") : "";
const listPath = `today${category ? `?category=${category}` : ""}`;

const panel = $("#panel");
const board = new Board($("#board"), { keys: true });
const line = new Line(board);

const later = new Set(); // skipped for now
let card = null;
let habit = "";
let aiNotes = false;
let hinted = null;
let turn = 0; // goes up with every change, so that a late animation or answer is ignored
let missed = false; // a wrong move is on the board
let byKeyboard = false;

document.addEventListener("keydown", () => (byKeyboard = true), true);
document.addEventListener("pointerdown", () => (byKeyboard = false), true);

const pause = (ms) => new Promise((resolve) => setTimeout(resolve, calm() ? 0 : ms));

const primary = (text, onclick) =>
  el("button", { type: "button", class: "button primary", text, onclick });
const secondary = (text, work) => {
  const button = el("button", { type: "button", class: "button", text });
  button.addEventListener("click", () => busy(button, work));
  return button;
};

function actions(...buttons) {
  $("#actions").replaceChildren(...buttons.filter(Boolean));
  show($("#actions"), buttons.length > 0);
}

/** Shows the panel for a new state and reads its gist to screen readers. */
function present(words, content) {
  panel.replaceChildren(...content.filter(Boolean));
  $("#say").textContent = words;
}

// ---------- the score of this session, remembered for the day ----------

const today = new Date().toDateString();
const storageKey = `blunder-lab:practice:${playerId}:${category}`;
const session = (() => {
  const empty = { day: today, order: [], results: {}, missed: {} };
  try {
    const stored = JSON.parse(localStorage.getItem(storageKey));
    return stored && stored.day === today ? stored : empty;
  } catch {
    return empty;
  }
})();

function remember(id, result, about) {
  if (single) return;
  // The first try decides, later ones only repair.
  if (!session.results[id]) session.results[id] = result;
  if (about) session.missed[id] = { ...session.missed[id], ...about };
  try {
    localStorage.setItem(storageKey, JSON.stringify(session));
  } catch {
    // Private windows may refuse; the score is then only kept until a reload.
  }
}

function strip(summary) {
  const known = session.order.map((id) => (card && id === card.id ? "now" : session.results[id] || ""));
  const before = Math.max(0, summary.total - known.length - summary.remaining);
  const states = [...Array(before).fill("past"), ...known];
  while (states.length < summary.total) states.push("");
  return states.slice(0, summary.total);
}

function tally(summary) {
  if (single) return $("#tally").replaceChildren();
  const states = strip(summary);
  const position = states.indexOf("now") + 1 || Math.min(summary.done + 1, summary.total);
  return $("#tally").replaceChildren(
    squares(states, `${summary.done} of ${summary.total} done`),
    el("span", { text: card?.again ? "Second look" : `${position} of ${summary.total}` }),
  );
}

// ---------- choosing the next position ----------

function go() {
  return next().catch((error) => failed(panel, error, go));
}

async function next() {
  const mine = ++turn;
  line.pause();
  if (single) return card ? location.assign(comeFrom || page("today")) : open(single, false, mine);
  const { cards, summary } = await get(ofPlayer(listPath));
  if (mine !== turn) return undefined;
  // The list can change until the first answer, for example while games are still coming in.
  session.order = session.order.filter((id) => session.results[id] || cards.some((other) => other.id === id));
  for (const { id } of cards) if (!session.order.includes(id)) session.order.push(id);
  const waiting = cards.filter(({ id }) => !later.has(id));
  const item = waiting.find(({ id }) => !card || id !== card.id) || waiting[0];
  if (!item) return finish(cards, summary);
  return open(item.id, item.state === "again", mine, summary);
}

async function open(id, again, mine, summary) {
  const found = await get(ofPlayer(`cards/${id}${again ? "?again=1" : ""}`));
  if (mine !== turn) return;
  line.pause(); // it can be started again while the next position loads
  card = { ...found, again };
  hinted = null;
  if (summary) tally(summary);
  show($("#table"), true);
  show($("#summary"), false);
  board.show(card.fen, { side: card.side, last: card.context.last_move });
  ask();
}

function origin({ context, again }) {
  if (again) return "Second look: you missed this one earlier.";
  if (context.source === "lichess") return "A puzzle from Lichess that fits your weaknesses.";
  const seen = context.seen_before ? " You have practised it before." : "";
  if (context.times_reached) {
    return `You reached this position in ${count(context.times_reached, "recent game")}.${seen}`;
  }
  const when = day(context.date);
  const game = context.opponent ? `against ${context.opponent}${when ? `, ${when}` : ""}` : "";
  return `Move ${context.move_number} of your game ${game}.${seen}`.replace(" .", ".");
}

// ---------- asking for a move ----------

function ask() {
  const { side, step, check } = card;
  const title = step ? "Good. Now the next move." : "Find a good move";
  const you = `You play ${side}.${check ? " Your king is in check." : ""}`;
  present(
    `${title} ${you}${hinted ? ` ${hinted.text}` : ""}`,
    [
      el("p", { class: "turn" }, el("i", { class: `disc ${side}` }), you),
      el("h2", { text: title }),
      el("p", { class: "quiet", text: origin(card) }),
      card.moves_asked > 1 && !step && el("p", { class: "quiet", text: `${capital(["", "one", "two", "three"][card.moves_asked] || String(card.moves_asked))} moves in a row to find.` }),
      hinted
        ? el("div", { class: "notice hint" }, el("p", { text: hinted.text }), hinted.theme && el("p", { class: "quiet", text: `Kind of mistake: ${hinted.theme.toLowerCase()}.` }))
        : habit && el("p", { class: "habit" }, el("strong", { text: "Ask yourself: " }), habit),
    ],
  );
  if (hinted) board.mark({ hint: [hinted.square] });
  board.ask(card.legal, play);
  typed.open(byKeyboard);
  actions(
    hinted ? null : secondary("Hint", hint),
    secondary("Show answer", reveal),
    single ? null : secondary("Skip", skip),
  );
}

async function hint() {
  const mine = turn;
  const { id, step, fen, side } = card;
  try {
    const found = await post(ofPlayer(`cards/${id}/hint`), { step });
    remember(id, "late", { fen, side });
    if (mine !== turn) return; // moved on while it was on its way
    hinted = found;
    ask();
  } catch (error) {
    if (mine === turn) trouble(error);
  }
}

async function skip() {
  later.add(card.id);
  await go();
}

/** A problem that leaves the position as it was. */
function trouble(error) {
  board.show(card.fen, { side: card.side });
  ask();
  panel.prepend(el("p", { class: "notice bad", role: "alert", text: error.message }));
}

async function play(move) {
  const mine = ++turn;
  typed.close();
  actions();
  $("#say").textContent = "Checking.";
  panel.classList.add("checking");
  let result;
  try {
    result = await post(ofPlayer(`cards/${card.id}/answer`), { move, step: card.step });
  } catch (error) {
    if (mine === turn) trouble(error);
    return;
  } finally {
    panel.classList.remove("checking");
  }
  if (mine !== turn) return;
  if (!result.correct) await wrong(result, mine);
  else if (result.done) solved(result);
  else await carryOn(result, mine);
}

/** Right, and there is more to find: the opponent answers, then it is the player's turn. */
async function carryOn(result, mine) {
  const to = result.your_uci.slice(2, 4);
  board.show(result.your_fen, { last: result.your_uci });
  board.mark({ last: [result.your_uci.slice(0, 2)], good: [to] });
  present(`${result.verdict}`, [el("p", { class: "outcome good" }, icon("check"), el("span", { text: `${result.your_san}. ${result.verdict}` }))]);
  await pause(800);
  if (mine !== turn) return;
  hinted = null;
  card = { ...card, fen: result.fen, legal: result.legal, step: result.next_step, check: result.reply.san.includes("+") };
  await board.show(result.fen, { last: result.reply.uci, animate: true });
  if (mine !== turn) return;
  ask();
  $("#say").textContent = `${result.reply.san} is the reply: ${spoken(result.reply.san)}. Now the next move.`;
  panel.querySelector("h2").after(el("p", { text: `${capital(other(card.side))} answered ${result.reply.san}.` }));
}

// ---------- a wrong move ----------

async function wrong(result, mine) {
  remember(card.id, "late", { fen: card.fen, side: card.side });
  const { refutation } = result;
  const to = result.your_uci.slice(2, 4);
  board.show(result.your_fen, { last: result.your_uci });
  board.mark({ last: [result.your_uci.slice(0, 2)], bad: [to] });
  const again = primary("Try again", retry);
  present(
    `Not ${spoken(result.your_san)}. ${result.verdict}`,
    [
      el("p", { class: "outcome bad" }, icon("cross"), el("span", { text: `Not ${result.your_san}` })),
      el("p", { class: "verdict", text: result.verdict }),
      refutation && el("p", { class: "quiet", text: `${capital(other(card.side))} could then play ${spoken(refutation.san)} (${refutation.san}).` }),
    ],
  );
  missed = true;
  actions(again, hinted ? null : secondary("Hint", async () => { await back(); await hint(); }), secondary("Show answer", reveal));
  again.focus({ preventScroll: true });
  if (!refutation) return;
  await pause(700);
  if (mine !== turn) return;
  await board.show(refutation.fen, { last: refutation.uci, animate: true });
  if (mine === turn) board.arrows([{ move: refutation.uci, kind: "bad" }]);
}

function back() {
  turn += 1;
  missed = false;
  return board.show(card.fen, { side: card.side });
}

function retry() {
  back();
  ask();
}

// Reaching for a piece is as good as pressing "Try again".
$("#board").addEventListener("pointerdown", () => {
  if (missed) retry();
}, true);

// ---------- the end of a position ----------

async function reveal() {
  const mine = ++turn;
  missed = false;
  try {
    const sheet = await post(ofPlayer(`cards/${card.id}/reveal`));
    if (mine !== turn) return;
    remember(card.id, "late", { fen: card.fen, side: card.side });
    // Missed on the second look too: enough for today.
    if (card.again) later.add(card.id);
    explain(sheet, { icon: null, kind: "plain", text: `Best was ${sheet.best_san}`, words: capital(spoken(sheet.best_san)) }, 0);
  } catch (error) {
    trouble(error);
  }
}

function solved(result) {
  const best = result.your_uci === result.best_uci;
  if (result.clean) remember(card.id, "good");
  const words = best ? "" : ` The strongest was ${result.best_san}.`;
  explain(result, { icon: "check", kind: "good", text: `${result.your_san}. ${result.verdict}`, words: words.trim() }, best ? 2 * card.step + 1 : 0);
}

/** The result with the best line, the reason and the way on. ``from``: where the line starts. */
function explain(sheet, outcome, from) {
  const mine = ++turn;
  typed.close();
  board.stop();
  remember(card.id, session.results[card.id] || "late", { label: sheet.category_label, best: sheet.best_san });
  line.set({ start: sheet.start_fen, steps: sheet.line, side: card.side, kind: "good" });
  const played = sheet.played_san && !(sheet.note || "").includes(sheet.played_san) && sheet.played_san !== sheet.best_san;
  const note = el("p", { class: "why", text: sheet.note || "" });
  const onward = primary(single ? (comeFrom.includes("/games/") ? "Back to the game" : "Back") : "Next", () => busy(onward, () => go()));
  present(
    `${outcome.text} ${sheet.note || ""}`,
    [
      el("p", { class: `outcome ${outcome.kind}` }, outcome.icon && icon(outcome.icon), el("span", { text: outcome.text })),
      outcome.words && el("p", { class: "quiet", text: outcome.words }),
      sheet.note && note,
      played && el("p", { text: `In your game you played ${sheet.played_san}.` }),
      sheet.line.length > 0 && line.node,
      sheet.habit && el("p", { class: "habit" }, el("strong", { text: "Ask yourself: " }), sheet.habit),
      el("p", { class: "links" },
        aiNotes && sheet.finding_id && rephrase(sheet.finding_id, note),
        sheet.url && el("a", { href: sheet.url, target: "_blank", rel: "noopener", text: card.context.source === "lichess" ? "This puzzle on Lichess" : "The game online" })),
    ],
  );
  actions(onward);
  onward.focus({ preventScroll: true });
  line.go(from, false).then(async () => {
    await pause(900);
    if (mine === turn && line.index === from && !calm()) line.play();
  });
}

function rephrase(finding, note) {
  const button = el("button", { type: "button", class: "link", text: "Explain it in other words" });
  button.addEventListener("click", () =>
    busy(button, async () => {
      button.textContent = "Thinking of other words";
      try {
        const { text } = await post(ofPlayer(`findings/${finding}/ai-note`));
        note.textContent = text;
        button.remove();
      } catch (error) {
        button.textContent = error.message;
      }
    }),
  );
  return button;
}

// ---------- the end of the session ----------

function finish(cards, summary) {
  card = null;
  board.stop();
  tally({ ...summary, done: summary.total - 1 });
  show($("#table"), false);
  const box = $("#summary");
  show(box, true);

  if (!summary.total) {
    box.replaceChildren(
      el("h2", { text: "Nothing to practise here" }),
      el("p", { class: "lead", text: category ? "There are no positions for this one yet. Your moments from real games are under Weaknesses." : "No big mistakes were found in your games yet. More games will bring more to work on." }),
      el("p", { class: "actions" }, el("a", { class: "button primary", href: page(category ? "weaknesses" : "today"), text: "Back" })),
    );
    return;
  }

  const results = session.order.map((id) => session.results[id]).filter(Boolean);
  const right = results.filter((result) => result === "good").length;
  const left = cards.filter(({ id }) => !session.results[id]).map(({ id }) => id);
  const skipped = left.length;
  const takeUp = () => left.forEach((id) => later.delete(id));
  const revisit = session.order.filter((id) => session.results[id] === "late" && session.missed[id]);
  const title = !results.length ? "Practice done" : `${right} of ${results.length} right first time`;
  const lead = skipped
    ? `You skipped ${skipped}. ${skipped === 1 ? "It stays" : "They stay"} on today's list.`
    : revisit.length
      ? "The ones you missed come back in the next days, until they stick."
      : "Every one on the first try. They come back later, to make sure they stick.";

  const goBack = skipped
    ? el("button", { type: "button", class: "button primary", text: `Do the ${skipped === 1 ? "one" : skipped} you skipped`, onclick: () => { takeUp(); go(); } })
    : null;
  const more = secondary("Practise 10 more", async () => {
    try {
      const { cards: extra } = await post(ofPlayer("today/more"), category ? { category } : {});
      if (extra.length > cards.length) {
        takeUp();
        await go();
      } else more.replaceWith(el("p", { text: "There are no more positions right now." }));
    } catch (error) {
      more.after(el("p", { class: "notice bad", text: error.message }));
    }
  });
  const home = el("a", { class: `button${skipped ? "" : " primary"}`, href: page(category ? "weaknesses" : "today"), text: category ? "Back to Weaknesses" : "Done" });

  box.replaceChildren(...[
    el("h2", { class: "score", tabindex: "-1", text: title }),
    squares(strip({ ...summary, remaining: 0 }), title),
    el("p", { class: "lead", text: lead }),
    el("div", { class: "actions" }, goBack, home, more),
    revisit.length > 0 && el("h3", { text: "Worth another look" }),
    revisit.length > 0 && el("ul", { class: "revisit" }, revisit.map((id) => {
      const { fen, side, label, best } = session.missed[id];
      return el("li", null,
        el("a", { href: page(`practice?card=${id}&from=${encodeURIComponent(page("practice") + (category ? `?category=${category}` : ""))}`) },
          thumbnail(fen, side),
          el("span", null, el("strong", { text: label || "Position" }), best && el("small", { text: `Best was ${best}` }))));
    })),
  ].filter(Boolean));
  $("h2", box).focus();
}

// ---------- start ----------

const typed = typedMoves({
  onMove: async (move) => {
    board.stop();
    await play(move);
  },
});

if (comeFrom) {
  $("#leave").href = comeFrom;
  $("#leave").textContent = comeFrom.includes("/games/") ? "The game" : comeFrom.includes("/weaknesses") ? "Weaknesses" : "Practice";
}
get("/api/status").then((status) => (aiNotes = status.ai_notes)).catch(() => {});
if (category) {
  get(ofPlayer(`weaknesses/${category}`)).then(({ weakness }) => {
    habit = weakness.concept.habit;
    if (card && !hinted && !$(".habit", panel) && !$(".outcome", panel)) {
      panel.append(el("p", { class: "habit" }, el("strong", { text: "Ask yourself: " }), habit));
    }
  }).catch(() => {});
}
actions();
loading(panel);
go();
