# 预应力桥梁张拉、孔道灌浆与施工支承荷载簿

这是虚构桥梁训练台的离线台账。所有参数、几何、矩阵、限值和裁定都是合成训练定义，仅用于训练。使用 Python 3.11+ 标准库和 SQLite。

## 启动与查询

以下文档中的 `bridge` 是在仓库根目录运行 `python3 -B -m bridge` 的简写。

```sh
scratch=$(mktemp -d /tmp/bridge-training.XXXXXX)
python3 -B -m bridge --db "$scratch/ledger.sqlite" init
python3 -B -m bridge --db "$scratch/ledger.sqlite" seed --file fixtures/linked-seed.json
python3 -B -m bridge --db "$scratch/ledger.sqlite" tendon status --id T1
python3 -B -m bridge --db "$scratch/ledger.sqlite" grout status --id D1
python3 -B -m bridge --db "$scratch/ledger.sqlite" support status --id S1
```

`init` 可重复执行，SQLite `user_version` 为模式版本。`seed` 只登记定义，要求空训练库。`fixtures` 中的 `tendon-seed.json`、`grout-seed.json`、`support-seed.json` 可分别用于空库实训。`linked-seed.json` 将三个子系统联办。定义文件包含标定时间窗、分段几何、出口规则、支承容量和具名矩阵行列。

`grout batch-status --id B1` 查询浆批及试样。`history` 列出按发生次序排列的请求、报送和冻结裁定。`status`、`batch-status`、`history` 支持 `--at MINUTE` 查看指定分钟末的台账，默认使用最新事件分钟。使用自定义场景时可传 `--scenario ID`。查询 JSON 包含单位、规则及矩阵版本、实绩、证据引用、判定与原因。

## 业务回执

每个变更命令接收一个 `--file PATH` JSON 对象。共同字段为 `request`（库内唯一键）、`minute`（训练发生分钟）、`seq`（同刻顺序）及可选的 `scenario`（默认 `training`）。观测可提供 `sample` 和 `sample_seq`，默认使用发生时刻。`receipt` 是独立于请求键的物理标识。分钟和序号为非负整数。时间区间为 `[开始,结束)`，数值窗含两端。量值接受整数和十进制或有理字符串，输出约分文本。单位为 N、mm、mm²、MPa、g、mL 和 min。

| 入口 | 业务字段 | 实例字段 |
| --- | --- | --- |
| `tendon step` | `tendon`、`level`、`side`、`jack`、`pressure`，可选 `round`、`anchor`、`calibration` | `{"tendon":"T1","level":1,"side":"L","jack":"jack-L","pressure":4}` |
| `tendon assess` | `tendon`、`elongation` 分端值，可选 `round`、`replaces` 分端旧观测 ID | `{"tendon":"T1","elongation":{"L":20,"R":16}}` |
| `tendon unload` | `tendon`、`receipt`、`ends` 分端卸载见证，可选 `round` | `{"tendon":"T1","receipt":"u1","ends":{"L":"已卸左端","R":"已卸右端"}}` |
| `tendon lock` | `tendon`、`receipt`、`witness`、`slip` 分端回缩，可选 `round`、`replaces` 原回缩证据 ID | `{"tendon":"T1","receipt":"a1","witness":"双端见证","slip":{"L":2,"R":1}}` |
| `grout mix` | `batch`、`rule`、`water`、`powder`、`receipt` | `{"batch":"B1","rule":"recipe","water":2,"powder":4,"receipt":"m1"}` |
| `grout specimen` | `batch`、`specimen`、`kind`（`flow` 或 `expansion`）、`value`，可选 `replaces` 原试样 ID | `{"batch":"B1","specimen":"f1","kind":"flow","value":4}` |
| `grout inject` | `duct`、`work`、`batch`、`interval`、`input`、`pressure`、`outlets`、`receipt`，可选 `start_seq` | `{"duct":"D1","work":"w1","batch":"B1","interval":[3,4],"input":8,"pressure":2,"outlets":{"front":{"volume":1,"flow":4},"last":{"volume":0,"flow":4}},"receipt":"p1"}` |
| `grout interrupt` | `duct` | `{"duct":"D1"}` |
| `grout finish` | `duct` | `{"duct":"D1"}` |
| `support load` | `stage`、`column`、`action`（`add` 或 `remove`）、`value`、`receipt` | `{"stage":"S1","column":"beam","action":"add","value":60,"receipt":"w1"}` |
| `support observe` | `stage`、`reactions` 分支反力，可选 `displacements` 梁段位移与 `replaces` 原观测 ID | `{"stage":"S1","reactions":{"A":24,"B":16,"C":20},"displacements":{"beam":"1/2"}}` |
| `support transfer plan` | `stage`、`support` | `{"stage":"S1","support":"C"}` |
| `support transfer confirm` | `stage`、`support`、`generation`、`receipt`、`witness`，可选 `plan`、`reactions`、`displacements` | `{"stage":"S1","support":"C","generation":1,"receipt":"r1","witness":"现场见证","plan":"plan-C","reactions":{"A":34,"B":26}}` |
| `support reinstall` | `stage`、`support`、`generation`（复装前代次）、`receipt`、`witness` | `{"stage":"S1","support":"C","generation":1,"receipt":"i1","witness":"复装见证"}` |
| `support reconcile` | `stage`、`reactions`、暂停时的 `anomaly`，可选 `replaces`、`displacements` | `{"stage":"S1","anomaly":"confirm-C","replaces":"confirm-C","reactions":{"A":34,"B":26}}` |
| `support close` | `stage` | `{"stage":"S1"}` |
| `handover submit` | `stages`、实际核过的 `specimens`、`receipt`（只读排单见 `handover check --file`，字段 `stages`、`limit`、可选 `urgent`、`at`） | `{"stages":["S2","S3"],"specimens":["B1-exp"],"receipt":"review-b1"}` |

例如，把 `{"request":"beam-1","minute":0,"seq":1,"stage":"S1","column":"beam","action":"add","value":60,"receipt":"w1"}` 保存到 `/tmp/beam-load.json`，运行 `bridge --db "$scratch/ledger.sqlite" support load --file /tmp/beam-load.json`。各演示 JSON 也包含逐步的完整 `payload`。注入在结束时或其后入账。`start_seq` 可明确开泵的同刻顺序，默认使用回执的 `seq`。出口记录有实际排出但缺流动度时可省略 `flow`。

## 裁定与续办

| 退出码 | 类别 | 含义 |
| --- | --- | --- |
| 0 | `ok` | 命令完成。实卸回执可带 `released_with_anomaly`，支承已释放且阶段暂停。 |
| 2 | CLI 参数错误 | 由命令行解析器报告。 |
| 3 | `refused` | 训练规则拒绝。补正后用新请求键沿原对象办理。 |
| 4 | `conflict` | 输入、顺序、请求键或回执身份冲突。 |
| 5 | `retry` | 存储操作未完成。可用原请求键和载荷重试。 |

同请求键及规范载荷返回原裁定。已入账的同一物理回执可更换请求键重放，台账只入账一次。合法实卸回执在计划失效或读数有缺时仍记录实卸。根据异常原因补测、实移荷载或复装，再申请复核。实见复装创建下一在场代次。计划和实卸对照分别保留。

两端各用加载时适用的标定版本计算 `F=压力*k+b`。单段理论伸长为 `F*r*L/(E*A)`，分端求和。锚固后各端力为 `max(0,F-s*K)`，阶段使用两端较小值。示例中末级两端为 20 N，理论伸长为 20 和 16 mm，锁定力为 16 和 18 N，有效力为 16 N。

## 交班批量核查与浆龄签认

同一批浆可留在多个孔道、属多个阶段；交班时同一份膨胀报告只需核一次。`bridge/handover.py` 在**同一个台账截点**展开各阶段的孔道（沿用 `release.gates` 的展开方式），按 `filling.shares` 的实际留置份额（每份保留自己的 `mature_at` 与来源注入请求）向 `batches.qualified` 查膨胀试样；每个批次在一次核查内只做一次完整资格筛选并被所有孔道/阶段复用（结果中 `batch_evidence.<批>.qualification_runs` 与测试中的调用计数可复核）。

只读核查入口（也支持别名 `handover plan`）：

```sh
cat > /tmp/plan.json <<'JSON'
{"stages":["S1","S2","S3"],"limit":1,"urgent":"S1","at":20}
JSON
python3 -B -m bridge --db "$scratch/ledger.sqlite" handover check --file /tmp/plan.json
# 可选 --at MINUTE 覆盖文件内 at；limit 为本班可核原件份数上限，urgent 可省略
```

输入为待交班阶段列表 `stages`、原件份数上限 `limit`（非负整数）、可选急交阶段 `urgent`（必须在 `stages` 内）与截点 `at`（默认最新事件分钟末）。每个阶段给出互不混淆的裁定：

- `ready`：各孔均 `filled`、所有份额 `mature_at <= at`、每个实际留置批次都有当前合格膨胀原件；
- `duct_not_filled`：仍有孔道未完成充填；
- `shares_too_young`：充填已完成但有份额未到龄（`latest_mature_at` 给出最晚到龄分钟）——这是**未成熟**，不是缺报告；
- `missing_original`：某批次在截点没有任何仍合格的膨胀试样（含被 `replaces` 链替代或超窗）——**缺原件**；
- `stage_without_ducts`：阶段未挂孔道。

排单使用精确的子集枚举（配额内）：一个批次选一份合格原件即可，同一原件覆盖该批支持的全部份额；目标依次为“办齐套数最多 → 所用原件最少 → 批次元组字典序最小”。输出含 `maximum_sets` 与 `recommended`（默认推荐单：`specimens` 为实际要核的 `{id,batch}`，`stages`/`coverage` 为覆盖的阶段与每份原件对应的阶段），以及 `urgent_maximum_sets`、`urgent_plan`（必须覆盖急交阶段的最优单；急件本身不具备条件时 `urgent_feasible=false` 并给原因）和 `comparison.changed_stages`（两种安排各自覆盖/失去的阶段）。当某阶段 `ready` 但不在默认单内时，它属于**本班排不进去**（`summary.ready_but_not_selected`），其阶段裁定仍为 `ready`，绝不会写成未成熟。班组未规定取舍优先级时，实现默认推荐“套数最多、原件最少”的合批方案（`policy` 字段说明），急交方案并列可见，两方案限额与采信规则完全相同。例如 S1 只需 B2、S2/S3 共用 B1 且限额 1：默认单选 `B1-exp` 办齐 S2、S3（2 套），急交单选 `B2-exp` 办齐 S1（1 套），`comparison` 列出三段在两种安排间的变化。无急件的 A、B、B+C、C 四阶段、限额 2 时，最优为选 B、C 办齐需要 B、B+C、C 的三套，而不是先收下只需 A 的第一套。

审阅完成后按原送审单报送实际核过的原件（命令入口 `handover submit`，别名 `handover signoff`，走与其他变更相同的请求键、回执与重放机制）：

```sh
cat > /tmp/sheet.json <<'JSON'
{"request":"sheet-b1","minute":20,"seq":50,"stages":["S2","S3"],
 "specimens":["B1-exp"],"receipt":"review-b1"}
JSON
python3 -B -m bridge --db "$scratch/ledger.sqlite" handover submit --file /tmp/sheet.json
```

提交时逐阶段复核：阶段仍为 `ready`、所引试样存在且为膨胀类、在提交时刻仍经 `batches.qualified` 合格、且该套所引原件覆盖各阶段的全部必需批次；任一不满足返回 `refused`（如 `referenced_specimen_not_qualified`、`sheet_batch_evidence_incomplete`），不写签认。成功后每个阶段记录一条 `grout_signoff`（含回执、原件编号与批次、覆盖关系）。同一物理回执可用新请求键重放，返回原裁定；签认单可在 `handover check` 的 `sheets`/`signoff_sheets` 中按回执回查。

当前交班核查会在截点重新核对每张已签单所引原件是否依然合格：原件被正常 `grout specimen ... replaces` 的不合格试样替代后，原签认仍可查到，但该阶段 `signoff.state` 变为 `needs_review`（待复核，附 `specimen_replaced` 等原因）；若同批另有一份未被替代的合格报告，普通 `grout status`/逐阶段查询仍显示孔道 `mature`，交班核查却不会把这份**未经本次审阅**的原件自动算作已核——用它重新 `handover submit` 签认后，当前交班结果才恢复 `valid`。引用独立批次（如 B2）的签认不受 B1 替代影响。同分钟内先提交签认、后录入替代（`seq` 递增）与跨分钟顺序在分钟末截点得到相同的“原签认可查、当前待复核”结果。

浆龄签认只服务交班排单；`support transfer plan`、`support close` 仍通过 `release.gates` 独立核对钢束锁定、各孔道成熟以及支承在场/反力等全部原有门槛，签认不替代其中任何一项。

注入份额按完全混合定义分摊各口出浆。累计输入减排出等于留置。充填依赖各指定口的当前合格连续样段及残余空腔。成熟依赖现存份额的龄期及同批膨胀证据。支承矩阵按实际在场集合及列名联接。外荷载列系数和为 1，钢束内力列系数和为 0。预核与移交核验当前反力、所需钢束与孔道成熟条件。

## 演示与验证

`demo --case NAME` 为每个分支创建独立临时库，输出逐步裁定及最终台账。演示和测试数据库随临时目录清理。

本次本地执行结果如下。

| 实际命令 | 退出码 |
| --- | --- |
| `python3 -B -m bridge --help` | 0 |
| `python3 -B -m bridge --db "$scratch/ledger.sqlite" init`（`scratch` 为 `/tmp` 内临时目录） | 0 |
| `python3 -B -m bridge demo --case tendon-pass` | 0 |
| `python3 -B -m bridge demo --case tendon-hold` | 0 |
| `python3 -B -m bridge demo --case grout-pass` | 0 |
| `python3 -B -m bridge demo --case grout-hold` | 0 |
| `python3 -B -m bridge demo --case support-pass` | 0 |
| `python3 -B -m bridge demo --case support-hold` | 0 |
| `python3 -B -m bridge demo --case forming` | 0 |
| `python3 -B -m bridge demo --case remeasure` | 0 |
| `python3 -B -m bridge demo --case partial-release` | 0 |
| `python3 -B -m unittest`（17 项：基线 8 + 交班核查 9） | 0 |
| `python3 -B -m unittest test_handover`（交班批量核查与签认 9 项） | 0 |
