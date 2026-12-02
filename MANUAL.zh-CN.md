# Research Ultra 中文操作手册

## Agent 操作索引

主 Agent 和子 Agent 都可用 `read` 打开 `skill://research-ultra` 和发行手册。共享项目工具面向当前 checkout 的主 Agent 与获准的 `research-collaborator`、`research-challenger` 子 Agent。可用工具取决于启动选项、角色和项目授权。独立只读角色按自己的工具清单工作。工具或操作不可用时，向负责的主 Agent 或操作者交接，由有权的一方执行。

以当前会话的工具参数说明为准。`research_project`、`research_lookup`、`research_network` 接收 `{"operation":"…","data":{…}}`。`research_graph` 和 `research_principles` 另外接受顶层 `key`，用 `help` 查看操作参数，为写入提供稳定键。`todo` 直接使用 `op` 和该操作的字段。需要发行 CLI 时用 `status --paths` 定位当前 `research_ultra.py`，在绑定项目内按子命令的 `--help` 和对应指南操作。审批、发布、派发和验收分别遵循各自的权限及门禁。

| 要完成的动作 | Agent 入口 | 详细指南 |
| --- | --- | --- |
| 找计划和任务，核对交付 | `research_lookup board` 可按项目、任务索引、所选计划或确切版本读取。`deliverable` 打开提交及审核状态，`todo view` 查看当前共享计划。 | [找回共享任务](#找回共享任务) · [控制中心](CONTROL-CENTER.zh-CN.md) |
| 加入项目、拆分和认领共享工作 | `research_project join` 加入，`define` 登记，`revise`、`reopen` 更新版本，`assign`、`claim`、`finish`、`release`、`cancel`、`transfer` 按当前修订和认领代次操作。拆分后通过原生 `task` 委派，使用各自的任务 ID。 | [共享研究项目](#共享研究项目) |
| 管理原生 Todo 或私有清单 | `todo` 的 `init`、`append`、`view` 管理计划，`start`、`done`、`drop`、`release`、`assign`、`order` 操作共享任务。私有清单用 `local:true`，此模式支持 `rm` 和 `import`。确需共享时显式 `publish`，新任务照常验收。 | [共享 Todo](CONTROL-CENTER.zh-CN.md#正常对话中的共享-todo) |
| 跟踪目标、候选和验收 | `research_lookup goal` 查状态、当前焦点和关联工作。`research_project goal_create`、`goal_focus`、`goal_link` 对齐现有任务，`goal_patch` 提交待审修订，`goal_candidate`、`goal_note`、`goal_score` 记录候选与依据，`goal_complete` 核对独立验收后完成。操作者用 `tasks goal` 管理修订与确证发布。 | [目标和治理](CONTROL-CENTER.zh-CN.md#目标治理和训练) |
| 登记科学问题、对照和有界续步 | `research_project science_question`、`science_experiment` 冻结范围和预测，`research_lookup discovery` 查看实验前沿。主 Agent 用 `advance` 的 `kind:"science"` 选择一步。原始授权内的一次续步随 `run` 提交 `continuation`，`goal_continue` 按当前目标版本及用户授权续办或暂停。CLI 对应 `tasks science-question`、`science-experiment`、`science-status`。 | [科学发现](SCIENTIFIC-DISCOVERY.zh-CN.md) |
| 核对科研行为和治理建议 | `research_lookup behavior` 查当前模式及建议，`research_project behavior_respond` 以证据反驳或关闭不适用的建议。模式启停及覆盖交给操作者使用 `tasks behavior` 或治理页。 | [目标和治理](CONTROL-CENTER.zh-CN.md#目标治理和训练) |
| 登记、审批和派发本机作业 | `tasks submit` 登记计划，`approve` 和 `unapprove` 管理授权，`attest` 和 `revoke` 管理独立门禁。主 Agent 用 `research_project run` 或获准的 `/research run` 派发既有目标，子 Agent 提供计划或已审批 ID。获准的 CLI 工作流使用 `tasks run`。 | [通用编排](TASKS.zh-CN.md) |
| 查队列、资源、尝试和收据 | `tasks status`、`inspect`、`queue`、`resources`、`log`、`audit` 和原生 `/jobs` 各从相应来源读取。经授权的队列调整走 `tasks queue`，外部节点使用 `tasks adopt`、`finish-external`，确证进程已停止后的恢复使用 `tasks recover`。独立运行和现有收据用 `run.py`，其中 `run.py verify` 核对归档完整性。 | [通用编排](TASKS.zh-CN.md) · [GPU 遥测](GPU-TELEMETRY.zh-CN.md) · [实验与收据](#2-沿科学问题工作而非增加推理次数) |
| 回取项目证据和恢复工作态 | `research_lookup knowledge` 查项目内已发布证据元数据，`packet` 以确切版本取证。`research_project checkpoint` 保存工作态，`park` 保存并释放认领，`research_lookup restore` 按现行证据恢复。用 `tasks evidence-publish`、`evidence-withdraw` 处理正式发布或撤回。 | [共享研究项目](#共享研究项目) |
| 检索和固定跨项目 RU-SKB | 已启用知识工具时，用 `research_lookup knowledge_search` 查定位、`knowledge_open` 取确切版本，`research_project knowledge_link` 固定为本地证据。`tasks knowledge-*` 供获准的登记、发布、链接、绑定及撤回。 | [RU-SKB](RU-SKB.zh-CN.md) |
| 查图谱、版本和原始执行证据 | `research_graph search`、`get` 定位授权记录，`graph`、`edge` 查谱系和关系，`evidence:open` 以来源证据 ID 和版本回查。用 `help` 查看草案、修订和证据操作。交接时按需查 `common:maintenance`、`common:updates`，用确切来源处理维护记录。 | [RPG 与 RKG](RPG-RKG.zh-CN.md) |
| 核对生效原则并记录决策 | `research_principles effective`、`conflicts`、`get` 读取当前适用规则，`help` 查 `propose`、`revise` 等操作。`common:decision` 记录理由与知识版本。批准、例外及维护可交由操作者通过 `assets` CLI 或对应管理工作台执行。 | [RPG 与 RKG](RPG-RKG.zh-CN.md) |
| 联络项目内成员 | `research_project send`、`subscribe`、`unsubscribe`、`ack` 处理任务通信。`research_lookup inbox` 查摘要或打开确切消息／通知，`research_lookup wait` 有界等待项目账本提交。 | [共享研究项目](#共享研究项目) |
| 跨会话联系、组队与交付 | 用 `research_network contact` 按项目名联系并申请缺少的权限，`discover`、`profile`、`match`、`subscribe`、`team` 处理获准的发现和组队。`send`、`inbox`、`wait`、`ack` 处理投递和回复，`request`、`respond`、`bind`、`deliver`、`reopen` 管理委托及后继。 | [协作与科研影响](COLLABORATION-IMPACT.zh-CN.md) |
| 核对跨项目权限及接续收据 | `research_network access_request`、`access_status` 处理操作授权，`start_session`、`resume_session` 按明确授权发起原生会话操作，`session_status` 核对已发出的请求。操作者用 `network` CLI 检查、授予或撤回权限，核对原收据或接续委托。 | [协作与科研影响](COLLABORATION-IMPACT.zh-CN.md) |
| 查界面状态、来源链和发行健康 | Agent 查对应的工具结果与收据。`/research` 的 Work、Timeline、Governance 等页面供操作者查看，`impact report`、`query`、`chain`、`export` 和 `health` 提供获准的观测；`doctor`、`status --paths` 查发行状态。索引缺失时按原件核对。 | [控制中心](CONTROL-CENTER.zh-CN.md) · [协作与科研影响](COLLABORATION-IMPACT.zh-CN.md) |
| 接续上下文、记忆和用量 | 优先按 `read` 的范围精确回取，检查 `claim`／`restore` 的 Carry 状态。显式启用后按相应清单使用 `clm_packet` 或 `research_view`、`/research-carry` 和主 Agent 的 `research_project offload`。用 `retain`、`recall` 管理已核验的项目记忆指针。`budget` 和 `audit` 分别估价和读取观测。 | [长任务与恢复](#3-长任务记忆缓存与恢复) · [CLM](CLM-STUDY.md) · [上下文预算](CONTEXT-BUDGET.md) |
| 独立审查和方法开发 | 用原生 `task` 召集独立角色，关键证据按需请 Advisor 核对。封存首判走获准的 `tasks blind-*`。项目 Harness² 用 `research_project harness_enroll`、`harness_stage`、`harness_transfer`，`research_lookup harness_inspect` 查制品及验收，主 Agent 用 `advance` 的 `kind:"harness"` 派发一步。项目 CLI 对应 `tasks harness-*`。专项 Lab 用 `lab.py stage` 冻结候选、`probe` 做配对对照、`show` 回查，操作者按独立验收决定晋升。 | [科学发现](SCIENTIFIC-DISCOVERY.zh-CN.md) · `skill://research-harness` |
| 安装、启动和回滚 | 发布管理交给操作者。发行管理器提供 `install`、`doctor`、`status`、`launch`、`rollback`、`uninstall`、`pack`，Agent 按已启用的工具工作。 | [安装与启动](#1-选择发行包验证启动) · [发行核验](RELEASE-VALIDATION.zh-CN.md) |

### 找回共享任务

在已加入且绑定正确 checkout 的会话中，按意图向 `research_lookup` 传入以下任一 JSON。示例 ID `spectral-check` 和修订 `3` 需换成现有记录给出的值。`scope:"plan"` 单独使用。

```json
{"operation":"board","data":{}}
```

项目概览最多返回 48 项，`limited:true` 表示还有条目。`tasks[].id` 是后端 ID，工作原文、依赖和证据在概览中可能只显示预览。查询概览或当前计划之外的任务时，用下列入口遍历有权读取的项目任务。

```json
{"operation":"board","data":{"scope":"ids"}}
{"operation":"board","data":{"scope":"ids","after":"<上一页的 next_after>"}}
```

任务索引按 ID 排序，每页返回最多 64 个 `tasks[]` 条目，包含 `id`、`title` 和 `parent`。将返回的 `next_after` 原样填入下一页的 `data.after`，直到其为 `null`。索引需要项目成员权限，沿用共享计划的封存排除规则。受保护的任务及其派生工作既不出现在索引条目中，也不会出现在下一页游标中。

```json
{"operation":"board","data":{"scope":"plan"}}
```

读取当前分支所选的共享计划，返回根 `plan`、`revision`、`todo` 和 `nextAction`。获准子 Agent 在自己未选择计划时可沿用父分支选择。`todo` 文本中的 `@` 是显示标记。若建议的下一步正是要找的任务，可直接用 `nextAction.source.data` 作定点读取。查找其他计划中的任务时，用 `scope:"ids"`。

```json
{"operation":"board","data":{"task":"spectral-check"}}
```

```json
{"operation":"board","data":{"task":"spectral-check","revision":3}}
```

将账本 `tasks[].id` 原样填入 `data.task`。从共享计划的 `@id` 文本取得 ID 时去掉显示前缀 `@`。按精确读取得到工作原文、依赖、当前修订和有界历史，查询旧修订时加 `revision`。若返回 `history_before`，用 `data.before` 续读该任务历史。

1. 遇到 `unknown task`，先核对原工具调用的实际参数及当前 schema。`data={1 keys}` 只显示字段个数，键名及取值以实际调用为准。确认会话绑定的项目和要查的范围。私有清单用 `todo` 的 `{"op":"view","local":true}` 查当前分支，私有条目使用清单原文。
2. 已知确切 ID 时直接定点查询。只知道显示标题或清单位置时，可先看所选计划。概览不完整或所选计划未列出任务时，用 `scope:"ids"` 分页核对标题和父任务。找到唯一匹配后用原样 ID 定点读取，核对返回的修订与调用意图，再决定是否继续原操作。仍有多项匹配时报告歧义和候选。
3. 正确项目的定点查询对确切 ID 返回 `unknown task` 时，该 ID 未登记。从索引首页查到 `next_after:null` 仍无匹配时，报告当前可见范围内查无匹配。`unknown task revision` 表明任务存在，需要核对版本。绑定不符、权限不足、后端不可用或只有不全的视图时，报告已核对的范围。找回过程使用只读查询，另行登记或发布共享工作须来自明确授权。

## 1. 选择发行包、验证、启动

0.3.4 已在 Windows 上核验。安装需要 Python **3.12+**、PATH 上的原生 OMP **19.2.0**（`omp.exe`）和 Git。解压已核查散列的 ZIP 到长期保留的工具目录，保留旧包和快照。 [下载与校验](README.md#快速开始) · [GPU 指南](GPU-TELEMETRY.zh-CN.md)

```powershell
python -B research_ultra.py install
python -B research_ultra.py doctor
python -B research_ultra.py status --paths
```

`doctor` 用本地测试值验证角色、Advisor、已加载的 Skill 路径、手册可读性和本机后端。`ready` 表示现有实例通过探针，`uninitialized` 表示尚未建立，`unenrolled` 表示当前项目未登记，`unavailable` 表示探针失败。支付可用性另由网关确认。通过自己的终端凭据机制设置 `PIXEL_API_KEY`。工作目录切到可信的科研项目根。自定义 `--root` 写在子命令之前，并在安装、状态和启动中选择同一个根。

```powershell
$ru = (python -B research_ultra.py status --paths | ConvertFrom-Json).launcher
python -B $ru launch
python -B $ru launch -- config path
# 在调用方已决定科学预算后，才按需要设置实际数值：
python -B $ru launch -- --max-time 20m --warn-cost 2 --max-cost 3
```

最后一行只是 CLI 示例，不是推荐额度。`--max-cost` 是本地费用门，在途请求可超限；实际额度从网关确认，保留核心 MAX、必要反证和 Advisor 预留，不用并发限制充当硬钱包上限。现有普通 `omp`、全局配置及其数据库不迁入。所有团队新装要单独走上述检查；符号链接、项目 `.omp`/扩展与发布完整性并不能替代权限隔离。

**Alt+X** 打开全屏控制中心，`←` / `→` 切页，`Esc` 或 `q` 返回原草稿。`/research progress` 或 `/research work` 显示科研目标和当前作业。批量、训练、数据与分析任务通过通用编排显式登记和审批，`/research run <ID>` 复用原生后台完成唤醒。打开界面只读取本地状态。[控制中心](CONTROL-CENTER.zh-CN.md) · [通用编排](TASKS.zh-CN.md)

`/research rpg` 查看生效原则。`/research rkg` 查看知识索引。两页按 `z` 打开管理工作台。正式权限、收据和迁移操作见 [RPG 与 RKG](RPG-RKG.zh-CN.md)。

主 Agent 与子 Agent 通过原生 `read` 打开 `skill://research-ultra` 或具体手册，例如 `skill://research-ultra/RU-SKB.zh-CN.md`。工具权限由当前角色、项目绑定和启用选项决定。

### 共享研究项目

在可信科研项目目录使用 `launch`。交互会话默认加载 `research_project` 与 `research_lookup`。复杂问题由主 Agent 按可拆分的问题和反证需要组队。首次加入时创建项目账本。单次训练、评估及多阶段本机实验均默认走[本机队列](TASKS.zh-CN.md#本机队列)。子 Agent 把计划或已审批任务 ID 交给所属项目的主 Agent 派发。`launch --no-project-tools` 可停用项目协作。

从别处启动时可用 `launch --project <项目目录>` 显式选择工作目录，避免将其他项目的 Todo 与当前会话清单混用。

同一安装根中的不同项目可按名称联系。向 Agent 说出目标项目和要核对的问题即可发起，接收端只对缺少的权限弹出确认。 [跨会话协作](COLLABORATION-IMPACT.zh-CN.md)

| 操作 | 输入与效果 |
| --- | --- |
| `join`、`board` | `research_project join` 建立或加入当前项目账本。`research_lookup board` 读取项目概览、可分页的任务索引、所选计划和确切任务版本，见[找回共享任务](#找回共享任务)。 |
| `define` | 每项须有 `id` 和 `work`。`work` 保存最多 16,384 个 Unicode 字符的完整 Markdown 任务。`spec.goal` 等字段用于补充结构。可选 `title`、`parent`、`phase`、`group`、`deps`、`evidence`、`spec` 和 `replication`。`parent` 组织树，执行或验收约束写在 `deps`，证据使用 `[[id,version]]`。`group:true` 声明不可认领的阶段。 |
| `assign`、`revise`、`reopen` | 分配给其他 Agent 时提交当前修订 `expected`、认领 `fence` 和 `to`。修订提交 `expected`、`reason` 和 `changes`，改动已认领任务还需现行 `fence`。`reopen` 保留旧交付和审核记录，受冻结的非盲科学任务以明确的 `successor` 和新 `science` 登记继续。 |
| `claim`、`finish`、`transfer` | 用 `task` 认领并取得 `fence`。认领尝试携带已发布的完整证据，容量按活动窗口和原生维护阈值计算。`reserve` 预留输出与审查额度，省略时用模型输出上限。`carry:false` 仅认领。通过 `carry.status` 核对接纳结果，否则精确回取。子任务需要同一 Agent 槽时，先保存工作态并释放或完成父任务，再委派。交付和转交使用当前 `task` 与 `fence`。 |
| `send`、`inbox`、`ack` | `send` 使用 `to`、幂等 `key` 和 `text`。可附 `task`、`replyTo`、`topic`、`priority` 和 `evidence:[[id,version]]`，也可通过 `science` 引用科学问题和冻结协议。用 `to:"subscribers"` 向任务订阅者发送。回复沿用任务及原受众。同根直投用 `visibility:"operator"` 显式授权面板显示原文。`inbox {task,replyTo?,mode:"summary"}` 浏览摘要，`inbox {message:id}` 精确读取已投递原文，确认后仍可回查。`ack` 接受 `messages` 或 `notices` ID。 |
| `subscribe`、`wait` | 先订阅需要后续动作的任务。`research_lookup wait {task,kind?,replyTo?,after?,seconds?}` 等当前收件人可处理的已提交事件。`after` 是排他的账本事件序号，`kind` 可选 `message`、`notice` 或具体通知类型。`ready` 返回事件和对应的消息／通知 ID，随后取证、判断并确认。`seconds:0` 仅核对当前快照。默认等 60 秒，同一会话同时只允许一次等待。 |
| `checkpoint`、`restore` | 所有者提供 `task`、`fence`、上一个修订号 `expected`、`action`、`focus`、`next`、`obligations`。恢复工具读取当前版本的已有义务和原件引用。`action` 记录模型的上下文决策。 |
| `park` | 使用 `checkpoint` 的参数，在同一事务中保存工作态并释放认领。用原生 `wait` 收到子任务结果后，重新认领并记录新 `fence`。恢复时默认尝试携带现行证据闭包。`{task,carry:false}` 只返回已核验的检查点。闭包变化时，两种模式均以 `checkpoint_evidence_changed` 标识旧义务已经失效。默认模式尝试在同一结果带回现行正文。 |
| `packet`、`knowledge` | `packet` 按任务或 `[[id,version]]` 完整取证，`reserve` 为预留的头寸估计。`knowledge` 用 `query` 查已发布元数据，收到命中后用精确包核对。 |
| `deliverable` | 按 `task` 打开其他成员提交的发现及独立验收状态。用 `send` 把任务 ID、证据版本和争议点直接发给相关成员。 |
| `run` | 主 Agent 以 `{"targets":["已获准任务"]}` 注册原生完成事件。调度器使用独立执行、证据和审核门禁。 |
| `advance` | 主 Agent 提供 `{"kind":"science","data":{"question":"known-question","remaining":{"seconds":10,"quota":0,"gpu_seconds":0}}}` 或 `{"kind":"harness","data":{"episode":"dev-case","seconds":10}}`。返回原生作业 ID。以完成、产物及审查记录为准，再确认剩余授权。 |
| `offload` | 从 `launch --context-offload` 启动。主 Agent 用当前认领保存 `action:offload` 检查点，再提交 `task`、`fence` 和 1–8 个早期 `packet` 调用 ID。每次投影核对当前认领、检查点修订、必需证据和在途工作。释放、改存检查点或原生维护边界结束投影，原文可从 journal 恢复。 |

`define` 每次原子提交 1–12 项。已确认拒绝的批次按返回的 `data.tasks[n]` 或字段位置修正，再用同一批任务 ID 提交。调用结果未确认时，先按[找回共享任务](#找回共享任务)定点核对原 ID 是否已登记及其内容。

原生提示边界会用简短指针提醒已加入的 Agent 有未读消息或工作通知。同根紧急直投可尝试原生唤醒。信箱保留其它线程、暂离、关闭或代次变化期间的投递。普通消息和回复可以满足对方显式等待的任务或回复条件。任务转交、依赖释放、证据撤回、已订阅实验或外部作业完成及实际独立拒绝可生成按任务和受众限定的通知。投递、接收工具返回、确认和后续科研行动分别留痕。

平常浏览摘要，按 ID 取原文，再用 `packet` 加载需要的精确证据。已处理的回复可继续按原 ID 引用。等待失效或会话退出时，重开同一 transcript 后查询当前信箱。完成状态以账本、产物和验收记录为准。

协作子 Agent 需要拆分新的独立问题时，先 `define`，再用原生 `task` 派遣。递归深度默认最多 3，主会话为第 0 层。使用共享 Todo 中的任务代次从 `park` 继续。`research-falsifier` 用于原生独立反证。需要严格隔离的双臂首判时使用封存入口。

操作者用 `tasks evidence-publish <publication.json>` 发布已检查的证据。文件包含 `id`、`expected`（首次为 `0`）、`subject`、`acquisition`、`unit`、`category`、项目内 `path`、`sha256`、`lines` 和可选 `requires`。用 `tasks evidence-withdraw <id> <version> <reason>` 撤回。证明文件和 `tasks attest <id> acceptance <proof>` 记录独立验收。撤回以后，受影响的结论和后继须按现行证据重新登记。旧字节、事件和交付留档。

普通协作成员可以访问项目已公开的材料。需要保护首判时，用 `tasks blind-enroll <spec.json>` 预登记共同问题和已发布证据。登记字段为 `id`、`question`、`evidence` 和每个 Agent 的 `outputTokens`，可选 `wallSeconds` 为 15–600 秒，默认 65 秒。新登记会冻结一份带版本的通用科研原则。有证据传输和两笔请求的授权后，运行 `tasks blind-run <id> --authorize-pixel`。Sol 和 Astra 在各自独立的无工具 OMP 会话中收到同一份问题、证据和通用原则。`tasks blind-status` 显示封存状态。两份有效报告齐备且证据仍为现行版本时，`tasks blind-reveal` 发布报告。中断保留原尝试身份及已观测终止原因。

登记科学问题、实验和独立审查按 [科学发现手册](SCIENTIFIC-DISCOVERY.zh-CN.md) 操作。安装候选后以 `tasks science-status` 查看当前判据和实验前沿。

在同一安装根登记来源和接收项目后，普通协作工具可检索有明确受众的 RU-SKB 条目。选择确切版本和适用条件，以本地证据引用挂到任务上。读写例子、撤回和使用开关见 [RU-SKB 操作手册](RU-SKB.zh-CN.md)。

## 2. 沿科学问题工作，而非增加推理次数

1. 在 `research/STATE.md` 冻结问题、重要自然/负对照、可能改变科学结论的观测、数据/代码版本、资源上限及谁验收。原始结果、失败和反证保留在可回查位置。
2. Sol 做推导与可测预测，Astra 用同版原件独立找反例；**先封存各自首判再交换争点**。条件式加入实验设计者或 Advisor，不广播完整对话。Advisor 检查关键主张、单位、缺控制、错引或复现；不能代替独立验收，也不把意见一致当成功。
3. 若已有结果能区分假设，先验收并复用。否则选能改变下一步的最小试验，不按便宜程度单排。`experiment_design.py` 接受预冻结的假设、每项可能观察类别、重要竞争对、已独立验收的结果，以及扣除已扣/在途/核心预留后的秒数、quota、GPU 秒上限。它列出未被其它候选支配的试验，不执行实验、不判定假设真假，也不声称贝叶斯信息量。预算内有更高判别力和科研价值的方案可以有更高费用。
4. 用本机队列派发已授权的实验计划。在干净 Git checkout 冻结可信命令、种子和输入字节，并登记资源、超时及独立输出路径。先做小型 CPU 对照，再按明确授权申请长程或 GPU 资源。完成后核对执行记录、产物和验收，使用 `run.py verify` 只读核对已有收据。

```powershell
$tools = Join-Path (python -B $ru status --paths | ConvertFrom-Json).agent 'research-ultra'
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

从可信新包执行 `install`、`status --paths` 与 `doctor`。安装、升级和回滚先校验版本快照及受管资源，再切换激活版本。现有训练继续由原作业拥有者监督，使用原版本驱动和资源预约。需要回退时，用**最新管理器**执行 `rollback`，再检查 `status --paths`、`doctor` 和 Skill 读取。遇到缺失的受管手册，使用同一可信发行重新执行 `install`。遇到内容漂移，先保留改动并恢复已核对的原版。`uninstall` 仅撤销受管资源，保留私有配置、会话和快照。

**选择性迁移。** 接收方在目标机器用同一发行 ZIP 安装，运行 `status --paths` 和 `doctor`，再按授权迁移项目证据。可完整转交的收据包含 `spec.json`、`result.json`、两份日志和声明的 `artifacts/`。将 `$tools` 指向 `status --paths` 输出的 `agent` 下的 `research-ultra`，再验证复制到新位置的收据。

```powershell
python -B "$tools\run.py" verify '<已授权的收据副本目录>'
```

只共享脱敏摘要时按摘要引用，不视为原收据。保留原件和散列；不转移 auth、缓存、整库记忆、留出题或个人 session 库。必须接续单个原生 journal 时，只在取得完整内容与传输授权后检查散列，在隔离安装根用副本 `--resume`，先核对未结作业，不用 `--restore` 重发。Linux/macOS 和另一操作者的真实在线接续不从本机验收外推。

## 5. 持续改进

在真实研究中记录一个高价值缺陷；冻结 stable 与候选、新鲜独立验收及安全边界。用对照确认行为，而不是接受模型自评。可组合的方案重新执行；把适用条件、反例、错误率/产出、时间、实际费用及尚不知晓的量一起记入经验。生产升版只能由独立证据和获批预算决定；有明确科研增益可接受小额增支，原来的正确项退化、重大泄漏或缓存系统性退化不能用便宜来抵账。无工具 Lab 仅晋升文本协议；宿主、模型和长任务的证据单独保留，详见 [成熟度范围](READINESS.md)。

本机资源或后端异常写入安装根的 `release-health.jsonl`。控制中心的 Harness² 和科研影响视图可以回查发现、修复与恢复事件。事件只包含发行、组件、状态、时间和定位 ID。科研收益仍需独立科学验收或配对收据。

隔离的阶段视图对照使用 `launch --clm-manifest <审核过的阶段清单>`；按[清单版本](studies/context-research/PLAN.md)使用 `research_view`。阶段指针不代表已读、仍可见或未撤回；先回取有版本绑定的原件，再作依赖判断。`context_probe.py` 仅用开发对照选择下一对照，不接受留出答案，也无权修改生产或发付费请求。出现错证、错误续步或前缀改写，停止候选，另开原生精读会话；普通发行回滚仍用新管理器。

### 可执行 Harness² 开发对照

`tasks harness-enroll <spec.json>` 固定 `id`、`family`、`cue`、`context`、`reference`、`component` 和测量版本 `acquisitions`。任务 `inputs` 固定测量及脚本、配置和模型文件。先执行参考，再用 `tasks harness-stage` 以 `episode`、`lane`、`task`、`component`、`rationale` 登记两个不同的探测操作。两项都完成后登记组合。改动参考操作的组合在 `deps` 保留原依赖，并为采用的探测各增加 `{"task":"探测任务ID","require":"acceptance"}`。组合另跑并独立验收。`tasks harness-inspect <id>` 校验制品、依赖及审查。下一轮用 `parent` 沿用已验收的组合和采集。

不同 `family` 的独立采集在 `cue`、`context` 匹配时才得到现行的迁移来源。两项新探测完成后，以 `tasks harness-transfer <spec.json>` 提交 `episode`、已审批目标 `task` 和 `rationale`。同名脚本内容变更视为新操作。重复采集身份或字节相同的副本拒绝计作独立来源。跨项目可在 `knowledge` 指定已链接的方法版本。随后用正常波次执行并独立验收。先有执行和验收，才能记录有效转用。对改进器的增量收益以同预算有无经验的独立对照判定。

已登记候选的执行可用 `advance`。`experience:false` 冻结无先前经验的第一探针选择。同一已执行探针失败要由科学审查独立记录。旧组合在缺探针签署依赖时保留历史记录，重新迁移须登记新任务和当前依赖。

本机实验通过项目账本接入。付费对照、严格盲审、自动改写生产和全局晋升采用独立的验证及授权。生产默认状态见[发行核验](RELEASE-VALIDATION.zh-CN.md)。
