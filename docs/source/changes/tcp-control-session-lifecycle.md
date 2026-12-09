# TCP control-session lifecycle

## Server startup and shutdown (A1)

`TCP_Server_Base.stop()` can retire a listener during `bind()` or `listen()`. A stopped instance refuses `start_TCP_Server()` without opening a socket. If shutdown wins before startup publishes `running`, startup returns `False`; a normal shutdown after publication still returns `None`. Discarded transfer progress still prevents startup with `RuntimeError`.

### Modules and interactions

In `PyFlow/network_api/connect_tcp.py`, the shared configuration-lifecycle wrapper refuses terminal startup before reopening configuration bookkeeping. Inside `TCP_Server_Base`, `start_TCP_Server()` hands the listener to `stop()` before binding. The threaded and asyncio accept paths hand each socket to reader registration under the same lock that shutdown uses to take its cleanup snapshot. Socket shutdown and executor drain take place outside that lock. No other product module or wire message changed.

In both threaded and asyncio modes, shutdown also covers the handoff from an accepted socket to its reader. A connection waiting for registration is closed rather than greeted or added to `clients` after shutdown. A new instance can listen on the same available address while the old startup caller unwinds. This does not change the external `stop()` wait for accepted custom handlers.

See the [Server API](../Network_APIs/TCP_Server_APIs.rst) for the caller contract. The [E2 report](../../plans/custom-executor-shutdown-report.md) records the behavior before these fixes.

## Client connection attempts and retries (A2)

`TCP_Client_Base.connect()` in `PyFlow/network_api/connect_tcp.py` registers a candidate before `bind()` or `connect()`. Terminal `close()` can therefore close its socket without waiting for the application thread making the call. A request already sent to the OS may be accepted by the peer, but a losing candidate never becomes `client_socket`, starts a reader, or sends a mode announcement. If publication wins instead, shutdown retires the published socket and reader.

The reader and `connect()` coordinate mode negotiation with shutdown. EOF before the peer announces its mode is a terminal refusal, as are a mismatch and a missing announcement at timeout. If close wins the handoff after mode agreement, `connect()` returns `False` without starting key exchange or resume work. A delayed recovery worker cannot load progress for an already retired session. Successful connections still return `True`; discarding progress still prevents startup with `RuntimeError`.

The first dial is immediate. A refusal or timeout with `is_wait_server=True` gets one interruptible second between attempts. With waiting off, `connect()` makes no such retry; the auto-reconnect driver retains its own one-second interval. A fixed local port conflict allows one immediate attempt from an OS-assigned port on the same server, unless the client has closed. Loss of an established connection can still reconnect using the same executor.

See the [Client API](../Network_APIs/TCP_Client_APIs.rst). There is no change to the wire protocol, progress format, or port-range ownership model.

## Client port allocation (B1)

- **Allocation API (`f3a15be`).** On both endpoints, use `palloc()` and `pfree(port)` instead of the old directional helpers. Range registration and registry locks are managed by the library, not by extension code.
- **Cancelled borrows (`e22db00`).** A Client file transfer, resume, forward or public-key push that gets `None` instead of a local port does not bind, connect or return that number. A temporary outbound connection closes its pending socket and raises `RuntimeError`. Zero still requests an OS port.
- **Range ownership (`ce7d77e`).** On a new Client, `palloc()` before `connect()` raises `RuntimeError`. Each connection waits for its own first valid policy. In manual mode it may wait for an entire free range or a free port within it. On disconnect, outstanding loans keep their original range registered until the last return. Moving the local range does not change the remote server address.
- **Submitted transfers (`36d3d25`).** File and folder workers, forwarding, resumes and public-key transfers borrow on their originating control connection, not on whichever connection happens to be current when a worker runs.
- **Manual binds (`ade0d56`, audit pending).** The Client skips privileged or occupied candidates. If the actual bind loses a race after the probe, a built-in transfer or temporary connection returns the contested loan and borrows again in the original range; it does not bind port zero instead. Temporary helpers return only loans they took, on setup failure or when their socket closes. If a registered range becomes entirely privileged, its borrowers get `PermissionError` and the control session is shut down.
- **Registration failures (`c73c870`).** A waiting borrower receives its session's registration exception, for example a registry file I/O error. Ordinary cancellation still returns `None`; a new session does not inherit the error.
- **Independent callers (`c99bf2f`).** A listener that starts a separate thread for independent work no longer binds that thread's `palloc()` call to the listener's transfer session, even on Python builds that copy thread context by default.
- **Bound extension sockets.** Prefer `client.create_bound_socket()` when an extension needs to listen or connect. Use `with` or `close()` to return its manual loan. A separate `palloc()` still returns only a number: passing it to a low-level file transfer retains fixed-port fallback on a local port conflict.
- **Temporary listener port (Client and Server).** `create_temporary_server()` now returns the actual listening port as its first tuple item. Binding to `0` no longer returns `0`; peers can connect using the returned port. This does not change port borrowing or cleanup.
- **Failed range cleanup.** If an empty range cannot be unregistered during disconnect, the Client retains the registration for a later cleanup attempt. The failure does not replace the original port error or prevent the disconnect progress snapshot.
- **Temporary outbound streams.** A Client temporary outbound socket that borrowed a manual port now keeps it until the socket and its last `makefile()` stream close. Worker exit alone does not return the loan; descriptor transfer is unsupported for that socket.

See the [port allocation guide](../Port_Allocation/Port_Allocation.rst) and the [Client API](../Network_APIs/TCP_Client_APIs.rst).
