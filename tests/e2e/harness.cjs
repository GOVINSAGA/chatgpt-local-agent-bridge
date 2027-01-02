// Starts the real server (scratch config, free port) and the real extension in Chromium, and opens
// a mock ChatGPT page. The test plays the LLM: it adds replies and reads what the bridge sends back.
const fs = require("fs"), os = require("os"), path = require("path"), net = require("net");
const { spawn, execFileSync } = require("child_process");
const puppeteer = require("puppeteer-core");

const REPO = path.resolve(__dirname, "..", "..");
const PYTHON = process.env.PYTHON || (process.platform === "win32" ? "python" : "python3");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Mock chat pages with the parts of the real ones that the extension depends on. Each defines
// addReply(text, finished), finishReply() and sent (the messages the bridge sent).
const SITES = {
  chatgpt: {
    url: "https://chatgpt.com/",
    html: `<html><body><div id="m"></div><form onsubmit="return false">
<textarea id="prompt-textarea" style="width:420px;height:200px"></textarea><button aria-label="Send">Send</button></form>
<script>window.sent = [];
document.querySelector("button").onclick = () => {
  const t = document.querySelector("textarea");
  if (t.value && !document.querySelector("aside")) { sent.push(t.value); t.value = ""; }
};
window.fill = () => document.querySelector("form").insertAdjacentHTML("afterbegin", '<aside role="status" aria-live="polite"><h3>Context window full</h3>Start a new chat</aside>');
window.addReply = (text, finished) => {
  const d = document.createElement("div"), pre = document.createElement("pre");
  d.setAttribute("data-chatgpt-assistant-response", "");
  pre.textContent = text;
  d.append(pre);
  document.getElementById("m").append(d);
  if (finished) finishReply();
};
window.finishReply = () => document.getElementById("m").lastChild.setAttribute("data-final-response", "");
</script></body></html>`,
  },
  // As seen on gemini.google.com, Dec 2026: a Quill editor that takes a paste a moment later, a hidden
  // editable "clipboard" box next to it, no form, and a Send button that exists only when there is text.
  gemini: {
    url: "https://gemini.google.com/app",
    html: `<html><body><div id="m"></div><rich-textarea>
<div class="ql-editor" contenteditable="true" style="width:420px;min-height:40px"></div>
<div class="ql-clipboard" contenteditable="true" tabindex="-1" style="position:absolute;left:-10000px"></div></rich-textarea>
<div id="buttons"></div>
<script>window.sent = [];
const editor = document.querySelector(".ql-editor"), buttons = document.getElementById("buttons");
document.querySelector("rich-textarea").addEventListener("paste", (e) => {
  e.preventDefault();
  const text = e.clipboardData.getData("text/plain");
  setTimeout(() => { editor.innerText = text; }, 400);
});
setInterval(() => {
  const text = editor.innerText.trim();
  if (!text) buttons.innerHTML = "";
  else if (!buttons.firstChild) {
    const b = document.createElement("button");
    b.setAttribute("aria-label", "Send message");
    b.onclick = () => { sent.push(editor.innerText); editor.innerText = ""; };
    buttons.append(b);
  }
}, 50);
window.addReply = (text, finished) => {
  const d = document.createElement("model-response");
  d.innerHTML = '<div class="model-response-text"><message-content><div aria-busy="true"><pre><code></code></pre></div></message-content></div>';
  d.querySelector("code").textContent = text;
  document.getElementById("m").append(d);
  if (finished) finishReply();
};
window.finishReply = () => document.getElementById("m").lastChild.querySelector("[aria-busy]").setAttribute("aria-busy", "false");
</script></body></html>`,
  },
  // As seen on chat.deepseek.com, Dec 2026: every message is a .ds-message whose parent also holds a row of
  // icon buttons (missing while the reply is being written); thinking has its own .ds-markdown; Enter sends.
  deepseek: {
    url: "https://chat.deepseek.com/a/chat",
    html: `<html><body><div id="m"></div><textarea style="width:420px;height:120px"></textarea>
<script>window.sent = [];
const message = (html, finished) => {
  const d = document.createElement("div");
  d.innerHTML = '<div class="ds-message">' + html + "</div>";
  document.getElementById("m").append(d);
  if (finished) finishReply();
  return d;
};
window.finishReply = () => document.getElementById("m").lastChild.insertAdjacentHTML("beforeend", '<div class="ds-button--iconLabelTertiary"></div>');
document.querySelector("textarea").onkeydown = (e) => {
  if (e.key !== "Enter" || !e.target.value) return;
  sent.push(e.target.value);
  message("<p></p>", true).querySelector("p").textContent = e.target.value;
  e.target.value = "";
};
window.addReply = (text, finished) => {
  message('<div class="ds-markdown"><pre></pre></div>', finished).querySelector("pre").textContent = text;
};
window.addThinking = (text, finished) => {
  message('<div class="ds-think-content"><div class="ds-markdown"></div></div>', finished).querySelector(".ds-markdown").textContent = text;
};
</script></body></html>`,
  },
};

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

async function open({ mode = "auto", workspace, site = "chatgpt", constants = {}, projects = [], throttled = false } = {}) {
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
    // a program started by a test can hold its folder for a while after the server is gone
    for (let i = 0; fs.existsSync(tmp); i++) {
      try { fs.rmSync(tmp, { recursive: true, force: true }); }
      catch (e) {
        if (i === 60) return console.log(`NOTE  could not remove ${tmp}: ${e.message}`);
        await sleep(500);
      }
    }
  };
  try {
    fs.mkdirSync(ws, { recursive: true });
    // copies, so the user's config.json, token and undo history are never touched
    const bridge = path.join(tmp, "bridge", "server"); // apart from the projects: the server refuses its own folder
    fs.mkdirSync(bridge, { recursive: true });
    for (const f of ["bridge_server.py", "system_prompt.md"])
      fs.copyFileSync(path.join(REPO, "server", f), path.join(bridge, f));
    const ext = path.join(tmp, "bridge", "extension");
    fs.cpSync(path.join(REPO, "extension"), ext, { recursive: true });
    for (const [name, value] of Object.entries(constants)) { // smaller limits, so the tests don't take hours
      const file = path.join(ext, "content.js"), code = fs.readFileSync(file, "utf8");
      const quick = code.replace(new RegExp(`const ${name} = [^;]+;`), `const ${name} = ${JSON.stringify(value)};`);
      if (quick === code) throw new Error(`${name} not found in content.js`);
      fs.writeFileSync(file, quick);
    }
    const workspaces = { app: ws };
    for (const name of projects) fs.mkdirSync(workspaces[name] = path.join(tmp, name));
    const port = await freePort();
    fs.writeFileSync(path.join(bridge, "config.json"), JSON.stringify({
      port, mode, workspace: ws, workspaces, backup_sync: false, push_requests: false, auto_restart: false }));
    const startServer = () => {
      server = spawn(PYTHON, [path.join(bridge, "bridge_server.py")], { stdio: "ignore" });
      server.on("error", () => {});
    };
    startServer();
    const restartServer = async () => {
      const gone = new Promise((r) => server.once("exit", r));
      server.kill();
      await gone;
      startServer();
    };

    let target;
    for (let attempt = 1; !target; attempt++) { // Chromium sometimes hangs while many of them start
      browser = await puppeteer.launch({
        executablePath: findChromium(), headless: true, userDataDir: path.join(tmp, `profile${attempt}`),
        // throttled: slow down hidden tabs like a normal Chrome; puppeteer turns that off
        ignoreDefaultArgs: ["--disable-extensions", ...(throttled ? ["--disable-background-timer-throttling",
          "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding"] : [])],
        args: [`--disable-extensions-except=${ext}`, `--load-extension=${ext}`],
      });
      try {
        target = await browser.waitForTarget((t) => t.type() === "service_worker", { timeout: 15000 });
      } catch (e) {
        if (attempt === 3) throw e;
        console.log(`NOTE  the browser did not load the extension within 15 s, starting it again (${attempt}/2)`);
        await browser.close();
      }
    }
    const worker = await target.worker();
    // the worker can be reached a moment before Chromium gives it the extension functions
    for (let i = 0; !(await worker.evaluate(() => !!(globalThis.chrome && chrome.storage))); i++) {
      if (i === 100) throw new Error("the extension's background script did not start");
      await sleep(100);
    }
    await worker.evaluate((url) => chrome.storage.local.set({ serverUrl: url, token: "" }), `http://127.0.0.1:${port}`);
    // one tab with a chat site; every tab uses the same server
    const openTab = async (site) => {
      const { url, html } = SITES[site];
      const page = await browser.newPage();
      await page.setViewport({ width: 900, height: 700 });
      await page.setRequestInterception(true);
      page.on("request", (r) => r.url().startsWith(new URL(url).origin)
        ? r.respond({ contentType: "text/html", body: html }) : r.continue());

      const inPanel = (id, action) => page.evaluate((id, action) => {
        const el = document.querySelector("[data-llm-bridge-panel]")?.shadowRoot.getElementById(id);
        return !el ? "" : action === "click" ? el.click() : el.innerText;
      }, id, action).catch(() => ""); // the page is changing
      const until = async (what, condition, timeout = 20000) => {
        for (const end = Date.now() + timeout; Date.now() < end; await sleep(100)) {
          const value = await condition();
          if (value) return value;
        }
        throw new Error(`timed out: ${what}\npanel log:\n${await inPanel("log")}`);
      };
      const chat = {
        ws, ext, page, until, close, openTab, workspaces, restartServer,
        file: (name) => path.join(ws, name),
        read: (name) => fs.readFileSync(path.join(ws, name), "utf8"),
        exists: (name) => fs.existsSync(path.join(ws, name)),
        click: (id) => inPanel(id, "click"),
        text: (id) => inPanel(id),
        project: () => page.evaluate(() => document.querySelector("[data-llm-bridge-panel]").shadowRoot.getElementById("ws").value),
        async choose(name) {
          await page.evaluate((name) => {
            const ws = document.querySelector("[data-llm-bridge-panel]").shadowRoot.getElementById("ws");
            ws.value = name;
            ws.dispatchEvent(new Event("change"));
          }, name);
          await until(`project ${name}`, async () => (await inPanel("log")).includes(`Project of this chat: ${name} `));
        },
        checkbox: (id) => page.evaluate((id) => document.querySelector("[data-llm-bridge-panel]").shadowRoot.getElementById(id).checked, id),
        async hide() {
          const front = await browser.newPage();
          await front.bringToFront();
          await until("the chat to be hidden", () => page.evaluate(() => document.hidden));
          await sleep(62000); // after a minute Chrome runs the page's timers only once a minute
        },
        sent: () => page.evaluate(() => window.sent || []).catch(() => []),
        reply: (text, { finished = true } = {}) => page.evaluate((text, finished) => window.addReply(text, finished), text, finished),
        finish: () => page.evaluate(() => window.finishReply()),
        // add a reply and wait for the message the bridge sends back
        async answer(text, timeout) {
          const before = (await chat.sent()).length;
          await chat.reply(text);
          return until("an answer from the bridge", async () => (await chat.sent())[before], timeout);
        },
        async load(oldReply, address = url) {
          await until("the server", () => new Promise((r) =>
            net.connect(port, "127.0.0.1").on("connect", function () { this.end(); r(true); }).on("error", () => r(false))));
          await page.goto(address);
          if (oldReply) await chat.reply(oldReply);
          await until("the panel to connect", async () => (await inPanel("log")).includes("Connected."));
          await sleep(3000); // the panel marks old replies as seen 2.5 s after it starts
        },
      };
      return chat;
    };
    return await openTab(site);
  } catch (e) {
    await close();
    throw e;
  }
}

module.exports = { open, block, sleep, PYTHON, execFileSync };
