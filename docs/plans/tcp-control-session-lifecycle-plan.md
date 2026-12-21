# TCP 终态启动与控制会话端口归属 — 提交拆分计划

依据：[需求卡 A：终态与重试](tcp-terminal-start-retry-requirements.md)、[需求卡 B：会话端口归属](tcp-session-port-ownership-requirements.md)。**已确认需求并授权写计划；当前 diff 优先收口，不以此授权后续实现。** E1 的线程池与 [E2 验收边界](custom-executor-shutdown-report.md) 保留，不改写历史验收结论。

## 0. 先处理恢复的 diff，不补写后续代码

> **A0/B0 历史快照。** 本节的基线、diff 数字、V0 命令及 §3 末所说的“下一道闸门”均对应当时的收口工作，不代表当前 B1 的交付状态。

基线 `caf6228`。提交前，`connect_tcp.py` 的 `+25/-7` 在工作区而不在暂存区；暂存区只有 `test/integration/network_api/test_executor_lifecycle.py` 的 `+56`。现已按授权拆为以下两个本地产品提交；测试仍单独暂存，规划文档未混入。

| 原问题 | 这批真正改变了什么 | 不能以此宣称的结果 |
|---|---|---|
| #1 启动/关闭交错 | **没有改** Server 启动、Client 成功连入后的状态发布/reader 启动 | 不是对旧 listener、`running`、reader、协商的原子交接；Server stale `running` 未修。 |
| #2 关闭后继续连接 | **A0**：Client 外层重试从 `while True` 改为检查 `_stopped`；退出返回 `False`。恢复的测试在实际重试中关闭，再直接调用 `connect()`，监听端无新连接。 | 未覆盖检查后的在途尝试、内层本地端口回退、协商等待或配置生命周期；未增加 1 秒等待。 |
| #3 同会话重复释放 | **B0**：实例锁串行化正常的范围分配/释放；记录 `(control_socket, client_num)`，断线/会话更替按 socket 匹配，终态 `free_port()` 释放尚存登记，成功后清空；已停止实例不再通过 `alloc_port()` 分配。 | 是“一次归还”，**不是“最后一个具体端口归还后再释放”**。目前没有借出口计账，也不能同时表示两代登记。 |
| #4 旧实例误删复用编号的登记 | **B0**：A 断线已归还登记，B 复用同一编号，A 迟到的 `close()` 不再删 B 的文件行；测试还检查 B 自己关闭后记录/锁文件清理。 | 仅顺序 ID 复用，不是多个实例同时读写的互斥；仍可能重复通知覆盖单槽、移动本地范围时改写 `self.port`。 |

**已提交，待审**：A0 `0f38e38c8e` 只含 `connect()` 的重试循环和出口（`+2/-1`）；B0 `66929f891b` 只含登记与会话清理（`+23/-6`）。独立测试步骤：`test_terminal_client_close_stops_auto_reconnect` 对应 A0；`test_late_client_close_preserves_reassigned_port_range` 对应 B0。既有 Windows 10038 探针和断言不变。

**逐提交局部证据**：Linux、CPython 3.10.20，分别从两个提交导出独立源码副本，隔离 HOME、临时目录和 `.Flow`，仅叠加暂存的测试文件。A0：`test_close_before_connect_keeps_the_client_closed` 和 `test_terminal_client_close_stops_auto_reconnect`，`2 passed in 2.15s`。B0：下列 V0（含 A0 回归），`9 passed in 5.43s`。不据此宣称覆盖在途启动竞争、仍持端口时的延迟释放或原生 Windows。

```bash
# 各命令从相应源码根目录执行；P 指向项目 .venv 的 Python，可为绝对路径。
P=.venv/bin/python; U=test/unit/network_api; I=test/integration/network_api
# V0：基线产品可单独使用前三项和原有的 E2 节点；两条恢复的规格在测试步骤加入。
"$P" -m pytest -q "$U/test_TCP_client.py::test_close_before_connect_keeps_the_client_closed" \
  "$I/test_tcp_broadcast_alloc.py::test_palloc_returns_zero_without_manual_alloc" \
  "$I/test_tcp_broadcast_alloc.py::test_hand_free_port_removes_entry" "$I/test_executor_lifecycle.py"
```

**人审闸门**：只按这张表批准 A0/B0 为现状快照，不能据此放行完整 A/B。特别是 `hand_free_port()` 从按当前可变 `client_num` 删除改为仅消费本实例实际登记，调用方仍须按既有加锁约定使用底层方法。若不能接受 B0 在后续改动前会过早释放占用中的范围，就不把 B0 作为完整所有权修复发布。未获单独放行前不做后续原子、合并或推送。

## 1. 后续原子与数据流（拟审）

生产只改 `PyFlow/network_api/connect_tcp.py`，不删除文件，不改构造器签名、线协议、磁盘格式、CI、依赖或覆盖率要求。除[需求卡 A](tcp-terminal-start-retry-requirements.md)、[需求卡 B](tcp-session-port-ownership-requirements.md)及下列已批准变更外，既有公开接口的返回值、异常和其他行为保持不变。已丢弃传输进度的实例仍以 `RuntimeError` 拒绝启动。

- **端口借还**（[§5 迁移与归因](#b1-doc-attribution)）：两端原有的方向分配、范围登记和锁操作方法已私有化；按端口号借还仍用 `palloc()` / `pfree(port)`。Client 首次连接前调用 `palloc()` 抛 `RuntimeError`；连接后等待有效策略，手动范围或端口暂缺时继续等待。仅 `NO_LIMIT` 返回 `0`；等待因原会话正常结束而取消时返回 `None`，登记失败则向原会话的等待者抛出对应异常。
- **Server 手动配额**（F-10，`74a301111c`）：手动模式要求 `0 < max_clients <= port_range_num`，否则构造时抛 `ValueError`。自动模式不受此校验影响。后续 [B1.1 独立计划](tcp-server-manual-port-allocation-plan.md) 补充完整范围校验、系统占用检查和终态借还。`stop()` 后不再交付新借用，尚未完成和后续 `palloc()` 返回 `None`，新扩展创建抛 `RuntimeError`，文件任务取消。存量借用全部归还后才注销。
- **扩展 socket**（§6、§7）。B1 新增 `client.create_bound_socket()`，2026-12-15 确认由 [B1.1](tcp-server-manual-port-allocation-requirements.md) 为 Server 提供同名入口并修复临时监听借还。两端 `create_temporary_server()` 的返回值仍是三元组，第一项为实际监听端口，即使绑定时请求的是 `0`。报告值不改变借还责任。

三个主意图是 Server 启停、Client 连接、会话端口归属；最后一个分配器改动和各消费路径分别可验，预先拆开，避免一个原子跨所有传输路径。

| 产品原子 / 依赖 | 入口 → 关键分支 → 出口（同一产品文件内） | 产品 diff 预估 | 局部验证 / 固定规格 |
|---|---|---:|---|
| A1 Server 启动交接；基线收口后 | `start_TCP_Server` 登记候选 listener → bind/listen → 与 `stop` 互斥发布；停止方夺取候选/活动资源、在锁外 shutdown，线程/async accept 的迟到连接不再注册。已停对象跳过 bind，不等待普通启动调用返回。 | 40–100 行 | V1；A-S |
| A2 Client 连接交接与重试；A0 后 | `connect`/auto-reconnect → 为每次尝试登记候选 socket → 首次/固定端口回退/普通失败重试 → 仅在原对象仍开放时发布会话与已启动 reader；`close` 退休候选或当前会话，通知重试/协商，防止迟到 reader/resume 及状态写入。 | 70–160 行 | V2；A-C、A-R、A-F |
| **B1 Client 会话范围模型**；B0 后 | `/client_alloc_port_range` 按来源会话选择首个有效策略 → 登记完整且不重叠的本地范围或保持待分配 → `palloc/pfree` 把借用归回原登记 → 退休关闭该会话的新借入口、末次归还注销。允许新旧范围共存，远端目标独立。**产品已实现；当前为独立测试与文档补交。Q6 兼容性与 Q11 错误传递一并验收；Q8 已实现但仍待重点审计。** | 130–260 行 | V3；B-N、B-R、B-D；Q6、Q8、Q11 |
| **B1.1 Server 实例手动范围**，B1 后独立 PR | [需求卡](tcp-server-manual-port-allocation-requirements.md) Q1–Q5 → 有效登记和借还 → 终态与权限 → 扩展及文件真实绑定。§5–7 的 B1 历史结论保留，后续 Server 行为以独立计划为准。 | [逐项估算](tcp-server-manual-port-allocation-plan.md) | 独立计划 §4–5，覆盖 B-X 的 Server 路径 |
| B2 普通上传与逐文件准入；A2/B1 后 | 单文件、`/multiple_file`、目录文件在提交处捕获会话 → 等文件名额/策略及范围 → 既有 `/file` 或 `/file_folder` 握手 → 等具体端口 → 既有数据发送/确认/归还。会话失效时按文件取消，绝不晚读新 `client_socket` 来首次提交。 | 70–160 行 | V4；B-U、B-Q |
| B3 会话内的接收、转发与重放；B1/B2 后 | 双向收件 listener（含复用此路径的协议传输）、转发首次/重放等候端口 → 绑定原会话的已有握手和 socket → 失效时退名额/端口，不跨会话开监听或删已接纳转发的进度。 | 70–170 行 | V5；B-I、B-F |
| **B4 扩展借还复验**，B1.1 后 | Client 的借还配对已随 Q8 实现。2026-12-15 修订，Q9 的 Server 临时监听显式端口不代还、创建至线程启动的失败回滚和临时出站默认借用均由 [B1.1](tcp-server-manual-port-allocation-requirements.md) 交付。B4 复验两端已建扩展 socket 的寿命不跟随控制断线。 | 不重复实现 | V6、B-X、Q9 |

顺序：**只收口已有 diff → 停下审计划 → A1 → A2 → B1 → B1.1（独立交付） → B2 → B3 → B4 → 总验收**。表中依赖是技术前提，不是绕过逐原子人审的并行授权。每个产品原子使用既有测试和隔离实测做局部验证；审查放行后，相应测试、文档各自提交，再开始下一原子。产品文件里不夹带测试、接口文档或变更记录。

### 实现约束

- 启动交接保护**资源和状态一起发布**，不是仅锁住 `running=True`。关闭取得终态后不再创建下一次尝试；已在途的系统调用可收尾。候选失败只关闭自己的 socket，不动后来者。持锁只做短状态交接，不跨 bind/connect、网络读写、用户回调、握手等待、线程 join 或 executor drain。保留 E1 池内/池外区别、监听回调和日志 flush 顺序。
- 范围通知必须传递实际来源会话；不能在阻塞返回后用 `self.client_socket` 猜归属。旧登记停止发放但保留账目；分配绕让只移动本地基址。保留持久行格式与 `palloc()` / `pfree(port)`；双向游标和登记方法已私有化，原 Q10 的公开同步接口要求被取代，不转入 B4。本次不升级跨进程锁文件协议。
- 等待使用会话取消信号与条件通知，重查条件以处理伪唤醒。不持生命周期锁等文件锁或网络，控制 reader 不为等范围或文件名额而阻塞。Q11 登记错误归原会话；Q8 的 Client 手动借用发生绑定冲突只在原登记内重借，不回退到 OS 端口。每次只归还仍持有的实际借用，不从绑定号反推归属。
- 设置扩展 `stop_event` 后仍需观察实际归还。B4 复验 Client 的 Q8 路径和 B1.1 的 Server 侧 Q9。不能按端口数值猜归属，Server 临时出站仅 `bind_port=None` 走 `palloc()`，显式 `0` 或指定非零端口均不代借代还。

## 2. 分原子的测试规格与验收命令

以下 V1–V6 是**计划，不是运行结果**。使用 V0 的变量。每个 V 均有已有回归入口；未在仓库出现的新时序先通过临时隔离探针按下表取证，在该产品原子审查后再以独立测试提交固化同一组断言。不能用整个文件的通过数代替右栏的证据。

| 编号 | 已有回归入口（`"$P" -m pytest -q` 后接） | 独立测试必须锁定的观察点 |
|---|---|---|
| V1 | `"$U/test_TCP_server.py::test_stop_before_start_keeps_the_server_stopped" "$I/test_tcp_async_server.py::test_stop_ends_the_event_loop"` | A-S：真实 socket + 同步闸门固定两种胜序，在旧启动调用仍可收尾时由新实例监听同地址；用真实连接、旧 fd、`running`、客户端表和退栈后的配置删除结果判定，不靠 sleep 猜中竞态。 |
| V2 | `"$U/test_TCP_client.py::test_close_before_connect_keeps_the_client_closed" "$I/test_listener_lifecycle.py" "$I/test_executor_lifecycle.py" "$I/test_tcp_transfer_resume.py::test_client_connects_when_its_configured_port_is_taken"` | A-C/R/F：连接前、TCP 已到而未发布、协商等待、两次尝试之间、固定端口回退前分别关闭；记录 peer 实际 accept 次数、当前 reader/登记。用可控等待边界核对 1 秒和提前取消，不用苛刻的毫秒断言。覆盖首次、自动重连、`is_wait_server=False` 与普通库外调用者。 |
| V3 | `"$I/test_tcp_broadcast_alloc.py" "$I/test_executor_lifecycle.py" "$I/test_listener_lifecycle.py" "$I/test_client_manual_bind.py"` | B-N/R/D：首个有效策略、重复/冲突/迟到通知；无策略不建数据连接，普通取消返回 `None`。持有借出端口断线，核对旧登记直到最后归还才释放、新范围不重叠、重连仍到原远端；缺整段范围时控制读写不阻塞。Q6：旧任务与独立子线程分开；Q8：实际绑定、最终 ACK 和原登记的借还；Q11：后台登记失败送达原会话等待者，不污染重连。 |
| V4 | `"$U/test_TCP_client.py" "$I/test_tcp_file_transfer.py::test_server_receives_file_from_client"` | B-U/Q：仅缺范围时不能发首握手；范围已领、具体端口全忙时握手先发生。分别卡在这两处及文件并发名额处后断线/重连，断言等待者退出、新 peer 无旧请求或数据连接、无新上传进度。单文件、批量 A 在传/B 等待、目录内文件，逐项核对字节、ACK、名额归还。 |
| V5 | `"$I/test_tcp_file_transfer.py::test_client_receives_file_from_server" "$I/test_tcp_transfer_resume.py::test_upload_resumes_after_a_reconnect" "$I/test_tcp_transfer_resume.py::test_forward_one_to_one_session_recovery" "$U/test_TCP_client.py::test_forward_pending_pairs_do_not_follow_a_replacement_socket"` | B-I/F：两个方向的接收者等本地端口时断开，确认无迟到监听；不增加接收方 20 秒定时器。未准入的一对一项取消，已准入的共享/独立转发在端口等待中断时保留原 FID 和已有行，按原 offset 与目标恢复；零正文也须真实最终 ACK。覆盖跟踪开/关、明文/加密，验证别名和通配绑定不改变 peer 匹配。 |
| V6 | `"$I/test_side_channel_records.py" "$I/test_listener_lifecycle.py"`，B1.1 交付后加 `"$I/test_server_manual_bind.py"` | B-X / **Q9（B4 验收）**：真实已绑定 socket、临时 listener 与出站连接区分借用、显式、OS 三种来源。Server listener 借用后创建失败能再次借到原端口；显式传入调用者持有的端口，关闭后仍由调用者归还。Server 出站未指定端口时，手动模式核对对端看到的源端口与实际借用，自动模式核对 OS 选口。显式 `0` 或指定端口不得变更借用表。手动借用保留到 socket 和最后一个 `makefile()` 流都关闭。分别验证正常关闭、EOF、`stop_event`；控制断线不强关已建扩展 socket，Client 旧登记保留至最后一次实际归还。不能以设置事件或回调计数代替资源证据。 |

## 3. 测试与文档交付清单

下表路径以 `test/`、`docs/source/` 为根；没有列为“已有”的新文件仅在对应独立流程新增。API 文档记录调用者看到的阶段保证，既有 E2 报告保留历史失败，不以新计划反向改成通过。

| 原子 | 审查后的测试提交落点 | 审查后的文档提交落点 |
|---|---|---|
| A0 / B0 | 已有 `integration/network_api/test_executor_lifecycle.py` 的两条增量，分别对应重试/重复释放；保留原 E2 全部断言 | 本计划 §0 给出已验证范围；收口时分别记录 Client 外层重试边界、手动范围顺序释放边界，不能提前宣称 A1/B1 已完成（`Network_APIs/TCP_Client_APIs.rst`、`Port_Allocation/Port_Allocation.rst`）。 |
| A1 | `unit/network_api/test_TCP_server.py`、`integration/network_api/test_tcp_async_server.py` | `Network_APIs/TCP_Server_APIs.rst`、新增 `changes/tcp-control-session-lifecycle.md` 的 Server 段 |
| A2 | `unit/network_api/test_TCP_client.py`、`integration/network_api/test_executor_lifecycle.py`、`integration/network_api/test_tcp_transfer_resume.py` | `Network_APIs/TCP_Client_APIs.rst`、同一变更记录的重试与在途连接段 |
| B1 | `integration/network_api/test_tcp_broadcast_alloc.py`、`test_executor_lifecycle.py`（V3、Q11）；同目录 `test_listener_lifecycle.py`（Q6）和 `test_client_manual_bind.py`（Q8）。原直接调用已移除分配器接口的用例改从 `palloc/pfree`、真实会话、真实 socket 验证 | `Port_Allocation/Port_Allocation.rst`、两端 TCP API、`File_Transfer/File_Transfer.rst` 的会话绑定/实际绑定说明、同一变更记录的 B1 段。见[需求卡实现状态与待审边界](tcp-session-port-ownership-requirements.md) |
| B1.1 | 按[独立计划](tcp-server-manual-port-allocation-plan.md) §4–5 逐项提交回归。B4 复用已交付用例。 | 按独立计划 §6 逐项更新 Server API、端口指南、文件传输说明及独立变更记录。 |
| B2 | `unit/network_api/test_TCP_client.py`、`integration/network_api/test_tcp_file_transfer.py` | `Network_APIs/TCP_Client_APIs.rst`、`File_Transfer/File_Transfer.rst`、同一变更记录的等待与取消段 |
| B3 | `integration/network_api/test_tcp_file_transfer.py`、`integration/network_api/test_tcp_transfer_resume.py` | 两份 TCP API、`File_Transfer/File_Transfer.rst`、同一变更记录的双端接收/恢复段 |
| **B4（含 Q9 复验）** | `integration/network_api/test_side_channel_records.py` 和同目录 `test_server_manual_bind.py` 按 V6 复验 B1.1 的已绑定 socket、Server 临时监听失败回滚、显式端口不代还、Client 已有借还路径及 Server 默认与显式出站选口 | 行为变化随 B1.1 分项更新文档。单纯复验无需重复更新。 |

最终报告拟落 `docs/plans/tcp-control-session-lifecycle-report.md`：按 A-S 至 B-X 列覆盖/部分/未覆盖、实际命令、退出码、无明文泄漏的连接/端口证据。Linux、Windows 实机结果分列；模拟错误或历史 E2 通过不能替代本次 Windows/macOS 验收。不自动创建提交以外的合并、推送或改 CI。本计划的下一道闸门是当前 diff 的独立提交审查，而不是开始写 A1。

## 4. `90567ed` 的拆分审查与补交（待批准，不启动 A2）

> **历史审查记录。** “待批准，不启动 A2”是审查 `90567ed` 时的状态，不是当前闸门。A1、A2 后续交付的行为见[变更记录](../source/changes/tcp-control-session-lifecycle.md)。

`90567ed` 相对父提交 `66929f8` 同时包含 A1 产品、A0/B0 的两条测试和三份需求/计划文档。按“范围偏差”退回拆分；按路径看 diff 能定位审查内容，不能把原提交变成纯产品提交。保留当前分支历史，不 reset、rebase、合并或推送。本节仅是方案，不表示 A1 已放行。

**先还原可独立审查的差异。** 获批后，从 `66929f8` 在独立本地工作树和审查分支重建以下提交；只使用 `90567ed` 已有的内容，不顺手修实现或改变断言：

| 审查单元 | 唯一范围 | 核对依据 |
|---|---|---|
| 需求与拆分计划 | `docs/plans/` 下本计划及它引用的 A、B 两张需求卡，取 `90567ed` 版本 | 仅这三份文档；固定 §2 的规格，不包含本补充方案 |
| A0/B0 已有回归 | 只取 `test/integration/network_api/test_executor_lifecycle.py` 的增量；A0 检查终态重连，B0 检查迟到关闭不删复用登记 | 对照 §0 的 V0；这两条不是 A1 的 A-S 新回归 |
| A1 产品 | 只取 `PyFlow/network_api/connect_tcp.py` 的差异 | V1、A-S：listener 发布和已 accept 未登记的 socket 均与 `stop()` 交接；终态拒绝为 `False`，正常监听结束仍为 `None` |

逐提交核对文件范围。最后运行 `git diff --exit-code 90567ed <审查分支尖端>`，不加路径过滤；应无输出且退出码为 0。它只证明文件树相同，不代替并发验收，也不需要把这些内容再 cherry-pick 回当前分支。由人审查纯产品提交并确认等价树可作为后续基线；若交付分支的祖先本身也必须全为拆分提交，则保留原分支、另议交付基线，不把混合提交标记为合规。

**放行后补交，测试与文档不混提：**

1. A0/B0 按 §3 分别补 Client API、端口分配说明，只承诺外层重试退出和顺序复用时的一次释放，不提前承诺 A2 的在途取消或 B1 的延迟释放。
2. A1 测试只改 `test/unit/network_api/test_TCP_server.py` 和 `test/integration/network_api/test_tcp_async_server.py`，按已定 A-S 使用真实 socket 和同步闸门：线程/asyncio 分别覆盖启动前已停、listen 后未发布、已发布、accept 后未登记。验证旧调用仍暂停时新实例能在同址响应、旧连接关闭无问候，放行后无 `running` 复活或残留登记，退栈后 `delete_config()` 不因假运行被拒。对新增的竞态断言对照 A1 父版本与 A1 版本；发现偏差退回产品审查，不放宽断言。
3. A1 文档独立改 `docs/source/Network_APIs/TCP_Server_APIs.rst`，新增 `docs/source/changes/tcp-control-session-lifecycle.md` 的 Server 段；明示终态拒绝与正常退出不同，保留 E2 报告为历史记录。此步骤不改 Client 在途协商契约。

以上审查和补交完成并获放行后，才进入 A2，随后仍按 §1 的 B1–B4 顺序；最终验收按 §2 分路径、分平台取证。本次计划不改产品、测试、公共接口、线协议、CI 或依赖。

<a id="b1-doc-attribution"></a>

## 5. 文档更新清单与归因（B1）

依据[已确认的文档更新卡](tcp-session-port-ownership-doc-card.md)。产品范围为 `11b506c379..c99bf2f3d8` 的 `PyFlow/network_api/connect_tcp.py`；下表代码位置用**各提交的变更块**定位，文档行号是**改写前**的 `c99bf2f3d8` 版本。指南、Client、Server、传输分别指 `docs/source/` 下的 `Port_Allocation/Port_Allocation.rst`、`Network_APIs/TCP_Client_APIs.rst`、`Network_APIs/TCP_Server_APIs.rst`、`File_Transfer/File_Transfer.rst`。

| 产品提交与变更块 | 对调用者的变化 | 基线文档落点 → 必要修改 |
|---|---|---|
| `f3a15be`：两端 `alloc_port/free_port`、`file_/spy_` 及锁文件方法改为私有 | 原方法名已移除；借还仍通过 `palloc()` / `pfree(port)`；登记由库管理 | 指南 199、221–223、246、327–372、Server 1137–1160 中的公开清单、解锁指引 → 标明迁移入口，不把下划线方法当替代 API；保留双向分配、登记流程及遗留锁的人工处置。 |
| `e22db00`：Client 临时出站、上传、收件、转发、续传与公钥发送的 `if port is None` | 取消时不为这次借用绑定、连接或归还；`0` 不是取消。临时出站创建取消抛 `RuntimeError` | Client 777–798、传输 221–234、339–345 → 说明取消出口及对应的本地端口。两项原文偏差一并就地纠正：基线已是出站 `bind_port=None` 调用 `palloc()`、普通上传先等对端回复再借本地端口；否则无法准确描述取消点。这两项**不是** B1 改了绑定方式或握手顺序。 |
| `ce7d77e`：`_publish_control_socket`、`handle_server_command` 的范围通知、`_alloc_port` / `palloc` | 新连接策略待定，首个有效通知胜出；原会话结束取消等待，控制 reader 不等待登记；新实例连接前直接借用报错 | 指南 30–50、118–131、286–302、Client 284–293、975–1001、传输 647–671 → 区分待定、`NO_LIMIT`、正数、无效/冲突/迟到的通知；明确返回值及阻塞条件。命令处理方法已有可选来源 socket，不标成新参数。 |
| `ce7d77e`：`_hand_alloc_port`、`_file/_spy_palloc`、`_release_port_range`、`pfree` | Client 为每个控制会话选完整空段，扫描含端点；本地基址可移动、远端不变；旧登记在最后一次真实归还后释放 | 指南 65–111、133–171、191–193、225–265、374–379，Client 227–229、983–989、1005–1013 → 保留公式及 `65432` 算例，界定公式中的本地基址；保留 Server 的扫描、游标和上一行避让公式，只另述 Client 的差异；更正“只记一行”“不等归还”等旧结论。 |
| `36d3d25`：提交文件/目录 worker、`_forward_driver`、收件、续传与公钥推送处捕获来源 socket | 旧任务即使到重连后才开始借用，也不能转用新连接 | 传输 208–234、339–345，指南 Client 公开 API 段 → 说明已提交任务属于哪次连接；不承诺等待文件并发名额的 B2 行为。 |
| `ade0d56`（Q8，待重点审计）：`_hand_alloc_port`、`palloc`、`_try_manual_bind`、`_ClientPortLoan.bind`、Client 收发实际绑定点 | 全特权候选段不登记；混合段只借试绑可用的非特权端口；实际绑定失败于占用时只在原登记重借。已登记范围后来全为特权时，报错并断开该会话 | 指南 118–152、225–249，Client 960–989、998–1001，Server 1048–1053，传输 339–345、658–671 → 分清试绑和真实绑定、仅 Client 手动监听不再请求地址复用（Windows 手动绑定请求独占）；保留固定端口及 Server 原有回退条件。 |
| `ade0d56`：Client 两个 `create_temporary_*` 及收发 `finally` | 只归还确实从登记借出的端口；创建失败回滚，替换只归还当前借用。显式端口不代还；扩展自管池仅返回整数也不会收到配套 `pfree` 回调 | 指南的 Client 公开 API 段、Client 777–803 → 保留参数和元组，指出本地绑定、失败、EOF/停止和自管分配器的归还责任；不推广到 Server 的 Q9 路径。 |
| `c73c870`（Q11）：`_alloc_port` 异常出口和 `_port_loan_live` | 活会话的后台登记失败时，等待者收到对应异常，不是 `None`；不会把异常交给重连后的新会话 | 指南 `palloc()` 的等待段、Client 995–1001 的返回说明 → 区分暂缺范围、正常取消、登记错误。此前已有的断开动作不说成 Q11 新增。 |
| `c99bf2f`（Q6 兼容性）：`_run_on_transfer_session`、`_transfer_control_socket` | 监听器新开的独立线程直接借用时用调用当时的连接，不继承父上传的旧连接 | 指南 337–346、Client 的 `palloc()` 段 → 与显式提交的旧任务对照；不要求更改 Python 配置。 |

上述七个产品提交分别在 `changes/tcp-control-session-lifecycle.md` 末尾追加迁移或行为记录，旧 A1/A2 条目不改。Q8 只记录实现边界与待审状态，不以本文替代放行。

**无需文档更新的部分（均已核对，无额外调用者行为变化）：** `f3a15be` 的内部调用改名不逐处罗列；`e22db00` 的日志措辞、`ce7d77e` 的条件变量/锁实现、`36d3d25` 的私有服务函数入参、`ade0d56` 的借用记录及 `finally` 写法、`c73c870` 的异常复制与弱引用、`c99bf2f` 的线程本地字段和哨兵均不作为用户操作。只解释这些实现实际改变的对外结果。测试和需求记录不产生主文档义务；未变的协议字段、FID/ACK、进度格式、协商时限、PID 清扫及跨进程锁协议不重写。Q9 剩余项按 §1 的 B4 和 §2 的 V6 执行，Q10 不恢复。


**删除测试与验收证据。**

- 原公开方法表只删已失效的可调用条目。旧名称、正负方向的作用、改用哪两个公开方法以及谁负责登记，仍可在指南的 *Public API Definitions* 和 Server API 的分配段找到。锁文件名、崩溃后为何阻塞、如何安全清除仍在；不再指导调用已移除的 unlock 方法。
- “未通知即自动”“仅有单份登记”“即使有借出端口也立刻删行”“双方都退到 OS 端口”等句子与产品提交相反，按适用会话或端点换成对应条件。Server 的回退步骤、两端区分 `0` 与具体端口的绑定解释、编号复用和跨进程限制没有删除。文件手册的 20 秒等待、四字段回包、无缓存条件、原命令和函数示例保留。
- 以 `c99bf2f3d8` 为基线逐行检查：四份 RST 的显式锚点及 25 处保留段未变，包括上下界公式、`65432` 算例、Server 避让公式、登记字段、PID 判断和 Server 的默认配置说明。A1/A2 变更记录逐字节保留，仅在文末追加 B1。
- 基线和修改版均用 Sphinx 8.1.3、`-E -b html -D language=en` 构建成功。两边相同的两条已有警告是缺少 `_static` 和 `command_control_extension_tcp` 模块 docstring 的定义列表缩进；本次未新增警告。产品与测试不在本次改动范围，未重跑平台测试。本记录不代替人工文档放行或 Q8 审计。

## 6. N3：Client 扩展的已绑定 socket

- **产品**：在 `connect_tcp.py` 新增 `TCP_Client_Base.create_bound_socket()`。复用现有原会话借用和实际绑定重试；成功时交付 socket，控制会话结束不强关。由 `close()` 或退出 `with` 关闭 socket 并归还实际借用；不按绑定号推断归属。保留原有 Server、文件传输和临时连接入口。
- **独立验收**：在 `test_client_manual_bind.py` 观察抢占后的实际端口和回环收发、断线或重连时的取消、关闭后的登记清理。区分手动、OS 和自定义固定端口；不为后两者归还手动借用。
- **文档**：Client API 示范两种关闭方式；端口分配指南和 B1 变更记录说明推荐入口、裸整数的回退条件及归还责任。此项不替代 Q8 放行或 B4 的 Server 验收。

## 7. N1 / F-15：临时 listener 返回实际端口

两端 `create_temporary_server()` 在 `listen()` 成功后、启动线程前读取 `getsockname()[1]`，作为元组第一项返回。只改报告值；`palloc()` 的 `0`、借用记账和归还不变，当时计划将 Server Q9 留给 B4。2026-12-15 调整为由 [B1.1](tcp-server-manual-port-allocation-plan.md) 修复，B4 复验。产品、测试、文档分别审查与提交。

验收：在自动模式分别用 `port=None` 和显式 `port=0` 调用两端接口，对端用返回值直连，并核对接收 socket 上的本地端口；Client 手动绑定被抢占时，返回值应为替换后的实际端口。两份 TCP API 说明和变更记录明确返回值不再是 OS 选口标记。
