The TCP Client APIs
===================

TCP Client setup API
--------------------

The TCP Client Setup API is used to create a TCP client. 
The client in the protocol is usually used to connect to 
the TCP server and exchange data with the server.

.. code-block:: python

    class TCP_Client_Base:
        def __init__(
            self: Self,
            host: Any,
            client_host: Any,
            port: Any,
            client_port: Any,
            timeout: Any,
            port_add_step: Any,
            max_thread_num: Any,
            is_input_command_in_console: Any,
            is_wait_server: Any,
            max_custom_workers: Any,
            is_extend_command: Any=False,
            is_enable_encrypto: Any=True,
            is_custom_keys: Any=None,
            max_mem_buff: Any=2048,
            recv_messages_chunk_len: Any=4096,
            file_transfer_chunk_len: Any=65536,
            is_debug: Any=False,
            is_print_log: Any=True,
            is_enable_file_transfer_progress_bar: Any=True,
            is_enable_real_time_network_speed: Any=True,
            is_auto_reconnect: Any=False,
            is_forward_one_to_one: Any=False) -> None:
            ...

The TCP Client Setup API is defined in the ``TCP_Client_Base`` class.
The parameters of the ``__init__`` method are as follows:

- ``host``: The server host IP address to connect to.
- ``client_host``: The local host IP address to bind the client socket to.
- ``port``: The server port number to connect to.
- ``client_port``: The local port number to bind the client socket to (``None`` means let the OS choose).
- ``timeout``: The socket timeout in seconds for connection and receive operations. ``None`` (the default) is not "no timeout": the socket then uses a fixed 5-second timeout, and receive timeouts are swallowed by the receive loop (it simply continues).
- ``port_add_step``: The step size for incrementing the port number (used only in manual allocation mode).
- ``max_thread_num``: File send slots shared by ordinary batch sends and
  opt-in one-to-one forwards. This is not a process-wide thread limit.
- ``is_input_command_in_console``: A flag indicating whether to input commands in the console (interactive mode).
- ``is_wait_server``: A flag indicating whether to keep retrying connection until the server is available.
- ``max_custom_workers``: The maximum number of custom worker threads.
- ``is_extend_command``: A flag for extension protocols. With ``False`` (the
  default) the constructor starts the client itself by calling
  ``start_TCP_client()``; with ``True`` it does not, so an extension can
  register its commands first and connect later.
- ``is_enable_encrypto``: A flag indicating whether the messages exchanged with
  the server are RSA-encrypted (see :ref:`tcp-client-encrypted-channel-api`).
- ``is_custom_keys``: An optional ``[pub_key_path, pvt_key_path]`` pair of
  user-supplied RSA keys. Both files must exist, parse as PEM, and pair
  with each other; an invalid pair is silently ignored and the default
  key lookup is used instead (``None`` keeps the default lookup).
- ``max_mem_buff``: The buffering ceiling in MiB, stored as bytes
  (``self.max_mem_buff``). It is kept for parity with the server class; the
  client's forward path does not read it today. The default is 2048.
- ``recv_messages_chunk_len``: The number of bytes read per receive on the
  control connection, covering commands and messages. The default is 4096.
- ``file_transfer_chunk_len``: The chunk size in bytes for streaming a file
  or folder transfer in either direction. The default is 65536 (64 KiB).
- ``is_debug``: A flag selecting how much detail is logged. With ``False``
  (the default) the client logs command content and execution results only;
  with ``True`` it also logs the key steps of the execution process.
- ``is_print_log``: A flag indicating whether the client logs at all. With
  ``False`` it prints nothing, whatever ``is_debug`` says.

- ``is_enable_file_transfer_progress_bar``: A flag indicating whether every
  running file transfer is tracked in ``file_recv_progress`` (downloads) and
  ``file_upload_progress`` (uploads). Each entry is a
  ``[transferred bytes, total bytes, current speed, local file path, peer]``
  list. Downloads use integer fid keys; uploads use ``((host, port), fid)``
  keys, scoped to the connected server even for forwarded uploads.
  The value's ``peer`` remains the original sender (downloads) or logical
  receiver (uploads), not the relay. For a direct download it is the connected
  server's concrete endpoint (``getpeername()``); rows persisted before this
  rule recorded the configured address and are normalized in memory on the next
  resume. The configured address remains accepted as an alias; NAT and a changed
  client port are not supported. Successful direct transfers remove their
  entries; interrupted ones keep their partial files for reconnect. Forwarded
  uploads retain their existing five-item upload row until the final data ACK
  is observed; bytes sent alone are not completion. No client recovery table
  duplicates paths, targets or directory metadata; ``relays`` stays empty.
  ``file_trans_progress_file`` names the file under the protocol's ``.Flow``
  directory these stores are written to when the connection drops.
  Upload JSON keys encode ``[receiver, fid]`` as compact JSON strings.
  Older bare upload-id or nonempty client-relay snapshots are rejected and
  preserved, not migrated.
- ``is_enable_real_time_network_speed``: A flag indicating whether the
  protocol's real-time network speed is measured. With ``True`` (the default)
  every send and receive — the control layer and every temporary connection,
  file transfers included — feeds ``upload_network_speed`` and
  ``recv_network_speed`` (bytes per second, a rolling average over
  ``NETWORK_SPEED_WINDOW`` seconds). With ``False`` nothing is measured and
  every speed value is ``None``.
- ``is_forward_one_to_one``: On the sender only. ``True`` creates one native
  forward per file entry and distinct target, each with its own upload FID,
  pause state and final ACK. First sends and forwarded replays share file
  slots. A paused transfer keeps its slot. Unstarted pairs belong only to the
  original control connection and are cancelled when it closes.

Every parameter has default values:

- ``host``: Default is ``None`` (must be provided before connecting)
- ``client_host``: Default is ``'127.0.0.1'``
- ``port``: Default is ``65432``
- ``client_port``: Default is ``None`` (the OS assigns an ephemeral port). A
  configured nonzero port that conflicts during ``bind`` or ``connect`` — for
  example, while an earlier session remains in ``TIME_WAIT``, including Windows
  ``WSAEACCES`` (10013) — is logged and the control connection uses an
  OS-assigned port instead. ``None`` and ``0`` let the OS choose.
- ``timeout``: Default is ``None``
- ``port_add_step``: Default is ``1``
- ``max_thread_num``: Default is ``10``
- ``is_input_command_in_console``: Default is ``True``
- ``is_wait_server``: Default is ``True``
- ``max_custom_workers``: Default is ``10``
- ``is_extend_command``: Default is ``False`` 
  (when ``True``, ``__init__`` will not call ``start_TCP_client()`` automatically)
- ``is_enable_encrypto``: Default is ``True`` 
  (when ``True``, the client performs an RSA public-key exchange with the
  server right after connecting and all subsequent messages are encrypted)
- ``is_custom_keys``: Default is ``None`` 
  (a ``[pub_key_path, pvt_key_path]`` list uses a user-supplied keypair
  instead of the default ``~/.ssh`` / generated keys)
- ``is_debug``: Default is ``False``
  (``True`` adds the execution-process lines to the command/result lines)
- ``is_print_log``: Default is ``True``
  (``False`` silences every line the client would print)
- ``max_mem_buff``: Default is ``2048``
  (kept for parity with the server class; the client's forward path does not
  read it today)
- ``recv_messages_chunk_len``: Default is ``4096``
- ``file_transfer_chunk_len``: Default is ``65536`` (64 KiB)
- ``is_enable_file_transfer_progress_bar``: Default is ``True``
  (``False`` records no transfer progress)
- ``is_enable_real_time_network_speed``: Default is ``True``
  (``False`` measures no speed; every speed value is ``None``)
- ``is_auto_reconnect``: Default is ``False``
  (``True`` makes `start_TCP_client` reconnect after the connection drops and
  resume the interrupted transfers, see :ref:`transfer-pause-and-reconnect`.
  The dead session's socket is closed abortively first, so a configured
  ``client_port`` can be bound again — Windows refuses it otherwise)
- ``is_forward_one_to_one``: Default is ``False`` (one upload per file entry
  shared by all accepted targets). Existing routes keep their original shape.

The TCP Client Setup API will initialize all the necessary 
parameters and resources for the TCP client.

*Note: In the main class of the TCP client setup API, 
we initialize the `start_TCP_client` method to set up 
all functions which are needed in the TCP client, 
including connecting to the server, handling incoming 
messages, and managing user input.* 

*Note: By default ``TCP_Client_Base.__init__`` calls 
``start_TCP_client()`` to connect and enter interactive 
mode. If you set ``is_extend_command=True``, the 
instance will not auto-start and you should call 
``start_TCP_client()`` manually when ready.*

*Note: If you set ``is_wait_server=True``, the ``timeout`` 
parameter must be ``None``. The constructor will raise 
a ``ValueError`` if ``is_wait_server`` is ``True`` and 
``timeout`` is not ``None``.*

.. code-block:: python

    def start_TCP_client(self: Self) -> Any:
        ...

``start_TCP_client()`` calls
:meth:`~PyFlow.network_api.connect_tcp.TCP_Client_Base.connect` to establish
the control connection. Calling ``connect()`` again on an open client replaces
the previous session: the old socket is retired before the new attempt. This
also lets the client try its configured local port again on reconnect.

Secondly, according to the ``self.is_input_command_in_console`` 
parameter, we will either start the interactive input loop 
(`interactive_mode`) or simply keep the connection alive 
(no console input).

After that, if the interactive mode is enabled, the client 
will read user input from the console and send messages 
to the server until the connection is closed.

Connection attempts and retries
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

The first attempt is immediate. If the server refuses the connection or the
attempt times out, ``is_wait_server=True`` makes ``connect()`` wait one second
before its next attempt. With ``is_wait_server=False``, ``connect()`` does
not retry that failure. The outer ``start_TCP_client()`` loop can still retry
when ``is_auto_reconnect=True``; it uses one interruptible one-second delay,
not an additional delay on top of an inner retry for the same failure.
With auto-reconnect off, a connection failure on a still-open instance ends
the driver with an error; an explicit terminal close ends it quietly.

A conflict on a fixed, nonzero **local** control port is different: the client
makes one immediate fallback to an OS-assigned source port, still dialing the
same server. A local port of ``None`` or ``0`` is already OS-assigned. A
remote refusal or an unrelated socket error does not trigger this fallback.

A TCP connection at the peer is not yet a successful client startup. The
client first hands its connected socket to a receive thread and sets
``running``. That reader must be active to receive the server's encryption-mode
announcement. A mismatch, EOF before the announcement, or a silent peer that
reaches the negotiation timeout is a terminal refusal. An ordinary disconnect
**after** successful negotiation is not terminal and can trigger auto-reconnect.

For shutting down the client, the `close` method is defined as:

.. code-block:: python

    def close(self: Self) -> None:
        ...

``close()`` is terminal for the client instance. It stops listener delivery,
retires either a socket still being connected or the published control session,
and releases the active session's built-in transfer resources. A manual range
stops issuing ports at that point; if any ports are still on loan, its registration
remains until the last one is returned.
An external caller waits for accepted custom workers
and the receive thread, then flushes the record stores. The wait has no timeout: a
handler that does not leave a socket wait or otherwise return can keep `close()`
waiting indefinitely. Python does not forcibly terminate handler threads. A pool
worker that calls `close()` starts non-waiting shutdown instead of joining itself;
it exits after its handler returns.

Closing the client wakes a retry delay or mode-negotiation wait; it need not
join an ordinary application thread that is still inside ``connect()``.
A TCP request already issued to the OS may still reach the peer. If close
wins before the socket is published, the client neither adopts that connection
nor starts a reader for it. If close wins during mode negotiation, it retires
the reader and the interrupted attempt cannot start key exchange or recovery.
No later retry or fixed-port fallback opens another socket on that instance.

Nonterminal reconnect keeps the same custom executor. Only terminal close
shuts it down and rejects later ``submit_task()`` calls.

.. _tcp-client-handling-information-api:

TCP Client handling information API
-----------------------------------

The client handling information API documents the core TCP 
client methods that manage the server connection, receive 
raw data, and send messages.

.. note::
   Unlike the server, the client maintains only a single 
   connection and does not provide broadcast or 
   ``send_msg_to_specific_client`` methods.

.. code-block:: python

    def receive_messages(
        self: Self) -> None:
        ...

`receive_messages` is the main background thread function 
in ``TCP_Client_Base``. It is started after a successful 
connection and is responsible for:

- continuously receiving raw bytes from the server socket using `receive_message`
- buffering incoming data until newline-terminated messages are complete
- splitting and processing each message line-by-line
- routing special commands (starting with ``/``) that come from the server to `handle_server_command`
- printing every received line to the console with a ``[server]`` prefix
  (command lines included, after ``handle_server_command`` has processed them)
- unwrapping forwarded lines (``/send_msg_from``) so a message another client
  forwarded here is attributed to its author
- handling connection resets and other socket errors, and cleaning up when the server closes the connection

.. code-block:: python

    def handle_server_command(
        self: Self,
        command: Any,
        control_socket: Any=None) -> None:
        ...

In `handle_server_command`, the client processes built-in 
commands sent by the server, such as:

- ``/client_alloc_port_range``: selects the port policy for the connection
  that received the line. If dispatching a delayed line, pass its original
  ``control_socket``; omitting it means the current socket.
- ``/server_file_transfer_port <port> <fid> <stamp>``: four-token listener reply,
  dispatched only to the registered actual control socket and FID. Unmatched or
  late replies are discarded without cache or fallback. Each negotiation has one
  terminal port or error reply. A sent request timed out or cancelled without a
  terminal reply leaves that FID unresolved and blocked on this session; other
  FIDs and commands continue. Natural disconnect clears session-owned waiters,
  unresolved marks, pending listeners and data sockets; reconnect can resume the
  same stable FID. Data or ACK failure does not disconnect healthy control.
- ``/file`` and ``/file_folder``: server-initiated requests retain their fields
  and trailing sender FID; public-key requests use ``/crypto_pub_key <fid>``.
- ``/crypto_mode``, ``/crypto_key_exchange``,
  ``/crypto_key_exchange_ack``, ``/crypto_reject``,
  ``/crypto_pub_key``, ``/crypto_ready``: the encrypted-channel
  handshake messages; a ``/crypto_mode`` mismatch closes the connection.
- ``/pause_trans <fid> <type> <issuer_role>``,
  ``/start_trans <fid> <type> <issuer_role>`` and
  ``/forward_error <fid> <reason>``: typed transfer control and FID-scoped
  forwarding failures. The control lines require exactly four tokens. Type is
  ``0`` for ordinary transfers or ``1`` for relay legs; issuer role is ``0``
  for the data sender or ``1`` for the data receiver. Forward uploads use the
  common ``/server_file_transfer_port`` reply; no ``/forward_upload`` line.
- ``/resume_trans <fid> <offset> <origin> <target>``: the sole resume command,
  with shell-quoted tuple endpoints. Only an origin matching this control
  connection's own identity may resume a local upload. The existing upload row
  supplies the source path; a non-server target is replayed through the server
  with its stable upstream fid. The receiver's retained full path handles folder
  items without copying directory or destination metadata at the source.
  Public ``resume_trans`` calls return ``True`` for a newly reserved worker;
  busy and duplicate calls return ``False`` without closing the owner. Use
  ``start_trans`` for a paused live connection. Receiver requests wait for old
  receive cleanup, including ``finally`` and file closure, then read the actual
  disk size. Offsets are nonnegative integers only; there is no ``?`` query or
  ``None`` parser/formatter offset.
  For forwarded recovery, Server first waits for every old owner of the
  original route to finish naturally, without forced teardown. It then directs
  independent per-Target Source-to-Server-to-Target streams using each actual
  offset. Each has its own progress, resources and failure handling; one body
  or final ACK cannot block another Target, including a late arrival. Only
  port negotiation on the same actual Server socket plus fid is briefly
  serialized, not body transfer or final ACK. Workers retain their admitted
  control socket; stable fids, paths and persistence schema do not change.
  Source arbitrates global pause/start for all live task owners; the final
  owner releases shared control state. A real Target ACK marks only that
  Target; no intermediate stream fabricates a whole-route ACK or deletes the
  Source task row. All accepted Targets must really acknowledge for task
  success. Source disconnection leaves requests queued at Server; Target
  disconnection discards its old-socket request and requires a new actual disk
  offset after reconnect. There is no automatic retry, and one Target's failure
  does not cancel siblings. Strict same-session/fid generation isolation remains
  deferred; C5 self-target rejection and C6 combined acceptance are later stages.

After all Targets really ACK, a ``False``/exception writing the upstream ACK
retains the Server route and Source's shared upload row. For C4, Source calls
``resume_trans(original_target, upstream_fid, total)`` explicitly. ``True`` means
worker registration, not completion; a live owner, including ``finally`` cleanup,
returns busy without closing or queueing, so repeat explicitly after it exits.
Only Source connects to Server, exchanging the existing port reply, complete
filename/size header and final ACK with zero body bytes. Offset must equal the
size in this attempt's header exactly. No Target leg or body replay is created;
the original Target may be offline. Server uses its existing
``originator``/``targets``/``completed`` route, not historical name/size/hash
validation or a new byte-progress/terminal-state table. False/exception retains
state; successful ACK write removes only the owning route, and Source removes
its shared row only when it observes that ACK. Reloading existing snapshots
still requires this explicit action, without automatic retry, TTL or schema/wire
changes. A successful Server ACK write lost before Source receives it remains
ambiguous. Ordinary transfers, C3 and global pause/start are unchanged. The
control-layer extension leaves Source ``file_transfer_mode`` and ``_send_file``
unchanged; see :ref:`transfer-pause-and-reconnect`.

For a new relay upload, the source client allocates the upstream FID before it
sends ``/forward_item ... fid=<fid>``. The server returns that same upstream FID
and allocates a separate child FID for each target. A resume includes
``resume=<offset>``, including ``resume=0``, and reuses the existing route.

If you have registered custom commands using the command 
extension API, `handle_server_command` will also check 
if the incoming command matches any registered handler 
and execute it accordingly.

*Note: For more details of the command extension API, 
see the :ref:`tcp-client-command-api` section.*

Closing the connection when the server goes away is not part of
`handle_server_command`: it is `receive_messages` that reports the
disconnect and clears ``self.running``.

.. code-block:: python

    def receive_message(
        self: Self,
        client_socket: Any,
        msg_length: Int) -> Any:
        ...

`receive_message` is identical to the server version: 
it reads up to ``msg_length`` bytes from the given 
socket and returns the raw byte payload. Message decoding 
and newline framing are handled by the caller.

.. code-block:: python

    def send_message(
        self: Self,
        client_socket: Any,
        message: Any,
        is_send_raw: bool = False) -> True|False:
        ...

`send_message` sends data from the client to the server.
It verifies the client is still running and the socket is valid, then:

- accepts both ``str`` and ``bytes`` message payloads
- trims string payloads and appends a newline if missing
- when the channel is encrypted, writes the payload as frames through the
  secure channel (see the framing description in the ``connect_tcp`` module
  docstring) instead of as plaintext
- with ``is_send_raw=True`` writes a plaintext line even on an encrypted
  channel; this is reserved for the crypto handshake and transfer
  coordination lines
- sends the complete payload with ``client_socket.sendall(data)``
- returns ``True`` on success, otherwise logs the error and returns ``False``
- after a successful write, reports the payload to the send listeners; a
  write to the control socket is also recorded in the sent stores, while a
  transfer socket is only reported. ``is_send_raw`` lines are neither
  reported nor recorded, and ``bytes`` payloads are reported but not recorded

The client also provides an interactive input loop (`interactive_mode`) 
that reads user input from the console and sends messages 
to the server.

.. _tcp-client-event-listener-api:

TCP Client event listener API
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

External code can observe traffic without replacing the
protocol loop:

.. code-block:: python

    def add_message_listener(self, listener)
    def remove_message_listener(self, listener)
    def add_send_message_listener(self, listener)
    def remove_send_message_listener(self, listener)
    def add_file_listener(self, listener)
    def remove_file_listener(self, listener)

``add_message_listener`` registers ``listener(sender_id, message)`` for
every complete inbound control line. Lines are newline-delimited, stripped,
and empty lines are skipped; commands (including the crypto handshake lines)
are included, so the listener observes all inbound traffic while line
dispatch continues unchanged. A message another client forwarded here
through the ``/send_msg_from`` envelope is reported as its payload, not the
envelope. Raw chunks read from a non-control socket (file transfer,
forwarding, temporary connections) are reported to the same listeners as
``bytes``: one callback per read or decrypted chunk, with no line or frame
alignment. ``sender_id`` is the peer endpoint of the socket that produced
the event: the forwarding/origin client's ``"ip:port"`` for a forwarded
message, ``None`` for a direct push from the server, and that temporary TCP
connection's ``"ip:port"`` for a side-channel chunk (not the control server
address). Control lines are ``str``; side-channel chunks are ``bytes``.

Threading: control-line callbacks run on the client receive thread; raw
side-channel chunks and file callbacks run on the thread that reads or
transfers that socket; send callbacks run on the thread that calls
`send_message`. Callbacks may run concurrently for different sockets, and
send callbacks for concurrent sends on the same socket may also overlap;
they must be thread-safe. Per-socket inbound order is preserved,
cross-socket order is not.

``add_send_message_listener`` registers ``listener(target_id, message)``
and calls it synchronously on the sending thread after every payload that
`send_message` writes successfully, for ``str`` and ``bytes`` alike.
``str`` payloads are reported stripped of leading/trailing whitespace;
``bytes`` are reported unchanged. ``target_id`` is the peer endpoint of the
socket that performed the write: the server's ``"ip:port"`` for the control
socket, or the temporary TCP connection's ``"ip:port"`` for a file/forward
side channel. Lines written with ``is_send_raw=True`` and internal protocol
frames such as the ECDH public-key publication are never reported.

When several threads call `send_message` on the same socket, the socket
writes remain serialized, but the send-listener callbacks are not guaranteed
to run in the same order as the wire writes. This affects observation order
only: it does not change socket write order, receive order, or file data
integrity. Callers that need a strict observation order must serialize their
own `send_message` calls.

``add_file_listener`` registers
``listener(full_path, name, size, command)`` and fires once after a file
sent by the server (a direct send, or a forwarded item) has been fully
written to disk. ``command`` is the wire command that triggered the
transfer, so protocol pushes such as ``/crypto_pub_key`` can be recognised.
The callback runs on the transfer thread and fires before the completion
sign is sent; it does not wait for the server's ACK. Per-chunk progress is
reported to the message listeners as ``bytes``, not by this callback. For
``/crypto_pub_key`` the callback runs before the server key is registered; a
listener must not move or delete the file.

Listeners must not block, and an exception inside one is logged and
swallowed. The ``remove_*`` counterparts unregister a listener and ignore
unknown ones; add/remove take effect for subsequent notifications, while a
notification already in progress may still run. ``close()`` stops new
delivery, clears the listener lists, shuts down the socket and joins the
receive thread (unless called from that thread), so no control-line callback
starts after it returns. A side-channel/file callback already past the
stopped check on a transfer thread, or a send callback already running on
another thread, may still finish. With ``is_auto_reconnect`` a reconnect
through ``_release_client_socket()`` keeps the listeners for the next
session; only the terminal ``close()`` clears them. Listener lists are per
instance and are not replayed; after ``close()`` create a new instance to
register listeners again.

Control traffic is also kept per peer socket in four stores, each value a
list of ``[content, timestamp]`` pairs:

- ``messages_dict``: inbound plain-text lines (lines not starting with ``/``)
- ``events_dict``: inbound ``/`` commands, including the ``/send_msg_from``
  envelope of a forwarded message
- ``sent_messages_dict`` / ``sent_events_dict``: the same split for payloads
  written to the control socket

Only the control socket is recorded. Transfer chunks, transfer sign tokens
and ``bytes`` payloads are never recorded. When a store reaches
``max_dict_size`` (64 KiB) it is flushed to ``messages_log.json``,
``events_log.json``, ``sent_messages_log.json`` or ``sent_events_log.json``
under ``network_api/.Flow`` and cleared; ``close`` flushes all four stores.

.. _tcp-client-encrypted-channel-api:

TCP Client encrypted channel API
--------------------------------

When the client is created with ``is_enable_encrypto=True`` (the default),
it performs an RSA public-key exchange with the server immediately after
connecting, before any message content is encrypted.

Key material
^^^^^^^^^^^^

- If a parseable PEM private key exists at ``~/.ssh/id_rsa`` it is reused;
  otherwise a fresh RSA-2048 keypair is generated into
  ``network_api/.Flow/pvt_key``
  (``client_priv.pem`` / ``client_pub.pem``). An ``~/.ssh/id_rsa`` that
  cannot be parsed is skipped, not reported.
- The public-key file next to the private key is re-derived from the private
  key on every load: if it is missing or does not match the key in use (a
  rotated ``~/.ssh/id_rsa``, a hand-edited pair) it is replaced, so the
  exchanged public key always belongs to the private key that encrypts and
  decrypts. An identical file is left untouched, which keeps a second instance
  from replacing a file another process has open for reading (Windows rejects
  ``os.replace`` with EACCES while a handle is open).
- A user-supplied keypair can be forced with ``is_custom_keys =
  [pub_key_path, pvt_key_path]``: both files must exist, parse as PEM and
  pair with each other (a probe encrypted with the public key must decrypt
  with the private key); an invalid pair is ignored and the default lookup
  is used.
- Public keys received from the server are cached in
  ``network_api/.Flow/pub_key`` as ``server_<ip>_<port>.pem`` (the server
  endpoint the key came from; ``:`` is replaced with ``_`` so IPv6 literals
  are safe on every platform, including Windows).

Anti-MITM identity check (TOFU)
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Every connection re-exchanges public keys in plaintext, and each side
records the peer in ``network_api/.Flow/pub_key/pub_key.json``: the object
key is the endpoint the peer is reachable at written as a string —
``str((ip, port))``, e.g. ``"('127.0.0.1', 65432)"``, since JSON object keys
are strings — the
value is ``[<sha256 of the public key PEM>, <public key PEM>]``.

- First connection from an endpoint: the key is recorded and trusted
  (trust on first use).
- Later connection presenting the *same* key: accepted. If the endpoint
  changed (dynamic IP / user-changed port) the record is moved to the new
  ``(ip, port)`` instead of being duplicated.
- Later connection presenting a *different* key for an already-recorded
  endpoint: the connection is rejected (``/crypto_reject`` is received and
  the client closes).

The client-side record is keyed by the fixed server address, so a server
that changes its public key (for example a MITM substitution) is always
rejected on later connections. To reset trust (rotated keys, new server),
delete the ``pub_key.json`` entry (or the whole file).

Handshake
^^^^^^^^^

Right after connecting, the client announces its encryption mode with a
plaintext ``/crypto_mode <0|1>`` and waits up to 10 seconds for the server's
answer; a mode mismatch closes the connection. It then sends a plaintext
``/crypto_key_exchange <client-nonce>``
greeting; the server replies with
``/crypto_key_exchange_ack <server-nonce> <need-client-pub> <force>``. Both
(plaintext) and TOFU-check the received key. Both sides switch to
encrypted mode only after ``/crypto_ready`` has been received from the
peer (so plaintext and framed traffic never interleave on a connection),
then each announces frame readiness with a plaintext
``/crypto_frames_start`` and publishes its ephemeral session ECDH public
key as a ``/crypto_ecdh_pub`` line inside an RSA frame; frames are sent
only once both announcements have been seen. On
later connections the keys are re-exchanged and TOFU-checked again; the
exchange is never skipped, only the identity check short-circuits for
known keys. Public-key pushes are only accepted while a handshake is in
progress, so an arbitrary unauthenticated server cannot poison the
registry.

Replay protection
^^^^^^^^^^^^^^^^^

The handshake exchanges a random session nonce, and every encrypted message
travels in a frame — ``magic | type (1) | body length (4) | body`` with
``<sender-nonce>|<seq>|`` at the start of the body. Frame type 1 carries a
small text payload as chunked RSA-OAEP ciphertext (the historic wire
encoding); type 2 carries everything else, including all binary and file
data, as a ``pf_ecdh_seal`` blob (AES-256-GCM keyed by the session's
ephemeral ECDH keypair, with ``<nonce>|<seq>`` bound as AAD). The receiver
reads the type from the frame instead of inferring the algorithm from the
payload length, and sequence numbers are per socket and cover both frame
types. The receiver drops a frame whose
nonce does not match the current session (replayed from an
older connection) or whose sequence number is not the expected one
(replayed within the session / out of order); both counters
reset when the socket flips to encrypted mode after a (re-)exchange.

Encrypted transfer connections
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

File and folder transfers, forwarded items and the forward relay run on
temporary TCP connections. The listening side stamps each leg with its mode
and a fresh nonce in the common port advertisement
(``/server_file_transfer_port <port> <fid> <stamp>``). With
``is_enable_encrypto`` enabled, both sides then frame that connection exactly
like the control channel, with the same session key material, so file contents,
names and sizes no longer cross the wire in the clear. Public-key pushes stay
plaintext because they carry the keys the session is built on. A leg whose
stamp promises encryption is aborted when key material is not ready rather than
silently downgraded.

Decode verification and key rotation
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Every encrypted plaintext carries the fixed suffix ``_VALID`` (separated by
``_``). If a message cannot be decrypted, or the suffix is missing, the
socket drops out of encrypted mode, the local key is reloaded, and a forced
``/crypto_key_exchange`` restarts the handshake so both sides re-push their
current public keys. The re-exchange itself re-runs the TOFU check: a peer
whose key did not change is accepted again, while a peer presenting a
*different* key for a recorded endpoint is rejected (see the TOFU section
above). A user who intentionally rotates a keypair must delete the stale
``pub_key.json`` entry (or the whole file) on the peer side to re-trust the
new key.

Re-exchanges are circuit-broken: after ``MAX_DECODE_FAILURES`` (3)
consecutive decode failures the connection is closed instead of
re-exchanging, so a garbage-injection or persistent-mismatch storm cannot
spin the loop forever. Genuine peer traffic (messages and commands other
than the protocol's own handshake/coordination lines) resets the counter.
Frames the peer had already sent when this side dropped out of encrypted
mode are stale: they cannot be authenticated any more, so they are consumed
and dropped — they neither surface as messages nor reset the counter.

.. _tcp-client-command-api:

TCP Client command API
----------------------

The client supports both built-in commands that the user can 
type in the console, and a command extension API similar to 
the server. The main entry point for incoming server commands 
is `handle_server_command`, while user-typed commands are 
processed in `interactive_mode`.

The client supports two modes of operation: interactive console 
input (when ``is_input_command_in_console`` is ``True``) or 
programmatic control (when it is ``False``).

Built-in client console commands (user-typed) include:

- ``/quit``: sends a quit message to the server and closes the connection.
- ``/send_msg <message...>``: sends the second token of the line as a chat
  message (``send_message_to_server`` drops the command name and sends only
  the next token).
- ``/file <file_path>``: starts a file transfer from client to server.
- ``/multiple_file <file1> <file2> ...``: sends multiple files from 
  client to server, one sender thread per file, at most ``max_thread_num``
  of them at a time.
- ``/file_folder <folder_path>``: sends an entire folder from 
  client to server, preserving the directory structure.
- ``/multiple_file_folder <folder1> <folder2> ...``: sends multiple 
  folders from client to server.
- ``/forward_file``, ``/forward_folder``: native Client-only streamed forwarding.
  Their shared per-file entry refuses the Client's own complete control
  endpoint before creating an upload row, allocating a FID or sending a relay
  request. Mixed lists skip only self; same IP/different port and different
  IP/same port remain valid. The actual control socket identifies self; a
  configured host alias must resolve to that IP (wildcard aliases its actual
  port). A configured IP not used after no bind or bind fallback is not self.
  Web file/folder forwarding and retained-row replay use the same check;
  rejected replay keeps the existing row, and a resume boolean remains worker
  registration rather than success. Server console use is refused.
- ``/forward_send_msg``: native Client-only message forwarding; its existing
  target rules are unchanged by the file/folder self-target guard.

Ctrl-C and EOF close the connection, send a final ``/quit`` and wait
0.5 seconds before the process ends.

*Note: Unlike the server, the client does not have built-in 
``/help``, ``/time``, or ``/clients`` commands because those 
are typically handled by the server. The client's ``/help`` 
command is not implemented; users should refer to the server 
documentation for available commands.*

A user-typed line that is not built-in and not a registered custom command
is sent to the server as a chat message, and the client logs
``Unknown server command: <line>`` for it (so plain chat text is echoed
with that wording too).

*Note: a custom command is matched against the first token of the line, so a
handler registered for ``/mycmd`` runs when the user types ``/mycmd ...``.*

The command extension API for the client is defined as:

.. code-block:: python

    def register_command(self, command_name, handler, where_to_run, run_in_thread=False)
    def call_extension_functions(self, command)
    def submit_task(self, func, *args, **kwargs)
    def create_temporary_server(self, handler, port=None, max_connections=1)
    def create_temporary_client(self, server_host, server_port, bind_port=None, on_data=None)

The arguments of the `register_command` function are the same 
as on the server side:

- ``command_name``: The name of the command to register 
  (should start with a slash, e.g., ``/mycmd``).
- ``handler``: The function to call when the command is received. 
  The handler must accept three parameters: ``client_socket``, ``client_address``, and ``command``.
- ``where_to_run``: Specifies where the command should be executed. 
  Valid values are ``"server"`` (command sent from the server) or ``"client"`` (command typed in the client's console).
- ``run_in_thread``: A boolean indicating whether to run the handler 
  in a separate thread from the thread pool.

It returns ``False`` when ``where_to_run`` is neither ``"server"`` nor
``"client"`` (nothing is registered then); on success it returns ``None``.

`call_extension_functions` runs one registered command's handler
straight from code, on the client as on the server; the command's
first token selects it, exactly as it does for a typed line.

*Note: The client stores registered commands in the same 
structure as the server: ``self._custom_handlers = [{}, {}]``, 
where index 0 is for commands coming from the server, and 
index 1 is for commands typed in the client console.*

The client also provides the `submit_task` method to submit 
functions to its internal thread pool executor, and 
`_execute_custom_handler` to safely execute registered 
handlers with error handling.

`submit_task()` uses bounded per-instance admission up to ``max_custom_workers`` and
returns the actual ``concurrent.futures.Future``. Each accepted future returns its
slot once on completion, failure, or cancellation. When terminal `close()` begins,
capacity waiters are woken and rejected with ``RuntimeError``; new submissions are
also rejected.

Temporary server and client creation
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

The client also includes temporary TCP server and client 
creation APIs. They are similar to those in the server class 
but use `self.client_host` as the local binding address.

.. code-block:: python

    def create_temporary_server(
        self: Self,
        handler: Any,
        port: Any=None,
        max_connections: Any=1) -> Any:
        ...

`create_temporary_server` binds to ``(self.client_host, port)``. 
If ``port`` is ``None``, it calls ``self.palloc()`` to obtain 
a port (``0`` in automatic mode, letting the OS choose, or a range
port in manual mode). A full manual range means wait, not failure. If the
borrow is cancelled by ordinary session loss, setup raises ``RuntimeError``.
It returns ``(port, server_thread, stop_event)``. Use the returned ``port`` to
connect: it is the replacement after a manual bind retry, or the actual
OS-assigned port when the listener binds to ``0``.

.. code-block:: python

    def create_temporary_client(
        self: Self,
        server_host: Any,
        server_port: Any,
        bind_port: Any=None,
        on_data: Any=None) -> Any:
        ...

`create_temporary_client` connects to the specified server. 
If ``bind_port`` is given, it binds to ``(self.client_host, bind_port)``. 
If ``bind_port`` is ``None``, it calls ``palloc()`` and binds on ``self.client_host``
before connecting: ``0`` lets the OS choose, and a manual loan stays in its
session's range. If allocation is cancelled, it closes the pending socket and
raises ``RuntimeError`` without connecting. On success it returns a tuple
``(client_sock, recv_thread, stop_event)``.

Both helpers roll back their manual loan if setup fails. An established extension
socket can outlive its control session. Setting ``stop_event`` requests shutdown;
joining the worker waits for its call to ``close()``, not for streams held by the
extension. For a temporary outbound socket with a manual loan, that loan is
returned only after both the socket and all its ``makefile()`` streams close,
even if the worker has already seen EOF. Do not call ``pfree()`` for this loan.
Such sockets do not support ``dup()``, ``detach()`` or Windows ``share()``. An explicit
``port`` or ``bind_port`` is bound directly, not borrowed or returned on the
caller's behalf. Likewise, an override of ``palloc()`` that supplies a number
without taking a loan from the client registry must manage its own return.

These methods allow the client to act as a temporary server 
or to spawn a separate client connection for auxiliary tasks 
(such as file transfers), without interfering with the main 
connection.

TCP Client console commands (interactive mode)
-----------------------------------------------

When the client is started with ``is_input_command_in_console=True`` 
(the default), the `interactive_mode` method is invoked. 
This method reads lines from standard input and processes them.

Supported console commands (user-typed) include:

- ``/quit``: closes the connection and exits the client.
- ``/send_msg <message...>``: sends the second token of the line to the server
  as a chat message.
- ``/file <file_path>``: sends a single file to the server.
- ``/multiple_file <file1> <file2> ...``: sends multiple files to the server, one thread per file, limited to ``max_thread_num`` at a time.
- ``/file_folder <folder_path>``: sends an entire folder to the server, recursively.
- ``/multiple_file_folder <folder1> <folder2> ...``: sends multiple folders to the server.
- ``/transfers``: prints this client's local memory rows and separate persisted
  transfer snapshot as JSON. It is handled locally, never sent to the server,
  and accepts no arguments.
- ``/forward_file``, ``/forward_folder``, ``/forward_send_msg``: the
  forwarding extension's console commands.
- Any other non-empty line is sent as-is to the server — the same path chat
  text takes.

.. note::
   The client does not have a built-in ``/help`` command. 
   Please refer to the server's help for available commands 
   (e.g., by typing ``/help`` after connecting to the server).

A line registered with ``register_command(..., where_to_run="client")``
runs when its first token matches a registered name; handlers registered with
``where_to_run="server"`` match the first token of the lines the server
sends.

*Note: The client logs ``Unknown server command: <line>`` for any line it
did not recognise, including plain chat text, because those lines take the
same fallback path.*

Example interactive session::

    connecting to 127.0.0.1:65432...
    connect success! type '/help' to get help.

    Hello server
    [server] msg send: Hello server
    /file mydoc.txt
    [server] file mydoc.txt received
    /quit
    connection closed

TCP Client file transfer API
----------------------------

The TCP client contains a file transfer subsystem that supports 
both client-to-server and server-to-client transfers, using 
the same underlying protocol as the server.

As with the server documentation, only the list of APIs is 
provided here. For detailed internal flow, please refer to 
the server documentation or the source code.

The file transfer API for the client includes:

The basic function for client-to-server file transfer is:

.. code-block:: python

    def file_transfer_client_recv_client_start(self, message, file_folder_abspath)
    def file_transfer_client_recv_client_start_thread(self, message, file_folder_abspath=None)
    def folder_file_transfer_client_recv_client_start(self, message)
    def multiple_file_transfer_client_recv_client_start(self, message)
    def multiple_folder_file_transfer_client_recv_client_start(self, message)

The non-``_thread`` versions take the destination folder as a required
argument (the ``_thread`` wrappers default it to ``None``, which means the
default transfer folder).

For server-initiated transfers (server-to-client), the client 
provides these handlers:

.. code-block:: python

    def file_transfer_client_recv_server_start(
        self, client_id, client_socket, command, new_save_path=None, file_name=None)
    def file_transfer_client_recv_server_start_thread(self, client_id, client_socket, command)
    def file_folder_transfer_client_recv_server_start_thread(self, command, client_id, client_socket)

The low-level receive mode function is:

.. code-block:: python

    def file_transfer_mode_recv(
        self, server_file_address, server_file_port, client_socket,
        client_id, new_save_path, file_name, command)

And the low-level send mode function is:

.. code-block:: python

    def file_transfer_mode(
        self, filename, server_address, server_port, client_port,
        control_socket=None, crypto=None, fid=None, peer=None, resume_offset=0,
        trans_type=0)

``((host, port), fid)`` keys the leg in ``file_upload_progress``. Ordinary
senders use ``trans_type=0``; forwarding callers pass ``trans_type=1``.
``pause_trans(fid, peer=None, *, trans_type, direction)`` and
``start_trans(fid, peer=None, *, trans_type, direction)`` require both keyword
arguments. ``direction`` describes the local data role: ``0`` sender or ``1``
receiver. These methods apply local control and notify the server. An omitted
``peer`` selects the current server; an explicit peer may use its configured
address or concrete control endpoint, not the logical forwarded target. Control
identity is canonicalized to ``((client.host, client.port), fid, trans_type,
local_role)`` independently of the progress row's logical receiver.

The ordinary sender, or the relay Source, owns confirmed pause state. Target
requests travel through Server to Source and affect the whole route; any
participant can request start. Notifications are asynchronous and ordered per
leg. Server-buffered bytes and Target disk writes continue while user-paused.
Start cannot bypass Server's pressure gate and uses
the same data socket without a new handshake or seek. A registered sender
change or receiver request returns ``True``, not a peer ACK. Known duplicates
return ``False`` for ordinary legs; relay receiver requests may repeat because
another participant's opposite request can still be in flight. A preset
sender pause returns ``False`` before registration. Pause is runtime-only. See
:ref:`transfer-pause-and-reconnect` for details. The upload value's ``peer``
is the original receiver; ``resume_offset`` continues the interrupted file from
the byte the receiver already holds.

For a forwarded upload, the server forwards the existing final data-ACK marker
after the full input stream and all accepted target ACKs complete. The source
keeps its existing upload row unless its original final-ACK wait observes that
marker. The wait is 30 seconds plus 10 seconds per 100 MiB; a long pause or
slow delivery can outlast it, and a lost ACK conservatively retains state. No
separate receipt or retry protocol is used. Direct transfer and public-key
confirmation remain data-ACK based. The server retains the upstream/child IDs
and full target mapping. Transient ownership admits one recovery per upstream
FID; another target's request is rejected while that source is live or reserved.
After cleanup it must be requested again; no active-source queue is retained.

We recommend that for client-to-server file transfers, 
you use the console commands (``/file``, ``/file_folder``, 
etc.) rather than calling these APIs directly, because 
the console commands already handle threading and semaphore 
limits correctly. If you need to call the API directly, 
use the `_thread` versions (e.g., 
`file_transfer_client_recv_client_start_thread`) to avoid 
blocking the main thread.

*Note: The file transfer API functions follow the same 
handshake protocol as the server: the initiator sends 
a command over the main connection, then a temporary 
port is negotiated, and the actual file data is transferred 
over a separate TCP connection.*

For built-in file transfers using a fixed port supplied directly rather than a
port borrowed by the client worker, the sender's source port is best-effort:
a local ``bind``/``connect`` conflict on a nonzero port retries from an OS-assigned port.
If a receiver's configured nonzero listener port conflicts during ``bind``,
the listener uses port ``0`` and advertises the actual bound port. Port ``0``
already delegates selection to the OS. For a manual loan taken by the worker,
a bind conflict instead returns the contested port and retries within the original
session's range. There is no fallback to port ``0`` for that loan or for an
explicit nonzero port passed to a generic temporary connection helper.

Passing the integer from a separate ``palloc()`` call to ``file_transfer_mode()``
or ``file_transfer_mode_recv()`` selects the fixed-port behavior above. If that
number is taken before the bind, the low-level transfer can fall back to an
OS-assigned port; the caller still owes the original loan. ``palloc()`` itself
does not make this switch. For an extension that does its own socket I/O, use
:ref:`client-create-bound-socket` instead.

Port allocation API
-------------------

The client port allocation APIs are nearly identical to those 
of the server. They allow you to allocate ephemeral ports 
either automatically (by returning 0, letting the OS choose) 
or manually within a configured range.

To configure the port allocation mode, the client reads the
``/client_alloc_port_range`` line the server sends it right after
the connection is accepted. Each new connection starts with its policy pending.
The first valid announcement selects the mode: a positive count sets
``self.is_hand_alloc_port = True`` and starts range registration; ``NO_LIMIT``
selects automatic mode (return ``0``).
An invalid notice leaves the policy unchanged. Repeats do not register twice;
a conflicting notice is logged and ignored. Notices from a retired socket do not apply.

In manual mode the server announces the number of steps in each direction,
not a set of port numbers. The client prefers ``self.port`` (the server port)
as its local ``base``. If necessary it moves the local range, not the remote
address used for transfers or reconnects. Its lower and upper bounds are
``base - self.port_add_step * each_client_port_range`` and
``base + 1 + self.port_add_step * each_client_port_range``.

.. _client-create-bound-socket:

Creating a bound socket for an extension
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Prefer ``client.create_bound_socket()`` over a separate ``palloc()`` and bind.
The TCP socket is already bound on ``client_host``, but not listening or connected.
If a manual port is taken before the actual bind, setup returns that loan and
tries another port in the same session's range. It does not switch to port zero
or to a new control connection. In ``NO_LIMIT`` mode the OS chooses the port.

.. code-block:: python

    with client.create_bound_socket() as listener:
        listener.listen()
        port = listener.getsockname()[1]  # actual port to advertise to the peer
        # Accept connections on this listener.

    sock = client.create_bound_socket()
    try:
        sock.connect(peer_address)
        sock.sendall(data)
    finally:
        sock.close()

Both forms close the socket and return its manual loan exactly once. Do not
call ``pfree()`` for it, duplicate or transfer its descriptor, or pass its port
to a low-level transfer method that creates a second socket. Close any streams
opened with ``sock.makefile()`` as well: they can keep the socket open. An
already bound socket remains usable after the control connection closes.
Creation can wait for the original session's policy or range; do not call it
on the control reader. If that session ends during setup, creation raises
``RuntimeError`` rather than returning an unbound socket.

Borrowing and returning port numbers
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

The main methods for port allocation are:

.. code-block:: python

    def palloc(self: Self) -> int | None:
        ...

On a new client, calling ``palloc()`` before connecting raises ``RuntimeError``.
On a live connection it waits for policy, a complete manual range, or a free
port. Only ``NO_LIMIT`` returns ``0``. In manual mode it tries the additive
direction first, then the subtractive one. Only unprivileged ports that pass
a trial bind on ``client_host`` are lent; the trial does not reserve the socket.
Do not block the control reader in a synchronous listener waiting for allocation.

If the original session ends normally while waiting, ``palloc()`` returns
``None``. If range registration fails while the session is live (for example,
a registry read fails), its borrowers get that exception, not ``None``. If a
registered range becomes entirely privileged, borrowers get ``PermissionError``.
Both errors retire the affected connection; neither changes the policy of a new one.
If removing the old range from the registry also fails, the client logs the
cleanup error and keeps the registration for a later close or reconnect to retry.
The original port error is preserved, and disconnect still saves transfer
progress if the progress file is writable.

Submitted transfers keep their original session when borrowing. A new thread
started by a listener for independent work uses the current connection when
it calls ``palloc()``; it does not inherit the old transfer's session.

.. code-block:: python

    def pfree(
        self: Self,
        port: int) -> None:
        ...

``pfree(port)`` releases a previously borrowed port, not the socket. For an
active manual range it removes the number and adjusts the corresponding cursor.
Return a concrete loan once on the same client, even after reconnect: the last
return from a retired range releases its registration, not the new range.
``pfree(0)`` does nothing.

As with the server, the automatic mode (returning 0) is 
recommended for most use cases because it avoids port 
conflicts and simplifies code. Manual mode is provided 
for environments where port ranges must be strictly 
controlled (e.g., firewalls or testing).

TCP Client APIs table
---------------------

In short, the table of contents of the public APIs
is as follows:

1. The client setup APIs:
    - `TCP_Client_Base`
    - `start_TCP_client`
    - `connect`
    - `close`

2. The client handling information APIs:
    - `receive_messages`
    - `handle_server_command`
    - `receive_message`
    - `send_message`
    - `interactive_mode`
    - `send_message_to_server`

2.1. The inbound event listener APIs:
    - `add_message_listener` / `remove_message_listener`
    - `add_send_message_listener` / `remove_send_message_listener`
    - `add_file_listener` / `remove_file_listener`
    - `messages_dict` / `events_dict` / `sent_messages_dict` / `sent_events_dict` stores

3. The client encrypted channel APIs (see :ref:`tcp-client-encrypted-channel-api`):
    - `_crypto_exchange_thread`
    - `_crypto_after_ack`
    - `_crypto_push_pub_key`
    - `_crypto_process_line`

4. The client command APIs:
    - `register_command`
    - `call_extension_functions`
    - `_execute_custom_handler`
    - `submit_task`
    - `create_temporary_server`
    - `create_temporary_client`

5. The client file transfer APIs:
    - `file_transfer_client_recv_client_start`
    - `file_transfer_client_recv_client_start_thread`
    - `folder_file_transfer_client_recv_client_start`
    - `multiple_file_transfer_client_recv_client_start`
    - `multiple_folder_file_transfer_client_recv_client_start`
    - `file_transfer_client_recv_server_start`
    - `file_transfer_client_recv_server_start_thread`
    - `file_folder_transfer_client_recv_server_start_thread`
    - `file_transfer_mode`
    - `get_transfer_progress`
    - `delete_config`: local allowlisted state-file deletion after shutdown;
      ``is_list_config=True`` returns names without deleting. Discarding progress
      requires a new instance for future connections; file contents are kept.

5.1. The transfer pause and reconnect APIs (see
  :ref:`transfer-pause-and-reconnect`):
    - `pause_trans(fid, peer=None, *, trans_type, direction)` /
      `start_trans(fid, peer=None, *, trans_type, direction)`
    - `resume_trans`

6. The client console commands (interactive mode):
    - `/quit`
    - `/file`
    - `/multiple_file`
    - `/file_folder`
    - `/transfers`
    - `/multiple_file_folder`

See Also
--------

- :doc:`TCP_Server_APIs` — TCP server.
- :doc:`UDP_APIs` — UDP endpoint.
