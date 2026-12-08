# 渡槽倒虹吸充水与调压演练台

本项目为基础设施实训班提供离线离散模型。固定水路依次经过入口、坡顶、出口，坡顶气囊由排气阀和真空破坏器调节，出口接调压罐和末端渠道。所有参数均为合成教学参数。使用 Python 3.11+ 标准库，无需安装依赖。

## 命令

从仓库根运行。用临时目录保存数据库、请求和演示输出。

```sh
work=$(mktemp -d)
python3 -B -m siphon --db "$work/run.db" init
python3 -B -m siphon --db "$work/run.db" demo > "$work/demo.json"
python3 -B -m siphon --db "$work/run.db" show --scene demo-C-failure
python3 -B -m siphon --db "$work/run.db" audit --scene demo-C-failure --version 4
python3 -B -m siphon --db "$work/run.db" audit --scene demo-C-failure
python3 -B -m unittest discover -s tests -v
```

| 命令 | 输入 | 操作 |
| --- | --- | --- |
| `init` | 无 | 创建版本 1 的 SQLite 表，重复执行保留数据 |
| `seed` | `--input FILE` | 创建联合案或独立台架 |
| `line` | `--input FILE` | 用给定供水和气腿推进水柱 |
| `valves` | `--input FILE` | 用给定压码推进阀门与气囊 |
| `tail` | `--input FILE` | 用给定来水、锤码及需求推进罐渠 |
| `step` | `--input FILE` | 推进联合案 |
| `archive` | `--input FILE` | 归档联合案连续 2–8 个已提交拍 |
| `show` | `--scene ID` | 当前版本、待办拍、设备和最近回执 |
| `audit` | `--scene ID [--version N]` | 只读打开原库，隔离重算，报告首个差异；主块失读时给降级判读 |
| `demo` | 无 | 从固定夹具创建十二个场景，写入正常及失败对照并复算。可重复运行 |

各命令支持 `--help`，全局 `--db PATH` 写在命令之前。可直接复制下例在独立数据库跑一拍，或用 `fixtures/demo.json` 的 `seed` 和 `steps` 组合其他台架的完整输入。

```sh
python3 -B -m siphon --db "$work/line.db" init
cat > "$work/seed.json" <<'JSON'
{"scene":"bench","mode":"line","limit":4,"initial":{"V":[6,6,0],"G":6,"Q":0}}
JSON
cat > "$work/step.json" <<'JSON'
{"scene":"bench","event":"first","expected_version":0,"tick":1,"U":6,"gas_in":0,"gas_out":0}
JSON
python3 -B -m siphon --db "$work/line.db" seed --input "$work/seed.json"
python3 -B -m siphon --db "$work/line.db" line --input "$work/step.json"
```

## JSON 和持久状态

`seed` 需要 `scene,mode,limit,initial`。场景和事件 ID 由 1–64 个 ASCII 字母、数字、下划线或短横线构成。`limit` 为 1–256 拍，初始版本为 0，待办拍为 1，每拍 1 s。每拍的升数与 L/s 数值相同。气格独立记账，压力和水锤使用有符号教学压码。罐压为约分后的 `numerator,denominator`，分母为正。

| 模式 | `initial` | 推进字段（除公共字段） |
| --- | --- | --- |
| `line` | `V` 三个 0–6 L；`G` 0–6；`Q` 0–`6-G`；`phase` 可省略 | `U` 0–6，`gas_in,gas_out` 各 0–2 |
| `valves` | `G` 0–6 | `p` −10–9，`exhaust_fault,vacuum_fault` |
| `tail` | `T` 0–3 L，`Y` 0–5 L | `m,D` 各 0–6，`H` 为 −18–18 内 3 的倍数，`tank_bypass` |
| `joint` | 水柱及罐渠初态 | `U,D` 各 0–6，`exhaust_fault,vacuum_fault,tank_bypass` |

推进公共字段为 `scene,event,expected_version,tick`。故障和旁通只接受 JSON 布尔值，默认 `false`。数值字段只接受整数。未知字段和重复 JSON 键均拒绝。两阀初始关闭、待开计数为零。`phase` 默认 `FILLING`，也可设为 `DELIVERY`、`OUTAGE` 或 `REFILL`。

SQLite 以 `segments`、`line_state`、`crown_pockets`、`valves`、`surge_tanks`、`channels` 保存设备现态。联合案和阀门台架分别只使用本场景的一行气囊作气量权威。`line_steps`、`gas_legs`、`water_legs` 分开保存水柱、阀气和罐渠分录。`balances` 保存每拍守恒两侧，`events` 保存操作和规范请求，`receipts` 保存可原键重发的回执。首次办理 `archive` 时另建 `archive_batches`、`archive_blocks`、`archive_backups` 三张表，分别保存批次元数据、主块（每拍唯一一份 `line/tail` 明细与完整回执）和两条备用原件。

## 一拍的计算

1. 联合案以拍首快照求 `p=V2-4+Q+(U>0 ? 1 : -6)`。排气阀关闭时连续两拍 `p>=3` 才开启，开启时 `p<=1` 即关闭。真空阀关闭时连续两拍 `p<=-2` 才开启，开启时 `p>=0` 即关闭。触发中断、动作或卡闭均清计数。实际排气 `min(2,G)`，然后实际纳气 `min(2,6-G+gas_out)`，相应阀关闭时气腿为零。负压触发而无实际纳气记作 `VACUUM_UNRELIEVED`。
2. `G1=G-gas_out+gas_in`，截面 `A=600-100*G1` mm²，流量上限 `6-G1`。`R=max(0,min(Q+(U>0 ? 2 : -2),6-G1))`，原始锤 `H=3*(R-Q)`。`section_at_limit` 表示流量等于限额，`section_limited` 表示截面截减了动量提议值。下一拍 `Q=R`。
3. 各水腿同时结算。`i=min(U,6-V1)`；拍首入口满时 `j=min(R,6-V2)`；拍首坡顶满时 `l=min(R,6-V3)`；拍首出口满时 `m=R`。后三腿的拍首条件不成立时为零。末态 `V=(V1+i-j,V2+j-l,V3+l-m)`，回执 `full` 按水路顺序列出三个拍首判定。
4. 未旁通时正锤吸收 `a=min(m,3-T,H/3)`，负锤释放 `b=min(T,-H/3)`。其他情况下相应水腿为零。`T1=T+a-b`，`Pt=20/(5-T1)`，10 压码等号通过。残余锤 `Hr=H-3*a+3*b`。罐态由旁通、吸收、释放、空闲依次判定。
5. 渠道先合并 `B=Y+m-a+b`，再实交付 `w=min(D,B)`，缺额 `D-w`，溢流 `o=max(0,B-w-5)`，结存 `Y1=B-w-o`。
6. 阶段依次判断 `U=0` 为 `OUTAGE`，有实出为 `DELIVERY`，旧态为 `OUTAGE` 或 `REFILL` 则为 `REFILL`，其余为 `FILLING`。`phase_before` 记录拍首阶段。复供从上次已提交库存、阀位和动量接续。`m=0,w>0` 表明本拍交付来自管段实出以外的可用水，结合 `b` 和拍首渠存可追查来源。

## 归档办理与主块失读判读

`archive` 仅用于联合案，输入 `scene,ticks`，可选 `policy` 取 `auto`（默认）、`channel` 或 `chain`。`ticks` 是同一场景连续 2–8 个已提交拍，可连续办理互不重叠的批次。归档先在内存库从种子和规范事件整段重放，逐拍核对原回执、五类分录与复算结果；任一份有差异即报 `ARCHIVE_VERIFY_DIFFERENCE` 并整批退回，已建归档、本批尚未收走的原件和未提交的建表语句全部回滚。

成功后每拍的 `line_steps`（水柱 `line`）与 `water_legs`（罐渠 `tail`）明细只在该批主块 `archive_blocks` 中各留一份，常驻库的这两张明细表删除本批行；`receipts` 收掉 `line/tail` 段落，只留事件、版本、阀门和守恒账信封。事件键与规范请求（`events`）、阀门气腿（`gas_legs`）、守恒账（`balances`）和全部设备现态继续留存。主块、备用原件和旧重复明细的删除在同一个 `BEGIN IMMEDIATE` 事务内提交，版本与待办拍不变。未归档的拍和独立台架沿用原口径，不产生任何归档表。

主块完好时，`show` 的最近回执、原键重送的幂等回执、历史前缀和全量 `audit` 都经读账入口还原出与归档前完全相等的完整回执；同键异文仍报 `EVENT_CONFLICT`。归档后可继续报新拍，重送归档中的旧事件只返回原回执，版本、待办拍和设备停在新拍办完的位置。

每批另外只保留两条完整原明细作为现场备用（`archive_backups`），在归档时按实际算出的交水与放罐落定，库内别处不留可替代备用原件的明细或答案：

- `chain`（停供拍上下游配对）：当批内存在 `m=0、H<0、b>0、w>0` 的停供补交拍时，留该拍一条 `line_steps` 和一条 `water_legs`，可核实零管出、负锤放罐、实交来自罐内存水的整条因果链；若不存在这样的拍，显式请求 `chain` 报 `ARCHIVE_POLICY_EMPTY`。
- `channel`（罐渠连续留档）：留两条 `water_legs`（按实交 `w`、放罐 `b`、拍序选最强的两拍），可逐拍核对整段每拍实交量。
- `auto`：批内有停供补交拍时按 `chain` 留档，否则按 `channel`。默认优先让“停供交水是否由罐里的水补上”这一事实经得住主块失读；选择依据是本批实际的 `m、H、b、w`，不按拍号裁切。归档回执的 `policy_note`、`retention_priority` 和 `block_loss_evidence` 写明留档理由与失读后的证据范围。

测试或灾演时从库里删除对应 `archive_blocks` 行即模拟主块失读。此时 `audit` 是显式降级判读：重放仍在隔离内存库进行，判读本身只读、不回填主块。残存备用原件按场景、拍和分录种类与复演逐项核对——原件有差异照常报带 `tick,object,field` 的 `AUDIT_DIFFERENCE`；原件缺失的 `line/tail` 分录和全部原回执只给复算值并标注 `evidence="recomputed"`，有原件支撑的标注 `evidence="original"`，事件、气腿、守恒账始终标 `original`。降级结果 `ok=false、degraded=true`，不能返回原有的全量通过，复算回执也不会通过 `show` 或原键重送冒充旧事件的原回执（读账报 `ARCHIVE_BLOCK_MISSING`）。

## 核账、冲突与恢复

- 局部气账核对 `G+gas_in=G1+gas_out`。水柱核对 `sum(V)+i=sum(V1)+m`，此处 `V1` 指三段末态向量。
- 罐渠核对 `T+Y+m=T1+Y1+w+o`。联合案核对 `sum(V)+T+Y+i=sum(V末)+T1+Y1+w+o`。缺供、溢流和阀故障均可正常提交并复算。
- 写事务使用 `BEGIN IMMEDIATE`，忙等待上限 500 ms。成功后版本及待办拍各加一。同场景同种子返回创建回执，异文报 `SEED_CONFLICT`。同事件、操作、规范输入返回原回执，异文报 `EVENT_CONFLICT`。失败写入整拍回滚，修复后可带原键重试。
- 错误输出 JSON 且退出非零。`INPUT_INVALID` 指明输入字段，`MODE_MISMATCH`、`VERSION_CONFLICT`、`TICK_MISMATCH`、`LIMIT_REACHED` 标明推进原因，`BUSY` 可重试。`SCENE_NOT_FOUND` 表示场景未知，`SCHEMA_VERSION` 表示尚未初始化或版本不兼容，`DATABASE_ERROR` 表示 SQLite 操作失败。归档另有 `ARCHIVE_RANGE_INVALID`（拍段超出现有版本或与既有批次重叠）、`ARCHIVE_VERIFY_DIFFERENCE`（归档前核对发现差异，整批退回）、`ARCHIVE_POLICY_EMPTY`（显式 `chain` 但批内无停供放罐补交拍）、`ARCHIVE_BLOCK_MISSING`（主块失读后仍要求读原回执）。
- 历史 `audit` 从种子和规范事件复算指定前缀。全量审计同时比较设备与场景现态。`AUDIT_DIFFERENCE` 给出 `tick,object,field`。版本 0 代表空事件前缀。可先用 `show` 定位版本，再选定审计前缀。

## 合成演示结果

下表为离线复算的关键拍，罐压列用分数简记。`V` 是拍末三段水量。

| 场景 | 关键拍与结果 |
| --- | --- |
| A 正常 | 1：`p=3`，排气待开 1，`A=0`。2：排 2，`G=4,A=200,R=2,V=(6,4,2),m=0`。4：`V=(6,2,6),Y=0`。5：`m=6,Y=5,o=1`。 |
| A 卡闭 | 1–2：排气待开 0，第二拍 `V=(6,6,0),G=6,R=0`。3：修复后待开 1。4：首次排 2，`V=(6,4,2)`。5：`Y=0`。 |
| B 正常 | 1：`H=6,m=2,a=2,Pt=20/3,Hr=0,o=0`。2：`H=-6,m=0,b=2,Pt=4,Hr=0,w=2,Y=5`。 |
| B 旁通 | 1：`Hr=6,o=2,T=0`。2：`Hr=-6,w=2,Y=3,T=0`。 |
| C 正常 | 1：`H=-6,b=2,m=2,Y=3`。2：`p=-2`，真空待开 1。3：`p=-4`，纳 2，`V=(6,6,4),G=2,Q=0,T=0,Y=1`。4：`REFILL,V=(6,4,6),G=2,m=0,w=1,Y=0`。5：排 2，`R=4,m=4,a=2,V=(4,6,2),G=0,T=2,Y=1`，进入 `DELIVERY`。 |
| C 中断 | 第 5 拍提交前回滚。重开快照仍为版本 4、待办 5，未留下第 5 拍分录。原键重试复现正常结果，版本 5、待办 6。重发回执保持罐渠库存。 |
| 独立水柱 | A 的对应气腿输入下，正常前两拍 `V=(6,6,0) → (6,4,2)`，失败前两拍均为 `(6,6,0)`，第 4 拍才到 `(6,4,2)`。 |
| 独立阀门 | `p=3` 下正常待开 1 后开启并排 2；卡闭前两拍计数 0，修复第 3 拍待开 1，第 4 拍开启并排 2。 |
| 独立罐渠 | 重现 B 的正负锤两拍，正常罐压 `20/3 → 4`、残余锤 `0 → 0`；旁通残余锤 `6 → -6`，启动溢流 2，停机渠余 3。 |

首版边界为单坡顶、固定拍长、固定阀门规则、单罐、集中渠道库存、固定气囊、单向水路和合成输入。保留多坡顶分区、可变步长、阀行程磨损、多罐联接、渠道传播、气团迁移、双向流路、测量回放对照作为后续扩展。
