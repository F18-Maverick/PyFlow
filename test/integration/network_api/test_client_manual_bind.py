"""A successful allocator probe is not a reservation of the eventual TCP socket."""

import ast
import errno
import select
import shlex
import socket
import threading
from contextlib import ExitStack
from pathlib import Path

import pytest
from helpers import background_call, wait_until

HOST = "127.0.0.1"
TIMEOUT = 5


def _session(port_session, policy=16):
    client, connect = port_session
    peer = connect(policy)
    record = Path(client.project_temp_info_dir) / "clients_port_info.log"
    if policy == "NO_LIMIT":
        assert wait_until(lambda: client.is_hand_alloc_port is False)
        assert not record.exists()
    else:
        assert wait_until(lambda: getattr(client, "max_port", None) is not None)
    return client, peer, record


def _retire(client, peer):
    peer.shutdown(socket.SHUT_RDWR)
    client.receive_thread.join(TIMEOUT)
    assert not client.receive_thread.is_alive()


@pytest.fixture
def returned(port_session, monkeypatch):
    client, _ = port_session
    releases = []
    free = client.pfree

    def observed(port):
        free(port)
        releases.append(port)

    monkeypatch.setattr(client, "pfree", observed)
    return releases


def test_session_loss_before_policy_never_opens_side_channel(port_session, returned, monkeypatch):
    client, connect = port_session
    control = connect()
    borrowing = threading.Event()
    allocate = client.palloc

    def observe_borrow():
        borrowing.set()
        return allocate()

    monkeypatch.setattr(client, "palloc", observe_borrow)
    with _listener() as target:
        setup = background_call(client.create_temporary_client, *target.getsockname())
        assert borrowing.wait(TIMEOUT)
        _retire(client, control)
        with pytest.raises(RuntimeError, match="No available port"):
            setup.result(TIMEOUT)
        assert not select.select([target], [], [], 0)[0] and returned == []


def _steal_first(client, monkeypatch, thief, before_retry=None):
    alloc = client.palloc
    loans = []

    def raced():
        if loans and before_retry:
            before_retry()
        port = alloc()
        if port:
            if not loans:
                thief.bind((HOST, port))  # AFTER the real palloc probe closed
                thief.listen()
            loans.append(port)
        return port

    monkeypatch.setattr(client, "palloc", raced)
    return loans


def _replacement(record, loans, actual):
    first, second = loans
    row, = ast.literal_eval(record.read_text())
    assert all(row["min_port"] <= p <= row["max_port"] for p in loans)
    assert first != second == actual


def test_bound_socket_retries_in_range_and_outlives_control(port_session, returned, monkeypatch):
    client, control, record = _session(port_session)
    with socket.socket() as thief:
        loans = _steal_first(client, monkeypatch, thief)
        with pytest.raises(ValueError, match="leave the context"):
            with client.create_bound_socket() as sock:
                actual = sock.getsockname()[1]
                _replacement(record, loans, actual)
                _retire(client, control)
                assert returned == loans[:1] and record.exists()
                sock.listen(1)
                with (
                    socket.create_connection((HOST, actual), TIMEOUT) as peer,
                    sock.accept()[0] as accepted,
                ):
                    peer.sendall(b"A")
                    assert accepted.recv(1) == b"A"
                raise ValueError("leave the context")
        sock.close()  # explicit close after exceptional context exit must not return the loan twice
        assert returned == loans and not record.exists()


@pytest.mark.parametrize("policy", [16, "NO_LIMIT"], ids=["manual", "os"])
def test_bound_socket_cannot_finish_on_a_replacement_session(
    port_session, returned, monkeypatch, policy
):
    client, peer, record = _session(port_session, policy)
    allocate = client.palloc
    allocated = []

    def retire_after_borrow():
        port = allocate()
        allocated.append(port)
        _retire(client, peer)
        port_session[1]("NO_LIMIT")
        return port

    monkeypatch.setattr(client, "palloc", retire_after_borrow)
    with pytest.raises(RuntimeError, match="No available port"), client.create_bound_socket():
        pytest.fail("setup returned a socket for a retired session")
    assert returned == [port for port in allocated if port] and not record.exists()


def _listener():
    sock = socket.socket()
    sock.bind((HOST, 0))
    sock.listen()
    sock.settimeout(TIMEOUT)
    return sock


@pytest.mark.parametrize("source", ["manual", "os", "fixed_hook"])
def test_bound_socket_explicit_close_returns_only_its_loan(
    port_session, returned, monkeypatch, source
):
    client, control, record = _session(port_session, "NO_LIMIT" if source == "os" else 16)
    with ExitStack() as cleanup, _listener() as target:
        caller_port = None
        if source == "fixed_hook":
            caller_port = background_call(client.palloc).result(TIMEOUT)
            cleanup.callback(client.pfree, caller_port)
            monkeypatch.setattr(client, "palloc", lambda: caller_port)

        sock = client.create_bound_socket()
        cleanup.callback(sock.close)
        actual = sock.getsockname()[1]
        assert actual > 0 and (caller_port is None or actual == caller_port)
        sock.settimeout(TIMEOUT)
        sock.connect(target.getsockname())
        with target.accept()[0] as peer, sock.makefile("rb") as stream:
            assert peer.getpeername()[1] == actual
            _retire(client, control)
            sock.close()
            assert returned == [] and record.exists() == (source != "os")
            peer.sendall(b"B")
            assert stream.read(1) == b"B"  # the stream still owns the descriptor
        assert returned == ([actual] if source == "manual" else [])
        assert record.exists() == (caller_port is not None)
    assert not record.exists()


def test_bound_socket_rolls_back_non_conflict_bind_error(port_session, returned, monkeypatch):
    client, control, record = _session(port_session)
    allocate = client.palloc
    failed = []

    def fail_bind(sock, address):
        failed.append((sock, address[1]))
        raise OSError(errno.EIO, "injected bind error")

    def borrow_then_fail_bind():
        port = allocate()  # the real allocator probe succeeded
        monkeypatch.setattr(socket.socket, "bind", fail_bind)
        return port

    monkeypatch.setattr(client, "palloc", borrow_then_fail_bind)
    with pytest.raises(OSError) as caught:
        client.create_bound_socket()
    (sock, port), = failed
    assert caught.value.errno == errno.EIO and sock.fileno() == -1
    assert returned == [port]
    _retire(client, control)
    assert not record.exists()


@pytest.mark.parametrize("direction", ["upload", "download"])
def test_transfer_uses_replacement_on_wire(
    port_session, returned, monkeypatch, tmp_path, direction
):
    client, control, record = _session(port_session)
    payload = bytes(range(256)) * 33
    name = b"payload.bin"
    frame = len(name).to_bytes(4, "big") + name + len(payload).to_bytes(8, "big") + payload
    start = client.server_start_file_transfer_sign.encode() + b"\n"
    ack = client.server_received_file_data_sign.encode() + b"\n"
    path = tmp_path / name.decode()
    with socket.socket() as thief, control.makefile("rb") as commands:
        loans = _steal_first(client, monkeypatch, thief)
        if direction == "download":
            client.file_transfer_dir = str(tmp_path)
            control.sendall(b"/file payload.bin 27\n")
            cmd, port, fid, mode = commands.readline().split()
            assert (cmd, fid, mode) == (b"/server_file_transfer_port", b"27", b"plain")
            assert returned == loans[:1] and client.all_allocated_ports_list == loans[1:]
            with (
                socket.create_connection((HOST, int(port)), TIMEOUT) as data,
                data.makefile("rb") as stream,
            ):
                _replacement(record, loans, data.getpeername()[1])
                assert stream.readline() == start
                data.sendall(frame)
                assert stream.readline() == client.server_received_file_header_sign.encode() + b"\n"
                assert stream.readline() == ack
            assert path.read_bytes() == payload
        else:
            path.write_bytes(payload)
            send_file = client.file_transfer_mode
            results = []

            def observe_ack(*args, **kwargs):
                result = send_file(*args, **kwargs)
                results.append(result)
                return result

            monkeypatch.setattr(client, "file_transfer_mode", observe_ack)
            with _listener() as listener:
                client.file_transfer_client_recv_client_start_thread(
                    f"/file {shlex.quote(str(path))}"
                )
                cmd, filename, fid = shlex.split(commands.readline().decode())
                assert (cmd, filename) == ("/file", str(path))
                port = listener.getsockname()[1]
                control.sendall(f"/server_file_transfer_port {port} {int(fid)} plain\n".encode())
                with listener.accept()[0] as data, data.makefile("rb") as stream:
                    data.settimeout(TIMEOUT)
                    _replacement(record, loans, data.getpeername()[1])
                    data.sendall(start)
                    assert stream.read(len(frame)) == frame
                    assert returned == loans[:1] and client.all_allocated_ports_list == loans[1:]
                    data.sendall(ack)
                    assert wait_until(lambda: results == [True])
        assert wait_until(lambda: returned == loans)
        assert not client.all_allocated_ports_list
        _retire(client, control)
        assert not record.exists()


def _greet(sock, addr):
    with sock:
        sock.sendall(b"!")


def _prepare_extension_source(client, source, monkeypatch, stack):
    if source == "borrowed":
        thief = stack.enter_context(socket.socket())
        return None, _steal_first(client, monkeypatch, thief)
    if source == "os":
        return None, []
    caller_port = background_call(client.palloc).result(TIMEOUT)
    if source == "fixed_hook":
        monkeypatch.setattr(client, "palloc", lambda: caller_port)
    return caller_port, []


@pytest.mark.parametrize("source", ["borrowed", "explicit", "fixed_hook", "os"])
def test_temporary_listener_returns_only_its_loan(port_session, returned, monkeypatch, source):
    client, control, record = _session(port_session, "NO_LIMIT" if source == "os" else 16)
    original_row = record.read_bytes() if record.exists() else None
    with ExitStack() as stack:
        caller_port, loans = _prepare_extension_source(client, source, monkeypatch, stack)
        listening = []
        listen = socket.socket.listen

        def observe_listen(sock, *args):
            listen(sock, *args)
            listening.append(sock.getsockname()[1])

        monkeypatch.setattr(socket.socket, "listen", observe_listen)
        explicit = caller_port if source == "explicit" else None
        advertised, worker, stop = background_call(
            client.create_temporary_server, _greet, explicit
        ).result(TIMEOUT)
        actual = listening[-1]
        try:
            if source == "borrowed":
                _replacement(record, loans, actual)
                assert returned == loans[:1]
            elif caller_port is not None:
                assert actual == caller_port
            else:
                assert actual > 0
            assert advertised == actual
            _retire(client, control)
            if original_row is not None:
                assert record.read_bytes() == original_row
            with socket.create_connection((HOST, advertised), TIMEOUT) as remote:
                assert remote.recv(1) == b"!"
        finally:
            stop.set()
            worker.join(TIMEOUT)
        assert not worker.is_alive()
        assert returned == (loans if source == "borrowed" else [])
        if caller_port is not None:
            assert record.read_bytes() == original_row
            client.pfree(caller_port)
        assert not record.exists()


@pytest.mark.parametrize("source", ["borrowed", "explicit", "fixed_hook", "os"])
def test_temporary_outbound_returns_only_its_loan(
    port_session, returned, monkeypatch, source
):
    client, control, record = _session(port_session, "NO_LIMIT" if source == "os" else 16)
    original_row = record.read_bytes() if record.exists() else None
    with ExitStack() as stack:
        listener = stack.enter_context(_listener())
        caller_port, loans = _prepare_extension_source(client, source, monkeypatch, stack)
        explicit = caller_port if source == "explicit" else None
        sock, worker, stop = background_call(
            client.create_temporary_client, *listener.getsockname(), explicit
        ).result(TIMEOUT)
        remote = stack.enter_context(listener.accept()[0])
        remote.settimeout(TIMEOUT)
        actual = remote.getpeername()[1]
        try:
            assert sock.getsockname()[1] == actual
            if source == "borrowed":
                _replacement(record, loans, actual)
                assert returned == loans[:1]
            elif caller_port is not None:
                assert actual == caller_port
            else:
                assert actual > 0
            _retire(client, control)
            if original_row is not None:
                assert record.read_bytes() == original_row
            sock.sendall(b"!")
            assert remote.recv(1) == b"!"
            remote.shutdown(socket.SHUT_WR)
            worker.join(TIMEOUT)
            assert not worker.is_alive()
        finally:
            stop.set()
            sock.close()
            worker.join(TIMEOUT)
        assert not worker.is_alive()
        assert returned == (loans if source == "borrowed" else [])
        if caller_port is not None:
            assert record.read_bytes() == original_row
            client.pfree(caller_port)
        assert not record.exists()


@pytest.mark.parametrize("end", ["eof", "stop"])
def test_temporary_outbound_keeps_loan_until_stream_closes(port_session, returned, end):
    client, control, record = _session(port_session)
    with _listener() as target:
        sock, worker, stop = background_call(
            client.create_temporary_client, *target.getsockname()
        ).result(TIMEOUT)
        try:
            with target.accept()[0] as peer, sock.makefile("wb", buffering=0) as stream:
                peer.settimeout(TIMEOUT)
                port = peer.getpeername()[1]
                registration = record.read_bytes()
                _retire(client, control)
                if end == "eof":
                    peer.shutdown(socket.SHUT_WR)
                else:
                    stop.set()
                worker.join(TIMEOUT)
                assert not worker.is_alive()
                stream.write(b"A")
                assert peer.recv(1) == b"A"
                assert returned == [] and record.read_bytes() == registration
            assert returned == [port] and not record.exists()
        finally:
            stop.set()
            sock.close()
            worker.join(TIMEOUT)
    assert returned == [port]  # closing the socket again did not return a second loan


@pytest.mark.parametrize("kind", ["listener", "outbound"])
def test_extension_setup_failure_returns_replacement(port_session, returned, monkeypatch, kind):
    client, control, record = _session(port_session)
    with socket.socket() as thief, socket.socket() as refusing_peer:
        loans = _steal_first(client, monkeypatch, thief)
        if kind == "listener":
            # Invalid backlog fails listen(), AFTER the real replacement bind.
            setup = background_call(client.create_temporary_server, _greet, None, "not a backlog")
            expected = TypeError
        else:
            refusing_peer.bind((HOST, 0))  # bound but not listening
            setup = background_call(client.create_temporary_client, *refusing_peer.getsockname())
            expected = ConnectionRefusedError
        with pytest.raises(expected):
            setup.result(TIMEOUT)
        contested, replacement = loans
        assert contested != replacement and returned == [contested, replacement]
        assert not client.all_allocated_ports_list
        with socket.socket() as probe:
            probe.bind((HOST, replacement))
        _retire(client, control)
        assert not record.exists()


def _occupy_range(stack, record, except_port=None):
    row, = ast.literal_eval(record.read_text())
    held = {}
    for port in range(row["min_port"], row["max_port"] + 1):
        if port == except_port:
            continue
        sock = stack.enter_context(socket.socket())
        try:
            sock.bind((HOST, port))
        except OSError as exc:
            if (
                exc.errno not in (errno.EADDRINUSE, errno.EACCES)
                and getattr(exc, "winerror", None) not in (10013, 10048)
            ):
                raise
        else:
            held[port] = sock
    return held


@pytest.mark.parametrize("outcome", ["error", "disconnect"])
@pytest.mark.parametrize("kind", ["extension", "file"])
def test_failed_retry_cannot_return_another_owners_port(
    port_session, returned, monkeypatch, kind, outcome
):
    client, control, record = _session(port_session)
    retry, resume = threading.Event(), threading.Event()
    alloc = client.palloc

    def before_retry():
        retry.set()
        assert resume.wait(TIMEOUT * 3)
        if outcome == "error":
            raise OSError(errno.EIO, "replacement acquisition failed")

    with ExitStack() as stack:
        thief = stack.enter_context(socket.socket())
        loans = _steal_first(client, monkeypatch, thief, before_retry)
        if kind == "extension":
            setup = background_call(client.create_temporary_server, _greet)
        else:
            setup = background_call(
                client.file_transfer_client_recv_server_start,
                "peer", client.client_socket, "/file x 27",
            )
        try:
            assert retry.wait(TIMEOUT)
            first, = loans
            assert returned == [first] and not client.all_allocated_ports_list
            _occupy_range(stack, record, except_port=first)
            thief.close()
            assert background_call(alloc).result(TIMEOUT) == first  # independent public loan
            if outcome == "disconnect":
                _retire(client, control)
                port_session[1]("NO_LIMIT")  # old retry must not adopt this session
        finally:
            resume.set()
        if outcome == "error":
            with pytest.raises(OSError, match="replacement acquisition failed"):
                setup.result(TIMEOUT)
        elif kind == "extension":
            with pytest.raises(RuntimeError, match="No available port"):
                setup.result(TIMEOUT)
        else:
            assert setup.result(TIMEOUT) is None
        if outcome == "error":
            assert client.all_allocated_ports_list == [first]
            _retire(client, control)
        assert returned == [first] and record.exists()
        client.pfree(first)
        assert not record.exists()


@pytest.mark.parametrize("disconnect", [False, True], ids=["external-release", "control-eof"])
def test_retry_while_entire_range_is_occupied(port_session, returned, monkeypatch, disconnect):
    client, control, record = _session(port_session)
    with ExitStack() as stack:
        held = _occupy_range(stack, record)
        first, available, *_ = held
        held[first].close()  # the only candidate that can pass the first probe
        loans = _steal_first(client, monkeypatch, stack.enter_context(socket.socket()))
        probed = threading.Event()
        bind = socket.socket.bind

        def observe_bind(sock, addr):
            try:
                return bind(sock, addr)
            except OSError:
                if returned == [first] and addr == (HOST, available):
                    probed.set()
                raise

        monkeypatch.setattr(socket.socket, "bind", observe_bind)
        setup = background_call(client.create_temporary_server, _greet)
        assert probed.wait(TIMEOUT) and not setup.done()
        assert loans == returned == [first] and not client.all_allocated_ports_list
        if disconnect:
            _retire(client, control)
            with pytest.raises(RuntimeError, match="No available port"):
                setup.result(TIMEOUT)
            assert returned == [first] and not record.exists()
            return
        held[available].close()  # no pfree or condition notification
        actual, thread, stop = setup.result(TIMEOUT)
        try:
            assert actual == available
            with socket.create_connection((HOST, actual), TIMEOUT) as remote:
                assert remote.recv(1) == b"!"
        finally:
            stop.set()
            thread.join(TIMEOUT)
        assert not thread.is_alive() and returned == [first, available]
        _retire(client, control)
        assert not record.exists()
