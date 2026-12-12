"""Synthetic results only: test durable receipt failure boundaries."""
import json
import os
import subprocess
import sys

import pytest
from criba import blackforge_broker as bk
from criba.blackforge_case import ExecutionAxis, current_boot_epoch
from test_blackforge_v1_negative10 import LAB, _broker, _lab_grant, _lab_plan


@pytest.fixture(name="reserved")
def make_reserved(tmp_path, monkeypatch):
    broker = _broker(tmp_path, monkeypatch, enabled=True)
    plan = _lab_plan()
    broker.register_grant(
        _lab_grant(plan, nonce="n1", grant_id="n1"),
        credential_ref="cred://h1", administratively_enabled=True,
    )
    attempt = broker.reserve(
        case_id="BF", plan_digest=plan.digest(), grant_id="n1",
        actions=("read_header_names|" + LAB,), targets=(LAB,),
        environment="lab-efimero",
    )
    return broker, attempt


def assert_uncertain(broker, attempt):
    stored = broker.get_attempt(attempt.attempt_id)
    assert stored.state in (ExecutionAxis.DISPATCHED, ExecutionAxis.OUTCOME_UNKNOWN)
    assert stored.receipt is None
    assert attempt.attempt_id in {
        row["attempt_id"] for row in broker.pending_uncertainty()
    }
    count = broker.executor.dispatch_count
    with pytest.raises(bk.AuthorizationError):
        broker.dispatch(attempt)
    assert broker.executor.dispatch_count == count


@pytest.mark.parametrize("when", ["before", "after"])
def test_completion_journal_failure_is_uncertain(reserved, monkeypatch, when):
    broker, attempt = reserved
    append = broker.journal.append

    def fail(kind, attempt_id, detail):
        if kind in ("attempt_completed", "attempt_completion_prepared"):
            if when == "after":
                append(kind, attempt_id, detail)
            raise OSError("synthetic disk failure")
        return append(kind, attempt_id, detail)

    monkeypatch.setattr(broker.journal, "append", fail)
    with pytest.raises(bk.OutcomeUnknown):
        broker.dispatch(attempt)
    assert broker.executor.dispatch_count == 1
    assert_uncertain(broker, attempt)


def test_completion_sqlite_failure_is_uncertain(reserved):
    broker, attempt = reserved
    with broker._connect() as con:
        con.execute("""
            CREATE TRIGGER reject_complete BEFORE UPDATE ON attempts
            WHEN NEW.state='COMPLETED'
            BEGIN SELECT RAISE(ABORT, 'synthetic disk failure'); END
        """)
    with pytest.raises(bk.OutcomeUnknown):
        broker.dispatch(attempt)
    assert broker.executor.dispatch_count == 1
    assert_uncertain(broker, attempt)


def test_uncertainty_record_failure_does_not_mask_outcome(reserved, monkeypatch):
    broker, attempt = reserved
    execute = broker.executor.execute
    append = broker.journal.append

    def effect_then_error(*args):
        execute(*args)
        raise bk.PreconditionError("synthetic error after invocation")

    def fail(kind, attempt_id, detail):
        if kind == "attempt_state_changed":
            raise OSError("synthetic disk failure")
        return append(kind, attempt_id, detail)

    monkeypatch.setattr(broker.executor, "execute", effect_then_error)
    monkeypatch.setattr(broker.journal, "append", fail)
    with pytest.raises(bk.OutcomeUnknown, match="No se pudo registrar la incertidumbre"):
        broker.dispatch(attempt)
    assert broker.executor.dispatch_count == 1
    assert_uncertain(broker, attempt)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_nonfinite_result_never_becomes_receipt(reserved, monkeypatch, value):
    broker, attempt = reserved
    execute = broker.executor.execute

    def invalid_result(*args):
        execute(*args)
        return {"nested": [value]}

    monkeypatch.setattr(broker.executor, "execute", invalid_result)
    with pytest.raises(bk.OutcomeUnknown):
        broker.dispatch(attempt)
    assert broker.executor.dispatch_count == 1
    assert_uncertain(broker, attempt)


def test_absent_reservation_journal_refuses_dispatch(reserved):
    broker, attempt = reserved
    broker.journal.path.write_text("", encoding="utf-8")
    with pytest.raises(bk.PersistenceError):
        broker.dispatch(attempt)
    assert broker.executor.dispatch_count == 0
    assert_uncertain(broker, attempt)


def test_receipt_is_independent_of_executor_mutable_result(reserved, monkeypatch):
    broker, attempt = reserved
    execute = broker.executor.execute
    result = {"nested": [1]}

    def mutable_result(*args):
        execute(*args)
        return result

    monkeypatch.setattr(broker.executor, "execute", mutable_result)
    receipt = broker.dispatch(attempt)
    result["nested"].append(2)
    action = attempt.actions[0]
    assert receipt.results[action] == {"nested": [1]}
    assert receipt.artifact_digests[action] == bk.digest_of(receipt.results[action])
    assert receipt.to_dict() == broker.get_attempt(attempt.attempt_id).receipt


def test_completion_record_is_durable_on_reopen(reserved):
    broker, attempt = reserved
    receipt = broker.dispatch(attempt)
    reopened = bk.Broker(ledger=broker._ledger_path, journal=broker.journal)
    assert reopened.get_attempt(attempt.attempt_id).state is ExecutionAxis.COMPLETED
    assert reopened.get_attempt(attempt.attempt_id).receipt == receipt.to_dict()
    assert reopened.pending_uncertainty() == []


@pytest.mark.parametrize("change", ["grant", "plan_digest", "actions", "duplicate"])
def test_parseable_reservation_divergence_refuses_dispatch(reserved, change):
    broker, attempt = reserved
    entries = [json.loads(line) for line in broker.journal.path.read_text().splitlines()]
    record = next(entry for entry in entries if entry["kind"] == "attempt_reserved")
    if change == "duplicate":
        entries.append({**record, "seq": len(entries) + 1})
    else:
        record["detail"][change] = "synthetic disagreement"
    broker.journal.path.write_text(
        "".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8",
    )
    with pytest.raises(bk.PersistenceError):
        broker.dispatch(attempt)
    assert broker.executor.dispatch_count == 0
    assert_uncertain(broker, attempt)


@pytest.mark.parametrize("invalid", [None, [], {1: "numeric key"}, {"tuple": (1, 2)}])
def test_lossy_or_non_object_result_refuses_completion(reserved, monkeypatch, invalid):
    broker, attempt = reserved
    execute = broker.executor.execute

    def invalid_result(*args):
        execute(*args)
        return invalid

    monkeypatch.setattr(broker.executor, "execute", invalid_result)
    with pytest.raises(bk.OutcomeUnknown):
        broker.dispatch(attempt)
    assert broker.executor.dispatch_count == 1
    assert_uncertain(broker, attempt)


def test_process_death_after_journal_before_commit(reserved, tmp_path):
    broker, attempt = reserved
    effect_marker = tmp_path / "synthetic-effect.txt"
    code = """
import os
import sys
from pathlib import Path
from criba.blackforge_broker import Broker, Journal, Policy

class Synthetic:
    def available_operations(self):
        return ("read_header_names",)
    def execute(self, kind, target, params):
        with Path(sys.argv[4]).open("a") as stream:
            stream.write("synthetic effect\\n")
        return {"synthetic": True}

journal = Journal(Path(sys.argv[2]))
append = journal.append
def crash(kind, attempt_id, detail):
    entry = append(kind, attempt_id, detail)
    if kind in ("attempt_completed", "attempt_completion_prepared"):
        os._exit(73)
    return entry

journal.append = crash
broker = Broker(
    ledger=Path(sys.argv[1]), journal=journal,
    policy=Policy(execution_enabled=True), executor=Synthetic(),
)
broker.dispatch(broker.get_attempt(sys.argv[3]))
"""
    child = subprocess.run(
        [sys.executable, "-c", code, str(broker._ledger_path), str(broker.journal.path),
         attempt.attempt_id, str(effect_marker)],
        env={**os.environ, "BLACKFORGE_BOOT_EPOCH": current_boot_epoch()},
        capture_output=True, text=True, timeout=15, check=False,
    )
    assert child.returncode == 73, child.stderr
    assert effect_marker.read_text().splitlines() == ["synthetic effect"]
    reopened = bk.Broker(
        ledger=broker._ledger_path, journal=broker.journal,
        policy=broker.policy, executor=broker.executor,
    )
    assert_uncertain(reopened, attempt)
    assert effect_marker.read_text().splitlines() == ["synthetic effect"]


def test_terminal_receipt_cannot_be_replaced_by_late_uncertainty(reserved):
    broker, attempt = reserved
    receipt = broker.dispatch(attempt)
    with pytest.raises(bk.PersistenceError):
        broker._mark(attempt.attempt_id, ExecutionAxis.OUTCOME_UNKNOWN, reason="late error")
    stored = broker.get_attempt(attempt.attempt_id)
    assert stored.state is ExecutionAxis.COMPLETED
    assert stored.receipt == receipt.to_dict()


def test_completion_preparation_links_exact_committed_receipt(reserved):
    broker, attempt = reserved
    receipt = broker.dispatch(attempt)
    entries = [
        e for e in broker.journal.read_all()
        if e.attempt_id == attempt.attempt_id and e.kind == "attempt_completion_prepared"
    ]
    assert len(entries) == 1
    assert entries[0].detail == {
        "receipt_digest": bk.digest_of(receipt.to_dict()),
        "ledger_commit_required": True,
    }
