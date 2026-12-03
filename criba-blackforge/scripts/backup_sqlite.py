"""Backup SQLite con SHA-256 e integridad verificada.

Uso:
    python backup_sqlite.py <origen> <destino>

El destino NO debe existir. Si existe, el script falla sin sobrescribir.
El origen se abre en modo read-only. No se modifica el origen.
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path


def sha256_file(path: Path) -> str:
    """Calcula SHA-256 de un fichero leyendo por bloques."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def backup_sqlite(origen: str, destino: str) -> dict:
    """Backup de una base SQLite con verificación.

    Args:
        origen: ruta de la base SQLite (se abre read-only).
        destino: ruta del fichero de backup (NO debe existir).

    Returns:
        dict con destino, sha256, integrity y size.

    Raises:
        FileExistsError: si el destino ya existe.
        Exception: si el backup o la verificación fallan.
    """
    origen_path = Path(origen)
    destino_path = Path(destino)

    if not origen_path.exists():
        raise FileNotFoundError(f"origen no existe: {origen}")
    if os.path.lexists(destino_path):
        raise FileExistsError(f"destino ya existe, no se sobrescribe: {destino}")

    # Build and verify a private copy on the destination filesystem. A failed
    # operation must not leave the final path occupied by an invalid backup.
    with tempfile.TemporaryDirectory(prefix=".sqlite-backup-", dir=destino_path.parent) as stage:
        staged = Path(stage) / "backup.sqlite"
        source_uri = origen_path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(source_uri, uri=True)) as src:
            with closing(sqlite3.connect(str(staged))) as dst:
                src.backup(dst)
                # A standalone backup must not depend on WAL/SHM sidecars.
                mode = dst.execute("PRAGMA journal_mode=DELETE").fetchone()
                if mode != ("delete",):
                    raise sqlite3.DatabaseError("backup journal mode is not DELETE")
        # Only the private copy is opened read-write: some SQLite builds skip
        # CHECK constraints during integrity_check on a read-only connection.
        with closing(sqlite3.connect(staged.resolve().as_uri() + "?mode=rw", uri=True)) as check:
            results = check.execute("PRAGMA integrity_check;").fetchall()
        if results != [("ok",)]:
            raise sqlite3.DatabaseError(f"backup integrity_check failed: {results!r}")
        integrity = "ok"
        sha = sha256_file(staged)
        size = staged.stat().st_size
        with staged.open("r+b") as f:
            os.fsync(f.fileno())
        # Atomic create-if-absent, including a racing writer or dangling link.
        # Windows rename fails if the destination exists. POSIX rename can
        # overwrite, so use a hard link there. Never fall back to replace/copy.
        if os.name == "nt":
            os.rename(staged, destino_path)
        else:
            os.link(staged, destino_path)

    return {
        "destino": str(destino_path),
        "sha256": sha,
        "integrity": integrity,
        "size": size,
    }


def main() -> int:
    if len(sys.argv) != 3:
        print(f"Uso: {sys.argv[0]} <origen> <destino>", file=sys.stderr)
        return 1

    origen = sys.argv[1]
    destino = sys.argv[2]

    try:
        result = backup_sqlite(origen, destino)
    except Exception as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(f"DESTINO: {result['destino']}")
    print(f"SHA256: {result['sha256']}")
    print(f"INTEGRITY: {result['integrity']}")
    print(f"SIZE: {result['size']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
