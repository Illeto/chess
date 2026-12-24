// Progress: the practice habit, then two rates over time with how many games stand behind them.

import { get, ofPlayer, page } from "./api.js";
import { lineChart } from "./charts.js";
import { $, count, day, el, load } from "./ui.js";
import { comparison, nextPlayout } from "./words.js";

const form = $("#filters");
const rate = (value) => value.toFixed(value >= 10 ? 0 : 1);
const percent = (value) => `${Math.round(value)}%`;

function figure(value, label) {
  return el("div", null, el("strong", { text: value }), el("span", { text: label }));
}

function habit(stats) {
  const { cards, streak_days: streak, attempts, attempts_correct: right } = stats;
  if (!attempts) {
    return [el("p", { class: "lead" }, "Your practice will be counted here. ", el("a", { href: page("practice"), text: "Start with today's positions" }), ".")];
  }
  return [
    figure(streak, streak === 1 ? "day of practice in a row" : "days of practice in a row"),
    figure(percent((100 * right) / attempts), `right on the first try, of ${attempts}`),
    figure(cards.mastered, `of ${count(cards.total, "position")} mastered`),
  ];
}

const range = (group) =>
  group.from_date === group.to_date ? day(group.to_date) : `${day(group.from_date)} to ${day(group.to_date)}`;

function charts(trend) {
  if (!trend.length) return [el("p", { class: "empty", text: "No checked games of this kind yet." })];
  if (trend.length < 2) {
    const [only] = trend;
    return [
      el("div", { class: "figures" },
        figure(rate(only.mistakes_per_100), "big mistakes per 100 moves"),
        only.win_rate !== null && figure(percent(100 * only.win_rate), `won, of ${count(only.games, "game")}`)),
      el("p", { class: "quiet", text: "A line over time appears here once there are more than 10 games. Each point stands for 10 games." }),
    ];
  }
  const point = (group, value, extra) => ({
    value,
    label: day(group.to_date),
    sub: count(group.games, "game"),
    details: [extra, `${count(group.games, "game")}, ${range(group)}`],
  });
  const words = comparison(trend);
  return [
    el("p", { class: "lead" }, words ? el("strong", { text: `${words.title}. ` }) : "", words ? words.text : "There are too few games to say whether anything has changed."),
    el("div", { class: "chart-pair" },
      lineChart({
        title: "Big mistakes per 100 moves",
        points: trend.map((g) => point(g, g.mistakes_per_100, `${count(g.mistakes, "big mistake")} in ${g.moves} moves`)),
        show: rate,
      }),
      lineChart({
        title: "Games won",
        points: trend.map((g) => point(g, g.win_rate === null ? null : 100 * g.win_rate, `${g.wins} won, ${g.draws} drawn, ${g.losses} lost`)),
        show: percent,
        fixed: 100,
      })),
    el("details", { class: "as-table" },
      el("summary", { text: "Show the numbers" }),
      el("div", { class: "scroll-x" },
        el("table", null,
          el("thead", null, el("tr", null, ["Games played", "Games", "Won", "Drawn", "Lost", "Big mistakes", "Per 100 moves"].map((text) => el("th", { scope: "col", text })))),
          el("tbody", null, [...trend].reverse().map((g) =>
            el("tr", null, el("th", { scope: "row", text: range(g) }),
              [g.games, g.wins, g.draws, g.losses, g.mistakes, rate(g.mistakes_per_100)].map((text) => el("td", { text })))))))),
  ];
}

function facts({ winning_positions: winning }, playouts) {
  if (winning.games < 5) return [];
  const next = nextPlayout(playouts);
  return [
    el("h2", { text: "Bringing wins home" }),
    el("p", { text: `You won ${winning.won} of the ${winning.games} games in which you won or were clearly winning at some point. ${winning.let_slip ? `The other ${winning.let_slip} got away.` : "None got away."}` }),
    next && el("p", null, el("a", { class: "button", href: page(`playouts/${next.id}`), text: `Play the one against ${next.opponent} again` })),
  ].filter(Boolean);
}

async function draw() {
  const time = form.time_class.value;
  const [{ stats, trend }, { playouts }] = await Promise.all([
    get(ofPlayer(`progress${time ? `?time_class=${time}` : ""}`)),
    get(ofPlayer("playouts")),
  ]);
  $("#habit").replaceChildren(...habit(stats));
  $("#charts").replaceChildren(...charts(trend));
  $("#facts").replaceChildren(...facts(stats, playouts));
}

form.addEventListener("submit", (event) => event.preventDefault());
form.addEventListener("change", () => load($("#charts"), draw));
load($("#charts"), draw);
