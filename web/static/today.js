// Home: what to practise now, and the few things about recent games that are worth knowing.

import { get, ofPlayer, page, playerId, post } from "./api.js";
import { thumbnail } from "./board.js";
import { describeJob, describeResult, follow, showProgress, stops } from "./jobs.js";
import { $, ago, busy, count, day, el, load, show, squares } from "./ui.js";
import { comparison, costWords, nextPlayout, repeatWords } from "./words.js";

const { canUpdate, checked } = document.body.dataset;

// ---------- practice ----------

async function practice() {
  const { cards, summary } = await get(ofPlayer("today"));
  const hero = $("#practice");
  if (!summary.total) {
    hero.replaceChildren(
      el("div", null,
        el("h1", { text: "Nothing to practise yet" }),
        el("p", { class: "lead", text: "No big mistakes were found in these games. More games will bring more to work on." }),
      ),
    );
    return;
  }
  const { total, done, remaining } = summary;
  const state = (name) => cards.filter((card) => card.state === name);
  const due = state("due").length;
  const again = state("again").length;
  const puzzles = state("new").filter((card) => card.source === "lichess").length;
  const own = state("new").length - puzzles;
  const states = Array.from({ length: total }, (_, i) => (i < done ? "good" : i === done ? "now" : ""));
  const strip = squares(states, `${done} of ${total} done`);

  if (!remaining) {
    const more = el("button", { type: "button", class: "button big", text: "Practise 10 more" });
    more.addEventListener("click", () =>
      busy(more, async () => {
        const { cards: extra } = await post(ofPlayer("today/more"));
        if (extra.length) location.assign(page("practice"));
        else more.replaceWith(el("p", { text: "There are no more positions right now." }));
      }).catch((error) => more.after(el("p", { class: "notice bad", text: error.message }))),
    );
    hero.replaceChildren(
      el("div", null,
        el("h1", { text: "Done for today" }),
        strip,
        el("p", { class: "lead", text: `You finished all ${total} positions. The ones you missed come back over the next days.` }),
        more,
      ),
    );
    return;
  }

  const parts = [];
  if (again) parts.push(`${again} you missed earlier today`);
  if (due) parts.push(`${due} due for another look`);
  if (own) parts.push(`${own} new from your own games`);
  if (puzzles) parts.push(count(puzzles, "Lichess puzzle"));
  hero.replaceChildren(
    el("div", null,
      el("h1", { text: done ? `${count(remaining, "position")} to go` : `${count(remaining, "position")} for today` }),
      strip,
      el("p", { class: "lead", text: `${sentence(parts)} It takes about ${count(Math.max(1, Math.round(remaining * 0.7)), "minute")}.`.trim() }),
      el("a", { class: "button primary big", href: page("practice"), text: done ? "Carry on" : `Practise ${count(remaining, "position")}` }),
    ),
  );
  const first = await get(ofPlayer(`cards/${cards[0].id}?preview=1`));
  hero.append(
    el("a", { class: "hero-board", href: page("practice"), tabindex: "-1", "aria-hidden": "true" },
      thumbnail(first.fen, first.side)),
  );
}

function sentence(parts) {
  if (!parts.length) return "Puzzles that match your weaknesses.";
  const joined = parts.length > 1 ? `${parts.slice(0, -1).join(", ")} and ${parts.at(-1)}` : parts[0];
  return `${joined}.`;
}

// ---------- worth knowing ----------

async function notes() {
  const [{ games, weaknesses }, { repeats }, { playouts }, { trend }] = await Promise.all([
    get(ofPlayer("weaknesses")),
    get(ofPlayer("repeats")),
    get(ofPlayer("playouts")),
    get(ofPlayer("progress")),
  ]);
  const found = [
    weakness(weaknesses[0], games),
    repeated(repeats[0], repeats.length),
    slipped(nextPlayout(playouts)),
    change(trend),
  ].filter(Boolean);
  $("#notes").replaceChildren(...found);
}

const note = (title, text, link, picture) =>
  el("section", { class: `note${picture ? " with-picture" : ""}` },
    picture,
    el("div", null, el("h2", { text: title }), el("p", { text }), link));

function weakness(top, games) {
  if (!top) return null;
  return note(
    `Your costliest habit: ${top.label.charAt(0).toLowerCase()}${top.label.slice(1)}`,
    `It happened in ${top.games_affected} of your ${count(games, "game")} and makes up ${costWords(top.share)} of what your mistakes cost you.`,
    el("a", { class: "button", href: page(`practice?category=${top.category}`), text: "Practise just this" }),
  );
}

function repeated(repeat, total) {
  if (!repeat) return null;
  const links = el("div", { class: "actions" },
    repeat.card_id && el("a", { class: "button", href: page(`practice?card=${repeat.card_id}`), text: "Find a better move" }),
    total > 1 && el("a", { href: page("weaknesses#repeats"), text: `See all ${total}` }));
  return note(
    "An opening mistake you repeat",
    repeatWords(repeat),
    links,
    thumbnail(repeat.fen, repeat.side),
  );
}

function slipped(playout) {
  if (!playout) return null;
  const when = day(playout.date);
  return note(
    "A won game that got away",
    `You were clearly winning against ${playout.opponent}${when ? ` on ${when}` : ""}, but ${playout.game_result === "loss" ? "lost" : "only drew"}. Play on from here against the computer.`,
    el("a", { class: "button", href: page(`playouts/${playout.id}`), text: playout.status === "playing" ? "Carry on" : "Win it this time" }),
    thumbnail(playout.fen, playout.side),
  );
}

function change(trend) {
  const words = comparison(trend);
  if (!words) return null;
  return note(words.title, words.text, el("a", { class: "button", href: page("progress"), text: "See your progress" }));
}

// ---------- new games ----------

function lastChecked(when) {
  $("#last-checked").textContent =
    canUpdate === "1"
      ? `Games last checked ${ago(when)}.`
      : "These games came from a file. Add a newer file to get more.";
}

lastChecked(Number(checked));
const check = $("#check");
if (canUpdate !== "1") {
  check.replaceWith(el("a", { class: "button", href: "/setup", text: "Add a file" }));
}

async function watch(job) {
  show(check, false);
  show($("#last-checked"), false);
  show($("#check-progress"), true);
  stops($("#check-stop"), job);
  try {
    const ended = await follow(job, (now) => {
      $("#check-text").textContent = describeJob(now);
      showProgress($("#check-bar"), now);
    });
    if (ended.status === "failed") throw new Error(ended.error);
    const text = ended.status === "cancelled" ? "Stopped. Finished games are saved." : describeResult(ended.result);
    $("#update-notice").replaceChildren(el("p", { class: "notice good", text }));
    start();
  } catch (error) {
    $("#update-notice").replaceChildren(el("p", { class: "notice bad", text: error.message }));
  } finally {
    show($("#check-progress"), false);
    show($("#last-checked"), true);
    show(check, true);
    await get(`/api/players/${playerId}`).then(({ player }) => lastChecked(player.last_checked_at), () => {});
  }
}

check.addEventListener("click", () =>
  busy(check, async () => {
    $("#update-notice").replaceChildren();
    try {
      const { job } = await post(ofPlayer("update"));
      watch(job);
    } catch (error) {
      const fix = error.code === "engine_missing" ? el("a", { href: "/settings", text: "Open Settings" }) : null;
      $("#update-notice").replaceChildren(el("p", { class: "notice bad" }, `${error.message} `, fix));
    }
  }),
);

function start() {
  load($("#practice"), practice);
  load($("#notes"), notes);
}

start();
get("/api/jobs")
  .then(({ jobs }) => {
    const mine = jobs.find((job) => job.player_id === playerId);
    if (mine) watch(mine);
  })
  .catch(() => {});
