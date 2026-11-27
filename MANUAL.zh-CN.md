# Research Ultra 中文操作手册

## 1. 选择发行包、验证、启动

0.1.22 面向 Windows 原生 OMP 19.2.0。需要 Python **3.12+**、`omp.exe` 和 Git 在 PATH。Python 3.12 用户请用 0.1.19 或更新版运行任务编排：旧版可能在探测 CPU 容量时退出。解压已核查散列的 ZIP 到长期保留的工具目录，不覆盖旧包。GPU 遥测诊断见[指南](GPU-TELEMETRY.zh-CN.md)。避免使用已撤回的 0.1.16。首次安装从解压目录运行：

```powershell
python -B research_ultra.py install
python -B research_ultra.py doctor
python -B research_ultra.py status
```

`doctor` 不发提示、使用本地测试值验证角色解析、Advisor、Skills、缓存和隔离；它不测试个人 Pixel key 是否能支付。用自己的终端凭据机制设 `PIXEL_API_KEY`，不把 key 写入语料、清单、命令行或共享收据。工作目录切到可信的科研项目根，以绝对路径调用发行管理器。可选 `--root`（写在子命令之前）需始终选同一个隔离安装根。

```powershell
$ru = '<解压位置>\research_ultra.py'
python -B $ru launch
python -B $ru launch -- config path
# 在调用方已决定科学预算后，才按需要设置实际数值：
python -B $ru launch -- --max-time 20m --warn-cost 2 --max-cost 3
```

最后一行只是 CLI 示例，不是推荐额度。`--max-cost` 是本地费用门，在途请求可超限；实际额度从网关确认，保留核心 MAX、必要反证和 Advisor 预留，不用并发限制充当硬钱包上限。现有普通 `omp`、全局配置及其数据库不迁入。所有团队新装要单独走上述检查；符号链接、项目 `.omp`/扩展与发布完整性并不能替代权限隔离。

**Alt+X** 打开全屏控制中心，`←` / `→` 切页，`Esc` 或 `q` 返回原草稿。`/research work` 直达任务页。批量、训练、数据与分析任务通过通用编排显式登记和审批，`/research run <ID>` 复用原生后台完成唤醒。打开界面只读取本地状态。[控制中心](CONTROL-CENTER.zh-CN.md) · [通用编排](TASKS.zh-CN.md)

## 2. 沿科学问题工作，而非增加推理次数

1. 在 `research/STATE.md` 冻结问题、重要自然/负对照、可能改变科学结论的观测、数据/代码版本、资源上限及谁验收。原始结果、失败和反证保留在可回查位置。
2. Sol 做推导与可测预测，Astra 用同版原件独立找反例；**先封存各自首判再交换争点**。条件式加入实验设计者或 Advisor，不广播完整对话。Advisor 检查关键主张、单位、缺控制、错引或复现；不能代替独立验收，也不把意见一致当成功。
3. 若已有结果能区分假设，先验收并复用。否则选能改变下一步的最小试验，不按便宜程度单排。`experiment_design.py` 接受预冻结的假设、每项可能观察类别、重要竞争对、已独立验收的结果，以及扣除已扣/在途/核心预留后的秒数、quota、GPU 秒上限。它列出未被其它候选支配的试验，不执行实验、不判定假设真假，也不声称贝叶斯信息量。预算内有更高判别力和科研价值的方案可以有更高费用。
4. 用可信 `run.py` 在干净 Git checkout 执行，输出根在 checkout 外。先小型 CPU/负对照，再按明确资源授权增加长程或 GPU。用 `run.py verify` 只读核对新收据，不把自动复述当数学证明。

```powershell
$tools = "$HOME\.research-ultra\omp\agent\research-ultra"
python -B "$tools\experiment_design.py" "$tools\examples\dev-rank-followup.json"
python -B "$tools\run.py" verify '<收据根>\<运行ID>'
```

`integrity_verified: true` 只验证新绑定、成功退出、日志及声明产物的存档一致性；没有签名认证，也不能代替科学验收、单位/版本校验或当前撤回关系。`legacy_unsealed` 尚未绑定原 `spec.json`，不自动升格为成功；无完成收据时应查状态和证据，不得重发作业。

## 3. 长任务、记忆、缓存与恢复

- 自然阶段用小份工作态：当前假设、版本化结论/反例、原件定位和可核验的下一动作。项目记忆作为索引；跨项目分享只传脱敏而可复核的结论、限制、失败与来源。共享记忆可破坏同项目盲态，未解盲结论不得放入另一角色可读的共同 bank。
- 原生 `read` 的分组精确范围是默认。`--clm-manifest`（证据接纳／阶段视图）、`--carry-plan`（首调携带）和笔记驱动的 `new_context` 换窗只在独立实验中显式启用，不用于默认团队启动。读权限不等于上游传输授权；清单与原件须经操作者批准。见 [CLM 研究说明](CLM-STUDY.md)。
- 后台用 `/jobs`、`proc://` 和事件完成通知；未发结果不等于未完成，原始日志和收据先于再启动。`launch -- --resume <会话>` 只重开；确需 `--restore` 重新执行前核对已发生的副作用、在途运行 ID 与 `run.py verify`。采用更正要查归属；成功收据仍可能已被撤回。
- 稳定策略不按 272K 改长度或让出独立反证。用 `context_budget.py` 在确实闭合、有原件和下一步时做[影子估价](CONTEXT-BUDGET.md)，不是自动换窗。不要为制造命中去预热、重复长文本或发心跳。
- 索引观察从同一 profile 开始：

```powershell
python -B $ru launch -- stats --json
python -B $ru audit lifecycle
python -B $ru audit episodes
```

`audit` 选择已校验的活跃快照；缺库不混旧 profile。离线字符和缓存率不代表费用。观察选定的自然任务时，发包/失败/重试/旁路覆盖不明就报未知；以同路由逐请求实扣、全尝试费用/独立合格制品和有效时间判断。不输出凭据或原始请求标识。

## 4. 更新、撤回和团队接续

退出此 profile 的运行实例。从新包运行 `install` 与 `doctor`；另存个人配置，永不覆盖不属于发行清单的文件。用**最新管理器**执行 `rollback` 恢复之前快照，再验收 `status`、`doctor` 和同一研究的原件定位。`uninstall` 只撤销已校验的受管文件；模型目录、会话、个人配置和完整快照保留，不需要删除个人唯一副本。0.1.0/0.1.1 的验证器不可对科研原件使用。

**选择性迁移，不复制 profile：**新操作者用自己的隔离安装根、凭据、模型目录和覆盖配置。只把经授权的项目材料复制到新项目的证据目录，不写入 `versions/` 或 `omp/agent/`。对可完整转交的收据，复制 `spec.json`、`result.json`、两份日志和声明的 `artifacts/` 到未占用的收据目录；将 `$tools` 指向接收方安装根内的 `omp/agent/research-ultra` 再重验：

```powershell
python -B "$tools\run.py" verify '<已授权的收据副本目录>'
```

只共享脱敏摘要时按摘要引用，不视为原收据。保留原件和散列；不转移 auth、缓存、整库记忆、留出题或个人 session 库。必须接续单个原生 journal 时，只在取得完整内容与传输授权后检查散列，在隔离安装根用副本 `--resume`，先核对未结作业，不用 `--restore` 重发。Linux/macOS 和另一操作者的真实在线接续不从本机验收外推。

## 5. 持续改进

在真实研究中记录一个高价值缺陷；冻结 stable 与候选、新鲜独立验收及安全边界。用对照确认行为，而不是接受模型自评。可组合的方案重新执行；把适用条件、反例、错误率/产出、时间、实际费用及尚不知晓的量一起记入经验。生产升版只能由独立证据和获批预算决定；有明确科研增益可接受小额增支，原来的正确项退化、重大泄漏或缓存系统性退化不能用便宜来抵账。无工具 Lab 仅晋升文本协议；宿主、模型和长任务的证据单独保留，详见 [成熟度范围](READINESS.md)。

隔离的阶段视图对照使用 `launch --clm-manifest <审核过的阶段清单>`；按[清单版本](studies/context-research/PLAN.md)使用 `research_view`。阶段指针不代表已读、仍可见或未撤回；先回取有版本绑定的原件，再作依赖判断。`context_probe.py` 仅用开发对照选择下一对照，不接受留出答案，也无权修改生产或发付费请求。出现错证、错误续步或前缀改写，停止候选，另开原生精读会话；普通发行回滚仍用新管理器。
