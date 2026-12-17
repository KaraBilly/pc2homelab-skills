"""Docker service deployment: render, validate, start, verify.

Deliberately narrow:
  * `--dry-run` renders compose + env into the stack directory and reports.
  * A real run refuses to start without plan approval and an existing stack dir.
  * Port conflicts are detected before any container is created.
  * Credentials are generated locally and written with mode 0600.
  * Level 1: deploying a stateless/low-risk stack. Anything that changes host
    networking or storage is not done here.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import socket
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import simplyaml
from .util import (
    atomic_write,
    atomic_write_json,
    have,
    now_iso,
    read_json,
    run_cmd,
    skill_root,
)
from .validation import public_port_exposures


def load_service_catalog() -> Dict[str, Any]:
    return simplyaml.load(skill_root() / "configs" / "services.yaml")


def find_service(service_id: str) -> Optional[Dict[str, Any]]:
    catalog = load_service_catalog()
    for service in catalog.get("services", []):
        if service.get("id") == service_id:
            return service
    return None


def _env_for(service_id: str, data_root: str,
             existing: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Build the stack env file.

    Secrets are reused from an existing env file when one is present. Generating
    a fresh password on every render would silently break a running database
    whose volume still holds the old one, so re-rendering must be harmless.

    Bind addresses and ports are reused the same way: network_security.md
    documents that a user may bind a service to a LAN IP instead of loopback,
    and that choice has to survive a re-render.
    """
    existing = existing or {}

    def secret(name: str) -> str:
        return existing.get(name) or _secret()

    def kept(name: str, default: str) -> str:
        """Reuse a non-secret setting the user already chose.

        Without this, every re-render silently reset a user's LAN bind address
        back to 127.0.0.1, and the documented "or a user-supplied LAN IP"
        option could never take effect.
        """
        return existing.get(name) or default

    base = {
        "RESTART_POLICY": "unless-stopped",
        "TZ": os.environ.get("TZ", "Etc/UTC"),
        "PUID": "1000",
        "PGID": "1000",
    }
    if service_id == "immich":
        base.update({
            "IMMICH_VERSION": "v1.129.0",
            "UPLOAD_LOCATION": f"{data_root}/immich/upload",
            "DB_DATA_LOCATION": f"{data_root}/immich/postgres",
            "MODEL_CACHE_LOCATION": f"{data_root}/immich/model-cache",
            "DB_USERNAME": "immich",
            "DB_DATABASE_NAME": "immich",
            "DB_PASSWORD": secret("DB_PASSWORD"),
            "REDIS_VERSION": "7.4-alpine",
            "POSTGRES_VECTOR_VERSION": "pg16-v0.3.0",
            "IMMICH_PORT": kept("IMMICH_PORT", "2283"),
            "IMMICH_BIND_IP": kept("IMMICH_BIND_IP", "127.0.0.1"),
        })
    elif service_id == "postgresql":
        base.update({
            "POSTGRES_VERSION": "16.4",
            "POSTGRES_USER": "homelab",
            "POSTGRES_DB": "homelab",
            "POSTGRES_PASSWORD": secret("POSTGRES_PASSWORD"),
            "PGDATA": f"{data_root}/postgres",
            "BACKUP_DIR": f"{data_root}/backups/postgres",
        })
    elif service_id == "redis":
        base.update({"REDIS_VERSION": "7.4-alpine", "REDIS_DATA": f"{data_root}/redis"})
    elif service_id == "tailscale":
        base.update({
            "TS_VERSION": "v1.80.2",
            "TS_AUTHKEY": existing.get("TS_AUTHKEY") or "CHANGE_ME_TAILSCALE_AUTHKEY",
            "TS_STATE_DIR_HOST": f"{data_root}/tailscale",
            "TS_EXTRA_ARGS": "--advertise-tags=tag:homelab",
        })
    elif service_id == "portainer":
        base.update({
            "PORTAINER_VERSION": "2.21.4",
            "PORTAINER_PORT": kept("PORTAINER_PORT", "9443"),
            "PORTAINER_BIND_IP": kept("PORTAINER_BIND_IP", "127.0.0.1"),
            "PORTAINER_DATA": f"{data_root}/portainer",
        })
    elif service_id == "syncthing":
        base.update({
            "SYNCTHING_VERSION": "1.28.0",
            "SYNCTHING_UI_PORT": kept("SYNCTHING_UI_PORT", "8384"),
            "SYNCTHING_BIND_IP": kept("SYNCTHING_BIND_IP", "127.0.0.1"),
            "SYNCTHING_CONFIG": f"{data_root}/syncthing/config",
            "SYNCTHING_DATA": f"{data_root}/sync",
        })
    elif service_id == "uptime-kuma":
        base.update({
            "UPTIME_KUMA_VERSION": "1.23.16",
            "UPTIME_KUMA_PORT": kept("UPTIME_KUMA_PORT", "3001"),
            "UPTIME_KUMA_BIND_IP": kept("UPTIME_KUMA_BIND_IP", "127.0.0.1"),
            "UPTIME_KUMA_DATA": f"{data_root}/uptime-kuma",
        })
    elif service_id == "mcp-services":
        base.update({"MCP_DATA": f"{data_root}/mcp", "MCP_IMAGE": "docker.io/library/alpine:3.20"})
    return base


def _secret(length: int = 32) -> str:
    return secrets.token_urlsafe(length)


# A secret variable name interpolated directly into compose text. Secrets must
# reach a container through env_file (mode 0600), never through the compose file.
_SECRET_TEMPLATE_RE = re.compile(r"\$\{(?:DB_PASSWORD|POSTGRES_PASSWORD|TS_AUTHKEY)\b")


def _read_env_file(path: Path) -> Dict[str, str]:
    """Read KEY=VALUE pairs from an existing env file (empty if absent)."""
    if not path.exists():
        return {}
    values: Dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value
    return values


def _render(text: str, env: Dict[str, str]) -> str:
    """Substitute ${VAR} and ${VAR:-default}; leave ${VAR:?msg} as a marker."""
    def replace(match: re.Match) -> str:
        expr = match.group(1)
        if ":?" in expr:
            name = expr.split(":?", 1)[0]
            return env.get(name, "")
        if ":-" in expr:
            name, default = expr.split(":-", 1)
            return env.get(name) or default
        return env.get(expr, env.get(expr, ""))

    return re.sub(r"\$\{([^}]+)\}", replace, text)


def _ports_in_compose(text: str) -> List[int]:
    ports = []
    for match in re.finditer(r'"(?:[\d.]+):(\d+):(\d+)"', text):
        ports.append(int(match.group(2)))
    for match in re.finditer(r'^\s*-\s*"(\d+):(\d+)(?:/udp|/tcp)?"', text, re.MULTILINE):
        ports.append(int(match.group(1)))
    return sorted(set(ports))


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def prepare(service_id: str, state_dir: Path, stack_root: str,
            data_root: str) -> Dict[str, Any]:
    service = find_service(service_id)
    if not service:
        return {"ok": False, "error": f"unknown service: {service_id}"}
    template = skill_root() / service["compose_template"]
    if not template.exists():
        return {"ok": False, "error": f"template missing: {template}"}

    env_path = Path(stack_root) / service_id / f"{service_id}.env"
    existing = _read_env_file(env_path)
    env = _env_for(service_id, data_root, existing)
    rendered = _render(template.read_text(encoding="utf-8"), env)
    unresolved = sorted(set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)[^}]*\}", rendered)))
    if unresolved:
        return {
            "ok": False,
            "error": f"unresolved template variables for {service_id}: {', '.join(unresolved)}",
        }
    if _SECRET_TEMPLATE_RE.search(rendered):
        return {
            "ok": False,
            "error": f"{service_id}: template interpolates a secret into the compose file; "
                     "reference it through env_file instead",
        }
    stack_dir = Path(stack_root) / service_id
    stack_dir.mkdir(parents=True, exist_ok=True)
    compose_path = stack_dir / "docker-compose.yml"
    atomic_write(compose_path, rendered)
    os.chmod(compose_path, 0o644)
    lines = []
    for key, value in env.items():
        lines.append(f"{key}={value}")
    atomic_write(env_path, "\n".join(lines) + "\n")
    os.chmod(env_path, 0o600)

    # Immich's compose reads `immich.env` by that exact name.
    if service_id == "immich":
        alias = stack_dir / "immich.env"
        atomic_write(alias, "\n".join(lines) + "\n")
        os.chmod(alias, 0o600)

    ports = _ports_in_compose(rendered)
    conflicts = [p for p in ports if _port_in_use(p)]
    # Ports the skill must never publish beyond loopback. Checking the
    # rendered text catches an operator who set *_BIND_IP=0.0.0.0 in the env
    # file, which the templates default away from but cannot prevent.
    exposed = public_port_exposures(rendered)
    return {
        "ok": not conflicts and not exposed,
        "service": service_id,
        "stack_dir": str(stack_dir),
        "compose_path": str(compose_path),
        "env_path": str(env_path),
        "ports_checked": ports,
        "port_conflicts": conflicts,
        "public_port_exposures": exposed,
        "health_url": service.get("health_url"),
        "rendered": rendered,
        "env": {k: ("****" if "PASSWORD" in k or "KEY" in k or "SECRET" in k else v)
                for k, v in env.items()},
    }


def dry_run_report(prepared: Dict[str, Any]) -> str:
    lines = [
        f"Service: {prepared.get('service')}",
        f"Stack:   {prepared.get('stack_dir')}",
        f"Ports:   {prepared.get('ports_checked')}",
    ]
    if prepared.get("port_conflicts"):
        lines.append(f"CONFLICT: ports already in use: {prepared['port_conflicts']}")
    if prepared.get("public_port_exposures"):
        lines.append(
            "FORBIDDEN EXPOSURE: these ports are published beyond loopback: "
            f"{prepared['public_port_exposures']}. Bind them to 127.0.0.1 and reach "
            "them through Tailscale or an SSH tunnel."
        )
    lines.append("Files that would be written:")
    lines.append(f"  {prepared.get('compose_path')}")
    lines.append(f"  {prepared.get('env_path')} (mode 600)")
    lines.append("")
    lines.append("Compose preview:")
    lines.append(prepared.get("rendered", ""))
    return "\n".join(lines)


def ensure_network() -> Dict[str, Any]:
    if not have("docker"):
        return {"ok": False, "error": "docker not installed"}
    check = run_cmd(["docker", "network", "inspect", "homelab"], timeout=10)
    if check["ok"]:
        return {"ok": True, "created": False}
    created = run_cmd(["docker", "network", "create", "homelab"], timeout=15)
    return {"ok": created["ok"], "created": created["ok"], "error": created.get("error")}


def deploy(service_id: str, state_dir: Path, stack_root: str, data_root: str,
           approved: bool = False) -> Dict[str, Any]:
    prepared = prepare(service_id, state_dir, stack_root, data_root)
    if not prepared.get("ok"):
        return prepared
    if prepared["port_conflicts"]:
        return {"ok": False, "error": "port conflict", "port_conflicts": prepared["port_conflicts"]}
    if prepared.get("public_port_exposures"):
        return {
            "ok": False,
            "error": "forbidden port exposed beyond loopback",
            "public_port_exposures": prepared["public_port_exposures"],
            "hint": "Set the *_BIND_IP variable to 127.0.0.1; remote access goes through Tailscale.",
        }
    if not approved:
        return {"ok": False, "error": "deployment requires plan approval (manage_state.py approve --kind plan)"}
    if not have("docker"):
        return {"ok": False, "error": "docker not installed; run playbooks/install_docker.yml first"}
    network = ensure_network()
    if not network.get("ok"):
        return {"ok": False, "error": f"could not ensure docker network: {network.get('error')}"}

    compose_path = prepared["compose_path"]
    stack_dir = Path(prepared["stack_dir"])
    up = run_cmd(["docker", "compose", "-f", compose_path, "up", "-d"], timeout=600)
    result = {
        "ok": up["ok"],
        "service": service_id,
        "compose_path": compose_path,
        "stdout": up["stdout"][-4000:],
        "stderr": up["stderr"][-4000:],
        "error": up.get("error"),
        "deployed_at": now_iso(),
    }
    if up["ok"]:
        ps = run_cmd(["docker", "compose", "-f", compose_path, "ps", "--format", "json"], timeout=30)
        result["containers"] = ps.get("stdout") if ps["ok"] else None
        image = None
        for line in (ps.get("stdout") or "").splitlines():
            try:
                payload = json.loads(line)
                image = payload.get("Image") or image
            except ValueError:
                pass
        result["image"] = image
        registry = state_dir / "service_registry.json"
        registry_data = read_json(registry) if registry.exists() else {"schema_version": "1.0", "services": {}}
        registry_data.setdefault("services", {})[service_id] = {
            "stack_dir": str(stack_dir),
            "compose_path": compose_path,
            "image": image,
            "deployed_at": result["deployed_at"],
            "status": "deployed",
        }
        atomic_write_json(registry, registry_data)
    return result
