# Research Ultra 控制中心

`Alt+X` 打开或关闭独立全屏控制中心，`Esc` 或 `q` 返回原草稿与焦点。终端或已有键位占用 `Alt+X` 时，在聊天界面输入 `/research`。`launch --no-control-center` 跳过加载。

## 页面和操作

| 键 | 页 | 可见记录 |
| --- | --- | --- |
| `1` | Overview | 主会话模型与推理强度、上下文与压缩、待处理工作、后台作业 |
| `2` | Team | 当前主会话 Agent 父子关系、运行态、Advisor 积压及已交付意见、对应 transcript 的索引请求 |
| `3` | Usage | 主会话即时结算、按主/子/Advisor/辅助调用与模型拆分的索引统计、TTFT、生成速率、七日缓存与外部账单 |
| `4` | Work | 原生作业、项目队列、依赖、等待原因、进度、验收门禁和 GPU 占用。`7` / `8` 选择任务；`t` 查其账本历史 |
| `5` | Project | 原生目标用量、交接索引、科研证据条目、运行收据、账本验收和撤回 |
| `6` | Health | OMP/Bun、作用域校验、观测源状态、实际配置和同步采样耗时 |
| `c` | Context | 分项估算、自动压缩与预压缩阈值、分支压缩、缓存刷新、CLM 与 Carry 结果 |
| `m` | Memory | 项目 retain bank 的 Working/Episodic 存量、来源、最近检索、当前失效/替代状态、会话归档的调用及 recall 变化 |
| `h` | Harness | 已授权开发 Lab 的计划/记录数、对照重复评分、每臂用时与 Token、经验条目、稳定指针历史 |
| `e` | Timeline | 统一事件列表、来源、范围、筛选和关联详情 |
| `g` | Hardware | CPU/RAM 利用率条，GPU 引擎、显存、温度、功率、频率、32 点短时曲线 |

`←` / `→` 或 `Tab` 切页，`↑` / `↓`、`PgUp` / `PgDn`、`Home` / `End` 滚动，`?` 帮助，`r` 刷新，`Space` 暂停显示。宽屏双列，窄屏单列。聊天中 `/research <页名>` 直达各页，`/jobs` 看原生输出与控制；只有显式 `/research run [任务ID …]` 可以启动已审批作业。

## 追踪和筛选

Timeline 默认显示其项目与会话的有界记录。`w` 切换 1 小时、24 小时、7 天，`s` 将视图缩到当前主会话及可归属子树。`/` 输入筛选并按 `Enter` 应用，例如 `kind:model agent:advisor model:astra`、`task:train`、`source:lab` 或 `session:<界面给出的标识>`。`j` / `k` 选中，`Enter` 展开，`l` 以已知关联键筛出相关记录。各详情页可用 `t` 进入相关筛选。没有确切键时不会按时间近似归因；`Esc` 在筛选输入中先取消输入。

只读索引是派生记录，可能滞后、去重 fork，并遗漏物理重试；历史项目视图的边界是此会话的 OMP 存储桶，同名路径编码碰撞不是精确项目归属。当前树依赖 transcript 路径；跨会话或缺文件不可证明归属。原生作业快照不读取可能触发模型的 widget/caption。领用资源、进程启动、执行完成及结果进入会话分开显示。按作业键关联的是同一个原生 ID；同一 ID 被重用时，需结合时间和会话判断波次。旧账本缺少该键时不按时间猜测。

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

检查：`bun test ./tests/test_control_center.ts`，`python -B tests/test_gpu_telemetry.py`。在 Windows 安装 `pywinpty`、`pyte==0.8.2` 和可选 `Pillow` 后，`python -B tests/verify_control_center.py --upgrade-from <0.1.21 快照目录> --screens <目录>` 验证升级、回滚、全屏、宽窄布局、交互、草稿和零外部模型调用。显式 native job 验收只调用本机回环 fixture。
