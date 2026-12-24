// Playing on from a position that was won and got away, against a gentle engine.

import { get, ofPlayer, page, post } from "./api.js";
import { Board, calm } from "./board.js";
import { typedMoves } from "./typed.js";
import { $, busy, capital, count, day, el, failed, icon, loading, other, spoken, squares } from "./ui.js";

const id = Number(document.body.dataset.playoutId);
const path = ofPlayer(`playouts/${id}`);
const GOAL = 10; // still far ahead after this many moves counts as won

const board = new Board($("#board"), { keys: true });
const panel = $("#panel");
let state = null;
let last = null; // what the latest move did

const pause = (ms) => new Promise((resolve) => setTimeout(resolve, calm() ? 0 : ms));

function present(words, ...content) {
  panel.replaceChildren(...content.flat().filter(Boolean));
  $("#say").textContent = words;
}

function actions(...buttons) {
  $("#actions").replaceChildren(...buttons.filter(Boolean));
}

const button = (text, work, look = "") => {
  const node = el("button", { type: "button", class: `button ${look}`, text });
  node.addEventListener("click", () => busy(node, () => work().catch(trouble)));
  return node;
};

function tally() {
  const played = Math.min(state.moves_played, GOAL);
  $("#tally").replaceChildren(
    squares(Array.from({ length: GOAL }, (_, i) => (i < played ? "good" : i === played ? "now" : "")), `${played} of ${GOAL} moves played`),
    el("span", { text: `${played} of ${GOAL}` }),
  );
}

function render() {
  tally();
  typed.close();
  board.stop();
  const { side, status, opponent, date, tries, wins } = state;
  const link = el("a", { class: "button", href: page(`games/${state.game_id}?move=${state.ply}`), text: "See the game" });
  if (status === "new" || (state.finished && !last)) {
    const when = day(date);
    const before = tries ? ` You have tried ${count(tries, "time")} and won ${wins}.` : "";
    present(
      "You were clearly winning here.",
      el("p", { class: "turn" }, el("i", { class: `disc ${side}` }), `You play ${side}.`),
      el("h2", { text: "You were clearly winning here" }),
      el("p", { text: `This is your game against ${opponent}${when ? ` of ${when}` : ""}. It got away. Can you bring it home this time?` }),
      el("p", { class: "quiet", text: `Checkmate wins, and so does being far ahead after ${GOAL} moves. You can take back one move.${before}` }),
    );
    actions(button(tries ? "Try again" : "Start", begin, "primary"), link);
    return;
  }
  if (state.finished) {
    const won = status === "won";
    const title = { won: "Won", drawn: "A draw", lost: "Lost", given_up: "Stopped" }[status];
    present(
      `${title}. ${last.message || ""}`,
      el("p", { class: `outcome ${won ? "good" : "bad"}` }, icon(won ? "check" : "cross"), el("span", { text: title })),
      el("p", { class: "verdict", text: last.message || "The position stays here for another day." }),
    );
    const again = button(won ? "Play it again" : "Try again", begin, won ? "" : "primary");
    actions(
      !won && again,
      state.can_take_back && status !== "given_up" && button("Take back", takeBack),
      won && el("a", { class: "button primary", href: page("today"), text: "Back to Today" }),
      won && again,
      link,
    );
    return;
  }
  const check = last?.reply && last.reply.san.includes("+");
  present(
    last?.reply ? `${last.reply.san}: ${spoken(last.reply.san)}. ${last.message}` : "Your move.",
    el("p", { class: "turn" }, el("i", { class: `disc ${side}` }), `You play ${side}.${check ? " Your king is in check." : ""}`),
    el("h2", { text: "Your move" }),
    last?.reply && el("p", { text: `${capital(other(side))} played ${last.reply.san}: ${spoken(last.reply.san)}.` }),
    last?.message && el("p", { class: "notice hint", text: last.message }),
    state.moves_played >= GOAL && el("p", { class: "quiet", text: `That was ${GOAL} moves, and you are not far ahead yet. Play on, or stop and try again.` }),
  );
  board.ask(state.legal, play);
  typed.open(document.activeElement === document.body && document.body.dataset.keyboard === "1");
  actions(state.can_take_back && last?.before && button("Take back", takeBack), button("Stop", giveUp));
}

/** What went wrong, with the server's state to go on from. */
async function trouble(error) {
  try {
    state = (await get(path)).playout;
    await showBoard();
    render();
  } catch {
    // The message below says enough.
  }
  const fix = error.code === "engine_missing" && el("a", { href: "/settings", text: " Open Settings" });
  panel.prepend(el("p", { class: "notice bad", role: "alert" }, error.message, fix));
}

const showBoard = (animate = false) =>
  board.show(state.fen, { side: state.side, last: state.history.at(-1), animate });

async function begin() {
  state = (await post(`${path}/start`)).playout;
  last = null;
  await showBoard();
  render();
}

async function giveUp() {
  state = (await post(`${path}/give-up`)).playout;
  last = { message: "" };
  render();
}

/** The last pair of moves goes back; the server learns of it with the next move. */
async function takeBack() {
  const keep = state.history.slice(0, Math.floor((state.history.length - 1) / 2) * 2);
  const before = last.before;
  state = { ...state, ...before, history: keep, can_take_back: false, finished: false, status: "playing" };
  last = null;
  await showBoard(true);
  render();
}

async function play(move) {
  const before = { fen: state.fen, legal: state.legal, moves_played: state.moves_played };
  board.stop();
  typed.close();
  actions();
  $("#say").textContent = "Thinking.";
  panel.classList.add("checking");
  try {
    const result = await post(`${path}/move`, { move, history: state.history });
    last = { ...result, before };
    state = { ...state, ...result };
    if (result.reply) {
      await pause(350);
      await showBoard(true);
    } else board.show(result.fen, { last: result.your_uci });
    render();
  } catch (error) {
    await trouble(error);
  } finally {
    panel.classList.remove("checking");
  }
}

document.addEventListener("keydown", () => (document.body.dataset.keyboard = "1"), true);
document.addEventListener("pointerdown", () => delete document.body.dataset.keyboard, true);

const typed = typedMoves({ onMove: play });

async function start() {
  loading(panel);
  try {
    state = (await get(path)).playout;
    await showBoard();
    render();
  } catch (error) {
    failed(panel, error, start);
  }
}

start();
