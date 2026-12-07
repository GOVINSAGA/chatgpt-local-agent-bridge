// Relays requests from the chat page (content script) to the local bridge server.
// Content scripts can't call localhost directly because of the page's CORS rules.

const DEFAULTS = { serverUrl: "http://127.0.0.1:8765", token: "" };

const ROUTES = {
  health:    (p) => ["GET",  "/health"],
  getConfig: (p) => ["GET",  "/config"],
  setConfig: (p) => ["POST", "/config", p],
  prompt:    (p) => ["GET",  "/prompt"],
  execute:   (p) => ["POST", "/execute", p],
  job:       (p) => ["GET",  "/job?id=" + encodeURIComponent(p.id)],
  approve:   (p) => ["POST", "/approve", p],
};

async function call(type, payload) {
  const route = ROUTES[type];
  if (!route) return { error: "unknown request " + type };
  const { serverUrl, token } = await chrome.storage.local.get(DEFAULTS);
  const [method, path, body] = route(payload || {});
  try {
    const res = await fetch(serverUrl.replace(/\/+$/, "") + path, {
      method,
      headers: { "Content-Type": "application/json", "X-Bridge-Token": token },
      body: body ? JSON.stringify(body) : undefined,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) return { error: data.error || "HTTP " + res.status };
    return data;
  } catch (e) {
    return { error: "bridge server not reachable at " + serverUrl + " - is it running?" };
  }
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  call(msg.type, msg.payload).then(sendResponse);
  return true; // async response
});
