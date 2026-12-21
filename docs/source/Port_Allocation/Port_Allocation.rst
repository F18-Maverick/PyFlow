TCP Port Allocation Mechanism
==============================

This document describes the port allocation subsystem
implemented in both the
``TCP_Server_Base`` and ``TCP_Client_Base`` classes. The
port allocation
mechanism provides a unified interface for obtaining
ephemeral ports, supporting
both **automatic** (OS‑assigned) and **manual**
(range‑based) allocation modes.

File transfers and temporary connections use these ports. Manual allocation
records the ranges chosen by instances sharing the same local registry.

For a high‑level overview of the server and client
classes, please refer to
:doc:`../Network_APIs/TCP_Server_APIs` and :doc:`../Network_APIs/TCP_Client_APIs`.

.. _port-allocation-overview:

Overview
--------

The port allocation API consists of two core methods:

- ``palloc()`` – obtain an available port.
- ``pfree(port)`` – release a previously allocated port.

The behaviour of these methods depends on the value of the
``is_hand_alloc_port`` flag:

- **Automatic mode** (``is_hand_alloc_port`` false, the
  server default): ``palloc()``
  returns ``0``. When used in a socket ``bind()`` call,
  the operating system
  automatically assigns a free ephemeral port.
  ``pfree(0)`` does nothing.
- **Manual mode** (``is_hand_alloc_port`` true): Ports
  are drawn from a
  configurable numeric range. The caller must eventually
  release each allocated
  port with ``pfree()``.

``TCP_Server_Base`` takes the flag as a constructor
argument (``is_hand_alloc_port=False`` by default).
``TCP_Client_Base`` has no such argument: its
``is_hand_alloc_port`` attribute starts as ``None``
(policy not yet known) on every control connection. The first valid
announcement selects the mode; see :ref:`client-range-configuration`.

Automatic mode is strongly recommended for most
applications because it avoids
port conflicts and simplifies code. Manual mode is
provided for environments
where port ranges must be strictly controlled (e.g.,
firewalls, testing, or
multiple processes sharing the same host).

.. _manual-allocation-range:

Manual Allocation Range
-----------------------

When manual mode is enabled, the allocatable port range is
determined by three values. The server sets them at initialisation;
the client receives the range count for each control connection:

- ``port`` – the local range base in the formulas below (e.g., 65432).
  On a manual server this is the preferred base from the constructor;
  the final ``self.port`` may be moved above recorded ranges and to the
  local unprivileged floor before registration. A configured privileged
  main port may remain when recorded-range avoidance did not move it and
  its range already has an unprivileged data candidate.
  A client prefers the server's port as its base, but can register its
  range elsewhere without changing the remote ``client.port``.
- ``port_add_step`` – the step size for
  incrementing/decrementing ports. It must be positive on a manual client.
- ``port_range_num`` – the total number of steps to scan
  in each direction.

From these, the minimum and maximum allocatable ports are
calculated as:

- ``min_port = port - port_add_step * port_range_num``
- ``max_port = port + 1 + port_add_step *
  port_range_num``

For example, with ``port=65432``, ``port_add_step=1``,
``port_range_num=100``,
the allocatable ports range from ``65432 - 100 = 65332``
up to
``65432 + 1 + 100 = 65533``.

For a manual server, ``max_clients`` must satisfy
``0 < max_clients <= port_range_num`` and ``port_add_step`` must be
positive. The complete interval from ``min_port`` to ``max_port`` must
stay within ``1..65535``; both endpoints are allowed. The server checks
the configured range and again the range it will record after moving
its base to avoid a recorded range. An invalid configuration raises
``ValueError`` during initialisation: the range is not truncated, the
server does not fall back to automatic mode, and it does not write a new
registration or leave its lock file behind. Existing valid registrations
are not rewritten. Automatic mode is not subject to these checks.

At manual startup, after recorded-range avoidance and the complete-range
check, automatic migration moves the main port to the local unprivileged
floor while keeping the step size and step count. The resulting range may
include privileged data candidates; ``palloc()`` skips them. A user-configured
privileged main port is kept only when recorded-range avoidance did not move
it and the configured range already has an unprivileged data candidate; this
exception does not apply to automatically chosen bases. For example, with a
floor of 1024, preferred port 800, step 1 and two range steps, the main port
becomes 1024, the range is 1022–1027, and only 1026, 1027 and 1025 can be
borrowed. If no complete compliant range is free, the constructor waits,
releasing the registry lock between checks; it records no partial range and
opens no listener while waiting. The final base is ``self.port``, not the
constructor argument. An invalid configuration or an ordinary avoidance
result outside ``1..65535`` still raises ``ValueError``; waiting for a
compliant range is not a configuration error.

Two independent allocation “directions” are maintained. On the server:

- **Additive allocation** – the cursor starts at ``port+1``
  and is advanced by ``port_add_step`` *before* the port is
  handed out, so the first additive port actually returned
  is ``port + 1 + port_add_step`` (``port+2`` with the
  default step). Forward steps and the fallback scan skip
  ports already in the shared loan table. When the cursor
  would pass ``max_port``, the fallback scan walks
  ``port+1`` upward to ``max_port`` inclusive, stepping by
  ``port_add_step``, and returns the first free candidate.
- **Subtractive allocation** – starts from ``port`` and
  moves downward by
  ``port_add_step`` each time (first returned port:
  ``port - port_add_step``). Its fallback scan starts at
  ``port - port_add_step`` and walks down to ``min_port``
  inclusive, skipping lent ports. The main ``port`` itself
  is never lent.

On the server, both directions share one loan table and one condition.
An allocation in one direction and a return or allocation in the other
therefore see the same loans, and a valid return wakes waiting callers.

.. _palloc-behaviour:

palloc() Behaviour in Manual Mode
---------------------------------

When ``palloc()`` is called in manual mode, it first tries
additive allocation. If additive allocation selects a candidate, the server
trial-binds it before lending it. Otherwise,
it tries subtractive allocation. If neither direction yields a candidate
that can be lent (all nonprivileged candidates are lent or temporarily
occupied), the server waits on its instance condition and retries after
0.1 seconds; a valid return notifies the waiting callers.
Only the exhausted round pays that wait; a
successful ``palloc()`` returns straight away.
On a client with a registered range, returning a port wakes waiting callers;
external holders do not signal the client, so it also rechecks after 0.1 seconds.
This is a retry interval, not a timeout for the borrow.

In automatic mode ``palloc()`` returns ``0`` without waiting for a port.
Check for client cancellation with ``port is None``: zero is a valid bind argument.

On the server, additive allocation works as follows:

- If the next additive step would exceed the maximum
  allowed value, the
  allocator scans all remaining ports in the additive
  direction (starting from
  ``port+1``, stepping by ``port_add_step``, through
  ``max_port`` inclusive). It takes the first port that is not
  already in the shared loan table and is not below the local
  privilege floor as the candidate for the trial bind. If none is
  found, additive selection fails.
- Otherwise, the additive pointer is advanced by
  ``port_add_step``. If the new candidate is already in
  the shared loan table or below the local privilege floor, it is
  skipped and the full-range scan above runs; otherwise it becomes
  the candidate for the trial bind. It is added to the loan table
  only after the trial bind and recheck below succeed.

Subtractive allocation works symmetrically, scanning
downward from ``port - port_add_step`` through ``min_port``
inclusive. It skips lent ports and ports below the local privilege
floor. The main ``port`` is reserved and is not a candidate.

The server trial-binds the selected candidate on ``self.host`` while the
loan condition is released, using the same exclusive local-binding rules
as the client and without address reuse. A bind conflict skips that
candidate for this call. After a successful probe the server reacquires
the condition and rechecks that the instance is still running, the current
privilege floor and that the number is still unloaned before recording
the loan; the probe socket then closes. The call waits in the same
registered range when every nonprivileged candidate is lent or occupied;
it does not move the main port for temporary occupancy and does not raise
``PermissionError`` for it. If every data candidate is privileged while
the server is running, the borrow raises ``PermissionError``. The
registration, existing loans, main listener and existing connections stay
intact; every later borrow rechecks the floor, so restoring it lets the
same instance borrow again without restart or reconnect. Bare ``palloc()``
returns only the number, and the caller remains responsible for the actual
bind and for returning the loan; the probe is not a reservation.

The client uses the same starting cursors, candidate order, step size and
inclusive boundary fallback relative to its local base. It skips ports
already lent and ports privileged on the local address, and tries a
``bind()`` on ``client_host`` before lending a candidate. The probe closes;
it does not reserve the port for the caller's socket.

If another socket takes the port after the probe, a built-in client transfer
or temporary connection that borrowed it returns that loan and retries within
the same registration, never on port zero or on a replacement control session.
A client listener using a manual loan does not request ``SO_REUSEADDR``; on
Windows the manual bind requests ``SO_EXCLUSIVEADDRUSE``. Code that calls
``palloc()`` and binds its own socket must handle its own bind errors and
still return the loan. If a registered range later contains only privileged
ports, ``palloc()`` raises ``PermissionError`` and the client shuts down that
control session. A temporarily busy range does not cause a disconnect.

.. _pfree-behaviour:

pfree() Behaviour in Manual Mode
--------------------------------

On the server, when a port is released via ``pfree(port)``:

- The number is removed from the shared loan table.
- Only the cursor for the direction that lent it is adjusted;
  the other direction's cursor does not move. The returned
  number can be borrowed again in that direction.
- Waiting callers are notified.

Returning the main listening port, ``0``, a number outside the
range, a number that is not lent, or a number already returned
and not lent again is ignored; the loan table, both cursors and
the registration do not change. A returned number can be lent
again, so a second ``pfree`` with the old number after that is
caller misuse and can release the new loan.

On the client, returning an active loan adjusts only the cursor for that
direction. A port from a retired session goes back to its original registration,
even if the new session uses automatic mode. Close the socket and return each
concrete loan once on the same client. After the number is lent again, a second
``pfree`` with the old number could release someone else's loan.

.. _persistence-and-file-locks:

Persistence and File Locks (Manual Mode Only)
----------------------------------------------

When manual mode is enabled, the server or client must
remember allocated port
ranges across multiple instances to avoid conflicts. This
is achieved through
persistent log files stored in the ``.Flow/temp_info/``
directory.

- **Server**: ``server_port_info.log`` stores a list of
  dictionaries, each
  describing a server instance (server_id, host, port,
  min_port, max_port,
  is_running, pid) plus the ``started_at`` timestamp of
  the entry.
- **Client**: ``clients_port_info.log`` stores similar
  information for each registered client control session. Its ``port`` field
  records the local base, not necessarily the remote server port.

``is_running`` is written once, when the entry is created;
``pid`` is the process that owns the range and is what the
sweep actually checks: the next instance drops every entry
whose process no longer exists (a killed instance never
reaches normal range cleanup, so this is what reclaims its range).
A record written before ``pid`` existed falls back to the
old rule (``is_running=False`` is removed). Windows uses
``OpenProcess``/``WaitForSingleObject`` for the check; on
POSIX it is ``os.kill(pid, 0)``. When the state cannot be
determined the entry is kept — a stale range costs a few
ports, dropping a live one causes a conflict.

Before reading or writing these files, a lock file
(``server_port_lock.lock`` or
``client_port_lock.lock``) is used to prevent concurrent
access. The lock is
implemented by simply creating the file; the existence of
the file indicates
that another process is currently modifying the port
information, and the allocator waits for it to disappear.

The file carries no owner and no timestamp: an instance
that is killed while it holds the lock leaves it behind, and
later manual registrations can wait indefinitely for it. A waiting client
stops trying to register when its control session ends.
The allocator releases the lock in a ``finally`` block, so a
failed allocation does not leak it; only a hard kill between
the lock and the unlock does. After confirming no live allocator owns it,
delete the stale file to clear it; the lock and unlock helpers are not public APIs.

A manual server registers its range when the instance is created; a client
registers after accepting a numeric range announcement. Both use the persistent log:

- If the log file does not exist, a new list is created
  with the current
  instance as the first entry.
- If the log file exists, the list of previous instances
  is read. The server uses the previous ID + 1; the client uses one more
  than the largest remaining client ID, or zero if none remain.
- On the server, every live registration is checked, not just the last
  row. If the user‑supplied port falls into a band one full range around
  a live registration — from
  ``entry.min_port - port_add_step * port_range_num - 1`` (inclusive) up
  to ``entry.max_port + port_add_step * port_range_num + 1`` (exclusive)
  — it is moved above that band to the fixed value
  ``entry.max_port + port_add_step * port_range_num + 1``. This also
  avoids ranges that touch only at an endpoint. The final ``self.port``
  is used for the new record, the reserved-port list and both allocation
  cursors; the originally supplied port is not retained.
- The client checks all live client registrations for a complete gap, first
  at or above the preferred interval, then below it. It skips intervals whose
  stepped candidates are all privileged. If no interval fits, it waits without
  registering a partial range or reconnecting; the control reader stays responsive.
- Entries whose owning process is gone are removed first,
  so a range held by a killed instance is reclaimed here.
  The new instance’s information is then appended to the
  list and the list is written back. Its entry survives
  because its own process is alive. Normal cleanup removes the row when the
  server stops or the client session no longer owns the range; an entry from
  a killed instance is only kept if its pid was reused by an
  unrelated process before the next allocation.

Startup selection for a manual server also applies the privilege-floor rule:
automatic migration chooses a main port at or above the local unprivileged
floor, while a configured privileged main port may remain only when
recorded-range avoidance did not move it and its range already has an
unprivileged data candidate. It waits without the registry lock when no
complete compliant range is free. While waiting it adds no row and does not
rewrite the valid registrations already on disk. The row it eventually writes
uses the final ``self.port`` and range; invalid configuration or an
out-of-range avoidance result still raises ``ValueError`` instead of waiting.

Stopping a server is terminal for its manual range. A stop with no outstanding
loans removes its row; otherwise the row remains until the last outstanding loan
is returned, and the main listening-port reservation does not count as a loan.
A repeated stop cannot remove the row early or delete another instance's row.
A client registration belongs to the control socket that obtained it.
Disconnecting or replacing that socket stops new loans and removes its row
immediately **only if no ports are out**. If a second client then reuses the ID,
a late ``close()`` on the first client leaves the second client's row intact.
When no entries remain, the log file is deleted.

Repeating a range announcement does not replace the registration. A delayed
announcement from a retired socket cannot configure the new session.

Returning one port with ``pfree(port)`` is distinct from releasing the range.
An old row stays registered until its last port is returned. Meanwhile a new
session can register a different, non-overlapping range. Returning an old loan
does not release the new row. The ID-reuse guarantee applies to these releases in sequence;
it is not a guarantee of atomic allocation by simultaneous processes.

.. _client-range-configuration:

Client‑Side Range Configuration
-------------------------------

The client’s manual allocation mode is enabled not by a
constructor argument
directly, but by a **message from the server**. Each
accepted connection is greeted with a command:

``/client_alloc_port_range <each_client_port_range>``

where ``each_client_port_range = port_range_num //
max_clients``, and ``/client_alloc_port_range NO_LIMIT``
is sent instead when the server runs with
``is_hand_alloc_port=False``. The message goes only to the
connection that just joined; the range is fixed for the
server's lifetime.

The client's ``handle_server_command`` accepts the first valid notice on that connection:

- If the value is ``"NO_LIMIT"``, the client sets
  ``is_hand_alloc_port=False``
  (automatic mode).
- A positive integer sets ``is_hand_alloc_port=True`` and is kept in
  ``each_client_port_range``. Registration proceeds in the background using
  the server port as the **preferred** local base.
- Invalid notices (including a count of zero) do not select a policy. A
  duplicate does nothing; a conflicting later notice is logged and ignored.

This allows the server to control the port‑allocation
policy for all connected
clients uniformly. Until a valid notice arrives, a borrow waits; only an
explicit ``NO_LIMIT`` permits the client to return ``0``.

.. _api-definitions:

Public API Definitions
----------------------

### Server‑Side Port Allocation APIs

.. code-block:: python

    def palloc(self)
    def pfree(self, port)
    def create_bound_socket(self)

``palloc()`` returns an available port number. In automatic
mode it returns ``0``. In manual mode it returns a concrete
port from the configured range and never returns the main
listening port or a port already lent by this server. While
every candidate is lent it waits for a valid return, rechecking
after 0.1 seconds, with no fixed borrow timeout.

``pfree(port)`` releases a port previously obtained by
``palloc()``.
In automatic mode it does nothing. In manual mode a valid
return removes one loan and adjusts only the cursor for its
direction. Returning the main port, ``0``, an out-of-range
number, an unborrowed number or a number already returned is
ignored. Return each concrete loan once on the same server;
after the number is lent again, a second ``pfree`` with the
old number would release the new loan.

After the server stops, waiting and later ``palloc()`` calls return ``None`` in
both automatic and manual mode, and a stopped instance cannot restart.
Outstanding manual loans can still be returned with ``pfree(port)``; the last
valid return tries to remove the retained range registration. If that removal
fails with an I/O error, the return itself still takes effect, the error
propagates to the caller, and the original row remains. A later ``stop()``
retries the removal without requiring another ``pfree``. A failed ``stop()``
unregistration also propagates and leaves the row retryable; a successful retry
does not raise the stale error. Deletion still matches the original record
identity, and no background retry loop is started. A single control-connection
disconnect is not a stop.

The former additive ``file_palloc`` / ``file_pfree`` and subtractive
``spy_palloc`` / ``spy_pfree`` helpers are no longer public. Use ``palloc()``
and ``pfree(port)`` instead. The server registers and releases its range in
the persistent log itself (both operations are no-ops in automatic mode);
do not call ``alloc_port``, ``free_port``, ``hand_alloc_port`` or ``hand_free_port``.

**Creating a bound socket for an extension**

Prefer ``server.create_bound_socket()`` over a separate ``palloc()`` and bind.
The returned IPv4 TCP socket is already bound on ``server.host``, but it is not
listening or connected. In automatic mode the socket binds port ``0`` and the
OS chooses the port. In manual mode, if a port is taken before the actual bind,
that loan is returned and another port in the same registration is tried; setup
does not switch to port ``0``. Read the actual address with ``getsockname()``.

.. code-block:: python

    with server.create_bound_socket() as listener:
        listener.listen()
        port = listener.getsockname()[1]  # actual port to advertise to the peer
        # Accept connections on this listener.

    sock = server.create_bound_socket()
    try:
        sock.connect(peer_address)
        sock.sendall(data)
    finally:
        sock.close()

Both forms close the socket and, in manual mode, return its loan exactly once.
Do not call ``pfree()`` for that port, duplicate or transfer the socket's
descriptor, or pass its port to a low-level file-transfer method that creates a
second socket. Close any streams opened with ``sock.makefile()`` as well: they
can keep the socket open. A bound socket stays usable after a control connection
disconnects and is not closed by `stop()`; the holder closes it, and its manual
loan is returned when the socket and its last stream close. Creation raises
``RuntimeError`` if the server has stopped or stops during setup; a non-conflict bind error
cleans up the socket and loan and propagates the original error.

If you override ``palloc()`` to supply a fixed number from your own pool without
borrowing it from the server registry, PyFlow treats it as a fixed port. Your
extension remains responsible for returning it to that pool; the socket does not
return that number. A stopped server rejects ``create_bound_socket()`` before
this hook is called. The hook return and the pre-bind state are checked again;
if ``stop()`` wins before the actual bind, the current candidate is cleaned up
and creation raises ``RuntimeError`` without binding. A stop after the bind
still fails delivery, closes the socket and returns its real loan once.
Internal file, public-key, resume and relay operations also consume only a real
manual loan. If a fixed hook returns a number that is also held as an unrelated
real loan, built-in ``pfree()`` is not called and that unrelated loan remains.
When both ``palloc()`` and ``pfree()`` are overridden, the paired ``pfree()``
hook still receives the original fixed number. A custom ``pfree()`` that calls
the base implementation is responsible for not releasing an unrelated real
loan; an explicit caller port remains the caller's responsibility.

**Temporary listeners and their loans**

``server.create_temporary_server(handler, port=None, max_connections=1)``
reserves the listening port that its listener thread owns. Only an omitted or
``None`` port calls ``palloc()``: manual mode borrows a real loan and automatic
mode binds port ``0``. Explicit ``0`` and nonzero ports never borrow or return a
loan, even when the number is already borrowed by the caller; that caller
remains responsible for its own loan. The returned port is the actual listening
port, including an OS-assigned port and a replacement obtained by a manual
reborrow in the same registration.

A manually borrowed listener uses the exclusive local-binding rules (it does
not set ``SO_REUSEADDR``) and owns its loan until the listener thread closes
the socket and returns it exactly once on normal or abnormal exit. Socket
creation, bind, listen or thread-start failures close the socket and return the
loan still held. The listener is delivered only after its worker thread starts
and successful delivery is published under the same stop state used by
``stop()``, before ``create_temporary_server`` returns; the handler is not
called before publication. If ``stop()`` wins before publication, creation
raises ``RuntimeError``, the worker exits, and the socket and real loan are
cleaned up once. If publication wins, the listener remains with its holder even
if ``stop()`` runs before creation returns, and a later ``stop()`` does not
close it. Setting ``stop_event`` only requests exit: join the thread and verify
the port can be bound and the loan record before reusing the number. The holder
stops a delivered listener with the event. An explicit caller loan remains with
the caller when the listener exits. A cancelled borrow raises ``RuntimeError``;
a manual permission failure propagates from ``palloc``.

**Temporary outbound connections and their loans**

``server.create_temporary_client(server_host, server_port, bind_port=None, on_data=None)``
follows the instance policy only when ``bind_port`` is omitted or ``None``.
Manual mode calls ``palloc()`` and may wait for a usable range port; the actual
bind uses the exclusive rule and reborrows in the same registration if it loses
a race. Automatic mode calls ``palloc()``, receives port ``0`` and lets the OS
choose the port without a manual loan. Explicit ``0`` always asks the OS, even
in manual mode, and is the migration path for the old default outbound behavior.
Explicit nonzero ports bind exactly that number, do not call ``palloc()`` and
never reborrow, even when the number is already borrowed by the caller; the
caller remains responsible for that loan.

A successful manual borrow belongs to the returned socket and is returned
exactly once when the socket and its last ``makefile()`` stream close. EOF, a
receiver error, explicit close and ``stop_event`` close the socket; an open
stream can defer the return. Socket-creation, bind, connect and
receiver-thread-start failures close the socket and return the loan still held.
The receiver is delivered only after its worker thread starts and successful
delivery is published under the same stop state used by ``stop()``, before
``create_temporary_client`` returns; ``on_data`` is not called before
publication. If ``stop()`` wins before publication, creation raises
``RuntimeError``, the receiver exits, and the socket and real loan are cleaned
up once. If publication wins, the socket remains usable through a later
``stop()`` even if ``stop()`` runs before creation returns, and its holder
controls further reads, writes and the final close. The receiver thread closes
the socket on every exit, and ``stop_event`` only requests exit, so join the
thread and check the loan record before reusing the number. The actual source
port is the socket's ``getsockname()`` port. A manual socket rejects ``dup()``,
``detach()`` and, where available, ``share()``.

**File and public-key sends use the operation loan**

Built-in Server file, folder, multiple-file, public-key and resume sends borrow
their source port with the same instance policy. A real manual borrow binds the
transfer socket with the exclusive rule; when the actual bind loses a race,
that loan is returned and another port in the same registration is used, not an
OS-assigned port. The transfer proceeds with the actual source port, and the
current loan is returned when the send operation exits. Automatic mode and
fixed numbers returned by a custom ``palloc()`` hook keep their previous
direct-bind behavior. A fixed nonzero source port that is not a real manual
loan, including one passed to low-level ``file_transfer_mode``, retains the
original fallback to an OS-assigned source port on a local bind or connect
conflict. Receive and relay listeners keep their separate bind and
advertised-port rules.

### Client‑Side Port Allocation APIs

For extension socket I/O, prefer :ref:`client-create-bound-socket`: the client
binds the socket before handing it over. Closing it (explicitly or with
``with``) returns only its own manual loan. The numeric ``palloc()`` and
``pfree(port)`` interface remains available when the caller manages the loan.
Calling ``palloc()`` on a new client before its first connection raises
``RuntimeError``. On a live session it can wait for the announcement, the
manual range, or a free port. Do not make a blocking borrow on the control
reader: the reader must be free to process the announcement or disconnect.

Ordinary loss of that session cancels a pending borrow (``None``). If manual
range registration fails while the session is live, its waiting borrowers
instead receive the registration error, even if they wake after reconnect.
The failed connection is shut down; a new session does not inherit the error.
Automatic redial after a registration or privilege error still requires the
client's auto-reconnect loop to be enabled.

A submitted transfer borrows on the connection it was submitted on. An
independent thread started by a listener and calling ``palloc()`` directly
uses the connection current at the time of its call, not the listener's old session.

If you override ``palloc()`` to supply a fixed number from your own pool without
borrowing it from the client registry, PyFlow treats it as a fixed port. Your
extension remains responsible for returning it to that pool.

.. _port-allocation-api-summary:

Public API Summary
-------------------

All public port‑allocation related APIs are listed below.
For a complete list
of all public APIs, please see the respective server and
client documentation.

### TCP_Server_Base

- ``palloc`` / ``pfree``
- ``create_bound_socket()``

### TCP_Client_Base

- ``palloc`` / ``pfree``
- ``create_bound_socket()``

Note that the port counters differ between the two classes:
the server seeds ``all_allocated_ports_list`` with its own
port (``[self.port]``), the client starts from an empty list.
The subtractive fallback scan includes the base port itself,
so the client may borrow its local base if it is unprivileged and bindable;
the server never allocates its own listening port for itself.

See Also
--------

For more information about the TCP server and client base
classes, please refer
to:

- :doc:`../Network_APIs/TCP_Server_APIs`
- :doc:`../Network_APIs/TCP_Client_APIs`

For details on the file transfer mechanism that uses these
port allocation APIs,
see :doc:`../File_Transfer/File_Transfer`.
