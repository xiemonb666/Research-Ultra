# 在线工作态实验 · 0.1.6

本目录是独立研究补充，不是自动启用的 OMP 插件。真实推理通过隔离的 Pixel Responses 逐次发出；已发布的 OMP 默认设置没有改变。`working_context.mjs` 实现模型选择证据、记录笔记、替换可丢弃的活跃视图和从授权原件回取的循环。它不从账本取凭据、不接管 OMP、不检测真实生产价档，也不会把候选晋升为稳定策略。

## 证据与版本

- [PLAN.md](PLAN.md)：Longley 开发、独立规则提取和 Berkeley 迁移的先验设计。[HANDOFF.md](HANDOFF.md)：原始检查点未完成后，另行注册的 Astra→Sol 交接；未重发原请求。[FILIP.md](FILIP.md)：同一已验证检查点的追加／投影视图干预，独立于模型是否主动建议压缩。
- [RESULTS.json](RESULTS.json) 是脱敏收据：保留每次物理派发的完成状态、匹配实扣、用量和预留；不含原始请求 ID、支付数据、账号信息或留出题。`quota: null` 表示账单未归属，不等于 0。`elapsed_seconds` 是客户端单次请求耗时，不包含其后对账；同一阶段的和不等于整个研究周期用时。
- `longley.txt`、`filip.txt` 是 NIST StRD 公布的观测子表，原始行列顺序不变；`admissions.txt` 是公开的 Berkeley 汇总频数。版本绑定、迟到更正和权重策略是实验者设计的，**不是 NIST 或 UC Berkeley 发布的更正**。原始来源和合格判据见 `evidence.py`；`RESULTS.json` 区分两阶段实际使用的源码散列。当前模块是加入 Filip 后的版本；Longley／Berkeley 的分支仍使用原三步上限。

## 不花费额度复核

从发行根运行（Windows PowerShell，Python 3.12+）：

```powershell
$out = New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ('ru-oracle-' + [Guid]::NewGuid()))
python -B studies/online-context/evidence.py $out.FullName
```

这个命令只读随包公开观测，独立生成数值验收数据；不运行模型。用 [RESULTS.json](RESULTS.json) 的 `input_sha256` 核对数据指纹。生成目录包含 oracle；不要当作模型可读的工作区，不向执行者发送 oracle 字段。

## 在已获批的独立客户端中使用

模块由计费调用方注入 `send(label, input, {cacheKey})`。`send` 应使用同一路线的 MAX、串行请求、独立额度或可信预留，有逐尝试状态及实扣核验，并返回 `n`（唯一尝试号）、`completed`、`quota`、Responses 的 `output`。无终态或没有匹配计费时，模块不会把它当作合格答案；预算准入仍是调用方责任。**不要照搬本研究的账户费率或把 `max_output_tokens` 当作价格硬限**；本轮它未约束网关计量的全部产出。授权不随 ZIP 转移，复核不会自动发付费请求。

- 开发运行：`checkpoint(send, longley, key)` 封存模型提出的下一步与上下文选择；`longleyArm(send, longley, anchor, "append-control", key)` 保留原视图，`"working-view"` 仅在原模型选择 `rebuild` 时才替换。两臂应从同一封存对象恢复。Astra 作者和 Sol 续跑可分别传各自已经预算约束的 `send`；不要把另一臂的结论发过去。
- 投影对照：`filipCheckpoint` 校验原拟合和最大残差行。只有返回 `validated: true` 才用 `filipArm(..., "append" | "projected", key)`。`"projected"` 是事先安排的干预，不是自动压缩建议。切回原历史时使用保存的 `anchor.keep`；原始证据不改。遇到必须补证而预算不足，视为未得到可提交的完整结论。
- 迁移：先从开发轨迹和独立验收得出候选规则，再冻结规则，随后用 `admissionsArm(send, data, arm, rule, key)` 对比无规则基线。传 `null` 是无规则基线。不得把 Berkeley 答案或反馈纳入本轮改进。两臂均合格但下一动作一样，不算科学增益；要同时计入方法改进本身的请求。

原生 OMP 版本变更验证是**另一条证据线**，见 [复现与反馈协议](../../READINESS.md#复现与反馈协议)。所谓真实在线，是模型实际选择并完成有独立数值判据的动作；不是证明该实验模块已接入生产 OMP 或具备长程统计可靠性。
