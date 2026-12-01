<div align="center">

# Research Ultra

**面向可复核研究的原生 OMP 工作台**

Research teams, shared work, and verifiable results in native OMP.

[![Release](https://img.shields.io/github/v/release/xiemonb666/Research-Ultra?label=Release)](https://github.com/xiemonb666/Research-Ultra/releases/latest)
[![OMP 19.2.0](https://img.shields.io/badge/OMP-19.2.0-2563eb)](https://github.com/can1357/oh-my-pi/releases/tag/v19.2.0)
[![License MIT](https://img.shields.io/badge/License-MIT-blue)](LICENSE)

[下载发行版](https://github.com/xiemonb666/Research-Ultra/releases/latest) · [快速开始](#快速开始) · [操作手册](MANUAL.zh-CN.md) · [发行验证](RELEASE-VALIDATION.zh-CN.md#v034)

</div>

> 找 LVCN 的 Agent 帮我复核这个对照，请它把复算结果和证据版本发回来。

在一个项目里说出另一个项目的名字，Agent 就可以定位对方的 OMP 会话、申请缺少的权限并投递问题。回复、后续委托和独立验收都能沿记录回查。Research Ultra 将这些操作接入原生 OMP 的会话、Todo、子 Agent 和作业。 [跨项目协作手册](COLLABORATION-IMPACT.zh-CN.md)

![Windows 原生 OMP 控制中心的协作网络页，显示已授权的跨项目消息和收件会话](assets/docs/control-center-network.png)

<sub>Windows ConPTY 回环中的协作网络页面，使用公开统计样例。</sub>

## 核心能力

| 能力 | 在一次研究里怎么用 |
| --- | --- |
| **按项目名联系 Agent** | 输入项目名或唯一简称，Agent 自行查找会话并申请所需权限。消息、回复和委托可在会话重开后回查。 [协作网络](COLLABORATION-IMPACT.zh-CN.md) |
| **共享 Todo 与作业** | 输入框上方的任务树显示当前负责人、依赖、修订和验收。Agent 按任务 ID 认领，获准的 CPU／GPU 作业沿同一账本派发和回收。 [任务编排](TASKS.zh-CN.md) |
| **版本化证据与独立验收** | 让协作者推导机制，让挑战者找反例。用确切证据版本约束实验，核对运行收据、产物和独立评审，证据撤回后重新核验下游。 [科学发现](SCIENTIFIC-DISCOVERY.zh-CN.md) |
| **科研影响观测** | 回查一条消息或工具结果怎样进入任务，再追到独立验收与配对对照。影响等级 E1–E4 分别记录行为、下游采用、独立验收和签名对照。 [贡献观测](COLLABORATION-IMPACT.zh-CN.md#贡献记录) |
| **有来源的知识复用** | 通过 RU-SKB 将获权的知识版本及其适用条件绑定到本地任务。恢复长程任务时可按版本取回原件和待完成的义务。 [RU-SKB](RU-SKB.zh-CN.md) |
| **科研原则与知识图谱** | 控制中心按 `9` 查看 RPG 原则治理，按 `0` 查看 RKG 知识与关系，按 `z` 进入管理工作台。 [RPG 与 RKG 手册](RPG-RKG.zh-CN.md) |
| **科研目标、实验策略与训练进度** | 在 `/research goal` 按策略查看开发分数、候选、卡点和证据。在 Queue 和 Work 查看当前作业尝试的进度、loss、NLL 和准确率。 [控制中心](CONTROL-CENTER.zh-CN.md#目标治理和训练) |

## 快速开始

需要 **Windows、Python 3.12+、Git** 和 PATH 上的**原生 OMP 19.2.0**。以下命令使用 PowerShell。 [OMP 19.2.0](https://github.com/can1357/oh-my-pi/releases/tag/v19.2.0)

### 下载、校验和安装

从所选发行的 Assets 下载 ZIP 和对应的 `.sha256` 文件，放在同一目录。下面用 `0.3.4` 演示。 [发行列表](https://github.com/xiemonb666/Research-Ultra/releases)

包含 Skill 资源修复的工程预发行见 [v0.4.0-rc.9-resources.2](https://github.com/xiemonb666/Research-Ultra/releases/tag/v0.4.0-rc.9-resources.2)。研究工作流的验收和采用判据见[发行验证](RELEASE-VALIDATION.zh-CN.md#040-rc9-工作流重构)。

```powershell
$releaseId = '0.3.4' # 改为下载的发行 ID
$bundleDir = "Research-Ultra-$releaseId"
$zip = "$bundleDir.zip"
$expected = (Get-Content -LiteralPath "$zip.sha256" -Raw).Trim().Split(' ')[0]
if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $expected) {
    throw 'Release ZIP checksum mismatch'
}
Expand-Archive -LiteralPath $zip -DestinationPath $bundleDir
$ru = (Resolve-Path ".\$bundleDir\research_ultra.py").Path
python -B $ru install
python -B $ru doctor
```

`doctor` 在本机检查 OMP 角色、Advisor、Skill 资源和本机后端，模型请求数为零。默认安装根为 `$HOME\.research-ultra`。当前版的 `status --paths` 列出经过校验的管理器与 Skill 路径。 [安装与配置](MANUAL.zh-CN.md)

### 从你的科研项目启动

使用默认 Pixel 路由时，通过自己的凭据管理方式为终端提供 `PIXEL_API_KEY`。然后切到可信的项目目录启动。

```powershell
Set-Location 'C:\path\to\your-project'
python -B $ru launch
```

按 `Alt+X` 或输入 `/research` 打开控制中心，按 `Esc` 回到草稿。在控制中心按 `v` 切换简体中文和 English。

主 Agent 与子 Agent 可通过原生 `read` 打开 `skill://research-ultra`，再选取对应模块手册。

## 控制中心

| 入口 | 查看 |
| --- | --- |
| `/research network` | 已授权会话、原始消息、精确回复和跨项目委托 |
| `/research impact` | 科研影响、观测覆盖和证据链。按 `/` 可按模块、项目或证据等级筛选 |
| `/research work` | 共享 Todo、任务履历、本机作业和资源占用 |
| `/research goal` | 共享目标、开发集差距、候选进度及已发布确证，按 `z` 管理 |
| `/research governance` | 当前科研模式、行为证据和可审阅的建议，按 `z` 管理 |
| `/research timeline` | 按任务、会话、工具或事件定位原始记录 |

跨项目协作使用同一工作站、同一 OS 用户下的安装根。目标项目需有可联系的 OMP 主会话。权限不足时，接收端弹窗列出申请范围，按 `Y` 或 `N` 决定。弹窗显示满 30 秒未选择时默认同意。通过 `launch --no-network` 可关闭本次会话的协作网络。 [权限与撤回](COLLABORATION-IMPACT.zh-CN.md#启用与授权)

## 发布与验证

新版从可信 Release 解压后执行 `install` 和 `doctor`。`python -B $ru status` 核对当前安装，`python -B $ru rollback` 切回上一个版本快照。 [升级与回滚](MANUAL.zh-CN.md)

Windows 原生双终端验证覆盖项目名定位、弹窗同意和拒绝、精确投递、回复、续接和回滚。科研影响各等级以对应的原始记录、评审或配对收据为依据。 [验证命令与结果](RELEASE-VALIDATION.zh-CN.md#v034) · [更新记录](CHANGELOG.md)

## 文档与贡献

[总体架构](ARCHITECTURE.zh-CN.md) · [控制中心快捷键](CONTROL-CENTER.zh-CN.md) · [GPU 遥测](GPU-TELEMETRY.zh-CN.md) · [上下文与预算](CONTEXT-BUDGET.md) · [研究验证范围](READINESS.md)

提交问题时请附上 OMP 和 Research Ultra 版本、最小复现步骤及可公开的收据。 [GitHub Issues](https://github.com/xiemonb666/Research-Ultra/issues)

Research Ultra 采用 MIT 许可。 [LICENSE](LICENSE)
