<div align="center">

# Research Ultra

**面向可复核研究的原生 OMP 工作台**

Research teams, shared work, and verifiable results in native OMP.

[![Preview 0.4.0-rc.11.6](https://img.shields.io/badge/Preview-0.4.0--rc.11.6-blue)](https://github.com/xiemonb666/Research-Ultra/releases/tag/v0.4.0-rc.11.6)
[![OMP 19.2.0](https://img.shields.io/badge/OMP-19.2.0-2563eb)](https://github.com/can1357/oh-my-pi/releases/tag/v19.2.0)
[![License MIT](https://img.shields.io/badge/License-MIT-blue)](LICENSE)

[下载当前预发行版](https://github.com/xiemonb666/Research-Ultra/releases/tag/v0.4.0-rc.11.6) · [快速开始](#快速开始) · [Agent 操作索引](MANUAL.zh-CN.md#agent-操作索引) · [发行核验](RELEASE-VALIDATION.zh-CN.md#040-rc115-大型项目与封存索引)

</div>

> 找 LVCN 的 Agent 帮我复核这个对照，请它把复算结果和证据版本发回来。

Research Ultra 把版本化科研目标、共享 Todo、本机作业和跨项目协作接入原生 OMP。Agent 按当前目标的判据组织证据和实验，并在授权范围内回查接收方的回复、交付与独立验收。 [跨项目协作手册](COLLABORATION-IMPACT.zh-CN.md)

![Windows 原生 OMP 控制中心的协作网络页，显示已授权的跨项目消息和收件会话](assets/docs/control-center-network.png)

<sub>Windows ConPTY 回环中的协作网络页面，使用公开统计样例。</sub>

## 0.4.0 研究工作流

| 能力 | 在一次研究里怎么用 |
| --- | --- |
| **版本化目标与实验** | Agent 为可独立验收的结果登记目标，绑定确切的目标修订和 Todo 版本。实验按 Exploration、Investigation、Confirmation 冻结设计。批准后的新判据用于后续派发，在途尝试仍绑定原修订。 [科学设计](SCIENTIFIC-DISCOVERY.zh-CN.md#实验策略) |
| **共享 Todo** | 在输入框上方查看当前计划、负责人和验收。按我的任务、本会话或整个计划筛选，按子树分工。私有清单可显式发布并保留来源。账本、共享 Todo 和控制中心已解除 512 项限制。Agent 用 `board {scope:"ids"}` 分页查找当前计划之外的任务，索引沿用封存过滤。 [共享 Todo](CONTROL-CENTER.zh-CN.md#正常对话中的共享-todo) · [任务索引](MANUAL.zh-CN.md#找回共享任务) |
| **本机 CPU／GPU 队列** | 主 Agent 派发已批准的实验。按任务查看依赖和资源阻塞，调整待派发任务优先级或撤回。Queue 和 Work 读取同一尝试的训练步数、指标和样本时间。 [本机队列](TASKS.zh-CN.md#本机队列) · [训练遥测](TASKS.zh-CN.md#动态指标与数据通道) |
| **会话接续与独立验收** | 通过检查点恢复待完成的工作，按版本回取现行证据。原始执行包含一次有界续步授权时，符合条件的只读追问可触发该次续步。收据、产物和独立评审可分别回查。 [科学契约与操作](SCIENTIFIC-DISCOVERY.zh-CN.md#操作入口) · [恢复指南](MANUAL.zh-CN.md#3-长任务记忆缓存与恢复) |
| **跨项目协作** | 按项目名联系 Agent。经目标端授权可新建会话或恢复确切分支。委托绑定来源任务修订、执行叶任务和资源上限，获权的来源计划可回查接收方验收。 [协作网络](COLLABORATION-IMPACT.zh-CN.md#协作和科研依赖) |
| **科研治理与知识复用** | 用 RPG 核对当前生效原则，用 RKG 查看知识版本与来源关系。RU-SKB 将获权的知识版本及其适用条件绑定到本地任务。 [RPG 与 RKG](RPG-RKG.zh-CN.md) · [RU-SKB](RU-SKB.zh-CN.md) |
| **科研影响与运行健康** | 按消息、任务与独立验收回查实际贡献。控制中心展示观测覆盖和运行状态，区分 E1–E4 的不同证据要求。 [贡献记录](COLLABORATION-IMPACT.zh-CN.md#贡献记录) |

## 快速开始

需要 **Windows、Python 3.12+、Git** 和 PATH 上的**原生 OMP 19.2.0**。以下命令使用 PowerShell。 [OMP 19.2.0](https://github.com/can1357/oh-my-pi/releases/tag/v19.2.0)

### 下载、校验和安装

从当前预发行版的 Assets 下载 ZIP 和对应的 `.sha256` 到同一目录。下面使用 `0.4.0-rc.11.6`。 [下载预发行版](https://github.com/xiemonb666/Research-Ultra/releases/tag/v0.4.0-rc.11.6) · [发行历史](https://github.com/xiemonb666/Research-Ultra/releases)

```powershell
$releaseId = '0.4.0-rc.11.6'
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

使用默认 Pixel 路由时，通过自己的凭据管理方式为终端提供 `PIXEL_API_KEY`。启动时可显式绑定可信的科研项目目录。

```powershell
python -B $ru launch --project 'C:\path\to\your-project'
```

按 `Alt+X` 或输入 `/research` 打开控制中心，按 `Esc` 回到草稿。在控制中心按 `v` 切换简体中文和 English。

主 Agent 与子 Agent 可用原生 `read` 打开 `skill://research-ultra`，按当前角色查找已安装的操作说明和工具入口。 [Agent 操作索引](MANUAL.zh-CN.md#agent-操作索引)

## 控制中心

| 入口 | 查看 |
| --- | --- |
| `/research network` | 已授权会话、原始消息、精确回复和跨项目委托 |
| `/research impact` | 科研影响、观测覆盖和证据链。按 `/` 可按模块、项目或证据等级筛选 |
| `/research work` | 共享 Todo、任务履历、本机作业和资源占用 |
| `/research queue` | 跨会话本机队列、所选任务的派发状态、资源阻塞和训练指标 |
| `/research goal` | 共享目标、开发集差距、候选进度及已发布确证，按 `z` 管理 |
| `/research governance` | 当前科研模式、行为证据和可审阅的建议，按 `z` 管理 |
| `/research timeline` | 按任务、会话、工具或事件定位原始记录 |

跨项目协作使用同一工作站、同一 OS 用户下的安装根。接收端弹窗列出申请范围，按 `Y` 或 Enter 同意，按 `N` 或 Esc 拒绝。无人操作时请求保持待审。`launch --no-network` 可关闭本次会话的协作网络。 [权限与撤回](COLLABORATION-IMPACT.zh-CN.md#启用与授权)

## 发布与验证

新版从可信 Release 解压后执行 `install` 和 `doctor`。`python -B $ru status` 核对当前安装，`python -B $ru rollback` 切回上一个版本快照。 [升级与回滚](MANUAL.zh-CN.md)

Windows 原生 OMP 19.2.0 的隔离核验覆盖目标修订、作业接续、共享 Todo 与跨项目委托。大型计划验收显示并导出 513 项任务，从分页索引读回当前计划之外的任务，并用签名封存夹具核对索引的可见范围。 [发行核验](RELEASE-VALIDATION.zh-CN.md#040-rc115-大型项目与封存索引) · [更新记录](CHANGELOG.md)

## 文档与贡献

[总体架构](ARCHITECTURE.zh-CN.md) · [控制中心快捷键](CONTROL-CENTER.zh-CN.md) · [GPU 遥测](GPU-TELEMETRY.zh-CN.md) · [上下文与预算](CONTEXT-BUDGET.md) · [研究验证范围](READINESS.md)

提交问题时请附上 OMP 和 Research Ultra 版本、最小复现步骤及可公开的收据。 [GitHub Issues](https://github.com/xiemonb666/Research-Ultra/issues)

Research Ultra 采用 MIT 许可。 [LICENSE](LICENSE)
