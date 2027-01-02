# CLAUDE.md - LLM Web Bridge

Context for Claude Code. Read this first, then `docs/ARCHITECTURE.md` (how it works),
`docs/EVOLUTION.md` (history and lessons) and `docs/WORKFLOW.md` (commit rules).

## What this is
A bridge that lets a **web LLM chat** (ChatGPT, DeepSeek, ...) act on this Windows PC without an API key.
The LLM writes `@@BRIDGE ... @@END` action blocks; a Chrome extension detects finished replies, sends
them to a local Python server, shows approvals, and pastes `[BRIDGE RESULTS]` back into the chat.
Owner: Govind Sagar (GitHub `GOVINSAGA/chatgpt-local-agent-bridge`). Used as an interview showcase,
so code quality, docs and a clean commit history matter.

## Layout
- `server/bridge_server.py` - Python 3.9+ **standard library only** (no pip deps). HTTP API on
  127.0.0.1:8765, `parse_blocks()`, tools `t_*` in `TOOLS`, `Job` (threaded, approvals via Event),
  undo (`UndoLog`, `undo_job`; every new file tool must be in `FILE_TOOLS` and `touched_paths`),
  safety (`resolve_path`, `protected_paths`, `validate_workspace`, `check_blocked`), background
  threads (self-restart, backup mirror, push mailbox).
- `server/system_prompt.md` - the setup prompt taught to the LLM (placeholders `{{OS}}`, `{{TREE}}`, ...).
- `server/config.json` - **contains the secret token. Never print, read into output, or commit it.**
- `extension/` - Chrome MV3, plain JS, no build step. `content.js` (site ADAPTERS at the top, reply
  detection, panel UI in shadow DOM, stall nudge), `background.js` (relay, auto-pairing, self-update),
  `popup.*`, `manifest.json`.
- `tests/` - server tests (`unittest`). `helpers.py` points the server at a throwaway project and workspace.
  `tests/e2e/` - browser tests (puppeteer-core + Playwright's Chromium): `node tests/e2e/run.cjs`, or
  `--project <new folder>` to build and keep a sample project. Run them for every `extension/` change.
- `start_server.bat` - starts the server and relaunches it when it exits with code 3 (self-restart).
- `workspace/` - the bridge's own workspace: `WORKSPACE_GUIDE.txt` + `claude-llm-bridge/` (read-only
  mirror of this repo, kept in sync by the server). Git-ignored. Don't edit the mirror by hand.
- `.bridge/` - push mailbox and undo backups (git-ignored). `CREDENTIALS/` - user secrets (git-ignored, never open).

## Running and testing
- Run: `start_server.bat` (or `python server\bridge_server.py`). Load `extension/` unpacked in Chrome.
- Quick checks before every commit: `python -m unittest discover -s tests` (standard library,
  temporary folders only) and `node --check extension/content.js` (and the other .js files).
- Server behaviour is easiest to test by POSTing to `/execute` with a token from a **test** config
  (separate port, separate workspace, `"backup_sync": false, "push_requests": false, "auto_restart": false`)
  - never against the user's live server or config.
- Live behaviour lives in `content.js` adapters: verify selector changes against the real site.

## Workflow (must follow)
One feature/fix = one commit, pushed. For behaviour changes also: bump `VERSION` in
`bridge_server.py`, add an entry at the top of `docs/EVOLUTION.md` (Problem -> Change -> Why it's better,
plus a row in the at-a-glance table), update `docs/ARCHITECTURE.md` if the design changed, and the version
line in `README.md`. Bump `manifest.json` version only when `background.js`/`manifest.json` change.
Conventional Commits (`feat:`, `fix:`, `docs:`, `chore:`). Never commit: `CREDENTIALS/`,
`server/config.json`, `.env`, `*.token`, `workspace/`, `.bridge/`. Check `git status` before committing.
Claude Code can commit and push directly with the user's git login (the `.bridge` push mailbox was a
workaround for a chat session without git access).

## Hard-won lessons (don't regress these)
- ChatGPT markup (verified Dec 2026): replies `[data-chatgpt-assistant-response]`, finished when
  `data-final-response` is present / no Stop button, code blocks `div[data-code-block-source]` (not `<pre>`),
  send button `form button[aria-label="Send"]`, input is ProseMirror (paste event keeps newlines).
- DeepSeek: replies `.ds-markdown`; finished when the copy/regenerate row (`.ds-button--iconLabelTertiary`)
  appears next to the `.ds-message` wrapper; Enter sends. After an outage a message holds only
  thinking and no answer. Sometimes it writes its own tool calls (`DSML ... invoke`) instead of blocks.
- Gemini: replies `message-content`, still writing while `[aria-busy="true"]` inside `model-response`; input is
  `.ql-editor` only (a hidden, always empty `.ql-clipboard` sits next to it); pastes arrive late; Send exists only with text.
- Long results become a ChatGPT "pasted text" attachment: always verify that Send actually sent.
- Models write `content: |` instead of `---`; the parser accepts it. Empty writes are refused, never "OK".
- Models sometimes announce a step without a block -> the panel nudges (max 2). No reply at all (outage)
  -> it asks to continue after `QUIET_S`. Never send or overwrite text the user is typing.
- Several chats run at once: never read `CFG["workspace"]` directly, use `workspace()` (per-thread project). Every
  request from `content.js` carries `project`; an unknown project is an error, never a fallback.
- A full ChatGPT chat shows `form aside[role="status"]` ("Context window full"); Send looks active but the text stays in the
  box. Only a message that could not be sent starts a handover, never the notice alone (old chats get opened to read).
- Saving `content.js` or `bridge_server.py` here updates the user's live tabs and server at once. Test in a copy, and install
  only while no job is running.
- A page hidden for a minute gets its timers only once a minute: in `content.js` use `sleep()`/`every()`, never `setTimeout`/
  `setInterval`, for anything the loop depends on. Puppeteer switches this slow-down off (`throttled` turns it on).
- Long replies get cut off before `@@END` -> nothing runs, the panel asks for smaller parts (max 2).
- `chrome.runtime.reload()` unloaded the extension for good in testing -> `content.js` is hot-swapped instead;
  background/manifest changes need one manual reload. Chrome gives new pages the `content.js` it cached at extension
  load, so `background.js` re-injects the current one (`pageLoaded`).
- Command output must go to temp files, not pipes: background children (dev servers) inherit pipes and
  hang the job forever on Windows. Long-running programs use `start`/`ps`/`logs`/`stop`.
- The LLM must never be able to edit the live bridge: sandbox, read-only mirror, `validate_workspace()`.

## Roadmap
- In progress: VS Code extension, design and build order in `docs/design/vscode-extension.md`, built in the worktree
  `E:\claude-llm-bridge-dev` (branch `vscode-extension`) and merged into `main` step by step.
- Option B (next): a VS Code extension that sends tasks + editor context (open file, selection,
  diagnostics) to the chat through the server, with diff review. Option C later: an OpenAI-compatible
  `/v1/chat/completions` endpoint so Cline/Continue can use the web chat (fragile: history mismatch, ToS risk).
- Also: job history in the panel (the log exists: `.bridge/history/`), file upload into the chat, untested adapters
  (Qwen, Mistral, Grok).
