# 原生 OMP 换窗配对

[事前协议](PLAN.md) · [逐请求脱敏结果](RESULTS.json) · [实际运行的 OMP 扩展](checkpoint.ts) · [独立数值复核](evidence.py)

使用已发布原样的 `Research-Ultra-0.1.6.zip`、Windows OMP 19.2.0 和 Sol MAX。记录包含冻结指纹、实验叠加设置、完整科学请求、首个动作、网关用量与实扣，不含账户、真实请求 ID、私有凭据或原始会话。0.1.7 只分发实验，不自动启动或转移预算。数值材料为 [NIST Longley](https://www.itl.nist.gov/div898/strd/lls/data/Longley.shtml) 公开数据；剔除 1962 行是试验释放的样本变更，不是 NIST 勘误。

## 不付费复核数值和提交

从 0.1.7 解压目录运行；用新目录隔离 oracle，不交给模型读取：

```powershell
$out = (New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ('ru-native-oracle-' + [Guid]::NewGuid()))).FullName
python -B studies/native-rollover/evidence.py $out
$results = Get-Content -Raw studies/native-rollover/RESULTS.json | ConvertFrom-Json
foreach ($arm in 'append','rollover') {
    $answer = Join-Path $out "$arm.answer.json"
    $results.arms.$arm.answer | ConvertTo-Json -Compress | Set-Content -Encoding ascii $answer
    python -B studies/native-rollover/evidence.py $out --answer $answer
}
```

复算用有理数直接拟合 15 行，并验证删除公式与重新拟合完全一致。逐次收据另标明原生 `read` 的原/新调用绑定；复算数值不应替代原线上取证路径。

## 原生步骤与隔离边界

- 安装冻结的 0.1.6 ZIP 到新临时根里的 `profile`；临时根以 `RU paired rollover ` 开头，模型工作目录为该根的 `work`，数值生成目录为同级 `evaluator`。请勿使用生产 profile、生产会话或任何真实可计费凭据复核本机步骤。
- 将临时模型 `baseUrl` 指向不提供推理的本机端口，置 `PIXEL_API_KEY=research-ultra-local-relay-only`。用 `RESULTS.json` 的 `fixture.setting_overlay` 配置临时叠加层。原生启动 `launch -- -p --mode=json --no-title --no-extensions --no-skills --no-rules --no-context-files --no-lsp --model=pixel/gpt-6.2-sol --thinking=max --tools=read,grep,context_notes,new_context --config=<叠加层> -e <本目录checkpoint.ts> --session-dir <该臂目录>`；不传任何提示。
- `RU_ROLLOVER_ROOT` 指向临时根。先设 `RU_ROLLOVER_MODE=seed`，会话目录为 `journals/seed`，运行后读 `locator`。将该 journal 等字节复制到 `journals/append` 和 `journals/rollover`。以 `--resume` 恢复换窗副本、`RU_ROLLOVER_MODE=roll` 提交原生换窗，进程结束后以 `restore` 再开同一副本。追加臂的模式是 `append`。每次必须读取该根的 `native-<mode>.json`，不能只看退出码；对照笔记与精确回读散列应相等，换窗首视图应不含诊断。
- 实际在线实验把同一原生 Responses 请求体透传给 Pixel，按组及逐请求 ID 对账，无替换输出、附加暖缓存请求或重试。两臂原生 Provider 缓存键不同；工具运行仅允许当前分支的原始 `read`／`grep`，其它声明工具被拦截。要做新的在线试验必须用自己的明确授权及逐次预算控制；本目录没有自动扣费转发器，也不能把 `max_output_tokens` 当钱包硬限。
