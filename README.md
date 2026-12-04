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
| `support transfer route` | `stage`，可选 `transfer`（单定义时省略） | `{"stage":"S1"}` |
| `support transfer move` | `stage`、`block`、`source`、`target`、`receipt`、`witness`，可选 `route` | `{"stage":"S1","block":"Q","source":"east","target":"Z","receipt":"m1","witness":"现场见证"}` |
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

## 配重倒运放行

阶段定义可携带 `transfers`：登记具名配重（固定 `weight`、`initial`、`final`）、单块允许搬运边 `edges`（每条为两个临载列名）以及必须腾空的位置 `vacate`。登记位置必须属于阶段 `temporary` 列，每处最多容纳一块；登记时各配重重量直接计入初始列，之后普通 `support load` 仍可操作未受管理的列，但对受管理列的增删一律以 `column_managed_by_transfer` 拒绝。未登记 `transfers` 的阶段沿用原有临载规则。

`support transfer route` 只在矩阵唯一、必需荷载齐备且当前观测合格时放行。它在当前支承集合下穷举每次只搬一块、满足占用与反力容量的完整路线，路线终点须让所有 `vacate` 位置（含借用暂存位）腾空。存在多条可行路线时采用唯一默认决策：逐落位取按支承名排序的字典序最小反力向量，即优先压低最吃重支承的反力、保住结构余量这一现场利益；申请人无需指定计算模式，决策依据随路线回执的 `decision` 留存。签发只落台账路线，不移动任何荷载；矩阵、输入或合格观测不足，或不存在走得通的路线时分别拒绝。

`support transfer move` 按路线次序接收具名见证落位：同一事务内迁出原列、计入目标列并保存回执与 `load_event`；物理回执重放（含重开数据库后换请求键）返回原裁定，不重复迁载。每次落位后阶段观测清空，下一步必须取得落位后状态的合格观测；落位投影反力超限以 `transfer_step_reactions_unacceptable` 拒绝，已见证落位不可撤销，排除器材并补测后可从当前位置续办而无需重做。

启用清场要求后，`support transfer plan` 在现有当前实测与拆后理论反力裁定之外，再加一道清场闸门：任一 `vacate` 位置仍实际占用即返回 `transfer_clearance_incomplete`。`support status` 的 `transfer_routes`、`transfer_moves`、`transfer_clearance` 可核对路线、落位回执与待腾空位置。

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
| `python3 -B -m bridge demo --case transfer-pass` | 0 |
| `python3 -B -m bridge demo --case transfer-noz` | 0 |
| `python3 -B -m unittest`（14 项） | 0 |
