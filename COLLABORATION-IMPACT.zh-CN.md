# 跨会话协作与科研贡献观测

## 启用与授权

本手册适用于同一安装根下的 OMP 会话。可用 `--root` 选择独立安装根。

在接收方 OMP 会话输入 `/network-access` 查看会话 ID。在另一项目的会话输入 `/network-access <会话ID> discover,message` 发起请求。省略权限时申请 `discover,message`。也可用 `research_network access_request {session,scopes,key}` 发起。

接收会话会弹出发起项目、会话和待授予的权限。按 `Y` 或 Enter 明确同意，按 `N` 或 Esc 拒绝。无人操作的请求保持待审。用 `/network-access status <请求ID>` 查看结果。用 `network inspect` 核对历史静默同意记录及当前授权。

批准会为两个项目增加弹窗中列出的权限。`discover` 用于发现对方会话，`message` 用于通信，`delegation` 用于委托，`team` 用于组队，`knowledge` 用于引用已发布且符合受众条件的知识，`impact` 用于查看对方的科研影响。`network enroll <project-id>` 可为项目命名，`network inspect` 可查看权限，操作者可用 `network revoke <项目A> <项目B>` 撤回。单工作站同一 OS 用户是信任边界。原件、会话 Prompt、模型密钥和评估材料保留在各自的权威来源。

普通交互启动默认启用同一项目内的跨会话协作和科研影响观测。`research_network` 可直接发现同项目会话并收发消息，贡献索引保存在当前安装根。可用 `launch --no-network` 或 `launch --no-observatory` 关闭本次会话的对应功能。`/research network` 和 `/research impact` 打开控制中心页面。作业页继续使用同一棵共享 Todo，跨项目节点从本项目的关联任务进入。

观测共享需要在请求中包含 `impact`。用 `impact report --project-id <项目ID>` 或控制中心 Impact 的 `project:<项目ID>` 筛选获权项目。跨项目读取只返回结构化观测，通信数据仍走原有收件权限。取消 `impact` 后后续查询停止。

## 协作和科研依赖

直接向 Agent 说「找 LVCN 的 Agent 帮我复核这个对照」。模型用 `research_network contact {project,text,key}` 按登记名或项目目录名定位最近活跃的主会话。简称必须唯一。按项目名联系需要 `discover` 与 `message` 两项权限。目标会话只对缺少的权限弹出确认。两项权限齐备后，系统向同一会话投递问题并返回接收方标识，Agent 可以等待回复。目标项目需要至少有一个已启动并可联系的主会话。

操作者可在目标项目中运行 `network session-grant <来源项目ID> --scope session_start`，允许来源 Agent 从登记目录新建原生会话。恢复权由 `--scope session_resume` 单独授予。`network session-revoke` 撤销相同方向及范围的授权。

Agent 用 `start_session {project,key,delegation?}` 新建目标会话，或用 `resume_session {project,session,branch,key}` 准备恢复确切分支。委托附带来源任务修订、可执行叶节点和 `resources` 上限。资源字段采用任务计划中的单位，并声明 `agent` 配额。用 `session_status {receipt}` 回查原回执。在 Network 页选中就绪记录按 `z`，打开经过会话、分支、项目目录和租约检查的目标。

自动核对未完成时，目标项目的操作者可运行 `network session-recover <回执ID>` 核对原 journal 并结算旧回执。接收项目按本地任务的精确版本登记委托、交付和独立验收。获权的来源计划会显示同一委托的当前结果。

`profile` 公布经过筛选的研究标签、问题和协助能力，`match` 按双方权限和具体问题返回可能的同伴。用户登记的项目通过 `discover` 查看授权的会话与角色。直接投递指定 Agent，复用同一意图键可以安全重试。`inbox` 打开精确 ID，`replyTo` 保留显式回复链，`ack` 独立记录处理确认。团队成员的正文与证据权限仍逐一检查。

主 Agent、`research-collaborator` 和 `research-challenger` 可从各自的 OMP 会话使用 `research_network`。子 Agent 的直接收件人身份独立于其父会话，须在获权范围内用精确地址投递。密封评估使用独立工具范围。

用 `research_network subscribe {tags,projects?}` 订阅已授权项目明确发布的问题。新问题通过交集匹配送入订阅者的持久收件箱。`inbox {notice}` 返回匹配主题和公开问题，接收者可以据此主动提出协助。相同发布版本只生成一次机会事件，撤权和取消订阅后停止显示。发布端最多向 12 位匹配者投递，其他已授权 Agent 仍可主动用 `match` 检索。用 `team` 创建临时团队，团队内可以使用同一讨论线和分立委托。

委托方提交问题、必要上下文、交付物与验收条件。接收方可以接受、拒绝、延期、要求补证、部分协助或转交。接收项目在自己的 Todo 定义任务，绑定确切版本后在本地认领和交付。跨项目依赖引用较早登记的委托及其当前独立验收。本地任务绑定冻结版本，提交前核对证据与依赖当前性。

加入来源项目后，`research_network send` 可附 `goal:{id,revision}` 分享目标，`request` 用同一字段发起目标委托。接收者打开确切的消息或委托 ID 后，可以看到来源、目标标题、判据和冻结版本。发起新投递须使用目标的当前版本。委托沿接收方的接受、绑定、交付和独立验收流程推进。

在线会话在下一研究边界读取提示，已进入 `wait` 的会话等待定向提交事件。关闭的会话重新打开同一会话 ID 时从持久收件和待处理委托恢复。文件通知只控制何时重新查 SQLite。收件原文、确认、等待返回、后续操作与独立验收分别可查。普通通知使用现有会话活动，不调度后台模型。

接收方可在项目主终端使用 `/network-wake on`，使之后到达的定向委托在安全边界唤醒准确的本地会话。`status` 查看接收状态和最近的续办记录，`off` 暂停，`resume <委托ID>` 处理一条指定委托。普通信件保持持久投递。跨终端观察到的状态不证明会话仍在线。

干净退出并留有确切会话来源后，从接收项目执行 `research_ultra.py network resume --session <会话ID> --request <委托ID> --max-cost <美元> --max-time <秒>`。每次命令授权一个有界、独立的原生接收器处理已发布的委托。回复沿原线程提交，原 journal 保持由原会话持有。线上和离线共用委托、任务及检查点的续办记录。

接收器仍有 runtime 记录时，恢复要求原生租约已释放，并且 journal 末尾有指向已保存分支叶的 `session_exit`。仅有退出准备记录时，恢复不会预留或启动工作进程。

## 贡献记录

现有项目账本的提交、核对过的独立评审和 OMP 原生边界分别提供可追溯记录。每条记录可包含作用域、时间、模块、逻辑操作、生命周期、来源和受控定位。保留真实模型用量、缓存读写、延迟和参考估价的各自覆盖范围。准备请求、响应头和有用量的消息各有统计口径。导出中保留缺失值和观察区间。

一个科研结果可以有多个模块和作用。使用同一 outcome 记录主要、促成、纠错、协同、基础设施或暂不确定的关联。行为证据为 E1。实际提交的操作与来源有显式可核验关联时获得 E2。E3 需要当前独立验收。E4 需要独立判定的对照或干预证据。证据被撤回或版本变化时，当前等级随权威来源重新核对。正向、负向、无可观测效果和待验证记录均可导出。

`impact attribute` 接受可选的 `category` 代码，如 `new_hypothesis`、`counterexample`、`cross_project_transfer`、`unfair_baseline` 或 `tool_recovery`。带当前独立科学拒绝的负向归因保留 E3。结论、拒绝与撤回各自关联实际的账本事件。

当前安装根的 CLI 提供 `impact sync`、`impact report`、`impact query`、`impact chain`、`impact export` 和 `impact check`。按需读取和归档保留来源定位。网络的 `inspect`、`export` 和 `reconcile` 可复查操作者授权及提交。浏览页面和导出不请求模型。

`release-health.jsonl` 记录本机发行资源和服务的异常与恢复。控制中心的 Harness² 和科研影响页显示近期事件。`impact health --component skill-resources` 可回查该组件的定位 ID，并可用 `--phase` 或 `--version` 筛选。项目科研贡献链仍以相应项目证据为准。

新建工作实际使用了某条网络消息时，可在 `research_project define` 的任务对象填写 `fromNetwork` 整数消息 ID。只有已打开正文的实际接收者可以引用。`impact attribute` 将 `network:<消息ID>` 与 `ledger:<任务声明序号>` 绑定后得到 E2。验收仍绑定项目账本的确切任务和评审事件。撤权、失效证据和后续版本会在读取链条时重新核对。监控在活动会话内合并后台索引，历史记录可显式运行 `impact sync` 更新。

### E4 配对对照

用 `impact attribute` 登记直接贡献与后续行为，再将冻结声明作为 UTF-8 JSON 传给 `impact contrast-plan`。声明含 `id`、`outcome`、`event`、`role`、`metric`、`unit`、`direction`（`higher` 或 `lower`）、十进制字符串 `minimum`、测量 `artifact`、`variant`、`pairs` 和 `evaluator`。`variant` 含从零计的非可执行参数 `index` 和实际 `baseline`、`candidate` 参数。两到八个 `pairs` 各含 `id` 与尚未建立的 `baseline`、`candidate` 项目相对回执目录。`evaluator` 使用既有独立评审的 `publicKey`、`evaluatorSha256` 和 `casesSha256`，其中 `casesSha256` 是规范化 `pairs` 的散列。

两臂使用 `run.py` 回执。核对同一配对的提交、种子、输入散列、预算和制品清单，其他命令参数保持一致。测量制品 JSON 包含 `metric`、`unit` 和十进制字符串 `value`。评审者核对模型、路由、权限和对照公平性，并以 `research-ultra/science-review/v1` 命名空间签署规范化的 `signed` 对象。该对象含 `purpose: "research-ultra/impact-contrast/v1"`、登记返回的 `plan` 摘要和完整 `pairs`。每个评审对含 `id`、`independent_acceptance: true` 和两臂的 `spec_sha256`、`result_sha256`。

将 `{id, signed, signature}` 传给 `impact contrast-accept`。仅当所关联行为仍通过独立验收并且全部配对通过，才计算有利差值。各对一致超过阈值时记录方向，各对低于阈值时记录观测区间内的无效应，其余保持待验证。用 `impact chain <结果ID> --level E4` 回查具体对照，`impact contrast-revoke <对照ID>` 撤回。署名收据和运行制品留在各自获准的原件位置。

报告按有效的 E4 实测效应计数。导出的归因记录使用 `effect` 字段保存实测效应，使用 `declared_effect` 字段保留原声明。对照可以证实增益、发现退步或确定观测区间内的无效应。
同一结果在最高可用证据等级出现不同效应时，报告只将该结果计入一次 `unknown`。证据链及 JSONL 导出仍保留各关联的实测结论。

## 迁移、回滚与实研验收

从封存版安装到隔离根，检查 `doctor` 和明确批准的两个项目后再逐项目授权。会话从各自进程读取新能力。回滚用候选发行内的管理器执行 `rollback`，持久协作和观测库继续留存。旧驱动遇到已绑定跨项目的任务会拒绝认领或重签，其他工作仍沿原有账本执行。回到支持该协议的发行后用原 ID 接续。

迁移已有安装根时，协作注册库 `collaboration.sqlite` 与目录库 `research-assets.sqlite` 按同一备份恢复。若只剩目录库，`doctor` 会将两项标记为 `unavailable`，启动和登记会保留剩余目录与项目绑定。

工程验收以独立 OMP 进程、实际提交事务、正确收件身份和一个可复算的首个动作衡量。用未提交的文件提示、错误收件人、旧任务版本以及撤回的验收作为反例。科研验收另取授权的原始输入、独立判据、后续操作、全部尝试和精确模型用量。自然协作的使用记入实地回执。长期增益需要可比较的接受标准和覆盖分母。
