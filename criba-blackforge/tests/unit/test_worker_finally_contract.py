"""Contrato del bloque `finally` de Worker.run.

Regresion: `run` tenia un `return` dentro de `finally` (Python lo marca con
SyntaxWarning desde 3.12: "'return' in a 'finally' block"). Un `return` ahi
descarta silenciosamente cualquier excepcion en vuelo: si la ventana ya no
existe y `finished.emit` lanza `RuntimeError`, un `SystemExit` (Ctrl-C) o un
fallo no-Exception de `fn` desaparecian sin rastro.

Criterio de aceptacion: (1) ninguna excepcion en vuelo se pierde; (2) el
modulo compila sin SyntaxWarning.
"""
from __future__ import annotations

import warnings
from pathlib import Path

import pytest

UI_DIR = Path(__file__).resolve().parents[2] / "src" / "criba" / "ui"


class _DestroyedSignals:
    """Imita un `_Signals` cuyo QObject ya fue recolectado por Qt."""

    def __init__(self) -> None:
        self.emitted: list[str] = []

    def _missing(self, name: str):
        def emit(*_args) -> None:
            self.emitted.append(name)
            raise RuntimeError(f"Signal source has been deleted ({name})")

        return emit

    @property
    def done(self):
        return type("Sig", (), {"emit": self._missing("done")})()

    @property
    def fail(self):
        return type("Sig", (), {"emit": self._missing("fail")})()

    @property
    def finished(self):
        return type("Sig", (), {"emit": self._missing("finished")})()


def _worker(fn):
    from criba.ui.actions import Worker

    w = Worker(fn)
    w.signals = _DestroyedSignals()
    return w


def test_excepcion_en_vuelo_sobrevive_a_un_finally_roto():
    """SystemExit de `fn` no puede ser descartado por el emit de cierre."""
    worker = _worker(lambda: (_ for _ in ()).throw(SystemExit("ctrl-c")))

    with pytest.raises(SystemExit):
        worker.run()


def test_error_ordinario_sigue_llegando_a_fail():
    worker = _worker(lambda: (_ for _ in ()).throw(ValueError("boom")))

    worker.run()  # no propaga: `fail.emit` ya se encargo del ValueError

    assert worker.signals.emitted == ["fail", "finished"]


def test_finished_se_emite_tambien_en_exito():
    worker = _worker(lambda: 42)

    worker.run()

    assert worker.signals.emitted == ["done", "finished"]


def test_ui_compila_sin_syntaxwarning():
    """`return`/`break`/`continue` dentro de `finally` rompe la semantica."""
    offenders: list[str] = []
    for path in sorted(UI_DIR.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            compile(source, str(path), "exec")
        offenders += [
            f"{path.name}: {w.message}" for w in caught if issubclass(w.category, SyntaxWarning)
        ]

    assert offenders == [], "SyntaxWarning en criba/ui:\n" + "\n".join(offenders)
