// Starts the real server (scratch config, free port) and the real extension in Chromium, and opens
// a mock ChatGPT page. The test plays the LLM: it adds replies and reads what the bridge sends back.
const fs = require("fs"), os = require("os"), path = require("path"), net = require("net");
const { spawn, execFileSync } = require("child_process");
const puppeteer = require("puppeteer-core");

const REPO = path.resolve(__dirname, "..", "..");
const PYTHON = process.env.PYTHON || (process.platform === "win32" ? "python" : "python3");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const PAGE = `<html><body><div id="m"></div><form onsubmit="return false">
<textarea id="prompt-textarea" style="width:420px;height:200px"></textarea><button aria-label="Send">Send</button></form>
<script>window.sent = [];
document.querySelector("button").onclick = () => {
  const t = document.querySelector("textarea");
  if (t.value) { sent.push(t.value); t.value = ""; }
};</script></body></html>`;

// Google Chrome no longer loads unpacked extensions from the command line; Chromium still does.
function findChromium() {
  if (process.env.CHROMIUM_PATH) return process.env.CHROMIUM_PATH;
  const root = process.env.PLAYWRIGHT_BROWSERS_PATH || {
    win32: path.join(process.env.LOCALAPPDATA || "", "ms-playwright"),
    darwin: path.join(os.homedir(), "Library/Caches/ms-playwright"),
  }[process.platform] || path.join(os.homedir(), ".cache/ms-playwright");
  const builds = fs.existsSync(root) ? fs.readdirSync(root).filter((d) => /^chromium-\d+$/.test(d)) : [];
  builds.sort((a, b) => b.split("-")[1] - a.split("-")[1]);
  for (const build of builds)
    for (const exe of ["chrome-win64/chrome.exe", "chrome-win/chrome.exe", "chrome-linux64/chrome", "chrome-linux/chrome"]) {
      const file = path.join(root, build, exe);
      if (fs.existsSync(file)) return file;
    }
  throw new Error("Chromium not found: run `npx playwright install chromium` or set CHROMIUM_PATH");
}

const freePort = () => new Promise((resolve, reject) => {
  const s = net.createServer().on("error", reject);
  s.listen(0, "127.0.0.1", () => { const { port } = s.address(); s.close(() => resolve(port)); });
});

const block = (tool, args = {}, body) =>
  ["@@BRIDGE", `tool: ${tool}`, ...Object.entries(args).map(([k, v]) => `${k}: ${v}`),
    ...(body === undefined ? [] : ["---", body]), "@@END"].join("\n");

async function open({ mode = "auto", workspace } = {}) {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "bridge-e2e-"));
  const ws = workspace || path.join(tmp, "app");
  let browser, server;
  const close = async () => {
    if (browser) await browser.close().catch(() => {});
    if (server && server.exitCode === null) {
      const gone = new Promise((r) => server.once("exit", r));
      server.kill();
      await gone;
    }
    fs.rmSync(tmp, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
  };
  try {
    fs.mkdirSync(ws, { recursive: true });
    // copies, so the user's config.json, token and undo history are never touched
    fs.mkdirSync(path.join(tmp, "server"));
    for (const f of ["bridge_server.py", "system_prompt.md"])
      fs.copyFileSync(path.join(REPO, "server", f), path.join(tmp, "server", f));
    const ext = path.join(tmp, "extension");
    fs.cpSync(path.join(REPO, "extension"), ext, { recursive: true });
    const port = await freePort();
    fs.writeFileSync(path.join(tmp, "server", "config.json"), JSON.stringify({
      port, mode, workspace: ws, workspaces: { app: ws }, backup_sync: false, push_requests: false, auto_restart: false }));
    server = spawn(PYTHON, [path.join(tmp, "server", "bridge_server.py")], { stdio: "ignore" });
    server.on("error", () => {});

    browser = await puppeteer.launch({
      executablePath: findChromium(), headless: true, userDataDir: path.join(tmp, "profile"),
      ignoreDefaultArgs: ["--disable-extensions"],
      args: [`--disable-extensions-except=${ext}`, `--load-extension=${ext}`],
    });
    const target = await browser.waitForTarget((t) => t.type() === "service_worker", { timeout: 20000 });
    const worker = await target.worker();
    await worker.evaluate((url) => chrome.storage.local.set({ serverUrl: url, token: "" }), `http://127.0.0.1:${port}`);
    const page = await browser.newPage();
    await page.setViewport({ width: 900, height: 700 });
    await page.setRequestInterception(true);
    page.on("request", (r) => r.url().startsWith("https://chatgpt.com/")
      ? r.respond({ contentType: "text/html", body: PAGE }) : r.continue());

    const inPanel = (id, action) => page.evaluate((id, action) => {
      const el = document.querySelector("[data-llm-bridge-panel]")?.shadowRoot.getElementById(id);
      return !el ? "" : action === "click" ? el.click() : el.innerText;
    }, id, action);
    const until = async (what, condition, timeout = 20000) => {
      for (const end = Date.now() + timeout; Date.now() < end; await sleep(100)) {
        const value = await condition();
        if (value) return value;
      }
      throw new Error(`timed out: ${what}\npanel log:\n${await inPanel("log")}`);
    };
    const chat = {
      ws, page, until, close,
      file: (name) => path.join(ws, name),
      read: (name) => fs.readFileSync(path.join(ws, name), "utf8"),
      exists: (name) => fs.existsSync(path.join(ws, name)),
      click: (id) => inPanel(id, "click"),
      text: (id) => inPanel(id),
      sent: () => page.evaluate(() => window.sent),
      reply: (text, { finished = true } = {}) => page.evaluate((text, finished) => {
        const d = document.createElement("div"), pre = document.createElement("pre");
        d.setAttribute("data-chatgpt-assistant-response", "");
        if (finished) d.setAttribute("data-final-response", "");
        pre.textContent = text;
        d.append(pre);
        document.getElementById("m").append(d);
      }, text, finished),
      finish: () => page.evaluate(() => document.querySelector("#m").lastChild.setAttribute("data-final-response", "")),
      // add a reply and wait for the message the bridge sends back
      async answer(text, timeout) {
        const before = (await chat.sent()).length;
        await chat.reply(text);
        return until("an answer from the bridge", async () => (await chat.sent())[before], timeout);
      },
      async load(oldReply) {
        await until("the server", () => new Promise((r) =>
          net.connect(port, "127.0.0.1").on("connect", function () { this.end(); r(true); }).on("error", () => r(false))));
        await page.goto("https://chatgpt.com/");
        if (oldReply) await chat.reply(oldReply);
        await until("the panel to connect", async () => (await inPanel("log")).includes("Connected."));
        await sleep(3000); // the panel marks old replies as seen 2.5 s after it starts
      },
    };
    return chat;
  } catch (e) {
    await close();
    throw e;
  }
}

module.exports = { open, block, sleep, PYTHON, execFileSync };
