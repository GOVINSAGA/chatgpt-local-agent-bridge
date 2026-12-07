const $ = (id) => document.getElementById(id);
const DEFAULTS = { serverUrl: "http://127.0.0.1:8765", token: "" };

chrome.storage.local.get(DEFAULTS).then((s) => {
  $("url").value = s.serverUrl;
  $("token").value = s.token;
  test();
});

$("save").onclick = async () => {
  await chrome.storage.local.set({
    serverUrl: $("url").value.trim() || DEFAULTS.serverUrl,
    token: $("token").value.trim(),
  });
  test();
};

$("repair").onclick = async () => {
  await chrome.storage.local.set({ serverUrl: $("url").value.trim() || DEFAULTS.serverUrl });
  const r = await chrome.runtime.sendMessage({ type: "pair" });
  if (r && r.token) $("token").value = r.token;
  test(r && r.error);
};

async function test(pairError) {
  const st = $("status");
  st.textContent = "Connecting...";
  const r = await chrome.runtime.sendMessage({ type: "getConfig" });
  if (r && !r.error) {
    const { token } = await chrome.storage.local.get(DEFAULTS);
    $("token").value = token;
    st.className = "ok";
    st.textContent = `Connected ✓ (paired automatically)\nmode: ${r.mode}   sandbox: ${r.sandbox}\nshell: ${r.shell}\nworkspace: ${r.workspace}`;
  } else {
    st.className = "bad";
    st.textContent = "Not connected: " + (pairError || (r ? r.error : "no response"));
  }
}
