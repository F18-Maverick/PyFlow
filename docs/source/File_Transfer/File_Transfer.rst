TCP File Transfer Mechanism
===========================

This document describes the file transfer subsystem
implemented in both the
``TCP_Server_Base`` and ``TCP_Client_Base`` classes. The
file transfer mechanism
allows sending and receiving single files, folders,
multiple files, and multiple
folders between a server and its connected clients. It
also supports
server-initiated transfers from the server console.

The design follows a **two-phase handshake** pattern:

1. A transfer command is exchanged over the main
   control connection.
2. A separate TCP connection is established on a
   dynamically allocated port to
   transfer the actual file data (metadata + payload).

All file transfers use **stream-oriented reading/writing**
with a configurable chunk size
(``file_transfer_chunk_len``, 65536 bytes by default, in both directions) to avoid
blocking and to handle large
files efficiently.

*Note: For a high-level overview of the server and client
classes, please refer to
:doc:`TCP_Server_APIs` and :doc:`TCP_Client_APIs`.*

.. _file-transfer-protocol:

File Transfer Protocol
----------------------

The protocol is symmetric: the same low-level exchange is
used regardless of
whether the server sends to a client or the client sends
to the server. The
**initiator** of the transfer (the side that sends the
command) also acts as the
**sender** of the file data; the other side acts as the
**receiver**.

The low-level wire markers are stored in
``PyFlow/network_api/decode_command_table.json``, which each
instance reads in its constructor and exposes both as
``command_decode_table`` and as individual attributes. The
attributes used by the transfer loop are:

- ``server_start_file_transfer_sign`` — from
  ``file_send_server_start_file_transfer``
  (``/FILE_SEND_SERVER_START_FILE_TRANSFER``), sent by the
  receiver to the sender,
  indicating that the receiver is ready.
- ``send_file_header_sign`` / ``send_file_data_sign`` — from
  ``file_send_server_header`` / ``file_send_server_data``; both
  attributes are set but not referenced by the transfer loop.
- ``server_received_file_header_sign`` /
  ``server_received_file_data_sign`` — from
  ``file_receive_client_header`` / ``file_receive_client_data``;
  the header one is sent by the
  receiver after it has
  successfully read the filename and file size, the data one after the complete
  file has been written to disk.
- ``error_sign`` — from ``file_send_receive_error`` (``/FER``),
  sent by either side when an error
  occurs, causing the
  transfer socket to be closed.

Transfer signs are newline-terminated protocol lines, including the relay's
upstream final ACK. A socket read is not a message boundary: both senders
consume complete signs and buffer an unterminated tail for the next read.
Thus a header sign and final ACK sharing a read, or a sign split across reads,
have the same meaning as separately received lines. EOF does not discard an
already parsed ACK, and an unterminated sign is not a completion ACK. This
applies to plaintext and decrypted transfer bytes without changing ACK timing,
timeouts or the receiver's close behavior.

Each direct sender caps the combined **unscanned wire-byte quota** (queued
line lengths before stripping/decoding, plus the partial tail) at 64 KiB.
Every complete line is checked on receipt. When the quota reaches the limit,
all complete queued lines are scanned, recognized start/ACK/error results are
latched under the queue lock, and the scanned prefix is deleted as one batch;
parsing then continues. Reaching the aggregate quota is not itself a transfer
error, even when one read contains many batches of short lines. If adding one
complete line would cross the limit, the current complete batch is scanned
first. A single line, including its terminating newline, must fit within 64
KiB; an unterminated line that reaches the limit is rejected because its
boundary cannot yet be recovered. Unknown and header lines leave no permanent
history. The sender scans pending records before deciding that a closed data
connection failed. File payload bytes do not use this parser and are not
limited to 64 KiB. Python object overhead, socket receive data and encrypted-
frame buffers are separate from this wire-byte quota.

Relay target start/ACK waits retain their existing byte-marker matching and
deadline. They scan at most 64 KiB per window, then retain only the suffix
needed to match a marker split across reads: 36 bytes for the default start
marker, 24 for the default final ACK. An error marker still takes precedence
over a target marker in the same read; scanning windows does not restart the
timeout. The upstream final ACK remains a newline-terminated protocol line.

The remaining keys of the table cover the other three
direction/phase combinations. Protocol control lines not
listed here (``/server_file_transfer_port <port> <fid> <stamp>``,
``/client_alloc_port_range``, ``/pause_trans``, ``/start_trans``,
``/forward_item``, FID-scoped ``/forward_error`` and ``/crypto_*``)
are hardcoded in ``connect_tcp.py``.

Temporary Listener Correlation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

All ordinary file/folder, public-key, relay-target and relay-upload listeners
use one handshake. The sender registers the actual control socket and sender-owned
FID before sending the command. ``/file`` and ``/file_folder`` retain their
fields and trailing FID; public-key requests use ``/crypto_pub_key <fid>``.
The listener replies with exactly four tokens:
``/server_file_transfer_port <port> <fid> <stamp>``.

The Server's native relay-upload listener uses the forwarding relay's real
manual loan when one is available. The listener binds with the loan's exclusive
rule and, if the actual bind loses a race, returns that loan and reborrows in
the same registration instead of using port ``0``; the four-token reply
advertises the actual listening port. Automatic mode and fixed numbers returned
by a custom or replacement ``palloc`` hook keep the previous fallback. For a
fixed number that is not a real manual loan, internal cleanup notifies an
overridden ``pfree`` hook with the original number but does not call the
built-in ledger, so an unrelated real loan with that number is preserved; a
custom ``pfree`` that calls the base implementation is responsible for avoiding
such a release. The downstream target connections, the forwarded target/FID
mapping and the forwarding protocol are unchanged.

Dispatch matches the actual control socket and FID, not an address alone. Each
relay target has an independent registration. The relay source allocates its
upstream FID and sends ``/forward_item <kind> fid=<upstream_fid> [resume=<offset>]
<fields>``; the Server preserves it and allocates a separate child FID per target.
Every retry includes ``resume=<offset>``, including ``resume=0``, and reuses the
route and child IDs. An upstream collision with an existing route, receive
record or target-scoped live transfer/pause identity is rejected without
replacing existing state. Forward failures use ``/forward_error <fid> <reason>``.

Each negotiation has one terminal control reply, either a port and stamp or an
error. Late, duplicate and mismatched replies are discarded, not cached. If a
sent request times out or is cancelled without a terminal reply, its FID remains
unresolved and cannot be retried on that control session; other FIDs and commands
continue. Natural disconnect clears that session's waiters, unresolved marks,
pending listeners and data sockets; reconnect can resume using the same stable
FID. Data or ACK failure does not disconnect a healthy control connection. There
is no forwarding-upload FIFO or shared error slot. Data framing, public-key
plaintext bytes, ACKs and five-item progress rows are unchanged.

### Metadata Exchange

The sender performs the following steps after the
dedicated file-transfer socket
is connected:

- Wait for the receiver's start signal
  (``server_start_file_transfer_sign``)
  with a 10-second timeout.
- Send the filename length as a 4-byte unsigned integer
  (big-endian).
- Send the filename encoded in UTF-8.
- Send the file size as an 8-byte unsigned integer
  (big-endian).
- Send the file content in ``file_transfer_chunk_len``-byte chunks
  (65536 by default) until EOF.
- Wait for the completion acknowledgement
  (``server_received_file_data_sign``) with a dynamic
  timeout (base 30 seconds
  plus 10 seconds per 100 MiB).

The receiver performs the complementary steps:

- Send the start signal.
- Read the 4-byte length, then the filename, then the
  8-byte size.
- Acknowledge the header with
  ``server_received_file_header_sign``.
- Receive the file data in chunks and write to disk.
- Acknowledge completion with
  ``server_received_file_data_sign``.

Any error during the exchange causes the failing side to
send ``error_sign``,
and both sides close the transfer socket. The main control
connection remains
unaffected.

.. _client-initiated-flow:

Client-Initiated Transfer (Client → Server)
--------------------------------------------

When the user types a file-related command in the client's
interactive console,
the call chain proceeds as follows.

### Console Input Handling

In ``TCP_Client_Base.interactive_mode()``, user input is
read line by line.
Commands starting with ``/file``, ``/multiple_file``,
``/file_folder``, or
``/multiple_file_folder`` are recognised. For each such
command, the client
calls the corresponding entry point described below.

### Entry Points

The console dispatches to these methods:

- ``file_transfer_client_recv_client_start_thread(message,
  file_folder_abspath=None)`` for ``/file`` — this one does spawn a
  daemon thread that runs the worker function.
- ``folder_file_transfer_client_recv_client_start(message)``
- ``multiple_file_transfer_client_recv_client_start(message)``
- ``multiple_folder_file_transfer_client_recv_client_start(message)``

The last three run synchronously on the console thread; they walk the
tree or the file list and spawn one worker thread per file themselves, so the
console keeps reading input while the transfers run. Every worker holds
``file_semaphore`` for the whole transfer, so at most ``max_thread_num`` of
them run at once.

### Worker Function (Client Side)

The core worker function for a single file is
``file_transfer_client_recv_client_start(message,
file_folder_abspath=None)``.
Its logic is as follows:

1. Allocate a unique client ID using the lock
   ``file_client_id_lock``.
2. Register the actual server control socket and expected FID, then send the
   command with its trailing ID (for example, ``/file mydoc.txt 42``) using
   ``send_message()``.
3. Wait (up to 20 seconds) for
   ``/server_file_transfer_port <port> <fid> <stamp>``. Only the matching
   control socket and FID can deliver the port and stamp; there is no port cache.
4. Obtain a local port for the outgoing file transfer socket by calling
   ``palloc()`` on the session that submitted the transfer. If it returns
   ``None``, cancel without connecting or returning a port; ``0`` is a valid OS bind.
5. Call the low-level send function
   ``file_transfer_mode(filename, server_host,
   server_port, client_port)``.

For folder transfers, the worker function
``folder_file_transfer_client_recv_client_start(message)``
walks the
directory tree on the console thread. Only directories that hold a file,
directly or below them, are announced to the receiver with a
``/file_folder <relative_path>`` command; a directory with no file in its
subtree is never created on the far side. For each file, it starts a daemon
thread that holds
``file_semaphore`` around the actual transfer, with a
command of the form
``/file_folder <relative_path> <file_name>``, so the number of concurrent
file transfers is
limited to ``max_thread_num``.

``multiple_file_transfer_client_recv_client_start`` loops over the given
files and starts one worker thread per file, each holding ``file_semaphore``
around its own transfer, so the concurrent transfers are capped by
``max_thread_num`` on that path too.

### Server-Side Handler (Receiving)

When the server receives an extended command like
``/file mydoc.txt 42`` on the
main control connection, ``handle_command`` detects it and
calls:

- ``file_transfer_server_recv_server_start_thread(client_id,
  client_socket, command)``

The server then:

1. Creates a new thread via
   ``file_transfer_server_recv_server_start(client_id,
   client_socket, command,
   new_save_path=None, file_name=None)``.
2. Obtains a transfer-port candidate through the configured allocation
   policy. Automatic mode uses ``palloc()`` returning ``0`` and lets the OS
   choose. A real manual borrow supplies the operation's loan.
3. Calls ``file_transfer_mode_recv(host, port,
   client_socket, client_id,
   new_save_path, file_name, command)``.
4. This low-level receive function binds and listens on the actual port. In
   manual mode it binds with the loan's exclusive rule; an actual bind
   conflict returns that loan and reborrows in the same registration instead
   of using port ``0``. It sends the actual listener port back to the client
   (as ``/server_file_transfer_port <port> <fid> <stamp>``), accepts the client's
   connection, and performs the protocol steps
   described in
   :ref:`file-transfer-protocol`. The received file is saved under
   ``received_files/`` (or a subdirectory if a folder
   transfer was requested).
5. When listening ends, the listener socket closes and returns the current
   loan; the accepted data socket and its body thread do not own that loan.
   Request validation, port announcement, accept and body-thread handoff failures
   close the listener and return the loan, and a failed body-thread handoff also
   releases the receive record. Automatic mode and fixed numbers keep the
   previous listener fallback, including binding port ``0`` and advertising the
   port from ``getsockname()``. On an unexpected low-level listener setup error,
   ``file_transfer_mode_recv`` closes its socket and propagates the original
   exception to a direct caller; the built-in receive entry catches it at its
   boundary after that cleanup and still returns the loan. Explicit cancellation
   and invalid-request exits remain returns.

.. _server-initiated-flow:

Server-Initiated Transfer (Server → Client)
--------------------------------------------

When the server administrator types a command in the
server console, for example
``/file /path/to/file.txt (127.0.0.1,54321)``, the console
input thread
(``console_input``) parses the command and calls the
appropriate server-side
file transfer API.

The recommended entry points for server-to-client
transfers are:

- ``file_transfer_server_recv_client_start_thread(message,
  file_folder_abspath=None)``
  for a single file.
- ``folder_file_transfer_server_recv_client_start(message)``
  for a folder.
- ``multiple_file_multiple_client_transfer_server_recv_client_start(message)``
  for multiple files to multiple clients.
- ``diff_multiple_file_diff_multiple_client_transfer_server_recv_client_start(message)``
  for different file lists to different clients.

The worker function
``file_transfer_server_recv_client_start(message,
file_folder_abspath=None)``
performs the following steps:

1. Extract the target client address from the last part
   of the command (e.g.,
   ``(127.0.0.1,54321)``) using ``ast.literal_eval()``.
   Obtain the client's
   socket from ``self.clients``.
2. Allocate a unique FID, register it against the actual client control socket,
   then send the extended command with the trailing FID.
3. Allocate a local port with ``palloc()``.
4. Wait for ``/server_file_transfer_port <port> <fid> <stamp>``. The message
   handler matches the actual control socket and FID without caching unmatched replies.
5. Call ``file_transfer_mode(filename, client_host,
   client_port, local_port)``
   to send the file.

On the client side, when it receives a command like
``/file /path/to/file.txt (127.0.0.1,54321) 42``,
``handle_server_command`` calls
``file_transfer_client_recv_server_start_thread(client_id,
client_socket, command)``.
This starts a receiver thread analogous to the server's
receiver for
client-initiated transfers: it borrows a port on the session that received
the command. If that borrow is cancelled, it opens no listener. Otherwise,
``file_transfer_mode_recv`` binds and listens, replies with the actual port in
``/server_file_transfer_port <port> <fid> <stamp>``, and receives and saves the file.

.. _folder-transfer-mechanism:

Folder Transfer Mechanism (Detailed)
-------------------------------------

Transferring a folder is implemented as a **recursive
walk** that sends separate
commands for subdirectories and files. The logic is
symmetric on both client and
server.

### Creating Directories

For a directory that needs to be created on the receiver
side, the sender sends
a command of the form:

``/file_folder <relative_path>``

The receiver's handler for this command (in either
``file_folder_transfer_server_recv_server_start_thread``
or
``file_folder_transfer_client_recv_server_start_thread``)
creates the
corresponding directory under the base receive directory
(``received_files/`` for the server, the same directory
for the client). A command with no client id carries no data: the directory
is created on the control line itself and no transfer leg is opened. The
optional destination directory (``/file_folder <relative_path> <dest>``)
is resolved by the same ``_receive_dir_for`` used by the file legs, so a
created directory and the files landing under it always agree. The
relative path uses forward slashes to be
platform-independent.

### Sending Files Inside a Folder

For each file, the sender sends a command of the form:

``/file_folder <relative_path> <file_name>``

The receiver treats this as a file transfer request. The
second argument
(``file_name``) is used as the final filename, and the
relative path determines
the subdirectory under the base receive directory. The
actual file data is
transferred using the same single-file protocol (via
``file_transfer_client_recv_client_start`` or
``file_transfer_server_recv_client_start``, depending on
direction).

### Concurrency Control for Folders

Because a folder can contain many files, the sender uses a
semaphore
(``file_semaphore``) to limit the number of concurrently
active file transfers.
The semaphore is acquired before starting each file
transfer and released in a
``finally`` block. The maximum concurrency is set by
``max_thread_num`` on the
client and ``max_file_transfer_thread_num`` on the server.

.. _custom-destination-directory:

Custom Destination Directory
----------------------------

Every transfer family accepts an optional trailing
``destination_file_path``
argument that replaces the receiver's default save
directory (``received_files/``
or the configured ``file_transfer_dir``). When it is
omitted, the transfer goes
to the default location exactly as before.

The destination is **always the last argument** of the
command and names a
*directory* on the receiving machine: the received file
keeps its own name
(``<destination>/<filename>``), and a transferred folder
keeps its structure
under the destination (``<destination>/<folder_name>/...``
). An absolute
path is used as-is; a relative path is resolved under the
default save
directory. Missing directories are created.

Command syntax:

- Client console (the receiver is the server):

  ``/file <file_path> [destination_file_path]``

  ``/multiple_file <file1> <file2> ... [destination_file_path]``

  ``/file_folder <folder_path> [destination_file_path]``

  ``/multiple_file_folder <folder1> <folder2> ... [destination_file_path]``

- Server console (the receiver is the target client, given
  as a quoted ``(ip, port)``
  address tuple, not as a client id):

  ``/file <file_path> <(ip, port)> [destination_file_path]``

  ``/file_folder <folder_path> <(ip, port)> [destination_file_path]``

  ``/multiple_file_multiple_client <file1> <file2> ... <(ip, port)1> <(ip, port)2> ... [destination_file_path]``

  ``/diff_multiple_file_diff_multiple_client <file1> ... <(ip, port)1> ... [destination_file_path]``

For the multiple-item commands the destination is the last
argument; when the
last argument is not a ``(ip, port)`` tuple it is treated as the
destination path (for the ``/multiple_file_multiple_client`` form, items are
classified per token, so files and addresses may be interleaved and a last
argument that is not an existing local file/folder is the destination).

.. _native-in-memory-forward:

Native In-Memory Forwarding
---------------------------

The main protocol also provides a native, client-side
forwarding feature that
relays data from one client to several other clients
through the server
**without any disk I/O on the server**. Unlike the
forward extension (which uploads the data to the server's transfer
directory first and then has the server push the stored copies), the server
only holds the data
in memory and streams it straight to the target clients.
This avoids the
double transfer time and the disk read/write overhead.

Commands (client console only; rejected on the server
console):

- ``/forward_file <file1> <file2> ... <addr1> <addr2> ... [destination_file_path]``
- ``/forward_folder <folder1> <folder2> ... <addr1> <addr2> ... [destination_file_path]``

The number of files/folders and the number of target
clients (written as
quoted address tuples) is unlimited. Target addresses that
are unreachable
(not connected to the server) or equal to the server
itself are skipped and
the remaining targets are still served.

The native Client also refuses its own complete control endpoint: both IP
and port must match. Same-IP Clients on different ports, and different-IP
Clients on the same port, remain valid destinations. Comparison uses the
captured control socket's actual local endpoint; a configured hostname is
accepted only when it resolves to that actual IP, and a wildcard host aliases
the actual port. An unused configured IP after no bind or source-port fallback
cannot identify self. OS-assigned ports do not make other local Clients self.

Self-only requests log a refusal before allocating a FID, creating upload
progress or contacting the Server. Mixed requests remove only self, and use
the remaining targets for both the wire command and the retained upload peer.
Console files, nested folder entries, Web forwarding and retained-row replay
share this check. A rejected replay preserves its old row; ``resume_trans``
still reports worker reservation, not successful delivery. This rule does not
change message forwarding or the separate disk-based forwarding extension.

Like every transfer family, both commands accept an
optional trailing
``destination_file_path`` that replaces the default save
directory on every
receiving client: a forwarded file lands at
``<destination>/<filename>`` and a forwarded folder keeps
its structure under
``<destination>/<folder_name>/...``. When the argument is
omitted the targets
write to their default ``file_transfer_dir``.

By default a file entry is uploaded once for all accepted targets; it has
one user pause state and waits for all their final acknowledgements. To send
independent copies, set ``is_forward_one_to_one=True`` on the **sending
client**. For example, forwarding ``x`` and ``y`` to B and C schedules
``x → B``, ``x → C``, ``y → B`` and ``y → C``. Each pair has its own data
connection, FID and final ACK. Pausing ``x → B`` does not pause the others.

Repeated targets are used once. If two entries in the same command name the
same destination file, the first wins; different relative directories do not
collide. A pair waits for one of the client's existing ``max_thread_num``
file slots **before** opening a connection or recording progress. A paused
pair keeps its slot. Disconnect cancels pairs still waiting; it does not move
them to the new session. An interrupted upload with retained progress replays
the original FID and route, not a new batch. There is no batch ACK.

When tracking is enabled, forwarding ``x`` to B and C in one-to-one mode
creates two upload rows with the same source path. Use the **FID and logical
target**, not the pathname, to distinguish them. If B confirms delivery and
C disconnects, only B's row is removed. On reconnect C keeps its child FID
and destination path; the source resumes its original upload from C's disk
offset. Even if C already has every byte, reaching EOF is not a final ACK.
With the default shared upload, B's ACK alone does not retire the route.

The data path reuses the protocol's own transfer
machinery:

1. The forwarding client streams the file with the
   standard file-transfer
   byte stream (metadata header + ``file_transfer_chunk_len``-byte chunks,
   default 65536) to a
   transfer socket on the
   server.
2. The server acts as a pure relay: it reads the stream
   into per-target
   memory queues and writes each chunk to every target's
   transfer socket.
   The server never parses the file contents beyond the
   size header and never
   writes to disk.
3. Every target client receives the stream with the
   ordinary receive path
   (``file_transfer_mode_recv``) and writes it to its own
   local disk, exactly
   as if the server had pushed the file directly.

### Memory Bounding and Flow Control

``TCP_Server_Base.max_mem_buff`` is one queue budget for **all native forwards
on that server**, including resumed transfers. The constructor takes MiB
(default 2048); the effective limit is at least one byte. Each downstream copy
of the file header and body is charged before it enters its queue and stays
charged until the writer returns from sending it or discards it. A large
chunk or fan-out is sent in parts rather than exceeding the limit.

When the budget is full, relay readers wait. Returning credit lets another
route proceed without waiting for the whole file to finish. TCP carries this
pressure upstream without sending user pause/start commands: draining a queue
cannot cancel a user pause, and user start cannot bypass the budget. This is
not preallocated memory or a process RAM limit. Temporary reads, encryption
buffers and OS socket buffers are outside the budget. The guarantee requires
an updated server; the client's setting does not set the server's limit.

.. _concurrency-and-threading:

Concurrency and Threading
-------------------------

Both the server and the client use multiple levels of
concurrency control to
ensure stability during file transfers.

### File Transfer Semaphore

- Client: ``self.file_semaphore =
  threading.Semaphore(max_thread_num)``
- Server: ``self.file_semaphore =
  threading.Semaphore(max_file_transfer_thread_num)``

This semaphore limits the number of simultaneous file
transfers (used primarily
when sending folders or multiple files). Each transfer
runs in its own thread and the worker acquires the semaphore for the whole
transfer, so both the folder and the ``/multiple_file`` path are capped at
``max_thread_num`` (``max_file_transfer_thread_num`` on the server).

### Threading Model

- Each file transfer runs in a dedicated daemon thread,
  created by the
  ``_thread`` wrapper functions (e.g.,
  ``file_transfer_client_recv_client_start_thread``).
  This prevents a slow
  transfer from blocking the main control loop.
- The thread that receives the transfer command (e.g.,
  the server's
  ``handle_command`` thread) does not wait for the
  transfer to complete; it
  returns immediately after spawning the worker thread.
- The low-level receive function
  (``file_transfer_mode_recv``) blocks while
  reading from the transfer socket, but because it runs
  in a dedicated thread,
  the main connection remains responsive.

### Thread Pool for Custom Commands

Both classes also provide a ``ThreadPoolExecutor``
(``self._custom_executor``)
for custom command handlers. When a handler is registered
with
``run_in_thread=True``, it is submitted to this pool via
``submit_task``, which
also uses a semaphore to limit concurrency to
``max_custom_workers``. This
mechanism is **independent** of the file transfer
semaphore and is intended for
general-purpose command processing.

.. _port-allocation:

Port Allocation and Management
------------------------------

File transfers require ephemeral ports for the secondary
data connections. The
``palloc()`` and ``pfree()`` methods are used to obtain
and release these ports.
Two modes are available:

- **Automatic mode** (``is_hand_alloc_port=False``):
  ``palloc()`` returns ``0``,
  and the operating system assigns a free port when the
  socket is bound. This is
  the recommended mode for most use cases.
- **Manual mode** (``is_hand_alloc_port=True`` on the
  server constructor; on the client the flag is set by the server's
  ``/client_alloc_port_range`` message): Ports
  are drawn from a
  configurable range ``[self.min_port, self.max_port]``
  with a step size
  ``port_add_step``. The server sends the range **count** to each connecting
  client via ``/client_alloc_port_range``. Until the first valid announcement,
  the client waits for policy. For a manual loan, if another socket takes the candidate
  after its trial bind, the client returns that loan and retries the actual bind
  in the same session's range, not on an OS-assigned port. See
  :doc:`../Port_Allocation/Port_Allocation` for the range record and the
  retry behaviour.

On the Server, `stop()` is terminal for port allocation. Waiting and later
``palloc()`` calls return ``None`` in both modes, and file, public-key and relay
work waiting for a local port cancels without binding or connecting; ``0`` still
means an OS-assigned port while the instance is running. A send retry that has
already started may finish its current in-flight bind or connect, but once stop
wins no later retry binds, connects or reborrows; the current operation closes
its socket and returns its real loan once. A live Server keeps its existing
retry, same-registration reborrow and fixed-port fallback behavior. A manual
range with outstanding loans stays registered until the last loan is returned.
A single control-connection disconnect does not stop the Server.

On the Server, a manual borrow trial-binds its candidate on the server
address without holding the loan lock and skips privileged or temporarily
occupied candidates. If all nonprivileged candidates are lent or occupied,
file, public-key and relay work waits in the same registered range; if the
running range has no unprivileged data candidate, the affected borrow raises
``PermissionError`` and only that operation fails. The registration, existing
loans, main listener and existing connections stay, and later borrows recheck
the floor, so restoring it lets the same Server continue without restart or
reconnect. A probe does not reserve the number for the caller's actual bind;
bare ``palloc()`` callers still bind it themselves and return the loan.

For built-in Server file, folder, multiple-file, public-key and resume sends, a
real manual borrow supplies the source port, an actual bind conflict returns
that loan and reborrows in the same registration, and the transfer uses the
actual source port rather than falling back to port ``0``. Automatic mode and
fixed numbers returned by a custom ``palloc()`` hook keep their previous
direct-bind behavior. A fixed nonzero source port that is not a real manual
loan, including one passed to low-level ``file_transfer_mode``, retains the
original fallback to an OS-assigned source port on a local bind or connect
conflict. When such an operation exits, only its real manual loan is returned.
A fixed number from a custom hook is not passed to the built-in ``pfree``; a
paired custom ``pfree`` hook still receives the original number, and a custom
hook that calls the base implementation is responsible for not releasing an
unrelated real loan.

*Note: For more details about port allocation, please
visit the Port Allocation API
sections in :doc:`TCP_Server_APIs` and
:doc:`TCP_Client_APIs`.*

.. _error-handling:

Error Handling and Timeouts
---------------------------

### Timeout Values

- **Start signal timeout**: 10 seconds. If the receiver
  does not send
  ``server_start_file_transfer_sign`` within this time,
  the sender aborts.
- **Port negotiation timeout**: 20 seconds. The
  initiator waits for the peer's
  ``/server_file_transfer_port`` response.
- **Completion acknowledgement timeout**: ``30 +
  (file_size // (100 * 1024 * 1024)) * 10``
  seconds. Larger files get proportionally more time.

### Error Signalling

- Any error during the handshake or data transfer causes
  the failing side to
  send ``error_sign`` over the transfer socket.
- The other side, upon receiving the error sign, closes
  the transfer socket and
  aborts the transfer.
- The main control connection remains unaffected; only
  the transfer socket is
  closed.

### Exception Handling

All socket operations are wrapped in try-except blocks.
When an exception occurs
(e.g., connection reset, file not found), the error is
logged through the instance's ``_log_exc`` helper, which
prints the traceback only when both ``is_print_log`` and
``is_debug`` are true, and the transfer is aborted
gracefully. The
``error_sign`` is sent if possible, and the transfer
socket is closed.

.. _transfer-progress-and-speed:

Transfer Progress and Network Speed
-----------------------------------

Both classes record every running file transfer:

- ``file_recv_progress`` — the files being received (downloads);
- ``file_upload_progress`` — the files being sent (uploads).

Downloads use integer fid keys. Uploads use ``(receiver, fid)`` keys, where
receiver is the actual next-hop control endpoint, not the logical target of a
forward. Client uploads always use ``((host, port), fid)``; server uploads use
the receiving client's control address. Equal numeric fids from different
receivers do not share progress, pauses, sockets or port announcements.
The protocol-internal public-key push is not tracked. Each value remains a
five-item list:

- ``[0]``: bytes transferred so far;
- ``[1]``: total size of the file, in bytes;
- ``[2]``: the current network speed of that direction — ``None`` until the
  transfer has moved its first chunk, and while
  ``is_enable_real_time_network_speed`` is ``False``;
- ``[3]``: local path of the file: the source of an outbound transfer, the
  file being written for an inbound one;
- ``[4]``: the ``(ip, port)`` of the transfer's original peer — the sender in
  a download's entry, the receiver in an upload's. A forwarded transfer
  stores the original peer on both sides, never the relaying server.

An entry appears when a transfer starts. Successful direct transfers remove
their entry; interrupted transfers and forwarded uploads awaiting final target
completion retain it (iterate over a copy while transfers are running). A
forwarded upload can therefore show all bytes sent while still pending. With
``is_enable_file_transfer_progress_bar`` set to ``False`` no progress entry is
recorded, and automatic partial-file recovery remains unsupported.

Direct senders return ``True`` only after the receiver's final data ACK.
An error sign at startup returns ``False`` before sending file metadata;
an error sign after the body also returns ``False``, even when every byte
has been sent. A tracked upload with a peer retains and persists its
``(receiver, fid)`` row after failure. Startup rejection creates no new row
and leaves an existing interrupted row intact. The server and client share
this rule for files, folder items and resumed legs. ACK wait limits and the
uncertainty of an ACK lost after a successful TCP write are unchanged.

Both receivers also retain and persist a tracked receive row with a peer
when writing the final ACK returns ``False`` or raises, even if the complete
file is already on disk. The original fid, full path, source and total remain
available for EOF confirmation; a failed confirmation keeps the row again,
and a successful ACK write removes it. Local receive notifications, events
and public-key TOFU registration still precede that ACK. Key pushes remain
untracked, and disabling progress recording does not create recovery rows.

``is_enable_real_time_network_speed`` (``True`` by default) measures the
protocol's current traffic — the control layer and every temporary
connection, file transfers included — into ``upload_network_speed`` and
``recv_network_speed`` (bytes per second, a rolling average over
``NETWORK_SPEED_WINDOW`` seconds). With the flag ``False`` nothing is
sampled and every speed value is ``None``.

The web tool (``transfer_web``) reads these stores: both backends serve
``/api/transfers`` (the rows plus the two speed attributes), and the shared
frontend renders the live speed readout in the topbar and one progress bar per
running transfer.

Local progress inspection
-------------------------

Both ``TCP_Server_Base`` and ``TCP_Client_Base`` expose the same read-only
method:

.. code-block:: python

    get_transfer_progress(*, include_persisted=True) -> dict

The result contains ``progress_enabled`` and ``speed_enabled`` flags, a
``memory`` section, and a separate ``persisted`` section. Memory rows include
the integer ``fid``, the complete upload ``receiver`` scope when applicable,
the logical ``peer``, path/name, byte counts, speed, local ``active`` and
``socket_registered`` observations, and upload ``paused`` state projected from
the live typed sender control state. The progress schema is unchanged. Uploads
with the same numeric fid but different receivers remain separate. Server relay
rows show ``originator``, all accepted ``targets`` and ``completed`` targets.
Clients expose forwarded uploads through their existing upload rows; their
``relays`` section is empty, with no second recovery-metadata table.

By default, ``persisted`` reads the instance's existing progress JSON without
loading it into memory or changing it. Its ``status`` is ``ok``, ``missing``,
``error`` or ``not_requested``; disk rows set runtime-only fields to ``None``.
``include_persisted=False`` skips file I/O. The method never starts a
connection, resumes a transfer, writes state, reads file contents or infers a
zombie/completion status. A local interactive console can print the same
snapshot with ``/transfers``; unsupported arguments print usage locally.

The server and client console commands are local-only. The existing Web
``/api/transfers`` response remains the smaller live-progress contract and is
not replaced by this diagnostic snapshot.

Explicit local state deletion
------------------------------

Both classes expose ``delete_config(config_name=None, *, is_list_config=False)``.
List mode takes precedence over the name and returns a sorted ``list[str]``
of existing regular files in this instance's allowlist, without changing state.
It is allowed while running. With the default ``False``, pass one basename:
deletion returns ``True`` or ``False`` when the allowed file is already absent.

The allowlist contains the instance's ``file_trans_progress_file`` and its four
message/event logs. Default progress names are
``server_file_trans_progress.json`` and ``client_file_trans_progress.json``;
log names are ``messages_log.json``, ``events_log.json``,
``sent_messages_log.json`` and ``sent_events_log.json``. Redirected path
attributes retain their configured locations; use their current basenames.
Paths, globs, ambiguous names, directories and symlinks are refused. Keys,
TOFU registries, protocol tables, port locks, launcher/Web settings and file
contents are outside the allowlist. Invalid names raise ``ValueError``;
non-string deletion names raise ``TypeError``; filesystem errors propagate.

Deletion requires an unstarted instance or a successful explicit shutdown,
with no startup/shutdown operation, active transfer or relay remaining.
An unexpected disconnect is not shutdown. Pending log buffers must be flushed
before deleting their file. Otherwise ``RuntimeError`` is raised; the API does
not stop workers or flush files implicitly.

.. code-block:: python

    names = server.delete_config(is_list_config=True)
    server.stop()  # wait for startup/control/transfer workers to finish too
    server.delete_config("server_file_trans_progress.json")
    client.close()
    client.delete_config("client_file_trans_progress.json")

Deleting progress abandons the entire upload/download/relay snapshot, including
any legitimate interrupted tasks. Missing progress is also an explicit discard.
The old object cannot reload, republish or restart; use a new instance for the
next run. Source and received files remain untouched. Logs have no permanent
disable flag. Default shutdown without deletion still persists normally.
Stop every writer sharing the selected path first: no cross-process ownership
or isolation is provided. This is a local Python API, not a console/HTTP command.


.. _transfer-pause-and-reconnect:

Pausing, Reconnecting and Resuming Transfers
--------------------------------------------

The server exposes ``pause_trans(fid, peer, *, trans_type, direction)`` and
``start_trans(fid, peer, *, trans_type, direction)``. The client exposes the
same methods with ``peer=None`` defaulting to its current server; an explicit
peer may be the configured server address or its concrete control endpoint.
``trans_type`` is required: ``0`` selects an ordinary transfer and ``1`` a
relay leg. ``direction`` is also required and always describes the caller's
local role: ``0`` is the data sender and ``1`` the data receiver. The server
requires ``peer`` even when presetting a sender pause before registration.
The control identity is ``(control_peer, fid, trans_type, local_role)``;
client control peers are canonicalized to ``(client.host, client.port)`` even
when the logical forwarded target differs.

Relay downstream control uses the target's child fid. An upstream fid alias
is accepted only when that control peer has one matching live writer; an exact
child match takes precedence. Source arbitrates user pause/start for the whole
route. Server and Target operations request its decision; Server projects each
notification using the corresponding child fid. Pausing stops Source before
its next block, while every Server writer drains bytes already received.
Runtime control records without a live data owner do not reserve a route.

Both methods apply the local operation and notify the peer through the existing
secure control connection. The wire commands have exactly four tokens:
``/pause_trans <fid> <type> <issuer_role>`` and
``/start_trans <fid> <type> <issuer_role>``. The type and role use the same
values as the API; the issuer's role is opposite the receiving endpoint's
local role. There are no separate remote-control methods or one-argument wire
forms. Ordinary and relay legs use this same control path.

The ordinary sender, or the relay Source, owns confirmed pause state.
A receiver's local call records a request; its confirmed state changes only
when the authoritative notification arrives. Secure control sends are asynchronous
and ordered per leg, so confirmation is eventual. A receiver continues any
in-flight receive and disk write: pause does not promise an immediate freeze
of the receiving file. Start releases the same open data socket without a new
handshake, offset or seek.

A registered sender state change or receiver request returns ``True``; this
reports local registration, not peer acknowledgement. A sender's same-state
operation returns ``False``. Ordinary receivers ignore an operation only when
it equals both confirmed and last-requested state. Relay requests may repeat
even at the confirmed value: another participant's opposite request may still
be in flight. Any participant can request start; no per-Target pause lock must
be individually cleared. Presetting an exact, not-yet-active sender pause
returns ``False`` while retaining it for registration. Pause state is never
persisted. Reconnect clears old control state and closes sockets before replay.

Ordinary recovery is per object: ``resume_trans(peer_addr, fid, offset)``
returns ``True`` only when a new recovery worker is reserved. A running,
paused, negotiating or still-finalizing owner returns ``False`` without closing
its socket or queueing another attempt. Use ``start_trans`` for a paused live
leg. Other files and opposite-direction legs do not block an interrupted file.
The control connection may stay online while a failed data connection is
replaced; the receiver requests its actual disk size, retaining the same fid.
Concurrent requests share one eligibility/reservation boundary. Receive
requests and listeners also reserve that object until handoff or failure.
Old workers release ownership only after progress cleanup; a new leg starts
running rather than inheriting the old pause. Existing retained rows can be
recovered with tracking disabled without creating new progress rows.

The temporary connections of a transfer are resumed after a disconnect:

- when a connection drops, both sides write their transfer stores to
  ``.Flow/server_file_trans_progress.json`` /
  ``.Flow/client_file_trans_progress.json`` (the ``file_trans_progress_file``
  attribute) — every upload, every download and, on the server, the relay
  records a disconnected forward is re-driven from;
- upload entries use compact JSON strings containing ``[receiver, fid]`` as
  keys, while download keys remain decimal fid strings. Values remain five
  items. A snapshot with unsupported bare upload-id keys is logged and left
  untouched, including during shutdown; archive it before enabling persistence
  of new transfers. Automatic migration is not provided;
- an interrupted transfer keeps its progress entry and its partial file
  instead of dropping them, so the file on disk is exactly the state to
  continue from;
- after a reconnect each receiver sends ``/resume_trans <fid> <offset>
  <origin> <target>`` for its interrupted downloads (``_request_resumes``).
  Both addresses are shell-quoted tuple literals. ``origin`` is the original
  sender, ``target`` the requesting receiver, and ``offset`` the bytes on disk.
  The server requires target to equal the actual control requester. A server
  origin selects its scoped local upload; otherwise the downstream fid and
  origin must match its authoritative route before translation to the upstream
  fid and forwarding of the same command to the source. A client sends only
  when origin matches its current control-connection identity.
  Each side writes the concrete endpoint of that control connection
  (``getsockname()`` locally, ``getpeername()`` for the peer) into
  ``origin``/``target``; the configured ``(host, port)`` is accepted as an alias
  for the same connected peer. A wildcard bind (``0.0.0.0``) or a host alias
  (``localhost`` vs ``127.0.0.1``) therefore does not change the identity. A
  direct row persisted before this rule, which recorded the configured server
  address, is migrated in memory when read; the progress file format is
  unchanged. Addresses behind NAT and a changed ``client_port`` remain
  unsupported identities: the former is not comparable from the two sides, the
  latter cannot be matched to the stored peer after reconnecting.
  Local uploads answer with ``/file <name> <fid>``. Forward replay sends
  ``/forward_item <kind> fid=<upstream fid> resume=<offset>`` with its fields.
  New transfers omit ``resume=``; retries include ``resume=<offset>``, even at
  zero. The source owns the upstream FID and the Server allocates one child FID
  per target. Every listener replies through the same four-token
  ``/server_file_transfer_port <port> <fid> <stamp>`` line; the server validates
  the original sender and accepted target and reuses the upstream and child FIDs.
  Completed targets are eligible only for the all-Target reconfirmation below.
  Stale or mismatched responses cannot satisfy another request. The receiver matches
  fid, original sender, basename
  and total size, then writes its retained full path, including nested folder
  items. A size mismatch preserves the partial file. No new-ID/path alias or old
  resume command is used.

The relay-upload listener reopened for a replay follows the same manual-loan,
same-registration reborrow and actual-port announcement rules as a first
forward. Replay keeps the upstream and child FIDs, the route's completed set
and the downstream protocol unchanged.

On the server, each upstream fid has one authoritative route containing its
original sender, full accepted ``receiver -> downstream fid`` mapping, and
``completed`` set. Only a target's final data ACK adds it to that set. The
derived ``(receiver, downstream fid) -> upstream fid`` index contains unresolved
targets only. No file paths, progress values or directory metadata are copied;
live relay buffers and pause conditions remain separate runtime state.

The server's ``relays`` snapshot writes one row per upstream fid, containing
``originator``, ``targets: [[receiver, fid], ...]`` and
``completed: [receiver, ...]``. Loading preserves completion and rebuilds only
unresolved indexes without replacing live owners. A canonical route snapshot
without ``completed`` means no target has acknowledged yet. Unsupported older
server relay schemas or invalid completion sets are rejected and preserved on
write and shutdown; archive them before persisting new routes. Client snapshots
keep ``relays`` empty; nonempty older client relay metadata is rejected and its
file preserved, including on shutdown. Five-item upload/download values remain
unchanged. The source recovers a forwarded file from its upload path alone;
directory/destination metadata is not duplicated because the target retains
its full receive path. Per-Target recovery owners and stream progress are
transient; the task upload row and relay snapshot schema remain unchanged.

Targets accepted after reachability filtering remain in the mapping even if
their listener or start handshake fails. A successful target loses its reverse
index immediately, but the accepted mapping remains until the current input
stream is fully read and every accepted target has acknowledged. The server
then forwards the existing final data-ACK marker upstream using the normal
per-hop send path (encrypted when enabled). Only the owning route is removed
after that ACK write succeeds; a ``False`` result or exception retains it.
The source's original final-ACK wait is 30 seconds plus 10 seconds per 100 MiB.
A long pause or slow downstream delivery can outlast that wait; timeout or a
lost ACK conservatively retains the shared source upload row even if delivery
completed. No separate receipt or automatic retry protocol is used.
If a target cannot send its final ACK, its receive entry
survives even when the disk file is complete; an EOF replay with the same fid
can confirm it without retransmitting the body.

A validated forwarded receive request carries a nonnegative numeric offset
read from the actual file after its old receive owner, including ``finally``,
has exited and closed the file. Server validates the actual Target control
socket, origin, target and child route, and retains that socket and offset.
There is no Server offset query, ``?`` offset or ``offset=None`` value.

If the original route still has an upstream/downstream data leg, listener,
negotiation, reader/writer or finalizing owner, Server only queues the request.
It does not tear down live legs or release user pause. Recovery starts after
all original route owners, including final resource cleanup, have naturally
finished; a closed socket alone is not that boundary. The wait is route-scoped
and off the control reader/event loop, without holding a global lock. Healthy
control sessions and unrelated fids continue.

After that boundary, each unfinished Target has its own numeric offset,
Source-to-Server-to-Target stream, runtime progress, resource ownership and
failure handling. Original upstream/child fids and full receive paths stay
stable; old relay queues are not reused. Recovery bodies run concurrently:
a late Target can start while another is sending a large body or waiting for
its final ACK. Only port negotiation on the same actual control socket plus
fid is briefly serialized; that lock never covers body transfer or final ACK.
Duplicate requests cannot create two active owners for the same Target.

Source remains the global user pause/start arbiter across these streams.
Their task control state stays alive until its last owner exits. Server
writers drain buffered bytes during pause, and user start cannot bypass local
backpressure. A Target's real final ACK updates only that Target's completion;
it cannot synthesize a whole-route ACK. The Source upload row and Server route
remain until all accepted Targets have real ACK evidence and the existing
final upstream ACK succeeds. Already-confirmed Targets are not replayed.

An offline Source leaves valid requests pending. A disconnected Target loses
requests bound to its old control socket; after reconnect it waits for old
receive cleanup and submits a fresh actual disk offset on its new socket.
No stale request is borrowed by a replacement session. One stream's failure
does not cancel siblings or start an automatic retry loop. Existing retained
rows can recover with tracking off, but no new recovery rows are fabricated.

When every accepted Target has really ACKed but the upstream ACK write returned
``False`` or raised, Source can explicitly call
``resume_trans(original_target, upstream_fid, total)`` (C4). Use an original
accepted Target and the existing shared Source upload row; ``True`` means only
worker registration, not completion. A live, paused, negotiating or finalizing
owner, including ``finally`` cleanup, rejects the explicit operation as busy
without closing or queueing it; it can be repeated after owners finish.

This opens only a Source-to-Server data connection using the existing port
reply and complete filename/size header. The requested offset must equal the
size in this attempt's header exactly. It sends zero body bytes and waits for
the existing final ACK; no Target connection, new Target leg or body replay is
needed, so Targets may be offline. Server validates the original Source and
accepted Target against the existing route's ``originator``/``targets`` and
requires all its ``completed`` evidence. It does not validate historical
filename, size or hash. No Server byte-progress or terminal-state table, field,
snapshot schema or wire change is introduced.

Another ``False``/exception leaves the route and Source row for another explicit
attempt. Success removes only the owning route after its ACK write succeeds;
Source removes its shared row only after observing the final ACK. Existing
route/completion and upload snapshots reload with the same explicit recovery
requirement, not an automatic retry or TTL. This cannot resolve a successful
Server ACK write that Source never receives: the route may already be gone.
Ordinary transfers, C3 unfinished-Target recovery and global pause/start are
unchanged. These are control-layer extension points; Source
``file_transfer_mode`` and ``_send_file`` are unchanged.

Delayed pause/start across same-session, same-fid data-leg replacement remains
deferred; no generation-isolation guarantee is added. Self-target rejection
(C5) and combined acceptance (C6) remain later stages.

Fids no longer encode a plain/relay kind: the reserved low bit is always zero,
and diagnostics use ``e<epoch>.<counter>``. Ordinary senders own their FIDs;
the relay source owns the upstream FID and the Server allocates one child FID
per target. Resumes reuse the existing upstream and child FIDs.
Public-key pushes remain untracked and TOFU verification still precedes their
ACK.

After reconnect, the server requests that peer's eligible interrupted downloads,
and the client runs the same per-object request pass. Manual recovery can use
the existing control connection; a data-only failure does not start a new retry
loop. There is no wildcard-FID or public resume-all command. Ordinary owners
must finish cleanup before recovery; forwarded requests wait for the original
route's complete old-owner cleanup, then use independent parallel streams above.

.. _related-apis:

Related API Definitions
-----------------------

This section lists all public file-transfer related
methods in
``TCP_Server_Base`` and ``TCP_Client_Base``. For a
complete list of all public
APIs, please see the tables at the end of this document.

### Server-Side File Transfer APIs

.. code-block:: python

    def file_transfer_server_recv_client_start(self, message, file_folder_abspath)

Initiates a server-to-client file transfer. ``message`` is the command string
(e.g., ``/file /path/to/file.txt (127.0.0.1,54321)``). If
``file_folder_abspath``
is provided (for folder transfers), it specifies the
absolute path of the parent
folder.

.. code-block:: python

    def file_transfer_server_recv_client_start_thread(self, message, file_folder_abspath=None)

Thread-safe version that starts a new thread for the transfer.

.. code-block:: python

    def folder_file_transfer_server_recv_client_start(self, message)

Sends an entire folder from server to client. ``message`` should be of the form
``/file_folder <folder_path> <(ip, port)> [destination_file_path]``.

.. code-block:: python

    def multiple_file_multiple_client_transfer_server_recv_client_start(self, message)

Sends multiple items to multiple clients. The message format is
``/multiple_file_multiple_client <item1> <item2> ...
<(ip, port)1> <(ip, port)2> ... [destination]``; every token is classified
on its own (a ``(ip, port)`` literal is a target, anything else is an item),
so items and targets may be interleaved. Each item is dispatched as a file
or as a folder depending on what it is on disk, and an optional trailing
destination path is accepted.

.. code-block:: python

    def diff_multiple_file_diff_multiple_client_transfer_server_recv_client_start(self, message)

Sends different file lists to different clients. Files that appear before
a group of client addresses are sent to that group; a new group starts as
soon as a file token follows one or more addresses. Example:
``/diff_multiple_file_diff_multiple_client a.txt b.txt
(ip1,port1) (ip2,port2) c.txt (ip3,port3)`` — ``a.txt`` and ``b.txt`` go to
``(ip1,port1)`` and ``(ip2,port2)``, ``c.txt`` to ``(ip3,port3)``. An
optional trailing destination path is accepted.

.. code-block:: python

    def file_transfer_server_recv_server_start(
        self, client_id, client_socket, command, new_save_path=None, file_name=None)

Receives a file from a client. Called internally when the server receives a
``/file`` command from a client.

.. code-block:: python

    def file_transfer_mode_recv(
        self, server_file_address, server_file_port, client_socket,
        client_id, new_save_path, file_name, command)

Low-level receive function that performs the handshake and writes the incoming
file to disk.

.. code-block:: python

    def file_transfer_mode(
        self, filename, server_address, server_port, client_port,
        control_socket=None, crypto=None, fid=None, peer=None, resume_offset=0)

Low-level send function that connects to the receiver and transmits the file.
``(receiver, fid)`` keys the upload, with receiver taken from ``peer`` or,
for an untracked logical peer, the control endpoint (transfer listener when
no control socket exists). Pause/start use this same receiver scope;
``resume_offset`` continues from the byte the receiver already holds.

### Client-Side File Transfer APIs

.. code-block:: python

    def file_transfer_client_recv_client_start(self, message, file_folder_abspath)

Initiates a client-to-server file transfer. ``message`` is the user command
(e.g., ``/file mydoc.txt``). Used internally by the
interactive console.

.. code-block:: python

    def file_transfer_client_recv_client_start_thread(self, message, file_folder_abspath=None)

Thread-safe version.

.. code-block:: python

    def folder_file_transfer_client_recv_client_start(self, message)

Sends a folder from client to server.

.. code-block:: python

    def multiple_file_transfer_client_recv_client_start(self, message)

Sends multiple files from client to server.

.. code-block:: python

    def multiple_folder_file_transfer_client_recv_client_start(self, message)

Sends multiple folders from client to server.

.. code-block:: python

    def file_transfer_client_recv_server_start(
        self, client_id, client_socket, command, new_save_path=None, file_name=None)

Receives a file from the server (called when the server initiates a transfer).

.. code-block:: python

    def file_transfer_client_recv_server_start_thread(self, client_id, client_socket, command)

Thread-safe version.

.. code-block:: python

    def file_folder_transfer_client_recv_server_start_thread(self, command, client_id, client_socket)

Receives a folder from the server.

.. code-block:: python

    def file_transfer_mode_recv(
        self, server_file_address, server_file_port, client_socket,
        client_id, new_save_path, file_name, command)

Low-level receive function on the client side.

.. code-block:: python

    def file_transfer_mode(
        self, filename, server_address, server_port, client_port,
        control_socket=None, crypto=None, fid=None, peer=None, resume_offset=0)

Low‑level send function on the client side (identical to server's version).

.. _public-api-summary:

Public API Summary
-------------------

All public APIs (including non-file-transfer methods) are
listed below for
reference.

### TCP_Server_Base Public APIs

- ``file_transfer_server_recv_client_start``
- ``file_transfer_server_recv_client_start_thread``
- ``folder_file_transfer_server_recv_client_start``
- ``multiple_file_multiple_client_transfer_server_recv_client_start``
- ``diff_multiple_file_diff_multiple_client_transfer_server_recv_client_start``
- ``file_folder_transfer_server_recv_server_start_thread`` (folder receiving)
- ``pause_trans`` / ``start_trans`` (control a typed local sender or receiver leg)
- ``resume_trans`` (continue one interrupted transfer, sender side)

(The low-level helpers
``file_transfer_server_recv_server_start``,
``file_transfer_mode_recv``, and ``file_transfer_mode``
are not considered
public but are documented for completeness.)

### TCP_Client_Base Public APIs

- ``file_transfer_client_recv_client_start``
- ``file_transfer_client_recv_client_start_thread``
- ``folder_file_transfer_client_recv_client_start``
- ``multiple_file_transfer_client_recv_client_start``
- ``multiple_folder_file_transfer_client_recv_client_start``
- ``file_transfer_client_recv_server_start``
- ``file_transfer_client_recv_server_start_thread``
- ``file_folder_transfer_client_recv_server_start_thread``
- ``pause_trans`` / ``start_trans`` (control a typed local sender or receiver leg)
- ``resume_trans`` (continue one interrupted transfer, sender side)

(The low-level helpers are documented but not part of the
public API.)

See Also
--------

For more information about the TCP server and client base
classes, please refer
to:

- :doc:`../Network_APIs/TCP_Server_APIs`
- :doc:`../Network_APIs/TCP_Client_APIs`

For details on port allocation, see the Port Allocation
API sections in those
documents.
