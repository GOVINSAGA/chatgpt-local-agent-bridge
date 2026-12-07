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

async function test() {
  const st = $("status");
  st.textContent = "Testing...";
  const r = await chrome.runtime.sendMessage({ type: "getConfig" });
  if (r && !r.error) {
    st.className = "ok";
    st.textContent = `Connected ✓\nmode: ${r.mode}   sandbox: ${r.sandbox}\nshell: ${r.shell}\nworkspace: ${r.workspace}`;
  } else {
    st.className = "bad";
    st.textContent = "Not connected: " + (r ? r.error : "no response");
  }
}
