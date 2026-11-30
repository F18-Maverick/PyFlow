"""Integration tests for the asynic clients io mode of ``TCP_Server_Base``.

With ``is_asynic_clients_io=True`` the server serves every connection from one
asyncio event loop instead of one thread per client, and ``max_clients`` no
longer caps the connection count.
"""

import contextlib
import io
import os
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from queue import Queue

import pytest
from helpers import (
    free_port,
    isolate_instance_files,
    request_transfer_listener,
    server_ready,
    wait_until,
)

from PyFlow.network_api import rsa_crypto
from PyFlow.network_api.connect_tcp import TCP_Client_Base, TCP_Server_Base

try:
    rsa_crypto.load_library()
    HAVE_LIB = True
except rsa_crypto.CryptoLibraryError:
    HAVE_LIB = False


def _redirect_crypto(crypto, tmp_path, ssh_dir, subdir="pub_key"):
    """Point a crypto instance's key directories at a temporary location."""
    crypto.pvt_key_dir = str(tmp_path / "pvt_key")
    crypto.pub_key_dir = str(tmp_path / subdir)
    crypto.ssh_dir = str(ssh_dir)
    crypto.registry_path = os.path.join(crypto.pub_key_dir, "pub_key.json")
    os.makedirs(crypto.pvt_key_dir, exist_ok=True)
    os.makedirs(crypto.pub_key_dir, exist_ok=True)


def _read_lines(sock, lines, timeout=10.0):
    """Read until ``lines`` newline-terminated lines arrived."""
    sock.settimeout(0.2)
    buf = b""
    deadline = time.monotonic() + timeout
    while buf.count(b"\n") < lines and time.monotonic() < deadline:
        try:
            chunk = sock.recv(4096)
        except TimeoutError:
            continue
        if not chunk:
            break
        buf += chunk
    return buf


def _read_until(sock, needle, timeout=10.0):
    """Read until ``needle`` is seen in the received bytes."""
    sock.settimeout(0.2)
    buf = b""
    deadline = time.monotonic() + timeout
    while needle not in buf and time.monotonic() < deadline:
        try:
            chunk = sock.recv(4096)
        except TimeoutError:
            continue
        if not chunk:
            break
        buf += chunk
    return buf


def _raw_connect(port, greeting_lines=2, timeout=10.0):
    """Connect a raw socket to the server and return ``(socket, greeting)``."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
            break
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)
    return sock, _read_lines(sock, greeting_lines)


def _new_server(port=None, **kwargs):
    kwargs.setdefault("max_clients", 10)
    kwargs.setdefault("is_asynic_clients_io", False)
    kwargs.setdefault("is_enable_encrypto", False)
    return TCP_Server_Base(
        host="127.0.0.1",
        port=free_port() if port is None else port,
        is_extend_command=True,
        is_input_command_in_console=False,
        **kwargs,
    )


def _start_server(**kwargs):
    """Start a server with the shared test settings and return it with its thread."""
    server = _new_server(**kwargs)
    thread = threading.Thread(target=server.start_TCP_Server, daemon=True)
    thread.start()
    return server, thread


def _stop_server(server, thread, join=True):
    """Stop the server; in asyncio mode also assert its accept loop returned."""
    server.stop()
    if join:  # thread mode: a blocked accept() is not woken by closing the socket
        thread.join(timeout=10)
        assert not thread.is_alive(), "start_TCP_Server did not return after stop"


@pytest.fixture
def asynic_server():
    """Provide a running server that serves clients from an asyncio event loop."""
    server, thread = _start_server(is_asynic_clients_io=True, max_clients=1)
    try:
        yield server
    finally:
        _stop_server(server, thread)


@pytest.fixture
def threaded_server():
    """Provide a running server that serves each client in its own thread."""
    server, _thread = _start_server(max_clients=1)
    try:
        yield server
    finally:
        server.stop()  # a blocked accept() is not woken by closing the socket


def test_serves_more_clients_than_max_clients(asynic_server):
    """``max_clients`` is ignored: every connection gets a greeting."""
    assert asynic_server.is_asynic_clients_io is True
    assert asynic_server.max_clients == 1  # noqa: PLR2004
    socks = []
    try:
        for _ in range(8):
            sock, greeting = _raw_connect(asynic_server.port)
            socks.append(sock)
            assert b"Welcome!" in greeting
            assert b"/crypto_mode 0" in greeting
        assert wait_until(lambda: len(asynic_server.clients) == len(socks)), asynic_server.clients
    finally:
        for sock in socks:
            sock.close()


def test_message_and_command_are_served(asynic_server):
    """A plain line is acknowledged and stored; a command gets its response."""
    sock, _ = _raw_connect(asynic_server.port)
    try:
        sock.sendall(b"hello from a coroutine client\n")
        assert b"msg send: hello from a coroutine client" in _read_until(
            sock, b"msg send: hello"
        )
        stored = [entry[0] for entries in asynic_server.messages_dict.values() for entry in entries]
        assert stored == ["hello from a coroutine client"]

        sock.sendall(b"/time\n")
        assert b"server time:" in _read_until(sock, b"server time:")

        sock.sendall(b"/clients\n")
        assert b"online clients (1)" in _read_until(sock, b"online clients")
    finally:
        sock.close()


def test_broadcast_reaches_every_client(asynic_server):
    """One push from the server reaches all coroutine clients."""
    socks = []
    try:
        for _ in range(3):
            sock, _ = _raw_connect(asynic_server.port)
            socks.append(sock)
        assert wait_until(lambda: len(asynic_server.clients) == 3)  # noqa: PLR2004

        asynic_server.broadcast("broadcast from server")
        for sock in socks:
            assert b"broadcast from server" in _read_until(sock, b"broadcast from server")
    finally:
        for sock in socks:
            sock.close()


def test_disconnected_client_is_dropped(asynic_server):
    """A peer that closes frees its slot; the other coroutines keep serving."""
    dead, _ = _raw_connect(asynic_server.port)
    alive, _ = _raw_connect(asynic_server.port)
    try:
        assert wait_until(lambda: len(asynic_server.clients) == 2)  # noqa: PLR2004
        dead.close()
        assert wait_until(lambda: len(asynic_server.clients) == 1)

        alive.sendall(b"still here\n")
        assert b"msg send: still here" in _read_until(alive, b"msg send: still here")
    finally:
        alive.close()


@pytest.mark.parametrize("asynic", [False, True], ids=["threads", "asyncio"])
def test_file_transfer_over_coroutine_control_channel(asynic, tmp_path):
    """A file pushed on a transfer socket arrives while the client is served by the server."""
    server, thread = _start_server(is_asynic_clients_io=asynic)
    recv_dir = tmp_path / "server_recv"  # never the directory holding the source
    recv_dir.mkdir()
    server.file_transfer_dir = str(recv_dir)
    payload = os.urandom(8192)
    src = tmp_path / "upload.bin"
    src.write_bytes(payload)
    client = TCP_Client_Base(
        host="127.0.0.1",
        port=server.port,
        client_host="127.0.0.1",
        is_extend_command=True,
        is_input_command_in_console=False,
        is_enable_encrypto=False,
    )
    try:
        assert client.connect()
        assert wait_until(lambda: len(server.clients) == 1)
        port, _stamp = request_transfer_listener(client, server, f"/file {src} 0", timeout=30.0)

        sent = client.file_transfer_mode(str(src), "127.0.0.1", port, 0)

        # the file appears before it is fully written: wait for the complete payload
        def received_matches():
            files = [path for path in recv_dir.iterdir() if path.is_file()]
            return bool(files) and files[0].read_bytes() == payload

        assert wait_until(received_matches, timeout=30), f"file was not received (client ok={sent})"
    finally:
        client.close()
        _stop_server(server, thread, join=asynic)



def test_stop_ends_the_event_loop(asynic_server):
    """`stop` releases the accept loop, so the listener stops accepting.

    The accept loop closes the listener slightly after ``running`` flips, so the
    refusal is polled instead of asserted on the first connect (a tight
    assertion here failed under load with "DID NOT RAISE OSError").
    """
    assert server_ready(asynic_server), "server did not start"
    port = asynic_server.port
    asynic_server.stop()
    assert wait_until(lambda: not asynic_server.running)

    def connection_refused():
        try:
            socket.create_connection(("127.0.0.1", port), timeout=2).close()
            return False
        except OSError:
            return True

    assert wait_until(connection_refused, timeout=5), "listener still accepted a connection"


@pytest.fixture(params=[False, True], ids=["threads", "asyncio"])
def lifecycle_servers(request, tmp_path):
    port = free_port()

    def make(name):
        server = _new_server(port, is_asynic_clients_io=request.param, is_print_log=False)
        isolate_instance_files(server, tmp_path, name)
        server.sent_messages_log_file = str(tmp_path / f"{name}_sent_messages_log.json")
        server.sent_events_log_file = str(tmp_path / f"{name}_sent_events_log.json")
        return server

    return make("old"), make("replacement")


@contextlib.contextmanager
def _start_call(server, release=None):
    """Run startup on an ordinary caller and release it even on assertion failure."""
    with ThreadPoolExecutor(max_workers=2) as callers:
        start = callers.submit(server.start_TCP_Server)
        try:
            yield start, callers
        finally:
            if release is not None:
                release.set()
            server.stop()


def _assert_replacement_serves(server):
    with _start_call(server):
        assert server_ready(server)
        with socket.create_connection((server.host, server.port), timeout=10) as peer:
            peer.sendall(b"/clients\n")
            response = b"online clients (1)"
            assert response in _read_until(peer, response)


def _assert_stayed_stopped(server, start, expected):
    assert start.result(timeout=10) is expected
    assert not server.running
    assert server.clients == {}
    # No transfer was made. Deletion must report absence, not a busy instance.
    assert server.delete_config(os.path.basename(server.file_trans_progress_file)) is False


def test_stop_after_listen_before_publication(lifecycle_servers, monkeypatch):
    old, replacement = lifecycle_servers
    listening = Queue()
    release = threading.Event()
    real_listen = socket.socket.listen

    def park_after_listen(sock, backlog):
        real_listen(sock, backlog)
        if sock.getsockname() == (old.host, old.port):
            listening.put(sock)
            release.wait()

    with monkeypatch.context() as patch:
        patch.setattr(socket.socket, "listen", park_after_listen)
        with _start_call(old, release) as (start, callers):
            listener = listening.get(timeout=10)
            patch.undo()  # only the old listen call stays parked
            assert not old.running and listener.fileno() >= 0
            callers.submit(old.stop).result(timeout=10)
            assert listener.fileno() == -1 and not start.done()
            _assert_replacement_serves(replacement)
            release.set()
            _assert_stayed_stopped(old, start, False)


def test_stopped_server_cannot_publish_a_late_running_state(lifecycle_servers, monkeypatch):
    old, _ = lifecycle_servers
    publishing, release = threading.Event(), threading.Event()
    order = []
    assign = TCP_Server_Base.__setattr__
    handoff = old.client_lock

    class ObservedHandoff:
        def __enter__(self):
            if not handoff.acquire(blocking=False):
                if publishing.is_set():
                    release.set()  # stop actually contends with the publisher
                handoff.acquire()

        def __exit__(self, *exc):
            handoff.release()

    def observe_store(server, field, value):
        publish = server is old and field == "running" and value is True
        if publish:
            publishing.set()
            release.wait()
        assign(server, field, value)
        if publish and old.running:
            order.append("published")

    monkeypatch.setattr(old, "client_lock", ObservedHandoff())
    monkeypatch.setattr(TCP_Server_Base, "__setattr__", observe_store)
    with _start_call(old, release) as (start, callers):
        # Park at the actual store. If stop doesn't contend on the handoff,
        # it can finish before we release the writer, as on the pre-A1 server.
        assert publishing.wait(timeout=10)
        callers.submit(old.stop).result(timeout=10)
        order.append("stop returned")
        release.set()
        start.result(timeout=10)
        assert order[-1] == "stop returned", order
        assert not old.running


def test_stop_retires_accepted_socket_before_reader_registration(lifecycle_servers, monkeypatch):
    old, replacement = lifecycle_servers
    accepted = Queue()
    release, returned, admitted = threading.Event(), threading.Event(), threading.Event()
    register = old._register_client

    def park_reader(sock, addr):
        accepted.put(sock)
        release.wait()
        try:
            result = register(sock, addr)
            if old.clients.get(addr, {}).get("socket") is sock:
                admitted.set()  # observe the table before reader cleanup can remove the row
            return result
        finally:
            returned.set()

    monkeypatch.setattr(old, "_register_client", park_reader)
    with _start_call(old, release) as (start, callers):
        assert server_ready(old)
        with socket.create_connection((old.host, old.port), timeout=10) as peer:
            sock = accepted.get(timeout=10)
            assert sock.getpeername() == peer.getsockname() and old.clients == {}
            callers.submit(old.stop).result(timeout=10)
            assert sock.fileno() == -1 and old.server_socket.fileno() == -1
            assert peer.recv(1) == b""  # closed without greeting the unregistered peer
            _assert_replacement_serves(replacement)
            release.set()
            assert returned.wait(timeout=10)
            assert not admitted.is_set(), "the late reader registered the retired socket"
            _assert_stayed_stopped(old, start, None)


def test_stop_after_publication_releases_live_connections(lifecycle_servers, monkeypatch):
    old, replacement = lifecycle_servers
    unwinding, release = threading.Event(), threading.Event()
    stop = old.stop

    def park_final_stop():
        # The external caller uses the original stop; park the startup caller's cleanup.
        unwinding.set()
        release.wait()
        stop()

    monkeypatch.setattr(old, "stop", park_final_stop)
    with _start_call(old, release) as (start, callers):
        peer, greeting = _raw_connect(old.port, greeting_lines=3)
        with peer:
            assert b"Welcome!" in greeting and old.running
            control = old.clients[peer.getsockname()]["socket"]
            listener = old.server_socket
            callers.submit(stop).result(timeout=10)
            assert unwinding.wait(timeout=10) and not start.done()
            assert listener.fileno() == -1 and control.fileno() == -1
            assert peer.recv(1) == b""
            _assert_replacement_serves(replacement)
            release.set()
            _assert_stayed_stopped(old, start, None)


def test_thread_mode_still_refuses_clients_beyond_max_clients(threaded_server):
    """The default mode keeps its ``max_clients`` limit and refusal message."""
    port = threaded_server.port
    first, greeting = _raw_connect(port)
    local = first.getsockname()
    try:
        # the greeting names the peer: this connection is the one the server registered
        assert f"{local[0]}:{local[1]}".encode() in greeting, greeting
        assert wait_until(lambda: local in threaded_server.clients), threaded_server.clients
        second, refusal = _raw_connect(port, greeting_lines=1)
        try:
            assert b"Max connection mount" in refusal
            assert len(threaded_server.clients) == 1
        finally:
            second.close()
    finally:
        first.close()


@pytest.mark.skipif(
    not HAVE_LIB,
    reason="libcrypto_api not built (run cmake -S . -B build && cmake --build build first)",
)
def test_encrypted_channel_round_trip(tmp_path):
    """A coroutine client completes the RSA handshake and exchanges messages."""
    ssh_dir = tmp_path / "ssh"
    ssh_dir.mkdir()
    server, thread = _start_server(
        is_asynic_clients_io=True,
        max_clients=1,
        is_enable_encrypto=True,
    )
    _redirect_crypto(server.crypto, tmp_path, ssh_dir, "pub_key")
    client = TCP_Client_Base(
        host="127.0.0.1",
        port=server.port,
        client_host="127.0.0.1",
        is_extend_command=True,
        is_input_command_in_console=False,
        is_enable_encrypto=True,
    )
    _redirect_crypto(client.crypto, tmp_path, ssh_dir, "pub_key_client")
    try:
        assert client.connect()
        assert wait_until(lambda: client.client_socket in client._encrypted_sockets, timeout=20)
        assert wait_until(lambda: len(server._encrypted_sockets) == 1, timeout=20)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            client.send_message(client.client_socket, "encrypted hello")
            assert wait_until(
                lambda: sum(len(v) for v in server.messages_dict.values()) == 1,
                timeout=10,
            )
            # the ack is echoed by the client's receive thread: wait for it
            assert wait_until(lambda: "msg send: encrypted hello" in buf.getvalue(), timeout=10)
        stored = [entry[0] for entries in server.messages_dict.values() for entry in entries]
        assert stored == ["encrypted hello"]
        assert "msg send: encrypted hello" in buf.getvalue()
    finally:
        client.close()
        _stop_server(server, thread)
