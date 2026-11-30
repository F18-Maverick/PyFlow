# TCP control-session lifecycle: Server startup and shutdown

`TCP_Server_Base.stop()` can retire a listener during `bind()` or `listen()`. A stopped instance refuses `start_TCP_Server()` without opening a socket. If shutdown wins before startup publishes `running`, startup returns `False`; a normal shutdown after publication still returns `None`. Discarded transfer progress still prevents startup with `RuntimeError`.

In both threaded and asyncio modes, shutdown also covers the handoff from an accepted socket to its reader. A connection waiting for registration is closed rather than greeted or added to `clients` after shutdown. A new instance can listen on the same available address while the old startup caller unwinds. This does not change the external `stop()` wait for accepted custom handlers.

See the [Server API](../Network_APIs/TCP_Server_APIs.rst) for the caller contract. The [E2 report](../../plans/custom-executor-shutdown-report.md) records the earlier behavior; this change does not settle Client in-flight connect/close races.
