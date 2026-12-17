"""Integration tests for Server manual port registration and binding."""

import ast
import errno
import socket
import struct
import sys
import threading
import time
from pathlib import Path

import pytest
from helpers import (
    background_call,
    free_port,
    isolate_instance_files,
    request_transfer_listener,
    server_ready,
    wait_until,
)

from PyFlow.network_api import rsa_crypto
from PyFlow.network_api import connect_tcp as connect_tcp_module
from PyFlow.network_api.connect_tcp import TCP_Client_Base, TCP_Server_Base


class _DummyControlSocket:
    def fileno(self):
        return -1

    def shutdown(self, how):
        pass

    def close(self):
        pass


def _manual_server(port, **overrides):
    options = {
        "host": "127.0.0.1",
        "port": port,
        "max_clients": 1,
        "port_add_step": 1,
        "port_range_num": 3,
        "is_extend_command": True,
        "is_print_log": False,
        "is_hand_alloc_port": True,
    }
    options.update(overrides)
    return TCP_Server_Base(**options)


def _bind_free_pair():
    for _ in range(128):
        high = free_port()
        if high < 200:
            continue
        low_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        high_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            low_sock.bind(("127.0.0.1", high - 1))
            high_sock.bind(("127.0.0.1", high))
        except OSError:
            low_sock.close()
            high_sock.close()
            continue
        return high, low_sock, high_sock
    raise RuntimeError("could not find two consecutive free loopback ports")


def _free_port_block(count):
    for _ in range(128):
        low = free_port()
        if low < 200 or low + count - 1 > 65535:
            continue
        sockets = []
        try:
            for port in range(low, low + count):
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sockets.append(sock)
                sock.bind(("127.0.0.1", port))
        except OSError:
            for sock in sockets:
                sock.close()
            continue
        for sock in sockets:
            sock.close()
        return low
    raise RuntimeError(f"could not find {count} consecutive free loopback ports")


def _free_manual_range_base():
    # _manual_server defaults to step 1 and three steps: [base - 3, base + 4].
    return _free_port_block(8) + 3


def _run_manual_task_with_deadline(server, operation, timeout=10.0):
    outcome = {}

    def run():
        try:
            outcome["result"] = operation()
        except BaseException as exc:
            outcome["exception"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        server.stop()
        thread.join(5.0)
        if thread.is_alive():
            raise AssertionError("manual-port worker did not stop after server.stop()")
        raise AssertionError("manual-port operation exceeded its deadline")
    if "exception" in outcome:
        raise outcome["exception"]
    return outcome.get("result")


class _PublishBarrierCondition(threading.Condition):
    def __init__(self, original, creator_ref, enabled, reached, release):
        super().__init__(original._lock)
        self._creator_ref = creator_ref
        self._enabled = enabled
        self._reached = reached
        self._release = release

    def __exit__(self, *args):
        result = super().__exit__(*args)
        if self._enabled[0] and threading.current_thread() is self._creator_ref[0]:
            self._reached.set()
            assert self._release.wait(5.0)
        return result


def _pause_temporary_creation(
    server, monkeypatch, operation, *, target_name, phase
):
    reached = threading.Event()
    release = threading.Event()
    enabled = [False]
    creator_ref = [None]
    worker_threads = []
    if phase == "after_publish":
        barrier = _PublishBarrierCondition(
            server._port_loan_condition, creator_ref, enabled, reached, release
        )
        monkeypatch.setattr(server, "_port_loan_condition", barrier)
    real_start = threading.Thread.start

    def start(thread):
        target = getattr(thread, "_target", None)
        if getattr(target, "__name__", "") == target_name:
            worker_threads.append(thread)
            if phase == "before_start":
                reached.set()
                assert release.wait(5.0)
                real_start(thread)
            elif phase == "after_start":
                real_start(thread)
                reached.set()
                assert release.wait(5.0)
            else:
                real_start(thread)
                enabled[0] = True
        else:
            real_start(thread)

    monkeypatch.setattr(threading.Thread, "start", start)
    outcome = {}

    def create():
        try:
            outcome["value"] = operation()
        except BaseException as exc:
            outcome["error"] = exc

    creator = threading.Thread(target=create, daemon=True)
    creator_ref[0] = creator
    creator.start()
    return creator, reached, release, worker_threads, outcome


def _loopback_listener():
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(2.0)
    return listener


def _observe_pfree(server, monkeypatch):
    releases = []
    free = server.pfree

    def observed(port):
        free(port)
        releases.append(port)

    monkeypatch.setattr(server, "pfree", observed)
    return releases


def _reporting_handler(finished):
    def handler(conn, _addr):
        try:
            with conn:
                conn.sendall(f"{conn.getsockname()[1]}\n".encode("ascii"))
                conn.recv(1)
        finally:
            finished.set()

    return handler


def _connect_and_read_reported_port(port, finished):
    with socket.create_connection(("127.0.0.1", port), timeout=2.0) as peer:
        with peer.makefile("rb") as stream:
            reported = int(stream.readline())
    assert finished.wait(2.0)
    return reported


@pytest.fixture
def make_server(isolated_tcp_files):
    servers = []

    def make(port, **overrides):
        server = _manual_server(port, **overrides)
        servers.append(server)
        return server

    try:
        yield make
    finally:
        for server in reversed(servers):
            server.stop()


def _rows(server):
    return ast.literal_eval(Path(server.port_temp_info_path).read_text(encoding="utf-8"))


def _assert_registration(server, port, min_port, max_port):
    assert server.port == port
    assert (server.min_port, server.max_port) == (min_port, max_port)
    assert server.all_allocated_ports_list == [port]
    assert (server.add_latest_port, server.minus_latest_port) == (port + 1, port)
    rows = _rows(server)
    own = [row for row in rows if row["server_id"] == server.server_num]
    assert len(own) == 1
    assert (own[0]["port"], own[0]["min_port"], own[0]["max_port"]) == (
        port,
        min_port,
        max_port,
    )
    return rows


def _observe_loan_waits(server, monkeypatch):
    waiting = threading.Event()
    real_wait = server._port_loan_condition.wait

    def observe_wait(timeout=None):
        waiting.set()
        return real_wait(timeout)

    monkeypatch.setattr(server._port_loan_condition, "wait", observe_wait)
    return waiting


def _isolate_file_instance(instance, tmp_path, name):
    isolate_instance_files(instance, tmp_path, name)
    instance.sent_events_log_file = str(tmp_path / f"{name}_sent_events_log.json")
    instance.sent_messages_log_file = str(tmp_path / f"{name}_sent_messages_log.json")


def _configure_crypto(instance, tmp_path, name):
    root = tmp_path / f"crypto_{name}"
    for child in ("pvt_key", "pub_key", "ssh"):
        (root / child).mkdir(parents=True, exist_ok=True)
    crypto = instance.crypto
    crypto.pvt_key_dir = str(root / "pvt_key")
    crypto.pub_key_dir = str(root / "pub_key")
    crypto.ssh_dir = str(root / "ssh")
    crypto.registry_path = str(root / "pub_key" / "pub_key.json")


def _require_crypto():
    try:
        rsa_crypto.load_library()
    except rsa_crypto.CryptoLibraryError:
        pytest.skip("libcrypto_api not built")


def _make_file_client(server, tmp_path, name, *, encrypt=False, recv_dir=None):
    if encrypt:
        _require_crypto()
    client = TCP_Client_Base(
        host=server.host,
        port=server.port,
        client_host=server.host,
        is_extend_command=True,
        is_input_command_in_console=False,
        is_enable_encrypto=encrypt,
        is_wait_server=False,
        is_print_log=False,
    )
    _isolate_file_instance(client, tmp_path, name)
    if encrypt:
        _configure_crypto(client, tmp_path, name)
    if recv_dir is None:
        recv_dir = tmp_path / f"recv_{name}"
        recv_dir.mkdir()
    client.file_transfer_dir = str(recv_dir)
    # The manual-Server helper announces NO_LIMIT for client ranges so this
    # suite observes only Server-side manual ownership; retain the pre-connect
    # default for any path that allocates before that announcement arrives.
    client.is_hand_alloc_port = False
    return client, recv_dir


def _start_manual_file_server(
    make_server, tmp_path, *, encrypt=False, base=None, **overrides
):
    if encrypt:
        _require_crypto()
    if base is None:
        base = _free_port_block(16) + 3
    options = {
        "is_input_command_in_console": False,
        "is_enable_encrypto": encrypt,
    }
    options.update(overrides)
    server = make_server(base, **options)
    # This suite measures Server-side manual ownership. Announce NO_LIMIT for
    # Client ranges so test Clients do not maintain a second manual range (and
    # share the Client port registry) in each scenario.
    server.each_client_port_range = "NO_LIMIT"
    _isolate_file_instance(server, tmp_path, "server")
    server_recv = tmp_path / "server_recv"
    server_recv.mkdir()
    server.file_transfer_dir = str(server_recv)
    if encrypt:
        _configure_crypto(server, tmp_path, "server")
    thread = threading.Thread(target=server.start_TCP_Server, daemon=True)
    thread.start()
    if not server_ready(server):
        server.stop()
        thread.join(timeout=5)
        raise AssertionError("manual file server did not start")
    return server, thread, base


def _observe_transfer_borrows(server, monkeypatch):
    borrowed = []
    real_borrow = server._borrow_transfer_port

    def observed():
        port, loan = real_borrow()
        borrowed.append((port, loan))
        return port, loan

    monkeypatch.setattr(server, "_borrow_transfer_port", observed)
    return borrowed


def _observe_transfer_borrow_threads(server, monkeypatch):
    records = []
    real_borrow = server._borrow_transfer_port

    def observed():
        port, loan = real_borrow()
        records.append((threading.get_ident(), port, loan))
        return port, loan

    monkeypatch.setattr(server, "_borrow_transfer_port", observed)
    return records


def _crypto_push_idle(server):
    with server._crypto_lock:
        return not server._crypto_push_active


def _record_accepted_peers(monkeypatch):
    records = []
    real_accept = socket.socket.accept

    def accept(sock, *args, **kwargs):
        conn, addr = real_accept(sock, *args, **kwargs)
        try:
            local = sock.getsockname()[1]
        except OSError:
            local = None
        peer = addr[1] if isinstance(addr, tuple) and len(addr) > 1 else None
        records.append((local, peer))
        return conn, addr

    monkeypatch.setattr(socket.socket, "accept", accept)
    return records


def _record_server_accepts(monkeypatch, server):
    records = []
    real_accept = socket.socket.accept

    def accept(sock, *args, **kwargs):
        conn, addr = real_accept(sock, *args, **kwargs)
        try:
            local = sock.getsockname()[1]
        except OSError:
            local = None
        peer = addr[1] if isinstance(addr, tuple) and len(addr) > 1 else None
        is_server = False
        frame = sys._getframe(1)
        while frame is not None:
            owner = frame.f_locals.get("self")
            if isinstance(owner, TCP_Server_Base):
                is_server = owner is server
                break
            if isinstance(owner, TCP_Client_Base):
                break
            frame = frame.f_back
        records.append((local, peer, is_server))
        return conn, addr

    monkeypatch.setattr(socket.socket, "accept", accept)
    return records


def _record_server_transfer_port_announcements(server, monkeypatch):
    announcements = []
    real_send = server.send_message

    def send(target, message, *args, **kwargs):
        if isinstance(message, str) and message.startswith("/server_file_transfer_port "):
            parts = message.split()
            try:
                announcements.append((int(parts[1]), int(parts[2])))
            except (IndexError, ValueError):
                pass
        return real_send(target, message, *args, **kwargs)

    monkeypatch.setattr(server, "send_message", send)
    return announcements


def _connected_file_client(server, tmp_path, name):
    client, recv_dir = _make_file_client(server, tmp_path, name)
    assert client.connect()
    assert wait_until(
        lambda: client.client_socket.getsockname() in server.clients, timeout=5
    )
    assert wait_until(lambda: client.is_hand_alloc_port is False, timeout=5)
    return client, recv_dir


def _connect_control_outside_manual_range(server):
    """Connect a raw control socket without consuming a manual-range port."""
    for _ in range(128):
        candidate = free_port()
        if server.min_port <= candidate <= server.max_port:
            continue
        control = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            control.bind((server.host, candidate))
            control.settimeout(2.0)
            control.connect((server.host, server.port))
            return control
        except OSError:
            control.close()
    raise AssertionError(
        "could not connect with a control port outside the manual range"
    )


def _server_receive_control(server, client):
    client_addr = client.client_socket.getsockname()
    assert wait_until(lambda: client_addr in server.clients, timeout=5)
    return client_addr, server.clients[client_addr]["socket"]


def _fail_hand_free_once(server, monkeypatch):
    attempts = []
    real_hand_free = server._hand_free_port

    def fail_once():
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError(errno.EIO, "injected unregister failure")
        return real_hand_free()

    monkeypatch.setattr(server, "_hand_free_port", fail_once)
    return attempts


def _start_direct_receive(server, client, command):
    client_addr, control = _server_receive_control(server, client)
    return background_call(
        server.file_transfer_server_recv_server_start,
        f"{client_addr[0]}:{client_addr[1]}",
        control,
        command,
    )


def _accepted_manual_listener_ports(server, accepted):
    return sorted(
        local
        for local, _peer, is_server in accepted
        if is_server and local is not None and server.min_port <= local <= server.max_port
    )


def _assert_receive_announcements(server, announcements, accepted):
    announced = sorted(port for port, _fid in announcements)
    assert announced, "the receive listener was not announced"
    accepted_ports = _accepted_manual_listener_ports(server, accepted)
    assert announced == accepted_ports
    assert all(server.min_port <= port <= server.max_port for port in announced)
    return announced


def _assert_port_rebindable(server, port, *, reuse=False):
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if reuse:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind((server.host, port))
    finally:
        probe.close()


@pytest.fixture
def manual_file_pair(make_server, tmp_path):
    server, thread, _base = _start_manual_file_server(make_server, tmp_path)
    client = None
    try:
        client, recv_dir = _make_file_client(server, tmp_path, "client")
        assert client.connect()
        yield server, client, recv_dir, tmp_path
    finally:
        if client is not None:
            client.close()
        server.stop()
        thread.join(timeout=5)


@pytest.fixture
def manual_forward_server(make_server, tmp_path):
    server, thread, _base = _start_manual_file_server(
        make_server, tmp_path, max_clients=4, port_range_num=8
    )
    try:
        yield server, tmp_path
    finally:
        server.stop()
        thread.join(timeout=5)


@pytest.fixture
def manual_crypto_pair(make_server, tmp_path, monkeypatch):
    _require_crypto()
    server, thread, _base = _start_manual_file_server(
        make_server, tmp_path, encrypt=True, max_clients=2
    )
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    push_results = []
    real_push = server._crypto_push_pub_to_client

    def observed_push(*args, **kwargs):
        result = real_push(*args, **kwargs)
        push_results.append(result)
        return result

    monkeypatch.setattr(server, "_crypto_push_pub_to_client", observed_push)
    client = None
    try:
        client, recv_dir = _make_file_client(
            server, tmp_path, "client", encrypt=True
        )
        assert client.connect()
        assert wait_until(lambda: push_results, timeout=20), (
            "server public-key push did not run"
        )
        assert wait_until(lambda: _crypto_push_idle(server), timeout=20)
        assert wait_until(
            lambda: server.all_allocated_ports_list == [server.port], timeout=20
        )
        yield server, client, recv_dir, tmp_path, borrowed, released, push_results
    finally:
        if client is not None:
            client.close()
        server.stop()
        thread.join(timeout=5)


def test_registration_uses_final_base_for_disk_and_memory(make_server):
    """Second 35509 server records 35517 and allocates from its final base."""
    first = make_server(35509)
    _assert_registration(first, 35509, 35506, 35513)

    second = make_server(35509)
    rows = _assert_registration(second, 35517, 35514, 35521)
    assert [row["port"] for row in rows] == [35509, 35517]

    borrowed = second.palloc()
    try:
        assert borrowed == 35519  # noqa: PLR2004
    finally:
        second.pfree(borrowed)


def test_registration_avoids_every_live_registration(make_server):
    """The third server checks both earlier records, not only the last one."""
    first = make_server(35509)
    second = make_server(36509)
    _assert_registration(first, 35509, 35506, 35513)
    _assert_registration(second, 36509, 36506, 36513)

    third = make_server(35509)
    rows = _assert_registration(third, 35517, 35514, 35521)
    assert [row["port"] for row in rows] == [35509, 36509, 35517]


@pytest.mark.parametrize("preferred_port", [35502, 35516])
def test_registration_avoids_endpoint_only_overlap(make_server, preferred_port):
    """A range touching a live range at either endpoint is moved above it."""
    make_server(35509)
    server = make_server(preferred_port)
    rows = _assert_registration(server, 35517, 35514, 35521)
    assert [row["port"] for row in rows] == [35509, 35517]


def test_registration_removes_all_stale_rows(make_server, tmp_path):
    """A stale-only log is reclaimed before the new range is registered."""
    record = tmp_path / ".Flow" / "temp_info" / "server_port_info.log"
    record.parent.mkdir(parents=True)
    record.write_text(
        str(
            [
                {
                    "server_id": 9,
                    "host": "127.0.0.1",
                    "port": 35509,
                    "min_port": 35506,
                    "max_port": 35513,
                    "is_running": True,
                    "pid": 2**30,
                    "started_at": time.time(),
                }
            ]
        ),
        encoding="utf-8",
    )

    server = make_server(35509)
    _assert_registration(server, 35509, 35506, 35513)
    rows = _rows(server)
    assert len(rows) == 1
    assert rows[0]["server_id"] == server.server_num


def test_registration_keeps_valid_rows_and_ignores_stale_overlap(make_server):
    """Drop a stale overlapping row, keep the live row and the preferred base."""
    first = make_server(40000)
    existing = _rows(first)[0]
    record = Path(first.port_temp_info_path)
    rows = _rows(first)
    rows.append(
        {
            "server_id": 9,
            "host": "127.0.0.1",
            "port": 35509,
            "min_port": 35506,
            "max_port": 35513,
            "is_running": True,
            "pid": 2**30,
            "started_at": time.time(),
        }
    )
    record.write_text(str(rows), encoding="utf-8")

    server = make_server(35509)
    _assert_registration(server, 35509, 35506, 35513)
    rows = _rows(server)
    assert [row["port"] for row in rows] == [40000, 35509]
    assert rows[0] == existing


def test_manual_port_waiters_get_one_new_holder_per_return(make_server):
    """A full range wakes at most one borrower for each returned port."""
    # All candidates must be bindable for the exact order below; a fixed base
    # can inherit an occupied port from an earlier test's connection.
    base = _free_manual_range_base()
    server = make_server(base)
    held = _run_manual_task_with_deadline(
        server, lambda: [server.palloc() for _ in range(7)]
    )
    assert held == [
        base + 2,
        base + 3,
        base + 4,
        base + 1,
        base - 1,
        base - 2,
        base - 3,
    ]

    results = []
    results_lock = threading.Lock()
    results_changed = threading.Condition(results_lock)
    all_waiting = threading.Event()
    entered_lock = threading.Lock()
    entered = 0
    waiter_count = 3
    real_wait = server._port_loan_condition.wait

    def counted_wait(*args, **kwargs):
        nonlocal entered
        with entered_lock:
            entered += 1
            if entered >= waiter_count:
                all_waiting.set()
        return real_wait(*args, **kwargs)

    server._port_loan_condition.wait = counted_wait
    start = threading.Barrier(waiter_count)

    def borrow():
        start.wait()
        port = server.palloc()
        with results_changed:
            results.append(port)
            results_changed.notify_all()

    threads = [
        threading.Thread(target=borrow, daemon=True) for _ in range(waiter_count)
    ]
    try:
        for thread in threads:
            thread.start()
        assert all_waiting.wait(2.0)
        for released in (base + 3, base - 2, base + 1):
            assert released in held
            held.remove(released)
            with results_changed:
                before = len(results)
            server.pfree(released)
            with results_changed:
                assert results_changed.wait_for(lambda: len(results) == before + 1, timeout=2.0)
                assert results[-1] == released
        for thread in threads:
            thread.join(2.0)
            assert not thread.is_alive()
        assert results == [base + 3, base - 2, base + 1]
    finally:
        server._port_loan_condition.wait = real_wait
        for thread in threads:
            thread.join(2.0)
    for port in held + results:
        server.pfree(port)
    assert server.all_allocated_ports_list == [server.port]


def _install_palloc_failure(monkeypatch, server, failure):
    if failure == "cancelled":
        monkeypatch.setattr(server, "palloc", lambda: None)
        return

    def deny():
        raise PermissionError("manual port range contains only privileged ports")

    monkeypatch.setattr(server, "palloc", deny)


def _port_wait(handshakes, port=40000):
    def wait(handshake, timeout):
        handshakes.append(handshake)
        result = ("port", handshake["key"][1], port, "plain")
        handshake["result"] = result
        return result

    return wait


def _completed_relay(server):
    forwarder = _DummyControlSocket()
    originator = ("127.0.0.1", 53000)
    target = ("127.0.0.1", 53001)
    fid = 7
    server.clients[originator] = {"socket": forwarder}
    server._fid_routes[fid] = {
        "originator": originator,
        "targets": {target: 8},
        "completed": {target},
    }
    return forwarder, originator, target, fid


@pytest.mark.parametrize("failure", ["cancelled", "permission"])
def test_receive_file_start_cancels_on_borrow_failure(make_server, monkeypatch, failure):
    server = make_server(35509)
    _install_palloc_failure(monkeypatch, server, failure)
    calls = []
    monkeypatch.setattr(
        server, "file_transfer_mode_recv", lambda *args, **kwargs: calls.append("recv")
    )
    monkeypatch.setattr(server, "pfree", lambda port: calls.append(("pfree", port)))
    server.file_transfer_server_recv_server_start("127.0.0.1:1", object(), "/file payload")
    assert calls == []


@pytest.mark.parametrize("port", [0, 40000])
def test_receive_file_start_preserves_os_and_fixed_port(make_server, monkeypatch, port):
    server = make_server(35509)
    calls = []
    monkeypatch.setattr(server, "palloc", lambda: port)
    monkeypatch.setattr(
        server, "file_transfer_mode_recv", lambda *args, **kwargs: calls.append(("recv", args[1]))
    )
    monkeypatch.setattr(server, "pfree", lambda value: calls.append(("pfree", value)))
    server.file_transfer_server_recv_server_start("127.0.0.1:1", object(), "/file payload")
    assert calls == [("recv", port), ("pfree", port)]


@pytest.mark.parametrize("failure", ["cancelled", "permission"])
def test_crypto_push_cancels_on_borrow_failure(make_server, monkeypatch, failure):
    server = make_server(35509)
    _install_palloc_failure(monkeypatch, server, failure)
    handshakes = []
    calls = []
    monkeypatch.setattr(server, "send_message", lambda *args, **kwargs: True)
    monkeypatch.setattr(server._transfer_handshakes, "wait", _port_wait(handshakes))
    monkeypatch.setattr(
        server, "file_transfer_mode", lambda *args, **kwargs: calls.append(("transfer", args))
    )
    monkeypatch.setattr(server, "pfree", lambda port: calls.append(("pfree", port)))
    client_socket = object()
    assert server._crypto_push_pub_to_client(client_socket, ("127.0.0.1", 50000)) is False
    assert calls == []
    assert client_socket not in server._crypto_push_active
    control, fid = handshakes[0]["key"]
    assert server._transfer_handshakes.pending(control, fid) is None
    assert server._transfer_handshakes.occupied(control, fid) is False


@pytest.mark.parametrize("port", [0, 40000])
def test_crypto_push_preserves_os_and_fixed_port(make_server, monkeypatch, port):
    server = make_server(35509)
    handshakes = []
    calls = []
    monkeypatch.setattr(server, "palloc", lambda: port)
    monkeypatch.setattr(server, "send_message", lambda *args, **kwargs: True)
    monkeypatch.setattr(server._transfer_handshakes, "wait", _port_wait(handshakes))
    monkeypatch.setattr(
        server,
        "file_transfer_mode",
        lambda *args, **kwargs: calls.append(("transfer", args[3])) or True,
    )
    monkeypatch.setattr(server, "pfree", lambda value: calls.append(("pfree", value)))
    assert server._crypto_push_pub_to_client(object(), ("127.0.0.1", 50000)) is True
    assert calls == [("transfer", port), ("pfree", port)]


def test_crypto_push_returns_false_when_transfer_fails(make_server, monkeypatch):
    server = make_server(35509)
    handshakes = []
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    monkeypatch.setattr(server, "send_message", lambda *args, **kwargs: True)
    monkeypatch.setattr(server._transfer_handshakes, "wait", _port_wait(handshakes))
    monkeypatch.setattr(server, "file_transfer_mode", lambda *args, **kwargs: False)
    client_socket = object()
    assert server._crypto_push_pub_to_client(
        client_socket, ("127.0.0.1", 50000)
    ) is False
    assert len(borrowed) == 1
    port, loan = borrowed[0]
    assert loan.port is None
    assert released == [port]
    assert server.all_allocated_ports_list == [server.port]
    assert client_socket not in server._crypto_push_active
    control, fid = handshakes[0]["key"]
    assert server._transfer_handshakes.pending(control, fid) is None
    assert server._transfer_handshakes.occupied(control, fid) is False


@pytest.mark.parametrize("failure", ["stop", "permission"])
def test_crypto_push_reports_failure_after_borrow(make_server, monkeypatch, failure):
    server = make_server(35509)
    handshakes = []
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    floor = [1024]
    real_mode = server.file_transfer_mode
    monkeypatch.setattr(
        connect_tcp_module, "_first_unprivileged_port", lambda host: floor[0]
    )
    monkeypatch.setattr(connect_tcp_module.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(server, "send_message", lambda *args, **kwargs: True)
    monkeypatch.setattr(server._transfer_handshakes, "wait", _port_wait(handshakes))
    client_socket, control_peer = socket.socketpair()

    def failing_mode(*args, **kwargs):
        if failure == "stop":
            server.stop()
        else:
            floor[0] = 65535
        return real_mode(*args, **kwargs)

    monkeypatch.setattr(server, "file_transfer_mode", failing_mode)
    try:
        assert server._crypto_push_pub_to_client(
            client_socket, ("127.0.0.1", 50000)
        ) is False
        client_socket.sendall(b"control")
        assert control_peer.recv(7) == b"control"
        control_peer.sendall(b"still")
        assert client_socket.recv(5) == b"still"
    finally:
        floor[0] = 1024
        client_socket.close()
        control_peer.close()
    assert len(borrowed) == 1
    port, loan = borrowed[0]
    assert loan.port is None
    assert released == [port]
    assert server.all_allocated_ports_list == [server.port]
    assert client_socket not in server._crypto_push_active
    control, fid = handshakes[0]["key"]
    assert server._transfer_handshakes.pending(control, fid) is None
    assert server._transfer_handshakes.occupied(control, fid) is False


@pytest.mark.parametrize("failure", ["cancelled", "permission"])
def test_send_file_cancels_on_borrow_failure(make_server, monkeypatch, failure):
    server = make_server(35509)
    _install_palloc_failure(monkeypatch, server, failure)
    client_address = ("127.0.0.1", 50000)
    server.clients[client_address] = {"socket": _DummyControlSocket()}
    handshakes = []
    calls = []
    monkeypatch.setattr(server, "send_message", lambda *args, **kwargs: True)
    monkeypatch.setattr(server._transfer_handshakes, "wait", _port_wait(handshakes))
    monkeypatch.setattr(
        server, "file_transfer_mode", lambda *args, **kwargs: calls.append(("transfer", args))
    )
    monkeypatch.setattr(server, "pfree", lambda port: calls.append(("pfree", port)))
    message = f'/file "payload.bin" "({client_address[0]!r}, {client_address[1]})"'
    assert server.file_transfer_server_recv_client_start(message, None) is False
    assert calls == []
    control, fid = handshakes[0]["key"]
    assert server._transfer_handshakes.pending(control, fid) is None
    assert server._transfer_handshakes.occupied(control, fid) is False
    assert (client_address, fid) not in server._resume_sends


@pytest.mark.parametrize("port", [0, 40000])
def test_send_file_preserves_os_and_fixed_port(make_server, monkeypatch, port):
    server = make_server(35509)
    client_address = ("127.0.0.1", 50000)
    server.clients[client_address] = {"socket": _DummyControlSocket()}
    handshakes = []
    calls = []
    monkeypatch.setattr(server, "palloc", lambda: port)
    monkeypatch.setattr(server, "send_message", lambda *args, **kwargs: True)
    monkeypatch.setattr(server._transfer_handshakes, "wait", _port_wait(handshakes))
    monkeypatch.setattr(
        server, "file_transfer_mode", lambda *args, **kwargs: calls.append(("transfer", args[3]))
    )
    monkeypatch.setattr(server, "pfree", lambda value: calls.append(("pfree", value)))
    message = f'/file "payload.bin" "({client_address[0]!r}, {client_address[1]})"'
    assert server.file_transfer_server_recv_client_start(message, None) is None
    assert calls == [("transfer", port), ("pfree", port)]


def _resume_server(make_server, monkeypatch, *, observe_pfree=True):
    server = make_server(35509)
    peer = ("127.0.0.1", 50000)
    control_socket = _DummyControlSocket()
    fid = 17
    server.clients[peer] = {"socket": control_socket}
    server.file_upload_progress[(peer, fid)] = [0, 100, None, "payload.bin", peer]
    handshakes = []
    calls = []
    monkeypatch.setattr(server, "send_message", lambda *args, **kwargs: True)
    monkeypatch.setattr(server._transfer_handshakes, "wait", _port_wait(handshakes))
    monkeypatch.setattr(
        server, "file_transfer_mode", lambda *args, **kwargs: calls.append(("transfer", args))
    )
    if observe_pfree:
        monkeypatch.setattr(server, "pfree", lambda port: calls.append(("pfree", port)))

    def run(instance, key, target, send, *, control_socket, forward=False):  # noqa: PLR0913
        with connect_tcp_module._sending_transfer(
            instance, key, control_socket=control_socket
        ):
            entry = instance.file_upload_progress.get(key)
            if entry is not None:
                send(entry)
        return True

    monkeypatch.setattr(connect_tcp_module, "_start_resume_send", run)
    return server, peer, control_socket, fid, handshakes, calls


@pytest.mark.parametrize("failure", ["cancelled", "permission"])
def test_resume_send_cancels_on_borrow_failure(make_server, monkeypatch, failure):
    server, peer, control_socket, fid, handshakes, calls = _resume_server(
        make_server, monkeypatch
    )
    _install_palloc_failure(monkeypatch, server, failure)
    assert server._resume_on_socket(peer, fid, 0, control_socket) is True
    assert calls == []
    control, handshake_fid = handshakes[0]["key"]
    assert server._transfer_handshakes.pending(control, handshake_fid) is None
    assert server._transfer_handshakes.occupied(control, handshake_fid) is False
    assert (peer, fid) not in server._resume_sends


@pytest.mark.parametrize("port", [0, 40000])
def test_resume_send_preserves_os_and_fixed_port(make_server, monkeypatch, port):
    server, peer, control_socket, fid, _handshakes, calls = _resume_server(
        make_server, monkeypatch
    )
    monkeypatch.setattr(server, "palloc", lambda: port)
    monkeypatch.setattr(
        server,
        "file_transfer_mode",
        lambda *args, **kwargs: calls.append(("transfer", args[3])),
    )
    assert server._resume_on_socket(peer, fid, 0, control_socket) is True
    assert calls == [("transfer", port), ("pfree", port)]


@pytest.mark.parametrize("failure", ["cancelled", "permission"])
def test_forward_relay_cancels_on_borrow_failure(make_server, monkeypatch, failure):
    server = make_server(35509)
    _install_palloc_failure(monkeypatch, server, failure)
    forwarder, originator, target, fid = _completed_relay(server)
    errors = []
    binds = []
    announcements = []
    pfree_calls = []
    monkeypatch.setattr(
        server,
        "_forward_notify_error",
        lambda sock, message, relay_fid: errors.append(message),
    )
    monkeypatch.setattr(server, "send_message", lambda *args, **kwargs: True)
    monkeypatch.setattr(
        connect_tcp_module,
        "_bind_local_port_with_fallback",
        lambda *args, **kwargs: binds.append(args) or 0,
    )
    monkeypatch.setattr(
        connect_tcp_module,
        "_transfer_port_announcement",
        lambda *args, **kwargs: announcements.append(args) or "announce",
    )
    monkeypatch.setattr(server, "pfree", pfree_calls.append)
    server._forward_relay(
        forwarder,
        originator,
        "file",
        "",
        "payload.bin",
        [target],
        upstream_fid=fid,
        resume_requested=True,
    )
    assert binds == []
    assert announcements == []
    assert pfree_calls == []
    assert errors
    assert fid not in server._receive_transfers
    assert (target, 8) not in server._forward_relays


@pytest.mark.parametrize("port", [0, 40000])
def test_forward_relay_preserves_os_and_fixed_port(make_server, monkeypatch, port):
    server = make_server(35509)
    forwarder, originator, target, fid = _completed_relay(server)
    monkeypatch.setattr(server, "palloc", lambda: port)
    binds = []
    errors = []
    announcements = []
    pfree_calls = []

    def stop_after_bind(sock, local_address, log, label):
        binds.append(local_address[1])
        raise RuntimeError("stop after bind")

    monkeypatch.setattr(connect_tcp_module, "_bind_local_port_with_fallback", stop_after_bind)
    monkeypatch.setattr(
        connect_tcp_module,
        "_transfer_port_announcement",
        lambda *args, **kwargs: announcements.append(args) or "announce",
    )
    monkeypatch.setattr(
        server,
        "_forward_notify_error",
        lambda sock, message, relay_fid: errors.append(message),
    )
    monkeypatch.setattr(server, "send_message", lambda *args, **kwargs: True)
    monkeypatch.setattr(server, "pfree", pfree_calls.append)
    server._forward_relay(
        forwarder,
        originator,
        "file",
        "",
        "payload.bin",
        [target],
        upstream_fid=fid,
        resume_requested=True,
    )
    assert binds == [port]
    assert announcements == []
    assert pfree_calls == [port]
    assert errors
    assert fid not in server._receive_transfers
    assert (target, 8) not in server._forward_relays


def test_receive_file_start_fixed_hook_keeps_unrelated_real_loan(
    make_server, monkeypatch
):
    server = make_server(35509)
    unrelated = server.palloc()
    try:
        monkeypatch.setattr(server, "palloc", lambda: unrelated)
        monkeypatch.setattr(server, "file_transfer_mode_recv", lambda *args, **kwargs: None)
        server.file_transfer_server_recv_server_start(
            "127.0.0.1:1", object(), "/file payload"
        )
        assert server.all_allocated_ports_list == [server.port, unrelated]
    finally:
        server.pfree(unrelated)


def test_crypto_push_fixed_hook_keeps_unrelated_real_loan(make_server, monkeypatch):
    server = make_server(35509)
    unrelated = server.palloc()
    handshakes = []
    calls = []
    try:
        monkeypatch.setattr(server, "palloc", lambda: unrelated)
        monkeypatch.setattr(server, "send_message", lambda *args, **kwargs: True)
        monkeypatch.setattr(server._transfer_handshakes, "wait", _port_wait(handshakes))
        monkeypatch.setattr(
            server,
            "file_transfer_mode",
            lambda *args, **kwargs: calls.append(args) or True,
        )
        assert server._crypto_push_pub_to_client(
            object(), ("127.0.0.1", 50000)
        ) is True
        assert calls
        assert server.all_allocated_ports_list == [server.port, unrelated]
    finally:
        server.pfree(unrelated)


def test_send_file_fixed_hook_keeps_unrelated_real_loan(make_server, monkeypatch):
    server = make_server(35509)
    unrelated = server.palloc()
    client_address = ("127.0.0.1", 50000)
    server.clients[client_address] = {"socket": _DummyControlSocket()}
    handshakes = []
    try:
        monkeypatch.setattr(server, "palloc", lambda: unrelated)
        monkeypatch.setattr(server, "send_message", lambda *args, **kwargs: True)
        monkeypatch.setattr(server._transfer_handshakes, "wait", _port_wait(handshakes))
        monkeypatch.setattr(server, "file_transfer_mode", lambda *args, **kwargs: None)
        message = f'/file "payload.bin" "({client_address[0]!r}, {client_address[1]})"'
        server.file_transfer_server_recv_client_start(message, None)
        assert server.all_allocated_ports_list == [server.port, unrelated]
    finally:
        server.pfree(unrelated)


def test_resume_send_fixed_hook_keeps_unrelated_real_loan(make_server, monkeypatch):
    server, peer, control_socket, fid, _handshakes, _calls = _resume_server(
        make_server, monkeypatch, observe_pfree=False
    )
    unrelated = server.palloc()
    try:
        monkeypatch.setattr(server, "palloc", lambda: unrelated)
        assert server._resume_on_socket(peer, fid, 0, control_socket) is True
        assert server.all_allocated_ports_list == [server.port, unrelated]
    finally:
        server.pfree(unrelated)


def test_forward_relay_fixed_hook_keeps_unrelated_real_loan(make_server, monkeypatch):
    server = make_server(35509)
    unrelated = server.palloc()
    forwarder, originator, target, fid = _completed_relay(server)
    binds = []
    errors = []

    def stop_after_bind(sock, local_address, log, label):
        binds.append(local_address[1])
        raise RuntimeError("stop after bind")

    try:
        monkeypatch.setattr(server, "palloc", lambda: unrelated)
        monkeypatch.setattr(
            connect_tcp_module, "_bind_local_port_with_fallback", stop_after_bind
        )
        monkeypatch.setattr(
            connect_tcp_module,
            "_transfer_port_announcement",
            lambda *args, **kwargs: "announce",
        )
        monkeypatch.setattr(
            server,
            "_forward_notify_error",
            lambda sock, message, relay_fid: errors.append(message),
        )
        monkeypatch.setattr(server, "send_message", lambda *args, **kwargs: True)
        server._forward_relay(
            forwarder,
            originator,
            "file",
            "",
            "payload.bin",
            [target],
            upstream_fid=fid,
            resume_requested=True,
        )
        assert binds == [unrelated]
        assert errors
        assert server.all_allocated_ports_list == [server.port, unrelated]
    finally:
        server.pfree(unrelated)


def test_stop_without_loans_releases_range_and_forbids_restart(make_server):
    server = make_server(35509)
    record = Path(server.port_temp_info_path)
    assert record.exists()
    server.stop()
    assert server.palloc() is None
    assert not record.exists()
    assert server.start_TCP_Server() is False
    server.stop()
    assert not record.exists()


def test_stop_retains_range_until_last_loan_return(make_server):
    server = make_server(35509)
    record = Path(server.port_temp_info_path)
    loan = server.palloc()
    server.stop()
    assert server.palloc() is None
    assert record.exists()
    rows = _rows(server)
    assert len(rows) == 1
    assert rows[0]["server_id"] == server.server_num
    server.stop()
    assert record.exists()
    server.pfree(loan)
    assert not record.exists()
    server.pfree(loan)
    assert not record.exists()


def test_stop_retries_failed_final_pfree_cleanup(make_server, monkeypatch):
    server = make_server(35509)
    record = Path(server.port_temp_info_path)
    loan = server.palloc()
    server.stop()
    assert record.exists()
    attempts = _fail_hand_free_once(server, monkeypatch)
    with pytest.raises(OSError) as excinfo:
        server.pfree(loan)
    assert excinfo.value.errno == errno.EIO
    assert server.all_allocated_ports_list == [server.port]
    assert record.exists()
    assert not server._port_range_released
    server.stop()
    assert not record.exists()
    assert server._port_range_released
    assert len(attempts) == 2


def test_stop_reports_and_retries_unregister_failure(make_server, monkeypatch):
    server = make_server(35509)
    record = Path(server.port_temp_info_path)
    attempts = _fail_hand_free_once(server, monkeypatch)
    with pytest.raises(OSError) as excinfo:
        server.stop()
    assert excinfo.value.errno == errno.EIO
    assert record.exists()
    assert not server._port_range_released
    server.stop()
    assert not record.exists()
    assert server._port_range_released
    assert len(attempts) == 2


def test_concurrent_stop_retries_failed_unregister_once(make_server, monkeypatch):
    server = make_server(35509)
    record = Path(server.port_temp_info_path)
    loan = server.palloc()
    server.stop()
    attempts = _fail_hand_free_once(server, monkeypatch)
    with pytest.raises(OSError):
        server.pfree(loan)
    errors = []
    start = threading.Barrier(2)

    def retry_stop():
        start.wait()
        try:
            server.stop()
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=retry_stop, daemon=True) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
        assert not thread.is_alive()
    assert errors == []
    assert not record.exists()
    assert server._port_range_released
    assert len(attempts) == 2


def test_stop_wakes_port_waiters(make_server, monkeypatch):
    server = make_server(_free_manual_range_base())
    loans = _run_manual_task_with_deadline(
        server, lambda: [server.palloc() for _ in range(7)]
    )
    waiting = threading.Event()
    real_wait = server._port_loan_condition.wait

    def observe_wait(timeout=None):
        waiting.set()
        return real_wait(timeout)

    monkeypatch.setattr(server._port_loan_condition, "wait", observe_wait)
    pending = background_call(server.palloc)
    assert waiting.wait(2.0)
    server.stop()
    assert pending.result(timeout=2.0) is None
    assert server.palloc() is None
    record = Path(server.port_temp_info_path)
    assert record.exists()
    for port in loans:
        server.pfree(port)
    assert not record.exists()


def test_palloc_winning_delivery_survives_stop(make_server):
    server = make_server(35509)
    entered = threading.Event()
    release = threading.Event()

    class BlockingLoanTable(list):
        def append(self, value):
            super().append(value)
            if not entered.is_set():
                entered.set()
                assert release.wait(2.0)

    server.all_allocated_ports_list = BlockingLoanTable(server.all_allocated_ports_list)
    pending = background_call(server.palloc)
    assert entered.wait(2.0)
    stopping = background_call(server.stop)
    release.set()
    port = pending.result(timeout=2.0)
    assert port is not None
    stopping.result(timeout=2.0)
    record = Path(server.port_temp_info_path)
    assert record.exists()
    server.pfree(port)
    assert not record.exists()


def test_automatic_server_stop_cancels_port_allocation(isolated_tcp_files):
    server = TCP_Server_Base(
        host="127.0.0.1",
        port=35509,
        is_extend_command=True,
        is_print_log=False,
        is_enable_encrypto=False,
    )
    try:
        assert server.palloc() == 0
        server.stop()
        assert server.palloc() is None
        server.pfree(35511)
        assert server.start_TCP_Server() is False
    finally:
        server.stop()


@pytest.mark.parametrize("port", [None, 0, 40000])
def test_stopped_server_rejects_temporary_listener(make_server, port):
    server = make_server(35509)
    server.stop()
    with pytest.raises(RuntimeError):
        server.create_temporary_server(lambda *args: None, port=port)


@pytest.mark.parametrize("bind_port", [None, 0, 40000])
def test_stopped_server_rejects_temporary_client(make_server, bind_port):
    server = make_server(35509)
    server.stop()
    with pytest.raises(RuntimeError):
        server.create_temporary_client("127.0.0.1", 9, bind_port=bind_port)


def test_three_instance_stop_and_id_reuse_keep_non_last_rows(make_server):
    first = make_server(35509)
    record = Path(first.port_temp_info_path)
    loan = first.palloc()
    first.stop()
    assert record.exists()

    second = make_server(36509)
    second.stop()
    assert [row["server_id"] for row in _rows(first)] == [first.server_num]

    third = make_server(35509)
    assert third.server_num == second.server_num
    assert (third.port, third.min_port, third.max_port) == (35517, 35514, 35521)
    second.stop()
    assert [row["server_id"] for row in _rows(third)] == [
        first.server_num,
        third.server_num,
    ]

    first.pfree(loan)
    assert [row["server_id"] for row in _rows(third)] == [third.server_num]
    third.stop()
    assert not record.exists()


def test_temporary_server_stop_during_bind_rejects_delivery(make_server, monkeypatch):
    candidate = free_port()
    server = make_server(candidate - 2, max_clients=1, port_range_num=1)
    record = Path(server.port_temp_info_path)
    real_socket = socket.socket
    created = []

    class StopOnBind(real_socket):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            created.append(self)

        def bind(self, address):
            super().bind(address)
            server.stop()

    monkeypatch.setattr(connect_tcp_module.socket, "socket", StopOnBind)
    with pytest.raises(RuntimeError):
        server.create_temporary_server(lambda *args: None)
    assert created
    assert all(sock.fileno() == -1 for sock in created)
    assert not record.exists()


def test_temporary_client_stop_during_connect_rejects_delivery(make_server, monkeypatch):
    server = make_server(35509)
    real_socket = socket.socket
    created = []

    class StopOnConnect(real_socket):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            created.append(self)

        def connect(self, address):
            super().connect(address)
            server.stop()

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        target = listener.getsockname()
        monkeypatch.setattr(connect_tcp_module.socket, "socket", StopOnConnect)
        with pytest.raises(RuntimeError):
            server.create_temporary_client(target[0], target[1], bind_port=0)
    assert created
    assert all(sock.fileno() == -1 for sock in created)
    assert not Path(server.port_temp_info_path).exists()


def test_all_privileged_range_moves_above_local_floor(make_server, monkeypatch):
    monkeypatch.setattr(connect_tcp_module, "_first_unprivileged_port", lambda host: 1024)
    server = make_server(
        800, max_clients=1, port_range_num=2, is_enable_encrypto=False
    )
    _assert_registration(server, 1024, 1022, 1027)
    assert [row["port"] for row in _rows(server)] == [1024]

    loans = _run_manual_task_with_deadline(
        server, lambda: [server.palloc() for _ in range(3)]
    )
    try:
        assert loans == [1026, 1027, 1025]
    finally:
        for port in loans:
            server.pfree(port)
    assert server.all_allocated_ports_list == [server.port]

    thread = threading.Thread(target=server.start_TCP_Server, daemon=True)
    thread.start()
    try:
        assert server_ready(server)
        with socket.create_connection((server.host, server.port), timeout=2.0):
            pass
    finally:
        server.stop()
        thread.join(timeout=5.0)
    assert not thread.is_alive()


def test_relocated_range_moves_past_occupied_compliant_segment(make_server, monkeypatch):
    monkeypatch.setattr(connect_tcp_module, "_first_unprivileged_port", lambda host: 1024)
    first = make_server(1021, max_clients=1, port_range_num=2)
    _assert_registration(first, 1021, 1019, 1024)
    second = make_server(800, max_clients=1, port_range_num=2)
    _assert_registration(second, 1027, 1025, 1030)
    assert [row["port"] for row in _rows(second)] == [1021, 1027]


def test_waiting_registration_releases_lock_until_a_range_is_returned(
    isolated_tcp_files, monkeypatch
):
    monkeypatch.setattr(connect_tcp_module, "_first_unprivileged_port", lambda host: 1024)
    blocking = TCP_Server_Base(
        host="127.0.0.1",
        port=33276,
        max_clients=1,
        port_add_step=1,
        port_range_num=32258,
        is_extend_command=True,
        is_print_log=False,
        is_hand_alloc_port=True,
    )
    record = Path(blocking.port_temp_info_path)
    lock_file = Path(blocking.server_port_lock_file)
    failed = threading.Event()
    sleep_reached = threading.Event()
    allow_sleep = threading.Event()
    waiter_state = {}
    original_alloc = TCP_Server_Base._hand_alloc_port

    def observed_alloc(server, *args):
        result = original_alloc(server, *args)
        if not result and server.port == 800:
            failed.set()
        return result

    monkeypatch.setattr(TCP_Server_Base, "_hand_alloc_port", observed_alloc)

    def construct():
        waiter_state["thread"] = threading.current_thread()
        return TCP_Server_Base(
            host="127.0.0.1",
            port=800,
            max_clients=1,
            port_add_step=1,
            port_range_num=2,
            is_extend_command=True,
            is_print_log=False,
            is_hand_alloc_port=True,
        )

    real_sleep = time.sleep

    def controlled_sleep(seconds):
        if waiter_state.get("thread") is threading.current_thread():
            sleep_reached.set()
            if not allow_sleep.wait(4.0):
                raise AssertionError("waiting registration was not released")
            return
        real_sleep(seconds)

    monkeypatch.setattr(connect_tcp_module.time, "sleep", controlled_sleep)
    pending = background_call(construct)
    waiting = None
    try:
        assert failed.wait(2.0)
        assert sleep_reached.wait(2.0)
        assert not pending.done()
        assert not lock_file.exists()
        rows = ast.literal_eval(record.read_text(encoding="utf-8"))
        assert [row["port"] for row in rows] == [33276]
        blocking.stop()
        allow_sleep.set()
        waiting = pending.result(timeout=5.0)
        _assert_registration(waiting, 1024, 1022, 1027)
        assert len(_rows(waiting)) == 1
    finally:
        if waiting is not None:
            waiting.stop()
        blocking.stop()
        allow_sleep.set()


def test_relocated_range_starts_listening_on_final_loopback_port(make_server, monkeypatch):
    desired = free_port()
    while not 200 <= desired <= 65532:
        desired = free_port()
    monkeypatch.setattr(
        connect_tcp_module, "_first_unprivileged_port", lambda host: desired
    )
    server = make_server(
        desired - 100,
        max_clients=1,
        port_range_num=2,
        is_enable_encrypto=False,
    )
    _assert_registration(server, desired, desired - 2, desired + 3)
    thread = threading.Thread(target=server.start_TCP_Server, daemon=True)
    thread.start()
    try:
        assert server_ready(server)
        with socket.create_connection((server.host, server.port), timeout=2.0):
            pass
    finally:
        server.stop()
        thread.join(timeout=5.0)
    assert not thread.is_alive()


def test_explicit_privileged_main_port_keeps_listening(make_server, monkeypatch):
    desired = free_port()
    while not 200 <= desired <= 65532:
        desired = free_port()
    monkeypatch.setattr(
        connect_tcp_module, "_first_unprivileged_port", lambda host: desired + 3
    )
    server = make_server(
        desired,
        max_clients=1,
        port_range_num=2,
        is_enable_encrypto=False,
    )
    _assert_registration(server, desired, desired - 2, desired + 3)
    thread = threading.Thread(target=server.start_TCP_Server, daemon=True)
    thread.start()
    try:
        assert server_ready(server)
        with socket.create_connection((server.host, server.port), timeout=2.0):
            pass
    finally:
        server.stop()
        thread.join(timeout=5.0)
    assert not thread.is_alive()


def test_mixed_range_borrows_only_the_unprivileged_candidate(make_server, monkeypatch):
    high = free_port()
    monkeypatch.setattr(connect_tcp_module, "_first_unprivileged_port", lambda host: high)
    server = make_server(high - 3, max_clients=1, port_range_num=2)
    _assert_registration(server, high - 3, high - 5, high)
    first = server.palloc()
    assert first == high
    second = None
    pending = None
    try:
        waiting = _observe_loan_waits(server, monkeypatch)
        pending = background_call(server.palloc)
        assert waiting.wait(2.0)
        assert not pending.done()
        assert server.port == high - 3
        server.pfree(first)
        second = pending.result(timeout=2.0)
        assert second == high
    finally:
        if first in server.all_allocated_ports_list:
            server.pfree(first)
        if second is not None and second in server.all_allocated_ports_list:
            server.pfree(second)


def test_trial_bind_skips_an_occupied_preferred_candidate(make_server, monkeypatch):
    high, low_sock, high_sock = _bind_free_pair()
    high_sock.close()
    try:
        monkeypatch.setattr(
            connect_tcp_module, "_first_unprivileged_port", lambda host: high - 1
        )
        server = make_server(high - 3, max_clients=1, port_range_num=2)
        _assert_registration(server, high - 3, high - 5, high)
        attempts = []
        original_bind = connect_tcp_module._try_manual_bind

        def record_bind(sock, host, port):
            attempts.append((port, sock))
            return original_bind(sock, host, port)

        monkeypatch.setattr(connect_tcp_module, "_try_manual_bind", record_bind)
        port = server.palloc()
        try:
            assert port == high
            assert [attempt[0] for attempt in attempts] == [high - 1, high]
            assert all(sock.fileno() == -1 for _, sock in attempts)
        finally:
            server.pfree(port)
    finally:
        low_sock.close()
        high_sock.close()


def test_trial_bind_waits_until_an_occupied_candidate_is_released(
    make_server, monkeypatch
):
    high, low_sock, high_sock = _bind_free_pair()
    try:
        monkeypatch.setattr(
            connect_tcp_module, "_first_unprivileged_port", lambda host: high - 1
        )
        server = make_server(high - 3, max_clients=1, port_range_num=2)
        _assert_registration(server, high - 3, high - 5, high)
        waiting = _observe_loan_waits(server, monkeypatch)
        pending = background_call(server.palloc)
        port = None
        try:
            assert waiting.wait(2.0)
            assert not pending.done()
            assert server.port == high - 3
            high_sock.close()
            port = pending.result(timeout=2.0)
            assert port == high
        finally:
            low_sock.close()
            high_sock.close()
            if port is None:
                try:
                    port = pending.result(timeout=2.0)
                except Exception:
                    port = None
            if port is not None and port in server.all_allocated_ports_list:
                server.pfree(port)
    finally:
        low_sock.close()
        high_sock.close()


def test_trial_bind_does_not_block_a_return(make_server, monkeypatch):
    high, low_sock, high_sock = _bind_free_pair()
    low_sock.close()
    high_sock.close()
    try:
        monkeypatch.setattr(
            connect_tcp_module, "_first_unprivileged_port", lambda host: high - 1
        )
        server = make_server(high - 3, max_clients=1, port_range_num=2)
        first = server.palloc()
        assert first == high - 1
        original_bind = connect_tcp_module._try_manual_bind
        entered = threading.Event()
        release = threading.Event()
        attempts = []

        def slow_bind(sock, host, port):
            result = original_bind(sock, host, port)
            attempts.append((port, sock))
            entered.set()
            assert release.wait(2.0)
            return result

        monkeypatch.setattr(connect_tcp_module, "_try_manual_bind", slow_bind)
        pending = background_call(server.palloc)
        second = None
        try:
            assert entered.wait(2.0)
            returned = background_call(server.pfree, first)
            returned.result(timeout=2.0)
            assert not pending.done()
            release.set()
            second = pending.result(timeout=2.0)
            assert attempts and attempts[0][0] == high
            assert attempts[0][1].fileno() == -1
        finally:
            release.set()
            if second is None and not pending.done():
                try:
                    second = pending.result(timeout=2.0)
                except Exception:
                    second = None
            if first in server.all_allocated_ports_list:
                server.pfree(first)
            if second is not None and second in server.all_allocated_ports_list:
                server.pfree(second)
    finally:
        low_sock.close()
        high_sock.close()


def test_stop_during_trial_bind_cancels_the_borrow(make_server, monkeypatch):
    high = free_port()
    monkeypatch.setattr(connect_tcp_module, "_first_unprivileged_port", lambda host: high)
    server = make_server(high - 3, max_clients=1, port_range_num=2)
    original_bind = connect_tcp_module._try_manual_bind
    entered = threading.Event()
    release = threading.Event()
    attempts = []

    def slow_bind(sock, host, port):
        result = original_bind(sock, host, port)
        attempts.append((port, sock))
        entered.set()
        assert release.wait(2.0)
        return result

    monkeypatch.setattr(connect_tcp_module, "_try_manual_bind", slow_bind)
    pending = background_call(server.palloc)
    try:
        assert entered.wait(2.0)
        server.stop()
        assert not pending.done()
        release.set()
        assert pending.result(timeout=2.0) is None
    finally:
        release.set()
        try:
            if not pending.done():
                pending.result(timeout=2.0)
        except Exception:
            pass
        server.stop()
    assert attempts and attempts[0][0] == high
    assert attempts[0][1].fileno() == -1
    assert not Path(server.port_temp_info_path).exists()


def test_concurrent_trial_binds_share_one_candidate(make_server, monkeypatch):
    high = free_port()
    monkeypatch.setattr(connect_tcp_module, "_first_unprivileged_port", lambda host: high)
    server = make_server(high - 3, max_clients=1, port_range_num=2)
    waiting = _observe_loan_waits(server, monkeypatch)
    original_bind = connect_tcp_module._try_manual_bind
    barrier = threading.Barrier(2, timeout=2.0)
    attempts = []
    coordination = threading.Lock()
    calls = [0]

    def coordinated_bind(sock, host, port):
        result = original_bind(sock, host, port)
        with coordination:
            attempts.append((port, sock))
            calls[0] += 1
            first_wave = calls[0] <= 2
        if first_wave:
            barrier.wait()
        return result

    monkeypatch.setattr(connect_tcp_module, "_try_manual_bind", coordinated_bind)
    pending = [background_call(server.palloc), background_call(server.palloc)]
    try:
        assert waiting.wait(2.0)
        assert wait_until(
            lambda: pending[0].done() != pending[1].done(), timeout=2.0
        )
        winner, loser = (
            (pending[0], pending[1]) if pending[0].done() else (pending[1], pending[0])
        )
        assert winner.result(timeout=2.0) == high
        assert server.all_allocated_ports_list.count(high) == 1
        assert len(attempts) == 2
        assert [port for port, _ in attempts] == [high, high]
        server.pfree(high)
        final = loser.result(timeout=2.0)
        assert final == high
        assert len(attempts) == 3
        assert all(sock.fileno() == -1 for _, sock in attempts)
    finally:
        if high in server.all_allocated_ports_list:
            server.pfree(high)
        for future in pending:
            if not future.done():
                try:
                    future.result(timeout=2.0)
                except Exception:
                    pass
        if high in server.all_allocated_ports_list:
            server.pfree(high)


def test_running_all_privileged_range_rejects_but_keeps_loans(
    make_server, monkeypatch
):
    high, low_sock, high_sock = _bind_free_pair()
    low_sock.close()
    high_sock.close()
    try:
        floor = [high - 1]
        monkeypatch.setattr(
            connect_tcp_module, "_first_unprivileged_port", lambda host: floor[0]
        )
        server = make_server(high - 3, max_clients=1, port_range_num=2)
        _assert_registration(server, high - 3, high - 5, high)
        first = server.palloc()
        second = server.palloc()
        assert (first, second) == (high - 1, high)
        record = Path(server.port_temp_info_path)
        before = record.read_bytes()
        waiting = _observe_loan_waits(server, monkeypatch)
        pending = background_call(server.palloc)
        replacement = None
        try:
            assert waiting.wait(2.0)
            assert not pending.done()
            floor[0] = high + 1
            with pytest.raises(PermissionError):
                server.palloc()
            with pytest.raises(PermissionError):
                pending.result(timeout=2.0)
            assert not server._stopped
            assert server.port == high - 3
            assert record.read_bytes() == before
            assert first in server.all_allocated_ports_list
            assert second in server.all_allocated_ports_list
            floor[0] = high - 1
            server.pfree(first)
            replacement = server.palloc()
            assert replacement == first
        finally:
            floor[0] = high - 1
            if first in server.all_allocated_ports_list:
                server.pfree(first)
            if second in server.all_allocated_ports_list:
                server.pfree(second)
            if replacement is not None and replacement in server.all_allocated_ports_list:
                server.pfree(replacement)
    finally:
        low_sock.close()
        high_sock.close()


def test_bound_socket_manual_binds_then_listens_on_actual_address(make_server):
    server = make_server(_free_manual_range_base())
    sock = server.create_bound_socket()
    port = sock.getsockname()[1]
    try:
        host, bound_port = sock.getsockname()
        assert host == server.host
        assert bound_port == port
        assert server.min_port <= port <= server.max_port
        assert 0 < port != server.port
        if hasattr(socket, "SO_ACCEPTCONN"):
            assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) == 0
        with pytest.raises(OSError):
            sock.getpeername()
        assert port in server.all_allocated_ports_list
        sock.listen(1)
        with socket.create_connection((host, port), timeout=2.0) as peer:
            with sock.accept()[0] as accepted:
                peer.sendall(b"A")
                assert accepted.recv(1) == b"A"
    finally:
        sock.close()
    assert port not in server.all_allocated_ports_list


def test_bound_socket_auto_mode_uses_os_port_and_connects(make_server):
    server = make_server(_free_manual_range_base(), is_hand_alloc_port=False)
    listener = _loopback_listener()
    try:
        with server.create_bound_socket() as sock:
            host, port = sock.getsockname()
            assert host == server.host
            assert port > 0
            assert server.all_allocated_ports_list == [server.port]
            if hasattr(socket, "SO_ACCEPTCONN"):
                assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) == 0
            with pytest.raises(OSError):
                sock.getpeername()
            sock.connect(listener.getsockname())
            with listener.accept()[0] as peer:
                assert peer.getpeername()[1] == port
                sock.sendall(b"B")
                assert peer.recv(1) == b"B"
    finally:
        listener.close()
    assert server.all_allocated_ports_list == [server.port]


def test_bound_socket_manual_loan_survives_until_last_stream_closes(
    make_server, monkeypatch
):
    server = make_server(_free_manual_range_base())
    releases = _observe_pfree(server, monkeypatch)
    listener = _loopback_listener()
    sock = None
    peer = None
    stream = None
    try:
        sock = server.create_bound_socket()
        port = sock.getsockname()[1]
        assert port in server.all_allocated_ports_list
        sock.connect(listener.getsockname())
        peer, _ = listener.accept()
        assert peer.getpeername()[1] == port
        stream = sock.makefile("rb")
        sock.close()
        assert port in server.all_allocated_ports_list
        assert releases == []
        sock.close()
        assert port in server.all_allocated_ports_list
        assert releases == []
        peer.sendall(b"C")
        assert stream.read(1) == b"C"
        stream.close()
        stream = None
        assert port not in server.all_allocated_ports_list
        assert releases == [port]
        sock.close()
        assert releases == [port]
    finally:
        if stream is not None:
            stream.close()
        if peer is not None:
            peer.close()
        if sock is not None:
            sock.close()
        listener.close()


def test_bound_socket_context_closes_once_and_rejects_descriptor_transfer(
    make_server, monkeypatch
):
    server = make_server(_free_manual_range_base())
    releases = _observe_pfree(server, monkeypatch)
    with server.create_bound_socket() as sock:
        port = sock.getsockname()[1]
        assert port in server.all_allocated_ports_list
        for action in (sock.detach, sock.dup):
            with pytest.raises(OSError):
                action()
        if hasattr(sock, "share"):
            with pytest.raises(OSError):
                sock.share(0)
        assert sock.fileno() != -1
        assert port in server.all_allocated_ports_list
    assert port not in server.all_allocated_ports_list
    assert len(releases) == 1
    sock.close()
    assert len(releases) == 1
    with pytest.raises(ValueError, match="leave"):
        with server.create_bound_socket() as failed:
            failed_port = failed.getsockname()[1]
            assert failed_port in server.all_allocated_ports_list
            raise ValueError("leave")
    assert failed_port not in server.all_allocated_ports_list
    assert len(releases) == 2
    failed.close()
    assert len(releases) == 2
    assert server.all_allocated_ports_list == [server.port]


def test_bound_socket_conflict_reborrows_in_same_registration(
    make_server, monkeypatch
):
    server = make_server(_free_manual_range_base())
    unrelated = server.palloc()
    rows = _rows(server)
    releases = _observe_pfree(server, monkeypatch)
    thief = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    original_alloc = server.palloc
    loans = []

    def raced():
        port = original_alloc()
        if port and not loans:
            thief.bind((server.host, port))
            thief.listen(1)
        loans.append(port)
        return port

    monkeypatch.setattr(server, "palloc", raced)
    sock = None
    try:
        sock = server.create_bound_socket()
        assert len(loans) == 2
        first, second = loans
        actual = sock.getsockname()[1]
        assert first != second == actual
        assert server.min_port <= first <= server.max_port
        assert server.min_port <= second <= server.max_port
        assert 0 < second != server.port
        assert releases == [first]
        assert unrelated in server.all_allocated_ports_list
        assert second in server.all_allocated_ports_list
        assert _rows(server) == rows
        sock.close()
        assert releases == [first, second]
        sock.close()
        assert releases == [first, second]
        assert unrelated in server.all_allocated_ports_list
        assert _rows(server) == rows
    finally:
        if sock is not None:
            sock.close()
        thief.close()
    server.pfree(unrelated)
    assert server.all_allocated_ports_list == [server.port]
    assert _rows(server) == rows


def test_bound_socket_stop_after_actual_bind_cleans_up(make_server, monkeypatch):
    server = make_server(_free_manual_range_base())
    releases = _observe_pfree(server, monkeypatch)
    original_alloc = server.palloc
    original_bind = connect_tcp_module._try_manual_bind
    attempts = []

    def stop_after_bind(sock, host, port):
        result = original_bind(sock, host, port)
        attempts.append((port, sock))
        server.stop()
        return result

    def borrow_then_stop():
        port = original_alloc()
        monkeypatch.setattr(connect_tcp_module, "_try_manual_bind", stop_after_bind)
        return port

    monkeypatch.setattr(server, "palloc", borrow_then_stop)
    with pytest.raises(RuntimeError):
        server.create_bound_socket()
    assert attempts
    port, sock = attempts[0]
    assert sock.fileno() == -1
    assert releases == [port]
    assert server.all_allocated_ports_list == [server.port]
    assert not Path(server.port_temp_info_path).exists()


def test_bound_socket_non_conflict_bind_error_cleans_up(make_server, monkeypatch):
    server = make_server(_free_manual_range_base())
    releases = _observe_pfree(server, monkeypatch)
    original_alloc = server.palloc
    attempts = []

    def fail_bind(sock, host, port):
        attempts.append((port, sock))
        raise OSError(errno.EIO, "injected bind error")

    def borrow_then_fail():
        port = original_alloc()
        monkeypatch.setattr(connect_tcp_module, "_try_manual_bind", fail_bind)
        return port

    monkeypatch.setattr(server, "palloc", borrow_then_fail)
    with pytest.raises(OSError) as caught:
        server.create_bound_socket()
    assert caught.value.errno == errno.EIO
    assert attempts
    port, sock = attempts[0]
    assert sock.fileno() == -1
    assert releases == [port]
    assert port not in server.all_allocated_ports_list
    assert Path(server.port_temp_info_path).exists()


def test_bound_socket_socket_construction_failure_releases_loan(
    make_server, monkeypatch
):
    server = make_server(_free_manual_range_base())
    releases = _observe_pfree(server, monkeypatch)

    def fail_socket(loan):
        raise OSError(errno.EIO, "injected socket construction failure")

    monkeypatch.setattr(connect_tcp_module, "_LoanedClientSocket", fail_socket)
    with pytest.raises(OSError) as caught:
        server.create_bound_socket()
    assert caught.value.errno == errno.EIO
    assert len(releases) == 1
    assert server.all_allocated_ports_list == [server.port]
    assert Path(server.port_temp_info_path).exists()


def test_stopped_server_rejects_bound_socket(make_server):
    server = make_server(_free_manual_range_base())
    server.stop()
    with pytest.raises(RuntimeError):
        server.create_bound_socket()
    assert server.all_allocated_ports_list == [server.port]
    assert not Path(server.port_temp_info_path).exists()


def test_stopped_server_rejects_bound_socket_before_fixed_hook(
    make_server, monkeypatch
):
    server = make_server(_free_manual_range_base())
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind((server.host, 0))
    blocker.listen(1)
    fixed_port = blocker.getsockname()[1]
    hook_calls = []
    bind_calls = []

    def hook():
        hook_calls.append(fixed_port)
        return fixed_port

    real_bind = connect_tcp_module._try_manual_bind

    def count_bind(sock, host, port):
        bind_calls.append(port)
        return real_bind(sock, host, port)

    monkeypatch.setattr(server, "palloc", hook)
    monkeypatch.setattr(connect_tcp_module, "_try_manual_bind", count_bind)
    try:
        server.stop()
        with pytest.raises(RuntimeError):
            server.create_bound_socket()
        assert hook_calls == []
        assert bind_calls == []
        assert server.all_allocated_ports_list == [server.port]
        assert not Path(server.port_temp_info_path).exists()
    finally:
        blocker.close()


def test_bound_socket_stops_during_hook_without_binding_or_leaking_loan(
    make_server, monkeypatch
):
    server = make_server(_free_manual_range_base())
    releases = _observe_pfree(server, monkeypatch)
    original_alloc = server.palloc
    hook_calls = []
    bind_calls = []
    hook_returned = [False]

    def hook():
        hook_calls.append(True)
        port = original_alloc()
        server.stop()
        hook_returned[0] = True
        return port

    real_bind = connect_tcp_module._try_manual_bind

    def count_bind(sock, host, port):
        if hook_returned[0]:
            bind_calls.append(port)
        return real_bind(sock, host, port)

    monkeypatch.setattr(server, "palloc", hook)
    monkeypatch.setattr(connect_tcp_module, "_try_manual_bind", count_bind)
    with pytest.raises(RuntimeError):
        server.create_bound_socket()
    assert hook_calls == [True]
    assert bind_calls == []
    assert len(releases) == 1
    assert server.all_allocated_ports_list == [server.port]
    assert not Path(server.port_temp_info_path).exists()


def test_bound_socket_stops_during_fixed_hook_before_binding(
    make_server, monkeypatch
):
    server = make_server(_free_manual_range_base())
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind((server.host, 0))
    blocker.listen(1)
    fixed_port = blocker.getsockname()[1]
    hook_calls = []
    bind_calls = []

    def hook():
        hook_calls.append(True)
        server.stop()
        return fixed_port

    real_bind = connect_tcp_module._try_manual_bind

    def count_bind(sock, host, port):
        bind_calls.append(port)
        return real_bind(sock, host, port)

    monkeypatch.setattr(server, "palloc", hook)
    monkeypatch.setattr(connect_tcp_module, "_try_manual_bind", count_bind)
    try:
        with pytest.raises(RuntimeError):
            server.create_bound_socket()
        assert hook_calls == [True]
        assert bind_calls == []
        assert server.all_allocated_ports_list == [server.port]
        assert not Path(server.port_temp_info_path).exists()
    finally:
        blocker.close()


def test_bound_socket_survives_server_stop_until_close(make_server):
    server = make_server(_free_manual_range_base())
    sock = server.create_bound_socket()
    port = sock.getsockname()[1]
    try:
        server.stop()
        assert sock.fileno() != -1
        assert sock.getsockname()[1] == port
        assert port in server.all_allocated_ports_list
        assert Path(server.port_temp_info_path).exists()
        sock.listen(1)
        with socket.create_connection((server.host, port), timeout=2.0) as peer:
            with sock.accept()[0] as accepted:
                peer.sendall(b"D")
                assert accepted.recv(1) == b"D"
    finally:
        sock.close()
    assert port not in server.all_allocated_ports_list
    assert not Path(server.port_temp_info_path).exists()


def test_bound_socket_fixed_palloc_does_not_own_caller_loan(make_server, monkeypatch):
    server = make_server(_free_manual_range_base())
    caller_port = server.palloc()
    releases = _observe_pfree(server, monkeypatch)
    monkeypatch.setattr(server, "palloc", lambda: caller_port)
    sock = server.create_bound_socket()
    try:
        assert sock.getsockname()[1] == caller_port
        assert caller_port in server.all_allocated_ports_list
        assert releases == []
    finally:
        sock.close()
    assert caller_port in server.all_allocated_ports_list
    assert releases == []
    server.pfree(caller_port)


@pytest.mark.parametrize("outcome", ["space-freed", "stop", "privilege"])
def test_bound_socket_reborrow_waits_when_all_ports_are_busy(
    make_server, monkeypatch, outcome
):
    high, low_sock, high_sock = _bind_free_pair()
    low_sock.close()
    thief = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    pending = None
    created = None
    try:
        floor = [high - 1]
        monkeypatch.setattr(
            connect_tcp_module, "_first_unprivileged_port", lambda host: floor[0]
        )
        server = make_server(high - 3, max_clients=1, port_range_num=2)
        releases = _observe_pfree(server, monkeypatch)
        waiting = _observe_loan_waits(server, monkeypatch)
        original_alloc = server.palloc
        loans = []

        def raced():
            port = original_alloc()
            if port and not loans:
                thief.bind((server.host, port))
                thief.listen(1)
            loans.append(port)
            return port

        monkeypatch.setattr(server, "palloc", raced)
        pending = background_call(server.create_bound_socket)
        assert waiting.wait(2.0)
        assert not pending.done()
        if outcome == "space-freed":
            high_sock.close()
            created = pending.result(timeout=3.0)
            assert created.getsockname()[1] == high
            assert releases == [high - 1]
            assert high in server.all_allocated_ports_list
            created.close()
            assert releases == [high - 1, high]
        elif outcome == "stop":
            server.stop()
            with pytest.raises(RuntimeError):
                pending.result(timeout=3.0)
            assert releases == [high - 1]
            assert server.all_allocated_ports_list == [server.port]
            assert not Path(server.port_temp_info_path).exists()
        else:
            floor[0] = high + 1
            with pytest.raises(PermissionError):
                pending.result(timeout=3.0)
            assert releases == [high - 1]
            assert not server._stopped
            assert server.all_allocated_ports_list == [server.port]
            assert Path(server.port_temp_info_path).exists()
    finally:
        if created is not None:
            created.close()
        if pending is not None and not pending.done():
            try:
                pending.result(timeout=2.0)
            except Exception:
                pass
        thief.close()
        high_sock.close()
        low_sock.close()


@pytest.mark.parametrize("pass_none", [False, True], ids=["omitted", "none"])
def test_temporary_server_manual_omitted_or_none_borrows(
    make_server, monkeypatch, pass_none
):
    server = make_server(_free_manual_range_base())
    releases = _observe_pfree(server, monkeypatch)
    finished = threading.Event()
    if pass_none:
        bound, thread, stop = server.create_temporary_server(
            _reporting_handler(finished), port=None
        )
    else:
        bound, thread, stop = server.create_temporary_server(
            _reporting_handler(finished)
        )
    try:
        assert server.min_port <= bound <= server.max_port
        assert 0 < bound != server.port
        assert bound in server.all_allocated_ports_list
        assert _connect_and_read_reported_port(bound, finished) == bound
    finally:
        stop.set()
        thread.join(timeout=5)
    assert not thread.is_alive()
    assert bound not in server.all_allocated_ports_list
    assert releases == [bound]
    assert Path(server.port_temp_info_path).exists()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as check:
        check.bind((server.host, bound))


def test_temporary_server_manual_explicit_zero_does_not_borrow(
    make_server, monkeypatch
):
    server = make_server(_free_manual_range_base())
    releases = _observe_pfree(server, monkeypatch)
    called = []

    def unexpected():
        called.append(True)
        return 0

    monkeypatch.setattr(server, "palloc", unexpected)
    finished = threading.Event()
    bound, thread, stop = server.create_temporary_server(
        _reporting_handler(finished), port=0
    )
    try:
        assert bound > 0
        assert called == []
        assert bound not in server.all_allocated_ports_list
        assert _connect_and_read_reported_port(bound, finished) == bound
    finally:
        stop.set()
        thread.join(timeout=5)
    assert not thread.is_alive()
    assert releases == []
    assert server.all_allocated_ports_list == [server.port]
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as check:
        check.bind((server.host, bound))


def test_temporary_server_explicit_borrowed_port_keeps_caller_loan(
    make_server, monkeypatch
):
    server = make_server(_free_manual_range_base())
    caller_port = server.palloc()
    releases = _observe_pfree(server, monkeypatch)
    called = []

    def unexpected():
        called.append(True)
        return 0

    monkeypatch.setattr(server, "palloc", unexpected)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind((server.host, caller_port))
        blocker.listen(1)
        with pytest.raises(OSError):
            server.create_temporary_server(lambda *args: None, port=caller_port)
    assert called == []
    assert releases == []
    assert caller_port in server.all_allocated_ports_list
    finished = threading.Event()
    bound, thread, stop = server.create_temporary_server(
        _reporting_handler(finished), port=caller_port
    )
    try:
        assert bound == caller_port
        assert _connect_and_read_reported_port(bound, finished) == bound
    finally:
        stop.set()
        thread.join(timeout=5)
    assert not thread.is_alive()
    assert releases == []
    assert caller_port in server.all_allocated_ports_list
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as check:
        check.bind((server.host, caller_port))
    server.pfree(caller_port)


def test_temporary_server_conflict_reborrows_and_keeps_unrelated_loan(
    make_server, monkeypatch
):
    server = make_server(_free_manual_range_base())
    unrelated = server.palloc()
    rows = _rows(server)
    releases = _observe_pfree(server, monkeypatch)
    thief = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    original_alloc = server.palloc
    loans = []

    def raced():
        port = original_alloc()
        if port and not loans:
            thief.bind((server.host, port))
            thief.listen(1)
        loans.append(port)
        return port

    monkeypatch.setattr(server, "palloc", raced)
    finished = threading.Event()
    thread = None
    stop = None
    first = second = None
    try:
        bound, thread, stop = server.create_temporary_server(
            _reporting_handler(finished)
        )
        assert len(loans) == 2
        first, second = loans
        assert first != second == bound
        assert server.min_port <= first <= server.max_port
        assert server.min_port <= second <= server.max_port
        assert 0 < second != server.port
        assert releases == [first]
        assert unrelated in server.all_allocated_ports_list
        assert second in server.all_allocated_ports_list
        assert _rows(server) == rows
        assert _connect_and_read_reported_port(bound, finished) == bound
    finally:
        if stop is not None:
            stop.set()
        if thread is not None:
            thread.join(timeout=5)
        thief.close()
    assert thread is not None and not thread.is_alive()
    assert releases == [first, second]
    assert unrelated in server.all_allocated_ports_list
    assert second not in server.all_allocated_ports_list
    assert _rows(server) == rows
    server.pfree(unrelated)


@pytest.mark.parametrize("outcome", ["space-freed", "stop", "privilege"])
def test_temporary_server_reborrow_waits_when_all_ports_are_busy(
    make_server, monkeypatch, outcome
):
    high, low_sock, high_sock = _bind_free_pair()
    low_sock.close()
    thief = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    pending = created = None
    try:
        floor = [high - 1]
        monkeypatch.setattr(
            connect_tcp_module, "_first_unprivileged_port", lambda host: floor[0]
        )
        server = make_server(high - 3, max_clients=1, port_range_num=2)
        releases = _observe_pfree(server, monkeypatch)
        waiting = _observe_loan_waits(server, monkeypatch)
        original_alloc = server.palloc
        loans = []

        def raced():
            port = original_alloc()
            if port and not loans:
                thief.bind((server.host, port))
                thief.listen(1)
            loans.append(port)
            return port

        monkeypatch.setattr(server, "palloc", raced)
        pending = background_call(server.create_temporary_server, lambda *args: None)
        assert waiting.wait(2.0)
        assert not pending.done()
        if outcome == "space-freed":
            high_sock.close()
            created = pending.result(timeout=5.0)
            bound_port, thread, stop = created
            assert bound_port == high
            assert releases == [high - 1]
            stop.set()
            thread.join(timeout=5)
            assert not thread.is_alive()
            assert releases == [high - 1, high]
            assert server.all_allocated_ports_list == [server.port]
        elif outcome == "stop":
            server.stop()
            with pytest.raises(RuntimeError):
                pending.result(timeout=3.0)
            assert releases == [high - 1]
            assert server.all_allocated_ports_list == [server.port]
            assert not Path(server.port_temp_info_path).exists()
        else:
            floor[0] = high + 1
            with pytest.raises(PermissionError):
                pending.result(timeout=3.0)
            assert releases == [high - 1]
            assert not server._stopped
            assert server.all_allocated_ports_list == [server.port]
            assert Path(server.port_temp_info_path).exists()
    finally:
        if created is not None:
            created[2].set()
            created[1].join(timeout=5)
        if pending is not None and not pending.done():
            try:
                pending.result(timeout=2.0)
            except Exception:
                pass
        thief.close()
        high_sock.close()
        low_sock.close()


@pytest.mark.parametrize(
    "stage", ["socket", "bind", "listen", "thread-start"]
)
def test_temporary_server_startup_failures_release_borrowed_loan(
    make_server, monkeypatch, stage
):
    server = make_server(_free_manual_range_base())
    releases = _observe_pfree(server, monkeypatch)
    real_socket = socket.socket
    original_alloc = server.palloc

    def fail_bind(sock, host, port):
        raise OSError(errno.EIO, "injected bind failure")

    if stage == "socket":
        def fail_socket(*args, **kwargs):
            raise OSError(errno.EIO, "injected socket failure")

        def borrow_then_fail():
            port = original_alloc()
            monkeypatch.setattr(connect_tcp_module.socket, "socket", fail_socket)
            return port

        monkeypatch.setattr(server, "palloc", borrow_then_fail)
    elif stage == "bind":
        def borrow_then_fail_bind():
            port = original_alloc()
            monkeypatch.setattr(connect_tcp_module, "_try_manual_bind", fail_bind)
            return port

        monkeypatch.setattr(server, "palloc", borrow_then_fail_bind)
    elif stage == "listen":
        class FailListen(real_socket):
            def listen(self, backlog=0):
                raise OSError(errno.EIO, "injected listen failure")

        monkeypatch.setattr(connect_tcp_module.socket, "socket", FailListen)
    else:
        def fail_start(_thread):
            raise OSError(errno.EIO, "injected thread start failure")

        monkeypatch.setattr(threading.Thread, "start", fail_start)
    with pytest.raises(OSError) as caught:
        server.create_temporary_server(lambda *args: None)
    assert caught.value.errno == errno.EIO
    assert len(releases) == 1
    port = releases[0]
    assert server.all_allocated_ports_list == [server.port]
    assert Path(server.port_temp_info_path).exists()
    with real_socket(socket.AF_INET, socket.SOCK_STREAM) as check:
        check.bind((server.host, port))


def test_temporary_server_accept_failure_releases_borrowed_loan(
    make_server, monkeypatch
):
    server = make_server(_free_manual_range_base())
    releases = _observe_pfree(server, monkeypatch)
    real_socket = socket.socket

    class FailAccept(real_socket):
        def accept(self):
            raise OSError(errno.EIO, "injected accept failure")

    monkeypatch.setattr(connect_tcp_module.socket, "socket", FailAccept)
    port, thread, stop = server.create_temporary_server(lambda *args: None)
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert not stop.is_set()
    assert releases == [port]
    assert port not in server.all_allocated_ports_list
    assert server.all_allocated_ports_list == [server.port]
    assert Path(server.port_temp_info_path).exists()
    with real_socket(socket.AF_INET, socket.SOCK_STREAM) as check:
        check.bind((server.host, port))


def test_temporary_server_manual_listener_uses_exclusive_bind(
    make_server, monkeypatch
):
    server = make_server(_free_manual_range_base())
    real_socket = socket.socket
    created = []

    class RecordingSocket(real_socket):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            created.append(self)

    monkeypatch.setattr(connect_tcp_module.socket, "socket", RecordingSocket)
    port, thread, stop = server.create_temporary_server(lambda *args: None)
    try:
        open_sockets = [sock for sock in created if sock.fileno() != -1]
        assert len(open_sockets) == 1
        listener = open_sockets[0]
        assert listener.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR) == 0
        assert listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) == 1
    finally:
        stop.set()
        thread.join(timeout=5)
    assert not thread.is_alive()


@pytest.mark.parametrize("phase", ["before_start", "after_start"])
@pytest.mark.parametrize("manual", [False, True], ids=["auto", "manual"])
def test_temporary_server_stop_before_publish_abandons_listener(
    make_server, monkeypatch, phase, manual
):
    server = make_server(_free_manual_range_base(), is_hand_alloc_port=manual)
    called = threading.Event()

    def handler(conn, _addr):
        called.set()
        conn.close()

    fixed_port = free_port()
    while fixed_port == server.port:
        fixed_port = free_port()
    creator, reached, release, workers, outcome = _pause_temporary_creation(
        server,
        monkeypatch,
        lambda: server.create_temporary_server(handler, port=fixed_port),
        target_name="server_loop",
        phase=phase,
    )
    client = None
    try:
        assert reached.wait(5.0)
        client = socket.create_connection((server.host, fixed_port), timeout=2.0)
        server.stop()
        release.set()
        creator.join(timeout=5.0)
        assert not creator.is_alive()
        assert isinstance(outcome.get("error"), RuntimeError), outcome
        assert not called.is_set()
        assert not called.wait(0.2)
        assert workers and not workers[0].is_alive()
        client.close()
        client = None
        _assert_port_rebindable(server, fixed_port)
        assert server.all_allocated_ports_list == [server.port]
    finally:
        if client is not None:
            client.close()
        release.set()
        creator.join(timeout=5.0)
        server.stop()


@pytest.mark.parametrize("phase", ["before_start", "after_start"])
@pytest.mark.parametrize("pass_none", [False, True], ids=["omitted", "none"])
def test_temporary_server_stop_before_publish_returns_manual_loan(
    make_server, monkeypatch, phase, pass_none
):
    server = make_server(_free_manual_range_base())

    def operation():
        if pass_none:
            return server.create_temporary_server(lambda *args: None, port=None)
        return server.create_temporary_server(lambda *args: None)

    creator, reached, release, workers, outcome = _pause_temporary_creation(
        server,
        monkeypatch,
        operation,
        target_name="server_loop",
        phase=phase,
    )
    try:
        assert reached.wait(5.0)
        server.stop()
        release.set()
        creator.join(timeout=5.0)
        assert not creator.is_alive()
        assert isinstance(outcome.get("error"), RuntimeError), outcome
        assert workers and not workers[0].is_alive()
        assert server.all_allocated_ports_list == [server.port]
        assert not Path(server.port_temp_info_path).exists()
    finally:
        release.set()
        creator.join(timeout=5.0)
        server.stop()


@pytest.mark.parametrize("manual", [False, True], ids=["auto", "manual"])
def test_temporary_server_published_before_return_survives_stop(
    make_server, monkeypatch, manual
):
    server = make_server(_free_manual_range_base(), is_hand_alloc_port=manual)
    calls = []

    def handler(conn, _addr):
        calls.append(conn.getsockname()[1])
        conn.close()

    fixed_port = free_port()
    while fixed_port == server.port:
        fixed_port = free_port()
    creator, reached, release, workers, outcome = _pause_temporary_creation(
        server,
        monkeypatch,
        lambda: server.create_temporary_server(handler, port=fixed_port),
        target_name="server_loop",
        phase="after_publish",
    )
    first = second = result = None
    try:
        assert reached.wait(5.0)
        assert creator.is_alive()
        first = socket.create_connection((server.host, fixed_port), timeout=2.0)
        assert wait_until(lambda: len(calls) == 1, timeout=2.0)
        assert creator.is_alive()
        server.stop()
        second = socket.create_connection((server.host, fixed_port), timeout=2.0)
        assert wait_until(lambda: len(calls) == 2, timeout=2.0)
        assert creator.is_alive()
        release.set()
        creator.join(timeout=5.0)
        assert not creator.is_alive()
        assert "error" not in outcome, outcome
        result = outcome["value"]
        port, worker, stop = result
        assert port == fixed_port
        assert workers and workers[0] is worker
        stop.set()
        worker.join(timeout=5.0)
        assert not worker.is_alive()
        _assert_port_rebindable(server, fixed_port, reuse=True)
        assert server.all_allocated_ports_list == [server.port]
    finally:
        release.set()
        creator.join(timeout=5.0)
        if first is not None:
            first.close()
        if second is not None:
            second.close()
        if result is not None:
            _port, worker, stop = result
            stop.set()
            worker.join(timeout=5.0)
        server.stop()


@pytest.mark.parametrize("pass_none", [False, True], ids=["omitted", "none"])
def test_temporary_client_manual_omitted_or_none_borrows(
    make_server, monkeypatch, pass_none
):
    server = make_server(_free_manual_range_base())
    releases = _observe_pfree(server, monkeypatch)
    listener = _loopback_listener()
    received = []
    arrived = threading.Event()
    sock = worker = stop = peer = None
    try:
        args = ("127.0.0.1", listener.getsockname()[1])
        on_data = lambda data, _sock: (received.append(data), arrived.set())
        if pass_none:
            sock, worker, stop = server.create_temporary_client(
                *args, bind_port=None, on_data=on_data
            )
        else:
            sock, worker, stop = server.create_temporary_client(
                *args, on_data=on_data
            )
        peer, _ = listener.accept()
        peer.settimeout(2.0)
        port = sock.getsockname()[1]
        assert server.min_port <= port <= server.max_port
        assert 0 < port != server.port
        assert port in server.all_allocated_ports_list
        assert peer.getpeername()[1] == port
        assert releases == []
        sock.sendall(b"A")
        assert peer.recv(1) == b"A"
        peer.sendall(b"B")
        assert arrived.wait(2.0)
        assert b"".join(received) == b"B"
    finally:
        if stop is not None:
            stop.set()
        if sock is not None:
            sock.close()
        if worker is not None:
            worker.join(timeout=5)
        if peer is not None:
            peer.close()
        listener.close()
    assert worker is not None and not worker.is_alive()
    assert releases == [port]
    assert port not in server.all_allocated_ports_list
    assert server.all_allocated_ports_list == [server.port]


def test_temporary_client_manual_explicit_zero_does_not_borrow(
    make_server, monkeypatch
):
    server = make_server(_free_manual_range_base())
    releases = _observe_pfree(server, monkeypatch)
    called = []

    def unexpected():
        called.append(True)
        return 0

    monkeypatch.setattr(server, "palloc", unexpected)
    listener = _loopback_listener()
    sock = worker = stop = peer = None
    try:
        sock, worker, stop = server.create_temporary_client(
            "127.0.0.1", listener.getsockname()[1], bind_port=0
        )
        peer, _ = listener.accept()
        peer.settimeout(2.0)
        port = sock.getsockname()[1]
        assert called == []
        assert port > 0
        assert port not in server.all_allocated_ports_list
        assert peer.getpeername()[1] == port
        sock.sendall(b"C")
        assert peer.recv(1) == b"C"
    finally:
        if stop is not None:
            stop.set()
        if sock is not None:
            sock.close()
        if worker is not None:
            worker.join(timeout=5)
        if peer is not None:
            peer.close()
        listener.close()
    assert worker is not None and not worker.is_alive()
    assert releases == []
    assert server.all_allocated_ports_list == [server.port]


def test_temporary_client_explicit_borrowed_port_keeps_caller_loan(
    make_server, monkeypatch
):
    server = make_server(_free_manual_range_base())
    caller_port = server.palloc()
    releases = _observe_pfree(server, monkeypatch)
    called = []

    def unexpected():
        called.append(True)
        return 0

    monkeypatch.setattr(server, "palloc", unexpected)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind((server.host, caller_port))
        blocker.listen(1)
        with pytest.raises(OSError):
            server.create_temporary_client("127.0.0.1", 9, bind_port=caller_port)
    assert called == []
    assert releases == []
    assert caller_port in server.all_allocated_ports_list
    listener = _loopback_listener()
    sock = worker = stop = peer = None
    try:
        sock, worker, stop = server.create_temporary_client(
            "127.0.0.1", listener.getsockname()[1], bind_port=caller_port
        )
        peer, _ = listener.accept()
        peer.settimeout(2.0)
        assert sock.getsockname()[1] == caller_port
        assert peer.getpeername()[1] == caller_port
        sock.sendall(b"D")
        assert peer.recv(1) == b"D"
    finally:
        if stop is not None:
            stop.set()
        if sock is not None:
            sock.close()
        if worker is not None:
            worker.join(timeout=5)
        if peer is not None:
            peer.close()
        listener.close()
    assert worker is not None and not worker.is_alive()
    assert called == []
    assert releases == []
    assert caller_port in server.all_allocated_ports_list
    server.pfree(caller_port)


def test_temporary_client_conflict_reborrows_and_keeps_unrelated_loan(
    make_server, monkeypatch
):
    server = make_server(_free_manual_range_base())
    unrelated = server.palloc()
    rows = _rows(server)
    releases = _observe_pfree(server, monkeypatch)
    thief = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    original_alloc = server.palloc
    loans = []

    def raced():
        port = original_alloc()
        if port and not loans:
            thief.bind((server.host, port))
            thief.listen(1)
        loans.append(port)
        return port

    monkeypatch.setattr(server, "palloc", raced)
    listener = _loopback_listener()
    sock = worker = stop = peer = None
    first = second = None
    try:
        sock, worker, stop = server.create_temporary_client(
            "127.0.0.1", listener.getsockname()[1]
        )
        peer, _ = listener.accept()
        peer.settimeout(2.0)
        assert len(loans) == 2
        first, second = loans
        port = sock.getsockname()[1]
        assert first != second == port
        assert server.min_port <= first <= server.max_port
        assert server.min_port <= second <= server.max_port
        assert 0 < second != server.port
        assert peer.getpeername()[1] == port
        assert releases == [first]
        assert unrelated in server.all_allocated_ports_list
        assert second in server.all_allocated_ports_list
        assert _rows(server) == rows
        sock.sendall(b"E")
        assert peer.recv(1) == b"E"
    finally:
        if stop is not None:
            stop.set()
        if sock is not None:
            sock.close()
        if worker is not None:
            worker.join(timeout=5)
        if peer is not None:
            peer.close()
        listener.close()
        thief.close()
    assert worker is not None and not worker.is_alive()
    assert releases == [first, second]
    assert unrelated in server.all_allocated_ports_list
    assert second not in server.all_allocated_ports_list
    assert _rows(server) == rows
    server.pfree(unrelated)
    assert server.all_allocated_ports_list == [server.port]
    assert _rows(server) == rows


@pytest.mark.parametrize("outcome", ["space-freed", "stop", "privilege"])
def test_temporary_client_reborrow_waits_when_all_ports_are_busy(
    make_server, monkeypatch, outcome
):
    high, low_sock, high_sock = _bind_free_pair()
    low_sock.close()
    thief = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener = _loopback_listener()
    pending = created = peer = None
    try:
        floor = [high - 1]
        monkeypatch.setattr(
            connect_tcp_module, "_first_unprivileged_port", lambda host: floor[0]
        )
        server = make_server(high - 3, max_clients=1, port_range_num=2)
        releases = _observe_pfree(server, monkeypatch)
        waiting = _observe_loan_waits(server, monkeypatch)
        original_alloc = server.palloc
        loans = []

        def raced():
            port = original_alloc()
            if port and not loans:
                thief.bind((server.host, port))
                thief.listen(1)
            loans.append(port)
            return port

        monkeypatch.setattr(server, "palloc", raced)
        pending = background_call(
            server.create_temporary_client,
            "127.0.0.1",
            listener.getsockname()[1],
        )
        assert waiting.wait(2.0)
        assert not pending.done()
        if outcome == "space-freed":
            high_sock.close()
            created = pending.result(timeout=5.0)
            sock, worker, stop = created
            peer, _ = listener.accept()
            peer.settimeout(2.0)
            port = sock.getsockname()[1]
            assert port == high
            assert releases == [high - 1]
            assert high in server.all_allocated_ports_list
            sock.sendall(b"C")
            assert peer.recv(1) == b"C"
        elif outcome == "stop":
            server.stop()
            with pytest.raises(RuntimeError):
                pending.result(timeout=3.0)
            assert releases == [high - 1]
            assert server.all_allocated_ports_list == [server.port]
            assert not Path(server.port_temp_info_path).exists()
        else:
            floor[0] = high + 1
            with pytest.raises(PermissionError):
                pending.result(timeout=3.0)
            assert releases == [high - 1]
            assert not server._stopped
            assert server.all_allocated_ports_list == [server.port]
            assert Path(server.port_temp_info_path).exists()
    finally:
        if created is not None:
            created[2].set()
            created[0].close()
            created[1].join(timeout=5)
        if peer is not None:
            peer.close()
        if pending is not None and not pending.done():
            try:
                pending.result(timeout=2.0)
            except Exception:
                pass
        listener.close()
        thief.close()
        high_sock.close()
        low_sock.close()
    if created is not None:
        assert not created[1].is_alive()
        assert releases == [high - 1, high]
        assert server.all_allocated_ports_list == [server.port]


@pytest.mark.parametrize("stage", ["socket", "bind", "connect", "thread-start"])
def test_temporary_client_startup_failures_release_borrowed_loan(
    make_server, monkeypatch, stage
):
    server = make_server(_free_manual_range_base())
    releases = _observe_pfree(server, monkeypatch)
    original_alloc = server.palloc
    target = ("127.0.0.1", 9)
    target_socket = None
    target_listener = None
    if stage == "socket":
        def fail_loaned_socket(loan):
            raise OSError(errno.EIO, "injected socket failure")

        def borrow_then_fail():
            port = original_alloc()
            monkeypatch.setattr(
                connect_tcp_module, "_LoanedClientSocket", fail_loaned_socket
            )
            return port

        monkeypatch.setattr(server, "palloc", borrow_then_fail)
    elif stage == "bind":
        def fail_bind(sock, host, port):
            raise OSError(errno.EIO, "injected bind failure")

        def borrow_then_fail_bind():
            port = original_alloc()
            monkeypatch.setattr(connect_tcp_module, "_try_manual_bind", fail_bind)
            return port

        monkeypatch.setattr(server, "palloc", borrow_then_fail_bind)
    elif stage == "connect":
        target_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        target_socket.bind((server.host, 0))
        target = target_socket.getsockname()
    else:
        target_listener = _loopback_listener()
        target = target_listener.getsockname()

        def fail_start(_thread):
            raise OSError(errno.EIO, "injected thread start failure")

        monkeypatch.setattr(threading.Thread, "start", fail_start)
    try:
        with pytest.raises(OSError):
            server.create_temporary_client(target[0], target[1])
    finally:
        if target_socket is not None:
            target_socket.close()
        if target_listener is not None:
            target_listener.close()
    assert len(releases) == 1
    port = releases[0]
    assert server.all_allocated_ports_list == [server.port]
    assert Path(server.port_temp_info_path).exists()
    assert port not in server.all_allocated_ports_list


def test_temporary_client_range_full_waits_and_explicit_zero_connects(
    make_server, monkeypatch
):
    server = make_server(
        _free_port_block(8) + 3, max_clients=1, port_range_num=1
    )
    candidates = [
        port
        for port in range(server.min_port, server.max_port + 1)
        if port != server.port
    ]
    assert len(candidates) == 3
    blockers = {}
    for port in candidates:
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.bind((server.host, port))
        blocker.listen(1)
        blockers[port] = blocker
    waiting = _observe_loan_waits(server, monkeypatch)
    default_target = _loopback_listener()
    pending = background_call(
        server.create_temporary_client,
        "127.0.0.1",
        default_target.getsockname()[1],
    )
    sock = worker = stop = peer = None
    try:
        assert waiting.wait(2.0)
        assert not pending.done()
        explicit_target = _loopback_listener()
        explicit_sock = explicit_worker = explicit_stop = explicit_peer = None
        try:
            explicit_sock, explicit_worker, explicit_stop = (
                server.create_temporary_client(
                    "127.0.0.1",
                    explicit_target.getsockname()[1],
                    bind_port=0,
                )
            )
            explicit_peer, _ = explicit_target.accept()
            explicit_peer.settimeout(2.0)
            explicit_port = explicit_sock.getsockname()[1]
            assert explicit_port > 0
            assert explicit_port not in server.all_allocated_ports_list
            assert explicit_peer.getpeername()[1] == explicit_port
            explicit_sock.sendall(b"Z")
            assert explicit_peer.recv(1) == b"Z"
            assert not pending.done()
        finally:
            if explicit_stop is not None:
                explicit_stop.set()
            if explicit_sock is not None:
                explicit_sock.close()
            if explicit_worker is not None:
                explicit_worker.join(timeout=5)
            if explicit_peer is not None:
                explicit_peer.close()
            explicit_target.close()
        released_port = next(iter(blockers))
        blockers.pop(released_port).close()
        sock, worker, stop = pending.result(timeout=5)
        peer, _ = default_target.accept()
        peer.settimeout(2.0)
        port = sock.getsockname()[1]
        assert port == released_port
        assert port in server.all_allocated_ports_list
        assert peer.getpeername()[1] == port
        sock.sendall(b"Y")
        assert peer.recv(1) == b"Y"
    finally:
        if stop is not None:
            stop.set()
        if sock is not None:
            sock.close()
        if worker is not None:
            worker.join(timeout=5)
        if peer is not None:
            peer.close()
        default_target.close()
        for blocker in blockers.values():
            blocker.close()
        if not pending.done():
            server.stop()
            try:
                pending.result(timeout=2.0)
            except Exception:
                pass
    assert worker is not None and not worker.is_alive()


@pytest.mark.parametrize("end", ["eof", "reset", "close", "stop"])
def test_temporary_client_lifecycle_ends_release_loan(
    make_server, monkeypatch, end
):
    server = make_server(_free_manual_range_base())
    releases = _observe_pfree(server, monkeypatch)
    listener = _loopback_listener()
    sock = worker = stop = peer = None
    try:
        sock, worker, stop = server.create_temporary_client(
            "127.0.0.1", listener.getsockname()[1]
        )
        peer, _ = listener.accept()
        peer.settimeout(2.0)
        port = sock.getsockname()[1]
        assert port in server.all_allocated_ports_list
        if end == "eof":
            peer.close()
        elif end == "reset":
            peer.setsockopt(
                socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
            )
            peer.close()
        elif end == "close":
            sock.close()
        else:
            stop.set()
        worker.join(timeout=5)
        assert not worker.is_alive()
        assert releases == [port]
        assert port not in server.all_allocated_ports_list
        assert sock.fileno() == -1
        sock.close()
        assert releases == [port]
    finally:
        if stop is not None:
            stop.set()
        if sock is not None:
            sock.close()
        if worker is not None:
            worker.join(timeout=5)
        if peer is not None:
            peer.close()
        listener.close()


def test_temporary_client_multiple_streams_hold_loan_until_last_close(
    make_server, monkeypatch
):
    server = make_server(_free_manual_range_base())
    releases = _observe_pfree(server, monkeypatch)
    listener = _loopback_listener()
    sock = worker = stop = peer = None
    first = second = None
    try:
        sock, worker, stop = server.create_temporary_client(
            "127.0.0.1", listener.getsockname()[1]
        )
        peer, _ = listener.accept()
        peer.settimeout(2.0)
        port = sock.getsockname()[1]
        first = sock.makefile("wb", buffering=0)
        second = sock.makefile("wb", buffering=0)
        stop.set()
        worker.join(timeout=5)
        assert not worker.is_alive()
        assert releases == []
        assert port in server.all_allocated_ports_list
        first.write(b"1")
        assert peer.recv(1) == b"1"
        second.write(b"2")
        assert peer.recv(1) == b"2"
        first.close()
        first = None
        assert releases == []
        assert port in server.all_allocated_ports_list
        second.close()
        second = None
        assert releases == [port]
        assert port not in server.all_allocated_ports_list
        sock.close()
        assert releases == [port]
    finally:
        if first is not None:
            first.close()
        if second is not None:
            second.close()
        if stop is not None:
            stop.set()
        if sock is not None:
            sock.close()
        if worker is not None:
            worker.join(timeout=5)
        if peer is not None:
            peer.close()
        listener.close()


def test_temporary_client_manual_socket_rejects_descriptor_transfer(
    make_server, monkeypatch
):
    server = make_server(_free_manual_range_base())
    releases = _observe_pfree(server, monkeypatch)
    listener = _loopback_listener()
    sock = worker = stop = peer = None
    try:
        sock, worker, stop = server.create_temporary_client(
            "127.0.0.1", listener.getsockname()[1]
        )
        peer, _ = listener.accept()
        peer.settimeout(2.0)
        port = sock.getsockname()[1]
        for action in (sock.detach, sock.dup):
            with pytest.raises(OSError):
                action()
        if hasattr(sock, "share"):
            with pytest.raises(OSError):
                sock.share(0)
        assert sock.fileno() != -1
        assert port in server.all_allocated_ports_list
    finally:
        if stop is not None:
            stop.set()
        if sock is not None:
            sock.close()
        if worker is not None:
            worker.join(timeout=5)
        if peer is not None:
            peer.close()
        listener.close()
    assert releases == [port]
    sock.close()
    assert releases == [port]


@pytest.mark.parametrize("phase", ["before_start", "after_start"])
@pytest.mark.parametrize("manual", [False, True], ids=["auto", "manual"])
def test_temporary_client_stop_before_publish_abandons_connection(
    make_server, monkeypatch, phase, manual
):
    server = make_server(_free_manual_range_base(), is_hand_alloc_port=manual)
    listener = _loopback_listener()
    received = []

    def on_data(data, _sock):
        received.append(data)

    creator, reached, release, workers, outcome = _pause_temporary_creation(
        server,
        monkeypatch,
        lambda: server.create_temporary_client(
            "127.0.0.1", listener.getsockname()[1], on_data=on_data
        ),
        target_name="receiver",
        phase=phase,
    )
    peer = None
    try:
        assert reached.wait(5.0)
        listener.settimeout(2.0)
        peer, _ = listener.accept()
        peer.sendall(b"queued")
        server.stop()
        release.set()
        creator.join(timeout=5.0)
        assert not creator.is_alive()
        assert isinstance(outcome.get("error"), RuntimeError), outcome
        assert received == []
        assert workers and not workers[0].is_alive()
        assert server.all_allocated_ports_list == [server.port]
        if manual:
            assert not Path(server.port_temp_info_path).exists()
    finally:
        release.set()
        creator.join(timeout=5.0)
        if "value" in outcome:
            sock, worker, stop = outcome["value"]
            stop.set()
            sock.close()
            worker.join(timeout=5.0)
        if peer is not None:
            peer.close()
        listener.close()
        server.stop()


@pytest.mark.parametrize("manual", [False, True], ids=["auto", "manual"])
def test_temporary_client_published_before_return_survives_stop(
    make_server, monkeypatch, manual
):
    server = make_server(_free_manual_range_base(), is_hand_alloc_port=manual)
    listener = _loopback_listener()
    received = []

    def on_data(data, _sock):
        received.append(data)

    creator, reached, release, workers, outcome = _pause_temporary_creation(
        server,
        monkeypatch,
        lambda: server.create_temporary_client(
            "127.0.0.1", listener.getsockname()[1], on_data=on_data
        ),
        target_name="receiver",
        phase="after_publish",
    )
    peer = None
    result = None
    try:
        assert reached.wait(5.0)
        listener.settimeout(2.0)
        peer, _ = listener.accept()
        peer.sendall(b"before")
        assert wait_until(lambda: b"".join(received) == b"before", timeout=2.0)
        assert creator.is_alive()
        server.stop()
        peer.sendall(b"after")
        assert wait_until(
            lambda: b"".join(received) == b"beforeafter", timeout=2.0
        )
        assert creator.is_alive()
        release.set()
        creator.join(timeout=5.0)
        assert not creator.is_alive()
        assert "error" not in outcome, outcome
        result = outcome["value"]
        sock, worker, stop = result
        assert workers and workers[0] is worker
        sock.sendall(b"reply")
        assert peer.recv(5) == b"reply"
        stop.set()
        sock.close()
        worker.join(timeout=5.0)
        assert not worker.is_alive()
        assert server.all_allocated_ports_list == [server.port]
        if manual:
            assert not Path(server.port_temp_info_path).exists()
    finally:
        release.set()
        creator.join(timeout=5.0)
        if result is not None:
            sock, worker, stop = result
            stop.set()
            sock.close()
            worker.join(timeout=5.0)
        if peer is not None:
            peer.close()
        listener.close()
        server.stop()


def test_temporary_extensions_survive_control_disconnect_and_stop(make_server):
    base = _free_port_block(16) + 3
    server = make_server(
        base,
        is_input_command_in_console=False,
        is_enable_encrypto=False,
    )
    main_thread = threading.Thread(target=server.start_TCP_Server, daemon=True)
    main_thread.start()
    control = None
    bare = None
    listener_port = listener_thread = listener_stop = None
    temp_client_sock = recv_thread = recv_stop = None
    bound = None
    target = None
    try:
        assert server_ready(server)
        # A raw accepted socket exercises the Server control-connection
        # lifecycle without coupling this test to Client-side allocation.
        # Keep its local port outside the manual range so it cannot occupy a
        # candidate that a temporary-extension palloc later lends.
        control = _connect_control_outside_manual_range(server)
        assert not (server.min_port <= control.getsockname()[1] <= server.max_port)
        control_addr = control.getsockname()
        assert wait_until(lambda: control_addr in server.clients, timeout=2.0)
        accepted = []

        def handler(conn, addr):
            accepted.append(addr)
            try:
                while True:
                    data = conn.recv(4096)
                    if not data:
                        break
                    conn.sendall(data)
            finally:
                conn.close()

        bare = server.palloc()
        listener_port, listener_thread, listener_stop = (
            server.create_temporary_server(handler)
        )
        received = []
        received_event = threading.Event()

        def on_data(data, _sock):
            received.append(data)
            received_event.set()

        temp_client_sock, recv_thread, recv_stop = (
            server.create_temporary_client(
                server.host, listener_port, on_data=on_data
            )
        )
        temp_client_port = temp_client_sock.getsockname()[1]
        assert wait_until(
            lambda: temp_client_port in [port for _, port in accepted],
            timeout=2.0,
        )
        bound = server.create_bound_socket()
        bound_port = bound.getsockname()[1]
        loans = (bare, listener_port, temp_client_port, bound_port)
        assert len(set(loans)) == 4
        assert all(port in server.all_allocated_ports_list for port in loans)
        control.close()
        control = None
        assert wait_until(lambda: control_addr not in server.clients, timeout=2.0)
        assert not server._stopped
        assert server.running
        assert main_thread.is_alive()
        server.stop()
        main_thread.join(timeout=5)
        assert not main_thread.is_alive()
        record = Path(server.port_temp_info_path)
        assert record.exists()
        assert all(port in server.all_allocated_ports_list for port in loans)
        second = make_server(
            base,
            is_input_command_in_console=False,
            is_enable_encrypto=False,
        )
        assert second.port > server.max_port
        rows = _rows(server)
        assert {row["port"] for row in rows} >= {server.port, second.port}
        temp_client_sock.sendall(b"E")
        assert received_event.wait(2.0)
        assert b"".join(received) == b"E"
        with socket.create_connection(
            (server.host, listener_port), timeout=2.0
        ) as peer:
            peer.settimeout(2.0)
            peer.sendall(b"F")
            assert peer.recv(1) == b"F"
        target = _loopback_listener()
        bound.connect(target.getsockname())
        with target.accept()[0] as bound_peer:
            bound_peer.settimeout(2.0)
            assert bound_peer.getpeername()[1] == bound_port
            bound.sendall(b"G")
            assert bound_peer.recv(1) == b"G"
            bound_peer.sendall(b"H")
            assert bound.recv(1) == b"H"
        target.close()
        target = None
        temp_client_sock.close()
        recv_thread.join(timeout=5)
        assert not recv_thread.is_alive()
        temp_client_sock = None
        recv_stop = None
        listener_stop.set()
        listener_thread.join(timeout=5)
        assert not listener_thread.is_alive()
        listener_stop = None
        listener_thread = None
        bound.close()
        bound = None
        assert record.exists()
        assert bare in server.all_allocated_ports_list
        server.pfree(bare)
        bare = None
        assert server.server_num not in {
            row["server_id"] for row in _rows(server)
        }
        assert all(
            port not in server.all_allocated_ports_list for port in loans
        )
        third = make_server(
            base,
            is_input_command_in_console=False,
            is_enable_encrypto=False,
        )
        assert third.port == server.port
    finally:
        if control is not None:
            control.close()
        if target is not None:
            target.close()
        if listener_stop is not None:
            listener_stop.set()
        if listener_thread is not None:
            listener_thread.join(timeout=5)
        if recv_stop is not None:
            recv_stop.set()
        if temp_client_sock is not None:
            temp_client_sock.close()
        if recv_thread is not None:
            recv_thread.join(timeout=5)
        if bound is not None:
            bound.close()
        if bare is not None and bare in server.all_allocated_ports_list:
            server.pfree(bare)
        server.stop()
        main_thread.join(timeout=5)


def test_file_outbound_manual_single_file_uses_and_returns_loan(
    manual_file_pair, monkeypatch
):
    server, client, recv_dir, tmp_path = manual_file_pair
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    unrelated = server.palloc()
    src = tmp_path / "single.bin"
    payload = b"server manual file transfer\n" * 64
    src.write_bytes(payload)
    client_addr = client.client_socket.getsockname()
    assert wait_until(lambda: client_addr in server.clients)
    cmd = '/file "{}" "({}, {})"'.format(
        src, repr(client_addr[0]), client_addr[1]
    )
    try:
        server.file_transfer_server_recv_client_start(cmd, None)
        received = recv_dir / "single.bin"
        assert wait_until(
            lambda: received.exists() and received.read_bytes() == payload,
            timeout=15,
        )
        assert len(borrowed) == 1
        initial_port, loan = borrowed[0]
        assert server.min_port <= initial_port <= server.max_port
        assert initial_port != unrelated
        assert loan.port is None
        assert server.all_allocated_ports_list == [server.port, unrelated]
        assert initial_port in released
        assert all(server.min_port <= port <= server.max_port for port in released)
    finally:
        if unrelated in server.all_allocated_ports_list:
            server.pfree(unrelated)
    assert server.all_allocated_ports_list == [server.port]


def test_file_outbound_manual_folder_uses_one_loan_per_file(
    manual_file_pair, monkeypatch
):
    server, client, _recv_dir, tmp_path = manual_file_pair
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    unrelated = server.palloc()
    folder = tmp_path / "folder_send"
    (folder / "sub").mkdir(parents=True)
    first = b"first folder file"
    second = b"second folder file"
    (folder / "a.txt").write_bytes(first)
    (folder / "sub" / "b.txt").write_bytes(second)
    destination = tmp_path / "folder_destination"
    destination.mkdir()
    client_addr = client.client_socket.getsockname()
    assert wait_until(lambda: client_addr in server.clients)
    cmd = '/file_folder "{}" "({}, {})" "{}"'.format(
        folder, repr(client_addr[0]), client_addr[1], destination
    )
    try:
        server.folder_file_transfer_server_recv_client_start(cmd)
        target = destination / folder.name
        assert wait_until(
            lambda: (target / "a.txt").exists()
            and (target / "a.txt").read_bytes() == first
            and (target / "sub" / "b.txt").exists()
            and (target / "sub" / "b.txt").read_bytes() == second,
            timeout=15,
        )
        assert wait_until(
            lambda: len(borrowed) >= 2
            and all(loan.port is None for _port, loan in borrowed)
            and server.all_allocated_ports_list == [server.port, unrelated],
            timeout=15,
        )
        assert len(borrowed) == 2
        expected_ports = sorted(port for port, _loan in borrowed)
        assert wait_until(lambda: sorted(released) == expected_ports, timeout=5)
        assert sorted(released) == expected_ports
        assert all(server.min_port <= port <= server.max_port for port in released)
    finally:
        if unrelated in server.all_allocated_ports_list:
            server.pfree(unrelated)
    assert server.all_allocated_ports_list == [server.port]


def test_file_outbound_manual_batch_sends_multiple_files(
    manual_file_pair, monkeypatch
):
    server, client, recv_dir, tmp_path = manual_file_pair
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    unrelated = server.palloc()
    first = tmp_path / "batch_one.bin"
    second = tmp_path / "batch_two.bin"
    first_payload = b"batch one\n" * 128
    second_payload = b"batch two\n" * 128
    first.write_bytes(first_payload)
    second.write_bytes(second_payload)
    destination = tmp_path / "batch_destination"
    destination.mkdir()
    client_addr = client.client_socket.getsockname()
    assert wait_until(lambda: client_addr in server.clients)
    cmd = '/multiple_file_multiple_client "{}" "{}" "({}, {})" "{}"'.format(
        first,
        second,
        repr(client_addr[0]),
        client_addr[1],
        destination,
    )
    try:
        server.multiple_file_multiple_client_transfer_server_recv_client_start(cmd)
        first_target = destination / first.name
        second_target = destination / second.name
        assert wait_until(
            lambda: first_target.exists()
            and first_target.read_bytes() == first_payload
            and second_target.exists()
            and second_target.read_bytes() == second_payload,
            timeout=15,
        )
        assert wait_until(
            lambda: len(borrowed) >= 2
            and all(loan.port is None for _port, loan in borrowed)
            and server.all_allocated_ports_list == [server.port, unrelated],
            timeout=15,
        )
        assert len(borrowed) == 2
        expected_ports = sorted(port for port, _loan in borrowed)
        assert wait_until(lambda: sorted(released) == expected_ports, timeout=5)
        assert sorted(released) == expected_ports
        assert all(server.min_port <= port <= server.max_port for port in released)
    finally:
        if unrelated in server.all_allocated_ports_list:
            server.pfree(unrelated)
    assert server.all_allocated_ports_list == [server.port]


def test_file_outbound_manual_bind_race_reborrows_actual_port(
    manual_file_pair, monkeypatch
):
    server, client, recv_dir, tmp_path = manual_file_pair
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    accepted = _record_accepted_peers(monkeypatch)
    unrelated = server.palloc()
    thief = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    original_alloc = server.palloc
    loans = []

    def raced():
        port = original_alloc()
        if port and not loans:
            thief.bind((server.host, port))
            thief.listen(1)
        loans.append(port)
        return port

    monkeypatch.setattr(server, "palloc", raced)
    src = tmp_path / "conflict.bin"
    payload = b"manual conflict replacement\n" * 64
    src.write_bytes(payload)
    client_addr = client.client_socket.getsockname()
    cmd = '/file "{}" "({}, {})"'.format(
        src, repr(client_addr[0]), client_addr[1]
    )
    try:
        server.file_transfer_server_recv_client_start(cmd, None)
        received = recv_dir / "conflict.bin"
        assert wait_until(
            lambda: received.exists() and received.read_bytes() == payload,
            timeout=15,
        )
        assert len(loans) >= 2
        assert len(set(loans)) == len(loans)
        assert loans[0] == borrowed[0][0]
        assert all(server.min_port <= port <= server.max_port for port in loans)
        assert all(
            server.min_port <= port <= server.max_port for port in released
        )
        assert wait_until(lambda: released == loans, timeout=5)
        assert released == loans
        assert released[-1] == loans[-1]
        assert all(loan.port is None for _port, loan in borrowed)
        assert server.all_allocated_ports_list == [server.port, unrelated]
        source_ports = {
            peer
            for local, peer in accepted
            if local != server.port
            and peer is not None
            and server.min_port <= peer <= server.max_port
        }
        assert loans[-1] in source_ports
    finally:
        thief.close()
        if unrelated in server.all_allocated_ports_list:
            server.pfree(unrelated)
    assert server.all_allocated_ports_list == [server.port]


@pytest.mark.parametrize("outcome", ["space-freed", "stop", "privilege"])
def test_file_send_reborrow_waits_when_all_ports_are_busy(
    manual_file_pair, monkeypatch, outcome
):
    server, client, recv_dir, tmp_path = manual_file_pair
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    accepted = _record_accepted_peers(monkeypatch)
    waiting = _observe_loan_waits(server, monkeypatch)
    original_alloc = server.palloc
    loans = []
    blockers = []
    thief = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    pending = None
    try:
        def raced():
            port = original_alloc()
            if port and not loans:
                thief.bind((server.host, port))
                thief.listen(1)
                for candidate in range(
                    server.min_port, server.max_port + 1, server.port_add_step
                ):
                    if candidate in (server.port, port):
                        continue
                    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    blocker.bind((server.host, candidate))
                    blocker.listen(1)
                    blockers.append(blocker)
            loans.append(port)
            return port

        monkeypatch.setattr(server, "palloc", raced)
        src = tmp_path / "blocked_send.bin"
        payload = b"blocked send replacement\n" * 128
        src.write_bytes(payload)
        client_addr = client.client_socket.getsockname()
        command = '/file "{}" "({}, {})"'.format(
            src, repr(client_addr[0]), client_addr[1]
        )
        pending = background_call(
            server.file_transfer_server_recv_client_start, command, None
        )
        assert waiting.wait(2.0)
        assert not pending.done()
        if outcome == "space-freed":
            blockers.pop().close()
            pending.result(timeout=20)
            received = recv_dir / src.name
            assert wait_until(
                lambda: received.exists() and received.read_bytes() == payload,
                timeout=20,
            )
            assert wait_until(lambda: len(loans) >= 2, timeout=10)
            assert wait_until(lambda: released == loans, timeout=5)
            assert all(server.min_port <= port <= server.max_port for port in released)
            source_ports = {
                peer
                for local, peer in accepted
                if local != server.port
                and peer is not None
                and server.min_port <= peer <= server.max_port
            }
            assert loans[-1] in source_ports
        elif outcome == "stop":
            server.stop()
            try:
                pending.result(timeout=5)
            except Exception:
                pass
            assert not (recv_dir / src.name).exists()
            assert released == [loans[0]]
        else:
            floor = server.max_port + 1
            monkeypatch.setattr(
                connect_tcp_module,
                "_first_unprivileged_port",
                lambda host: floor,
            )
            try:
                pending.result(timeout=5)
            except Exception:
                pass
            assert not (recv_dir / src.name).exists()
            assert released == [loans[0]]
            assert not server._stopped
    finally:
        if pending is not None and not pending.done():
            try:
                pending.result(timeout=2.0)
            except Exception:
                pass
        for blocker in blockers:
            blocker.close()
        thief.close()
    if outcome == "space-freed":
        assert borrowed[0][0] == loans[0]
        assert all(loan.port is None for _port, loan in borrowed)
        assert server.all_allocated_ports_list == [server.port]


def test_file_outbound_manual_resume_uses_and_returns_loan(
    manual_file_pair, monkeypatch
):
    server, client, recv_dir, tmp_path = manual_file_pair
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    unrelated = server.palloc()
    src = tmp_path / "resume.bin"
    payload = b"manual resume payload\n" * 256
    src.write_bytes(payload)
    halfway = len(payload) // 2
    partial = recv_dir / src.name
    partial.write_bytes(payload[:halfway])
    fid = 202
    client.file_recv_progress[fid] = [
        halfway,
        len(payload),
        None,
        str(partial),
        (server.host, server.port),
    ]
    upload_key = (client.client_socket.getsockname(), fid)
    server.file_upload_progress[upload_key] = [
        0,
        len(payload),
        None,
        str(src),
        client.client_socket.getsockname(),
    ]
    try:
        client._request_resumes()
        assert wait_until(
            lambda: partial.stat().st_size == len(payload)
            and partial.read_bytes() == payload,
            timeout=20,
        )
        assert wait_until(lambda: fid not in client.file_recv_progress, timeout=10)
        assert wait_until(
            lambda: upload_key not in server.file_upload_progress, timeout=10
        )
        assert wait_until(
            lambda: len(borrowed) == 1
            and borrowed[0][1].port is None
            and server.all_allocated_ports_list == [server.port, unrelated],
            timeout=15,
        )
        initial_port, _loan = borrowed[0]
        assert initial_port in released
        assert all(server.min_port <= port <= server.max_port for port in released)
    finally:
        if unrelated in server.all_allocated_ports_list:
            server.pfree(unrelated)
    assert server.all_allocated_ports_list == [server.port]


def test_file_outbound_manual_crypto_push_uses_and_returns_loan(
    manual_crypto_pair,
):
    server, client, _recv_dir, _tmp_path, borrowed, released, push_results = (
        manual_crypto_pair
    )
    assert True in push_results
    assert borrowed
    assert all(server.min_port <= port <= server.max_port for port, _loan in borrowed)
    assert all(loan.port is None for _port, loan in borrowed)
    assert all(port in released for port, _loan in borrowed)
    assert server.all_allocated_ports_list == [server.port]
    assert Path(client.crypto.registry_path).exists()


def test_file_outbound_manual_crypto_and_file_send_overlap(
    manual_crypto_pair, monkeypatch, tmp_path
):
    (
        server,
        client_b,
        recv_dir_b,
        _fixture_tmp_path,
        borrowed,
        released,
        push_results,
    ) = manual_crypto_pair
    borrowed.clear()
    released.clear()
    thread_borrows = _observe_transfer_borrow_threads(server, monkeypatch)
    main_thread_id = threading.get_ident()
    outbound_threads = []
    unrelated = server.palloc()
    crypto_blocked = threading.Event()
    release_crypto = threading.Event()
    real_mode = server.file_transfer_mode

    def blocking_mode(filename, *args, **kwargs):
        if (
            str(filename) == str(server.crypto.pub_path)
            and kwargs.get("crypto") == "plain"
        ):
            outbound_threads.append(threading.get_ident())
            crypto_blocked.set()
            if not release_crypto.wait(timeout=20):
                return False
        return real_mode(filename, *args, **kwargs)

    monkeypatch.setattr(server, "file_transfer_mode", blocking_mode)
    client_a = None
    connecting = None
    src = tmp_path / "overlap.bin"
    payload = b"overlap payload\n" * 128
    src.write_bytes(payload)
    try:
        client_a, _recv_a = _make_file_client(
            server, tmp_path, "client_a", encrypt=True
        )
        connecting = background_call(client_a.connect)
        assert crypto_blocked.wait(timeout=20), (
            "server public-key push did not reach the blocked transfer"
        )
        assert outbound_threads
        outbound = [
            (port, loan)
            for tid, port, loan in thread_borrows
            if tid == outbound_threads[0]
        ]
        assert len(outbound) == 1
        crypto_port, crypto_loan = outbound[0]
        assert crypto_loan.port is not None
        assert crypto_loan.port == crypto_port
        assert unrelated in server.all_allocated_ports_list
        assert crypto_loan.port in server.all_allocated_ports_list
        assert wait_until(lambda: len(server.clients) == 2, timeout=5)
        client_b_addr = client_b.client_socket.getsockname()
        client_a_addr = next(
            addr for addr in server.clients if addr != client_b_addr
        )
        client_a_socket = server.clients[client_a_addr]["socket"]
        assert client_a_socket in server._crypto_push_active
        cmd = '/file "{}" "({}, {})"'.format(
            src, repr(client_b_addr[0]), client_b_addr[1]
        )
        server.file_transfer_server_recv_client_start(cmd, None)
        received = recv_dir_b / src.name
        assert wait_until(
            lambda: received.exists() and received.read_bytes() == payload,
            timeout=15,
        )
        main_loans = [
            (port, loan)
            for tid, port, loan in thread_borrows
            if tid == main_thread_id
        ]
        assert len(main_loans) == 1
        file_port, file_loan = main_loans[0]
        assert file_loan.port is None
        assert file_port not in server.all_allocated_ports_list
        assert crypto_loan.port is not None
        assert crypto_loan.port in server.all_allocated_ports_list
        assert unrelated in server.all_allocated_ports_list
        assert not release_crypto.is_set()
        assert client_a_socket in server._crypto_push_active
        release_crypto.set()
        assert connecting.result(timeout=20) is True
        assert wait_until(lambda: _crypto_push_idle(server), timeout=20)
        assert wait_until(
            lambda: server.all_allocated_ports_list == [server.port, unrelated],
            timeout=20,
        )
        assert crypto_loan.port is None
        assert crypto_port in released
        assert file_port in released
        assert True in push_results
    finally:
        release_crypto.set()
        if connecting is not None and not connecting.done():
            try:
                connecting.result(timeout=5)
            except Exception:
                pass
        if client_a is not None:
            client_a.close()
        if unrelated in server.all_allocated_ports_list:
            server.pfree(unrelated)
    assert server.all_allocated_ports_list == [server.port]


def test_file_outbound_manual_connect_failure_retries_and_releases_loan(
    manual_file_pair, monkeypatch
):
    server, _client, _recv_dir, tmp_path = manual_file_pair
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    src = tmp_path / "unreachable.bin"
    src.write_bytes(b"not reached")
    refusing = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    refusing.bind((server.host, 0))
    target = refusing.getsockname()
    attempts = []
    real_connect = socket.socket.connect

    def counted_connect(sock, address, *args, **kwargs):
        if address == target:
            attempts.append(address)
        return real_connect(sock, address, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", counted_connect)
    monkeypatch.setattr(connect_tcp_module.time, "sleep", lambda _seconds: None)
    client_port, loan = server._borrow_transfer_port()
    assert loan.port is not None
    assert borrowed[0][0] == client_port
    try:
        assert (
            server.file_transfer_mode(
                str(src), target[0], target[1], client_port
            )
            is False
        )
        assert len(attempts) >= 2
        assert loan.port == client_port
        assert server.all_allocated_ports_list == [server.port, client_port]
    finally:
        server._restore_transfer_binding(loan)
        loan.release()
        refusing.close()
    assert loan.port is None
    assert server.all_allocated_ports_list == [server.port]
    assert released == [client_port]


def test_file_receive_manual_single_file_uses_and_releases_listener_loan(
    manual_file_pair, monkeypatch
):
    server, client, _recv_dir, tmp_path = manual_file_pair
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    announcements = _record_server_transfer_port_announcements(server, monkeypatch)
    accepted = _record_server_accepts(monkeypatch, server)
    unrelated = server.palloc()
    src = tmp_path / "upload.bin"
    payload = b"manual receive payload\n" * 256
    src.write_bytes(payload)
    try:
        client.file_transfer_client_recv_client_start(f'/file "{src}"', None)
        received = Path(server.file_transfer_dir) / src.name
        assert wait_until(
            lambda: received.exists() and received.read_bytes() == payload,
            timeout=20,
        )
        assert wait_until(
            lambda: len(borrowed) == 1 and borrowed[0][1].port is None,
            timeout=15,
        )
        assert wait_until(
            lambda: server.all_allocated_ports_list == [server.port, unrelated],
            timeout=15,
        )
        listener_port = borrowed[0][0]
        assert server.min_port <= listener_port <= server.max_port
        assert wait_until(lambda: listener_port in released, timeout=5)
        assert listener_port in released
        assert all(server.min_port <= port <= server.max_port for port in released)
        assert _assert_receive_announcements(server, announcements, accepted) == [
            listener_port
        ]
        assert wait_until(lambda: not server.file_recv_progress, timeout=10)
    finally:
        if unrelated in server.all_allocated_ports_list:
            server.pfree(unrelated)
    assert server.all_allocated_ports_list == [server.port]


def test_file_receive_manual_bind_race_reborrows_and_announces_actual(
    manual_file_pair, monkeypatch
):
    server, client, _recv_dir, tmp_path = manual_file_pair
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    announcements = _record_server_transfer_port_announcements(server, monkeypatch)
    accepted = _record_server_accepts(monkeypatch, server)
    unrelated = server.palloc()
    thief = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    original_alloc = server.palloc
    loans = []

    def raced():
        port = original_alloc()
        if port and not loans:
            thief.bind((server.host, port))
            thief.listen(1)
        loans.append(port)
        return port

    monkeypatch.setattr(server, "palloc", raced)
    src = tmp_path / "conflict_upload.bin"
    payload = b"manual receive conflict replacement\n" * 128
    src.write_bytes(payload)
    try:
        client.file_transfer_client_recv_client_start(f'/file "{src}"', None)
        received = Path(server.file_transfer_dir) / src.name
        assert wait_until(
            lambda: received.exists() and received.read_bytes() == payload,
            timeout=20,
        )
        assert wait_until(lambda: len(loans) >= 2, timeout=10)
        assert wait_until(
            lambda: len(borrowed) == 1 and borrowed[0][1].port is None,
            timeout=15,
        )
        assert wait_until(
            lambda: server.all_allocated_ports_list == [server.port, unrelated],
            timeout=15,
        )
        assert loans[0] == borrowed[0][0]
        assert len(set(loans)) == len(loans)
        assert all(server.min_port <= port <= server.max_port for port in loans)
        assert wait_until(lambda: not server.file_recv_progress, timeout=10)
        assert wait_until(lambda: released == loans, timeout=5)
        assert released == loans
        assert _assert_receive_announcements(server, announcements, accepted) == [
            loans[-1]
        ]
        assert loans[0] not in [port for port, _fid in announcements]
    finally:
        thief.close()
        if unrelated in server.all_allocated_ports_list:
            server.pfree(unrelated)
    assert server.all_allocated_ports_list == [server.port]


@pytest.mark.parametrize("outcome", ["space-freed", "stop", "privilege"])
def test_file_receive_reborrow_waits_when_all_ports_are_busy(
    manual_file_pair, monkeypatch, outcome
):
    server, client, _recv_dir, tmp_path = manual_file_pair
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    announcements = _record_server_transfer_port_announcements(server, monkeypatch)
    accepted = _record_server_accepts(monkeypatch, server)
    waiting = _observe_loan_waits(server, monkeypatch)
    original_alloc = server.palloc
    loans = []
    blockers = []
    thief = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    pending = None
    try:
        def raced():
            port = original_alloc()
            if port and not loans:
                thief.bind((server.host, port))
                thief.listen(1)
                for candidate in range(
                    server.min_port, server.max_port + 1, server.port_add_step
                ):
                    if candidate in (server.port, port):
                        continue
                    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    blocker.bind((server.host, candidate))
                    blocker.listen(1)
                    blockers.append(blocker)
            loans.append(port)
            return port

        monkeypatch.setattr(server, "palloc", raced)
        src = tmp_path / "blocked_receive.bin"
        payload = b"blocked receive replacement\n" * 128
        src.write_bytes(payload)
        pending = background_call(
            client.file_transfer_client_recv_client_start,
            f'/file "{src}"',
            None,
        )
        assert waiting.wait(2.0)
        assert not pending.done()
        if outcome == "space-freed":
            blockers.pop().close()
            received = Path(server.file_transfer_dir) / src.name
            assert wait_until(
                lambda: received.exists() and received.read_bytes() == payload,
                timeout=20,
            )
            assert wait_until(lambda: len(loans) >= 2, timeout=10)
            assert wait_until(lambda: released == loans, timeout=5)
            assert all(server.min_port <= port <= server.max_port for port in released)
            assert _assert_receive_announcements(
                server, announcements, accepted
            ) == [loans[-1]]
            assert loans[0] not in [port for port, _fid in announcements]
        elif outcome == "stop":
            server.stop()
            assert not (Path(server.file_transfer_dir) / src.name).exists()
            assert released == [loans[0]]
            assert not Path(server.port_temp_info_path).exists()
        else:
            floor = server.max_port + 1
            monkeypatch.setattr(
                connect_tcp_module,
                "_first_unprivileged_port",
                lambda host: floor,
            )
            assert wait_until(
                lambda: released == [loans[0]] and server.file_recv_progress == {},
                timeout=5,
            )
            assert not (Path(server.file_transfer_dir) / src.name).exists()
            assert not server._stopped
            assert Path(server.port_temp_info_path).exists()
    finally:
        for blocker in blockers:
            blocker.close()
        thief.close()


def test_file_receive_manual_folder_uses_listener_loans(
    manual_file_pair, monkeypatch
):
    server, client, _recv_dir, tmp_path = manual_file_pair
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    announcements = _record_server_transfer_port_announcements(server, monkeypatch)
    accepted = _record_server_accepts(monkeypatch, server)
    folder = tmp_path / "data"
    (folder / "sub").mkdir(parents=True)
    (folder / "a.txt").write_text("hello")
    (folder / "sub" / "b.txt").write_text("world")
    received = Path(server.file_transfer_dir) / "data"
    client.folder_file_transfer_client_recv_client_start(
        f'/file_folder "{folder}"'
    )
    assert wait_until(
        lambda: (received / "a.txt").exists()
        and (received / "a.txt").read_text() == "hello"
        and (received / "sub" / "b.txt").exists()
        and (received / "sub" / "b.txt").read_text() == "world",
        timeout=20,
    )
    assert wait_until(
        lambda: len(borrowed) == 2
        and all(loan.port is None for _port, loan in borrowed),
        timeout=15,
    )
    assert wait_until(
        lambda: server.all_allocated_ports_list == [server.port],
        timeout=15,
    )
    announced = _assert_receive_announcements(server, announcements, accepted)
    assert len(announced) == 2
    expected_ports = sorted(port for port, _loan in borrowed)
    assert wait_until(lambda: not server.file_recv_progress, timeout=10)
    assert wait_until(lambda: sorted(released) == expected_ports, timeout=5)
    assert sorted(released) == expected_ports


def test_file_receive_manual_multiple_files_use_listener_loans(
    manual_file_pair, monkeypatch
):
    server, client, _recv_dir, tmp_path = manual_file_pair
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    announcements = _record_server_transfer_port_announcements(server, monkeypatch)
    accepted = _record_server_accepts(monkeypatch, server)
    first = tmp_path / "first.bin"
    second = tmp_path / "second.bin"
    first.write_bytes(b"first upload")
    second.write_bytes(b"second upload")
    received = Path(server.file_transfer_dir)
    client.multiple_file_transfer_client_recv_client_start(
        f'/multiple_file "{first}" "{second}"'
    )
    assert wait_until(
        lambda: (received / first.name).exists()
        and (received / first.name).read_bytes() == b"first upload"
        and (received / second.name).exists()
        and (received / second.name).read_bytes() == b"second upload",
        timeout=20,
    )
    assert wait_until(
        lambda: len(borrowed) == 2
        and all(loan.port is None for _port, loan in borrowed),
        timeout=15,
    )
    assert wait_until(
        lambda: server.all_allocated_ports_list == [server.port],
        timeout=15,
    )
    announced = _assert_receive_announcements(server, announcements, accepted)
    assert len(announced) == 2
    expected_ports = sorted(port for port, _loan in borrowed)
    assert wait_until(lambda: not server.file_recv_progress, timeout=10)
    assert wait_until(lambda: sorted(released) == expected_ports, timeout=5)
    assert sorted(released) == expected_ports


def test_file_receive_manual_resume_uses_listener_loan(
    manual_file_pair, monkeypatch
):
    server, client, _recv_dir, tmp_path = manual_file_pair
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    announcements = _record_server_transfer_port_announcements(server, monkeypatch)
    accepted = _record_server_accepts(monkeypatch, server)
    unrelated = server.palloc()
    src = tmp_path / "resume_upload.bin"
    payload = b"manual receive resume payload\n" * 256
    src.write_bytes(payload)
    halfway = len(payload) // 2
    received = Path(server.file_transfer_dir) / src.name
    received.write_bytes(payload[:halfway])
    fid = 204
    client_addr = client.client_socket.getsockname()
    server_control = server.clients[client_addr]["socket"]
    server.file_recv_progress[fid] = [
        halfway,
        len(payload),
        None,
        str(received),
        client_addr,
    ]
    upload_key = ((server.host, server.port), fid)
    client.file_upload_progress[upload_key] = [
        0,
        len(payload),
        None,
        str(src),
        (server.host, server.port),
    ]
    try:
        assert server._request_resumes(client_addr, control_socket=server_control) == 1
        assert wait_until(
            lambda: received.stat().st_size == len(payload)
            and received.read_bytes() == payload,
            timeout=20,
        )
        assert wait_until(lambda: fid not in server.file_recv_progress, timeout=10)
        assert wait_until(
            lambda: upload_key not in client.file_upload_progress, timeout=10
        )
        assert wait_until(
            lambda: len(borrowed) == 1
            and borrowed[0][1].port is None
            and server.all_allocated_ports_list == [server.port, unrelated],
            timeout=15,
        )
        listener_port = borrowed[0][0]
        assert server.min_port <= listener_port <= server.max_port
        assert wait_until(lambda: listener_port in released, timeout=5)
        assert listener_port in released
        assert _assert_receive_announcements(server, announcements, accepted) == [
            listener_port
        ]
    finally:
        if unrelated in server.all_allocated_ports_list:
            server.pfree(unrelated)
    assert server.all_allocated_ports_list == [server.port]


def test_file_receive_manual_public_key_push_uses_listener_loan(
    manual_crypto_pair, monkeypatch, tmp_path
):
    (
        server,
        _client_b,
        _recv_dir_b,
        _fixture_tmp_path,
        borrowed,
        released,
        push_results,
    ) = manual_crypto_pair
    borrowed.clear()
    released.clear()
    initial_pushes = len(push_results)
    announcements = _record_server_transfer_port_announcements(server, monkeypatch)
    accepted = _record_server_accepts(monkeypatch, server)
    client_c = None
    try:
        client_c, _recv_c = _make_file_client(
            server, tmp_path, "client_c", encrypt=True
        )
        assert client_c.connect()
        assert wait_until(lambda: len(push_results) > initial_pushes, timeout=20)
        assert wait_until(lambda: _crypto_push_idle(server), timeout=20)
        assert wait_until(
            lambda: server.all_allocated_ports_list == [server.port], timeout=20
        )
        announced = _assert_receive_announcements(server, announcements, accepted)
        assert len(announced) == 1
        expected_ports = sorted(port for port, _loan in borrowed)
        assert set(announced) <= set(expected_ports)
        assert wait_until(lambda: sorted(released) == expected_ports, timeout=5)
        assert sorted(released) == expected_ports
        assert all(loan.port is None for _port, loan in borrowed)
        assert True in push_results[initial_pushes:]
    finally:
        if client_c is not None:
            client_c.close()


def test_file_receive_manual_listener_loan_released_before_body_finishes(
    manual_file_pair, monkeypatch
):
    server, client, _recv_dir, tmp_path = manual_file_pair
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    announcements = _record_server_transfer_port_announcements(server, monkeypatch)
    accepted = _record_server_accepts(monkeypatch, server)
    body_waiting = threading.Event()
    release_body = threading.Event()
    real_notify = server._notify_file_received

    def blocking_notify(*args, **kwargs):
        body_waiting.set()
        assert release_body.wait(timeout=20)
        return real_notify(*args, **kwargs)

    monkeypatch.setattr(server, "_notify_file_received", blocking_notify)
    src = tmp_path / "body_handoff.bin"
    payload = b"body handoff payload\n" * 256
    src.write_bytes(payload)
    uploading = background_call(
        client.file_transfer_client_recv_client_start,
        f'/file "{src}"',
        None,
    )
    try:
        assert body_waiting.wait(timeout=20)
        assert not uploading.done()
        assert borrowed
        assert all(loan.port is None for _port, loan in borrowed)
        assert server.all_allocated_ports_list == [server.port]
        listener_port = borrowed[0][0]
        assert wait_until(lambda: listener_port in released, timeout=5)
        assert listener_port in released
        assert _assert_receive_announcements(server, announcements, accepted) == [
            listener_port
        ]
        received = Path(server.file_transfer_dir) / src.name
        assert received.exists() and received.read_bytes() == payload
    finally:
        release_body.set()
        uploading.result(timeout=20)
    assert wait_until(lambda: not server.file_recv_progress, timeout=10)
    assert server.all_allocated_ports_list == [server.port]


def test_file_outbound_low_level_fixed_port_keeps_os_fallback(
    manual_file_pair, monkeypatch
):
    server, client, recv_dir, tmp_path = manual_file_pair
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    src = tmp_path / "fixed_fallback.bin"
    payload = b"fixed-port fallback\n" * 64
    src.write_bytes(payload)
    server_port, _stamp = request_transfer_listener(
        server, client, f"/file {src} 0"
    )
    blocker = _loopback_listener()
    try:
        assert server.file_transfer_mode(
            str(src), server.host, server_port, blocker.getsockname()[1]
        ) is True
        received = recv_dir / src.name
        assert wait_until(
            lambda: received.exists() and received.read_bytes() == payload,
            timeout=15,
        )
        assert borrowed == []
        assert released == []
        assert server.all_allocated_ports_list == [server.port]
    finally:
        blocker.close()


def test_file_outbound_manual_stop_during_retry_releases_loan(
    manual_file_pair, monkeypatch
):
    server, _client, _recv_dir, tmp_path = manual_file_pair
    released = _observe_pfree(server, monkeypatch)
    src = tmp_path / "cancelled.bin"
    src.write_bytes(b"cancelled before transfer")
    refusing = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    refusing.bind((server.host, 0))
    target = refusing.getsockname()
    attempts = []
    real_connect = socket.socket.connect

    def stopping_connect(sock, address, *args, **kwargs):
        attempts.append(address)
        try:
            return real_connect(sock, address, *args, **kwargs)
        finally:
            if len(attempts) >= 2:
                server.stop()

    monkeypatch.setattr(socket.socket, "connect", stopping_connect)
    monkeypatch.setattr(connect_tcp_module.time, "sleep", lambda _seconds: None)
    client_port, loan = server._borrow_transfer_port()
    bind_attempts = []
    real_bind = socket.socket.bind

    def counted_bind(sock, address, *args, **kwargs):
        bind_attempts.append((address[1], server._stopped))
        return real_bind(sock, address, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "bind", counted_bind)
    try:
        assert (
            server.file_transfer_mode(
                str(src), target[0], target[1], client_port
            )
            is False
        )
        assert len(attempts) == 2
        assert len(bind_attempts) == 2
        assert [port for port, _was_stopped in bind_attempts] == [
            client_port,
            client_port,
        ]
        assert all(not was_stopped for _port, was_stopped in bind_attempts)
        assert loan.port is None
        assert server._stopped
        assert released == [client_port]
        assert server.all_allocated_ports_list == [server.port]
        assert not Path(server.port_temp_info_path).exists()
    finally:
        server._restore_transfer_binding(loan)
        loan.release()
        refusing.close()


def test_file_outbound_manual_bind_error_ends_operation(
    manual_file_pair, monkeypatch
):
    server, _client, _recv_dir, tmp_path = manual_file_pair
    released = _observe_pfree(server, monkeypatch)
    src = tmp_path / "bind_error.bin"
    src.write_bytes(b"not sent")
    refusing = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    refusing.bind((server.host, 0))
    target = refusing.getsockname()
    client_port, loan = server._borrow_transfer_port()

    def fail_bind(_sock, _host, _port):
        raise OSError(errno.EIO, "injected bind failure")

    monkeypatch.setattr(connect_tcp_module, "_try_manual_bind", fail_bind)
    try:
        assert (
            server.file_transfer_mode(
                str(src), target[0], target[1], client_port
            )
            is False
        )
        assert loan.port is None
        assert released == [client_port]
        assert server.all_allocated_ports_list == [server.port]
    finally:
        server._restore_transfer_binding(loan)
        loan.release()
        refusing.close()


def test_file_receive_manual_listener_start_failure_releases_loan(
    manual_file_pair, monkeypatch
):
    server, client, _recv_dir, _tmp_path = manual_file_pair
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    announcements = _record_server_transfer_port_announcements(server, monkeypatch)
    real_listen = socket.socket.listen

    def failing_listen(sock, *args, **kwargs):
        try:
            local = sock.getsockname()[1]
        except OSError:
            local = None
        if local is not None and server.min_port <= local <= server.max_port:
            raise OSError(errno.EADDRINUSE, "injected listen failure")
        return real_listen(sock, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "listen", failing_listen)
    future = _start_direct_receive(
        server, client, '/file "listener_failure.bin" 8100'
    )
    future.result(timeout=5)
    assert announcements == []
    assert len(borrowed) == 1
    port, loan = borrowed[0]
    assert loan.port is None
    assert released == [port]
    assert server.all_allocated_ports_list == [server.port]
    assert server._receive_transfers == {}
    _assert_port_rebindable(server, port)


def test_file_receive_manual_invalid_request_releases_loan(
    manual_file_pair, monkeypatch
):
    server, client, _recv_dir, _tmp_path = manual_file_pair
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    announcements = _record_server_transfer_port_announcements(server, monkeypatch)
    future = _start_direct_receive(
        server, client, '/file "invalid_request.bin"'
    )
    future.result(timeout=5)
    assert announcements == []
    assert len(borrowed) == 1
    port, loan = borrowed[0]
    assert loan.port is None
    assert released == [port]
    assert server.all_allocated_ports_list == [server.port]
    assert server._receive_transfers == {}
    _assert_port_rebindable(server, port)


def test_low_level_receive_propagates_fixed_address_error(make_server, monkeypatch):
    server = make_server(35509)
    real_socket = socket.socket
    created = []
    announcements = []
    closed = []

    class TrackingSocket(real_socket):
        def close(self):
            closed.append(self)
            return super().close()

    def tracking_socket(*args, **kwargs):
        sock = TrackingSocket(*args, **kwargs)
        created.append(sock)
        return sock

    monkeypatch.setattr(connect_tcp_module.socket, "socket", tracking_socket)
    monkeypatch.setattr(
        server, "send_message", lambda *args, **kwargs: announcements.append(args) or True
    )
    with pytest.raises(OSError) as excinfo:
        server.file_transfer_mode_recv(
            "192.0.2.123",
            39009,
            object(),
            "127.0.0.1:1",
            None,
            None,
            '/file "address_error.bin" 0',
        )
    assert excinfo.value.errno == errno.EADDRNOTAVAIL
    assert created and created[0] in closed
    assert announcements == []


def test_low_level_receive_propagates_os_port_bind_error(make_server, monkeypatch):
    server = make_server(35509)
    real_socket = socket.socket
    created = []
    closed = []
    announcements = []

    def failing_bind(sock, *args, **kwargs):
        raise OSError(errno.EIO, "injected EIO")

    class TrackingSocket(real_socket):
        def close(self):
            closed.append(self)
            return super().close()

    def tracking_socket(*args, **kwargs):
        sock = TrackingSocket(*args, **kwargs)
        created.append(sock)
        return sock

    monkeypatch.setattr(real_socket, "bind", failing_bind)
    monkeypatch.setattr(connect_tcp_module.socket, "socket", tracking_socket)
    monkeypatch.setattr(
        server, "send_message", lambda *args, **kwargs: announcements.append(args) or True
    )
    with pytest.raises(OSError) as excinfo:
        server.file_transfer_mode_recv(
            server.host,
            0,
            object(),
            "127.0.0.1:1",
            None,
            None,
            '/file "bind_error.bin" 0',
        )
    assert excinfo.value.errno == errno.EIO
    assert created and created[0] in closed
    assert announcements == []


def test_low_level_receive_fixed_conflict_keeps_fallback(make_server, monkeypatch):
    server = make_server(35509)
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind((server.host, 0))
    blocker.listen(1)
    blocked_port = blocker.getsockname()[1]
    used_ports = []
    listeners = []
    announcements = []

    def failing_listen(sock, *args, **kwargs):
        used_ports.append(sock.getsockname()[1])
        listeners.append(sock)
        raise OSError(errno.EIO, "listen after fallback")

    try:
        monkeypatch.setattr(socket.socket, "listen", failing_listen)
        monkeypatch.setattr(server, "_crypto_transfer_stamp", lambda *args, **kwargs: "plain")
        monkeypatch.setattr(
            server,
            "send_message",
            lambda *args, **kwargs: announcements.append(args) or True,
        )
        with pytest.raises(OSError) as excinfo:
            server.file_transfer_mode_recv(
                server.host,
                blocked_port,
                object(),
                "127.0.0.1:1",
                None,
                None,
                '/file "fallback.bin" 0',
            )
        assert excinfo.value.errno == errno.EIO
        assert used_ports and used_ports[0] != blocked_port
        assert used_ports[0] > 0
        assert listeners[0].fileno() == -1
        assert announcements == []
    finally:
        blocker.close()


@pytest.mark.parametrize("announcement_failure", ["false", "exception"])
def test_file_receive_manual_announcement_failure_releases_loan(
    manual_file_pair, monkeypatch, announcement_failure
):
    server, client, _recv_dir, _tmp_path = manual_file_pair
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    attempts = []
    real_send = server.send_message

    def failing_send(target, message, *args, **kwargs):
        if isinstance(message, str) and message.startswith(
            "/server_file_transfer_port "
        ):
            attempts.append(message)
            if announcement_failure == "exception":
                raise ConnectionError("injected announcement failure")
            return False
        return real_send(target, message, *args, **kwargs)

    monkeypatch.setattr(server, "send_message", failing_send)
    future = _start_direct_receive(
        server, client, '/file "announcement_failure.bin" 8102'
    )
    future.result(timeout=5)
    assert len(attempts) == 1
    assert len(borrowed) == 1
    port, loan = borrowed[0]
    assert loan.port is None
    assert released == [port]
    assert server.all_allocated_ports_list == [server.port]
    assert server._receive_transfers == {}
    _assert_port_rebindable(server, port)


def test_file_receive_manual_accept_abort_releases_loan(
    manual_file_pair, monkeypatch
):
    server, client, _recv_dir, _tmp_path = manual_file_pair
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    announcements = _record_server_transfer_port_announcements(server, monkeypatch)
    real_accept = socket.socket.accept

    def aborting_accept(sock, *args, **kwargs):
        try:
            local = sock.getsockname()[1]
        except OSError:
            local = None
        if local is not None and server.min_port <= local <= server.max_port:
            raise ConnectionAbortedError("injected accept abort")
        return real_accept(sock, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "accept", aborting_accept)
    future = _start_direct_receive(
        server, client, '/file "accept_abort.bin" 8104'
    )
    future.result(timeout=5)
    assert len(announcements) == 1
    announced_port, _fid = announcements[0]
    assert len(borrowed) == 1
    port, loan = borrowed[0]
    assert port == announced_port
    assert loan.port is None
    assert port in released
    assert server.all_allocated_ports_list == [server.port]
    assert server._receive_transfers == {}
    _assert_port_rebindable(server, port)


def test_file_receive_manual_handoff_failure_releases_listener_and_record(
    manual_file_pair, monkeypatch
):
    server, client, _recv_dir, _tmp_path = manual_file_pair
    borrowed = _observe_transfer_borrows(server, monkeypatch)
    released = _observe_pfree(server, monkeypatch)
    announcements = _record_server_transfer_port_announcements(server, monkeypatch)
    future = _start_direct_receive(
        server, client, '/file "handoff_failure.bin" 8106'
    )
    assert wait_until(lambda: announcements, timeout=5)
    listener_port = announcements[0][0]
    real_start = threading.Thread.start
    body_start_failed = threading.Event()

    def failing_start(thread):
        target = getattr(thread, "_target", None)
        if getattr(target, "__name__", None) == "file_transfer_client_recv":
            body_start_failed.set()
            raise RuntimeError("injected body handoff failure")
        return real_start(thread)

    monkeypatch.setattr(threading.Thread, "start", failing_start)
    raw = socket.create_connection((server.host, listener_port), timeout=5)
    try:
        assert body_start_failed.wait(timeout=5)
        future.result(timeout=5)
    finally:
        raw.close()
    assert len(borrowed) == 1
    port, loan = borrowed[0]
    assert port == listener_port
    assert loan.port is None
    assert released == [port]
    assert server.all_allocated_ports_list == [server.port]
    assert server._receive_transfers == {}
    assert not server.file_recv_progress


def test_forward_relay_manual_first_uses_and_releases_upstream_listener_loan(
    manual_forward_server, monkeypatch
):
    server, tmp_path = manual_forward_server
    target = forwarder = None
    try:
        target, target_recv = _connected_file_client(
            server, tmp_path, "forward_target"
        )
        forwarder, _ = _connected_file_client(
            server, tmp_path, "forward_source"
        )
        borrowed = _observe_transfer_borrows(server, monkeypatch)
        released = _observe_pfree(server, monkeypatch)
        announcements = _record_server_transfer_port_announcements(server, monkeypatch)
        accepted = _record_server_accepts(monkeypatch, server)
        src = tmp_path / "forward_payload.bin"
        payload = b"manual forward payload\n" * 256
        src.write_bytes(payload)
        target_addr = target.client_socket.getsockname()
        cmd = '/forward_file "{}" "({}, {})"'.format(
            src, repr(target_addr[0]), target_addr[1]
        )
        forwarder.forward_file_console(cmd)
        received = target_recv / src.name
        assert wait_until(
            lambda: received.exists() and received.read_bytes() == payload,
            timeout=20,
        )
        assert wait_until(
            lambda: len(borrowed) == 1 and borrowed[0][1].port is None,
            timeout=15,
        )
        assert wait_until(
            lambda: server.all_allocated_ports_list == [server.port],
            timeout=15,
        )
        listener_port = borrowed[0][0]
        assert server.min_port <= listener_port <= server.max_port
        assert wait_until(lambda: listener_port in released, timeout=5)
        assert listener_port in released
        assert _assert_receive_announcements(
            server, announcements, accepted
        ) == [listener_port]
        assert wait_until(lambda: not server._forward_relays, timeout=15)
    finally:
        if forwarder is not None:
            forwarder.close()
        if target is not None:
            target.close()


def test_receive_announcement_assertion_matches_exact_server_accepts():
    class _Range:
        min_port = 35506
        max_port = 35513

    server = _Range()
    announcements = [(35511, 7)]
    assert _assert_receive_announcements(
        server,
        announcements,
        [(35511, 1, True), (35511, 2, False), (35512, 3, False)],
    ) == [35511]
    for accepted in (
        [(35511, 1, True), (35511, 2, True)],
        [(35511, 1, True), (35512, 2, True)],
        [(35511, 1, False), (35512, 2, True)],
        [(35511, 1, False)],
        [],
    ):
        with pytest.raises(AssertionError):
            _assert_receive_announcements(server, announcements, accepted)


@pytest.mark.parametrize("outcome", ["space-freed", "stop", "privilege"])
def test_forward_relay_reborrow_waits_when_all_ports_are_busy(
    manual_forward_server, monkeypatch, outcome
):
    server, tmp_path = manual_forward_server
    target = forwarder = thief = None
    pending = None
    try:
        target, target_recv = _connected_file_client(
            server, tmp_path, "blocked_forward_target"
        )
        forwarder, _ = _connected_file_client(
            server, tmp_path, "blocked_forward_source"
        )
        borrowed = _observe_transfer_borrows(server, monkeypatch)
        released = _observe_pfree(server, monkeypatch)
        announcements = _record_server_transfer_port_announcements(server, monkeypatch)
        accepted = _record_server_accepts(monkeypatch, server)
        waiting = _observe_loan_waits(server, monkeypatch)
        original_alloc = server.palloc
        loans = []
        blockers = []
        thief = socket.socket(socket.AF_INET, socket.SOCK_STREAM)

        def raced():
            port = original_alloc()
            if port and not loans:
                thief.bind((server.host, port))
                thief.listen(1)
                for candidate in range(
                    server.min_port, server.max_port + 1, server.port_add_step
                ):
                    if candidate in (server.port, port):
                        continue
                    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    blocker.bind((server.host, candidate))
                    blocker.listen(1)
                    blockers.append(blocker)
            loans.append(port)
            return port

        monkeypatch.setattr(server, "palloc", raced)
        src = tmp_path / "blocked_forward.bin"
        payload = b"blocked forward replacement\n" * 256
        src.write_bytes(payload)
        target_addr = target.client_socket.getsockname()
        command = '/forward_file "{}" "({}, {})"'.format(
            src, repr(target_addr[0]), target_addr[1]
        )
        pending = background_call(forwarder.forward_file_console, command)
        assert waiting.wait(2.0)
        received = target_recv / src.name
        if outcome == "space-freed":
            blockers.pop().close()
            assert wait_until(
                lambda: received.exists() and received.read_bytes() == payload,
                timeout=20,
            )
            assert wait_until(lambda: len(loans) >= 2, timeout=10)
            assert wait_until(lambda: not server._forward_relays, timeout=15)
            assert wait_until(lambda: released == loans, timeout=5)
            assert all(server.min_port <= port <= server.max_port for port in released)
            assert _assert_receive_announcements(
                server, announcements, accepted
            ) == [loans[-1]]
            assert loans[0] not in [port for port, _fid in announcements]
        elif outcome == "stop":
            server.stop()
            assert not received.exists()
            assert released == [loans[0]]
            assert not Path(server.port_temp_info_path).exists()
        else:
            floor = server.max_port + 1
            monkeypatch.setattr(
                connect_tcp_module,
                "_first_unprivileged_port",
                lambda host: floor,
            )
            assert wait_until(
                lambda: released == [loans[0]] and not server._forward_relays,
                timeout=5,
            )
            assert not received.exists()
            assert not server._stopped
            assert Path(server.port_temp_info_path).exists()
    finally:
        if pending is not None and not pending.done():
            try:
                pending.result(timeout=2.0)
            except Exception:
                pass
        if thief is not None:
            thief.close()
        if forwarder is not None:
            forwarder.close()
        if target is not None:
            target.close()


def test_forward_relay_manual_upload_not_connected_releases_listener(
    manual_forward_server, monkeypatch
):
    server, tmp_path = manual_forward_server
    target = forwarder = None
    uploader_waiting = threading.Event()
    release_uploader = threading.Event()
    upload = None
    try:
        target, target_recv = _connected_file_client(
            server, tmp_path, "idle_forward_target"
        )
        forwarder, _ = _connected_file_client(
            server, tmp_path, "idle_forward_source"
        )
        borrowed = _observe_transfer_borrows(server, monkeypatch)
        released = _observe_pfree(server, monkeypatch)
        announcements = _record_server_transfer_port_announcements(server, monkeypatch)

        def blocking_upload(*args, **kwargs):
            uploader_waiting.set()
            assert release_uploader.wait(timeout=20)
            return False

        monkeypatch.setattr(forwarder, "file_transfer_mode", blocking_upload)
        src = tmp_path / "forward_not_connected.bin"
        src.write_bytes(b"never connected\n" * 128)
        target_addr = target.client_socket.getsockname()
        cmd = '/forward_file "{}" "({}, {})"'.format(
            src, repr(target_addr[0]), target_addr[1]
        )
        upload = background_call(forwarder.forward_file_console, cmd)
        assert wait_until(lambda: announcements, timeout=10)
        assert uploader_waiting.wait(timeout=10)
        assert wait_until(lambda: len(borrowed) == 1, timeout=10)
        listener_port = borrowed[0][0]
        assert announcements[0][0] == listener_port
        forwarder.close()
        release_uploader.set()
        assert wait_until(
            lambda: borrowed[0][1].port is None,
            timeout=15,
        )
        assert wait_until(
            lambda: server.all_allocated_ports_list == [server.port],
            timeout=15,
        )
        assert wait_until(lambda: listener_port in released, timeout=5)
        assert listener_port in released
        assert wait_until(lambda: not server._forward_relays, timeout=15)
        assert not (target_recv / src.name).exists()
    finally:
        release_uploader.set()
        if forwarder is not None:
            forwarder.close()
        if upload is not None:
            try:
                upload.result(timeout=10)
            except Exception:
                pass
        if target is not None:
            target.close()


def test_forward_relay_manual_one_to_many_skips_departed_target(
    manual_forward_server, monkeypatch
):
    server, tmp_path = manual_forward_server
    target_a = target_b = departed = forwarder = None
    try:
        target_a, recv_a = _connected_file_client(
            server, tmp_path, "forward_target_a"
        )
        target_b, recv_b = _connected_file_client(
            server, tmp_path, "forward_target_b"
        )
        departed, departed_recv = _connected_file_client(
            server, tmp_path, "forward_departed"
        )
        forwarder, _ = _connected_file_client(
            server, tmp_path, "forward_source_many"
        )
        departed_addr = departed.client_socket.getsockname()
        departed.close()
        departed = None
        assert wait_until(
            lambda: departed_addr not in server.clients, timeout=5
        )
        borrowed = _observe_transfer_borrows(server, monkeypatch)
        released = _observe_pfree(server, monkeypatch)
        announcements = _record_server_transfer_port_announcements(server, monkeypatch)
        accepted = _record_server_accepts(monkeypatch, server)
        src = tmp_path / "forward_many.bin"
        payload = b"manual forward fanout\n" * 512
        src.write_bytes(payload)
        target_a_addr = target_a.client_socket.getsockname()
        target_b_addr = target_b.client_socket.getsockname()
        cmd = '/forward_file "{}" "({}, {})" "({}, {})" "({}, {})"'.format(
            src,
            repr(target_a_addr[0]),
            target_a_addr[1],
            repr(target_b_addr[0]),
            target_b_addr[1],
            repr(departed_addr[0]),
            departed_addr[1],
        )
        forwarder.forward_file_console(cmd)
        for received in (recv_a / src.name, recv_b / src.name):
            assert wait_until(
                lambda received=received: received.exists()
                and received.read_bytes() == payload,
                timeout=20,
            )
        assert not (departed_recv / src.name).exists()
        assert wait_until(
            lambda: len(borrowed) == 1 and borrowed[0][1].port is None,
            timeout=15,
        )
        assert wait_until(
            lambda: server.all_allocated_ports_list == [server.port],
            timeout=15,
        )
        listener_port = borrowed[0][0]
        assert wait_until(lambda: listener_port in released, timeout=5)
        assert listener_port in released
        assert _assert_receive_announcements(
            server, announcements, accepted
        ) == [listener_port]
        assert wait_until(lambda: not server._forward_relays, timeout=15)
    finally:
        for client in (forwarder, departed, target_b, target_a):
            if client is not None:
                client.close()


def test_forward_relay_manual_concurrent_relays_hold_distinct_listeners(
    manual_forward_server, monkeypatch
):
    server, tmp_path = manual_forward_server
    clients = []
    try:
        target_a, recv_a = _connected_file_client(
            server, tmp_path, "concurrent_target_a"
        )
        clients.append(target_a)
        target_b, recv_b = _connected_file_client(
            server, tmp_path, "concurrent_target_b"
        )
        clients.append(target_b)
        forwarder_a, _ = _connected_file_client(
            server, tmp_path, "concurrent_source_a"
        )
        clients.append(forwarder_a)
        forwarder_b, _ = _connected_file_client(
            server, tmp_path, "concurrent_source_b"
        )
        clients.append(forwarder_b)
        borrowed = _observe_transfer_borrows(server, monkeypatch)
        released = _observe_pfree(server, monkeypatch)
        announcements = _record_server_transfer_port_announcements(server, monkeypatch)
        accepted = _record_server_accepts(monkeypatch, server)
        src_a = tmp_path / "concurrent_a.bin"
        src_b = tmp_path / "concurrent_b.bin"
        payload_a = b"concurrent forward a\n" * 512
        payload_b = b"concurrent forward b\n" * 512
        src_a.write_bytes(payload_a)
        src_b.write_bytes(payload_b)
        target_a_addr = target_a.client_socket.getsockname()
        target_b_addr = target_b.client_socket.getsockname()
        cmd_a = '/forward_file "{}" "({}, {})"'.format(
            src_a, repr(target_a_addr[0]), target_a_addr[1]
        )
        cmd_b = '/forward_file "{}" "({}, {})"'.format(
            src_b, repr(target_b_addr[0]), target_b_addr[1]
        )
        upload_a = background_call(forwarder_a.forward_file_console, cmd_a)
        upload_b = background_call(forwarder_b.forward_file_console, cmd_b)
        upload_a.result(timeout=30)
        upload_b.result(timeout=30)
        for received, payload in (
            (recv_a / src_a.name, payload_a),
            (recv_b / src_b.name, payload_b),
        ):
            assert wait_until(
                lambda received=received, payload=payload: received.exists()
                and received.read_bytes() == payload,
                timeout=20,
            )
        assert wait_until(
            lambda: len(borrowed) == 2
            and all(loan.port is None for _port, loan in borrowed),
            timeout=15,
        )
        assert wait_until(
            lambda: server.all_allocated_ports_list == [server.port],
            timeout=15,
        )
        announced = _assert_receive_announcements(
            server, announcements, accepted
        )
        assert len(announced) == 2
        assert len(set(announced)) == 2
        expected_ports = sorted(port for port, _loan in borrowed)
        assert set(announced) == set(expected_ports)
        assert wait_until(lambda: sorted(released) == expected_ports, timeout=5)
        assert sorted(released) == expected_ports
        assert wait_until(lambda: not server._forward_relays, timeout=15)
    finally:
        for client in clients:
            client.close()


def test_forward_relay_manual_replay_uses_and_releases_listener_loan(
    manual_forward_server, monkeypatch
):
    server, tmp_path = manual_forward_server
    target = forwarder = None
    try:
        target, target_recv = _connected_file_client(
            server, tmp_path, "resume_forward_target"
        )
        forwarder, _ = _connected_file_client(
            server, tmp_path, "resume_forward_source"
        )
        borrowed = _observe_transfer_borrows(server, monkeypatch)
        released = _observe_pfree(server, monkeypatch)
        announcements = _record_server_transfer_port_announcements(server, monkeypatch)
        accepted = _record_server_accepts(monkeypatch, server)
        src = tmp_path / "forward_resume.bin"
        payload = b"manual forward resume\n" * 2048
        src.write_bytes(payload)
        target_addr = target.client_socket.getsockname()
        forwarder_addr = forwarder.client_socket.getsockname()
        fid = 302
        tfid = 304
        partial = target_recv / src.name
        partial.write_bytes(payload[:2048])
        target.file_recv_progress[tfid] = [
            2048,
            len(payload),
            None,
            str(partial),
            forwarder_addr,
        ]
        upload_key = ((forwarder.host, forwarder.port), fid)
        forwarder.file_upload_progress[upload_key] = [
            0,
            len(payload),
            None,
            str(src),
            target_addr,
        ]
        assert server._register_fid_route(
            fid, forwarder_addr, {target_addr: tfid}
        ) is not None
        assert target._request_resumes() == 1
        assert wait_until(
            lambda: partial.stat().st_size == len(payload)
            and partial.read_bytes() == payload,
            timeout=25,
        )
        assert wait_until(lambda: tfid not in target.file_recv_progress, timeout=10)
        assert wait_until(
            lambda: upload_key not in forwarder.file_upload_progress, timeout=10
        )
        assert wait_until(
            lambda: len(borrowed) == 1 and borrowed[0][1].port is None,
            timeout=15,
        )
        assert wait_until(
            lambda: server.all_allocated_ports_list == [server.port],
            timeout=15,
        )
        listener_port = borrowed[0][0]
        assert wait_until(lambda: listener_port in released, timeout=5)
        assert listener_port in released
        assert _assert_receive_announcements(
            server, announcements, accepted
        ) == [listener_port]
        assert wait_until(lambda: not server._forward_relays, timeout=15)
    finally:
        if forwarder is not None:
            forwarder.close()
        if target is not None:
            target.close()


def test_forward_relay_manual_fixed_allocator_falls_back_and_returns_original(
    manual_forward_server, monkeypatch
):
    server, tmp_path = manual_forward_server
    target = forwarder = blocker = None
    try:
        target, target_recv = _connected_file_client(
            server, tmp_path, "fixed_forward_target"
        )
        forwarder, _ = _connected_file_client(
            server, tmp_path, "fixed_forward_source"
        )
        borrowed = _observe_transfer_borrows(server, monkeypatch)
        released = _observe_pfree(server, monkeypatch)
        announcements = _record_server_transfer_port_announcements(server, monkeypatch)
        accepted = _record_server_accepts(monkeypatch, server)
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.bind((server.host, 0))
        blocker.listen(1)
        fixed_port = blocker.getsockname()[1]
        monkeypatch.setattr(server, "palloc", lambda: fixed_port)
        src = tmp_path / "fixed_forward.bin"
        payload = b"fixed allocator forward\n" * 256
        src.write_bytes(payload)
        target_addr = target.client_socket.getsockname()
        cmd = '/forward_file "{}" "({}, {})"'.format(
            src, repr(target_addr[0]), target_addr[1]
        )
        forwarder.forward_file_console(cmd)
        received = target_recv / src.name
        assert wait_until(
            lambda: received.exists() and received.read_bytes() == payload,
            timeout=20,
        )
        assert wait_until(lambda: len(borrowed) == 1, timeout=15)
        borrowed_port, loan = borrowed[0]
        assert borrowed_port == fixed_port
        assert loan.port is None
        assert wait_until(lambda: released == [fixed_port], timeout=15)
        assert released == [fixed_port]
        assert server.all_allocated_ports_list == [server.port]
        assert len(announcements) == 1
        actual_port, _fid = announcements[0]
        assert actual_port != fixed_port
        assert actual_port in {
            local
            for local, _peer, is_server in accepted
            if is_server and local is not None
        }
        assert wait_until(lambda: not server._forward_relays, timeout=15)
    finally:
        if forwarder is not None:
            forwarder.close()
        if target is not None:
            target.close()
        if blocker is not None:
            blocker.close()


def test_forward_relay_manual_bind_race_reborrows_actual_upstream_port(
    manual_forward_server, monkeypatch
):
    server, tmp_path = manual_forward_server
    target = forwarder = thief = None
    try:
        target, target_recv = _connected_file_client(
            server, tmp_path, "raced_forward_target"
        )
        forwarder, _ = _connected_file_client(
            server, tmp_path, "raced_forward_source"
        )
        borrowed = _observe_transfer_borrows(server, monkeypatch)
        released = _observe_pfree(server, monkeypatch)
        announcements = _record_server_transfer_port_announcements(server, monkeypatch)
        accepted = _record_server_accepts(monkeypatch, server)
        unrelated = server.palloc()
        thief = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        original_alloc = server.palloc
        loans = []

        def raced():
            port = original_alloc()
            if port and not loans:
                thief.bind((server.host, port))
                thief.listen(1)
            loans.append(port)
            return port

        monkeypatch.setattr(server, "palloc", raced)
        src = tmp_path / "raced_forward.bin"
        payload = b"manual forward bind race\n" * 256
        src.write_bytes(payload)
        target_addr = target.client_socket.getsockname()
        cmd = '/forward_file "{}" "({}, {})"'.format(
            src, repr(target_addr[0]), target_addr[1]
        )
        forwarder.forward_file_console(cmd)
        received = target_recv / src.name
        assert wait_until(
            lambda: received.exists() and received.read_bytes() == payload,
            timeout=20,
        )
        assert wait_until(lambda: len(loans) >= 2, timeout=15)
        assert wait_until(
            lambda: len(borrowed) == 1 and borrowed[0][1].port is None,
            timeout=15,
        )
        assert wait_until(
            lambda: server.all_allocated_ports_list == [server.port, unrelated],
            timeout=15,
        )
        assert loans[0] == borrowed[0][0]
        assert len(set(loans)) == len(loans)
        assert all(server.min_port <= port <= server.max_port for port in loans)
        assert wait_until(lambda: not server._forward_relays, timeout=15)
        assert wait_until(lambda: released == loans, timeout=5)
        assert released == loans
        assert _assert_receive_announcements(
            server, announcements, accepted
        ) == [loans[-1]]
        assert loans[0] not in [port for port, _fid in announcements]
        assert loans[-1] in {
            local
            for local, _peer, is_server in accepted
            if is_server and local is not None
        }
    finally:
        if thief is not None:
            thief.close()
        if unrelated in server.all_allocated_ports_list:
            server.pfree(unrelated)
        if forwarder is not None:
            forwarder.close()
        if target is not None:
            target.close()
