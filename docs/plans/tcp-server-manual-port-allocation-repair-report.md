# B1.1 Server 手动端口分配返修报告

报告日期：2026-12-17

基线：`b786334`；分支：`codex/b1-1-server-port-allocation`；当前 HEAD：`c2b1656`。本报告和对应的文档复查记录随后单独提交。

## 1. 结论与状态

- N1–N3 的测试修正、F1–F7 的产品修复、永久回归和用户文档均已完成并分别提交。F6 按批准计划无需用户文档更新；N1–N4 只改测试和证据。
- N4 已补三组独立测试提交：S08–S12 扩展/文件的抢占后全忙、放行、停止和权限组合；手动 Server 真实断开后的上传和下载续传；转发中继的同类组合。仍有本报告第 4 节列出的未覆盖组合，需人工确认是否接受。
- N5 的返修报告和文档复查记录已形成；平台 CI 未在最终 HEAD 复跑，PR 描述未更新，人工最终确认尚未取得。本报告不声明合并前闸门已经通过。
- 本地在最终 HEAD 上重跑：M 175、R 86、V1 94、V2 51、V3 45、V4 40、V5 9，全部 `exit 0`；Sphinx HTML 构建 exit 0，保留原有 2 条警告；`git diff --check b786334...HEAD` exit 0。
- 对比 `b786334`，Server/Client 公开方法数量仍为 41/41，公开方法名和参数签名无变化；没有修改 CI、依赖、覆盖率策略或线协议。
- 未推送、未合并，未修改分支保护规则。工作区中用户原有的未提交需求卡、审计报告和返修计划保持未改动。

## 2. 提交索引

| 项 | 产品提交 | 测试提交 | 文档提交 | 结构变更 |
|---|---|---|---|---|
| N1 | — | `e1e4b6b`（撤销断言弱化）、`9208dae` | — | 无 |
| N2 | — | `edd31c6` | — | 无 |
| N3 | — | `03022ab` | — | 无 |
| F1 | `4e3829f` | `42e239f` | `89eaccf` | 无 |
| F2a | `0da267f` | `f0d10bb` | `ea3a9d4` | 无 |
| F2b | `2b5fee0` | `fb7f9de` | `3282849` | 无 |
| F3a | `05e8505` | `0d98a91` | `301f32d` | 无 |
| F3b | `678c790` | `6235a67` | `242ff20` | 无 |
| F4 | `5fd69de` | `acccaf1` | `9ef95bd` | 无 |
| F5 | `0fb85d7` | `0c81e38` | `114e869` | 无 |
| F6 | `90ac002` | `bc8d284` | —（按计划无需） | 无 |
| F7 | `5818d55` | `f3ddf10` | `db92374` | 有（F7 批准范围内新增 Server 私有注销状态；未改共享执行器、Client 或公开签名） |
| N4 | — | `d98c753`、`b969937`、`c2b1656` | — | 无 |
| N5 | — | — | 本报告及文档复查记录随后提交 | 无 |

## 3. F1–F7 行为与永久回归

- **F1**：自动迁移后的主端口按非特权下界选择，保留显式特权主端口例外。回归覆盖 1024、1022–1027、1026/1027/1025、真实监听、等待和显式特权。
- **F2a/F2b**：临时监听和临时出站只在工作线程启动并成功发布后交付；停止先胜时清理候选并回滚，发布先胜时交付的扩展可在之后的停止中继续使用。时序回归覆盖线程启动前、启动后未发布、发布后未返回。
- **F3a/F3b**：停止后的已绑定工厂在自定义 `palloc` 钩子和实际绑定前被拒绝；发送重试和抢占重借在停止后不再发起新的绑定、连接或重借，真实借用归还一次。
- **F4**：内部公钥、收件、发件、续传和转发只归还本次真实借用；固定号钩子不调用内置 `pfree`，配对自定义 `pfree` 仍收到原号。
- **F5**：低层收件监听建立异常关闭本次监听并恢复传播；内置收件入口在边界记录并保留借还清理，固定端口冲突仍可回退。
- **F6**：公钥推送的底层发送结果向上传递，显式失败不再报告成功；控制连接、握手和推送中标志在失败后按既有路径清理。
- **F7**：注销失败不提前标记完成，真实归还和错误传播保留；后续 `stop()` 可重试注销，成功重试不重抛旧错误，并发末次归还和重复停止不重复删除原登记。

主要永久回归入口包括：
`test_bound_socket_reborrow_waits_when_all_ports_are_busy`、F3a/F3b 停止用例、五个 `*_fixed_hook_keeps_unrelated_real_loan`、`test_low_level_receive_propagates_*`、`test_crypto_push_returns_false_when_transfer_fails`/`test_crypto_push_reports_failure_after_borrow`，以及 F7 的 pfree/stop 重试和并发停止用例。

## 4. N4 组合回归与未覆盖项

新增测试：

- `test_temporary_server_reborrow_waits_when_all_ports_are_busy`
- `test_temporary_client_reborrow_waits_when_all_ports_are_busy`
- `test_file_send_reborrow_waits_when_all_ports_are_busy`
- `test_file_receive_reborrow_waits_when_all_ports_are_busy`
- `test_forward_relay_reborrow_waits_when_all_ports_are_busy`
- `test_manual_server_upload_resumes_after_a_reconnect`
- `test_manual_server_download_resumes_after_reconnect`

它们与既有的已绑定 socket 组合、文件/转发抢占成功用例和手动一对多目标离场用例一起，验证了线程模式下各入口在首号被抢占后，原段全忙时释放候选、停止和变为全特权的结果，并记录实际端口、公告/对端源端口、借用归还、文件字节和线程退出。

仍需人工确认的未覆盖项：

1. **asyncio Server 组合**：新增矩阵在 thread Server 上执行，没有把 S08–S13 的每个组合逐项在 asyncio 模式下重复。V2 既有 asyncio 生命周期、运行中全特权和控制存活用例仍然通过。
2. **手动加密与别名/通配续传**：新增手动 Server 真实断开续传使用明文和回环地址。手动 Server 与加密、`localhost` 别名或通配绑定同时发生的真实断开续传没有新增专项；既有加密、别名和通配续传是自动 Server 或预置进度兼容用例。
3. **双端真实分配链与转发目标中途离场**：新增转发组合仍沿用测试夹具向 Client 宣告 `NO_LIMIT`，没有构造双端都不被夹具简化的分配链。既有 `test_forward_relay_manual_one_to_many_skips_departed_target` 覆盖目标在转发前已离开；转发中途目标退出的手动专项未新增，R 的转发恢复/目标独立用例运行在自动 Server 上。
4. **最终 ACK 的显式观测**：新增手动续传用例核对原 FID、续传偏移、完整字节、进度清理和借还，但没有增加最终 ACK 帧的独立观测；既有 R 最终 ACK 用例提供其他路径的对照。
5. **平台 CI**：最终 HEAD 只在本地 Linux x86_64、Python 3.14t 上运行；Linux/Windows 其他 Python 版本的远端 CI 未复跑。

以上未覆盖项不改变已通过的 F1–F7 行为和 N4 已补组合的结论；N4 和 N5 是否闭合需要人工审查确认。

## 5. 文档与结构变更复查

- F1–F5、F7 的文档提交分别更新了对应 P docstring、G/S/D、变更记录 C 及相关 G/S/D 同名 `.po` 翻译；F6 按批准计划没有用户文档变更。
- 文档复查记录见 [文档复查记录](../docs/tcp-server-manual-port-allocation-repair-doc-review.md)。其中记录了清单闭合、归因、解释性、一致性和文风检查，并列出 API 自动生成本地化文件不在本次批准清单的范围限制。
- 仅 F7 声明了结构变更：新增 Server 私有注销状态字段并协调既有清理分支；F1–F6 和 N4 未改变公开接口、共享执行器、Client、CI 或依赖。
- 新增 N4 回归和既有路径枚举可作为本次规则沉淀；未另外新增规则文件。

## 6. 人工闸门

- 尚未取得的确认：N4 第 4 节未覆盖组合的接受结论、N5 人工最终确认、PR 描述更新、平台 CI 复跑结果。
- 未执行：推送、合并、修改分支保护、修改 CI 或依赖。
- 建议下一步：人工核对本报告、N4 未覆盖项和文档复查记录；决定是否补测后再关闭 N4/N5；在最终提交上复跑平台 CI 并完成人工最终确认。
