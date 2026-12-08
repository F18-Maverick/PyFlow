import shutil
import socket
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path

import pytest
from helpers import free_port, isolate_instance_files

import PyFlow.command_control_extension_tcp as ctl
from PyFlow.network_api import connect_tcp
from PyFlow.network_api.connect_tcp import TCP_Client_Base, TCP_Server_Base
from PyFlow.network_api.connect_udp import UDP


@pytest.fixture
def server(monkeypatch, tmp_path):
    """Create a TCP_Server_Base and inject into command_control_extension_tcp.server_instance.

    Use this fixture when a test only needs a server instance.
    """
    s = TCP_Server_Base(host="127.0.0.1", port=free_port(), is_extend_command=True)
    isolate_instance_files(s, tmp_path, "server")
    monkeypatch.setattr(ctl, "server_instance", s)
    try:
        yield s
    finally:
        s.stop()


@pytest.fixture
def client(monkeypatch, tmp_path):
    """Create a TCP_Client_Base and inject into command_control_extension_tcp.client_instance.

    Use this fixture when a test only needs a client instance.
    """
    c = TCP_Client_Base(
        host="127.0.0.1", port=free_port(), client_host="127.0.0.1", is_extend_command=True
    )
    isolate_instance_files(c, tmp_path, "client")
    monkeypatch.setattr(ctl, "client_instance", c)
    try:
        yield c
    finally:
        c.close()


@pytest.fixture
def server_client(monkeypatch, tmp_path):
    """Create both server and client and inject both module globals.

    Use this when a test requires both sides present.
    """
    s = TCP_Server_Base(host="127.0.0.1", port=free_port(), is_extend_command=True)
    c = TCP_Client_Base(
        host="127.0.0.1", port=free_port(), client_host="127.0.0.1", is_extend_command=True
    )
    isolate_instance_files(s, tmp_path, "server")
    isolate_instance_files(c, tmp_path, "client")
    monkeypatch.setattr(ctl, "server_instance", s)
    monkeypatch.setattr(ctl, "client_instance", c)
    try:
        yield s, c
    finally:
        try:
            c.close()
        finally:
            s.stop()


@pytest.fixture
def udp_server():
    """A UDP endpoint with a no-op callback, actively listening on a dynamic port."""
    s = UDP("127.0.0.1", 0)
    s.listen(lambda data, addr: None)
    try:
        yield s
    finally:
        s.close()


@pytest.fixture
def udp_client():
    """A UDP client endpoint bound to a dynamic port, not listening."""
    c = UDP("127.0.0.1", 0)
    try:
        yield c
    finally:
        c.close()


@pytest.fixture
def isolated_tcp_files(tmp_path, monkeypatch):
    """Keep real registries and progress files out of the protocol installation."""
    table = Path(connect_tcp.__file__).with_name("decode_command_table.json")
    shutil.copyfile(table, tmp_path / table.name)
    monkeypatch.setattr(connect_tcp, "__file__", str(tmp_path / "connect_tcp.py"))


@pytest.fixture
def port_session(isolated_tcp_files):
    """Create an unconnected Client and a peer for its range announcements."""
    with socket.socket() as listener, ThreadPoolExecutor(1) as dialer, ExitStack() as peers:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(5)
        host, port = listener.getsockname()
        client = TCP_Client_Base(
            host=host,
            port=port,
            client_host=host,
            is_extend_command=True,
            is_input_command_in_console=False,
            is_enable_encrypto=False,
            is_wait_server=False,
            is_print_log=False,
        )

        def connect_peer(policy=None):
            connected = dialer.submit(client.connect)
            peer = peers.enter_context(listener.accept()[0])
            peer.settimeout(5)
            with peer.makefile("rb") as stream:
                assert stream.readline() == b"/crypto_mode 0\n"
            peer.sendall(b"/crypto_mode 0\n")
            assert connected.result(timeout=5)
            if policy is not None:
                peer.sendall(f"/client_alloc_port_range {policy}\n".encode())
            return peer

        try:
            yield client, connect_peer
        finally:
            client.close()
