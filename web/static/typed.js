// The box for typing a move, for anyone who prefers or needs the keyboard.

import { $, show } from "./ui.js";

/**
 * ``onMove`` gets what was typed; the server reads "Nf3" as well as "g1f3". A move that is not
 * possible is refused by the server with a plain message, and costs nothing.
 */
export function typedMoves({ onMove }) {
  const form = $("#type-move");
  const input = $("#typed");
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const text = input.value.trim();
    if (text) onMove(text);
    else input.focus();
  });
  return {
    open(focus) {
      show(form, true);
      input.value = "";
      if (focus) input.focus({ preventScroll: true });
    },
    close: () => show(form, false),
    visible: () => !form.hidden,
  };
}
