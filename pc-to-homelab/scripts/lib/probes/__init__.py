"""Detection probe registry and tri-state evidence helpers.

Semantics (required by PRD Module 1):
  detected        - value measured successfully
  unknown         - probe not run or output unparseable; the fact is NOT known
  failed          - probe ran and reported an error
  unavailable     - tool/device/interface does not exist on this host (confirmed)
  permission      - probe needs privileges the agent does not have
  not_applicable  - the concept does not apply to this platform

Missing data is never interpreted as "device absent".
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from ..util import have, read_text, run_cmd


STATES = (
    "detected",
    "unknown",
    "failed",
    "unavailable",
    "permission",
    "not_applicable",
)


def evidence(
    state: str,
    source: str,
    error: Optional[str] = None,
    detail: Optional[str] = None,
) -> Dict[str, Any]:
    assert state in STATES, f"bad state {state}"
    payload: Dict[str, Any] = {"state": state, "source": source}
    if error:
        payload["error"] = error
    if detail:
        payload["detail"] = detail
    return payload


def probe_record(
    name: str,
    state: str,
    command: Optional[str] = None,
    error: Optional[str] = None,
) -> Dict[str, Any]:
    record = {"probe": name, "state": state}
    if command:
        record["command"] = command
    if error:
        record["error"] = error
    return record


def classify_failure(result: Dict[str, Any]) -> str:
    """Map a failed run_cmd result to a tri-state evidence state."""
    if result.get("ok"):
        return "detected"
    if result.get("timed_out"):
        return "failed"
    error = (result.get("error") or "").lower()
    if "command not found" in error or "no such file" in error:
        return "unavailable"
    if "permission denied" in error or "operation not permitted" in error:
        return "permission"
    return "failed"


def command_available(command: str) -> bool:
    return have(command)


def os_release() -> Dict[str, str]:
    text = read_text("/etc/os-release") or ""
    data: Dict[str, str] = {}
    for line in text.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        data[key.strip()] = value.strip().strip('"').strip("'")
    return data


def kernel_version() -> str:
    result = run_cmd(["uname", "-r"])
    return (result.get("stdout") or "").strip()
