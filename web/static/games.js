// The list of games, with filters that stay in the address.

import { get, ofPlayer, page } from "./api.js";
import { $, busy, capital, count, day, el, load } from "./ui.js";

const PAGE = 30;
const RESULTS = { win: "Won", loss: "Lost", draw: "Drew", unknown: "?" };
const form = $("#filters");

function filters() {
  const params = new URLSearchParams();
  for (const [name, value] of new FormData(form)) if (value.trim()) params.set(name, value.trim());
  return params;
}

function mistakes(game) {
  if (game.could_not_analyse) return el("span", { class: "quiet", text: "Could not be checked" });
  if (!game.big_moments) return el("span", { class: "quiet", text: "No big mistakes" });
  return el("span", { text: count(game.big_moments, "big mistake") });
}

function row(game) {
  const about = [day(game.date), game.time_class && capital(game.time_class), `you had ${game.side}`, game.opening];
  return el("li", null,
    el("a", { href: page(`games/${game.id}`) },
      el("span", { class: `result ${game.result}`, text: RESULTS[game.result] }),
      el("span", { class: "game-name" },
        el("strong", { text: game.opponent }),
        game.opponent_rating && el("small", { text: ` ${game.opponent_rating}` }),
        el("small", { class: "game-about", text: about.filter(Boolean).join(" · ") })),
      el("span", { class: "game-count" },
        mistakes(game),
        game.let_slip_ply && el("small", { text: "You were winning" }))));
}

async function show(offset = 0) {
  const params = filters();
  const address = params.toString();
  history.replaceState(null, "", address ? `?${address}` : location.pathname);
  const filtered = address !== "";
  params.set("limit", PAGE);
  params.set("offset", offset);
  const mine = (latest = Symbol("request"));
  const { total, games } = await get(ofPlayer(`games?${params}`));
  if (mine !== latest) return;
  const list = $("#games");
  if (offset) list.append(...games.map(row));
  else list.replaceChildren(...games.map(row));
  $("#total").textContent = total ? `${count(total, "game")}${filtered ? " found" : ", newest first"}` : "";
  if (!total) {
    list.replaceChildren(el("li", { class: "empty" },
      el("p", { text: filtered ? "No games match this." : "There are no games here yet." }),
      filtered
        ? el("button", { type: "button", class: "button", text: "Show all games", onclick: () => { for (const field of form.elements) field.value = ""; refresh(); } })
        : el("a", { class: "button", href: page("today"), text: "Go to Today" })));
  }
  const shown = offset + games.length;
  const more = el("button", { type: "button", class: "button", text: "Show more" });
  more.addEventListener("click", () =>
    busy(more, () => show(shown)).catch((error) => more.after(el("p", { class: "notice bad", text: error.message }))));
  $("#more").replaceChildren(...(shown < total ? [more] : []));
}

let latest = null;
let typing = 0;
const refresh = () => load($("#games"), () => show());

for (const [name, value] of new URLSearchParams(location.search)) {
  if (form.elements[name]) form.elements[name].value = value;
}
form.addEventListener("submit", (event) => event.preventDefault());
form.addEventListener("input", () => {
  clearTimeout(typing);
  typing = setTimeout(refresh, 200);
});
refresh();
