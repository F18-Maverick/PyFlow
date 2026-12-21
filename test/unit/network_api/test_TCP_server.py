

import errno
import json
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from pathlib import Path

from PyFlow.network_api.connect_tcp import (
    CommandNotFoundError,
    TCP_Client_Base,
    TCP_Server_Base,
    _is_closed_socket_error,
)


def test_is_closed_socket_error_covers_teardown_signals():
    """Peer-drop and shutdown errors are teardown signals, not faults:
    they must not produce tracebacks in the receive/send loops."""
    assert _is_closed_socket_error(ConnectionResetError(errno.ECONNRESET, "reset"))
    assert _is_closed_socket_error(BrokenPipeError(errno.EPIPE, "pipe"))
    assert _is_closed_socket_error(OSError(errno.EBADF, "bad fd"))
    assert _is_closed_socket_error(OSError(errno.ENOTSOCK, "not a socket"))
    assert _is_closed_socket_error(OSError(10038, "winsock"))  # WSAENOTSOCK
    assert _is_closed_socket_error(RuntimeError("connection error"))
    assert not _is_closed_socket_error(OSError(errno.ETIMEDOUT, "timeout"))  # real fault
    assert not _is_closed_socket_error(ValueError("nope"))


def test_tcp_server_init():
    server = TCP_Server_Base(host="127.0.0.1", port=65002, is_extend_command=True)
    assert server.host == "127.0.0.1"
    assert server.port == 65002  # noqa: PLR2004
    assert callable(server.start_TCP_Server)
    assert server.is_enable_encrypto is True
    assert server.recv_messages_chunk_len == 4096  # noqa: PLR2004
    assert server.file_transfer_chunk_len == 65536  # noqa: PLR2004
    assert server.is_custom_keys is None
    assert server.is_enable_file_transfer_progress_bar is True
    assert server.is_enable_real_time_network_speed is True
    assert server.file_recv_progress == {}
    assert server.file_upload_progress == {}
    assert server.upload_network_speed is None
    assert server.recv_network_speed is None


# ---- manual port allocation and the /quit handshake -------------------------

import ast  # noqa: E402
import os  # noqa: E402
import socket  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402

import pytest  # noqa: E402

from PyFlow.network_api import connect_tcp as _connect_tcp  # noqa: E402


def wait_until(predicate, timeout=5.0, interval=0.05):
    """Poll ``predicate`` until it returns True or the timeout elapses."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def _free_port_block(count):
    for _ in range(128):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            low = probe.getsockname()[1]
        if low < 1024 or low + count - 1 > 65535:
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


def _free_manual_range(step, count):
    radius = step * count
    return _free_port_block(2 * radius + 2) + radius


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


MANUAL_PORT = 64111


@pytest.fixture
def manual_registry(tmp_path, monkeypatch):
    table = Path(_connect_tcp.__file__).with_name("decode_command_table.json")
    (tmp_path / table.name).write_bytes(table.read_bytes())
    monkeypatch.setattr(_connect_tcp, "__file__", str(tmp_path / "connect_tcp.py"))
    directory = tmp_path / ".Flow" / "temp_info"
    directory.mkdir(parents=True)
    return directory / "server_port_info.log"


def test_manual_port_mode_reserves_a_range_and_records_it_as_live(manual_registry):
    """Build the range record for a manual-mode server without crashing.

    The record reports ``is_running``, and an entry marked as not running is
    swept away immediately (which used to leave an empty log behind).
    """
    server = TCP_Server_Base(
        host="127.0.0.1",
        port=MANUAL_PORT,
        is_extend_command=True,
        is_hand_alloc_port=True,
    )
    try:
        assert server.port_range_num == 100  # noqa: PLR2004
        assert server.min_port == server.port - server.port_add_step * server.port_range_num
        assert server.max_port == server.port + 1 + server.port_add_step * server.port_range_num
        with open(server.port_temp_info_path, "r", encoding="utf-8") as f:
            record = ast.literal_eval(f.read())
        own = [entry for entry in record if entry["server_id"] == server.server_num]
        assert own, "the instance dropped its own range record"
        assert own[0]["is_running"] is True
        assert own[0]["max_port"] == server.max_port
    finally:
        server.stop()
    assert not manual_registry.exists()


def test_palloc_does_not_wait_when_allocation_is_disabled(monkeypatch):
    """Return ``0`` immediately in automatic mode.

    ``palloc`` used to sleep 0.1 s after every attempt, so even the automatic
    "the OS picks the port" answer paid the retry wait.
    """
    server = TCP_Server_Base(host="127.0.0.1", port=MANUAL_PORT + 2, is_extend_command=True)
    sleeps = []
    monkeypatch.setattr(_connect_tcp.time, "sleep", sleeps.append)
    assert server.palloc() == 0
    assert sleeps == []


def test_palloc_returns_without_waiting_when_a_port_is_free(monkeypatch, manual_registry):
    """Return a free port without paying the exhausted-range wait.

    The 0.1 s sleep belongs to the retry loop only; a successful allocation
    used to sleep on every call.
    """
    server = TCP_Server_Base(
        host="127.0.0.1",
        port=MANUAL_PORT + 1,
        is_extend_command=True,
        is_hand_alloc_port=True,
    )
    sleeps = []
    monkeypatch.setattr(_connect_tcp.time, "sleep", sleeps.append)
    try:
        port = server.palloc()
        assert port == server.port + 1 + server.port_add_step
        assert sleeps == []
    finally:
        server.stop()


@pytest.mark.parametrize("is_asynic_clients_io", [False, True])
@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param(
            dict(port=MANUAL_PORT, max_clients=1, port_add_step=0, port_range_num=2),
            id="zero-step",
        ),
        pytest.param(
            dict(port=MANUAL_PORT, max_clients=1, port_add_step=-1, port_range_num=2),
            id="negative-step",
        ),
        pytest.param(
            dict(port=MANUAL_PORT, max_clients=0, port_add_step=1, port_range_num=2),
            id="zero-clients",
        ),
        pytest.param(
            dict(port=MANUAL_PORT, max_clients=3, port_add_step=1, port_range_num=2),
            id="clients-past-steps",
        ),
        pytest.param(
            dict(port=MANUAL_PORT, max_clients=1, port_add_step=1, port_range_num=0),
            id="zero-steps",
        ),
        pytest.param(
            dict(port=2, max_clients=1, port_add_step=1, port_range_num=2),
            id="range-starts-at-zero",
        ),
        pytest.param(
            dict(port=65533, max_clients=1, port_add_step=1, port_range_num=2),
            id="range-ends-at-65536",
        ),
    ],
)
def test_manual_port_configuration_rejects_invalid_values(
    manual_registry, is_asynic_clients_io, overrides
):
    """Reject values outside the manual assignment contract before recording a range."""
    with pytest.raises(ValueError):
        TCP_Server_Base(
            host="127.0.0.1",
            is_extend_command=True,
            is_print_log=False,
            is_asynic_clients_io=is_asynic_clients_io,
            is_hand_alloc_port=True,
            **overrides,
        )
    assert not manual_registry.exists()
    assert not manual_registry.with_name("server_port_lock.lock").exists()


@pytest.mark.parametrize("is_asynic_clients_io", [False, True])
def test_manual_port_configuration_rejects_avoidance_overflow(
    manual_registry, is_asynic_clients_io
):
    """Reject the moved range when avoiding a live registration passes port 65535."""
    first = TCP_Server_Base(
        host="127.0.0.1",
        port=65530,
        max_clients=1,
        port_add_step=1,
        port_range_num=2,
        is_extend_command=True,
        is_print_log=False,
        is_asynic_clients_io=is_asynic_clients_io,
        is_hand_alloc_port=True,
    )
    try:
        before = manual_registry.read_text(encoding="utf-8")
        with pytest.raises(ValueError):
            TCP_Server_Base(
                host="127.0.0.1",
                port=65530,
                max_clients=1,
                port_add_step=1,
                port_range_num=2,
                is_extend_command=True,
                is_print_log=False,
                is_asynic_clients_io=is_asynic_clients_io,
                is_hand_alloc_port=True,
            )
        assert manual_registry.read_text(encoding="utf-8") == before
        assert not manual_registry.with_name("server_port_lock.lock").exists()
    finally:
        first.stop()
    assert not manual_registry.exists()


@pytest.mark.parametrize("is_asynic_clients_io", [False, True])
def test_manual_port_configuration_accepts_endpoint_ranges(
    manual_registry, is_asynic_clients_io
):
    """Allow a complete range whose lower or upper endpoint is exactly at a boundary."""
    lower = TCP_Server_Base(
        host="127.0.0.1",
        port=1001,
        max_clients=1,
        port_add_step=1,
        port_range_num=1000,
        is_extend_command=True,
        is_print_log=False,
        is_asynic_clients_io=is_asynic_clients_io,
        is_hand_alloc_port=True,
    )
    try:
        assert lower.min_port == 1  # noqa: PLR2004
        assert lower.max_port == 2002  # noqa: PLR2004
        assert manual_registry.exists()
    finally:
        lower.stop()
    assert not manual_registry.exists()

    upper = TCP_Server_Base(
        host="127.0.0.1",
        port=65532,
        max_clients=1,
        port_add_step=1,
        port_range_num=2,
        is_extend_command=True,
        is_print_log=False,
        is_asynic_clients_io=is_asynic_clients_io,
        is_hand_alloc_port=True,
    )
    try:
        assert upper.min_port == 65530  # noqa: PLR2004
        assert upper.max_port == 65535  # noqa: PLR2004
        assert manual_registry.exists()
    finally:
        upper.stop()
    assert not manual_registry.exists()


@pytest.mark.parametrize("is_asynic_clients_io", [False, True])
@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param(dict(port=65530, port_add_step=1, port_range_num=100), id="large-range"),
        pytest.param(dict(port=MANUAL_PORT, port_add_step=0, port_range_num=100), id="zero-step"),
        pytest.param(
            dict(port=MANUAL_PORT, port_add_step=-1, port_range_num=100), id="negative-step"
        ),
        pytest.param(dict(port=MANUAL_PORT, max_clients=0, port_range_num=100), id="zero-clients"),
        pytest.param(dict(port=MANUAL_PORT, port_range_num=0), id="zero-steps"),
    ],
)
def test_automatic_port_mode_skips_manual_validation(
    manual_registry, is_asynic_clients_io, overrides
):
    """Leave automatic mode outside the manual range-validation contract."""
    server = TCP_Server_Base(
        host="127.0.0.1",
        is_extend_command=True,
        is_print_log=False,
        is_asynic_clients_io=is_asynic_clients_io,
        **overrides,
    )
    try:
        assert server.is_hand_alloc_port is False
        assert not manual_registry.exists()
    finally:
        server.stop()


@pytest.fixture
def manual_port_server(manual_registry):
    servers = []

    def make(port, *, port_add_step=1, port_range_num=3):
        server = TCP_Server_Base(
            host="127.0.0.1",
            port=port,
            max_clients=1,
            port_add_step=port_add_step,
            port_range_num=port_range_num,
            is_extend_command=True,
            is_print_log=False,
            is_hand_alloc_port=True,
        )
        servers.append(server)
        return server

    yield make
    for server in reversed(servers):
        server.stop()


@pytest.mark.parametrize(
    ("step", "count", "offsets"),
    [
        pytest.param(
            1,
            3,
            (2, 3, 4, 1, -1, -2, -3),
            id="step-1",
        ),
        pytest.param(2, 2, (3, 5, 1, -2, -4), id="step-2"),
    ],
)
def test_manual_port_allocations_cover_every_candidate_once(
    manual_port_server, step, count, offsets
):
    """Exhaust both directions and compare each loan with an independent set."""
    base = _free_manual_range(step, count)
    server = manual_port_server(base, port_add_step=step, port_range_num=count)
    assert server.port == base
    expected = [base + offset for offset in offsets]

    def borrow_every_candidate():
        held = {server.port}
        for port in expected:
            borrowed = server.palloc()
            assert borrowed == port
            assert borrowed not in held
            held.add(borrowed)
            assert len(server.all_allocated_ports_list) == len(held)
            assert set(server.all_allocated_ports_list) == held

    _run_manual_task_with_deadline(server, borrow_every_candidate)
    for port in reversed(expected):
        server.pfree(port)
    assert server.all_allocated_ports_list == [server.port]


@pytest.mark.parametrize(
    "offset",
    [
        pytest.param(2, id="first"),
        pytest.param(3, id="upward-middle"),
        pytest.param(4, id="upper-boundary"),
        pytest.param(1, id="upward-rescan"),
        pytest.param(-2, id="downward-middle"),
        pytest.param(-3, id="lower-boundary"),
    ],
)
def test_manual_port_returned_candidate_can_be_borrowed_again(
    manual_port_server, offset
):
    """Each returned kind of candidate is obtainable again without duplication."""
    base = _free_manual_range(1, 3)
    server = manual_port_server(base)
    assert server.port == base
    held = _run_manual_task_with_deadline(
        server, lambda: [server.palloc() for _ in range(7)]
    )
    returned = base + offset
    assert returned in held
    server.pfree(returned)
    assert returned not in server.all_allocated_ports_list
    assert server.palloc() == returned
    assert server.all_allocated_ports_list.count(returned) == 1


def test_manual_port_early_return_does_not_reissue_a_live_loan(manual_port_server):
    """Returning 35511 must not hand out the still-lent 35512."""
    server = manual_port_server(35509)
    first = server.palloc()
    second = server.palloc()
    assert (first, second) == (35511, 35512)  # noqa: PLR2004
    server.pfree(first)
    replacement = server.palloc()
    assert replacement != second
    assert server.all_allocated_ports_list.count(second) == 1
    server.pfree(second)
    assert second not in server.all_allocated_ports_list
    assert replacement in server.all_allocated_ports_list


def test_manual_port_invalid_returns_leave_state_unchanged(
    manual_port_server, manual_registry
):
    """Ignore main, zero, unborrowed, out-of-range and already-returned ports."""
    server = manual_port_server(35509)
    first = server.palloc()
    server.palloc()
    server.pfree(first)
    record = manual_registry.read_bytes()
    state = (
        list(server.all_allocated_ports_list),
        server.add_latest_port,
        server.minus_latest_port,
    )
    for port in (35509, 0, 1, 35599, 35510, first):
        server.pfree(port)
        assert list(server.all_allocated_ports_list) == state[0]
        assert (server.add_latest_port, server.minus_latest_port) == state[1:]
        assert manual_registry.read_bytes() == record


def test_manual_port_return_updates_only_its_direction(manual_port_server):
    """An upward return leaves the downward cursor alone, and vice versa."""
    server = manual_port_server(35509, port_add_step=1, port_range_num=1)
    upward = server.palloc()
    assert upward == 35511  # noqa: PLR2004
    assert (server.add_latest_port, server.minus_latest_port) == (35511, 35509)
    server.pfree(upward)
    assert (server.add_latest_port, server.minus_latest_port) == (35510, 35509)

    assert server.palloc() == 35511  # noqa: PLR2004
    assert server.palloc() == 35510  # noqa: PLR2004
    downward = server.palloc()
    assert downward == 35508  # noqa: PLR2004
    upward_cursor = server.add_latest_port
    server.pfree(downward)
    assert server.add_latest_port == upward_cursor
    assert server.minus_latest_port == server.port


def test_automatic_port_mode_pfree_is_noop(manual_registry):
    """Automatic mode allocates 0 and ignores every release."""
    server = TCP_Server_Base(
        host="127.0.0.1",
        port=65530,
        is_extend_command=True,
        is_print_log=False,
    )
    try:
        before = list(server.all_allocated_ports_list)
        assert server.palloc() == 0
        server.pfree(server.port)
        server.pfree(0)
        assert server.all_allocated_ports_list == before
    finally:
        server.stop()


def test_quit_command_replies_and_closes_the_connection():
    """Answer ``/quit`` and end the session.

    The peer must see EOF instead of staying connected to a server that only
    answered.
    """
    server = TCP_Server_Base(host="127.0.0.1", port=MANUAL_PORT + 2, is_extend_command=True)
    server.running = True
    server_sock, peer_sock = socket.socketpair()
    try:
        assert server.handle_command(server_sock, ("127.0.0.1", 1), "/quit") is None
        assert peer_sock.recv(1024) == b"Bye!\n"
        assert peer_sock.recv(1024) == b""
    finally:
        server_sock.close()
        peer_sock.close()


def test_stop_before_start_keeps_the_server_stopped():
    """A ``stop()`` that arrives before ``start_TCP_Server()`` must stick.

    The start used to set ``running`` back to True after binding, reviving a
    server the caller had already stopped (and leaving its listener up).
    """
    port = MANUAL_PORT + 40
    server = TCP_Server_Base(host="127.0.0.1", port=port, is_extend_command=True)
    server.stop()
    threading.Thread(target=server.start_TCP_Server, daemon=True).start()
    assert not wait_until(lambda: server.running, timeout=2), "the stopped server started anyway"
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=2)


@pytest.mark.parametrize("asynic", [False, True], ids=["threads", "asyncio"])
def test_stopped_server_refuses_start_without_reopening_config(asynic, tmp_path, monkeypatch):
    server = TCP_Server_Base(
        host="127.0.0.1", port=0, is_extend_command=True, is_asynic_clients_io=asynic,
        is_enable_encrypto=False, is_input_command_in_console=False, is_print_log=False,
    )
    log = tmp_path / "messages_log.json"
    server.messages_log_file = str(log)
    server.file_trans_progress_file = str(tmp_path / "server_file_trans_progress.json")
    server.stop()
    log.write_text("{}", encoding="utf-8")

    def unexpected_socket(*args, **kwargs):
        pytest.fail("a stopped server tried to open a listener")

    with monkeypatch.context() as patch:
        patch.setattr(socket, "socket", unexpected_socket)
        assert server.start_TCP_Server() is False
    assert not server.running
    assert server.delete_config(log.name) and not log.exists()


def test_stop_keeps_other_live_port_ranges(manual_registry):
    """Stopping one manual-mode server must leave the other records alone.

    The record was rewritten by deleting the own entry by index while iterating
    over the list, which ran past its end as soon as that entry was not the
    last one; with every start sweeping everything, at most one entry survived,
    so it could not happen before.
    """
    first = TCP_Server_Base(
        host="127.0.0.1", port=MANUAL_PORT + 50, is_extend_command=True, is_hand_alloc_port=True
    )
    second = TCP_Server_Base(
        host="127.0.0.1", port=MANUAL_PORT + 60, is_extend_command=True, is_hand_alloc_port=True
    )
    try:
        with open(first.port_temp_info_path, encoding="utf-8") as f:
            entries = ast.literal_eval(f.read())
        assert {first.server_num, second.server_num} <= {e["server_id"] for e in entries}
        # every live holder records its own process, not just the first one
        assert {e["pid"] for e in entries} == {os.getpid()}

        first.stop()  # the first entry, not the last one

        with open(second.port_temp_info_path, encoding="utf-8") as f:
            left = ast.literal_eval(f.read())
        assert [entry["server_id"] for entry in left] == [second.server_num]
    finally:
        second.stop()
        first.stop()


def test_port_record_liveness_helpers():
    """A record entry is reclaimable only once its owning process is gone."""
    assert _connect_tcp._process_is_alive(os.getpid()) is True
    assert _connect_tcp._process_is_alive(None) is True  # record written before pids
    assert _connect_tcp._process_is_alive(2**30) is False  # far beyond any pid_max

    assert _connect_tcp._port_record_stale({"is_running": False}) is True  # legacy rule
    assert _connect_tcp._port_record_stale({"is_running": True}) is False
    assert _connect_tcp._port_record_stale({"pid": os.getpid()}) is False
    assert _connect_tcp._port_record_stale({"pid": 2**30}) is True


def test_dead_holders_are_reclaimed_from_the_port_record(manual_registry):
    """Reclaim the range of a killed instance on the next allocation.

    A killed instance never reaches ``stop()``, so the recorded pid is
    what lets the next instance drop its entry instead of keeping it forever.
    """
    with manual_registry.open("w", encoding="utf-8") as f:
        f.write(
            str(
                [
                    {
                        "server_id": 7,
                        "host": "127.0.0.1",
                        "port": 64200,
                        "min_port": 64100,
                        "max_port": 64301,
                        "is_running": True,
                        "pid": 2**30,  # no such process
                        "started_at": time.time(),
                    }
                ]
            )
        )
    server = TCP_Server_Base(
        host="127.0.0.1",
        port=MANUAL_PORT + 70,
        is_extend_command=True,
        is_hand_alloc_port=True,
    )
    try:
        with open(server.port_temp_info_path, encoding="utf-8") as f:
            entries = ast.literal_eval(f.read())
        assert [entry["server_id"] for entry in entries] == [server.server_num]
        assert entries[0]["pid"] == os.getpid()
        assert entries[0]["started_at"] > 0
    finally:
        server.stop()


# ---- call_extension_functions ----------------------------------------------


def test_call_extension_functions_runs_a_console_command_from_code():
    """A command registered for the console runs from code, line unchanged."""
    server = TCP_Server_Base(host="127.0.0.1", port=65002, is_extend_command=True)
    seen = []
    server.register_command(
        "/mycmd", lambda sock, addr, cmd: seen.append((sock, addr, cmd)) or "done", "client"
    )

    assert server.call_extension_functions("/mycmd hello world") == "done"
    # a direct call names no peer, so the handler gets the None context
    assert seen == [(None, None, "/mycmd hello world")]


def test_call_extension_functions_finds_the_inbound_group_case_insensitively():
    """A handler for the lines clients send is reachable by its name too."""
    server = TCP_Server_Base(host="127.0.0.1", port=65002, is_extend_command=True)
    seen = []
    server.register_command("/inbound", lambda sock, addr, cmd: seen.append(cmd), "server")

    server.call_extension_functions("/INBOUND x y")

    assert seen == ["/INBOUND x y"]


def test_call_extension_functions_prefers_the_console_group():
    """The console group wins a name both groups register."""
    server = TCP_Server_Base(host="127.0.0.1", port=65002, is_extend_command=True)
    server.register_command("/dup", lambda sock, addr, cmd: "console", "client")
    server.register_command("/dup", lambda sock, addr, cmd: "inbound", "server")

    assert server.call_extension_functions("/dup") == "console"


def test_call_extension_functions_runs_synchronously():
    """``run_in_thread`` belongs to the dispatch paths, not to a direct call."""
    server = TCP_Server_Base(host="127.0.0.1", port=65002, is_extend_command=True)
    seen = []
    server.register_command(
        "/slow", lambda sock, addr, cmd: seen.append(cmd), "client", run_in_thread=True
    )

    server.call_extension_functions("/slow now")

    assert seen == ["/slow now"]  # finished before the call returned


def test_call_extension_functions_rejects_unregistered_commands():
    """An unknown first token raises, and the message names the line."""
    server = TCP_Server_Base(host="127.0.0.1", port=65002, is_extend_command=True)
    server.register_command("/known", lambda sock, addr, cmd: None, "client")

    with pytest.raises(CommandNotFoundError) as exc:
        server.call_extension_functions("/ghost arg")
    assert "/ghost arg" in str(exc.value)
    with pytest.raises(CommandNotFoundError):  # an empty line selects nothing
        server.call_extension_functions("   ")


def test_call_extension_functions_rejects_an_unsplittable_command():
    """A line whose quoting cannot be parsed is a caller error, not a lookup miss."""
    server = TCP_Server_Base(host="127.0.0.1", port=65002, is_extend_command=True)
    with pytest.raises(ValueError, match="No closing quotation"):
        server.call_extension_functions('/known "unclosed')


# ---- real-time network speed -------------------------------------------------


def test_real_time_speed_is_a_rolling_window(monkeypatch):
    """The speed attributes average only the current window.

    Traffic that stopped cannot keep reporting its old rate, the two
    directions are measured apart, a str payload counts as its UTF-8 length,
    and turning measurement off leaves every speed value None.
    """
    clock = {"now": 1000.0}
    monkeypatch.setattr(_connect_tcp.time, "monotonic", lambda: clock["now"])
    server = TCP_Server_Base(host="127.0.0.1", port=65015, is_extend_command=True)
    # ten 1000-byte uploads, one per 0.1 s: 10 000 bytes over 0.9 s
    for step in range(10):
        clock["now"] = 1000.0 + step / 10
        server._measure_network_speed(1000, is_upload=True)
    assert server.upload_network_speed == pytest.approx(10000 / 0.9)
    assert server.recv_network_speed is None  # the other direction saw no traffic
    # a 2 s pause, then one 10-byte sample: the old traffic has aged out
    clock["now"] = 1003.0
    server._measure_network_speed(10, is_upload=True)
    assert server.upload_network_speed == pytest.approx(10 / 0.1)
    # a str payload (é is two bytes) feeds the receive speed
    clock["now"] = 1004.0
    server._measure_network_speed("héllo", is_upload=False)
    assert server.recv_network_speed == pytest.approx(6 / 0.1)
    # measurement off: nothing is sampled and every speed value is None
    server.is_enable_real_time_network_speed = False
    assert server._measure_network_speed(1000, is_upload=True) is None
    assert server.upload_network_speed is None
    assert server.recv_network_speed is None


# ---- custom command pool: shared Server/Client contract ---------------------


@pytest.fixture(params=[TCP_Server_Base, TCP_Client_Base], ids=["server", "client"])
def endpoint(request, tmp_path):
    owner = request.param(
        host="127.0.0.1", port=0, is_extend_command=True, max_custom_workers=1,
        is_enable_encrypto=False, is_input_command_in_console=False, is_print_log=False,
    )
    for attr in ("file_trans_progress_file", "messages_log_file", "events_log_file",
                 "sent_messages_log_file", "sent_events_log_file"):
        setattr(owner, attr, str(tmp_path / Path(getattr(owner, attr)).name))
    close = owner.stop if isinstance(owner, TCP_Server_Base) else owner.close
    yield owner, close
    close()


def test_terminal_close_joins_idle_worker_and_rejects_submit(endpoint):
    owner, close = endpoint
    worker = owner.submit_task(threading.current_thread).result(timeout=5)
    close()
    assert not worker.is_alive()
    with pytest.raises(RuntimeError):
        owner.submit_task(lambda: None)


def test_terminal_close_rejects_capacity_waiter_before_running_task_exits(endpoint):
    owner, close = endpoint
    started, release, submitting = threading.Event(), threading.Event(), threading.Event()
    ran = threading.Event()

    def held_task():
        started.set()
        release.wait()
        return threading.current_thread()

    def submit_again():
        submitting.set()
        return owner.submit_task(ran.set)

    with ThreadPoolExecutor(max_workers=2) as callers:
        running = owner.submit_task(held_task)
        try:
            assert started.wait(5)
            waiter = callers.submit(submit_again)
            assert submitting.wait(5)
            with pytest.raises(TimeoutError):
                waiter.result(timeout=0.1)  # admission, not handler execution, blocks
            closing = callers.submit(close)
            with pytest.raises(RuntimeError):
                waiter.result(timeout=5)
            assert not closing.done() and not running.done()
            with pytest.raises(RuntimeError):
                owner.submit_task(ran.set)
        finally:
            release.set()
        closing.result(timeout=5)
        assert not running.result(timeout=5).is_alive()
        assert not ran.is_set()


def test_failed_pool_submit_does_not_strand_another_capacity_waiter(endpoint, monkeypatch):
    owner, close = endpoint
    release, failed = threading.Event(), threading.Event()
    ready = threading.Barrier(3, timeout=5)
    real_submit = ThreadPoolExecutor.submit

    def work():
        return "ran"

    def fail_first(pool, fn, /, *args, **kwargs):
        if fn is work and not failed.is_set():
            failed.set()
            raise OSError("submission failed")
        return real_submit(pool, fn, *args, **kwargs)

    def contend():
        ready.wait()
        try:
            future = owner.submit_task(work)
        except OSError as exc:
            return str(exc)
        return future.result(timeout=5)

    owner.submit_task(release.wait)
    monkeypatch.setattr(ThreadPoolExecutor, "submit", fail_first)
    with ThreadPoolExecutor(max_workers=2) as callers:
        try:
            contenders = [callers.submit(contend) for _ in range(2)]
            ready.wait()
            for contender in contenders:
                with pytest.raises(TimeoutError):
                    contender.result(timeout=0.1)
            release.set()
            assert sorted(c.result(timeout=5) for c in contenders) == ["ran", "submission failed"]
        finally:
            release.set()
            close()


def test_exception_and_cancel_each_release_exactly_one_custom_slot(endpoint):
    owner, close = endpoint
    fail, parked, resume = threading.Event(), threading.Event(), threading.Event()
    ran, cancelled = threading.Event(), threading.Event()

    def failing_task():
        fail.wait()
        raise ValueError("handler failed")

    def park_worker(_future):
        # The Future has finished but its only worker cannot dequeue the next task yet.
        parked.set()
        resume.wait()

    with ThreadPoolExecutor(max_workers=2) as callers:
        failed = owner.submit_task(failing_task)
        failed.add_done_callback(park_worker)
        try:
            fail.set()
            with pytest.raises(ValueError, match="handler failed"):
                failed.result(timeout=5)
            assert parked.wait(5)
            queued = callers.submit(owner.submit_task, ran.set).result(timeout=5)
            assert queued.cancel() and queued.cancel()
            pending = callers.submit(owner.submit_task, ran.set).result(timeout=5)
            pending.add_done_callback(lambda _f: cancelled.set())
            overflow = callers.submit(owner.submit_task, ran.set)
            with pytest.raises(TimeoutError):
                overflow.result(timeout=0.1)  # no extra slot from failure or repeated cancel
            closing = callers.submit(close)
            assert cancelled.wait(5) and pending.cancelled()
            with pytest.raises(RuntimeError):
                overflow.result(timeout=5)
            assert not closing.done()
        finally:
            resume.set()
            close()
        closing.result(timeout=5)
        assert not ran.is_set()


def test_self_close_exits_worker_and_flushes_its_last_record(endpoint):
    owner, close = endpoint

    def handler():
        close()
        owner.messages_dict["peer"] = [["after self-close", "t"]]
        return threading.current_thread()

    worker = owner.submit_task(handler).result(timeout=5)
    worker.join(timeout=5)  # observe exit before any external teardown
    assert not worker.is_alive()
    assert json.loads(Path(owner.messages_log_file).read_text()) == {
        "peer": [["after self-close", "t"]]
    }


@pytest.mark.parametrize("external_first", [True, False], ids=["external-first", "worker-first"])
def test_concurrent_closers_retire_once_and_external_callers_join(endpoint, external_first,
                                                                  monkeypatch):
    owner, close = endpoint
    enter, returned, release, retiring = (threading.Event() for _ in range(4))
    retirements = []
    persist = owner._persist_transfer_progress

    def observe_retirement_snapshot():
        retirements.append(threading.current_thread())
        retiring.set()
        persist()

    def handler():
        enter.wait()
        close()
        returned.set()
        release.wait()
        return threading.current_thread()

    monkeypatch.setattr(owner, "_persist_transfer_progress", observe_retirement_snapshot)
    with ThreadPoolExecutor(max_workers=2) as callers:
        task = owner.submit_task(handler)
        try:
            if external_first:
                first = callers.submit(close)
                assert retiring.wait(5)
            enter.set()
            assert returned.wait(5)
            if not external_first:
                first = callers.submit(close)
            second = callers.submit(close)
            for closer in (first, second):
                with pytest.raises(TimeoutError):
                    closer.result(timeout=0.1)
        finally:
            enter.set()
            release.set()
        first.result(timeout=5)
        second.result(timeout=5)
    assert not task.result(timeout=5).is_alive()
    assert len(retirements) == 1
