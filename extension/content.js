// LLM Web Bridge - content script.
// Watches the chat for finished assistant replies that contain @@BRIDGE blocks,
// sends them to the local server, shows approval prompts (manual mode) and
// pastes the results back into the chat box.
(() => {
  // After the extension reloads itself, a fresh copy of this script is injected into the
  // open tab. The newest copy takes over; older copies notice and shut themselves down.
  const ME = Math.random().toString(36).slice(2);
  window.__llmBridgeActive = ME;
  const alive = () => {
    try { return window.__llmBridgeActive === ME && !!(chrome.runtime && chrome.runtime.id); }
    catch (e) { return false; }
  };

  // ------------------------------------------------------------------ site adapters
  // Websites change their HTML often. If a site stops working, update its selectors here.
  const q = (sel) => document.querySelector(sel);
  const qa = (sel) => Array.from(document.querySelectorAll(sel));
  const visible = (el) => el && el.offsetParent !== null;
  const lastVisible = (sel) => qa(sel).filter(visible).pop() || null;
  // keep only elements that are not inside another element of the same list
  const outermost = (els) => els.filter((el) => !els.some((o) => o !== el && o.contains(el)));
  const stopButton = () =>
    q('button[data-testid="stop-button"], button[aria-label*="Stop" i], button[aria-label*="停止"]');

  const ADAPTERS = [
    {
      name: "ChatGPT",
      match: /(^|\.)chatgpt\.com$|chat\.openai\.com$/,
      // Verified on chatgpt.com, Dec 2026. Older markup kept as fallback.
      messages: () => outermost(qa('[data-chatgpt-assistant-response], [data-message-author-role="assistant"]')),
      isGenerating: () => {
        if (q('button[data-testid="stop-button"], form button[aria-label="Stop"], form button[aria-label*="Stop" i]')) return true;
        const m = outermost(qa("[data-chatgpt-assistant-response]")).pop();
        return !!m && !m.hasAttribute("data-final-response"); // attribute appears when the reply is finished
      },
      messageId: (el) =>
        el.querySelector("[data-response-body]")?.getAttribute("data-response-body") ||
        el.getAttribute("data-message-id") || el.querySelector("[data-message-id]")?.getAttribute("data-message-id"),
      input: () => q("#prompt-textarea") || lastVisible('form div[contenteditable="true"]') || lastVisible('div[contenteditable="true"]'),
      sendButton: () => q('button[data-testid="send-button"], #composer-submit-button, form button[aria-label="Send"], form button[type="submit"]'),
    },
    {
      name: "DeepSeek",
      match: /chat\.deepseek\.com$/,
      // Verified on chat.deepseek.com, Dec 2026.
      messages: () => qa(".ds-markdown").filter((el) => !el.closest(".ds-think-content")),
      // A finished reply gets a row of copy/regenerate buttons next to its .ds-message
      // wrapper; while streaming that row is missing. If DeepSeek drops these classes,
      // fall back to the "text stopped changing" timer only.
      isGenerating: () => {
        if (stopButton()) return true;
        if (!q(".ds-button--iconLabelTertiary")) return false;
        const wrap = qa(".ds-message").pop(); // the newest message, also while it only shows its thinking
        return !!wrap && !wrap.parentElement.querySelector(".ds-button--iconLabelTertiary");
      },
      input: () => lastVisible("textarea"),
      sendButton: () => null, // the send button is an unlabeled div; Enter works
    },
    {
      name: "Gemini",
      match: /gemini\.google\.com$/,
      // Verified on gemini.google.com, Dec 2026.
      messages: () => qa("message-content").filter((el) => !el.closest("model-thoughts")),
      isGenerating: () => {
        if (stopButton()) return true;
        const m = qa("model-response").pop();
        return !!m && !!m.querySelector('[aria-busy="true"]');
      },
      messageId: (el) => el.id,
      // only .ql-editor: Quill keeps a second, hidden editable box (.ql-clipboard) that is always empty
      input: () => lastVisible('.ql-editor[contenteditable="true"]'),
      sendButton: () => q('button[aria-label*="Send" i]'),
    },
    {
      name: "Generic",
      match: /.*/,
      messages: () => qa('.markdown, .prose, .message-content, [data-role="assistant"], [data-message-author-role="assistant"]'),
      isGenerating: () => !!stopButton(),
      input: () => lastVisible('textarea, div[contenteditable="true"]'),
      sendButton: () => q('button[data-testid="send-button"], button[aria-label*="Send" i], button[type="submit"]'),
    },
  ];
  const site = ADAPTERS.find((a) => a.match.test(location.hostname));

  // ------------------------------------------------------------------ settings & state
  const STABLE_MS = 2500;       // reply must stop changing for this long
  const MAX_AUTO_LOOPS = 30;    // safety stop for runaway loops
  const PROMPT_MARKER = "connected to my local computer through a tool bridge";

  const store = {
    get: (k, d) => { try { const v = localStorage.getItem("llmBridge." + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
    set: (k, v) => { try { localStorage.setItem("llmBridge." + k, JSON.stringify(v)); } catch {} },
  };
  let watching = store.get("watching", true);
  let autoSend = store.get("autoSend", true);
  let busy = false;
  let loops = 0;
  let lastText = "", lastChange = 0;
  const processed = new Set(JSON.parse(sessionStorage.getItem("llmBridge.processed") || "[]"));
  const markProcessed = (k) => {
    processed.add(k);
    sessionStorage.setItem("llmBridge.processed", JSON.stringify([...processed].slice(-300)));
  };

  // ------------------------------------------------------------------ the project of this chat
  // Every chat has its own project. The tab keeps it in sessionStorage (survives a refresh); a chat that
  // has used the bridge is also remembered by its address, so it gets its project back when reopened.
  const CHAT_ADDRESS = /[\w-]{12,}/; // has an id - unlike the start page, which every new chat shares
  const tabProject = () => { try { return JSON.parse(sessionStorage.getItem("llmBridge.project")) || {}; } catch { return {}; } };
  const projectFor = (path) => {
    const tab = tabProject();
    return (tab.path === path && tab.name) || store.get("projects", {})[path] || tab.name || "";
  };
  let projectPath = location.pathname;
  let project = projectFor(projectPath); // "" until the server tells its default
  function setProject(name) {
    project = name || "";
    try { sessionStorage.setItem("llmBridge.project", JSON.stringify({ path: projectPath, name: project })); } catch {}
  }
  function rememberProject() {
    if (!project || !CHAT_ADDRESS.test(projectPath)) return;
    const { [projectPath]: _, ...others } = store.get("projects", {});
    store.set("projects", Object.fromEntries([...Object.entries(others), [projectPath, project]].slice(-300)));
  }
  // The address changed: another chat was opened, or a new chat got its address.
  function followChat() {
    if (location.pathname === projectPath) return;
    const before = project;
    projectPath = location.pathname;
    setProject(projectFor(projectPath));
    if (project !== before) refreshServer();
  }

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const bg = (type, payload) =>
    new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage({ type, payload: { project, ...payload } }, (r) =>
          resolve(r || { error: chrome.runtime.lastError?.message || "no response" }));
      } catch (e) {
        resolve({ error: "extension was reloaded - refresh this page" });
      }
    });
  const hash = (s) => { let h = 5381; for (let i = 0; i < s.length; i++) h = ((h << 5) + h + s.charCodeAt(i)) | 0; return (h >>> 0).toString(36); };

  // ------------------------------------------------------------------ reading replies
  function bridgeText(msgEl) {
    const parts = [];
    // ChatGPT (2026) renders code blocks as div[data-code-block-source], not <pre>
    outermost(Array.from(msgEl.querySelectorAll("pre, [data-code-block-source]"))).forEach((pre) => {
      const code = pre.querySelector("code") || pre;
      const t = code.innerText || code.textContent || "";
      if (t.includes("@@BRIDGE")) parts.push(t);
    });
    let text = parts.join("\n");
    if (!text) {
      const t = msgEl.innerText || "";
      text = t.includes("@@BRIDGE") ? t : "";
    }
    if (text.includes(PROMPT_MARKER)) return ""; // never execute the setup prompt itself
    return text;
  }

  function lastReply() {
    const msgs = site.messages();
    if (!msgs.length) return null;
    const el = msgs[msgs.length - 1];
    return { el, index: msgs.length - 1, text: bridgeText(el) };
  }

  // Message ids are more reliable than positions (ChatGPT virtualises long threads).
  const msgKey = (el, index) => (site.messageId && site.messageId(el)) || "#" + index;
  const keyFor = (r) => location.pathname + "|" + msgKey(r.el, r.index) + "|" + hash(r.text);
  const isComplete = (t) => (t.match(/@@END/g) || []).length >= (t.match(/@@BRIDGE/g) || []).length;

  // ------------------------------------------------------------------ writing into the chat box
  // ChatGPT turns a long paste into a file-like attachment
  const attachmentOf = (box) => {
    const form = box.closest("form");
    return form && form.querySelector('[aria-label*="Remove pasted text" i], [aria-label*="Remove file" i]');
  };

  async function setInput(el, text) {
    el.focus();
    if (el.tagName === "TEXTAREA" || el.tagName === "INPUT") {
      const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(proto, "value").set.call(el, text);
      el.dispatchEvent(new Event("input", { bubbles: true }));
      return;
    }
    // contenteditable editors (ProseMirror, Quill...): select all, then paste
    const range = document.createRange();
    range.selectNodeContents(el);
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    const dt = new DataTransfer();
    dt.setData("text/plain", text);
    const before = el.innerText;
    const taken = !el.dispatchEvent(new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true }));
    await sleep(200);
    // Some editors (Gemini) insert the paste a moment later; typing it as well would double the text.
    for (let i = 0; taken && i < 30 && el.innerText === before && !attachmentOf(el); i++) await sleep(100);
    if (!(el.innerText || "").trim()) document.execCommand("insertText", false, text);
  }

  function pressEnter(el) {
    const opts = { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true };
    el.dispatchEvent(new KeyboardEvent("keydown", opts));
    el.dispatchEvent(new KeyboardEvent("keypress", opts));
    el.dispatchEvent(new KeyboardEvent("keyup", opts));
  }

  const boxText = () => {
    const box = site.input();
    return box ? ((box.value !== undefined ? box.value : box.innerText) || "").trim() : "";
  };

  async function sendToChat(text, send) {
    const el = site.input();
    const lastText = replyText();
    const sent = () => { awaiting = { path: location.pathname, reply: lastText, since: Date.now() }; expecting = true; };
    if (!el) {
      await navigator.clipboard.writeText(text).catch(() => {});
      log("Chat box not found - results copied to clipboard, paste them manually.", "bad");
      return;
    }
    await setInput(el, text);
    if (!send) { log("Results placed in the chat box - press Send.", "ok"); return; }
    // Long pastes can become an attachment that needs a moment to process, and a click on a
    // not-yet-ready Send button is silently ignored. So: click, then CHECK that the message
    // actually left the composer; retry for up to ~20 s.
    // Only OUR text counts: what the user types after it was sent must never be sent for them.
    let ours = "";
    const pending = () => {
      const box = site.input();
      return (!!boxText() && boxText().startsWith(ours)) || !!attachmentOf(box || el);
    };
    const findSend = () => {
      const form = el.closest("form");
      const inForm = form && form.querySelector('button[data-testid="send-button"], button[aria-label="Send"], button[type="submit"]');
      return inForm || (site.sendButton && site.sendButton());
    };
    await sleep(700);
    ours = boxText().slice(0, 60);
    for (let attempt = 0; attempt < 20; attempt++) {
      if (!pending()) return sent();
      const btn = findSend();
      if (btn && !btn.disabled && btn.getAttribute("aria-disabled") !== "true") btn.click();
      else if (!btn && attempt % 4 === 3) pressEnter(site.input() || el);
      await sleep(1000);
    }
    if (pending()) {
      log("Could not send the results automatically - please press Send.", "bad");
      setStatus("results waiting - press Send");
    } else sent();
  }

  // ------------------------------------------------------------------ running a job
  async function runReply(r, { manual = false } = {}) {
    if (busy) return;
    followChat();
    rememberProject();
    busy = true;
    nudges = cutOffs = revivals = 0;
    awaiting = null;
    markProcessed(keyFor(r));
    setStatus("running");
    try {
      const start = await bg("execute", { text: r.text });
      if (start.error) { log(start.error, "bad"); return; }
      if (!start.job_id) { log("No @@BRIDGE blocks found in the last reply."); return; }
      log(`Running ${start.count} action(s)...`);
      let shownPending = -1;
      let job;
      while (true) {
        job = await bg("job", { id: start.job_id });
        if (job.error) { log(job.error, "bad"); return; }
        renderProgress(job);
        if (job.pending && job.pending.index !== shownPending) {
          shownPending = job.pending.index;
          showApproval(start.job_id, job.pending, job.total);
        } else if (!job.pending && shownPending !== -1) {
          hideApproval();
          shownPending = -1;
        }
        if (job.status === "done") break;
        await sleep(job.pending ? 600 : 400);
      }
      hideApproval();
      const ok = job.results.filter((x) => x.ok).length;
      log(`Done: ${ok}/${job.total} succeeded.`, ok === job.total ? "ok" : "bad");
      (job.undo_notes || []).forEach((n) => log("Not undoable - " + n, "bad"));
      if (!manual) loops++;
      if (loops >= MAX_AUTO_LOOPS) {
        watching = false; store.set("watching", false); syncControls();
        log(`Paused after ${MAX_AUTO_LOOPS} automatic rounds (safety limit). Turn Watch back on to continue.`, "bad");
        await sendToChat(job.report, false);
        return;
      }
      await sendToChat(job.report, autoSend);
    } finally {
      busy = false;
      setStatus(watching ? "watching" : "paused");
    }
  }

  // ------------------------------------------------------------------ watcher
  function seedExisting() {
    site.messages().forEach((el, i) => {
      const t = bridgeText(el);
      if (t) markProcessed(location.pathname + "|" + msgKey(el, i) + "|" + hash(t));
      else markProcessed(nudgeKey(el, i, (el.innerText || "").trim()));
    });
  }

  // ------------------------------------------------------------------ "announced but didn't act" nudge
  // Some models reply "First, I'll inspect the workspace..." and stop, without an action block.
  // Then nothing runs and the loop stalls. Detect that and ask the model to send the block.
  const NUDGE_TEXT = "[BRIDGE] Your last reply described a step but contained no @@BRIDGE block, so nothing ran. " +
    "Send the @@BRIDGE block(s) for the next step now (inside a ~~~text fence). Do not just describe what you will do. " +
    "If the whole task is finished, reply with a short summary and the words TASK COMPLETE.";
  // e.g. DeepSeek sometimes falls back to the tool calls it was trained on
  const FOREIGN_CALL = /\bDSML\b|<\W*(?:invoke|tool_calls?|function_calls?)\b/i;
  const FOREIGN_TEXT = "[BRIDGE] Your last reply used a built-in tool-call format. That does not work here, so nothing ran. " +
    "Send the same step again as @@BRIDGE blocks, for example:\n~~~text\n@@BRIDGE\ntool: read_file\npath: index.html\n@@END\n~~~";
  const ANNOUNCES = /\b(?:I.ll|I will|let me|I.m going to|I am going to|first,|next,|now,? I.ll|now I will|going to|starting with)/i;
  const MAX_NUDGES = 2;
  let nudges = 0, lastProse = "", lastProseChange = 0;
  const nudgeKey = (el, i, prose) => "nudge|" + location.pathname + "|" + msgKey(el, i) + "|" + hash(prose);

  function maybeNudge(r) {
    const prose = (r.el.innerText || "").trim();
    if (prose !== lastProse) { lastProse = prose; lastProseChange = Date.now(); return; }
    if (Date.now() - lastProseChange < STABLE_MS || site.isGenerating()) return;
    const key = nudgeKey(r.el, r.index, prose);
    if (processed.has(key)) return;
    markProcessed(key);
    const finished = /TASK COMPLETE/i.test(prose) || /\?\s*$/.test(prose) || prose.length < 20 || /^READY\b/i.test(prose);
    // After a message from the bridge, a reply must have blocks or say TASK COMPLETE; otherwise it broke off.
    const stalled = !finished && (expecting || ANNOUNCES.test(prose) || FOREIGN_CALL.test(prose));
    expecting = false;
    if (!stalled) { nudges = 0; return; } // a real answer / question / done
    if (!watching || !autoSend) { setStatus("reply had no action block"); return; }
    if (nudges >= MAX_NUDGES) {
      log("The LLM keeps describing steps without @@BRIDGE blocks - stopped nudging. Reply to it yourself.", "bad");
      return;
    }
    nudges++;
    log(`Reply had no @@BRIDGE block - asking the LLM to send it (${nudges}/${MAX_NUDGES}).`, "bad");
    sendToChat(FOREIGN_CALL.test(prose) ? FOREIGN_TEXT : NUDGE_TEXT, true);
  }

  // ------------------------------------------------------------------ no reply at all (outage)
  // "Server is temporarily unavailable", a dropped connection, or a reply that stops while the model is
  // still thinking: the bridge's message gets no answer. Wait until nothing on the page has changed for a
  // while, then ask the LLM to continue. The waits get longer, so a longer outage is covered as well.
  const QUIET_S = [30, 60, 120, 300, 300];
  const REVIVE_TEXT = "[BRIDGE] No reply arrived after my last message (connection problem?). Continue the task from where it " +
    "stopped: send the @@BRIDGE block(s) for the next step now. If the whole task is finished, reply with a short summary and the words TASK COMPLETE.";
  let awaiting = null;    // set when the bridge sent a message: { path, reply (last reply before it), since, page }
  let expecting = false;  // the next reply answers the bridge, not the user
  let revivals = 0;
  const replyText = (r = lastReply()) => (r ? r.el.innerText || "" : "").trim();

  function reviveIfSilent(r) {
    const now = Date.now();
    if (awaiting.path !== location.pathname || replyText(r) !== awaiting.reply) { // answered, or another chat
      awaiting = null;
      revivals = 0;
      setStatus(watching ? "watching" : "paused");
      return;
    }
    const page = hash(document.body.textContent);
    if (page !== awaiting.page || site.isGenerating() || !navigator.onLine) {
      awaiting.page = page;
      awaiting.since = now;
      return;
    }
    if (!watching || !autoSend || boxText()) return; // the user is taking over
    if (revivals >= QUIET_S.length) {
      awaiting = null;
      log("Still no reply - stopped asking. Send any message to go on when the site works again.", "bad");
      setStatus("no reply from the LLM");
      return;
    }
    const left = Math.ceil(QUIET_S[revivals] - (now - awaiting.since) / 1000);
    if (left > 0) {
      if (now - awaiting.since > 5000) setStatus(`no reply - asking again in ${left} s`);
      return;
    }
    awaiting = null;
    revivals++;
    log(`No reply from the LLM - asking it to continue (${revivals}/${QUIET_S.length}).`, "bad");
    sendToChat(REVIVE_TEXT, true);
  }

  // ------------------------------------------------------------------ cut-off replies
  // A long file can hit the site's reply limit: the reply is finished, but its last @@END never
  // comes. Running half a block could save half a file, so nothing runs; ask for smaller parts.
  const CUT_OFF_TEXT = "[BRIDGE] Your last reply ended before its closing @@END (probably cut off by the length limit), so NOTHING in it ran. " +
    "Do not continue where it stopped: send the blocks again. Write a long file in parts: one write_file block with at most " +
    "150 lines, then stop and wait for the results; then add one append_file block per reply, each at most 150 lines and " +
    "ending at a complete line. Run or test the file only after its last part.";
  const CUT_OFF_MS = 8000; // longer than STABLE_MS: a slow stream must not look like a cut-off
  const MAX_CUT_OFFS = 2;
  let cutOffs = 0;

  function handleCutOff(r) {
    markProcessed(keyFor(r)); // if the reply does grow after all, its key changes and it runs normally
    const ask = watching && autoSend && cutOffs < MAX_CUT_OFFS;
    log("Reply was cut off before @@END - nothing in it ran. " + (ask
      ? `Asking the LLM to send it in smaller parts (${++cutOffs}/${MAX_CUT_OFFS}).`
      : "Ask the LLM to send it again in smaller parts."), "bad");
    if (ask) sendToChat(CUT_OFF_TEXT, true);
    else setStatus("reply was cut off");
  }

  let currentPath = location.pathname, prevCount = 0, seedAt = 0, timer = null, ticks = 0, lastReloadMsg = "";
  let emptyChat = false, firstSeen = 0; // no messages yet: a new chat, or an old one that is still loading
  let openedOld = false;                // the page was opened at the address of an existing chat
  function tick() {
    if (!alive()) {
      clearInterval(timer);
      // A newer copy took over: it removes our panel from the page (works across the
      // extension's old and new script worlds) and/or replaces __llmBridgeActive.
      const replaced = () => window.__llmBridgeActive !== ME || !host.isConnected;
      if (replaced()) { if (host.isConnected) host.remove(); return; }
      // The extension was reloaded and no new copy attached to this tab: refresh the page
      // so the new copy loads - but never while you are typing or a reply is being written.
      setStatus("extension updated - refreshing when idle");
      const waitIdle = setInterval(() => {
        if (replaced()) { clearInterval(waitIdle); if (host.isConnected) host.remove(); return; }
        if (!boxText() && !site.isGenerating()) { clearInterval(waitIdle); location.reload(); }
        else setStatus("extension updated - will refresh when the chat box is empty");
      }, 2000);
      return;
    }
    if (busy) return;
    followChat();
    // every ~5 s: ask whether the extension files changed (it then reloads itself)
    if (++ticks % 6 === 0) {
      syncServer();
      bg("checkUpdate").then((r) => {
        if (!r || !r.needsReload) return;
        const msg = `${r.needsReload.join(", ")} changed - click the reload icon of LLM Web Bridge on chrome://extensions (this tab re-attaches by itself)`;
        if (msg !== lastReloadMsg) { lastReloadMsg = msg; log(msg, "bad"); setStatus("needs extension reload"); }
      });
    }
    // Opening another (old) conversation in the same tab: don't re-run its replies.
    if (location.pathname !== currentPath) {
      currentPath = location.pathname;
      openedOld = false;
      if (prevCount > 0) seedAt = Date.now() + 2500;
      else { emptyChat = true; firstSeen = 0; }
      return;
    }
    if (seedAt) {
      if (Date.now() < seedAt) return;
      seedAt = 0;
      seedExisting();
      return;
    }
    prevCount = site.messages().length;
    // From an empty page: a new chat starts with one reply, an old chat appears with all of them
    // (or only the last one: ChatGPT leaves out what is off screen, so the address decides after a refresh).
    if (emptyChat && prevCount) {
      firstSeen = firstSeen || Date.now();
      if (Date.now() - firstSeen < 2000) return;
      emptyChat = false;
      if (prevCount > 1 || openedOld) { seedExisting(); return; }
    }
    const r = lastReply();
    if (awaiting) reviveIfSilent(r);
    if (!r || !r.text) {
      if (r && !site.isGenerating()) { loops = 0; maybeNudge(r); } // no actions: finished, a question, or a stall
      return;
    }
    if (processed.has(keyFor(r))) return;
    if (r.text !== lastText) { lastText = r.text; lastChange = Date.now(); return; }
    if (Date.now() - lastChange < STABLE_MS || site.isGenerating()) return;
    if (!isComplete(r.text)) {
      if (Date.now() - lastChange >= CUT_OFF_MS) handleCutOff(r);
      return;
    }
    if (!watching) { setStatus("reply waiting - press Run"); return; }
    runReply(r);
  }

  // ------------------------------------------------------------------ panel UI (shadow DOM)
  document.querySelectorAll("[data-llm-bridge-panel]").forEach((el) => el.remove()); // old copy's panel
  const host = document.createElement("div");
  host.setAttribute("data-llm-bridge-panel", ME);
  host.style.cssText = "position:fixed;z-index:2147483646;right:16px;bottom:90px;";
  const root = host.attachShadow({ mode: "open" });
  root.innerHTML = `
  <style>
    * { box-sizing: border-box; font-family: system-ui, -apple-system, Segoe UI, sans-serif; }
    .p { width: 340px; background: #111827; color: #e5e7eb; border: 1px solid #374151; border-radius: 12px;
         box-shadow: 0 10px 30px rgba(0,0,0,.35); font-size: 12px; overflow: hidden; }
    .h { display: flex; align-items: center; gap: 8px; padding: 8px 10px; background: #1f2937; cursor: pointer; user-select: none; }
    .h b { flex: 1; font-size: 13px; }
    .dot { width: 9px; height: 9px; border-radius: 50%; background: #6b7280; }
    .dot.watching { background: #22c55e; } .dot.running { background: #f59e0b; } .dot.err { background: #ef4444; }
    .b { padding: 8px 10px; display: flex; flex-direction: column; gap: 8px; }
    .p.min .b { display: none; }
    .row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
    label { display: flex; gap: 4px; align-items: center; cursor: pointer; }
    select, button { font-size: 12px; border-radius: 6px; border: 1px solid #4b5563; background: #374151; color: #f9fafb; padding: 4px 8px; cursor: pointer; }
    button:hover { background: #4b5563; }
    button.go { background: #16a34a; border-color: #16a34a; } button.no { background: #b91c1c; border-color: #b91c1c; }
    .log { max-height: 130px; overflow: auto; background: #0b1220; border-radius: 6px; padding: 6px; line-height: 1.4; }
    .log div.ok { color: #4ade80; } .log div.bad { color: #f87171; }
    .prog div { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .ap { display: none; border: 1px solid #f59e0b; border-radius: 8px; padding: 8px; background: #1c1917; }
    .ap.show { display: block; }
    .ap h4 { margin: 0 0 4px; color: #fbbf24; font-size: 12px; }
    .ap pre { max-height: 180px; overflow: auto; background: #0b0b0b; padding: 6px; border-radius: 6px; margin: 6px 0;
              white-space: pre-wrap; word-break: break-word; font: 11px Consolas, monospace; color: #e5e7eb; }
    .muted { color: #9ca3af; }
  </style>
  <div class="p" id="panel">
    <div class="h" id="hdr"><span class="dot" id="dot"></span><b>LLM Bridge · ${site.name}</b><span class="muted" id="st"></span></div>
    <div class="b">
      <div class="row">
        <label><input type="checkbox" id="watch"> Watch</label>
        <label><input type="checkbox" id="autosend"> Auto-send results</label>
        <label>Mode <select id="mode"><option value="manual">manual approve</option><option value="auto">automatic</option></select></label>
      </div>
      <div class="row">
        <button id="setup">Insert setup prompt</button>
        <button id="run">Run last reply</button>
        <button id="undo" title="Put back the files changed by the last job of this project (not by commands it ran)">Undo last job</button>
        <label><input type="checkbox" id="sandbox"> Sandbox</label>
      </div>
      <div class="row">
        <label>Project <select id="ws"></select></label>
        <button id="wsAddToggle" title="Add a project folder (e.g. one you have open in VS Code)">+ Add folder</button>
      </div>
      <div class="row" id="wsAddRow" style="display:none">
        <input id="wsPath" placeholder="E:\\projects\\my-app" style="flex:1;min-width:180px;font-size:12px;padding:4px 6px;border-radius:6px;border:1px solid #4b5563;background:#0b1220;color:#f9fafb">
        <button id="wsAdd" class="go">Add &amp; use</button>
      </div>
      <div class="ap" id="ap">
        <h4 id="apTitle"></h4>
        <div id="apArgs" class="muted"></div>
        <pre id="apBody"></pre>
        <div class="row">
          <button class="go" id="apYes">Approve</button>
          <button class="no" id="apNo">Reject</button>
          <button id="apAll">Approve all</button>
          <button id="apNone">Reject all</button>
        </div>
      </div>
      <div class="log prog" id="prog"></div>
      <div class="log" id="log"></div>
    </div>
  </div>`;
  document.documentElement.appendChild(host);
  const $ = (id) => root.getElementById(id);

  function log(msg, cls = "") {
    const d = document.createElement("div");
    d.className = cls;
    d.textContent = new Date().toLocaleTimeString() + "  " + msg;
    $("log").prepend(d);
    while ($("log").childElementCount > 60) $("log").lastChild.remove();
  }
  function setStatus(s) {
    $("st").textContent = s;
    $("dot").className = "dot " + (s === "watching" ? "watching" : s === "running" ? "running" : s.startsWith("error") ? "err" : "");
  }
  function renderProgress(job) {
    const p = $("prog");
    p.innerHTML = "";
    job.results.forEach((r) => {
      const d = document.createElement("div");
      d.className = r.ok ? "ok" : "bad";
      d.textContent = `${r.ok ? "✓" : r.rejected ? "⊘" : "✗"} #${r.index + 1} ${r.summary}`;
      p.appendChild(d);
    });
    if (job.status !== "done") {
      const d = document.createElement("div");
      d.className = "muted";
      d.textContent = job.pending ? `… waiting for your approval (#${job.pending.index + 1}/${job.total})` : `… ${job.results.length}/${job.total}`;
      p.appendChild(d);
    }
  }

  let currentApproval = null;
  function showApproval(jobId, pend, total) {
    currentApproval = jobId;
    $("apTitle").textContent = `Approve action #${pend.index + 1} of ${total}: ${pend.tool}`;
    $("apArgs").textContent = Object.entries(pend.args).map(([k, v]) => `${k}: ${v}`).join("   ") || "(no arguments)";
    $("apBody").textContent = pend.body ? pend.body + (pend.body_len > pend.body.length ? "\n… (truncated preview)" : "") : "(no body)";
    $("apBody").style.display = pend.body ? "block" : "none";
    $("ap").classList.add("show");
    $("panel").classList.remove("min");
    document.title = "⚠ Approve - " + document.title.replace(/^⚠ Approve - /, "");
  }
  function hideApproval() {
    currentApproval = null;
    $("ap").classList.remove("show");
    document.title = document.title.replace(/^⚠ Approve - /, "");
  }
  async function decide(decision) {
    if (!currentApproval) return;
    const id = currentApproval;
    hideApproval();
    const r = await bg("approve", { job_id: id, decision });
    if (r.error) log(r.error, "bad");
  }
  $("apYes").onclick = () => decide("approve");
  $("apNo").onclick = () => decide("reject");
  $("apAll").onclick = () => decide("approve_all");
  $("apNone").onclick = () => decide("reject_all");

  function syncControls() {
    $("watch").checked = watching;
    $("autosend").checked = autoSend;
    setStatus(busy ? "running" : watching ? "watching" : "paused");
  }
  $("hdr").onclick = () => { $("panel").classList.toggle("min"); store.set("min", $("panel").classList.contains("min")); };
  if (store.get("min", false)) $("panel").classList.add("min");
  $("watch").onchange = (e) => { watching = e.target.checked; loops = 0; store.set("watching", watching); syncControls(); };
  $("autosend").onchange = (e) => { autoSend = e.target.checked; store.set("autoSend", autoSend); };
  $("mode").onchange = async (e) => {
    const r = await bg("setConfig", { mode: e.target.value });
    if (r.error) log(r.error, "bad"); else log("Mode: " + r.mode, "ok");
  };
  $("sandbox").onchange = async (e) => {
    const r = await bg("setConfig", { sandbox: e.target.checked });
    if (r.error) log(r.error, "bad"); else log("Sandbox " + (r.sandbox ? "ON (workspace only)" : "OFF (whole PC)"), r.sandbox ? "ok" : "bad");
  };
  let shownWorkspaces = "";
  function renderWorkspaces(c) {
    const sel = $("ws");
    const state = JSON.stringify([c.workspaces, c.workspace_name, c.workspace]);
    if (state === shownWorkspaces) return; // don't disturb an open list
    shownWorkspaces = state;
    sel.innerHTML = "";
    const entries = Object.entries(c.workspaces || {});
    if (!c.workspace_name) entries.push(["(custom)", c.workspace]);
    for (const [name, path] of entries) {
      const o = document.createElement("option");
      o.value = name; o.textContent = name; o.title = path;
      if (name === (c.workspace_name || "(custom)")) o.selected = true;
      sel.appendChild(o);
    }
    sel.title = c.workspace;
  }
  function workspaceChanged(c) {
    followChat();
    setProject(c.workspace_name);
    rememberProject();
    renderWorkspaces(c);
    log(`Project of this chat: ${c.workspace_name || "(custom)"} -> ${c.workspace}. Other chats keep theirs. Start a NEW chat and click "Insert setup prompt" so the LLM sees this project.`, "ok");
  }
  $("ws").onchange = async (e) => {
    if (e.target.value === "(custom)") return;
    const r = await bg("setConfig", { workspace_name: e.target.value });
    if (r.error) { log(r.error, "bad"); shownWorkspaces = ""; refreshServer(); } else workspaceChanged(r);
  };
  $("wsAddToggle").onclick = () => {
    const row = $("wsAddRow");
    row.style.display = row.style.display === "none" ? "flex" : "none";
    if (row.style.display === "flex") $("wsPath").focus();
  };
  $("wsAdd").onclick = async () => {
    const path = $("wsPath").value.trim();
    if (!path) return log("Paste the full folder path first (in VS Code: right-click a folder -> Copy Path).", "bad");
    const r = await bg("setConfig", { add_workspace: { path } });
    if (r.error) return log(r.error, "bad");
    $("wsPath").value = ""; $("wsAddRow").style.display = "none";
    workspaceChanged(r);
  };
  $("setup").onclick = async () => {
    followChat();
    if (!(await syncServer())) return log("Setup prompt not inserted - see the message below.", "bad");
    const r = await bg("prompt");
    if (r.error) return log(r.error, "bad");
    await sendToChat(r.prompt, false);
    log("Setup prompt inserted - review and press Send.", "ok");
  };
  $("run").onclick = () => {
    const r = lastReply();
    if (!r || !r.text) return log("Last reply has no @@BRIDGE blocks.");
    loops = 0;
    runReply(r, { manual: true });
  };

  // Undo takes two clicks: the first shows what would be undone, the second does it.
  let undoArmed = null, undoTimer = null;
  function armUndo(info) {
    clearTimeout(undoTimer);
    undoArmed = info;
    $("undo").textContent = !info ? "Undo last job" : info.files ? `Click again: undo ${info.files} path(s)` : "Click again: skip this job";
    $("undo").className = info ? "no" : "";
    if (info) undoTimer = setTimeout(() => armUndo(null), 8000);
  }
  const undoError = (e) => log(/unknown request/.test(e) ? "Undo needs the updated extension - click the reload icon of LLM Web Bridge on chrome://extensions once." : e, "bad");
  $("undo").onclick = async () => {
    if (busy) return log("A job is still running - undo when it is done.", "bad");
    const armed = undoArmed;
    armUndo(null);
    if (!armed) {
      const info = await bg("undoInfo");
      if (info.error) return undoError(info.error);
      if (!info.available) return log("Nothing to undo in this project.");
      const more = info.files > info.paths.length ? ` and ${info.files - info.paths.length} more` : "";
      log(info.files ? `Last job (${info.time}) changed: ${info.paths.join(", ")}${more}` : `Last job (${info.time}) has no file changes that can be undone.`);
      if (info.commands) log("It also ran commands - whatever those changed can't be undone.", "bad");
      info.notes.forEach((n) => log("Not undoable - " + n, "bad"));
      return armUndo(info);
    }
    const r = await bg("undo", { id: armed.id });
    if (r.error) return undoError(r.error);
    if (r.restored.length) log(`Undone: ${r.restored.length} path(s) restored.`, "ok");
    if (r.skipped.length) log(`Kept your version (changed since the job): ${r.skipped.join(", ")}`, "bad");
    if (r.failed.length) log(`Could not restore (file in use?): ${r.failed.join(", ")}. Close it and click Undo again.`, "bad");
    if (!r.restored.length && !r.skipped.length && !r.failed.length) log("Nothing had to be restored. Click Undo again for the job before it.");
  };

  // Show the server's settings (another chat may have changed them) and the project of this chat.
  // Returns the settings, or null when this chat can't work in its project.
  let lastProblem = "";
  async function syncServer() {
    const asked = project;
    let c = await bg("getConfig");
    if (asked !== project) return null; // the chat changed meanwhile
    let problem = c.error || "";
    if (/^project '/.test(problem)) { // never fall back silently: list the others and let the user choose
      c = await bg("getConfig", { project: "" });
      if (c.error) problem = c.error;
      else renderWorkspaces({ ...c, workspaces: { ...c.workspaces, [asked]: "not available" }, workspace_name: asked });
      problem += " Choose another project for this chat.";
    } else if (!problem && asked && c.workspace_name !== asked) {
      problem = "Projects per chat need the updated extension - click the reload icon of LLM Web Bridge on chrome://extensions once.";
    }
    if (problem) {
      if (problem !== lastProblem) { setStatus("error"); log(problem, "bad"); }
      lastProblem = problem;
      return null;
    }
    if (lastProblem) { lastProblem = ""; syncControls(); }
    if (!asked && c.workspace_name) setProject(c.workspace_name); // a new chat starts with the last selected project
    $("mode").value = c.mode;
    $("sandbox").checked = c.sandbox;
    renderWorkspaces(c);
    return c;
  }

  async function refreshServer() {
    lastProblem = "";
    const c = await syncServer();
    if (c) log(`Connected. mode=${c.mode}, sandbox=${c.sandbox}, shell=${c.shell}, project=${c.workspace_name || c.workspace}`, "ok");
  }

  // ------------------------------------------------------------------ start
  // Loaded by Chrome with the page (not injected by background.js): this copy may be outdated.
  if (!window.__llmBridgeInjected) bg("pageLoaded");
  syncControls();
  refreshServer();
  // Don't execute replies that were already on the page when it loaded.
  setTimeout(() => {
    seedExisting();
    emptyChat = !site.messages().length;
    openedOld = emptyChat && CHAT_ADDRESS.test(location.pathname);
    timer = setInterval(tick, 800);
  }, 2500);
})();
