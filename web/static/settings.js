// Settings: players, the engine, more puzzles, and games from version 1.

import { get, post, remove } from "./api.js";
import { describeJob, describeResult, follow, isActive, showProgress, stops } from "./jobs.js";
import { $, ago, busy, count, day, el, load, show } from "./ui.js";

const problem = (error) => el("p", { class: "notice bad", role: "alert", text: error.message });

/** Follows a job inside ``box``; resolves with the finished job, or null after a problem. */
async function run(box, job, title) {
  const text = el("p");
  const bar = el("progress", { "aria-label": title });
  const stop = el("button", { type: "button", class: "button small", text: "Stop" });
  stops(stop, job);
  box.replaceChildren(el("div", { class: "working" }, text, bar, stop));
  try {
    const ended = await follow(job, (now) => {
      text.textContent = describeJob(now);
      showProgress(bar, now);
    });
    if (ended.status === "failed") throw new Error(ended.error);
    return ended;
  } catch (error) {
    box.replaceChildren(problem(error));
    return null;
  }
}

/** A button that starts a job and shows it in its own place. */
function starter(box, text, path, title, after, body) {
  const button = el("button", { type: "button", class: "button", text });
  button.addEventListener("click", () =>
    busy(button, async () => {
      try {
        const { job } = await post(path, body);
        if (await run(box, job, title)) after();
      } catch (error) {
        button.after(problem(error));
      }
    }));
  return button;
}

// ---------- players ----------

function confirmRemoval(player) {
  const dialog = $("#confirm");
  $("#confirm-title").textContent = `Remove ${player.display}?`;
  $("#confirm-text").textContent = `This deletes ${count(player.games, "game")} and all practice of ${player.display} from this computer. It cannot be undone. The games on ${player.can_update ? player.site_name : "your own disk"} stay.`;
  $("#confirm-yes").textContent = `Remove ${player.display}`;
  $("#confirm-no").onclick = () => dialog.close();
  $("#confirm-yes").onclick = () =>
    busy($("#confirm-yes"), async () => {
      try {
        await remove(`/api/players/${player.id}`);
        location.reload();
      } catch (error) {
        dialog.close();
        $("#players").after(problem(error));
      }
    });
  dialog.showModal();
}

function players(list) {
  $("#players").replaceChildren(
    ...list.map((player) =>
      el("li", null,
        el("div", null,
          el("a", { href: `/p/${player.id}/today`, text: player.display }),
          el("small", { text: `${player.site_name}, ${count(player.games, "game")}, last checked ${ago(player.last_checked_at)}` })),
        el("button", { type: "button", class: "button small", "aria-label": `Remove ${player.display}`, text: "Remove", onclick: () => confirmRemoval(player) }))),
  );
  if (!list.length) $("#players").replaceChildren(el("li", { class: "empty", text: "No players yet." }));
}

// ---------- engine and puzzles ----------

function engine(status) {
  const box = $("#engine");
  const job = status.jobs.find((one) => one.kind === "engine");
  if (job) run(box, job, "Engine download").then((ended) => ended && start());
  else if (status.engine.ready) {
    box.replaceChildren(
      el("p", { class: "ok", text: "Installed and ready." }),
      starter(box, "Install it again", "/api/engine/install", "Engine download", start, { again: true }));
  }
  else box.replaceChildren(starter(box, "Install Stockfish (about 80 MB)", "/api/engine/install", "Engine download", start));
}

function puzzles(status) {
  const box = $("#puzzles");
  const job = status.jobs.find((one) => one.kind === "puzzles");
  const number = status.puzzles.count.toLocaleString("en");
  if (job) run(box, job, "Puzzle download").then((ended) => ended && start());
  else if (status.puzzles.source === "full") {
    box.replaceChildren(el("p", { class: "ok", text: `${number} puzzles on this computer.` }));
  } else {
    box.replaceChildren(
      el("p", { text: `${number} puzzles are included. You can get about 300,000 more, which is a 300 MB download and takes a few minutes.` }),
      starter(box, "Get more puzzles", "/api/puzzles/download", "Puzzle download", start));
  }
}

// ---------- version 1 ----------

async function oldRuns(status) {
  const { runs } = await get("/api/old-runs");
  const box = $("#old-progress");
  const active = status.jobs.filter((job) => job.kind === "import" && isActive(job));
  const useful = runs.filter((entry) => entry.new_games > 0);
  show($("#old"), active.length > 0 || useful.length > 0);
  const watch = async (jobs) => {
    $("#old-runs").replaceChildren();
    const texts = [];
    for (const job of jobs) {
      const ended = await run(box, job, `Games of ${job.username}`);
      if (!ended) return;
      texts.push(ended.status === "done" ? `${job.username}: ${describeResult(ended.result)}` : `${job.username}: stopped.`);
    }
    box.replaceChildren(...texts.map((text) => el("p", { class: "notice good", text })));
    players((await get("/api/players")).players);
  };
  if (active.length) return void watch(active.reverse());
  $("#old-runs").replaceChildren(
    ...useful.map((entry) => {
      const button = el("button", { type: "button", class: "button small", "aria-label": `Bring in ${entry.username}, ${day(entry.date)}`, text: "Bring in" });
      button.addEventListener("click", () =>
        busy(button, async () => {
          try {
            const { jobs } = await post("/api/old-runs/import", { ids: [entry.id] });
            await watch(jobs);
          } catch (error) {
            box.replaceChildren(problem(error));
          }
        }));
      return el("li", null,
        el("div", null, entry.username, el("small", { text: `${day(entry.date)}, ${count(entry.new_games, "game")} not in your library` })),
        button);
    }));
  return undefined;
}

// ---------- start ----------

async function start() {
  await load($("#players"), async () => {
    const status = await get("/api/status");
    players(status.players);
    engine(status);
    puzzles(status);
    $("#version").textContent = `Blunder Lab ${status.version}. Free software under the GPL. Your data stays on this computer.`;
    await oldRuns(status);
  });
}

start();
