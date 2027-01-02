// Relays requests from the chat page (content script) to the local bridge server.
// Content scripts can't call localhost directly because of the page's CORS rules.
// The token is fetched automatically from the server ("pairing"), so there is nothing to paste.

const DEFAULTS = { serverUrl: "http://127.0.0.1:8765", token: "" };

// Every request names the project of the chat it comes from (payload.project).
const inProject = (path, p) => path + (p.project ? "?project=" + encodeURIComponent(p.project) : "");

const ROUTES = {
  health:    (p) => ["GET",  "/health"],
  getConfig: (p) => ["GET",  inProject("/config", p)],
  setConfig: (p) => ["POST", "/config", p],
  prompt:    (p) => ["GET",  inProject("/prompt", p)],
  execute:   (p) => ["POST", "/execute", p],
  job:       (p) => ["GET",  "/job?id=" + encodeURIComponent(p.id)],
  approve:   (p) => ["POST", "/approve", p],
  handover:  (p) => ["POST", "/handover", p],
  undoInfo:  (p) => ["GET",  inProject("/undo", p)],
  undo:      (p) => ["POST", "/undo", p],
};

const base = (url) => url.replace(/\/+$/, "");

// Ask the server for the token. It only answers chrome-extension:// origins.
async function pair(serverUrl) {
  try {
    const res = await fetch(base(serverUrl) + "/pair", { method: "POST" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.token) return { error: data.error || "pairing failed (HTTP " + res.status + ")" };
    await chrome.storage.local.set({ token: data.token });
    return { token: data.token };
  } catch (e) {
    return { error: "bridge server not reachable at " + serverUrl + " - is it running?" };
  }
}

async function request(serverUrl, token, method, path, body) {
  const res = await fetch(base(serverUrl) + path, {
    method,
    headers: { "Content-Type": "application/json", "X-Bridge-Token": token },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  return { status: res.status, ok: res.ok, data };
}

async function call(type, payload) {
  if (type === "pair") {
    const { serverUrl } = await chrome.storage.local.get(DEFAULTS);
    return pair(serverUrl);
  }
  const route = ROUTES[type];
  if (!route) return { error: "unknown request " + type };
  let { serverUrl, token } = await chrome.storage.local.get(DEFAULTS);
  const [method, path, body] = route(payload || {});
  try {
    if (!token) {
      const p = await pair(serverUrl);
      if (p.error) return p;
      token = p.token;
    }
    let r = await request(serverUrl, token, method, path, body);
    if (r.status === 401) {
      // token changed (e.g. config.json was recreated) - pair again once, then retry
      const p = await pair(serverUrl);
      if (p.error) return { error: "token rejected and re-pairing failed: " + p.error };
      r = await request(serverUrl, p.token, method, path, body);
    }
    if (!r.ok) return { error: r.data.error || "HTTP " + r.status };
    return r.data;
  } catch (e) {
    return { error: "bridge server not reachable at " + serverUrl + " - is it running?" };
  }
}

// ------------------------------------------------------------------ self-update
// The server reports a fingerprint of every file in the extension folder.
//  - only content.js changed  -> inject the new content.js into open chat tabs (no reload;
//                                Chrome reads unpacked files fresh from disk)
//  - only popup files changed -> nothing to do (the popup is loaded fresh each time)
//  - background.js / manifest.json changed -> one click on the reload icon in
//                                chrome://extensions is needed. (A self-reload with
//                                chrome.runtime.reload() unloaded the extension for good in
//                                testing, so it is not done automatically.) After that click,
//                                open chat tabs get the new content.js injected (onInstalled).
const HOT_FILES = new Set(["content.js", "popup.html", "popup.js"]);
let lastCheck = 0;
async function checkForUpdate() {
  if (Date.now() - lastCheck < 3000) return { checked: false };
  lastCheck = Date.now();
  const r = await call("extVersion");
  if (!r || r.error || !r.files) return { checked: false };
  // loadedFiles = what this running copy of the extension was started with
  const { loadedFiles } = await chrome.storage.session.get({ loadedFiles: null });
  if (!loadedFiles) {
    await chrome.storage.session.set({ loadedFiles: r.files }); // first check since (re)load
    return { checked: true };
  }
  const names = new Set([...Object.keys(loadedFiles), ...Object.keys(r.files)]);
  const changed = [...names].filter((n) => loadedFiles[n] !== r.files[n]);
  if (!changed.length) return { checked: true };
  const hot = changed.filter((n) => HOT_FILES.has(n));
  const cold = changed.filter((n) => !HOT_FILES.has(n));
  if (hot.length) {
    // remember hot files as applied, so they are not swapped again
    for (const n of hot) { if (r.files[n] === undefined) delete loadedFiles[n]; else loadedFiles[n] = r.files[n]; }
    await chrome.storage.session.set({ loadedFiles });
    if (hot.includes("content.js")) {
      await chrome.storage.session.set({ contentChanged: true });
      await injectIntoOpenTabs();
    }
  }
  return cold.length ? { needsReload: cold } : { hotSwapped: hot };
}
ROUTES.extVersion = () => ["GET", "/ext-version"];

// Inject content.js into chat tabs that are already open (they still run the old copy).
async function injectIntoOpenTabs() {
  const cs = chrome.runtime.getManifest().content_scripts || [];
  for (const s of cs) {
    let tabs = [];
    try { tabs = await chrome.tabs.query({ url: s.matches }); } catch (e) { continue; }
    for (const t of tabs) inject(t.id);
  }
}

async function inject(tabId) {
  const target = { tabId };
  try {
    await chrome.scripting.executeScript({ target, func: () => { window.__llmBridgeInjected = true; } });
    await chrome.scripting.executeScript({ target, files: ["content.js"] });
  } catch (e) { /* the tab was closed or moved to another site */ }
}
chrome.runtime.onInstalled.addListener(injectIntoOpenTabs); // first install / manual reload

// Chrome keeps the content.js it read when the extension was loaded and gives that copy to every newly
// loaded page. After a hot-swap it is outdated, so a page that starts with it gets the current file.
async function refreshOutdatedCopy(tab) {
  const { contentChanged } = await chrome.storage.session.get({ contentChanged: false }); // cleared on reload
  if (contentChanged && tab) await inject(tab.id);
  return { replaced: contentChanged };
}

// Chrome runs the timers of a hidden tab only about once a minute, but not the ones here: keep time for the page.
// (At most 20 s: Chrome stops a service worker that has nothing else to do for 30 s.)
const wait = (ms) => new Promise((done) => setTimeout(() => done({ waited: true }), Math.min(ms, 20000)));

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  const answer = msg.type === "wait" ? wait(msg.ms)
    : msg.type === "checkUpdate" ? checkForUpdate()
    : msg.type === "pageLoaded" ? refreshOutdatedCopy(sender.tab)
    : call(msg.type, msg.payload);
  answer.then(sendResponse);
  return true; // async response
});
