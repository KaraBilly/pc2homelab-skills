# PC-to-Homelab
## AI Agent 驱动的家庭服务器自动化部署与运维系统

## 1. 项目目标

开发一个面向 AI Coding Agent 的通用 Skill，名称为 `PC-to-Homelab`。

目标是让用户通过自然语言指令，将一台闲置的普通 PC 自动改造成完整的家庭服务器（HomeLab）。

用户不需要手动研究 NAS 系统、Docker、网络、存储和各种自托管应用。

AI Agent 负责理解需求、检测硬件、设计架构、生成部署计划、执行安装、验证结果和后续运维。

该项目不是重新开发 NAS 操作系统，而是通过整合成熟的开源项目，实现自动化部署和管理。

### 核心目标

1. 普通 PC 自动检测与硬件评估。
2. 自动选择适合的 NAS / HomeLab 操作系统。
3. 自动生成系统安装和硬件改造方案。
4. 自动规划硬盘、存储池、文件系统和数据保护策略。
5. 自动配置 NAS 文件共享和用户权限。
6. 自动部署 Docker 和自托管应用。
7. 自动配置远程访问和家庭网络。
8. 自动配置监控、备份和安全机制。
9. 支持后续持续运维和故障诊断。

### 目标用户场景

用户提供一台闲置 PC：

- CPU：Intel i7
- 内存：64GB+
- 硬盘：2 块
- 网络：未知
- 运行方式：7×24 小时

用户希望将其改造成：

- 家庭 NAS
- 私有照片管理系统
- Docker 服务器
- MCP 服务运行环境
- 远程文件访问服务器
- 家庭自托管服务平台

最终通过 AI Agent 完成整个过程。

---

## 2. 总体架构

采用分层架构：

```text
PC-to-Homelab
│
├── SKILL.md
│   └── AI Agent 主入口和执行规范
│
├── Core Engine
│   ├── Hardware Detection
│   ├── System Assessment
│   ├── Architecture Planner
│   ├── Storage Planner
│   ├── Network Planner
│   ├── Deployment Planner
│   └── Validation Engine
│
├── Execution Layer
│   ├── Python
│   ├── Bash
│   ├── Ansible
│   ├── Docker Compose
│   └── SSH
│
├── OS Integration
│   ├── Unraid
│   ├── OpenMediaVault
│   ├── TrueNAS
│   ├── ZimaOS
│   └── Debian / Ubuntu
│
├── Service Templates
│   ├── Immich
│   ├── PostgreSQL
│   ├── Redis
│   ├── Portainer
│   ├── Tailscale
│   ├── Syncthing
│   ├── Uptime Kuma
│   └── MCP Services
│
└── Operations
    ├── Health Monitoring
    ├── Backup Management
    ├── Update Management
    ├── Log Analysis
    └── Troubleshooting
```

核心原则：

- Skill 负责指导 AI Agent。
- Python 负责硬件检测、数据收集和结构化分析。
- Ansible 负责系统配置和自动化部署。
- Docker Compose 负责容器应用部署。
- Bash 负责系统级命令。
- AI Agent 负责决策、计划、执行协调和异常处理。

不要将所有逻辑写进一个巨大的 SKILL.md。

---

## 3. Skill 设计

采用标准 Agent Skill 目录结构：

```text
pc-to-homelab/
│
├── SKILL.md
│
├── scripts/
│   ├── detect_hardware.py
│   ├── detect_disks.py
│   ├── detect_network.py
│   ├── detect_os.py
│   ├── collect_system_info.py
│   ├── generate_plan.py
│   ├── validate_system.py
│   └── health_check.py
│
├── modules/
│   ├── hardware/
│   ├── storage/
│   ├── network/
│   ├── operating_system/
│   ├── docker/
│   ├── backup/
│   └── monitoring/
│
├── playbooks/
│   ├── prepare_system.yml
│   ├── configure_storage.yml
│   ├── configure_network.yml
│   ├── install_docker.yml
│   ├── deploy_services.yml
│   ├── configure_backup.yml
│   └── configure_monitoring.yml
│
├── templates/
│   ├── docker-compose/
│   ├── smb/
│   ├── backup/
│   └── monitoring/
│
├── configs/
│   ├── services.yaml
│   ├── hardware_profiles.yaml
│   ├── os_profiles.yaml
│   └── storage_profiles.yaml
│
├── references/
│   ├── architecture.md
│   ├── supported_os.md
│   ├── storage_safety.md
│   ├── network_security.md
│   └── troubleshooting.md
│
└── state/
    ├── inventory.json
    ├── deployment_plan.yaml
    ├── execution_state.json
    └── validation_report.json
```

目录应遵循 Claude Code Skill 的标准规范，SKILL.md 作为唯一主要入口。

---

## 4. 核心功能模块

### Module 1：Hardware Detection

自动收集电脑硬件信息。

检测内容：

- CPU 型号、代数、核心数、线程数。
- 内存容量、类型和插槽使用情况。
- 主板型号、BIOS 版本。
- 硬盘型号、容量、序列号、接口类型。
- SMART 健康状态。
- SATA / NVMe 控制器。
- 网卡型号、速率、驱动。
- GPU 型号。
- USB 设备。
- 当前系统。
- 当前系统盘和启动方式。
- 当前 CPU、内存和磁盘功耗（硬件支持时）。

Linux 检测工具优先使用：

- lscpu
- lsblk
- smartctl
- lspci
- lsusb
- dmidecode
- ip
- ethtool
- free
- sensors

输出统一 JSON：

```json
{
  "cpu": {
    "model": "Intel Core i7",
    "cores": 8,
    "threads": 16
  },
  "memory": {
    "total_gb": 64
  },
  "disks": [],
  "network": [],
  "gpu": [],
  "os": {},
  "power": {}
}
```

必须区分未知、检测失败和设备不存在，不允许将缺失信息当成不存在。

### Module 2：System Assessment

根据硬件和用户需求，评估适合的 HomeLab 方案。

支持系统：

| 系统 | 定位 |
|---|---|
| Unraid | NAS + Docker + 虚拟机 |
| OpenMediaVault | 轻量 NAS |
| TrueNAS | ZFS 存储 |
| ZimaOS | 简易 NAS + 应用管理 |
| Debian / Ubuntu | 通用 Linux HomeLab |

评估因素：

- CPU 性能。
- 内存容量。
- 硬盘数量和容量。
- 网卡速度。
- ZFS 内存需求。
- Docker 使用需求。
- 虚拟机需求。
- 用户操作复杂度。
- 授权成本。
- 7×24 小时运行功耗。
- 后续硬件扩展空间。

输出：

1. 推荐操作系统。
2. 推荐理由。
3. 不推荐其他系统的原因。
4. 硬件升级建议。
5. 预计成本。
6. 可能的兼容性风险。

不要默认选择 Unraid，应根据实际需求和硬件评估决定。

### Module 3：Architecture Planner

自动生成整体家庭服务器架构。

例如：

```text
HomeLab
│
├── Storage
│   ├── Documents
│   ├── Photos
│   ├── Videos
│   ├── Backups
│   └── Shared
│
├── Applications
│   ├── Immich
│   ├── PostgreSQL
│   ├── Redis
│   ├── Portainer
│   ├── Syncthing
│   └── MCP Services
│
├── Network
│   ├── Tailscale
│   ├── SMB
│   └── DNS
│
├── Monitoring
│   ├── Uptime Kuma
│   ├── SMART Monitoring
│   └── Resource Monitoring
│
└── Backup
    ├── Database Backup
    ├── Application Backup
    └── Offsite Backup
```

架构应支持用户自定义应用和后续扩展。

### Module 4：Storage Planner

这是最高优先级的安全模块。

功能：

- 自动识别所有磁盘。
- 检查已有分区和文件系统。
- 检查 SMART 状态。
- 识别系统盘。
- 识别已有数据盘。
- 规划数据盘、Parity、镜像池和缓存池。
- 规划共享目录。
- 规划文件系统。
- 计算可用容量。
- 生成备份策略。

支持：

- ext4
- XFS
- Btrfs
- ZFS
- Unraid Array

必须遵守：

1. 不得默认格式化硬盘。
2. 不得仅通过设备名判断硬盘身份。
3. 必须结合型号、序列号、容量确认设备。
4. 不得将包含现有数据的硬盘自动初始化。
5. 不得将 RAID 或 Parity 描述为完整备份。
6. 所有破坏性操作必须提供执行计划。
7. 必须得到用户明确确认后才能执行。

### Module 5：OS Installation

提供不同操作系统的安装适配器。

安装流程：

1. 检查当前系统。
2. 检查目标硬件兼容性。
3. 生成安装方案。
4. 生成安装介质制作步骤。
5. 检查 BIOS 启动配置。
6. 安装目标系统。
7. 重启。
8. 验证系统启动。
9. 继续执行配置。

裸机安装不能假设 AI Agent 可以直接控制 BIOS。

如果需要 USB 启动或物理操作，应向用户提供明确步骤。

Unraid 等系统的授权、启动盘要求和存储布局，应按各自官方文档实现。

### Module 6：NAS Configuration

自动完成：

- 创建用户。
- 创建共享目录。
- 配置 SMB。
- 配置 NFS（可选）。
- 配置用户权限。
- 配置磁盘挂载。
- 配置存储池。
- 配置快照（文件系统支持时）。
- 配置网络访问。

默认禁止匿名写入。

### Module 7：Docker Deployment

通过 Docker Compose 部署应用。

第一批支持服务：

| 服务 | 用途 | 优先级 |
|---|---|---|
| Immich | 照片自动备份 | P0 |
| PostgreSQL | 数据库 | P0 |
| Tailscale | 远程访问 | P0 |
| Portainer | Docker 管理 | P1 |
| Syncthing | 文件同步 | P1 |
| Uptime Kuma | 服务监控 | P1 |
| Redis | 缓存 | 按应用需求 |
| MCP Services | AI 服务 | P1 |

要求：

- 每个应用使用独立 Compose 文件或 Stack。
- 数据目录统一管理。
- 配置文件和数据库必须持久化。
- 使用环境变量和 Secret 管理凭据。
- 配置健康检查。
- 配置重启策略。
- 支持单独更新、停止和回滚。
- 部署前检查端口冲突。
- 记录应用版本和镜像来源。

### Module 8：Network & Remote Access

自动检测网络环境并生成配置。

支持：

- DHCP。
- 静态 IP。
- DNS。
- SMB 局域网访问。
- 2.5GbE / 10GbE。
- Tailscale。
- 可选 WireGuard。
- 可选反向代理。

远程访问默认采用 Tailscale。

禁止未经确认直接修改路由器配置或暴露公网服务。

禁止直接将 SMB、SSH、Docker 管理端口暴露到公网。

### Module 9：Backup & Security

自动规划：

- 系统配置备份。
- Docker Compose 备份。
- 数据库定时备份。
- Immich 数据备份。
- 文件快照。
- 异地备份。
- 磁盘 SMART 监控。
- 容器健康监控。
- 系统更新策略。

必须明确区分：

- RAID 冗余。
- 文件系统快照。
- 本机备份。
- 异地备份。

建议采用 3-2-1 备份原则。

### Module 10：Monitoring & Maintenance

支持自然语言维护指令：

- 检查 NAS 是否正常。
- 检查硬盘健康状态。
- 检查 Docker 容器状态。
- 查看 CPU 和内存使用率。
- 查看磁盘容量。
- 检查备份是否成功。
- 检查网络连接。
- 分析系统日志。
- 更新指定容器。
- 重启指定服务。

输出统一健康报告。

---

## 5. Agent 工作流程

采用 Plan → Approve → Execute → Validate 模式。

```text
用户提出需求
      │
      ▼
硬件检测
      │
      ▼
系统评估
      │
      ▼
生成 HomeLab 架构
      │
      ▼
生成部署计划
      │
      ▼
用户审核
      │
      ▼
分阶段执行
      │
      ▼
验证执行结果
      │
      ▼
更新部署状态
      │
      ▼
生成最终报告
```

每一个阶段必须支持中断和恢复。

执行失败时：

1. 记录失败步骤。
2. 保存日志。
3. 分析失败原因。
4. 评估是否可以安全重试。
5. 提供修复计划。
6. 经用户确认后恢复执行。

不要因为一个应用部署失败而重新安装整个系统。

---

## 6. 安全与权限设计

必须实现分级执行权限。

### Level 0：只读

允许：

- 检测硬件。
- 读取磁盘信息。
- 查看系统状态。
- 查看网络状态。
- 查看 Docker 状态。

默认自动执行。

### Level 1：低风险配置

允许：

- 生成配置文件。
- 创建非关键目录。
- 部署普通 Docker 服务。
- 查看日志。
- 执行健康检查。

执行前展示变更内容。

### Level 2：需要确认

包括：

- 修改网络配置。
- 修改用户权限。
- 安装系统组件。
- 修改防火墙。
- 更新核心服务。
- 修改存储配置。

必须获得用户确认。

### Level 3：高风险操作

包括：

- 格式化磁盘。
- 删除分区。
- 初始化存储池。
- 重装操作系统。
- 删除数据。
- 修改引导配置。
- 重建 RAID / ZFS。

必须展示：

1. 目标设备。
2. 设备序列号。
3. 当前数据状态。
4. 预计影响。
5. 回滚可能性。
6. 明确的执行命令。

必须单独获得用户明确确认。

不得允许 Skill 在无确认状态下执行任何 Level 3 操作。

---

## 7. 状态管理

不能只依靠 Agent 对话历史记录部署进度。

使用结构化状态文件：

```text
state/
├── inventory.json
├── deployment_plan.yaml
├── execution_state.json
├── service_registry.json
├── storage_map.json
├── backup_status.json
└── validation_report.json
```

每次执行后更新状态。

支持：

- 中断恢复。
- 重复执行。
- 幂等配置。
- 变更追踪。
- 历史部署记录。
- 多机器管理。

---

## 8. 多 Agent / 多 Coding Agent 兼容性

第一阶段不需要复杂的多 Agent 架构。

采用标准 Agent Skill + 外部脚本 + Ansible 的方式。

目标兼容：

- Claude Code
- Codex
- WorkBuddy
- 其他支持标准 Agent Skills 的 Coding Agent

核心能力不得依赖某个特定模型。

Skill 主要通过 SKILL.md 描述任务流程、工具使用规范和安全限制。

不要把所有操作包装成依赖 Claude 专属工具的实现。

如果未来需要 MCP，可以单独增加 MCP Server，暴露以下能力：

```text
detect_hardware
get_storage_inventory
generate_homelab_plan
get_deployment_status
deploy_service
check_health
get_backup_status
diagnose_service
```

MCP 只负责结构化工具调用，不应成为第一阶段的必要依赖。

---

## 9. MVP 开发阶段

采用分阶段开发，不要一开始实现所有功能。

### Phase 1：检测与规划

目标：只读检测和架构规划。

实现：

- 硬件检测。
- 磁盘检测。
- 网络检测。
- 操作系统检测。
- 系统评估。
- NAS 系统推荐。
- 存储布局规划。
- 生成部署计划。

验收标准：

用户在 Linux 电脑上执行 Skill 后，能够自动生成完整硬件报告和 HomeLab 部署计划。

不得修改系统和磁盘。

### Phase 2：基础 NAS 部署

实现：

- 系统安装指导。
- SMB。
- 用户管理。
- 存储目录。
- Docker 环境。
- 基础监控。

验收标准：

能够将一台干净的 Linux 主机配置成基础家庭 NAS。

### Phase 3：家庭服务器部署

实现：

- Immich。
- PostgreSQL。
- Tailscale。
- Syncthing。
- Portainer。
- Uptime Kuma。
- MCP 服务模板。

验收标准：

能够从部署计划自动完成主要应用部署，并验证服务健康状态。

### Phase 4：完整自动化运维

实现：

- 备份。
- 更新。
- 故障诊断。
- 服务恢复。
- 多机器管理。
- 部署状态恢复。

验收标准：

用户可以通过自然语言持续管理家庭服务器。

---

## 10. 开发原则

1. 优先复用成熟开源项目，不重复造轮子。
2. 采用模块化架构。
3. 所有执行脚本支持幂等。
4. 所有关键操作必须有日志。
5. 所有破坏性操作必须人工确认。
6. 默认最小权限运行。
7. 不依赖单一 Coding Agent。
8. 支持 Linux 原生部署。
9. 优先使用 Docker Compose。
10. 系统安装与应用部署分离。
11. 不允许将未验证的第三方安装脚本直接以 root 身份执行。
12. 所有应用配置和状态必须可以备份和恢复。

---

## 11. 请 Claude Code 执行的开发任务

请先阅读本项目需求，完成技术调研和架构设计，再开始开发。

第一步：

1. 分析标准 Agent Skills 规范。
2. 调研现有 NAS / HomeLab 自动化开源项目。
3. 确认哪些能力可以直接复用。
4. 确定操作系统适配方案。
5. 设计项目目录。
6. 设计硬件检测 JSON Schema。
7. 设计部署状态 Schema。
8. 设计风险等级和审批机制。

第二步：

优先实现 Phase 1。

要求：

- 提供完整可运行的硬件检测脚本。
- 提供标准 SKILL.md。
- 提供硬件检测 JSON 输出。
- 提供自动生成部署计划的能力。
- 提供完整 README。
- 提供测试用例。
- 提供 Ubuntu / Debian 的适配说明。

第三步：

完成 MVP 后再开发 Phase 2、Phase 3、Phase 4。

不要在没有验证的情况下宣称支持完整自动安装。

每个阶段都需要：

- 实际执行测试。
- 测试结果。
- 错误处理。
- 文档。
- 验收标准。

最终目标是交付一个真正可以运行的 PC-to-Homelab Skill，而不是只交付架构文档或伪代码。
