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

`grout batch-status --id B1` 查询浆批及试样。`history` 列出按发生次序排列的请求、报送和冻结裁定。`status`、`batch-status`、`history` 支持 `--at MINUTE` 查看指定分钟末的台账，默认使用最新事件分钟。使用自定义场景时可传 `--scenario ID`。查询 JSON 包含单位、规则及矩阵版本、实绩、证据引用、判定与原因。`group status --id G1` 查询成组张拉登记、当前在位支承核算、交班差值结论和全部放行单（含每个预报回缩分支的续办路径）；`tendon status --id T1` 同时带出该束的放行单。

## 业务回执

每个变更命令接收一个 `--file PATH` JSON 对象。共同字段为 `request`（库内唯一键）、`minute`（训练发生分钟）、`seq`（同刻顺序）及可选的 `scenario`（默认 `training`）。观测可提供 `sample` 和 `sample_seq`，默认使用发生时刻。`receipt` 是独立于请求键的物理标识。分钟和序号为非负整数。时间区间为 `[开始,结束)`，数值窗含两端。量值接受整数和十进制或有理字符串，输出约分文本。单位为 N、mm、mm²、MPa、g、mL 和 min。

| 入口 | 业务字段 | 实例字段 |
| --- | --- | --- |
| `tendon step` | `tendon`、`level`、`side`、`jack`、`pressure`，可选 `round`、`anchor`、`calibration` | `{"tendon":"T1","level":1,"side":"L","jack":"jack-L","pressure":4}` |
| `tendon assess` | `tendon`、`elongation` 分端值，可选 `round`、`replaces` 分端旧观测 ID | `{"tendon":"T1","elongation":{"L":20,"R":16}}` |
| `tendon unload` | `tendon`、`receipt`、`ends` 分端卸载见证，可选 `round` | `{"tendon":"T1","receipt":"u1","ends":{"L":"已卸左端","R":"已卸右端"}}` |
| `tendon lock` | `tendon`、`receipt`、`witness`、`slip` 分端回缩，可选 `round`、`replaces` 原回缩证据 ID | `{"tendon":"T1","receipt":"a1","witness":"双端见证","slip":{"L":2,"R":1}}` |
| `tendon permit` | `group`，可选 `tendon`、`method`（缺省按登记默认次序与可续办工法自动选择） | `{"group":"G1","tendon":"X","method":"m-X-20"}` |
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

## 成组张拉与放行单

同一横梁上的多根钢束分轮张拉时，先锁哪一根会决定剩余钢束能否用现场已有工法把反力拉回交班要求。定义文件可用 `tension_groups` 按需登记一组（不少于两根）成组钢束、交班时指定支承之间允许的反力差，以及各束可用的张拉工法：

```json
"tension_groups": [{
  "id": "G1", "version": "v1", "stage": "S1",
  "tendons": ["X", "Y"], "order": ["X", "Y"],
  "handover": {"supports": ["A", "B"], "max_difference": 0},
  "methods": [{
    "id": "m-X-20", "tendon": "X",
    "levels": [{"L": 20, "R": 20}],
    "slips": [{"L": 0, "R": 0}, {"L": 2, "R": 0}],
    "requires_locked": []
  }]
}]
```

- `order` 是实现采用的默认首做次序（申请人不选模式）；`methods[].levels` 与该束 `tendons[].levels` 逐级对应，目标力必须落在该束原有各级力窗内；`slips` 是若干组末级两端回缩预报（须在该束端回缩窗内）；`requires_locked` 规定工法可使用前必须已锁定的同组钢束。
- 预判与 `anchorage.lock` 同口径：每组回缩按 `端有效力=max(0, 末级目标力-回缩×刚度)` 计算，取两端较小值为 T，并逐组保留两端搭配。锁后平衡按 `reactions` 的当前在位集合选矩阵，使用实荷载与已锁 T；尚未锁定的组内钢束在“逐次锁定后容量检查”中按零贡献预判，但零值与预测值绝不写入实绩，缺少的其他矩阵输入（如未登记的梁重、组外闸门束）也不补零。
- `tendon permit` 签发时只授权眼下的一根钢束和一种工法。签发前对所选工法的每一个登记回缩分支做续办树推演：该分支锁后反力必须全部在容量内，且后续每一种可选工法的每个回缩分支都要有能完成全组、满足交班差值的路径；任一分支无续办路径即拒绝开工（`permit_continuation_unavailable`；无满足前置条件的工法时为 `no_executable_permit`）。放行单记录本轮工法、默认次序、所依据的在位支承/矩阵/荷载来源与已锁证据戳，以及各可能锁后结果的 T、两端搭配、锁后反力和续办路径。
- 放行单绑定签发时的世界戳（在位代次、矩阵、阶段荷载来源、组内已锁证据）。尚未开工的旧单在支承、荷载或已锁实绩变化后再用于报送会被拒（`permit_stale`，重签后旧单置 `superseded`）。已有受理加载步的在途轮次不能靠重签换工法（`round_in_flight_permit_exists`）；轮次号只随真实 `tendon unload` 前进，重开数据库或重送请求都不会多开一轮（请求键与回执幂等沿用原有机制）。
- 对登记了成组张拉的钢束，普通 `tendon step` 必须携带有效 `permit`，否则该加载步以 `tension_group_permit_required` 拒绝且不被接纳；持单报送的各级标定后两端力必须与所选工法同级同端目标精确相符（`method_target_mismatch`），原有步序、标定、千斤顶/锚具、力窗与端差校验照常。`tendon assess`、伸长与见证校验不变；合格的 `tendon lock` 即使给出工法预报之外的 T 也按实测入账，并回写放行单的实际分支与锁定证据，下一轮申请据此（而非预报分支）选工法。
- `support transfer plan`（卸架预核）与 `support close` 在原有当前反力核验、目标集核算、单束 T 门槛和孔道成熟闸口之外，增加成组交班差值闸口：任一组指定支承的计算反力差超过 `handover.max_difference` 时以 `group_handover_unbalanced` 扣住，两笔锁定保留。未登记 `tension_groups` 的场景完全走原流程。

`fixtures/group-tension-seed.json` 是题目小台账：梁重使 A、B 各 30 N，A、B 容量各 50 N；X 矩阵系数 A 为 +T、B 为 −T，Y 相反；C 初始在位且本例反力为零，并登记卸 C 后的 A、B 矩阵；交班要求 A=B，单束门槛 15–20 N，末级力窗 16–20 N，回缩刚度 2 N/mm。X 首束只有双端 20 N 工法，回缩分支 (0,0)→T=20 与 (L=2,R=0)→T=16；X 锁定后 Y 的精调工法 `m-Y-16`/`m-Y-20` 才可用且预报回缩为零。`fixtures/group-tension-main.json`、`group-tension-imbalance.json`、`group-tension-refuse.json` 分别回放齐全工法办完、第二束实锁 T=15 导致卸 C 预核被扣（保留两笔锁定）、两束仅有互为前置的 16 N 精调工法而拒绝开工三个分支；`python3 -B -m bridge demo --case group-tension` 可独立回放。`test_group_tension.py` 以本地 unittest 经张拉报送、锁定回执、重开台账续核与卸架预核结果验收全部情节（含 X 先做 46/14 与 Y 先做 14/46 的对称次序、T=20 实测后自动选 Y/20、旧单失效、绕开放行、CLI 入口和未分组原流程）。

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
| `python3 -B -m bridge demo --case group-tension` | 0 |
| `python3 -B -m unittest`（20 项：基线 8 项 + 成组张拉 12 项） | 0 |
