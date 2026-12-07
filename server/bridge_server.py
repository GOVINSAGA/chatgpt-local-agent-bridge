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
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs

VERSION = "0.1.0"
BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
PROMPT_PATH = BASE_DIR / "system_prompt.md"

DEFAULT_CONFIG = {
    "host": "127.0.0.1",
    "port": 8765,
    "token": "",
    "workspace": str(BASE_DIR.parent / "workspace"),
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

READ_TOOLS = {"read_file", "list_dir", "search", "info"}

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


def workspace() -> Path:
    ws = Path(os.path.expanduser(CFG["workspace"])).resolve()
    ws.mkdir(parents=True, exist_ok=True)
    return ws


# --------------------------------------------------------------------------- parsing

BLOCK_RE = re.compile(r"@@BRIDGE[^\n]*\n(.*?)\n?[ \t]*@@END", re.S)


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
            if ":" in line:
                k, v = line.split(":", 1)
                header[k.strip().lower()] = v.strip()
        body = "\n".join(body_lines) if body_lines is not None else ""
        tool = header.pop("tool", "").strip().lower()
        actions.append({"tool": tool, "args": header, "body": body})
    return actions


# --------------------------------------------------------------------------- helpers

class ToolError(Exception):
    pass


def resolve_path(p: str | None, must_exist: bool = False) -> Path:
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
    if must_exist and not full.exists():
        raise ToolError(f"not found: {p}")
    return full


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


def run_process(argv: list[str], cwd: Path, timeout: int) -> str:
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    try:
        proc = subprocess.run(
            argv, cwd=str(cwd), stdin=subprocess.DEVNULL, capture_output=True,
            timeout=timeout, env=env,
        )
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"").decode("utf-8", "replace")
        err = (e.stderr or b"").decode("utf-8", "replace")
        raise ToolError(f"timed out after {timeout}s\nstdout:\n{truncate(out)}\nstderr:\n{truncate(err)}")
    except FileNotFoundError:
        raise ToolError(f"program not found: {argv[0]}")
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    parts = [f"exit code: {proc.returncode}"]
    if out.strip():
        parts.append("stdout:\n" + truncate(out.rstrip()))
    if err.strip():
        parts.append("stderr:\n" + truncate(err.rstrip()))
    if proc.returncode != 0:
        raise ToolError("\n".join(parts))
    return "\n".join(parts)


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
    p = resolve_path(a.get("path"))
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


def t_replace_in_file(a, body):
    """Body format:  <<<<<<< FIND\\nold\\n=======\\nnew\\n>>>>>>> REPLACE"""
    p = resolve_path(a.get("path"), must_exist=True)
    m = re.search(r"<<<<<<<[^\n]*\n(.*?)\n=======\n(.*?)\n?>>>>>>>", body, re.S)
    if not m:
        raise ToolError("body must be: <<<<<<< FIND / old text / ======= / new text / >>>>>>> REPLACE")
    old, new = m.group(1), m.group(2)
    text = p.read_text(encoding="utf-8")
    count = text.count(old)
    if count == 0:
        raise ToolError("FIND text not found in file (it must match exactly, including indentation)")
    if count > 1 and not as_bool(a.get("all")):
        raise ToolError(f"FIND text appears {count} times; make it unique or add 'all: true'")
    text = text.replace(old, new) if as_bool(a.get("all")) else text.replace(old, new, 1)
    p.write_text(text, encoding="utf-8")
    return f"replaced {count if as_bool(a.get('all')) else 1} occurrence(s) in {rel(p)}"


def t_mkdir(a, body):
    p = resolve_path(a.get("path"))
    p.mkdir(parents=True, exist_ok=True)
    return f"directory ready: {rel(p)}"


def t_delete(a, body):
    p = resolve_path(a.get("path"), must_exist=True)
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
    src = resolve_path(a.get("from") or a.get("src"), must_exist=True)
    dst = resolve_path(a.get("to") or a.get("dst"))
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    return f"moved {rel(src)} -> {rel(dst)}"


def t_copy(a, body):
    src = resolve_path(a.get("from") or a.get("src"), must_exist=True)
    dst = resolve_path(a.get("to") or a.get("dst"))
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True)
    else:
        shutil.copy2(src, dst)
    return f"copied {rel(src)} -> {rel(dst)}"


SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".bridge_tmp", ".idea", ".vscode"}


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


def t_format(a, body):
    p = resolve_path(a.get("path"), must_exist=True)
    files = [p] if p.is_file() else [f for f in p.rglob("*") if f.is_file() and not any(x in SKIP_DIRS for x in f.parts)]
    report = []
    py = sys.executable
    for f in files:
        ext = f.suffix.lower()
        used = None
        if ext == ".py":
            used = _try_formatters(f, [[py, "-m", "black", "-q"], ["ruff", "format"], [py, "-m", "autopep8", "-i"]])
        elif ext == ".json":
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                f.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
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
}


# --------------------------------------------------------------------------- jobs

def needs_approval(tool: str) -> bool:
    if CFG["mode"] == "auto":
        return False
    if tool in READ_TOOLS and CFG.get("auto_approve_reads", True):
        return False
    return True


def describe(action: dict) -> str:
    args = " ".join(f"{k}={v}" for k, v in action["args"].items())
    return f"{action['tool']} {args}".strip()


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

    def public(self) -> dict:
        d = {
            "id": self.id,
            "status": self.status,
            "total": len(self.actions),
            "results": self.results,
            "pending": None,
        }
        if self.pending is not None:
            a = self.actions[self.pending]
            d["pending"] = {"index": self.pending, "tool": a["tool"], "args": a["args"],
                            "body": a["body"][:4000], "body_len": len(a["body"])}
        if self.status == "done":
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
                entry["output"] = fn(a["args"], a["body"]) or "ok"
                entry["ok"] = True
            except ToolError as e:
                entry["output"] = str(e)
            except Exception as e:  # noqa: BLE001
                entry["output"] = f"{type(e).__name__}: {e}"
            self.results.append(entry)
            print(f"[bridge] {'OK  ' if entry['ok'] else 'FAIL'} {entry['summary']}")
        self.report = build_report(self)
        self.status = "done"


def build_report(job: Job) -> str:
    lines = [f"[BRIDGE RESULTS] {len(job.results)} action(s), mode={CFG['mode']}"]
    for r in job.results:
        state = "OK" if r["ok"] else ("REJECTED" if r.get("rejected") else "ERROR")
        lines.append(f"--- #{r['index'] + 1} {r['summary']} -> {state}")
        lines.append(r["output"].rstrip())
    lines.append("[END RESULTS]")
    lines.append("Continue with the next step using @@BRIDGE blocks. If the whole task is finished, "
                 "reply with a short summary and the words TASK COMPLETE, without any @@BRIDGE block.")
    return "\n".join(lines)


JOBS: dict[str, Job] = {}


def cleanup_jobs():
    cutoff = time.time() - 3600
    for jid in [j for j, job in JOBS.items() if job.created < cutoff and job.status == "done"]:
        JOBS.pop(jid, None)


# --------------------------------------------------------------------------- http

def system_prompt() -> str:
    txt = PROMPT_PATH.read_text(encoding="utf-8") if PROMPT_PATH.exists() else "(system_prompt.md missing)"
    return (txt.replace("{{OS}}", f"{platform.system()} {platform.release()}")
               .replace("{{SHELL}}", pick_shell())
               .replace("{{WORKSPACE}}", str(workspace()))
               .replace("{{SANDBOX}}", "ON - only paths inside the workspace are allowed" if CFG["sandbox"]
                        else "OFF - absolute paths anywhere are allowed"))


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
        if url.path == "/health":
            return self._send(200, {"ok": True, "version": VERSION})
        if not self._authed():
            return
        if url.path == "/config":
            return self._send(200, public_config())
        if url.path == "/prompt":
            return self._send(200, {"prompt": system_prompt()})
        if url.path == "/job":
            jid = parse_qs(url.query).get("id", [""])[0]
            job = JOBS.get(jid)
            return self._send(200, job.public()) if job else self._send(404, {"error": "no such job"})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        url = urlparse(self.path)
        if not self._authed():
            return
        try:
            data = self._json()
        except (ValueError, json.JSONDecodeError) as e:
            return self._send(400, {"error": f"bad json: {e}"})

        if url.path == "/parse":
            return self._send(200, {"actions": parse_blocks(data.get("text", ""))})

        if url.path == "/execute":
            actions = data.get("actions") or parse_blocks(data.get("text", ""))
            if not actions:
                return self._send(200, {"job_id": None, "count": 0})
            cleanup_jobs()
            job = Job(actions)
            JOBS[job.id] = job
            threading.Thread(target=job.run, daemon=True).start()
            print(f"[bridge] job {job.id}: {len(actions)} action(s), mode={CFG['mode']}")
            return self._send(200, {"job_id": job.id, "count": len(actions)})

        if url.path == "/approve":
            job = JOBS.get(data.get("job_id", ""))
            if not job:
                return self._send(404, {"error": "no such job"})
            if job.pending is None:
                return self._send(409, {"error": "nothing is waiting for approval"})
            job.decision = data.get("decision", "reject")
            job.note = str(data.get("note", ""))[:500]
            job.event.set()
            return self._send(200, {"ok": True})

        if url.path == "/config":
            with CFG_LOCK:
                if data.get("mode") in ("auto", "manual"):
                    CFG["mode"] = data["mode"]
                if "sandbox" in data:
                    CFG["sandbox"] = bool(data["sandbox"])
                if "auto_approve_reads" in data:
                    CFG["auto_approve_reads"] = bool(data["auto_approve_reads"])
                if data.get("workspace"):
                    CFG["workspace"] = str(Path(os.path.expanduser(data["workspace"])).resolve())
                    workspace()
                save_config(CFG)
            print(f"[bridge] config: mode={CFG['mode']} sandbox={CFG['sandbox']} workspace={CFG['workspace']}")
            return self._send(200, public_config())

        self._send(404, {"error": "not found"})


def public_config() -> dict:
    return {k: CFG[k] for k in ("mode", "sandbox", "auto_approve_reads", "workspace", "command_timeout")} | {
        "shell": pick_shell(), "version": VERSION, "tools": list(TOOLS)}


def main():
    global CFG
    CFG = load_config()
    if "--auto" in sys.argv:
        CFG["mode"] = "auto"
    if "--manual" in sys.argv:
        CFG["mode"] = "manual"
    workspace()
    srv = ThreadingHTTPServer((CFG["host"], int(CFG["port"])), Handler)
    print("=" * 64)
    print(f" LLM Web Bridge v{VERSION}  ->  http://{CFG['host']}:{CFG['port']}")
    print(f" workspace : {workspace()}")
    print(f" mode      : {CFG['mode']}    sandbox: {CFG['sandbox']}    shell: {pick_shell()}")
    print(f" token     : {CFG['token']}")
    print("   (paste the token into the extension popup once)")
    print("=" * 64)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[bridge] stopped")


if __name__ == "__main__":
    main()
