"""Regression cases for contention on the Windows dossier journal lock."""

import errno
import sys

import pytest

from criba import supra_dossier as sd

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows CRT lock")


@pytest.mark.parametrize("error_number", [errno.EACCES, errno.EDEADLK])
def test_windows_journal_lock_retries_contention(tmp_path, monkeypatch, error_number):
    import msvcrt

    lock = msvcrt.locking
    attempts = []

    def contend(fd, mode, size):
        if mode != msvcrt.LK_UNLCK:
            attempts.append(mode)
            if len(attempts) == 1:
                raise OSError(error_number, "synthetic contention")
        lock(fd, mode, size)

    monkeypatch.setattr(msvcrt, "locking", contend)
    with sd._historial_exclusive(tmp_path):
        assert attempts == [msvcrt.LK_NBLCK, msvcrt.LK_NBLCK]


def test_windows_journal_lock_surfaces_non_contention_error(tmp_path, monkeypatch):
    import msvcrt

    def broken_descriptor(*_args):
        raise OSError(errno.EBADF, "synthetic invalid descriptor")

    monkeypatch.setattr(msvcrt, "locking", broken_descriptor)
    with pytest.raises(OSError) as exc, sd._historial_exclusive(tmp_path):
        pytest.fail("A failed acquisition entered the journal critical section")
    assert exc.value.errno == errno.EBADF


def test_windows_journal_lock_times_out_without_entering(tmp_path, monkeypatch):
    import msvcrt

    def always_contended(*_args):
        raise OSError(errno.EACCES, "synthetic contention")

    monkeypatch.setattr(msvcrt, "locking", always_contended)
    monkeypatch.setattr(sd, "_WINDOWS_HISTORY_LOCK_TIMEOUT_S", 0.0, raising=False)
    with pytest.raises(TimeoutError), sd._historial_exclusive(tmp_path):
        pytest.fail("Timed-out acquisition entered the journal critical section")
