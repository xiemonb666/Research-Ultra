# Scientific Discovery Engine · 研究设计与验证

## 科学契约与执行

在项目任务账本中保存研究问题、竞争假设、实验树及证据联结。问题记录适用条件、预注册 alpha 和多种可检验的解释。假设描述机制、成立条件和否证条件。跨领域迁移附来源、保持的不变量、目标域假设和反类比。相同机制的线索供协作者讨论，只有具有相同机制、条件和否证条件的重复声明被拒。保留高风险分支和少数解释。修订与组合用新的问题版本和父节点，历史实验继续绑定其原问题版本。

实验节点冻结一个已登记任务、其规格散列、作用域、干预、必要对照、各假设的预测结果集合、预算上界、停止规则与证据版本。父实验记录分支、失败后转向或再测的来历，执行依赖由原任务图决定。查验 `science-status` 并按已授权的普通任务执行。工具和面板同时展示任务进展、科学记录与当前可支持的结论。

独立验收文件逐项记录代码、数学、科学机制、公平性、统计和结论。文件须绑定计划摘要和当前制品，由任务的 `acceptance` 门禁发布。实验结果不能靠一个较好的目标指标通过全部验收。已验收的逻辑预测矛盾可排除指定域中的解释。相容、竞争性未决、超出全部登记预测和撤回各有独立结果。结果路径、输入提交、原件版本、失败类别和依赖可回溯。证据撤回或验收作废后重算有效结论和可比较前沿。

`frontier` 保留预算内有判别力的科学设计。`ledger_frontier` 对通过任务规格、项目证据、依赖、审批和声明资源上界检查的设计再算前沿。`ledger_blocker` 标明暂时不可选的原因。实际派发由现有 Agent 槽、设备和审批检查决定。实验可科学有用但暂缺前置验收。

## 实验策略

实验登记时随协议冻结 `mode`。省略时按 Investigation 解释历史协议。研究治理面板的行为模式可以随证据切换，实验策略与已登记协议保持绑定。

| 模式 | 登记与证据要求 |
| --- | --- |
| `exploration` | 提交科学问题、干预、最小可证伪结果、有限预算和停止条件。可省略 `controls` 与 `predictions`，可以直接登记成本合适的学习实验。结果进入探索记录。 |
| `investigation` | 显式模式登记 `mechanism`、`math`、正负对照和区分竞争解释的预测。验收核对干预、可复算原件及适用范围。 |
| `confirmation` | 在 Investigation 字段之外登记 `confirmation`，包含 `baseline:{method,matching,rationale}`、`keyAblations` 与逐项 `ablations`、独立种子 `seeds`、`corroboration:{task,basis}`、`metric:{name,unit}` 与 `uncertainty:{method,conditions}`。独立复核任务须有实际 `acceptance` 依赖。 |

`discovery` 与 `advance` 的 `data` 可指定 `mode`。已完成但待复核的探索结果保留在探索记录中。同一问题下，独立且已批准的后续探针仍可被选择。依赖其独立验收的任务继续等待。已提交实验的模式、父协议及验收记录永久保留。

## 操作入口

| CLI | OMP 工具 | 必需资料 |
| --- | --- | --- |
| `tasks science-question <file>` | `research_project` 的 `science_question` | `id`、`question`、`scope`、`hypotheses`。每条假设含 `id`、`mechanism`、`conditions`、`falsifier`。可选 `risk`、`analogy`、`parent`、`alphaPpm`、`importantPairs`、`knowledgeScope`。 |
| `tasks science-experiment <file>` | `research_project` 的 `science_experiment` | 冻结任务、干预、正负对照、停止规则、预测和资源。`goal:{id,revision}` 绑定定性目标，准确率目标额外提供 `candidate`。可引用已获授权的共享设计。 |
| `tasks science-status <file>` | `research_lookup` 的 `discovery` | `question` 和剩余资源 `remaining`。用 `goal:{id,revision}` 查看目标及其现行阻塞。协作工具排除密封材料及其派生实验。 |
| `tasks run --advance <JSON>` | `research_project` 的 `advance` | `{"kind":"science","data":{"question":"known-question","goal":{"id":"control","revision":1},"remaining":{"seconds":10,"quota":0,"gpu_seconds":0}}}`。 |

自适应选择枚举每项试验的可能结果，计算扣除首次实验上界后仍可运行的最佳检查，优先压低最坏情况下剩余的解释数。每次派发运行当前一步，后续依据新的独立审查及剩余预算重新选择。等待签署或存在评审冲突时停止。Work、Timeline 和 `tasks audit` 通过选择、启动和门禁事件关联实际结果。

目标范围先于排序、证据归并和发起检查。主会话已用 `goal_focus` 选定目标时，原生派发沿用该目标与版本。用户明确要求改变当期判据时，Agent 可以用 `goal_patch` 的 `hold:true` 挂起受影响的任务。原生作业保留原尝试与产物，后续执行重新核对目标。操作者可批准或驳回待审修订。

用户委托中已经授权下一项本机科学步骤时，主 Agent 可在原始 `run` 的 `continuation:{id,revision,question,remaining,mode?}` 附上该范围。普通进度或取证询问答复完成后，系统按当前审批、依赖和资源限制使用一次授权。暂停、目标切换或含糊的控制输入会使旧授权失效。适用范围为当前会话内的同一执行目标和零额外模型额度、零 GPU 秒的续步。

`rc.7` 的两步原生实研验证先运行一个能排除样本数解释的对照。验收后在同一会话运行第二项检查，排除只在浮点计算下出现的解释。每次运行一个已批准 CPU 作业。独立双盲及精确 CPU 判据验证联合删除反例，记录源行、同样本量对照和剩余解释。公开开发结果及作用域见项目 `research/STATE.md`。

独立审查者以 `tasks attest <task> acceptance <review.json>` 提交。`review.json` 绑定登记所得 `protocol`，`checks` 为 `code`、`math`、`mechanism`、`fairness`、`statistics`、`conclusion` 各提供 `passed`、`observation` 与当前制品 `witness`。另记录 `note` 和已登记的 `outcome`。拒绝时设置 `failure`，以 `evidence` 门禁登记。`pairedSign` 指定 `alphaPpm`、`conditions`、差值单位 `unit` 和冻结的单位次序 `units`。审查的 `pairs` 按该次序提供 `unit` 和字符串型 `difference`。较早停止时只接纳跨越预注册阈值的完整前缀。条件零假设和单位独立性由评估者核实。

### 独立 evaluator 签署

私有案例、验收程序和签名私钥由独立 evaluator 保管。操作者通过 `tasks science-experiment` 增加 `custodian`，提供 OpenSSH Ed25519 `publicKey`（不带注释）、`evaluatorSha256` 和 `casesSha256`。同项目内，同一封存案例清单散列只登记一次。登记的封存任务与 Harness² 开发组互斥。签名在本机用 `ssh-keygen` 校验。

直接取证、认领及恢复携带、盲态模型首判的共同证据包，在读取正文前按路径和散列核对完整证据闭包。任一记录命中已登记密封材料时拒发整包。独立 evaluator 仍通过本地核验和签署流程检查已登记证据。

密封审查每次签署时都会在私有账本保留该代次的路径与散列。换签和撤签只更改现行验收权威，旧文件路径和同散列副本继续受保护。旧账本的现行门禁在首次变更时登记。已由旧版移除的记录仍按历史事件中的散列保护，缺失的路径无法从事件恢复。调用协作工具的进程与独立 evaluator 仍需按操作系统权限隔离。

评估者根据 `science-status` 返回的 `review_target` 核对制品、收据和 `completion`。签署对象包含 `review`、`evaluatorSha256`、`casesSha256` 与 `completion`。以 Python `json.dumps(signed, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")` 生成待签字节，不加换行。用 `ssh-keygen -Y sign -f <评估者私钥> -n research-ultra/science-review/v1 <待签文件>` 生成签名。提交给 `tasks attest` 的 JSON 形如 `{"signed": {…}, "signature": "<完整 OpenSSH 签名文本>"}`。账本分别标识 `signed_custodian` 和 `operator_attestation`。普通工具关闭的模型首判可提供反证线索，科学验收须走本节或上一节的见证检查。

## 方法取舍

| 方向 | 设计结果 | 依据 |
| --- | --- | --- |
| 假设演化 | 采用相对性评价、分支和可反驳解释。用独立首判和共同证据治理共识，再围绕争点执行能区分解释的实验。 | [Co-Scientist](https://doi.org/10.1038/s41586-026-10644-y) · [Virtual Lab](https://pubmed.ncbi.nlm.nih.gov/40730228/) · [Robin](https://www.nature.com/articles/s41586-026-10652-y) · [The Cost of Consensus](https://arxiv.org/html/2605.00914v1) |
| 连续否证 | 逻辑矛盾在已验收条件下更新假设集合。随机性或统计推断明确配对单位与条件零假设，单独报告效应、有效样本和完整尝试。 | [POPPER §2.3](https://raw.githubusercontent.com/mlresearch/v267/main/assets/huang25n/huang25n.pdf) |
| 实验前沿 | 已知结果集合时比较最坏仍剩解释数、分离的关键假设对及时间、费用、GPU 上界。评估者有可信似然和先验时可再比较决策价值与贝叶斯信息增益。 | [`experiment_design.py`](assets/agent/research-ultra/experiment_design.py) · [贝叶斯实验设计](https://doi.org/10.1214/ss/1177009939) |
| 实验树和语义 | 用父节点和可复算制品记录探索。用同种子、同资源的单变化消融测试因果解释。先查机制约束，再检查可复现结果与论文主张。 | [AI Scientist-v2](https://github.com/SakanaAI/AI-Scientist-v2) · [Agentic Scientist §3.3–3.5、§4.3](https://arxiv.org/html/2610.18933v1) · [发布说明与初始反例](https://pub.sakana.ai/agentic-scientist/) |
| 证据图与跨领域 | 将实体、来源、活动和作用域绑定至账本与确切版本。用精读查适用条件、歧义和反例。判别结构类比需要不变量和足以破坏它的最小变化。 | [SciAgents](https://pmc.ncbi.nlm.nih.gov/articles/PMC12138853/) · [ResearchAgent](https://aclanthology.org/2025.naacl-long.342/) · [SciFact](https://aclanthology.org/2020.emnlp-main.609/) · [Workflow Run RO-Crate](https://www.researchobject.org/workflow-run-crate/) · [跨学科研究](https://proceedings.neurips.cc/paper_files/paper/2025/hash/8066ae1446b2bbccb5159587cc3b3bcc-Abstract-Conference.html) |
| 数学与负知识 | 先冻数学和代码的对应量及单位。使用有理算术、符号验证、Autograd/JVP/VJP 或独立有限差分，从极端输入与负对照定位错误。按机制、设计、实现、数据、容量、优化、统计和评估留失败证据。 | [RU 历史秩一反证](READINESS.md#可复用的真实证据和反例) · [Agentic Scientist 报告与受限消融](https://arxiv.org/html/2610.18933v1#S6) |

## 序贯统计边界

POPPER 的结论依赖主零假设蕴含各子零假设、条件有效性和可适应停止。观测到配置失败或相同采集的多次读取，不能把其副本当下一次随机试验。本机配对符号 e-process 对每个预注册独立单位的有向差值取符号，在条件零假设 $P(+\mid\mathcal F)\le P(-\mid\mathcal F)$ 下，增量为 $3/2$、$1/2$ 或 $1$（平局）。条件期望不超过 1。通过阈值 $1/\alpha$ 的首次时点，按预注册 alpha 计入多重比较额度。统计结论限制在该子问题与设定的差值尺度，标明效应与样本数。原始差值、执行失败和复用单位必须保留。相同图表换种子标签不改变独立单元。条件假设和独立技术审查由评估者签署。

反例包括在零假设下筛选符号后才提交，以及把一次抽样中的一个共享扰动当作十次配对。成功的数学闭合也要标明外推边界，例如二维等权下的秩一结论不可直接替换任意权重与坐标变换。缺可靠概率模型时使用确定性对比前沿，避免虚定精确的信息量。

## 两层改进与科学采用门槛

内容探索记录实际出现的机制失配、错对照、缺必要控制和新反例。Harness² 通过相同冻结任务和独立判据试验不同科研方法的执行，组合后再核验。复用时将科研发现的适用条件与流程经验分开验证。只有后续不同来源的执行改变科研行为并通过独立验收，才增加迁移证据。失败、拒绝和未完成保留在各自台账。

| 阶段 | 基线和否决 |
| --- | --- |
| 工程与语义 | 候选测出目标值且实现违反机制时仍拒绝。先通过相同来源转配对、证据失效和冻结判据检查。 |
| 任务能力 | 重现稳定方案已查证的事实与独立反例。FIRE-Bench 检索科学洞见，EurekaBench 同时检查机制约束、预测和洞见，ScienceAgentBench 与 CORE-Bench 补执行及复现。以研究任务族为单位。 | 
| 固定预算与扩展 | 冻结问题、授权和评价协议。单个 Sol MAX、稳定 RU、原生独立并行及共享协作分别对照。包含失败、维护、推理、并行等待和核验。增预算对照另计。 |
| 独立封存 | 独立 evaluator 保管私有科学任务、结果与规则。评估只允许冻结提交，任务族和采集不重叠。MI-2、DS-LVCN 等私有课题须先准备经授权且真正能区分机制的例子。 |
| 持久迁移 | 同改进器有无经验比较下一实际动作。记录先验精度、作用域及负结果，无动作差异时记录空效应。 |

来源：[FIRE-Bench](https://proceedings.mlr.press/v306/wang26d.html) · [EurekaBench](https://eurekabench.github.io/) · [ScienceAgentBench](https://hal.cs.princeton.edu/scienceagentbench) · [CORE-Bench](https://github.com/siegelz/core-bench)。
