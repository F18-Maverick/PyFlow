The TCP Server APIs
===================

TCP Server setup API
--------------------

The TCP Server Setup API is used to create a TCP server. 
The server in the protocol is usually used to connect and 
listen to the TCP clients and handle the data from the 
clients.

.. code-block:: python

    class TCP_Server_Base:
        def __init__(
            self: Self,
            host: Any,
            port: Any,
            max_clients: Any,
            port_add_step: Any,
            port_range_num: Any,
            max_file_transfer_thread_num: Any,
            is_hand_alloc_port: Any,
            is_input_command_in_console: Any,
            max_custom_workers: Any,
            is_extend_command: Any=False,
            is_enable_encrypto: Any=True,
            is_custom_keys: Any=None,
            max_mem_buff: Any=2048,
            recv_messages_chunk_len: Any=4096,
            file_transfer_chunk_len: Any=65536,
            is_asynic_clients_io: Any=False,
            is_debug: Any=False,
            is_print_log: Any=True,
            is_enable_file_transfer_progress_bar: Any=True,
            is_enable_real_time_network_speed: Any=True) -> None:
            ...

The TCP Server Setup API is defined in the ``TCP_Server_Base`` class.
The parameters of the ``__init__`` method are as follows:

- ``host``: The host IP address to bind the TCP server to.
- ``port``: The port number to bind the TCP server to.
- ``max_clients``: The maximum number of concurrent clients the server can handle
  (ignored when ``is_asynic_clients_io`` is ``True``).
- ``port_add_step``: The step size for incrementing the port number.
- ``port_range_num``: The number of ports to check in the range.
- ``max_file_transfer_thread_num``: The maximum number of threads for file transfer operations.
- ``is_hand_alloc_port``: A flag indicating whether to manually allocate the port.
- ``is_input_command_in_console``: A flag indicating whether to input commands in the console.
- ``max_custom_workers``: The maximum number of custom worker threads.
- ``is_extend_command``: A flag for extension protocols. With ``False`` (the
  default) the constructor starts the server itself by calling
  ``start_TCP_Server()``; with ``True`` it does not, so an extension can
  register its commands first and start the server later.
- ``is_enable_encrypto``: A flag indicating whether the messages exchanged with
  clients are RSA-encrypted (see :ref:`tcp-server-encrypted-channel-api`).
- ``is_custom_keys``: An optional ``[pub_key_path, pvt_key_path]`` pair of
  user-supplied RSA keys. Both files must exist, parse as PEM, and pair
  with each other; an invalid pair is silently ignored and the default
  key lookup is used instead (``None`` keeps the default lookup).
- ``max_mem_buff``: Shared queue budget for all native file and folder relays
  on this server, in MiB (default 2048). Each downstream copy of a header or
  body segment counts until its send returns or the copy is discarded. When
  the shared budget is full, readers wait without changing user pause/start
  state. This limits pending delivery bytes, not total process RAM.
- ``recv_messages_chunk_len``: The number of bytes read per receive on the
  control connection, covering commands and messages. The default is 4096.
- ``file_transfer_chunk_len``: The chunk size in bytes for streaming a file
  or folder transfer in either direction. The default is 65536 (64 KiB).
- ``is_asynic_clients_io``: A flag indicating whether clients are served by
  asyncio coroutines on one event loop instead of one thread per client. It
  lifts the ``max_clients`` limit, so a single server can hold thousands of
  concurrent connections.
- ``is_debug``: A flag selecting how much detail is logged. With ``False``
  (the default) the server logs command content and execution results only;
  with ``True`` it also logs the key steps of the execution process.
- ``is_print_log``: A flag indicating whether the server logs at all. With
  ``False`` it prints nothing, whatever ``is_debug`` says.

- ``is_enable_file_transfer_progress_bar``: A flag indicating whether every
  running file transfer is tracked in ``file_recv_progress`` (downloads) and
  ``file_upload_progress`` (uploads). Each entry is a
  ``[transferred bytes, total bytes, current speed, local file path, peer]``
  list. Downloads use integer fid keys; uploads use ``(receiver, fid)`` keys,
  where receiver is the actual control-channel peer's ``(ip, port)``.
  The value's ``peer`` remains the original sender (downloads) or logical
  receiver (uploads), not a forwarding relay. It is the concrete endpoint of
  the control connection each leg used; resume identity compares that endpoint
  and accepts the configured address as an alias, so a wildcard bind or a host
  alias does not change it. The entry is removed once the transfer ends;
  an interrupted one keeps its entry (and its partial file) so the reconnect
  logic can resume it.
  ``file_trans_progress_file`` names the file under the protocol's ``.Flow``
  directory these stores are written to when a connection drops.
  Upload JSON keys encode ``[receiver, fid]`` as compact JSON strings.
  Older bare upload-id snapshots are rejected and preserved, not migrated.
  Forward routes are persisted once per upstream fid in ``relays``, with an
  original sender, the full receiver/fid target mapping and ``completed`` peers.
  Only unresolved targets have receiver-scoped reverse indexes after load;
  loading never replaces live owners. Unsupported older server relay schemas
  and invalid completion sets are rejected and preserved, not auto-migrated.
- ``is_enable_real_time_network_speed``: A flag indicating whether the
  protocol's real-time network speed is measured. With ``True`` (the default)
  every send and receive — the control layer and every temporary connection,
  file transfers included — feeds ``upload_network_speed`` and
  ``recv_network_speed`` (bytes per second, a rolling average over
  ``NETWORK_SPEED_WINDOW`` seconds). With ``False`` nothing is measured and
  every speed value is ``None``.

All parameters have default values:

- ``host``: Default is ``'127.0.0.1'``
- ``port``: Default is ``65432``
- ``max_clients``: Default is ``10``
- ``port_add_step``: Default is ``1``
- ``port_range_num``: Default is ``100``
- ``max_file_transfer_thread_num``: Default is ``10``
- ``is_hand_alloc_port``: Default is ``False``
- ``is_input_command_in_console``: Default is ``True``
- ``max_custom_workers``: Default is ``10``
- ``is_extend_command``: Default is ``False`` 
  (when ``True``, ``__init__`` will not call ``start_TCP_Server()`` automatically)
- ``is_enable_encrypto``: Default is ``True`` 
  (when ``True``, client connections go through an RSA public-key exchange
  and all subsequent messages are encrypted)
- ``is_custom_keys``: Default is ``None`` 
  (a ``[pub_key_path, pvt_key_path]`` list uses a user-supplied keypair
  instead of the default ``~/.ssh`` / generated keys)
- ``recv_messages_chunk_len``: Default is ``4096``
- ``file_transfer_chunk_len``: Default is ``65536`` (64 KiB)
- ``is_asynic_clients_io``: Default is ``False``
  (when ``True``, every accepted connection is served by a coroutine on one
  asyncio event loop, and ``max_clients`` is ignored)
- ``is_debug``: Default is ``False``
  (``True`` adds the execution-process lines to the command/result lines)
- ``is_print_log``: Default is ``True``
  (``False`` silences every line the server would print)
- ``is_enable_file_transfer_progress_bar``: Default is ``True``
  (``False`` records no transfer progress)
- ``is_enable_real_time_network_speed``: Default is ``True``
  (``False`` measures no speed; every speed value is ``None``)

Manual mode applies additional validity rules at construction.
``max_clients`` must satisfy ``0 < max_clients <= port_range_num`` and
``port_add_step`` must be positive. The complete range
``[port - port_add_step * port_range_num, port + 1 + port_add_step *
port_range_num]`` must remain within ``1..65535``, including after the
server moves its base to avoid a recorded range; both endpoints are
allowed. An invalid manual configuration raises ``ValueError`` before a
new range is recorded, leaves no lock file, and does not modify valid
existing registrations. The range is not clipped and the server does not
fall back to automatic mode. Automatic mode is not subject to these
checks.

Manual startup applies the privilege-floor rule. Automatic migration moves the
main port to the local unprivileged floor and may move the whole range above
recorded ranges, preserving the step size and step count. The final range may
contain privileged data candidates, which borrowing skips. A user-configured
privileged main port is kept only when recorded-range avoidance did not move
it and its range already has an unprivileged data candidate; this exception
does not apply to automatically chosen bases. With a floor of 1024, preferred
port 800, step 1 and two range steps, the main port becomes 1024, the range is
1022–1027, and only 1026, 1027 and 1025 can be borrowed. If no complete free
compliant range exists, construction waits, releasing the registry lock
between checks; it records no partial range and opens no listener while
waiting. Read the final ``self.port`` after construction: the constructor
argument is only the preferred base. An invalid configuration or an ordinary
avoidance result outside ``1..65535`` still raises ``ValueError``; waiting for
a compliant range is not a configuration error.

The TCP Server Setup API will initialize all the necessary 
parameters and resources for the TCP server.

*Note: By default ``TCP_Server_Base.__init__`` calls 
``start_TCP_Server()`` to start the server automatically. 
If you set ``is_extend_command=True``, the instance will 
not auto-start and you should call ``start_TCP_Server()`` 
manually when ready.*

See :meth:`~PyFlow.network_api.connect_tcp.TCP_Server_Base.start_TCP_Server`.

On an open instance, ``start_TCP_Server()`` creates an IPv4 listener for
``(self.host, self.port)``. The instance owns that socket before ``bind()``:
``stop()`` can close it even while startup is still in progress.

Secondly, according to the ``self.is_input_command_in_console`` 
parameter, we will start a thread to listen to the console 
input of the server or not.

After that, a main loop to accept clients will be started.

``running`` becomes ``True`` only after ``listen()`` succeeds and startup wins
the handoff with ``stop()``. A stopped instance refuses startup without opening
a socket. Losing the handoff before publication is a refusal, not a normal
exit from the accept loop. Discarded transfer progress still prevents startup.

With ``is_asynic_clients_io=True`` the main loop is the asyncio event loop
instead: it accepts clients in non-blocking mode and schedules one coroutine
per connection, it never applies the ``max_clients`` limit, and `stop`
releases it so the loop can end.

The main loop of the TCP server setup function first checks whether the number
of connected clients exceeds the maximum number of clients. The maximum number
of clients is defined by the ``self.max_clients`` argument of the
`TCP_Server_Base` class, which is initialized in ``__init__``.

If the number of the clients is already over the limit of the connect 
number, the server will send an overload message and close the connection. 
But if it does not exceed the limit, the server will set up a client
handler function `handle_client` and the server handler function 
is defined as:

.. code-block:: python

    def handle_client(
        self: Self, client_socket: Any, client_address: Any) -> Any:
        ...

*Note: For more details of the `handle_client` function, 
see the :ref:`tcp-server-handling-information-api` section.*

So what can the setup function do if it fails? 

First, the try-except block in the main server loop checks whether the
error is an ``OSError``. If it is, the
main loop will exit directly.

Secondly, if the error is from the network socket, it first logs the error
message and also stops the server by calling 
the function `stop`. And the stop function has been defined as: 

.. code-block:: python

    def stop(self: Self) -> None:
        ...

`stop()` is terminal for the server instance. It disables listener delivery, shuts
down and closes accepted control sockets and the listening socket, wakes the
asyncio accept loop when used, wakes callers waiting for a port, makes `palloc()`
return ``None`` in both allocation modes, retires session-owned transfer resources,
and persists interrupted transfer progress. File, public-key and relay work that
is waiting for a local port receives ``None`` and cancels instead of binding port
``0``. The manually allocated range is released at stop only when no manual loans
remain; otherwise the last valid `pfree` releases it. The instance cannot restart,
and a single control-connection disconnect is not a stop. If removing the
retained registration fails, `stop()` reports the cleanup failure and leaves the
original row retryable; a later `stop()` retries without another `pfree`, and a
successful retry does not re-raise the stale error. The last valid `pfree` itself
still takes effect before the cleanup error propagates. No background retry loop
is started.

The custom-command executor then rejects new submissions and wakes callers waiting
for capacity. Queued futures are cancelled. An external `stop()` waits without a
timeout for running custom handlers, then flushes the record stores. Socket-bound
handlers can leave their I/O wait when the control socket is shut down; a handler
blocked on an unrelated event, device, or computation can keep `stop()` waiting
indefinitely. Python does not forcibly terminate handler threads. If a pool worker
calls `stop()` itself, it initiates non-waiting shutdown to avoid joining itself;
that worker exits after the handler returns.

Both reader modes track accepted connections while they are being handed to
their readers, before they appear in ``clients``. If shutdown wins this
handoff, the connection is closed without a greeting or a late registration.
If registration wins, ``stop()`` closes the registered connection instead.

``stop()`` does not need the ordinary thread calling ``start_TCP_Server()``
to return before releasing the listener. A **new** instance can serve the
same address once it is available; the old instance cannot be restarted.

*Note: The ``self.clients`` variable is a dictionary that 
maps client address tuples to an info dictionary. The 
key is the client address tuple (``(ip, port)``) and the 
value is a dictionary containing connection details such 
as ``'socket'``, ``'address'``, ``'id'``, and ``'connected_time'``. 
See the example below which shows how entries are stored.*

.. code-block:: python

    from datetime import datetime
    # client_address: tuple e.g. ('127.0.0.1', 12345)
    # client_socket: socket.socket
    # client_id = f"{client_address[0]}:{client_address[1]}"
    self.clients[client_address] = {
        'socket': client_socket,
        'address': client_address,
        'id': client_id,
        'connected_time': datetime.now().strftime("%Y-%m-%d %H:%M:%S")}

.. _tcp-server-handling-information-api:

TCP Server handling information API
-----------------------------------

The server handling information API documents the core TCP 
server methods that manage client sockets, receive raw data, 
and send messages.

.. code-block:: python

    def handle_client(
        self: Self,
        client_socket: Any,
        client_address: Any) -> None:
        ...

`handle_client` is the main per-client handler in 
``TCP_Server_Base``. It is invoked after a client 
connection is accepted and is responsible for:

- adding the client entry into ``self.clients`` with socket, address, id, and connected time
- printing connection information and current client count
- sending a welcome message to the client
- sending the ``/client_alloc_port_range`` information to that client depending
  on the port allocation mode

*Note: You can specify the port allocation mode in 
the arguments which have been defined in the 
``TCP_Server_Base`` class. The args which you can 
change are ``port_add_step``, ``port_range_num`` 
and ``is_hand_alloc_port``.*

- receiving raw bytes from the socket using `receive_message`
- buffering incoming data until newline-terminated messages are complete
- splitting and processing each message line-by-line
- routing special commands beginning with ``/`` to `handle_command`

The `handle_command` function is defined as: 

.. code-block:: python

    def handle_command(
        self: Self,
        client_socket: Any,
        client_address: Any,
        command: Any) -> None:
        ...

In `handle_command`, there are variable conditional 
branches to handle built-in commands like ``/help``, 
``/time``, ``/clients``, ``/quit``, and some file 
transfer commands. If you already added more commands 
by the command extension API, the function will 
determine if the input message matches the extension 
commands.

*Note: For more details of the command extension API 
and the built-in commands, see the :ref:`tcp-server-command-api` section.*

- logging normal chat messages and acknowledging receipt
- removing the client from ``self.clients`` and closing the socket when the client disconnects or an error occurs

.. code-block:: python

    def receive_message(
        self: Self,
        client_socket: Any,
        msg_length: Int) -> Any:
        ...

`receive_message` is a thin wrapper around socket 
receive operations. It reads up to ``msg_length`` 
bytes from the given ``client_socket`` and 
returns the raw byte payload. Message decoding 
and newline message framing are handled by the 
caller.

.. code-block:: python

    def send_message(
        self: Self,
        client_socket: Any,
        message: Any,
        is_send_raw: bool = False) -> True|False:
        ...

`send_message` sends data back to a specific connected client.
It verifies the server is running and the socket is valid, then:

- accepts both ``str`` and ``bytes`` message payloads
- trims string payloads and appends a newline if missing
- when the channel is encrypted, writes the payload as frames through the
  secure channel (see the framing description in the ``connect_tcp`` module
  docstring) instead of as plaintext
- with ``is_send_raw=True`` writes a plaintext line even on an encrypted
  channel; this is reserved for the crypto handshake and transfer
  coordination lines
- sends the message with ``client_socket.sendall(data)`` when the server
  serves clients with one thread each, or through a non-blocking
  ``send()`` loop when ``is_asynic_clients_io`` is ``True``
- returns ``True`` on success; it returns ``False`` for an unsupported
  payload type, and an invalid/closed connection raises ``RuntimeError``
  (other socket failures are logged and re-raised)
- after a successful write, reports the payload to the send listeners; a
  write to a control socket is also recorded in the sent stores, while a
  transfer socket is only reported. ``is_send_raw`` lines are neither
  reported nor recorded, and ``bytes`` payloads are reported but not recorded

And there are also some other functions which are 
used to send message in bulk to the clients, such 
as the `broadcast` function and the `send_msg_to_specific_client` 
function.

.. _tcp-server-encrypted-channel-api:

TCP Server encrypted channel API
--------------------------------

When the server is created with ``is_enable_encrypto=True`` (the default),
every connected client goes through an RSA public-key exchange before any
message content is encrypted.

Key material
^^^^^^^^^^^^

- If a parseable PEM private key exists at ``~/.ssh/id_rsa`` it is reused;
  otherwise a fresh RSA-2048 keypair is generated into
  ``network_api/.Flow/pvt_key``
  (``server_priv.pem`` / ``server_pub.pem``). An ``~/.ssh/id_rsa`` that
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
- Public keys received from clients are cached in
  ``network_api/.Flow/pub_key`` as ``client_<ip>_<port>.pem`` (the peer
  endpoint the key came from; ``:`` is replaced with ``_`` so IPv6 literals
  are safe on every platform, including Windows).

Anti-MITM identity check (TOFU)
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Every connection re-exchanges public keys in plaintext, and each side
records the peer in ``network_api/.Flow/pub_key/pub_key.json``: the object
key is the endpoint the peer connected from written as a string —
``str((ip, port))``, e.g. ``"('127.0.0.1', 3000)"``, since JSON object keys
are strings — the
value is ``[<sha256 of the public key PEM>, <public key PEM>]``.

- First connection from an endpoint: the key is recorded and trusted
  (trust on first use).
- Later connection presenting the *same* key: accepted. If the endpoint
  changed (dynamic IP / user-changed port) the record is moved to the new
  ``(ip, port)`` instead of being duplicated.
- Later connection presenting a *different* key for an already-recorded
  endpoint: the connection is rejected (``/crypto_reject`` is sent and the
  socket closed).

Because the server-side record is keyed by the client's source port, a
client that rotates its keypair is only detected when it reconnects from
an unchanged endpoint; with OS-assigned ephemeral ports the new key is
recorded as a fresh endpoint. The client-side record is keyed by the fixed
server address, so a changed server key is always rejected. To reset trust
(rotated keys, new server), delete the ``pub_key.json`` entry (or the whole
file).

Handshake
^^^^^^^^^

The client initiates the exchange by sending a plaintext
``/crypto_key_exchange <client-nonce>`` greeting; the server replies with
``/crypto_key_exchange_ack <server-nonce> <need-client-pub> <force>``. Both
sides then push their public key files over the file-transfer mechanism
(plaintext) and TOFU-check the received key. Both sides switch to
encrypted mode only after ``/crypto_ready`` has been received from the
peer (so plaintext and framed traffic never interleave on a connection),
then each announces frame readiness with a plaintext
``/crypto_frames_start`` and publishes its ephemeral session ECDH public
key as a ``/crypto_ecdh_pub`` line inside an RSA frame; frames are sent
only once both announcements have been seen. On
later connections the keys are re-exchanged and TOFU-checked again; the
exchange is never skipped, only the identity check short-circuits for
known keys. Public-key pushes are only accepted from a connection that
actually started the handshake, so an arbitrary unauthenticated peer
cannot poison the registry.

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
consecutive decode failures on one connection the connection is closed
instead of re-exchanging, so a garbage-injection or persistent-mismatch
storm cannot spin the loop forever. Genuine peer traffic (messages and
commands other than the protocol's own handshake/coordination lines)
resets the counter. Frames the peer had already sent when this side dropped
out of encrypted mode are stale: they cannot be authenticated any more, so
they are consumed and dropped — they neither surface as messages nor reset
the counter.

.. code-block:: python

    def broadcast(
        self: Self,
        message: Any,
        exclude_client: Any=None) -> None:
        ...

The `broadcast` function sends a message to all clients in the
``self.clients`` dictionary and removes clients that are already
disconnected from the server. And if the ``exclude_client`` parameter 
is not ``None``, the server will exclude the client 
which is specified by the ``exclude_client`` parameter 
when sending the message.

.. code-block:: python

    def send_msg_to_specific_client(
        self: Self,
        message: Any) -> None:
        ...

The `send_msg_to_specific_client` function sends one or more messages to
one or more specific clients, identified by their ``(ip, port)`` endpoint
(not by client ID): each address literal in the ``message`` argument is
followed by the text addressed to it. A listed address that is not
connected is reported on the console and skipped. The ``message`` argument
should contain a command message to send.

These methods form the server's client I/O loop 
and ensure reliable message exchange for connected 
TCP clients.

.. _tcp-server-event-listener-api:

TCP Server event listener API
-----------------------------

External code can observe traffic without replacing the
protocol loop:

.. code-block:: python

    def add_message_listener(self, listener)
    def remove_message_listener(self, listener)
    def add_send_message_listener(self, listener)
    def remove_send_message_listener(self, listener)
    def add_file_listener(self, listener)
    def remove_file_listener(self, listener)

``add_message_listener`` registers ``listener(client_id, message)`` for
every complete inbound control line. Lines are newline-delimited, stripped,
and empty lines are skipped; commands (``/help``, ``/file ...``) and the
crypto handshake lines are included, so the listener observes all inbound
traffic while line dispatch continues unchanged. Raw chunks read from a
non-control socket (file/folder transfers, forwards, temporary connections)
are reported to the same listeners as ``bytes``: one callback per read or
decrypted chunk, with no line or frame alignment, containing transfer
headers, file data and ``sign`` tokens alike. ``client_id`` is the peer
endpoint of the socket that produced the event; for a side-channel event
this is that temporary TCP connection's ``"ip:port"``, not the control
connection's client id. Control lines are ``str``; side-channel chunks are
``bytes``.

Threading: on the synchronous server path, control-line callbacks run on
the per-client receive thread; on the asynchronous path
(``is_asynic_clients_io=True``) they run on the worker thread used by
``asyncio.to_thread``. Raw side-channel chunks and file callbacks run on the
thread that reads or transfers that socket, never on the event loop. Send
callbacks run on the thread that calls `send_message`. Listeners can
therefore run concurrently for different clients/sockets, and send callbacks
for concurrent sends on the same socket may also overlap; they must be
thread-safe. Per-socket inbound order is preserved, cross-socket order is
not.

``add_send_message_listener`` registers ``listener(target_id, message)``
and calls it synchronously on the sending thread after every payload that
`send_message` writes successfully, for ``str`` and ``bytes`` alike.
``str`` payloads are reported stripped of leading/trailing whitespace;
``bytes`` are reported unchanged. ``target_id`` is the peer endpoint of the
socket that performed the write: the client's ``"ip:port"`` for a control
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
``listener(client_id, full_path, name, size, command)`` and fires once after
a file uploaded by a client (a direct send, or a forwarded item staged on
the server) has been fully written to its destination. ``client_id`` is the
uploader's control-connection ``"ip:port"``; ``command`` is the wire command
that triggered the transfer, so protocol pushes such as
``/crypto_pub_key`` can be recognised. The callback runs on the transfer
thread and fires before the completion sign is sent; it does not wait for
the peer's ACK. Per-chunk progress is reported to the message listeners as
``bytes``, not by this callback. For ``/crypto_pub_key`` the callback runs
before the key is registered; a listener must not move or delete the file.

Listeners must not block, and an exception inside one is logged and
swallowed. The ``remove_*`` counterparts unregister a listener and ignore
unknown ones; add/remove take effect for subsequent notifications, while a
notification already in progress may still run. ``stop()`` stops new
delivery, clears the listener lists and suppresses the remaining callbacks
of an in-flight dispatch; a callback already past that check on another
thread may still finish. Listener lists are per instance and are not
replayed; after ``stop()`` create a new instance to register listeners
again.

Control traffic is also kept per peer socket in four stores, each value a
list of ``[content, timestamp]`` pairs:

- ``messages_dict``: inbound plain-text lines (lines not starting with ``/``)
- ``events_dict``: inbound ``/`` commands
- ``sent_messages_dict`` / ``sent_events_dict``: the same split for payloads
  written to a control socket

Only control sockets are recorded. Transfer chunks, transfer sign tokens and
``bytes`` payloads are never recorded. When a store reaches ``max_dict_size``
(64 KiB) it is flushed to ``messages_log.json``, ``events_log.json``,
``sent_messages_log.json`` or ``sent_events_log.json`` under
``network_api/.Flow`` and cleared; ``stop`` flushes all four stores.

.. _tcp-server-command-api:

TCP Server command API
----------------------

The server supports several built-in commands 
and a command extension API. The main entry 
point is the `handle_command` method, which 
is invoked for any message starting with ``/``.

We support two solutions for command handling:
inputting a command in the console or
receiving a command from other clients. You can also call the
functions defined for each command in the code via
`call_extension_functions`.

*Note: You can select the solution which you 
want to use by changing the args of the 
`TCP_Server_Base` class, the arg is 
``is_input_command_in_console``. ``True`` allows
the server to input the command in
console, while ``False`` does not allow it.*

Built-in client commands include:

- ``/help``: returns the available command list and usage hints.
- ``/time``: returns the current server time.
- ``/clients``: returns the list of connected client IDs.
- ``/quit``: writes a goodbye message (``Bye!``) and shuts the connection
  down, so a client that stays after sending ``/quit`` is disconnected by the
  server.
- ``/file <file_path> [destination_file_path]``: starts a file transfer from
  the client to the server. The wire command ends with the sender's transfer ID.
- ``/file_folder <folder_path> [destination_file_path]``: starts a folder
  transfer from the client to the server (same trailing id).
- ``/crypto_mode <0|1>``, ``/crypto_pub_key``, ``/crypto_pub_key_request``:
  internal handshake messages of the encrypted channel.
- ``/forward_item``, ``/forward_send_msg``, ``/pause_trans``, ``/start_trans``:
  internal forwarding/transfer-control messages. Control lines are strictly
  ``/pause_trans <fid> <type> <issuer_role>`` and
  ``/start_trans <fid> <type> <issuer_role>``. Local calls require
  ``pause_trans(fid, peer, *, trans_type, direction)`` /
  ``start_trans(fid, peer, *, trans_type, direction)``. ``trans_type`` is
  ``0`` for ordinary transfers or ``1`` for relay legs; ``direction`` is the
  local data role (``0`` sender, ``1`` receiver). The wire role describes the
  issuer. Ordinary senders decide their leg state; relay Source decides the
  whole route. Server calls are requests, and Source notifications are projected
  onto child fids. Buffered bytes keep draining to Targets during user pause.
  Start uses the same sockets and cannot bypass the local pressure gate.
  ``True`` means registration, not peer ACK; relay requests may repeat.
  Known duplicates on ordinary legs return ``False``. A preset
  sender pause returns ``False`` before registration. ``peer`` is required.
  See :ref:`transfer-pause-and-reconnect` for control identity and cleanup.
  Forwarded requests carry a source-allocated ``fid=<upstream fid>``. A new
  upload omits ``resume=``; replay includes ``resume=<offset>``, including zero,
  and must match an existing route before the Server reuses its upstream and
  child FIDs. The Server rejects a colliding upstream FID without replacing an
  existing route, receive record or target-scoped live transfer state.
- ``/resume_trans <fid> <offset> <origin> <target>``: the only internal
  transfer-reconnect command. Addresses are shell-quoted tuple literals; target
  must match the actual requesting peer. A server origin selects its scoped
  local upload; otherwise the server validates the downstream route and original
  sender, translates to the stable upstream fid, and forwards the same command.
  Unknown or mismatched identities never fall back to another route
  (see :ref:`transfer-pause-and-reconnect`). No fid kind selects this branch.
  Ordinary local uploads recover only when no live, paused, negotiating or
  finalizing owner holds that scoped object. ``resume_trans`` returns ``True``
  for a newly reserved worker; busy and duplicate calls return ``False`` without
  closing or queueing. Other objects remain independent. Use ``start_trans``
  to continue an existing paused connection.
  A valid forwarded receive request instead records the actual Target control
  socket and nonnegative numeric disk offset, read after its old receive owner
  and file have closed. No ``?`` query or ``None`` offset is supported.
  Server waits for all old owners of that original route, including listeners,
  negotiations, reader/writers and ``finally``, to finish naturally. It does
  not force teardown, start a paused route, wait on unrelated fids or block the
  control reader/event loop while holding a global lock.
  It then opens an independent Source-to-Server-to-Target stream per Target,
  preserving upstream/child fids, full paths and persistence schema. Offsets,
  runtime progress, resources and failures are independent. Bodies run in
  parallel; a late Target does not wait for another body or final ACK. Only
  port negotiation on the same actual control socket plus fid is briefly
  serialized, never the body or ACK wait. One Target has at most one active
  recovery owner; completed Targets are not resent.
  Source remains the global pause/start arbiter; shared control state is
  released only by its last owner. Backpressure remains independent of user
  start. Offline Source requests stay pending. A Target disconnect drops its
  old-socket pending request; its new session must submit a fresh actual disk
  offset after old receive cleanup. One stream's failure does not cancel
  siblings or automatically retry. A real Target ACK updates only its own
  completion; intermediate success cannot fabricate an overall route ACK.
  Strict same-session/fid generation isolation remains deferred; C5 self-target
  rejection and C6 combined acceptance remain later stages.
- After all accepted Targets really ACK, a ``False``/exception writing the
  upstream final ACK retains the existing route for C4 reconfirmation. Source
  explicitly calls ``resume_trans(original_target, upstream_fid, total)``;
  ``True`` reserves a worker, not completion. Live owners, including ``finally``,
  reject this explicit operation as busy; retry explicitly after cleanup.
  Server validates the original Source and accepted Target using the existing
  ``originator``/``targets``/``completed`` route. Only a Source-to-Server data
  connection is opened: the normal port reply and full header are required,
  with offset exactly equal to this header's size, zero body bytes and the
  existing final ACK. No new Target leg is opened; Targets may be offline.
  Another false/exception retains route and Source shared upload row. Success
  removes only the owning route after the ACK write; Source removes its row
  only on observing the ACK. Existing snapshots still require explicit recovery,
  without automatic retry, TTL, new Server byte-progress/terminal table or
  schema/wire fields. Historical name/size/hash are not validated; a successful
  ACK write lost before Source receives it remains ambiguous. Ordinary transfers, C3
  and global pause/start are unchanged, as are Source ``file_transfer_mode``
  and ``_send_file``. See :ref:`transfer-pause-and-reconnect` for details.
- ``/server_file_transfer_port <port> <fid> <stamp>``: the four-token listener
  reply for ordinary, public-key and relay legs. Replies match the actual control
  socket and FID (the source-provided upstream FID for relay upload). Each
  negotiation produces one terminal port or error reply; unmatched, duplicate or
  late replies are discarded without a cache. Forward failures use
  ``/forward_error <fid> <reason>``. There is no forwarding-upload FIFO.
  If a sent request times out or is cancelled without a terminal result, that
  FID is blocked for the session while unrelated FIDs and commands continue.
  Natural disconnect clears its waiters, unresolved marks, pending listeners and
  data sockets; reconnect can resume the same stable FID. Data or ACK failure
  does not disconnect a healthy control connection.

In `handle_command`, the server will first 
check if the command matches any built-in commands. 
If it does, the `handle_command` will call the 
functions which are defined for the commands.

If a command is not recognized by the built-in handler, 
`handle_command` will check if it matches any 
registered custom commands from the command extension 
API. If the command is already registered, the 
`handle_command` will call the function defined 
for that command. The command extension API is 
defined as:

.. code-block:: python

    def register_command(
        self: Self,
        command_name: Any,
        handler: Any,
        where_to_run: Any,
        run_in_thread: Any=False) -> bool:
        ...

    def call_extension_functions(self, command):
        ...

`call_extension_functions` runs one registered command's handler
straight from code; the command's first token selects it, exactly as
it does for a typed line.

The args of the `register_command` function 
are as follows:

- ``command_name``: The name of the command to register.

*Note: The ``command_name`` should start with a slash 
(e.g., ``/my_command``) to be recognized as a command.*

- ``handler``: The function to call when the command is received.

*Note: The ``handler`` function must have exactly three parameters:
``client_socket``, ``client_address``, 
and ``command``. ``client_socket`` will be accepted as the 
network socket object that sent the command, ``client_address`` 
will be accepted as the address of the client that sent the 
command, while the ``command`` parameter will contain the actual 
command string.*

- ``where_to_run``: Specifies where the command should be executed.
- ``run_in_thread``: A boolean indicating whether to run the command in a separate thread.

This extension API allows server-side and 
console-side custom commands to be registered 
dynamically. Valid values for ``where_to_run`` 
are ``"server"`` and ``"client"``. The ``"server"`` 
means the command will be handled when a client 
sends the command, while the ``"client"`` means 
the command will be handled when the server input 
the command in console.

*Note: It's true that the valid values for ``where_to_run`` 
are not ideal, but we have not yet found a better way to
define that.*

The ways to run the command will be different 
according to the args ``run_in_thread``. If 
``run_in_thread`` is ``True``, the command handler 
will be executed in a separate thread from the 
server's thread pool. If ``run_in_thread`` is 
``False``, the command handler will be executed 
synchronously on the thread that received the 
message (the per-client receive thread, or the 
caller of ``handle_command``).

*Note: We store the registered commands in a list variable
with two dictionaries in its inner layer, and the list variable
is defined as ``self._custom_handlers`` which is initialized in
the `__init__` method. The command and its handler will be
stored in one of the dictionaries according to the value
of ``where_to_run``. For ``"server"``, it will be stored in
the first dictionary, otherwise in the second dictionary.
The keys of those dictionaries are the command names, and
each value is the handler function itself (not a nested
dictionary). And there is also another list variable defined as 
``self._custom_handler_threaded`` which is initialized in the 
`__init__` method, it contains all the commands that should 
be run in a separate thread or not.*

*Note: ``register_command`` returns ``False`` when
``where_to_run`` is neither ``"server"`` nor ``"client"``
(nothing is registered then); on success it returns ``None``.*

.. code-block:: python

    self._custom_handlers = [{}, {}]
    self._custom_handler_threaded = [{}, {}]

After that, the command handler will be called according to 
the command name, and run them by a command executor which 
is defined as:

.. code-block:: python

    def _execute_custom_handler(
        self:Self,
        handler:Any,
        command:Any,
        client_socket:Any=None,
        client_address:Any=None) -> Any:
        ...

In this executor function, there is a try-except code 
block to catch the error when running the command handler. 
If there is an error when running the command handler, the 
server will log the error message and also send the error 
message back to the client if the command is from the client 
side. And in the try code block, the command handler will be 
called with the command arguments, and also the client 
socket and client address if the command is from the client 
side.

If the command doesn't run in the thread, the command executor 
will be called directly in the `handle_command` function. 
But if the command should run in a separate thread, the command 
executor will be submitted to the server's thread pool using 
the `submit_task` method, which is defined as:

.. code-block:: python

    def submit_task(
        self: Self,
        func: Any,
        *args: Any,
        **kwargs: Any) -> Future:
        ...

The `submit_task` method is a helper function that submits 
a callable to the server's internal thread pool executor. 
It accepts a function and its arguments, and schedules it 
for execution in a separate thread, returning the
``concurrent.futures.Future`` for the submitted call. The
worker slot is released when the call finishes. This allows
long-running
or blocking command handlers to run without blocking the 
main server loop.

Admission is bounded by ``max_custom_workers`` for accepted futures. A completed,
failed, or cancelled future returns exactly one slot. Once `stop()` begins, new
submissions are rejected with ``RuntimeError``; callers waiting for a slot are
woken and rejected as well. An external `stop()` waits for accepted running
handlers to finish and flushes the record stores. A pool worker that calls
`stop()` does not wait for itself; its handler returns, the worker exits, and the
deferred final flush completes.

In this high-level TCP network protocol, a temporary TCP server
and client can also be created very simply. The temporary
TCP server or client can be used for scenarios that need
additional sockets or ports to avoid conflicts with
the main server or client loop. For example, file transfer 
functions. The APIs to create temporary TCP server and client 
are defined as:

.. code-block:: python

    def create_temporary_server(self, handler, port=None, max_connections=1)
    def create_temporary_client(self, server_host, server_port, bind_port=None, on_data=None)

``create_temporary_server`` returns ``(port, thread, stop_event)``: the actual
listening port, the accept-loop thread and an event that requests the loop to
stop. The listener is delivered only after its worker thread starts and that
success is published under the stop state, before this method returns; the
handler is not called before publication. If ``stop()`` wins before publication,
creation raises ``RuntimeError``, the worker exits, and the socket and real
manual loan are cleaned up once. If publication wins, the listener remains with
its holder even if ``stop()`` runs before creation returns, and a later
``stop()`` does not close it. Setting the event does not synchronously close the
socket; join the thread and verify the port can be bound and the loan record
before reusing the number. Passing ``port=None`` (or omitting it) uses
``palloc()`` and raises ``RuntimeError`` if no port can be allocated. If the
bind port is ``0`` (explicitly or via ``palloc()``), the returned port is the
nonzero port chosen by the OS.

Only an omitted or ``None`` port can borrow a manual loan. Explicit ``0`` and
nonzero ports never borrow or return a loan, even when the number is already
borrowed by the caller; that caller remains responsible for its own loan. A
manually borrowed listener uses the exclusive local-binding rules (no
``SO_REUSEADDR``), reborrows in the same registration if the actual bind loses
a race, and owns its loan until the listener thread closes the socket and
returns it once on normal or abnormal exit. Socket-creation, bind, listen and
thread-start failures close the socket and return the loan still held. The
returned port is the actual listening port, including an OS-assigned port or a
manual replacement. A cancelled borrow raises ``RuntimeError``; a manual
permission failure propagates from ``palloc``.

``create_temporary_client`` returns ``(client_socket, thread, stop_event)``:
the connected socket, the receiver thread and an event whose ``set()`` ends
that thread. The receiver is delivered only after its worker thread starts and
that success is published under the stop state, before this method returns;
``on_data`` is not called before publication. If ``stop()`` wins before
publication, creation raises ``RuntimeError``, the receiver exits, and the
socket and real manual loan are cleaned up once. If publication wins, the socket
remains usable through a later ``stop()`` even if ``stop()`` runs before creation
returns, and the holder controls reads, writes and the final close.

With ``bind_port`` omitted or ``None``, ``create_temporary_client`` follows the
instance allocation policy. Manual mode calls ``palloc()``, waits for a usable
range port when the range is temporarily busy, binds the actual socket
(reborrowing in the same registration if the bind loses a race) and connects.
Automatic mode receives port ``0`` from ``palloc()``, so the OS chooses the
port without a manual loan. Explicit ``0`` always asks the OS, even in manual
mode; pass it to keep the old default outbound behavior. Explicit nonzero ports
bind exactly that number, do not call ``palloc()`` and never reborrow, even if
the caller already holds that number as a manual loan; the caller keeps that
loan.

A successful manual borrow belongs to the returned socket and is returned
exactly once when the socket and its last ``makefile()`` stream close. EOF, a
receiver error, explicit close and ``stop_event`` close the socket; an open
stream can defer the return. Socket-creation, bind, connect and
receiver-thread-start failures close the socket and return the loan still held.
The receiver thread closes the socket on every exit, and setting ``stop_event``
only requests exit: join the thread and check the loan record before reusing
the number. The socket's actual source port is its ``getsockname()`` port. A
manual socket rejects ``dup()``, ``detach()`` and, where available, ``share()``.

Both temporary entry points raise ``RuntimeError`` after `stop()`, even when
an explicit port is supplied. A temporary listener or client already delivered
to its holder is not closed by `stop()`; the holder stops it through its event
or closes the socket. `stop()` does not wait for unrelated extensions.

.. _tcp-server-bound-socket:

Server extension bound sockets
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

``create_bound_socket()`` returns an IPv4 TCP socket already bound on
``server.host`` but not listening or connected. Use it with ``with`` or close it
explicitly; read the actual address with ``getsockname()``. Automatic mode binds
port ``0``. A manual borrow is owned by the returned socket until the socket
and all of its ``makefile()`` streams close; if the port is taken before the
actual bind, that loan is returned and another port in the same registration is
tried. Do not call ``pfree()`` for its port, duplicate or transfer its
descriptor, or pass its port to a low-level file API that creates a second
socket. A delivered socket survives control-connection disconnect and `stop()`;
a stopped server rejects creation, and stop during creation raises
``RuntimeError``. See
:doc:`../Port_Allocation/Port_Allocation` for usage examples and the fixed-port
hook rule.

.. _tcp-server-console-commands:

TCP Server console commands
---------------------------

The server console input thread accepts administrative 
commands when ``is_input_command_in_console`` is ``True``. 
Supported console commands include:

- ``/stop``: stops the server and closes all active connections.
- ``/status``: prints the current connection count and running state.
- ``/clients``: prints the connected clients and their connection times.
- ``/send_msg <message...> <(ip, port)> ...``: sends one or more messages to specific clients. Targets are literal ``(ip, port)`` tuples (its own help text says "client_id", but the parser only accepts the tuple form).
- ``/file <file_path> <(ip, port)> [destination_file_path]``: sends a file from the server to a specific client.
- ``/file_folder <folder_path> <(ip, port)> [destination_file_path]``: sends a folder from the server to a specific client.
- ``/multiple_file_multiple_client <file1> <file2> ... <(ip, port)1> <(ip, port)2> ...``: sends multiple files to multiple clients. Tokens are classified as targets when they are wrapped in parentheses and as files otherwise, so files and targets may be interleaved.
- ``/diff_multiple_file_diff_multiple_client <file1> <file2> ... <(ip, port)1> <(ip, port)2> ...``: sends the files that precede a group of targets to that group. A new group starts whenever a file token follows one or more target tuples; an optional trailing destination path (a token that is not a tuple) is accepted and passed on.
- ``/transfers``: prints the local memory rows and the separate persisted
  transfer snapshot as JSON; it does not send a network command or change state.
- ``/help``: prints a help summary of console commands.

The forward commands (``/forward_send_msg``, ``/forward_file``,
``/forward_folder``) are client-only and are refused on the server console.
Any other name is matched against the commands registered with
``where_to_run="client"``.

These console commands make it easy to manage the 
active server and perform server-initiated file 
transfers without modifying the code.

*Note: It is too long to introduce all the console 
commands, so for more details see the :ref:`tcp-server-console-commands` section.*

TCP Server file transfer API
----------------------------

The TCP server contains a file transfer subsystem 
that supports both client-to-server and server-to-client 
transfers.

It's too long to introduce all the file transfer functions, 
so there is only the list of APIs for the file transfer 
functions, and for more details of the file transfer 
functions, please visit ...

The file transfer API for you to use includes:

The basic function for the server-to-client 
file transfer is defined as:

.. code-block:: python

    def file_transfer_server_recv_client_start(
        self: Self,
        message: Any,
        file_folder_abspath: Any) -> None|False:
        ...

The file transfer function which will run in 
the threads is defined as:

.. code-block:: python

    def file_transfer_server_recv_client_start_thread(
        self: Self,
        message: Any,
        file_folder_abspath: Any=None) -> None:
        ...

The folder transfer function is defined as:

.. code-block:: python

    def folder_file_transfer_server_recv_client_start(
        self: Self,
        message: Any) -> None|False:
        ...

The multiple files transfer to multiple clients 
function is defined as:

.. code-block:: python

    def multiple_file_multiple_client_transfer_server_recv_client_start(
        self: Self,
        message: Any) -> None|False:
        ...

The different multiple files transfer to the 
different multiple clients function is defined as:

.. code-block:: python

    def diff_multiple_file_diff_multiple_client_transfer_server_recv_client_start(
        self: Self,
        message: Any) -> None|False:
        ...

We recommend that if you want to use the mono-file 
transfer function, use the `file_transfer_server_recv_client_start_thread` 
function first, unless the functions which called the 
mono-file transfer function are already in a separate 
thread, then you can call the `file_transfer_server_recv_client_start` 
function directly, or the file transfer functions
may not be very stable. And for the other file transfer
functions, we don't recommend using them in 
threads, because there are already some thread control 
mechanisms in the functions, so there is no need to worry about
concurrency. And if you call them in 
threads, there may be some unexpected errors and also 
unnecessary complexity.

*Note: The file transfer API functions are designed to be 
called from the command handlers for both client-initiated 
and server-initiated transfers. They handle the coordination 
of transfer ports, client connections, and the actual file 
data transfer operations.*

For built-in Server file, folder, multiple-file, public-key and resume sends, a
real manual borrow is owned by the operation. The sender binds the transfer
socket with the loan's exclusive rule; an actual bind conflict returns that
loan and reborrows in the same registration, and the transfer uses the resulting
source port rather than falling back to port ``0``. Automatic mode and fixed
numbers returned by a custom ``palloc`` hook keep their previous direct-bind
behavior. A fixed nonzero source port that is not a real manual loan, including
one passed to a low-level ``file_transfer_mode`` call, still retries from an
OS-assigned source port on a local bind or connect conflict. The Server's native
relay-upload listener uses the forwarding relay's real manual loan and actual
upstream port; automatic and fixed-allocator fallback remain as described in
:doc:`../File_Transfer/File_Transfer`.

For built-in Server file, folder, multiple-file, public-key and resume receives,
a real manual borrow is also owned by the receive operation. The low-level
receive function binds the listener with the loan's exclusive rule; an actual
bind conflict returns that loan and reborrows in the same registration. The
transfer-port reply advertises the actual listening port, and the listener
closes and returns the current loan when listening ends; the accepted data
socket and its body thread do not own that loan. A listener that fails during
setup, request validation, port announcement, accept or body-thread handoff
closes its socket and returns the loan, and a failed body-thread handoff also
releases the receive record.

Automatic mode, fixed numbers returned by a custom ``palloc`` hook and direct
low-level ``file_transfer_mode_recv`` calls with an explicit fixed source port
keep the previous receive-listener fallback, including binding port ``0`` and
advertising the actual port returned by ``getsockname()``.

For all built-in Server send, public-key, resume, receive and forwarding
transfers, a custom ``palloc`` hook that returns a fixed number without adding a
manual loan is not recorded in the built-in ledger. Exiting the operation does
not call the built-in ``pfree`` for that number, so an unrelated real loan with
the same number remains. A paired custom ``pfree`` hook still receives the
original number; a custom implementation that calls the base ``pfree`` is
responsible for avoiding an unrelated release. An explicit caller port is never
borrowed or returned by these operations.

Client-to-server transfer flow:

1. The client registers the sender FID on its actual control socket and sends
   ``/file`` or ``/file_folder`` with that trailing FID. Public-key requests use
   ``/crypto_pub_key <fid>``; relay targets register independently.
2. ``handle_command`` starts a dedicated file-server 
   thread: ``file_transfer_server_recv_server_start_thread`` for ``/file``
   and ``file_folder_transfer_server_recv_server_start_thread`` for
   ``/file_folder``.
3. The server obtains a transfer-port listener through the configured
   allocation policy and sends
   ``/server_file_transfer_port <port> <fid> <stamp>``
   back to the client. In manual mode the reply carries the actual listening
   port of the operation loan; automatic and fixed ports keep their fallback.
4. The client connects to that transfer port and sends 
   file metadata, including length-prefixed filename 
   and file size.
5. The server receives the file and writes it under 
   ``received_files``.

Server-to-client transfer flow:

- ``file_transfer_server_recv_client_start`` is used to initiate outgoing
  transfers from server to a connected client.
- The server sends transfer commands to the client socket and waits for the
  client to establish the file transfer connection.
- Folder transfers are performed recursively, with each file transfer respecting
  ``self.max_file_transfer_thread_num`` and the configured semaphore limit.

Common file transfer helper methods include:

- ``file_transfer_server_recv_server_start``: receives file data from a client.
- ``file_transfer_server_recv_client_start``: sends a file to a client.
- ``file_transfer_mode``: performs the low-level sender-side transfer handshake
  (used by both classes; on the server it also pushes the public key to a client).
- ``file_transfer_mode_recv``: performs the low-level receive-side transfer handshake.

.. _tcp-server-port-allocation-api:

Port allocation API
-------------------

The server allocation APIs allow you to allocate a new 
port for other servers. There are two kinds of port 
allocation modes.

To change the port allocation mode, you can set the
``is_hand_alloc_port`` argument on the server instance. 
When set to ``False``, the server instance will choose
the automatic port allocation mode, or set to ``True``
it will choose the manual allocation mode.

We strongly recommend using the automatic port 
allocation mode, which is the default mode of the server, 
because the automatic port allocation mode is more 
simple and also more stable than the manual port 
allocation mode. In this mode, when calling the 
allocation APIs, it will return ``0``.

*Note: The `bind` function in standard lib `socket` 
of the python executor, when input ``0`` to the port 
parameter, will automatically assign an available port 
by operating system.*

The other port allocation mode is the manual port 
allocation mode, there is a port allocation range 
for the server. Please avoid opening other servers 
in the same host, because in the existing version, 
the port range may conflict and may cause
unexpected errors.

The range of the port allocation is configured in 
the server settings. The minimum allocatable port is 
``self.port-self.port_add_step*self.port_range_num``, 
and the maximum allocatable port is 
``self.port+1+self.port_add_step*self.port_range_num``.

*Note: The ``self.port`` starts as the ``port`` argument of the server
class. For a manual server it may be moved above recorded ranges and to
the local unprivileged floor before registration. A configured
privileged main port may remain when recorded-range avoidance did not
move it and its range already has an unprivileged data candidate. The
recorded base and the range formulas above use the final ``self.port``.
The ``self.port_add_step`` is the ``port_add_step`` argument, and the
``self.port_range_num`` is the ``port_range_num`` argument.*

There are some relevant methods that can be used:

.. code-block:: python

    def palloc(self)
    def pfree(self, port)

The `palloc` method allows you to get a port. When
using this function, you don't need to worry about
the port allocation mode, because an allocation mode
detector is already implemented in this method. In
manual mode it never returns the main listening port
or a port already lent by this server, and it waits for
a valid return while every candidate is lent. After
`stop()` it returns ``None`` in both allocation modes.
The former ``file_palloc``/``file_pfree`` (additive) and ``spy_palloc``/``spy_pfree``
(subtractive) methods are no longer public; use ``palloc()`` and ``pfree(port)``
instead. The server itself reserves and releases its range in the persistent
log; a range with outstanding manual loans remains registered after `stop()`
until the last loan is returned (automatic mode is a no-op). Do not call the old
``alloc_port``/``free_port`` or ``hand_alloc_port``/``hand_free_port`` helpers.

On the server, a manual borrow also skips candidates that are privileged or
occupied on the local address and trial-binds a candidate before recording it.
The loan condition is released during the probe, and stop, the current
privilege floor and the number's availability are checked again before
accounting. If every nonprivileged candidate is lent or occupied, the call
waits in the same range. If the running range has no unprivileged data
candidate left, new and waiting borrows raise ``PermissionError`` without
stopping the server, dropping existing loans or closing control connections;
a later borrow rechecks the floor, so restoring it needs no restart or
reconnect. Bare ``palloc()`` returns only the number; the probe is not a
reservation, and the caller still binds it and returns it.

The `pfree` method allows you to free a port. Like the
`palloc` method, you don't need to worry about the
port allocation mode when using this method. In manual
mode a valid return removes one loan and adjusts only the
cursor for its direction. Returning the main port, ``0``,
an out-of-range number, an unborrowed number or a number
already returned is ignored. Return each concrete loan once;
after the number is lent again, a second ``pfree`` with the
old number would release the new loan. After `stop()` a valid return still
releases an outstanding loan, and the last valid return releases the retained
range registration. If removing that registration fails, the return remains
effective and the error propagates; a later `stop()` retries the removal without
another `pfree`.

And there are the main functions for you to call, 
and for more information about the port allocation 
functions, see the :ref:`tcp-server-port-allocation-api` section.

This mode is useful when you need an individual port for 
the server or  must reserve a controlled range of ports 
for client-file transfers by manual port allocation, 
such as in a testing environment or when multiple 
server processes share the same host.

TCP Server APIs table
----------------------

In short, the table of contents of the public APIs 
are as follows:

1. The server setup APIs:
    - `TCP_Server_Base`
    - `start_TCP_Server`
    - `stop`

2. The server handling information APIs:
    - `handle_client`
    - `handle_command`
    - `receive_message`
    - `send_message`
    - `broadcast`
    - `send_msg_to_specific_client`
    - `console_input` (only started when ``is_input_command_in_console`` is ``True``)

2.1. The inbound event listener APIs (see :ref:`tcp-server-event-listener-api`):
    - `add_message_listener` / `remove_message_listener`
    - `add_send_message_listener` / `remove_send_message_listener`
    - `add_file_listener` / `remove_file_listener`
    - `messages_dict` / `events_dict` / `sent_messages_dict` / `sent_events_dict` stores

3. The server encrypted channel APIs (see :ref:`tcp-server-encrypted-channel-api`):
    - `_crypto_on_client_hello`
    - `_crypto_wait_server_ready`
    - `_crypto_push_pub_to_client`
    - `_crypto_process_line`

4. The server command APIs:
    - `register_command`
    - `call_extension_functions`
    - `_execute_custom_handler`
    - `submit_task`
    - `create_bound_socket`
    - `create_temporary_server`
    - `create_temporary_client`

5. The server file transfer APIs:
    - `file_transfer_server_recv_client_start`
    - `file_transfer_server_recv_client_start_thread`
    - `folder_file_transfer_server_recv_client_start`
    - `multiple_file_multiple_client_transfer_server_recv_client_start`
    - `diff_multiple_file_diff_multiple_client_transfer_server_recv_client_start`
    - `file_transfer_mode` / `file_transfer_mode_recv`: one transfer leg
    - `get_transfer_progress`
    - `delete_config`: local allowlisted state-file deletion after shutdown;
      ``is_list_config=True`` returns names without deleting. See the file
      transfer documentation for whole-snapshot discard and lifetime rules.
    - `forward_item_to` / `forward_message_to`: single forward destinations

5.1. The transfer pause and reconnect APIs (see
  :ref:`transfer-pause-and-reconnect`):
    - `pause_trans(fid, peer, *, trans_type, direction)` /
      `start_trans(fid, peer, *, trans_type, direction)`
    - `resume_trans`

6. The server console commands:
    - `/stop`
    - `/status`
    - `/clients`
    - `/send_msg`
    - `/file`
    - `/file_folder`
    - `/multiple_file_multiple_client`
    - `/diff_multiple_file_diff_multiple_client`
    - `/transfers`
    - `/help`

See Also
--------

- :doc:`TCP_Client_APIs` — TCP client.
- :doc:`UDP_APIs` — UDP endpoint.
