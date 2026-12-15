"""Integration tests for Server manual port registration and binding."""

import ast
import socket
import threading
import time
from pathlib import Path

import pytest
from helpers import background_call, free_port, server_ready, wait_until

from PyFlow.network_api import connect_tcp as connect_tcp_module
from PyFlow.network_api.connect_tcp import TCP_Server_Base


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
    server = make_server(35509)
    held = [server.palloc() for _ in range(7)]
    assert held == [35511, 35512, 35513, 35510, 35508, 35507, 35506]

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
        for released in (35512, 35507, 35510):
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
        assert results == [35512, 35507, 35510]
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
        server, "file_transfer_mode", lambda *args, **kwargs: calls.append(("transfer", args[3]))
    )
    monkeypatch.setattr(server, "pfree", lambda value: calls.append(("pfree", value)))
    assert server._crypto_push_pub_to_client(object(), ("127.0.0.1", 50000)) is True
    assert calls == [("transfer", port), ("pfree", port)]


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


def _resume_server(make_server, monkeypatch):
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


def test_stop_wakes_port_waiters(make_server, monkeypatch):
    server = make_server(35509)
    loans = [server.palloc() for _ in range(7)]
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
    server = make_server(800, max_clients=1, port_range_num=2)
    _assert_registration(server, 1021, 1019, 1024)
    assert [row["port"] for row in _rows(server)] == [1021]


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
        _assert_registration(waiting, 1021, 1019, 1024)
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
        connect_tcp_module, "_first_unprivileged_port", lambda host: desired + 3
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
