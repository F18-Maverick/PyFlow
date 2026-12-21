"""Real TCP acceptance for custom-executor socket-first shutdown and reconnect."""

import ast
import builtins
import errno
import os
import select
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from queue import Queue

import pytest
from helpers import (
    background_call,
    free_port,
    isolate_instance_files,
    request_transfer_listener,
    server_ready,
    wait_until,
)

from PyFlow.network_api import connect_tcp as connect_tcp_module
from PyFlow.network_api.connect_tcp import TCP_Client_Base, TCP_Server_Base

HOST = "127.0.0.1"
WAIT = 10
pytestmark = pytest.mark.usefixtures("isolated_tcp_files")
_CLOSED_SOCKET_ERRNOS = {
    errno.EBADF,
    errno.ECONNABORTED,
    errno.ECONNRESET,
    errno.ENOTCONN,
    getattr(errno, "ESHUTDOWN", -1),
    10038,  # WSAENOTSOCK: close() invalidated the handle between select() and recv().
    10057,  # WSAENOTCONN
    10058,  # WSAESHUTDOWN
}


def _server(tmp_path, name, *, port=None, **overrides):
    options = {
        "host": "127.0.0.1",
        "port": free_port() if port is None else port,
        "max_clients": 4,
        "is_extend_command": True,
        "is_input_command_in_console": False,
        "is_enable_encrypto": False,
        "is_print_log": False,
        "max_custom_workers": 1,
    }
    options.update(overrides)
    instance = TCP_Server_Base(**options)
    isolate_instance_files(instance, tmp_path, name)
    thread = threading.Thread(target=instance.start_TCP_Server, daemon=True)
    thread.start()
    assert server_ready(instance), "server did not start"
    return instance, thread


def _client(tmp_path, name, port, **overrides):
    options = {
        "host": "127.0.0.1",
        "port": port,
        "client_host": "127.0.0.1",
        "is_extend_command": True,
        "is_input_command_in_console": False,
        "is_wait_server": False,
        "is_enable_encrypto": False,
        "is_print_log": False,
        "max_custom_workers": 1,
    }
    options.update(overrides)
    instance = TCP_Client_Base(**options)
    isolate_instance_files(instance, tmp_path, name)
    return instance


def _peer_on(server, client):
    try:
        peer = client.client_socket.getsockname()
    except (AttributeError, OSError):
        return None
    return peer if peer in server.clients else None


def _observe_submissions(endpoint, monkeypatch):
    """Retain the real Future submitted by inbound command dispatch."""
    submissions = Queue()
    submit = endpoint.submit_task

    def observe(*args, **kwargs):
        future = submit(*args, **kwargs)
        submissions.put(future)
        return future

    monkeypatch.setattr(endpoint, "submit_task", observe)
    return submissions


def _stop_server(server, thread):
    server.stop()
    thread.join(timeout=WAIT)
    assert not thread.is_alive(), "start_TCP_Server did not return after stop"


def _request_blocked_transfer(server, client, receiver, sender, side):
    peer = client.client_socket.getsockname()
    assert wait_until(lambda: peer in server.clients)
    server_control = server.clients[peer]["socket"]
    send_socket = server_control if side == "client" else client.client_socket
    recv_socket = client.client_socket if side == "client" else server_control
    port, _stamp = request_transfer_listener(
        sender, receiver, "/file pending.bin 42"
    )
    transfer_listener = receiver._receive_transfers[42]["owner"]
    assert transfer_listener.getsockname()[1] == port
    return send_socket, recv_socket, transfer_listener


def _close_outside_pool(close, receiver, socket_closed, future, release_handler):
    with ThreadPoolExecutor(max_workers=1) as callers:
        closing = callers.submit(close)
        try:
            woke_on_close = socket_closed.wait(WAIT)
            if woke_on_close:
                assert not closing.done() and future.running(), (
                    "external close did not drain the worker"
                )
                with pytest.raises(RuntimeError):
                    receiver.submit_task(lambda: None)
        finally:
            release_handler.set()
        closing.result(timeout=WAIT)
        assert woke_on_close, (
            "handler did not observe control-socket shutdown; "
            f"Future result={future.result(timeout=1)!r}"
        )


def _assert_endpoint_drained(endpoint, resources):
    receiver, server, client, side = endpoint
    recv_socket, transfer_listener, worker, future = resources
    assert future.done() and future.result() is None
    assert not worker.is_alive() and receiver._custom_executor._in_flight == 0
    assert recv_socket.fileno() == transfer_listener.fileno() == -1
    assert wait_until(
        lambda: not receiver._receive_transfers and not receiver._active_transfer_sockets
    )
    if side == "client":
        assert client.receive_thread is None or not client.receive_thread.is_alive()
        assert not client._control_sockets and wait_until(lambda: not server.clients)
    else:
        assert server.server_socket.fileno() == -1 and not server.clients
        assert wait_until(lambda: not server._control_sockets)
    assert all(not thread.is_alive() for thread in receiver._custom_executor._threads)


@pytest.mark.parametrize(
    "side", ["threaded-server", "async-server", "client"],
    ids=["threaded-server", "async-server", "client"],
)
def test_real_socket_close_unblocks_handler_before_external_drain(
    tmp_path, monkeypatch, side
):
    server, server_thread = _server(
        tmp_path, "server", is_asynic_clients_io=side == "async-server"
    )
    client = _client(tmp_path, "client", server.port)
    receiver, sender = (client, server) if side == "client" else (server, client)
    close = client.close if side == "client" else server.stop
    entered, socket_closed, release_handler = Queue(), threading.Event(), threading.Event()
    submissions = _observe_submissions(receiver, monkeypatch)

    def wait_for_socket_shutdown(control_socket, _address, _command):
        # Observe the original session socket: readiness does not keep its handle open.
        entered.put(threading.current_thread())
        readable, _, _ = select.select([control_socket], [], [], WAIT)
        assert readable, "control read was not woken"
        try:
            data = control_socket.recv(1)
        except OSError as exc:
            assert exc.errno in _CLOSED_SOCKET_ERRNOS, f"unexpected socket error: {exc}"
        else:
            assert data == b"", f"unexpected control payload after shutdown: {data!r}"
        socket_closed.set()
        assert release_handler.wait(WAIT), "handler tail was not released"

    receiver.register_command(
        "/wait_for_socket_shutdown", wait_for_socket_shutdown, "server", run_in_thread=True
    )
    try:
        assert client.connect()
        send_socket, recv_socket, transfer_listener = _request_blocked_transfer(
            server, client, receiver, sender, side
        )
        assert sender.send_message(send_socket, "/wait_for_socket_shutdown")
        worker = entered.get(timeout=WAIT)
        future = submissions.get(timeout=WAIT)
        assert future.running() and not socket_closed.is_set()
        _close_outside_pool(close, receiver, socket_closed, future, release_handler)
        _assert_endpoint_drained(
            (receiver, server, client, side),
            (recv_socket, transfer_listener, worker, future),
        )
    finally:
        release_handler.set()
        client.close()
        _stop_server(server, server_thread)


def test_client_reconnect_reuses_executor_until_terminal_close(tmp_path):
    server, server_thread = _server(tmp_path, "server1")
    client = _client(
        tmp_path,
        "client",
        server.port,
        is_wait_server=True,
        is_auto_reconnect=True,
    )
    probes = Queue()

    def probe(control_socket, _address, _command):
        probes.put((control_socket, threading.current_thread()))

    client.register_command("/probe", probe, "server", run_in_thread=True)
    runner = threading.Thread(target=client.start_TCP_client, daemon=True)
    server2 = server_thread2 = None
    worker = None
    try:
        runner.start()
        assert wait_until(lambda: _peer_on(server, client) is not None)
        peer = _peer_on(server, client)
        assert server.send_message(server.clients[peer]["socket"], "/probe")
        old_control, worker = probes.get(timeout=WAIT)

        port = server.port
        _stop_server(server, server_thread)
        server2, server_thread2 = _server(tmp_path, "server2", port=port)
        assert wait_until(lambda: _peer_on(server2, client) is not None, timeout=WAIT)
        peer = _peer_on(server2, client)
        assert server2.send_message(server2.clients[peer]["socket"], "/probe")
        new_control, reused_worker = probes.get(timeout=WAIT)

        assert new_control is not old_control and old_control.fileno() == -1
        assert reused_worker is worker
        assert client.submit_task(threading.current_thread).result(timeout=WAIT) is worker
    finally:
        client.close()
        runner.join(timeout=WAIT)
        assert not runner.is_alive(), "auto-reconnect runner did not stop after close"
        if server2 is not None:
            _stop_server(server2, server_thread2)
        else:
            _stop_server(server, server_thread)
    assert worker is not None and not worker.is_alive()


@pytest.fixture
def dial_target():
    # Reserve an address throughout the test. listen() brings the peer online.
    with socket.socket() as target:
        target.bind((HOST, 0))
        target.settimeout(WAIT)
        yield target


@contextmanager
def _connect_call(client, release=None, *, auto=False):
    with ThreadPoolExecutor(max_workers=2) as callers:
        attempt = callers.submit(client.start_TCP_client if auto else client.connect)
        try:
            yield attempt, callers
        finally:
            if release is not None:
                release.set()
            client.close()


def test_close_retires_unpublished_connection(tmp_path, monkeypatch, dial_target):
    dial_target.listen()
    client = _client(tmp_path, "client", dial_target.getsockname()[1])
    arrived, release = Queue(), threading.Event()
    connect = socket.socket.connect

    def parked_connect(sock, addr):
        connect(sock, addr)
        arrived.put(sock)  # the TCP request reached the peer, but connect hasn't returned
        if not release.wait(2 * WAIT):
            pytest.fail("caller was not released")

    monkeypatch.setattr(socket.socket, "connect", parked_connect)
    with _connect_call(client, release) as (attempt, callers):
        sock = arrived.get(timeout=WAIT)
        with dial_target.accept()[0] as peer:
            peer.settimeout(WAIT)
            assert peer.getpeername() == sock.getsockname()
            assert client.client_socket is None and client.receive_thread is None
            assert not client.running and not client._control_sockets
            callers.submit(client.close).result(timeout=WAIT)
            assert not attempt.done() and sock.fileno() == -1
            assert peer.recv(1) == b""  # even the mode announcement was never sent
            release.set()
            assert attempt.result(timeout=WAIT) is False
            assert not client.running and client.receive_thread is None
            assert not client._control_sockets and client._resume_thread is None
            assert not select.select([dial_target], [], [], 0)[0]


@contextmanager
def _mode_peer(target, mode=0):
    with target.accept()[0] as peer:
        peer.settimeout(WAIT)
        with peer.makefile("rb") as stream:
            assert stream.readline() == f"/crypto_mode {mode}\n".encode()
        yield peer


@pytest.mark.parametrize("end", ["close", "peer-eof", "silent-timeout"])
def test_mode_wait_ends_with_terminal_refusal(tmp_path, monkeypatch, dial_target, end):
    dial_target.listen()
    client = _client(tmp_path, "client", dial_target.getsockname()[1])
    mode_timeout = 0.25 if end == "silent-timeout" else 2 * WAIT
    client._crypto_mode_timeout = mode_timeout
    waiting, notified = threading.Event(), Queue()
    wait = threading.Condition.wait

    def observe_wait(condition, timeout=None):
        if timeout != mode_timeout:
            return wait(condition, timeout)
        waiting.set()
        woke = wait(condition, timeout)
        notified.put(woke)  # distinguish notify from running out the original timeout
        return woke

    monkeypatch.setattr(threading.Condition, "wait", observe_wait)
    with _connect_call(client) as (attempt, callers), _mode_peer(dial_target) as peer:
        assert waiting.wait(WAIT)
        if end == "close":
            callers.submit(client.close).result(timeout=WAIT)
        elif end == "peer-eof":
            peer.shutdown(socket.SHUT_WR)  # no server mode was announced
        assert attempt.result(timeout=WAIT) is False
        assert notified.get(timeout=WAIT) is (end != "silent-timeout")
        assert peer.recv(1) == b""
        assert not client.running and not client.receive_thread.is_alive()
        assert not client._control_sockets and client._resume_thread is None
        with pytest.raises(RuntimeError):
            client.submit_task(lambda: None)  # missing mode is terminal, not ordinary loss


def test_close_after_mode_agreement_cannot_finish_connect(tmp_path, monkeypatch, dial_target):
    dial_target.listen()
    client = _client(tmp_path, "client", dial_target.getsockname()[1], is_enable_encrypto=True)
    agreed, release = threading.Event(), threading.Event()
    negotiate = client._crypto_negotiate_mode

    def park_after_agreement():
        result = negotiate()
        if result:
            agreed.set()
            if not release.wait(2 * WAIT):
                pytest.fail("negotiating caller was not released")
        return result

    monkeypatch.setattr(client, "_crypto_negotiate_mode", park_after_agreement)
    with _connect_call(client, release) as (attempt, callers), _mode_peer(dial_target, 1) as peer:
        peer.sendall(b"/crypto_mode 1\n")
        assert agreed.wait(WAIT) and client.receive_thread.is_alive()
        callers.submit(client.close).result(timeout=WAIT)
        assert not attempt.done() and peer.recv(1) == b""
        monkeypatch.setattr(client, "_crypto_start_exchange", lambda: pytest.fail("late exchange"))
        release.set()
        assert attempt.result(timeout=WAIT) is False
        assert not client.running and not client.receive_thread.is_alive()
        assert not client._control_sockets and client._resume_thread is None


def test_failed_mode_write_retires_only_its_session(tmp_path, monkeypatch, dial_target):
    dial_target.listen()
    client = _client(tmp_path, "client", dial_target.getsockname()[1])
    sendall = socket.socket.sendall
    failed = []

    def interrupt_first_write(sock, data):
        if sock is client.client_socket and not failed:
            failed.append(sock)
            raise ConnectionResetError("mode announcement write failed")
        return sendall(sock, data)

    monkeypatch.setattr(socket.socket, "sendall", interrupt_first_write)
    with closing(client):
        assert client.connect() is False
        with dial_target.accept()[0] as peer:
            peer.settimeout(WAIT)
            assert not client.running and not client._control_sockets
            assert failed[0].fileno() == -1
            try:
                assert peer.recv(1) == b""
            except ConnectionResetError:
                pass  # releasing a nonterminal control socket uses abortive close
            client.receive_thread.join(timeout=WAIT)
            assert not client.receive_thread.is_alive()
        with _connect_call(client) as (attempt, _), _mode_peer(dial_target) as peer:
            peer.sendall(b"/crypto_mode 0\n")
            assert attempt.result(timeout=WAIT) is True


@pytest.mark.parametrize(
    ("driver", "recover"),
    [("connect", True), ("connect", False), ("auto-refusal", False), ("auto-disconnect", False)],
    ids=["inner-retry", "cancel-inner-wait", "cancel-after-refusal", "cancel-after-disconnect"],
)
def test_client_waits_once_before_redial(
    tmp_path, monkeypatch, dial_target, driver, recover
):
    auto = driver != "connect"
    client = _client(tmp_path, "client", dial_target.getsockname()[1],
                     is_wait_server=driver != "auto-refusal", is_auto_reconnect=auto)
    if driver == "auto-disconnect":
        dial_target.listen()
    steps = Queue()
    dialer = None
    connect, wait_for = socket.socket.connect, threading.Condition.wait_for

    def observe_dial(sock, address):
        nonlocal dialer
        dialer = threading.current_thread()
        steps.put("dial")
        try:
            return connect(sock, address)
        except ConnectionRefusedError:
            dial_target.listen()  # the next real TCP request could now succeed
            raise

    def observe_wait_for(condition, predicate, timeout=None):
        if threading.current_thread() is not dialer or timeout is None or client.running:
            return wait_for(condition, predicate, timeout)
        steps.put(("wait", timeout))
        # Keep the cancellation deadline beyond the watchdog so expiry cannot pass as close.
        stopped = wait_for(condition, predicate, timeout if recover else 2 * WAIT)
        steps.put(("stopped", stopped))
        return stopped

    monkeypatch.setattr(socket.socket, "connect", observe_dial)
    monkeypatch.setattr(threading.Condition, "wait_for", observe_wait_for)
    with _connect_call(client, auto=auto) as (attempt, callers):
        assert steps.get(timeout=WAIT) == "dial"
        if driver == "auto-disconnect":
            with _mode_peer(dial_target) as peer:
                peer.sendall(b"/crypto_mode 0\n")
                assert wait_until(lambda: client._resume_thread is not None)  # admitted session
        assert steps.get(timeout=WAIT) == ("wait", 1)
        if recover:
            assert steps.get(timeout=WAIT) == ("stopped", False)
            assert steps.get(timeout=WAIT) == "dial"
            with _mode_peer(dial_target) as peer:
                peer.sendall(b"/crypto_mode 0\n")
                assert attempt.result(timeout=WAIT) is True
                assert peer.getpeername() == client.client_socket.getsockname()
        else:
            callers.submit(client.close).result(timeout=WAIT)
            assert steps.get(timeout=WAIT) == ("stopped", True)
            assert attempt.result(timeout=WAIT) is (None if auto else False)
        assert steps.empty() and not select.select([dial_target], [], [], 0)[0]


def test_terminal_client_close_stops_auto_reconnect(tmp_path):
    server, thread = _server(tmp_path, "server")
    client = _client(
        tmp_path, "client", server.port, is_wait_server=True, is_auto_reconnect=True
    )
    runner = threading.Thread(target=client.start_TCP_client, daemon=True)
    try:
        runner.start()
        assert wait_until(lambda: _peer_on(server, client) is not None)
        old_control = client.client_socket
        _stop_server(server, thread)
        # Wait for an actual post-disconnect retry, not just running=False (the
        # reconnect driver could still be sleeping and take its terminal branch).
        assert wait_until(lambda: client.client_socket is not old_control, timeout=WAIT)
        client.close()
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((HOST, server.port))
            listener.listen(1)
            runner.join(timeout=WAIT)
            assert not runner.is_alive()
            assert client.connect() is False
            assert not select.select([listener], [], [], 0)[0], "connected after terminal close"
    finally:
        client.close()
        _stop_server(server, thread)
        runner.join(timeout=WAIT)


def test_late_client_close_preserves_reassigned_port_range(tmp_path):
    server, thread = _server(tmp_path, "server", is_hand_alloc_port=True)
    old = _client(tmp_path, "old", server.port)
    new = _client(tmp_path, "new", server.port)
    record = Path(old.project_temp_info_dir) / "clients_port_info.log"
    try:
        with closing(old), closing(new):
            assert old.connect() and wait_until(lambda: record.is_file() and record.stat().st_size)
            assert old.send_message(old.client_socket, "/quit")
            old.receive_thread.join(WAIT)
            assert not old.receive_thread.is_alive() and not record.exists()

            assert new.connect() and wait_until(lambda: record.is_file() and record.stat().st_size)
            assert old.client_num == new.client_num  # the freed ID really was reused
            reservation = record.read_bytes()
            old.close()
            assert record.is_file() and record.read_bytes() == reservation
        assert not record.exists() and not Path(new.client_port_lock_file).exists()
    finally:
        _stop_server(server, thread)
    assert not Path(server.port_temp_info_path).exists()
    assert not Path(server.server_port_lock_file).exists()


def _disconnect(client, peer):
    peer.shutdown(socket.SHUT_RDWR)
    client.receive_thread.join(WAIT)
    assert not client.receive_thread.is_alive()


@contextmanager
def _manual_loan(client):
    port = background_call(client.palloc).result(timeout=WAIT)
    assert port is not None and port > 0
    try:
        yield port
    finally:
        client.pfree(port)


def test_retired_port_range_waits_for_old_loans_and_can_be_reused(port_session):
    client, connect = port_session
    remote = client.host, client.port
    record = Path(client.project_temp_info_dir) / "clients_port_info.log"
    peer_a = connect(128)
    with ExitStack() as session_b:
        with _manual_loan(client):  # last loan keeps A's row alive
            with _manual_loan(client) as port, socket.socket() as listener:
                listener.bind((client.client_host, port))
                listener.listen(1)
                listener.settimeout(WAIT)
                old_row, = ast.literal_eval(record.read_text())
                _disconnect(client, peer_a)
                assert ast.literal_eval(record.read_text()) == [old_row]

                peer_b = connect(128)
                new_port = session_b.enter_context(_manual_loan(client))
                still_old, new_row = ast.literal_eval(record.read_text())
                assert still_old == old_row and old_row["client_id"] != new_row["client_id"]
                assert (old_row["max_port"] < new_row["min_port"]
                        or new_row["max_port"] < old_row["min_port"])
                assert new_row["min_port"] <= new_port <= new_row["max_port"]
                assert client.client_socket.getpeername() == (client.host, client.port) == remote
                with socket.create_connection(listener.getsockname(), WAIT) as caller:
                    with closing(listener.accept()[0]) as accepted:
                        caller.sendall(b"A")
                        assert accepted.recv(1) == b"A"
            assert ast.literal_eval(record.read_text()) == [old_row, new_row]
        assert ast.literal_eval(record.read_text()) == [new_row]
        _disconnect(client, peer_b)

        # B's local base moved. The next dial must still reach the original peer;
        # it can take A's range while B retains its own outstanding loan.
        connect(128)
        with _manual_loan(client) as reused:
            still_b, reused_row = ast.literal_eval(record.read_text())
            assert still_b == new_row
            assert (reused_row["min_port"], reused_row["max_port"]) == (
                old_row["min_port"], old_row["max_port"]
            )
            assert old_row["min_port"] <= reused <= old_row["max_port"]
            assert client.client_socket.getpeername() == remote
        client.close()
        assert ast.literal_eval(record.read_text()) == [new_row]
    assert not record.exists() and not Path(client.client_port_lock_file).exists()


def test_policy_wait_cancels_with_its_session_not_the_replacement(port_session, monkeypatch):
    client, connect = port_session
    old_peer = connect()
    waiting = threading.Event()
    original_wait = client._connection_changed.wait

    def observe_wait(timeout=None):
        waiting.set()
        return original_wait(timeout)

    monkeypatch.setattr(client._connection_changed, "wait", observe_wait)
    old_borrow = background_call(client.palloc)
    assert waiting.wait(WAIT)
    _disconnect(client, old_peer)
    assert old_borrow.result(timeout=WAIT) is None
    connect("NO_LIMIT")
    assert background_call(client.palloc).result(timeout=WAIT) == 0


@pytest.mark.parametrize("outcome", ["space-freed", "peer-eof", "close"])
def test_full_registry_keeps_reader_responsive(port_session, monkeypatch, outcome):
    client, connect = port_session
    record = Path(client.project_temp_info_dir) / "clients_port_info.log"
    taken = [{"client_id": 7, "min_port": 1, "max_port": 65535, "pid": os.getpid()}]
    record.write_text(str(taken))
    peer = connect()
    no_gap, retry = threading.Event(), threading.Event()
    wait = client._port_range_lock.wait

    def hold_first_scan(timeout=None):
        # Stable point after the scan found no gap and released the on-disk lock.
        no_gap.set()
        assert retry.wait(WAIT)
        return wait(timeout)

    monkeypatch.setattr(client._port_range_lock, "wait", hold_first_scan)
    client.register_command("/range_ping", lambda *_: client.send_message(
        client.client_socket, "range-pong"), "server")
    pending = background_call(client.palloc)
    try:
        peer.sendall(b"/client_alloc_port_range 16\n")
        assert no_gap.wait(WAIT)
        peer.sendall(b"/range_ping\n")
        with peer.makefile("rb") as stream:
            assert stream.readline() == b"range-pong\n"
        assert not pending.done() and ast.literal_eval(record.read_text()) == taken
        assert not Path(client.client_port_lock_file).exists()
        if outcome == "space-freed":
            record.unlink()  # external release, no in-process notification
    finally:
        retry.set()
    if outcome == "space-freed":
        port = pending.result(timeout=WAIT)
        row, = ast.literal_eval(record.read_text())
        assert row["min_port"] <= port <= row["max_port"] and port > 0
        client.pfree(port)
        client.close()
        assert not record.exists()
    else:
        if outcome == "peer-eof":
            _disconnect(client, peer)
        else:
            client.close()
        assert pending.result(timeout=WAIT) is None
        assert ast.literal_eval(record.read_text()) == taken



@contextmanager
def _registration_waiters(client, monkeypatch):
    """Park two real palloc calls on A. Don't let the second finish until B has borrowed."""
    parked, release_late = Queue(), threading.Event()
    condition = client._connection_changed
    wait = condition.wait
    local = threading.local()

    def observe_wait(timeout=None):
        if not hasattr(local, "late"):
            return wait(timeout)
        late = local.late
        del local.late
        parked.put(late)
        woke = wait(timeout)
        if late:
            condition.release()
            try:
                assert release_late.wait(2 * WAIT)
            finally:
                condition.acquire()
        return woke

    def borrow(late):
        local.late = late
        return client.palloc()

    monkeypatch.setattr(condition, "wait", observe_wait)
    early, delayed = (background_call(borrow, late) for late in (False, True))
    try:
        assert {parked.get(timeout=WAIT), parked.get(timeout=WAIT)} == {False, True}
        yield early, delayed
    finally:
        release_late.set()


@pytest.mark.parametrize("operation", ["r", "w"], ids=["registry-read", "registry-write"])
def test_registration_io_failure_reaches_waiters_and_does_not_poison_reconnect(
    port_session, monkeypatch, operation,
):
    client, connect = port_session
    peer = connect()
    record = Path(client.project_temp_info_dir) / "clients_port_info.log"
    # Get the native OS error for opening a directory, including on Windows.
    with pytest.raises(OSError) as expected, record.parent.open(operation):
        pytest.fail("a directory unexpectedly opened as a registry file")
    if operation == "r":
        record.mkdir()
    else:
        real_open = builtins.open

        def occupy_at_write(path, mode="r", *args, **kwargs):
            if path == str(record) and mode == "w":
                assert Path(client.client_port_lock_file).is_file(), "registry writes must hold the lock"
                record.mkdir()  # the path changed between discovery and the real open()
            return real_open(path, mode, *args, **kwargs)

        monkeypatch.setattr(builtins, "open", occupy_at_write)

    with _registration_waiters(client, monkeypatch) as (early, delayed):
        peer.sendall(b"/client_alloc_port_range 4\n")
        first = early.exception(timeout=WAIT)
        assert type(first) is type(expected.value) and first.errno == expected.value.errno
        assert first.filename == str(record)
        client.receive_thread.join(WAIT)
        assert not client.receive_thread.is_alive()
        assert not Path(client.client_port_lock_file).exists()
        record.rmdir()
        connect("NO_LIMIT")
        assert background_call(client.palloc).result(timeout=WAIT) == 0
    second = delayed.exception(timeout=WAIT)
    assert type(second) is type(first) and second is not first
    assert (second.errno, second.filename) == (first.errno, str(record))


def test_server_stop_from_custom_worker_retains_range_until_loan_return(tmp_path):
    server, server_thread = _server(
        tmp_path,
        "server",
        is_hand_alloc_port=True,
        max_clients=1,
        port_range_num=1,
    )
    client = _client(tmp_path, "client", server.port)
    record = Path(server.port_temp_info_path)
    loan = server.palloc()
    stopped = threading.Event()

    def stop_self(_client_socket, _client_address, _command):
        server.stop()
        stopped.set()

    server.register_command("/stop_self", stop_self, "server", run_in_thread=True)
    try:
        assert client.connect()
        client.send_message(client.client_socket, "/stop_self")
        assert stopped.wait(WAIT)
        assert wait_until(lambda: not server_thread.is_alive(), timeout=WAIT)
        assert server.palloc() is None
        assert record.exists()
        server.pfree(loan)
        assert not record.exists()
    finally:
        client.close()
        _stop_server(server, server_thread)


def test_server_worker_stop_cleanup_failure_retries_from_external_stop(
    tmp_path, monkeypatch
):
    server, server_thread = _server(
        tmp_path,
        "server",
        is_hand_alloc_port=True,
        max_clients=1,
        port_range_num=1,
    )
    client = _client(tmp_path, "client", server.port)
    record = Path(server.port_temp_info_path)
    loan = server.palloc()
    stopped = threading.Event()

    def stop_self(_client_socket, _client_address, _command):
        server.stop()
        stopped.set()

    server.register_command("/stop_self", stop_self, "server", run_in_thread=True)
    attempts = []
    real_hand_free = server._hand_free_port
    try:
        assert client.connect()
        client.send_message(client.client_socket, "/stop_self")
        assert stopped.wait(WAIT)
        assert wait_until(lambda: not server_thread.is_alive(), timeout=WAIT)
        assert record.exists()

        def fail_once():
            attempts.append(1)
            if len(attempts) == 1:
                raise OSError(errno.EIO, "injected unregister failure")
            return real_hand_free()

        monkeypatch.setattr(server, "_hand_free_port", fail_once)
        with pytest.raises(OSError) as excinfo:
            server.pfree(loan)
        assert excinfo.value.errno == errno.EIO
        assert record.exists()
        server.stop()
        assert not record.exists()
        assert len(attempts) == 2
    finally:
        client.close()
        _stop_server(server, server_thread)


@pytest.mark.parametrize("async_io", [False, True], ids=["thread", "asyncio"])
def test_running_all_privileged_range_keeps_control_and_listener(
    tmp_path, monkeypatch, async_io
):
    server, server_thread = _server(
        tmp_path,
        "server",
        is_hand_alloc_port=True,
        max_clients=2,
        port_range_num=2,
        is_asynic_clients_io=async_io,
    )
    client = _client(tmp_path, "client", server.port)
    received_from_client = Queue()
    received_from_server = Queue()
    server.register_command(
        "/privilege_ping",
        lambda _sock, _address, command: received_from_client.put(command),
        "server",
    )
    client.register_command(
        "/privilege_marker",
        lambda _sock, _address, command: received_from_server.put(command),
        "server",
    )
    loan = replacement = None
    try:
        assert client.connect()
        assert wait_until(lambda: _peer_on(server, client) is not None)
        peer = _peer_on(server, client)
        loan = server.palloc()
        assert isinstance(loan, int) and loan > 0
        record = Path(server.port_temp_info_path)
        before = record.read_bytes()
        floor = [1]
        monkeypatch.setattr(
            connect_tcp_module, "_first_unprivileged_port", lambda host: floor[0]
        )
        floor[0] = server.max_port + 1
        with pytest.raises(PermissionError):
            server.palloc()
        assert server.running and not server._stopped
        assert loan in server.all_allocated_ports_list
        assert record.read_bytes() == before
        assert client.send_message(client.client_socket, "/privilege_ping")
        assert received_from_client.get(timeout=WAIT) == "/privilege_ping"
        assert server.send_message(
            server.clients[peer]["socket"], "/privilege_marker"
        )
        assert received_from_server.get(timeout=WAIT) == "/privilege_marker"
        with socket.create_connection((HOST, server.port), timeout=WAIT):
            pass
        floor[0] = 1
        server.pfree(loan)
        replacement = server.palloc()
        assert isinstance(replacement, int) and replacement > 0
        server.pfree(replacement)
        replacement = None
    finally:
        if replacement is not None:
            server.pfree(replacement)
        if loan is not None and loan in server.all_allocated_ports_list:
            server.pfree(loan)
        client.close()
        _stop_server(server, server_thread)
