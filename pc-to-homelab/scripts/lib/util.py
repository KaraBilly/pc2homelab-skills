"""Shared utilities for PC-to-Homelab scripts.

Standard library only. Every command execution is non-fatal: failures are
returned as structured evidence instead of raised exceptions, so a broken or
missing probe never turns a detection run into a crash.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

SCHEMA_VERSION = "1.0"
SKILL_NAME = "pc-to-homelab"


# --------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------

def skill_root() -> Path:
    """Root of the installed skill directory (contains SKILL.md)."""
    return Path(__file__).resolve().parents[2]


def _is_writable_dir(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".p2h-write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def resolve_state_dir(explicit: Optional[str] = None) -> Path:
    """Resolve where runtime state is written.

    Priority: --state-dir, P2H_STATE_DIR, <skill>/state (if writable),
    <cwd>/.p2h-state (if writable), ~/.local/state/pc-to-homelab.
    """
    candidates: List[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    env = os.environ.get("P2H_STATE_DIR")
    if env:
        candidates.append(Path(env).expanduser())
    candidates.append(skill_root() / "state")
    candidates.append(Path.cwd() / ".p2h-state")
    candidates.append(Path.home() / ".local" / "state" / SKILL_NAME)

    for candidate in candidates:
        if _is_writable_dir(candidate):
            return candidate.resolve()
    raise SystemExit(
        "No writable state directory. Pass --state-dir <path> or set P2H_STATE_DIR."
    )


def atomic_write(path: Path, text: str) -> None:
    """Write text to path atomically (temp file + rename)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".p2h-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def atomic_write_json(path: Path, payload: Any) -> None:
    atomic_write(path, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


# --------------------------------------------------------------------------
# Time / formatting
# --------------------------------------------------------------------------

def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def human_bytes(value: Optional[int]) -> str:
    if value is None:
        return "unknown"
    units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"]
    size = float(value)
    for unit in units:
        if size < 1024 or unit == units[-1]:
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{value} B"


def human_duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return "unknown"
    seconds = int(seconds)
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes or not parts:
        parts.append(f"{minutes}m")
    return " ".join(parts)


def mask_secret(value: Optional[str]) -> str:
    if not value:
        return ""
    text = str(value)
    if len(text) <= 4:
        return "****"
    return text[:2] + "****" + text[-2:]


# --------------------------------------------------------------------------
# Command execution
# --------------------------------------------------------------------------

def have(command: str) -> bool:
    return shutil.which(command) is not None


def run_cmd(
    argv: Sequence[str],
    timeout: float = 15.0,
    input_text: Optional[str] = None,
) -> Dict[str, Any]:
    """Run a command and capture evidence. Never raises on command failure."""
    started = time.monotonic()
    result: Dict[str, Any] = {
        "cmd": " ".join(argv),
        "ok": False,
        "returncode": None,
        "stdout": "",
        "stderr": "",
        "error": None,
        "timed_out": False,
        "duration_ms": 0,
    }
    env = dict(os.environ)
    env.setdefault("LC_ALL", "C")
    env.setdefault("LANG", "C")
    try:
        completed = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            timeout=timeout,
            input=input_text,
            env=env,
        )
        result["returncode"] = completed.returncode
        result["stdout"] = completed.stdout or ""
        result["stderr"] = completed.stderr or ""
        result["ok"] = completed.returncode == 0
        if completed.returncode != 0:
            result["error"] = _first_line(completed.stderr) or f"exit {completed.returncode}"
    except FileNotFoundError:
        result["error"] = "command not found"
    except subprocess.TimeoutExpired:
        result["timed_out"] = True
        result["error"] = f"timed out after {timeout:g}s"
    except OSError as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        result["duration_ms"] = int((time.monotonic() - started) * 1000)
    return result


def run_json(argv: Sequence[str], timeout: float = 20.0) -> Dict[str, Any]:
    """Run a command that emits JSON. Returns the command evidence plus `json`."""
    result = run_cmd(argv, timeout=timeout)
    result["json"] = None
    if result["ok"]:
        try:
            result["json"] = json.loads(result["stdout"])
        except (ValueError, TypeError) as exc:
            result["error"] = f"invalid JSON output: {exc}"
    return result


def _first_line(text: str) -> str:
    for line in (text or "").splitlines():
        line = line.strip()
        if line:
            return line
    return ""


def read_text(path: str, default: Optional[str] = None) -> Optional[str]:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return default


def read_int(path: str) -> Optional[int]:
    text = read_text(path)
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        return None


# --------------------------------------------------------------------------
# Host identity
# --------------------------------------------------------------------------

def hostname() -> str:
    return socket.gethostname() or "unknown-host"


def platform_info() -> Dict[str, Any]:
    return {
        "system": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "kernel": f"{platform.system()} {platform.release()}",
    }


def is_root() -> bool:
    geteuid = getattr(os, "geteuid", None)
    return bool(geteuid and geteuid() == 0)


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def split_lines(text: Optional[str]) -> List[str]:
    return [line for line in (text or "").splitlines() if line.strip()]


def parse_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(str(value).strip())
    except (ValueError, TypeError):
        return None


def parse_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(str(value).strip())
    except (ValueError, TypeError):
        return None


def dedupe(items: Iterable[str]) -> List[str]:
    seen = set()
    ordered = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered


def redact_command(cmd: str) -> str:
    """Redact obvious secrets in a command string before writing logs."""
    patterns = [
        (r"(?i)(password[=: ]+)\S+", r"\1****"),
        (r"(?i)(token[=: ]+)\S+", r"\1****"),
        (r"(?i)(secret[=: ]+)\S+", r"\1****"),
        (r"(?i)(api[_-]?key[=: ]+)\S+", r"\1****"),
        (r"(?i)(--token[= ]+)\S+", r"\1****"),
    ]
    redacted = cmd
    for pattern, replacement in patterns:
        redacted = re.sub(pattern, replacement, redacted)
    return redacted


def print_json(payload: Any) -> None:
    sys.stdout.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


def warn(message: str) -> None:
    sys.stderr.write(f"[pc-to-homelab] {message}\n")
