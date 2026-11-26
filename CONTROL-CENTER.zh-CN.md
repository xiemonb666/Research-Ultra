# Research Ultra 控制中心

**Alt+X** 在编辑器上方展开／收起面板。不进入全屏模态，不接管编辑器，不切换终端缓冲区；草稿仍可编辑，原生批准、询问和 Agent Hub 继续拥有各自焦点。已有 Alt+X 绑定时保留原绑定，使用 `/research` 或 `/research close`。`launch --no-control-center` 跳过本次界面加载。

| 操作 | 用法 |
| --- | --- |
| 开关 | `Alt+X`、`/research`、`/research close`；`Esc` 留给 OMP 原生中止及确认 |
| 跳页 | 面板展开且输入框为空时按 `Ctrl+←` / `Ctrl+→` 循环切页。也可用 `Alt+1…6`，或 `/research overview`、`team`、`usage`、`work`、`project`、`health` |
| 查看详情 | `Alt+,` / `Alt+.` 滚动，Work 页 `Alt+7/8` 选任务；`Alt+9` 刷新、`Alt+Space` 暂停、`Alt+0` 或 `/research help` 帮助 |
| 原生作业 | 收起栏显示 `/jobs`，输入后查看本会话作业的输出和控制项。`Alt+A` 看 Agent 树，`/advisor status` 查审查 |
| 执行已审批任务 | **显式** `/research run [任务ID …]`。注册到当前 OMP 的原生后台完成路径；仅打开面板不会运行任务 |

快捷键与现有绑定冲突时不抢占；用斜杠命令进页。窄窗口保留退出提示，可直接继续输入。主界面折叠时显示项目作业计数、一个活动任务及其已报告进度；陈旧运行状态标记为上次记录，不视为进程仍活着。

| 页 | 读法 |
| --- | --- |
| Overview | 项目任务摘要、模型／推理强度、上下文占用估计、最近压缩、Advisor 与后台活动 |
| Team | 本会话 Agent 父子关系、Advisor 运行态与意见计数 |
| Usage | 当前会话 Sol/Astra 结算消息、TTFT、Token 读份额；所选 profile 的 7 日索引和可选账单导出 |
| Work | 按活动／排队／终态浏览；选中任务的进度和趋势、依赖边、设备映射、资源预算、候选关键路径和真实阻塞；产物、检查点、收据与验收分别列出 |
| Project | 续跑索引／可信 runner 收据、记忆聚合、**显式**选择的 Lab 开发对照统计 |
| Health | OMP/Bun 版本、隔离作用域、有效策略、本地刷新耗时 |

原生 Job 行来自只读快照，**不**调用可能派发模型的 `view()` / caption。显示休眠不是取消／确认作业。高开销查询由本机 Worker 读取；关闭面板不等待 I/O、不向模型发送消息。原生任务完成的后续科研仍受 OMP 的会话路由、停用唤醒及中止规则约束。

GPU 利用率、显存、温度、功率和计算 PID 来自调度器、CLI 与面板共同使用的 [NVIDIA 采样器](GPU-TELEMETRY.zh-CN.md)。Work 页显示样本 ID、年龄、查询状态和逐进程显存；WDDM 下的 `N/A` 不会隐藏 PID，旧样本明确标为 `STALE`。训练百分比只用声明的有效 `done/total`；无总量不显示百分比或 ETA。界面不渲染可能含凭据的命令、环境或原始日志。

现金费用只读取显式 `OMP_RU_BILLING_FILE` 指向的脱敏 Pixel 账单汇总，不用 OMP 估价冒充账单。`OMP_RU_LAB_STATE` 仅查询操作员选定库的开发聚合，不读留出题内容。具体作业协议、实验、迁移见 [通用作业编排](TASKS.zh-CN.md)。

验证：`bun test ./tests/test_control_center.ts`；Windows 安装 `pywinpty`、`pyte==0.8.2` 和 `Pillow` 到隔离环境后执行 `python -B tests/verify_control_center.py --screens <dir>`。测试在一次性 profile 和回环路由上运行，不访问生产或发送真实模型请求。
升级验收可加 `--upgrade-from <已安装的发行快照目录>`，在临时 profile 检查升级、原生 `doctor`、界面及回滚。

Windows ConPTY 独立验证：从 `Alt+X` 到 Overview 内容 110.2 ms；读取大 Lab 来源时从 `Alt+X` 到收起 108.8 ms。六页、28 列窄窗帮助、草稿、原生确认不受遮挡且 Esc 按原生逻辑，全部通过。面板启停前后准备提示、工具、journal 指纹一致，零请求／零 turn。显式原生波次的独立数值结果为 `2.8125`，并有一个同归属完成、一个 turn、一次成功回环 POST。早期故意返回 HTTP 503 的回环两次收到同一波次 POST，不能用 POST 次数代替逻辑唤醒计数；不据此改动 OMP 重试或用户策略。原用户偶发故障未在生产重现，不把其中一个源码风险冒称唯一原因。
