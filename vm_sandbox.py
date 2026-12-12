"""SSH tool backend. File and command tools run on the Ubuntu VM, inside ~/sandbox."""

from __future__ import annotations

import base64
import json
import os
import shlex
import subprocess

VM_SSH_TARGET = os.getenv("VM_SSH_TARGET", "").strip()
VM_SSH_KEY = os.getenv("VM_SSH_KEY", "").strip()
VM_SANDBOX = os.getenv("VM_SANDBOX", "~/sandbox")
TOOL_TIMEOUT = int(os.getenv("TOOL_TIMEOUT", "120"))

class VMError(RuntimeError):
    pass

# Runs on the VM. PAYLOAD is injected by the bootstrap below.
HELPER = r"""
import base64, json, os, pathlib, re, shlex, subprocess, sys

req = PAYLOAD
root = pathlib.Path(os.path.expanduser(str(req["root"]))).resolve()
root.mkdir(parents=True, exist_ok=True)

def fail(msg):
    raise ValueError(msg)

def is_inside(path):
    path = pathlib.Path(os.path.normpath(str(path)))
    if path == root:
        return True
    return str(path).startswith(str(root) + os.sep)

def resolve_path(raw):
    if raw is None or str(raw).strip() == "":
        raw = "."
    raw = str(raw).strip()
    if "\x00" in raw:
        fail("path escapes sandbox")
    expanded = pathlib.Path(raw).expanduser()
    if str(expanded).startswith("~"):
        fail("path escapes sandbox")
    path = expanded if expanded.is_absolute() else root / expanded
    normalized = pathlib.Path(os.path.normpath(str(path)))
    if not is_inside(normalized):
        fail("path escapes sandbox")
    if normalized.exists():
        real = normalized.resolve()
    else:
        parent = normalized.parent
        real_parent = parent.resolve() if parent.exists() else parent
        if not is_inside(real_parent):
            fail("path escapes sandbox")
        real = real_parent / normalized.name
    if not is_inside(real):
        fail("path escapes sandbox")
    return real

ABS_RE = re.compile(r"(?<![:/\w])/((?:[A-Za-z0-9._@+\-]+/)*[A-Za-z0-9._@+\-]+)")
TILDE_RE = re.compile(r"~(?:[A-Za-z0-9_][A-Za-z0-9_.-]*)?(?:/[A-Za-z0-9._@+\-]*)*")
DOTDOT_RE = re.compile("(^|[/\\s'\"=])\\.\\.([/\\s'\"]|$)")
DENY = {"ssh", "scp", "sftp", "nc", "ncat", "telnet", "socat", "sudo"}

def check_command(command):
    if not isinstance(command, str) or not command.strip():
        fail("empty command")
    if "\x00" in command or DOTDOT_RE.search(command):
        fail("path escapes sandbox")
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError as exc:
        fail("could not parse command: %s" % exc)
    if not tokens:
        fail("empty command")

    def base(token):
        return pathlib.PurePosixPath(token).name

    if base(tokens[0]) in DENY:
        fail("that command is not allowed")
    if tokens[0] in {"command", "exec"} and len(tokens) > 1 and base(tokens[1]) in DENY:
        fail("that command is not allowed")
    for token in tokens:
        piece = token
        while piece[:1] in {">", "<"}:
            piece = piece[1:]
        if piece == "/dev/null":
            continue
        if piece == "/" or (piece.startswith("/") and not piece.startswith("//")):
            resolve_path(piece)
    for match in ABS_RE.finditer(command):
        found = "/" + match.group(1)
        if found != "/dev/null":
            resolve_path(found)
    for match in TILDE_RE.finditer(command):
        resolve_path(match.group(0))

def emit(obj):
    sys.stdout.write(json.dumps(obj))
    sys.stdout.flush()

try:
    op = req.get("op")
    if op == "list":
        path = resolve_path(req.get("path") or ".")
        if not path.exists():
            emit({"ok": True, "output": "Path does not exist", "entries": [], "missing": True})
        elif not path.is_dir():
            emit({"ok": True, "output": "Not a directory", "entries": [], "missing": True})
        else:
            entries = []
            for child in sorted(path.iterdir(), key=lambda p: p.name):
                entries.append({"name": child.name, "is_dir": child.is_dir()})
            lines = [item["name"] + ("/" if item["is_dir"] else "") for item in entries]
            emit({"ok": True, "output": "\n".join(lines) if lines else "(empty)", "entries": entries})
    elif op == "read":
        path = resolve_path(req["path"])
        if not path.is_file():
            emit({"ok": True, "output": "Not a file or does not exist", "missing": True})
        else:
            data = path.read_bytes()[:100000]
            text = data.decode("utf-8", "replace")
            emit({
                "ok": True,
                "output": text,
                "text": text,
                "content_b64": base64.b64encode(data).decode("ascii"),
                "truncated": path.stat().st_size > 100000,
            })
    elif op == "write":
        path = resolve_path(req["path"])
        if path == root or (path.exists() and path.is_dir()):
            fail("refusing to write a directory")
        path.parent.mkdir(parents=True, exist_ok=True)
        if req.get("content_b64") is not None:
            data = base64.b64decode(req["content_b64"])
        else:
            data = str(req.get("content", "")).encode("utf-8")
        if len(data) > 2000000:
            fail("file too large")
        path.write_bytes(data)
        emit({"ok": True, "output": "Wrote %s" % path.relative_to(root).as_posix()})
    elif op == "run":
        command = req.get("command")
        check_command(command)
        timeout = int(req.get("timeout") or 120)
        try:
            proc = subprocess.run(
                command,
                shell=True,
                cwd=str(root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            fail("command timed out")
        out = ((proc.stdout or "") + (proc.stderr or ""))[:50000]
        if proc.returncode != 0:
            suffix = "(exit %s)" % proc.returncode
            out = (out + "\n" + suffix) if out else suffix
        elif not out:
            out = "(no output)"
        emit({"ok": True, "output": out})
    else:
        fail("unknown operation")
except Exception as exc:
    emit({"ok": False, "error": str(exc)})
"""

BOOTSTRAP = (
    "import base64, json, sys\n"
    "line = sys.stdin.buffer.readline()\n"
    "rest = sys.stdin.buffer.read()\n"
    "ns = {'PAYLOAD': json.loads(rest), '__builtins__': __builtins__}\n"
    "exec(base64.b64decode(line), ns)\n"
)


def helper_stdin(payload: dict) -> bytes:
    encoded = base64.b64encode(HELPER.encode("utf-8"))
    return encoded + b"\n" + json.dumps(payload).encode("utf-8")


def parse_helper_output(stdout: bytes, stderr: bytes, returncode: int) -> dict:
    text = stdout.decode("utf-8", "replace").strip()
    if not text:
        err = stderr.decode("utf-8", "replace").strip()
        raise VMError(err or f"remote helper exited {returncode}")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise VMError(f"remote helper returned invalid JSON: {text[:300]}") from exc
    if not isinstance(data, dict):
        raise VMError("remote helper returned an unexpected payload")
    return data


def run_helper_local(payload: dict) -> dict:
    """Run the VM helper on this machine. Used to test confinement."""
    proc = subprocess.run(
        [os.environ.get("PYTHON", "python3"), "-c", BOOTSTRAP],
        input=helper_stdin(payload),
        capture_output=True,
    )
    return parse_helper_output(proc.stdout, proc.stderr, proc.returncode)


def _ssh_command() -> list[str]:
    target = VM_SSH_TARGET
    if not target or any(ch.isspace() for ch in target) or target.startswith("-"):
        raise VMError(
            "Set VM_SSH_TARGET to the Ubuntu VM SSH destination, for example user@ubuntu-vm"
        )
    cmd = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ClearAllForwardings=yes",
    ]
    if VM_SSH_KEY:
        cmd.extend(["-i", VM_SSH_KEY, "-o", "IdentitiesOnly=yes"])
    remote = "python3 -c " + shlex.quote(BOOTSTRAP)
    cmd.extend([target, remote])
    return cmd


def vm_request(op: str, **kwargs) -> dict:
    payload = {"op": op, "root": VM_SANDBOX, "timeout": TOOL_TIMEOUT, **kwargs}
    try:
        proc = subprocess.run(
            _ssh_command(),
            input=helper_stdin(payload),
            capture_output=True,
            timeout=TOOL_TIMEOUT + 20,
        )
    except subprocess.TimeoutExpired as exc:
        raise VMError("ssh to the Ubuntu VM timed out") from exc
    except FileNotFoundError as exc:
        raise VMError("ssh client not found") from exc
    return parse_helper_output(proc.stdout, proc.stderr, proc.returncode)
