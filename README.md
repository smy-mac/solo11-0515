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

`init` 可重复执行，SQLite `user_version` 为模式版本。`seed` 只登记定义，要求空训练库。`fixtures` 中的 `tendon-seed.json`、`grout-seed.json`、`support-seed.json` 可分别用于空库实训。`linked-seed.json` 将三个子系统联办；`link-check-seed.json` 是临载查核专项小台账（见“临载查核”一节）。定义文件包含标定时间窗、分段几何、出口规则、支承容量和具名矩阵行列。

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
| `support check open` | `stage`、`check`（可选，默认用请求键）、`columns`（至多四个临载列；每列给非负区间 `[下限,上限]` 或单个上限值）、可选 `weighable`（本次点秤工位可称列） | `{"stage":"S1","check":"CK1","columns":{"X":[0,2],"Y":[0,4],"Z":[0,4]},"weighable":["X"]}` |
| `support check weigh` | `check`、`column`、`weight`（点秤测得该列当前总重，N）、`receipt`，可选 `stage`、`weighable` | `{"stage":"S1","check":"CK1","column":"X","weight":1,"receipt":"scale-X-1"}` |
| `support transfer plan` | `stage`、`support` | `{"stage":"S1","support":"C"}` |
| `support transfer confirm` | `stage`、`support`、`generation`、`receipt`、`witness`，可选 `plan`、`reactions`、`displacements` | `{"stage":"S1","support":"C","generation":1,"receipt":"r1","witness":"现场见证","plan":"plan-C","reactions":{"A":34,"B":26}}` |
| `support reinstall` | `stage`、`support`、`generation`（复装前代次）、`receipt`、`witness` | `{"stage":"S1","support":"C","generation":1,"receipt":"i1","witness":"复装见证"}` |
| `support reconcile` | `stage`、`reactions`、暂停时的 `anomaly`，可选 `replaces`、`displacements` | `{"stage":"S1","anomaly":"confirm-C","replaces":"confirm-C","reactions":{"A":34,"B":26}}` |
| `support close` | `stage` | `{"stage":"S1"}` |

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

注入份额按完全混合定义分摊各口出浆。累计输入减排出等于留置。充填依赖各指定口的当前合格连续样段及残余空腔。成熟依赖现存份额的龄期及同批膨胀证据。支承矩阵按实际在场集合及列名联接。外荷载列系数和为 1，钢束内力列系数和为 0。预核与移交核验当前反力、所需钢束与孔道成熟条件。

## 临载查核

反力台账读数与台账反力对不上时，`support check open` 开一份临载查核，用同一组非负“漏记量”解释全部在位支承的读数；查核是只读分析加查核记录，**不改荷载、不替换反力观测，也不产生卸架许可**，改账由班组另行办理。

- **基线口径**：查核以已锁实绩计算基线，沿用 `bridge/reactions.py` 的在位矩阵、实荷载和反力观测口径，引用实际采用的矩阵版本、锁定证据（如 `T1` 的 `anchor_slip`）和反力观测 ID。缺少必要矩阵输入（例如 T1 尚未锁定、基线缺力）、反力观测已过时（签名与当前基线不一致）或读数未覆盖当前全部在位支承时，入口返回 `refused / check_baseline_not_ready` 并在 `blockers` 中逐项指出缺什么，不把那部分误差分给临载列。
- **模型与结论**：`columns` 指定至多四个 `stage.temporary` 列，每列给出非负可能漏记区间（N，接受整数、十进制字符串或 `a/b` 有理字符串）。设变量 `d_c` 为各列漏记量，按锁定矩阵把 `Σ 系数·d_c` 同时加到各支承基线反力上，并逐支沿用 `stage.tolerance` 偏差容许量。求解用精确分数枚举活动约束顶点，输出每列当前可行上下界（约分文本）、合计区间和至少两组能复算全部读数的解释（含预测反力与残差）。结论分三类持久化：`no_solution`（无解，并给出无法由这些列改变的支承诊断）、`multiple`（仍有多个解释）、`unique`（各列漏记量已唯一确定）。分数输入与贴容差边界的结果按 `Fraction` 精确复算。
- **点秤建议**：多解时 `recommendation` 只从本次 `weighable`（默认全部查核列）中选一个当前可行区间仍非退化的列。默认策略 `decisive_then_width_then_order`：优先“存在一次点秤读数即可让整组模型唯一”的列，其次可行区间宽度，最后按查核列次序确定性兜底；候选列的区间、宽度、是否可一次定责和理由都随当前可行解释与称量条件重算，不按样例列名写死。
- **补交回执**：`support check weigh` 以具名 `receipt` 把点秤结果补到已开查核；约束值为“该次称量总重 − 查核基线中该列账面量”。与已采信证据相容的回执被采信并收窄区间、刷新结论与建议；使模型无解的回执保存为 `conflict` 回执供复核，当前结论仍只按已采信证据出具。同一具名回执或同一请求键重放不重复改变证据（走台账既有的请求/回执去重）。
- **基线冻结**：开查核时钉住阶段 `source/source_time` 与基线荷载快照。称量期间若有人经正常 `support load` 入口加过重量（即使随后撤回原账面量），旧查核标记 `frozen_load_changed`，新称量返回 `refused / check_baseline_load_changed` 且不接纳；旧结论仍可经 `support check status --id CK` 或 `support status --id S1` 的 `checks` 回看。

`fixtures/link-check-seed.json` 是从 `linked-seed.json` 改出的实训小台账：梁重 60 N 由 A/B/C 均分（各 20 N），T1 系数为 `1/4、-1/4、0`，按正常张拉锚固流程实锁到 `T=16` N 后基线反力为 A=24、B=16、C=20；临载为 X、Y、Z 三列且都只向 B 传力，账面量均为 0，查核区间 X `[0,2]`、Y/Z `[0,4]`，容差 0。报 `24,20,20` 时查核得三列漏记合计恰为 4 N 且多解，默认建议先称可单独解释全部偏差的 Y；限定只可先称 X 时建议 X，X 称得 1 N 后 Y/Z 上界均收窄到 3 N；随后 Y=4 N 与 X=1 冲突（回执留档、结论维持 X=1、Y+Z=3），再交 Y=3 N 即确定 `(X,Y,Z)=(1,3,0)`。改报 `25,19,20` 则无解，诊断指向 A：X/Y/Z 无论怎样分摊都改变不了 A 的反力。完整回归见 `test_link_check.py`。

```sh
scratch=$(mktemp -d /tmp/bridge-check.XXXXXX)
python3 -B -m bridge --db "$scratch/ledger.sqlite" init
python3 -B -m bridge --db "$scratch/ledger.sqlite" seed --file fixtures/link-check-seed.json
# …按 test_link_check.py 的顺序办理梁重、T1 四级张拉/评估/锁定与 support observe…
python3 -B -m bridge --db "$scratch/ledger.sqlite" support check open --file check-open.json
python3 -B -m bridge --db "$scratch/ledger.sqlite" support check weigh --file scale-x.json
python3 -B -m bridge --db "$scratch/ledger.sqlite" support check status --id CK1
```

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
| `python3 -B -m unittest`（18 项：`test_bridge.py` 8 项、`test_link_check.py` 10 项） | 0 |
