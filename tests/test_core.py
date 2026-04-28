from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app.services import GymOrPayService
from app.state_machine import StateMachine
from app.storage import SQLiteStore


class DummyVLM:
    def validate(self, image_bytes: bytes, mime_type: str):
        raise NotImplementedError


class FakeBunq:
    def __init__(self) -> None:
        self.payments: dict[str, str] = {}
        self.create_calls = 0

    def close(self) -> None:
        return None

    def find_payment_by_reference(self, reference: str):
        return self.payments.get(reference)

    def create_penalty_payment(self, *, day: str, reference: str) -> str:
        self.create_calls += 1
        if reference not in self.payments:
            self.payments[reference] = f"pay-{day}"
        return self.payments[reference]


def _make_store(tmp_path: Path) -> SQLiteStore:
    db = tmp_path / "test.db"
    store = SQLiteStore(str(db))
    store.init_db()
    return store


def test_pending_flips_to_fail_after_deadline(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    machine = StateMachine(store, timezone_name="UTC", deadline_local_time="12:00")

    day = date(2026, 1, 1)
    machine.ensure_day(day)

    before_deadline = datetime(2026, 1, 1, 11, 0, tzinfo=timezone.utc)
    flipped1 = store.mark_overdue_failures(before_deadline.isoformat())
    assert flipped1 == []

    after_deadline = datetime(2026, 1, 1, 12, 0, 1, tzinfo=timezone.utc)
    flipped2 = store.mark_overdue_failures(after_deadline.isoformat())
    assert flipped2 == ["2026-01-01"]

    state = store.get_day("2026-01-01")
    assert state is not None
    assert state["status"] == "FAIL"
    assert state["penalty_status"] == "QUEUED"


def test_valid_checkin_before_deadline_sets_success(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    machine = StateMachine(store, timezone_name="UTC", deadline_local_time="23:59")

    day = date(2026, 2, 2)
    machine.ensure_day(day)

    now_utc = datetime(2026, 2, 2, 10, 30, tzinfo=timezone.utc)
    accepted = machine.submit_checkin(
        now_utc=now_utc,
        evidence_path="2026-02-02/evidence.jpg",
        image_sha256="abc",
        vlm_json="{}",
        holding_weight=True,
        gym_environment=True,
        screen_rephoto=False,
        vlm_accepted=True,
        reason="VALID_CHECKIN",
    )

    assert accepted["accepted"] is True
    assert accepted["state"]["status"] == "SUCCESS"

    second = machine.submit_checkin(
        now_utc=now_utc + timedelta(minutes=10),
        evidence_path="2026-02-02/evidence2.jpg",
        image_sha256="def",
        vlm_json="{}",
        holding_weight=True,
        gym_environment=True,
        screen_rephoto=False,
        vlm_accepted=True,
        reason="VALID_CHECKIN",
    )

    assert second["accepted"] is False
    assert second["reason"] == "STATE_SUCCESS"


def test_penalty_execution_is_idempotent_per_day(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    machine = StateMachine(store, timezone_name="UTC", deadline_local_time="00:01")

    day = date(2026, 3, 1)
    machine.ensure_day(day)
    store.mark_overdue_failures(datetime(2026, 3, 1, 0, 5, tzinfo=timezone.utc).isoformat())

    bunq = FakeBunq()
    service = GymOrPayService(
        checkin_token="x",
        max_file_bytes=1024,
        evidence_root=tmp_path / "evidence",
        store=store,
        state_machine=machine,
        vlm_client=DummyVLM(),
        bunq_client=bunq,
    )

    first = service.execute_penalty_for_day("2026-03-01")
    second = service.execute_penalty_for_day("2026-03-01")

    assert first["status"] == "CONFIRMED"
    assert second["status"] == "SKIPPED"
    assert bunq.create_calls == 1

    state = store.get_day("2026-03-01")
    assert state is not None
    assert state["penalty_status"] == "CONFIRMED"
