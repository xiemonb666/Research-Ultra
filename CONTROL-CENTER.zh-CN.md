# Research Ultra 控制中心

`Alt+X` 打开或关闭独立全屏控制中心，`Esc` 或 `q` 返回原草稿与焦点。终端或已有键位占用 `Alt+X` 时，在聊天界面输入 `/research`。`launch --no-control-center` 跳过加载。

界面默认简体中文。面板中按 `v` 切换 English 或简体中文，编辑筛选时用 `Alt+V`。主界面可用 `/research language zh-CN` 或 `/research language en`。偏好保存在当前 OMP profile 的 `research-ultra-ui.json`。任务、消息、公式、路径和命令保留原文。

## 页面和操作

| 键 | 页 | 可见记录 |
| --- | --- | --- |
| `1` | 概览 `overview` | 主会话模型、推理强度、上下文与作业 |
| `2` | 协作 `team` | 原生 Agent 树、项目责任、Advisor 与封存评审对。按 `y` 回查 Advisor 意见，再按 `Enter` 展开 |
| `3` | 用量 `usage` | 主会话消息、主 Agent、子 Agent、Advisor、Handoff 与其他侧调用的用量、缓存、首 Token 延迟和参考估价 |
| `4` | 作业 `work` | 统一 Todo、会话作业及资源。`7` / `8` 跳转任务，`d` 查看原文，`l` 定位时间线 |
| `5` | 项目 `project` | 问题、竞争性假设、实验谱系、证据和验收 |
| `6` | 运行状况 `health` | OMP/Bun、数据源、策略和前台耗时 |
| `c` | 上下文 `context` | 原生窗口、维护阈值、CLM、Carry、卸载和恢复 |
| `m` | 记忆 `memory` | Mnemopi 条目元数据、主动写入与检索、RU-SKB 版本和任务绑定 |
| `h` | Harness² `harness` | 日常门禁诊断、项目 Probe 与 Compose、跨任务复用和显式 Development Lab |
| `e` | 时间线 `timeline` | 按事件来源和精确关联键回查 |
| `i` | 科研行为 `intelligence` | 科研机制树、证据阶段、观测范围和七日记录趋势 |
| `a` | 通信 `communication` | 项目邮箱有向图、对话、逐条投递与确认记录 |
| `g` | 硬件 `hardware` | CPU/RAM、GPU/显存、温度、功率、频率与短时曲线 |
| `n` | 协作网络 `network` | 已授权跨会话通信图、消息、委托和团队。选中就绪的跨项目会话，按 `z` 打开 |
| `f` | 科研影响 `impact` | 观测覆盖、科研贡献等级及来源链。`/` 筛选，`l` 打开事件或溯源 |
| `u` | 本机队列 `queue` | 跨会话托管作业。`Enter` 打开任务，`d` 打开批次，`b` 返回。`[` / `]` 移动批次，`{` / `}` 置顶或移底，`p` 调整所选待派发任务优先级，`x` 撤回该任务 |
| `9` | RPG `rpg` | 当前科研原则与适用范围，`z` 打开原则管理工作台 |
| `0` | RKG `rkg` | 知识索引与摘要，`z` 打开分类、图谱及衍生工作台 |
| `b` | 科研目标 `goal` | 当前目标、开发集差距、候选验证与确证发布。`z` 管理目标，`d` 查看证据或候选。 |
| `w` | 科研治理 `governance` | 当前策略版本、行为模式、可核对的阻塞与建议。`z` 启用、暂停、指定模式或处理选中的干预。 |

`←` / `→` 或 `Tab` 切页。结构化页面用 `↑` / `↓` 或 `j` / `k` 选择，`Enter` 展开，`d` 查看详情，`/` 搜索。`t` 跳转任务，`o` 跳转 Agent，`p` 按 Agent 打开对话，`l` 跳转关联时间线。`PgUp` / `PgDn` 滚动详情，`?` 帮助，`r` 刷新，`Space` 暂停显示。聊天中 `/research <页名>` 直达各页，`/jobs` 查看原生输出。`/research run [任务ID …]` 与主 Agent 的 `research_project run` 可执行获准作业。

`👥` 是 OMP 状态栏的运行中子 Agent 计数。`Alt+A` 打开 Agent Hub 查看名单。`/research run --priority 90 report` 向本机队列提交已有授权的工作，`/research queue` 直接打开跨会话视图。已运行的作业继续执行，移位在下一次资源分配时生效。命令和资源语义见 [作业编排](TASKS.zh-CN.md#本机队列)。

队列首屏按任务显示运行、派发中、就绪、受阻和需核对的条目。待派发任务同时显示可核对的前置条件或资源。开详情可查所属批次、尝试和实际指标。NVIDIA 硬件栏按 PID 去重，采样过期时标记使用上次观测值。

通信图的箭头按已披露的发件人和收件人绘制，箭头上的数字是记录数。展开通信关系可以追查确切消息编号、确认、收件箱返回和明确回复。可见范围由当前项目邮箱或已授权的 Network 视图决定。对科研影响的证明在 `f` 查看。

## 正常对话中的共享 Todo

RU 交互启动启用共享 `todo` 工具和 `/todo` 界面命令，启动配置关闭 OMP 默认 Todo。模型的 `todo init`、`todo append` 和界面的 `/todo append` 直接登记共享任务，返回稳定的 ID。会话分支保存计划引用，负责人、认领代次、交付、依赖和独立验收来自项目 SQLite。`todo view`、`/todo export` 和 `/todo copy` 共读当前计划。

共享任务树单独显示当前会话计划。历史本地清单在历史区按来源打开。可认领、已指派、已受阻、已停放、已交付和已验收有各自的状态。计算作业显示所属批次、资源准入和任务遥测。

从其他目录启动时，可用 `research_ultra.py launch --project <项目目录>` 明确绑定项目。绑定失效时 Todo 给出恢复入口。旧会话清单在历史记录中查看。

已加入项目的 Agent 可用 `research_lookup board {scope:"plan"}` 读取当前共享计划、根任务修订和建议的下一步。`todo view` 沿用同一任务选择及其当前判据和获准证据定位。无参数的 `board` 返回有界的项目概览。需要查完整任务 ID 清单时，使用 `board {scope:"ids"}` 和返回的分页游标。

`/todo focus <共享任务ID>` 选择当前计划。`/todo focus auto` 恢复自动选择。历史本地清单可用 `/todo bind <共享任务ID> [阶段序号] [清单项序号]` 换成共享任务引用。序号从 1 开始。`/todo unbind <共享任务ID>` 可以移除分支引用。`/todo history` 打开历史和并行任务。`/todo expand` 和 `/todo collapse` 调节展开程度。

Work 中按 `s`，或使用 `/todo show mine|session|whole`，切换我的任务、本会话或整个计划。`/todo order @<ID> <rank|auto>` 修改当前权限范围内的同级排序，`rank` 是正整数，数值越小越靠前。`/todo import --legacy` 导入旧清单并保留来源。有现存私有清单时，显式使用 `/todo import --legacy --replace` 才替换。`/todo publish [@plan]` 把当前私有清单登记为共享工作，独立验收沿用共享任务的正常门禁。

模型用 `todo start` 按 `@ID` 认领，再用 `todo done` 提交同一 ID、`fence` 和 `result`。界面提供 `/todo start @<共享任务ID>`、`/todo release @<共享任务ID>`、`/todo finish @<共享任务ID> <交付>`。验收者按照项目已有流程签署独立验收。导出在同一条任务上显示交付或验收状态。`/research todo <共享任务ID>` 可查看原文、依赖和历史。

## 目标、治理和训练

主 Agent 从实质科研任务中提取可独立验收的目标。`research_project goal_create` 接受 `id`、`key`、`title`、`nextAction` 和 `criterion`。准确率目标使用 `target` 和有依据的冻结 `protocol`，含评估集 SHA-256。`research_lookup goal` 读取多个目标及各自状态，`goal_focus {id,key,expected}` 选择当前 Agent 这一阶段要推进的版本。

`goal_link {id,key,expected,task,taskRevision}` 把现有 Todo 任务绑定到目标版本。已认领的任务可附 `assign:{to,fence}` 交给队友。目标页显示关联任务、负责人和验收状态。`d` 查看依据，`t` 打开关联任务。准确率候选按 Exploration、Investigation 和 Confirmation 分组，开发集成绩取经独立验收的制品。

定性目标的独立评审 JSON 含 `goal`、`revision`、`task`、`taskRevision`、`criterion`、`passed:true`、`witness` 和 `reason`。见证为 `{kind:"deliverable"}` 或 `{kind:"artifact",path}`。操作者用 `tasks attest <任务> acceptance <评审.json>` 登记。已有冻结科学验收的任务用 `decision` 登记额外的目标评审。随后 Agent 用 `goal_complete {id,key,expected,task,taskRevision}` 完成该目标。跨会话可用 `research_network send` 或 `request` 的 `goal:{id,revision}` 传递目标。[跨会话协作](COLLABORATION-IMPACT.zh-CN.md#协作和科研依赖)

操作者可用 `/research goal edit` 管理目标并批准或驳回待审修订。用户明确要求改变冻结判据时，`goal_patch` 的 `hold:true` 挂起相关工作直至审阅。`goal_candidate` 新建准确率候选，`goal_note` 记录证据和已读的跨会话 `fromNetwork` 消息。正式实验用 `goal:{id,revision,candidate?}` 绑定目标版本，准确率目标需要候选。`/research progress` 打开当前项目的目标和作业视图。

从 `/research governance` 查看 RU-RBG。`z` 中的自动模式按当前证据给出科研建议。指定模式和暂停仅作用于所选范围。可通过 RPG 的 `effect:{key:"rbg-mode",value:"radical-exploration"}` 在更广的项目、阶段或会话范围批准治理策略。每次纠偏关联原始事件和具体下一步。记录反驳理由后，该建议进入历史。科研模式和实验策略字段的说明见[科学契约](SCIENTIFIC-DISCOVERY.zh-CN.md#实验策略)。

原生协作与只读科研子 Agent 在创建时按父子会话链和子角色读取适用策略。首轮请求即可收到治理指导。访问共享任务、信箱和科研记录仍需各自的授权。

队列和 Work 从同一作业尝试读取训练进度和指标。任务详情显示样本年龄、实测进度、按划分区分的曲线，以及窗口内最小值和最大值。[训练遥测配置](TASKS.zh-CN.md#动态指标与数据通道)

## 追踪和筛选

时间线用 `w` 切换 1 小时、24 小时、7 天，`s` 切换当前会话树、项目历史及已授权项目。`/` 应用 `actor`、`recipient`、`task`、`route`、`topic`、`session`、`kind`、`origin`、`level`、`project` 等字段。通信页默认显示对话，按 `d` 查看所选消息的正文、明确回复、来源和投递记录。通信诊断保留未匹配的记录。收件工具返回和确认分别显示。模型理解与人工阅读的状态为未知。

消息详情可回查同一接收会话中能够配对的精确收件、证据版本、决策请求及其用量和已提交的回复或子任务。有匹配记录时，按 `l` 直达该请求。关联依据包括会话、工具调用和账本身份。历史记录缺少配对时保留现有消息视图。

只读索引是派生记录，可能滞后、去重 fork，并遗漏物理重试；历史项目视图的边界是此会话的 OMP 存储桶，同名路径编码碰撞不是精确项目归属。当前树依赖 transcript 路径；跨会话或缺文件不可证明归属。原生作业快照不读取可能触发模型的 widget/caption。领用资源、进程启动、执行完成及结果进入会话分开显示。按作业键关联的是同一个原生 ID；同一 ID 被重用时，需结合时间和会话判断波次。旧账本缺少该键时不按时间猜测。

科研机制树和七日趋势统计已观察到的记录。委派、项目任务、通讯和科学审查可能各有多条生命周期记录。统计明确标注单位，主 Agent 注册与模型选择可在时间线回查。展开机制可以定位原始事件和关联任务。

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

项目可读但没有符合条件的评审阻塞时，运行闭环显示正常待命。开发 Lab 只用于专项开发对照，日常科研可以在未选择开发 Lab 时运行。

Harness² 的发行健康区显示安装根日志里的异常与恢复记录。主机以版本、组件和定位 ID 标识每条记录。当前项目的评审闭环仍由任务账本提供。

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

浏览面板只读取已有数据库、会话和账本。队列移位由操作者显式触发。Worker 每次展示最近 12 个已结束批次。历史查询最多读取 2,048 个索引请求、2,048 个分支条目、384 个账本事件、32 个开发对照、48 个收据和每设备 32 点曲线。本会话额外原生决策只保留 128 条记录。浏览不发起 provider 请求。缺少记录的范围显示为缺失或不可归因。

设计参考：[OpenTelemetry 日志模型](https://opentelemetry.io/docs/specs/otel/logs/data-model/) 区分来源和关联键；[Grafana Explore](https://grafana.com/docs/grafana/latest/explore/logs-integration/) 的列表、筛选和详情。没有引入遥测后端。

Windows 终端对照使用 `python -B tests/verify_unified_todo.py --previous <已校验的0.3.1解包目录> --artifacts <新输出目录>`。使用 `pywinpty`、`pyte==0.8.2` 和 `Pillow`。验收生成原生 OMP、0.3.1 和候选版的截取图、可检索的完整终端画面及请求计数。`verify_control_center.py` 另验证原生对话框、作业和隔离升级回滚。
