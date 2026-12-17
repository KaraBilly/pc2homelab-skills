# PC-to-Homelab

用 AI Agent 把一台闲置普通 PC 变成完整家庭服务器（HomeLab/NAS）的技能。

- 只读硬件检测 → 系统选型评估 → 存储布局规划 → 分阶段部署 → 健康运维
- 支持 Debian / Ubuntu / OpenMediaVault / TrueNAS SCALE / Unraid / ZimaOS 评估
- Docker 应用目录：Immich、PostgreSQL、Redis、Portainer、Syncthing、Uptime Kuma、Tailscale、MCP 模板
- 安全优先：破坏性操作必须逐盘序列号确认，RAID 不冒充备份

## 快速开始

### 方式 A：npx（推荐）

```bash
npx pc-to-homelab --target claude --copy     # 或 workbuddy / codebuddy / agents / codex / all
npx pc-to-homelab --target claude --verify
```

`npx` 会把包装进临时目录再复制到运行时的 skills 目录，所以不需要 clone 仓库。
`--link` 在 npx 下不可用（缓存会被 npm 删除），需要链接到源码时请用方式 B。

### 方式 B：从仓库安装

```bash
git clone https://github.com/KaraBilly/pc2homelab-skills.git
cd pc2homelab-skills/pc-to-homelab
./install.sh --target workbuddy --copy    # 或 claude / codebuddy / agents / codex / all
./install.sh --target workbuddy --verify
```

### 方式 C：用 skills CLI 从仓库拉取

```bash
npx skills@1.11.0 add KaraBilly/pc2homelab-skills --skill pc-to-homelab \
  -g -a claude-code --copy -y
```

装完补一条 Ansible 集合（三种方式都需要）：

```bash
ansible-galaxy collection install -r <skills-dir>/pc-to-homelab/requirements.yml
```

安装后对 Agent 说：

> 这台机器想改成家庭 NAS，主要存照片，能远程访问，帮我评估一下。

Agent 会执行只读检测并生成 `state/assessment.md` 和 `state/deployment_plan.yaml`，
等你审核后再进入部署阶段。

## 在 Agent 里怎么用

装好之后不需要你记命令——**用自然语言提需求，Agent 自己去读 `SKILL.md` 并调用脚本**。
下面说明它的行为边界，方便你判断它该做什么、不该做什么。

### 它会在哪台机器上做事

检测必须在**目标主机**（那台要改成 NAS 的 PC）上运行。在 Mac/Windows/容器里跑出来的
磁盘列表不是目标硬件的磁盘列表，脚本会把它标成 `not_applicable` 而不是编造数据。
所以典型用法是：在那台 PC 上装好 skill（或用 SSH 登进去让 Agent 在那边跑）。

### 标准对话流程

| 你的话 | Agent 会做什么 | 你得到什么 |
| --- | --- | --- |
| 「评估一下这台机器能改造成什么」 | Phase 0 问 3–4 个问题（用途/现有数据/操作偏好/愿不愿意加硬件），然后只读检测 | `state/assessment.md`：推荐系统、理由、存储布局、容量、风险、功耗 |
| 「帮我规划硬盘」 | 读磁盘清单，按 `data_risk` 过滤，不会格式化任何盘 | 存储方案 + 候选盘列表（`candidate_disk_targets`） |
| 「就按这个方案来」 | 落盘确认目标盘 → 重新生成 digest → 记录计划审批 | 计划进入已批准状态，可开始 Phase 2 |
| 「装系统」 | 给出介质制作、BIOS 启动项、安装器选项的分步说明 | 你手动装完，SSH 回去继续 |
| 「部署 Immich」 | 校验计划已批准 → 渲染 compose → 展示 → 部署 → 健康检查 | 运行中的相册服务 |
| 「检查一下 NAS」 | 只读健康报告，按 `warnings`/`overall` 汇报 | 主机/磁盘/容器/备份状态 |
| 「硬盘健康吗」 | 读 SMART；`permission` 会说需要 sudo，`unavailable` 会说要装 smartmontools | 每块盘的健康结论 |

### 它不会做什么

这些是 `SKILL.md` 里写死的红线，不是建议：

- 不会自动格式化硬盘。格式化必须逐盘给序列号，并由你输入确认口令 `CONFIRM DESTRUCTIVE`。
- 不会把检测不到当成「设备不存在」。缺失数据一律标成 `unknown`/`permission`/`unavailable`，先问你或继续查。
- 不会用 `/dev/sdX` 判断盘的身份，只用 型号+序列号+容量+WWN 交叉确认。
- 不会把 RAID 说成备份，也不会未经确认就动路由、防火墙或公网端口。
- 不会因为一个应用失败就重装系统，只回退那一步。

### 审批是怎么走的

计划里每一步都标了风险级别，Agent 必须按级别走：

| 级别 | 例子 | 需要你做什么 |
| --- | --- | --- |
| 0 只读 | 检测硬件、生成报告 | 什么都不用做 |
| 1 低风险 | 写配置文件 | Agent 先告诉你写哪些文件 |
| 2 需确认 | 装软件包、改网络配置 | 你明确同意后它才执行 |
| 3 破坏性 | 分区、格式化、建 RAID | 单独确认一次 + 逐盘序列号 + 口令 |

审批是绑在**计划内容**上的（sha256 digest）。如果计划被重新生成或改动过，之前的批准自动失效，
Agent 必须重新问你——包括它自己改的也不行。

### 进度从哪看

进度只认 `state/` 里的结构化文件，不认对话历史。所以换个会话继续也没问题。
下面的命令要在**技能目录内**执行（装好后通常是 `~/.claude/skills/pc-to-homelab`）：

```bash
cd ~/.claude/skills/pc-to-homelab        # 换成你实际安装的位置
python3 scripts/manage_state.py --state-dir state status
```

如果 Agent 说找不到状态，多半是 state 目录不同：解析顺序是 `--state-dir` →
`P2H_STATE_DIR` → `<skill>/state` → `./.p2h-state` → `~/.local/state/pc-to-homelab`。

### 换一个 Agent 也能用

`SKILL.md` 是唯一入口，不依赖任何 Claude 专属工具。Claude Code、WorkBuddy、CodeBuddy、
Codex 等都读同一份技能目录；具体装到哪个目录见上面的快速开始。

## 手动使用

不想让 Agent 介入时，自己跑同一套脚本。命令在**技能目录内**执行：

```bash
cd ~/.claude/skills/pc-to-homelab        # 换成你实际安装的位置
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
- 用 npx 安装时需要 Node.js 18+；直接跑 `install.sh` 不需要 Node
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
pc-to-homelab/       技能本体（npm 包，也是要装到 skills 目录的内容）
  SKILL.md           Agent 唯一入口
  scripts/           检测、评估、计划、部署、健康检查（stdlib Python）
  playbooks/         Ansible：主机、存储、共享、Docker、备份、监控
  templates/         docker-compose、smb
  configs/           OS/硬件/存储/服务/风险目录
  references/        架构、系统支持、存储安全、网络安全、故障排查、Schema
  tests/             unittest 用例 + integration/（Docker 容器集成测试）
  state/             运行时状态（安装时清空，不入库）
  bin/               npm 入口（npx pc-to-homelab）
PRD.md               需求文档（Phase 1–4）
acceptance-report.html  验收报告
```

`pc-to-homelab/README.md` 是本文件的副本：npm 发布时必须有一份 README 在包内，
而软链接到包外会被 npm 丢弃。两份内容由 `bin/check-package.js` 校验一致。

## 兼容性

标准 Agent Skill 结构，不依赖任何模型专属工具。已验证的安装目标：
Claude Code (`~/.claude/skills`)、WorkBuddy (`~/.workbuddy/skills`)、
CodeBuddy (`~/.codebuddy/skills`)、共享 `~/.agents/skills`、Codex (`~/.codex/skills`)。
