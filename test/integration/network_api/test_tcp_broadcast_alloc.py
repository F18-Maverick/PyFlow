"""Integration tests for TCP broadcast and public port allocation."""

import ast
import errno
import json
import os
import socket
import threading
import time
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from helpers import background_call, free_port

from PyFlow.network_api import connect_tcp
from PyFlow.network_api.connect_tcp import TCP_Server_Base


def _server():
    return TCP_Server_Base(
        host="127.0.0.1",
        port=free_port(),
        is_extend_command=True,
        is_input_command_in_console=False,
    )


@pytest.fixture
def server():
    s = _server()
    yield s
    try:
        s.stop()
    except Exception:
        pass


# ---- broadcast --------------------------------------------------------------


def test_broadcast_sends_to_all_clients(server, monkeypatch):
    c1, c2 = MagicMock(), MagicMock()
    server.running = True
    server.clients = {
        ("127.0.0.1", 1): {"socket": c1, "address": ("127.0.0.1", 1)},
        ("127.0.0.1", 2): {"socket": c2, "address": ("127.0.0.1", 2)},
    }
    server.broadcast("hello all")
    c1.sendall.assert_called_once()
    c2.sendall.assert_called_once()
    assert b"hello all" in c1.sendall.call_args.args[0]


def test_broadcast_excludes_client(server):
    c1, c2 = MagicMock(), MagicMock()
    server.running = True
    server.clients = {
        ("127.0.0.1", 1): {"socket": c1, "address": ("127.0.0.1", 1)},
        ("127.0.0.1", 2): {"socket": c2, "address": ("127.0.0.1", 2)},
    }
    server.broadcast("msg", exclude_client=("127.0.0.1", 2))
    c1.sendall.assert_called_once()
    c2.sendall.assert_not_called()


def test_broadcast_removes_disconnected_clients(server):
    """send_message re-raises socket errors, so broadcast drops a dead
    peer from the client registry and closes its socket.
    """
    dead = MagicMock()
    dead.sendall.side_effect = OSError("broken pipe")
    alive = MagicMock()
    server.running = True
    server.clients = {
        ("127.0.0.1", 1): {"socket": dead, "address": ("127.0.0.1", 1)},
        ("127.0.0.1", 2): {"socket": alive, "address": ("127.0.0.1", 2)},
    }
    server.broadcast("msg")
    assert ("127.0.0.1", 1) not in server.clients  # dead peer dropped
    assert ("127.0.0.1", 2) in server.clients
    dead.close.assert_called_once()


def test_broadcast_listener_can_rebroadcast_without_holding_client_lock():
    """A send listener may call broadcast(); the client lock must be released."""
    server = _server()
    client_socket = MagicMock()
    client_socket.getpeername.return_value = ("127.0.0.1", 1)
    server.running = True
    server.clients = {
        ("127.0.0.1", 1): {"socket": client_socket, "address": ("127.0.0.1", 1)}
    }
    lock_states = []

    def listener(target, message):
        lock_states.append(server.client_lock.locked())
        if message == "trigger":
            server.broadcast("reply")  # would deadlock if the lock were held

    server.add_send_message_listener(listener)
    worker = threading.Thread(target=lambda: server.broadcast("trigger"), daemon=True)
    worker.start()
    worker.join(2.0)
    try:
        assert not worker.is_alive(), "broadcast deadlocked while a listener rebroadcast"
        assert lock_states and not any(lock_states)
    finally:
        if not worker.is_alive():
            server.stop()


# ---- send_msg_to_specific_client --------------------------------------------


def test_send_msg_to_specific_client(server, monkeypatch):
    c1 = MagicMock()
    server.running = True
    # parameters are quoted, the (ip, port) tuple comes last:
    #   /send_msg "<message>" "(ip, port)"
    server.clients = {("127.0.0.1", 52162): {"socket": c1, "address": ("127.0.0.1", 52162)}}
    sent = []
    monkeypatch.setattr(server, "send_message", lambda sock, msg: sent.append((sock, msg)))
    server.send_msg_to_specific_client('/send_msg "111" "(\'127.0.0.1\', 52162)"')
    assert sent == [(c1, "111")]


def test_send_msg_to_specific_client_unknown_target(server, monkeypatch, capsys):
    server.running = True
    sent = []
    c2 = MagicMock()
    server.clients = {("127.0.0.1", 52162): {"socket": c2, "address": ("127.0.0.1", 52162)}}
    monkeypatch.setattr(server, "send_message", lambda sock, msg: sent.append((sock, msg)))
    server.send_msg_to_specific_client('/send_msg "111" "(\'127.0.0.1\', 9999)"')
    assert sent == []
    assert "not found" in capsys.readouterr().out


def test_send_msg_to_specific_client_multiple_messages(server, monkeypatch):
    """Multiple messages before the tuple are all delivered."""
    c1 = MagicMock()
    server.running = True
    server.clients = {("127.0.0.1", 52162): {"socket": c1, "address": ("127.0.0.1", 52162)}}
    sent = []
    monkeypatch.setattr(server, "send_message", lambda sock, msg: sent.append((sock, msg)))
    server.send_msg_to_specific_client(
        '/send_msg "hello" "there" "(\'127.0.0.1\', 52162)"'
    )
    assert sent == [(c1, "hello"), (c1, "there")]


def test_send_msg_to_specific_client_string_ip_rejected(server, monkeypatch, capsys):
    """An unquoted (ip, port) tuple is split by shlex and cannot be
    parsed: the helper falls into its error branch."""
    server.running = True
    server.clients = {("127.0.0.1", 1): MagicMock()}
    server.send_msg_to_specific_client("/send_msg (127.0.0.1,1) hello")
    assert "not a valid client address" in capsys.readouterr().out


def test_send_msg_to_specific_client_bad_address(server, monkeypatch, capsys):
    monkeypatch.setattr(server, "send_message", lambda sock, msg: None)
    server.send_msg_to_specific_client("/sendmsg (not-a-tuple) hello")
    assert "not a valid client address" in capsys.readouterr().out


# ---- manual port allocation -------------------------------------------------


def test_palloc_requires_connected_control(port_session):
    client, _ = port_session
    with pytest.raises(RuntimeError):
        client.palloc()


def _process_announcements(client, peer, *values):
    """Send a marker after policy lines to confirm the reader processed them."""
    processed = threading.Event()
    marker = f"policy-barrier-{time.monotonic_ns()}"

    def on_message(_peer, message):
        if message == marker:
            processed.set()

    client.add_message_listener(on_message)
    try:
        lines = [*(f"/client_alloc_port_range {value}" for value in values), marker]
        peer.sendall(("\n".join(lines) + "\n").encode())
        assert processed.wait(5), "control reader did not process the policy batch"
    finally:
        client.remove_message_listener(on_message)


@pytest.mark.parametrize("first,later", [("4", "NO_LIMIT"), ("NO_LIMIT", "4")])
def test_first_valid_policy_is_immutable(port_session, capsys, first, later):
    client, connect_peer = port_session
    client.is_print_log = True
    peer = connect_peer()
    record = Path(client.project_temp_info_dir) / "clients_port_info.log"
    pending = background_call(client.palloc)
    _process_announcements(client, peer, "invalid", "0", "-1", "2 extra")
    with pytest.raises(FutureTimeout):
        pending.result(timeout=0.1)
    assert not record.exists()
    _process_announcements(client, peer, first)
    port = pending.result(timeout=5)
    if first == "NO_LIMIT":
        assert port == 0 and not record.exists()
        original = None
    else:
        original = record.read_bytes()
        row, = ast.literal_eval(original.decode())
        assert row["min_port"] <= port <= row["max_port"] and port > 0
        client.pfree(port)
    _process_announcements(client, peer, first, later)
    assert "conflict" in capsys.readouterr().out.lower()
    assert (record.read_bytes() if record.exists() else None) == original
    next_port = background_call(client.palloc).result(timeout=5)
    if original is None:
        assert next_port == 0
    else:
        assert row["min_port"] <= next_port <= row["max_port"]
        client.pfree(next_port)


def test_retired_control_announcement_is_ignored(port_session):
    client, connect_peer = port_session
    old = connect_peer()
    old_control = client.client_socket
    old.shutdown(socket.SHUT_RDWR)
    client.receive_thread.join(5)
    assert not client.receive_thread.is_alive()
    new = connect_peer()
    pending = background_call(client.palloc)
    client.handle_server_command("/client_alloc_port_range 2", old_control)
    _process_announcements(client, new)
    with pytest.raises(FutureTimeout):
        pending.result(timeout=0.1)
    _process_announcements(client, new, "NO_LIMIT")
    assert pending.result(timeout=5) == 0


def _free_window_below(client, width):
    """Find a bindable TCP window below this listener without fixed test ports."""
    for low in range(client.port - width - 2, 1024, -width):
        with ExitStack() as probes:
            try:
                for port in range(low, low + width):
                    probe = socket.socket()
                    probes.callback(probe.close)
                    probe.bind((client.client_host, port))
            except OSError:
                continue
            return low
    pytest.fail("no bindable loopback range for this allocation test")


def test_gap_below_preferred_uses_inclusive_stepped_endpoints(port_session):
    client, connect_peer = port_session
    client.port_add_step = 2
    peer = connect_peer()
    record = Path(client.project_temp_info_dir) / "clients_port_info.log"
    low = _free_window_below(client, 10)  # count=2, step=2: ten-number interval
    other = {"client_id": 7, "min_port": low + 10, "max_port": 65535, "pid": os.getpid()}
    record.write_text(str([other]))
    _process_announcements(client, peer, "2")
    held = []
    try:
        for _ in range(6):
            held.append(background_call(client.palloc).result(timeout=5))
        assert held == [low + 7, low + 9, low + 5, low + 2, low, low + 4]
        existing, own = ast.literal_eval(record.read_text())
        assert existing == other and (own["min_port"], own["max_port"]) == (low, low + 9)
        pending = background_call(client.palloc)
        with pytest.raises(FutureTimeout):
            pending.result(timeout=0.1)
        returned = held.pop(0)
        client.pfree(returned)
        held.append(pending.result(timeout=5))
        assert held[-1] == returned
    finally:
        for port in held:
            client.pfree(port)
    client.close()
    assert ast.literal_eval(record.read_text()) == [other]
    assert not Path(client.client_port_lock_file).exists()


def test_privileged_only_candidate_range_stays_pending_until_a_gap_opens(
    port_session, monkeypatch
):
    client, connect_peer = port_session
    peer = connect_peer()
    record = Path(client.project_temp_info_dir) / "clients_port_info.log"
    endpoint = _free_window_below(client, 1)
    blocker = {"client_id": 7, "min_port": endpoint + 1, "max_port": 65535, "pid": os.getpid()}
    record.write_text(str([blocker]))
    floor = endpoint + 1  # the free gap below this record is entirely privileged
    scanned = threading.Event()

    def privilege_floor(_host):
        scanned.set()
        return floor

    monkeypatch.setattr(connect_tcp, "_first_unprivileged_port", privilege_floor)
    pending = background_call(client.palloc)
    _process_announcements(client, peer, "2")
    assert scanned.wait(5)
    with pytest.raises(FutureTimeout):
        pending.result(timeout=0.2)
    assert ast.literal_eval(record.read_text()) == [blocker]

    floor = endpoint  # now exactly one stepped port in the mixed range is eligible
    port = pending.result(timeout=5)
    try:
        existing, row = ast.literal_eval(record.read_text())
        assert existing == blocker and row["min_port"] < port == row["max_port"] == endpoint
        floor = endpoint + 1
        with pytest.raises(PermissionError):
            background_call(client.palloc).result(timeout=5)
        client.receive_thread.join(5)
        assert not client.receive_thread.is_alive()
        assert ast.literal_eval(record.read_text()) == [blocker, row]
    finally:
        client.pfree(port)
        peer.close()
    assert ast.literal_eval(record.read_text()) == [blocker]
    connect_peer("NO_LIMIT")
    assert background_call(client.palloc).result(timeout=5) == 0


def _refuse_registry_unlink(monkeypatch, record):
    remove = os.remove

    def remove_other(path):
        if Path(path) == record:
            raise OSError(errno.EIO, "injected registry unlink failure", path)
        return remove(path)

    monkeypatch.setattr(os, "remove", remove_other)


@pytest.mark.parametrize("fail_unregister", [False, True], ids=["clean-registry", "unlink-error"])
def test_port_failure_saves_progress_before_busy_reader_returns(
    port_session, monkeypatch, tmp_path, fail_unregister
):
    client, connect = port_session
    peer = connect(4)
    port = background_call(client.palloc).result(timeout=5)
    assert port is not None and port > 0
    client.pfree(port)
    entered, release = threading.Event(), threading.Event()

    def hold_reader(*_):
        entered.set()
        assert release.wait(10)

    client.register_command("/hold_reader", hold_reader, "server")
    peer.sendall(b"/hold_reader\n")
    try:
        assert entered.wait(5)
        partial = tmp_path / "partial.bin"
        partial.write_bytes(b"ab")
        control, address = client.client_socket, peer.getsockname()
        client.file_recv_progress[41] = [2, 5, None, str(partial), address]
        record = Path(client.port_temp_info_path)
        registered = record.read_bytes()
        with monkeypatch.context() as failure:
            if fail_unregister:
                _refuse_registry_unlink(failure, record)
            failure.setattr(connect_tcp, "_first_unprivileged_port", lambda _host: 65536)
            with pytest.raises(PermissionError) as denied:
                background_call(client.palloc).result(timeout=5)
        assert denied.value.errno == errno.EACCES
        assert control.fileno() == -1 and not client.running
        # The reader cannot have flushed this row, and neither close nor reconnect has run.
        saved = json.loads(Path(client.file_trans_progress_file).read_text(encoding="utf-8"))
        assert saved["download"]["41"] == [2, 5, None, str(partial), list(address)]
        if fail_unregister:
            assert record.read_bytes() == registered  # cleanup is pending, not successful
        else:
            assert not record.exists()
    finally:
        release.set()
    if fail_unregister:
        client.receive_thread.join(5)
        assert not client.receive_thread.is_alive()
        connect("NO_LIMIT")
        assert background_call(client.palloc).result(timeout=5) == 0
        assert not record.exists()  # the next connection retried the old registration


# ---- interactive console ----------------------------------------------------


def test_console_input_status_clients_stop(server, monkeypatch, capsys):
    """Console commands /status, /clients and /stop drive the loop."""
    server.running = True
    server.clients = {
        ("127.0.0.1", 1): {
            "socket": MagicMock(),
            "address": ("127.0.0.1", 1),
            "id": "127.0.0.1:1",
            "connected_time": "2026-01-01 00:00:00",
        }
    }
    inputs = iter(["/status", "/clients", "/stop"])
    monkeypatch.setattr("builtins.input", lambda: next(inputs))
    monkeypatch.setattr(server, "stop", MagicMock())
    server.console_input()
    out = capsys.readouterr().out
    assert "current connection count: 1" in out
    assert "127.0.0.1:1" in out
    assert "shutting down" in out
    server.stop.assert_called_once()


def test_transfers_console_prints_local_progress_without_logging(server, monkeypatch, capsys):
    import json

    server.is_print_log = False
    server.file_recv_progress[22] = [9, 9, None, "/recv/完整.bin", ("127.0.0.1", 50001)]
    server.running = True
    lines = iter(["/TrAnSfErS", "/transfers --unknown"])

    def input_line():
        try:
            return next(lines)
        except StopIteration:
            server.running = False
            return ""

    monkeypatch.setattr("builtins.input", input_line)
    server.console_input()
    output = capsys.readouterr().out
    view, end = json.JSONDecoder().raw_decode(output)
    row, = view["memory"]["downloading"]
    assert row["path"] == "/recv/完整.bin" and row["transferred"] == row["total"] == 9
    assert "/transfers" in output[end:]


def test_console_input_help_and_unknown(server, monkeypatch, capsys):
    server.running = True
    monkeypatch.setattr(server, "stop", MagicMock())
    inputs = iter(["/help", "/no_such_cmd", "/stop"])
    monkeypatch.setattr("builtins.input", lambda: next(inputs))
    server.console_input()
    out = capsys.readouterr().out
    assert "/file <file_path>" in out  # help text


def test_console_input_send_msg(server, monkeypatch, capsys):
    server.running = True
    server.clients = {(1, 2): {"socket": MagicMock(), "address": (1, 2)}}
    monkeypatch.setattr(server, "stop", MagicMock())
    inputs = iter(["/send_msg (1,2) hi", "/stop"])
    monkeypatch.setattr("builtins.input", lambda: next(inputs))
    server.console_input()
    assert "shutting down" in capsys.readouterr().out  # no crash on send_msg
