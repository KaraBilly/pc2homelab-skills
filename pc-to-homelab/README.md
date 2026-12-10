# PC-to-Homelab

用 AI Agent 把一台闲置普通 PC 变成完整家庭服务器（HomeLab/NAS）的技能。

- 只读硬件检测 → 系统选型评估 → 存储布局规划 → 分阶段部署 → 健康运维
- 支持 Debian / Ubuntu / OpenMediaVault / TrueNAS SCALE / Unraid / ZimaOS 评估
- Docker 应用目录：Immich、PostgreSQL、Redis、Portainer、Syncthing、Uptime Kuma、Tailscale、MCP 模板
- 安全优先：破坏性操作必须逐盘序列号确认，RAID 不冒充备份

## 快速开始

```bash
cd pc-to-homelab
./install.sh --target workbuddy --copy    # 或 claude / codebuddy / agents / codex / all
./install.sh --target workbuddy --verify
```

安装后对 Agent 说：

> 这台机器想改成家庭 NAS，主要存照片，能远程访问，帮我评估一下。

Agent 会执行只读检测并生成 `state/assessment.md` 和 `state/deployment_plan.yaml`，
等你审核后再进入部署阶段。

## 手动使用

```bash
python3 scripts/collect_system_info.py --state-dir state --summary
cp configs/requirements.example.yaml requirements.yaml   # 按实际需求修改
python3 scripts/generate_plan.py --state-dir state --requirements requirements.yaml
cat state/assessment.md

python3 scripts/manage_state.py --state-dir state bind-plan
python3 scripts/manage_state.py --state-dir state approve --kind plan
python3 scripts/manage_state.py --state-dir state status
```

## 需求

- Python 3.9+（仅标准库；有 PyYAML 时自动使用，没有也能运行）
- 目标机为 Linux；检测脚本在 macOS/容器里会标注 `not_applicable`，不会伪造数据
- 阶段 2+ 需要：`ansible-core >= 2.15`、`docker`、SSH 访问
- 可选：`smartmontools`、`dmidecode`、`ethtool`、`lm-sensors`（缺失会标 `unavailable`/`permission`）

## 安全模型

| Level | 自动 | 要求 |
| --- | --- | --- |
| 0 只读 | 是 | 无 |
| 1 低风险 | 是 | 展示将写入的文件 |
| 2 确认 | 否 | 用户明确同意 |
| 3 破坏性 | 否 | 单独确认 + 逐盘序列号 + 口令 `CONFIRM DESTRUCTIVE` |

详见 `references/risk_and_approval.md` 和 `references/storage_safety.md`。

## 阶段

| 阶段 | 内容 | 状态 |
| --- | --- | --- |
| Phase 1 | 检测、评估、计划（只读） | 完整实现 |
| Phase 2 | 系统安装指导、基础主机、存储、SMB、Docker | 脚本 + Ansible 实现，安装为人工门禁 |
| Phase 3 | Immich 等应用栈部署与验证 | Compose 模板 + 部署/校验脚本 |
| Phase 4 | 备份、监控、诊断、恢复 | restic 备份、健康检查、恢复演练 |

未在真实硬件上验证之前，不要声称"全自动安装"。安装介质制作与 BIOS 启动属于人工步骤。

## 测试

单元测试（无需 Docker，覆盖评估/规划/磁盘安全/审批门禁/CLI 回归）：

```bash
python3 -m unittest discover -s tests -p 'test_pc2homelab.py' -v
```

集成测试（需要 Docker；在 Debian 容器里以 root 和 uid 65534 各跑一遍完整流程，
镜像故意不装 PyYAML）：

```bash
tests/run_integration.sh            # 构建镜像 + 全部检查
tests/run_integration.sh --no-build # 复用已有镜像
tests/run_integration.sh --shell    # 进入容器排查
python3 -m unittest tests.integration.test_linux_container -v
```

集成检查覆盖：只读清单、六态证据、磁盘 data_risk 判定、计划生成与校验、
preflight 拒绝无目标、L2/L3 审批门禁、8 个 compose 模板渲染与 0600 权限、
端口只绑回环、health/backup/install-guide CLI，以及"以只读方式挂载时
整个 skill 目录哈希前后不变"。没有 Docker 时自动 skip；CI 用
`P2H_REQUIRE_DOCKER=1` 强制失败。

## 目录

```
SKILL.md             Agent 唯一入口
scripts/             检测、评估、计划、部署、健康检查（stdlib Python）
playbooks/           Ansible：主机、存储、共享、Docker、备份、监控
templates/           docker-compose、smb
configs/             OS/硬件/存储/服务/风险目录
references/          架构、系统支持、存储安全、网络安全、故障排查、Schema
tests/               unittest 用例 + integration/（Docker 容器集成测试）
state/               运行时状态（安装时清空，不入库）
```

## 兼容性

标准 Agent Skill 结构，不依赖任何模型专属工具。已验证的安装目标：
Claude Code (`~/.claude/skills`)、WorkBuddy (`~/.workbuddy/skills`)、
CodeBuddy (`~/.codebuddy/skills`)、共享 `~/.agents/skills`、Codex (`~/.codex/skills`)。
