"""Stable Windows snapshots accept ctime skew without dropping file identity."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
from criba import ollama_gguf_import as importer


@pytest.mark.skipif(os.name != "nt", reason="Windows lstat/fstat compatibility")
def test_windows_accepts_ctime_skew_only_across_apis():
    original = {
        "st_mode": 0o100644,
        "st_dev": 17,
        "st_ino": 22,
        "st_size": 1024,
        "st_mtime_ns": 10,
        "st_ctime_ns": 8,
    }
    path_snapshot = SimpleNamespace(**original)
    handle_snapshot = SimpleNamespace(**(original | {"st_ctime_ns": 9}))
    assert importer._same_opened_file(path_snapshot, handle_snapshot)
    for field, difference in (
        ("st_dev", 18), ("st_ino", 23), ("st_ino", 0), ("st_size", 1025), ("st_mtime_ns", 11)
    ):
        changed = SimpleNamespace(**(original | {"st_ctime_ns": 9, field: difference}))
        assert not importer._same_opened_file(path_snapshot, changed)


def test_same_size_and_mtime_path_replacement_does_not_match(tmp_path, monkeypatch):
    first = tmp_path / "weights.gguf"
    second = tmp_path / "replacement.gguf"
    first.write_bytes(b"GGUF" + b"A" * 60)
    second.write_bytes(b"GGUF" + b"B" * 60)
    stamp = 1_700_000_000_000_000_000
    os.utime(first, ns=(stamp, stamp))
    os.utime(second, ns=(stamp, stamp))
    first_stat = importer._check_path(first)
    second_stat = importer._check_path(second)
    assert first_stat.st_size == second_stat.st_size
    assert first_stat.st_mtime_ns == second_stat.st_mtime_ns
    assert first_stat.st_ino != second_stat.st_ino
    with first.open("rb") as source:
        fd_stat = os.fstat(source.fileno())
        assert importer._same_opened_file(first_stat, fd_stat)
        assert not importer._same_opened_file(second_stat, fd_stat)
        importer._check_file(first, source, first_stat, fd_stat)
        # Windows can refuse renaming a file while this handle is open.
        # Both captured identities are real; simulate only resolution of the name.
        monkeypatch.setattr(importer, "_check_path", lambda _path: second_stat)
        with pytest.raises(importer.OllamaImportError, match="cambi."):
            importer._check_file(first, source, first_stat, fd_stat)

