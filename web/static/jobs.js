// Following work that runs in the background on the server.

import { get, post } from "./api.js";
import { count } from "./ui.js";

const EVERY_MS = 700;
const PATIENCE = 8; // failed looks in a row before giving up

export const isActive = (job) => job.status === "queued" || job.status === "running";

const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** Calls ``onChange(job)`` until the job is over, and returns it. Survives short hiccups. */
export async function follow(job, onChange) {
  let failures = 0;
  for (;;) {
    onChange(job);
    if (!isActive(job)) return job;
    await wait(EVERY_MS);
    try {
      ({ job } = await get(`/api/jobs/${job.id}`));
      failures = 0;
    } catch (error) {
      failures += 1;
      if (error.code === "job_gone" || failures >= PATIENCE) throw error;
      await wait(EVERY_MS);
    }
  }
}

/** Makes ``button`` stop the job. Once is enough, so it stays off afterwards. */
export function stops(button, job) {
  button.disabled = job.cancelling;
  button.onclick = async () => {
    button.disabled = true;
    try {
      await post(`/api/jobs/${job.id}/cancel`);
    } catch {
      button.disabled = false;
    }
  };
}

/** What a job is doing, in words. */
export function describeJob(job) {
  if (job.cancelling) return "Stopping after this game.";
  if (job.status === "queued") return "Waiting for its turn.";
  if (job.phase === "fetching") return "Fetching your games.";
  if (job.phase === "repeats") return "Looking for opening mistakes you repeat.";
  if (job.phase === "downloading") {
    return job.total ? `${Math.floor((100 * job.done) / job.total)}% downloaded.` : "Downloading.";
  }
  if (job.phase === "analyzing") {
    const left = job.seconds_left === null ? "" : `, ${timeLeft(job.seconds_left)} left`;
    return `Game ${Math.min(job.done + 1, job.total)} of ${job.total}${left}.`;
  }
  return "Working.";
}

function timeLeft(seconds) {
  if (seconds < 50) return "less than a minute";
  return `about ${count(Math.round(seconds / 60), "minute")}`;
}

/** Sets a <progress> element from a job; without a known total it just shows activity. */
export function showProgress(bar, job) {
  if (job.status === "running" && job.total) {
    bar.max = job.total;
    bar.value = job.done;
  } else if (job.status === "done") {
    bar.max = bar.value = 1;
  } else bar.removeAttribute("value");
}

/** What came out of an analysis that has just finished. */
export function describeResult(result) {
  const failed = failedWords(result);
  if (!result.new_games) return failed || "No new games since last time.";
  const found = count(result.big_moments, "big mistake");
  return `${count(result.new_games, "new game")} added, with ${found} to learn from. ${failed}`.trim();
}

/** Games the engine could not get through, or "". */
export const failedWords = ({ failed_games: failed }) =>
  failed ? `${count(failed, "game")} could not be checked.` : "";
