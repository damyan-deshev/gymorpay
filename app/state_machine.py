from __future__ import annotations

from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from app.storage import SQLiteStore


class StateMachine:
    def __init__(self, store: SQLiteStore, timezone_name: str, deadline_local_time: str) -> None:
        self.store = store
        self.tz = ZoneInfo(timezone_name)
        parts = deadline_local_time.strip().split(":")
        if len(parts) != 2:
            raise ValueError("DEADLINE_LOCAL_TIME must be HH:MM")
        self.deadline_local = time(hour=int(parts[0]), minute=int(parts[1]), second=0)

    @staticmethod
    def _penalty_reference(day: date) -> str:
        return f"GYMORPAY-{day.isoformat()}"

    def _today_local(self) -> date:
        return datetime.now(self.tz).date()

    def _day_from_utc(self, dt_utc: datetime) -> date:
        return dt_utc.astimezone(self.tz).date()

    def _deadline_utc_iso_for_day(self, d: date) -> str:
        local_dt = datetime.combine(d, self.deadline_local, tzinfo=self.tz)
        return local_dt.astimezone(timezone.utc).isoformat()

    def ensure_day(self, d: date) -> dict:
        return self.store.ensure_day(
            day=d.isoformat(),
            deadline_utc=self._deadline_utc_iso_for_day(d),
            penalty_reference=self._penalty_reference(d),
        )

    def ensure_today(self) -> dict:
        return self.ensure_day(self._today_local())

    def get_today_state(self) -> dict:
        d = self._today_local().isoformat()
        state = self.store.get_day(d)
        if state:
            return state
        return self.ensure_today()

    def submit_checkin(self, *, now_utc: datetime, evidence_path: str, image_sha256: str, vlm_json: str, holding_weight: bool, gym_environment: bool, screen_rephoto: bool, vlm_accepted: bool, reason: str) -> dict:
        day = self._day_from_utc(now_utc)
        self.ensure_day(day)
        return self.store.record_checkin_and_maybe_success(
            day=day.isoformat(),
            now_utc=now_utc.astimezone(timezone.utc).isoformat(),
            evidence_path=evidence_path,
            image_sha256=image_sha256,
            vlm_json=vlm_json,
            holding_weight=holding_weight,
            gym_environment=gym_environment,
            screen_rephoto=screen_rephoto,
            vlm_accepted=vlm_accepted,
            reason=reason,
        )

    def enforce_deadlines(self, now_utc: datetime) -> list[str]:
        now = now_utc.astimezone(timezone.utc).isoformat()
        return self.store.mark_overdue_failures(now)
