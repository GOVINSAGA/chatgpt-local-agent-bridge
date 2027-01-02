# Architecture - LLM Web Bridge

> Turn a **free web LLM chat** (ChatGPT, DeepSeek, Gemini …) into an agent that can read, write,
> run and format code **on your own PC** - without an API key.

This document explains how the system works, why it is built this way, and which problems had to
be solved along the way. The project's history is in [EVOLUTION.md](EVOLUTION.md).

---

## 1. The problem

LLM APIs cost money per token and need an API key. Web chats are free or cheap, but they are
"brains in a jar": they can write code, yet they cannot touch your files or run anything.

**Goal:** give a web chat "hands" on the local machine, safely, with as little friction as an API agent:

| Requirement | How it is met |
|---|---|
| No API key, use the normal chat website | A browser extension reads replies from the page and types results back in |
| Real actions on the PC | A local Python server executes a small set of tools |
| Safe by default | Sandbox, approval mode, blocked commands, token auth, read-only backup |
| Low friction | Auto-pairing, auto-send, self-updating extension, self-restarting server |
| Works across chat sites | Site "adapters" isolate every site-specific DOM detail |
| Zero install pain | Server uses the Python standard library only; extension is plain JavaScript (no build step) |

---

## 2. High-level design

```mermaid
flowchart LR
    subgraph Browser["Chrome"]
        Chat["Chat website<br/>(ChatGPT / DeepSeek / ...)"]
        CS["content.js<br/>watcher + panel"]
        BG["background.js<br/>service worker"]
        Chat <-- "DOM read / type + send" --> CS
        CS <-- "chrome.runtime messages" --> BG
    end
    subgraph PC["Your PC (127.0.0.1)"]
        SRV["bridge_server.py<br/>HTTP API + job runner"]
        TOOLS["Tools<br/>files / shell / python / format"]
        WS[("workspace/<br/>sandbox")]
        PROJ[("real project<br/>(outside sandbox)")]
        SRV --> TOOLS --> WS
        SRV -. "mirror (read-only backup)" .-> WS
        PROJ -. "watched" .-> SRV
    end
    LLM(("LLM in the cloud")) <--> Chat
    BG <-- "HTTP + token" --> SRV
```

Three pieces, each with one job:

| Piece | Runs where | Responsibility |
|---|---|---|
| **LLM** (ChatGPT, DeepSeek …) | Cloud, normal chat page | Plans and writes `@@BRIDGE` action blocks |
| **Chrome extension** | User's browser | Detects finished replies, extracts blocks, shows approvals, pastes results back |
| **Bridge server** | User's PC, `127.0.0.1:8765` | Parses blocks, enforces safety rules, runs tools, reports results |

The LLM never talks to the PC directly. Every action passes through code the user owns and can audit.

---

## 3. The protocol: action blocks

The LLM is taught a tiny text protocol by the setup prompt ([`server/system_prompt.md`](../server/system_prompt.md)):

```text
~~~text
@@BRIDGE
tool: write_file
path: app/main.py
---
print("hello")
@@END
~~~
```

- **Header lines** (`key: value`) are the arguments; the line `---` starts the **raw body** (file content,
  shell command, code). The body is never escaped, so the LLM can write any code verbatim.
- Blocks sit inside a `~~~` (tilde) fence. Chat sites render fenced code as code blocks, which keeps
  whitespace intact, and tildes don't collide with the ``` fences that appear *inside* files.
- Several blocks in one reply run **in order** as one job.
- The LLM must stop after its blocks; the results come back as a `[BRIDGE RESULTS]` message. It
  ends a task with the words `TASK COMPLETE` and no blocks.

**Why not JSON?** Asking an LLM to JSON-escape a 300-line Python file causes broken quotes and
newlines. A header + raw body format is far more robust (the same idea as HTTP or email messages).

**Tools** (all in `bridge_server.py`, functions named `t_<tool>`):
`info`, `list_dir`, `read_file`, `search`, `write_file`, `append_file`, `replace_in_file`, `mkdir`,
`delete`, `move`, `copy`, `run` (PowerShell on Windows, bash elsewhere), `run_python`,
`start` / `ps` / `logs` / `stop` (background programs such as dev servers), `format`
(black / ruff / prettier / clang-format / gofmt / rustfmt, whichever is installed).

---

## 4. One round, step by step

```mermaid
sequenceDiagram
    autonumber
    participant L as LLM (chat site)
    participant C as content.js
    participant B as background.js
    participant S as bridge_server.py
    participant U as You

    L->>C: reply streams into the page
    C->>C: wait until finished<br/>(site signal + text stable 2.5 s + @@END count)
    C->>B: execute(text)
    B->>S: POST /execute (token)
    S->>S: parse_blocks -> Job (thread)
    S-->>B: job_id
    loop every 0.4 s
        C->>B: job(id)
        B->>S: GET /job?id=
        S-->>C: progress / pending approval
        opt manual mode and action changes something
            C->>U: approval card (tool, args, full body)
            U->>C: Approve / Reject / Approve all / Reject all
            C->>B: approve(decision)
            B->>S: POST /approve
        end
    end
    S-->>C: [BRIDGE RESULTS] report
    C->>L: type report into chat box + press Send
```

### 4.1 Detecting a finished reply (`content.js → tick()`)
Chat sites stream text, so acting too early would run half-written code. A reply is treated as
finished only when **all** of these hold:
1. the site's own "still generating" signal is off (ChatGPT: *Stop* button gone and the message has
   `data-final-response`; DeepSeek: the copy/regenerate button row has appeared),
2. the extracted block text hasn't changed for 2.5 s,
3. the number of `@@END` markers is at least the number of `@@BRIDGE` markers.

**Stall recovery.** Some models reply *"First, I'll inspect the workspace…"* and stop without an
action block, so nothing runs and the loop stalls. When a finished reply has no blocks, announces a step
("I'll / let me / first, …"), isn't a question and isn't `TASK COMPLETE`, the panel sends one short nudge
asking for the block (at most two in a row, never for replies that were already on the page).

**No reply at all.** An outage can swallow the reply, or stop it while the model is still thinking. After each
message it sends, the bridge therefore expects an answer: if the page is idle and unchanged for 30 s it asks
the LLM to continue, with growing waits (1, 2, 5, 5 minutes), and then gives up with a message. A reply to the
bridge with neither blocks, a question nor `TASK COMPLETE` is treated as a stall too. Messages the user typed
themselves are not covered: the bridge only follows up on its own.

**Cut-off replies.** A long file can hit the site's length limit, so the reply finishes without its last
`@@END`. Half a block must never run (it could save half a file). If a finished reply stays incomplete for
8 s, the panel says so and asks for the blocks again in smaller parts, at most two times in a row.

**Stuck tasks.** The server marks each result (`outcome()`): did it fail (an error or an exit code), which step was
it (command text, or file tool and arguments), and is it the same error (numbers left out, as times always differ). The
panel counts per step in `checkLimits()`: a success removes the step, any other successful change restarts only the
"identical" count. Counts live in `sessionStorage`, so they survive moving to a new chat. A reply that doesn't answer
a message of the bridge means that the user wrote something, which resets them.

**A full chat.** `sendToChat()` checks the adapter's `isFull()` when a message stays in the box. The tab then asks the
server for the first message of a new chat (`/handover`), keeps it in `sessionStorage`, opens `newChat()` and sends it
there. The same tab is used on purpose: two chats must not work on one task. A count of moves is reset only by
*trusted* events (a real key press or click on Send), which the extension can't produce itself, so a runaway
task ends after ten moves. If a site gives the new chat its address without a click by the user, it is the same chat.

**Hidden tabs.** Chrome runs the timers of a page that is hidden for a minute only once a minute. Messages from the service
worker are not delayed, so `sleep()` and `every()` let `background.js` keep the time while the tab is hidden. The page's
own timer stays as a fallback.

**Interrupted steps.** A step can outlive the page and the script that started it. The tab keeps the job's id in
`sessionStorage` until its results are in, and a new copy of the panel goes on waiting (`resumeJob()`). The server
writes finished results to `.bridge/results/` *before* it reports the job as done, because it may restart right after.
If a job is unknown, the server stopped in the middle: the LLM is told that the step may be half done.

Each executed reply is remembered by a key (`page path | message id | hash of text`), so a reply
never runs twice. Replies already on the page when it loads, or when you open an old chat, are
marked as seen and never executed. (From an empty page, several replies appearing at once mean an old chat.)

### 4.2 Reading code blocks
Code is extracted from code-block elements (`pre`, or ChatGPT's newer `div[data-code-block-source]`),
using `innerText` so line breaks survive the site's syntax-highlighting markup. If the LLM forgot the
fence, the message's plain text is used as a fallback. A reply containing the setup prompt itself is
ignored, so the example blocks in the prompt are never run.

### 4.3 Typing results back
- `textarea` inputs (DeepSeek): set the value through the native setter, then fire an `input`
  event, so React notices the change.
- Rich editors (`contenteditable`, ChatGPT's ProseMirror): dispatch a synthetic **paste** event with
  a `DataTransfer`, which keeps newlines and indentation; `execCommand('insertText')` as fallback.
- Send: click the site's send button when it becomes enabled, otherwise press Enter.

### 4.4 Site adapters
Everything site-specific is in one table at the top of `content.js`:

```js
{ name, match,            // hostname regex
  messages(),             // assistant message elements
  isGenerating(),         // is a reply still streaming?
  messageId(el),          // stable id (optional)
  input(), sendButton(),  // where to type / what to click
  isFull(), newChat() }   // no space left (optional) / address of a new chat
```

Chat websites change their HTML often. When ChatGPT changed its markup (no more `<pre>`, no more
`data-message-author-role`), only the adapter needed updating - the rest of the system was untouched.
A generic adapter covers unknown sites with common selectors.

---

## 5. The server (`server/bridge_server.py`)

Standard library only (`http.server`, `subprocess`, `threading`, …): `python bridge_server.py` runs
on any machine with Python 3.9+, no `pip install`.

| Area | Key functions |
|---|---|
| Parsing | `parse_blocks()` - regex over `@@BRIDGE … @@END`, header/body split |
| Paths & safety | `resolve_path()` (sandbox + read-only check), `protected_paths()`, `check_blocked()` |
| Execution | `t_*` tool functions, `run_process()` (output to temp files, timeout kills the whole process tree, UTF-8, trimming), `t_start()` background processes with log files, `pick_shell()` |
| Undo | `touched_paths()`, `class UndoLog` (records each file tool), `undo_info()`, `undo_job()`, `restore()` |
| Projects | `use_project()`, `workspace()`, `project_path()` - the project of the current thread |
| Jobs | `class Job` - runs actions in a thread, pauses on `threading.Event` for approvals |
| History, handover | `log_job()`, `notes_reminder()`, `handover_prompt()` - what a new chat needs to go on |
| Reporting | `build_report()` - the text pasted back into the chat; `save_results()` keeps the last 20 on disk |
| HTTP | `Handler` - `/health`, `/pair`, `/config`, `/prompt`, `/execute`, `/job`, `/approve`, `/undo`, `/handover`, `/ext-version` |
| Prompt | `system_prompt()` - fills in OS, shell, workspace, sandbox state and the live folder tree |
| Background threads | `watch_own_code()`, `watch_project()` + `sync_backup()`, `watch_push_requests()` |

### 5.1 Job model and approvals
`POST /execute` returns a `job_id` straight away, and the job runs in its own thread. The browser polls
`GET /job` instead of holding one long request open, because Chrome's MV3 service workers can
be stopped at any time, while short polling requests keep them alive and survive restarts.

In **manual** mode, before any action that changes something, the job sets `pending` and waits on a
`threading.Event`. The panel shows the full content, and the user's decision arrives via `POST /approve`.
Read-only tools (`read_file`, `list_dir`, `search`, `info`) never need approval. **Auto** mode skips the wait.
The mode can be switched at runtime from the panel.

### 5.2 Output shaped for an LLM
Results go back into a chat, so the report is plain text, starts with `[BRIDGE RESULTS]`, labels
every action `OK / ERROR / REJECTED`, trims long output (head + tail, 6,000 chars), and ends with an
instruction for the next step. Errors are written so the model can fix itself (e.g. *"FIND text
appears 3 times; make it unique or add `all: true`"*).

### 5.3 Undo
Every file tool runs through `UndoLog.run()`:

1. **Before:** `touched_paths()` lists every path the tool may create, change or remove (including new parent
   folders); files are copied to `.bridge/undo/<job>/`, outside the sandbox and git-ignored.
2. **After** (also when the tool failed halfway): only paths whose state really changed are kept in
   `manifest.json`, with the hash of their new content.
3. **Undo** walks the steps backwards. A path is restored only if it still has that hash; otherwise the user
   changed it since, and their version wins. Files are swapped in with `os.replace`, and entries that failed
   (file in use) stay recorded for another try.

*Why copies and not git?* It works in any folder, includes ignored files and never touches the project's
repository. The price: changes made by commands are invisible to it, so the panel says when a job ran any.
A backup problem never blocks an action; the action is reported as not undoable instead. Undo is
deliberately not a tool: only the user can trigger it, and the next report tells the LLM what went back.

---

## 6. Security model

The bridge runs commands on a real PC, chosen by a model that reads untrusted text. Security is
layered, and each layer assumes the others can fail.

| Threat | Mitigation |
|---|---|
| A malicious **website** calls `127.0.0.1:8765` | Every call needs the secret token; no CORS headers, so pages can't read responses |
| **DNS rebinding** (attacker domain resolving to 127.0.0.1) | `Host` header must be `127.0.0.1`/`localhost` |
| Another program or extension grabs the token | `/pair` only answers a `chrome-extension://` origin, and locks to the **first** extension that pairs |
| LLM wanders around the disk | **Sandbox**: every path is resolved (including `..` and symlinks) and must stay inside `workspace/` |
| LLM breaks the bridge it depends on | Real code is outside the sandbox; the in-workspace copy is a **read-only mirror** (server-side refusal + read-only file flag + re-sync heals manual tampering) |
| Destructive commands | `blocked_patterns` (format, `rm -rf /`, diskpart, shutdown …) refused in every mode |
| Bad overwrite or delete | **Undo** of the last jobs' file changes; backups are outside the sandbox |
| Runaway loops | The panel pauses after 6 identical failures of a step, 16 failures in spite of changes, 150 rounds or 10 new chats without a message from the user |
| Hanging processes | Per-command timeout that stops the whole process tree; output captured via files so background children can't hold a job open; `stdin` closed; servers go through `start` |
| Prompt injection (a web page or file tells the LLM to do harm) | **Manual mode**: the human sees every change before it runs |
| Secrets pushed to GitHub | `.gitignore` + the push mailbox refuses to commit `CREDENTIALS/`, `config.json`, `.env`, `*.token`, `workspace/` |

```mermaid
sequenceDiagram
    participant B as background.js
    participant S as server
    Note over B: no token stored (first run)
    B->>S: POST /pair  (Origin: chrome-extension://<id>)
    S->>S: Host ok? Origin is an extension?<br/>paired_extension empty or same id?
    S-->>B: { token }  (id saved in config.json)
    B->>S: later calls with X-Bridge-Token
    Note over B,S: on 401 (token rotated) -> pair again once, retry
```

---

## 7. Workspace design: the LLM can read the bridge, not break it

```text
E:\claude-llm-bridge\              real project  (outside the sandbox)
├── server\  extension\  docs\ ...
└── workspace\                     the LLM's whole world
    ├── WORKSPACE_GUIDE.txt        read-only: where you are + the rules
    ├── claude-llm-bridge\         read-only mirror of the real project
    └── llm-versions\<name>\       the LLM's own editable copies
```

- The setup prompt includes the live folder tree and tells the LLM to read `WORKSPACE_GUIDE.txt` first.
- `watch_project()` snapshots the real project every 3 s; on any change `sync_backup()` mirrors it
  (adds, updates, deletes), skipping secrets, `.git` and caches, and re-applies the read-only flag.
- To change the bridge, the LLM copies the mirror into `llm-versions/<name>/` and works there; a human
  reviews it and promotes changes into the real project. Then the mirror updates by itself.

This is the same idea as a staging environment: the running system and the system under development
are separate, so an experiment can't take down the tool that runs it.

### 7.1 Project workspaces (use with VS Code)
The active workspace can be switched to any project folder from the panel (`"workspaces"` in
`config.json`, `apply_workspace_change()` / `validate_workspace()`):

- **Every chat has its own project.** The extension sends the project's name with each request, and the server
  answers inside `use_project()`, a thread-local override of `workspace()`. A `Job` runs in its own thread and
  keeps the project it was created with. Requests without a name use the last selected project
  (`CFG["workspace"]`), which is also what a new chat starts with. An unknown name is refused, never replaced.
- The bridge's own workspace (`BRIDGE_WORKSPACE`) is fixed: the backup mirror and the guide always
  live there and stay read-only, so switching projects never copies bridge files into a project.
- `validate_workspace()` refuses a drive root, the home folder, and any folder that is or contains the
  live bridge code (the LLM must not be able to edit the bridge it runs on).
- The setup prompt adapts: in a project it shows that project's tree and tells the model to follow
  the existing structure and tooling; in the bridge workspace it explains the read-only backup.
- The user keeps the project open in VS Code, so edits appear live, and git gives review and undo.

This is option A of the VS Code roadmap; option B (a VS Code extension that sends tasks and editor
context to the chat through the server) builds on it.

---

## 8. Operating without manual steps

| Change | What happens automatically |
|---|---|
| `bridge_server.py` edited | `watch_own_code()` compiles the new file; if valid and no job is running → exit code 3 → `start_server.bat` relaunches it. Broken code is refused and the old server keeps running |
| `content.js` edited | `background.js` compares per-file hashes from `/ext-version` and re-injects the new script into open chat tabs; the new instance takes over and the old one shuts itself down. Pages loaded later start with the copy Chrome cached when the extension was loaded, so they report in (`pageLoaded`) and get the current file too. No reload, no page refresh |
| `background.js` / `manifest.json` edited | Panel shows a one-click reload notice (see 10.3 for why it isn't automatic) |
| Code ready to publish | A request file in `.bridge/` → the server commits and pushes with the PC's own Git login, after a secrets check |

```mermaid
flowchart TD
    A[".bridge/push_request.json appears"] --> B["git add -A"]
    B --> C{"sensitive file staged?"}
    C -- yes --> D["git reset, write error to push_result.json"]
    C -- no --> E["git commit -F message"] --> F["git push"] --> G["push_result.json: commit hash"]
```

---

## 9. Testing

| Level | What was tested |
|---|---|
| Server, automated (`tests/`, `python -m unittest discover -s tests`) | Parser variants; sandbox and read-only mirror; blocked commands; file tools; timeouts and background children; approvals; undo of every file tool, user-edit conflicts and retries; token, pairing and Host checks over real HTTP |
| Server, by hand during development | Every tool; parser edge cases (code containing ```` ``` ````, indentation); sandbox escape (`../`); blocked commands; approve / reject / approve-all / reject-all; read-only backup refusals; mirror add/update/delete; pairing refusals (no origin, web origin, DNS rebinding, second extension); push mailbox against a real git remote (normal, secret staged, empty message) |
| Extension, automated (`tests/e2e/`, `node run.cjs`) | The real extension and server in Chromium with a mock ChatGPT page and a scripted LLM: undo, approvals, old and unfinished replies, cut-off replies, several chats at once, moving on from a full chat, building a small project in parts |
| Extension, by hand during development | Headless Chromium with the real extension and a mock chat page: streaming detection, old-reply protection, approval cards, auto-send, automatic pairing (no token / wrong token), hot-swap of `content.js`, server self-restart |
| Live sites | Real ChatGPT and DeepSeek sessions running multi-step tasks (create, run, edit with `replace_in_file`, format, delete) until `TASK COMPLETE` |

---

## 10. Design decisions and lessons

### 10.1 Extension instead of Playwright
Driving the browser with Playwright or Selenium means a separate, often logged-out browser and a
high chance of bot checks. An extension runs inside the user's normal, logged-in browser and
reads the page like the user does. It's more robust, and nothing extra pops up.

### 10.2 Polling over WebSockets
MV3 service workers are stopped when idle. Short polling requests are stateless, survive a
service worker restart, and need nothing beyond the standard library on the server.

### 10.3 `chrome.runtime.reload()` was tried and rejected
A self-reloading extension looked ideal. In testing, a self-reload **unloaded the extension for good**
(the new service worker never started, because nothing woke it). Three alternatives were
measured; the final design hot-swaps `content.js`, the file that changes most often (site selectors),
and asks for one click for the rare background/manifest changes. Lesson: test the platform's
lifecycle rather than trusting the API name.

### 10.4 Live-site verification beats assumptions
The first version used the ChatGPT selectors documented across the web. Testing on the live site
showed ChatGPT had changed its markup: replies, code blocks and the send button all had new
selectors. DeepSeek needed a different "finished" signal. This led to the adapter table and to
the rule that every adapter is verified against the live site.

### 10.5 Pipes vs. background children
A dev server started from a command (`Start-Process`, `&`) inherits the command's output handles.
With pipes, the bridge waited for an end-of-output that never came, and on Windows even the timeout
cleanup blocked, so a job hung forever (found in real use). Output now goes to temporary files: the
bridge waits only for the command itself, stops the whole process tree on timeout, and long-running
programs get their own `start`/`logs`/`stop` tools with log files.

### 10.6 Text protocol over function calling
Web chats have no function-calling API. A clearly fenced, human-readable protocol works with
any model, survives Markdown rendering, and keeps every action visible in the transcript.

---

## 11. Limitations and roadmap

- Site selectors need maintenance when chat websites change (contained to the adapters).
- A full chat is recognised on ChatGPT in English only; elsewhere the user clicks *Continue in new chat*.
- Undo covers the file tools, not what commands change; there is no redo.
- Qwen / Mistral / Grok adapters are untested guesses. An old chat that holds a single reply, opened from the
  empty start page, looks like a new chat, so its reply would run.
- Planned: VS Code extension (tasks + editor context + diff review through the bridge), file upload into the chat, web download tool, showing the job history in the panel.

---

## 12. Talking points (for a demo or interview)

1. **Problem → constraint → design:** no API, so the browser *is* the API. A content script plus a
   local executor, with a plain-text protocol that any model can follow.
2. **Robustness against a moving target:** streaming detection with three independent signals,
   site adapters, verification against live sites.
3. **Security thinking:** token + origin + Host checks (DNS rebinding), sandbox, approvals, blocked
   commands, a read-only self-copy, a secrets check before commits.
4. **Developer experience:** zero dependencies, auto-pairing, hot-swap, self-restart, push mailbox.
5. **Engineering honesty:** the `runtime.reload()` experiment that failed, why, and what replaced it.
