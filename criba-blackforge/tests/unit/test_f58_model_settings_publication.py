"""F58: serialize shared config publication and reject stale UI snapshots.

No local inference, real profile, or credentials. Tests use temporary files.
"""
from __future__ import annotations

import json
import multiprocessing
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from criba import model_config as config


def _settings(name):
    p = config.ModelProfile(id=f"profile-{name}", name=name, model=name)
    return config.ModelSettings(enabled=True, active_profile_id=p.id, profiles=[p])


def _win_error(code):
    exc = PermissionError("fixture replace denied")
    exc.winerror = code
    return exc


@pytest.mark.parametrize("code", [5, 32, 33])
def test_transient_windows_replace_is_retried_without_rebuilding_temp(tmp_path, monkeypatch, code):
    target = tmp_path / "models.json"
    config.save_model_settings(_settings("before"), target)
    before = target.read_bytes()
    replace = os.replace
    calls = []

    def transient(source, destination):
        calls.append((Path(source), Path(destination)))
        assert target.read_bytes() == before
        if len(calls) <= 2:
            raise _win_error(code)
        replace(source, destination)

    monkeypatch.setattr(config.os, "replace", transient)
    assert config.save_model_settings(_settings("after"), target) == target
    assert len(calls) == 3 and len(set(calls)) == 1
    assert config.load_model_settings(target).active_profile().model == "after"
    assert not list(tmp_path.glob(".models.json.*.tmp"))


@pytest.mark.parametrize("code", [5, 32, 33, 87])
def test_persistent_error_preserves_old_file_and_bounds_retries(tmp_path, monkeypatch, code):
    target = tmp_path / "models.json"
    config.save_model_settings(_settings("before"), target)
    before = target.read_bytes()
    calls = []

    def denied(*args):
        calls.append(args)
        raise _win_error(code)

    monkeypatch.setattr(config.os, "replace", denied)
    with pytest.raises(PermissionError, match="fixture replace denied"):
        config.save_model_settings(_settings("after"), target)
    assert 1 <= len(calls) <= 6
    if code == 87:
        assert len(calls) == 1
    else:
        assert len(calls) > 1
    assert target.read_bytes() == before
    assert not list(tmp_path.glob(".models.json.*.tmp"))


def test_stale_snapshot_cannot_replace_newer_config(tmp_path):
    target = tmp_path / "models.json"
    config.save_model_settings(_settings("before"), target)
    before = target.read_bytes()
    config.save_model_settings(_settings("winner"), target, expected_bytes=before)
    winner = target.read_bytes()
    with pytest.raises(OSError, match="cambió"):
        config.save_model_settings(_settings("stale"), target, expected_bytes=before)
    assert target.read_bytes() == winner
    assert not list(tmp_path.glob(".models.json.*.tmp"))


def test_explicit_missing_snapshot_is_not_unconditional(tmp_path):
    target = tmp_path / "models.json"
    config.save_model_settings(_settings("winner"), target, expected_bytes=None)
    winner = target.read_bytes()
    with pytest.raises(OSError, match="cambió"):
        config.save_model_settings(_settings("stale"), target, expected_bytes=None)
    assert target.read_bytes() == winner


def test_snapshot_deleted_after_consent_is_not_recreated(tmp_path):
    target = tmp_path / "models.json"
    config.save_model_settings(_settings("before"), target)
    before = target.read_bytes()
    target.unlink()
    with pytest.raises(OSError, match="cambió"):
        config.save_model_settings(_settings("stale"), target, expected_bytes=before)
    assert not target.exists()


def test_snapshot_checked_again_on_each_retry(tmp_path, monkeypatch):
    target = tmp_path / "models.json"
    config.save_model_settings(_settings("before"), target)
    before = target.read_bytes()
    calls = []
    newer = json.dumps(_settings("rival").to_dict()).encode()

    def rival(*args):
        calls.append(args)
        # Simulates a noncooperating external editor during a sharing error.
        target.write_bytes(newer)
        raise _win_error(5)

    monkeypatch.setattr(config.os, "replace", rival)
    with pytest.raises(OSError, match="cambió"):
        config.save_model_settings(_settings("stale"), target, expected_bytes=before)
    assert target.read_bytes() == newer
    assert len(calls) == 1
    assert not list(tmp_path.glob(".models.json.*.tmp"))


def test_same_process_publish_is_serialized_but_staging_remains_parallel(tmp_path, monkeypatch):
    target = tmp_path / "models.json"
    config.save_model_settings(_settings("before"), target)
    before = target.read_bytes()
    mkstemp = config.tempfile.mkstemp
    gate = threading.Barrier(2, timeout=5)
    sources = []

    def stage(*args, **kwargs):
        result = mkstemp(*args, **kwargs)
        sources.append(result[1])
        gate.wait()
        return result

    monkeypatch.setattr(config.tempfile, "mkstemp", stage)

    def write(name):
        try:
            config.save_model_settings(_settings(name), target, expected_bytes=before)
        except OSError as exc:
            assert "cambió" in str(exc)
            return "stale"
        return "winner"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(write, ("a", "b"))) == ["stale", "winner"]
    assert len(sources) == 2 and len(set(sources)) == 2
    assert config.load_model_settings(target).active_profile().model in {"a", "b"}
    assert not list(tmp_path.glob(".models.json.*.tmp"))


def _process_write(path, expected, name, barrier, outcomes):
    try:
        barrier.wait(15)
        config.save_model_settings(_settings(name), Path(path), expected_bytes=expected)
        outcomes.put((name, "winner"))
    except Exception as exc:
        outcomes.put((name, type(exc).__name__, str(exc)))


@pytest.mark.parametrize("exists", [True, False])
def test_independent_processes_cannot_commit_same_snapshot_twice(tmp_path, exists):
    target = tmp_path / "models.json"
    if exists:
        config.save_model_settings(_settings("before"), target)
    before = target.read_bytes() if exists else None
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    outcomes = ctx.Queue()
    processes = [ctx.Process(target=_process_write, args=(str(target), before, name, barrier, outcomes)) for name in ("a", "b")]
    try:
        for p in processes:
            p.start()
        results = [outcomes.get(timeout=20) for _ in processes]
        for p in processes:
            p.join(5)
            assert p.exitcode == 0
        winners = [r[0] for r in results if r[1] == "winner"]
        assert len(winners) == 1, results
        losers = [r for r in results if r[1] != "winner"]
        assert len(losers) == 1 and "cambió" in losers[0][2], results
        assert config.load_model_settings(target).active_profile().model == winners[0]
        assert not list(tmp_path.glob(".models.json.*.tmp"))
    finally:
        for p in processes:
            if p.is_alive():
                p.terminate()
            p.join(5)
        outcomes.close()
        outcomes.join_thread()


def test_lock_sidecar_is_stable_across_saves(tmp_path):
    target = tmp_path / "models.json"
    config.save_model_settings(_settings("before"), target)
    sidecar = tmp_path / ".models.json.lock"
    initial = sidecar.stat()
    config.save_model_settings(_settings("after"), target)
    current = sidecar.stat()
    assert (initial.st_dev, initial.st_ino) == (current.st_dev, current.st_ino)


def test_symlink_sidecar_is_rejected_without_overwriting_target(tmp_path):
    target = tmp_path / "models.json"
    target.write_bytes(b"old")
    unrelated = tmp_path / "unrelated"
    unrelated.write_bytes(b"preserve")
    link = tmp_path / ".models.json.lock"
    try:
        link.symlink_to(unrelated)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    with pytest.raises(OSError, match="symlink"):
        config.save_model_settings(_settings("new"), target)
    assert target.read_bytes() == b"old" and unrelated.read_bytes() == b"preserve"
    assert link.is_symlink()


def _paused_publish(path, entered, release, outcomes):
    real_replace = os.replace

    def stop_inside_publication(source, destination):
        entered.set()
        if not release.wait(15):
            raise TimeoutError("fixture parent did not release publication")
        return real_replace(source, destination)

    config.os.replace = stop_inside_publication
    try:
        config.save_model_settings(_settings("paused"), Path(path))
        outcomes.put("ok")
    except Exception as exc:
        outcomes.put(type(exc).__name__)
    finally:
        config.os.replace = real_replace


def test_physical_sidecar_remains_locked_inside_replace(tmp_path):
    """A deterministic check of the actual OS lock, not timing-based CAS luck."""
    target = tmp_path / "models.json"
    ctx = multiprocessing.get_context("spawn")
    entered, release, outcomes = ctx.Event(), ctx.Event(), ctx.Queue()
    proc = ctx.Process(target=_paused_publish, args=(str(target), entered, release, outcomes))
    try:
        proc.start()
        assert entered.wait(15)
        with (tmp_path / ".models.json.lock").open("a+b") as stream:
            if os.name == "nt":
                import msvcrt

                stream.seek(0)
                with pytest.raises(OSError):
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                with pytest.raises(BlockingIOError):
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert not target.exists()
        release.set()
        assert outcomes.get(timeout=15) == "ok"
        proc.join(5)
        assert proc.exitcode == 0
        assert config.load_model_settings(target).active_profile().model == "paused"
    finally:
        release.set()
        if proc.is_alive():
            proc.terminate()
        proc.join(5)
        outcomes.close()
        outcomes.join_thread()
