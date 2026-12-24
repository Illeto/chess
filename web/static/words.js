// Judgements in words, so that every page says the same thing about the same numbers.

import { count } from "./ui.js";

/** A share (0 to 1) of everything the mistakes cost. */
export function costWords(share) {
  if (share >= 0.65) return "most";
  if (share >= 0.42) return "about half";
  if (share >= 0.29) return "about a third";
  if (share >= 0.22) return "about a quarter";
  if (share >= 0.17) return "about a fifth";
  if (share >= 0.08) return "about a tenth";
  return "a small part";
}

const ENOUGH_GAMES = 10;
const ENOUGH_MOVES = 200;

/**
 * The newest ten games against the ten before, or null when there are too few to say anything.
 * Speaks of a change only when chance alone would seldom make one this big.
 */
export function comparison(trend) {
  const [before, now] = trend.slice(-2);
  if (!now || before.games < ENOUGH_GAMES || Math.min(before.moves, now.moves) < ENOUGH_MOVES) {
    return null;
  }
  const difference = now.mistakes_per_100 - before.mistakes_per_100;
  const chance = 100 * Math.sqrt(before.mistakes / before.moves ** 2 + now.mistakes / now.moves ** 2);
  const numbers = `${now.mistakes_per_100.toFixed(1)} big mistakes per 100 moves in your last ${now.games} games, ${before.mistakes_per_100.toFixed(1)} in the ${before.games} before.`;
  if (Math.abs(difference) < 1.64 * chance) {
    return { title: "No clear change yet", text: `${numbers} With this few games that can be chance.` };
  }
  return {
    title: difference < 0 ? "You make fewer big mistakes now" : "More big mistakes lately",
    text: numbers,
  };
}

/** A repeated opening mistake: how often, and what one of them costs. */
export function repeatWords({ moves_san: moves, move_san: move, count: times, times_reached: reached, win_loss: loss }) {
  const start = moves ? `After ${moves}` : "On the first move";
  const cost =
    loss < 10
      ? "It makes your game a little harder."
      : loss < 20
        ? "It makes your game clearly harder."
        : "It gives away a big part of your winning chances.";
  return `${start} you played ${move} in ${times} of ${count(reached, "recent game")}. ${cost}`;
}

/** The won game to bring home next: one that was begun, else the newest not won back yet. */
export const nextPlayout = (playouts) =>
  playouts.find((p) => p.status === "playing") || playouts.find((p) => !p.wins);
