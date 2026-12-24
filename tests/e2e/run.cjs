#!/usr/bin/env node
/*
 * Walks through the whole web interface in a real browser, with the sample games.
 *
 * Needs Stockfish (on PATH, in $STOCKFISH_EXECUTABLE or from `install-engine`), Python with
 * requirements.txt and requirements-web.txt, and Playwright with Chromium:
 *
 *     npm install --no-save playwright && npx playwright install chromium
 *     node tests/e2e/run.cjs
 *
 * PYTHON names the interpreter (default: python3, or python on Windows). SHOTS names a folder
 * for a picture of every step. Any script error, console error, failed request or page wider
 * than the screen fails the run.
 */

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const { chromium } = require("playwright");

const ROOT = path.resolve(__dirname, "..", "..");
const GAMES = path.join(ROOT, "tests", "fixtures", "sample_games.pgn");
// A queen up, and lost on time: the kind of game to play out.
const GOT_AWAY = `
[Event "Sample Game 5"]
[Site "https://www.chess.com/game/live/5"]
[Date "2026.01.05"]
[White "sample_player"]
[Black "opponent"]
[Result "0-1"]
[TimeControl "600"]

1. e4 e5 2. Nf3 Qh4 3. Nxh4 Nc6 4. Nf3 Nf6 5. d3 d6 6. Be2 Be7 7. O-O O-O 8. Nc3 a6
9. h3 h6 10. Be3 Re8 11. a3 Bf8 12. Qd2 Bd7 0-1
`;
const PYTHON = process.env.PYTHON || (process.platform === "win32" ? "python" : "python3");
const SIZES = { desktop: { width: 1280, height: 720 }, phone: { width: 390, height: 844 } };

const problems = [];
let base;
let shots = 0;

function freePort() {
  return new Promise((resolve, reject) => {
    const probe = net.createServer().once("error", reject);
    probe.listen(0, "127.0.0.1", () => {
      const { port } = probe.address();
      probe.close(() => resolve(port));
    });
  });
}

/** Starts the app on an empty library of its own; the real one is never touched. */
async function startServer(home) {
  const port = await freePort();
  const server = spawn(PYTHON, ["blunder_lab.py", "gui", "--no-open", "--port", String(port)], {
    cwd: ROOT,
    env: { ...process.env, BLAB_HOME: home, ANTHROPIC_API_KEY: "", BLAB_AI_PROVIDER: "" },
  });
  let output = "";
  for (const stream of [server.stdout, server.stderr]) stream.on("data", (data) => (output += data));
  server.once("error", (error) => (output += error));
  base = `http://127.0.0.1:${port}`;
  for (let i = 0; i < 100; i++) {
    if (server.exitCode !== null) break;
    if (await fetch(`${base}/api/status`).then((r) => r.ok, () => false)) return { server, log: () => output };
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  server.kill();
  throw new Error(`The server did not start:\n${output}`);
}

/** A page that reports everything going wrong on it. */
async function openPage(browser, size, options = {}) {
  const context = await browser.newContext({ viewport: SIZES[size], reducedMotion: "reduce", ...options });
  const page = await context.newPage();
  page.on("console", (message) => {
    if (["error", "warning"].includes(message.type())) problems.push(`${page.url()}: ${message.text()}`);
  });
  page.on("pageerror", (error) => problems.push(`${page.url()}: ${error.stack}`));
  page.on("request", (request) => {
    if (!request.url().startsWith(base) && !request.url().startsWith("data:")) {
      problems.push(`${page.url()} asked another server: ${request.url()}`);
    }
  });
  return page;
}

async function look(page, name) {
  await page.waitForLoadState("networkidle");
  const { width } = page.viewportSize();
  const wide = await page.evaluate(() => document.documentElement.scrollWidth);
  if (wide > width) problems.push(`${name} is ${wide}px wide on a ${width}px screen`);
  if (process.env.SHOTS) {
    fs.mkdirSync(process.env.SHOTS, { recursive: true });
    const file = `${String(++shots).padStart(2, "0")}-${name}-${width}.png`;
    await page.screenshot({ path: path.join(process.env.SHOTS, file) });
  }
}

const button = (page, name) => page.getByRole("button", { name, exact: true });

async function square(page, name) {
  const box = await page.locator(`#board rect[data-square="${name}"]`).boundingBox();
  return [box.x + box.width / 2, box.y + box.height / 2];
}

async function click(page, name) {
  await page.mouse.click(...(await square(page, name)));
}

// ---------- the steps ----------

async function setUp(page, home) {
  const file = path.join(home, "games.pgn");
  fs.writeFileSync(file, `${fs.readFileSync(GAMES, "utf8")}\n${GOT_AWAY}`);
  await page.goto(base);
  assert.match(page.url(), /\/setup$/, "an empty library starts with the setup");
  await look(page, "setup");
  await button(page, "Find my mistakes").click();
  await page.getByText("Type your Chess.com username first.").waitFor();
  await page.getByText("Options", { exact: true }).click();
  await page.selectOption("[name=thoroughness]", "quick");
  await page.setInputFiles("#pgn", file);
  await page.fill("#username", "sample_player");
  await button(page, "Find my mistakes").click();
  await page.waitForSelector("#work:not([hidden])");
  await page.waitForURL(/\/p\/\d+\/(practice|today)$/, { timeout: 90_000 });
  assert.match(page.url(), /practice$/, "the setup ends in the first practice");
  return Number(page.url().match(/\/p\/(\d+)\//)[1]);
}

/** Answers with the first legal move, tries again if that was wrong, then asks for the answer. */
async function practise(page, player) {
  let card = null;
  page.on("response", async (response) => {
    if (response.request().method() === "GET" && /\/cards\/\d+(\?|$)/.test(response.url())) {
      card = await response.json().catch(() => null);
    }
  });
  await page.goto(`${base}/p/${player}/practice`);
  await page.waitForSelector(".turn");
  await look(page, "practice");
  let wrong = false;
  let answered = false;
  for (let turn = 0; turn < 80; turn++) {
    await page.waitForSelector(":is(.turn, .outcome, .line, .score):visible");
    if (await page.locator(".score").isVisible()) break;
    if (await button(page, "Next").count()) {
      await button(page, "Next").click();
    } else if (!wrong) {
      const [from, to] = [card.legal[0].slice(0, 2), card.legal[0].slice(2, 4)];
      await click(page, from);
      await page.waitForSelector(".mark-dot, .mark-take");
      await click(page, to);
      await page.waitForSelector(".outcome, .line");
      if (await button(page, "Try again").count()) {
        wrong = true;
        await look(page, "practice-wrong");
        await button(page, "Try again").click();
        await button(page, "Hint").click();
        await page.waitForSelector(".notice.hint");
      }
    } else {
      await button(page, "Show answer").click();
      await page.waitForSelector(".line");
      if (!answered) await look(page, "practice-answer");
      answered = true;
    }
    await page.waitForTimeout(100);
  }
  await page.waitForSelector(".score");
  await look(page, "practice-summary");
}

/** The board by keyboard, and a pawn that promotes: on a position made for this. */
async function promote(page, player) {
  const { cards } = await (await fetch(`${base}/api/players/${player}/today`)).json();
  const { cards: all } = cards.length ? { cards } : await (await fetch(`${base}/api/players/${player}/today?more=5`)).json();
  const id = all[0]?.id;
  assert.ok(id, "there is a position to practise");
  const sent = [];
  await page.route(/\/cards\/\d+(\?.*)?$/, async (route) => {
    const response = await route.fetch();
    const card = await response.json();
    Object.assign(card, {
      fen: "7k/P7/8/8/8/8/8/K7 w - - 0 1",
      side: "white",
      legal: ["a7a8q", "a7a8r", "a7a8b", "a7a8n", "a1a2", "a1b1", "a1b2"],
      moves_asked: 1,
    });
    card.context.last_move = "";
    await route.fulfill({ response, json: card });
  });
  await page.route(/\/cards\/\d+\/answer$/, async (route) => {
    sent.push(route.request().postDataJSON());
    await route.fulfill({ status: 409, json: { error: "Only a test.", code: "test" } });
  });
  const promotions = () => sent.map((body) => Object.values(body).find((v) => /^[a-h]\d[a-h]\d/.test(v)));
  await page.goto(`${base}/p/${player}/practice?card=${id}`);
  await page.waitForSelector(".turn");
  await click(page, "a7");
  await click(page, "a8");
  await page.waitForSelector(".promotion-dialog-button");
  await look(page, "promotion");
  await page.locator('.promotion-dialog-button[data-piece="wn"]').click();
  await page.getByText("Only a test.").waitFor();
  assert.deepEqual(promotions(), ["a7a8n"], "the chosen piece is what the pawn becomes");
  await page.goto(`${base}/p/${player}/practice?card=${id}`);
  await page.waitForSelector(".turn");
  await page.locator("#board svg.cm-chessboard").focus();
  for (const key of ["Enter", "ArrowRight", "Enter"]) await page.keyboard.press(key); // a1, b1
  await page.getByText("Only a test.").waitFor();
  assert.equal(promotions()[1], "a1b1", "arrow keys and Enter move a piece");
  await page.unrouteAll();
}

async function games(page, player) {
  await page.goto(`${base}/p/${player}/games`);
  await page.waitForSelector(".games li");
  await look(page, "games");
  assert.equal(await page.locator(".games li").count(), 5);
  await page.locator("select").first().selectOption("loss");
  await page.waitForFunction(() => document.querySelectorAll(".games li").length < 5);
  await page.locator(".games a", { hasText: /\d big mistake/ }).first().click();
  await page.waitForSelector("#moves button");
  await look(page, "game");
  await button(page, "Next mistake").click();
  await button(page, "Show a better move").click();
  await page.waitForSelector(".pair");
  await page.locator('.tab[data-line="played"]').click();
  await page.waitForTimeout(300);
  await look(page, "game-explained");
  await button(page, "Try it yourself").click();
  await page.waitForURL(/practice\?card=/);
  await page.waitForSelector(".turn");
}

async function playOut(page, player) {
  await page.goto(`${base}/p/${player}/today`);
  await page.locator('a[href*="/playouts/"]').first().click();
  await page.waitForURL(/playouts/);
  const id = page.url().match(/playouts\/(\d+)/)[1];
  await page.waitForSelector("#actions button");
  if (await button(page, "Start").count()) await button(page, "Start").click();
  await page.waitForSelector("#typed");
  const { playout } = await (await fetch(`${base}/api/players/${player}/playouts/${id}`)).json();
  await page.fill("#typed", playout.legal[0]);
  await page.keyboard.press("Enter");
  await page.waitForSelector("text=/played|Checkmate|draw/i");
  await look(page, "playout");
}

async function otherPages(page, player) {
  for (const [name, ready] of [["today", "h1"], ["weaknesses", ".weakness"], ["progress", "#charts > *"]]) {
    await page.goto(`${base}/p/${player}/${name}`);
    await page.waitForSelector(ready);
    await look(page, name);
  }
  await page.goto(`${base}/p/${player}/weaknesses`);
  await page.getByText("See the moments").first().click();
  await page.waitForSelector(".moments a");
}

async function removePlayer(page) {
  await page.goto(`${base}/settings`);
  const remove = page.getByRole("button", { name: /^Remove/ });
  await remove.click();
  await page.waitForSelector("dialog[open]");
  await look(page, "settings-remove");
  await button(page, "Keep it").click();
  assert.equal(await page.locator("dialog[open]").count(), 0);
  await remove.click();
  await page.locator("dialog[open] .danger").click();
  await page.waitForFunction(() => fetch("/api/status").then((r) => r.json()).then((s) => !s.players.length));
}

async function main() {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "blunder-lab-e2e-"));
  const { server, log } = await startServer(home);
  const browser = await chromium.launch();
  try {
    const desktop = await openPage(browser, "desktop");
    const phone = await openPage(browser, "phone", { hasTouch: true, colorScheme: "dark" });
    const step = async (name, work) => {
      const start = Date.now();
      const result = await work();
      console.log(`ok   ${name} (${((Date.now() - start) / 1000).toFixed(1)} s)`);
      return result;
    };
    const player = await step("setup with a PGN file", () => setUp(desktop, home));
    await step("practice", () => practise(desktop, player));
    await step("promotion and keyboard", () => promote(desktop, player));
    for (const [name, page] of [["desktop", desktop], ["phone", phone]]) {
      await step(`games, ${name}`, () => games(page, player));
      await step(`playing it out, ${name}`, () => playOut(page, player));
      await step(`the other pages, ${name}`, () => otherPages(page, player));
    }
    await step("removing the player", () => removePlayer(desktop));
    // A refused request is reported by the browser itself; the promotion step provokes two.
    const real = problems.filter((text) => !/status of 409/.test(text));
    assert.deepEqual(real, [], "nothing went wrong in the browser");
  } catch (error) {
    console.error(problems.join("\n"));
    console.error(log());
    throw error;
  } finally {
    await browser.close();
    const gone = new Promise((resolve) => server.once("exit", resolve));
    server.kill();
    await gone;
    fs.rmSync(home, { recursive: true, force: true, maxRetries: 5 });
  }
  console.log("Everything works.");
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
