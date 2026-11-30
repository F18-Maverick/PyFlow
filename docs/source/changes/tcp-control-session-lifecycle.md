# TCP control-session lifecycle: Server startup and shutdown

`TCP_Server_Base.stop()` can retire a listener during `bind()` or `listen()`. A stopped instance refuses `start_TCP_Server()` without opening a socket. If shutdown wins before startup publishes `running`, startup returns `False`; a normal shutdown after publication still returns `None`. Discarded transfer progress still prevents startup with `RuntimeError`.

## Modules and interactions

In `PyFlow/network_api/connect_tcp.py`, the shared configuration-lifecycle wrapper refuses terminal startup before reopening configuration bookkeeping. Inside `TCP_Server_Base`, `start_TCP_Server()` hands the listener to `stop()` before binding. The threaded and asyncio accept paths hand each socket to reader registration under the same lock that shutdown uses to take its cleanup snapshot. Socket shutdown and executor drain take place outside that lock. No other product module or wire message changed.

In both threaded and asyncio modes, shutdown also covers the handoff from an accepted socket to its reader. A connection waiting for registration is closed rather than greeted or added to `clients` after shutdown. A new instance can listen on the same available address while the old startup caller unwinds. This does not change the external `stop()` wait for accepted custom handlers.

See the [Server API](../Network_APIs/TCP_Server_APIs.rst) for the caller contract. The [E2 report](../../plans/custom-executor-shutdown-report.md) records the earlier behavior; this change does not settle Client in-flight connect/close races.
