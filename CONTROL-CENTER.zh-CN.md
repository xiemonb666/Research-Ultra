# Research Ultra 控制中心

`Alt+X` 打开或关闭独立全屏控制中心，`Esc` 或 `q` 返回原草稿与焦点。终端或已有键位占用 `Alt+X` 时，在聊天界面输入 `/research`。`launch --no-control-center` 跳过加载。

界面默认简体中文。面板中按 `v` 切换 English 或简体中文，编辑筛选时用 `Alt+V`。主界面可用 `/research language zh-CN` 或 `/research language en`。偏好保存在当前 OMP profile 的 `research-ultra-ui.json`。任务、消息、公式、路径和命令保留原文。

## 页面和操作

| 键 | 页 | 可见记录 |
| --- | --- | --- |
| `1` | 概览 `overview` | 主会话模型、推理强度、上下文与作业 |
| `2` | 协作 `team` | 原生 Agent 树、项目责任、Advisor 与封存评审对。按 `y` 回查 Advisor 意见，再按 `Enter` 展开 |
| `3` | 用量 `usage` | 主会话消息、主 Agent、子 Agent、Advisor、Handoff 与其他侧调用的用量、缓存、首 Token 延迟和参考估价 |
| `4` | 作业 `work` | 共享 Todo 树、原生作业、调度与资源。`7` / `8` 选择任务，`t` 看历史，`f` 聚焦，`x` 折叠，`b` 切换分组，`d` 切换详情优先 |
| `5` | 项目 `project` | 问题、竞争性假设、实验谱系、证据和验收 |
| `6` | 运行状况 `health` | OMP/Bun、数据源、策略和前台耗时 |
| `c` | 上下文 `context` | 原生窗口、维护阈值、CLM、Carry、卸载和恢复 |
| `m` | 记忆 `memory` | Mnemopi 条目元数据、主动写入与检索、RU-SKB 版本和任务绑定 |
| `h` | Harness² `harness` | 日常门禁诊断、项目 Probe 与 Compose、跨任务复用和显式 Development Lab |
| `e` | 时间线 `timeline` | 按事件来源和精确关联键回查 |
| `i` | 科研行为 `intelligence` | 核心机制证据阶段、覆盖范围、活动趋势与研究分支 |
| `a` | 通信 `communication` | 项目邮件、原生收件工具回执、回复与任务关联 |
| `g` | 硬件 `hardware` | CPU/RAM、GPU/显存、温度、功率、频率与短时曲线 |

`←` / `→` 或 `Tab` 切页，`↑` / `↓`、`PgUp` / `PgDn`、`Home` / `End` 滚动，`?` 帮助，`r` 刷新，`Space` 暂停显示。宽屏双列，窄屏单列。聊天中 `/research <页名>` 直达各页，`/jobs` 查看原生输出。`/research run [任务ID …]` 与主 Agent 的 `research_project run` 可执行获准作业。

## 正常对话中的共享 Todo

原生 `todo` 继续管理当前会话的计划，由 OMP 保存到会话分支。RU 共享 Todo 以项目 SQLite 为权威，`board`、作业页和对话中的共享任务树读取同一任务。两者沿各自的恢复合同运行，不相互写入。原生单 active 状态和分支回放来自 [OMP 19.2.0 的 Todo 实现](https://github.com/can1357/oh-my-pi/blob/5c5ecb16fa4903c09a57a84983e482d9c9c2232e/packages/coding-agent/src/tools/todo.ts)。共享认领和直投参考 [Claude Code Agent Teams](https://code.claude.com/docs/en/agent-teams)，父子委派与团队账本采用各自的关系，参见 [Codex 子 Agent](https://developers.openai.com/codex/subagents)。

`/research todo <任务ID>` 打开全文、依赖与历史。`/research todo compact|standard|hidden` 调整正常对话的密度，`phase|agent` 切换分组，`mail` 切换最近的团队消息摘要。折叠及模式保存在 `research-ultra-todo-ui.json`。阶段统计分别显示交付数量和验收数量，按当前任务 ID 各计一次。纯分组和取消任务不进入完成分母。研究进展以交付、验收及证据为准。

## 追踪和筛选

时间线与通信页支持 `w` 切换 1 小时、24 小时、7 天，`s` 切换当前会话树、当前项目历史及已授权项目。用 `/` 输入筛选，`Enter` 应用。字段包括 `actor`、`recipient`、`task`、`route`、`topic`、`session`、`kind`、`origin`、`level`、`project`。`j` / `k` 选择，`Enter` 展开，`l` 按精确关联键回查，`t` 可跳到任务记录。筛选键与语言无关。

只读索引是派生记录，可能滞后、去重 fork，并遗漏物理重试；历史项目视图的边界是此会话的 OMP 存储桶，同名路径编码碰撞不是精确项目归属。当前树依赖 transcript 路径；跨会话或缺文件不可证明归属。原生作业快照不读取可能触发模型的 widget/caption。领用资源、进程启动、执行完成及结果进入会话分开显示。按作业键关联的是同一个原生 ID；同一 ID 被重用时，需结合时间和会话判断波次。旧账本缺少该键时不按时间猜测。

科研行为矩阵、七日趋势与近期行动只统计有记录阶段的行为。原生委派、子 Agent 登记、项目账本提交的共享任务动作及通信各按其记录阶段计数。主 Agent 注册、模型选择、服务商提示锚点、原生会话规划与普通作业调度仍可在各自页面或时间线查看。阶段计数的单位是证据记录，同一次委派可以留下多个不同阶段的证据。

| 证据 | 关联及范围 | 覆盖边界 |
| --- | --- | --- |
| 团队与任务 | RU 成员根、父 Agent、任务 ID、代次及认领结算。原生 `task` 和 `todo` 取实际工具记录 | 当前运行模型与推理等级需要可验证的原生会话匹配。认领、实际运行及独立验收各有记录 |
| 通信 | 已提交消息、持久投递、数字 ID 确认、已匹配的 `inbox` 结果、显式 `replyTo` | 读取需要工具结果见证。发件人、收件人及同根直投的显式 `visibility:"operator"` 确定正文权限。仅有同一任务或先后顺序时，因果归因为未知 |
| Advisor | 原生 `advisor` 可见卡片和成对工具记录，按会话、事件 ID 回查 | 当前主分支的每批详情最多显示 4 条、每条不超过 4,096 UTF-16 单元。历史和子 Agent 只显示元数据。交付、采纳和科研影响分别需要记录 |
| 知识与记忆 | RU-SKB 项目受众版本元数据、撤回碑记、显式绑定及预登记设计。Mnemopi 项目 retain bank 和主动工具记录 | 检索及读取、预登记采用、有效科学结果分列。知识库正文和其他项目记忆不进入面板 |
| 上下文与缓存 | 原生活动窗口和前后用量、精确工具执行对、Carry 和卸载回执、OMP 模型统计 | 未保留触发原因的历史压缩显示未知。缓存用量按可观测请求统计，缺失桶不作零值，参考估价单独显示 |
| 科学结果 | 实验及问题谱系、实际派发、当前审核门禁、版本化证据和已登记回执 | 选择、交付、接受、拒绝、撤回分别定位。历史未配对结果、真实结算和因果收益仅按实际证据报告 |

跨项目需在操作者启动环境的 `OMP_RU_OBSERVABILITY_PROJECTS` 显式给出 JSON 格式的绝对项目根数组，最多 8 个。只读取授权项目中的精简科学、Harness² 与知识事件。会话归属依赖已绑定 checkout、原生路径和历史 journal 的 `cwd`，有界读取与缺失源在面板标示。

## 日常 Harness²

`h` 同时读取项目的 **运行闭环** 和 **显式开发 Lab**。启动器选择当前目录的现有账本，或最近的 Git 工作副本。首次有授权的 `join`、证据发布或计划登记可按正常流程创建账本。面板只读，空项目继续显示缺少账本。开发库从操作者的 `OMP_RU_LAB_STATE` 或项目 `research/observability.json` 显式选取。

已审批且仍在等直接评审门禁的任务，只有遇到正常波次里的真实 `blocked` 事件才进入对照。基线是调度器当时记录的第一道门禁，候选列出已执行上游的评审缺口（`acceptance`、`decision`、`evidence`）；逐边交给既有门禁函数核对，不重新执行任务。多覆盖一道且没有误报才留存；两者相同记为 `no_gain`，校验失败记为 `rejected`。每个正常波次最多一条，保留最新 64 条。没有候选时保留原流程。

后续任务须在留存之后登记、位于同一项目、具相同任务类型及评审依赖组合，且当前账本重新核对通过，`tasks status` 才附上 `harness.actions`。`reused` 表示后续波次用已验证方法发布了建议，不证明人或模型采纳，也不算新的独立对照。`h` 按 `t` 进入时间线，再按 `Enter` 查看阻塞事件、候选、复用来源与目标当前执行/验收状态。验收标记是账本记录，不重新核验制品或证据文件。确认或撤回仍经正常 `tasks attest` / `revoke`；闭环不能签名、改计划、启动作业或放行门禁。

Timeline 显示结构化的 `harness_step_selected`、`science_step_selected`、`research_step_deferred` 及原有准入、启动和完成事件。建议和执行分别核对，查看相应 `spawned` 及独立验收才认定工作实际完成。

本机对照验证的是同一快照里评审缺口能否完整列出，不是科学质量或节费。无授权不运行 `lab.py probe`、独立留出或额外模型任务。Mnemopi 仍可人工存放经过核验的证据定位；CLM/Carry 继续只接纳显式批准的资料。运行闭环不改记忆库、上下文前缀、Stable、模型路由或 Advisor。论文范式见 [Harness² §2.2–2.3](https://arxiv.org/html/2610.14224v1#S2)；这里验证的是单个运行诊断，不是论文的全套递归基准。

直接读取控制中心不会给模型追加数据。主动调用 `tasks status` 或 `tasks audit` 时，工具结果新增有界的诊断字段；既有提示、工具和已准备输入前缀不改，不据此推断 Pixel 缓存命中。

## 证据目录

默认只探查 `research/STATE.md` 和固定收据目录 `receipts/`、`research/receipts/`、`research/e…/runs/`。收据绑定和已存 spec 封条与完整的 `run.py verify`、科学采纳分别列示；不自动打开日志或原始实验制品。外部收据不会因猜测路径而纳入。可用项目根的 `research/observability.json` 声明脱敏索引：

```json
{"schema":1,"developmentLab":true,"evidence":[{"id":"phase-one","kind":"phase","state":"active","at":"2026-11-01T10:00:00Z","path":"research/STATE.md"}]}
```

`kind` 可用 `goal`、`phase`、`hypothesis`、`alternative`、`experiment`、`negative`、`obligation`、`assessment`、`decision`、`transfer`。`state` 可用 `open`、`active`、`blocked`、`recorded`、`rejected`、`accepted`、`withdrawn`。可加 `task` 关联任务 ID。`path` 只接受项目 `research/` 内的非重定向路径，只显示定位，不读取其正文。声明不是独立验证。

`developmentLab:true` 仅用于登记项目自己的 `research/lab.dev.sqlite`；也可通过 `OMP_RU_LAB_STATE` 显式选定经授权的开发库。不搜索留出数据库，不读取题目、答案及原始协议。开发对照、经验留存、Lab 指针修改互不替代，不能自动证明生产采用、真实账单或科研收益。未归属的账单只显示 `OMP_RU_BILLING_FILE` 的脱敏 Token 权限范围毛额，不算单次会话支出。

如项目已有 `lab.py pareto` 生成的评估，可把结果登记到 `research/lab.pareto.json`：`{"schema":1,"contrast":"<开发对照 ID>","at":"<ISO 时间>","result":<pareto 输出对象>}`。Harness 核对所选开发库中的对照和逐重复评分，重算全题正确的验收数、每件指标和比较结论；不一致的回执不展示。任一臂没有验收成果，只显示该门禁及验收数，不做成本比较。面板不读取账单明细、不重新对账，也不把开发对照视为生产收益。

CLM 区分配置、指针和实际工具结果。Carry 决策收据只在显式命令结束后记录尺寸及原因；旧会话没有该收据时为未知。记忆只读原生打开的项目 retain bank，不打开共享 bank、不读取正文、不发起检索。`memory_recall` 与变化交付是分支记录，银行中的 recall counter 不表示模型实际使用，历史删除并不能反向重建。

## 硬件和开销

Windows 的 CPU 利用率来自 [GetSystemTimes](https://learn.microsoft.com/windows/win32/api/processthreadsapi/nf-processthreadsapi-getsystemtimes) 的忙碌时间增量；超过 64 个逻辑处理器时仅代表调用线程的处理器组。RAM 来自 OS 总/空闲内存，另显示 OMP 常驻内存。Windows 当前/最大 CPU 频率用 [CallNtPowerInformation](https://learn.microsoft.com/windows/win32/api/powerbase/nf-powerbase-callntpowerinformation) 报告，不代表实测有效频率。没有可靠渠道可读 CPU 温度。GPU 温度、功率、利用率、显存沿用[共享采样](GPU-TELEMETRY.zh-CN.md)，GPU/显存时钟单独按设备 UUID 读取，并带各自时间，不参与准入。非 NVIDIA、驱动缺列、过期和传输不完整明确显示未知；曲线不重复采同一个 GPU 样本。

界面只读取已有数据库、会话和账本。历史查询在 Worker，开窗才读取深层来源；最多 2,048 个索引请求、2,048 个分支条目、384 个账本事件、32 个开发对照、48 个收据和每设备 32 点曲线。本会话额外原生决策只保留 128 条内存记录，不新增常驻数据库、服务、提示或 provider 请求。无可核验记录的范围统一标为缺失或不可归因，而不是零消耗。

设计参考：[OpenTelemetry 日志模型](https://opentelemetry.io/docs/specs/otel/logs/data-model/) 区分来源和关联键；[Grafana Explore](https://grafana.com/docs/grafana/latest/explore/logs-integration/) 的列表、筛选和详情。没有引入遥测后端。

检查使用 `bun test ./tests/test_control_center.ts ./tests/test_control_center_journal.ts ./tests/test_control_center_research.ts ./tests/test_control_center_todo.ts` 和 `python -B tests/test_gpu_telemetry.py`。在 Windows 安装 `pywinpty`、`pyte==0.8.2` 和可选 `Pillow` 后，运行 `python -B tests/verify_control_center.py --upgrade-from <上一版快照目录> --screens <目录>` 验证升级、回滚、项目 Harness 时间线、空项目、键位、宽窄布局和零外部模型调用。显式 native job 验收只调用本机回环。
