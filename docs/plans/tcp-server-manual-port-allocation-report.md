# B1.1 Server 手动端口分配与扩展接口实施报告

报告日期：2026-12-16

基线：`8db3807`；分支：`codex/b1-1-server-port-allocation`；报告编写时 HEAD：`041fdb4`。本报告当前版本随后单独提交。

## 1. 结论与状态

- S01–S13 的产品、永久回归测试和用户文档均已分别提交。13 个产品提交、13 个原子测试提交、13 个文档提交（其中 S02 有一个后续文档澄清提交），另有需求卡、独立计划各一个提交和 3 个 CI 测试隔离提交；自基线起共 44 个原子/材料提交，本报告本身随后单独提交，不计入该数字。
- 需求卡 [B1.1](tcp-server-manual-port-allocation-requirements.md) 和 [独立计划](tcp-server-manual-port-allocation-plan.md) 已提交；需求卡和计划顶部保留编写时的“待审/未开始”文字，本次没有改写，实际交付状态以本报告和提交历史为准。
- 本地总验收按计划第 5 节重跑 V1–V5 和 M，全部 `exit 0`：**363 passed**（V1 94、V2 50、V3 45、V4 40、V5 9、M 125）。环境为 Linux x86_64、`python3.14t` 3.14.4。
- Sphinx HTML 构建 exit 0，保留原有 2 条警告；`git diff --check 8db3807..HEAD` 通过。
- AST 对照基线：只新增 `TCP_Server_Base.create_bound_socket`，没有删除或改变公开方法签名。没有新增或修改 CI、依赖、覆盖率策略、线协议或持久化格式。
- 本报告不声明人工最终验收已通过，也未推送或合并。GitHub Actions 的 Linux Python 3.11/3.12/3.13 和 Windows 失败已在测试隔离提交中修正，但修改后的平台 CI 仍需在远端复跑确认。

## 2. 需求卡路径逐条对照

以下结论只表示本地 Linux/Python 3.14.4 的已执行证据；平台和异步模式边界见第 6 节。

| 需求卡路径 | 结论 | 已执行的证据 |
|---|---|---|
| 初始化和登记 | 覆盖 | V1 的 `test_TCP_server.py`、`test_tcp_broadcast_alloc.py`；M 的 `test_registration_uses_final_base_for_disk_and_memory`、`test_registration_avoids_every_live_registration`、`test_registration_avoids_endpoint_only_overlap`、`test_registration_removes_all_stale_rows`、`test_registration_keeps_valid_rows_and_ignores_stale_overlap`。覆盖最终主端口、磁盘登记、内存保留项、两方向边界和停止后仍有借用的旧登记。 |
| 参数边界 | 覆盖 | V1 单元测试参数化线程/asyncio 构造；校验人数、步长、端点、避让后越界、非法配置无残留和自动模式。 |
| 顺序借还 | 覆盖 | V1 校验 Q2/Q3 的顺序、方向、回扫和无效归还；M 的 `test_manual_port_waiters_get_one_new_holder_per_return` 在动态空闲段上核对完整七笔顺序和后续归还。 |
| 并发与耗尽 | 覆盖 | M 的等待者测试、`test_concurrent_trial_binds_share_one_candidate`、`test_trial_bind_waits_until_an_occupied_candidate_is_released` 和 `test_trial_bind_does_not_block_a_return`；V2 的线程/asyncio 生命周期并发回归。 |
| 停止与取消 | 覆盖 | V2 的 `test_executor_lifecycle.py`、`test_tcp_async_server.py`、`test_listener_lifecycle.py`；M 的 `test_stop_*`、`test_stopped_server_rejects_*`、`test_temporary_server_stop_during_bind_rejects_delivery`、`test_temporary_client_stop_during_connect_rejects_delivery`。 |
| 停止与存量借用 | 覆盖 | V3 的 `test_side_channel_records.py`、`test_client_manual_bind.py`；M 的 `test_stop_retains_range_until_last_loan_return`、`test_temporary_extensions_survive_control_disconnect_and_stop`、`test_bound_socket_survives_server_stop_until_close` 及临时监听/出站关闭路径。 |
| 启动前全特权 | 覆盖 | V1 的广播分配回归；M 的 `test_all_privileged_range_moves_above_local_floor`、`test_relocated_range_moves_past_occupied_compliant_segment`、`test_waiting_registration_releases_lock_until_a_range_is_returned`、`test_relocated_range_starts_listening_on_final_loopback_port`。 |
| 运行中全特权 | 覆盖 | M 的 `test_mixed_range_borrows_only_the_unprivileged_candidate`、`test_running_all_privileged_range_rejects_but_keeps_loans`；V2 的 `test_running_all_privileged_range_keeps_control_and_listener` 参数化 thread/asyncio，核对控制响应、主监听和已有借用保留。 |
| 系统占用与抢占 | 覆盖 | V1 的 Q5 试绑回归；M 的 `test_trial_bind_skips_an_occupied_preferred_candidate`、`test_trial_bind_waits_until_an_occupied_candidate_is_released`、`test_concurrent_trial_binds_share_one_candidate`，以及 S08–S13 的实际入口抢占/换号用例。 |
| 已绑定 socket | 覆盖 | V2/V3 扩展寿命回归；M 的 `test_bound_socket_manual_binds_then_listens_on_actual_address`、`test_bound_socket_manual_loan_survives_until_last_stream_closes`、`test_bound_socket_conflict_reborrows_in_same_registration`、`test_bound_socket_context_closes_once_and_rejects_descriptor_transfer`、构造/绑定/停止失败用例。 |
| 临时监听 | 覆盖 | V2/V3；M 的 `test_temporary_server_manual_omitted_or_none_borrows`、`test_temporary_server_manual_explicit_zero_does_not_borrow`、`test_temporary_server_explicit_borrowed_port_keeps_caller_loan`、`test_temporary_server_conflict_reborrows_and_keeps_unrelated_loan`、启动和接入失败用例。 |
| 临时出站 | 覆盖 | V2/V3；M 的 `test_temporary_client_manual_omitted_or_none_borrows`、`test_temporary_client_manual_explicit_zero_does_not_borrow`、`test_temporary_client_explicit_borrowed_port_keeps_caller_loan`、`test_temporary_client_conflict_reborrows_and_keeps_unrelated_loan`、连接/启动失败、EOF/重置/关闭/停止和最后流关闭用例。 |
| 真实调用入口 | 覆盖 | V4 的明文/加密文件与公钥测试；V5 的重连、续传和加密转发；M 的 S11 `test_file_outbound_manual_*`、S12 `test_file_receive_manual_*`、S13 `test_forward_relay_manual_*`。这些用例使用真实回环 socket，记录实际公告、接受连接的本地端口、最终文件内容和最终 ACK。 |

13 条路径均有本机运行时证据。S04 的取消用例在 M 中重新执行，S08–S13 的实际入口均有真实占用下的换号/归还用例。各实际入口没有只检查 `palloc()` 返回值：

- S08–S13 均通过独立 socket 或测试占用者抢占首借号码，再核对替换号码来自原登记、公告或对端看到实际号码、最终只归还仍持有的借用。
- S11/S12 的发送、接收、续传、公钥和批量路径核对实际文件内容与 ACK；S12 还核对监听器关闭后、正文完成前监听借用已归还。
- S13 的首次、重放、一对一、一对多、目标离场、并发、上传端未接入和固定替代分配器均核对上行公告、最终目标内容、归还和清理。

## 3. 总体数据流与架构影响

### 3.1 端口登记与借用

Server 仍按实例登记一个主端口及完整候选段。构造和启动时先校验 Q4 数值，再按现有避让规则和 Q5 全特权规则选择最终基准；`self.port`、磁盘主端口、内存保留项、上下方向和游标都以最终基准为准。手动 `palloc()` 在入账前排除主端口、在借号码、特权候选和本地不可绑候选，使用临时 socket 试绑后再次检查终态和唯一性。等待者按通知和外部占用复查交替推进；有效 `pfree(port)` 只归还该方向的一笔实际借用，至少一个等待者取得刚归还的号码。自动模式仍返回 `0`，不登记手动借用。

### 3.2 终态与资源寿命

`stop()` 关闭新的借用入口并唤醒等待者。已有借用保留原登记，已交付的扩展由持有者按原约定关闭；最后一笔实际借用归还才注销登记。文件、公钥和转发任务不把终态返回的 `None` 当作端口 `0`，在取消路径上清理本次资源。单个控制连接断开只清理该会话，不触发 Server 终态。

### 3.3 扩展入口

`create_bound_socket()` 以实例策略取得真实借用并实际绑定，返回尚未监听/连接的 socket；借用由 socket 及其最后流持有。`create_temporary_server(port=None)` 仅在省略或 `None` 时借用，返回实际监听端口，并在监听结束时归还仍持有的借用。`create_temporary_client(bind_port=None)` 同样在省略或 `None` 时借用；`bind_port=0` 始终请求 OS 选口，显式非零端口由调用者管理，不代借代还。

### 3.4 文件、公钥与转发

- S11 的发送入口把本次真实手动借用交给 `file_transfer_mode`，实际绑定冲突时在同一登记内换号，并按最终实际源端口连接；连接重试继续使用同一借用，非冲突错误结束本次操作。
- S12 的接收入口把真实借用交给 `file_transfer_mode_recv`，监听器独占绑定、冲突换号后公告实际监听端口；监听器关闭时归还当前借用，不转嫁给接受的正文 socket 或正文线程。
- S13 的 `_forward_relay` 以同一借用路径取得上行监听端口；下行目标连接、每目标 FID、路由完成状态、重放、流控和转发协议不变。固定替代 `palloc()` 钩子仍按原约定回退 OS 并归还原始固定号码。

### 3.5 公共接口影响

产品只修改 `PyFlow/network_api/connect_tcp.py`。基线到 HEAD 的公开方法集合仅新增 `TCP_Server_Base.create_bound_socket`（S08 计划允许），没有删除或修改既有公开方法签名；没有修改线协议、FID、进度行、文件格式、锁文件格式、CI、依赖或覆盖率阈值。Client 行为不变。

## 4. 原子提交汇总

| 原子 | 产品 | 测试 | 文档 | 说明 |
|---|---|---|---|---|
| S01 配置边界 | `80fcadf` | `8d79bef` | `a8534b4` | 构造参数与完整范围校验 |
| S02 最终基准与全范围避让 | `78cb96d` | `d606a82` | `b4bdd0c` | 追加 `31aa47d` 澄清首选手动基准 |
| S03 唯一方向性借还 | `e458118` | `8e3c020` | `2715f6a` | 借用表、方向游标和等待者 |
| S04 消费入口取消 | `36e4519` | `5aaf594` | — | 按计划不单独更新文档 |
| S05 Server 终态 | `b849a05` | `4e1288c` | `13f31ce` | 借用保留、扩展寿命 |
| S06 启动前全特权避让 | `5fb960e` | `fc80e4d` | `80e438e` | 最终主端口与等待 |
| S07 试绑与权限 | `3030311` | `b1f0de5` | `410128c` | 试绑、外部占用和运行中权限 |
| S08 已绑定 socket | `61bfcb9` | `5fbcc79` | `4452621` | 新增 Server 工厂 |
| S09 临时监听 | `24062ab` | `7af8ede` | `7520528` | 实际端口、失败回滚和监听寿命 |
| S10 临时出站 | `8eeb95b` | `3f36969` | `11865d4` | 默认借用与最后流关闭 |
| S11 文件出站 | `51526bf` | `f76494b` | `39d1c46` | 公钥、普通、目录、批量和续传 |
| S12 文件收件 | `a421699` | `db3bfcd` | `b09d052` | 监听器实际公告与交接清理 |
| S13 原生转发 | `89255d5` | `8f78ad9` | `f690f44` | 上行监听借用、重放和固定替代 |
| 任务材料 | — | — | `c9a3cec`、`8845334` | 需求卡与独立计划 |
| CI 测试隔离 | — | `7daa5a8`、`c99557d`、`041fdb4` | — | 修复平台相关的端口占用、转发清理、客户测试范围隔离和公钥接收断言 |

上述原子与材料共 44 个提交：13 个产品、13 个原子测试、13 个文档（含 S02 的后续澄清）、2 个需求卡/计划提交和 3 个 CI 测试隔离提交；本报告随后单独提交。所有产品、测试、文档均按原子分开提交。

## 5. 最终验收命令与机械结果

### 5.1 本地运行

在仓库根目录、最终 HEAD `041fdb4` 上运行：

```bash
U=test/unit/network_api
I=test/integration/network_api

python3.14t -B -m pytest -p no:cacheprovider -q --tb=short -rs \
  "$U/test_TCP_server.py" "$I/test_tcp_broadcast_alloc.py"                 # V1
python3.14t -B -m pytest -p no:cacheprovider -q --tb=short -rs \
  "$I/test_executor_lifecycle.py" "$I/test_tcp_async_server.py" \
  "$I/test_listener_lifecycle.py"                                         # V2
python3.14t -B -m pytest -p no:cacheprovider -q --tb=short -rs \
  "$I/test_side_channel_records.py" "$I/test_client_manual_bind.py"       # V3
python3.14t -B -m pytest -p no:cacheprovider -q --tb=short -rs \
  "$I/test_tcp_file_transfer.py" \
  "$I/test_crypto_tcp.py::test_handshake_flips_both_sides_and_stores_keys" \
  "$I/test_crypto_tcp.py::test_encrypted_file_transfer_server_to_client" \
  "$I/test_crypto_tcp.py::test_encrypted_file_transfer_client_to_server"   # V4
python3.14t -B -m pytest -p no:cacheprovider -q --tb=short -rs \
  "$I/test_crypto_tcp.py::test_encrypted_forward_between_clients" \
  "$I/test_tcp_transfer_resume.py::test_upload_resumes_after_a_reconnect" \
  "$I/test_tcp_transfer_resume.py::test_download_resumes_from_the_partial_file" \
  "$I/test_tcp_transfer_resume.py::test_download_resumes_over_the_encrypted_channel" \
  "$I/test_tcp_transfer_resume.py::test_forwarded_file_resumes_through_the_server" \
  "$I/test_tcp_transfer_resume.py::test_forward_one_to_one_session_recovery" \
  "$I/test_tcp_transfer_resume.py::test_concurrent_new_relays_keep_one_owner_and_exclude_a_late_listener" # V5
python3.14t -B -m pytest -p no:cacheprovider -q --tb=short -rs \
  "$I/test_server_manual_bind.py"                                         # M
```

| 套件 | 结果 | 退出码 | 用时 |
|---|---|---|---|
| V1 | 94 passed | 0 | 4.97s |
| V2 | 50 passed | 0 | 29.23s |
| V3 | 45 passed | 0 | 25.03s |
| V4 | 40 passed | 0 | 83.40s |
| V5 | 9 passed | 0 | 52.76s |
| M | 125 passed | 0 | 64.93s |
| 合计 | **363 passed** | **0** | — |

### 5.2 机械检查

- `git diff --check 8db3807..HEAD`：exit 0。
- `git diff --name-status 8db3807..HEAD`：产品仅 `PyFlow/network_api/connect_tcp.py`；测试为 U `test_TCP_server.py`、E `test_executor_lifecycle.py`、T `test_side_channel_records.py` 和新增 M `test_server_manual_bind.py`；另有需求卡、计划、用户文档和对应语言目录。
- AST 对照基线：新增 `TCP_Server_Base.create_bound_socket`；无删除、无签名变化。
- Sphinx：`python3.14t -B -m sphinx -E -b html docs/source "$(mktemp -d)"` exit 0；保留 2 条既有警告（缺少 `_static` 和既有控制扩展 docstring 警告）。
- 文档语言目录：G/S/F 各自 5 种语言的活动条目经 polib 校验无重复 msgid，新消息均 active 且翻译非空；历史 obsolete 条目不清理。

### 5.3 CI 失败与测试隔离修正

三轮 GitHub Actions 全仓运行发现了以下 `test_server_manual_bind.py` 失败；产品代码未改。

第一轮，修正提交 `7daa5a8`：

- Linux Python 3.13：`test_manual_port_waiters_get_one_new_holder_per_return` 假定固定 35506–35513 段全部可绑；CI 环境中 35507 当时被临时占用，`palloc` 正确跳过了被占用的 35507，导致固定序列断言失败。测试改用动态空闲段并相对计算期望序列。另在本机用独立 socket 持续占用 35507 时该用例仍通过。
- Windows Python 3.12：`test_temporary_extensions_survive_control_disconnect_and_stop` 的 raw control socket 本地端口未限制在 Server 手动范围之外；在 Windows 上该连接与临时扩展的候选端口发生冲突，`connect` 报 WinError 10048。测试让该控制 socket 显式绑定到手动范围外的端口并断言隔离。

第二轮，修正提交 `c99557d`：

- Linux Python 3.11 与 Windows Python 3.12：`test_forward_relay_manual_fixed_allocator_falls_back_and_returns_original` 在目标文件完成时就断言 `released`，早于转发线程的最终清理，出现 `[] != [fixed_port]`。测试改为等待释放记录和最终清理完成。
- Linux Python 3.12：`test_forward_relay_manual_upload_not_connected_releases_listener` 的 `finally` 中 `target.close()` 读取空的 `clients_port_info.log`，在 `ast.literal_eval` 处报 `SyntaxError`。该测试本应只观察 Server 手动借用；但 Client 连接会重置预置策略，Server 又向 Client 宣布手动范围，导致多个测试 Client 维护共享的 Client 端口登记。修正后手动测试 Server 对 Client 宣布 `NO_LIMIT`，测试 Client 保持自动；同时为释放断言增加等待。这是测试范围隔离修正，B1.1 没有修改 Client 端口登记和文件锁行为。

第二轮的两个失败用例由同一修复提交覆盖后，连续 20 轮重复运行通过。

第三轮，修正提交 `041fdb4`：

- Windows Python 3.12：`test_file_receive_manual_public_key_push_uses_listener_loan` 的接收公告精确相等断言多出一个接受本地端口（57625）。加密握手同时包含 Server 向 Client 推送公钥，Client 侧的接受端口可能落入 Server 手动范围。测试现在只在公钥接收这一混合握手路径允许额外 Client 侧接受端口，仍要求 Server 公告的接收监听端口被实际接受。公钥接收用例连续 10 轮通过。

第三轮后，最终 HEAD `041fdb4` 上完整 M 为 125 passed。最终平台 CI 仍需在 `041fdb4` 之后重跑 Linux 3.11/3.12/3.13 与 Windows 版本。

另外，S13 文档提交按计划更新了 F 的转发监听/恢复段和 N，并额外修正了 S 中旧的 relay listener fallback 句子：S13 已使 Server relay-upload listener 使用真实手动借用，旧句子不再准确，新句子指向 F 的转发规则；G 未在 S13 文档清单内，保持原通用表述。

第一轮 CI 原结果包括 Linux 1274 passed/1 skipped/1 failed、Windows 1272 passed/3 skipped/1 failed；第二轮 Linux 3.11/3.12 各为 1294 passed/1 skipped/1 failed，Windows 为 1292 passed/3 skipped/1 failed；第三轮 Windows 为 1292 passed/3 skipped/1 failed。当前本地环境无法复跑这些平台；必须重新触发平台 CI，不能把本报告的本地结果当作平台 CI 已绿。

## 6. 证据边界、未覆盖与风险

- **平台**：本地结果为 Linux x86_64、Python 3.14.4。GitHub Actions 的 Linux Python 3.11/3.12/3.13 和 Windows 失败已在测试隔离提交中修正，但修正后的平台 CI 仍需在 `041fdb4` 后重新触发；Windows 原生行为未在本地执行。
- **Server 模式**：V1 的构造/登记测试参数化线程与 asyncio；V2 覆盖 asyncio 的 Server 生命周期、运行中全特权、控制响应和并发。M 的 S01–S13 端口专项（等待者、试绑竞争、各扩展/文件/转发的真实入口抢占）主要在 thread Server 上执行，未逐项在 asyncio 模式重复相同断言。
- **并发与跨进程**：没有升级跨进程锁文件协议；不提供进程异常终止后的锁恢复。多个实例顺序登记/避让有覆盖，但不声明真正的跨进程同时抢锁。
- **明确不在本项范围**：Client 的显式固定端口终态路径、B2、B3、B4 的双端复验、R6 的单笔匹配错误取消仍按原计划另行处理。继承的 Client 行为不变。
- **Client 端口登记残留风险**：第二轮 Linux 3.12 的 `clients_port_info.log` 空文件失败，按 B1.1 范围未修改 Client 行为；测试已避免让多个 Client 持手动范围并共享该登记。若真实多 Client 并发路径仍存在相同的 Client registry 竞争，应作为独立 Client/B1 问题另行处理。
- **S13 目标离场**：新增的“部分目标退出”用例覆盖目标在转发前已断开并被跳过；转发中途目标异常和路由恢复由 V4/V5 的既有回归覆盖，没有新增 S13 中途目标退出专项用例。
- **平台 CI**：最终运行、人工确认和必要的合并前规则/证据复查尚未完成；本报告不声明人工总验收或合并前闸门已通过。
- **未运行全仓 pytest**：本轮按计划重新运行 V1–V5 和 M；三轮平台失败均已定位并修正，修正后的全仓 CI 需远端重新触发。

## 7. 人工闸门

- 未推送、未合并、未修改 CI 或依赖。
- 建议下一步：在 `041fdb4` 之后重跑 GitHub Actions 的 Linux 3.11/3.12/3.13 与 Windows 全仓测试；人工审阅本报告与平台边界；按仓库合并前流程完成规则沉淀和最终确认。
- 本报告是收口材料，不替代人工总验收，也不替未运行的平台结果背书。
