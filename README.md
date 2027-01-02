# LLM Web Bridge

Use a web LLM chat (ChatGPT, DeepSeek, Gemini, ...) as the "brain" that works on your PC,
without any API key. The LLM writes action blocks, a Chrome extension picks them up, a local
Python server runs them, and the results are pasted back into the chat automatically.

```
 ┌──────────────── Chrome ─────────────────┐        ┌──────── your PC ────────┐
 │ chatgpt.com / chat.deepseek.com          │        │  server/bridge_server.py │
 │   LLM reply with @@BRIDGE blocks         │  HTTP  │  parse → approve → run   │
 │   └─ extension (content.js) ─────────────┼──────► │  read/write/mkdir/delete │
 │        panel: approve / reject           │ ◄──────┼─ run / run_python/format │
 │   results pasted + sent back to the chat │ report │  (workspace sandbox)     │
 └──────────────────────────────────────────┘        └──────────────────────────┘
```

**Version 0.12.2** · Documentation: [Architecture](docs/ARCHITECTURE.md) · [Evolution](docs/EVOLUTION.md) · [Workflow](docs/WORKFLOW.md)

## Setup (5 minutes)

1. **Start the server** – double-click `start_server.bat` (needs Python 3.9+, no pip packages).
   The first run creates `server/config.json` with a secret token.
2. **Load the extension** – open `chrome://extensions`, turn on *Developer mode*, click
   *Load unpacked* and pick the `extension` folder.
3. **Nothing to paste** – the extension fetches the token from the server by itself the first
   time it connects ("pairing"). The popup should show *Connected ✓ (paired automatically)*.
4. **Open ChatGPT or DeepSeek** – a dark *LLM Bridge* panel appears bottom-right.
   Click **Insert setup prompt**, press Send. The LLM replies `READY`.
5. Give it a task, e.g. *"Create a Flask hello-world app in a folder `web`, run it once to check it imports."*

## The two modes

Switch any time from the panel's **Mode** dropdown (or `start_server.bat --auto` / `--manual`).

| Mode | Behaviour |
|---|---|
| **manual approve** (default) | Read-only actions (`read_file`, `list_dir`, `search`, `info`) run straight away. Every write, delete, move, command or Python run shows an approval card with the full content. Approve / Reject / Approve all / Reject all. |
| **automatic** | Everything runs immediately and results are sent back without stopping. |

Always on, in both modes:
- **Sandbox** (panel checkbox): file paths must stay inside the workspace folder (default `workspace/` next to this README). Turn it off to let the LLM work anywhere on the PC.
- **Blocked commands**: things like `format C:`, `rm -rf /`, `diskpart`, `shutdown` are always refused (`blocked_patterns` in `config.json`).
- **Limits while you are away**: the panel pauses itself when
  - the same step fails **6** times with the same error and nothing changed in between,
  - the same step fails **16** times in spite of changes in between,
  - it did **150** automatic rounds, or moved to a new chat **10** times.

  After 3 and 8 failures the LLM is told to try something else. The counts go on in a new chat and start again when
  you send a message. When paused, the results wait in the chat box: press Send (add a hint if you like) or turn
  *Watch* back on. The numbers are at the top of their sections in `extension/content.js`.
- The server only listens on `127.0.0.1` and requires the token. It hands the token out only to a
  Chrome extension (web pages are refused), checks the Host header against DNS-rebinding tricks,
  and locks to the first extension that pairs. To pair a different extension (or after moving
  the `extension` folder, which changes its id), delete `"paired_extension"` from `server/config.json`
  and restart the server.

Panel switches: **Watch** = detect and run new replies automatically (off = use *Run last reply*).
**Auto-send results** = press Send for you (off = results are only typed into the box).

## When a chat is full

A long task can outgrow a chat (ChatGPT: "Context window full"). The next chat continues the work from two records:

- **`PROJECT_NOTES.md`** in your project: goal, decisions, what is done, problems and the next step. The LLM
  writes it and the bridge reminds it when it is missing or old. You can read and edit it too.
- **A log of the project's jobs**, written by the server in `.bridge/history/` (git-ignored, outside the sandbox). It
  holds each action and the first 160 characters of each command, for the last 300 jobs or more.

In *automatic* mode the panel then opens a new chat in the same tab and sends the setup prompt, the notes, the
last jobs and the results that didn't fit. After ten moves without a message from you it stops and asks. In
*manual* mode, or with *Watch* or *Auto-send* off, click **Continue in new chat** yourself. The button also works
earlier, for example when a chat gets slow. The full chat stays in the site's chat list.

The notice is recognised on ChatGPT in English. On other sites and in other languages, use the button.

## Undo

**Undo last job** in the panel puts back the files that the last reply changed. The first click shows what
would be undone, the second does it. Click again to step further back, job by job.

- Covers everything done with the file tools: write, append, replace, delete, move, copy, mkdir, format.
- Does **not** cover files changed by commands (`run`, `run_python`, `start`) - the bridge can't know what a
  command touches. The panel says when a job ran commands; use git for those.
- Files you edited after the job are never overwritten: undo skips them and lists them.
- The LLM can't press Undo. It is told in its next results which files went back, so it reads them again.
- Backups live in `.bridge/undo/` (git-ignored, outside the sandbox), for the last 50 jobs. An action that
  touches more than 200 MB or 20,000 files, or a folder containing links, still runs but is reported as
  not undoable. There is no redo.

## Automatic updates (no manual reloads)

| You change | What happens |
|---|---|
| `server/bridge_server.py` | The server restarts itself (when no job is running). If the new code has a syntax error it keeps running the old code and prints the error. Needs `start_server.bat`, which starts it again. Turn off with `"auto_restart": false` in `config.json`. |
| `server/system_prompt.md`, `config.json` mode/sandbox via the panel | Used immediately, nothing to restart. |
| `extension/content.js` | Hot-swapped into the open chat tabs within ~5 s - no extension reload, no page refresh. |
| `extension/popup.html` / `popup.js` | Nothing needed - the popup is loaded fresh each time. |
| `extension/background.js` / `manifest.json` | The panel says so. Click the reload icon of LLM Web Bridge on `chrome://extensions` once; open chat tabs re-attach (or refresh themselves when the chat box is empty). |

## Working on your own projects (VS Code)

The LLM can work directly in any project folder - open the same folder in VS Code and you see every
change live in the editor and in Source Control.

1. In the panel click **+ Add folder**, paste the project's full path (VS Code: right-click the folder
   -> *Copy Path*) and click **Add & use**.
2. Start a **new chat** and click **Insert setup prompt** - the prompt now describes *that* project
   (folder tree, "follow the existing structure and tooling").
3. Give it a task. Relative paths and `run` commands work inside the project.

**Several chats at once.** Every chat has its own project: choosing one in the **Project** dropdown changes only
that chat, and a chat gets its project back after a refresh or when you reopen it. So ChatGPT, Gemini and
DeepSeek can work side by side in three projects with one server. A new chat starts with the project you chose
last - check the dropdown before the first task. *Mode* and *Sandbox* apply to all chats. Two chats in the same
project can overwrite each other's files.

Switch between projects with the **Project** dropdown; `bridge` is the bridge's own workspace (backup +
guide). Projects are stored in `"workspaces"` in `server/config.json`. For safety the server refuses a
whole drive, your home folder, and any folder that is or contains the live bridge code.
Keep **Sandbox** on so the LLM stays inside the chosen project; use your project's git to review or undo.

## Pushing to GitHub automatically ("push mailbox")

The running server watches `.bridge/push_request.json` (folder is git-ignored and outside the LLM's
workspace). When a request appears - e.g. written by Claude after a feature or fix - the server:
`git add -A` -> **refuses and unstages** if anything sensitive is staged (`CREDENTIALS/`, `config.json`,
`.env`, `*.token`, `workspace/`) -> `git commit` with the requested message -> `git push`, using this
PC's own git/GitHub login. The outcome (commit hash or error) is written to `.bridge/push_result.json`.

```json
{"id": "any-id", "message": "feat: short summary\n\nlonger description"}
```

Needs the project to be a git repo with a remote and a working login (e.g. `gh auth login` + `gh auth setup-git`).
Turn off with `"push_requests": false` in `config.json`.

## Letting the LLM see this project's own code (read-only backup)

With the sandbox on, the LLM only sees `workspace/`:

- `workspace/claude-llm-bridge/` - a **read-only backup** of this project. The running server keeps it
  identical to the real code (on start, and a few seconds after any change). The LLM can read it but
  every write/edit/delete/move there is refused, and the files carry the read-only flag.
  `CREDENTIALS/`, `server/config.json`, `.env` and `.git` are never copied.
  Server not running? Use `sync_to_workspace.bat`.
- `workspace/llm-versions/<name>/` - where the LLM builds **its own versions**: it copies the backup there
  and edits the copy. You review it and copy what you like into the real project.
- `workspace/WORKSPACE_GUIDE.txt` - explains all this to the LLM (also read-only). The setup prompt tells
  the LLM to read it first and includes the workspace folder tree.

Settings: `"backup_sync"` and `"backup_readonly"` in `config.json` (both on by default).

## Tools available to the LLM

`info`, `list_dir`, `read_file`, `search`, `write_file`, `append_file`, `replace_in_file`,
`mkdir`, `delete`, `move`, `copy`, `run` (PowerShell on Windows; pwsh 7 if installed),
`run_python`, `start` / `ps` / `logs` / `stop` (long-running programs such as dev servers), `format` (black/ruff for Python, prettier for JS/CSS/HTML/MD, JSON built in,
clang-format/gofmt/rustfmt when installed).

Block format the LLM uses:

```
~~~text
@@BRIDGE
tool: write_file
path: app/main.py
---
print("hello")
@@END
~~~
```

## Settings – `server/config.json`

| key | default | meaning |
|---|---|---|
| `workspace` | `../workspace` | root folder for relative paths |
| `mode` | `manual` | `auto` or `manual` |
| `sandbox` | `true` | restrict file tools to the workspace |
| `auto_approve_reads` | `true` | in manual mode, don't ask for read-only tools |
| `shell` | `auto` | `auto`, `powershell`, `pwsh`, `cmd`, `bash` |
| `command_timeout` | `120` | seconds per command |
| `max_output_chars` | `6000` | output is trimmed so it fits in the chat |
| `undo_keep` | `50` | how many jobs keep their undo backup (`0` = undo off) |
| `undo_max_mb` | `200` | largest action that is backed up for undo |
| `port` | `8765` | change it in the extension popup too |

Restart the server after editing the file (the panel's Mode/Sandbox switches apply instantly).

## Adding a new website or fixing a broken one

Chat sites change their HTML. All site-specific selectors live at the top of
`extension/content.js` in `ADAPTERS` (assistant message element, "is generating" check,
input box, send button). Add the site's URL to `content_scripts.matches` in `manifest.json`,
then click the reload icon on `chrome://extensions` and refresh the chat tab.

## Adding a new tool

Write a function `def t_mytool(a, body): ... return "text result"` in `bridge_server.py`,
add it to `TOOLS` (and to `READ_TOOLS` if it changes nothing, or to `FILE_TOOLS` and `touched_paths()` if it
changes files, so it can be undone), and describe it in
`server/system_prompt.md` so the LLM knows it exists.

## Running the tests

```
python -m unittest discover -s tests
```

Standard library only, like the server. The tests use temporary folders and a free port, so they never
touch your config, your workspace or a running server.

**Browser tests** (Node 18+) run the real extension and server in Chromium against a mock ChatGPT page, with
a scripted LLM (on mock ChatGPT, Gemini and DeepSeek pages): undo, approvals, cut-off replies, and a small project built in parts, tested and fixed.

```
cd tests/e2e
npm install
npx playwright install chromium
node run.cjs
```

`node run.cjs --only <text>` runs the scenarios whose name contains the text.
`node run.cjs --project <empty or new folder>` builds only the sample project and keeps it, so you can look at
the result. A mock page can't show that a chat site changed its HTML - try the real site for that.

## Troubleshooting

- **Panel says "not reachable"** – the server window isn't running, or the port differs.
- **"paired with another extension"** – delete `"paired_extension"` from `server/config.json`, restart the server, click *Pair again* in the popup.
- **Changed extension files not taking effect** – `content.js` swaps in by itself within a few seconds; for `background.js`/`manifest.json` click the reload icon on `chrome://extensions`.
- **Reply not detected** – click *Run last reply*; if that also finds nothing, the site's
  selectors need updating (see above).
- **"Reply was cut off before @@END"** – the reply hit the site's length limit, so nothing in it ran. The panel asks the LLM for smaller parts by itself (twice at most; not when *Watch* or *Auto-send* is off).
- **The chat site has an outage** ("Server is temporarily unavailable", a reply that stops while thinking) – the
  panel asks the LLM to continue after 30 s without any change, then after 1, 2, 5 and 5 minutes. It never does
  so while you have text in the chat box. To stop it, turn off *Watch*.
- **The page was refreshed, or the bridge updated, while a step was running** – the panel goes on with that step and sends
  its results. If the server itself was stopped, it tells the LLM to check what was done.
- **The chat tab is in the background** – that's fine, it may stay behind other windows or tabs. Only don't close it, and keep
  the PC awake.
- **Results typed but not sent** – the site's send button changed; turn off *Auto-send* and press Send yourself, or update `sendButton` in the adapter.
- **LLM writes blocks outside a code block** – remind it: "always wrap @@BRIDGE blocks in a ~~~text fence".

> Note: automating a chat website's UI may go against that site's terms of use. Keep the
> pace human-like and use it on your own account at your own risk.
