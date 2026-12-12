"""Regression of durable authorization lifecycle; synthetic effects only."""
from dataclasses import replace

import pytest
from criba import blackforge_broker as bk
from criba.blackforge_case import AuthorizationAxis, ExecutionAxis, current_boot_epoch
from test_blackforge_v1_negative10 import LAB, _broker, _lab_grant, _lab_plan


def enroll(broker, **changes):
    grant = replace(_lab_grant(_lab_plan(), nonce="n1", grant_id="n1"), **changes)
    broker.register_grant(grant, credential_ref="cred://h1", administratively_enabled=True)
    return grant


def reserve(broker, **changes):
    args = dict(case_id="BF", plan_digest=_lab_plan().digest(), grant_id="n1",
                actions=("read_header_names|" + LAB,), targets=(LAB,), environment="lab-efimero")
    args.update(changes)
    return broker.reserve(**args)


def test_duplicate_nonce_never_replaces_grant(tmp_path, monkeypatch):
    broker = _broker(tmp_path, monkeypatch)
    grant = enroll(broker)
    with pytest.raises(bk.AuthorizationError):
        broker.register_grant(replace(grant, subject="other"), credential_ref=grant.credential_ref,
                              administratively_enabled=True)
    with broker._connect() as con:
        row = con.execute("SELECT approver_identity, credential_ref FROM grants").fetchone()
    assert tuple(row) == (grant.subject, grant.credential_ref)


def test_consumed_grant_not_reenrolled(tmp_path, monkeypatch):
    broker = _broker(tmp_path, monkeypatch)
    grant = enroll(broker)
    reserve(broker)
    with pytest.raises(bk.AuthorizationError):
        broker.register_grant(grant, credential_ref=grant.credential_ref,
                              administratively_enabled=True)
    with broker._connect() as con:
        state = con.execute("SELECT state FROM grants").fetchone()[0]
        assert state == AuthorizationAxis.CONSUMED.value


def test_wrong_case_does_not_consume(tmp_path, monkeypatch):
    broker = _broker(tmp_path, monkeypatch)
    enroll(broker)
    with pytest.raises(bk.AuthorizationError):
        reserve(broker, case_id="other")
    assert reserve(broker).state is ExecutionAxis.RESERVED


def test_wrong_epoch_rejected_at_enrolment(tmp_path, monkeypatch):
    broker = _broker(tmp_path, monkeypatch)
    with pytest.raises(bk.AuthorizationError):
        enroll(broker, boot_epoch=current_boot_epoch() + "-old")


def test_epoch_change_after_enrolment(tmp_path, monkeypatch):
    broker = _broker(tmp_path, monkeypatch)
    enroll(broker)
    monkeypatch.setenv("BLACKFORGE_BOOT_EPOCH", current_boot_epoch() + "-new")
    with pytest.raises(bk.AuthorizationError):
        reserve(broker)


def test_epoch_change_after_reserve(tmp_path, monkeypatch):
    broker = _broker(tmp_path, monkeypatch, enabled=True)
    enroll(broker)
    attempt = reserve(broker)
    monkeypatch.setenv("BLACKFORGE_BOOT_EPOCH", current_boot_epoch() + "-new")
    with pytest.raises(bk.AuthorizationError):
        broker.dispatch(attempt)
    assert broker.executor.dispatch_count == 0


@pytest.mark.parametrize("changes", [
    {"state": AuthorizationAxis.REVOKED},
    {"credential_ref": "cred://different"},
    {"policy_version": "other"},
])
def test_invalid_enrolment(tmp_path, monkeypatch, changes):
    broker = _broker(tmp_path, monkeypatch)
    with pytest.raises(bk.AuthorizationError):
        enroll(broker, **changes)


def test_executor_broker_error_is_uncertain(tmp_path, monkeypatch):
    broker = _broker(tmp_path, monkeypatch, enabled=True)
    enroll(broker)
    attempt = reserve(broker)
    invoked = []
    def fail(*args):
        invoked.append(args)
        raise bk.PreconditionError("synthetic post-invocation exception")
    monkeypatch.setattr(broker.executor, "execute", fail)
    with pytest.raises(bk.OutcomeUnknown):
        broker.dispatch(attempt)
    assert len(invoked) == 1
    assert broker.get_attempt(attempt.attempt_id).state is ExecutionAxis.OUTCOME_UNKNOWN
    with pytest.raises(bk.AuthorizationError):
        broker.dispatch(attempt)
    assert len(invoked) == 1


def test_preflight_error_is_clean_failure(tmp_path, monkeypatch):
    broker = _broker(tmp_path, monkeypatch, enabled=True)
    enroll(broker)
    attempt = reserve(broker)
    monkeypatch.setattr(broker.executor, "available_operations", lambda: ())
    with pytest.raises(bk.PreconditionError):
        broker.dispatch(attempt)
    assert broker.get_attempt(attempt.attempt_id).state is ExecutionAxis.FAILED
    assert broker.executor.dispatch_count == 0


def test_independent_processes_have_different_boot_epoch():
    import os
    import subprocess
    import sys

    env = dict(os.environ)
    env.pop("BLACKFORGE_BOOT_EPOCH", None)
    cmd = [sys.executable, "-c",
           "from criba.blackforge_case import current_boot_epoch; print(current_boot_epoch())"]
    first = subprocess.check_output(cmd, env=env, text=True).strip()
    second = subprocess.check_output(cmd, env=env, text=True).strip()
    assert first != second


def test_new_revision_invalidates_pending_grant(tmp_path, monkeypatch):
    broker = _broker(tmp_path, monkeypatch, enabled=True)
    enroll(broker)
    broker.record_case_revision("BF", 1, "digest1")
    attempt = reserve(broker)
    broker.record_case_revision("BF", 2, "digest2")
    with pytest.raises(bk.AuthorizationError):
        broker.dispatch(attempt)
    assert broker.executor.dispatch_count == 0


def test_revision_cannot_be_rewritten(tmp_path, monkeypatch):
    broker = _broker(tmp_path, monkeypatch)
    broker.record_case_revision("BF", 1, "original")
    broker.record_case_revision("BF", 1, "original")
    with pytest.raises(bk.AuthorizationError):
        broker.record_case_revision("BF", 1, "modified")
    with broker._connect() as con:
        assert con.execute("SELECT digest FROM case_revisions").fetchone()[0] == "original"


def test_legacy_grant_preserved_but_not_authority(tmp_path, monkeypatch):
    broker = _broker(tmp_path, monkeypatch)
    enroll(broker)
    with broker._connect() as con:
        con.execute("DROP TABLE IF EXISTS grant_bindings")
        con.execute("UPDATE meta SET value='blackforge-broker/1' WHERE key='schema'")
    reopened = bk.Broker(ledger=broker._ledger_path, journal=broker.journal,
                         executor=broker.executor)
    with reopened._connect() as con:
        assert con.execute("SELECT COUNT(*) FROM grants").fetchone()[0] == 1
        assert con.execute("SELECT value FROM meta WHERE key='schema'").fetchone()[0] == (
            bk.BROKER_SCHEMA_VERSION
        )
    with pytest.raises(bk.AuthorizationError):
        reserve(reopened)


def test_future_schema_rejected_without_partial_migration(tmp_path, monkeypatch):
    broker = _broker(tmp_path, monkeypatch)
    with broker._connect() as con:
        con.execute("DROP TABLE IF EXISTS grant_bindings")
        con.execute("UPDATE meta SET value='blackforge-broker/99' WHERE key='schema'")
    with pytest.raises(bk.PersistenceError):
        bk.Broker(ledger=broker._ledger_path, journal=broker.journal)
    with broker._connect() as con:
        assert con.execute("SELECT value FROM meta WHERE key='schema'").fetchone()[0] == (
            "blackforge-broker/99"
        )
        binding_table = con.execute(
            "SELECT name FROM sqlite_master WHERE name='grant_bindings'"
        ).fetchone()
        assert binding_table is None


def test_journal_concurrent_sequence_is_unique(tmp_path, monkeypatch):
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    path = tmp_path / "journal.jsonl"
    original_count = bk.Journal._count
    barrier = threading.Barrier(8)

    def slow_count(self):
        count = original_count(self)
        time.sleep(0.03)
        return count

    monkeypatch.setattr(bk.Journal, "_count", slow_count)

    def append(index):
        barrier.wait(timeout=5)
        return bk.Journal(path).append("synthetic", str(index), {}).seq

    with ThreadPoolExecutor(max_workers=8) as pool:
        sequence = list(pool.map(append, range(8)))
    assert sorted(sequence) == list(range(1, 9))
    assert [entry.seq for entry in bk.Journal(path).read_all()] == list(range(1, 9))


def test_journal_corrupt_tail_is_not_extended(tmp_path):
    path = tmp_path / "journal.jsonl"
    journal = bk.Journal(path)
    journal.append("synthetic", "A", {})
    with path.open("ab") as stream:
        stream.write(b'{"seq":')
    original = path.read_bytes()
    with pytest.raises(bk.PersistenceError):
        journal.append("synthetic", "B", {})
    assert path.read_bytes() == original


def test_journal_independent_process_writers(tmp_path):
    import os
    import subprocess
    import sys

    path = tmp_path / "process-journal.jsonl"
    code = (
        "import sys; from pathlib import Path; "
        "from criba.blackforge_broker import Journal; "
        "j=Journal(Path(sys.argv[1])); "
        "[j.append('synthetic', sys.argv[2], {'index': i}) for i in range(10)]"
    )
    env = dict(os.environ)
    workers = [
        subprocess.Popen([sys.executable, "-c", code, str(path), str(i)], env=env)
        for i in range(6)
    ]
    try:
        assert [worker.wait(timeout=30) for worker in workers] == [0] * 6
    finally:
        for worker in workers:
            if worker.poll() is None:
                worker.kill()
                worker.wait()
    entries = bk.Journal(path).read_all()
    assert [entry.seq for entry in entries] == list(range(1, 61))
    assert {(entry.attempt_id, entry.detail["index"]) for entry in entries} == {
        (str(worker), index) for worker in range(6) for index in range(10)
    }


def test_journal_duplicate_sequence_preserved_and_refused(tmp_path):
    path = tmp_path / "journal.jsonl"
    journal = bk.Journal(path)
    journal.append("synthetic", "A", {})
    original = path.read_bytes()
    path.write_bytes(original * 2)
    with pytest.raises(bk.PersistenceError):
        journal.append("synthetic", "B", {})
    assert path.read_bytes() == original * 2


def test_corrupt_journal_prevents_effect(tmp_path, monkeypatch):
    broker = _broker(tmp_path, monkeypatch, enabled=True)
    enroll(broker)
    attempt = reserve(broker)
    with broker.journal.path.open("ab") as stream:
        stream.write(b'{"seq":')
    with pytest.raises(bk.PersistenceError):
        broker.dispatch(attempt)
    assert broker.executor.dispatch_count == 0
    assert broker.get_attempt(attempt.attempt_id).state is ExecutionAxis.DISPATCHED
    assert broker.pending_uncertainty()[0]["attempt_id"] == attempt.attempt_id
