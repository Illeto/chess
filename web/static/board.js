// The one chessboard of the app, on top of cm-chessboard: showing positions, asking for a move
// (mouse, touch, arrow keys), marks and arrows, and stepping through a line of moves.

import { Chessboard, INPUT_EVENT_TYPE } from "./vendor/cm-chessboard/src/Chessboard.js";
import { Extension, EXTENSION_POINT } from "./vendor/cm-chessboard/src/model/Extension.js";
import { Svg } from "./vendor/cm-chessboard/src/lib/Svg.js";
import { Markers } from "./vendor/cm-chessboard/src/extensions/markers/Markers.js";
import { Arrows } from "./vendor/cm-chessboard/src/extensions/arrows/Arrows.js";
import { PromotionDialog } from "./vendor/cm-chessboard/src/extensions/promotion-dialog/PromotionDialog.js";
import { Accessibility } from "./vendor/cm-chessboard/src/extensions/accessibility/Accessibility.js";
import { capital, el, icon, spoken, svg } from "./ui.js";

const ASSETS = new URL("./vendor/cm-chessboard/assets/", import.meta.url).href;
const STEP_MS = 1000; // between two moves of a line that plays by itself

const marker = (name, slice, above) => ({
  class: `mark-${name}`,
  slice,
  position: above ? "above" : undefined,
});
const MARKS = {
  last: marker("last", "markerSquare"),
  good: marker("good", "markerSquare"),
  bad: marker("bad", "markerSquare"),
  hint: marker("hint", "markerSquare"),
};
const PICKED = marker("picked", "markerSquare");
const DOT = marker("dot", "markerDot", true);
const TAKE = marker("take", "markerBevel", true);
const ARROWS = { good: { class: "arrow-good" }, bad: { class: "arrow-bad" } };
const BADGES = { good: "M-4 0.5l3 3 5.5-6.5", bad: "M-3.6-3.6l7.2 7.2M3.6-3.6l-7.2 7.2" };

export const calm = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/** A tick or a cross on the corner of a square, so that colour is not the only sign. */
class Badges extends Extension {
  constructor(chessboard) {
    super(chessboard);
    this.badges = [];
    this.group = Svg.addElement(chessboard.view.markersTopLayer, "g", { class: "badges" });
    this.registerExtensionPoint(EXTENSION_POINT.afterRedrawBoard, () => this.draw());
  }

  set(badges) {
    this.badges = badges;
    this.draw();
  }

  draw() {
    this.group.replaceChildren();
    const view = this.chessboard.view;
    const size = view.squareWidth;
    for (const { square, kind } of this.badges) {
      const at = view.squareToPoint(square);
      const x = Math.min(at.x + size * 0.86, view.width - size * 0.2);
      const y = Math.max(at.y + size * 0.14, size * 0.2);
      this.group.append(
        svg(
          "g",
          { class: `badge-${kind}`, transform: `translate(${x} ${y}) scale(${size / 48})` },
          svg("circle", { r: 9 }),
          svg("path", { d: BADGES[kind] }),
        ),
      );
    }
  }
}

export class Board {
  /** ``keys``: arrow keys and Enter move pieces while the board has the focus. */
  constructor(node, { side = "white", keys = false } = {}) {
    this.legal = [];
    this.fen = "";
    this.chessboard = new Chessboard(node, {
      assetsUrl: ASSETS,
      assetsCache: false,
      orientation: side[0],
      style: { cssClass: "wood", animationDuration: calm() ? 0 : 260 },
      extensions: [
        { class: Markers, props: { autoMarkers: PICKED } },
        { class: Arrows, props: { headSize: 5, offsetFrom: 0.35, offsetTo: 0.3 } },
        { class: Badges },
        { class: PromotionDialog, props: { language: "en" } },
        {
          class: Accessibility,
          props: {
            language: "en",
            brailleNotationInAlt: false,
            movePieceForm: false,
            boardAsTable: false,
            piecesAsList: false,
            keyboardMoveInput: keys,
          },
        },
      ],
    });
    this.keys = keys;
    this.node = this.chessboard.view.svg;
    this.node.addEventListener("keydown", (event) => {
      if (event.key === "Escape") this.#hideMoves();
    });
  }

  /** Puts a position on the board and clears all marks. ``last`` is the move that led to it. */
  async show(fen, { side, last, animate = false } = {}) {
    this.stop();
    this.fen = fen;
    this.mark(last ? { last: [last.slice(0, 2), last.slice(2, 4)] } : {});
    this.arrows([]);
    this.#label();
    if (side && side[0] !== this.chessboard.getOrientation()) {
      await this.chessboard.setOrientation(side[0], false);
    }
    await this.chessboard.setPosition(fen, animate);
  }

  /** Lets the player move. ``onMove`` gets the move as "e2e4" or "e7e8q", once. */
  ask(legal, onMove) {
    this.stop();
    this.legal = legal;
    this.onMove = onMove;
    this.chessboard.enableMoveInput((event) => this.#input(event), this.fen.split(" ")[1]);
  }

  /** No more moves for now; lets go of a piece that was picked up. */
  stop() {
    const { visualMoveInput } = this.chessboard.view;
    if (!["waitForInputStart", "moveDone"].includes(visualMoveInput.moveInputState)) {
      visualMoveInput.setMoveInputState("reset");
    }
    if (this.chessboard.isMoveInputEnabled()) this.chessboard.disableMoveInput();
    this.chessboard.removeMarkers(PICKED);
    this.#hideMoves();
    this.onMove = null;
  }

  #input(event) {
    const { type, squareFrom: from, squareTo: to } = event;
    if (type === INPUT_EVENT_TYPE.moveInputStarted) {
      const moves = this.legal.filter((move) => move.startsWith(from));
      this.#hideMoves();
      for (const square of new Set(moves.map((move) => move.slice(2, 4)))) {
        this.chessboard.addMarker(this.chessboard.getPiece(square) ? TAKE : DOT, square);
      }
      return moves.length > 0;
    }
    if (type === INPUT_EVENT_TYPE.moveInputCanceled) this.#hideMoves();
    if (type !== INPUT_EVENT_TYPE.validateMoveInput) return undefined;
    const matching = this.legal.filter((move) => move.startsWith(from + to));
    if (!matching.length) {
      this.#hideMoves();
      return false;
    }
    // After the library has finished with this event and put the piece down.
    setTimeout(() => {
      this.#hideMoves();
      this.chessboard.removeMarkers(PICKED);
      if (matching[0].length === 5) this.#promote(from + to);
      else this.#moved(matching[0]);
    });
    return true;
  }

  #promote(move) {
    const colour = this.fen.split(" ")[1];
    this.chessboard.showPromotionDialog(move.slice(2, 4), colour, (choice) => {
      if (choice.piece) this.#moved(move + choice.piece[1]);
      else this.chessboard.setPosition(this.fen);
    });
  }

  #moved(move) {
    const { onMove } = this;
    this.stop();
    this.mark({ last: [move.slice(0, 2), move.slice(2, 4)] });
    if (onMove) onMove(move);
  }

  #hideMoves() {
    this.chessboard.removeMarkers(DOT);
    this.chessboard.removeMarkers(TAKE);
  }

  /** Colours squares, replacing earlier marks: {last: ["e2", "e4"], bad: ["e4"]}. */
  mark(marks) {
    for (const type of Object.values(MARKS)) this.chessboard.removeMarkers(type);
    const badges = [];
    for (const [kind, list] of Object.entries(marks)) {
      for (const square of list) {
        this.chessboard.addMarker(MARKS[kind], square);
        if (BADGES[kind]) badges.push({ square, kind });
      }
    }
    this.chessboard.getExtension(Badges).set(badges);
  }

  /** Draws arrows, replacing earlier ones: [{move: "e2e4", kind: "good"}]. */
  arrows(list) {
    this.chessboard.removeArrows();
    for (const { move, kind } of list) {
      this.chessboard.addArrow(ARROWS[kind], move.slice(0, 2), move.slice(2, 4));
    }
  }

  #label() {
    const how = this.keys ? "Chessboard. Arrow keys look around, Enter picks and places. " : "";
    this.node.setAttribute("aria-label", how + describe(this.fen));
  }
}

const NAMES = { k: "king", q: "queen", r: "rook", b: "bishop", n: "knight", p: "pawn" };

function* pieces(fen) {
  for (const [row, text] of fen.split(" ")[0].split("/").entries()) {
    let column = 0;
    for (const letter of text) {
      if (letter > "0" && letter < "9") column += Number(letter);
      else yield { letter, column: column++, row };
    }
  }
}

/** A position in words, for screen readers. */
function describe(fen) {
  const sides = { White: [], Black: [] };
  for (const { letter, column, row } of pieces(fen)) {
    const side = letter < "a" ? "White" : "Black";
    sides[side].push(`${NAMES[letter.toLowerCase()]} ${"abcdefgh"[column]}${8 - row}`);
  }
  const turn = fen.split(" ")[1] === "w" ? "White" : "Black";
  return `${turn} to move. White: ${sides.White.join(", ")}. Black: ${sides.Black.join(", ")}.`;
}

/** A small still picture of a position. ``move`` is marked on it. */
export function thumbnail(fen, side = "white", move = "") {
  const turned = side === "black";
  const place = (n) => 40 * (turned ? 7 - n : n);
  const corner = (square) => ({
    x: place(square.charCodeAt(0) - 97),
    y: place(8 - Number(square[1])),
  });
  const node = svg("svg", { class: "thumbnail", viewBox: "0 0 320 320", "aria-hidden": "true" });
  node.append(svg("rect", { width: 320, height: 320, class: "light" }));
  let dark = "";
  for (let i = 0; i < 64; i++) {
    if ((i + (i >> 3)) % 2) dark += `M${(i % 8) * 40} ${(i >> 3) * 40}h40v40h-40z`;
  }
  node.append(svg("path", { d: dark, class: "dark" }));
  for (const square of move ? [move.slice(0, 2), move.slice(2, 4)] : []) {
    node.append(svg("rect", { ...corner(square), width: 40, height: 40, class: "mark-last" }));
  }
  for (const { letter, column, row } of pieces(fen)) {
    const name = (letter < "a" ? "w" : "b") + letter.toLowerCase();
    node.append(
      svg("use", { href: `${ASSETS}pieces/standard.svg#${name}`, x: place(column), y: place(row) }),
    );
  }
  return node;
}

/** A line of moves under the board, with buttons to step through it. */
export class Line {
  /** ``onStep(index)``: called after each step; 0 is the start position. */
  constructor(board, { onStep } = {}) {
    this.board = board;
    this.onStep = onStep;
    const button = (name, label, action) =>
      el("button", { type: "button", class: "step", "aria-label": label, onclick: action }, icon(name));
    this.moves = el("ol", { class: "line-moves" });
    this.toStart = button("first", "Back to the position", () => this.go(0));
    this.previous = button("back", "Previous move", () => this.go(this.index - 1));
    this.next = button("forward", "Next move", () => this.go(this.index + 1));
    this.playing = button("play", "Play the moves", () => (this.timer ? this.pause() : this.play()));
    this.node = el(
      "div",
      { class: "line" },
      this.moves,
      el("div", { class: "steps" }, this.toStart, this.previous, this.playing, this.next),
    );
  }

  /** ``kind`` marks the first move as good or bad. */
  set({ start, steps, side, kind }) {
    this.pause();
    Object.assign(this, { start, steps, side, kind, index: 0 });
    const [, turn, , , , number] = start.split(" ");
    const offset = turn === "b" ? 1 : 0;
    this.moves.replaceChildren(
      ...steps.map((step, i) => {
        const ply = i + offset;
        const label = ply % 2 === 0 ? `${Number(number) + ply / 2}.` : i === 0 ? `${number}...` : "";
        return el(
          "li",
          { class: i % 2 === 0 ? "yours" : null },
          label && el("span", { class: "number", text: label }),
          el("button", {
            type: "button",
            text: step.san,
            title: capital(spoken(step.san)),
            onclick: () => this.go(i + 1),
          }),
        );
      }),
    );
    this.#buttons();
  }

  go(index, animate = true) {
    this.pause();
    return this.#go(index, animate);
  }

  #go(index, animate = true) {
    this.index = Math.max(0, Math.min(this.steps.length, index));
    const step = this.steps[this.index - 1];
    const { board, side } = this;
    const done = board.show(step ? step.fen : this.start, { side, last: step && step.uci, animate });
    if (step && this.index === 1 && this.kind) {
      board.mark({ last: [step.uci.slice(0, 2)], [this.kind]: [step.uci.slice(2, 4)] });
    }
    this.#buttons();
    if (this.onStep) this.onStep(this.index);
    return done;
  }

  /** Plays the rest by itself, or shows just the first move when motion is unwanted. */
  play() {
    if (this.index >= this.steps.length) this.#go(0);
    if (calm()) return void this.#go(this.index + 1);
    const step = () => {
      this.#go(this.index + 1);
      if (this.index >= this.steps.length) this.pause();
    };
    this.timer = setInterval(step, STEP_MS);
    this.#playButton();
    return undefined;
  }

  pause() {
    clearInterval(this.timer);
    this.timer = null;
    this.#playButton();
  }

  #playButton() {
    this.playing.replaceChildren(icon(this.timer ? "pause" : "play"));
    this.playing.setAttribute("aria-label", this.timer ? "Pause" : "Play the moves");
  }

  #buttons() {
    this.toStart.disabled = this.previous.disabled = this.index === 0;
    this.next.disabled = this.index >= this.steps.length;
    for (const [i, item] of [...this.moves.children].entries()) {
      const button = item.querySelector("button");
      if (i + 1 === this.index) {
        button.setAttribute("aria-current", "step");
        const box = this.moves;
        if (box.scrollHeight > box.clientHeight) box.scrollTop = item.offsetTop - box.offsetTop - 30;
      } else button.removeAttribute("aria-current");
    }
  }
}
