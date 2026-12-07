"""Isolated fake gates for the managed SUPRA listener and profile boundary."""

from __future__ import annotations

import errno
import io
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import criba_shadow_main as launcher


class FakeListener:
    def __init__(self, *, busy: bool = False) -> None:
        self.address: tuple[str, int] | None = None
        self.closed = False
        self.busy = busy
        self.backlog: int | None = None
        self.options: list[tuple[int, int, int]] = []

    def setsockopt(self, level: int, option: int, value: int) -> None:
        self.options.append((level, option, value))

    def bind(self, address: tuple[str, int]) -> None:
        self.address = (address[0], address[1] or 43123)
        if self.busy:
            raise OSError(errno.EADDRINUSE, "simulated busy address")

    def getsockname(self) -> tuple[str, int]:
        assert self.address is not None
        return self.address

    def listen(self, backlog: int) -> None:
        assert self.address is not None
        self.backlog = backlog

    def close(self) -> None:
        self.closed = True


def test_prebound_listener_kept_open_and_pinned_conflict_never_falls_back(monkeypatch):
    allocated = []

    def socket_factory(*_args):
        listener = FakeListener(busy=True)
        allocated.append(listener)
        return listener

    monkeypatch.setattr(launcher.socket, "socket", socket_factory)
    with pytest.raises(OSError, match="simulated busy"):
        launcher._reserve_loopback_listener(43111, fallback=False)
    assert len(allocated) == 1
    assert allocated[0].address == ("127.0.0.1", 43111)
    assert allocated[0].closed

    def free_socket(*_args):
        listener = FakeListener()
        allocated.append(listener)
        return listener

    monkeypatch.setattr(launcher.socket, "socket", free_socket)
    reserved = launcher._reserve_loopback_listener()
    assert reserved.getsockname() == ("127.0.0.1", 43123)
    assert reserved.backlog == launcher.socket.SOMAXCONN
    expected = (
        launcher.socket.SO_EXCLUSIVEADDRUSE if os.name == "nt" else launcher.socket.SO_REUSEADDR
    )
    assert reserved.options == [(launcher.socket.SOL_SOCKET, expected, 1)]
    assert not reserved.closed
    reserved.close()


def test_windows_reservation_sets_exclusive_flag_before_bind(monkeypatch):
    class ExclusiveListener(FakeListener):
        def bind(self, address):
            assert self.options == [(31, 32, 1)]
            super().bind(address)

    listener = ExclusiveListener()
    monkeypatch.setattr(launcher, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(
        launcher,
        "socket",
        SimpleNamespace(
            AF_INET=21,
            SOCK_STREAM=22,
            SOL_SOCKET=31,
            SO_EXCLUSIVEADDRUSE=32,
            SOMAXCONN=512,
            socket=lambda family, kind: listener,
        ),
    )
    assert launcher._reserve_loopback_listener() is listener
    assert not listener.closed


def test_restart_retry_uses_the_same_pinned_port_only(monkeypatch):
    attempts = []
    waits = []
    listener = FakeListener()

    def reserve(port, *, fallback):
        attempts.append((port, fallback))
        if len(attempts) == 1:
            raise OSError(errno.EADDRINUSE, "previous connection active")
        return listener

    times = iter((0.0, 0.1))
    monkeypatch.setattr(launcher, "_reserve_loopback_listener", reserve)
    monkeypatch.setattr(
        launcher,
        "time",
        SimpleNamespace(
            monotonic=lambda: next(times),
            sleep=waits.append,
        ),
    )
    assert launcher._reserve_pinned_listener(43123) is listener
    assert attempts == [(43123, False), (43123, False)]
    assert waits == [0.25]


def install_fake_service(monkeypatch, storage: Path):
    enter = threading.Event()
    finish = threading.Event()
    started_sockets = []

    class Config:
        def __init__(self, _app, *, host, port, log_level, use_colors, timeout_graceful_shutdown):
            assert host == "127.0.0.1"
            assert port == 43123
            assert log_level == "warning"
            assert use_colors is False
            assert timeout_graceful_shutdown == 10

    class Server:
        def __init__(self, config):
            self.config = config
            self.started = False
            self.should_exit = False

        def run(self, sockets=None):
            started_sockets.extend(sockets or [])
            assert all(not listener.closed for listener in started_sockets)
            self.started = True
            enter.set()
            finish.wait(timeout=5)

    monkeypatch.setitem(sys.modules, "uvicorn", SimpleNamespace(Config=Config, Server=Server))
    monkeypatch.setitem(
        sys.modules,
        "supra_agentic.service",
        SimpleNamespace(app=object(), state_manager=SimpleNamespace(storage_dir=storage)),
    )
    monkeypatch.setattr(Path, "mkdir", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(launcher, "ensure_streams", lambda _path: ())
    return enter, finish, started_sockets


def test_managed_handoff_readiness_and_truthful_shutdown_use_same_socket(monkeypatch):
    profile = Path("/fixture-profile")
    storage = profile / "supra_state"
    listener = FakeListener()
    listener.bind(("127.0.0.1", 0))
    monkeypatch.setenv("SUPRA_ENDPOINT", "fixture-old")
    monkeypatch.setenv("SUPRA_STORAGE_DIR", "fixture-old")
    monkeypatch.setenv("SUPRA_USE_MODEL", "fixture-old")
    enter, finish, handed = install_fake_service(monkeypatch, storage)
    calls = []

    def health(endpoint, **_kwargs):
        assert enter.is_set()
        assert handed == [listener]
        assert not listener.closed
        assert os.getenv("SUPRA_ENDPOINT") == "fixture-old"
        calls.append(("health", endpoint))
        return True

    def pin(root, port):
        assert os.getenv("SUPRA_ENDPOINT") == "fixture-old"
        calls.append(("pin", root, port))

    monkeypatch.setattr(launcher, "_read_managed_port", lambda root: None)
    monkeypatch.setattr(launcher, "_pin_managed_port", pin)
    monkeypatch.setattr(launcher, "_reserve_loopback_listener", lambda *_args, **_kw: listener)
    monkeypatch.setattr(launcher, "health_ok", health)
    server = launcher.SupraServer(None, storage, profile / "supra.log", managed_profile=profile)
    try:
        assert server.start(wait_s=2.0) == (True, "http://127.0.0.1:43123")
        assert os.getenv("SUPRA_ENDPOINT") == "http://127.0.0.1:43123"
        assert os.getenv("SUPRA_USE_MODEL") == "false"
        assert calls == [("health", "http://127.0.0.1:43123"), ("pin", profile, 43123)]
        assert not server.stop(wait_s=0.01)
        assert not listener.closed
        assert server._server is not None and server._server.should_exit
        assert server.start(wait_s=0.01)[0] is False
        assert len(calls) == 2  # A still-alive, shutting-down service is not ready.
    finally:
        finish.set()
        assert server.stop(wait_s=1.0)
    assert listener.closed


def test_managed_pinned_conflict_does_not_probe_borrow_or_publish(monkeypatch):
    profile = Path("/fixture-profile")
    monkeypatch.setenv("SUPRA_ENDPOINT", "fixture-old")
    monkeypatch.setenv("SUPRA_STORAGE_DIR", "fixture-old")
    monkeypatch.setenv("SUPRA_USE_MODEL", "fixture-old")
    _entered, _finish, handed = install_fake_service(monkeypatch, profile / "supra_state")
    monkeypatch.setattr(launcher, "_read_managed_port", lambda root: 43123)

    def no_fallback(port):
        assert port == 43123
        raise OSError(errno.EADDRINUSE, "simulated port collision")

    monkeypatch.setattr(launcher, "_reserve_pinned_listener", no_fallback)
    monkeypatch.setattr(
        launcher, "health_ok", lambda *_a, **_kw: pytest.fail("unwanted health probe")
    )
    server = launcher.SupraServer(
        None, profile / "supra_state", profile / "supra.log", managed_profile=profile
    )
    ok, detail = server.start()
    assert not ok and "No se cambiará el origen" in detail
    assert os.getenv("SUPRA_ENDPOINT") == "fixture-old"
    assert handed == []
    assert server.stop()


def test_port_marker_is_created_once_and_reused_without_overwriting(monkeypatch):
    profile = Path("/fixture-profile")
    marker = profile / launcher.SUPRA_PORT_NAME
    staged = profile / ".fixture-port-temp"
    monkeypatch.setattr(launcher, "_managed_port_path", lambda root: marker)
    file_contents: dict[Path, bytes] = {}
    events = []

    class Temp(io.BytesIO):
        name = str(staged)

        def __exit__(self, *_args):
            file_contents[staged] = self.getvalue()
            return super().__exit__(*_args)

        def fileno(self):
            return 500

    def read(path, mode):
        assert path == marker and mode == "rb"
        if path not in file_contents:
            raise FileNotFoundError
        return io.BytesIO(file_contents[path])

    def replace(src, dst):
        assert (src, dst) == (staged, marker)
        events.append("replace")
        file_contents[dst] = file_contents.pop(src)

    fake_os = SimpleNamespace(
        name="nt",
        fsync=lambda fd: events.append(("fsync", fd)),
        replace=replace,
    )
    monkeypatch.setattr(Path, "open", read)
    monkeypatch.setattr(Path, "exists", lambda path: path in file_contents)
    monkeypatch.setattr(Path, "is_file", lambda path: path in file_contents)
    monkeypatch.setattr(Path, "is_symlink", lambda path: False)
    monkeypatch.setattr(launcher, "os", fake_os)
    monkeypatch.setattr(launcher.tempfile, "NamedTemporaryFile", lambda **_kwargs: Temp())

    assert launcher._read_managed_port(profile) is None
    launcher._pin_managed_port(profile, 43123)
    assert events == [("fsync", 500), "replace"]
    assert launcher._read_managed_port(profile) == 43123
    launcher._pin_managed_port(profile, 43123)
    assert events == [("fsync", 500), "replace"]
    with pytest.raises(RuntimeError, match="puerto de SUPRA cambió"):
        launcher._pin_managed_port(profile, 43124)
    file_contents[marker] = b"SUPRA_PORT_V1 43123\ntrailing bytes\n"
    with pytest.raises(RuntimeError, match="no es válido"):
        launcher._read_managed_port(profile)


@pytest.mark.parametrize("phase", ["profile", "lock"])
def test_early_failure_is_actionable_without_disclosing_absolute_paths(monkeypatch, phase):
    events = []

    def raise_private():
        raise PermissionError("/private/profile/path")

    monkeypatch.setattr(launcher, "_startup_trace", lambda *_args: None)
    monkeypatch.setattr(
        launcher, "_fatal", lambda title, detail: events.append((title, detail)) or 2
    )
    if phase == "profile":
        monkeypatch.setattr(launcher, "data_root", raise_private)
    else:
        monkeypatch.setattr(launcher, "data_root", lambda: Path("/private/profile/path"))
        monkeypatch.setattr(launcher, "acquire_single_instance", lambda _root: raise_private())
    assert launcher.main() == 2
    title, detail = events[0]
    assert ("datos" if phase == "profile" else "Bloqueo") in title
    assert "PermissionError" in detail
    assert "/private" not in detail


def test_main_keeps_writer_lock_after_unconfirmed_stop(monkeypatch):
    root = Path("/fixture-profile")
    trace = []
    fatals = []

    class Application:
        @staticmethod
        def instance():
            return Application()

        def setApplicationName(self, _name):
            pass

        def exec(self):
            return 0

    class Window:
        def __init__(self, *, database):
            assert database == str(root / "criba.sqlite3")

        def __getattr__(self, _name):
            return lambda: False

    class Server:
        def __init__(self, endpoint, storage, log_path, *, managed_profile=None):
            assert endpoint is None and storage == root / "supra_state"
            assert managed_profile == root
            assert log_path == root / "logs" / launcher.SUPRA_LOG_NAME

        def start(self):
            return True, "http://127.0.0.1:43123"

        def stop(self):
            return False

    monkeypatch.setenv("CRIBASHADOW_HOME", "fixture-old")
    monkeypatch.delenv("SUPRA_ENDPOINT", raising=False)
    monkeypatch.delenv("CRIBASHADOW_BUNDLE_PROBE", raising=False)
    monkeypatch.setattr(launcher, "data_root", lambda: root)
    monkeypatch.setattr(launcher, "acquire_single_instance", lambda _root: (True, ""))
    monkeypatch.setattr(
        launcher, "release_single_instance", lambda _root: pytest.fail("released busy lock")
    )
    monkeypatch.setattr(launcher, "wire_import_paths", lambda: None)
    monkeypatch.setattr(launcher, "open", lambda *_a, **_kw: io.StringIO(), raising=False)
    monkeypatch.setattr(Path, "mkdir", lambda *_a, **_kw: None)
    monkeypatch.setattr(launcher, "_startup_trace", lambda _r, msg: trace.append(msg))
    monkeypatch.setattr(
        launcher, "_fatal", lambda title, detail: fatals.append((title, detail)) or 2
    )
    monkeypatch.setattr(launcher, "SupraServer", Server)
    monkeypatch.setitem(sys.modules, "criba", SimpleNamespace())
    monkeypatch.setitem(
        sys.modules,
        "criba.ui",
        SimpleNamespace(actions=SimpleNamespace(on_restore_latest_supra=lambda _: None)),
    )
    monkeypatch.setitem(sys.modules, "PySide6.QtWidgets", SimpleNamespace(QApplication=Application))
    monkeypatch.setitem(sys.modules, "shadow_window", SimpleNamespace(ShadowWindow=Window))
    assert launcher.main() == 2
    assert "supra:shutdown-unconfirmed" in trace
    assert fatals[0][0] == "Cierre de SUPRA no confirmado"


def test_loopback_readiness_never_needs_urllib_opener_or_follows_redirect(monkeypatch):
    import urllib.request
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    accesses = []

    class Service(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            accesses.append(self.path)
            self.send_response(302 if len(accesses) > 1 else 200)
            if len(accesses) > 1:
                self.send_header("Location", "/different")
            self.end_headers()
            if len(accesses) == 1:
                self.wfile.write(
                    b'{"status":"healthy","service":"supra-agentic-taskmaster","storage":{}}'
                )

    monkeypatch.setattr(urllib.request, "build_opener",
                        lambda *_: pytest.fail("A frozen opener is not needed for HTTP."))
    with ThreadingHTTPServer(("127.0.0.1", 0), Service) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            endpoint = f"http://127.0.0.1:{server.server_port}"
            assert launcher.health_ok(endpoint)
            assert not launcher.health_ok(endpoint)
            assert accesses == ["/health", "/health"]
        finally:
            server.shutdown()
            thread.join(timeout=3)
