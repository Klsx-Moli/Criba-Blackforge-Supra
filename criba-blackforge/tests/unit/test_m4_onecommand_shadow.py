"""M4 - Tests del one-command real (launcher y CLI reales, no mocks de backend).

Cada test ejecuta componentes REALES del launcher (criba_shadow_main.py,
SupraServer, acquire_single_instance, health_ok) midiendo comportamiento
observable: health real, puerto, single-instance, shutdown limpio,
recuperacion tras restart.

Nota sobre el entorno de test: abrir la QApplication completa requiere display
y bloquearía el test (UI real). Por eso los tests A-G validan el BACKEND SUPRA
real y las políticas del launcher directamente sobre los objetos reales, y el
test D valida el cierre del proceso real del backend. El test E valida el CLI
entry real (`criba gui`) capturando el fallo de forma determinista.

Evidencia: assertions respaldadas por resultado real de procesos/subprocesos.
"""
from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

CRIBA_ROOT = Path(__file__).resolve().parents[2]
if str(CRIBA_ROOT) not in sys.path:
    sys.path.insert(0, str(CRIBA_ROOT))
TEST_PYTHON = Path(os.environ.get("CRIBA_M4_TEST_PYTHON", sys.executable))

import criba_shadow_main as launcher  # noqa: E402


@pytest.fixture
def isolated_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    return home


def _run_code(code: str, *, home: Path, timeout: float = 50) -> subprocess.CompletedProcess:
    """Every real server uses a fresh process, storage and no-model config."""
    env = {key: os.environ[key] for key in (
        "PATH", "SystemRoot", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
        "TMP", "TEMP", "LANG", "LC_ALL",
    ) if key in os.environ}
    env.update(
        CRIBASHADOW_HOME=str(home), HOME=str(home), USERPROFILE=str(home),
        LOCALAPPDATA=str(home / "local"), APPDATA=str(home / "roaming"),
        CRIBA_MODEL_CONFIG=str(home / "no-model.json"), SUPRA_USE_MODEL="false",
        PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1",
    )
    return subprocess.run(
        [str(TEST_PYTHON), "-c", code], capture_output=True, text=True, timeout=timeout,
        env=env, cwd=str(CRIBA_ROOT),
    )


@pytest.mark.parametrize("scenario", ["A", "B", "C", "D"])
def test_real_launcher_server_lifecycle_without_hardcoded_venv(isolated_home, scenario):
    result = _run_code(
        f"scenario = {scenario!r}\n" + """
import socket
import criba_shadow_main as m

m.wire_import_paths()
root = m.data_root()
owned, reason = m.acquire_single_instance(root)
assert owned, reason
holder = None
try:
    if scenario == 'B':
        # Explicit preference is not a managed pin; it may choose a new origin.
        holder = socket.socket()
        holder.bind(('127.0.0.1', 0))
        holder.listen(1)
        requested = f'http://127.0.0.1:{holder.getsockname()[1]}'
        owner = m.SupraServer(requested, root/'supra_state', root/'server.log')
    else:
        requested = None
        owner = m.SupraServer(None, root/'supra_state', root/'server.log', managed_profile=root)
    try:
        ok, endpoint = owner.start(wait_s=12.0)
        assert ok, endpoint
        assert m.health_ok(endpoint), endpoint
        if scenario == 'B':
            assert endpoint != requested, 'el puerto ajeno fue adoptado'
        if scenario == 'C':
            other_store = root/'must-not-write'
            borrower = m.SupraServer(endpoint, other_store, root/'other.log')
            reused, used = borrower.start(wait_s=8.0)
            assert reused and used == endpoint and borrower._thread is None
            assert not other_store.exists()
            assert borrower.stop() and m.health_ok(endpoint)
        assert owner._thread is not None and owner._thread.is_alive()
    finally:
        assert owner.stop(), 'el servidor no se detuvo'
    assert not owner._thread.is_alive() and not m.health_ok(endpoint, timeout=0.25)
    if scenario == 'D':
        assert not (root/'supra.pid').exists()
finally:
    if holder is not None:
        holder.close()
    m.release_single_instance(root)
print('LIFECYCLE_OK', scenario)
""",
        home=isolated_home,
    )
    assert result.returncode == 0, result.stderr[-2500:]
    assert f"LIFECYCLE_OK {scenario}" in result.stdout


# ---------------------------------------------------------------------------
# E. Env requerida ausente -> fallo temprano con mensaje accionable
# ---------------------------------------------------------------------------
def test_E_missing_env_fails_early_with_actionable_message(monkeypatch):
    """`criba gui` valida que el launcher existe; si falta, exit code 2 + mensaje
    accionable (no BLACKFORGE en el path).
    """
    import io
    import contextlib
    import criba.cli as cli

    real_is_file = Path.is_file
    target = (CRIBA_ROOT / "criba_shadow_main.py").resolve()

    def fake_is_file(self):
        if self.resolve() == target:
            return False
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", fake_is_file)
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        code = cli.main(["gui"])
    assert code == 2
    err = buf.getvalue()
    assert "BLACKFORGE" not in err.upper(), "no debe mencionar BLACKFORGE en arranque"
    assert "Shadow" in err or "shadow" in err.lower(), f"mensaje no accionable: {err[-300:]}"


# ---------------------------------------------------------------------------
# F. BLACKFORGE ausente/sin key -> CRIBA+SUPRA siguen operativos
# ---------------------------------------------------------------------------
def test_F_blackforge_blocked_backend_still_works(isolated_home):
    """Con BLACKFORGE forzando fallo al importar, SUPRA arranca y /health pasa."""
    root = launcher.data_root()
    code = (
        "import sys, os, importlib.abc, importlib.util\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(CRIBA_ROOT)!r})\n"
        "os.environ['CRIBASHADOW_HOME'] = " + repr(str(isolated_home)) + "\n"
        "os.environ['SUPRA_USE_MODEL'] = 'false'\n"
        "class _FailingLoader(importlib.abc.Loader):\n"
        "    def create_module(self, spec): return None\n"
        "    def exec_module(self, module): raise RuntimeError('blackforge corrupto')\n"
        "class _FailingFinder(importlib.abc.MetaPathFinder):\n"
        "    def find_spec(self, name, path, target=None):\n"
        "        bf = ['blackforge','criba.blackforge_agentic','criba.blackforge_gui']\n"
        "        if any(name == m or name.startswith(m+'.') for m in bf):\n"
        "            return importlib.util.spec_from_loader(name, _FailingLoader())\n"
        "        return None\n"
        "sys.meta_path.insert(0, _FailingFinder())\n"
        "import criba_shadow_main as m\n"
        "m.wire_import_paths()\n"
        "root = m.data_root()\n"
        "port = m.free_port()\n"
        "srv = m.SupraServer(f'http://127.0.0.1:{port}', root/'supra_state', Path(" + repr(str(isolated_home / "supra.log")) + "))\n"
        "ok, info = srv.start(wait_s=30.0)\n"
        "try:\n"
        "    assert ok, info\n"
        "    assert m.health_ok(info), 'health fallo con blackforge bloqueado'\n"
        "finally:\n"
        "    srv.stop()\n"
        "print('BF_BLOCKED_BACKEND_OK')\n"
    )
    result = _run_code(code, home=isolated_home, timeout=90)
    assert result.returncode == 0, (
        f"CRIBA+SUPRA cayeron por BLACKFORGE bloqueado: {result.stderr[-800:]}"
    )
    assert "BF_BLOCKED_BACKEND_OK" in result.stdout


# ---------------------------------------------------------------------------
# G. Backend no responde -> error visible, no éxito falso
# ---------------------------------------------------------------------------
def test_G_unresponsive_backend_reports_real_reason(isolated_home):
    """Si el backend no responde, _why_not() retorna la causa real (no genérica)."""
    launcher.wire_import_paths()
    root = launcher.data_root()
    log_path = Path(str(isolated_home / "supra_fail.log"))
    server = launcher.SupraServer(
        "http://127.0.0.1:1", root / "supra_state", log_path
    )
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("Traceback: import fallo real\n", encoding="utf-8")
    server._thread = None
    server._server = None
    reason = server._why_not()
    assert "no respondio /health" in reason, f"mensaje no accionable: {reason}"
    assert "import fallo real" in reason, "la causa real debe llegar al usuario"
    assert "SupraClient" not in reason, "no debe ser un mensaje generico de conexion"


# ---------------------------------------------------------------------------
# H. Restart/relanzamiento -> estado durable recuperado; sin duplicación
# ---------------------------------------------------------------------------
def test_H_restart_reclaims_dead_process_lock(isolated_home):
    """Un lock de proceso muerto se libera; el siguiente launcher adquiere limpio."""
    launcher.wire_import_paths()
    # The first OS owner exits without calling the release helper.
    previous = _run_code(
        "import criba_shadow_main as m; ok, msg=m.acquire_single_instance(m.data_root()); "
        "assert ok, msg; print('STALE_METADATA_LEFT')",
        home=isolated_home,
    )
    assert previous.returncode == 0 and "STALE_METADATA_LEFT" in previous.stdout
    assert (isolated_home / launcher.LOCK_NAME).is_file()
    code = (
        "import sys, os\n"
        "sys.path.insert(0, " + repr(str(CRIBA_ROOT)) + ")\n"
        "os.environ['CRIBASHADOW_HOME'] = " + repr(str(isolated_home)) + "\n"
        "import criba_shadow_main as m\n"
        "m.wire_import_paths()\n"
        "ok, msg = m.acquire_single_instance(m.data_root())\n"
        "assert ok, f'duplicacion tras restart: {msg}'\n"
        "m.release_single_instance(m.data_root())\n"
        "print('RESTART_RECOVERED')\n"
    )
    result = _run_code(code, home=isolated_home, timeout=40)
    assert result.returncode == 0, f"restart fallo: {result.stderr[-600:]}"
    assert "RESTART_RECOVERED" in result.stdout
