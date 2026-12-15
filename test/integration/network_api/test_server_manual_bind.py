"""Integration tests for Server manual port registration and binding."""

import ast
import threading
import time
from pathlib import Path

import pytest

from PyFlow.network_api.connect_tcp import TCP_Server_Base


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
