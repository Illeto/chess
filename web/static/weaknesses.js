// The ranking of weaknesses: how often, what it costs, how practice is going.

import { get, ofPlayer, page } from "./api.js";
import { thumbnail } from "./board.js";
import { $, busy, count, day, el, load, show, spoken, squares } from "./ui.js";
import { costWords, repeatWords } from "./words.js";

const MOST_SQUARES = 30;
const PHASES = { opening: "the opening", middlegame: "the middle of the game", endgame: "the endgame" };

/** Where most of them happen, if there is such a place. */
function phase(phases, total) {
  const [name, most] = Object.entries(phases).sort((a, b) => b[1] - a[1])[0] || [];
  return total >= 4 && most / total > 0.6 ? ` Mostly in ${PHASES[name]}.` : "";
}

function mastery({ total, seen, mastered, due }) {
  if (!total) return el("p", { class: "quiet", text: "No practice positions from your games yet; practice uses puzzles of this kind." });
  const words = `${mastered} of ${count(total, "position")} mastered${due ? `, ${due} due now` : ""}`;
  const shown = Math.min(total, MOST_SQUARES);
  const scaled = (n) => (n ? Math.max(1, Math.round((n * shown) / total)) : 0);
  const states = Array.from({ length: shown }, (_, i) =>
    i < scaled(mastered) ? "good" : i < scaled(seen) ? "begun" : "");
  return el("div", { class: "mastery" }, squares(states, words), el("p", { class: "quiet", text: `${words}.` }));
}

function moment(finding) {
  const when = day(finding.date);
  return el("li", null,
    el("a", { href: page(`games/${finding.game_id}?move=${finding.ply}`) },
      thumbnail(finding.fen, finding.side, finding.played.uci),
      el("span", null,
        el("strong", { text: `You played ${finding.played.san}`, title: spoken(finding.played.san) }),
        el("small", { text: finding.verdict }),
        el("small", { text: `Against ${finding.opponent}${when ? `, ${when}` : ""}` }))));
}

function card(weakness, games, first) {
  const { category, label, concept } = weakness;
  const list = el("ul", { class: "moments" }, weakness.examples.map(moment));
  const more = el("div", { class: "more" });
  if (weakness.count > weakness.examples.length) {
    const all = el("button", { type: "button", class: "button plain", text: `Show all ${weakness.count}` });
    all.addEventListener("click", () =>
      busy(all, async () => {
        const full = await get(ofPlayer(`weaknesses/${category}`));
        list.replaceChildren(...full.weakness.examples.map(moment));
        all.remove();
      }).catch((error) => more.append(el("p", { class: "notice bad", text: error.message }))));
    more.append(all);
  }
  const moments = el("details", { class: "see" }, el("summary", { text: "See the moments" }), list, more);
  if (location.hash === `#${category}`) moments.open = true;
  return el("li", { id: category, class: first ? "weakness first" : "weakness" },
    el("div", { class: "weakness-text" },
      el("h2", { text: label }),
      el("p", { class: "count", text: `${count(weakness.count, "time")}, in ${weakness.games_affected} of ${count(games, "game")}. That is ${costWords(weakness.share)} of what your mistakes cost you.${phase(weakness.phases, weakness.count)}` }),
      el("p", { text: concept.what }),
      el("details", { class: "advice", open: first },
        el("summary", { text: "What to do about it" }),
        el("p", { text: concept.why }),
        el("p", { text: concept.fix }),
        el("p", { class: "habit" }, el("strong", { text: "Ask yourself: " }), concept.habit))),
    el("div", { class: "weakness-side" },
      mastery(weakness.progress),
      el("a", { class: `button${first ? " primary" : ""}`, href: page(`practice?category=${category}`), "aria-label": `Practise: ${label}`, text: `Practise ${practiceSize(weakness)}`.trim() })),
    moments);
}

/** A session has up to ten positions; puzzles fill it up where there are matching ones. */
function practiceSize({ category, progress }) {
  const own = progress.total - progress.mastered;
  if (category !== "positional_other") return "10 positions";
  return own > 0 ? count(Math.min(10, own), "position") : "";
}

/** One opening mistake. The better move is only shown when asked for. */
function repeated(repeat) {
  const picture = el("div", null, thumbnail(repeat.fen, repeat.side));
  const way = el("div", { class: "actions" });
  if (repeat.card_id) {
    way.append(el("a", { class: "button small", href: page(`practice?card=${repeat.card_id}&from=${encodeURIComponent(page("weaknesses"))}`), text: "Find a better move" }));
  } else {
    const better = el("button", { type: "button", class: "button small", text: "Show a better move" });
    better.addEventListener("click", () =>
      busy(better, async () => {
        const { best } = (await get(ofPlayer(`repeats/${repeat.id}`))).repeat;
        picture.replaceChildren(thumbnail(repeat.fen, repeat.side, best.uci));
        way.replaceChildren(el("p", { text: `${best.san} is better: ${spoken(best.san)}.` }));
      }).catch((error) => way.append(el("p", { class: "notice bad", text: error.message }))));
    way.append(better);
  }
  return el("li", { class: "repeat" }, picture, el("div", null, el("p", { text: repeatWords(repeat) }), way));
}

load($("#ranking"), async () => {
  const [{ games, weaknesses }, { repeats }] = await Promise.all([
    get(ofPlayer("weaknesses")),
    get(ofPlayer("repeats")),
  ]);
  show($("#repeats"), repeats.length > 0);
  $("#repeat-list").replaceChildren(...repeats.map(repeated));
  if (!weaknesses.length) {
    $("#intro").textContent = games
      ? `No big mistakes in ${count(games, "game")}. Check for new games on the Today page.`
      : "There are no games here yet.";
    $("#ranking").replaceChildren(el("li", null, el("a", { class: "button", href: page("today"), text: "Go to Today" })));
    return;
  }
  $("#intro").textContent = `The moves that changed your last ${count(games, "game")} the most, sorted by what went wrong. Start at the top.`;
  $("#ranking").replaceChildren(...weaknesses.map((w, i) => card(w, games, i === 0)));
  if (location.hash) document.getElementById(location.hash.slice(1))?.scrollIntoView();
});
