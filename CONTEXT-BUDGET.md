# 上下文预算：保留、回取还是重建

**用途：比较同等科研结果下的成本反事实。** `context_budget.py` 是离线工具。它不发送请求、不编辑对话、不设阈值，也不对科研价值给总分。若新工作态能明显提升科学质量、减少无效 GPU 实验或加快可靠发现，即使没有账面节省，仍可在获批预算内由独立实验评价其价值。现行 MAX、Advisor、原生分组精读、`[handoff, soft]` 和窗口设置不变。

## 工作态与候选的边界

- **真源**：原件、实验规约、反证、版本化收据。可用原生分组精读取必要范围；依赖必须同行时可选 `clm_packet`。正文相同不能合并不同收据，略去绑定可能改变科学结论。
- **阶段工作态**：只保留当前问题、版本、已核验结论、开放反例、原件定位与下一动作。更正追加到项目证据中，不回写已发历史；盲审角色只见自己获准的原料，不共享首判或会泄漏首判的记忆。Mnemopi 是项目索引，不是事实权威或会话级隔离。
- **原生 rollover**：用单独隔离的 `compaction.experimentalContextManagement: true` 验证。笔记通常出现在 Responses 消息前部；即使不付摘要费，改笔记和换窗仍会改变请求，提交换窗还会重置 Advisor 运行态。旧文本可从当前分支 `history://current/full` 回查，不等于模型会找到它，也不能复原已破坏的历史、完整图像或其它代理的证据。启用会改变自动维护，关闭开关也不能保证测试窗口和笔记从现有会话消失。只在一次性实验会话中试用，不改生产配置。[OMP 19.2.0 文档](https://github.com/can1357/oh-my-pi/blob/v19.2.0/docs/compaction.md#experimental-notes-backed-context-windows)；[notes 投影](https://github.com/can1357/oh-my-pi/blob/v19.2.0/packages/coding-agent/src/session/session-context.ts#L730-L754)；[维护提交](https://github.com/can1357/oh-my-pi/blob/v19.2.0/packages/coding-agent/src/session/session-maintenance.ts#L2984-L2999)。

## 决策量，不是统一的长度线

同时冻结 **保留＋同一份已核验工作态** 和 **重建＋该工作态**，以相同科学验收节点为终点。先由独立验收方确认阶段闭合、无挂起工具调用、所有必须原件/反证/版本在决策时可见、下一步合法且能恢复；只保留关键词或「原件仍在盘上」不算通过。预算不足优先减少不区分假设的工作，不降低核心判断的 MAX 或取消必要审查。

逐请求使用互斥的普通输入、缓存读、缓存写、输出四桶。写价是该 token 的总价；上游若用叠加费或量纲不同，从真实账单先转换，不能重复算普通输入。各期可列多次请求（包含维护、回取、重新核验和重试），已记入的不要再加。同档对照全热、重建仅首调额外冷时，删去 D 个旧缓存 token，导致 L 个存留 token 首次按普通输入计费，比较接下的 n 次匹配请求：`Δ = (普通价 − 读价)·L − n·读价·D + 额外开销`。读价 5%、D=20K、L=10K 时，第一步多出 8.5K 普通 token 等价；第 10 步才转为净省。若回暖延迟、换路由或原本也会变冷，这个式子的假设失效。不能从一条保留轨迹估计重建后的回暖、回取或完成概率。

[Pixel 公开目录](https://api.ai-pixel.online/api/pricing) 对所查 Sol/Astra 的 `tiered_expr` 是 `len >= 272000`，高档输入/读/写 ×2，输出 ×1.5；它不是官方 OpenAI 的比较符，也不是该组的实扣证据。跨档时共同前缀及相同输出也要重新计价。`billing_length` 必须由评估者显式给出，不从 OMP UI 估计或 JSON 长度猜。必要时采用跨档与不跨档的成对情景来检验敏感性。

`python -B <工具目录>/context_budget.py <计划.json>`。最小格式（金额量纲相同；单价以每百万 token 计）：

```json
{
  "schema": 1,
  "checkpoint": {"phase_closed": true, "pending_tool_calls": 0, "next_action_verified": true,
    "required": ["negative-control@v2"], "verified_visible": ["negative-control@v2"]},
  "scenarios": [{"id": "warm", "min_steps": 1, "window_tokens": 1000000, "reserve_tokens": 20000,
    "min_savings": "0.001", "tariff": {"base": {"ordinary": 2, "read": "0.1", "write": "2.5", "output": 10}},
    "setup": {"keep": [], "rebuild": []},
    "steps": [{"keep": [{"ordinary": 1000, "read": 90000, "write": 0, "output": 500}],
      "rebuild": [{"ordinary": 11000, "read": 60000, "write": 0, "output": 500}]}]}]
}
```

有阶梯的情景增加 `tariff.threshold` 和 `tariff.long`，每请求声明 `billing_length`；缺量或缺档的结果为 `unverified_usage`。`min_steps` 是**至少有这么多可比的后续里程碑**，不知道时为 0；每个里程碑两臂可有不同数量的调用。`setup` 一次性收费属于第 0 步。工具返回累积 `rebuild − keep`、持续回本点、可能停止点的最差差额和计划窗口余量；后期重读取可以擦去早期节省。只有所有合理情景都超过预冻收益裕量且证据门通过，才建议 `consider_isolated_rebuild`。窗口估计越界交给原生容量防护，不由此工具处置。

0.1.8 可用发行管理器运行 `python -B research_ultra.py --root <私有安装根> budget <计划.json>`。将 `tariff` 写成 `{"pixel_model":"gpt-6.2-sol","route_multiplier":"1"}` 或选择 `gpt-6.2-astra`。倍率 `1` 表示评估者声明使用公共报价基准。每笔请求分别提供 `billing_length` 和本机 `context_input_tokens`，后者包含该次请求的系统、工具和活跃消息占用估计。输出 `pricing.catalog_date` 给出价表快照日期。计费长度或倍率未知时费用结论为 `defer_unverified_usage`。本机估计未知时建议为 `defer_unverified_capacity`。跨档与回暖的替代假设应各自列为情景。

### 0.1.4：先比较不改前缀的精确回取

同一格式改为 `schema: 2`，并在每期（包括 `setup`）加 `refetch: [...]`，显式计入查询、原件读取后的下一次推理以及未命中重试。`refetch` 是**在共同检查点之后**暂缓尚未发送的候选材料、到需要时精确回取，不是假定能从既有热前缀删除 token。三臂必须有同一科学义务及输出边界，均给足必要控制。若当前证据/下一动作有疑问，先解决它，不以任一费用值许可切窗。工具按各情景的可能停止点算 `refetch_minus_keep` 与 `rebuild_minus_refetch`；仅当重建稳健击败保留和可行的回取时建议隔离重建。回取也不稳健时保留；容量冲突归原生。这个门是**同等科学结果**下的费用诊断；更全面证据带来的科研收益另行验收。

`schema: 2` 的 `checkpoint` 还要求 `pending_jobs`、`pending_evidence_updates` 两个非负整数。前者包括会影响此决策的后台运行和未处理唤醒：不能只看当前有没有工具调用。后者包括等待核验或归属的迟到更正。任一非零均卡住重建/等质量费用建议；不能用 0 代替未知。

### 0.1.11：按角色和研究阶段分账

`schema: 3` 保留三臂和检查点义务。每个情景用 `lanes` 取代顶层 `tariff`、`window_tokens`、`reserve_tokens`。例如 `"decision": {"role":"main","phase":"mechanism","window_tokens":1000000,"reserve_tokens":48000,"tariff":{"pixel_model":"gpt-6.2-sol","route_multiplier":"0.25"}}`。另给子 Agent、Advisor 或维护请求各自的 lane（`role` 为 `main`、`subagent`、`advisor`、`maintenance`），各自估计原生头寸和费用，不共享主角色的余量。每个请求写 `lane` 和显式 `context_input_tokens`，计费长度仍独立。`setup` 及每个 `steps` 项用 `required_lanes` 数组声明该阶段每臂必须有的角色请求（无要求用 `[]`）。少一条必要角色请求会报错；请求出现不能替代科学验收。所有价格须使用同一量纲。

跨角色汇总费用，同角色内按最紧头寸判容量。输出各 arm/lane 的已知峰值与 `fits`、`over` 或 `unknown`；明确越界不被同 lane 的缺量遮住。`consider_isolated_rebuild` 仍只比较假设，不调用压缩、不改任何角色的 MAX 或窗口。需要在停止区间所有可能点均过费用门；阶段未闭合、待处理反证或无完整维护成本时保持原生。

0.1.12：单次请求缺少输出用量时，`known_peak_tokens_with_reserve` 仍计入已知下界（已知原生输入加预留）。下界越界优先交给原生容量保护；未越界的下界不能证明容纳得下，费用仍未知。

活跃会话中候选 `research_view` 从 OMP 取**当前角色的占用估计和窗口**，保留清单指定的输出/审查余量后，为同阶段完整依赖选择必需范围或可容纳的扩展范围。这个 UTF-8 接纳代理既不预报 billable `len`，也不是并发硬上限；估计未知或批量源超限不补零、不暗中缩成缺反证子集。关键扩展确有判别力时可以跨报价档；路由、输出与科学关口不因 272K 自动改变。

### 0.2.0 候选的取证与维护入口

- `claim` 默认用 OMP 当前模型的窗口和维护阈值中较小值扣除输出与审查预留。用量取 OMP 当前估计和本地消息及固定开销估计的较大值。容量不足或不可核验时保留认领和代次，可在有余量时精确回取当前依赖。
- `research_lookup packet` 按当前授权版本取完整依赖闭包。`--carry-plan` 仍在显式批准的首调携带中使用。两者均依据版本事实，并使用容量代理限制追加内容。
- `restore` 核对检查点的证据闭包及当前任务依赖。闭包变化时返回 `checkpoint_evidence_changed` 并清除旧义务。默认模式在同一次工具调用中按实时头寸尝试携带完整现行闭包。`carry:false` 省去正文传输，仍执行相同的版本检查。Handoff 仍由 OMP 选择。
- `--context-offload` 允许主 Agent 选择更早任务的 `packet` 结果。每次投影核对当前认领、检查点修订和当前必需证据。存在在途项目作业、待处理原生唤醒、分支变化或无法校验时保留原文。成功时保留调用和结果 ID，用指针替换选定正文。原 journal 保留。换窗前缀损失与真实回暖成本需要分开测量。
- OMP 原生窗口维护继续有效。触发时各自核对当时窗口、当前任务义务、未处理消息、保留的工具批次和输出余量。原生 Handoff 的独立请求计入实扣。离线 `budget` 的估价建议和 272K 历史价档均不会触发自定义重建。

## 离线验证与停止条件

- 对冻结的 Sol 主线索引，在同一 transcript 按日志间隔 ≤30 秒分块，取每块首个输入 ≥272K 的余段（9 段、65 条；不新造长提示）。在假设去掉 20K 旧输入下，分别改变首次重建、写费和价档。一轮普通重建时，按公开档报价到最后一条有 6/9 段较低；三轮写入时只有 2/9，对所有可能停止点稳健更低的是 0/9。扁平费率的相应末点是 5/9、2/9。关闭/终点由观察窗口定义，不是未来承诺；没有历史科学检查点就不给重建建议。用这些反例否证固定长度线；不估算账户节省。
- 原生 `tests/verify_rollover.ts` 在 Windows OMP 19.2.0 上用合成 journal 和隔离 overlay。准备项 15→6，换笔记前后只共同保留 1 个准备项；已移出活跃请求的旧负对照仍可在原分支找回，近期调用和结果配对保留，重开进程仍见最新版。没有模型判断、命中/费用或 Advisor 行为对照。只改临时 journal。
- [CLM](https://arxiv.org/html/2609.37725v1) 的 context-as-file 和 SCR 分别依赖客户端可编辑状态与服务端 KV；[CacheBlend](https://arxiv.org/abs/2405.16444) 同样是服务端重算/拼接，不是 Pixel 客户端能力。[AutoCompact](https://arxiv.org/html/2610.02163v1#S3.F5) 的失败显示摘要可以记住错误却建议错误的下一步；[MemGPT](https://arxiv.org/html/2310.08560) 的分层检索也可能额外触发推理。[Context-Folding](https://arxiv.org/abs/2510.11967) 启发用分支分解，但原文结果不能当作闭源路线的实扣收益。
- 不为验证旧四次零读重放或预热。自然阶段有相同准备工作态、可核对的迟到反证、两臂全账与独立下一动作验收，且能改变采用决定，才做小规模在线试验。结构相同、准备项数或公开报价均不能替代生产缓存/实扣。缩短上下文但错读反证、串版本或出现系统性缓存退化的候选，不作生产默认。

### 复现原生换窗反例（只使用新建临时 profile）

在解压后的 0.1.3 目录用 Windows PowerShell 启动。此夹具会写自己的合成 journal；不要给它生产 profile，不要追加提示。检查两次 `RU_WINDOW` 均为 `ok:true` 且 `providerPrepares:0`，不能只看进程退出码。

```powershell
$source = (Resolve-Path .).Path
$test = Join-Path ([IO.Path]::GetTempPath()) ('RU native window ' + [Guid]::NewGuid())
$work = Join-Path $test 'fixture'
New-Item -ItemType Directory $work | Out-Null
$overlay = Join-Path $test 'rollover.yml'
@'
compaction:
  experimentalContextManagement: true
  keepRecentTokens: 160
advisor:
  enabled: false
'@ | Set-Content -Encoding ascii $overlay
$ru = @('-B', "$source\research_ultra.py", '--root', "$test\profile")
python @ru install
$oldKey = $env:PIXEL_API_KEY
try {
    $env:PIXEL_API_KEY = 'research-ultra-check-not-a-credential'
    $env:RU_NATIVE_WINDOW_ROOT = $test
    $flags = @('-p', '--mode=json', '--no-title', '--no-rules', '--no-context-files', '--no-lsp',
               '--trusted-extension', "$source\tests\verify_rollover.ts", '--config', $overlay,
               '--session-dir', "$test\fixture-sessions")
    Push-Location $work
    try {
        $env:RU_NATIVE_WINDOW_MODE = 'rollover'
        python @ru launch -- @flags
        $env:RU_NATIVE_WINDOW_MODE = 'reopen'
        $journal = Get-Content -Raw "$test\locator"
        python @ru launch -- @flags --resume $journal
    } finally { Pop-Location }
} finally {
    $env:PIXEL_API_KEY = $oldKey
    Remove-Item Env:RU_NATIVE_WINDOW_ROOT,Env:RU_NATIVE_WINDOW_MODE -ErrorAction SilentlyContinue
}
```

临时 overlay 的 160 token 和停用 Advisor 仅为缩小确定性夹具，不能外推到生产容量或审查质量；验收后清理该临时根。
