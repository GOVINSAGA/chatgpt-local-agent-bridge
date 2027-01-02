#!/usr/bin/env python3
"""
LLM Web Bridge - local executor server.

The browser extension sends the LLM's reply text here. The server parses
@@BRIDGE ... @@END action blocks, runs them (after approval when in manual
mode) and returns a plain-text report that the extension pastes back into
the chat.

Standard library only - no pip install needed.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import uuid
import platform
import fnmatch
import hashlib
import stat
import textwrap
import tempfile
import signal
from contextlib import contextmanager
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs

VERSION = "0.12.2"
BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
PROMPT_PATH = BASE_DIR / "system_prompt.md"
EXT_DIR = BASE_DIR.parent / "extension"
RESTART_EXIT_CODE = 3  # start_server.bat starts the server again when it exits with this code
PROJECT_DIR = BASE_DIR.parent           # the real project (outside the LLM's reach)
BACKUP_DIRNAME = "claude-llm-bridge"    # read-only mirror of PROJECT_DIR inside the workspace
LLM_DIRNAME = "llm-versions"            # where the LLM builds its own versions
GUIDE_NAME = "WORKSPACE_GUIDE.txt"
BRIDGE_WORKSPACE = PROJECT_DIR / "workspace"  # the bridge's own workspace: backup + guide live here
# never copied into the backup
# "push mailbox": a request file dropped here makes the server commit + push the project
PUSH_DIR = PROJECT_DIR / ".bridge"
PUSH_REQUEST = PUSH_DIR / "push_request.json"
PUSH_RESULT = PUSH_DIR / "push_result.json"
SENSITIVE_RE = re.compile(r"(^|/)credentials/|(^|/)config\.json$|(^|/)\.env$|\.token$|^workspace/|^\.bridge/", re.I)
SYNC_SKIP_DIRS = {"workspace", "CREDENTIALS", "credentials", ".git", ".bridge", "__pycache__", ".ruff_cache",
                  "node_modules", ".venv", "venv", ".idea", ".vscode"}
SYNC_SKIP_FILES = {"config.json", ".env"}
SYNC_SKIP_SUFFIXES = (".token", ".pyc", ".log")

DEFAULT_CONFIG = {
    "host": "127.0.0.1",
    "port": 8765,
    "token": "",
    # current workspace folder (one of "workspaces" or any allowed folder)
    "workspace": str(BASE_DIR.parent / "workspace"),
    # named workspaces you can switch between from the panel, e.g. your VS Code projects
    "workspaces": {"bridge": str(BASE_DIR.parent / "workspace")},
    # "auto"   -> every action runs immediately
    # "manual" -> actions that change things or run code wait for approval
    "mode": "manual",
    # True -> file tools may only touch paths inside the workspace
    "sandbox": True,
    # in manual mode, let read-only tools (read_file, list_dir, search, info) run without asking
    "auto_approve_reads": True,
    "command_timeout": 120,
    "max_output_chars": 6000,
    # auto | powershell | pwsh | cmd | bash | sh
    "shell": "auto",
    # restart the server by itself when bridge_server.py changes (needs start_server.bat)
    "auto_restart": True,
    # keep workspace/claude-llm-bridge an up-to-date mirror of the real project
    "backup_sync": True,
    # the LLM may read the backup (and the guide) but never change it
    "backup_readonly": True,
    # commit + push the project when .bridge/push_request.json appears (uses your own git login)
    "push_requests": True,
    # undo: how many jobs to keep backups for (0 = off), and the largest action to back up
    "undo_keep": 50,
    "undo_max_mb": 200,
    # commands matching any of these regexes are always refused, in every mode
    "blocked_patterns": [
        r"\bformat(\.com)?\s+[a-z]:",
        r"\brm\s+-[a-z]*r[a-z]*f?\s+/(\s|$|\*)",
        r"\brm\s+-[a-z]*f[a-z]*r\s+/(\s|$|\*)",
        r"Remove-Item\s+['\"]?[a-z]:\\?['\"]?\s",
        r"\brd\s+/s\s+/q\s+[a-z]:\\?\s*$",
        r"\bdiskpart\b",
        r"\bmkfs(\.\w+)?\b",
        r"\bshutdown\b",
        r"\bbcdedit\b",
        r"\breg\s+delete\s+HKLM",
        r":\(\)\s*\{\s*:\|:&\s*\};:",
    ],
}

READ_TOOLS = {"read_file", "list_dir", "search", "info", "ps", "logs"}

CFG_LOCK = threading.RLock()
CFG: dict = {}


# --------------------------------------------------------------------------- config

def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except Exception as e:  # noqa: BLE001
            print(f"[bridge] could not read config.json ({e}); using defaults")
    if not cfg.get("token"):
        cfg["token"] = secrets.token_urlsafe(24)
    save_config(cfg)
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


# The project of the current thread. Every chat has its own project: the extension names it in each
# request, and a job keeps the one it was started with. Without a name, CFG["workspace"] is used.
ACTIVE = threading.local()


@contextmanager
def use_project(path: Path | None, name: str = ""):
    old = getattr(ACTIVE, "project", None)
    ACTIVE.project = (path, name) if path else None
    try:
        yield
    finally:
        ACTIVE.project = old


def workspace() -> Path:
    active = getattr(ACTIVE, "project", None)
    if active:
        return active[0]
    ws = Path(os.path.expanduser(CFG["workspace"])).resolve()
    ws.mkdir(parents=True, exist_ok=True)
    return ws


# --------------------------------------------------------------------------- parsing

BLOCK_RE = re.compile(r"@@BRIDGE[^\n]*\n(.*?)\n?[ \t]*@@END", re.S)
HEADER_RE = re.compile(r"^\s*([A-Za-z_][\w-]*)\s*:\s?(.*)$")   # key: value
BODY_KEYS = {"content", "code", "command", "body", "text", "script"}  # header keys that mean "body"


def parse_blocks(text: str) -> list[dict]:
    """Parse every @@BRIDGE ... @@END block.

    Block format:
        @@BRIDGE
        tool: write_file
        path: src/app.py
        ---
        <raw body: file content / command / code>
        @@END
    """
    text = text.replace("\r\n", "\n")
    actions = []
    for m in BLOCK_RE.finditer(text):
        lines = m.group(1).split("\n")
        header: dict[str, str] = {}
        body_lines: list[str] | None = None
        for i, line in enumerate(lines):
            if line.strip() == "---":
                body_lines = lines[i + 1:]
                break
            if not line.strip():
                continue
            hm = HEADER_RE.match(line)
            if not hm:
                # Not a "key: value" line and no --- yet: the LLM forgot the separator.
                # Treat this line and everything after it as the body.
                body_lines = lines[i:]
                break
            k, v = hm.group(1).lower(), hm.group(2).strip()
            if k in BODY_KEYS:
                # LLMs often write YAML style:  content: |   followed by indented lines,
                # or  command: dir  on one line. Both mean "this is the body".
                rest = lines[i + 1:]
                if v in ("|", "|-", "|+", ">", ">-", ""):
                    body_lines = textwrap.dedent("\n".join(rest)).split("\n")
                else:
                    body_lines = [v] + rest
                break
            header[k] = v
        body = "\n".join(body_lines) if body_lines is not None else ""
        tool = header.pop("tool", "").strip().lower()
        actions.append({"tool": tool, "args": header, "body": body})
    return actions


# --------------------------------------------------------------------------- helpers

class ToolError(Exception):
    pass


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def protected_paths() -> list[Path]:
    """Read-only for the LLM: the backup copy of this project and the workspace guide.
    They always live in the bridge's own workspace, whichever workspace is active."""
    ws = BRIDGE_WORKSPACE.resolve()
    return [ws / BACKUP_DIRNAME, ws / GUIDE_NAME]


def resolve_path(p: str | None, must_exist: bool = False, write: bool = False) -> Path:
    if not p:
        raise ToolError("missing 'path'")
    p = p.strip().strip('"').strip("'")
    ws = workspace()
    pp = Path(os.path.expanduser(p))
    full = (pp if pp.is_absolute() else ws / pp).resolve()
    if CFG["sandbox"]:
        try:
            full.relative_to(ws)
        except ValueError:
            raise ToolError(f"path is outside the workspace and sandbox is on: {p}")
    if write and CFG.get("backup_readonly", True):
        for prot in protected_paths():
            if _inside(full, prot) or (full == ws and prot.exists()):
                raise ToolError(
                    f"'{p}' is READ-ONLY (it is the backup of the real project / the guide). "
                    f"Make your own version instead: copy from: {BACKUP_DIRNAME} to: {LLM_DIRNAME}/<name>, "
                    f"then edit the files there. See {GUIDE_NAME}.")
    if must_exist and not full.exists():
        raise ToolError(f"not found: {p}")
    return full


def make_writable(path: Path) -> None:
    """Clear the read-only flag (copies of the backup would inherit it)."""
    items = [path] + (list(path.rglob("*")) if path.is_dir() else [])
    for f in items:
        try:
            os.chmod(f, os.stat(f).st_mode | stat.S_IWRITE)
        except OSError:
            pass


def rel(p: Path) -> str:
    try:
        return str(p.relative_to(workspace())) or "."
    except ValueError:
        return str(p)


def truncate(s: str, limit: int | None = None) -> str:
    limit = limit or int(CFG["max_output_chars"])
    if len(s) <= limit:
        return s
    head = s[: limit * 2 // 3]
    tail = s[-limit // 3:]
    return f"{head}\n... [truncated {len(s) - len(head) - len(tail)} chars] ...\n{tail}"


def as_bool(v, default=False) -> bool:
    if v is None or v == "":
        return default
    return str(v).strip().lower() in ("1", "true", "yes", "y", "on")


def pick_shell(name: str | None = None) -> str:
    name = (name or CFG.get("shell") or "auto").lower()
    if name != "auto":
        return name
    if os.name == "nt":
        return "pwsh" if shutil.which("pwsh") else "powershell"
    return "bash" if shutil.which("bash") else "sh"


def shell_argv(cmd: str, shell: str) -> list[str]:
    if shell in ("powershell", "pwsh"):
        prefix = "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; $ProgressPreference='SilentlyContinue'; "
        return [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", prefix + cmd]
    if shell == "cmd":
        return ["cmd", "/d", "/s", "/c", cmd]
    return [shell, "-c", cmd]


def kill_tree(proc: subprocess.Popen) -> None:
    """Stop a process AND everything it started (otherwise children keep running)."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, timeout=15)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except Exception:  # noqa: BLE001
        pass
    try:
        proc.kill()
    except Exception:  # noqa: BLE001
        pass


def _spawn_kwargs() -> dict:
    # own process group, so the whole tree can be stopped on timeout
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def run_process(argv: list[str], cwd: Path, timeout: int) -> str:
    """Run a command and return its output.

    Output goes to temporary FILES, not pipes: a program started in the background by the
    command (e.g. a dev server via Start-Process or `&`) inherits the output handles and would
    keep pipes open forever, so the bridge would wait forever. With files we only wait for the
    command itself, and on timeout we stop the whole process tree.
    """
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    with tempfile.TemporaryFile() as fo, tempfile.TemporaryFile() as fe:
        try:
            proc = subprocess.Popen(argv, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=fo, stderr=fe,
                                    env=env, **_spawn_kwargs())
        except FileNotFoundError:
            raise ToolError(f"program not found: {argv[0]}")
        try:
            rc = proc.wait(timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            rc, timed_out = None, True
        fo.seek(0)
        fe.seek(0)
        out = fo.read().decode("utf-8", "replace")
        err = fe.read().decode("utf-8", "replace")
    if timed_out:
        raise ToolError(f"timed out after {timeout}s - the command and everything it started were stopped.\n"
                        "To start something that keeps running (a dev server, a watcher), use the `start` tool.\n"
                        f"stdout:\n{truncate(out)}\nstderr:\n{truncate(err)}")
    parts = [f"exit code: {rc}"]
    if out.strip():
        parts.append("stdout:\n" + truncate(out.rstrip()))
    if err.strip():
        parts.append("stderr:\n" + truncate(err.rstrip()))
    if rc != 0:
        raise ToolError("\n".join(parts))
    return "\n".join(parts)


# --------------------------------------------------------------------------- background processes

BACKGROUND: dict[str, dict] = {}  # workspace -> name -> {"proc", "cmd", "cwd", "log", "started"}


def programs() -> dict[str, dict]:
    """Background programs of the current project, so two chats can both have a "web"."""
    return BACKGROUND.setdefault(str(workspace()), {})


def _log_dir() -> Path:
    d = workspace() / ".bridge_logs"
    d.mkdir(exist_ok=True)
    return d


def t_start(a, body):
    """Start a long-running command (dev server, watcher) in the background and return at once."""
    cmd = body.strip() or a.get("command", "")
    if not cmd:
        raise ToolError("no command given (put it after the --- line)")
    check_blocked(cmd)
    name = re.sub(r"[^\w.-]+", "-", a.get("name") or cmd.split()[0]).strip("-")[:40] or "proc"
    old = programs().get(name)
    if old and old["proc"].poll() is None:
        raise ToolError(f"'{name}' is already running (pid {old['proc'].pid}). Use stop first, or another name.")
    cwd = resolve_path(a.get("cwd") or ".", must_exist=True)
    shell = pick_shell(a.get("shell"))
    log = _log_dir() / f"{name}.log"
    lf = open(log, "wb")
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    proc = subprocess.Popen(shell_argv(cmd, shell), cwd=str(cwd), stdin=subprocess.DEVNULL,
                            stdout=lf, stderr=subprocess.STDOUT, env=env, **_spawn_kwargs())
    lf.close()
    programs()[name] = {"proc": proc, "cmd": cmd, "cwd": str(cwd), "log": log, "started": time.time()}
    wait = min(float(a.get("wait", 3) or 3), 20)
    time.sleep(wait)  # let it start, so early errors show up now
    state = "running" if proc.poll() is None else f"EXITED with code {proc.returncode}"
    return (f"started '{name}' (pid {proc.pid}) - {state} after {wait:g}s\n"
            f"log: {rel(log)}\n--- first output ---\n{_tail(log, 40) or '(no output yet)'}")


def _tail(path: Path, lines: int = 60) -> str:
    try:
        txt = path.read_bytes().decode("utf-8", "replace")
    except OSError:
        return ""
    return truncate("\n".join(txt.rstrip().split("\n")[-lines:]))


def t_stop(a, body):
    name = (a.get("name") or body.strip())
    if not name:
        raise ToolError("missing 'name' (see the ps tool)")
    bp = programs().get(name)
    if not bp:
        raise ToolError(f"no background process named '{name}'")
    if bp["proc"].poll() is None:
        kill_tree(bp["proc"])
        try:
            bp["proc"].wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
    return f"stopped '{name}'\n--- last output ---\n{_tail(bp['log'], 20)}"


def t_ps(a, body):
    if not programs():
        return "no background processes (start one with the start tool)"
    rows = []
    for name, bp in programs().items():
        rc = bp["proc"].poll()
        state = "running" if rc is None else f"exited ({rc})"
        rows.append(f"{name}: pid {bp['proc'].pid}, {state}, {int(time.time() - bp['started'])}s, cmd: {bp['cmd'][:80]}")
    return "\n".join(rows)


def t_logs(a, body):
    name = (a.get("name") or body.strip())
    bp = programs().get(name)
    if not bp:
        raise ToolError(f"no background process named '{name}'")
    lines = int(a.get("lines", 60) or 60)
    state = "running" if bp["proc"].poll() is None else f"exited ({bp['proc'].returncode})"
    return f"{name} ({state}) - last {lines} lines of {rel(bp['log'])}:\n{_tail(bp['log'], lines)}"


def check_blocked(cmd: str) -> None:
    for pat in CFG.get("blocked_patterns", []):
        if re.search(pat, cmd, re.I | re.M):
            raise ToolError(f"command refused by blocked pattern: {pat}")


# --------------------------------------------------------------------------- tools

def t_info(a, body):
    return "\n".join([
        f"os: {platform.system()} {platform.release()}",
        f"python: {sys.version.split()[0]} ({sys.executable})",
        f"shell: {pick_shell()}",
        f"workspace: {workspace()}",
        f"sandbox: {CFG['sandbox']}",
        f"mode: {CFG['mode']}",
    ])


def t_read_file(a, body):
    p = resolve_path(a.get("path"), must_exist=True)
    if p.is_dir():
        raise ToolError("path is a directory; use list_dir")
    data = p.read_bytes()
    if b"\x00" in data[:4096]:
        return f"{rel(p)} is a binary file ({len(data)} bytes); not shown"
    text = data.decode("utf-8", "replace")
    lines = text.split("\n")
    start = int(a.get("start", 1) or 1)
    end = int(a.get("end", len(lines)) or len(lines))
    chunk = lines[start - 1:end]
    numbered = "\n".join(f"{i:>5}| {line}" for i, line in enumerate(chunk, start))
    return f"{rel(p)} (lines {start}-{min(end, len(lines))} of {len(lines)})\n" + truncate(numbered)


def t_write_file(a, body, append=False):
    p = resolve_path(a.get("path"), write=True)
    if not body.strip() and not as_bool(a.get("allow_empty")):
        raise ToolError("no file content received - nothing was written. Put the COMPLETE file content "
                        "after a line containing only --- (do not use a 'content:' header). "
                        "To really create an empty file add 'allow_empty: true'.")
    if p.is_dir():
        raise ToolError("path is a directory")
    p.parent.mkdir(parents=True, exist_ok=True)
    content = body if body.endswith("\n") or body == "" else body + "\n"
    existed = p.exists()
    with open(p, "a" if append else "w", encoding="utf-8", newline="") as f:
        f.write(content)
    verb = "appended" if append else ("overwrote" if existed else "created")
    return f"{verb} {rel(p)} ({len(content.encode('utf-8'))} bytes)"


def t_append_file(a, body):
    return t_write_file(a, body, append=True)


def read_exact(p: Path) -> str:
    """Text of a file with its line endings untouched (Path.read_text turns \\r\\n into \\n)."""
    return p.read_bytes().decode("utf-8")


def t_replace_in_file(a, body):
    """Body format:  <<<<<<< FIND\\nold\\n=======\\nnew\\n>>>>>>> REPLACE"""
    p = resolve_path(a.get("path"), must_exist=True, write=True)
    m = re.search(r"<<<<<<<[^\n]*\n(.*?)\n=======\n(.*?)\n?>>>>>>>", body, re.S)
    if not m:
        raise ToolError("body must be: <<<<<<< FIND / old text / ======= / new text / >>>>>>> REPLACE")
    old, new = m.group(1), m.group(2)
    text = read_exact(p)
    # the LLM always sends \n; match either line ending and write back the one the file uses
    find = re.compile(r"\r?\n".join(re.escape(line) for line in old.split("\n")))
    count = len(find.findall(text))
    if count == 0:
        raise ToolError("FIND text not found in file (it must match exactly, including indentation)")
    if count > 1 and not as_bool(a.get("all")):
        raise ToolError(f"FIND text appears {count} times; make it unique or add 'all: true'")
    if "\r\n" in text:
        new = new.replace("\n", "\r\n")
    text = find.sub(lambda _: new, text, count=0 if as_bool(a.get("all")) else 1)
    p.write_bytes(text.encode("utf-8"))
    return f"replaced {count if as_bool(a.get('all')) else 1} occurrence(s) in {rel(p)}"


def t_mkdir(a, body):
    p = resolve_path(a.get("path"), write=True)
    p.mkdir(parents=True, exist_ok=True)
    return f"directory ready: {rel(p)}"


def t_delete(a, body):
    p = resolve_path(a.get("path"), must_exist=True, write=True)
    if p == workspace():
        raise ToolError("refusing to delete the workspace root")
    if p.is_dir():
        if any(p.iterdir()) and not as_bool(a.get("recursive")):
            raise ToolError("directory is not empty; add 'recursive: true' to delete it")
        shutil.rmtree(p)
        return f"deleted directory {rel(p)}"
    p.unlink()
    return f"deleted file {rel(p)}"


def t_move(a, body):
    src = resolve_path(a.get("from") or a.get("src"), must_exist=True, write=True)
    dst = resolve_path(a.get("to") or a.get("dst"), write=True)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    return f"moved {rel(src)} -> {rel(dst)}"


def t_copy(a, body):
    src = resolve_path(a.get("from") or a.get("src"), must_exist=True)  # reading the backup is fine
    dst = resolve_path(a.get("to") or a.get("dst"), write=True)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "config.json"))
    else:
        shutil.copy2(src, dst)
    make_writable(dst)  # copies of the read-only backup must be editable
    return f"copied {rel(src)} -> {rel(dst)}"


SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".bridge_tmp", ".bridge_logs", ".idea", ".vscode"}


def t_list_dir(a, body):
    p = resolve_path(a.get("path") or ".", must_exist=True)
    depth = max(1, min(int(a.get("depth", 2) or 2), 6))
    out, count = [], 0

    def walk(d: Path, level: int):
        nonlocal count
        try:
            entries = sorted(d.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
        except PermissionError:
            out.append("  " * level + "[permission denied]")
            return
        for e in entries:
            if count >= 500:
                return
            count += 1
            if e.is_dir():
                out.append("  " * level + e.name + "/")
                if e.name not in SKIP_DIRS and level + 1 < depth:
                    walk(e, level + 1)
            else:
                out.append("  " * level + f"{e.name}  ({e.stat().st_size} B)")

    walk(p, 0)
    if count >= 500:
        out.append("... (stopped at 500 entries)")
    return f"{rel(p)}/\n" + ("\n".join(out) if out else "(empty)")


def t_search(a, body):
    pattern = a.get("pattern") or body.strip()
    if not pattern:
        raise ToolError("missing 'pattern'")
    root = resolve_path(a.get("path") or ".", must_exist=True)
    glob = a.get("glob", "*")
    try:
        rx = re.compile(pattern, 0 if as_bool(a.get("case_sensitive")) else re.I)
    except re.error as e:
        raise ToolError(f"bad regex: {e}")
    hits = []
    files = [root] if root.is_file() else root.rglob("*")
    for f in files:
        if len(hits) >= 200:
            break
        if not f.is_file() or any(part in SKIP_DIRS for part in f.parts):
            continue
        if not fnmatch.fnmatch(f.name, glob):
            continue
        try:
            if f.stat().st_size > 2_000_000:
                continue
            for n, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").split("\n"), 1):
                if rx.search(line):
                    hits.append(f"{rel(f)}:{n}: {line.strip()[:200]}")
                    if len(hits) >= 200:
                        break
        except OSError:
            continue
    return (f"{len(hits)} match(es)\n" + "\n".join(hits)) if hits else "no matches"


def t_run(a, body):
    cmd = body.strip() or a.get("command", "")
    if not cmd:
        raise ToolError("no command given (put it after the --- line)")
    check_blocked(cmd)
    cwd = resolve_path(a.get("cwd") or ".", must_exist=True)
    timeout = int(a.get("timeout") or CFG["command_timeout"])
    shell = pick_shell(a.get("shell"))
    return f"[{shell} in {rel(cwd)}]\n" + run_process(shell_argv(cmd, shell), cwd, timeout)


def t_run_python(a, body):
    if not body.strip():
        raise ToolError("no code given (put it after the --- line)")
    cwd = resolve_path(a.get("cwd") or ".", must_exist=True)
    tmp = workspace() / ".bridge_tmp"
    tmp.mkdir(exist_ok=True)
    script = tmp / f"snippet_{uuid.uuid4().hex[:8]}.py"
    script.write_text(body, encoding="utf-8")
    timeout = int(a.get("timeout") or CFG["command_timeout"])
    try:
        return run_process([sys.executable, str(script)], cwd, timeout)
    finally:
        try:
            script.unlink()
        except OSError:
            pass


def _try_formatters(p: Path, candidates: list[list[str]]) -> str | None:
    for argv in candidates:
        if shutil.which(argv[0]) is None:
            continue
        try:
            run_process(argv + [str(p)], p.parent, 60)
            return " ".join(argv)
        except ToolError:
            continue
    return None


def _format_files(p: Path) -> list[Path]:
    if p.is_file():
        return [p]
    return [f for f in p.rglob("*") if f.is_file() and not any(x in SKIP_DIRS for x in f.parts)]


def t_format(a, body):
    p = resolve_path(a.get("path"), must_exist=True, write=True)
    files = _format_files(p)
    report = []
    py = sys.executable
    for f in files:
        ext = f.suffix.lower()
        used = None
        if ext == ".py":
            used = _try_formatters(f, [[py, "-m", "black", "-q"], ["ruff", "format"], [py, "-m", "autopep8", "-i"]])
        elif ext == ".json":
            try:
                text = read_exact(f)
                pretty = json.dumps(json.loads(text), indent=2, ensure_ascii=False) + "\n"
                f.write_bytes((pretty.replace("\n", "\r\n") if "\r\n" in text else pretty).encode("utf-8"))
                used = "python json"
            except ValueError as e:
                report.append(f"{rel(f)}: invalid JSON ({e})")
                continue
        elif ext in (".js", ".jsx", ".ts", ".tsx", ".css", ".scss", ".html", ".md", ".yaml", ".yml", ".vue"):
            used = _try_formatters(f, [["prettier", "--write", "--log-level", "warn"], ["npx", "--yes", "prettier", "--write", "--log-level", "warn"]])
        elif ext in (".c", ".cpp", ".h", ".hpp", ".java", ".cs"):
            used = _try_formatters(f, [["clang-format", "-i"]])
        elif ext == ".go":
            used = _try_formatters(f, [["gofmt", "-w"]])
        elif ext == ".rs":
            used = _try_formatters(f, [["rustfmt"]])
        else:
            if p.is_file():
                report.append(f"{rel(f)}: no formatter for '{ext}'")
            continue
        report.append(f"{rel(f)}: formatted with {used}" if used else
                      f"{rel(f)}: no formatter installed (python: pip install black; web: npm i -g prettier)")
    return "\n".join(report) or "nothing to format"


TOOLS = {
    "info": t_info,
    "read_file": t_read_file,
    "write_file": t_write_file,
    "append_file": t_append_file,
    "replace_in_file": t_replace_in_file,
    "mkdir": t_mkdir,
    "delete": t_delete,
    "move": t_move,
    "copy": t_copy,
    "list_dir": t_list_dir,
    "search": t_search,
    "run": t_run,
    "run_python": t_run_python,
    "format": t_format,
    "start": t_start,
    "stop": t_stop,
    "ps": t_ps,
    "logs": t_logs,
}


# --------------------------------------------------------------------------- undo
#
# Before a file tool runs, the current state of every path it may touch is saved in
# .bridge/undo/<job>/ (outside the sandbox, git-ignored). Afterwards only the paths that really
# changed are kept, together with a fingerprint of their new state. Undo walks a job backwards
# and restores a path only if it still has that fingerprint, so the user's own edits are safe.
# Changes made by commands (run, run_python, start) are unknown to the bridge and not covered.

FILE_TOOLS = {"write_file", "append_file", "replace_in_file", "mkdir", "delete", "move", "copy", "format"}
COMMAND_TOOLS = {"run", "run_python", "start"}
UNDO_MAX_FILES = 20_000
FILE_LOCK = threading.RLock()            # held while a file tool or an undo changes files
UNDO_NOTICES: dict[str, list[str]] = {}  # workspace -> restored paths the LLM has not been told about


class NotUndoable(Exception):
    pass


def undo_root() -> Path:
    return PUSH_DIR / "undo"


def undo_limit() -> int:
    return int(float(CFG.get("undo_max_mb", 200)) * 1_000_000)


def too_large() -> NotUndoable:
    return NotUndoable(f"larger than {CFG.get('undo_max_mb', 200)} MB or {UNDO_MAX_FILES} files")


def _is_link(p: Path) -> bool:
    st = os.lstat(p)
    junction = 0xA0000003  # IO_REPARSE_TAG_MOUNT_POINT: a Windows folder link
    return stat.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) == junction


def _tree(root: Path) -> list[Path]:
    """root and everything below it, parents first."""
    out, size = [root], root.stat().st_size if root.is_file() else 0
    for folder, dirs, files in os.walk(root):
        for name in dirs + files:
            p = Path(folder) / name
            if _is_link(p):
                raise NotUndoable(f"contains a link ({p.name})")
            out.append(p)
            size += p.stat().st_size
        if len(out) > UNDO_MAX_FILES:
            break
    if len(out) > UNDO_MAX_FILES or size > undo_limit():
        raise too_large()
    return out


def touched_paths(tool: str, a: dict) -> list[Path]:
    """Every path a file tool may create, change or remove, parents first."""
    if tool in ("move", "copy"):
        src = resolve_path(a.get("from") or a.get("src"), must_exist=True)
        dst = resolve_path(a.get("to") or a.get("dst"), write=True)
        if dst.is_dir() and (tool == "move" or src.is_file()):
            dst = dst / src.name  # goes INTO an existing folder (copying a folder merges instead)
        items = _tree(src)
        paths = [dst / p.relative_to(src) for p in items] + (items if tool == "move" else [])
    else:
        p = resolve_path(a.get("path"), write=True)
        paths = [p]
        if tool == "format":
            paths = _format_files(p)
        elif tool == "delete" and p.is_dir():
            if p == workspace() or (any(p.iterdir()) and not as_bool(a.get("recursive"))):
                return []  # t_delete refuses this
            paths = _tree(p)
    new_parents = set()
    for p in paths:
        for parent in p.parents:
            if parent in new_parents or parent.exists():
                break
            new_parents.add(parent)
    return sorted(new_parents.union(paths), key=lambda p: len(p.parts))


def path_state(p: Path) -> str | None:
    """None (does not exist), "dir", or the hash of a file's content."""
    if p.is_dir():
        return "dir"
    if not p.exists():
        return None
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class UndoLog:
    """The saved "before" states of one job. The folder is created on the first change."""

    def __init__(self, job_id: str):
        self.dir = undo_root() / f"{time.time_ns()}-{job_id}"
        self.data = {"workspace": str(workspace()), "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                     "commands": False, "notes": [], "steps": []}
        self.enabled = int(CFG.get("undo_keep", 50)) > 0
        self.blobs = 0

    def run(self, action: dict, fn) -> str:
        """Run a tool and record how to undo it. A backup problem never blocks the action."""
        tool, args = action["tool"], action["args"]
        if self.enabled and tool in COMMAND_TOOLS and not self.data["commands"]:
            self.data["commands"] = True
            self._save()
        if not self.enabled or tool not in FILE_TOOLS:
            return fn(args, action["body"])
        with FILE_LOCK:
            entries, problem, notes = [], "", len(self.data["notes"])
            try:
                self._before(tool, args, entries)
            except ToolError:
                pass  # bad path or arguments: the tool reports it
            except (NotUndoable, OSError) as e:
                problem = str(e)
            try:
                result = fn(args, action["body"])
                if problem:
                    self.data["notes"].append(f"{describe(action)}: {problem}")
                return result
            finally:
                if problem:
                    for e in entries:
                        (self.dir / e.get("blob", "-")).unlink(missing_ok=True)
                self._after([] if problem else entries, len(self.data["notes"]) > notes)

    def _before(self, tool: str, args: dict, entries: list[dict]) -> None:
        size = 0
        for p in touched_paths(tool, args):
            e = {"path": str(p), "before": path_state(p)}
            if e["before"] not in (None, "dir"):
                size += p.stat().st_size
                if size > undo_limit():
                    raise too_large()
                self.dir.mkdir(parents=True, exist_ok=True)
                e["blob"], e["mode"] = str(self.blobs), stat.S_IMODE(p.stat().st_mode)
                self.blobs += 1
                shutil.copyfile(p, self.dir / e["blob"])
            entries.append(e)

    def _after(self, entries: list[dict], noted: bool) -> None:
        step = []
        try:
            for e in entries:
                e["after"] = path_state(Path(e["path"]))
                if e["after"] != e["before"]:
                    step.append(e)
                elif "blob" in e:
                    (self.dir / e["blob"]).unlink()
        except OSError as err:
            self.data["notes"].append(f"could not check {rel(Path(e['path']))}: {err}")
        if step:
            self.data["steps"].append(step)
        if step or noted:
            self._save()
        elif self.dir.exists() and not any(self.dir.iterdir()):
            self.dir.rmdir()

    def _save(self) -> None:
        try:
            save_undo(self.dir, self.data)
        except OSError as e:
            self.data["notes"].append(f"could not save the backup: {e}")


def save_undo(folder: Path, data: dict) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / "manifest.tmp"
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, folder / "manifest.json")
    for old in sorted(undo_root().iterdir(), reverse=True)[int(CFG.get("undo_keep", 50)):]:
        shutil.rmtree(old, ignore_errors=True)


def last_undo() -> tuple[Path, dict] | None:
    """Newest recorded job of the active workspace."""
    if not undo_root().is_dir():
        return None
    for folder in sorted(undo_root().iterdir(), reverse=True):
        try:
            data = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data["workspace"] == str(workspace()):
            return folder, data
    return None


def undo_info() -> dict:
    """What the Undo button would do next."""
    last = last_undo()
    if not last:
        return {"available": False}
    folder, data = last
    paths = list(dict.fromkeys(rel(Path(e["path"])) for step in data["steps"] for e in step))
    return {"available": True, "id": folder.name, "time": data["time"], "files": len(paths), "paths": paths[:20],
            "commands": data["commands"], "notes": data["notes"]}


def undo_job(undo_id: str) -> dict:
    """Undo the newest job. undo_id must be the one undo_info() showed to the user."""
    if any(j.status == "running" and j.workspace == workspace() for j in list(JOBS.values())):
        raise ToolError("a job is still running in this project - wait for it (or reject its actions) before you undo")
    with FILE_LOCK:
        last = last_undo()
        if not last or last[0].name != undo_id:
            raise ToolError("there is a newer job now - click Undo again to see what it would undo")
        folder, data = last
        result = restore(folder, data)
        if data["steps"]:  # some files were locked: keep those, so the user can try again
            save_undo(folder, data)
        else:
            shutil.rmtree(folder, ignore_errors=True)
        if result["restored"]:
            UNDO_NOTICES.setdefault(data["workspace"], []).extend(result["restored"])
    print(f"[bridge] undo: {len(result['restored'])} restored, {len(result['skipped'])} skipped, "
          f"{len(result['failed'])} failed")
    return result


def restore(folder: Path, data: dict) -> dict:
    """Put back every path of a job, last step first. Leaves only failed entries in data["steps"]."""
    status: dict[str, str] = {}  # path -> restored | skipped | failed
    left = []

    def attempt(e: dict, action) -> None:
        try:
            status[e["path"]] = action(Path(e["path"]), e) or status.get(e["path"], "")
        except OSError as err:
            print(f"[bridge] undo: {e['path']}: {err}")
            status[e["path"]] = "failed"

    def check(p: Path, e: dict) -> str:
        now = path_state(p)
        if now == e["before"]:
            return ""
        if now != e["after"]:
            return "skipped"  # changed since the job: the user's version wins
        todo.append(e)
        return ""

    def remove(p: Path, e: dict) -> str:
        if e["after"] != "dir":
            make_writable(p)
            p.unlink()
        elif any(p.iterdir()):
            return "skipped"  # a new folder that now holds other files
        else:
            p.rmdir()
        return "restored"

    def put_back(p: Path, e: dict) -> str:
        if e["before"] == "dir":
            p.mkdir(parents=True, exist_ok=True)
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(f"{p.name}.undo-tmp")  # swap in one step: never a half-written file
            try:
                shutil.copyfile(folder / e["blob"], tmp)
                if p.exists():
                    make_writable(p)
                os.replace(tmp, p)
            finally:
                tmp.unlink(missing_ok=True)
            os.chmod(p, e["mode"])
        return "restored"

    for step in reversed(data["steps"]):
        todo: list[dict] = []

        def open_entries(entries):
            return [e for e in entries if status.get(e["path"]) not in ("skipped", "failed")]

        for e in open_entries(step):
            attempt(e, check)
        for e in reversed(open_entries(todo)):  # children before their folder
            if e["after"] and (not e["before"] or "dir" in (e["before"], e["after"])):
                attempt(e, remove)
        for e in open_entries(todo):            # folders before their children
            if e["before"]:
                attempt(e, put_back)
        left.insert(0, [e for e in step if status.get(e["path"]) == "failed"])
    data["steps"] = [step for step in left if step]
    names = {s: [rel(Path(p)) for p, v in status.items() if v == s] for s in ("restored", "skipped", "failed")}
    return {**names, "commands": data["commands"], "notes": data["notes"]}


# --------------------------------------------------------------------------- jobs

def needs_approval(tool: str) -> bool:
    if CFG["mode"] == "auto":
        return False
    if tool in READ_TOOLS and CFG.get("auto_approve_reads", True):
        return False
    return True


def describe(action: dict) -> str:
    """Short one-line summary of an action for the report and the panel."""
    parts = []
    for k, v in action["args"].items():
        v = str(v)
        parts.append(f"{k}={v[:60] + '...' if len(v) > 60 else v}")
    s = f"{action['tool']} {' '.join(parts)}".strip()
    if action.get("body"):
        s += f" (+{len(action['body'])} chars)"
    return s if len(s) <= 200 else s[:197] + "..."


def outcome(action: dict, result: dict) -> dict:
    """What the panel needs to notice a task that is stuck: did the step fail, is it the same step as before
    (a command with the same text, or a file tool with the same arguments), and is everything about it the same."""
    tool, args, body, output = action["tool"], json.dumps(action["args"], sort_keys=True), action["body"], result["output"]
    code = re.search(r"^exit code: (\S+)", output, re.M) if tool in COMMAND_TOOLS else None
    failed = not result.get("rejected") and (not result["ok"] or bool(code and code.group(1) != "0"))

    def digest(*parts):
        return hashlib.sha1("\0".join(parts).encode("utf-8", "replace")).hexdigest()[:12]
    return {"failed": failed, "exit": code.group(1) if code else "",
            "changes": result["ok"] and not failed and tool not in READ_TOOLS,
            "step": digest(tool, args, body if tool in COMMAND_TOOLS else ""),
            "same": digest(body, re.sub(r"\d+", "", output))}  # without numbers: times and durations always differ


class Job:
    def __init__(self, actions: list[dict]):
        self.id = uuid.uuid4().hex[:10]
        self.actions = actions
        self.results: list[dict] = []
        self.status = "running"
        self.pending: int | None = None
        self.decision: str | None = None
        self.note = ""
        self.approve_rest = False
        self.reject_rest = False
        self.event = threading.Event()
        self.created = time.time()
        self.report = ""
        self.workspace, self.project = workspace(), current_workspace_name()
        self.undo = UndoLog(self.id)

    def public(self) -> dict:
        d = {
            "id": self.id,
            "status": self.status,
            "total": len(self.actions),
            "results": self.results,
            "pending": None,
            "undo_notes": self.undo.data["notes"],
        }
        if self.pending is not None:
            a = self.actions[self.pending]
            d["pending"] = {"index": self.pending, "tool": a["tool"], "args": a["args"],
                            "body": a["body"][:4000], "body_len": len(a["body"])}
        if self.report:
            d["report"] = self.report
        return d

    def wait_decision(self, index: int) -> tuple[bool, str]:
        if self.approve_rest:
            return True, ""
        if self.reject_rest:
            return False, "rejected (reject all)"
        self.decision = None
        self.event.clear()
        self.pending = index
        ok = self.event.wait(timeout=900)
        self.pending = None
        if not ok:
            return False, "approval timed out"
        d = self.decision or "reject"
        if d == "approve_all":
            self.approve_rest = True
        if d == "reject_all":
            self.reject_rest = True
        approved = d in ("approve", "approve_all")
        return approved, ("" if approved else "rejected by user" + (f": {self.note}" if self.note else ""))

    def run(self):
        with use_project(self.workspace, self.project):
            self.run_actions()
            for a, r in zip(self.actions, self.results):
                r.update(outcome(a, r))
            reminder = ""
            try:
                if log_job(self):
                    reminder = notes_reminder()
            except OSError as e:  # the history is a help, never a reason to lose the results
                print(f"[bridge] could not write the project history: {e}")
            self.report = build_report(self, reminder)
        save_results(self)  # before "done": the server may restart as soon as no job is running
        self.status = "done"

    def run_actions(self):
        for i, a in enumerate(self.actions):
            entry = {"index": i, "tool": a["tool"], "summary": describe(a), "ok": False, "output": ""}
            fn = TOOLS.get(a["tool"])
            if fn is None:
                entry["output"] = f"unknown tool '{a['tool']}'. Available: {', '.join(TOOLS)}"
                self.results.append(entry)
                continue
            if needs_approval(a["tool"]):
                approved, why = self.wait_decision(i)
                if not approved:
                    entry["output"] = why.upper()
                    entry["rejected"] = True
                    self.results.append(entry)
                    continue
            try:
                entry["output"] = self.undo.run(a, fn) or "ok"
                entry["ok"] = True
            except ToolError as e:
                entry["output"] = str(e)
            except Exception as e:  # noqa: BLE001
                entry["output"] = f"{type(e).__name__}: {e}"
            self.results.append(entry)
            print(f"[bridge] {'OK  ' if entry['ok'] else 'FAIL'} [{self.project}] {entry['summary']}")


# --------------------------------------------------------------------------- project history and handover
# A chat runs out of space long before a project is done. Two records let a new chat go on: the notes the LLM
# keeps in the project, and a log of every job that the server writes itself, outside the sandbox.

NOTES_NAME = "PROJECT_NOTES.md"
HISTORY_KEEP = 300     # jobs per project
HISTORY_LOCK = threading.Lock()


def history_path() -> Path:
    key = hashlib.sha1(os.path.normcase(str(workspace())).encode("utf-8")).hexdigest()[:16]
    return PUSH_DIR / "history" / f"{key}.jsonl"


def read_history() -> list[dict]:
    entries = []
    try:
        lines = history_path().read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            entries.append(json.loads(line))
        except ValueError:
            continue  # half a line after a crash
    return entries


def log_job(job: Job) -> bool:
    """Add a finished job to the project's history. Returns whether it could have changed anything."""
    changed, actions = False, []
    for a, r in zip(job.actions, job.results):
        line = f"{r['summary']} -> {'OK' if r['ok'] else 'REJECTED' if r.get('rejected') else 'ERROR'}"
        if r["failed"] and r["exit"]:
            line += f" (exit code: {r['exit']})"
        if a["tool"] in COMMAND_TOOLS:
            line += " | " + " ".join(a["body"].split())[:160]
        elif not r["ok"]:
            line += " | " + " ".join(r["output"].split())[:160]
        actions.append(line)
        changed = changed or (r["ok"] and a["tool"] not in READ_TOOLS)  # a failed command may have changed files too
    entry = {"time": time.time(), "workspace": str(workspace()), "changed": changed, "actions": actions}
    with HISTORY_LOCK:
        path = history_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        entries = read_history()
        if len(entries) > HISTORY_KEEP * 2:
            tmp = path.with_suffix(".tmp")
            tmp.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries[-HISTORY_KEEP:]), encoding="utf-8")
            os.replace(tmp, path)
    return changed


def notes_reminder() -> str:
    """Asks for the project notes after 3 jobs without any, and after every 10 jobs without an update."""
    notes = workspace() / NOTES_NAME
    exists = notes.is_file()
    since = notes.stat().st_mtime if exists else 0
    jobs = sum(1 for e in read_history() if e.get("changed") and e["time"] > since)
    if not jobs or (jobs % 10 and (exists or jobs != 3)):
        return ""
    state = f"{NOTES_NAME} was last updated {jobs} jobs ago" if exists else f"This project has no {NOTES_NAME} yet"
    return (f"NOTE: {state}. Write it with your next blocks (goal in the user's words, decisions, done, problems, next "
            "step; under 100 lines): this chat can run out of space at any time, and a new chat continues from it.")


def _shorten(text: str, limit: int, hint: str = "") -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    return f"{text[:head]}\n[... {len(text) - limit} characters left out{hint} ...]\n{text[head - limit:]}"


def handover_prompt(unsent: str = "") -> str:
    """The first message of a new chat that continues the work of a full one."""
    try:
        notes = (workspace() / NOTES_NAME).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        notes = ""
    parts = ["CONTINUE AN UNFINISHED TASK\nThe previous chat of this project ran out of space. You take over its work."]
    if notes:
        parts.append(f"PROJECT NOTES ({NOTES_NAME}, written by the previous chat)\n"
                     + _shorten(notes, 8000, f" - read_file {NOTES_NAME} shows everything"))
    log = [f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(e['time']))}  " + "\n                  ".join(e["actions"][:12])
           for e in read_history()[-12:]]
    if log:
        parts.append("LAST JOBS (recorded by the bridge, oldest first)\n" + _shorten("\n".join(log), 6000))
    if unsent.strip():
        parts.append("LAST RESULTS (the previous chat had no space left to receive them)\n" + _shorten(unsent, 6000))
    parts.append("WHAT TO DO NOW\n" + (
        "Go on with the next step from the notes." if notes else
        f"There are no project notes. Work out the goal from the files and the jobs above and write {NOTES_NAME} first. "
        "If the goal is still unclear, ask me one short question.")
        + " Don't redo finished work; if the notes and the jobs disagree, trust the files. "
          "Don't answer READY: reply with the @@BRIDGE block(s) for the next step.")
    return system_prompt("\n\n".join(parts))


def build_report(job: Job, reminder: str = "") -> str:
    lines = [f"[BRIDGE RESULTS] {len(job.results)} action(s), mode={CFG['mode']}, project={job.project or job.workspace}"]
    undone = UNDO_NOTICES.pop(job.undo.data["workspace"], None)
    if undone:
        more = f" and {len(undone) - 20} more" if len(undone) > 20 else ""
        lines.append("NOTE: the user pressed Undo since your last results. These paths are back to their earlier state, "
                     f"read them again before you change them: {', '.join(undone[:20])}{more}")
    for r in job.results:
        state = "OK" if r["ok"] else ("REJECTED" if r.get("rejected") else "ERROR")
        lines.append(f"--- #{r['index'] + 1} {r['summary']} -> {state}")
        lines.append(r["output"].rstrip())
    lines.append("[END RESULTS]")
    if reminder:
        lines.append(reminder)
    lines.append("Continue with the next step using @@BRIDGE blocks. If the whole task is finished, "
                 "reply with a short summary and the words TASK COMPLETE, without any @@BRIDGE block.")
    return "\n".join(lines)


JOBS: dict[str, Job] = {}
RESULTS_KEEP = 20


def results_dir() -> Path:
    return PUSH_DIR / "results"


def save_results(job: Job) -> None:
    """Keep the results on disk: a restart must not lose them before the chat has fetched them."""
    try:
        results_dir().mkdir(parents=True, exist_ok=True)
        path = results_dir() / f"{job.id}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(job.public() | {"status": "done"}), encoding="utf-8")
        os.replace(tmp, path)
        for old in sorted(results_dir().glob("*.json"), key=lambda f: f.stat().st_mtime_ns)[:-RESULTS_KEEP]:
            old.unlink(missing_ok=True)
    except OSError as e:
        print(f"[bridge] could not save the results of job {job.id}: {e}")


def saved_results(jid: str) -> dict | None:
    if not re.fullmatch(r"[0-9a-f]{10}", jid):
        return None
    try:
        return json.loads((results_dir() / f"{jid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def cleanup_jobs():
    cutoff = time.time() - 3600
    for jid in [j for j, job in JOBS.items() if job.created < cutoff and job.status == "done"]:
        JOBS.pop(jid, None)


# --------------------------------------------------------------------------- http

def extension_version() -> dict:
    """Fingerprint of each file in the extension folder. The extension compares these to
    decide whether to hot-swap content.js or reload itself."""
    files = {}
    if EXT_DIR.is_dir():
        for f in sorted(p for p in EXT_DIR.rglob("*") if p.is_file()):
            try:
                files[f.relative_to(EXT_DIR).as_posix()] = hashlib.sha1(f.read_bytes()).hexdigest()[:12]
            except OSError:
                pass
    return {"version": hashlib.sha1(json.dumps(files, sort_keys=True).encode()).hexdigest()[:12], "files": files}


def _project_files() -> dict[str, Path]:
    """Files of the real project that belong in the backup (no workspace, secrets, caches)."""
    skip = {workspace(), BRIDGE_WORKSPACE.resolve()}
    out = {}
    for root, dirs, files in os.walk(PROJECT_DIR):
        r = Path(root)
        dirs[:] = [d for d in dirs if d not in SYNC_SKIP_DIRS and (r / d).resolve() not in skip]
        for name in files:
            if name in SYNC_SKIP_FILES or name.endswith(SYNC_SKIP_SUFFIXES):
                continue
            f = r / name
            out[f.relative_to(PROJECT_DIR).as_posix()] = f
    return out


def sync_backup(verbose: bool = False) -> str:
    """Mirror the real project into workspace/claude-llm-bridge and mark it read-only."""
    dst_root = BRIDGE_WORKSPACE.resolve() / BACKUP_DIRNAME
    dst_root.mkdir(parents=True, exist_ok=True)
    src = _project_files()
    copied = removed = 0
    for relp, s in src.items():
        d = dst_root / relp
        try:
            if d.exists() and d.stat().st_size == s.stat().st_size and d.read_bytes() == s.read_bytes():
                continue
            d.parent.mkdir(parents=True, exist_ok=True)
            if d.exists():
                make_writable(d)
            shutil.copy2(s, d)
            copied += 1
        except OSError as e:
            print(f"[bridge] backup: could not copy {relp}: {e}")
    for d in sorted(dst_root.rglob("*"), key=lambda x: len(x.parts), reverse=True):
        relp = d.relative_to(dst_root).as_posix()
        try:
            if d.is_file() and relp not in src:
                make_writable(d)
                d.unlink()
                removed += 1
            elif d.is_dir() and not any(d.iterdir()):
                make_writable(d)
                d.rmdir()
        except OSError as e:
            print(f"[bridge] backup: could not remove {relp}: {e}")
    if CFG.get("backup_readonly", True):
        for f in list(dst_root.rglob("*")) + [BRIDGE_WORKSPACE.resolve() / GUIDE_NAME]:
            if f.is_file():
                try:
                    os.chmod(f, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
                except OSError:
                    pass
    msg = f"backup synced: {copied} copied, {removed} removed -> {dst_root}"
    if verbose or copied or removed:
        print(f"[bridge] {msg}")
    return msg


def watch_project() -> None:
    """Re-sync the backup a few seconds after any file of the real project changes."""
    def snapshot():
        snap = {}
        for relp, f in _project_files().items():
            try:
                st = f.stat()
                snap[relp] = (st.st_mtime, st.st_size)
            except OSError:
                pass
        return snap
    last = snapshot()
    while True:
        time.sleep(3)
        try:
            now = snapshot()
            if now != last:
                last = now
                sync_backup()
        except Exception as e:  # noqa: BLE001
            print(f"[bridge] backup watcher error: {e}")


def _git(*args: str, timeout: int = 120) -> tuple[int, str]:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")  # never hang waiting for a password
    try:
        p = subprocess.run(["git", *args], cwd=str(PROJECT_DIR), stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=timeout, env=env)
    except FileNotFoundError:
        return 127, "git is not installed or not on PATH"
    except subprocess.TimeoutExpired:
        return 124, f"git {' '.join(args)} timed out after {timeout}s"
    return p.returncode, (p.stdout + p.stderr).decode("utf-8", "replace").strip()


def handle_push_request() -> None:
    """Commit everything in the project and push, using the PC's own git/GitHub login.

    Refuses (and unstages) if any sensitive file would be committed.
    """
    try:
        req = json.loads(PUSH_REQUEST.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        req = {"_error": f"unreadable request: {e}"}
    try:
        PUSH_REQUEST.unlink()
    except OSError:
        pass
    res = {"id": req.get("id", ""), "ok": False, "time": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        if "_error" in req:
            raise ToolError(req["_error"])
        msg = str(req.get("message", "")).strip()
        if not msg:
            raise ToolError("empty commit message")
        rc, out = _git("rev-parse", "--is-inside-work-tree")
        if rc:
            raise ToolError(f"not a git repository: {out}")
        rc, out = _git("add", "-A")
        if rc:
            raise ToolError(f"git add failed: {out}")
        _, names = _git("diff", "--cached", "--name-only")
        files = [n.strip() for n in names.splitlines() if n.strip()]
        bad = [n for n in files if SENSITIVE_RE.search(n.replace("\\", "/"))]
        if bad:
            _git("reset", "-q")
            raise ToolError("REFUSED - sensitive files would be committed: " + ", ".join(bad))
        if files:
            msg_file = PUSH_DIR / "commit_message.txt"
            msg_file.write_text(msg + "\n", encoding="utf-8")
            rc, out = _git("commit", "-q", "-F", str(msg_file))
            msg_file.unlink(missing_ok=True)
            if rc:
                raise ToolError(f"commit failed: {out}")
        rc, out = _git("push", timeout=180)
        if rc:
            raise ToolError(f"push failed: {out}")
        _, head = _git("log", "-1", "--format=%h %s")
        res.update(ok=True, committed_files=files, commit=head, push_output=out[-1500:])
    except ToolError as e:
        res["error"] = str(e)
    except Exception as e:  # noqa: BLE001
        res["error"] = f"{type(e).__name__}: {e}"
    PUSH_RESULT.write_text(json.dumps(res, indent=2), encoding="utf-8")
    print(f"[bridge] push request: {'OK ' + res.get('commit', '') if res['ok'] else 'FAILED - ' + res['error'][:200]}")


PUSH_BUSY = threading.Event()  # set while a commit/push is running; blocks self-restart


def watch_push_requests() -> None:
    while True:
        time.sleep(2)
        if PUSH_REQUEST.exists() and not RESTART_REQUESTED.is_set():
            PUSH_BUSY.set()
            try:
                time.sleep(0.5)  # let the writer finish
                handle_push_request()
            finally:
                PUSH_BUSY.clear()


RESTART_REQUESTED = threading.Event()


def watch_own_code(server: ThreadingHTTPServer) -> None:
    """Restart (exit with RESTART_EXIT_CODE) when bridge_server.py changes on disk.

    Waits until no job is running and refuses to restart into code with a syntax error.
    """
    me = Path(__file__).resolve()
    last = me.stat().st_mtime
    while True:
        time.sleep(2)
        try:
            now = me.stat().st_mtime
        except OSError:
            continue
        if now == last:
            continue
        last = now
        try:
            compile(me.read_text(encoding="utf-8"), str(me), "exec")
        except SyntaxError as e:
            print(f"[bridge] bridge_server.py changed but has a syntax error (line {e.lineno}): {e.msg} - not restarting")
            continue
        # never restart in the middle of a job or a commit/push
        # (a job is given at most command_timeout + 60 s - a stuck job must not block updates forever)
        deadline = time.time() + int(CFG.get("command_timeout", 120)) + 60
        while PUSH_BUSY.is_set() or (any(j.status == "running" for j in list(JOBS.values()))
                                     and time.time() < deadline):
            time.sleep(1)
        print("[bridge] bridge_server.py changed - restarting ...")
        RESTART_REQUESTED.set()
        server.shutdown()
        return


def workspace_tree(depth: int = 3, limit: int = 4000) -> str:
    """Folder tree of the workspace, put into the setup prompt so the LLM knows the project layout."""
    try:
        tree = t_list_dir({"path": ".", "depth": str(depth)}, "")
    except Exception as e:  # noqa: BLE001
        return f"(could not list workspace: {e})"
    if len(tree) > limit:
        tree = tree[:limit] + "\n... (tree cut short - use list_dir for more)"
    return tree


START = "If you understand, reply only with: READY - then wait for my first task."


def system_prompt(start: str = START) -> str:
    txt = PROMPT_PATH.read_text(encoding="utf-8") if PROMPT_PATH.exists() else "(system_prompt.md missing)"
    in_bridge_ws = workspace() == BRIDGE_WORKSPACE.resolve()
    note = ("The folder claude-llm-bridge/ is a READ-ONLY backup of the bridge's own code: read it, never "
            "change it. To change code, copy it into llm-versions/<new-name>/ and work there."
            if in_bridge_ws else
            f"This workspace is the user's project '{current_workspace_name() or workspace().name}'. The user has it "
            "open in VS Code and sees every change live. Follow the project's existing structure, style and "
            "tooling (read README / package.json / requirements first). Keep changes focused on the task.")
    return (txt.replace("{{TREE}}", workspace_tree())
               .replace("{{WORKSPACE_NOTE}}", note)
               .replace("{{OS}}", f"{platform.system()} {platform.release()}")
               .replace("{{SHELL}}", pick_shell())
               .replace("{{WORKSPACE}}", str(workspace()))
               .replace("{{SANDBOX}}", "ON - only paths inside the workspace are allowed" if CFG["sandbox"]
                        else "OFF - absolute paths anywhere are allowed")
               .replace("{{START}}", start))  # last: the notes in it may contain placeholders


class Handler(BaseHTTPRequestHandler):
    server_version = f"LLMBridge/{VERSION}"

    def log_message(self, fmt, *args):  # quieter console
        pass

    def _send(self, code: int, payload, ctype="application/json"):
        body = payload if isinstance(payload, (bytes, str)) else json.dumps(payload)
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self) -> bool:
        # Blocks DNS-rebinding: a web page that points its own domain at 127.0.0.1
        # still sends its own domain in the Host header.
        port = CFG["port"]
        host = (self.headers.get("Host") or "").lower()
        if host in (f"127.0.0.1:{port}", f"localhost:{port}", "127.0.0.1", "localhost"):
            return True
        self._send(403, {"error": "bad Host header"})
        return False

    def _pair(self):
        """Hand the token to the Chrome extension automatically (no copy/paste).

        Only a chrome-extension:// origin is accepted (web pages are refused), and the
        first extension that pairs is remembered; others are refused until you remove
        "paired_extension" from config.json.
        """
        origin = self.headers.get("Origin") or ""
        if not origin.startswith("chrome-extension://"):
            return self._send(403, {"error": "pairing is only allowed for the browser extension"})
        ext_id = origin[len("chrome-extension://"):].strip("/")
        with CFG_LOCK:
            paired = CFG.get("paired_extension")
            if paired and paired != ext_id:
                print(f"[bridge] refused pairing from extension {ext_id} (paired with {paired})")
                return self._send(403, {"error": "server is paired with another extension - remove "
                                                 "'paired_extension' from server/config.json to re-pair"})
            if not paired:
                CFG["paired_extension"] = ext_id
                save_config(CFG)
                print(f"[bridge] paired with extension {ext_id}")
        return self._send(200, {"token": CFG["token"]})

    def _authed(self) -> bool:
        tok = self.headers.get("X-Bridge-Token", "")
        if secrets.compare_digest(tok, CFG["token"]):
            return True
        self._send(401, {"error": "bad or missing token - copy it from server/config.json into the extension settings"})
        return False

    def _json(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > 20_000_000:
            raise ValueError("request too large")
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw.decode("utf-8") or "{}")

    def do_OPTIONS(self):  # no CORS for web pages on purpose
        self._send(403, {"error": "forbidden"})

    def do_GET(self):
        url = urlparse(self.path)
        if not self._host_ok():
            return
        if url.path == "/health":
            return self._send(200, {"ok": True, "version": VERSION})
        if not self._authed():
            return
        query = parse_qs(url.query)
        self._in_project(query.get("project", [""])[0], self._get, url.path, query)

    def _in_project(self, name: str, handle, *args):
        """Answer a request inside the project of the chat it came from. An unknown project is an
        error - falling back to another one would let a chat write into the wrong folder."""
        try:
            path = project_path(name) if name else None
        except ToolError as e:
            return self._send(409, {"error": f"project '{name}' is not available: {e}"})
        with use_project(path, name):
            handle(*args)

    def _get(self, path: str, query: dict):
        if path == "/config":
            return self._send(200, public_config())
        if path == "/ext-version":
            return self._send(200, extension_version())
        if path == "/prompt":
            return self._send(200, {"prompt": system_prompt()})
        if path == "/undo":
            return self._send(200, undo_info())
        if path == "/job":
            jid = query.get("id", [""])[0]
            job = JOBS.get(jid)
            found = job.public() if job else saved_results(jid)
            return self._send(200, found) if found else self._send(404, {"error": "no such job"})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        url = urlparse(self.path)
        if not self._host_ok():
            return
        if url.path == "/pair":
            return self._pair()
        if not self._authed():
            return
        try:
            data = self._json()
        except (ValueError, json.JSONDecodeError) as e:
            return self._send(400, {"error": f"bad json: {e}"})
        # choosing another project must work even when the current one is gone
        choosing = any(data.get(k) for k in ("workspace_name", "workspace", "add_workspace", "remove_workspace"))
        self._in_project("" if choosing else str(data.get("project") or ""), self._post, url.path, data)

    def _post(self, path: str, data: dict):
        if path == "/parse":
            return self._send(200, {"actions": parse_blocks(data.get("text", ""))})

        if path == "/execute":
            actions = data.get("actions") or parse_blocks(data.get("text", ""))
            if not actions:
                return self._send(200, {"job_id": None, "count": 0})
            cleanup_jobs()
            job = Job(actions)
            JOBS[job.id] = job
            threading.Thread(target=job.run, daemon=True).start()
            print(f"[bridge] job {job.id}: {len(actions)} action(s), mode={CFG['mode']}, project={job.project or job.workspace}")
            return self._send(200, {"job_id": job.id, "count": len(actions)})

        if path == "/undo":
            try:
                return self._send(200, undo_job(str(data.get("id", ""))))
            except ToolError as e:
                return self._send(409, {"error": str(e)})

        if path == "/handover":
            return self._send(200, {"prompt": handover_prompt(str(data.get("unsent") or ""))})

        if path == "/approve":
            job = JOBS.get(data.get("job_id", ""))
            if not job:
                return self._send(404, {"error": "no such job"})
            if job.pending is None:
                return self._send(409, {"error": "nothing is waiting for approval"})
            job.decision = data.get("decision", "reject")
            job.note = str(data.get("note", ""))[:500]
            job.event.set()
            return self._send(200, {"ok": True})

        if path == "/config":
            with CFG_LOCK:
                if data.get("mode") in ("auto", "manual"):
                    CFG["mode"] = data["mode"]
                if "sandbox" in data:
                    CFG["sandbox"] = bool(data["sandbox"])
                if "auto_approve_reads" in data:
                    CFG["auto_approve_reads"] = bool(data["auto_approve_reads"])
                try:
                    apply_workspace_change(data)
                except ToolError as e:
                    return self._send(400, {"error": str(e)})
                save_config(CFG)
                result = public_config()  # inside the lock: another chat may choose its project right now
            print(f"[bridge] config: mode={CFG['mode']} sandbox={CFG['sandbox']} workspace={result['workspace']}")
            return self._send(200, result)

        self._send(404, {"error": "not found"})


def public_config() -> dict:
    return {k: CFG[k] for k in ("mode", "sandbox", "auto_approve_reads", "workspace", "command_timeout")} | {
        "shell": pick_shell(), "version": VERSION, "tools": list(TOOLS),
        "workspaces": CFG.get("workspaces", {}), "workspace_name": current_workspace_name()}


# --------------------------------------------------------------------------- project workspaces

def validate_workspace(path: str) -> Path:
    """A folder the LLM may use as its workspace. Refuses dangerous choices."""
    if not path or not str(path).strip():
        raise ToolError("no folder given")
    p = Path(os.path.expanduser(str(path).strip().strip('"'))).resolve()
    if not p.is_dir():
        raise ToolError(f"folder does not exist: {p}")
    if p.parent == p:
        raise ToolError(f"refusing a whole drive as workspace: {p}")
    if p == Path.home().resolve():
        raise ToolError("refusing your whole home folder as workspace - pick a project folder")
    proj, bws = PROJECT_DIR.resolve(), BRIDGE_WORKSPACE.resolve()
    if _inside(proj, p) or (_inside(p, proj) and not _inside(p, bws)):
        raise ToolError("refusing a folder that is or contains the live bridge code - the LLM could break "
                        "the bridge it runs on. Use a separate project folder.")
    return p


def project_path(name: str) -> Path:
    if name == "bridge":
        return BRIDGE_WORKSPACE.resolve()
    if name not in CFG.get("workspaces", {}):
        raise ToolError("unknown project")
    return validate_workspace(CFG["workspaces"][name])


def current_workspace_name() -> str:
    active = getattr(ACTIVE, "project", None)
    if active and active[1]:
        return active[1]
    cur = workspace()
    for name, path in CFG.get("workspaces", {}).items():
        try:
            if Path(path).resolve() == cur:
                return name
        except OSError:
            continue
    return ""


def apply_workspace_change(data: dict) -> None:
    """/config: add_workspace {name, path} | remove_workspace name | workspace_name name | workspace path."""
    wss = CFG.setdefault("workspaces", {})
    wss.setdefault("bridge", str(BRIDGE_WORKSPACE.resolve()))
    add = data.get("add_workspace")
    if add:
        p = validate_workspace(add.get("path", ""))
        name = re.sub(r"[^\w.-]+", "-", str(add.get("name") or p.name)).strip("-") or "project"
        wss[name] = str(p)
        CFG["workspace"] = str(p)
        print(f"[bridge] workspace added: {name} -> {p}")
    if data.get("remove_workspace"):
        name = data["remove_workspace"]
        if name == "bridge":
            raise ToolError("the 'bridge' workspace cannot be removed")
        removed = wss.pop(name, None)
        if removed and Path(removed).resolve() == workspace():
            CFG["workspace"] = wss["bridge"]  # the active one was removed: back to the bridge workspace
    if data.get("workspace_name"):
        name = data["workspace_name"]
        if name not in wss:
            raise ToolError(f"unknown workspace '{name}'")
        CFG["workspace"] = str(validate_workspace(wss[name]) if name != "bridge" else BRIDGE_WORKSPACE.resolve())
    if data.get("workspace"):
        CFG["workspace"] = str(validate_workspace(data["workspace"]))
    workspace()


def main():
    global CFG
    CFG = load_config()
    if "--auto" in sys.argv:
        CFG["mode"] = "auto"
    if "--manual" in sys.argv:
        CFG["mode"] = "manual"
    workspace()
    if "--sync-only" in sys.argv:  # used by sync_to_workspace.bat
        print(sync_backup(verbose=True))
        return
    if CFG.get("backup_sync", True):
        sync_backup(verbose=True)
        threading.Thread(target=watch_project, daemon=True).start()
    if CFG.get("push_requests", True):
        PUSH_DIR.mkdir(exist_ok=True)
        threading.Thread(target=watch_push_requests, daemon=True).start()
    srv = ThreadingHTTPServer((CFG["host"], int(CFG["port"])), Handler)
    print("=" * 64)
    print(f" LLM Web Bridge v{VERSION}  ->  http://{CFG['host']}:{CFG['port']}")
    print(f" workspace : {workspace()}")
    print(f" mode      : {CFG['mode']}    sandbox: {CFG['sandbox']}    shell: {pick_shell()}")
    if CFG.get("paired_extension"):
        print(f" extension : paired ({CFG['paired_extension']}) - no token copy needed")
    else:
        print(" extension : not paired yet - it pairs automatically when you open a chat page")
    print(f" auto      : server restarts itself when bridge_server.py changes: {bool(CFG.get('auto_restart'))}; "
          f"extension hot-swaps content.js")
    print("=" * 64)
    if CFG.get("auto_restart"):
        threading.Thread(target=watch_own_code, args=(srv,), daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[bridge] stopped")
    finally:
        srv.server_close()
    if RESTART_REQUESTED.is_set():
        FILE_LOCK.acquire(timeout=60)  # let an undo finish first
        sys.exit(RESTART_EXIT_CODE)


if __name__ == "__main__":
    main()
