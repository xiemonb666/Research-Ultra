# Research Ultra 控制中心

**Alt+X** 打开独立的全屏控制中心，再按一次返回聊天。`Esc` 或 `q` 也能返回，草稿及原先的焦点保留。已有 Alt+X 绑定或终端截获该键时，在聊天界面输入 `/research`。`launch --no-control-center` 可跳过加载。

| 操作 | 用法 |
| --- | --- |
| 开关 | `Alt+X` 或 `/research` 打开。`Alt+X`、`Esc` 或 `q` 返回聊天 |
| 跳页 | `←` / `→` 或 `Tab` / `Shift+Tab` 循环切页，`1…6` 跳页。也可从聊天执行 `/research overview`、`/research team`、`/research usage`、`/research work`、`/research project` 或 `/research health` |
| 查看详情 | `↑` / `↓`、`PgUp` / `PgDn`、`Home` / `End` 滚动。Work 页 `7` / `8` 选任务，`r` 刷新，`Space` 暂停显示更新，`?` 查看帮助 |
| 原生作业 | Work 页顶部显示运行中及近期作业。从聊天执行 `/jobs` 查看输出和控制项。`Alt+A` 看 Agent 树，`/advisor status` 查审查 |
| 执行已审批任务 | **显式** `/research run [任务ID …]`。注册到当前 OMP 的原生后台完成路径；仅打开面板不会运行任务 |

宽窗口并排显示两列，窄窗口按顺序显示一列。页签和退出键固定在内容之外，长页滚动时仍可见。聊天界面的状态栏显示项目任务计数及一个活动任务的已报告进度。陈旧运行状态标记为上次记录。

| 页 | 读法 |
| --- | --- |
| Overview | 项目任务摘要、模型／推理强度、上下文占用估计、最近压缩、Advisor 与后台活动 |
| Team | 本会话 Agent 父子关系、Advisor 运行态与意见计数 |
| Usage | 当前会话 Sol/Astra 结算消息、TTFT、Token 读份额；所选 profile 的 7 日索引和可选账单导出 |
| Work | 顶部区分原生后台作业与项目队列。向下查看任务进度、GPU、依赖、资源预算、阻塞和验收记录 |
| Project | 续跑索引／可信 runner 收据、记忆聚合、**显式**选择的 Lab 开发对照统计 |
| Health | OMP/Bun 版本、隔离作用域、有效策略、本地刷新耗时 |

原生 Job 行来自只读快照，**不**调用可能派发模型的 `view()` / caption。显示休眠不是取消／确认作业。高开销查询由本机 Worker 读取；关闭面板不等待 I/O、不向模型发送消息。原生任务完成的后续科研仍受 OMP 的会话路由、停用唤醒及中止规则约束。

GPU 利用率、显存、温度、功率和计算 PID 来自调度器、CLI 与面板共同使用的 [NVIDIA 采样器](GPU-TELEMETRY.zh-CN.md)。Work 页显示样本 ID、年龄、查询状态和逐进程显存；WDDM 下的 `N/A` 不会隐藏 PID，旧样本明确标为 `STALE`。训练百分比只用声明的有效 `done/total`；无总量不显示百分比或 ETA。界面不渲染可能含凭据的命令、环境或原始日志。

现金费用只读取显式 `OMP_RU_BILLING_FILE` 指向的脱敏 Pixel 账单汇总，不用 OMP 估价冒充账单。`OMP_RU_LAB_STATE` 仅查询操作员选定库的开发聚合，不读留出题内容。具体作业协议、实验、迁移见 [通用作业编排](TASKS.zh-CN.md)。

验证：`bun test ./tests/test_control_center.ts`；Windows 安装 `pywinpty`、`pyte==0.8.2` 和 `Pillow` 到隔离环境后执行 `python -B tests/verify_control_center.py --screens <dir>`。测试在一次性 profile 和回环路由上运行，不访问生产或发送真实模型请求。
升级验收可加 `--upgrade-from <已安装的发行快照目录>`，在临时 profile 检查升级、原生 `doctor`、界面及回滚。

ConPTY 验收覆盖全屏切换、左右切页、宽窄窗口、慢源读取时退出、原生确认和草稿恢复。只读浏览的准备提示、工具及 journal 指纹一致。显式测试波次通过原生完成路径触发一次回环请求，独立数值结果为 `2.8125`。
