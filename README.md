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
| `support reinstall` | `stage`、`support`、`generation`（复装前代次）、`receipt`、`witness`；周转位另需 `dispatch`，建议带 `unit` | `{"stage":"S1","support":"C","generation":1,"receipt":"i1","witness":"复装见证","dispatch":"d1","unit":"Y"}` |
| `support reconcile` | `stage`、`reactions`、暂停时的 `anomaly`，可选 `replaces`、`displacements` | `{"stage":"S1","anomaly":"confirm-C","replaces":"confirm-C","reactions":{"A":34,"B":26}}` |
| `support close` | `stage` | `{"stage":"S1"}` |
| `support dispatch` | `items` 空位申请列表（每项 `stage`、`support`），可选 `policy`（`near` 默认 / `fit`） | `{"request":"d1","minute":10,"seq":1,"items":[{"stage":"S1","support":"C"},{"stage":"S2","support":"C"}]}` |

例如，把 `{"request":"beam-1","minute":0,"seq":1,"stage":"S1","column":"beam","action":"add","value":60,"receipt":"w1"}` 保存到 `/tmp/beam-load.json`，运行 `bridge --db "$scratch/ledger.sqlite" support load --file /tmp/beam-load.json`。各演示 JSON 也包含逐步的完整 `payload`。注入在结束时或其后入账。`start_seq` 可明确开泵的同刻顺序，默认使用回执的 `seq`。出口记录有实际排出但缺流动度时可省略 `flow`。

## 具名周转支承

相邻阶段可共用一批有编号的实物支承。周转管理**只对种子里显式列入阶段 `turnover` 列表的支承位生效**；未列入的支承位和 `support-seed.json`、`linked-seed.json` 等已有样例仍按支承位登记容量办理，不要求发料记录。

种子在阶段定义中加 `"turnover": ["C"]` 显式启用；顶层 `units` 登记每根实物的 `id`、`rated`（额定承载力，N）、`location`（存放点）、`pickup_order`（就近顺序，越小越近）和可选 `initial`（初始在位绑定 `{"stage":"S1","support":"C"}`，默认绑定该位第 1 代在场记录）。初始已经在位的实物在播种时即与对应 `support_presence` 代次绑定。`fixtures/support-turnover-seed.json` 是两阶段验收样例：S1 梁重 60 N、装回 C 后三点各 20 N（验收矩阵把 30 N 临时荷载全部记到 C，加荷后读数 20/20/50）；S2 梁重 90 N，缺 C 时 A、B 各 45 N，装回 C 后 A、B 各 15 N、C 为 60 N；两处 C 的位置容量均为 65 N；X 额定 65 N、在发料点（`pickup_order` 1，先在 S2/C 服役），Y 额定 45 N、在另一料架（`pickup_order` 2，先在 S1/C 服役）。

`support dispatch --file ORDER.json` 是发料入口，一单可含一个或多个空位 `items`。分配规则：

1. 每个空位按其阶段**当前荷载**和该单内同阶段位置**一并装回后的在位集合**选矩阵求核定反力；矩阵或必需荷载缺失时整单拒绝（`dispatch_matrix_unavailable`）。
2. 每个位置的核定反力不得超过该支承位登记容量；每根候选实物的额定承载力不得小于核定反力。
3. 整单做一次全局二分匹配（不是逐位挑件后冻结）：任一线无合格实物或无完美匹配时整单拒绝（`no_qualified_unit`，结果带每位置的需求、位置容量与合格件清单），不占用任何实物。
4. 默认策略 `policy:"near"`：在可行匹配中优先就近取件（`pickup_order`、编号），减少搬运；可选 `policy:"fit"`：优先发额定最小且满足需求的件，保留高承载件。两种策略都保证整单可行且签发后不得换件。
5. 签发结果 `items` 逐项列出 `stage`、`support`、`expected_generation`（复装后将创建的在场代次）、`unit`（实物编号）、`demand`（核定反力）、`rated`、`position_capacity`、`matrix`。同一 `request` 键及规范载荷重送返回原裁定；不同请求并发争用同一实物时由 SQLite 写事务串行化，只有一笔占用。

签发只把实物置为 `issued`（待安装）。随后现场必须走正常见证安装：`support reinstall` 对周转位核对 `dispatch` 签发记录、`unit` 实物（若报送则必须与签发一致）和 `expected_generation`（必须等于当前缺位代次加一），通过后才把领用转为在位、在场代次加一，并把实物绑定到新代次。旧代次的签发记录用于新代次安装会被拒绝（`dispatch_generation_mismatch` 或 `dispatch_item_consumed`）；周转位复装未带 `dispatch` 拒绝（`dispatch_required`），普通支承位不受影响。

周转位在役反力核定改用**真正装上的那根实物的额定承载力**作为在役上限：计算与实测超限分别给出 `over_unit_capacity:<位>` 与 `observation_over_unit_capacity:<位>`，结果 `limits` 同时给出 `limit`（在役上限）、`source:"unit"`、`unit` 和 `position_capacity`（位置登记容量）；未装具名实物时回退位置容量，原因码仍为 `over_capacity` / `observation_over_capacity`。例如 Y（45 N）装到 S1/C 后，C 的计算与实测 50 N 都会指出超过在役 45 N 上限，但不超过位置 65 N，此时 `support transfer plan` 以 `current_reactions_unverified` 拒绝卸架预核。

见证拆除 `support transfer confirm` 按原流程记录实卸：即使没有有效预核而使阶段挂起（`released_with_anomaly`），也会把**本次拆下且绑定该代次的那根实物**恢复为 `available`，并在 `release_step` 行记录 `unit`。旧安装回执重放走请求/回执去重，返回原结果，不会再次占用实物；已保存的 `support_dispatch`、`release_step`、观测和历史事件均可回查。查询：`support status --id S1` 的 JSON 增加 `support_units`（全部实物当前状态与绑定）和 `dispatches`（涉及该阶段的签发单）；`support unit-status --id Y` 返回该实物的台账视图、签发单与拆除记录。

离线回归见 `test_turnover.py`（12 个用例，覆盖组合单全局匹配 Y→S1/X→S2、同阶段多位一并装回的矩阵集合、幂等重送、并发争用、占用位拒签与签发后换件拒装、默认就近策略的先后后果与恢复、`fit` 策略、矩阵/荷载缺失拒签、非启用位兼容、Y→S1 过载核定、预核拒绝、无预核实卸回库、旧回执重放与旧代次拒装、CLI 入口与演示配方 `fixtures/support-turnover-main.json`）。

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
| `python3 -B -m bridge demo --case support-turnover` | 0 |
| `python3 -B -m bridge demo --case forming` | 0 |
| `python3 -B -m bridge demo --case remeasure` | 0 |
| `python3 -B -m bridge demo --case partial-release` | 0 |
| `python3 -B -m unittest`（20 项：`test_bridge` 8 项、`test_turnover` 12 项） | 0 |
