from __future__ import annotations

import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


_ALLOWED_STATE = {"PENDING", "SUCCESS", "FAIL"}
_ALLOWED_PENALTY = {"NOT_REQUIRED", "QUEUED", "SENT", "CONFIRMED", "FAILED"}


class SQLiteStore:
    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
        return dict(row)

    def init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS daily_state (
                    day TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    deadline_utc TEXT NOT NULL,
                    locked INTEGER NOT NULL DEFAULT 0,
                    checkin_event_id TEXT,
                    checkin_time_utc TEXT,
                    penalty_reference TEXT NOT NULL,
                    penalty_status TEXT NOT NULL,
                    penalty_payment_id TEXT,
                    penalty_error TEXT,
                    created_utc TEXT NOT NULL,
                    updated_utc TEXT NOT NULL,
                    CHECK(status IN ('PENDING','SUCCESS','FAIL')),
                    CHECK(penalty_status IN ('NOT_REQUIRED','QUEUED','SENT','CONFIRMED','FAILED'))
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS checkin_event (
                    id TEXT PRIMARY KEY,
                    day TEXT NOT NULL,
                    created_utc TEXT NOT NULL,
                    evidence_path TEXT NOT NULL,
                    image_sha256 TEXT NOT NULL,
                    vlm_json TEXT NOT NULL,
                    holding_weight INTEGER NOT NULL,
                    gym_environment INTEGER NOT NULL,
                    screen_rephoto INTEGER NOT NULL,
                    verdict TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    CHECK(verdict IN ('ACCEPTED','REJECTED')),
                    FOREIGN KEY(day) REFERENCES daily_state(day)
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_checkin_day_created ON checkin_event(day, created_utc DESC);"
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS registered_device (
                    device_id TEXT PRIMARY KEY,
                    key_id TEXT NOT NULL,
                    public_key_pem TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_utc TEXT NOT NULL,
                    updated_utc TEXT NOT NULL,
                    revoked_utc TEXT,
                    CHECK(status IN ('ACTIVE','REVOKED'))
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS checkin_challenge (
                    challenge_id TEXT PRIMARY KEY,
                    device_id TEXT NOT NULL,
                    key_id TEXT NOT NULL,
                    nonce TEXT NOT NULL UNIQUE,
                    issued_utc TEXT NOT NULL,
                    expires_utc TEXT NOT NULL,
                    used_utc TEXT,
                    created_utc TEXT NOT NULL,
                    FOREIGN KEY(device_id) REFERENCES registered_device(device_id)
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS checkin_submission (
                    submission_id TEXT PRIMARY KEY,
                    device_id TEXT NOT NULL,
                    challenge_id TEXT NOT NULL,
                    received_utc TEXT NOT NULL,
                    http_status INTEGER NOT NULL,
                    response_json TEXT NOT NULL,
                    FOREIGN KEY(device_id) REFERENCES registered_device(device_id),
                    FOREIGN KEY(challenge_id) REFERENCES checkin_challenge(challenge_id)
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_challenge_device_expires ON checkin_challenge(device_id, expires_utc DESC);"
            )

    def _in_tx(self, fn):
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                result = fn(conn)
                conn.commit()
                return result
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def ensure_day(self, day: str, deadline_utc: str, penalty_reference: str) -> Dict[str, Any]:
        def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
            row = conn.execute("SELECT * FROM daily_state WHERE day = ?", (day,)).fetchone()
            if row:
                return self._row_to_dict(row)
            now = self._now_iso()
            conn.execute(
                """
                INSERT INTO daily_state (
                    day, status, deadline_utc, locked, checkin_event_id, checkin_time_utc,
                    penalty_reference, penalty_status, penalty_payment_id, penalty_error,
                    created_utc, updated_utc
                ) VALUES (?, 'PENDING', ?, 0, NULL, NULL, ?, 'NOT_REQUIRED', NULL, NULL, ?, ?)
                """,
                (day, deadline_utc, penalty_reference, now, now),
            )
            row = conn.execute("SELECT * FROM daily_state WHERE day = ?", (day,)).fetchone()
            return self._row_to_dict(row)

        return self._in_tx(_op)

    def get_day(self, day: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM daily_state WHERE day = ?", (day,)).fetchone()
            return self._row_to_dict(row) if row else None

    def list_recent_days(self, limit: int = 14) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM daily_state ORDER BY day DESC LIMIT ?", (max(1, limit),)
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def record_checkin_and_maybe_success(
        self,
        *,
        day: str,
        now_utc: str,
        evidence_path: str,
        image_sha256: str,
        vlm_json: str,
        holding_weight: bool,
        gym_environment: bool,
        screen_rephoto: bool,
        vlm_accepted: bool,
        reason: str,
    ) -> Dict[str, Any]:
        def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
            row = conn.execute("SELECT * FROM daily_state WHERE day = ?", (day,)).fetchone()
            if not row:
                raise RuntimeError(f"No state row for day {day}")

            state = self._row_to_dict(row)
            status = state["status"]
            deadline = datetime.fromisoformat(state["deadline_utc"])
            now_dt = datetime.fromisoformat(now_utc)

            accepted = bool(vlm_accepted)
            reject_reason = reason

            if status != "PENDING":
                accepted = False
                reject_reason = f"STATE_{status}"
            elif now_dt > deadline:
                accepted = False
                reject_reason = "LATE_AFTER_DEADLINE"

            verdict = "ACCEPTED" if accepted else "REJECTED"
            event_id = str(uuid.uuid4())

            conn.execute(
                """
                INSERT INTO checkin_event (
                    id, day, created_utc, evidence_path, image_sha256, vlm_json,
                    holding_weight, gym_environment, screen_rephoto, verdict, reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    day,
                    now_utc,
                    evidence_path,
                    image_sha256,
                    vlm_json,
                    int(holding_weight),
                    int(gym_environment),
                    int(screen_rephoto),
                    verdict,
                    reject_reason if not accepted else "VALID_CHECKIN",
                ),
            )

            now = self._now_iso()
            if accepted:
                conn.execute(
                    """
                    UPDATE daily_state
                    SET status = 'SUCCESS',
                        locked = 1,
                        checkin_event_id = ?,
                        checkin_time_utc = ?,
                        penalty_status = 'NOT_REQUIRED',
                        penalty_error = NULL,
                        updated_utc = ?
                    WHERE day = ?
                    """,
                    (event_id, now_utc, now, day),
                )

            updated = conn.execute("SELECT * FROM daily_state WHERE day = ?", (day,)).fetchone()
            return {
                "event_id": event_id,
                "accepted": accepted,
                "reason": "VALID_CHECKIN" if accepted else reject_reason,
                "state": self._row_to_dict(updated),
            }

        return self._in_tx(_op)

    def mark_overdue_failures(self, now_utc: str) -> List[str]:
        def _op(conn: sqlite3.Connection) -> List[str]:
            rows = conn.execute(
                "SELECT day FROM daily_state WHERE status = 'PENDING' AND deadline_utc < ? ORDER BY day ASC",
                (now_utc,),
            ).fetchall()
            days = [r["day"] for r in rows]
            if not days:
                return []

            now = self._now_iso()
            for day in days:
                conn.execute(
                    """
                    UPDATE daily_state
                    SET status = 'FAIL',
                        locked = 1,
                        penalty_status = 'QUEUED',
                        penalty_error = NULL,
                        updated_utc = ?
                    WHERE day = ? AND status = 'PENDING'
                    """,
                    (now, day),
                )
            return days

        return self._in_tx(_op)

    def list_penalty_queue(self) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM daily_state
                WHERE status = 'FAIL' AND penalty_status IN ('QUEUED','FAILED','SENT')
                ORDER BY day ASC
                """
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def mark_penalty_inflight(self, day: str) -> Optional[Dict[str, Any]]:
        def _op(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
            row = conn.execute("SELECT * FROM daily_state WHERE day = ?", (day,)).fetchone()
            if not row:
                return None
            current = self._row_to_dict(row)
            if current["status"] != "FAIL":
                return None
            if current["penalty_status"] not in {"QUEUED", "FAILED", "SENT"}:
                return None

            now = self._now_iso()
            conn.execute(
                """
                UPDATE daily_state
                SET penalty_status = 'SENT', penalty_error = NULL, updated_utc = ?
                WHERE day = ?
                """,
                (now, day),
            )
            row2 = conn.execute("SELECT * FROM daily_state WHERE day = ?", (day,)).fetchone()
            return self._row_to_dict(row2)

        return self._in_tx(_op)

    def confirm_penalty(self, day: str, payment_id: str) -> None:
        def _op(conn: sqlite3.Connection) -> None:
            row = conn.execute("SELECT status, penalty_status FROM daily_state WHERE day = ?", (day,)).fetchone()
            if not row:
                raise RuntimeError(f"No state row for day {day}")

            if row["status"] not in _ALLOWED_STATE or row["penalty_status"] not in _ALLOWED_PENALTY:
                raise RuntimeError(f"Invalid state transition for day {day}")

            conn.execute(
                """
                UPDATE daily_state
                SET penalty_status = 'CONFIRMED',
                    penalty_payment_id = ?,
                    penalty_error = NULL,
                    updated_utc = ?
                WHERE day = ?
                """,
                (payment_id, self._now_iso(), day),
            )

        self._in_tx(_op)

    def fail_penalty(self, day: str, error_text: str) -> None:
        def _op(conn: sqlite3.Connection) -> None:
            row = conn.execute("SELECT * FROM daily_state WHERE day = ?", (day,)).fetchone()
            if not row:
                raise RuntimeError(f"No state row for day {day}")

            conn.execute(
                """
                UPDATE daily_state
                SET penalty_status = 'FAILED',
                    penalty_error = ?,
                    updated_utc = ?
                WHERE day = ?
                """,
                (error_text[:700], self._now_iso(), day),
            )

        self._in_tx(_op)

    def upsert_registered_device(self, *, device_id: str, key_id: str, public_key_pem: str) -> Dict[str, Any]:
        def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
            row = conn.execute("SELECT * FROM registered_device WHERE device_id = ?", (device_id,)).fetchone()
            now = self._now_iso()
            if row:
                conn.execute(
                    """
                    UPDATE registered_device
                    SET key_id = ?,
                        public_key_pem = ?,
                        status = 'ACTIVE',
                        revoked_utc = NULL,
                        updated_utc = ?
                    WHERE device_id = ?
                    """,
                    (key_id, public_key_pem, now, device_id),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO registered_device (device_id, key_id, public_key_pem, status, created_utc, updated_utc, revoked_utc)
                    VALUES (?, ?, ?, 'ACTIVE', ?, ?, NULL)
                    """,
                    (device_id, key_id, public_key_pem, now, now),
                )
            out = conn.execute("SELECT * FROM registered_device WHERE device_id = ?", (device_id,)).fetchone()
            return self._row_to_dict(out)

        return self._in_tx(_op)

    def get_registered_device(self, device_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM registered_device WHERE device_id = ?", (device_id,)).fetchone()
            return self._row_to_dict(row) if row else None

    def create_challenge(
        self,
        *,
        challenge_id: str,
        device_id: str,
        key_id: str,
        nonce: str,
        issued_utc: str,
        expires_utc: str,
    ) -> Dict[str, Any]:
        def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
            conn.execute(
                """
                INSERT INTO checkin_challenge (
                    challenge_id, device_id, key_id, nonce, issued_utc, expires_utc, used_utc, created_utc
                ) VALUES (?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                (challenge_id, device_id, key_id, nonce, issued_utc, expires_utc, self._now_iso()),
            )
            row = conn.execute("SELECT * FROM checkin_challenge WHERE challenge_id = ?", (challenge_id,)).fetchone()
            return self._row_to_dict(row)

        return self._in_tx(_op)

    def get_submission(self, submission_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM checkin_submission WHERE submission_id = ?",
                (submission_id,),
            ).fetchone()
            return self._row_to_dict(row) if row else None

    def save_submission_response(
        self,
        *,
        submission_id: str,
        device_id: str,
        challenge_id: str,
        http_status: int,
        response_json: str,
        received_utc: str,
    ) -> Dict[str, Any]:
        def _op(conn: sqlite3.Connection) -> Dict[str, Any]:
            existing = conn.execute(
                "SELECT * FROM checkin_submission WHERE submission_id = ?",
                (submission_id,),
            ).fetchone()
            if existing:
                return self._row_to_dict(existing)

            conn.execute(
                """
                INSERT INTO checkin_submission (
                    submission_id, device_id, challenge_id, received_utc, http_status, response_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (submission_id, device_id, challenge_id, received_utc, int(http_status), response_json),
            )
            row = conn.execute(
                "SELECT * FROM checkin_submission WHERE submission_id = ?",
                (submission_id,),
            ).fetchone()
            return self._row_to_dict(row)

        return self._in_tx(_op)

    def consume_challenge(
        self,
        *,
        challenge_id: str,
        device_id: str,
        key_id: str,
        nonce: str,
        now_utc: str,
    ) -> str:
        def _op(conn: sqlite3.Connection) -> str:
            row = conn.execute(
                "SELECT * FROM checkin_challenge WHERE challenge_id = ?",
                (challenge_id,),
            ).fetchone()
            if not row:
                return "CHALLENGE_INVALID"

            current = self._row_to_dict(row)
            if current["device_id"] != device_id or current["key_id"] != key_id or current["nonce"] != nonce:
                return "CHALLENGE_INVALID"

            if current["used_utc"] is not None:
                return "CHALLENGE_ALREADY_USED"

            expires = datetime.fromisoformat(current["expires_utc"])
            now_dt = datetime.fromisoformat(now_utc)
            if now_dt > expires:
                return "CHALLENGE_EXPIRED"

            cur = conn.execute(
                "UPDATE checkin_challenge SET used_utc = ? WHERE challenge_id = ? AND used_utc IS NULL",
                (now_utc, challenge_id),
            )
            if cur.rowcount < 1:
                return "CHALLENGE_ALREADY_USED"
            return "OK"

        return self._in_tx(_op)
