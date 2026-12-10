# Supported Operating Systems

Scores and automation confidence come from `configs/os_profiles.yaml`. This page
tells the agent what it can actually automate and what stays manual.

Legend for `skill_adapter`:
- `ansible-native` — agent can converge the host end-to-end after install.
- `guided-and-scriptable` — UI steps required, but scripts can do the rest.
- `manual-guided` — vendor UI dominates; the agent produces instructions, not execution.

| System | Adapter | Agent can do | Agent cannot do |
| --- | --- | --- | --- |
| Debian 12/13 | ansible-native | Everything after first boot | BIOS, USB media, installer |
| Ubuntu Server LTS | ansible-native | Everything after first boot | BIOS, USB media, installer |
| OpenMediaVault 7 | guided-and-scriptable | Debian-level config, omv-extras Docker | OMV web UI share/pool creation |
| TrueNAS SCALE | manual-guided | Pre-install assessment, post-install shell work | Pool creation, app install via UI |
| Unraid 7 | manual-guided | Pre-install assessment, array planning | USB creation, license, array start |
| ZimaOS | manual-guided | Assessment only | Most configuration |

## Ubuntu / Debian (recommended for automation)

Rendered guides live in `configs/os_install_steps.yaml`; print one with
`python3 scripts/os_install_guide.py --os debian --device /dev/sdX --iso <iso>`.

1. Verify the host boots UEFI if possible; legacy BIOS still works but limits some options.
2. Write the ISO to USB (`dd`, Etcher, or `usb-creator`). The agent can prepare the command
   but the user must confirm the target device.
3. Install with:
   - Debian: no desktop, `standard system utilities` + `SSH server`.
   - Ubuntu Server: OpenSSH enabled, no snaps needed.
4. Assign a static lease (DHCP reservation preferred) or configure a static IP **after**
   confirming the address with the user (Level 2).
5. Install `ansible-core` on the control machine, add the host to `inventory.ini`, run
   `playbooks/prepare_system.yml --check` first.

Notes:
- Debian 12+ includes non-free firmware in the installer; older ISOs may need a second USB.
- Ubuntu's snap Docker is deliberately rejected by `install_docker.yml`.
- Ubuntu uses netplan; never hand-edit `/etc/network/interfaces` on Ubuntu.
- If the NIC is not detected during install, check `lspci` output recorded in
  `state/inventory.json` for the driver and look up the required firmware package.

## OpenMediaVault

- Based on Debian; SSH is available after enabling it in the UI.
- Storage pools/shares are created in the UI by the user; the agent supplies the plan
  (disk, filesystem, share name, permissions) and verifies the result over SSH.
- Docker comes from `omv-extras`, not the base install. Do not assume `docker` exists.
- SnapRAID + mergerfs is the mixed-size-drive path; OMV supports both via plugins.

## TrueNAS SCALE

- ZFS-first. RAM planning: ~1 GiB per TiB raw + base. The assessment enforces a floor.
- Apps moved to a Docker-based ix-applications system. Arbitrary Compose stacks are
  not the supported path — this is why the planner rejects SCALE when `mcp_runtime`
  or arbitrary Compose is requested.
- Pool creation is UI-only. The agent must verify via `zpool status` afterwards.
- RAIDZ vdevs cannot grow by one disk; plan vdev width up front.

## Unraid

- Boots from a dedicated USB flash drive; the license is bound to its GUID. Back it up.
- Array requires a parity drive assigned before the array starts.
- Mixed drive sizes are the point: data disks can differ in size; parity must be >= largest.
- No Compose plugin by default, though Community Applications provides one. Treat
  Compose support as optional and verify before relying on it.
- Paid, tiered by drive count; a 30-day trial exists. Never assume the user has a license.

## ZimaOS

- Consumer-oriented, USB-boot first. Generic-PC support is documented but less tested.
- Assessment may recommend it for novices wanting a minimal UI; automation confidence is low.

## Rejected as targets

- **Windows / macOS**: no supported path for ZFS/mdadm/parity, and the skill's tooling is Linux-first.
- **Proxmox VE** (not in catalog): valid homelab choice, but it changes the architecture
  (hypervisor-first). Add a profile before recommending it; do not improvise.
