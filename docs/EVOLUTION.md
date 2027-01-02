# Evolution - how LLM Web Bridge grew

Every feature or fix is a commit, and every commit that changes behaviour adds an entry here:
**the problem → what changed → why it is better**. Newest first.
How this is maintained: [WORKFLOW.md](WORKFLOW.md). How the system works: [ARCHITECTURE.md](ARCHITECTURE.md).

Repository: https://github.com/GOVINSAGA/chatgpt-local-agent-bridge

## At a glance

| Version | Date | Theme | Commit(s) |
|---|---|---|---|
| 0.12.2 | 2027-01-02 | Fix: the bridge nearly stopped while its chat tab was hidden | see git log |
| 0.12.1 | 2026-12-30 | Fix: results lost when the page or server restarted during a long step | `a2625b9` |
| 0.12.0 | 2026-12-30 | Long tasks run alone, stuck ones pause: limits on repeated failures | `8ff26d1` |
| 0.11.0 | 2026-12-30 | A full chat continues in a new one: project notes, job log, handover | `4764e70` |
| 0.10.1 | 2026-12-30 | Fix: a refreshed long chat ran its last reply again | `f6fad7c` |
| 0.10.0 | 2026-12-29 | Every chat has its own project; several chats work side by side | `2d53ef3` |
| 0.9.3 | 2026-12-29 | The loop continues by itself after an outage of the chat site | `23ab82c` |
| 0.9.2 | 2026-12-29 | Fix: Gemini results never sent; old replies run again; updates lost on refresh | `3512e73` |
| 0.9.1 | 2026-12-29 | Fix: loop stalls when a long reply is cut off | `90a08e1` |
| 0.9.0 | 2026-12-28 | Undo: put back what the last job changed | `2fc33bb` |
| 0.8.1 | 2026-12-28 | Fix: edits changed every line ending in a file; automated server tests | `4ddcc4a`, `9f5edc1` |
| 0.8.0 | 2026-12-24 | Background programs (dev servers) + fix for jobs that hung forever | `3c5eff5` |
| 0.7.1 | 2026-12-23 | Fix: loop stalls when the LLM only announces a step | `bbfee51` |
| 0.7.0 | 2026-12-09 | Project workspaces: the LLM works in your VS Code projects | `670fe5f` |
| 0.6.2 | 2026-12-09 | Fix: empty files from YAML-style blocks; unsent results | `7465e9f` |
| 0.6.1 | 2026-12-09 | Fix: self-restart could interrupt a push | `00a910e` |
| 0.6.0 | 2026-12-08 | Push mailbox: commits without a terminal | `2981a88` |
| 0.5.0 | 2026-12-08 | Read-only backup + LLM's own versions | `43911df` |
| 0.4.0 | 2026-12-08 | Self-updating extension, self-restarting server | `43911df` |
| 0.3.0 | 2026-12-07 | Automatic pairing (no token copy/paste) | `43911df` |
| 0.2.0 | 2026-12-07 | The LLM understands the project (workspace copy, guide, tree in prompt) | `43911df` |
| 0.1.1 | 2026-12-07 | Verified on live ChatGPT and DeepSeek | `a6e0c48` |
| 0.1.0 | 2026-12-07 | First working bridge | `9f277d2` … `a6e0c48`, `0a9fbe6` |

> Note: versions 0.2.0–0.5.0 were built in one session and published together in `43911df`.
> From 0.6.0 on, every feature is its own commit.

### Growth (line counts measured from each commit)

| Version (commit) | Server lines | Extension lines | Safety layers | Manual steps left for the user |
|---|---|---|---|---|
| 0.1.x (`a6e0c48`) | 745 | 547 | token, sandbox, approvals, blocked commands, loop limit | paste token; reload extension + refresh tab after changes; restart server; push by hand |
| 0.2–0.5 (`43911df`) | 992 | 693 | + origin-locked pairing, DNS-rebinding check, read-only mirror of itself | one click for background/manifest changes; push by hand |
| 0.6.0 (`2981a88`) | 1074 | 693 | + secrets check before every commit | one click for background/manifest changes |

Versions up to 0.7.x have the same 14 tools; 0.8.0 adds 4 for background programs (18). The rest of the growth is in reliability, safety and automation.

---

## 0.12.2 - Works in a hidden tab
First step towards the VS Code extension, where the chat is always behind another window.
**Problem.** After one minute in the background, Chrome runs the timers of a page only once a minute. The panel needs
several timer ticks to see that a reply is finished, so each step took minutes.
**Change.** Measured first: messages from the extension's service worker still arrive on time. While the tab is hidden,
`sleep()` therefore asks `background.js` to wait, and the watcher runs on `sleep()` instead of `setInterval`.
**Why it's better.** A hidden chat is as fast as a visible one. The test hides the tab for over a minute with Chrome's real
slow-down; test tools switch that off by default, which had hidden the problem.

## 0.12.1 - Results survive refreshes, updates and restarts
Found in real use: a six-minute video render finished, and the server restarted for an update one second later. The
chat never got the result and waited forever.
**Problem.** Results existed only in the server's memory and in the page that waited for them.
**Change.** The tab remembers its running job and goes on with it after a refresh or an update of the panel. The server
saves results to disk before it reports a job as done. While the server is away the panel waits up to 5 minutes. If the
server stopped in the middle of a step, the LLM is told to check the files first.
**Why it's better.** A long step can't end in silence any more.

## 0.12.0 - Long tasks run alone, stuck ones pause
**Problem.** The bridge paused after 30 rounds, often before a chat was full, so a long task stopped as soon as the
user was away. A higher limit alone would let a stuck LLM repeat the same failing step for hours.
**Change.**
- Up to 150 rounds and 10 new chats without a message from the user. Both counts go on in a new chat.
- A step that fails 6 times with the same error and no change in between pauses the panel; with changes in between it
  is 16 times. At half of that the LLM is told to find the cause and try something else.
- When paused, the results wait in the chat box. Pressing Send or turning Watch on goes on and restarts the counts.
**Why it's better.** The limit now measures being stuck instead of being busy. Not caught: going in circles with steps
that all succeed; the limits on rounds and chats end that.

## 0.11.0 - A full chat continues in a new one
**Problem.** ChatGPT stopped a long task with "Context window full". The last results stayed in the box, and a new
chat knew nothing about the work. A full chat can't write a summary any more, so the record must already exist.
**Change.**
- The setup prompt teaches the LLM to keep `PROJECT_NOTES.md`. The results remind it after 3 jobs without notes and
  after every 10 jobs without an update (only jobs that can change something count).
- The server logs every job per project in `.bridge/history/`, whatever the LLM writes down.
- `POST /handover` builds the first message of the new chat: setup prompt, notes, last jobs, undelivered results.
- When a message can't be sent because the chat is full, the panel moves the tab to a new chat and sends it there.
  It stops after 3 moves without a message from the user. *Continue in new chat* does the same by hand.
- A new chat gets its address after its first message. The panel now recognises that, so a fast first reply isn't
  mistaken for an old one.
**Why it's better.** Tasks can be longer than one chat, and nothing depends on the full chat still answering. Opening
an old full chat never starts anything: only a message that could not be sent does.

## 0.10.1 - A refreshed chat never runs its last reply again
Found on live ChatGPT with a long chat.
**Problem.** The panel marks the replies it finds 2.5 s after the page opens as old. A long chat needs longer to
appear, and ChatGPT then shows only the messages near the screen. One reply on an empty page looked like the first
reply of a new chat, so its actions could run a second time.
**Change.** When a page is opened at the address of an existing chat, whatever appears first is old.
**Why it's better.** Refreshing or reopening a chat never repeats work.

## 0.10.0 - Every chat has its own project
Found in real use: ChatGPT, Gemini and DeepSeek ran at the same time. Choosing a project in one tab moved all
of them, so DeepSeek worked in Gemini's folder while its panel still showed the old project.
**Problem.** The active project was one global setting of the server, read again for every action.
**Change.**
- The extension names the chat's project in every request; the server runs the request in it
  (`use_project()`, per thread). A job keeps the project it was started with, whatever is chosen meanwhile.
- The panel remembers the project per tab and per conversation address.
- An unknown or deleted project is an error. Falling back to another one could write into the wrong folder.
- Undo and background programs belong to a project too: a job in one doesn't block undo in another, and two
  projects can both run a program called `web`. Reports name the project.
- The panel follows Mode, Sandbox and new projects set in other tabs.
**Why it's better.** One server drives several chats in different projects at once. Tested with three jobs that
can only finish if they really run in parallel, and with three chat pages in one browser.

## 0.9.3 - The loop continues by itself after an outage
Found in real use: DeepSeek reported "Server is temporarily unavailable" and stopped while still thinking.
The task went on only after the user typed something.
**Problem.** The panel reacted only to new replies. When none came, or one without action blocks that did not
announce a step, it waited forever. In the same chat DeepSeek also fell back to its own tool-call format
(`DSML ... invoke`), which the bridge can't run, with the same silent result.
**Change (`content.js`).**
- After every message the bridge sends, it expects an answer. If nothing on the page changes for 30 s, it asks
  the LLM to continue; then after 1, 2, 5 and 5 minutes, and then it says that it stopped.
- A reply to the bridge must contain blocks, ask a question or say `TASK COMPLETE`. Anything else broke off and
  gets the existing nudge (two at most). A foreign tool-call format gets an explanation with an example.
- DeepSeek counts as "still writing" while it only shows its thinking.
- Fix: the retry loop for Send could send text the user had just started typing. It now acts only on its own
  text, and the recovery waits while there is text in the chat box.
**Why it's better.** Short outages no longer need a person at the keyboard, without spamming the chat.

## 0.9.2 - Fix: Gemini results never sent; opening an old chat ran its last reply
Found in real use on Gemini, whose adapter had been an untested guess: results appeared in the chat box
and stayed there.
**Problem 1.** Gemini's editor (Quill) has a second, hidden editable box, `.ql-clipboard`, and the adapter
picked that one. It is always empty, so the bridge typed the results twice (paste, then the "nothing
arrived" fallback) and took the empty box for "message sent" - without ever pressing Send.
**Problem 2.** Opening an old chat from the empty start page ran that chat's last reply again: the panel
could not tell it from a new chat.
**Problem 3.** Found while checking the fix on the real page: a hot-swapped `content.js` was lost on refresh.
Chrome caches the script when the extension is loaded and gives that old copy to every new page.
**Change.**
- Gemini adapter rebuilt from the live page: the real editor, `aria-busy` as "still writing", message ids.
- `setInput()` waits up to 3 s for editors that accept a paste but insert it a moment later.
- From an empty page, a chat that appears with more than one reply is an old chat: its replies are marked
  as seen. A new chat starts with a single reply, which still runs.
- `background.js`: a page that starts with Chrome's cached `content.js` after an update gets the current one.
- Browser tests for all of this, with a mock Gemini page modelled on the real one.
**Why it's better.** The loop can run on a third site, and old work is never repeated by accident.

## 0.9.1 - Fix: loop stalls when a long reply is cut off
Found in real use: ChatGPT wrote a large script in one reply and stopped mid-line at `static =`.
**Problem.** The closing `@@END` never came. The panel rightly refused to run half a block, but it said
nothing and kept showing "watching", so the loop looked frozen.
**Change.**
- `content.js`: a reply that is finished, unchanged for 8 s and still missing an `@@END` is reported as cut off.
  The panel asks the LLM to send it again in parts (`write_file`, then `append_file`), at most two times in a
  row. Nothing from the cut-off reply runs, and replies already on the page are left alone.
- Setup prompt rule 3: write files longer than about 150 lines in parts from the start.
**Why it's better.** Large files no longer freeze the loop, and a half-written file is still never saved.
Checked with the real extension in Chromium: slow streaming, repeated cut-offs and recovery.

## 0.9.0 - Undo the last job
**Problem.** The LLM works in real projects, in automatic mode without asking. A bad overwrite or delete
could only be repaired with git - if the file was committed.
**Change.**
- Before a file tool runs, the server saves the current state of every path it may touch in
  `.bridge/undo/<job>/`; afterwards it keeps only what really changed, with a hash of the new content.
- **Undo last job** in the panel (`GET`/`POST /undo`): the first click shows what would be undone, the
  second does it. Repeat to step further back; each project has its own history (last 50 jobs).
- A file is restored only if it still has the content the job gave it. Anything the user edited since is
  skipped and listed; a locked file can be retried.
- Undo is not an LLM tool. The next results tell the model which files went back.
- Not covered: changes made by commands. The panel says so when a job ran any.
**Why it's better.** Automatic mode has a safety net that works in any folder, with or without git, and
never costs the user their own edits. 33 tests cover it, plus a run with the real extension in Chromium.

## 0.8.1 - Fix: edits changed every line ending in a file
**Problem.** On Windows, `replace_in_file` and the JSON formatter read files as text and wrote them back
as text. Python turned every `\n` into `\r\n` on the way out, so a one-word edit rewrote the whole file and
could show up in git as a change on every line.
**Change.** Both now work on the exact bytes: the FIND text matches either line ending, the replacement uses
the one the file already has, and untouched lines stay byte-identical, even in files with mixed endings.
Found while adding the first automated tests (`tests/`, standard library `unittest`), which now cover it.
**Why it's better.** Diffs show only what the LLM changed - essential when reviewing its work in VS Code.

## 0.8.0 - Background programs, and no more jobs that hang forever
Found in real use: building the pet store, ChatGPT started its web server with `Start-Process python app.py`
inside `run`. The job showed "running 0/1" for minutes, past its 120 s timeout, and the loop froze.
**Problem.** `run_process()` read output through pipes. The started server inherited those pipe
handles and kept them open, so the bridge waited for output that never ended; on Windows the timeout
cleanup blocked on the same pipes. A stuck job also postponed the server's self-restart forever.
**Change.**
- `run_process()` writes output to temporary files, waits only for the command itself, and on timeout
  stops the **whole process tree** (`taskkill /T` / process group). Reproduced: old code waits the full
  timeout for a command that finishes instantly; new code returns at once.
- New tools for long-running programs: `start` (background, own log file, returns first output),
  `ps`, `logs`, `stop` (stops the program and its children). `ps`/`logs` are read-only.
- Setup prompt rule 9: `run` only for commands that finish; servers and watchers via `start`.
- Self-restart waits for running jobs at most `command_timeout + 60 s`, so a stuck job can't block updates.
**Why it's better.** The agent can run real web projects: start the dev server, check its logs, test it,
stop it - and no command can freeze the loop anymore.

## 0.7.1 - Fix: loop stalls when the LLM only announces a step
Found in real use: first task in a new VS Code project ("make a pet products website"). ChatGPT replied
*"First, I'll inspect the workspace so the implementation fits"* - and stopped. No `@@BRIDGE` block,
so nothing ran, nothing appeared in VS Code, and the loop waited forever.
**Change.**
- `content.js`: when a finished reply has no blocks but announces a step ("I'll / let me / first, …"),
  isn't a question and isn't `TASK COMPLETE`, the panel automatically asks the model to send the block.
  At most 2 nudges in a row; replies already on the page are never nudged; resets after every real job.
- Setup prompt rule 8: never announce a step without its block - act, don't describe.
**Why it's better.** The agent loop recovers from the most common way a chat model breaks it, without
the user having to notice and type "continue". Verified with a mock that stalls exactly like this.

## 0.7.0 - Project workspaces: work in your VS Code projects
**Problem.** The LLM could only work in the bridge's own `workspace/`. To use the web chat for real
coding, it has to work in the user's projects - the folders open in VS Code.
**Change.**
- Named workspaces in `config.json` and a **Project** dropdown + **Add folder** in the panel; switching
  is validated server-side (`validate_workspace()`: no drive root, no home folder, nothing that is or
  contains the live bridge code).
- The read-only backup and the guide moved to a fixed `BRIDGE_WORKSPACE`, so they stay protected and are
  never copied into a project, whichever workspace is active.
- The setup prompt adapts to the active workspace (project tree + "follow the existing structure and
  tooling" vs. the backup rules in the bridge workspace).
**Why it's better.** The web chat becomes a coding agent for any project: open the folder in VS Code,
pick it in the panel, and every change shows up live in the editor and in git. This is step A of the
VS Code roadmap (B: a VS Code extension; C: an OpenAI-compatible endpoint).

## 0.6.2 - Fix: empty files from YAML-style blocks, results not sent
Found in real use: ChatGPT built a 3-file website, then the loop "stopped".
**Problem 1 (data loss).** ChatGPT wrote `content: |` + indented code instead of the `---` separator.
The parser read every code line as a header, the body was empty, and three **0-byte files were
reported as OK**. The echoed "headers" also blew the report up to ~12,000 characters.
**Problem 2 (stalled loop).** ChatGPT turns long pastes into an attachment; the extension clicked
Send before it was ready, the click was ignored, and nothing checked that the message went out.
**Change.**
- Parser accepts the common variants: `content: |` (YAML block, dedented), `command: dir` (inline),
  and a forgotten `---` (first non-`key: value` line starts the body). Header keys must look like keys.
- `write_file` / `append_file` refuse an empty body with an instruction the model can act on
  (`allow_empty: true` to create an empty file on purpose).
- Action summaries are capped (values at 60 chars, line at 200) and show the body size instead.
- `sendToChat` clicks the Send button of the composer's own form, then verifies that the composer
  and any pasted-text attachment are gone, retrying for ~20 s; otherwise the panel asks you to press Send.
- Setup prompt: explicit rule against `content:` headers.
**Why it's better.** Tolerant of how real models actually write, and it never reports success for
an empty write; a long result can no longer stall the loop silently.

## 0.6.1 - Fix: self-restart could interrupt a push
**Problem.** A change to `bridge_server.py` made the server restart itself. The restart waited for
running jobs but not for a commit/push from the push mailbox - so a push that included server code
could be cut off halfway. It surfaced when the version-bump commit raced its own restart.
**Change.** A `PUSH_BUSY` flag is set while the mailbox commits and pushes; `watch_own_code()`
waits for it, and no new push starts once a restart has been requested.
**Why it's better.** Publishing a server change is now safe: commit and push always finish
before the server restarts.

## 0.6.0 - Push mailbox (`2981a88`)
**Problem.** Publishing each change needed a terminal on the PC with a GitHub login. The AI
assistant writing the code has file access to the project folder, but not to the user's Windows
login - by design.
**Change.** The server watches `.bridge/push_request.json`. A request (just a commit message) makes it
run `git add -A`, check the staged files for secrets, then commit and push with the PC's own Git
login, writing the hash or the error to `.bridge/push_result.json`.
**Why it's better.** One-step publishing after every feature, credentials never leave the PC, and
a secret can't be committed by accident (`CREDENTIALS/`, `config.json`, `.env`, `*.token`,
`workspace/` are refused). Tested against a real remote, including a deliberately staged secret.

## 0.5.0 - Read-only backup, LLM's own versions (`43911df`)
**Problem.** Giving the web LLM a copy of the code meant it could edit that copy, and the user
might confuse its edits with the real thing.
**Change.** `workspace/claude-llm-bridge/` became a **mirror** that the server keeps identical to
the real project (on start and a few seconds after any change). The server refuses writes to it and to
the guide, and the files carry the read-only flag. The LLM builds its own versions in
`workspace/llm-versions/<name>/`.
**Why it's better.** A clean staging model: the running bridge can't be broken from inside a chat,
experiments are isolated and reviewable, and the LLM always sees current code.

## 0.4.0 - Self-updating extension, self-restarting server (`43911df`)
**Problem.** Every code change needed: reload the extension, refresh the chat tab, restart the server.
**Change.**
- Server: `watch_own_code()` restarts the server when `bridge_server.py` changes, after checking that
  the new code compiles and no job is running; `start_server.bat` relaunches it.
- Extension: per-file hashes from `/ext-version`; a changed `content.js` is hot-swapped into open
  tabs, and the old instance hands over to the new one.
**Lesson.** `chrome.runtime.reload()` was implemented first, and testing showed it **unloads the
extension for good**. It was replaced by hot-swap, plus a one-click notice for the rare
`background.js`/`manifest.json` changes.
**Why it's better.** Most changes (site selectors live in `content.js`) apply within ~5 s with no clicks.

## 0.3.0 - Automatic pairing (`43911df`)
**Problem.** The user had to copy a token from the server window into the extension popup.
**Change.** `POST /pair` hands out the token, but only to a `chrome-extension://` origin, only on a
genuine `127.0.0.1`/`localhost` Host header (blocks DNS rebinding), and only to the first extension that
pairs. On a 401 the extension re-pairs once by itself.
**Why it's better.** Zero setup friction, with *more* security than a pasted token (origin lock).

## 0.2.0 - The LLM understands the project (`43911df`)
**Problem.** With the sandbox on, the web LLM saw an empty workspace and knew nothing about the code.
**Change.** A copy of the project in the workspace, `WORKSPACE_GUIDE.txt` (where you are, the rules, the
architecture), and the live folder tree embedded in the setup prompt.
**Why it's better.** The model starts with a map instead of exploring blindly, and it knows the real
code is deliberately out of reach.

## 0.1.1 - Verified on live sites (`a6e0c48`)
**Problem.** The first selectors came from common knowledge of ChatGPT's HTML. On the live site,
ChatGPT had changed its markup: no `<pre>` code blocks, new reply container, new send button.
**Change.** Adapters rewritten from the live DOM: ChatGPT `[data-chatgpt-assistant-response]`,
`div[data-code-block-source]`, finished = `data-final-response`; DeepSeek finished = the action-button row
appears. Messages are keyed by id, because ChatGPT virtualises long threads.
**Why it's better.** Proven end-to-end with the real models: ChatGPT (create → run → format → re-run →
TASK COMPLETE) and DeepSeek (create → test → 3× `replace_in_file` → re-test → delete → TASK COMPLETE).

## 0.1.0 - First working bridge (`9f277d2` … `a6e0c48`, `0a9fbe6`)
**Problem.** Use a web chat as the "brain" for local tasks without an API key.
**Change.** Chrome extension (content script, background relay, popup) + Python stdlib server with
14 tools, the `@@BRIDGE` text protocol, auto/manual modes with approval cards, sandbox, blocked
commands, token auth, loop limit. `.gitignore` hardened for the `CREDENTIALS/` folder (`0a9fbe6`).
**Why it matters.** The core loop - read reply → run → paste results → continue - working with no
dependencies to install.

---

### Template for new entries

```markdown
## X.Y.Z - Short title (`<commit>`)
**Problem.** What hurt, or what was missing.
**Change.** What was built (files / functions).
**Why it's better.** The measurable or visible improvement; any lesson learned.
```
