# Research Ultra

Research Ultra 在原生 OMP 19.2.0 上提供独立研究配置、任务编排和全屏控制中心。**0.1.22** 新增科研事件时间线、上下文与记忆诊断、Harness² 评估，以及 CPU、RAM、GPU 与显存监控。

[0.1.22 正式发行](https://github.com/xiemonb666/Research-Ultra/releases/tag/v0.1.22) · [安装包](https://github.com/xiemonb666/Research-Ultra/releases/download/v0.1.22/Research-Ultra-0.1.22.zip) · [SHA-256](https://github.com/xiemonb666/Research-Ultra/releases/download/v0.1.22/Research-Ultra-0.1.22.zip.sha256)

## 安装和使用

需要 Python 3.12+、PATH 上的原生 `omp` 19.2.0（Windows 为 `omp.exe`）和 Git。下载 Release 中的 `Research-Ultra-0.1.22.zip` 和同名 `.sha256` 文件。核对散列后再解压安装：

```powershell
$zip = 'Research-Ultra-0.1.22.zip'
$expected = (Get-Content "$zip.sha256" -Raw).Trim().Split(' ')[0]
if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $expected) {
    throw 'Release ZIP checksum mismatch'
}
Expand-Archive -LiteralPath $zip -DestinationPath 'Research-Ultra-0.1.22'
Set-Location 'Research-Ultra-0.1.22'
python -B research_ultra.py install
python -B research_ultra.py doctor
python -B research_ultra.py status
```

`doctor` 启动本机 OMP，不送提示，不使用你的真实 Pixel key。它验证发行版默认模型角色、Advisor、Skills、缓存和隔离设置；个性化改动有意不符合默认值时可使用 `status` 查文件完整性。为实际科研会话用你的终端凭据管理机制设置 `PIXEL_API_KEY`，不把 key 放进命令行、清单或共享目录。到研究项目目录运行：

```powershell
$ru = "$HOME\.research-ultra\versions\0.1.22\research_ultra.py"
python -B $ru launch
# 仅重开已授权的本发行会话，不恢复执行历史作业：
python -B $ru launch -- --resume '<session-id>'
```

`launch` 只影响此子进程。它使用 `~/.research-ultra/omp/agent` 而不是原来的 `~/.omp/agent`。用户自己的模型目录由 `models.yml`/`models.yaml` 在新 profile 中管理；首次缺失时只播种 env 引用。要改供应商，在私有 `models.yml` 和 `overrides.yml` 配置模型与 `modelRoles`，用命令观察实际路由和 MAX，不默认把未验证的供应商等同于 Pixel。OMP 工作项目仍能配置自己的 `.omp`，不是权限沙箱；不要在不信任的 checkout 中加载扩展或环境变量。

## 控制中心

在 OMP 按 `Alt+X` 或输入 `/research` 打开；`Esc` 或 `q` 返回聊天，保留原草稿。

| 键 | 查看 |
| --- | --- |
| `2` / `3` | Agent 协作和 Advisor；按主 Agent、子 Agent、Advisor 及辅助请求拆分的索引统计 |
| `4` / `t` | Work 页的作业、资源和队列；选中任务后按 `t` 追踪等待、准入、执行、交付和验收 |
| `e` | 事件时间线。`/` 筛选（如 `task:train` 或 `kind:model agent:advisor`），`Enter` 展开详情，`l` 看关联记录 |
| `c` / `m` / `h` | 上下文预算、压缩和 CLM/Carry 结果；项目记忆记录；开发 Lab、经验及已保存的配对评估 |
| `g` | CPU、RAM、GPU 利用率和趋势，频率、显存、GPU 温度与功率。没有可靠传感器数据时显示未知 |

浏览不会启动模型请求或后台任务。索引不是完整账单，记忆被检索不等于被使用，开发对照不代表生产收益。Lab 只读取已授权的开发来源，详情见[控制中心手册](CONTROL-CENTER.zh-CN.md)、[作业编排](TASKS.zh-CN.md)和 [GPU 遥测](GPU-TELEMETRY.zh-CN.md)。

## 分发、更新、回滚

| 部分 | 管理方式 |
|---|---|
| `release.json`、`assets/` | 审阅、版本控制、允许列表分发。`harness.yml` 是只读的启动叠加层。 |
| `~/.research-ultra/versions/` | 每个发行 ID 的完整副本和校验。相同 ID 不接受不同字节。 |
| `~/.research-ultra/omp/agent/` | 运行时与个人 profile。只同步发布清单中的文件；模型目录、普通配置、会话、权限和记忆不属于分发内容。 |
| `~/.research-ultra/overrides.yml` | 可选的个人最高发行层；不会被安装、升级或卸载覆盖。项目与显式附加 CLI 仍需注意优先级。 |
| 研究项目与 evaluator | 私有数据、原文、预算、`research/STATE.md`、Lab DB、留出题和完整账单都留在各自项目／evaluator。共享规则和脱敏证据指纹，不共享凭据。 |

- **更新**：从新的可信发布目录运行 `install`、`doctor` 和 `status`。安装器不会替换 OMP 或重启会话；新版从下次启动生效。保留前一个发行快照，不要并发运行安装器。
- **回滚**：使用从新发行包解压的 `research_ultra.py` 执行 `python -B research_ultra.py rollback`，再用 `status` 确认。若管理文件已被手动修改，先另存差异并恢复发行原件。`config.yml`、`models.yml`、`overrides.yml` 不是受管理资源。
- **卸载**：`python -B research_ultra.py uninstall` 仅移除校验一致的发布资源，停止激活；保留个人数据和快照，不删除 Python、OMP、原有 profile 或项目。该操作可回滚。
- 用 `python -B research_ultra.py pack Research-Ultra-0.1.22.zip` 打包发行清单。不会覆盖已有 ZIP；通过可信渠道分发并核对散列。Windows 的 `--root` 需位于 home 所在卷。升级后的 `rollback` 和 `audit` 由新版本管理器执行。

## 科研与改进流程

`omp config path` 在此运行环境中定位 active agent directory；`research-ultra/` 下有 `run.py`、`lab.py`、`cache_audit.py` 和观察插件。`run.py` 只执行已授权可信程序，不是沙箱。Lab 的默认无工具协议 lane 不验证工具或 TUI：开发／留出隔离，保留真实拒绝和失败，不用模型同意替代科学证据。账单必须按网关 ID 核对，平均成本分母是独立验收通过的制品数，不能用缓存比例代替实扣。

用 `python -B research_ultra.py audit lifecycle` 读取选定发行根的索引，执行**该根当前激活且通过完整性检查的审计器**。使用自定义安装根时将 `--root <私有安装根>` 放在 `audit` 前。未激活或升级未完成时拒绝执行；缺索引不退回旧库，可从同一发行根运行 `launch -- stats --json`。直接运行 0.1.3 的 `cache_audit.py` 时，离开发行启动环境须显式 `--db`。分享前脱敏实验日志和标识。

详见 [CLM 研究与实验门槛](CLM-STUDY.md)。候选不默认启用；团队提案提交适用条件、版本、反例和脱敏结果，由不同参与者导出冻结输入并验收。只向发行版合入经过验证的机制或测量工具，不合并私有实验状态。以前个人目录安装保持独立；迁移时只选择授权的个人覆盖、项目收据或可验证知识，不整体复制用户 profile 或 DB。

从 [中文使用手册](MANUAL.zh-CN.md) 开始。长期恢复先执行 `run.py verify <收据目录>`，再用原件确认版本和科学有效性；[成熟度报告](READINESS.md) 说明受控使用范围。 [上下文费用模型](CONTEXT-BUDGET.md) 仅离线建议，不改 live context；实验设计支持在额度内选科学价值更高、费用也略高的对照。

五项联合候选及 0.1.5 的回取证据更正见[定向成熟化证据与用法](READINESS.md#五项核心能力集中研究014)。仅显式加载 schema 3 或 4 的 `--clm-manifest` 才启用 `research_view`；无清单的启动方式不变。`context_probe.py` 读取独立开发收据安排下一对照，不发请求、不晋升。

0.1.6 携带[真实在线研究](studies/online-context/README.md)及[版本回取本机对照](studies/revision-refetch/PLAN.md)。前者提供公开数据、模型工作态模块及脱敏实扣，后者需配合未修改的 0.1.5 ZIP。两者均不随 `launch` 自动启用，也不会转移实验额度或个人设置。

0.1.7 新增[原生可恢复换窗配对](studies/native-rollover/README.md)，包含实际读取证据、独立数值复核和逐请求实扣。换窗候选未启用；不花费额度可从公开数据复算并验收两份提交。

0.1.8 提供显式首调证据携带、冻结暖态队列的 `audit rollout` 和 `budget` 公共报价情景。使用独立安装根运行 `install` 和 `doctor`，再以 `launch --carry-plan <授权计划.json> -- --resume <会话ID>` 打开已冻结的会话。在空闲主会话执行 `/research-carry <研究问题>`。格式、计量关口和回退步骤见[生产优化方案](studies/production-optimization/PLAN.zh-CN.md)。

0.1.9 的携带容量门把提交前已有用量与完整待发批次相加，同时核对原生发送快照和本地估计，留出附件与后续余量。

0.1.10 提供显式加载的 schema 4 阶段清单。操作者在固定路径发布当前版本，主会话可用 `research_view` 选择并核验必需证据以及授权的扩展。用 `python -B tests/verify_live_views.py` 复现撤回、同文异来源和阶段容量检查。清单契约与留出结果见[上下文研究](studies/context-research/PLAN.md)。

0.1.11 的 [长程研究](studies/long-horizon/PLAN.md) 交付六份原件的原生重放、模型工作态和影子回本观察。[预算 schema 3](CONTEXT-BUDGET.md#0111按角色和研究阶段分账) 按各角色的阶段分别估算独立容量和价格，必要审查请求不可消失。不改变原生维护或任何默认设置。

0.1.13 修正隔离续跑夹具的工具放行：冻结副本能保留、精确回取、更新受保护笔记并请求原生换窗。[续跑收据](studies/long-horizon/CONTINUATION-RESULTS.json) 区分不转发的本机路径检查和真实付费尝试。未更改默认生产行为。

## 检查与平台

Windows 原生 OMP 是首要验收平台。管理器使用标准库和原生 OMP API 约定；其他平台未由 Windows 结果证明。跨平台分享前各自运行 `doctor` 和下列项目检查，尤其是文件路径、模型角色、运行态隔离与上下文工具。没有安装或验证其他平台时不声明其端到端兼容。

证据安全：不要用 0.1.0／0.1.1 的 `tests/verify_clm.ts` 验证科研原件。0.1.2 起，验证器只读外部输入；过期负对照只修改独立临时副本。

```powershell
bun test ./tests/test_control_center.ts
python -B tests/test_gpu_telemetry.py
python -B -m unittest discover -s tests -p test_release.py
python -B tests/verify_carry.py
python -B tests/verify_live_views.py
# 在 assets/agent/research-ultra 内验证 0.1.8 的审计和报价
python -B -m unittest -v test_cache_audit test_context_budget
```
