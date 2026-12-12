"""Synthetic executor only: prove authorization is rechecked at effect boundary."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from criba import blackforge_broker as bk
from criba.blackforge_case import ExecutionAxis
from test_blackforge_v1_negative10 import LAB, _broker, _lab_grant, _lab_plan


@pytest.fixture
def reserved(tmp_path, monkeypatch):
    broker = _broker(tmp_path, monkeypatch)
    plan = _lab_plan()
    broker.register_grant(_lab_grant(plan, nonce="n1", grant_id="n1"),
                          credential_ref="cred://h1", administratively_enabled=True)
    broker.enable_execution(actor="admin", reason="synthetic regression")
    attempt = broker.reserve(case_id="BF", plan_digest=plan.digest(), grant_id="n1",
                             actions=("read_header_names|" + LAB,), targets=(LAB,),
                             environment="lab-efimero")
    return broker, attempt


@pytest.mark.parametrize("field,value", [
    ("attempt_id", "not-reserved"), ("case_id", "other-case"),
    ("plan_digest", "different"), ("grant_id", "other-grant"),
    ("targets", ("lab://other",)), ("environment", "other"),
    ("actions", ("read_header_names|lab://other",)), ("limits", ("changed",)),
])
def test_forged_attempt_is_refused_before_any_effect(reserved, field, value):
    broker, attempt = reserved
    with pytest.raises(bk.AuthorizationError):
        broker.dispatch(replace(attempt, **{field: value}))
    assert broker.executor.dispatch_count == 0
    assert broker.get_attempt(attempt.attempt_id).state is ExecutionAxis.RESERVED


def test_dispatch_replay_and_concurrent_claim(reserved):
    broker, attempt = reserved
    def run():
        try:
            broker.dispatch(attempt)
            return "done"
        except bk.AuthorizationError:
            return "refused"
    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(lambda _: run(), range(4)))
    assert outcomes.count("done") == 1
    assert outcomes.count("refused") == 3
    assert broker.executor.dispatch_count == 1
    assert run() == "refused"


def test_expired_after_reservation_is_not_executed(reserved):
    broker, attempt = reserved
    broker._clock = lambda: datetime.now(timezone.utc) + timedelta(days=1)
    with pytest.raises(bk.AuthorizationError):
        broker.dispatch(attempt)
    assert broker.executor.dispatch_count == 0


def test_missing_consumption_is_not_authority(reserved):
    broker, attempt = reserved
    with broker._connect() as con:
        con.execute("DELETE FROM consumptions WHERE attempt_id=?", (attempt.attempt_id,))
    with pytest.raises(bk.AuthorizationError):
        broker.dispatch(attempt)
    assert broker.executor.dispatch_count == 0
