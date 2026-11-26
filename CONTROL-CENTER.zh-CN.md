# Research Ultra 控制中心

Research Ultra 0.1.15 基于 OMP 19.2.0。启动时显示版本和入口，日常状态行保留 `RU` 标识。按 **Alt+X** 或输入 **`/research`** 打开全屏面板。Alt+X 已被占用时使用命令。关闭面板会恢复原编辑器和草稿。

## 安装和交互

在团队压缩包的解压目录运行以下命令。在科研项目目录使用安装时的 launcher 路径启动。

```powershell
python -B research_ultra.py install
python -B research_ultra.py doctor
python -B research_ultra.py launch
```

`1`–`6`、左右方向键和 Tab 切换页面。方向键或 `j`/`k` 滚动，`r` 刷新当前页，空格暂停显示，`?` 查看快捷键，Esc 关闭。`launch --no-control-center` 可跳过本次面板加载。回滚使用当前发行管理器的 `rollback`。原有 Windows 默认入口读取激活版本，安装无需重新写入 PATH。

`--no-tools`、`--no-extensions`、受信任扩展模式和显式非交互模式沿用原生 CLI 的扩展选择。

| 页面 | 数据与操作 |
| --- | --- |
| Overview | 当前模型和推理级别、上下文估计占用与余量、最近已提交的压缩、Advisor 和后台作业概况 |
| Team | 当前会话的 Agent 父子关系、状态、已知模型和推理级别、Advisor 待处理工作与分级意见数；`Alt+A` 进入 Agent Hub |
| Usage | Sol/Astra 已结算消息、Token 和提示缓存读取份额、60 秒观测速率、TTFT 样本与生成速率、7 个 UTC 日的历史索引、可选 Pixel 账单 |
| Work | 主机 CPU、RAM、OMP RSS、可用的 NVIDIA 利用率和显存、会话后台作业；`/jobs` 查看详情 |
| Project | `research/STATE.md` 更新时间、研究运行收据状态、已打开记忆库的聚合计数、可选 Harness² 开发证据及候选机制请求状态 |
| Health | 运行时与发行版本、启动作用域、有效设置、数据采样延迟、键位诊断 |

## 数据来源和口径

- 实时用量来自当前主会话已结束的助理消息。RPM 和 TPM 是过去 60 秒的观测值，传输重试、辅助调用和服务端配额需要各自的数据。TTFT 采用 OMP 的首输出事件，包含可能先出现的推理项。缓存份额为 `cacheRead / (input + cacheRead + cacheWrite)`。价格来自 OMP 费率配置，覆盖率随记录显示。
- 历史页只查询发行配置对应的现有 `stats.db`，保留最多 10,000 条最近的 Pixel 记录。索引同步运行在原生 OMP 路径。选择已有 `cache_audit.py billing` 导出的绝对路径 `OMP_RU_BILLING_FILE`，可查看有凭证记录的毛额美元等值和覆盖条数。数据以导出时间为界。
- `OMP_RU_LAB_STATE` 接受明确选定的项目 Lab SQLite 绝对路径。面板显示开发组聚合状态、已完成对照的经验计数和当前稳定协议修订编号。研究收据页显示 `result.json` 中的退出状态。制品完整性用 `run.py verify` 核验。
- `—` 表示当前来源未提供该值。GPU 检测使用本机 PATH 上的 `nvidia-smi`，需要所请求字段都可读取。Tern 使用 OMP 保留节点。Windows ConPTY 是本发行实际验证的主终端。

## 实现与复验

发行管理器显式加载扩展。面板只订阅主会话的结束消息，从 OMP 的会话、Job、Agent 和 Advisor 接口取值。打开时每秒采样一次，磁盘来源按页刷新并缓存 15 秒，关闭时清理定时器和 GPU 查询。渲染内容限于固定标签、数值与面板内匿名编号。历史及 Lab 查询使用短生命周期只读 SQLite 连接。

`bun test ./tests/test_control_center.ts` 检查遥测投影。安装测试依赖 `pywinpty`、`pyte==0.8.2` 和 `Pillow` 后，以 `python -B tests/verify_control_center.py --screens <dir>` 通过实际 Windows ConPTY 检查操作与截图。测试使用临时安装、回环模型端点和本地指纹对照。测试命令关闭 OMP 启动时的技能描述优化以隔离模型流量。界面与键位参考 [OMP Agent Hub](https://github.com/can1357/oh-my-pi/blob/v19.2.0/docs/agent-hub.md)、[K9s](https://k9scli.io/topics/commands/) 和 [btop](https://github.com/aristocratos/btop)。
