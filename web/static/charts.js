// A small line chart: one series, a crosshair that finds the nearest point, keyboard included.

import { el, svg } from "./ui.js";

const HEIGHT = 210;
const EDGE = { top: 18, right: 46, bottom: 44, left: 40 };

/** A round number at or above ``value``, and the ticks up to it. */
function scale(value, fixed) {
  if (fixed) return { top: fixed, ticks: [0, fixed / 2, fixed] };
  const unit = 10 ** Math.floor(Math.log10(value || 1));
  const top = [1, 2, 3, 4, 5, 6, 8, 10].map((n) => n * unit).find((n) => n >= value * 1.05) || 10 * unit;
  return { top, ticks: [0, top / 2, top] };
}

/**
 * ``points``: [{value, label, sub, details}], oldest first; a null value leaves a gap.
 * ``show(value)`` writes a value, ``fixed`` sets the top of the scale.
 */
export function lineChart({ title, points, show, fixed }) {
  const known = points.filter((point) => point.value !== null);
  const { top, ticks } = scale(Math.max(...known.map((point) => point.value)), fixed);
  const tip = el("div", { class: "tip", hidden: true });
  const plot = svg("svg", {
    class: "chart",
    tabindex: "0",
    role: "img",
    "aria-label": `${title}: ${known.map((point) => `${point.label} ${show(point.value)}`).join(", ")}`,
  });
  const box = el("div", { class: "chart-box" }, plot, tip);
  let at = null;
  let x = () => 0;
  const y = (value) => EDGE.top + (HEIGHT - EDGE.top - EDGE.bottom) * (1 - value / top);

  function draw() {
    const width = box.clientWidth;
    if (!width) return;
    const inner = width - EDGE.left - EDGE.right;
    x = (i) => EDGE.left + (points.length > 1 ? (inner * i) / (points.length - 1) : inner / 2);
    plot.setAttribute("viewBox", `0 0 ${width} ${HEIGHT}`);
    plot.setAttribute("height", HEIGHT);
    const every = Math.ceil(points.length / Math.max(2, Math.floor(inner / 92)));
    const path = points
      .map((point, i) =>
        point.value === null ? "" : `${i && points[i - 1].value !== null ? "L" : "M"}${x(i)} ${y(point.value)}`)
      .join("");
    const lastKnown = points.findLastIndex((point) => point.value !== null);
    plot.replaceChildren(
      ...ticks.flatMap((tick) => [
        svg("line", { class: tick ? "grid" : "axis", x1: EDGE.left, x2: width - EDGE.right, y1: y(tick), y2: y(tick) }),
        svg("text", { class: "tick", x: EDGE.left - 8, y: y(tick) + 4, "text-anchor": "end", text: tick ? show(tick) : "0" }),
      ]),
      ...points.flatMap((point, i) => {
        if ((points.length - 1 - i) % every) return [];
        const side = i === 0 ? "start" : i === points.length - 1 ? "end" : "middle";
        const place = side === "start" ? x(i) - 8 : side === "end" ? x(i) + 24 : x(i);
        return [
          svg("text", { class: "tick", x: place, y: HEIGHT - 24, "text-anchor": side, text: point.label }),
          svg("text", { class: "tick sub", x: place, y: HEIGHT - 8, "text-anchor": side, text: point.sub }),
        ];
      }),
      svg("line", { class: "cross", y1: EDGE.top, y2: y(0), visibility: "hidden" }),
      svg("path", { class: "series", d: path }),
      ...points.flatMap((point, i) =>
        point.value === null ? [] : [svg("circle", { class: "dot", cx: x(i), cy: y(point.value), r: 4.5 })]),
      svg("text", { class: "end", x: x(lastKnown) + 9, y: y(points[lastKnown].value) + 5, text: show(points[lastKnown].value) }),
    );
  }

  function pick(i) {
    at = i;
    const cross = plot.querySelector(".cross");
    tip.hidden = i === null;
    cross.setAttribute("visibility", i === null ? "hidden" : "visible");
    if (i === null) return;
    const point = points[i];
    cross.setAttribute("x1", x(i));
    cross.setAttribute("x2", x(i));
    tip.replaceChildren(
      el("strong", { text: point.value === null ? "No results" : show(point.value) }),
      ...point.details.map((text) => el("span", { text })),
    );
    const left = Math.max(0, Math.min(x(i) - tip.offsetWidth / 2, box.clientWidth - tip.offsetWidth));
    tip.style.left = `${left}px`;
  }

  plot.addEventListener("pointermove", (event) => {
    const pointer = event.clientX - plot.getBoundingClientRect().left;
    let best = 0;
    points.forEach((_, i) => {
      if (Math.abs(x(i) - pointer) < Math.abs(x(best) - pointer)) best = i;
    });
    pick(best);
  });
  plot.addEventListener("pointerleave", () => pick(null));
  plot.addEventListener("focus", () => pick(points.length - 1));
  plot.addEventListener("blur", () => pick(null));
  plot.addEventListener("keydown", (event) => {
    const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (!step || at === null) return;
    event.preventDefault();
    pick(Math.max(0, Math.min(points.length - 1, at + step)));
  });
  new ResizeObserver(draw).observe(box);
  return el("figure", null, el("figcaption", { text: title }), box);
}
