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

## Setup (5 minutes)

1. **Start the server** – double-click `start_server.bat` (needs Python 3.9+, no pip packages).
   The first run creates `server/config.json` and prints a **token**.
2. **Load the extension** – open `chrome://extensions`, turn on *Developer mode*, click
   *Load unpacked* and pick the `extension` folder.
3. **Connect** – click the extension icon, paste the token, *Save & test* → "Connected ✓".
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
- **Loop limit**: after 30 automatic rounds the panel pauses itself.
- The server only listens on `127.0.0.1` and requires the token.

Panel switches: **Watch** = detect and run new replies automatically (off = use *Run last reply*).
**Auto-send results** = press Send for you (off = results are only typed into the box).

## Tools available to the LLM

`info`, `list_dir`, `read_file`, `search`, `write_file`, `append_file`, `replace_in_file`,
`mkdir`, `delete`, `move`, `copy`, `run` (PowerShell on Windows; pwsh 7 if installed),
`run_python`, `format` (black/ruff for Python, prettier for JS/CSS/HTML/MD, JSON built in,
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
| `port` | `8765` | change it in the extension popup too |

Restart the server after editing the file (the panel's Mode/Sandbox switches apply instantly).

## Adding a new website or fixing a broken one

Chat sites change their HTML. All site-specific selectors live at the top of
`extension/content.js` in `ADAPTERS` (assistant message element, "is generating" check,
input box, send button). Add the site's URL to `content_scripts.matches` in `manifest.json`,
then click the reload icon on `chrome://extensions` and refresh the chat tab.

## Adding a new tool

Write a function `def t_mytool(a, body): ... return "text result"` in `bridge_server.py`,
add it to `TOOLS` (and to `READ_TOOLS` if it changes nothing), and describe it in
`server/system_prompt.md` so the LLM knows it exists.

## Troubleshooting

- **Panel says "not reachable"** – the server window isn't running, or the port differs.
- **401 bad token** – paste the token from `server/config.json` into the popup again.
- **Reply not detected** – click *Run last reply*; if that also finds nothing, the site's
  selectors need updating (see above).
- **Results typed but not sent** – the site's send button changed; turn off *Auto-send* and press Send yourself, or update `sendButton` in the adapter.
- **LLM writes blocks outside a code block** – remind it: "always wrap @@BRIDGE blocks in a ~~~text fence".

> Note: automating a chat website's UI may go against that site's terms of use. Keep the
> pace human-like and use it on your own account at your own risk.
