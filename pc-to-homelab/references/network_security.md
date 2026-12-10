# Network and Remote Access Security

## Default posture

- **LAN-only by default.** Every rendered compose template binds published ports to
  `127.0.0.1` (or a user-supplied LAN IP), never `0.0.0.0`.
- **No router changes without approval.** The agent may read the gateway and DHCP state;
  it may not log into a router or change port forwards.
- **No public exposure.** Tailscale is the remote-access default; WireGuard is an option
  with the user's own key material.

## Ports that must never be public

`configs/risk_levels.yaml` lists forbidden public ports: 22, 139, 445, 2375, 2376, 5432,
6379, 9000, 9443. If a user asks to open one, explain why not and offer Tailscale.

## Link speed

- `1gbe` saturates around 110 MB/s; large photo libraries and backups feel slow.
- `2.5gbe` / `10gbe` need a matching switch and, for 10G, PCIe lanes and cabling.
- Verify with `ethtool eth0` (Linux) or the inventory's `link_speed_mbps`.
- Unknown speed usually means the link is down or the driver hides it — check the cable.

## Static IP

Prefer a DHCP reservation on the router over a static IP on the host (fewer failure modes).
If static is required:

1. Confirm gateway, DNS, subnet with the user.
2. On Ubuntu, render a netplan file; on Debian, `/etc/network/interfaces.d/`.
3. Level 2: show the diff, then `netplan apply` / `systemctl restart networking`.
4. Keep a second IP or serial console available; a bad netplan can drop SSH.

## SMB

- SMB3 minimum, encryption required, no guest, no anonymous write (see `templates/smb/`).
- Never expose 445 to the internet. Tailscale or a VPN is the remote path.
- Recycle bin enabled to reduce accidental deletion impact; it is not a backup.

## Tailscale

- Auth key with a tag (`tag:homelab`), preferably pre-authorized/ephemeral.
- `TS_STATE_DIR` must persist or the node re-registers under a new name.
- Do not enable Tailscale SSH or Funnel without explicit approval.
- Tailscale is not a firewall replacement; keep host firewalls enabled.

## Docker networking

- Databases and Redis have no host port mapping; they sit on the `homelab` network.
- Portainer mounts the Docker socket read-only; this is still root-equivalent control.
  Tell the user; keep 9443 on localhost/LAN.
- Avoid `network_mode: host` except for Tailscale (which requires it).

## Firewall baseline (after approval)

- Allow SSH only from the LAN (or Tailscale), SMB only from the LAN.
- Deny inbound by default. Do not open ports "just in case".
- Record the intended rules in the plan so a reboot does not silently change exposure.
