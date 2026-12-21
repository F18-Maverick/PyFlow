# B1.1 · Server 手动端口分配与扩展接口计划

2026-12-15 · **需求已确认，拆分待审，未开始实现。** 依据[需求卡](tcp-server-manual-port-allocation-requirements.md)（Q1–Q4 选 A，Q5 改选 B）、[终态契约 A](tcp-terminal-start-retry-requirements.md)、[需求卡 B 的 B-X](tcp-session-port-ownership-requirements.md)和[总计划](tcp-control-session-lifecycle-plan.md)。在 `codex/b1-1-server-port-allocation` 上以 `8db3807` 为基线，单独交付一个 PR。

## 1. 范围与文件

- **产品**只修改 [PyFlow/network_api/connect_tcp.py](../../PyFlow/network_api/connect_tcp.py)（下称 P）。不新增产品文件，不删除文件。范围为 `TCP_Server_Base` 及支持 Server 借用的必要私有状态。保留 Client 行为和现有公开方法签名。
- **任务材料**新增本计划和配套需求卡，修订 B 的需求卡、总计划中与 B1.1 交付边界冲突的条目。总验收证据写入 `docs/plans/tcp-server-manual-port-allocation-report.md`。计划和报告均不作为产品改动。
- **永久回归**按第 4 节分批提交。修改 `test/unit/network_api/test_TCP_server.py`（U）、`test/integration/network_api/test_executor_lifecycle.py`（E）、`test/integration/network_api/test_side_channel_records.py`（T）。新增 `test/integration/network_api/test_server_manual_bind.py`（M）集中放置 Server 真实手动范围、端口抢占与跨入口归还用例。复用现有隔离夹具，保留 Client 和固定端口的独立断言。
- **用户文档**按第 6 节逐原子更新。无 CI、覆盖率阈值、运行依赖、构建配置、持久化格式或网络协议改动。不修改 Web、Client 的终态旁路、控制会话准入、跨进程锁协议或文件错误分支的代码。

## 2. 公开契约与数据流

| 入口 | 关键判断 | 可观察结果 |
|---|---|---|
| 手动构造 | 校验人数、步长和完整区间 → 读取有效登记 → 按 Q1 避让并排除全特权段 → 登记最终基准 | `self.port`、监听地址、保留项、游标和磁盘范围一致。配置非法抛 `ValueError`。合法配置暂时没有完整合规段时释放登记锁后等待。 |
| `palloc()` | 先判实例终态 → 自动或手动 → 上行优先选候选 → 锁外试绑 → 再查状态和唯一性后入账 | 停止及其打断的等待返回 `None`。未停止的自动模式立即返回 `0`。手动模式只返回已验证的正整数。暂忙等待，运行中整段变成特权端口则本次抛 `PermissionError`。 |
| `pfree(port)` | 主端口、0、未借及重复归还不动账目和游标 → 有效归还仅修改对应方向 → 通知等待者 | 活实例可立即复借。已停止实例在最后一笔实际归还时注销原登记。调用者不得在同号已重新借出后代旧借用重复归还。 |
| `stop()` | 关闭新借入口并唤醒等待者 → 保留仍在借的登记 → 原有控制连接、文件资源和自定义任务按 A、E1 收尾 | 旧实例不能重新启动。已经交付的扩展由持有者关闭，不为等待外部扩展而阻塞 `stop()`。重复停止不能再次注销。 |
| 新增 `create_bound_socket()` | 通过实例策略取得端口 → 在 `self.host` 实际绑定 → 检查交付资格 | 返回已绑定、未监听且未连接的 IPv4 TCP socket。以 `with` 或显式关闭管理，无需手调 `pfree`。 |
| `create_temporary_server()` | 仅 `port=None` 走分配器 → 绑定、监听、启动线程 → 发布实际端口 | 保留 `(bound_port, thread, stop_event)`。显式端口不代还，启动失败回滚，线程退出时归还自己仍持有的借用。 |
| `create_temporary_client()` | 仅 `bind_port=None` 走分配器 → 绑定、连接、启动线程 → 交付 socket | 保留 `(client_socket, thread, stop_event)`。手动模式默认会等待范围内的端口。需要 OS 选口时传 `0`，显式非零端口直接绑定。 |
| 文件、公钥、续传、转发 | 按第 4 节的调用路径取得本次借用 → 绑定冲突在原登记重借 → 以实际端口通信 → 在退出路径归还 | 手动借用不退到 `0`。取消时不绑定、不发布、不归还 `None`。保留原有控制报文、FID、加密阶段、ACK、进度及固定端口回退。 |

三个扩展入口都要检查终态，包括显式 `0` 和非零端口。停止后创建抛 `RuntimeError`。已在途的系统调用可以收尾，若终态先于交付生效，清理本次候选，不交付给调用者。已交付且持有借用的 socket 在自身及最后一个 `makefile()` 流关闭时只归还一次，拒绝 `dup()`、`detach()` 及平台支持的 `share()`。单个 Client 断线不触发 Server 终态。

## 3. 实现约束与审查重点

1. **登记**。沿用 Server 按实例登记、主端口与整段联动的规则。按需求卡取最终基准 `B`、步长 `S` 和步数 `N`。完整段为 `[B - S*N, B + 1 + S*N]`，上行依次取 `B + 1 + k*S`（`k = 1..N`）和 `B + 1`，下行取 `B - k*S`（`k = 1..N`）。主端口和步长间隙不可借。保留现有合法且不重叠的首选位置，先执行已有避让，再核对所有有效登记，不能只看末行。不得复用仍持有借用的旧范围。顺序登记的正确性与跨进程同时抢锁分开验收。
2. **数值与资源不足**。输入和既有普通避让结果按 Q4 校验，数值越界按需求卡反例拒绝。合法配置因全特权候选需要另选时，无完整合规位置则等待，不缩短区间。初始化期间仍在构造器登记，可能推迟构造返回。不能把操作系统暂时占用当作配置错误或换段理由。
3. **并发**。同一实例内候选检查、最终入账、有效归还、停止借用和末次注销资格须协调。探测期间不持有妨碍归还的锁，入账时重查终态和候选。等待保留外部占用的 0.1 秒重查，内部归还和停止主动通知。文件锁、网络、线程等待、用户回调不放在借用临界区。注销只消费本实例的原登记，不能仅凭可复用编号误删新登记。
4. **归属**。沿用公开 `palloc()` 钩子，以本次真实入账建立归属，记录初借及替换。显式号码、自定义固定号码与真实借用分开。保留基线覆盖的固定端口回退及钩子调用约定，包括转发对替代分配器的原号归还。裸整数借出后，调用者自行承担试绑后的抢占和配对归还责任。
5. **绑定和移交**。复用 `_first_unprivileged_port`、`_try_manual_bind`、`_is_local_port_conflict` 和已有的 socket 最后一个流归还机制。手动监听不得请求地址复用来绕过占用检查。重借只在原登记内进行，非冲突错误结束本次操作。一个操作在任何时刻只由一处负责尚未归还的借用。不得用绑定结果反推所有权。
6. **结构边界**。不安排纯重构，不改现有符号名或公开调用参数。条件同步、归属记录、关闭失败清理仅用于兑现相应契约。拟复用现有私有 `_LoanedClientSocket` 所需的 `release()` 行为，不复制 Client 的会话状态机。若需抽取或重排既有实现，先按 AGENTS.md 单独申请，不并入功能原子。

## 4. 产品原子、路径映射与固定测试规格

按表顺序逐项审查。每行只改 P，行数为增删合计预估。V 编号仅指本计划第 5 节，每行另做 V0。右栏的断言与需求卡“执行路径与验收证据”同时适用。产品提交先用已有测试和隔离实测取证，审查通过后才分别提交右栏的永久回归和第 6 节的文档。不得为适配实现放宽断言。

| 原子与文件 | 单一意图、入口与必要修改点 | 局部验证与永久回归规格 |
|---|---|---|
| S01 · P · 15–45 行 | Q4。`__init__`、`_hand_alloc_port` 在写入前校验手动配置 `0 < max_clients <= port_range_num`、`port_add_step > 0`，初始和普通避让后的完整范围均须在 `1..65535` 内。 | V1，U。两种 I/O 模式验证零和负步长、非法人数和步数、下界 0、上界 65536、两次配置 65530（步长 1、步数 2）导致第二次越界。均为 `ValueError`，有效行不变，无新增登记或残锁。区间端点 1、65535 在有合规候选时通过，自动模式不受影响。 |
| S02 · P · 35–95 行 | Q1。`_hand_alloc_port` 检查全部有效记录，以最终主端口初始化保留项、双向游标及范围。 | V1，M。无文件、全过期、有效和过期混合、合法不冲突均核对磁盘与内存。重复 35509（步长 1、步数 3）第二段为 35514–35521，保留 35517，首借 35519。再以 35509、36509、35509 验证第三段避开前两段，包括仅端点重叠。 |
| S03 · P · 70–150 行 | Q2、Q3。`palloc/pfree` 和 `_file_palloc/_spy_palloc`、`_file_pfree/_spy_pfree` 在同一实例内协调前进、回扫、有效归还和唤醒。 | V1，U、M。按卡中公式穷举步长 1 和 2，后者的示例顺序为 35512、35514、35510、35507、35505。复现先还 35511 后 35512 仍在借的反例。逐笔对照独立集合，首、中、边界和回扫项可复借。无效归还比较两个游标、账目与登记。多线程借满后每放一号至多新增一个持有者。 |
| S04 · P · 25–75 行 | 为停止和权限失败准备现有消费者。`create_temporary_server` 及 S11–S13 的五个文件入口在借用失败时清理已取得的资源。 | V2、V3、V4、V5，M、T。逐入口令分配器返回 `None` 或抛 `PermissionError`，验证不再绑定、连接、发端口公告或归还空值。扩展取消抛 `RuntimeError`，文件任务取消，权限失败只结束受影响操作。保留固定整数和自动 `0` 路径。这里只验证消费端，S05、S07 再用真实分配器验证。 |
| S05 · P · 60–145 行 | 实例终态。`_retire_server`、`palloc/pfree`、`_free_port` 及现有临时入口关闭新借用和交付，末次归还注销。 | V1、V2、V3，E、M。首次启动前、运行中、借满、交付竞争、重复停止都测。剩余等待和后续借用均为 `None`，已停实例不能启动，两个临时入口含显式端口均抛 `RuntimeError`。保留裸借用至 `pfree`，再跑三实例非末行用例，检查零笔、末笔及编号复用。池内外停止仍符合 E1。S08–S10 补齐真实扩展混合持有。 |
| S06 · P · 35–95 行 | Q5 登记。`_alloc_port/_hand_alloc_port` 在启动前跳过全特权候选段。没有完整合规段时解锁、等待并重查。 | V1、V2，M。模拟下界 1024，基准 800、步长 1、步数 2 的 798–803 不得登记。其余段被占满时观察等待及解锁，释放一段后登记。核对最终 `self.port`、边界和保留项，用真实回环确认主监听。 |
| S07 · P · 50–125 行 | Q5 借出。`palloc` 检查非特权候选和本地试绑结果，入账前复核。 | V1、V2、V4，M。混合段仅最高候选可用时，借走它或外部占用后等待，释放后恢复。提高下界至全部特权，新请求与等待者均收到 `PermissionError`，登记、已有借用、主监听和控制收发仍有效，恢复下界后原实例可借。实测首选、部分、全部占用，试绑期间归还、停止及多线程竞争，核对无探测 socket 残留。 |
| S08 · P · 70–165 行 | 新增 `create_bound_socket()`。通过 `palloc()` 取得本次归属，建立供后续入口共用的实际绑定、冲突重借和一次归还路径。 | V2、V3，M。真实监听及连接前验证已绑定、未监听、未连接。自动用 OS，手动抢占重借。创建失败、非冲突异常、交付前停止均清理。检查 `with` 正常和异常、重复关闭、最后一个流晚关、拒绝转移描述符。已停创建抛 `RuntimeError`。 |
| S09 · P · 40–95 行 | B-X 临时监听。`create_temporary_server` 区分借用与显式端口，移交给监听线程，沿所有失败及退出路径收尾。 | V2、V3，T、M。省略、`None`、自动、显式 `0` 和调用者已借号码均真实接入，实际端口与返回值一致。创建、绑定、监听、线程启动失败和正常、异常退出后检查可重新绑定，显式借用仍在，实际借用只还一次。 |
| S10 · P · 40–110 行 | B-X 临时出站。`create_temporary_client` 默认跟随实例，成功把借用交给 socket，失败回滚。 | V2、V3，T、M。覆盖卡中四种选口和省略参数。范围全忙时默认等待、显式 `0` 可连接，显式固定冲突不改号。核对对端源端口与数据。创建、绑定、连接、线程启动失败及 EOF、异常、显式关闭、`stop_event`、多流晚关各验一次。混持裸借用和三个扩展，断开控制连接再停止，旧扩展仍可收发，末笔归还前不得复用范围。 |
| S11 · P · 50–135 行 | 文件出站。`_crypto_push_pub_to_client`、`file_transfer_server_recv_client_start`、`_resume_on_socket` → `file_transfer_mode`，统一处理本次借用、实际绑定及换号后的归还。 | V4、V5，M。分别实测公钥推送、单文件、目录、批量和续传。模拟公钥交换与普通发送交叠并持有无关借用，核对各自独占。连接失败、重试、提前取消、正常确认均无漏还。低层非借用固定端口保留原有回退。 |
| S12 · P · 45–115 行 | 文件收件。`file_transfer_server_recv_server_start` → `file_transfer_mode_recv`，以实际绑定结果公告，监听结束归还，不转嫁给正文线程。 | V4、V5，M。普通、目录、批量、续传和公钥接收分别校验监听、实际公告、接入和线程交接。覆盖启动失败、无效请求、公告失败、接入中止和交接失败，检查监听与借用均释放，正文仍走原交接路径。 |
| S13 · P · 30–90 行 | 原生转发。`_forward_relay` 的上行监听使用同一借用和换号路径，保留下行连接及转发协议。 | V4、V5，M。首次和重放、一对一和一对多、部分目标退出、上传未接入与并发转发均核对实际公告、最终接收者和归还次数。固定替代分配器仍能回退 OS，并按原钩子归还原号。 |

**跨入口断言**。S08–S13 每个实际绑定入口均要在试绑成功后用独立 socket 抢占首借号码，核对该号只还一次、替换号来自原登记、手动路径未绑定 `0`。对照实际 `getsockname()`、对端源端口或控制公告，不能只检查分配器返回值。另测重借时全忙后释放、停止、权限变更及无关借用仍在。对照重复关闭前后账目，任何清理都不得影响其他借用。S04 的入口在具备真实取消和权限路径后重新验收。

**兼容性断言**。S11–S13 保留普通及加密传输各自的控制流程。对有续传的路径使用真实断开、重连、原 FID 和偏移量，含零剩余正文。覆盖配置别名与通配绑定，以接收字节和最终确认或对应事件为准。低层固定号码与真实借用分别取证。不得修改错误命令格式、切换加密时机、重写进度或扩大文件任务取消范围。

## 5. 验收命令与取证方式

在仓库根目录用 `python3.14t`，每项测试隔离 HOME、临时目录、进度和登记文件，使用本机回环和可用的完整测试段。数字示例取自基线，实际测试可整体平移端口，预期序列按同一公式独立计算。以下为已有回归入口。

```bash
U=test/unit/network_api
I=test/integration/network_api
# V0 每次审查同时核对相对上个已审提交的文件、签名及全部借还调用点
git diff --check
git diff --name-status HEAD
rg -n 'self\.(palloc|pfree)\(|def (palloc|pfree|create_bound_socket|create_temporary_server|create_temporary_client)\(' PyFlow/network_api/connect_tcp.py
# V1 配置和借还
python3.14t -B -m pytest -p no:cacheprovider -q --tb=short -rs "$U/test_TCP_server.py" "$I/test_tcp_broadcast_alloc.py"
# V2 终态和并发
python3.14t -B -m pytest -p no:cacheprovider -q --tb=short -rs "$I/test_executor_lifecycle.py" "$I/test_tcp_async_server.py" "$I/test_listener_lifecycle.py"
# V3 扩展及 Client 对照
python3.14t -B -m pytest -p no:cacheprovider -q --tb=short -rs "$I/test_side_channel_records.py" "$I/test_client_manual_bind.py"
# V4 文件与加密
python3.14t -B -m pytest -p no:cacheprovider -q --tb=short -rs "$I/test_tcp_file_transfer.py" \
  "$I/test_crypto_tcp.py::test_handshake_flips_both_sides_and_stores_keys" \
  "$I/test_crypto_tcp.py::test_encrypted_file_transfer_server_to_client" \
  "$I/test_crypto_tcp.py::test_encrypted_file_transfer_client_to_server"
# V5 重连、续传及转发
python3.14t -B -m pytest -p no:cacheprovider -q --tb=short -rs "$I/test_crypto_tcp.py::test_encrypted_forward_between_clients" \
  "$I/test_tcp_transfer_resume.py::test_upload_resumes_after_a_reconnect" \
  "$I/test_tcp_transfer_resume.py::test_download_resumes_from_the_partial_file" \
  "$I/test_tcp_transfer_resume.py::test_download_resumes_over_the_encrypted_channel" \
  "$I/test_tcp_transfer_resume.py::test_forwarded_file_resumes_through_the_server" \
  "$I/test_tcp_transfer_resume.py::test_forward_one_to_one_session_recovery" \
  "$I/test_tcp_transfer_resume.py::test_concurrent_new_relays_keep_one_owner_and_exclude_a_late_listener"
```

- 每个产品原子以 `git diff --check HEAD^ HEAD`、`git diff --name-status HEAD^ HEAD` 复核提交。用 `ast` 对照基线与当次 Server、Client 的公开方法名及签名，唯有 S08 允许新增 Server 工厂。查所有调用点，确认每条退出路径的归还责任和终态处理。结构变更按实际 diff 在报告中单列。
- 以事件或屏障标记等待、试绑完成、实际绑定、交付、归还、注销。记录实例、端口、事件先后、独立在借集合、有效登记及回环对端。不得用固定睡眠、只设 `stop_event`、只见文件存在或单纯回调计数判定成功。记录实际超时、线程退出和测试跳过原因。高并发和终态交错须在线程与 asyncio 两种 Server 模式下验证。
- 只针对权限阈值和难稳定复现的失败点作受控注入。真实占用、重借、监听、接入、收发、确认及释放使用实际 socket。日志与报告不带正文、密钥、凭据。系统权限阈值的模拟结果和原生平台实测分列。
- 独立测试提交按第 4 节的 U、E、T、M 逐文件运行 `python3.14t -B -m pytest -p no:cacheprovider -q --tb=short -rs <测试文件路径>`。M 从 S02 生成后才加入。总验收复跑 V1–V5 和 M，逐项附实际路径、命令、退出码和上述观测值。

## 6. 文档更新清单与归因

依据[文档规则](../docs/AGENTS.doc.md)执行。表中位置均指 P 的 Server 方法，落点使用以下文件。行号按基线定位，以对应段名和示例为准。

- G 为 [端口指南](../source/Port_Allocation/Port_Allocation.rst)，S 为 [Server API](../source/Network_APIs/TCP_Server_APIs.rst)，F 为 [文件传输](../source/File_Transfer/File_Transfer.rst)。
- N 为新增 `docs/source/changes/tcp-server-manual-port-allocation.md`。在下表有用户可见变化的行中同步追加相应条目，说明入口、条件、兼容性和调用方迁移。保留旧 PR 的历史记录。
- 涉及公开方法的参数、结果、异常及寿命时，独立文档提交同步该方法在 P 的 docstring，文档提交不改执行逻辑。G、S、F 仅同步受影响条目在 `docs/source/locale/{ja,ko,ru,zh_CN,zh_TW}/LC_MESSAGES/` 下对应同名相对路径的 `.po` 文件。保留原有锚点、选口示例、Client 迁移说明、旧接口私有化提示及限定条件。

| 原子和变更块 | 行为变化 | 文档落点与更新要点 |
|---|---|---|
| S01 · `__init__`、`_hand_alloc_port` | 非法手动配置在构造时拒绝 | S 构造参数、G 范围公式、N 配置。列人数、步长、端点、避让后越界和 `ValueError`，注明自动模式。 |
| S02 · `_hand_alloc_port` | 最终基准决定实际可借段，顺序登记避开全部有效段 | G 62–112、持久化段，S 1126–1134，N 避让。区分输入端口和最终 `self.port`，保留步长示例和跨进程限制。 |
| S03 · `palloc/pfree` | 不再重复借出，只有有效归还调整对应方向 | G 115–195、334–356，S 1143–1166，N 借还。修正双向同时调整的旧说明，列保留项、顺序、等待和同号再次借出后的调用者责任。 |
| S04 · 六个既有消费入口 | 为 S05、S07 的结果增加分支，基线内置分配器尚不产生这些新结果 | 无需独立更新。此步不向调用方引入新的返回值，未将自定义非法返回值列为受支持协议。S05、S07 的文档各自列明消费端后果。 |
| S05 · `stop`、`palloc/pfree`、临时创建 | 终态取消等待，旧扩展持有期间保留登记 | S 207–229、临时接口和借还段，G 登记释放及公开 API，F 端口等待，N 停止。区分 `None`、`0`、`RuntimeError` 和文件取消，说明末次归还、外部持有者、控制断线与 E1。 |
| S06 · `_alloc_port/_hand_alloc_port` | 全特权段触发主端口和范围同步避让，构造可能等待 | G 范围及持久化段，S 构造与启动，N 启动选段。区分无合规段等待和 Q4 拒绝，提示读取最终地址。 |
| S07 · `palloc` | 候选试绑，暂忙等待，运行中全特权仅中止当前操作 | G 115–173、S 借还、F 648–672、N 权限。说明试绑的时效、裸借用责任、`PermissionError` 和无需重启即可重试，保留 Client 的独立处理。 |
| S08 · `create_bound_socket` | 新增自动管理借用的已绑定 socket | G Server 公开方法和汇总表，S 扩展与 API 表，N 已绑定 socket。给出 `with`、实际地址、手动重借、末流关闭、不可再次 `pfree` 和描述符转移限制。 |
| S09 · `create_temporary_server` | 显式号码不再代还，创建失败回滚 | S 908–930、G 扩展借还、N 临时监听。列选口、返回实际端口、退出请求与真实归还的区别。 |
| S10 · `create_temporary_client` | 手动模式默认借用，关闭最后一个流归还 | S 临时出站、G 扩展借还、N 默认值迁移。列四种情形，保留原 OS 行为须显式传 `bind_port=0`。 |
| S11 · `file_transfer_mode` 及三处调用方 | 手动发送冲突在原段换号 | F 648–672、Server 发送 API，G 实际绑定，N 文件发送。列公钥、普通发送、续传与固定端口回退的适用条件。 |
| S12 · `file_transfer_mode_recv` 及其入口 | 手动收件监听在原段换号并以实际端口公告 | F 收件监听、端口协商与 Server 接收 API，N 文件接收。说明归还时机、失败清理与手动监听独占。 |
| S13 · `_forward_relay` | 上行监听同样在原段换号 | F 转发上行端口公告和恢复段，N 转发。说明上行实际号码和固定替代分配器例外，不改变下行协议。 |

每个文档提交按归因链核对新增内容和实质性删减，验证示例与对应实现。使用隔离输出目录运行 `python3.14t -B -m sphinx -E -b html docs/source "$(mktemp -d)"`，核对新增告警和受影响语言条目。测试夹具、内部锁顺序和无行为变化的历史说明无需单独更新用户文档。

## 7. 风险、未覆盖与审查闸门

- **高风险**。主要风险是外部抢占、并发借还、停止与交付竞争、登记号复用、线程及文件流晚关，还有默认出站由立即选口变为可能等待。逐项核对异常路径和控制连接存活，单测通过不能替代运行时证据。
- **明确不覆盖**。不升级跨进程登记互斥或进程异常终止后的锁恢复，不区分调用者在归还后又替新持有者归还同号的误用。基线中 Client 显式传入端口仍能在终态后创建临时扩展，B1.1 只封住 Server 入口。B2、B3 留在原计划，B4 复验双端。R6 的单笔匹配错误取消仅在文件错误分支引入本修复后验收。
- **证据边界**。基线反例和命令收集不能证明产品修复。Linux、Windows 和其他平台的原生实测分别报告，平台特有行为未测时明确列为未覆盖。若发现需调整公共契约、结构或原子范围，按 AGENTS.md 暂停相应原子并确认。
- **当前闸门**。待审第 4 节拆分、路径及断言、第 5 节证据和第 6 节归因。获准后从 S01 开始，逐项提交和人审。完成总体报告、总验收与合并前复核后再申请人工最终确认，未经批准不推送或合并。
