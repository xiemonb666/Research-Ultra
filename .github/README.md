<div align="center">

# Research Ultra

**可复核、可迁移、可回滚的 OMP 科研工作环境**

An independent research workspace for native OMP with a bilingual Control Center, a shared project Todo tree, and versioned evidence.

[![Release](https://img.shields.io/github/v/release/xiemonb666/Research-Ultra?label=Release)](https://github.com/xiemonb666/Research-Ultra/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue)](../LICENSE)
[![OMP 19.2.0](https://img.shields.io/badge/Native%20OMP-19.2.0-2563eb)](https://github.com/can1357/oh-my-pi/releases/tag/v19.2.0)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776ab)](https://www.python.org/downloads/)
[![Windows validated](https://img.shields.io/badge/Validated-Windows-0078d4)](../READINESS.md)

[下载最新稳定版](https://github.com/xiemonb666/Research-Ultra/releases/latest) · [快速开始](#快速开始) · [中文操作手册](../MANUAL.zh-CN.md) · [控制中心](../CONTROL-CENTER.zh-CN.md) · [报告问题](https://github.com/xiemonb666/Research-Ultra/issues)

</div>

---

## 它解决什么问题

模型给出结论并不等于实验完成。团队还需要知道**用了哪版证据、结论是否经独立反证、作业能否复现、失败与账单是否完整**。Research Ultra 在原生 [OMP](https://github.com/can1357/oh-my-pi) 上提供这些约束和工具，不另写 Agent 运行时，也不替换已有 OMP 环境。

| 能力 | 你可以做什么 |
| --- | --- |
| **独立安装** | 使用单独的 profile 和发行快照，校验受管文件、升级、回滚；不导入个人 OMP 数据。 |
| **独立科学审查** | 让 Sol MAX 做机制推导，Astra MAX 从同版原件独立反证；Advisor 检查主线的结论、遗漏和风险。 |
| **可复现实验** | 以固定种子和版本运行可信 CPU／GPU 作业；用本地收据校验日志、参数和产物，不重跑旧命令。 |
| **证据与费用** | 原生分组精读和确定性计算；按选定 profile 检查请求生命周期，把索引、实际扣费和合格产出分开。 |
| **受控科研改进** | 使用项目级 Harness Lab 冻结对照，保留负结果和独立留出；候选不自动晋升。 |
| **双语控制中心** | `Alt+X` 或 `/research` 查看科研行为、用量和作业。`v` 切换简体中文与 English。 |
| **共享 Todo 与通信** | 在对话输入区上方查看阶段、负责人、任务修订和验收。通信中心关联发送者、接收者、任务和收件回执。 |

> [!NOTE]
> **适合**有版本化数据、可核验假设和独立判据的科研任务。**不提供**权限沙箱、钱包硬上限、自动科研正确率认证或未经验证的自动换窗。实验性策略默认不加载。

## 快速开始

**已验平台：** Windows、原生 OMP **19.2.0**、Python **3.12+**、Git，均可在终端调用。其它平台不要从 Windows 验收外推，在独立根上另行核验。

### 1. 下载并安装

从 [最新稳定版](https://github.com/xiemonb666/Research-Ultra/releases/latest) 下载 `Research-Ultra-<版本>.zip` 和同名 `.sha256` 文件。先按发行说明核对 SHA-256，将 ZIP 解压到长期保留的位置，然后在 PowerShell 中执行：

```powershell
$ru = Join-Path '<解压目录>' 'research_ultra.py'
python -B $ru install
python -B $ru doctor
```

`doctor` 会启动本机 OMP 核对角色、Advisor、隔离、Skills 和默认设置，但不发送模型提示。默认安装根是 `~/.research-ultra`，用户原有的 `~/.omp` 不受安装器管理。

### 2. 在可信科研项目中启动

若要实际推理，先用自己的凭据管理方式给终端提供 `PIXEL_API_KEY`；不要把凭据写到命令、README、公开清单或共享目录。到项目根执行：

```powershell
python -B $ru launch
# 核对本次启动选择的 agent 目录：
python -B $ru launch -- config path
# 重开经核验的独立研究会话，不重新执行作业：
python -B $ru launch -- --resume '<session-id>'
```

交互会话按 `Alt+X` 或输入 `/research` 打开控制中心，按 `Esc` 或 `q` 返回草稿。`i` 查看科研行为，`a` 查看通信，`e` 打开时间线。协作页 `2` → `y` → `Enter` 展开当前主分支已交付的 Advisor 意见。 [控制中心手册](../CONTROL-CENTER.zh-CN.md)

可显式使用 `--root <私有安装根>`（写在子命令之前），更新和回滚须指定同一根。Windows 上根目录须与 home 在同一卷。项目本身的 `.omp`、扩展和 CLI 覆盖仍可影响会话，请只在可信 checkout 中启动。[完整安装、迁移与恢复说明](../MANUAL.zh-CN.md)

## 项目协作

项目 Agent 在正常对话和作业页共用同一份 Todo。输入 `/research todo <task-id>` 查看工作原文与历史，用 `/research todo compact`、`standard` 或 `hidden` 调整显示。OMP 原生 `/todo` 将会话计划保存到当前分支。

在通信中心按 `/` 筛选任务、发送者、收件人或主题。投递、收件箱返回、确认和显式回复各有记录。正文显示受项目和消息路线授权约束。 [共享任务与通信](../CONTROL-CENTER.zh-CN.md#正常对话中的共享-todo)

## 一次研究怎样运行

```mermaid
flowchart LR
    Q[冻结问题与原件] --> S[Sol MAX 推导与预测]
    Q --> A[Astra MAX 独立反证]
    S --> D[选择可区分假设的实验]
    A --> D
    D --> R[可信本地计算与封存收据]
    R --> V[独立验收与 Advisor 审查]
    V --> N[交付结论、负结果和下一动作]
```

1. **先固定范围。** 记录竞争假设、必要控制、确切数据版本、资源上限和实际判断标准。已合格作业先验证，没收到结果不等于没开始。
2. **先封存首判，再交换争点。** 给 Sol 和 Astra 同版共同原件，不提前共享另一方结论；Advisor 看得到主线材料，**不能替代独立盲审**。
3. **本地做确定性工作。** 用原生 `read` 取确切范围，把算术、单位核验和日志筛选交给本地。保持原件可回取，不为省输入裁掉控制组。
4. **用合格产物衡量效率。** 计入失败、维护、审查及必要续调。撤回或新证据改变结论时，保留旧记录并追加更正；实施后再验证第一个依赖动作。

## 日常命令

| 操作 | 命令 / 入口 | 边界 |
| --- | --- | --- |
| 核对安装 | `python -B $ru status`、`python -B $ru doctor` | 不判断账号权限或真实科研质量。 |
| 定位实验与产物 | `/jobs`、`proc://`、`run.py verify <收据目录>` | 已完成作业先核对版本和原件，不因看不到消息而重跑。 |
| 读缓存索引 | `python -B $ru audit lifecycle` | 只读选定 profile 的索引；缺索引不混用旧库。 |
| 推演角色预算 | `python -B $ru budget <场景.json>` | 离线情景，不向供应商发请求、自动压缩或改变费率。 |
| 试验改进协议 | `lab.py --state <项目库>` | 授权后才运行 probe；有独立留出门，模型不负责自我晋升。 |
| 版本回退 | 退出该 profile 的会话后，`python -B $ru rollback` | 切回前一快照，不撤销账单、已执行命令或原件变更。 |

从 VS Code 或普通终端运行以下命令，可以不花额度地试用实验选择逻辑：

```powershell
$tools = "$HOME\.research-ultra\omp\agent\research-ultra"
python -B "$tools\experiment_design.py" "$tools\examples\dev-rank-followup.json"
```

## 配置与实验边界

| 可正常使用 | 显式实验或辅助决策 |
| --- | --- |
| Sol／Astra MAX 科研角色、原生多 Agent、Advisor、精确读、项目记忆、实验收据、可回滚安装 | `--clm-manifest` 接纳有版本授权的证据、`--carry-plan` 首次请求携带、笔记驱动原生换窗 |
| 原生 `[handoff, soft]`、append-only provider context、短缓存保留、不预热、关闭远程输入预测 | `context_budget.py`、`context_probe.py` 提供本地建议，不执行在线策略；Harness Lab 的自动 lane 只评估无工具文本协议 |

**缓存率不是科研得分。** 本机准备项一致不证明服务端缓存命中，较小输入不保证更便宜。缓存、Token、实扣和质量应分别报告，比较前需要匹配适用范围和可观察的路由。详见[上下文管理研究](../CLM-STUDY.md)与[预算口径](../CONTEXT-BUDGET.md)。

## 验证证据

| 观察 | 已验收 | 不能推出 |
| --- | --- | --- |
| Windows 安装与团队迁移 | 核验原生 `doctor`、隔离升级、回滚、原生 Todo 阶段回放和共享账本。 | 其他平台及个人配置需独立核验。 |
| 控制中心 | Windows ConPTY 核验中英切换、宽窄屏、草稿、授权消息与 Advisor 详情。浏览产生 0 次模型请求，提示、工具定义和分支指纹一致。 | 范围限于有见证的会话、账本和索引记录。 [发行验证](../RELEASE-VALIDATION.zh-CN.md) |
| 关闭远程预测 | 同路由两短题，两臂均合格，少一笔预测；毛扣 2,180 → 1,226 quota，下一正常请求读缓存量不变。 | 生产缓存改善、长程提速或普遍节费。 |
| Pontius 本地算术收据 | 一次两臂同等验收、保留原件，执行总 Token 4,522 → 3,825、实扣 2,437 → 1,432 quota。 | 跨任务迁移收益；提案成本未算入上述单对。 |
| 短程换窗、首调携带 | 原生换窗后可精确回取；首调携带有一次少用 Token 却更贵。 | 越短越好，或候选应成为默认。 |
| Harness² 与长程验证 | 已有本机路径、公开开发案例和独立验收规则；盲审或配对缺失明确保留。 | 长程联合验收、生产缓存非退化或可重复的跨任务改进已成立。 |

完整读法：[证据范围](../READINESS.md) · [Pontius 收据](../studies/production-optimization/pontius-harness-result-0.1.9.json) · [原生换窗收据](../studies/native-rollover/RESULTS.json) · [Harness 对照](../studies/context-research/HARNESS-RESULTS.json) · [长程续跑边界](../studies/long-horizon/CONTINUATION-RESULTS.json)。quota 是网关单位，不是人民币实付。

## 源码导航

| 位置 | 内容 |
| --- | --- |
| [research_ultra.py](../research_ultra.py) / [release.json](../release.json) | 独立启动、精确导出清单、安装状态和版本操作。 |
| [assets/harness.yml](../assets/harness.yml) / [WATCHDOG.yml](../assets/agent/WATCHDOG.yml) | 稳定默认值和材料性风险审查。 |
| [assets/agent/agents](../assets/agent/agents) / [assets/agent/skills](../assets/agent/skills) | 机制、反证、实验设计、方法与科研 Skills。 |
| [assets/agent/research-ultra](../assets/agent/research-ultra) | 可信 runner、Lab、账本审计、预算与隔离候选。 |
| [tests](../tests) / [studies](../studies) | 本机合同、复现协议、脱敏案例与负结果。 |

## 更新、贡献与许可

- **更新与回滚：**从新的可信发布运行 `install`；先退出该 profile 的会话。更新不会替你安装或替换 OMP，不覆盖个人模型目录或覆盖层。相同版本 ID 不接受不同字节。GitHub 首页与 MIT 许可独立于原安装包；打包范围以 `release.json` 和安装器的公开清单为准。
- **提交问题或改进：**请附 OMP／Research Ultra 版本、隔离复现步骤、预期与实际结果，以及可公开的最小收据。不要贴密钥、个人 journal、原始账单或留出答案。研究主张需给出证据、反例、计量口径及独立验收；保留失败，不只报成功。[Issues](https://github.com/xiemonb666/Research-Ultra/issues) · [版本记录](../CHANGELOG.md)
- **参考：**[原生 OMP](https://github.com/can1357/oh-my-pi)、[Harness²](https://arxiv.org/abs/2610.14224)、[Context Language Models](https://arxiv.org/abs/2609.37725)、[NIST StRD 原始数据与 Berkeley 统计来源](../studies/online-context/README.md)。本项目不是上述论文或基准的完整复现。
- **许可：**Research Ultra 项目代码与文档采用 [MIT](../LICENSE)；被引用的软件、论文和数据仍遵循其各自的条款和署名要求。
