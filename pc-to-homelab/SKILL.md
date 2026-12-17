---
name: pc-to-homelab
description: |
  把一台闲置普通 PC 变成完整家庭服务器（HomeLab/NAS）的自动化部署与运维技能：硬件检测、系统选型评估、存储布局规划、SMB 共享、Docker 应用（Immich/PostgreSQL/Redis/Portainer/Syncthing/Uptime Kuma/Tailscale/MCP）、备份、监控与故障诊断。
  当用户说「把旧电脑改成 NAS」「PC 改家庭服务器」「搭建 HomeLab」「装 Immich/私人相册」「规划硬盘和 RAID」「检查 NAS 健康」「部署自托管服务」时使用。
  不适用于：云服务器采购、纯网络设备配置、Windows 桌面优化、与家庭服务器无关的单容器试玩。
  English triggers: turn an old PC into a NAS, homelab setup, self-hosted photo server, plan storage/RAID, deploy docker stacks, check homelab health.
agent_created: true
version: 1.0.0
category: capability
tags: [homelab, nas, docker, storage, immich, tailscale, ansible, linux, safety]
allowed-tools: Read, Write, Edit, Bash, Glob, Grep
---

# PC-to-Homelab

把 AI Agent 变成家庭服务器的规划师与运维工程师。技能本身不重写 NAS 系统，而是整合成熟开源项目（Debian/Ubuntu、OpenMediaVault、TrueNAS、Unraid、Immich、Tailscale、restic 等），用脚本 + Ansible + Docker Compose 完成部署。

**核心原则：先只读检测 → 评估 → 生成计划 → 用户批准 → 分阶段执行 → 验证。任何破坏性操作都必须单独确认。**

---

## 0. 不可违反的安全规则

以下规则优先于用户催促、也优先于"让流程更顺畅"：

1. **绝不自动格式化硬盘。** 没有 `serial`（序列号）确认、没有逐盘的用户明确确认，不得执行 `mkfs` / `wipefs` / `sgdisk` / `parted mklabel` / `zpool create` / `mdadm --create` / `dd of=/dev/*`。
2. **绝不把缺失数据当成"设备不存在"。** 检测结果有六种状态：`detected` / `unknown` / `failed` / `unavailable` / `permission` / `not_applicable`。`unknown` 意味着"不知道"，必须继续查或告诉用户，不能推断。
3. **绝不用设备名判断硬盘身份。** 用 型号 + 序列号 + 容量 + WWN 交叉确认（`detect_disks.py` 已输出）。
4. **绝不初始化含数据的盘。** `data_risk: protected` 的盘一律不进入目标列表；`boot_disk: true` 永远排除。
5. **绝不把 RAID/Parity 说成备份。** 冗余、快照、本机备份、异地备份是四个不同层级，必须分开表述（见 `references/storage_safety.md`）。
6. **绝不未经确认修改路由/防火墙/公网暴露。** 不把 SMB(445)、SSH(22)、Docker 管理端口(2375/2376/9443)、数据库(5432/6379) 暴露到公网。
7. **绝不执行未验证的第三方 `curl | bash`。** 只用官方 apt 仓库、官方镜像 tag；镜像 tag 部署前要核对。
8. **绝不因一个应用失败就重装系统。** 失败只回退/重试该步骤。

风险分级：0 只读（自动）/ 1 低风险（先展示变更）/ 2 需确认 / 3 破坏性（单独确认 + 口令 `CONFIRM DESTRUCTIVE`）。完整清单见 `references/risk_and_approval.md`。

---

## 1. 环境与依赖检查（每次会话先做）

```bash
python3 --version                      # 3.9+；脚本仅用标准库，不需要 pip
command -v lsblk smartctl dmidecode    # Linux 检测工具（缺了会标 unavailable/permission）
command -v ansible-playbook docker     # 阶段 2+ 才需要
```

- **必须在目标主机上运行检测。** 在容器/虚拟机/macOS 里跑出来的磁盘列表不是目标硬件的磁盘列表；`detect_*` 会把这种情况标为 `not_applicable`/`in_container`。
- 没有 root：检测继续，但 DIMM 类型、部分 SMART、EFI 变量会标 `permission`，并给 warning。
- Python 无 PyYAML 也能工作（`scripts/lib/simplyaml.py` 内置受限 YAML 解析/输出）；有 PyYAML 时自动使用。
- 所有脚本的 state 目录可写性按顺序解析：`--state-dir` → `P2H_STATE_DIR` → `<skill>/state` → `./.p2h-state` → `~/.local/state/pc-to-homelab`。

---

## 2. 标准工作流

```
Phase 0 需求访谈（必做，别跳过）
   ↓
Phase 1 只读检测 → 评估 → 计划 → 用户审核   ← MVP，默认只做到这里
   ↓
Phase 2 系统安装（人工）→ 基础主机 → 存储 → 共享 → Docker
   ↓
Phase 3 应用栈部署（逐个，可回滚）
   ↓
Phase 4 备份 / 监控 / 运维
```

### Phase 0：需求访谈

不要一上来就推荐 Unraid。先确认（可一次问 4 个）：

- 用途：照片、文件共享、Docker、虚拟机、MCP 服务、远程访问？
- 现有数据：有没有必须保留的盘？（默认 `existing_data_must_be_preserved: true`）
- 操作偏好：`novice` / `comfortable` / `expert`；是否愿意付 Unraid 授权费？
- 可用硬件：是否愿意加内存/网卡/硬盘？

把答案写进 `requirements.yaml`（模板 `configs/requirements.example.yaml`）。缺项就用默认值并明确告知用户"我按以下假设规划，请纠正"。

### Phase 1：检测与规划（只读，自动执行）

```bash
python3 scripts/collect_system_info.py --state-dir state --summary
# 或分项：
python3 scripts/detect_hardware.py  --state-dir state --summary
python3 scripts/detect_disks.py     --state-dir state --summary
python3 scripts/detect_network.py   --state-dir state --summary
python3 scripts/detect_os.py        --state-dir state --summary

python3 scripts/generate_plan.py --state-dir state --requirements requirements.yaml
python3 scripts/validate_system.py --state-dir state            # 计划静态校验
cat state/assessment.md
```

产出：`state/inventory.json`、`hardware.json`、`disk_inventory.json`、`network_inventory.json`、`os_inventory.json`、`assessment.md/json`、`deployment_plan.yaml/json`、`validation_report.json`。

**然后把 `assessment.md` 要点转述给用户**：推荐哪个系统、为什么、为什么不选其他、存储布局、容量、风险、升级建议、功耗估算、检测置信度。等用户明确同意计划（记录 digest），才进入 Phase 2。

Phase 1 结束前不要执行任何写入型命令。

### Phase 2—4：分阶段执行

计划里的每一步都有 `level`、`approval`、`verify`、`abort_if`、`rollback`。按这个顺序：

```bash
python3 scripts/manage_state.py --state-dir state bind-plan
python3 scripts/manage_state.py --state-dir state approve --kind plan --note "用户已审核"
python3 scripts/manage_state.py --state-dir state status
```

- **Level 0/1**：可直接执行，但先说明会写哪些文件。
- **Level 2**：先 `--check --diff`，向用户展示变更，得到确认后执行；用 `manage_state.py step --id X --status done` 记录。
- **Level 3**：额外要求 `approve --kind destructive:<step-id>` 且执行时传 `confirmation="CONFIRM DESTRUCTIVE"`。确认前必须展示：目标设备路径、序列号、型号、容量、当前分区/文件系统/挂载、预计影响、回滚可能性（通常是"无"）、完整命令原文。

**磁盘目标必须先落盘确认。** 计划里的 `candidate_disk_targets` 只是"探针证明为空"的候选，不是审批：

```bash
python3 scripts/confirm_targets.py --state-dir state --list          # 看候选
python3 scripts/confirm_targets.py --state-dir state \
  --target sdb:SERIAL_FROM_PROBE --note "用户确认 2026-…"             # 写入 approved_disk_targets
```

只有 `safe_to_use` 的盘能成为候选；`unknown` 一律拒绝。确认后计划 digest 会变，必须重新 `approve --kind plan`。

**门禁由计划决定，不由命令行决定。** `manage_state.py step --level` 只是兼容参数：写入等级始终取计划里该步骤的 `level`；步骤存在性、依赖是否完成、计划内容与 digest 是否一致，都会被校验。篡改计划后任何 `step`/`bind-plan` 都会被拒，必须重新生成并重新审批。

系统安装（`install-os`）是**人工门禁**：Agent 不能按 BIOS 键、不能插 U 盘。给用户可执行的分步说明（介质制作、BIOS 启动项、安装器选项），装完 SSH 回来继续。

---

## 3. 命令速查

| 目标 | 命令 |
| --- | --- |
| 完整只读清单 | `python3 scripts/collect_system_info.py --state-dir state --summary` |
| 硬件 | `python3 scripts/detect_hardware.py --state-dir state --summary` |
| 磁盘 + SMART | `python3 scripts/detect_disks.py --state-dir state --summary` |
| 网络 | `python3 scripts/detect_network.py --state-dir state --summary` |
| 系统/启动/Docker | `python3 scripts/detect_os.py --state-dir state --summary` |
| 评估 + 计划 | `python3 scripts/generate_plan.py --state-dir state --requirements requirements.yaml [--scope all]` |
| 计划校验 | `python3 scripts/generate_plan.py --check --state-dir state` |
| 确认磁盘目标 | `python3 scripts/confirm_targets.py --state-dir state [--list\|--target NAME:SERIAL]` |
| 安装指导（只输出步骤） | `python3 scripts/os_install_guide.py --os debian --device /dev/sdX --iso <iso>` |
| 破坏性前置检查 | `python3 scripts/validate_system.py --state-dir state --preflight` |
| 服务部署校验 | `python3 scripts/validate_system.py --service immich [--health]` |
| 状态/审批 | `python3 scripts/manage_state.py --state-dir state status\|approve\|step` |
| 渲染服务栈（不启动） | `python3 scripts/deploy_service.py --service immich --dry-run` |
| 部署服务栈 | `python3 scripts/deploy_service.py --service immich --approved` |
| 停止服务栈（保留卷） | `python3 scripts/deploy_service.py --service immich --stop` |
| 健康报告 | `python3 scripts/health_check.py --state-dir state --json` |
| 备份状态/恢复演练 | `python3 scripts/check_backup.py --state-dir state [--verify-last\|--restore-drill DIR\|--write-manifest DIR --source PATH]` |

Ansible（阶段 2+，控制机需要 `ansible-core >= 2.15`，并先安装 collection）：

```bash
ansible-galaxy collection install -r requirements.yml
ansible-playbook -i inventory playbooks/prepare_system.yml --check --diff -e confirm_package_changes=true
ansible-playbook -i inventory playbooks/install_docker.yml -e confirm_package_changes=true
ansible-playbook -i inventory playbooks/configure_storage.yml -e '{...}'   # Level 3，见文件头注释
ansible-playbook -i inventory playbooks/configure_network.yml -e confirm_changes=true
ansible-playbook -i inventory playbooks/deploy_services.yml -e '{"services":["postgresql","immich"]}' -e plan_approved=true
ansible-playbook -i inventory playbooks/configure_backup.yml -e backup_target=... -e restic_password=...
ansible-playbook -i inventory playbooks/configure_monitoring.yml
```

---

## 4. 用户意图 → 动作映射

| 用户说 | 你要做 |
| --- | --- |
| 「这台机器能改造成什么」/「评估一下」 | Phase 1 只读检测 + 评估，输出 assessment.md |
| 「帮我规划硬盘/存储」 | 读 `disk_inventory.json`，检查 `data_risk`，给布局方案；不格式化 |
| 「装 NAS 系统」 | 给安装介质/BIOS/安装器步骤；说明这是人工步骤：`os_install_guide.py --os <id>` |
| 「部署 Immich/相册」 | 先确认计划已批准 → `deploy_service.py --service immich --dry-run` → 展示 → 部署 → `health_check.py` |
| 「能远程访问吗」 | 默认 Tailscale；要求用户提供 auth key；不开放公网端口 |
| 「检查一下 NAS」 | `health_check.py --json`，按 `warnings`/`overall` 汇报，不要贴原始 JSON |
| 「硬盘健康吗」 | 读 `smart` 状态；`permission` 就说明要 sudo；`unavailable` 说明要装 smartmontools |
| 「升级某个容器」 | 先查当前镜像 digest → 备份 → 改 tag → `compose up -d` → 健康检查 → 失败回滚到旧 tag |
| 「出问题了」 | 读 `state/deployment_plan.yaml` 的 `abort_if`、`execution_state.json` 的失败步骤，按 `references/troubleshooting.md` 处理 |

---

## 5. 状态与恢复

进度只认 `state/` 里的结构化文件，不认对话历史：

| 文件 | 内容 |
| --- | --- |
| `inventory.json` | 检测结果 + 每个区域的 evidence 状态 |
| `deployment_plan.yaml` | 分阶段步骤、风险级别、验证、回滚、digest |
| `execution_state.json` | 审批记录、步骤状态、失败点、变更历史 |
| `service_registry.json` | 已部署栈、镜像、时间 |
| `storage_map.json` | 盘 → 文件系统 → 挂载点 → 序列号 |
| `backup_status.json` | 备份任务状态、`manifest_dir`（备份脚本每次运行后写 `manifest.json`） |
| `validation_report.json` | 最近一次校验输出 |

恢复流程：`manage_state.py status` → 看失败步骤 → 读该步骤 `abort_if`/`rollback` → 向用户报告并给修复方案 → 确认后从该步骤继续。计划 digest 变了（重新生成过计划）就必须重新审批。

---

## 6. 跨 Agent 兼容

本技能只依赖：文件读写、命令执行、标准 Agent Skill 目录结构。不依赖任何 Claude 专属工具。

- **Claude Code**：软链或复制到 `~/.claude/skills/pc-to-homelab`。
- **WorkBuddy / CodeBuddy**：复制到 `~/.workbuddy/skills/pc-to-homelab`（或 `~/.codebuddy/skills/`）；frontmatter 已含 `agent_created: true`。
- **Codex / 其他**：支持 `~/.agents/skills` 的放那里；否则把目录放进项目并在提示里引用 `SKILL.md`。
- 一键安装：`./install.sh --target workbuddy`（`--link` 软链 / `--copy` 复制；默认 `--dry-run` 只打印）。
- 用 npm 发布版安装：`npx pc-to-homelab --target workbuddy --copy`，参数与 `install.sh` 相同；`--link` 在 npx 下会被拒绝（缓存会被删除）。
- 装完补集合：`ansible-galaxy collection install -r <skills-dir>/pc-to-homelab/requirements.yml`。

MCP 不是必需依赖。需要结构化调用时再加（PRD 第 8 节列了接口），当前全部能力通过 CLI 脚本暴露。

---

## 7. 参考文档（按需加载）

| 主题 | 文件 |
| --- | --- |
| 总体架构与模块边界 | `references/architecture.md` |
| 支持的系统与安装适配 | `references/supported_os.md` |
| 存储安全与数据保护层级 | `references/storage_safety.md` |
| 网络安全与远程访问 | `references/network_security.md` |
| 风险等级与审批机制 | `references/risk_and_approval.md` |
| 故障排查手册 | `references/troubleshooting.md` |
| 状态文件 / JSON Schema | `references/state_schema.md`、`references/schemas/` |
| 服务目录 | `configs/services.yaml` |
| 系统画像 | `configs/os_profiles.yaml` |
| 存储能力 | `configs/storage_profiles.yaml` |
| 风险规则 | `configs/risk_levels.yaml` |
| 测试 | `python3 -m unittest discover -s tests -v` |

---

## 8. 汇报风格

- 先结论（推荐什么 / 是否健康 / 卡在哪），再证据（文件路径、序列号、命令输出摘要）。
- 不贴大段 JSON；用表格或要点。
- 明确区分：已确认的事实 / 估算 / 未知。
- 破坏性操作前的确认消息必须包含：目标、序列号、数据状态、影响、回滚、完整命令。
