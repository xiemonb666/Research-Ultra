# Research Ultra 0.1.x 历史能力与升级证据

`0.1.x` 阶段最后的生产基线是 `0.1.22`，当时的直接回滚点为 `0.1.21`。`0.1.23` 归档候选含 110 项，SHA-256 `3d5851786b67b87d4440cebe89b813a959804bd883fcddd920fdeb33089a081c`。`0.2.0` 以 `rc.3` 为阶段审查基线。 [0.1.22 标签](https://github.com/xiemonb666/Research-Ultra/tree/v0.1.22) · [发行核验](RELEASE-VALIDATION.zh-CN.md)

| 能力 | 当前实现和默认状态 | 贡献、反例与采用条件 |
| --- | --- | --- |
| 安装隔离、回滚、doctor | 0.1.0 起，按发行快照、清单和独立 profile 生效。 | 0.1.22 原生 Windows ConPTY 升级和回滚通过。保持旧账本位置、个人凭据及活动会话，扩大测试到新账本并发场景。 |
| Sol/Astra MAX、独立分工、Advisor | `assets/harness.yml`、四种角色，MAX 和 agent-end Advisor 默认；Mechanism 可派独立 Falsifier。 | 原生任务、`agent://`、`wait`、Agent Hub 未形成项目级认领和科学完整性闭环。盲态和同题审查的证据需要独立。 |
| native Todo、Workpool 和 IRC | OMP 会话计划和本机原生协同可用，RU `task.crossInstance: false`。 | native Todo 是流内提示，Workpool 是批量运行，均缺项目 DAG、版本/验收绑定。IRC 的 live 事件可补通知，任务和消息权威需要可恢复来源。 |
| 通用作业编排 | 0.1.16 起，CLI 或原生 Work wave。现有用户级工作法在获准项目默认使用。 | CPU 对照串行 1.6052 s、FIFO 1.0102 s、保留 1.0000 s，均 3/3。小差不足以定优于 FIFO。原生 Agent 手动登记外部任务。GPU 不明名单、路径歧义和未知进程归属已有负对照。跨项目用工作站互斥栅栏，未实测长程公平性。 |
| GPU 遥测与安全准入 | 0.1.22 默认可观测，0.1.17 起需要新鲜已知 roster，0.1.18 修复 WDDM 初始化和共享样本，0.1.19 兼容 Python 3.12。 | 0.1.16 以多次空闲代替未知名单被撤回；同二进制只补 `PROGRAMFILES` 恢复 SMI。避免以主机 GPU 活跃推导单任务吞吐。 |
| 实验收据 | `run.py` 可信受限命令手动执行，0.1.3 起封存、只读 verify；CPU/GPU 任务支持 receipt gate。 | 完整退出、收据完整、独立结果和下一步决定有各自证据。留历史失败，复用需匹配版本、算子、样本和决策义务。 |
| Harness² 文本 Lab | `lab.py` 显式库，工具关闭的成对原生 rollout，dev/holdout/成本/晋升。 | 旧相对分提升可全臂无合格制品，修复候选每轮完整交付门。实验学习仅限 complete dev；线上或 tool-bearing 实验留独立记录。若原生臂 503 或截断，完整对照为零。 |
| Harness² 日常触发与反馈 | 0.1.23 候选，结算真实阻塞 wave 后验证直接评审缺口，复用建议。`context_probe.py` 是离线提案。 | 评审缺口 2/2 对 1/2，stage 注册后删除旧经验会使建议消失。只测到诊断和建议。Berkeley 两个改进器选择相同取证，有规则更贵；Thurber 同路径，结果合格但无识别到策略收益。 |
| CLM Packet 与阶段视图 | 0.1.0–0.1.10 显式 `--clm-manifest`，原生分组精读默认。 | 0.1.1 同真源 `9227/6861` 准备字节。0.1.5 撤回将 `focus` 对照误归为版本回取的结论。单独匹配回取两变体 `4802/5602`、`4806/5606` 字节，同样通过本机判据。结构变短与实际命中须独立测量。 |
| Evidence Carry | 0.1.8–0.1.9 显式 `--carry-plan` 和 `/research-carry`，绑定当前用户输入、版本、角色、分支和容量。 | 当前发布不确定、pending batch 超界时有保护。没有日志证据建立真实科研收益。基于串联撤回和同文异采集对照核验自动接纳。 |
| 动态预算与压缩 | `context_budget.py` 影子成本；原生 `[handoff, soft]` 默认，notes-backed 实验开关未进入生产。 | 影子重建全停止点稳健获益 0/9。长程原生固定换窗两臂合格，重建多一次回取、1,674 Token 和 268 quota。隔离分层预算允许不同意图，容量与价档不等同。 |
| 追加式工作记忆和 Context Notes | 追加式模型/工具消息和历史记录已可用，Context Notes 在隔离回环研究。 | 追加更正的准备项共同前缀 35/35；notes 更新后重开第 2 项改变。原始工具配对和结构结果可信，仍须模型真实下一动作及服务端账单配对。 |
| Mnemopi | `per-project`、关键词；自动保留、召回、LLM 和嵌入关闭。手工 `retain`、`recall`，同一项目可按关键字找。 | per-project 不能保护同项目盲态。`recallForCompaction` 路径独立于常规 autoRecall，保留盲材料不进入共享检索的规则。要用下游判断和减少重复做验收。 |
| 子 Agent 缓存与低价值辅助 | 模型/角色缓存统计可用，原生附加请求单列；预测关闭，生产 Idle Recap 曾显式关闭，预热禁用，生成式 startup skill 摘要没有开启证据。Completion Probe 保留。 | 旧 Sol/Astra 子 Agent 全部 53.12%/31.19%，删除首条后 53.64%/31.72%。首条解释不足，需测角色、实际 prepared-prefix、会话复用、动态工具、请求间隔、失败和路由。没有为旧零读补跑。 |
| Control Center | 0.1.15 起，0.1.21 全屏，0.1.22 Timeline/Context/Memory/Harness/Hardware，候选加运作 Harness。 | 原生可观察团队、工作队列和本机资源且不产生观察性请求。账单、实验运行、学习、科研收益有不同覆盖面；当前视图没有权威的合作收件、认领代次和证据改版来源。 |
| RU-SKB | 0.2.0-rc.2 将以往分散的跨项目发布整合至安装根 `knowledge.sqlite`。项目 Mnemopi 和任务账本继续服务当前会话和科研证据。 | 来源版本、审查代次和受众约束实时复用。撤回与重复采集采用独立对照。实际跨项目科研收益按 [新发行核验](RELEASE-VALIDATION.zh-CN.md) 的配对判据评估。 |

资料与可重现定位见 [Changelog](CHANGELOG.md)、[成熟度](READINESS.md)、[CLM 对照](CLM-STUDY.md)、[预算](CONTEXT-BUDGET.md)、[任务](TASKS.zh-CN.md) 和 [真实对照](studies/context-research/HARNESS-RESULTS.json)。
