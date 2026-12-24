// First start, and adding a player: ask for a name, then show the work until practice is ready.

import { get, post } from "./api.js";
import { describeJob, follow, isActive, showProgress } from "./jobs.js";
import { $, busy, count, day, el, icon, show } from "./ui.js";

const form = $("#start-form");
const username = $("#username");
const siteName = () => (form.site.value === "lichess" ? "Lichess" : "Chess.com");
const fromFile = () => $("#pgn").files.length > 0;

// ---------- asking ----------

function wording() {
  show($("#site-choice"), !fromFile());
  $("#username-label").textContent = fromFile()
    ? "Your name, as it is written in the file"
    : `Your ${siteName()} username`;
}

function problem(message) {
  const box = $("#start-error");
  box.textContent = message;
  show(box, Boolean(message));
}

form.addEventListener("change", wording);
wording();

form.addEventListener("submit", (event) => {
  event.preventDefault();
  busy($("#start"), async () => {
    problem("");
    if (!username.value.trim()) {
      problem(fromFile() ? "Type your name first." : `Type your ${siteName()} username first.`);
      username.focus();
      return;
    }
    const data = new FormData(form);
    if (fromFile()) data.set("site", "pgn");
    else data.delete("pgn");
    try {
      const { engine } = await get("/api/status");
      let installing = null;
      if (!engine.ready) installing = await startInstall();
      const { job } = await post("/api/players", fromFile() ? data : Object.fromEntries(data));
      await work(installing, job);
    } catch (error) {
      problem(error.message);
      username.focus();
    }
  });
});

async function startInstall() {
  try {
    return (await post("/api/engine/install")).job;
  } catch (error) {
    if (error.code === "engine_ready") return null;
    throw error;
  }
}

// ---------- working ----------

function stage(title) {
  const bar = el("progress", { "aria-label": title });
  const text = el("p", { text: "Waiting." });
  const mark = el("span", { class: "stage-mark" });
  const node = el("li", null, mark, el("div", null, el("h2", { text: title }), text, bar));
  $("#stages").append(node);
  show(bar, false);
  return {
    update(job) {
      text.textContent = describeJob(job);
      node.className = job.status === "running" ? "now" : "";
      show(bar, job.status === "running");
      showProgress(bar, job);
    },
    finish(words) {
      node.className = "done";
      mark.replaceChildren(icon("check"));
      text.textContent = words;
      show(bar, false);
    },
    fail() {
      node.className = "failed";
      mark.replaceChildren(icon("cross"));
      text.textContent = "This did not work.";
      show(bar, false);
    },
  };
}

function backToForm(message) {
  show($("#work"), false);
  show($("#ask"), true);
  problem(message);
  username.focus();
}

/** Shows both jobs until they are over, then opens the first practice. */
async function work(installing, analysis) {
  show($("#ask"), false);
  show($("#work"), true);
  $("#stages").replaceChildren();
  $("#found").replaceChildren();
  $("#work-problem").replaceChildren();
  $("#work-actions").replaceChildren();
  show($("#found-title"), false);
  $("#work-title").textContent = `Looking through the games of ${analysis.username}`;
  $("#work-title").focus();

  const engineStage = installing && stage("Getting the chess engine");
  const gamesStage = stage("Checking every move");
  if (installing) {
    const ended = await follow(installing, (job) => engineStage.update(job));
    if (ended.status !== "done") {
      engineStage.fail();
      await post(`/api/jobs/${analysis.id}/cancel`).catch(() => {});
      backToForm(ended.error || "The chess engine was not installed. Try again.");
      return;
    }
    engineStage.finish("Installed.");
  }

  const ended = await follow(analysis, (job) => {
    gamesStage.update(job);
    actions(job);
    if (job.player_id) tick(job.player_id);
  });
  $("#work-actions").replaceChildren();
  if (ended.status === "failed") {
    gamesStage.fail();
    backToForm(ended.error);
    return;
  }
  await finished(ended, gamesStage);
}

/** Practice can start before the last game is done. */
function actions(job) {
  const box = $("#work-actions");
  const ready = job.player_id && job.phase !== "fetching" && job.done >= 3;
  if (ready && !$("a", box)) {
    box.prepend(
      el("a", { class: "button", href: `/p/${job.player_id}/practice`, text: "Start practising now" }),
    );
  }
  if (!$("button", box) && isActive(job)) {
    const stop = el("button", { type: "button", class: "button plain", text: "Stop here" });
    stop.addEventListener("click", () => busy(stop, () => post(`/api/jobs/${job.id}/cancel`)));
    box.append(stop);
  }
}

let looking = false;
const known = new Set();

/** Games appear in the list as soon as they are finished. */
async function tick(player) {
  if (looking) return;
  looking = true;
  try {
    const { games } = await get(`/api/players/${player}/games?limit=200`);
    for (const game of games) {
      if (known.has(game.id)) continue;
      known.add(game.id);
      show($("#found-title"), true);
      const result = { win: "Won", loss: "Lost", draw: "Drew" }[game.result] || "Played";
      const text = game.could_not_analyse
        ? "could not be checked"
        : game.big_moments
          ? count(game.big_moments, "big mistake")
          : "no big mistakes";
      $("#found").prepend(
        el(
          "li",
          null,
          el("span", { text: `${result} against ${game.opponent}` }),
          el("small", { text: day(game.date) }),
          el("span", { class: "found-count", text }),
        ),
      );
    }
  } catch {
    // The list is a nicety; the job itself reports real problems.
  } finally {
    looking = false;
  }
}

async function finished(job, gamesStage) {
  const player = job.player_id;
  const { new_games: added = 0, big_moments: moments = 0 } = job.result || {};
  if (!player) return backToForm("Stopped. Nothing was saved.");
  gamesStage.finish(
    added
      ? `${count(added, "game")} checked, ${count(moments, "big mistake")} found.`
      : "There were no new games to check.",
  );
  const { cards } = await get(`/api/players/${player}/today`);
  const next = cards.length ? "practice" : "today";
  $("#work-title").textContent = cards.length ? "Your first practice is ready" : "All done";
  $("#work-actions").replaceChildren(
    el("a", {
      class: "button primary big",
      href: `/p/${player}/${next}`,
      text: cards.length ? `Practise ${count(cards.length, "position")}` : "Go to Today",
    }),
  );
  $("#work-title").focus();
  setTimeout(() => location.assign(`/p/${player}/${next}`), 2500);
  return undefined;
}

// ---------- a reload in the middle continues ----------

try {
  const { engine, jobs } = await get("/api/status");
  show($("#engine-note"), !engine.ready);
  const analysis = jobs.find((job) => job.kind === "analysis" && isActive(job));
  if (analysis) await work(jobs.find((job) => job.kind === "engine") || null, analysis);
  else username.focus();
} catch (error) {
  backToForm(error.message);
}
