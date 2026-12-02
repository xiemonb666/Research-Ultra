# RU-SKB 科研知识库

## 权威与范围

RU-SKB 将跨项目发布的知识保存在安装根的 `knowledge.sqlite` 中。项目继续用 `.ru-tasks/state.sqlite` 管理任务、证据、执行和独立审查。发布者指定可见项目，接收者可以检索并绑定确切版本。搜索返回定位信息。打开条目时校验来源、受众、版本和所需知识闭包，再返回获准共享的摘要和论据。原始测量、项目路径和签名验收文件由来源项目持有。

接收方可见的 `digest` 由集合、条目和版本确定。共享 `packet` 项中的 `sha256` 校验实际返回的文本。采集指纹、实现散列和来源证明只用于本机迁移及来源核验。已有链接继续按库内摘要校验。使用修复版会话读取共享知识，已有 journal 中曾写入的工具响应保留原记录。

同一受信任工作站使用一个安装根运行这些项目。发布、纠正或撤回各提交一笔知识库事务。已登记项目的受管理写入按知识库、项目账本的顺序取锁，每次只提交一个数据库。源文件读取仍依赖冻结文件契约。独立保管的密封材料应留在 evaluator 的访问范围内。同一 OS 用户下拥有文件读取能力的程序可以直接读取其账号有权访问的文件。独立信任域需要各自的 OS 权限与发布者签名。

| 方案 | 对比与取舍 |
| --- | --- |
| 逐个查询其他项目或使用全局 Mnemopi | 项目可以自由组织自己的私有证据。允许普通检索器直接查询多个项目会扩大它的权限，复制结果也会失去实时撤回和审查世代。Mnemopi 继续处理项目内索引。 |
| 项目事务写出发布事件，再由外部索引消费 | 适用于分布式来源，需要序列、重复投递、撤回延迟和在线权威协议。快照可以说明所签署时点的状态，当前有效性取决于在线来源。 |
| 独立 SQLite 发布库与原项目实时验收 | 采用。知识版本和获准受众集中提交，来源项目负责证据及验收。旧版本绑定在读取、认领、执行、发布、验收和下游依赖中受检。单机工作流无需另启服务。 |

跨库事务的取舍依据 SQLite 对 WAL 的恢复语义。证据节点保存版本与出处，实验执行、科学验收和撤回各自拥有时间与权威。团队备份须保管完整安装根数据库和原项目台账，使用 SQLite 一致的备份操作。迁移私有项目路径或跨主机交换的授权与复验由操作者管理。 [SQLite ATTACH](https://sqlite.org/lang_attach.html) · [W3C PROV-DM](https://www.w3.org/TR/prov-dm/) · [Workflow Run RO-Crate](https://www.researchobject.org/workflow-run-crate/profiles/provenance_run_crate/)

## 操作示例

来源和接收项目使用同一安装根。首次创建知识库时使用 `tasks knowledge-enroll <项目别名> --initialize`。库已存在时使用 `tasks knowledge-enroll <项目别名>`。升级后可用旧别名重跑一次登记，把现有知识库身份固定到项目账本。若已绑定的库丢失，请恢复备份。

发布者确认精确文本、来源和受众后，从来源项目运行 `tasks knowledge-publish release.json`。以下文件中的 `observations@1` 是来源项目已发布的本地证据。`expected` 指知识库内该条目的当前最高版本。

```json
{
  "id": "weighted-basis-control",
  "expected": 0,
  "kind": "counterexample",
  "title": "非等权的基变换对照",
  "statement": "欧氏正交旋转能改变非等权设计的损失，需检查加权 Gram 矩阵。",
  "conditions": "坐标权重不同，保持其他实验条件固定",
  "falsifier": "重新拟合后加权损失与加权 Gram 矩阵都保持不变",
  "evidence": [["observations", 1]],
  "audience": ["recipient"]
}
```

`finding`、`transfer` 用 `task` 绑定当前独立验收。`failure` 用 `task` 绑定具有见证材料的科学拒绝。`method` 用 `episode` 绑定已执行且独立验收的 Harness² 开发对照及其采集身份。定理、文献、开放问题、实验与反例可绑定版本证据，接收者按 `review` 字段区分发布依据。用 `citation` 记录获准披露的出处，用 `requires` 关联所依赖的已发布版本。派生条目的受众覆盖受发布依赖授权的项目。密封科学评估在独立 evaluator 环境中执行。

通过全部六项检查的配对结果可以用 `evidence` 保存和发布。以该实验作 `finding` 或 `transfer` 的来源时，还须跨越其预注册阈值。操作者仍负责核对发布文字的方向、效应和适用范围，并与签署结果一致。

| 正常研究动作 | 命令或工具输入 |
| --- | --- |
| 按条件检索 | `research_lookup knowledge_search` 用 `{"query":"基变换","kind":"counterexample"}`。也可用 `tasks knowledge-search <json>`。 |
| 打开当前版本 | `research_lookup knowledge_open` 用 `{"id":"weighted-basis-control","version":1,"reserve":9000}`。CLI `tasks knowledge-open <json>` 只需 `id`、`version`。 |
| 在项目中固定版本 | 加入项目后 `research_project knowledge_link` 或 `tasks knowledge-link <json>`，输入 `{"id":"weighted-basis-control","version":1,"local":"metric-guard","expected":0}`。 |
| 在科研任务中使用 | `define` 的 `evidence` 加 `[["metric-guard",1]]`，或将该引用写入科学实验声明。对已登记的待审批 CPU/GPU/外部任务，用 `tasks knowledge-bind <json>`，其中 `task` 指任务 ID，`evidence` 指引用。 |
| 转用已验收方法 | 完成接收侧参考和两项探测，在 `harness_transfer` 增加 `"knowledge":["linked-method",1]`。实现摘要和适用条件须匹配，采集须独立。接收侧仍需实际执行及独立验收。 |
| 修订或撤回 | 更新 `expected` 后发布新版本，或 `tasks knowledge-withdraw <id> <version> <reason>`。撤回写入下一版本号的记录。用新版本显式更新本地引用并另登记受影响任务。 |

发布方可提供 `application`，字段为主题 `topics`、必需条件 `requires`、排除条件 `excludes` 和可选的 `design`。设计冻结 `intervention`、正负 `controls`、`outcomes` 和按竞争假设 ID 索引的 `predictions`。问题用 `knowledgeScope:{topics,facts}` 登记当前声明的适用范围，`discovery` 自动返回候选定位、未确认条件和排除命中。精确打开并核实事实后，先本地链接，再将 `design` 引用绑定到未审批任务。撤回会影响当前实验验收和解释集合。

检索和发现视图分别报告知识库的可用性、项目登记及可见匹配。已登记且有可用目录时，正常零命中仍报告目录就绪。`discovery` 的知识状态与实验可见性独立。已绑定的来源无法核实时，受影响的实验显示当前派发或验收阻塞。

`rc.7` 的公开方法转用通过 [开发对照程序](studies/core-mechanisms/transfer_study.py) 记录两个暴露的实际模型提案和派发操作。新任务使用独立采集，先核验指定受众、来源方法代次和适用条件。实际使用的任务在审批前绑定知识。撤回后验证绑定任务失去来源支持、未绑定对照仍可重核。知识效果按首个实际操作和独立结果衡量。

认领时已有的 Evidence Carry 接纳任务证据，包括已选中的知识引用和必要闭包。头寸不足时按原有语义保留认领，之后可用 `packet` 精确回取。项目检查点记录证据版本和下一步义务。离线预算分别比较保留、本地回取和新窗口。Control Center 的 Memory 显示项目快照中的授权条数及实际检索和链接事件。短清单开销、实际缓存、独立科研结果和网关实扣各自测量。

来源撤回或门禁变化、证据过期和数据库失联都会使依赖引用失效。历史事件和当时已发送的字节保留原有身份。使用 `launch --no-knowledge` 关闭标准会话的共享知识工具。已绑定该库的任务需要当前知识检查才能派发和验收。工具关闭的盲态首判使用单独冻结的共同项目证据，解盲前只公开角色与状态。

底层观测撤回后，来源项目可以看到具体原件和版本，例如 `support@1`。接收项目的直接打开、依赖闭包和证据包统一返回 `shared knowledge source is no longer valid`。该错误也会出现在受影响任务的准入和当前交付检查中。知识版本更正须显式发布并重新绑定。
