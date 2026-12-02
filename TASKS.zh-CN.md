# 科研作业编排 · Windows 使用与验收协议

## 安装与跑第一个工作流

用 [发行管理器](MANUAL.zh-CN.md) 安装。**安装、启动和打开面板不会自动注册或执行作业。** 从可信项目目录运行：

```powershell
$ru = '<解压包>\research_ultra.py'
python -B $ru tasks resources
python -B $ru tasks submit plan.json
python -B $ru tasks approve prepare report
python -B $ru tasks run --until report
python -B $ru tasks inspect report
python -B $ru tasks log report stdout
```

Agent 新启动的本机实验默认进托管队列。单次 CPU 或 GPU 实验也提交单任务计划。审批后，所属项目的主 Agent 用 `research_project` 的 `run` 操作和 `data.targets: ["report"]`，或用 `/research run report` 登记到原生后台 Job。子 Agent 把计划或已审批的任务 ID 交给主 Agent 派发。指定任务时保留队列，直到作业结束、操作者撤回或原生 Job 结束。CLI 用 `tasks run --queued --until report` 执行同一操作。一个波次运行目标及其先决任务，审批及独立验收均随项目账本检查。CLI 默认执行一次波次。`--wait 15` 允许等待最长 15 秒无运行的静默窗。原生 Job 向所属会话送达完成事件。

## 本机队列

`/research queue` 或控制中心 `u` 查看本机各会话的托管任务。队列按运行、就绪、受阻及需核对分组。Enter 查看任务，`d` 查看所属批次。`/research run --priority 90 report` 按指定优先级入队，范围为 `-100..100`，默认取目标任务声明的最高值。`[` / `]` 和 `{` / `}` 调整批次排名。`p` 和 `x` 分别调整或撤回所选待派发任务，同批次已运行的尝试保留其资源预约。

```powershell
python -B $ru tasks queue
python -B $ru tasks queue move <队列ID> top --expected-rank 3
python -B $ru tasks queue move <队列ID> down
python -B $ru tasks queue priority <队列ID> 90 --expected-rank 2
python -B $ru tasks queue withdraw <队列ID> --expected-rank 2
python -B $ru tasks queue priority <队列ID> 90 --task <任务ID> --expected-digest <任务摘要>
python -B $ru tasks queue withdraw <队列ID> --task <任务ID> --expected-digest <任务摘要>
```

队列编号和任务摘要可在 CLI 的队列快照中读取。排名用于下一次派发，也包含运行批次里的待派发任务。派发仍需依赖通过和资源满足。批次撤回适用于仍在等待的批次。任务级撤回仅作用于选中的待派发任务，并保留原任务定义与审批。GPU 遥测不可用时，该 GPU 作业等待，满足条件的 CPU 作业仍可执行。浏览和移位本身不提交任务。

自动化可把上次读到的排名传给 `--expected-rank`。若其他会话调度后排名已变化，操作会拒绝并提示刷新。返回收据包含操作前后的排名和优先级。

同一项目可用不同会话提交互不冲突的目标。同一任务只被一个活跃批次认领。批次优先级作为任务的排位基准，显式任务优先级作用于该批次的指定待派发项。预约和进度在本机同一用户下可见，队列投影仅存任务标识、标题、资源量、状态及结构化指标。

### 计划示例

```json
{
  "schema": 1,
  "limits": {"cpu": 2, "ram_mib": 512, "io": 1},
  "tasks": [
    {"id":"prepare", "kind":"math", "argv":["python", "-c", "from pathlib import Path; Path('sum.txt').write_text(str(sum(range(100))))"],
     "timeout":20, "resources":{"cpu":1,"ram_mib":64}, "artifacts":["sum.txt"]},
    {"id":"report", "kind":"report", "argv":["python", "-c", "print(int(open('sum.txt').read())*2)"],
     "timeout":20, "resources":{"cpu":1,"ram_mib":64}, "deps":[{"task":"prepare","require":"artifact","path":"sum.txt"}]}
  ]
}
```

`schema: 1`，CLI `tasks -- --project <目录> status` 可显式选择项目，不隐式越目录找账本。`submit` 是声明、绑定执行文件散列、验证依赖和原子加入，不是授权。`approve` 只批准列出的不可变定义；同 ID 同规格无重复执行，不同规格须新 ID。单个计划文件大小上限为 2 MiB，必须包含非空的 `tasks` 列表。每个项目固定资源池，任务版本数没有固定上限，可以分批提交并引用已登记的版本。`parent` 是导航关系，不自动形成执行依赖；`kind`、标题、指标不参与路由，可自由增加。`cwd`、`inputs`、`artifacts`、`receipt`、`checkpoint` 都采用项目相对路径；不能重用别的任务声明的输出路径或以符号链接跳出。用 `tasks hash <relpath>` 为 `inputs` 填写脚本、数据、模型配置、检查点等授权字节的 SHA-256；未声明文件不会自动纳入研究身份。

只执行受信任的 argv。Windows 明确调用 `.exe` 或解释器，如 `python`、`pwsh -File`。CPU 任务看不见 CUDA 设备；GPU 任务获得分配的 CUDA UUID，逻辑编号可能变动。除此之外不改动种子、精度、线程数、超参或数据。子进程不继承 Pixel/API 等敏感环境变量。必须使用文件凭据或网络的任务由操作者用原生工具授权、单独执行，再登记外部交接。不是权限沙箱，也不会阻止受信任命令主动读它有权访问的文件。切勿在计划或事件标签中放入凭据。

## 依赖、产物、科研判断

| `deps[].require` | 通过条件 |
| --- | --- |
| `execution` | 前置进程或已登记的外部交接成功；不等于科学证明 |
| `artifact` | 前置成功且指定清单 `path` 的 SHA-256 仍匹配；用于数据、模型或检查点 |
| `receipt` | 前置声明的 `receipt` 目录通过 `run.py verify` 的新式 seal 校验，且仍是同一归档 |
| `acceptance` / `evidence` / `decision` / `authorization` | 操作者独立审核后显式记录证明文件；不同类型互不代替 |

`tasks attest <id> <门禁类型> <证明文件>` 绑定当前执行结果及证明字节。`tasks revoke <id> <类型>` 撤回门禁：未开始的后继不得推进；不抢占运行中任务，若版本变化，结束结果不放行后继。重新签署是新版本，先前依赖旧结论的后继不复活。任务开始和发布均校对祖先门禁，封存产物可直接复用；不自动用可疑文件顶替历史结果。不能写作普通字节的科学判断，先由人或独立 Agent 留下可验证记录再签署，不让调度器自行作结论。从可信 `run.py` 接入时沿用干净 Git checkout、明确 seed、独立收据根等协议；GPU `run.py --gpu` 使用独占 lease，应通过原生任务运行并以收据交接，不在已经持同一设备 lease 的编排子命令里套用。收据完整不等于验收。

`tasks status` 的 `harness.actions` 仅给已经审批、在同一项目留存经验后登记且重新验证适用的任务。诊断只列同一账本快照中的直接评审标记缺口，不证明制品或祖先证据完好、不签署、不派发。`tasks audit` 的 `harness.trials` 把基线阻塞事件、波次、独立核对结果及复用来源连在一起；平常的 `tasks run` JSON 与 OMP 原生完成事件不变。缺少 `.ru-tasks` 时不会创建状态或 Lab。参见 [控制中心](CONTROL-CENTER.zh-CN.md#日常-harness)。

已有 Bash、Agent、科研脚本与远程结果：不填 `argv` 声明外部节点，`approve` 后用 `tasks adopt <id> <唯一原生或外部ID>` 登记**已知身份**，不会发起、抢占或终止它；有 GPU 时加每个 `--gpu <UUID>`。等原生完成后人工核对进程、产物和日志，`tasks finish-external <id>` / `--failed` 登记事实。需要先验保证资源时，在启动外部程序前由操作者单独核对；`adopt` 是保守会计，不是托管许可。用普通 OMP `/jobs`、`proc://`、`Alt+A`、`wait` 查在途任务；已经结束的旧任务尝试不以新的 ID 偷发。

已验证的外部执行器可以在观察到真实进程退出并核对产物后调用同一个 `finish-external` 入口。已订阅的 Agent 可用 `research_lookup wait {task,kind:"task_completed",seconds:3600}` 等待普通外部节点，注册实验使用 `experiment_completed`。SQLite 提交后，文件系统信号只触发一次权威查询。等待前和退出等待时也查询账本。旧驱动、通知丢失或会话退出时，继续使用已持久化的信箱和版本化制品。等待由当前 OMP 会话的停机和运行上限约束。

失败/超时保留退出状态、日志及落盘检查点（若已声明）。显式新 ID、新输出，使用已核对检查点作冻结输入，才续跑。不重新提交未知执行。Windows 由非继承的 Job Object 绑定启动及进程树，直到其清空才释放已知资源；不会用 GPU 采样 PID 杀进程。监督进程硬中断后留下工作站仲裁栅栏。先在原项目查原生 Job、操作系统及输出归属，确认旧进程树已停，才 `tasks recover --confirm-stopped`；未知任务变为中断、不重放。之后 `tasks run` 只推进未执行且仍有权的节点。Linux/macOS 可用普通新进程会话；没有声称 POSIX 脱离进程组的脚本得到 Windows 等价的保护。

## 资源与调度决策

- `cpu`（逻辑线程预约）、`ram_mib`、`io`、`transfer`、自定义资源、Agent/API 令牌等按整数合取预约。不同资源不足不造成无关任务的全局 FIFO 队头阻塞。可用内存按当前观测做保守门控。资源预约不是 CPU 亲和性／内存硬隔离，不会自行更改科学配置。
- 同一物理 I/O 资源由操作者在 `~/.research-ultra-workstation/io-pools.json` 登记容量，例如 `{"io.nvme0":1}`。需要该设备的 CPU 与 GPU 任务都在各自计划声明 `io.nvme0`，按本机共享额度预约。普通 `io` 是项目内额度。CPU、RAM、设备和声明的 I/O 池均可相容时，CPU 与 GPU 作业可并行。
- GPU 池按 `tasks resources` 返回的物理 UUID，例如 `"gpus":{"GPU-…":{"vram_mib":12000,"slots":1}}`。任务声明 `"gpu":{"count":1,"vram_mib":4000}`，可限定 `devices`。普通独占要求新鲜且一致的进程名单、足够可用显存和低负载。允许已验证的桌面图形及 WDDM 系统桌面上下文。未知身份、驱动仍报告的已退出进程及外部计算上下文等待下一次核实。明确 `shared:true` 且配置多个槽位才可共享，运行进程须用 PID、创建时间和本监督者的进程树匹配。多卡原子预约。
- 严格基准任务声明 `"strict":true` 于 `gpu` 对象中，采用独占预约，要求完整的 GPU 进程名单为空且核心和显存利用率均为零。给已批准的旧任务收紧条件时，可在原目标波次使用 `tasks run --strict-gpu`，保留现有定义及审批。基准因桌面或其他环境条件等待时不预约普通训练的资源。托管互斥作用于同一系统用户的执行器，外部程序仍可能在观察后启动。严格测量的执行脚本负责校验完整测量窗口。
- 默认 `critical`：率先处理科学优先级及下游估计路径长的就绪工作，有龄期提升。可行大任务暂缺自身管理的资源时，保留所需的可用部分，其他任务用剩余或不相交资源回填。不预测硬件何时释放、不抢占；可能在过保守的场景落后于首个可行。`--policy fifo` 是首个可行基线，`serial` 是一次只派发一个本机任务的基线。
- 可提供 `expected` 秒用于排序；不当作 ETA。设置明确可复用的 `profile` 标识后，CPU 独占已验证运行的中位时间可用于同画像、无人工估计的下游排序。`tasks audit` 输出计划等待、准入原因、运行分组、窗口调度/投影成本、Windows 进程树 CPU 时间与峰值提交内存，区分并发与非并发观测。用实测校订下一个计划，绝不自动降低授权资源或改训练配置。主机 GPU 利用率不是某一作业的功耗/吞吐。
- 同一 OS 用户的会话共享一个 SQLite 资源分配事务。各波次保留自己的进程监督与原生唤醒，CPU/RAM 叠加计入本机容量，项目自定义额度单独计算。GPU 按物理 UUID 联合预约。同一物理卡在不同监督进程之间独占。显式共享保留在同一监督进程内。新版和旧版的执行器受同一个兼容锁约束，旧版正在运行时保留原作业。项目账本／日志仍在私有 `.ru-tasks/`。
- Windows 任务失败、超时或停止后，由原 Job Object 清理所拥有的进程树。树核实清空后结束 GPU 租约，后继用新样本重新核实显存和进程名单。等待波次在退出后采样期间保留已有优先次序，随后恢复真实条件判断并自动派发。进程树归属无法核实时保留栅栏。孤立等待波次只有在项目账本确认没有运行或不确定尝试时才自动撤回。SQLite 锁文件可以保留，仍持有的事务才计为租约。

## 动态指标与数据通道

无需改核心：默认从 `stdout` 增量读取 `RU_EVENT ` 开头的单行 JSON；正常输出原样留在本地日志。`telemetry:"events"` 时由受信任程序／第三方适配器向环境变量 `RU_TASK_EVENTS` 指定的私有文件追加纯 JSONL；`none` 禁用自报事件。未修改的命令仍有进程状态、运行时间、资源信息和日志；从外部训练格式提取损失等值时，把转换器作为任务适配程序，不令调度器猜测普通文本。

```text
RU_EVENT {"v":1,"phase":"train","progress":{"done":120,"total":800,"unit":"step"},"metrics":{"epoch":2,"loss":0.31,"accuracy":0.84,"learning_rate":0.0003,"throughput":{"value":950,"unit":"examples/s"}}}
RU_EVENT {"v":1,"phase":"checkpoint","level":"warning","code":"slow_storage"}
```

没有总量时省略 `total`（或 `null`）；从正向实测进度推 ETA，阶段、总量、单位或进度回退会重置估计。当前阶段与最后 16 个采样值足以比较不同 seed/模型/数据集/组；这些标识写入 ID 或标题，保留科学语义。每任务最多 20 条动态指标，每次读取最后/增量 64 KiB、每行最多 4 KiB；过快日志的跳窗及非法事件记数。用本机 `tasks log` 显式查看末尾 16 KiB，分享前脱敏；默认面板不把日志喂给模型。检查点所在路径必须纳入 `artifacts`。

在队列选中批次按 `Enter` 打开其任务列表，选中任务再按 `Enter` 查看资源、进程尝试、等待原因、最近事件和指标。`b` 回到上一层。运行中的任务显示活动标记和实测进度。详情按指标、数据划分和单位显示最新值、短曲线及采样窗口的最小值和最大值。训练可发 `loss`、`top1`、`learning_rate`、`throughput`。样本过期时标记年龄并隐藏 ETA。

为已审批的训练程序选择 `"telemetry":"training"`。在现有日志回调调用随发行安装的 `training_telemetry.py`，单位填项目的真实口径。Queue 与 Work 用同一作业尝试标识匹配样本。显示最新观测值和样本年龄。进度停止更新时隐藏 ETA。

```python
from training_telemetry import transformers_callback

trainer.add_callback(transformers_callback(metrics={
    "loss": ("train", "loss", "nats/token"),
    "eval_top1": ("validation", "top1", "ratio"),
    "eval_accuracy": ("validation", "accuracy", "ratio"),
}))
```

自定义优化循环可调用 `TrainingRecorder(rank=global_rank).record(step, total=max_steps, split="train", metrics={"loss": (value, "nats/token")})`。仅全局主 rank 写入。评估供数和科研目标验收使用各自的记录。Agent 可读的目标成绩来自同口径、已复核的制品。

## 本地实验与 Harness²

按 `python -B tests/test_tasks.py -v` 比较同命令、资源池与三个独立制品 oracle 的 `serial`、`fifo`、`critical`。小 workload 只评估本机关键路径、开销及安全边界，不外推长时间 CUDA 训练吞吐。对异构设计参考 [Slurm 非推迟回填](https://slurm.schedmd.com/sched_config.html)、[Ray 原子资源包](https://docs.ray.io/en/latest/ray-core/scheduling/placement-group.html) 和 [Nextflow 复用需验证产物](https://docs.seqera.io/nextflow/cache-and-resume)，不引入集群服务。原生集成依据 [OMP 19.2.0 所有者路由和唤醒](https://github.com/can1357/oh-my-pi/blob/v19.2.0/packages/coding-agent/src/session/async-job-delivery.ts)；UI 不读取会派模型的 [Job Widget](https://github.com/can1357/oh-my-pi/blob/v19.2.0/packages/coding-agent/src/job-widgets/types.ts)。

Windows 小型对照同一资源池 (`cpu=2`, `ram_mib=256`)，每臂同一次线性拟合、gzip 和平方和，独立检查权重 `2.8125`、原数据字节和平方和 `203`。每臂一轮，包含等长 I/O 等待以区分排队，**不是**长训练吞吐对照：

| 本地策略 | 完成时间（s） | 合计就绪等待（s） | 准入／快照累计（ms） | 合格制品 |
| --- | ---: | ---: | ---: | ---: |
| 串行 `serial` | 1.6052 | 1.2920 | 20.56 / 5.81 | 3/3 |
| 首个可行 `fifo` | 1.0102 | 0.0706 | 16.98 / 4.14 | 3/3 |
| 优先级＋保留 `critical` | 1.0000 | 0.0776 | 16.93 / 4.06 | 3/3 |

并行解释了相对串行的主要缩短；没有证据表明当前场景的 `critical` 优于 FIFO（差 10.2 ms，单轮且就绪等待反向）。独立资源反例用占用 CPU/I/O 的前置工作：首个可行会接收占用保留 CPU 的下位任务；保留策略拒绝它，仍可回填独立 Agent 额度。现场 32 逻辑 CPU、约 44.4 GiB RAM、单 RTX 4090（NVIDIA 报 49,140 MiB）。CUDA 真实负载因未满足空闲/可核验进程条件跳过；多卡和共享判据由确定性的资源和归属负对照覆盖，不将其当作硬件跑分。首轮工程检查保留一例 Windows 子任务 `launch_failed`；下一轮将公用 attempts 目录建在监督器启动阶段并记录错误定位，配对全部完成；未得到原失败的 Windows 错误码，不锁定偶发根因。

对真实瓶颈，以脱敏的 `tasks audit` 事件、等待原因、相同科学终点和已验收的产物为证据。冻结相同命令、版本和硬件负载，先与 `fifo` 做小型可推翻对照，再决定是否改资源画像、批次边界或优先级。无真实可辨别结果，不写经验或自动晋升策略；没有授权不派新模型。`lab.py learn` 仍限**已完成、分级、可比较的开发对照**；本机评测不是 Lab 自动学习或留出晋升依据。
