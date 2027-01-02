# Design: VS Code extension (Option B)

Status: approved 2027-01-02. Built step by step, see "Build order".

## Goal
Your own coding agent in VS Code, in place of Claude Code or Copilot's agent: type a task in a side panel, watch the
steps, review the changes as diffs. The model is a normal web chat (ChatGPT, DeepSeek, Gemini), so no API key is needed.

**It works when** a task can be done from start to finish without looking at the browser: send it, approve a change
after seeing its diff, read the answer, undo it. The chat tab may be hidden behind VS Code all the time.

**Not in the first version:** suggestions while typing (a web chat is too slow), several agents in one window, a
Marketplace release, other engines than the web chat, the OpenAI-compatible endpoint (Option C).

## Approaches considered
| | Trade-off |
|---|---|
| **Own panel, web chat as the engine (chosen)** | No API key, reuses server, sandbox, undo and handover. A chat tab must be open, and replies are as slow as the site |
| Option C plus an existing extension (Cline, Continue) | Ready-made interface, but fragile (the history of the two sides drifts apart) and not our own agent |
| Own panel with an API or a local model | Fastest and most stable, but costs money or a strong PC. Possible later, see "Engines" |

## How it fits together
```text
VS Code panel  --task, approve, stop-->  bridge server  <--asks for work--  chat tab (Chrome extension)
               <--events, diffs--------                 --task text------>  types it into the chat
```
The server stays in the middle and VS Code never talks to Chrome. Jobs, approvals, sandbox and undo stay as they are.

### One task, step by step
1. VS Code sends the task with its context. The server queues it for the project of the open folder.
2. The chat tab linked to that project takes it and sends it. In an empty chat the setup prompt goes along in the same
   message, as the handover does today.
3. Replies run as today. The tab also reports the text of each reply, so that VS Code can show it.
4. VS Code shows each event: sent, reply text, step started or finished, approval needed, paused, chat full, done.
5. A message typed while the model is working waits until it is finished.

## Parts
**Server**
- `POST /task` (text, context), `GET /work` (the tab asks for work), `POST /chat-event` (the tab reports),
  `GET /events?since=N` (VS Code listens), `POST /stop`, `GET /diff?job=&step=`.
- `/work` and `/events` wait up to 25 s for news, so nothing has to ask every second.
- Events are numbered per project and the last ones are kept on disk, so reloading VS Code or the server loses nothing.
- New code goes into its own module next to `bridge_server.py`, which already has 1,865 lines. The self-restart must then
  watch both files.

**Chrome extension**
- A tab links itself to VS Code when its project is the open folder and the user has chosen *Use for VS Code* in the
  panel. One tab per project, never a tab picked by guessing. Moving to a new chat keeps the link.
- Needs one manual reload, because `background.js` changes.

**VS Code extension (`vscode-extension/`)**
- Plain JavaScript without a build step, like the Chrome extension.
- Side panel: conversation, live steps, task box, the attached context, Mode, *New chat*, *Stop*, *Undo*.
- Shows clearly when the server is off or no chat tab is linked, with a button that helps.

## Context sent with a task
- The name of the open file, the selected text, and the errors VS Code shows for that file. The model reads the rest itself.
- Each item is shown above the task box and can be removed: it is sent to the chat site.
- Secret files (`.env`, keys, `config.json` of the bridge) are never attached.
- Files with unsaved changes: VS Code asks to save first, because the tools work on the files on disk.

## Diffs, approvals and undo
- **Before approval (manual mode):** the server works out the new content without writing it, and VS Code shows its
  normal diff view with Approve and Reject. Commands show their full text.
- **After a step (automatic mode):** *View diff* compares with the copy that undo keeps.
- Approving in VS Code or in Chrome is equal; the first answer counts.
- *Undo* is the existing one, including its rule to never overwrite your own later edits.
- *Stop* ends the running command, skips the remaining steps, tells the chat to stop writing and sends nothing more.

## Connection and safety
- VS Code reads the token from the bridge's own folder, which you choose once, and keeps it in VS Code's secret storage.
  A program that can read that file can already use the bridge, so this adds no new access.
- The open folder is added as a project after one confirmation. `validate_workspace()` still refuses the bridge's own code.
- Two folders with the same name currently replace each other in the project list. This has to be fixed first.
- Text from the model is shown as text, never run as HTML in the panel.

## Engines
VS Code only knows tasks and events, not chat sites. Another engine, such as a local model, could later take
tasks from the same queue without a change in the panel.

## Biggest risk: hidden tabs
Chrome slows timers in hidden tabs, after some minutes to once a minute. Today's panel checks for replies with a timer, so
a hidden tab could react very late. This is tested **before** anything else is built, on the live site. Ideas in order:
react to page changes instead of a timer, let the waiting `/work` request wake the tab, and as a last resort keep the chat
in a small visible window. If none is reliable, we talk again before going on.

**Result (0.12.2):** confirmed, the slow-down starts after one minute. Messages from `background.js` are not delayed and now
keep the time. Works on the mock page; still to be confirmed on live ChatGPT.

## Build order
Each step is its own commit with tests, on a branch in a separate copy of the repo, so the live bridge is not touched.
1. Test hidden tabs and fix reply detection there. Useful for today's bridge too.
2. Unique project names.
3. Server: tasks, events, stop.
4. Chrome extension: take tasks, report events.
5. VS Code panel: send a task, follow it, approve, undo. **First version you can use.**
6. Context: open file, selection, errors.
7. Diffs before approval and after a step.

## Testing
- Server: `unittest`, as today.
- Chrome: the mock chat pages, plus a client that plays VS Code.
- VS Code: its own test runner with a real server and a scripted chat.
- A small project in a new folder under the test folder, then one real task on live ChatGPT, after asking.
