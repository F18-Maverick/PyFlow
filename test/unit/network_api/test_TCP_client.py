

from PyFlow.network_api.connect_tcp import CommandNotFoundError, TCP_Client_Base


def test_tcp_client_init():
    client = TCP_Client_Base(
        host="127.0.0.1", port=65003, client_host="127.0.0.1", is_extend_command=True
    )
    assert client.host == "127.0.0.1"
    assert client.port == 65003  # noqa: PLR2004
    assert callable(client.connect)
    assert client.is_enable_encrypto is True
    assert client.is_custom_keys is None
    assert client.recv_messages_chunk_len == 4096  # noqa: PLR2004
    assert client.file_transfer_chunk_len == 65536  # noqa: PLR2004
    assert client.is_enable_file_transfer_progress_bar is True
    assert client.is_enable_real_time_network_speed is True
    assert client.file_recv_progress == {}
    assert client.file_upload_progress == {}
    assert client.upload_network_speed is None
    assert client.recv_network_speed is None

import errno  # noqa: E402
import socket  # noqa: E402
import threading  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

from PyFlow.network_api import connect_tcp as _connect_tcp  # noqa: E402


def _client(**kwargs):
    options = {"host": "127.0.0.1", "port": 65004, "client_host": "127.0.0.1"}
    options.update(kwargs)
    return TCP_Client_Base(is_extend_command=True, **options)


def test_eacces_is_a_local_port_conflict_only_on_windows(monkeypatch):
    error = OSError(errno.EACCES, "access denied")
    assert _connect_tcp._is_local_port_conflict(error) is (_connect_tcp.os.name == "nt")
    assert not _connect_tcp._should_fallback_local_port(None, error)
    assert not _connect_tcp._should_fallback_local_port(0, error)

    with monkeypatch.context() as patch:
        patch.setattr(_connect_tcp.os, "name", "nt")
        assert _connect_tcp._is_local_port_conflict(error)
        assert _connect_tcp._should_fallback_local_port(49152, error)


def test_console_custom_command_matches_the_whole_first_token(monkeypatch):
    """Reach a console handler registered as ``/mycmd``.

    The lookup used to key on the line's first *character* ("/"), so no
    registered console command could ever match and every line was sent as
    chat text.
    """
    client = _client()
    seen = []
    assert client.register_command(
        "/mycmd", lambda sock, addr, cmd: seen.append(cmd), "client"
    ) is None
    client.running = True
    sent = []
    monkeypatch.setattr(client, "send_message", lambda sock, msg: sent.append(msg))
    monkeypatch.setattr(client, "close", lambda: None)
    monkeypatch.setattr(_connect_tcp.time, "sleep", lambda seconds: None)

    lines = iter(["/mycmd hello"])

    def fake_input():
        try:
            return next(lines)
        except StopIteration:
            raise EOFError from None

    monkeypatch.setattr("builtins.input", fake_input)
    client.interactive_mode()

    assert seen == ["/mycmd hello"]
    assert "/mycmd hello" not in sent  # not forwarded to the server as chat


def test_transfers_console_prints_local_records_with_logging_disabled(tmp_path, monkeypatch, capsys):
    import json

    client = _client(is_print_log=False, is_enable_encrypto=False)
    for attr in ("messages_log_file", "events_log_file", "sent_messages_log_file",
                 "sent_events_log_file", "file_trans_progress_file"):
        setattr(client, attr, str(tmp_path / f"{attr}.json"))
    client.file_recv_progress[22] = [9, 9, None, "/recv/完整.bin", ("127.0.0.1", 65004)]
    client.running = True
    lines = iter(["  /TrAnSfErS  ", '/transfers "'])

    def input_line():
        try:
            return next(lines)
        except StopIteration:
            client.running = False
            return ""

    monkeypatch.setattr("builtins.input", input_line)
    client.interactive_mode()
    output = capsys.readouterr().out
    view, end = json.JSONDecoder().raw_decode(output)
    row, = view["memory"]["downloading"]
    assert row["path"] == "/recv/完整.bin" and row["transferred"] == row["total"] == 9
    assert view["persisted"]["status"] == "missing"
    # Unsupported arguments, including an unmatched quote, remain local usage.
    assert "/transfers" in output[end:]


def test_multiple_file_keeps_the_semaphore_slot_during_the_transfer(monkeypatch):
    """Cap concurrent ``/multiple_file`` sends at ``max_thread_num``.

    The slot must be held while the worker runs instead of being released
    right after its thread is started.
    """
    client = _client(max_thread_num=1)
    started = threading.Event()
    release = threading.Event()

    def fake_worker(message, file_folder_abspath):
        started.set()
        release.wait(5)

    monkeypatch.setattr(client, "file_transfer_client_recv_client_start", fake_worker)
    try:
        client.multiple_file_transfer_client_recv_client_start("/multiple_file a.txt b.txt")
        assert started.wait(5), "the first transfer never started"
        assert client.file_semaphore.acquire(blocking=False) is False, (
            "the semaphore was free while a transfer was running"
        )
    finally:
        release.set()


@pytest.fixture
def isolated_control_files(tmp_path, monkeypatch):
    table = Path(_connect_tcp.__file__).with_name("decode_command_table.json")
    (tmp_path / table.name).write_bytes(table.read_bytes())
    monkeypatch.setattr(_connect_tcp, "__file__", str(tmp_path / "connect_tcp.py"))


def test_close_before_connect_keeps_the_client_closed(isolated_control_files, monkeypatch):
    """A terminal refusal must not even construct the first control socket."""
    client = _client(is_wait_server=False, is_enable_encrypto=False)
    try:
        client.close()
        with monkeypatch.context() as patch:
            patch.setattr(socket, "socket", lambda *args: pytest.fail("terminal client dialed"))
            assert client.connect() is False
        assert client.running is False
        assert client.client_socket is None
    finally:
        client.close()


@pytest.mark.parametrize(
    "error", [ConnectionRefusedError, socket.timeout], ids=["refused", "timeout"]
)
@pytest.mark.parametrize("wait_server", [False, True], ids=["single-attempt", "retry"])
def test_connect_retry_sequence(isolated_control_files, monkeypatch, error, wait_server):
    client = _client(is_wait_server=wait_server, is_enable_encrypto=False, is_print_log=False)
    trace = []
    wait_for = threading.Condition.wait_for
    caller = threading.current_thread()

    def dial(sock, address):
        trace.append(("dial", address))
        if len(trace) == 1:
            raise error()
        raise OSError(errno.ENETUNREACH, "end of probe")  # bounded even without backoff

    def timed_wait_for(condition, predicate, timeout=None):
        if threading.current_thread() is caller:
            # Record the requested backoff, not wait() calls for its remaining time.
            trace.append(("wait", timeout))
            if timeout != 1:
                pytest.fail(f"unexpected retry interval: {timeout}")
        return wait_for(condition, predicate, timeout)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(socket.socket, "connect", dial)
            patch.setattr(threading.Condition, "wait_for", timed_wait_for)
            assert client.connect() is False
        attempt = ("dial", (client.host, client.port))
        assert trace == ([attempt, ("wait", 1), attempt] if wait_server else [attempt])
    finally:
        client.close()


# ---- call_extension_functions ----------------------------------------------


def test_call_extension_functions_passes_this_clients_own_context():
    """A command registered for the console runs from code, line unchanged."""
    client = _client()
    client.client_port = 40000
    seen = []
    client.register_command(
        "/mycmd", lambda sock, addr, cmd: seen.append((sock, addr, cmd)) or "done", "client"
    )

    assert client.call_extension_functions("/mycmd hello") == "done"
    assert seen == [(client.client_socket, "127.0.0.1:40000", "/mycmd hello")]


def test_call_extension_functions_finds_the_inbound_group_case_insensitively():
    """A handler for the lines the server sends is reachable by its name too."""
    client = _client()
    seen = []
    client.register_command("/inbound", lambda sock, addr, cmd: seen.append(cmd), "server")

    client.call_extension_functions("/INBOUND x y")

    assert seen == ["/INBOUND x y"]


def test_call_extension_functions_prefers_the_console_group():
    """The console group wins a name both groups register."""
    client = _client()
    client.register_command("/dup", lambda sock, addr, cmd: "console", "client")
    client.register_command("/dup", lambda sock, addr, cmd: "inbound", "server")

    assert client.call_extension_functions("/dup") == "console"


def test_call_extension_functions_runs_synchronously():
    """``run_in_thread`` belongs to the dispatch paths, not to a direct call."""
    client = _client()
    seen = []
    client.register_command(
        "/slow", lambda sock, addr, cmd: seen.append(cmd), "client", run_in_thread=True
    )

    client.call_extension_functions("/slow now")

    assert seen == ["/slow now"]  # finished before the call returned


def test_call_extension_functions_rejects_unregistered_commands():
    """An unknown first token raises, and the message names the line."""
    client = _client()
    client.register_command("/known", lambda sock, addr, cmd: None, "client")

    with pytest.raises(CommandNotFoundError) as exc:
        client.call_extension_functions("/ghost arg")
    assert "/ghost arg" in str(exc.value)
    with pytest.raises(CommandNotFoundError):  # an empty line selects nothing
        client.call_extension_functions("   ")


@pytest.mark.parametrize("replace_before_driver", [True, False], ids=["submitted", "waiting"])
def test_forward_pending_pairs_do_not_follow_a_replacement_socket(
    replace_before_driver, tmp_path, monkeypatch, capsys
):
    client = _client(is_enable_encrypto=False, is_forward_one_to_one=True, max_thread_num=1)
    path = tmp_path / "unscheduled.bin"
    path.write_bytes(b"not admitted")
    client.file_trans_progress_file = str(tmp_path / "progress.json")
    entered, proceed, waiting, done = (threading.Event() for _ in range(4))
    driver, acquire = client._forward_driver, client.file_semaphore.acquire

    def observe_driver(*args, **kwargs):
        entered.set()
        try:
            assert proceed.wait(5)
            return driver(*args, **kwargs)
        finally:
            done.set()

    def observe_acquire(*args, **kwargs):
        waiting.set()
        return acquire(*args, **kwargs)

    monkeypatch.setattr(client, "_forward_driver", observe_driver)
    monkeypatch.setattr(client.file_semaphore, "acquire", observe_acquire)
    old, wire = socket.socketpair()
    new, new_wire = socket.socketpair()
    with old, wire, new, new_wire, client.file_semaphore:
        client.running, client.client_socket = True, old
        try:
            client.forward_file_console(f'''/forward_file "{path}" "('127.0.0.1', 6010)"''')
            assert entered.wait(5)
            if not replace_before_driver:
                proceed.set()
                assert waiting.wait(5)
            client.client_socket = new  # Old socket is still open; identity matters.
            proceed.set()
            assert done.wait(5)  # Does not require the occupied slot to be released.
            assert "cancel" in capsys.readouterr().out.lower()
            assert client._fid_alloc._counter == 0 and not client.file_upload_progress
            assert not (tmp_path / "progress.json").exists()
            for peer in (wire, new_wire):
                peer.setblocking(False)
                with pytest.raises(BlockingIOError):
                    peer.recv(1)
        finally:
            client.running = False
            proceed.set()
